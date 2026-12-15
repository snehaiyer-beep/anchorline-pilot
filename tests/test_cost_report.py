from tests.conftest import FakeDB
from worker import llm, news, prefilter, report


def test_cost_formula():
    assert llm.cost_usd(1_000_000, 0) == 0.30
    assert llm.cost_usd(0, 1_000_000) == 2.50


def test_token_usage_is_logged_with_cost():
    db = FakeDB()
    llm.record_usage(db, "score", 1200, 150)
    row = db.t["llm_usage"][0]
    assert row["tokens_in"] == 1200 and row["tokens_out"] == 150 and row["cost_usd"] == llm.cost_usd(1200, 150)


def base(**kw):
    d = {"date": "2026-12-15", "equity": 100_000, "cash": 100_000, "last_equity": 100_000, "positions": [],
         "opened": [], "closed": [], "open_trades": [], "closed_total": 0, "overrides": [], "rule_changes": {},
         "n_articles": 12, "article_reasons": {"filtered:no_catalyst": 9, "scored:hold": 3},
         "cost": 0.0123, "tokens": 4200, "heartbeat": {"ts": "2026-12-15T13:55:00", "ok": True}}
    return d | kw


def test_zero_trade_report_explains_why():
    subject, text, html = report.build(base())
    assert "No trade was opened" in text and "no_catalyst" in text
    assert "$0.0123" in text and "<pre" in html and "2026-12-15" in subject


def test_report_lists_trades_with_source_links():
    t = {"ticker": "ABC", "qty": 50, "entry_price": 20.0, "rationale": "Earnings beat | ABC beats", "source_url": "https://example.com/a"}
    c = {"ticker": "XYZ", "pnl": 120.5, "pnl_pct": 2.4, "exit_reason": "hold_limit", "rationale": "r", "source_url": "https://example.com/b"}
    _, text, html = report.build(base(opened=[t], closed=[c], closed_total=1))
    assert "BUY ABC" in text and "https://example.com/a" in text and "+120.50" in text
    assert "href='https://example.com/b'" in html


def test_report_with_no_news_at_all():
    _, text, _ = report.build(base(n_articles=0, article_reasons={}))
    assert "No news or filings were screened" in text


def test_prefilter_and_dedupe():
    assert prefilter.catalyst_score("Acme beats estimates, raises guidance") >= 2
    assert prefilter.catalyst_score("Top 5 stocks to buy now") == 0
    assert prefilter.catalyst_score("Local weather update") == 0
    assert news.norm_hash("Acme BEATS estimates!", "ACM") == news.norm_hash("acme beats estimates", "ACM")
    assert prefilter.url_ok(200) and prefilter.url_ok(403) and not prefilter.url_ok(404) and not prefilter.url_ok(0)


def test_report_recipients_include_mentor_copies(monkeypatch):
    monkeypatch.setenv("REPORT_RECIPIENT_EMAIL", "squad_1@pg27.mesaschool.co")
    db = FakeDB()
    db.insert("extra_emails", [{"email": "mentor@x.org", "can_receive_report": True},
                               {"email": "no@x.org", "can_receive_report": False}])
    assert report.recipients(db) == ["squad_1@pg27.mesaschool.co", "mentor@x.org"]
    assert report.recipients(FakeDB()) == ["squad_1@pg27.mesaschool.co"]


def test_no_send_to_blocklist_never_emails_brief_address(monkeypatch):
    from worker import mailer
    sent = []

    class FakeSMTP:
        def __init__(self, *a, **k): pass
        def __enter__(self): return self
        def __exit__(self, *a): pass
        def login(self, *a): pass
        def send_message(self, m): sent.append(m["To"])

    monkeypatch.setattr(mailer.smtplib, "SMTP_SSL", FakeSMTP)
    monkeypatch.setenv("MAIL_USER", "me@x.org"); monkeypatch.setenv("MAIL_APP_PASSWORD", "x")
    monkeypatch.setenv("NO_SEND_TO", "Squad_1@pg27.mesaschool.co")
    assert mailer.send("squad_1@pg27.mesaschool.co", "s", "t") is False and not sent       # blocked entirely
    assert mailer.send(["squad_1@pg27.mesaschool.co", "ok@x.org"], "s", "t") is True
    assert sent == ["ok@x.org"]                                                            # only the allowed one
