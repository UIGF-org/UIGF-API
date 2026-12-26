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

- The liveness endpoint is `GET /healthz`.
- A refresh requires the `x-uigf-token` header and runs in the existing background task flow.
- Configure `CORS_ALLOW_ORIGINS` as a comma-separated allowlist. The default wildcard keeps the existing public behavior and disables credentialed CORS.
- Configure database pool settings with `DB_POOL_SIZE`, `DB_MAX_OVERFLOW`, `DB_POOL_TIMEOUT`, `DB_POOL_RECYCLE`, and `DB_CONNECT_TIMEOUT`.

- Configure Redis with `REDIS_MAX_CONNECTIONS`, `REDIS_SOCKET_CONNECT_TIMEOUT`, and `REDIS_SOCKET_TIMEOUT`. Redis cache keys use a per-game generation and old-generation keys are ignored after a refresh.
- The Compose deployment uses a Redis 8 image so persistent volumes created by the previous `redis:latest` deployment remain readable. Back up the Redis volume before changing the Redis major version.

## Live Version
UIGF-API is currently running on [https://api.uigf.org](https://api.uigf.org) and accelerated by [Cloudflare](https://www.cloudflare.com/)

<a href="https://www.cloudflare.com/"><img src="https://uigf.org/CF_logo_stacked_blktype.png"  width="180" height="60"></a>
