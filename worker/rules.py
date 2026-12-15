"""Rule schema: defaults, hard bounds, validation. Overrides can never exceed HARD limits."""
import re

HARD_MAX_POS_PCT = 0.10   # brief: no stock > 10% of portfolio
HARD_MAX_HOLD_DAYS = 3    # brief: sold within three trading days

DEFAULT_RULES = {
    "max_position_pct": 0.08,   # below the 10% cap to leave slippage headroom
    "hold_days": 3,
    "cash_buffer_pct": 0.10,
    "max_gross_pct": 0.80,
    "max_positions": 10,
    "max_trades_per_day": 8,
    "min_confidence": 0.65,
    "stop_loss_pct": 4.0,
    "daily_loss_limit_pct": 3.0,
    "min_price": 5.0,
    "min_avg_volume": 50000,    # IEX-feed volume (a few % of consolidated)
    "cooldown_hours": 24,
    "trading_paused": False,
    "banned_tickers": [],
    "allow_only_tickers": [],
}
BOUNDS = {  # (min, max, is_int)
    "max_position_pct": (0.005, HARD_MAX_POS_PCT, False),
    "hold_days": (1, HARD_MAX_HOLD_DAYS, True),
    "cash_buffer_pct": (0.02, 0.5, False),
    "max_gross_pct": (0.1, 0.95, False),
    "max_positions": (1, 20, True),
    "max_trades_per_day": (0, 30, True),
    "min_confidence": (0.5, 0.95, False),
    "stop_loss_pct": (0.5, 20, False),
    "daily_loss_limit_pct": (0.5, 20, False),
    "min_price": (1, 1000, False),
    "min_avg_volume": (0, 1e8, False),
    "cooldown_hours": (0, 72, False),
}
LISTS = ("banned_tickers", "allow_only_tickers")
TICKER_RE = re.compile(r"^[A-Z][A-Z.]{0,5}$")


def _num(v, lo, hi, is_int):
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise ValueError("not a number")
    if not lo <= v <= hi:
        raise ValueError(f"out of bounds [{lo}, {hi}]")
    return int(v) if is_int else float(v)


def _tickers(v):
    if not isinstance(v, list) or len(v) > 50:
        raise ValueError("must be a list of <=50 tickers")
    out = [str(x).strip().upper() for x in v]
    if not all(TICKER_RE.match(x) for x in out):
        raise ValueError("invalid ticker symbol")
    return sorted(set(out))


def validate_patch(patch: dict, current: dict | None = None):
    """patch = {set:{k:v}, ban_add:[..], ban_remove:[..], reset:bool}
    Returns (clean_set, reset, errors). Out-of-bounds values are rejected, not clamped."""
    current = current or DEFAULT_RULES
    clean, errors = {}, []
    if not isinstance(patch, dict):
        return {}, False, ["patch is not an object"]
    for k, v in (patch.get("set") or {}).items():
        try:
            if k in BOUNDS:
                clean[k] = _num(v, *BOUNDS[k])
            elif k == "trading_paused":
                if not isinstance(v, bool):
                    raise ValueError("must be true/false")
                clean[k] = v
            elif k in LISTS:
                clean[k] = _tickers(v)
            else:
                raise ValueError("unknown rule")
        except ValueError as e:
            errors.append(f"{k}: {e}")
    for key, field in (("ban_add", True), ("ban_remove", False)):
        vals = patch.get(key)
        if vals:
            try:
                vals = _tickers(vals)
                base = set(clean.get("banned_tickers", current.get("banned_tickers", [])))
                clean["banned_tickers"] = sorted(base | set(vals) if field else base - set(vals))
            except ValueError as e:
                errors.append(f"{key}: {e}")
    return clean, bool(patch.get("reset")), errors


def effective_rules(rows: list[dict]) -> dict:
    """Defaults + stored overrides, re-validated (defence in depth) and clamped to hard caps."""
    rules = dict(DEFAULT_RULES)
    for r in rows:
        clean, _, errs = validate_patch({"set": {r["key"]: r["value"]}}, rules)
        if not errs:
            rules.update(clean)
    rules["max_position_pct"] = min(rules["max_position_pct"], HARD_MAX_POS_PCT)
    rules["hold_days"] = min(rules["hold_days"], HARD_MAX_HOLD_DAYS)
    return rules
