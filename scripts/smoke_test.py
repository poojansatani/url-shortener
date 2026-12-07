"""End-to-end check against a running stack (docker compose up).

    python scripts/smoke_test.py [BASE_URL] [PREMIUM_API_KEY]

Uses only the standard library, so it runs anywhere.
"""
import json
import sys
import time
import urllib.error
import urllib.request

BASE = (sys.argv[1] if len(sys.argv) > 1 else "http://localhost:8080").rstrip("/")
API_KEY = sys.argv[2] if len(sys.argv) > 2 else None


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


opener = urllib.request.build_opener(NoRedirect)


def call(method, path, body=None, headers=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method,
                                 headers={"Content-Type": "application/json", **(headers or {})})
    try:
        with opener.open(req, timeout=10) as res:
            return res.status, res.headers, res.read()
    except urllib.error.HTTPError as err:
        return err.code, err.headers, err.read()


def check(label, condition, detail=""):
    print(f"{'PASS' if condition else 'FAIL'}  {label} {detail}")
    if not condition:
        sys.exit(1)


# 1. Shorten + round-robin across shortener-1/2
served = set()
codes = []
for i in range(4):
    status, headers, body = call("POST", "/shorten", {"long_url": f"https://example.com/page/{i}"})
    check(f"POST /shorten #{i}", status == 201, f"-> {status}")
    data = json.loads(body)
    served.add(headers.get("X-Served-By"))
    codes.append(data["short_code"])
    check("  7-char code", len(data["short_code"]) == 7, data["short_code"])
check("round-robin hit both shorteners", served == {"shortener-1", "shortener-2"}, str(served))

# 2. Redirect: first via cache (write-through), redirectors alternate
code = codes[0]
redirectors = set()
for _ in range(4):
    status, headers, _ = call("GET", f"/{code}")
    redirectors.add(headers.get("X-Served-By"))
check("GET /{code} redirects 302", status == 302, headers.get("Location", ""))
check("  served from Redis cache", headers.get("X-Cache") == "HIT")
check("round-robin hit both redirectors", redirectors == {"redirector-1", "redirector-2"}, str(redirectors))

# 3. Unknown code -> 404 (then negative-cached)
status, headers, _ = call("GET", "/zzzzzzz")
check("unknown code -> 404", status == 404)
status, headers, _ = call("GET", "/zzzzzzz")
check("  second miss answered by negative cache", headers.get("X-Cache") == "HIT")

# 4. 301 permanent
status, _, body = call("POST", "/shorten", {"long_url": "https://example.com/forever", "redirect_type": 301})
perm = json.loads(body)["short_code"]
status, headers, _ = call("GET", f"/{perm}")
check("redirect_type=301 -> 301", status == 301)

# 5. TTL: expires after 2 seconds -> 410
status, _, body = call("POST", "/shorten", {"long_url": "https://example.com/soon", "ttl_seconds": 2})
check("shorten with ttl", status == 201)
ttl_code = json.loads(body)["short_code"]
check("  works before expiry", call("GET", f"/{ttl_code}")[0] == 302)
time.sleep(3)
check("  410 Gone after expiry", call("GET", f"/{ttl_code}")[0] == 410)

# 6. 301 + TTL is rejected (browsers would cache past expiry)
status, _, _ = call("POST", "/shorten", {"long_url": "https://example.com/x", "ttl_seconds": 60, "redirect_type": 301})
check("301 with ttl rejected", status == 422)

# 7. Custom alias needs premium
status, _, _ = call("POST", "/shorten", {"long_url": "https://example.com/x", "custom_alias": "no-key"})
check("alias without API key -> 403", status == 403)
if API_KEY:
    alias = f"demo-{int(time.time())}"
    status, _, body = call("POST", "/shorten", {"long_url": "https://example.com/alias", "custom_alias": alias},
                           {"X-API-Key": API_KEY})
    check("premium alias created", status == 201, alias)
    check("  alias redirects", call("GET", f"/{alias}")[0] == 302)
    status, _, _ = call("POST", "/shorten", {"long_url": "https://example.com/y", "custom_alias": alias},
                        {"X-API-Key": API_KEY})
    check("  duplicate alias -> 409", status == 409)

# 8. Bad input
check("invalid URL -> 422", call("POST", "/shorten", {"long_url": "not a url"})[0] == 422)

# 9. Stats
status, _, body = call("GET", f"/api/urls/{code}/stats")
stats = json.loads(body)
check("stats endpoint", status == 200, f"clicks={stats['click_count']} pending={stats['pending_clicks']}")

print("\nAll checks passed.")
