# System Design: Distributed URL Shortener

This document explains every design decision in the repository, from the block diagram
down to bit layouts, and how the same design stretches to 100 million daily active users.

## 1. Requirements

**Functional**
- `POST /shorten` turns a long URL into a short one.
- `GET /{shortUrl}` redirects to the original URL.
- Premium users (API key) can choose a custom alias, e.g. `/my-link`.
- Links can expire (TTL); expired links return `410 Gone` and are cleaned up by a cron job.
- Each link chooses `301` (permanent) or `302` (temporary, tracked) redirects.

**Non-functional**
- Highly available, horizontally scalable, low-latency redirects.
- Short codes must be unique and should not be guessable.
- Reads far outnumber writes (assume 100:1).

## 2. Capacity estimate (100M DAU)

| Quantity | Assumption | Result |
|---|---|---|
| New links | 100M DAU x 0.1 links/user/day | 10M/day = ~116 writes/s (peak x5 = ~600/s) |
| Redirects | 100:1 read/write | 1B/day = ~11.6K reads/s (peak ~58K/s) |
| Storage | 10M/day x 365 x 5 years x ~500 B/row | ~18B rows, ~9 TB |
| Code space | 62^7 | ~3.5 trillion codes, ~190x the 5-year need |
| Cache | 20% of daily-read links are hot, ~500 B each | 200M x 500 B = ~100 GB of Redis (sharded) |

Seven base62 characters are enough; six (62^6 = ~57B) would also fit 5 years but leaves
little headroom and raises collision odds.

## 3. High-level design (block diagram)

```
                               +--------------------+
   Browser / API client ------>|  Load balancer     |  nginx, round-robin
                               |  (nginx)           |  + rate limit on /shorten
                               +---------+----------+
                 POST /shorten |                    | GET /{code}
                 /api/*        v                    v
          +--------------------------+    +---------------------------+
          | Shortener service x N    |    | Redirector service x M    |
          | ("encode" servers)       |    | ("decode" servers)        |
          | FastAPI                  |    | FastAPI                   |
          |  - validate URL / alias  |    |  1. Redis GET url:<code>  |
          |  - Snowflake ID          |    |  2. on miss: PostgreSQL   |
          |  - SHA-256 -> base62[:7] |    |     then fill Redis       |
          |  - INSERT, retry on dup  |    |  3. 301/302, INCR clicks  |
          |  - write-through cache   |    |                           |
          +----+-------------+-------+    +------+-------------+------+
               |             |                   |             |
   lease worker|        write|              read |   cache/clicks|
          id   v             v                   v             v
     +-----------+   +---------------------+   +-----------------------+
     | ZooKeeper |   | PostgreSQL          |<--| Redis                 |
     | ephemeral |   | urls(short_code     |   | url:<code>  (TTL)     |
     | znodes    |   |   UNIQUE index)     |   | clicks:<code>         |
     +-----------+   +----------^----------+   +-----------^-----------+
                                |                          |
                         +------+--------------------------+------+
                         | Cleanup service (cron)                 |
                         | */5 * * * *  delete expired links      |
                         | * * * * *    flush click counters      |
                         +----------------------------------------+
```

The repository runs exactly this picture with Docker Compose: one nginx, two shortener
replicas, two redirector replicas, one cleanup worker, PostgreSQL, Redis and ZooKeeper.

### Request flow: shorten

1. The client sends `POST /shorten {"long_url": ...}`.
2. nginx forwards it to the next shortener replica in round-robin order.
3. The shortener validates the URL (http/https only, length, not pointing at itself).
4. It takes a Snowflake ID, hashes it, and keeps 7 base62 characters as the code.
5. It inserts the row. If the UNIQUE index rejects the code (a collision), it takes a new
   Snowflake ID and tries again (up to 5 times).
6. It writes the mapping to Redis right away (write-through), because new links are
   usually clicked within seconds.
7. It returns `201` with the short URL; the `X-Served-By` header shows which replica served it.

### Request flow: redirect

1. The client sends `GET /aB3xY9z`.
2. nginx forwards it to the next redirector replica.
3. The redirector reads `url:aB3xY9z` from Redis. On a hit, no database work happens.
4. On a miss, it reads PostgreSQL through the `short_code` index, stores the result in Redis
   (TTL = min(24 h, time until the link expires)), or stores a short "not found" marker.
5. It checks expiry (an expired link answers `410` even before the cron job deletes it).
6. It answers `301` or `302`, adds `X-Cache: HIT|MISS`, and increments `clicks:<code>` in
   Redis after the response is sent.

## 4. Why separate shortener and redirector servers

Writes and reads have different load, latency targets and dependencies:

| | Shortener (write, "encode") | Redirector (read, "decode") |
|---|---|---|
| Traffic | ~600/s at peak | ~58K/s at peak |
| Needs ZooKeeper | yes (worker ID) | no |
| Hot path | DB insert | Redis GET |
| Scale | a few replicas | many replicas |

