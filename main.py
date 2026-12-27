# main.py
import asyncio
import os
import json
import hashlib
import shutil
import time
import uuid
from contextlib import asynccontextmanager
from collections import OrderedDict
from datetime import datetime, timezone
from functools import partial
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Event, Lock, RLock, Thread
from typing import Dict, Generator, Optional

import redis
import sentry_sdk
import uvicorn
from fastapi import (
    BackgroundTasks,
    Depends,
    FastAPI,
    Header,
    HTTPException,
    Query,
    Request,
)
from fastapi import Path as FastAPIPath
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from sentry_sdk.integrations.fastapi import FastApiIntegration
from sentry_sdk.integrations.starlette import StarletteIntegration
from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from admin_refresh import RefreshLogStore, utc_now_iso, positive_int_env
from api_config import (
    ACCEPTED_LANGUAGES,
    CORE_LANGUAGES,
    API_VERSION,
    CORS_ALLOW_ORIGINS,
    DOCS_URL,
    GENSHIN_ALL_PACKAGES,
    GENSHIN_DATA_PACKAGES,
    LANGUAGE_PAIRS,
    LEGACY_VIRTUAL_GAME_IDS,
    READABLE_GAMES,
    REFRESHABLE_GAMES,
    VIRTUAL_GAMES,
    SENTRY_FULL_URL,
    TOKEN,
    game_name_id_map,
)
from base_logger import logger
from db import crud, models
from db.mysql_db import SessionLocal
from db.schemas import IdentifyResponse, TranslateRequest, TranslateResponse
from fetcher import (
    FetchResult,
    fetch_genshin_updates,
    fetch_starrail_update_with_metadata,
    fetch_zzz_update,
)

# ---------------------------------------------------------------------
# SENTRY
# ---------------------------------------------------------------------
if SENTRY_FULL_URL:

    def _before_send(event, hint):
        exc_info = hint.get("exc_info")
        if exc_info:
            exc_type, exc_value, _ = exc_info
            # Ignore expected client‑side errors (HTTP 4xx)
            if isinstance(exc_value, HTTPException) and exc_value.status_code < 500:
                return None
        return event


    sentry_sdk.init(
        dsn=SENTRY_FULL_URL,
        send_default_pii=os.getenv("SENTRY_SEND_DEFAULT_PII", "0") == "1",
        integrations=[
            StarletteIntegration(
                transaction_style="url",
                failed_request_status_codes={403, *range(500, 599)},
            ),
            FastApiIntegration(
                transaction_style="url",
                failed_request_status_codes={403, *range(500, 599)},
            ),
        ],
        before_send=_before_send,
        profiles_sample_rate=1.0,
        ignore_errors=[HTTPException],  # extra belt‑and‑suspenders
    )


# ---------------------------------------------------------------------
# HELPERS
# ---------------------------------------------------------------------
def get_game_id_by_name(name: str) -> Optional[int]:
    return game_name_id_map.get(name)


def _game_ids_for_read(game: str) -> tuple[int, ...]:
    if game == "genshinfull":
        return tuple(game_name_id_map[name] for name in GENSHIN_DATA_PACKAGES)
    game_id = get_game_id_by_name(game)
    return (game_id,) if game_id is not None else ()


def _is_supported_game(game: str) -> bool:
    return game in READABLE_GAMES


md5_dict_cache: Dict[str, Dict[str, str]] = {}
_translation_cache: OrderedDict[tuple, str] = OrderedDict()
_translation_cache_lock = RLock()
_translation_cache_limit = int(os.getenv("TRANSLATION_CACHE_SIZE", "4096"))
_translation_cache_generations: Dict[int, int] = {}
_refresh_locks = {game: Lock() for game in REFRESHABLE_GAMES}


def _translation_cache_get(key):
    with _translation_cache_lock:
        value = _translation_cache.pop(key, None)
        if value is not None:
            _translation_cache[key] = value
        return value


def _translation_cache_generation(game_id: int) -> int:
    with _translation_cache_lock:
        return _translation_cache_generations.setdefault(game_id, 0)


def _advance_translation_cache_generation(game_id: int) -> int:
    with _translation_cache_lock:
        generation = _translation_cache_generations.get(game_id, 0) + 1
        _translation_cache_generations[game_id] = generation
        for key in list(_translation_cache):
            if key[1] == game_id:
                _translation_cache.pop(key, None)
        return generation


def _translation_cache_set(key, value, *, game_id: Optional[int] = None, generation: Optional[int] = None):
    with _translation_cache_lock:
        if (
            game_id is not None
            and generation is not None
            and _translation_cache_generations.get(game_id, 0) != generation
        ):
            return False
        _translation_cache.pop(key, None)
        _translation_cache[key] = value
        while len(_translation_cache) > _translation_cache_limit:
            _translation_cache.popitem(last=False)
        return True


def _clear_translation_cache(game_id: Optional[int] = None):
    with _translation_cache_lock:
        if game_id is None:
            _translation_cache.clear()
            return
        for key in list(_translation_cache):
            if key[1] == game_id:
                _translation_cache.pop(key, None)


def _stable_item_id(item_ids):
    """Choose the smallest numeric ID while tolerating legacy string IDs."""
    values = [item_id for item_id in item_ids if item_id is not None]
    if not values:
        return None
    numeric_values = [int(value) for value in values if str(value).isdigit()]
    if len(numeric_values) == len(values):
        return min(numeric_values)
    return min((str(value) for value in values), key=lambda value: value)


def _parse_json_list(value: str, field_name: str):
    try:
        parsed = json.loads(value)
    except json.JSONDecodeError as exc:
        raise HTTPException(
            status_code=400,
            detail=f"{field_name} must be a valid JSON list",
        ) from exc
    if not isinstance(parsed, list):
        raise HTTPException(status_code=400, detail=f"{field_name} must be a JSON list")
    if len(parsed) > 1000:
        raise HTTPException(status_code=413, detail=f"{field_name} contains too many items")
    return parsed


def _redis_get(request: Request, game_id: int, suffix: str):
    try:
        redis_client = getattr(request.app.state, "redis_client", None)
        if redis_client is None:
            return None
        key = crud.get_cache_key(redis_client, game_id, suffix)
        return redis_client.get(key) if key is not None else None
    except Exception as exc:
        logger.warning("Redis read failed for game %s/%s: %s", game_id, suffix, exc)
        return None


def _float_env(name: str, default: float) -> float:
    try:
        value = float(os.getenv(name, str(default)))
    except (TypeError, ValueError):
        logger.warning("Invalid %s value, using default %.1f", name, default)
        return default
    return value if value > 0 else default


