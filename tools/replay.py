"""Replay the live trading logic over past trading days using REAL Alpaca news and REAL 1-minute prices.

Nothing here touches the database or places orders. It writes dashboard/demo-data.json for the ?demo=1 view,
which the dashboard labels as a simulation. Usage (env loaded): python -m tools.replay 2026-12-10 2026-12-14
"""
import json
import sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from worker import llm, news, prefilter, risk
from worker import rules as R
from worker.alpaca import Alpaca, DATA
from worker.engine import prior_trust

ET = ZoneInfo("America/New_York")
BATCH_TIMES = ["09:35", "11:30", "13:30"]  # decision points (ET) per day, like cycles that queue news
NO_ENTRY = "15:30"
EXIT_AT = "15:00"
START_EQ = 100000.0


class UsageSink:  # stands in for the DB so llm.call can log token usage
    def __init__(self):
        self.rows = []

    def insert(self, table, row, **kw):
        if table == "llm_usage":
            self.rows.append(row | {"ts": datetime.now(timezone.utc).isoformat()})


def hm(t):
    h, m = map(int, t.split(":"))
    return h, m


def at(day, t):
    h, m = hm(t)
    return datetime.fromisoformat(day).replace(hour=h, minute=m, tzinfo=ET)


def iso(dt):
    return dt.astimezone(timezone.utc).isoformat()


def fetch_news(alp, start, end):
    out, tok = [], None
    for _ in range(40):
        p = dict(start=iso(start), end=iso(end), limit=50, sort="asc", include_content="false")
        if tok:
            p["page_token"] = tok
        j = alp._get(f"{DATA}/v1beta1/news", **p)
        for n in j.get("news", []):
            syms = n.get("symbols") or []
            if 1 <= len(syms) <= 2 and n.get("url"):
                out.append({"source": f"alpaca:{(n.get('source') or 'unknown').lower()}", "ticker": syms[0],
                            "headline": n["headline"], "summary": news._clean(n.get("summary"), 400),
                            "url": n["url"], "published_at": n["created_at"]})
        tok = j.get("next_page_token")
        if not tok:
            break
    return out


def bars(alp, sym, start, end, tf="1Min"):
    out, tok = [], None
    while True:
        p = dict(symbols=sym, timeframe=tf, start=iso(start), end=iso(end), feed="iex", limit=10000,
                 adjustment="raw")
        if tok:
            p["page_token"] = tok
        j = alp._get(f"{DATA}/v2/stocks/bars", **p)
        out += (j.get("bars") or {}).get(sym, [])
        tok = j.get("next_page_token")
        if not tok:
            return [dict(t=datetime.fromisoformat(b["t"].replace("Z", "+00:00")), o=b["o"], h=b["h"],
                         l=b["l"], c=b["c"], v=b["v"]) for b in out]


