"""Ingestion from Alpaca News, Finnhub and SEC EDGAR (8-K). Returns normalised article dicts."""
import hashlib
import re
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone

from .config import env
from .http import req

# 8-K item numbers worth following (results, material agreements, M&A, exec change, Reg FD/other events)
EDGAR_ITEMS = {"1.01": "material agreement", "1.02": "agreement terminated", "2.01": "acquisition/disposal",
               "2.02": "earnings results", "5.02": "executive change", "7.01": "Reg FD", "8.01": "other event"}


def norm_hash(headline, ticker):
    h = re.sub(r"[^a-z0-9 ]", "", (headline or "").lower())
    h = " ".join(h.split()[:14])  # first 14 words: catches syndicated copies with tweaked tails
    return hashlib.sha1(f"{ticker}|{h}".encode()).hexdigest()


def _clean(s, n):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", s or "")).strip()[:n]


def alpaca_news(alp, since_iso):
    out = []
    for n in alp.news(since_iso):
        syms = n.get("symbols") or []
        if not 1 <= len(syms) <= 2 or not n.get("url"):
            continue  # skip market-wide / multi-ticker roundups
        out.append({"source": f"alpaca:{(n.get('source') or 'unknown').lower()}", "ticker": syms[0],
                    "headline": n["headline"], "summary": _clean(n.get("summary"), 400), "url": n["url"],
                    "published_at": n.get("created_at")})
    return out


def finnhub_news():
    key = env("FINNHUB_API_KEY")
    if not key:
        return []
    out = []
    for cat in ("general", "merger"):
        r = req("GET", "https://finnhub.io/api/v1/news", "finnhub", params={"category": cat, "token": key})
        if r.status_code != 200:
            continue
        for n in r.json()[:40]:
            rel = [s for s in (n.get("related") or "").split(",") if s]
            if len(rel) != 1 or not n.get("url"):
                continue
            ts = datetime.fromtimestamp(n["datetime"], timezone.utc).isoformat()
            out.append({"source": f"finnhub:{(n.get('source') or 'unknown').lower()}", "ticker": rel[0],
                        "headline": n["headline"], "summary": _clean(n.get("summary"), 400), "url": n["url"],
                        "published_at": ts})
    return out


def edgar_8k(limit=15):
    ua = env("SEC_USER_AGENT", required=True)  # "AppName contact@email.com"
    h = {"User-Agent": ua}
    feed = req("GET", "https://www.sec.gov/cgi-bin/browse-edgar", "edgar", headers=h,
               params={"action": "getcurrent", "type": "8-K", "count": 40, "output": "atom"})
    if feed.status_code != 200:
        return []
    tick = req("GET", "https://www.sec.gov/files/company_tickers.json", "edgar", headers=h)
    cik2t = {int(v["cik_str"]): v["ticker"] for v in tick.json().values()} if tick.status_code == 200 else {}
    ns = {"a": "http://www.w3.org/2005/Atom"}
    out = []
    for e in ET.fromstring(feed.content).findall("a:entry", ns):
        if len(out) >= limit:
            break
        link = e.find("a:link", ns).get("href", "")
        m = re.search(r"/data/(\d+)/(\d{10})(\d{2})(\d{6})", link)
        if not m:
            continue
        cik, acc = int(m.group(1)), f"{m.group(2)}-{m.group(3)}-{m.group(4)}"
        t = cik2t.get(cik)
        if not t:
            continue
        sub = req("GET", f"https://data.sec.gov/submissions/CIK{cik:010d}.json", "edgar", headers=h)
        if sub.status_code != 200:
            continue
        rec = sub.json().get("filings", {}).get("recent", {})
        try:
            i = rec["accessionNumber"].index(acc)
        except ValueError:
            continue
        items = [x for x in (rec["items"][i] or "").split(",") if x in EDGAR_ITEMS]
        if not items:
            continue
        doc = rec["primaryDocument"][i]
        url = f"https://www.sec.gov/Archives/edgar/data/{cik}/{acc.replace('-', '')}/{doc}"
        name = sub.json().get("name", t)
        desc = "; ".join(f"Item {x} {EDGAR_ITEMS[x]}" for x in items)
        out.append({"source": "edgar:8-K", "ticker": t, "headline": f"{name} 8-K: {desc}",
                    "summary": desc, "url": url, "published_at": rec["acceptanceDateTime"][i]})
    return out


def fetch_all(alp, hours=12):
    since = (datetime.now(timezone.utc) - timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")
    items = []
    for fn in (lambda: alpaca_news(alp, since), finnhub_news, edgar_8k):
        try:
            items += fn()
        except Exception as ex:  # one source failing must not stop the cycle
            print("source error:", ex)
    for it in items:
        it["dedupe_hash"] = norm_hash(it["headline"], it["ticker"])
    return items