# ---------------------------------------------------------------------
# DATABASE SESSION DEPENDENCY
# ---------------------------------------------------------------------
def get_db() -> Generator[Session, None, None]:
    db = SessionLocal()
    try:
        yield db
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


# ---------------------------------------------------------------------
# FASTAPI APP
# ---------------------------------------------------------------------
ADMIN_STATIC_DIR = Path(__file__).resolve().parent / "admin"
PUBLIC_STATIC_DIR = Path(__file__).resolve().parent / "public"

PUBLIC_GAME_LABELS = {
    "genshin": "原神",
    "ugc": "千星奇遇",
    "starrail": "崩坏：星穹铁道",
    "zzz": "绝区零",
}
PUBLIC_GAME_NAMES = tuple(PUBLIC_GAME_LABELS)


def _dictionary_metadata_path(game: str) -> Path:
    return Path("dict") / game / "metadata.json"


def _read_dictionary_metadata(game: str) -> dict | None:
    """Read validated publish metadata for one persisted dictionary package."""
    path = _dictionary_metadata_path(game)
    try:
        with path.open("r", encoding="utf-8") as stream:
            payload = json.load(stream)
    except FileNotFoundError:
        return None
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        logger.warning("Unable to read dictionary metadata for %s: %s", game, exc)
        return None

    if not isinstance(payload, dict):
        logger.warning("Ignoring malformed dictionary metadata for %s", game)
        return None
    item_count = payload.get("item_count")
    updated_at = payload.get("updated_at")
    if isinstance(item_count, bool) or not isinstance(item_count, int) or item_count < 0:
        logger.warning("Ignoring invalid item_count in dictionary metadata for %s", game)
        return None
    if updated_at is not None and not isinstance(updated_at, str):
        logger.warning("Ignoring invalid updated_at in dictionary metadata for %s", game)
        return None
    return {"item_count": item_count, "updated_at": updated_at}


def _database_item_counts(db: Session, games: tuple[str, ...]) -> dict[str, int]:
    game_ids = [game_name_id_map[game] for game in games]
    rows = (
        db.query(models.I18nDict.game_id, func.count(models.I18nDict.item_id))
        .filter(models.I18nDict.game_id.in_(game_ids))
        .group_by(models.I18nDict.game_id)
        .all()
    )
    counts_by_id = {game_id: int(count) for game_id, count in rows}
    return {
        game: counts_by_id.get(game_name_id_map[game], 0)
        for game in games
    }


async def _refresh_log_cleanup_loop(fastapi_app: FastAPI) -> None:
    interval_seconds = positive_int_env(
        "REFRESH_LOG_CLEANUP_INTERVAL_SECONDS", 3600
    )
    stale_seconds = positive_int_env(
        "REFRESH_JOB_STALE_SECONDS",
        positive_int_env("REFRESH_LOCK_TIMEOUT", 3600) * 2,
    )
    while True:
        await asyncio.sleep(interval_seconds)
        try:
            store = RefreshLogStore(fastapi_app.state.redis_client)
            reconciled = await asyncio.to_thread(
                store.reconcile_stale_jobs, stale_seconds
            )
            removed = await asyncio.to_thread(store.cleanup_expired)
            if reconciled:
                logger.warning("Marked %d abandoned refresh jobs as failed", reconciled)
            if removed:
                logger.info("Removed %d expired refresh log records", removed)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Refresh log cleanup failed")


@asynccontextmanager
async def lifespan(fastapi_app: FastAPI):
    redis_host = os.getenv("REDIS_HOST", "redis")
    fastapi_app.state.redis_pool = redis.ConnectionPool.from_url(
        f"redis://{redis_host}",
        db=0,
        max_connections=int(os.getenv("REDIS_MAX_CONNECTIONS", "32")),
        decode_responses=True,
        socket_connect_timeout=_float_env("REDIS_SOCKET_CONNECT_TIMEOUT", 5.0),
        socket_timeout=_float_env("REDIS_SOCKET_TIMEOUT", 5.0),
    )
    fastapi_app.state.redis_client = redis.Redis(connection_pool=fastapi_app.state.redis_pool)
    logger.info("Connected to Redis")
    cleanup_task = asyncio.create_task(_refresh_log_cleanup_loop(fastapi_app))
    fastapi_app.state.refresh_log_cleanup_task = cleanup_task
    try:
        yield
    finally:
        cleanup_task.cancel()
        try:
            await cleanup_task
        except asyncio.CancelledError:
            pass
        fastapi_app.state.redis_pool.disconnect()


