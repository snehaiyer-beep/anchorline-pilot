"""SMTP send + IMAP read (Gmail app password). Reads never change mailbox state (BODY.PEEK)."""
import email
import imaplib
import smtplib
from datetime import date, timedelta
from email.message import EmailMessage

from .config import env


def blocked_recipients():
    """Addresses the system must never email (NO_SEND_TO, comma-separated)."""
    return {a.strip().lower() for a in env("NO_SEND_TO", "").split(",") if a.strip()}


def send(to, subject, text, html=None, in_reply_to=None):
    """Returns False (and sends nothing) if every recipient is on the NO_SEND_TO block-list."""
    addrs = list(to) if isinstance(to, (list, tuple, set)) else [to]
    block = blocked_recipients()
    addrs = [a for a in addrs if a and a.strip().lower() not in block]
    if not addrs:
        print("send skipped: all recipients are on NO_SEND_TO")
        return False
    m = EmailMessage()
    to = ", ".join(addrs)
    m["From"], m["To"], m["Subject"] = env("MAIL_USER", required=True), to, subject
    m["X-Anchorline-System"] = "1"  # lets the poller skip our own mail (reports, replies) and avoid loops
    if in_reply_to:
        m["In-Reply-To"] = m["References"] = in_reply_to
    m.set_content(text)
    if html:
        m.add_alternative(html, subtype="html")
    with smtplib.SMTP_SSL(env("SMTP_HOST", "smtp.gmail.com"), int(env("SMTP_PORT", "465"))) as s:
        s.login(env("MAIL_USER", required=True), env("MAIL_APP_PASSWORD", required=True))
        s.send_message(m)
    return True


def fetch_recent(senders, days=3, folders=("INBOX", "[Gmail]/Spam")):
    """Recent messages whose From matches one of `senders` (oldest first). The filter runs on the
    mail server, so other mail in the mailbox is never downloaded or stored. Spam is included so a
    mis-filed override is not missed."""
    out, seen = [], set()
    since = (date.today() - timedelta(days=days)).strftime("%d-%b-%Y")
    imap = imaplib.IMAP4_SSL(env("IMAP_HOST", "imap.gmail.com"))
    imap.login(env("MAIL_USER", required=True), env("MAIL_APP_PASSWORD", required=True))
    try:
        for f in folders:
            if imap.select(f'"{f}"', readonly=True)[0] != "OK":
                continue
            for addr in senders:
                _, ids = imap.search(None, "SINCE", since, "FROM", f'"{addr}"')
                for i in ids[0].split():
                    _, data = imap.fetch(i, "(BODY.PEEK[])")
                    m = email.message_from_bytes(data[0][1])
                    key = m["Message-ID"] or (f, i)
                    if key not in seen:
                        seen.add(key)
                        out.append(m)
    finally:
        imap.logout()
    out.sort(key=lambda m: email.utils.parsedate_to_datetime(m["Date"]).timestamp() if m["Date"] else 0)
    return out
