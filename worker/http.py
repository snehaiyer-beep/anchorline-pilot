"""HTTP with retry/backoff (429, 5xx) and per-provider call counting for cost telemetry."""
import random
import time
from collections import Counter

import requests

CALLS = Counter()


def req(method, url, provider, retries=4, **kw):
    kw.setdefault("timeout", 20)
    r = None
    for i in range(retries):
        try:
            r = requests.request(method, url, **kw)
        except requests.RequestException:
            r = None
        CALLS[provider] += 1
        if r is not None and r.status_code not in (429, 500, 502, 503, 504):
            return r
        ra = r.headers.get("Retry-After") if r is not None else None
        try:
            wait = float(ra) if ra else 2 ** i + random.random()
        except ValueError:
            wait = 2 ** i
        if i < retries - 1:
            time.sleep(min(wait, 30))
    if r is None:
        raise RuntimeError(f"{provider}: request failed after {retries} tries")
    return r
