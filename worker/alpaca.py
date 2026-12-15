"""Alpaca PAPER trading + market data client. Refuses to start against a non-paper endpoint."""
from .config import env
from .http import req

DATA = "https://data.alpaca.markets"


class Alpaca:
    def __init__(self):
        self.base = env("ALPACA_BASE_URL", "https://paper-api.alpaca.markets").rstrip("/")
        if "paper-api.alpaca.markets" not in self.base:
            raise RuntimeError("Refusing to run: ALPACA_BASE_URL must be the PAPER endpoint")
        self.h = {"APCA-API-KEY-ID": env("ALPACA_KEY", required=True),
                  "APCA-API-SECRET-KEY": env("ALPACA_SECRET", required=True)}
        self._assets = {}

    def _get(self, url, **params):
        r = req("GET", url, "alpaca", headers=self.h, params=params)
        if r.status_code >= 300:
            raise RuntimeError(f"alpaca GET {url}: {r.status_code} {r.text[:200]}")
        return r.json()

    def clock(self):
        return self._get(f"{self.base}/v2/clock")

    def calendar(self, start, end):
        return [d["date"] for d in self._get(f"{self.base}/v2/calendar", start=start, end=end)]

    def account(self):
        return self._get(f"{self.base}/v2/account")

    def positions(self):
        return self._get(f"{self.base}/v2/positions")

    def orders(self, **params):
        return self._get(f"{self.base}/v2/orders", **params)

    def order_by_client_id(self, cid):
        r = req("GET", f"{self.base}/v2/orders:by_client_order_id", "alpaca", headers=self.h,
                params={"client_order_id": cid})
        return r.json() if r.status_code == 200 else None

    def asset(self, sym):
        if sym not in self._assets:
            r = req("GET", f"{self.base}/v2/assets/{sym}", "alpaca", headers=self.h)
            self._assets[sym] = r.json() if r.status_code == 200 else {}
        return self._assets[sym]

    def snapshots(self, syms):
        if not syms:
            return {}
        return self._get(f"{DATA}/v2/stocks/snapshots", symbols=",".join(syms), feed="iex")

    def news(self, start_iso, limit=50):
        return self._get(f"{DATA}/v1beta1/news", start=start_iso, limit=limit, sort="desc",
                         include_content="false").get("news", [])

    def submit(self, symbol, qty, side, client_order_id, stop_price=None):
        body = {"symbol": symbol, "qty": str(qty), "side": side, "type": "market",
                "time_in_force": "day", "client_order_id": client_order_id}
        if stop_price:  # OTO: protective stop leg; GTC so it survives overnight holds
            body.update(order_class="oto", time_in_force="gtc",
                        stop_loss={"stop_price": f"{stop_price:.2f}"})
        r = req("POST", f"{self.base}/v2/orders", "alpaca", headers=self.h, json=body)
        if r.status_code == 422 and "client_order_id" in r.text:  # already submitted -> idempotent
            return self.order_by_client_id(client_order_id)
        if r.status_code >= 300:
            raise RuntimeError(f"order rejected: {r.status_code} {r.text[:200]}")
        return r.json()

    def cancel_open_orders(self, symbol):
        for o in self.orders(status="open", symbols=symbol):
            req("DELETE", f"{self.base}/v2/orders/{o['id']}", "alpaca", headers=self.h)
