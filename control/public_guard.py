"""Lock for requests that reach the control API through a public tunnel (cloudflared, ngrok, ...).

CORS only stops other websites' pages inside a browser; anyone with the tunnel URL can still call the API
with curl. So a request that came through a tunnel (it carries a proxy header such as Cf-Connecting-Ip or
X-Forwarded-For, which the laptop, compose services and the Tailscale workers never send) may only:
  - load the console's static files (/, /ui/...), which hold no data, and
  - call the console's own routes, with the header  x-vc-token: <VC_PUBLIC_TOKEN>.
Everything else through a tunnel is refused: worker routes (/tasks/.../done), POST /jobs, POST /events,
/metrics, /workers, /docs. VC_PUBLIC_TOKEN unset or empty = every data route through a tunnel is refused.
Direct requests (no proxy header) are not affected at all.
"""
import hmac
import re
from typing import Optional

TUNNEL_HEADERS = ("cf-connecting-ip", "cf-ray", "x-forwarded-for", "forwarded")

STATIC = re.compile(r"^/(ui(/.*)?)?$")              # "/", "/ui", "/ui/...": no data in them
CONSOLE = [                                          # (method, path) the console itself calls
    ("GET", re.compile(r"^/api/[a-z]+(/[^/]+/tasks)?$")),   # overview, jobs, jobs/{id}/tasks, events, economics
    ("POST", re.compile(r"^/api/demo/(submit|bank)$")),
    ("GET", re.compile(r"^/jobs/[^/]+/receipt$")),
    ("POST", re.compile(r"^/jobs/[^/]+/cancel$")),
    ("POST", re.compile(r"^/admin/mode/[a-z]+$")),          # scheduler switch (operational scenario 2)
]


def via_tunnel(headers) -> bool:
    return any(h in headers for h in TUNNEL_HEADERS)


def decide(method: str, path: str, headers, token: Optional[str]) -> Optional[tuple]:
    """None = let the request through; otherwise (status, detail) to refuse it with."""
    if method == "OPTIONS" or not via_tunnel(headers):
        return None
    if method in ("GET", "HEAD") and STATIC.match(path):
        return None
    if not any(method == m and rx.match(path) for m, rx in CONSOLE):
        return (403, "not available through the public link")
    if not token:
        return (403, "public access is off (VC_PUBLIC_TOKEN is not set on the control plane)")
    if not hmac.compare_digest(headers.get("x-vc-token", "").encode(), token.encode()):
        return (401, "missing or wrong access token (open the console with ?token=...)")
    return None
