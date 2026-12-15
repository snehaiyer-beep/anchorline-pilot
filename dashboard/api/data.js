// Role-gated data endpoint. Supabase service key stays server-side; tokens pick the view.
const START_NAV = 100000;
const FAMILY_SHARE = 1 / 14;

const sb = async (path) => {
  const r = await fetch(`${process.env.SUPABASE_URL}/rest/v1/${path}`, {
    headers: { apikey: process.env.SUPABASE_SERVICE_KEY, Authorization: `Bearer ${process.env.SUPABASE_SERVICE_KEY}`, "Accept-Profile": "anchorline" },
  });
  if (!r.ok) throw new Error(`${path}: ${r.status}`);
  return r.json();
};

const roleFor = (t) => {
  if (!t) return null;
  if (t === process.env.KARTHIK_TOKEN) return "karthik";
  if (t === process.env.ANAND_TOKEN) return "anand";
  if (t === process.env.FAMILY_TOKEN) return "family";
  return null;
};

const DEFAULTS = [
  ["max_position_pct", "Max position size", 0.08, "% of NAV per stock (hard cap 10%)"],
  ["hold_days", "Max holding period", 3, "trading days (hard cap 3)"],
  ["cash_buffer_pct", "Cash buffer", 0.10, "share of NAV always kept in cash"],
  ["max_gross_pct", "Max gross exposure", 0.80, "share of NAV that may be invested"],
  ["max_positions", "Max open positions", 10, ""],
  ["max_trades_per_day", "Max new trades per day", 8, ""],
  ["min_confidence", "Min AI confidence", 0.65, "below this the news is not traded"],
  ["stop_loss_pct", "Protective stop-loss", 4, "% below entry, placed at the broker"],
  ["daily_loss_limit_pct", "Daily loss pause", 3, "% - new entries pause when hit"],
  ["min_price", "Min share price", 5, "USD"],
  ["min_avg_volume", "Min traded volume", 50000, "shares (IEX feed)"],
  ["cooldown_hours", "Re-entry cooldown", 24, "hours after a trade closes"],
  ["trading_paused", "Trading paused", false, "set by an override email"],
];
const PRIORS = { "edgar:8-K": 0.7, alpaca: 0.5, finnhub: 0.45 };
const priorTrust = (s) => PRIORS[s] ?? PRIORS[String(s).split(":")[0]] ?? 0.5;
const wdays = (a, b) => { let n = 0; for (let d = new Date(a); d <= b; d.setUTCDate(d.getUTCDate() + 1)) { const w = d.getUTCDay(); if (w && w < 6) n++; } return n; };

const guardrails = (trades, nums) => {
  const eqAt = (ts) => { let e = START_NAV; for (const s of nums) { if (s.ts <= ts) e = s.equity; else break; } return e; };
  const placed = trades.filter((t) => t.entry_at && t.entry_price);
  const maxPos = placed.reduce((m, t) => Math.max(m, (+t.qty * +t.entry_price) / eqAt(t.entry_at) * 100), 0);
  const maxHold = placed.reduce((m, t) => Math.max(m, wdays(new Date(t.entry_at), t.exit_at ? new Date(t.exit_at) : new Date())), 0);
  const minCash = nums.length ? Math.min(...nums.map((s) => (s.cash / s.equity) * 100)) : 100;
  const noSrc = trades.filter((t) => !t.source_url || !t.rationale).length;
  return [
    { label: "Largest single position", limit: "<= 10% of NAV", actual: placed.length ? maxPos.toFixed(1) + "%" : "no trades yet", ok: maxPos <= 10 },
    { label: "Longest holding period", limit: "<= 3 trading days", actual: placed.length ? maxHold + " day(s)" : "no trades yet", ok: maxHold <= 3 },
    { label: "Lowest cash level", limit: "> 0, buffer kept", actual: minCash.toFixed(1) + "% of NAV", ok: minCash > 0 },
    { label: "Trades with a news link and reason", limit: "100%", actual: trades.length ? `${trades.length - noSrc} / ${trades.length}` : "no trades yet", ok: noSrc === 0 },
  ];
};

const maxDrawdown = (series) => {
  let peak = -Infinity, dd = 0;
  for (const p of series) { peak = Math.max(peak, p.equity); dd = Math.min(dd, p.equity / peak - 1); }
  return dd * 100;
};

