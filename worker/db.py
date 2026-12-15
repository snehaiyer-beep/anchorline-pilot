"""Minimal Supabase PostgREST client (no SDK -> small deps)."""
from datetime import date

from .config import env
from .http import CALLS, req


class DB:
    def __init__(self):
        self.base = env("SUPABASE_URL", required=True).rstrip("/") + "/rest/v1"
        key = env("SUPABASE_SERVICE_KEY", required=True)
        self.h = {"apikey": key, "Authorization": f"Bearer {key}", "Content-Type": "application/json",
                  "Accept-Profile": "anchorline", "Content-Profile": "anchorline"}

    def _go(self, method, table, params=None, json=None, prefer=None):
        h = dict(self.h)
        if prefer:
            h["Prefer"] = prefer
        r = req(method, f"{self.base}/{table}", "supabase", headers=h, params=params, json=json)
        if r.status_code >= 300:
            raise RuntimeError(f"supabase {method} {table}: {r.status_code} {r.text[:200]}")
        return r.json() if r.text else []

    def select(self, table, **params):
        return self._go("GET", table, params=params)

    def insert(self, table, rows, on_conflict=None, ignore=False, merge=False):
        """ignore=True -> skip duplicates and return only newly inserted rows."""
        rows = rows if isinstance(rows, list) else [rows]
        if not rows:
            return []
        pref = ["return=representation"]
        params = {}
        if on_conflict:
            params["on_conflict"] = on_conflict
            pref.append("resolution=ignore-duplicates" if ignore else "resolution=merge-duplicates")
        return self._go("POST", table, params=params, json=rows, prefer=",".join(pref))

    def update(self, table, match: dict, values: dict):
        return self._go("PATCH", table, params={k: f"eq.{v}" for k, v in match.items()},
                        json=values, prefer="return=representation")

    def delete(self, table, **params):
        return self._go("DELETE", table, params=params)

    # ---- helpers ----
    def get_state(self, key, default=None):
        rows = self.select("state", key=f"eq.{key}")
        return rows[0]["value"] if rows else default

    def set_state(self, key, value):
        self.insert("state", {"key": key, "value": value}, on_conflict="key", merge=True)

    def flush_api_usage(self):
        today = date.today().isoformat()
        for provider, n in list(CALLS.items()):
            rows = self.select("api_usage", day=f"eq.{today}", provider=f"eq.{provider}")
            total = (rows[0]["calls"] if rows else 0) + n
            self.insert("api_usage", {"day": today, "provider": provider, "calls": total},
                        on_conflict="day,provider", merge=True)
        CALLS.clear()

    def heartbeat(self, ok, note=""):
        self.insert("heartbeats", {"ok": ok, "note": note[:500]})