Splitting them lets each scale on its own, keeps a write outage from taking down
redirects, and keeps the redirector image small and stateless.

## 5. ID generation: Snowflake + hash

### 5.1 Snowflake (64-bit, `app/core/snowflake.py`)

```
| 0 | 41 bits: ms since 2024-01-01 | 10 bits: worker ID | 12 bits: sequence |
```

- 41 bits of milliseconds last ~69 years.
- 10 bits allow 1024 concurrent generator processes.
- 12 bits allow 4096 IDs per millisecond per process (4M/s per process).

**Atomicity.** Inside one process, a `threading.Lock` wraps "read clock, bump sequence,
build ID", so two concurrent requests can never get the same `(ms, sequence)`. Across
processes, uniqueness comes from the worker ID, which ZooKeeper guarantees no two live
processes share. If 4096 IDs are used in one millisecond the generator waits for the
next one. If the clock moves backwards by more than 5 ms it refuses to issue IDs instead
of risking duplicates.

The unit test `test_id_generation_is_atomic_across_threads` runs 8 threads x 5,000 IDs
and checks that all 40,000 are distinct.

### 5.2 Hash to 7 characters (`app/core/encoder.py`)

```
code = base62( first_8_bytes(SHA-256(snowflake_id)) mod 62^7 ), padded to 7 chars
```

Why not just base62 the Snowflake ID?
- base62 of a 64-bit number is 11 characters, too long.
- Consecutive IDs give consecutive codes, so anyone could enumerate everyone's links.

Hashing makes codes short and unpredictable.

### 5.3 Collisions are possible, so they are handled

Truncating a hash cannot guarantee uniqueness. With 62^7 = ~3.5 trillion codes, the
birthday bound gives a 50% chance of at least one collision after ~2.2 million links
(and with 7 hex characters, after only ~19 thousand). So:

1. `short_code` has a UNIQUE index, so a duplicate insert fails atomically in the database.
2. The shortener catches that error, takes a new Snowflake ID (which hashes to a different
   code), and retries.

At 10M links/day the chance that a single insert collides stays tiny (rows / 3.5T), so
retries are rare and cheap. The unique index is the real guarantee; the hash only makes
collisions unlikely.

## 6. ZooKeeper worker-node configuration (`app/core/worker_id.py`)

Snowflake needs every running generator to have a different worker ID. Hard-coding IDs
breaks as soon as replicas are added, removed or restarted automatically. ZooKeeper
hands them out instead:

```
/url-shortener
  /worker-ids
    /0   ephemeral, data = "shortener-1:7"
    /1   ephemeral, data = "shortener-2:7"
```

**Leasing.** On startup each shortener process tries `create /worker-ids/0`, then `/1`,
and so on. ZooKeeper creates are atomic: exactly one process succeeds for each number,
and the rest get `NodeExistsError` and try the next one. The first success is the
process's worker ID.

**Ephemeral nodes.** The znode lives only as long as the process's ZooKeeper session.
If a replica crashes, its session times out (10 s) and ZooKeeper deletes the node, so
the ID is free for the next replica. No manual cleanup is needed.

**Why not ephemeral *sequential* nodes with `seq % 1024`?** Sequence numbers keep
growing, so after 1024 restarts a new process could get `1029 % 1024 = 5` while the old
holder of 5 is still alive. Claiming the lowest free slot never collides.

**Session loss (network partition).** If a process loses its ZooKeeper connection:
- `SUSPENDED`: it pauses ID generation (the node may be about to vanish).
- `CONNECTED` again within the session timeout: the node still exists, so it resumes
  with the same ID.
- `LOST`: the node is gone and another process may own that ID now, so the process
  leases a new one before issuing any more IDs.

While paused, `POST /shorten` returns `503` and `/api/health` reports `no-worker-id`, so
the load balancer stops sending it traffic. Correctness wins over availability for a
single replica, while the other replicas keep serving.

**Production setup.** Run a 3- or 5-node ZooKeeper ensemble (it tolerates 1 or 2
failures), set `ZOOKEEPER_HOSTS=zk1:2181,zk2:2181,zk3:2181`, and keep the session
timeout above the longest expected garbage-collection or network pause.

## 7. Database (PostgreSQL, `app/db/schema.sql`)

```sql
urls(
  id            BIGINT PRIMARY KEY,         -- Snowflake ID
  short_code    VARCHAR(32) NOT NULL,       -- UNIQUE index: every redirect looks up by it
  long_url      TEXT NOT NULL,
  user_id       BIGINT REFERENCES users,
  is_custom     BOOLEAN,
  redirect_type SMALLINT CHECK (301 or 302),
  click_count   BIGINT,
  created_at    TIMESTAMPTZ,
  expires_at    TIMESTAMPTZ                  -- partial index WHERE expires_at IS NOT NULL
)
users(id, name, api_key_hash, is_premium)  -- API keys stored as SHA-256 only
```

