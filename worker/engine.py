"""One trading cycle: reconcile with Alpaca -> exits -> ingest -> prefilter -> LLM -> risk -> orders."""
import re
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from . import config as C
from . import llm, news, prefilter, risk
from . import rules as R

ET = ZoneInfo("America/New_York")
PRIOR_TRUST = {"edgar:8-K": 0.7, "alpaca": 0.5, "finnhub": 0.45}
LIVE = ("new", "accepted", "pending_new", "partially_filled", "filled", "held", "pending_replace")


def hhmm_passed(now_et, hhmm):
    h, m = map(int, hhmm.split(":"))
    return (now_et.hour, now_et.minute) >= (h, m)


def prior_trust(source):
    return PRIOR_TRUST.get(source) or PRIOR_TRUST.get(source.split(":")[0], 0.5)


class Engine:
    def __init__(self, db, alp):
        self.db, self.alp = db, alp
        self.log = {}
        self._dec, self._chk = {}, {}  # per-article decision + risk-check record (audit ledger)

    # ---------- main ----------
    def run(self):
        db, alp = self.db, self.alp
        now_et = datetime.now(ET)
        self.today = now_et.date().isoformat()
        self.rules = R.effective_rules(db.select("active_rules"))
        a = alp.account()
        self.equity, self.cash = float(a["equity"]), float(a["cash"])
        self.bp = float(a["buying_power"])
        last_eq = float(a.get("last_equity") or self.equity)
        db.insert("account_snapshots", {"equity": self.equity, "cash": self.cash, "buying_power": self.bp,
                                        "last_equity": last_eq})
        self.reconcile()
        if not alp.clock()["is_open"]:
            try:  # read the news while closed so candidates are queued for the open
                return {"skipped": "market_closed", "news_queued": self.ingest()}
            except Exception as e:  # never let a news hiccup fail the heartbeat
                return {"skipped": "market_closed", "news_error": str(e)[:120]}
        start = (now_et - timedelta(days=10)).date().isoformat()
        self.cal = alp.calendar(start, (now_et + timedelta(days=10)).date().isoformat())
        self.exits(now_et)
        self.log["entries"] = self.entries(now_et, (self.equity - last_eq) / last_eq * 100)
        return self.log

    # ---------- reconcile ----------
    def reconcile(self):
        db, alp = self.db, self.alp
        self.pos = {p["symbol"]: p for p in alp.positions()}
        db.delete("positions", ticker="neq.__none__")
        db.insert("positions", [{"ticker": s, "qty": float(p["qty"]), "avg_entry": float(p["avg_entry_price"]),
                                 "market_value": float(p["market_value"])} for s, p in self.pos.items()])
        for t in db.select("trades", status="in.(pending,open)"):
            if t["status"] == "pending":
                o = alp.order_by_client_id(t["client_order_id"])
                if o is None:
                    age = datetime.now(timezone.utc) - datetime.fromisoformat(t["created_at"])
                    if age > timedelta(minutes=10):
                        db.update("trades", {"id": t["id"]}, {"status": "failed", "exit_reason": "order_not_found"})
                    continue
                if o["status"] == "filled":
                    at = o["filled_at"]
                    day = datetime.fromisoformat(at.replace("Z", "+00:00")).astimezone(ET).date().isoformat()
                    db.update("trades", {"id": t["id"]}, {"status": "open", "qty": float(o["filled_qty"]),
                              "entry_price": float(o["filled_avg_price"]), "entry_at": at, "entry_day": day})
                elif o["status"] in ("canceled", "expired", "rejected"):
                    db.update("trades", {"id": t["id"]}, {"status": "failed", "exit_reason": o["status"]})
            elif t["ticker"] not in self.pos:
                self.close_from_fills(t)

    def close_from_fills(self, t):
        os_ = self.alp.orders(status="closed", symbols=t["ticker"], after=t["entry_at"], direction="asc", limit=50)
        sells = [o for o in os_ if o["side"] == "sell" and o["status"] == "filled"]
        if not sells:
            return
        q = sum(float(o["filled_qty"]) for o in sells)
        px = sum(float(o["filled_avg_price"]) * float(o["filled_qty"]) for o in sells) / q
        ours = any(o.get("client_order_id") == t.get("exit_client_order_id") for o in sells)
        self.finalize(t, px, sells[-1]["filled_at"], t.get("exit_reason") if ours else "stop_loss")

    def finalize(self, t, px, at, reason):
        db = self.db
        ep, qty = float(t["entry_price"]), float(t["qty"])
        pct = (px / ep - 1) * 100
        db.update("trades", {"id": t["id"]}, {"status": "closed", "exit_price": px, "exit_at": at,
                  "exit_reason": reason, "pnl": round((px - ep) * qty, 2), "pnl_pct": round(pct, 3)})
        src = t.get("source") or "unknown"
        row = (db.select("source_trust", source=f"eq.{src}") or [None])[0]
        old = float(row["trust"]) if row else prior_trust(src)
        w = (row["wins"] if row else 0) + (pct > 0)
        l = (row["losses"] if row else 0) + (pct <= 0)
        db.insert("source_trust", {"source": src, "trust": risk.update_trust(old, pct), "wins": w, "losses": l,
                                   "trades": w + l, "updated_at": datetime.now(timezone.utc).isoformat()},
                  on_conflict="source", merge=True)
        until = datetime.now(timezone.utc) + timedelta(hours=self.rules["cooldown_hours"])
        db.insert("cooldowns", {"ticker": t["ticker"], "until_ts": until.isoformat()}, on_conflict="ticker", merge=True)

    # ---------- exits ----------
    def exits(self, now_et):
        past = hhmm_passed(now_et, C.EXIT_TIME_ET)
        r, eq = self.rules, self.equity
        lim = min(R.HARD_MAX_POS_PCT, r["max_position_pct"] * 1.25)
        for t in self.db.select("trades", status="eq.open"):
            p = self.pos.get(t["ticker"])
            if not p or not t.get("entry_day"):
                continue
            why = risk.exit_reason(t["entry_day"], self.today, self.cal, r["hold_days"], past_exit_time=past,
                                   window_end=C.WINDOW_END)
            if not why and (t["ticker"] in r["banned_tickers"] or
                            (r["allow_only_tickers"] and t["ticker"] not in r["allow_only_tickers"])):
                why = "override"
            if not why and float(p["market_value"]) > eq * lim:
                why = "override_cap"
            if why:
                self.exit_trade(t, p, why)

    def exit_trade(self, t, p, why):
        for k in range(3):  # deterministic id per (trade, day, attempt) -> idempotent
            cid = f"anc-x-{t['id'][:8]}-{self.today}-{k}"
            o = self.alp.order_by_client_id(cid)
            if o is None:
                self.alp.cancel_open_orders(t["ticker"])  # release shares held by the stop leg
                self.alp.submit(t["ticker"], int(float(p["qty"])), "sell", cid)
                self.db.update("trades", {"id": t["id"]}, {"exit_client_order_id": cid, "exit_reason": why})
                self.log.setdefault("exits", []).append(f"{t['ticker']}:{why}")
                return
            if o["status"] in LIVE:
                return

    # ---------- news ingest (runs all day, also before the US open) ----------
    def ingest(self):
        db, alp = self.db, self.alp
        cutoff = datetime.now(timezone.utc) - timedelta(hours=24)
        rows = []
        for it in news.fetch_all(alp):
            if it["published_at"] and datetime.fromisoformat(it["published_at"].replace("Z", "+00:00")) < cutoff:
                continue
            if not re.match(r"^[A-Z]{1,5}$", it["ticker"]):
                continue
            cs = prefilter.catalyst_score(it["headline"], it["summary"])
            rows.append({k: it[k] for k in ("source", "ticker", "headline", "summary", "url", "published_at",
                         "dedupe_hash")} | {"cat_score": cs, "status": "new" if cs else "filtered",
                         "reason": None if cs else "no_catalyst"})
        if rows:
            db.insert("articles", rows, on_conflict="dedupe_hash", ignore=True)
        return len(rows)

    # ---------- entries ----------
    def trust_map(self):
        return {r["source"]: float(r["trust"]) for r in self.db.select("source_trust")}

    def entries(self, now_et, daily_loss_pct):
        db, alp, r = self.db, self.alp, self.rules
        if not (C.WINDOW_START <= self.today <= C.WINDOW_END):
            return "outside_window"
        if self.today >= C.WINDOW_END and hhmm_passed(now_et, C.env("FINAL_NO_ENTRY_ET", "14:00")):
            return "final_day_cutoff"
        if hhmm_passed(now_et, C.NO_ENTRY_AFTER_ET):
            return "late_session"
        kill = C.env("KILL_SWITCH") == "1" or bool(db.get_state("kill_switch", False))
        open_t = db.select("trades", status="in.(pending,open)")
        day0 = now_et.replace(hour=0, minute=0, second=0).astimezone(timezone.utc).isoformat()
        today_n = len(db.select("trades", status="neq.failed", created_at=f"gte.{day0}", select="id"))
        st = dict(open_tickers={t["ticker"] for t in open_t}, n_open=len(open_t), trades_today=today_n)
        blocked = risk.entry_blocked("_", 1.0, r, in_cooldown=False, daily_loss_pct=daily_loss_pct, kill=kill, **st)
        if blocked in ("kill_switch", "trading_paused", "daily_loss_limit"):
            return blocked

        cutoff = datetime.now(timezone.utc) - timedelta(hours=24)
        self.ingest()
        # all still-unscored articles (includes retries after an LLM error)
        fresh = db.select("articles", status="eq.new", created_at=f"gte.{cutoff.isoformat()}",
                          order="created_at.desc", limit=60)
        trust = self.trust_map()
        cool = {c["ticker"] for c in db.select("cooldowns", until_ts=f"gt.{datetime.now(timezone.utc).isoformat()}")}
        cands = []
        for a in sorted((x for x in fresh if x["status"] == "new"),
                        key=lambda x: -float(x["cat_score"]) * trust.get(x["source"], prior_trust(x["source"])))[:25]:
            why = None
            if trust.get(a["source"], prior_trust(a["source"])) < 0.25:
                why = "low_source_trust"
            elif a["ticker"] in cool:
                why = "cooldown"
            elif a["ticker"] in st["open_tickers"]:
                why = "already_held"
            elif a["ticker"] in r["banned_tickers"] or (r["allow_only_tickers"] and a["ticker"] not in r["allow_only_tickers"]):
                why = "rule_excluded"
            elif not (alp.asset(a["ticker"]).get("tradable") and alp.asset(a["ticker"]).get("status") == "active"):
                why = "not_tradable"
            if why:
                self.mark(a, "filtered", why)
            else:
                cands.append(a)
        snaps = alp.snapshots(sorted({a["ticker"] for a in cands}))
        ready = []
        for a in cands:
            s = snaps.get(a["ticker"]) or {}
            px = (s.get("latestTrade") or {}).get("p") or 0
            vol = (s.get("prevDailyBar") or {}).get("v") or 0
            a["_px"] = float(px)
            if px < r["min_price"] or vol < r["min_avg_volume"]:
                self.mark(a, "filtered", "illiquid_or_cheap")
                continue
            code = prefilter.check_url(a["url"])
            db.update("articles", {"id": a["id"]}, {"url_status": code,
                      "url_checked_at": datetime.now(timezone.utc).isoformat()})
            if not prefilter.url_ok(code):
                self.mark(a, "filtered", f"url_dead_{code}")
                continue
            ready.append(a)
        ready = ready[:C.MAX_LLM_ITEMS]
        if not ready:
            return "no_candidates"
        try:
            res = llm.score_batch(db, ready)
        except Exception as ex:
            for a in ready:
                self.mark(a, "new", f"llm_error")  # stays unscored; dedupe prevents re-spend? no: retry next cycle
            return f"llm_error: {str(ex)[:100]}"
        gross = sum(float(p["market_value"]) for p in self.pos.values())
        placed = 0
        for n, a in enumerate(ready):
            act, conf, why = res.get(n, ("HOLD", 0.0, "no_response"))
            dec = {"action": act, "confidence": conf, "reason": why}
            db.update("articles", {"id": a["id"]}, {"decision": dec})
            self._dec[a["id"]] = dec
            self._chk[a["id"]] = {"catalyst_hits": a.get("cat_score"), "price": a["_px"],
                                  "source_trust": round(trust.get(a["source"], prior_trust(a["source"])), 2),
                                  "confidence": round(conf, 2), "min_confidence": r["min_confidence"]}
            if act == "SELL" and conf >= 0.7:
                for t in db.select("trades", status="eq.open", ticker=f"eq.{a['ticker']}"):
                    if self.pos.get(a["ticker"]):
                        self.exit_trade(t, self.pos[a["ticker"]], "news_sell")
                self.mark(a, "scored", "sell_signal")
                continue
            if act != "BUY":
                self.mark(a, "scored", "hold")
                continue
            tr = trust.get(a["source"], prior_trust(a["source"]))
            blocked = risk.entry_blocked(a["ticker"], conf, r, in_cooldown=False, daily_loss_pct=daily_loss_pct,
                                         kill=kill, **st)
            self._chk[a["id"]]["entry_gate"] = blocked or "pass"
            if blocked:
                self.mark(a, "skipped", blocked)
                continue
            qty = risk.size_position(self.equity, self.cash, a["_px"], 0.0, conf, tr, r, gross)
            self._chk[a["id"]].update(qty=qty, max_position_pct=min(R.HARD_MAX_POS_PCT, r["max_position_pct"]),
                                      order_value=round(qty * a["_px"] * risk.SLIPPAGE, 2))
            if qty < 1:
                self.mark(a, "skipped", "size_zero")
                continue
            value = qty * a["_px"] * risk.SLIPPAGE
            if not risk.cash_ok(self.cash, self.bp, value, self.equity, r):
                self.mark(a, "skipped", "cash_buffer")
                continue
            code = prefilter.check_url(a["url"])  # re-verify right before ordering
            self._chk[a["id"]].update(cash_buffer="ok", url_status=code)
            if not prefilter.url_ok(code):
                self.mark(a, "skipped", f"url_dead_{code}")
                continue
            if self.place(a, qty, conf, why):
                self.cash -= value
                self.bp -= value
                gross += value
                st["n_open"] += 1
                st["trades_today"] += 1
                st["open_tickers"].add(a["ticker"])
                placed += 1
        return f"placed={placed}"

    def place(self, a, qty, conf, why):
        db = self.db
        cid = f"anc-{a['id'][:8]}-{a['ticker']}-b"
        row = {"ticker": a["ticker"], "article_id": a["id"], "source": a["source"], "source_url": a["url"],
               "rationale": f"{why} | {a['headline'][:140]}", "confidence": conf, "client_order_id": cid}
        if not db.insert("trades", row, on_conflict="client_order_id", ignore=True):
            return False  # already recorded -> idempotent
        stop = round(a["_px"] * (1 - self.rules["stop_loss_pct"] / 100), 2)
        try:
            self.alp.submit(a["ticker"], qty, "buy", cid, stop_price=stop)
        except Exception as ex:
            db.update("trades", {"client_order_id": cid}, {"status": "failed", "exit_reason": str(ex)[:150]})
            self.mark(a, "skipped", "order_error")
            return False
        self.mark(a, "traded", "order_submitted")
        return True

    def mark(self, a, status, reason):
        vals = {"status": status, "reason": reason}
        if a["id"] in self._dec:  # attach the risk-check record so every decision is auditable
            vals["decision"] = self._dec[a["id"]] | {"checks": self._chk.get(a["id"], {}), "result": reason}
        self.db.update("articles", {"id": a["id"]}, vals)
