from worker import risk
from worker import rules as R

RULES = dict(R.DEFAULT_RULES)
CAL = ["2026-12-14", "2026-12-15", "2026-12-16", "2026-12-17", "2026-12-18", "2026-12-21"]


def test_position_never_exceeds_10pct_even_with_max_everything():
    r = dict(RULES, max_position_pct=0.5)  # even a bad rules dict is capped by the hard limit
    for price in (3.17, 50, 187.3, 999):
        qty = risk.size_position(100_000, 100_000, price, 0, 1.0, 1.0, r)
        assert qty * price <= 100_000 * 0.10


def test_effective_rules_clamp_to_hard_caps():
    eff = R.effective_rules([{"key": "max_position_pct", "value": 0.5}, {"key": "hold_days", "value": 9}])
    assert eff["max_position_pct"] <= 0.10 and eff["hold_days"] <= 3


def test_existing_holding_counts_toward_cap():
    assert risk.size_position(100_000, 100_000, 100, 8_000, 1.0, 1.0, RULES) == 0  # 8% cap already used


def test_zero_cash_and_buffer():
    assert risk.size_position(100_000, 0, 50, 0, 1, 1, RULES) == 0
    assert risk.size_position(100_000, 10_000, 50, 0, 1, 1, RULES) == 0  # exactly at the 10% buffer
    assert not risk.cash_ok(12_000, 12_000, 5_000, 100_000, RULES)       # would dip below buffer
    assert not risk.cash_ok(5_000, 5_000, 5_000, 100_000, RULES)         # would hit zero
    assert risk.cash_ok(50_000, 50_000, 5_000, 100_000, RULES)


def test_gross_exposure_cap():
    assert risk.size_position(100_000, 100_000, 100, 0, 1, 1, RULES, gross_open=79_500) <= 5


def test_exit_three_trading_days():
    f = lambda e, t, past=True: risk.exit_reason(e, t, CAL, 3, past_exit_time=past)
    assert f("2026-12-14", "2026-12-14") is None
    assert f("2026-12-14", "2026-12-15") is None
    assert f("2026-12-14", "2026-12-16", past=False) is None       # day 3, before exit time
    assert f("2026-12-14", "2026-12-16", past=True) == "hold_limit"  # day 3, late session
    assert f("2026-12-14", "2026-12-17", past=False) == "hold_limit_overdue"


def test_exit_skips_non_trading_days():
    cal = ["2026-12-23", "2026-12-24", "2026-12-28"]  # holiday gap: 25th closed, weekend
    assert risk.exit_reason("2026-12-23", "2026-12-28", cal, 3, past_exit_time=True) == "hold_limit"


def test_window_end_flatten():
    assert risk.exit_reason("2026-12-18", "2026-12-18", CAL, 3, past_exit_time=True, window_end="2026-12-18") == "window_end"
    assert risk.exit_reason("2026-12-18", "2026-12-18", CAL, 3, past_exit_time=False, window_end="2026-12-18") is None


def test_entry_gates():
    st = dict(open_tickers=set(), n_open=0, trades_today=0, in_cooldown=False)
    assert risk.entry_blocked("AAPL", 0.9, RULES, **st) is None
    assert risk.entry_blocked("AAPL", 0.5, RULES, **st) == "low_confidence"
    assert risk.entry_blocked("AAPL", 0.9, RULES, **st, kill=True) == "kill_switch"
    assert risk.entry_blocked("AAPL", 0.9, RULES, **st, daily_loss_pct=-3.5) == "daily_loss_limit"
    assert risk.entry_blocked("AAPL", 0.9, dict(RULES, banned_tickers=["AAPL"]), **st) == "banned_ticker"
    assert risk.entry_blocked("AAPL", 0.9, RULES, **{**st, "n_open": 10}) == "max_positions"
    assert risk.entry_blocked("AAPL", 0.9, RULES, **{**st, "in_cooldown": True}) == "cooldown"


def test_source_trust_update_moves_the_right_way():
    assert risk.update_trust(0.5, 3.0) > 0.5
    assert risk.update_trust(0.5, -3.0) < 0.5
    t = 0.5
    for _ in range(10):
        t = risk.update_trust(t, -4)
    assert 0 <= t < 0.2  # a source that keeps being wrong counts for less
