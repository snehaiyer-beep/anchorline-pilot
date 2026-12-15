"""Email rule overrides: strict sender allowlist + SPF/DKIM check -> bounded schema -> audit trail."""
import hashlib
import re
from email.utils import parseaddr

from . import config as C
from . import llm, mailer
from . import rules as R


def sender_allowed(from_header, allowed):
    addr = parseaddr(from_header or "")[1].strip().lower()
    allowed = [allowed] if isinstance(allowed, str) else list(allowed or [])
    return bool(addr) and addr in {a.strip().lower() for a in allowed if a}


def allowed_senders(db):
    """The configured override sender plus any extra addresses opted in on the dashboard."""
    base = C.env("OVERRIDE_SENDER_EMAIL", required=True)
    try:
        extra = [r["email"] for r in db.select("extra_emails") if r.get("can_send_override")]
    except Exception:  # table not created yet -> base sender only
        extra = []
    return [base] + extra


def auth_check(msg, mode=None):
    """Trust only Authentication-Results stamped by our own mail host (a sender can forge others)."""
    mode = mode or C.REQUIRE_AUTH
    if mode == "off":
        return True, "auth check off"
    host = C.env("AUTHSERV_ID", "mx.google.com").lower()
    hdr = " ".join(h for h in (msg.get_all("Authentication-Results") or []) if h.strip().lower().startswith(host)).lower()
    passed = any(f"{k}=pass" in hdr for k in ("dmarc", "dkim", "spf"))
    failed = any(f"{k}={v}" in hdr for k in ("dmarc", "dkim", "spf") for v in ("fail", "softfail"))
    ok = passed and "dmarc=fail" not in hdr if mode == "strict" else not (failed and not passed)
    return ok, hdr[:300] or "no trusted auth header"


def body_text(msg):
    for part in msg.walk() if msg.is_multipart() else [msg]:
        if part.get_content_type() == "text/plain":
            t = (part.get_payload(decode=True) or b"").decode(part.get_content_charset() or "utf-8", "replace")
            t = re.split(r"\n\s*On .{5,80}wrote:", t)[0]
            return "\n".join(l for l in t.splitlines() if not l.startswith(">"))[:2000].strip()
    return ""


def heuristic_parse(text):
    """Small regex fallback used only if the LLM call fails."""
    s, t = {}, text.lower()
    if m := re.search(r"(?:max|cap|limit|exceed)[^.\d]{0,50}?(\d+(?:\.\d+)?)\s*%", t):
        s["max_position_pct"] = float(m.group(1)) / 100
    if m := re.search(r"hold[^.\d]{0,30}?(\d)\s*(?:trading\s*)?days?", t) or re.search(r"(\d)\s*(?:trading\s*)?days?[^.]{0,20}hold", t):
        s["hold_days"] = int(m.group(1))
    if re.search(r"\b(pause|halt|stop trading|suspend)\b", t):
        s["trading_paused"] = True
    elif re.search(r"\bresume\b", t):
        s["trading_paused"] = False
    return {"set": s} if s else {}


def process(db, msgs, allowed, reply=mailer.send):
    seen = {r["message_id"] for r in db.select("overrides", select="message_id")}
    done = []
    for m in msgs:
        if m["X-Anchorline-System"]:
            continue  # our own report/reply landed back in the inbox
        mid =(m["Message-ID"] or "").strip() or hashlib.sha1(bytes(str(m["Date"]) + str(m["Subject"]), "utf8")).hexdigest()
        if mid in seen:
            continue
        sender, subj, body = parseaddr(m["From"] or "")[1].lower(), (m["Subject"] or "")[:200], body_text(m)
        base = {"message_id": mid, "sender": sender, "subject": subj, "body": body[:2000]}
        if not sender_allowed(m["From"], allowed):
            # privacy: keep only the sender's domain, never the subject or body of other people's mail
            db.insert("overrides", {"message_id": mid, "sender": "@" + sender.split("@")[-1], "status": "quarantined",
                                    "reason": "sender_not_allowed"}, on_conflict="message_id", ignore=True)
            continue
        ok, detail = auth_check(m)
        if not ok:
            db.insert("overrides", base | {"status": "quarantined", "reason": "auth_failed", "auth_detail": detail},
                      on_conflict="message_id", ignore=True)
            continue
        try:
            patch = llm.parse_override(db, subj, body)
        except Exception:
            patch = heuristic_parse(f"{subj}\n{body}")
        cur = R.effective_rules(db.select("active_rules"))
        clean, reset, errs = R.validate_patch(patch, cur)
        if not clean and not reset:
            reason = "; ".join(errs) or "no recognised rule change"
            rows = db.insert("overrides", base | {"status": "rejected", "reason": reason, "parsed": patch,
                             "auth_detail": detail}, on_conflict="message_id", ignore=True)
            msg = f"No rule was changed. Reason: {reason}"
        else:
            rows = db.insert("overrides", base | {"status": "applied", "reason": "; ".join(errs) or None,
                             "parsed": {"set": clean, "reset": reset}, "auth_detail": detail},
                             on_conflict="message_id", ignore=True)
            if rows:
                if reset:
                    db.delete("active_rules", key="neq.__none__")
                db.insert("active_rules", [{"key": k, "value": v, "override_id": rows[0]["id"]} for k, v in clean.items()],
                          on_conflict="key", merge=True)
            msg = "Applied from the next cycle: " + ", ".join(f"{k}={v}" for k, v in clean.items()) + \
                  (" (all overrides reset first)" if reset else "") + (f". Rejected: {'; '.join(errs)}" if errs else "")
        if rows:
            done.append(msg)
            try:
                reply(sender, f"Re: {subj}", msg, in_reply_to=mid)
            except Exception as ex:
                print("reply failed:", ex)
    return done


def poll(db):
    allowed = allowed_senders(db)
    return process(db, mailer.fetch_recent(allowed), allowed)
