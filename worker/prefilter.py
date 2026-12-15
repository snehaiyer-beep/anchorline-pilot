"""Deterministic pre-filters: noise/catalyst keywords and URL liveness. Nothing here touches the LLM."""
import re

from .config import env
from .http import req

NOISE = re.compile(r"\b(motley fool|zacks|should you buy|stocks? to (buy|watch|sell)|here'?s why|"
                   r"prediction|horoscope|top \d+|best (stocks|etfs?)|how to|what to know|opinion|"
                   r"sponsored|webinar|class action|law firm|investigation (on behalf|of))\b", re.I)
STRONG = re.compile(r"\b(acqui(re|res|red|sition)|buyout|takeover|merger|tender offer|fda (approv|clear)|"
                    r"approval|beats?|raises? (guidance|outlook|forecast)|record (revenue|earnings|sales)|"
                    r"contract (award|win)|awarded|upgrade[sd]?|initiates? .*buy|partnership|"
                    r"buyback|repurchase|special dividend|breakthrough|"
                    r"misses?|cuts? (guidance|outlook|forecast)|downgrade[sd]?|recall|investigation|"
                    r"bankruptcy|delist|guidance|earnings|results|item 2\.02|item 1\.01|item 2\.01)\b", re.I)


def catalyst_score(headline, summary=""):
    text = f"{headline} {summary}"
    if NOISE.search(headline):
        return 0
    return min(3, len(set(m.group(0).lower() for m in STRONG.finditer(text))))


BROWSER_UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/124 Safari/537.36"


def check_url(url):
    """Return HTTP status after redirects (0 = unreachable). 403/429 from news sites are treated
    as 'opens for humans' by the caller; 404/410/5xx/0 are rejected."""
    ua = env("SEC_USER_AGENT", BROWSER_UA) if "sec.gov" in url else BROWSER_UA
    try:
        r = req("GET", url, "urlcheck", retries=2, headers={"User-Agent": ua}, allow_redirects=True,
                stream=True, timeout=12)
        code = r.status_code
        r.close()
        return code
    except Exception:
        return 0


def url_ok(status):
    return 200 <= status < 400 or status in (401, 403, 429, 999)
