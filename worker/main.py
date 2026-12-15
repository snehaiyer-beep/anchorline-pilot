"""Entry point: python -m worker.main [cycle|report|mail|loop]"""
import sys
import time
from datetime import datetime, timedelta, timezone

from . import config as C
from . import mailer, overrides, report
from .alpaca import Alpaca
from .db import DB
from .engine import Engine


def alert(db, ex):
    """Email the recipient on worker failure, at most once per hour."""
    last = db.get_state("last_alert")
    if last and datetime.fromisoformat(last) > datetime.now(timezone.utc) - timedelta(hours=1):
        return
    try:
        mailer.send(C.env("REPORT_RECIPIENT_EMAIL", required=True), "Anchorline worker ALERT", f"Cycle failed: {ex!r}")
        db.set_state("last_alert", datetime.now(timezone.utc).isoformat())
    except Exception as e:
        print("alert failed:", e)


def poll_mail(db):
    try:
        for m in overrides.poll(db):
            print("override:", m)
    except Exception as ex:  # mail trouble must never stop trading
        print("mail poll error:", ex)


def cycle():
    db, alp = DB(), Alpaca()
    try:
        poll_mail(db)
        res = Engine(db, alp).run()
        db.heartbeat(True, str(res))
        print(res)
    except Exception as ex:
        db.heartbeat(False, repr(ex))
        alert(db, ex)
        raise
    finally:
        db.flush_api_usage()


def daily_report():
    db, alp = DB(), Alpaca()
    poll_mail(db)
    print(report.send_daily(db, alp, force="--force" in sys.argv))
    db.flush_api_usage()


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "cycle"
    if cmd == "cycle":
        cycle()
    elif cmd == "report":
        daily_report()
    elif cmd == "mail":
        d = DB()
        poll_mail(d)
        d.flush_api_usage()
    elif cmd == "loop":  # for a free always-on host (Render/Fly): cycle every 5 min
        while True:
            try:
                cycle()
            except Exception as e:
                print("cycle error:", e)
            now = datetime.now(timezone.utc)
            if now.hour >= 14 and now.weekday() < 5:  # backup for the scheduled report; send_daily is once-per-day
                try:
                    print(report.send_daily(DB(), Alpaca()))
                except Exception as e:
                    print("report error:", e)
            time.sleep(300)