- **`idx_urls_short_code` (UNIQUE B-tree)** turns every redirect lookup into an index scan,
  O(log n), and enforces uniqueness for both generated codes and custom aliases.
- **`idx_urls_expires_at` (partial)** indexes only rows that can expire, so the cleanup
  query stays fast no matter how many permanent links exist.

**Why relational?** The data is a simple key-value mapping, but PostgreSQL gives the
atomic uniqueness check that collision handling relies on, transactions, and a mature
replication story. At much larger scale the same schema can be sharded by `short_code`
(hash-based) or moved to a wide-column store such as Cassandra, keeping a unique-check
step.

**Scaling path:** PgBouncer for connection pooling, read replicas behind the redirectors
for cache misses, then hash-sharding by `short_code`.

## 8. Caching (Redis, `app/cache/redis_cache.py`)

- **Cache-aside on reads:** Redis first, PostgreSQL on a miss, then fill Redis.
- **Write-through on create:** new links are cached immediately.
- **TTL:** `min(24 h, time until the link expires)`, so the cache never serves an
  expired link longer than necessary.
- **Negative caching:** unknown codes are cached as "not found" for 60 s, so scans for
  random codes cannot hammer the database (cache penetration). A new link overwrites
  the marker immediately.
- **Eviction:** `maxmemory-policy volatile-lru` evicts only keys with a TTL (the URL
  cache). Click counters have no TTL, so they are never lost to eviction.

**Latency.** A cache hit skips the database round trip entirely. Run
`python scripts/benchmark.py` against the stack to measure cache-hit and cache-miss
redirect latency on your own machine; the numbers it prints are the ones to quote.

## 9. 301 vs 302 redirects

| | 301 Moved Permanently | 302 Found (temporary) |
|---|---|---|
| Browser caches it | Yes, effectively forever | No |
| Later clicks reach our servers | No | Yes, every click |
| Click analytics | Only the first click | Every click |
| Expiry / editing the target | Cannot take effect for users who cached it | Works |
| Server load | Lowest | Higher |
| SEO | Passes link equity to the target | Keeps it on the short URL |

**Rule used here:** default to `302`, because analytics and expiry are core features.
Allow `301` for permanent links where the owner cares more about speed and SEO than
counting clicks. A `301` link with a TTL is rejected (`422`), since browsers would keep
redirecting after it expired. Responses also set `Cache-Control` to match.

## 10. Expiry and the cron job (`app/cleanup/jobs.py`)

Expiry has two layers:
1. **Lazy:** the redirector checks `expires_at` on every request and answers `410 Gone`.
2. **Active:** a cron job (`*/5 * * * *`) deletes expired rows in batches of 1,000 with
   `FOR UPDATE SKIP LOCKED`, and removes their cache entries.

The same worker flushes click counters every minute: it takes each `clicks:<code>`
counter with `GETDEL` (atomic, so no click is lost or counted twice) and adds them to
PostgreSQL in one `UPDATE ... FROM unnest(...)` statement. Counting in Redis turns
1B row updates/day into a few thousand batched writes per minute.

Both jobs first take a PostgreSQL advisory lock, so running several cleanup replicas for
availability never makes them do the same work twice. In Kubernetes the same code can
run as a `CronJob` instead.

## 11. Load balancing to 100M DAU

nginx distributes requests round-robin across replicas (`upstream` blocks) and skips a
replica that fails 3 times for 10 s. All app servers are stateless, so capacity grows by
adding replicas:

- ~58K redirects/s at peak; one async FastAPI replica serving cache hits handles a few
  thousand requests/s, so ~20-40 redirector replicas across regions, plus headroom.
- Redis Cluster for ~100 GB of hot links, with replicas for failover.
- Multiple nginx/L4 load balancers behind DNS (or a cloud load balancer), with a CDN or
  edge cache in front for `301` links.
- PostgreSQL: primary + read replicas, then sharding as storage approaches tens of TB.

## 12. Security and abuse

- `limit_req` in nginx: 5 new links/s per IP (burst 20) on `/shorten`.
- Only `http`/`https` targets; links to the shortener itself are refused (no loops).
- API keys are stored as SHA-256 hashes; the plain key is shown once at creation.
- Custom aliases are checked against a reserved list (`api`, `shorten`, `health`, ...).

## 13. Interview checklist

- Why 7 characters? 62^7 = 3.5T vs ~18B links in 5 years.
- Why hash a Snowflake ID? Short, unguessable codes; Snowflake keeps inputs unique.
- How are collisions handled? UNIQUE index + retry with a new ID.
- How do servers get unique worker IDs? ZooKeeper ephemeral znodes, lowest free slot.
- What if ZooKeeper is unreachable? Stop issuing IDs on that replica; others continue.
- Why Redis? Redirects are read-heavy and a cache hit skips the database.
- Cache consistency? Write-through on create, TTL bounded by expiry, delete on cleanup.
- 301 or 302? 302 by default for analytics and expiry; 301 for permanent, untracked links.
- How do expired links disappear? Lazy 410 on read + cron batch delete.
