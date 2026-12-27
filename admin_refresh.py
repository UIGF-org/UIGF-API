"""Redis-backed refresh job records for the maintenance dashboard."""

from __future__ import annotations

from datetime import datetime, timezone
import base64
import binascii
import json
import math
import os
import uuid
from typing import Any

from base_logger import logger
from redis.exceptions import WatchError


REFRESH_LOG_INDEX_KEY = "uigf:admin:refresh-log:index"
REFRESH_LOG_KEY_PREFIX = "uigf:admin:refresh-log:"
TERMINAL_REFRESH_STATUSES = {"succeeded", "failed", "skipped_locked", "unknown"}


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def utc_now_iso() -> str:
    return utc_now().isoformat()


def positive_int_env(name: str, default: int) -> int:
    try:
        value = int(os.getenv(name, str(default)))
    except (TypeError, ValueError):
        logger.warning("Invalid %s value, using default %d", name, default)
        return default
    return value if value > 0 else default


def _job_key(job_id: str) -> str:
    return f"{REFRESH_LOG_KEY_PREFIX}{job_id}"


def _encode_cursor(score: float, member: str) -> str:
    payload = json.dumps(
        {"score": score, "member": member}, separators=(",", ":")
    ).encode("utf-8")
    return base64.urlsafe_b64encode(payload).decode("ascii").rstrip("=")


def _decode_cursor(cursor: str | None) -> dict[str, Any] | None:
    if not cursor:
        return None
    try:
        padding = "=" * (-len(cursor) % 4)
        payload = json.loads(base64.urlsafe_b64decode((cursor + padding).encode("ascii")))
        score = float(payload["score"])
        if not math.isfinite(score):
            raise ValueError
        member = payload.get("member")
        if member is not None and not isinstance(member, str):
            raise ValueError
    except (
        KeyError,
        TypeError,
        ValueError,
        json.JSONDecodeError,
        UnicodeDecodeError,
        UnicodeEncodeError,
        binascii.Error,
    ):
        raise ValueError("Invalid refresh log cursor")
    return {"score": score, "member": member}


