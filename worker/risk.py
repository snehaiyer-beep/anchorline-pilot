"""Pure risk logic: sizing, entry gates, exit timing, source-trust update. No I/O, fully unit-tested."""
import math
from .rules import HARD_MAX_POS_PCT

SLIPPAGE = 1.005  # assume fills up to 0.5% above last price


def size_position(equity, cash, price, held_value, conf, trust, rules, gross_open=0.0) -> int:
    """Whole-share quantity that never breaks the position cap, cash buffer or gross-exposure cap."""
    if price <= 0 or equity <= 0:
        return 0
    cap_pct = min(HARD_MAX_POS_PCT, rules["max_position_pct"])
    cap_val = equity * cap_pct
    scale = min(1.0, max(0.3, conf * (0.5 + trust)))
    target = cap_val * scale
    room = cap_val - held_value
    avail_cash = cash - equity * rules["cash_buffer_pct"]
    gross_room = equity * rules["max_gross_pct"] - gross_open
    value = min(target, room, avail_cash, gross_room)
    if value <= 0:
        return 0
    return max(0, math.floor(value / (price * SLIPPAGE)))


def cash_ok(cash, buying_power, order_value, equity, rules) -> bool:
    """Order must leave cash >= buffer (and cash > 0) and fit in buying power."""
    return (order_value <= buying_power and cash - order_value >= equity * rules["cash_buffer_pct"]
            and cash - order_value > 0)


def entry_blocked(ticker, conf, rules, *, open_tickers, n_open, trades_today, in_cooldown,
                  daily_loss_pct=0.0, kill=False):
    """Return a reason string if a new entry is not allowed, else None."""
    if kill:
        return "kill_switch"
    if rules["trading_paused"]:
        return "trading_paused"
    if daily_loss_pct <= -rules["daily_loss_limit_pct"]:
        return "daily_loss_limit"
    if ticker in rules["banned_tickers"]:
        return "banned_ticker"
    if rules["allow_only_tickers"] and ticker not in rules["allow_only_tickers"]:
        return "not_in_allowlist"
    if conf < rules["min_confidence"]:
        return "low_confidence"
    if ticker in open_tickers:
        return "already_held"
    if n_open >= rules["max_positions"]:
        return "max_positions"
    if trades_today >= rules["max_trades_per_day"]:
        return "max_trades_today"
    if in_cooldown:
        return "cooldown"
    return None


def exit_reason(entry_day, today, cal, hold_days, *, past_exit_time, window_end=None):
    """cal = sorted list of trading-day strings. Entry day counts as day 1.
    Overdue -> exit now. On the final allowed day -> exit once past_exit_time (late session)."""
    if window_end and today >= window_end and past_exit_time:
        return "window_end"
    try:
        n = cal.index(today) - cal.index(entry_day) + 1
    except ValueError:  # day missing from calendar: be conservative
        n = hold_days
    if n > hold_days:
        return "hold_limit_overdue"
    if n == hold_days and past_exit_time:
        return "hold_limit"
    return None


def update_trust(old, pnl_pct, lr=0.2):
    """EMA toward an outcome score: -3% -> 0.0, 0% -> 0.5, +3% -> 1.0."""
    outcome = min(1.0, max(0.0, 0.5 + pnl_pct / 6.0))
    return round(min(1.0, max(0.0, (1 - lr) * old + lr * outcome)), 4)
