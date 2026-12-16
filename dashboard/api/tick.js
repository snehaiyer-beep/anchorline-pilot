// Trigger endpoint for an external scheduler (Supabase pg_cron): dispatches a GitHub Actions workflow.
// Protected by a shared secret; only the two known workflows can be started.
const ALLOWED = new Set(["cycle.yml", "report.yml"]);
module.exports = async (req, res) => {
  res.setHeader("Cache-Control", "no-store");
  const auth = req.headers.authorization || "";
  if (!process.env.CRON_SECRET || auth !== `Bearer ${process.env.CRON_SECRET}`) return res.status(401).json({ error: "unauthorized" });
  const wf = String(req.query.wf || "");
  if (!ALLOWED.has(wf)) return res.status(400).json({ error: "unknown workflow" });
  try {
    const r = await fetch(`https://api.github.com/repos/snehaiyer-beep/anchorline-pilot/actions/workflows/${wf}/dispatches`, {
      method: "POST",
      headers: { Authorization: `Bearer ${process.env.GITHUB_TOKEN}`, Accept: "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "anchorline-tick", "Content-Type": "application/json" },
      body: JSON.stringify({ ref: "main" }),
    });
    res.status(r.status === 204 ? 200 : 502).json({ dispatched: r.status === 204, github_status: r.status });
  } catch (e) {
    res.status(500).json({ error: String(e.message || e) });
  }
};
// rebuilt 2026-12-16T05:02:13Z to pick up env vars
