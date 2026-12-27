# UIGF-API
Translation API for UIGF-Org, to provide fundamental i18n data for software using UIGF/SRGF standard.

## How to Deploy
- Install [Docker](https://docs.docker.com/engine/install/)
- Modify image name and version in `build.sh` and run it to build docker image
  - You may use `Dockerfile-alpine` instead of `Dockerfile` if you have a more limited disk space
- Create a new database and initial it with `uigf_dict.sql`
- For an existing database, apply `migrations/001_align_i18n_dict.sql` before deploying the optimized image. Keep the rollback script available for recovery.
- Modify database, network port and App settings in `run.sh`
- Run `run.sh` to start the container

## Operations

- The public homepage is available at `/`. It shows the current item counts and successful publication times for the `genshin`, `ugc`, `starrail`, and `zzz` packages, and includes common API examples.
- `GET /stats` returns the shared package statistics used by the public homepage and the maintenance dashboard. Packages without historical metadata return a null `updated_at` until their next successful refresh.
- The liveness endpoint is `GET /healthz`.
- A refresh requires the `x-uigf-token` header and runs in the existing background task flow.
- The maintenance dashboard is available at `/admin/` when the service is placed behind Cloudflare Zero Trust. It provides refresh controls for Genshin, Star Rail, and Zenless Zone Zero, plus filtered refresh logs. The Genshin refresh updates the two persisted Genshin packages in one job.
- Dashboard refreshes use the `/admin/api` routes and return a `job_id`. The dashboard routes rely on the external Zero Trust boundary. The existing `/refresh/{game}` route continues to require `x-uigf-token` for AstrBot and other API clients.
- The dashboard API exposes `POST /admin/api/refresh/{game}`, `GET /admin/api/refresh/{job_id}`, and `GET /admin/api/refresh/logs`. Logs can be filtered by game, status, and time range.
- Refresh logs are stored in Redis with structured job state and are removed after `REFRESH_LOG_RETENTION_DAYS` days. The default is 15 days. Cleanup runs every `REFRESH_LOG_CLEANUP_INTERVAL_SECONDS` seconds, which defaults to one hour.
- `REFRESH_JOB_STALE_SECONDS` controls when an active job with no heartbeat is marked interrupted. It defaults to twice `REFRESH_LOCK_TIMEOUT`, or two hours with the default lock timeout.
- An interrupted worker is recorded as an unknown outcome. Verify the published dictionaries and translation cache before retrying that game.
- Keep the FastAPI origin private. Apply the Cloudflare Zero Trust Access policy to both `/admin/` and `/admin/api/*`, and verify that the origin cannot be reached directly by untrusted clients. The admin routes intentionally do not implement a second login system.
- Configure `CORS_ALLOW_ORIGINS` as a comma-separated allowlist. The default wildcard keeps the existing public behavior and disables credentialed CORS.
- Configure database pool settings with `DB_POOL_SIZE`, `DB_MAX_OVERFLOW`, `DB_POOL_TIMEOUT`, `DB_POOL_RECYCLE`, and `DB_CONNECT_TIMEOUT`.

- Configure Redis with `REDIS_MAX_CONNECTIONS`, `REDIS_SOCKET_CONNECT_TIMEOUT`, and `REDIS_SOCKET_TIMEOUT`. Redis cache keys use a per-game generation and old-generation keys are ignored after a refresh.
- The Compose deployment uses a Redis 8 image so persistent volumes created by the previous `redis:latest` deployment remain readable. Back up the Redis volume before changing the Redis major version.
- Star Rail refreshes use the public [Dimbreath TurnBasedGameData](https://gitlab.com/Dimbreath/turnbasedgamedata) source. The refresh validates IDs, name hashes, localized text, and the source commit before publishing a new dictionary set. If fetching, validation, database insertion, or publication fails, the previous dictionary set is restored.
- Star Rail source metadata is available at `GET /source/starrail`. It records the upstream commit, fetched time, item count, languages, and the exact source files used. `STARRAIL_FETCH_WORKERS` controls bounded TextMap download parallelism and defaults to `4`.

## Genshin data packages

The translation, identify, dictionary, and checksum endpoints accept these Genshin package IDs:

- `genshin` (`game_id=1`) contains Genshin Impact characters and weapons from `Avatar/*` and `Weapon.json`.
- `ugc` (`game_id=4`) contains Thousand Stars Encounter entries from `BeyondItem.json`.
- `genshinfull` is a virtual package that combines `genshin` and `ugc` at request time.

The existing `game_id` values for `genshin`, `starrail`, and `zzz` remain unchanged. Only `game_id=1` and `game_id=4` store Genshin data. `ugc` and `genshinfull` are read-only package IDs. Use `/refresh/genshin` to fetch the source ZIP once and update the two persisted packages. The refresh endpoint does not accept `ugc` or `genshinfull` as independent refresh targets.

After deploying the package split, run one controlled `/refresh/genshin` request. This rebuilds `game_id=1` without UGC entries, rebuilds `game_id=4` with UGC entries, and removes any legacy `game_id=5` rows or `dict/genshinfull` files.
Before that refresh, package dictionary requests return `404` instead of creating empty dictionary files.

## Live Version
UIGF-API is currently running on [https://api.uigf.org](https://api.uigf.org) and accelerated by [Cloudflare](https://www.cloudflare.com/)

<a href="https://www.cloudflare.com/"><img src="https://uigf.org/CF_logo_stacked_blktype.png"  width="180" height="60"></a>