def main(d0, d1):
    alp, sink = Alpaca(), UsageSink()
    rules = dict(R.DEFAULT_RULES)
    cal = alp.calendar((datetime.fromisoformat(d0) - timedelta(days=10)).date().isoformat(),
                       (datetime.fromisoformat(d1) + timedelta(days=10)).date().isoformat())
    days = [d for d in cal if d0 <= d <= d1]
    end_t = at(d1, "16:00")
    trust, tstat = {}, defaultdict(lambda: [0, 0])
    cash, trades, held, last_trade = START_EQ, [], {}, {}
    seen, screened, reasons = set(), [], defaultdict(int)
    cache = {}

    def minute_bars(tk, since):
        if tk not in cache:
            cache[tk] = bars(alp, tk, since, end_t + timedelta(hours=1))
        return cache[tk]

    def mark_px(tk, t):
        bs = [b for b in cache.get(tk, []) if b["t"] <= t]
        return bs[-1]["c"] if bs else None

    def settle(upto):
        nonlocal cash
        for tk, tr in list(held.items()):
            if tr["_exit_dt"] and tr["_exit_dt"] <= upto:
                cash += tr["qty"] * tr["exit_price"]
                tr["status"] = "closed"
                pct = (tr["exit_price"] / tr["entry_price"] - 1) * 100
                tr["pnl"] = round((tr["exit_price"] - tr["entry_price"]) * tr["qty"], 2)
                tr["pnl_pct"] = round(pct, 3)
                w, l = tstat[tr["source"]]
                tstat[tr["source"]] = [w + (pct > 0), l + (pct <= 0)]
                trust[tr["source"]] = risk.update_trust(trust.get(tr["source"], prior_trust(tr["source"])), pct)
                del held[tk]

    def equity(t):
        return cash + sum(tr["qty"] * (mark_px(tk, t) or tr["entry_price"]) for tk, tr in held.items())

    prev_cut = at(cal[cal.index(days[0]) - 1], NO_ENTRY)
    for day in days:
        n_today = 0
        for bt in BATCH_TIMES:
            now = at(day, bt)
            settle(now)
            items = [i for i in fetch_news(alp, prev_cut, now) if i["published_at"]]
            prev_cut = now
            cands = []
            for it in items:
                h = news.norm_hash(it["headline"], it["ticker"])
                if h in seen:
                    continue
                seen.add(h)
                cs = prefilter.catalyst_score(it["headline"], it["summary"])
                rec = it | {"cat_score": cs, "day": day, "dt": iso(now)}
                if not cs:
                    reasons["filtered: no_catalyst"] += 1
                    continue
                cands.append(rec)
            cands.sort(key=lambda a: -a["cat_score"] * trust.get(a["source"], prior_trust(a["source"])))
            ready = []
            for a in cands[:30]:
                tk = a["ticker"]
                if trust.get(a["source"], prior_trust(a["source"])) < 0.25:
                    why = "low_source_trust"
                elif tk in held:
                    why = "already_held"
                elif tk in last_trade and now - last_trade[tk] < timedelta(hours=rules["cooldown_hours"]):
                    why = "cooldown"
                elif not (alp.asset(tk).get("tradable") and alp.asset(tk).get("status") == "active"):
                    why = "not_tradable"
                else:
                    daily = bars(alp, tk, now - timedelta(days=6), now, "1Day")
                    if not daily or daily[-1]["c"] < rules["min_price"] or daily[-1]["v"] < rules["min_avg_volume"]:
                        why = "illiquid_or_cheap"
                    else:
                        ready.append(a)
                        continue
                reasons[f"filtered: {why}"] += 1
                screened.append({"ticker": tk, "status": "filtered", "reason": why, "headline": a["headline"],
                                 "source": a["source"], "published_at": a["published_at"], "url": a["url"]})
            ready = ready[:12]
            for k in range(0, len(ready), 8):
                chunk = ready[k:k + 8]
                try:
                    res = llm.score_batch(sink, chunk)
                except Exception as ex:
                    print("llm error", ex)
                    res = {}
                for n, a in enumerate(chunk):
                    act, conf, why = res.get(n, ("HOLD", 0.0, "no_response"))
                    tk, row = a["ticker"], {"ticker": a["ticker"], "headline": a["headline"], "source": a["source"],
                                            "published_at": a["published_at"], "url": a["url"]}
                    if act != "BUY":
                        reasons["scored: hold"] += 1
                        screened.append(row | {"status": "scored", "reason": "hold"})
                        continue
                    blocked = risk.entry_blocked(tk, conf, rules, open_tickers=set(held), n_open=len(held),
                                                 trades_today=n_today, in_cooldown=False, daily_loss_pct=0.0,
                                                 kill=False)
                    if blocked or (now.hour, now.minute) >= hm(NO_ENTRY):
                        reasons[f"skipped: {blocked or 'late'}"] += 1
                        screened.append(row | {"status": "skipped", "reason": blocked or "late"})
                        continue
                    bs = minute_bars(tk, now - timedelta(hours=1))
                    fut = [b for b in bs if b["t"] >= now]
                    if not fut:
                        continue
                    px = fut[0]["o"] * 1.0005
                    eq = equity(now)
                    gross = sum(t["qty"] * t["entry_price"] for t in held.values())
                    qty = risk.size_position(eq, cash, px, 0.0, conf, trust.get(a["source"], prior_trust(a["source"])),
                                             rules, gross)
                    if qty < 1 or not risk.cash_ok(cash, cash, qty * px, eq, rules):
                        reasons["skipped: size_or_cash"] += 1
                        continue
                    code = prefilter.check_url(a["url"])
                    if not prefilter.url_ok(code):
                        reasons[f"skipped: url_dead_{code}"] += 1
                        continue
                    # simulate the position forward: 4% stop, 3-trading-day hold, exit at 15:00 ET on day 3
                    ed = fut[0]["t"].astimezone(ET).date().isoformat()
                    exit_day = cal[cal.index(ed) + rules["hold_days"] - 1]
                    exit_dt = at(exit_day, EXIT_AT)
                    stop = px * (1 - rules["stop_loss_pct"] / 100)
                    xp, xdt, xr = None, None, None
                    for b in fut[1:]:
                        if b["l"] <= stop:
                            xp, xdt, xr = min(stop, b["o"]), b["t"], "stop_loss"
                            break
                        if b["t"] >= exit_dt:
                            xp, xdt, xr = b["o"], b["t"], "hold_limit"
                            break
                        if b["t"] > end_t:
                            break
                    cash -= qty * px
                    tr = {"ticker": tk, "status": "open", "qty": qty, "entry_price": px, "entry_at": iso(fut[0]["t"]),
                          "exit_at": iso(xdt) if xdt and xdt <= end_t else None,
                          "rationale": f"{why} | {a['headline'][:140]}", "source": a["source"], "source_url": a["url"],
                          "confidence": conf, "pnl": None, "pnl_pct": None,
                          "exit_reason": xr if xdt and xdt <= end_t else None}
                    tr["exit_price"] = xp if xdt and xdt <= end_t else None
                    tr["_exit_dt"] = xdt if xdt and xdt <= end_t else None
                    held[tk] = tr
                    trades.append(tr)
                    last_trade[tk] = now
                    n_today += 1
                    reasons["traded"] += 1
                    screened.append(row | {"status": "traded", "reason": "traded"})
                    print(f"{day} {bt} BUY {tk} x{qty} @ {px:.2f} conf {conf:.2f} -> {xr or 'open'}")
    settle(end_t)

    # NAV curve every 30 minutes through each session
    series = []
    for day in days:
        for m in range(9 * 60 + 30, 16 * 60 + 1, 30):
            t = at(day, f"{m // 60:02d}:{m % 60:02d}")
            nav = START_EQ
            for tr in trades:
                et = datetime.fromisoformat(tr["entry_at"])
                if et > t:
                    continue
                px = tr["exit_price"] if tr["_exit_dt"] and tr["_exit_dt"] <= t else mark_px(tr["ticker"], t)
                if px:
                    nav += tr["qty"] * (px - tr["entry_price"])
            series.append({"ts": iso(t), "equity": round(nav, 2)})
    # final marks for still-open positions
    for tr in trades:
        if tr["status"] == "open":
            px = mark_px(tr["ticker"], end_t) or tr["entry_price"]
            tr["pnl"] = None
            tr["_mv"] = tr["qty"] * px
    closed = [t for t in trades if t["status"] == "closed"]
    nav = series[-1]["equity"]
    peak, mdd = series[0]["equity"], 0.0
    for s in series:
        peak = max(peak, s["equity"])
        mdd = min(mdd, (s["equity"] / peak - 1) * 100)
    open_mv = sum(t["_mv"] for t in trades if t["status"] == "open")
    cost = defaultdict(lambda: {"calls": 0, "tokens": 0, "cost": 0.0})
    for u in sink.rows:
        c = cost[days[-1]]
        c["calls"] += 1
        c["tokens"] += u["tokens_in"] + u["tokens_out"]
        c["cost"] += u["cost_usd"]
    out = {
        "demo": True, "role": "karthik", "asOf": iso(end_t), "share": "1/14",
        "demoNote": f"SIMULATION: real news and real 1-minute prices from {days[0]} to {days[-1]} replayed through the "
                    "live trading rules. These trades were NOT placed in the paper account; fills are modelled "
                    "(0.05% slippage, no fees). Not investment advice.",
        "kpi": {"nav": nav, "cash": round(nav - open_mv, 2), "totalReturnPct": (nav / START_EQ - 1) * 100,
                "realizedPnl": round(sum(t["pnl"] for t in closed), 2), "completedTrades": len(closed),
                "openPositions": len(held),
                "winRatePct": (sum(t["pnl"] > 0 for t in closed) / len(closed) * 100) if closed else None,
                "exposurePct": open_mv / nav * 100, "maxDrawdownPct": mdd},
        "series": series,
        "positions": [{"ticker": t["ticker"], "value": round(t["_mv"], 2)} for t in trades if t["status"] == "open"],
        "trades": [{k: v for k, v in t.items() if not k.startswith("_") and k not in ("qty", "entry_price", "exit_price")}
                   for t in sorted(trades, key=lambda x: x["entry_at"], reverse=True)],
        "news": sorted(screened, key=lambda a: a["published_at"], reverse=True)[:25],
        "reasons": dict(reasons),
        "trust": [{"source": s, "trust": trust.get(s, prior_trust(s)), "wins": w, "losses": l}
                  for s, (w, l) in tstat.items()],
        "cost": [{"day": d, **v} for d, v in cost.items()], "api": [], "rules": [], "overrides": [],
        "heartbeats": [], "reports": [], "extra": [],
    }
    with open("dashboard/demo-data.json", "w", encoding="utf-8") as f:
        json.dump(out, f, indent=1)
    print(f"trades {len(trades)} closed {len(closed)} open {len(held)} NAV {nav:.2f} llm calls {len(sink.rows)}")


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