class RefreshLogStore:
    """Persist refresh job state in Redis with a bounded retention window."""

    def __init__(self, redis_client, retention_days: int | None = None):
        self.redis_client = redis_client
        self.retention_days = retention_days or positive_int_env(
            "REFRESH_LOG_RETENTION_DAYS", 15
        )
        self.retention_seconds = self.retention_days * 24 * 60 * 60

    def create_job(self, game: str, request_source: str = "admin") -> dict[str, Any]:
        created_at = utc_now()
        job = {
            "job_id": uuid.uuid4().hex,
            "game": game,
            "status": "queued",
            "created_at": created_at.isoformat(),
            "started_at": None,
            "finished_at": None,
            "duration_ms": None,
            "item_count": None,
            "package_item_counts": None,
            "cache_invalidated": None,
            "error_summary": None,
            "request_source": request_source,
            "heartbeat_at": None,
        }
        self._write_job(job)
        self.redis_client.zadd(
            REFRESH_LOG_INDEX_KEY,
            {job["job_id"]: created_at.timestamp()},
        )
        return job

    def get_job(self, job_id: str) -> dict[str, Any] | None:
        raw = self.redis_client.get(_job_key(job_id))
        if raw is None:
            return None
        if isinstance(raw, bytes):
            raw = raw.decode("utf-8")
        try:
            payload = json.loads(raw)
        except (TypeError, json.JSONDecodeError):
            logger.warning("Invalid refresh log payload for %s", job_id)
            return None
        return payload if isinstance(payload, dict) else None

    def update_job(self, job_id: str, **fields: Any) -> dict[str, Any]:
        job = self.get_job(job_id)
        if job is None:
            raise KeyError(job_id)
        job.update(fields)
        self._write_job(job)
        return job

    def list_jobs(
        self,
        *,
        game: str | None = None,
        status: str | None = None,
        start_timestamp: float | None = None,
        end_timestamp: float | None = None,
        limit: int = 50,
        cursor: str | None = None,
    ) -> tuple[list[dict[str, Any]], str | None]:
        minimum = start_timestamp if start_timestamp is not None else "-inf"
        cursor_data = _decode_cursor(cursor)
        cursor_score = cursor_data["score"] if cursor_data else None
        cursor_member = cursor_data.get("member") if cursor_data else None
        if cursor_score is not None and (
            end_timestamp is None or cursor_score <= end_timestamp
        ):
            maximum = cursor_score
        else:
            maximum = end_timestamp if end_timestamp is not None else "+inf"
        page_size = max(limit * 4, 50)
        offset = 0
        items: list[dict[str, Any]] = []

        while len(items) < limit:
            entries = self.redis_client.zrevrangebyscore(
                REFRESH_LOG_INDEX_KEY,
                maximum,
                minimum,
                start=offset,
                num=page_size,
                withscores=True,
            )
            if not entries:
                return items, None
            offset += len(entries)
            last_cursor = None
            reached_limit = False
            examined_entries = 0
            for member, score in entries:
                examined_entries += 1
                if isinstance(member, bytes):
                    member = member.decode("utf-8")
                score = float(score)
                member = str(member)
                if cursor_score is not None:
                    if score > cursor_score:
                        continue
                    if score == cursor_score and (
                        cursor_member is None or member >= cursor_member
                    ):
                        continue
                last_cursor = (score, member)
                job = self.get_job(member)
                if job is None:
                    continue
                if game and job.get("game") != game:
                    continue
                if status and job.get("status") != status:
                    continue
                items.append(job)
                if len(items) >= limit:
                    reached_limit = True
                    break
            if reached_limit:
                has_unread_entries = (
                    examined_entries < len(entries) or len(entries) == page_size
                )
                return (
                    items,
                    _encode_cursor(*last_cursor) if has_unread_entries and last_cursor else None,
                )
            if len(entries) < page_size:
                return items, None

        return items, None

    def heartbeat_job(self, job_id: str, heartbeat_at: str) -> bool:
        """Update only an active job heartbeat without touching terminal fields."""
        job = self.get_job(job_id)
        if job is None:
            return False
        return self._conditional_update(
            job_id,
            {"heartbeat_at": heartbeat_at},
            expected_heartbeat=job.get("heartbeat_at"),
        )

    def update_active_job(
        self, job_id: str, worker_id: str, **fields: Any
    ) -> bool:
        """Apply a terminal result only while this worker still owns the job."""
        job = self.get_job(job_id)
        if job is None or job.get("status") not in {"queued", "running"}:
            return False
        if job.get("worker_id") != worker_id:
            return False
        return self._conditional_update(
            job_id,
            fields,
            expected_worker_id=worker_id,
        )

    def reconcile_job_if_stale(
        self, job_id: str, stale_seconds: int, now: datetime | None = None
    ) -> bool:
        """Mark jobs whose worker heartbeat expired as interrupted."""
        now = now or utc_now()
        cutoff = now.timestamp() - max(stale_seconds, 1)
        job = self.get_job(job_id)
        if not job or job.get("status") not in {"queued", "running"}:
            return False
        heartbeat = job.get("heartbeat_at") or job.get("started_at") or job.get("created_at")
        try:
            heartbeat_timestamp = datetime.fromisoformat(heartbeat).timestamp()
        except (TypeError, ValueError):
            return False
        if heartbeat_timestamp > cutoff:
            return False
        return self.update_job_if_heartbeat_matches(
            job_id,
            heartbeat,
            status="unknown",
            finished_at=now.isoformat(),
            error_summary=(
                "Worker heartbeat expired; refresh outcome is unknown. "
                "Verify published dictionaries and cache state before retrying."
            ),
        )

    def reconcile_stale_jobs(
        self, stale_seconds: int, now: datetime | None = None
    ) -> int:
        now = now or utc_now()
        members = self.redis_client.zrangebyscore(
            REFRESH_LOG_INDEX_KEY,
            "-inf",
            now.timestamp(),
        )
        reconciled = 0
        for member in members:
            if isinstance(member, bytes):
                member = member.decode("utf-8")
            if self.reconcile_job_if_stale(str(member), stale_seconds, now):
                reconciled += 1
        return reconciled

    def update_job_if_heartbeat_matches(
        self, job_id: str, expected_heartbeat: str, **fields: Any
    ) -> bool:
        """Update a job only when its heartbeat is unchanged since inspection."""
        return self._conditional_update(
            job_id,
            fields,
            expected_heartbeat=expected_heartbeat,
        )

    def _conditional_update(
        self,
        job_id: str,
        fields: dict[str, Any],
        *,
        expected_heartbeat: str | None = None,
        expected_worker_id: str | None = None,
    ) -> bool:
        key = _job_key(job_id)
        try:
            pipeline = self.redis_client.pipeline()
        except AttributeError:
            pipeline = None

        if pipeline is None:
            job = self.get_job(job_id)
            if job is None or job.get("status") not in {"queued", "running"}:
                return False
            if expected_heartbeat is not None and job.get("heartbeat_at") != expected_heartbeat:
                return False
            if expected_worker_id is not None and job.get("worker_id") != expected_worker_id:
                return False
            job.update(fields)
            self._write_job(job)
            return True

        for _attempt in range(3):
            try:
                pipeline.watch(key)
                raw = pipeline.get(key)
                if raw is None:
                    pipeline.reset()
                    return False
                if isinstance(raw, bytes):
                    raw = raw.decode("utf-8")
                job = json.loads(raw)
                if job.get("status") not in {"queued", "running"}:
                    pipeline.reset()
                    return False
                if expected_heartbeat is not None and job.get("heartbeat_at") != expected_heartbeat:
                    pipeline.reset()
                    return False
                if expected_worker_id is not None and job.get("worker_id") != expected_worker_id:
                    pipeline.reset()
                    return False
                job.update(fields)
                pipeline.multi()
                pipeline.setex(
                    key,
                    self.retention_seconds,
                    json.dumps(job, ensure_ascii=False, separators=(",", ":")),
                )
                pipeline.execute()
                return True
            except WatchError:
                continue
            finally:
                pipeline.reset()
        return False

    def cleanup_expired(self, now: datetime | None = None) -> int:
        now = now or utc_now()
        cutoff = now.timestamp() - self.retention_seconds
        members = self.redis_client.zrangebyscore(
            REFRESH_LOG_INDEX_KEY,
            "-inf",
            cutoff,
        )
        if not members:
            return 0
        normalized_members = [
            member.decode("utf-8") if isinstance(member, bytes) else str(member)
            for member in members
        ]
        detail_keys = [_job_key(member) for member in normalized_members]
        self.redis_client.delete(*detail_keys)
        self.redis_client.zrem(REFRESH_LOG_INDEX_KEY, *normalized_members)
        return len(normalized_members)

    def _write_job(self, job: dict[str, Any]) -> None:
        self.redis_client.setex(
            _job_key(job["job_id"]),
            self.retention_seconds,
            json.dumps(job, ensure_ascii=False, separators=(",", ":")),
        )
