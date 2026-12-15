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

    if (role === "anand") {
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
      const [overrides, rules, usage, api, trust, hb, reports, arts, extra] = await Promise.all([
        sb("overrides?select=received_at,sender,subject,status,reason,parsed&order=received_at.desc&limit=50"),
        sb("active_rules?select=key,value,updated_at"),
        sb("llm_usage?select=ts,tokens_in,tokens_out,cost_usd&order=ts.desc&limit=5000"),
        sb("api_usage?select=day,provider,calls&order=day.desc&limit=200"),
        sb("source_trust?select=source,trust,wins,losses,trades&order=trust.desc"),
        sb("heartbeats?select=ts,ok,note&order=ts.desc&limit=5"),
        sb("reports?select=day,sent_at,subject&order=day.desc&limit=10"),
        sb("articles?select=status,reason,headline,source,ticker,url,published_at,cat_score&order=created_at.desc&limit=1000"),
        sb("extra_emails?select=email,can_receive_report,can_send_override,added_at&order=added_at.asc").catch(() => []),
      ]);
      const byDay = {};
      for (const u of usage) {
        const d = u.ts.slice(0, 10);
        byDay[d] ||= { day: d, calls: 0, tokens: 0, cost: 0 };
        byDay[d].calls++; byDay[d].tokens += u.tokens_in + u.tokens_out; byDay[d].cost += +u.cost_usd;
      }
      const reasons = {};
      for (const a of arts) reasons[`${a.status}: ${a.reason || ""}`] = (reasons[`${a.status}: ${a.reason || ""}`] || 0) + 1;
      const news = arts.slice(0, 25);
      Object.assign(out, { news, trades, positions, overrides, rules, trust, heartbeats: hb, reports, reasons, api, extra,
        cost: Object.values(byDay).sort((a, b) => (a.day < b.day ? 1 : -1)) });
    }
    res.status(200).json(out);
  } catch (e) {
    res.status(500).json({ error: String(e.message || e) });
  }
};
