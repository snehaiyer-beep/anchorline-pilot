"""Gemini via REST. Batched, schema-constrained, thinking disabled, every call's tokens/cost logged."""
import json

from . import config as C
from .http import req

URL = "https://generativelanguage.googleapis.com/v1beta/models/{m}:generateContent"

SCORE_SCHEMA = {"type": "ARRAY", "items": {"type": "OBJECT", "properties": {
    "i": {"type": "INTEGER"}, "a": {"type": "STRING", "enum": ["BUY", "SELL", "HOLD"]},
    "c": {"type": "NUMBER"}, "r": {"type": "STRING"}}, "required": ["i", "a", "c", "r"]}}

SCORE_SYS = ("You screen US stock news for 1-3 trading day trades. BUY only for a concrete, material, NEW "
             "positive catalyst likely to lift the stock soon (earnings/guidance beat, approval, M&A target, "
             "major contract, upgrade). SELL only for a concrete material negative. HOLD for speculation, "
             "old/priced-in news, opinion, ambiguity. c = calibrated confidence 0-1. r = reason, max 25 words, "
             "citing only facts in the item. Return one object per item.")

OVERRIDE_SCHEMA = {"type": "OBJECT", "properties": {
    "set": {"type": "OBJECT", "properties": {
        "max_position_pct": {"type": "NUMBER"}, "hold_days": {"type": "INTEGER"},
        "cash_buffer_pct": {"type": "NUMBER"}, "max_gross_pct": {"type": "NUMBER"},
        "max_positions": {"type": "INTEGER"}, "max_trades_per_day": {"type": "INTEGER"},
        "min_confidence": {"type": "NUMBER"}, "stop_loss_pct": {"type": "NUMBER"},
        "daily_loss_limit_pct": {"type": "NUMBER"}, "min_price": {"type": "NUMBER"},
        "trading_paused": {"type": "BOOLEAN"},
        "allow_only_tickers": {"type": "ARRAY", "items": {"type": "STRING"}}}},
    "ban_add": {"type": "ARRAY", "items": {"type": "STRING"}},
    "ban_remove": {"type": "ARRAY", "items": {"type": "STRING"}},
    "reset": {"type": "BOOLEAN"}}}

OVERRIDE_SYS = ("Convert a portfolio manager's email into rule changes. Fractions for *_pct fields except "
                "stop_loss_pct and daily_loss_limit_pct which are percent numbers (5% -> 5). 'max position 5%' -> "
                "max_position_pct 0.05. Include only fields the email explicitly changes. Output {} if none.")


def cost_usd(tin, tout):
    return round(tin * C.PRICE_IN_PER_M / 1e6 + tout * C.PRICE_OUT_PER_M / 1e6, 6)


FALLBACK_MODELS = ["gemini-3.5-flash-lite", "gemini-3.1-flash-lite"]  # free-tier quota is per model per day


def _body(system, prompt, schema, model):
    gc = {"temperature": 0, "maxOutputTokens": 800, "responseMimeType": "application/json", "responseSchema": schema}
    if "lite" not in model:  # lite models reject thinkingBudget=0
        gc["thinkingConfig"] = {"thinkingBudget": 0}
    return {"systemInstruction": {"parts": [{"text": system}]},
            "contents": [{"role": "user", "parts": [{"text": prompt}]}], "generationConfig": gc}


def call(db, system, prompt, schema, kind):
    key = C.env("GEMINI_API_KEY", required=True)
    models = [C.GEMINI_MODEL] + [m for m in C.env("GEMINI_FALLBACKS", ",".join(FALLBACK_MODELS)).split(",")
                                 if m and m != C.GEMINI_MODEL]
    last = ""
    for model in models:
        r = req("POST", URL.format(m=model), "gemini", headers={"x-goog-api-key": key},
                json=_body(system, prompt, schema, model))
        if r.status_code in (429, 503, 404):  # quota exhausted / overloaded / retired: try the next model
            last = f"{model} {r.status_code}"
            continue
        if r.status_code != 200:
            raise RuntimeError(f"gemini {model} {r.status_code}: {r.text[:200]}")
        j = r.json()
        u = j.get("usageMetadata", {})
        tin, tout = u.get("promptTokenCount", 0), u.get("candidatesTokenCount", 0)
        record_usage(db, kind, tin, tout, model)
        return json.loads(j["candidates"][0]["content"]["parts"][0]["text"])
    raise RuntimeError(f"gemini: all models unavailable ({last})")


def record_usage(db, kind, tin, tout, model=None):
    db.insert("llm_usage", {"kind": kind, "model": model or C.GEMINI_MODEL, "tokens_in": tin, "tokens_out": tout,
                            "cost_usd": cost_usd(tin, tout)})


def score_batch(db, items):
    """items: list of dicts with ticker/source/headline/summary. Returns {index: (action, conf, reason)}."""
    lines = [f"[{n}] {it['ticker']} | {it['source']} | {it['headline'][:160]} | "
             f"{(it.get('summary') or '')[:C.SNIPPET_CHARS]}" for n, it in enumerate(items)]
    res = call(db, SCORE_SYS, "\n".join(lines), SCORE_SCHEMA, "score")
    out = {}
    for d in res if isinstance(res, list) else []:
        if isinstance(d.get("i"), int) and 0 <= d["i"] < len(items):
            out[d["i"]] = (d["a"], max(0.0, min(1.0, float(d["c"]))), str(d["r"])[:200])
    return out


def parse_override(db, subject, body):
    res = call(db, OVERRIDE_SYS, f"Subject: {subject}\n\n{body[:2000]}", OVERRIDE_SCHEMA, "override")
    return res if isinstance(res, dict) else {}
