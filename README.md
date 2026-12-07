# Shortly: a distributed URL shortener

A Bitly-style URL shortener built as a small distributed system: an nginx round-robin
load balancer in front of separate **shortener** (write) and **redirector** (read)
services, Snowflake IDs whose worker IDs are leased from **ZooKeeper**, **PostgreSQL**
for storage, **Redis** for caching and click counting, and a **cron** worker for expiry
cleanup.

**Live demo:** https://shortly-14ev.onrender.com (free tier: the first request after
15 idle minutes takes about a minute while the service wakes up).

Full design write-up: [docs/SYSTEM_DESIGN.md](docs/SYSTEM_DESIGN.md).

```
client -> nginx (round-robin) -+-> shortener-1/2 --> ZooKeeper (worker IDs)
                               |        |  \--------> PostgreSQL (UNIQUE short_code)
                               |        \-----------> Redis (write-through)
                               \-> redirector-1/2 --> Redis (cache-aside) -> PostgreSQL on miss
                    cleanup (cron) --> delete expired links, flush click counters
```

## Features

| Feature | Where |
|---|---|
| `POST /shorten`, `GET /{code}` | [app/shortener/main.py](app/shortener/main.py), [app/redirector/main.py](app/redirector/main.py) |
| Snowflake 64-bit IDs, thread-safe | [app/core/snowflake.py](app/core/snowflake.py) |
| SHA-256 -> 7 base62 chars, collision retry | [app/core/encoder.py](app/core/encoder.py), [app/shortener/service.py](app/shortener/service.py) |
| ZooKeeper worker-ID leasing (ephemeral znodes) | [app/core/worker_id.py](app/core/worker_id.py) |
| PostgreSQL schema + UNIQUE index on `short_code` | [app/db/schema.sql](app/db/schema.sql) |
| Redis cache-aside, write-through, negative caching | [app/cache/redis_cache.py](app/cache/redis_cache.py) |
| Custom aliases for premium API keys | [app/shortener/service.py](app/shortener/service.py) |
| TTL expiry: 410 on read + cron cleanup | [app/redirector/service.py](app/redirector/service.py), [app/cleanup/jobs.py](app/cleanup/jobs.py) |
| 301 vs 302 per link, click tracking | [app/redirector/main.py](app/redirector/main.py) |
| Round-robin load balancing, rate limiting | [nginx/nginx.conf](nginx/nginx.conf) |

## Run it

Requires Docker.

```bash
cp .env.example .env
docker compose up -d --build
```

Open http://localhost:8080 for the web page, or use the API:

```bash
curl -i -X POST localhost:8080/shorten \
  -H "Content-Type: application/json" \
  -d '{"long_url": "https://example.com/some/long/path", "ttl_seconds": 3600}'

curl -i localhost:8080/<short_code>          # 302, X-Cache: HIT, X-Served-By: redirector-1
```

Create a premium user (prints an API key once) and use a custom alias:

```bash
docker compose exec shortener-1 python -m app.scripts.create_user --name me --premium

curl -X POST localhost:8080/shorten -H "X-API-Key: sk_..." -H "Content-Type: application/json" \
  -d '{"long_url": "https://example.com", "custom_alias": "my-link"}'
```

Interactive API docs: http://localhost:8080/docs

## API

`POST /shorten`

| Field | Type | Notes |
|---|---|---|
| `long_url` | string | required, `http`/`https`, max 2048 chars |
| `custom_alias` | string | premium only (`X-API-Key`), 3-32 of `A-Z a-z 0-9 - _` |
| `ttl_seconds` | int | optional; link answers `410` after it |
| `redirect_type` | 301 or 302 | default 302; 301 is not allowed with a TTL |

Responses: `201` created, `401` bad API key, `403` alias without premium, `409` alias
taken, `422` invalid input, `429` rate limited, `503` no worker ID.

`GET /{code}`: `301`/`302` redirect, `404` unknown, `410` expired. Headers `X-Cache`
(HIT/MISS) and `X-Served-By` (replica name) make caching and load balancing visible.

`GET /api/urls/{code}/stats`: click count (flushed every minute) and pending clicks.

## Tests

```bash
pip install -r requirements.txt pytest
pytest                                   # unit tests: IDs, atomicity, encoding, validation
python scripts/smoke_test.py             # end-to-end against the running stack
python scripts/benchmark.py              # redirect latency, cache HIT vs MISS
```

## Deploy

**Render (free live demo):** [render.yaml](render.yaml) is a Render Blueprint. It creates a
free PostgreSQL database, a free Key Value (Redis) instance and one Docker web service.
Render's free plan gives one container, so [deploy/render/](deploy/render/) runs the app
tier inside it as separate processes under `supervisord`: nginx still round-robins across
two shortener and two redirector processes, ZooKeeper still leases Snowflake worker IDs,
and the cron worker still runs. In Render: New -> Blueprint -> select this repository.

Free-plan limits: the service sleeps after 15 minutes without traffic (the first request
then takes about a minute), and the free database expires after 30 days.

**Any Linux VM (Docker Compose, one container per service):** clone the repo and run
`bash deploy/setup_vm.sh`. It installs Docker, adds swap, opens ports 80/443 and starts
all services.

## Project layout

```
app/
  core/        config, Snowflake, ZooKeeper worker IDs, hashing, validation
  db/          schema.sql, connection pool, repositories (all SQL)
  cache/       Redis cache and click counters
  shortener/   write service: POST /shorten, stats
  redirector/  read service: GET /{code}
  cleanup/     cron jobs: expire links, flush clicks
  scripts/     create_user
nginx/         load balancer config + image
frontend/      static web page
scripts/       smoke test, benchmark
tests/         unit tests
docs/          system design
```
