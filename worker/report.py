"""Daily pre-market report. build() is pure (testable); gather()/send_daily() do the I/O."""
import html as H
from collections import Counter
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from . import config as C
from . import mailer
from . import rules as R

ET = ZoneInfo("America/New_York")
START_NAV = 100000.0


def gather(db, today):
    now = datetime.now(timezone.utc)
    since = (now - timedelta(hours=24)).isoformat()
    snaps = db.select("account_snapshots", order="ts.desc", limit=1)
    s = snaps[0] if snaps else {"equity": START_NAV, "cash": START_NAV, "last_equity": START_NAV}
    arts = db.select("articles", created_at=f"gte.{since}", select="status,reason")
    rules = R.effective_rules(db.select("active_rules"))
    cost = db.select("llm_usage", ts=f"gte.{since}", select="cost_usd,tokens_in,tokens_out")
    hb = db.select("heartbeats", order="ts.desc", limit=1)
    return {
        "date": today, "equity": float(s["equity"]), "cash": float(s["cash"]),
        "last_equity": float(s.get("last_equity") or s["equity"]),
        "positions": db.select("positions"),
        "opened": db.select("trades", status="in.(open,closed)", created_at=f"gte.{since}"),
        "closed": db.select("trades", status="eq.closed", exit_at=f"gte.{since}"),
        "open_trades": db.select("trades", status="eq.open"),
        "closed_total": len(db.select("trades", status="eq.closed", select="id")),
        "overrides": db.select("overrides", received_at=f"gte.{since}", select="received_at,status,reason,subject"),
        "rule_changes": {k: v for k, v in rules.items() if v != R.DEFAULT_RULES[k]},
        "n_articles": len(arts),
        "article_reasons": dict(Counter(f"{a['status']}:{a['reason']}" for a in arts)),
        "cost": round(sum(float(c["cost_usd"] or 0) for c in cost), 4),
        "tokens": sum((c["tokens_in"] or 0) + (c["tokens_out"] or 0) for c in cost),
        "heartbeat": hb[0] if hb else None,
    }


def no_trade_reason(d):
    if d["opened"]:
        return None
    r = d["article_reasons"]
    if not d["n_articles"]:
        return ("No news or filings were screened in the last 24 hours: the system only ingests and trades while "
                "the US market is open, and no trading session has run since the last report.")
    top = sorted(r.items(), key=lambda kv: -kv[1])[:4]
    why = ", ".join(f"{n} x {k.replace(':', ' / ')}" for k, n in top)
    return (f"No trade was opened. {d['n_articles']} items were screened; none passed every gate "
            f"(catalyst, source trust, liquidity, working link, model confidence, risk limits). Main outcomes: {why}.")


def build(d):
    ret = (d["equity"] / START_NAV - 1) * 100
    day = d["equity"] - d["last_equity"]
    L = [(f"Anchorline pilot report for {d['date']} (before US open)", None),
         (f"NAV ${d['equity']:,.2f} | cash ${d['cash']:,.2f} | total return {ret:+.2f}% | last session {day:+,.2f}", None),
         (f"Completed trades so far: {d['closed_total']} (target >= 20)", None), ("", None)]
    L.append(("Opened in the last 24h:", None))
    for t in d["opened"]:
        L.append((f"  BUY {t['ticker']} x{t.get('qty') or '?'} @ {t.get('entry_price') or 'pending'} - {t['rationale']}", t["source_url"]))
    if not d["opened"]:
        L.append((f"  {no_trade_reason(d)}", None))
    L.append(("", None))
    L.append(("Closed in the last 24h:", None))
    for t in d["closed"]:
        L.append((f"  {t['ticker']} P&L {float(t['pnl']):+,.2f} ({float(t['pnl_pct']):+.2f}%) exit: {t['exit_reason']} - {t['rationale']}", t["source_url"]))
    if not d["closed"]:
        L.append(("  None.", None))
    L += [("", None), ("Open positions:", None)]
    for p in d["positions"]:
        L.append((f"  {p['ticker']} x{p['qty']} value ${float(p['market_value']):,.2f}", None))
    if not d["positions"]:
        L.append(("  None.", None))
    L += [("", None), ("Rule overrides:", None)]
    for o in d["overrides"]:
        if o["status"] != "quarantined":
            L.append((f"  {o['received_at'][:16]} {o['status']}: {o['subject']} {o['reason'] or ''}", None))
    L.append((f"  Active changes vs defaults: {d['rule_changes'] or 'none'}", None))
    L += [("", None), (f"System cost last 24h: ${d['cost']} ({d['tokens']:,} LLM tokens)", None)]
    hb = d["heartbeat"]
    L.append((f"Last worker heartbeat: {hb['ts'][:19] if hb else 'none'} ({'ok' if hb and hb['ok'] else 'CHECK'})", None))
    text = "\n".join(l + (f"\n    {u}" if u else "") for l, u in L)
    htm = "<pre style='font:14px monospace;white-space:pre-wrap'>" + "\n".join(
        H.escape(l) + (f"\n    <a href='{H.escape(u)}'>{H.escape(u)}</a>" if u else "") for l, u in L) + "</pre>"
    return f"Anchorline daily report - {d['date']}", text, htm


def recipients(db):
    """Configured recipient plus any mentor addresses added on the dashboard."""
    base = C.env("REPORT_RECIPIENT_EMAIL", required=True)
    try:
        extra = [r["email"] for r in db.select("extra_emails") if r.get("can_receive_report")]
    except Exception:  # table not created yet
        extra = []
    return list(dict.fromkeys([base] + extra))


def send_daily(db, alp, force=False):
    today = datetime.now(ET).date().isoformat()
    if not force and today not in alp.calendar(today, today):
        return "not_a_trading_day"
    if not force and db.select("reports", day=f"eq.{today}"):
        return "already_sent"
    subject, text, htm = build(gather(db, today))
    mailer.send(recipients(db), subject, text, htm)
    db.insert("reports", {"day": today, "subject": subject, "body": text}, on_conflict="day", merge=True)
    return "sent"