module.exports = async (req, res) => {
  res.setHeader("Cache-Control", "no-store");
  // No passcode: the view is picked by ?role= (default karthik). Old ?t= links keep working.
  const want = String(req.query.role || "").toLowerCase();
  const role = roleFor(req.query.t) || (["karthik", "anand", "family"].includes(want) ? want : "karthik");
  try {
    const [snaps, trades, positions] = await Promise.all([
      sb("account_snapshots?select=ts,equity,cash&order=ts.asc&limit=2000"),
      sb("trades?select=id,ticker,status,qty,entry_price,entry_at,exit_price,exit_at,exit_reason,pnl,pnl_pct,rationale,source,source_url,confidence,created_at&status=neq.failed&order=created_at.desc&limit=500"),
      sb("positions?select=ticker,qty,market_value,avg_entry"),
    ]);
    const nums = snaps.map((s) => ({ ts: s.ts, equity: +s.equity, cash: +s.cash }));
    const last = nums[nums.length - 1] || { equity: START_NAV, cash: START_NAV };
    const closed = trades.filter((t) => t.status === "closed");
    const wins = closed.filter((t) => +t.pnl > 0).length;
    const gross = positions.reduce((a, p) => a + +p.market_value, 0);
    const out = {
      role, asOf: last.ts || null,
      kpi: {
        nav: last.equity, cash: last.cash,
        totalReturnPct: (last.equity / START_NAV - 1) * 100,
        realizedPnl: closed.reduce((a, t) => a + +t.pnl, 0),
        completedTrades: closed.length, openPositions: positions.length,
        winRatePct: closed.length ? (wins / closed.length) * 100 : null,
        exposurePct: last.equity ? (gross / last.equity) * 100 : 0,
        maxDrawdownPct: maxDrawdown(nums),
      },
      series: nums.map((s) => ({ ts: s.ts, equity: s.equity })),
    };

    out.guardrails = guardrails(trades, nums);
    const etDay = (iso) => new Date(new Date(iso).getTime() - 5 * 3600e3).toISOString().slice(0, 10);
    out.daily = {};
    for (const t of trades) {
      if (t.entry_at) { const k = etDay(t.entry_at); (out.daily[k] ||= { opened: 0, closed: 0 }).opened++; }
      if (t.exit_at) { const k = etDay(t.exit_at); (out.daily[k] ||= { opened: 0, closed: 0 }).closed++; }
    }
    if (role === "anand") {
      const cl = closed.slice().sort((a, b) => +b.pnl - +a.pnl);
      const pick = (t) => ({ ticker: t.ticker, pnl: +t.pnl, pnl_pct: +t.pnl_pct, rationale: t.rationale, source_url: t.source_url });
      out.best = cl.slice(0, 3).filter((t) => +t.pnl > 0).map(pick);
      out.worst = cl.slice(-3).reverse().filter((t) => +t.pnl < 0).map(pick);
      out.positions = positions.map((p) => ({ ticker: p.ticker, value: +p.market_value }));
    } else if (role === "family") {
      const f = FAMILY_SHARE;
      out.share = "1/14 pro-rata slice";
      out.kpi = { ...out.kpi, nav: out.kpi.nav * f, cash: out.kpi.cash * f, realizedPnl: out.kpi.realizedPnl * f };
      out.series = out.series.map((s) => ({ ts: s.ts, equity: s.equity * f }));
      out.positions = positions.map((p) => ({ ticker: p.ticker, value: +p.market_value * f }));
      out.trades = trades.map((t) => ({ ticker: t.ticker, status: t.status, entry_at: t.entry_at, exit_at: t.exit_at,
        pnl: t.pnl == null ? null : +t.pnl * f, pnl_pct: t.pnl_pct, rationale: t.rationale, source_url: t.source_url }));
    } else {
      const [overrides, rules, usage, api, trust, hb, reports, arts, extra, decisions] = await Promise.all([
        sb("overrides?select=received_at,sender,subject,status,reason,parsed&order=received_at.desc&limit=50"),
        sb("active_rules?select=key,value,updated_at"),
        sb("llm_usage?select=ts,tokens_in,tokens_out,cost_usd&order=ts.desc&limit=5000"),
        sb("api_usage?select=day,provider,calls&order=day.desc&limit=200"),
        sb("source_trust?select=source,trust,wins,losses,trades&order=trust.desc"),
        sb("heartbeats?select=ts,ok,note&order=ts.desc&limit=5"),
        sb("reports?select=day,sent_at,subject&order=day.desc&limit=10"),
        sb("articles?select=status,reason,headline,source,ticker,url,published_at,cat_score&order=created_at.desc&limit=1000"),
        sb("extra_emails?select=email,can_receive_report,can_send_override,added_at&order=added_at.asc").catch(() => []),
        sb("articles?select=ticker,headline,source,url,status,reason,decision,created_at&decision=not.is.null&order=created_at.desc&limit=40").catch(() => []),
      ]);
      const ov = Object.fromEntries(rules.map((r) => [r.key, r]));
      const policy = DEFAULTS.map(([key, label, def, note]) => ({ key, label, note, default: def,
        value: ov[key] ? ov[key].value : def, override: !!ov[key], updated_at: ov[key]?.updated_at || null }));
      const srcN = {};
      for (const a of arts) srcN[a.source] = (srcN[a.source] || 0) + 1;
      const seenT = new Set(trust.map((t) => t.source));
      const trustAll = [...trust.map((t) => ({ ...t, seen: srcN[t.source] || 0 })),
        ...Object.keys(srcN).filter((k) => !seenT.has(k)).map((k) => ({ source: k, trust: priorTrust(k), wins: 0, losses: 0, trades: 0, prior: true, seen: srcN[k] }))]
        .sort((a, b) => b.trust - a.trust);
      const byDay = {};
      for (const u of usage) {
        const d = u.ts.slice(0, 10);
        byDay[d] ||= { day: d, calls: 0, tokens: 0, cost: 0 };
        byDay[d].calls++; byDay[d].tokens += u.tokens_in + u.tokens_out; byDay[d].cost += +u.cost_usd;
      }
      const reasons = {};
      for (const a of arts) reasons[`${a.status}: ${a.reason || ""}`] = (reasons[`${a.status}: ${a.reason || ""}`] || 0) + 1;
      const news = arts.slice(0, 25);
      Object.assign(out, { news, trades, positions, overrides, rules, policy, decisions, trust: trustAll, heartbeats: hb, reports, reasons, api, extra,
        cost: Object.values(byDay).sort((a, b) => (a.day < b.day ? 1 : -1)) });
    }
    res.status(200).json(out);
  } catch (e) {
    res.status(500).json({ error: String(e.message || e) });
  }
};
