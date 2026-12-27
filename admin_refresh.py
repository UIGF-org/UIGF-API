"""Redis-backed refresh job records for the maintenance dashboard."""

from __future__ import annotations

from datetime import datetime, timezone
import base64
import json
import os
import uuid
from typing import Any

from base_logger import logger


REFRESH_LOG_INDEX_KEY = "uigf:admin:refresh-log:index"
REFRESH_LOG_KEY_PREFIX = "uigf:admin:refresh-log:"
TERMINAL_REFRESH_STATUSES = {"succeeded", "failed", "skipped_locked"}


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


def _encode_cursor(score: float) -> str:
    payload = json.dumps({"score": score}, separators=(",", ":")).encode("utf-8")
    return base64.urlsafe_b64encode(payload).decode("ascii").rstrip("=")


def _decode_cursor(cursor: str | None) -> float | None:
    if not cursor:
        return None
    try:
        padding = "=" * (-len(cursor) % 4)
        payload = json.loads(base64.urlsafe_b64decode((cursor + padding).encode("ascii")))
        score = float(payload["score"])
    except (KeyError, TypeError, ValueError, json.JSONDecodeError, UnicodeDecodeError):
        raise ValueError("Invalid refresh log cursor")
    return score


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
        cursor_score = _decode_cursor(cursor)
        maximum = f"({cursor_score}" if cursor_score is not None else (
            end_timestamp if end_timestamp is not None else "+inf"
        )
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
            last_score = None
            for member, score in entries:
                last_score = float(score)
                if isinstance(member, bytes):
                    member = member.decode("utf-8")
                job = self.get_job(str(member))
                if job is None:
                    continue
                if game and job.get("game") != game:
                    continue
                if status and job.get("status") != status:
                    continue
                items.append(job)
                if len(items) >= limit:
                    break
            if len(items) >= limit:
                # The score boundary prevents newly inserted jobs from
                # reappearing on the next page. An extra request is harmless
                # when this batch ended exactly at the end of the index.
                return items, _encode_cursor(last_score) if len(entries) == page_size else None
            if len(entries) < page_size:
                return items, None

        return items, _encode_cursor(last_score) if last_score is not None else None

    def reconcile_stale_jobs(
        self, stale_seconds: int, now: datetime | None = None
    ) -> int:
        """Mark jobs whose worker heartbeat expired as interrupted."""
        now = now or utc_now()
        cutoff = now.timestamp() - max(stale_seconds, 1)
        members = self.redis_client.zrangebyscore(
            REFRESH_LOG_INDEX_KEY,
            "-inf",
            now.timestamp(),
        )
        reconciled = 0
        for member in members:
            if isinstance(member, bytes):
                member = member.decode("utf-8")
            job = self.get_job(str(member))
            if not job or job.get("status") not in {"queued", "running"}:
                continue
            heartbeat = job.get("heartbeat_at") or job.get("started_at") or job.get("created_at")
            try:
                heartbeat_timestamp = datetime.fromisoformat(heartbeat).timestamp()
            except (TypeError, ValueError):
                continue
            if heartbeat_timestamp > cutoff:
                continue
            self.update_job(
                str(member),
                status="failed",
                finished_at=now.isoformat(),
                error_summary="Worker heartbeat expired; refresh may have been interrupted",
            )
            reconciled += 1
        return reconciled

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