app = FastAPI(
    title="UIGF API",
    summary="Supporting localization API for UIGF‑Org",
    description=(
        "This API provides localization support for various games. "
        "See [UIGF-Org](https://github.com/UIGF-org) for details."
    ),
    version=API_VERSION,
    docs_url=DOCS_URL,
    redoc_url=None,
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=CORS_ALLOW_ORIGINS,
    allow_credentials=CORS_ALLOW_ORIGINS != ["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


# ---------------------------------------------------------------------
# ROUTES
# ---------------------------------------------------------------------
@app.get("/", response_class=HTMLResponse, include_in_schema=False)
async def root():
    homepage = PUBLIC_STATIC_DIR / "index.html"
    if not homepage.is_file():
        raise HTTPException(status_code=503, detail="Homepage is unavailable")
    try:
        content = homepage.read_text(encoding="utf-8")
    except OSError as exc:
        raise HTTPException(status_code=503, detail="Homepage is unavailable") from exc
    return HTMLResponse(content=content.replace("/api/v1/docs", DOCS_URL))


@app.get("/healthz", tags=["system"])
def healthz():
    """Liveness endpoint used by the container health check."""
    return {"status": "ok"}


@app.get("/stats", tags=["system"])
def public_stats():
    """Return counts and publish timestamps for the public dictionary packages."""
    metadata_by_game = {
        game: _read_dictionary_metadata(game)
        for game in PUBLIC_GAME_NAMES
    }
    missing_games = tuple(
        game for game, metadata in metadata_by_game.items() if metadata is None
    )
    database_counts: dict[str, int] = {}
    database_fallback_failed = False
    if missing_games:
        db = None
        try:
            db = SessionLocal()
            database_counts = _database_item_counts(db, missing_games)
        except Exception as exc:
            logger.exception("Failed to read dictionary counts")
            database_fallback_failed = True
            if all(metadata is None for metadata in metadata_by_game.values()):
                raise HTTPException(
                    status_code=503,
                    detail="Dictionary statistics are unavailable",
                ) from exc
        finally:
            if db is not None:
                db.close()

    games = []
    for game in PUBLIC_GAME_NAMES:
        metadata = metadata_by_game[game]
        games.append(
            {
                "name": game,
                "label": PUBLIC_GAME_LABELS[game],
                "item_count": (
                    metadata["item_count"]
                    if metadata is not None
                    else (
                        None
                        if database_fallback_failed
                        else database_counts.get(game, 0)
                    )
                ),
                "updated_at": metadata.get("updated_at") if metadata else None,
                "dictionary_url": f"/dict/{game}/all.json",
            }
        )
    return {"games": games, "docs_url": DOCS_URL}


# ---------- maintenance dashboard -----------------------------------
def _admin_redis_client(request: Request):
    redis_client = getattr(request.app.state, "redis_client", None)
    if redis_client is None:
        raise HTTPException(status_code=503, detail="Redis is unavailable")
    return redis_client


def _admin_timestamp(value: datetime | None) -> float | None:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.timestamp()


def _refresh_error_summary(exc: Exception) -> str:
    message = str(exc).strip()
    summary = f"{type(exc).__name__}: {message}" if message else type(exc).__name__
    return summary[:500]


def _safe_update_refresh_log(redis_client, job_id: str, **fields):
    for attempt in range(3):
        try:
            return RefreshLogStore(redis_client).update_job(job_id, **fields)
        except Exception:
            if attempt == 2:
                logger.exception("Failed to update refresh log %s", job_id)
            else:
                logger.warning(
                    "Retrying refresh log update %s after failure (%d/3)",
                    job_id,
                    attempt + 1,
                )
                time.sleep(0.2 * (2 ** attempt))
    return None


def _safe_finalize_refresh_log(redis_client, job_id: str, worker_id: str, **fields):
    for attempt in range(3):
        try:
            return RefreshLogStore(redis_client).update_active_job(
                job_id, worker_id, **fields
            )
        except Exception:
            if attempt == 2:
                logger.exception("Failed to finalize refresh log %s", job_id)
            else:
                logger.warning(
                    "Retrying refresh log finalization %s after failure (%d/3)",
                    job_id,
                    attempt + 1,
                )
                time.sleep(0.2 * (2 ** attempt))
    return False


def _run_managed_refresh_job(game: str, job_id: str, redis_client) -> None:
    started_at = utc_now_iso()
    start_time = time.perf_counter()
    heartbeat_stop = Event()
    worker_id = uuid.uuid4().hex

    def heartbeat() -> None:
        while not heartbeat_stop.wait(30):
            try:
                RefreshLogStore(redis_client).heartbeat_job(job_id, utc_now_iso())
            except Exception:
                logger.exception("Failed to update refresh heartbeat %s", job_id)

    _safe_update_refresh_log(
        redis_client,
        job_id,
        status="running",
        started_at=started_at,
        heartbeat_at=started_at,
        worker_id=worker_id,
    )
    heartbeat_thread = Thread(target=heartbeat, name=f"refresh-heartbeat-{job_id}", daemon=True)
    heartbeat_thread.start()
    try:
        result = force_refresh_local_data(game, redis_client)
        result = result if isinstance(result, dict) else {}
        status = result.get("status", "succeeded")
        fields = {
            "status": status,
            "finished_at": utc_now_iso(),
            "heartbeat_at": utc_now_iso(),
            "duration_ms": round((time.perf_counter() - start_time) * 1000, 2),
        }
        for name in ("item_count", "package_item_counts", "cache_invalidated", "error_summary"):
            if name in result:
                fields[name] = result[name]
        if status == "succeeded" and result.get("cache_invalidated") is False:
            fields["error_summary"] = (
                "Refresh completed, but cache invalidation was not confirmed"
            )
        if not _safe_finalize_refresh_log(redis_client, job_id, worker_id, **fields):
            logger.warning("Refresh job %s was already reconciled before completion", job_id)
    except Exception as exc:
        logger.exception("Managed refresh failed for %s (%s)", game, job_id)
        if not _safe_finalize_refresh_log(
            redis_client,
            job_id,
            worker_id,
            status="failed",
            finished_at=utc_now_iso(),
            heartbeat_at=utc_now_iso(),
            duration_ms=round((time.perf_counter() - start_time) * 1000, 2),
            error_summary=_refresh_error_summary(exc),
        ):
            logger.warning("Refresh job %s was already reconciled after failure", job_id)
    finally:
        heartbeat_stop.set()
        heartbeat_thread.join(timeout=1)


@app.get("/admin", include_in_schema=False)
async def admin_dashboard_redirect():
    return RedirectResponse(url="/admin/")


@app.get("/admin/api/games", tags=["admin"])
def admin_games():
    games = {
        **game_name_id_map,
        **{game: None for game in VIRTUAL_GAMES},
    }
    return {
        "games": [
            {
                "name": game,
                "id": game_id,
                "refreshable": game in REFRESHABLE_GAMES,
            }
            for game, game_id in games.items()
        ],
        "retention_days": positive_int_env("REFRESH_LOG_RETENTION_DAYS", 15),
    }


@app.post("/admin/api/refresh/{game}", status_code=202, tags=["admin"])
def admin_start_refresh(
    game: str,
    background_tasks: BackgroundTasks,
    request: Request,
):
    if game not in REFRESHABLE_GAMES:
        raise HTTPException(status_code=404, detail="Game not supported")

    redis_client = _admin_redis_client(request)
    try:
        job = RefreshLogStore(redis_client).create_job(game)
    except Exception as exc:
        logger.exception("Failed to create refresh log for %s", game)
        raise HTTPException(status_code=503, detail="Refresh log store is unavailable") from exc

    background_tasks.add_task(
        _run_managed_refresh_job,
        game,
        job["job_id"],
        redis_client,
    )
    return JSONResponse(
        status_code=202,
        content={
            "job_id": job["job_id"],
            "game": game,
            "status": job["status"],
        },
    )


@app.get("/admin/api/refresh/logs", tags=["admin"])
def admin_refresh_logs(
    request: Request,
    game: Optional[str] = Query(default=None),
    status: Optional[str] = Query(default=None),
    start: Optional[datetime] = Query(default=None, alias="from"),
    end: Optional[datetime] = Query(default=None, alias="to"),
    limit: int = Query(default=50, ge=1, le=100),
    cursor: Optional[str] = Query(default=None),
):
    if game is not None and game not in READABLE_GAMES:
        raise HTTPException(status_code=404, detail="Game not supported")
    if status is not None and status not in {
        "queued",
        "running",
        "succeeded",
        "failed",
        "skipped_locked",
        "unknown",
    }:
        raise HTTPException(status_code=400, detail="Refresh status not supported")

    redis_client = _admin_redis_client(request)
    try:
        items, next_cursor = RefreshLogStore(redis_client).list_jobs(
            game=game,
            status=status,
            start_timestamp=_admin_timestamp(start),
            end_timestamp=_admin_timestamp(end),
            limit=limit,
            cursor=cursor,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        logger.exception("Failed to read refresh logs")
        raise HTTPException(status_code=503, detail="Refresh log store is unavailable") from exc
    return {"items": items, "next_cursor": str(next_cursor) if next_cursor is not None else None}


@app.get("/admin/api/refresh/{job_id}", tags=["admin"])
def admin_refresh_status(job_id: str, request: Request):
    redis_client = _admin_redis_client(request)
    try:
        store = RefreshLogStore(redis_client)
        job = store.get_job(job_id)
        if job and job.get("status") in {"queued", "running"}:
            stale_seconds = positive_int_env(
                "REFRESH_JOB_STALE_SECONDS",
                positive_int_env("REFRESH_LOCK_TIMEOUT", 3600) * 2,
            )
            store.reconcile_job_if_stale(job_id, stale_seconds)
            job = store.get_job(job_id)
    except Exception as exc:
        logger.exception("Failed to read refresh log %s", job_id)
        raise HTTPException(status_code=503, detail="Refresh log store is unavailable") from exc
    if job is None:
        raise HTTPException(status_code=404, detail="Refresh job not found")
    return job


# ---------- translate -------------------------------------------------
@app.post(
    "/translate",
    response_model=TranslateResponse,
    response_description="匹配到的条目 ID 或本地化名称。",
    summary="翻译条目",
    description=(
        "使用 type=normal 按名称查询条目 ID，或使用 type=reverse 按条目 ID "
        "查询本地化名称。item_name 和 item_id 支持单值或 JSON 数组字符串。"
    ),
    tags=["translate"],
)
def translate(request_data: TranslateRequest, request: Request, db: Session = Depends(get_db)):
    lang = request_data.lang.lower()
    if lang not in CORE_LANGUAGES:
        if lang in ACCEPTED_LANGUAGES:
            lang = LANGUAGE_PAIRS[lang]
        else:
            raise HTTPException(status_code=403, detail="Language not supported")

    game = request_data.game
    game_ids = _game_ids_for_read(game)
    if not game_ids:
        raise HTTPException(status_code=403, detail="Game not supported")

    translate_type = request_data.type.lower()
    column_attr = crud.get_lang_column(lang)
    if not column_attr:
        raise HTTPException(status_code=403, detail="Language not recognized")
    persistent_game_id = game_ids[0] if len(game_ids) == 1 else None

    # -------- text -> id ---------------
    if translate_type == "normal":
        word = request_data.item_name
        if not word:
            raise HTTPException(status_code=400, detail="item_name must be provided")

        if word.startswith("[") and word.endswith("]"):
            word_list = _parse_json_list(word, "item_name")
            rows = (
                db.query(column_attr, models.I18nDict.item_id)
                .filter(models.I18nDict.game_id.in_(game_ids))
                .filter(column_attr.in_(word_list))
                .all()
            )
            text_to_ids = {}
            for text, item_id in rows:
                if text in word_list:
                    text_to_ids.setdefault(text, []).append(item_id)
            text_to_id = {
                text: _stable_item_id(item_ids)
                for text, item_ids in text_to_ids.items()
            }
            return TranslateResponse(item_id=[text_to_id.get(w, 0) for w in word_list])

        cache_key = ("normal", persistent_game_id or game, lang, word)
        cache_generation = (
            _translation_cache_generation(persistent_game_id)
            if persistent_game_id is not None
            else None
        )
        if persistent_game_id is not None:
            cached_item_id = _translation_cache_get(cache_key)
            if cached_item_id is not None:
                return TranslateResponse(item_id=cached_item_id, item_name=word)

            redis_item_id = _redis_get(request, persistent_game_id, f"name:{lang}:{word}")
            if redis_item_id is not None:
                redis_item_id = _stable_item_id([redis_item_id])
                _translation_cache_set(
                    cache_key,
                    redis_item_id,
                    game_id=persistent_game_id,
                    generation=cache_generation,
                )
                return TranslateResponse(item_id=redis_item_id, item_name=word)

        rows = (
            db.query(column_attr, models.I18nDict.item_id)
            .filter(models.I18nDict.game_id.in_(game_ids))
            .filter(column_attr == word)
            .all()
        )
        exact_rows = [(text, item_id) for text, item_id in rows if text == word]
        if not exact_rows:
            raise HTTPException(status_code=404, detail="Hash ID not found")
        item_id = _stable_item_id(item_id for _text, item_id in exact_rows)
        if persistent_game_id is not None:
            _translation_cache_set(
                cache_key,
                item_id,
                game_id=persistent_game_id,
                generation=cache_generation,
            )
        return TranslateResponse(item_id=item_id, item_name=word)

    # -------- id -> text ---------------
    if translate_type == "reverse":
        item_id = request_data.item_id
        if not item_id:
            raise HTTPException(status_code=400, detail="item_id must be provided")

        if item_id.startswith("[") and item_id.endswith("]"):
            item_id_list = _parse_json_list(item_id, "item_id")
            rows = (
                db.query(models.I18nDict.item_id, column_attr)
                .filter(models.I18nDict.game_id.in_(game_ids))
                .filter(models.I18nDict.item_id.in_(item_id_list))
                .all()
            )
            id_to_text = {str(iid): txt for iid, txt in rows}
            return TranslateResponse(item_name=[id_to_text.get(str(iid), "") for iid in item_id_list])

        cache_key = ("reverse", persistent_game_id or game, lang, item_id)
        cache_generation = (
            _translation_cache_generation(persistent_game_id)
            if persistent_game_id is not None
            else None
        )
        if persistent_game_id is not None:
            cached_text = _translation_cache_get(cache_key)
            if cached_text is not None:
                return TranslateResponse(item_name=cached_text, item_id=item_id)

            redis_payload = _redis_get(request, persistent_game_id, f"item:{item_id}")
            if redis_payload:
                try:
                    redis_text = json.loads(redis_payload).get(f"{lang}_text", "")
                    _translation_cache_set(
                        cache_key,
                        redis_text,
                        game_id=persistent_game_id,
                        generation=cache_generation,
                    )
                    return TranslateResponse(item_name=redis_text, item_id=item_id)
                except (TypeError, json.JSONDecodeError):
                    logger.warning("Invalid Redis translation payload for %s", item_id)

        row = (
            db.query(column_attr)
            .filter(models.I18nDict.game_id.in_(game_ids))
            .filter(models.I18nDict.item_id == item_id)
            .first()
        )
        if not row:
            raise HTTPException(status_code=404, detail="Word at this ID not found")
        if persistent_game_id is not None:
            _translation_cache_set(
                cache_key,
                row[0],
                game_id=persistent_game_id,
                generation=cache_generation,
            )
        return TranslateResponse(item_name=row[0], item_id=item_id)

    raise HTTPException(status_code=403, detail="Translate type not supported")


# ---------- identify --------------------------------------------------
@app.get(
    "/identify/{game}/{word}",
    response_model=IdentifyResponse,
    response_description="命中的条目及其匹配语言。",
    summary="按文本反查条目",
    tags=["translate"],
)
def identify_item_in_i18n(
    game: str = FastAPIPath(
        description="数据包名称，例如 genshin、ugc 或 genshinfull。",
        examples=["genshin"],
    ),
    word: str = FastAPIPath(
        description="要匹配的本地化文本，可以直接使用中文或其他 Unicode 字符。",
        examples=["神里绫华"],
    ),
    db: Session = Depends(get_db),
):
    game_ids = _game_ids_for_read(game)
    if not game_ids:
        raise HTTPException(status_code=404, detail="Game not supported")

    or_clauses = []
    for lang_code in CORE_LANGUAGES:
        column = crud.get_lang_column(lang_code)
        if column is not None:
            or_clauses.append(column == word)
    if not or_clauses:
        raise HTTPException(status_code=500, detail="No valid language columns found")

    results = (
        db.query(models.I18nDict)
        .filter(models.I18nDict.game_id.in_(game_ids), or_(*or_clauses))
        .all()
    )
    if not results:
        raise HTTPException(status_code=404, detail="Hash ID not found")

    reversed_lp = {v: k for k, v in LANGUAGE_PAIRS.items()}
    matched_items = []
    for row in results:
        langs = [
            reversed_lp.get(code, code)
            for code in CORE_LANGUAGES
            if getattr(row, f"{code}_text") == word
        ]
        matched_items.append({"item_id": row.item_id, "matched_langs": langs})

    return {"count": len(matched_items), "matched": matched_items}


# ---------- dict download --------------------------------------------
@app.get(
    "/dict/{game}/{lang}.json",
    response_description="字典 JSON 对象。语言文件为文本到条目 ID 的映射，all.json 为语言到映射的对象。",
    summary="下载字典",
    tags=["dictionary"],
)
def download_language_dict_json(
    game: str = FastAPIPath(
        description="数据包名称，例如 genshin、ugc、starrail、zzz 或 genshinfull。",
        examples=["starrail"],
    ),
    lang: str = FastAPIPath(
        description="语言代码，也可以是 all 下载完整包，或 md5 下载校验和。",
        examples=["all"],
    ),
):
    if not _is_supported_game(game):
        raise HTTPException(status_code=403, detail="Game not supported")

    lang = lang.lower()
    if lang not in {"all", "md5"} and lang not in CORE_LANGUAGES:
        lang = LANGUAGE_PAIRS.get(lang, "")
        if not lang:
            raise HTTPException(status_code=403, detail="Language not supported")

    if game == "genshinfull":
        db = SessionLocal()
        try:
            try:
                artifacts, _checksums = _build_virtual_genshinfull_artifacts(db)
            except LookupError as exc:
                raise HTTPException(
                    status_code=404,
                    detail="Genshin dictionary package has not been published; run /refresh/genshin",
                ) from exc
        finally:
            db.close()
        if lang == "md5":
            return Response(content=artifacts["md5.json"], media_type="application/json")
        artifact_name = "all.json" if lang == "all" else f"{lang}.json"
        if artifact_name not in artifacts:
            raise HTTPException(status_code=400, detail="Invalid request")
        return Response(content=artifacts[artifact_name], media_type="application/json")

    file_path = f"dict/{game}/{lang}.json"
    if os.path.exists(file_path):
        return FileResponse(path=file_path, filename=f"{lang}.json", media_type="application/json")

    if game in GENSHIN_DATA_PACKAGES:
        raise HTTPException(
            status_code=404,
            detail="Genshin dictionary package has not been published; run /refresh/genshin",
        )

    if lang in ACCEPTED_LANGUAGES:
        db = SessionLocal()
        try:
            if make_language_dict_json(lang, game, db):
                return FileResponse(path=file_path, filename=f"{lang}.json", media_type="application/json")
        finally:
            db.close()

    raise HTTPException(status_code=400, detail="Invalid request")


def make_language_dict_json(lang: str, game: str, db: Session) -> bool:
    game_id = get_game_id_by_name(game)
    if not game_id:
        return False
    col_attr = crud.get_lang_column(lang)
    if not col_attr:
        return False

    rows = db.query(models.I18nDict.item_id, col_attr).filter_by(game_id=game_id).all()
    if game in GENSHIN_DATA_PACKAGES and not rows:
        return False
    directory = os.path.join("dict", game)
    os.makedirs(directory, exist_ok=True)
    lang_dict = _build_language_dict(lang, {
        item_id: {lang: text}
        for item_id, text in rows
        if text
    })
    file_path = os.path.join(directory, f"{lang}.json")
    _write_json_atomically(file_path, lang_dict)
    return True


def _build_language_dict(lang: str, localization_dict: dict) -> dict:
    text_to_ids = {}
    for item_id, translation in localization_dict.items():
        text = translation.get(lang, "")
        if text:
            text_to_ids.setdefault(text, []).append(item_id)
    return {
        text: _stable_item_id(item_ids)
        for text, item_ids in text_to_ids.items()
    }


def _json_bytes(payload: dict) -> bytes:
    return json.dumps(payload, indent=4, ensure_ascii=False).encode("utf-8")


def _write_bytes_atomically(file_path: str, payload: bytes):
    directory = os.path.dirname(file_path)
    os.makedirs(directory, exist_ok=True)
    temporary_path = None
    try:
        with NamedTemporaryFile(
                mode="wb",
                dir=directory,
                prefix=".dictionary.",
                suffix=".tmp",
                delete=False,
        ) as f:
            temporary_path = f.name
            f.write(payload)
            f.flush()
            os.fsync(f.fileno())
        os.replace(temporary_path, file_path)
    finally:
        if temporary_path and os.path.exists(temporary_path):
            os.remove(temporary_path)


def _write_json_atomically(file_path: str, payload: dict):
    _write_bytes_atomically(file_path, _json_bytes(payload))


def _validate_localization_payload(localization_dict: dict, *, require_name: bool = True) -> None:
    if not isinstance(localization_dict, dict) or not localization_dict:
        raise ValueError("Fetched localization data must be a non-empty object")
    for item_id, translations in localization_dict.items():
        if not isinstance(item_id, int) or item_id <= 0:
            raise ValueError(f"Invalid item ID in fetched localization data: {item_id!r}")
        if not isinstance(translations, dict):
            raise ValueError(f"Invalid translations for item {item_id}")
        if require_name and not any(translations.get(language, "") for language in CORE_LANGUAGES):
            raise ValueError(f"Item {item_id} has no localized name")
        for language in CORE_LANGUAGES:
            text = translations.get(language, "")
            if not isinstance(text, str) or len(text) > 255:
                raise ValueError(f"Invalid {language} text for item {item_id}")


def _filter_unnamed_localization(localization_dict: dict) -> dict:
    return {
        item_id: translations
        for item_id, translations in localization_dict.items()
        if any(translations.get(language, "") for language in CORE_LANGUAGES)
    }


def _retry_cache_operation(operation, *, game_id: int, action: str, attempts: int = 3) -> bool:
    """Retry a Redis cache operation before treating it as unavailable."""
    for attempt in range(attempts):
        try:
            if operation():
                return True
        except Exception as exc:
            logger.warning(
                "Redis %s failed for game %s on attempt %d/%d: %s",
                action,
                game_id,
                attempt + 1,
                attempts,
                exc,
            )
        if attempt + 1 < attempts:
            time.sleep(0.2 * (2**attempt))
    logger.error("Redis %s failed for game %s after %d attempts", action, game_id, attempts)
    return False


def _build_refresh_artifacts(
    game: str,
    language_dicts: dict[str, dict],
    all_dict: dict[str, dict],
    source_metadata: dict | None = None,
    item_count: int | None = None,
    updated_at: str | None = None,
) -> tuple[dict[str, bytes], dict[str, str]]:
    """Build every refresh file in memory before replacing any live file."""
    payloads = {
        **{f"{language}.json": payload for language, payload in language_dicts.items()},
        "all.json": all_dict,
    }
    artifacts = {name: _json_bytes(payload) for name, payload in payloads.items()}
    checksums = {
        name[:-5]: hashlib.md5(payload).hexdigest()
        for name, payload in artifacts.items()
    }
    artifacts["md5.json"] = _json_bytes(checksums)
    if source_metadata is not None:
        artifacts["source.json"] = _json_bytes(source_metadata)
    if item_count is not None:
        artifacts["metadata.json"] = _json_bytes(
            {
                "item_count": item_count,
                "updated_at": updated_at or utc_now_iso(),
            }
        )
    return artifacts, checksums


def _build_virtual_genshinfull_artifacts(db: Session) -> tuple[dict[str, bytes], dict[str, str]]:
    """Build the combined package in memory from the persisted base packages."""
    rows = (
        db.query(models.I18nDict)
        .filter(models.I18nDict.game_id.in_(_game_ids_for_read("genshinfull")))
        .order_by(models.I18nDict.item_id)
        .all()
    )
    required_game_ids = set(_game_ids_for_read("genshinfull"))
    if not rows or {row.game_id for row in rows} != required_game_ids:
        raise LookupError("Genshin base packages have not been published")
    language_dicts = {}
    for language in CORE_LANGUAGES:
        localization = {}
        for row in rows:
            text = getattr(row, f"{language}_text")
            if not text:
                continue
            if row.item_id in localization:
                raise ValueError(f"Duplicate Genshin package item ID {row.item_id}")
            localization[row.item_id] = {language: text}
        language_dicts[language] = _build_language_dict(language, localization)
    return _build_refresh_artifacts(
        "genshinfull",
        language_dicts,
        dict(language_dicts),
    )


def _restore_published_artifacts(
    targets: set[str], backups: dict[str, str | None]
) -> None:
    restored_targets: set[str] = set()
    for target in targets:
        backup = backups.get(target)
        if backup and os.path.exists(backup):
            if os.path.exists(target):
                os.remove(target)
            os.replace(backup, target)
            restored_targets.add(target)
        elif os.path.exists(target):
            os.remove(target)
    for target, backup in backups.items():
        if target not in restored_targets and backup and os.path.exists(backup):
            if os.path.exists(target):
                os.remove(target)
            os.replace(backup, target)


def _publish_artifacts(game: str, artifacts: dict[str, bytes]) -> dict[str, str | None]:
    """Publish one complete dictionary set and return rollback backups."""
    return _publish_artifact_sets({game: artifacts})


def _publish_artifact_sets(
    artifact_sets: dict[str, dict[str, bytes]],
    *,
    remove_games: tuple[str, ...] = (),
) -> dict[str, str | None]:
    """Publish several dictionary sets as one filesystem transaction."""
    transaction_id = uuid.uuid4().hex
    staged: dict[str, str] = {}
    backups: dict[str, str | None] = {}
    published: set[str] = set()
    try:
        for game, artifacts in artifact_sets.items():
            directory = os.path.join("dict", game)
            os.makedirs(directory, exist_ok=True)
            for name, payload in artifacts.items():
                target = os.path.join(directory, name)
                staged_path = os.path.join(directory, f".{transaction_id}.{name}.tmp")
                staged[target] = staged_path
                with open(staged_path, "wb") as stream:
                    stream.write(payload)
                    stream.flush()
                    os.fsync(stream.fileno())

        for game in remove_games:
            directory = os.path.join("dict", game)
            if not os.path.isdir(directory):
                continue
            for name in os.listdir(directory):
                target = os.path.join(directory, name)
                if not os.path.isfile(target):
                    continue
                backup = f"{target}.{transaction_id}.bak"
                shutil.copy2(target, backup)
                backups[target] = backup
                os.remove(target)
                published.add(target)

        for target, staged_path in staged.items():
            backup = f"{target}.{transaction_id}.bak" if os.path.exists(target) else None
            if backup:
                shutil.copy2(target, backup)
            backups[target] = backup
            os.replace(staged_path, target)
            published.add(target)
        return backups
    except Exception:
        _restore_published_artifacts(published, backups)
        raise
    finally:
        for staged_path in staged.values():
            if os.path.exists(staged_path):
                os.remove(staged_path)


def _finalize_artifacts(backups: dict[str, str | None]) -> None:
    for backup in backups.values():
        if backup and os.path.exists(backup):
            try:
                os.remove(backup)
            except OSError:
                logger.exception("Failed to remove refresh backup %s", backup)


# ---------- source metadata ------------------------------------------
@app.get("/source/{game}", tags=["source"])
def source_metadata(game: str):
    if not _is_supported_game(game):
        raise HTTPException(status_code=403, detail="Game not supported")
    file_path = os.path.join("dict", game, "source.json")
    if not os.path.exists(file_path):
        raise HTTPException(status_code=404, detail="Source metadata not found")
    return FileResponse(path=file_path, filename="source.json", media_type="application/json")


# ---------- refresh ---------------------------------------------------
@app.get("/refresh/{game}", tags=["refresh"])
def refresh(
        game: str,
        background_tasks: BackgroundTasks,
        request: Request,
        x_uigf_token: str = Header(None),
):
    if game not in REFRESHABLE_GAMES:
        raise HTTPException(status_code=403, detail="Game name not accepted")
    if not TOKEN:
        raise HTTPException(status_code=503, detail="Refresh token is not configured")
    if x_uigf_token != TOKEN:
        raise HTTPException(status_code=403, detail="Token not accepted")

    redis_client = _admin_redis_client(request)
    logger.info("Received refresh request for %s", game)
    try:
        job = RefreshLogStore(redis_client).create_job(game, request_source="legacy")
    except Exception:
        logger.exception("Failed to create refresh log for legacy request %s", game)
        background_tasks.add_task(force_refresh_local_data, game, redis_client)
    else:
        background_tasks.add_task(
            _run_managed_refresh_job,
            game,
            job["job_id"],
            redis_client,
        )
    return {"status": "Background refresh task added"}


def force_refresh_local_data(game: str, redis_client: redis.Redis):
    local_lock = _refresh_locks.setdefault(game, Lock())
    if not local_lock.acquire(blocking=False):
        logger.warning("Refresh already running for %s", game)
        return {"status": "skipped_locked", "error_summary": "Refresh already running"}

    distributed_lock = None
    distributed_lock_acquired = False
    db = None
    backups = None
    db_committed = False
    package_item_counts: dict[str, int] = {}
    cache_invalidated = False
    try:
        try:
            distributed_lock = redis_client.lock(
                f"uigf:refresh-lock:{game}",
                timeout=int(os.getenv("REFRESH_LOCK_TIMEOUT", "3600")),
                blocking=False,
            )
            if not distributed_lock.acquire(blocking=False):
                logger.warning("Refresh already running on another instance for %s", game)
                return {
                    "status": "skipped_locked",
                    "error_summary": "Refresh already running on another instance",
                }
            distributed_lock_acquired = True
        except Exception as exc:
            logger.warning("Redis refresh lock unavailable for %s: %s", game, exc)

        source_metadata_by_game: dict[str, dict | None] = {}
        legacy_packages_to_remove: tuple[str, ...] = ()
        legacy_game_ids_to_clear: tuple[int, ...] = ()
        if game == "genshin":
            fetched_packages = fetch_genshin_updates()
            missing_packages = set(GENSHIN_ALL_PACKAGES) - set(fetched_packages)
            if missing_packages:
                raise ValueError(
                    "Genshin refresh did not return data for: "
                    + ", ".join(sorted(missing_packages))
                )
            localization_sets = {
                package: fetched_packages[package]
                for package in GENSHIN_DATA_PACKAGES
            }
            localization_sets["genshinfull"] = fetched_packages["genshinfull"]
            legacy_packages_to_remove = ("genshinfull",)
            legacy_game_ids_to_clear = tuple(LEGACY_VIRTUAL_GAME_IDS.values())
        elif game == "starrail":
            result: FetchResult = fetch_starrail_update_with_metadata()
            localization_sets = {game: result.localization_dict}
            source_metadata_by_game[game] = result.source_metadata
        elif game == "zzz":
            localization_sets = {game: fetch_zzz_update()}
        else:
            logger.error("Unsupported game: %s", game)
            return {
                "status": "failed",
                "error_summary": f"Unsupported game: {game}",
            }

        virtual_localization = localization_sets.pop("genshinfull", None)
        artifact_sets: dict[str, dict[str, bytes]] = {}
        checksums_by_game: dict[str, dict[str, str]] = {}
        for package, localization_dict in localization_sets.items():
            if package == "zzz":
                localization_dict = _filter_unnamed_localization(localization_dict)
                localization_sets[package] = localization_dict
            _validate_localization_payload(localization_dict)
            package_item_counts[package] = len(localization_dict)
            logger.info("Fetched %d items for %s", len(localization_dict), package)
            language_dicts = {
                language: _build_language_dict(language, localization_dict)
                for language in CORE_LANGUAGES
            }
            artifacts, checksums = _build_refresh_artifacts(
                package,
                language_dicts,
                dict(language_dicts),
                source_metadata_by_game.get(package),
            )
            artifact_sets[package] = artifacts
            checksums_by_game[package] = checksums

        if virtual_localization is not None:
            _validate_localization_payload(virtual_localization)
            package_item_counts["genshinfull"] = len(virtual_localization)
            virtual_language_dicts = {
                language: _build_language_dict(language, virtual_localization)
                for language in CORE_LANGUAGES
            }
            _virtual_artifacts, virtual_checksums = _build_refresh_artifacts(
                "genshinfull",
                virtual_language_dicts,
                dict(virtual_language_dicts),
            )
            checksums_by_game["genshinfull"] = virtual_checksums

        # Capture the publication timestamp immediately before the atomic artifact swap.
        publish_timestamp = utc_now_iso()
        for package, artifacts in artifact_sets.items():
            artifacts["metadata.json"] = _json_bytes(
                {
                    "item_count": package_item_counts[package],
                    "updated_at": publish_timestamp,
                }
            )

        db = SessionLocal()
        if len(artifact_sets) == 1 and not legacy_packages_to_remove:
            backups = _publish_artifacts(game, artifact_sets[game])
        else:
            backups = _publish_artifact_sets(
                artifact_sets,
                remove_games=legacy_packages_to_remove,
            )
        for game_id in legacy_game_ids_to_clear:
            crud.clear_game_data(db, game_id, commit=False)
        for package, localization_dict in localization_sets.items():
            game_id = game_name_id_map[package]
            crud.clear_game_data(db, game_id, commit=False)
            crud.insert_localization_data(
                db,
                None,
                game_id,
                localization_dict,
                commit=False,
                cache=False,
            )

        # Advance every Redis namespace before committing the replacement rows.
        # If one namespace cannot be invalidated, abort before the database can
        # expose new rows while another worker still reads an old namespace.
        cache_targets = [
            (package, game_name_id_map[package])
            for package in localization_sets
        ]
        cache_targets.extend(
            (f"legacy-{game_id}", game_id)
            for game_id in legacy_game_ids_to_clear
        )
        for package, game_id in cache_targets:
            if package.startswith("legacy-"):
                _clear_translation_cache(game_id)
                cache_operation = partial(crud.purge_game_cache, redis_client, game_id)
                cache_action = "purge"
            else:
                _advance_translation_cache_generation(game_id)
                cache_operation = partial(crud.invalidate_game_cache, redis_client, game_id)
                cache_action = "invalidation"
            if not _retry_cache_operation(
                cache_operation,
                game_id=game_id,
                action=cache_action,
            ):
                raise RuntimeError(f"Redis cache invalidation failed for game {package}")

        db.commit()
        db_committed = True

        # A reader can have loaded the old committed rows after the first
        # generation advance and before this commit. Advance once more so that
        # such a cache fill is rejected after the new rows become visible.
        for package in localization_sets:
            _advance_translation_cache_generation(game_name_id_map[package])

        cache_results = []
        for package, localization_dict in localization_sets.items():
            game_id = game_name_id_map[package]
            package_cache_ready = _retry_cache_operation(
                lambda game_id=game_id, localization_dict=localization_dict: crud.cache_localization_data(
                    redis_client, game_id, localization_dict
                ),
                game_id=game_id,
                action="population",
            )
            if not package_cache_ready:
                logger.warning(
                    "Redis cache population remains incomplete for game %s after refresh",
                    package,
                )
            cache_results.append(package_cache_ready)
            md5_dict_cache[package] = checksums_by_game[package]
        if virtual_localization is not None:
            md5_dict_cache["genshinfull"] = checksums_by_game["genshinfull"]
        cache_invalidated = all(cache_results)
        _finalize_artifacts(backups)
        backups = None
        logger.info("Refresh completed for %s", game)
        total_item_count = (
            package_item_counts.get("genshinfull", sum(package_item_counts.values()))
            if game == "genshin"
            else sum(package_item_counts.values())
        )
        return {
            "status": "succeeded",
            "item_count": total_item_count,
            "package_item_counts": package_item_counts,
            "cache_invalidated": cache_invalidated,
        }
    except Exception:
        if db is not None:
            db.rollback()
        if backups is not None and not db_committed:
            try:
                _restore_published_artifacts(set(backups), backups)
            except Exception:
                logger.exception("Failed to restore previous dictionaries for %s", game)
        logger.exception("Refresh failed for %s", game)
        raise
    finally:
        if db is not None:
            db.close()
        if distributed_lock is not None and distributed_lock_acquired:
            try:
                distributed_lock.release()
            except Exception:
                logger.exception("Failed to release Redis refresh lock for %s", game)
        local_lock.release()

# ---------- checksum --------------------------------------------------
@app.get(
    "/md5/{game}",
    response_description="以文件语言为键、MD5 字符串为值的 JSON 对象。",
    summary="读取字典校验和",
    tags=["checksum"],
)
def get_checksum(
    background_tasks: BackgroundTasks,
    game: str = FastAPIPath(
        description="要读取校验和的数据包名称，例如 zzz 或 genshinfull。",
        examples=["zzz"],
    ),
):
    if not _is_supported_game(game):
        raise HTTPException(status_code=403, detail="Game name not accepted")
    if game == "genshinfull":
        db = SessionLocal()
        try:
            try:
                _artifacts, checksums = _build_virtual_genshinfull_artifacts(db)
            except LookupError as exc:
                raise HTTPException(
                    status_code=404,
                    detail="Genshin package has not been published; run /refresh/genshin",
                ) from exc
        finally:
            db.close()
        return checksums
    if game not in md5_dict_cache:
        background_tasks.add_task(make_checksum, game)
        return {"status": "No checksum yet; generating"}
    return md5_dict_cache[game]


def make_checksum(game: str):
    if game == "genshinfull":
        db = SessionLocal()
        try:
            _artifacts, checksums = _build_virtual_genshinfull_artifacts(db)
        finally:
            db.close()
        md5_dict_cache[game] = checksums
        return True
    if game not in game_name_id_map and game != "all":
        return False

    work_list = [game] if game in game_name_id_map else list(game_name_id_map.keys())
    for g in work_list:
        dict_path = f"dict/{g}"
        os.makedirs(dict_path, exist_ok=True)
        json_files = [
            f for f in os.listdir(dict_path)
            if f.endswith(".json") and f not in {"md5.json", "source.json"}
        ]
        if not json_files:
            logger.warning("No JSON dictionary for %s; skipping checksum", g)
            continue

        checksum = {}
        for jf in json_files:
            with open(os.path.join(dict_path, jf), "rb") as rf:
                checksum[jf[:-5]] = hashlib.md5(rf.read()).hexdigest()

        md5_dict_cache[g] = checksum
        _write_json_atomically(os.path.join(dict_path, "md5.json"), checksum)
    return True


# ---------- debug -----------------------------------------------------
@app.get("/sentry-debug")
async def trigger_error():
    if os.getenv("DEBUG") != "1":
        raise HTTPException(status_code=404, detail="Not found")
    1 / 0  # deliberate ZeroDivisionError to test Sentry


# Keep the static dashboard mount after API routes so /admin/api/* routes win.
if ADMIN_STATIC_DIR.is_dir():
    app.mount(
        "/admin",
        StaticFiles(directory=str(ADMIN_STATIC_DIR), html=True),
        name="admin-dashboard",
    )

if PUBLIC_STATIC_DIR.is_dir():
    app.mount(
        "/public",
        StaticFiles(directory=str(PUBLIC_STATIC_DIR)),
        name="public-assets",
    )


# ---------- startup ---------------------------------------------------
if __name__ == "__main__":
    for gname in game_name_id_map:
        os.makedirs(f"./dict/{gname}", exist_ok=True)
    uvicorn.run(app, host="0.0.0.0", port=8900, proxy_headers=True, forwarded_allow_ips="*")
