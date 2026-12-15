"""Trading 212 API client — stdlib only, rate-limit aware, never logs secrets.

Auth: HTTP Basic, username=API key, password=*** from the credentials file.
Pitfall (from trading212-api skill): never inline secrets in shell commands;
this module reads ~/.hermes/credentials/t212-api.md at call time.
"""
import base64
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request


class T212Error(Exception):
    pass


class T212AuthError(T212Error):
    """401 on every request — key pair invalid/regenerated/IP-restricted."""


class T212RateLimited(T212Error):
    pass


def load_credentials(creds_file: str) -> tuple[str, str]:
    with open(creds_file) as f:
        txt = f.read()
    key = re.search(r"API key:\s*(\S+)", txt)
    sec = re.search(r"API secret:\s*(\S+)", txt)
    if not key or not sec:
        raise T212Error(f"could not parse key/secret from {creds_file}")
    return key.group(1).strip(), sec.group(1).strip()


class T212Client:
    def __init__(self, base_url: str, creds_file: str, rate_limits: dict | None = None):
        key, pw = load_credentials(creds_file)
        pair = key + ":" + pw
        self._hdr = "Basic " + base64.b64encode(pair.encode()).decode()
        self.base_url = base_url.rstrip("/")
        self.rl = rate_limits or {}
        self._last_call: dict[str, float] = {}
        self.backoff_base = float(self.rl.get("backoff_base", 2.5))
        self.max_retries = int(self.rl.get("max_retries", 4))

    # -- low level ---------------------------------------------------------
    def _endpoint_class(self, path: str) -> str:
        p = path.split("?")[0]
        if "/history/" in p:
            return "history"
        if "/pies" in p:
            return "pies"
        if "/positions" in p:
            return "positions"
        return "summary"

    def _pace(self, path: str) -> None:
        cls = self._endpoint_class(path)
        min_iv = float(self.rl.get(f"{cls}_min_interval", 1.0))
        last = self._last_call.get(cls, 0.0)
        wait = min_iv - (time.monotonic() - last)
        if wait > 0:
            time.sleep(wait)
        self._last_call[cls] = time.monotonic()

    def get(self, path: str) -> object:
        """GET with pacing + 429/5xx backoff. Returns parsed JSON."""
        url = path if path.startswith("http") else self.base_url + path
        last_exc: Exception | None = None
        for attempt in range(1, self.max_retries + 1):
            self._pace(path)
            req = urllib.request.Request(
                url,
                headers={"Authorization": self._hdr, "Accept": "application/json",
                         "User-Agent": "curl/8.5.0"},
            )
            try:
                with urllib.request.urlopen(req, timeout=25) as r:
                    return json.loads(r.read().decode())
            except urllib.error.HTTPError as e:
                if e.code == 401:
                    raise T212AuthError(
                        "T212 API returned 401 — key pair invalid (regenerated/revoked?) "
                        "or IP-restricted. Update ~/.hermes/credentials/t212-api.md"
                    ) from None
                if e.code == 429:
                    last_exc = T212RateLimited(f"429 on {path}")
                    sleep_s = self.backoff_base * attempt
                elif 500 <= e.code < 600:
                    last_exc = T212Error(f"{e.code} on {path}")
                    sleep_s = self.backoff_base * attempt
                else:
                    raise T212Error(f"HTTP {e.code} on {path}: {e.read().decode()[:200]}") from None
            except (urllib.error.URLError, TimeoutError) as e:
                last_exc = T212Error(f"network error on {path}: {e}")
                sleep_s = self.backoff_base * attempt
            except ValueError as e:  # malformed/HTML error body — retryable, not a crash
                last_exc = T212Error(f"bad JSON on {path}: {e}")
                sleep_s = self.backoff_base * attempt
            if attempt < self.max_retries:
                time.sleep(sleep_s)
        raise last_exc or T212Error(f"failed: {path}")

    def paginate(self, path: str, max_pages: int = 40) -> list:
        """Follow nextPagePath verbatim until null (cursor pagination)."""
        items: list = []
        cur: str | None = path
        pages = 0
        while cur and pages < max_pages:
            body = self.get(cur)
            pages += 1
            if isinstance(body, dict):
                items.extend(body.get("items") or [])
                nxt = body.get("nextPagePath")
                # nextPagePath is e.g. /api/v0/equity/pies?limit=50&cursor=...
                cur = nxt.replace("/api/v0", self.base_url) if nxt and nxt.startswith("/api/v0") else nxt
            elif isinstance(body, list):
                items.extend(body)
                cur = None
            else:
                cur = None
        return items

    # -- high level --------------------------------------------------------
    def summary(self) -> dict:
        return self.get("/equity/account/summary")

    def positions(self) -> list:
        return self.paginate("/equity/positions?limit=50")

    def pies_list(self) -> list:
        return self.paginate("/equity/pies?limit=50")

    def pie_detail(self, pie_id: int) -> dict:
        return self.get(f"/equity/pies/{pie_id}")

    def orders(self, max_items: int = 500) -> list:
        items = self.paginate("/equity/history/orders?limit=50")
        return items[:max_items]