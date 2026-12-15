// Karthik-only: manage extra mentor emails (report copies; optional override sender).
const EMAIL_RE = /^[^\s@<>(),;:"]{1,64}@[A-Za-z0-9.-]{1,120}\.[A-Za-z]{2,}$/;
const MAX_ROWS = 10;

const sb = (path, opts = {}) =>
  fetch(`${process.env.SUPABASE_URL}/rest/v1/${path}`, {
    ...opts,
    headers: {
      apikey: process.env.SUPABASE_SERVICE_KEY,
      Authorization: `Bearer ${process.env.SUPABASE_SERVICE_KEY}`,
      "Content-Type": "application/json",
      "Accept-Profile": "anchorline",
      "Content-Profile": "anchorline",
      ...(opts.headers || {}),
    },
  });

module.exports = async (req, res) => {
  res.setHeader("Cache-Control", "no-store");
  if (req.method !== "POST") return res.status(405).json({ error: "POST only" });
  if (!process.env.KARTHIK_TOKEN || req.query.t !== process.env.KARTHIK_TOKEN)
    return res.status(401).json({ error: "only the Karthik view can change mentor access" });
  try {
    const b = typeof req.body === "string" ? JSON.parse(req.body || "{}") : req.body || {};
    const email = String(b.email || "").trim().toLowerCase();
    if (!EMAIL_RE.test(email) || email.length > 150) return res.status(400).json({ error: "invalid email address" });

    if (b.action === "remove") {
      const r = await sb(`extra_emails?email=eq.${encodeURIComponent(email)}`, { method: "DELETE" });
      if (!r.ok) throw new Error(`remove failed: ${r.status}`);
      return res.status(200).json({ ok: true });
    }
    if (b.action !== "add") return res.status(400).json({ error: "unknown action" });

    const cur = await (await sb("extra_emails?select=email")).json();
    if (!cur.some((x) => x.email === email) && cur.length >= MAX_ROWS)
      return res.status(400).json({ error: `limit of ${MAX_ROWS} extra addresses reached` });

    const row = { email, can_receive_report: b.report !== false, can_send_override: b.override === true };
    const r = await sb("extra_emails?on_conflict=email", {
      method: "POST",
      headers: { Prefer: "resolution=merge-duplicates,return=minimal" },
      body: JSON.stringify(row),
    });
    if (!r.ok) throw new Error(`save failed: ${r.status} ${(await r.text()).slice(0, 120)}`);
    res.status(200).json({ ok: true });
  } catch (e) {
    res.status(500).json({ error: String(e.message || e) });
  }
};
