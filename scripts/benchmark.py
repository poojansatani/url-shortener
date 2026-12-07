"""Measure redirect latency with the Redis cache (HIT) vs straight from PostgreSQL (MISS).

    python scripts/benchmark.py [BASE_URL] [N]

For MISS samples the script deletes the cache key first (via `docker compose exec redis`),
so run it from the repository folder on the machine that runs the stack.
"""
import json
import statistics
import subprocess
import sys
import time
import urllib.error
import urllib.request

BASE = (sys.argv[1] if len(sys.argv) > 1 else "http://localhost:8080").rstrip("/")
N = int(sys.argv[2]) if len(sys.argv) > 2 else 200


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


opener = urllib.request.build_opener(NoRedirect)


def timed_get(path: str) -> tuple[float, str]:
    start = time.perf_counter()
    try:
        opener.open(BASE + path, timeout=10)
    except urllib.error.HTTPError as err:
        cache = err.headers.get("X-Cache")
    else:
        cache = "?"
    return (time.perf_counter() - start) * 1000, cache


def evict(codes: list[str]) -> None:
    subprocess.run(["docker", "compose", "exec", "-T", "redis", "redis-cli", "DEL",
                    *[f"url:{c}" for c in codes]], check=True, capture_output=True)


def main() -> None:
    codes = []
    for i in range(N):
        req = urllib.request.Request(BASE + "/shorten", method="POST",
                                     data=json.dumps({"long_url": f"https://example.com/bench/{i}"}).encode(),
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req) as res:
            codes.append(json.loads(res.read())["short_code"])
        time.sleep(0.21)  # stay under the nginx rate limit on /shorten (5 req/s)

    for code in codes[:20]:  # warm up connections
        timed_get(f"/{code}")

    evict(codes)
    miss = [timed_get(f"/{c}") for c in codes]
    hit = [timed_get(f"/{c}") for c in codes]

    for label, samples in (("cache MISS (PostgreSQL)", miss), ("cache HIT  (Redis)     ", hit)):
        ms = sorted(s[0] for s in samples)
        caches = {s[1] for s in samples}
        print(f"{label}: p50 {statistics.median(ms):6.2f} ms   "
              f"p95 {ms[int(len(ms) * 0.95) - 1]:6.2f} ms   n={len(ms)}  X-Cache={caches}")


if __name__ == "__main__":
    main()
