# Anchorline Capital - news-driven paper-trading pilot

Autonomous US-equity paper trader (Alpaca **paper only**, $100k) for the 14-18 Dec 2026 pilot.
News/filings -> deterministic pre-filters -> one batched Gemini call -> risk engine -> orders -> email + dashboard.

```
worker/      Python worker (run every 5 min by GitHub Actions)
  rules.py     rule schema, defaults, hard bounds (10% cap / 3-day hold can never be exceeded)
  risk.py      pure logic: sizing, cash buffer, entry gates, exit timing, source-trust update
  news.py      Alpaca News, Finnhub, SEC EDGAR 8-K (items 1.01/2.01/2.02/5.02/7.01/8.01)
  prefilter.py catalyst/noise keywords, URL liveness
  llm.py       Gemini REST: batched, schema-constrained, thinking off, token+cost logged
  engine.py    cycle: reconcile -> exits -> ingest -> prefilter -> LLM -> risk -> orders
  overrides.py email overrides: allowlist + SPF/DKIM + bounded schema + audit
  report.py    daily pre-market email (sent on zero-trade days too)
supabase/migrations/001_init.sql   schema
dashboard/   Vercel: static page + /api/data (service key server-side, token per role)
tests/       25 tests (cap, cash buffer, 3-day exit, allowlist, trust, cost logging, report)
```

## Key behaviours
- **Token economy:** keyword/dedupe/cooldown/liquidity/URL gates run in code first; only the top <=8 survivors go to Gemini in *one* call
  (`headline + 240-char snippet`, JSON out `{i, a, c, r}` where `i` maps back to the ingested `article_id`, so the model can never invent a URL).
  Thinking is disabled. Every call's tokens and estimated cost land in `llm_usage`; API call counts in `api_usage`.
- **Every trade** stores `article_id`, rationale and the stored `source_url`; the URL is checked on ingest and again right before ordering.
- **Risk:** position <= min(10%, rule cap) incl. slippage margin; cash buffer 10% and buying-power check; gross exposure <= 80%;
  per-trade GTC protective stop (OTO order); daily-loss pause; max positions / trades per day; ticker cooldown after exit.
- **Exits:** entry day counts as day 1 of 3 (Alpaca calendar). Day-3 positions are sold from 15:00 ET; overdue ones immediately;
  everything is flattened at 15:00 ET on 18 Dec so all trades are *completed* in the window. Entries stop 14:00 ET on the last day.
- **Long-only.** `SELL` news only closes an existing position (confidence >= 0.7).
- **Source trust:** EMA update on each closed trade's P&L% (-3% -> 0, +3% -> 1); sources < 0.25 are ignored; trust scales position size.
- **Overrides:** only mail from `OVERRIDE_SENDER_EMAIL`, and only if the mail host's own `Authentication-Results` has no SPF/DKIM/DMARC failure
  (`REQUIRE_AUTH=strict` demands a pass). Everything else is stored as `quarantined`. The email is parsed by Gemini into a bounded schema,
  **validated in code**; out-of-bounds values are rejected (never clamped). Applied from the next cycle; a confirmation/rejection reply is sent.
  Supported: `max_position_pct, hold_days, cash_buffer_pct, max_gross_pct, max_positions, max_trades_per_day, min_confidence, stop_loss_pct,
  daily_loss_limit_pct, min_price, trading_paused, banned_tickers (add/remove), allow_only_tickers, reset`.
  Open positions that break a new rule (banned ticker / over the new cap) are closed at the next cycle.
- **Idempotency:** deterministic `client_order_id`s, dedupe hash on headline+ticker, DB unique constraints, Alpaca is source of truth (reconciled each cycle).

## Setup
1. **Supabase** - create a free project, run `supabase/migrations/001_init.sql` in the SQL editor. Copy the project URL and the *service_role* key.
2. **Alpaca** - sign up, switch to the **Paper** account, generate paper API keys.
3. **Gemini** - create a key at aistudio.google.com (`GEMINI_API_KEY`). **Finnhub** - free key. **SEC** - set `SEC_USER_AGENT="AppName you@email.com"`.
4. **Mailbox** - a dedicated Gmail with 2FA and an *app password* (`MAIL_USER`, `MAIL_APP_PASSWORD`); enable IMAP. This address is what you submit to Mesa.
   Set `OVERRIDE_SENDER_EMAIL` and `REPORT_RECIPIENT_EMAIL` (both `squad_1@pg27.mesaschool.co` per the brief).
5. **Local check:** `python -m venv .venv`, `pip install -r requirements.txt`, `pytest`. Dry look: copy `.env.example` to `.env`, export the vars, `python -m worker.main report --force`.
6. **Scheduler (free):** push to a **public** GitHub repo (unlimited Actions minutes; secrets stay in Actions secrets), add every secret listed in
   `.github/workflows/cycle.yml`, enable Actions. `cycle.yml` runs every 5 min in market hours and every 30 min otherwise; `report.yml` sends the
   report at 14:00 UTC (19:30 IST) with a 14:30 backup. GitHub cron can lag a few minutes; for tighter timing run `python -m worker.main loop` on a free
   always-on host (Render/Fly) instead. Never run both at once.
7. **Dashboard:** `cd dashboard && vercel` (root dir `dashboard`). Set env `SUPABASE_URL, SUPABASE_SERVICE_KEY, KARTHIK_TOKEN, ANAND_TOKEN, FAMILY_TOKEN`
   (long random strings). Turn **Deployment Protection off** for the project so the link opens without a Vercel login.
   Share views as `https://<app>.vercel.app/?t=<TOKEN>`.
8. **Pre-open checklist:** `KILL_SWITCH=0`; run `cycle` manually once and confirm a heartbeat row; send yourself a test override from the allowlisted address
   and see the reply + `overrides` row; confirm the daily report arrives.

## Known limits
- Alpaca free data is IEX-only (volumes are a small % of consolidated); thresholds are set accordingly (`min_avg_volume`).
- Some publishers block bots (403); those links are accepted as "opens for humans", 404/410/5xx/timeouts are rejected.
- Paper-trading only. Not investment advice.
