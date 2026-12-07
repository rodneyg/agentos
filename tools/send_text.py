#!/usr/bin/env python3
"""send_text.py: the one shared way for every bot to send a text message.

Order (Rodney, Dec 4 2026): 1) the computer's own messaging first (iMessage through the Mac Mini's
Messages app, the same line Instinct uses); 2) only when that cannot deliver (recipient not on iMessage,
Messages errors or times out, delivery error in chat.db) fall back to the programmable 313 number through
the provider API (Twilio or Telnyx). Credentials live in one file, config/sms_provider.env (chmod 600).

HARD RULE: a text to a real person (anyone other than Rodney's own agents Instinct and Dots, or Rodney
himself) needs Rodney's explicit approval first. The caller must pass --approved-by <reference>, for
example the approval card id or his message id. No reference, no send (exit 2), in dry-run too.

Usage:
  send_text.py --to +13135551212 --message "text" [--media URL_OR_PATH] [--approved-by REF] [--dry-run]
  send_text.py --to Instinct --message-file body.txt
Options: --force-provider (skip iMessage), --no-fallback (iMessage only), --allow-duplicate.
Exit: 0 sent (or dry-run ok), 2 refused or bad usage, 3 every route failed.
Every attempt is logged to state/sms_log.tsv (no message bodies, only length and hash).
Secrets are never printed or logged.
"""
import argparse, base64, datetime, fcntl, hashlib, json, os, re, shutil, sqlite3, stat, subprocess, sys
import tempfile, time, urllib.error, urllib.parse, urllib.request
from pathlib import Path
from zoneinfo import ZoneInfo

HOME = Path.home()
Q = Path(os.environ.get("AGENT_QUEUE", HOME / "agent-queue"))
ET = ZoneInfo("America/Detroit")
ENV_FILE = Path(os.environ.get("SEND_TEXT_ENV", Q / "config" / "sms_provider.env"))
LOG = Path(os.environ.get("SEND_TEXT_LOG", Q / "state" / "sms_log.tsv"))
CHAT_DB = Path(os.environ.get("SEND_TEXT_CHAT_DB", HOME / "Library" / "Messages" / "chat.db"))
OSA = os.environ.get("SEND_TEXT_OSA_BIN", "/usr/bin/osascript")
SEND_TIMEOUT = int(os.environ.get("SEND_TEXT_OSA_TIMEOUT", "60"))
VERIFY_SECONDS = int(os.environ.get("SEND_TEXT_VERIFY_SECONDS", "20"))
HEADER = ["time_et", "mode", "to", "class", "approved_by", "route", "result", "len", "sha12", "detail"]

# Internal recipients that never need approval (Rodney's own agents, and Rodney's own number for system alerts).
INTERNAL = {
    "+15555550101": "Instinct",
    "+15555550102": "Dots",
    "+15555550103": "rodney-self",
}
ALIASES = {"instinct": "+15555550101", "dots": "+15555550102", "rodney": "+15555550103", "rodney-self": "+15555550103"}
BAD_REFS = {"", "none", "n/a", "na", "self", "agent", "bot", "yes", "ok", "approved", "todo", "tbd", "null"}


def now_et():
    return datetime.datetime.now(ET).strftime("%Y-%m-%d %H:%M:%S ET")


def normalize(raw):
    s = (raw or "").strip()
    if s.lower() in ALIASES:
        return ALIASES[s.lower()]
    digits = re.sub(r"[^0-9+]", "", s)
    if digits.startswith("+"):
        d = "+" + re.sub(r"\D", "", digits)
    else:
        d = re.sub(r"\D", "", digits)
        if len(d) == 10:
            d = "+1" + d
        elif len(d) == 11 and d.startswith("1"):
            d = "+" + d
        else:
            d = "+" + d if d else ""
    return d if re.fullmatch(r"\+[1-9][0-9]{7,14}", d) else ""


def load_env(path=ENV_FILE):
    """Return (dict, problem). Never prints values."""
    if not path.exists():
        return {}, "missing credentials file " + str(path)
    mode = stat.S_IMODE(path.stat().st_mode)
    if mode & 0o077:
        return {}, "credentials file must be chmod 600 (is %o)" % mode
    out = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        out[k.strip()] = v.strip().strip('"').strip("'")
    return out, ""


def sha12(msg):
    return hashlib.sha256(msg.encode("utf-8")).hexdigest()[:12]


def log_row(mode, to, cls, ref, route, result, msg, detail=""):
    LOG.parent.mkdir(parents=True, exist_ok=True)
    new = not LOG.exists() or LOG.stat().st_size == 0
    detail = re.sub(r"\s+", " ", str(detail))[:240]
    row = [now_et(), mode, to, cls, ref or "-", route, result, str(len(msg)), sha12(msg), detail]
    with open(LOG, "a", encoding="utf-8") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        if new:
            f.write("\t".join(HEADER) + "\n")
        f.write("\t".join(c.replace("\t", " ") for c in row) + "\n")
        fcntl.flock(f, fcntl.LOCK_UN)


def recent_duplicate(to, msg, minutes=1440):
    if not LOG.exists():
        return False
    cutoff = datetime.datetime.now(ET) - datetime.timedelta(minutes=minutes)
    h = sha12(msg)
    for line in LOG.read_text(encoding="utf-8").splitlines()[1:]:
        c = line.split("\t")
        if len(c) < 10 or c[1] != "live" or c[2] != to or c[8] != h or c[6] != "sent":
            continue
        try:
            t = datetime.datetime.strptime(c[0].replace(" ET", ""), "%Y-%m-%d %H:%M:%S").replace(tzinfo=ET)
        except ValueError:
            continue
        if t >= cutoff:
            return True
    return False


def fetch_media(media, download=True):
    """Return (local_path_or_None, public_url_or_None, tmpdir_or_None)."""
    if not media:
        return None, None, None
    if re.match(r"https?://", media):
        if not download:
            return None, media, None
        tmp = tempfile.mkdtemp(prefix="send_text_")
        name = os.path.basename(urllib.parse.urlparse(media).path) or "media.bin"
        dest = os.path.join(tmp, name)
        req = urllib.request.Request(media, headers={"User-Agent": "send_text/1.0"})
        with urllib.request.urlopen(req, timeout=30) as r, open(dest, "wb") as f:
            shutil.copyfileobj(r, f)
        return dest, media, tmp
    p = Path(media).expanduser()
    if not p.is_file():
        raise FileNotFoundError("media file not found: " + media)
    return str(p), None, None


# ---------- Step 1: iMessage through the Mini's Messages app ----------
def _max_rowid():
    try:
        con = sqlite3.connect("file:%s?mode=ro" % CHAT_DB, uri=True, timeout=3)
        v = con.execute("select coalesce(max(rowid),0) from message").fetchone()[0]
        con.close()
        return v
    except Exception:
        return None


def _delivery_state(to, after_rowid):
    """Return ('ok'|'error'|'pending'|'unknown', note) for the newest outgoing message to `to`."""
    if after_rowid is None:
        return "unknown", "chat.db not readable"
    try:
        con = sqlite3.connect("file:%s?mode=ro" % CHAT_DB, uri=True, timeout=3)
        rows = con.execute(
            "select m.error, m.is_sent, m.is_delivered, m.service from message m join handle h on h.rowid=m.handle_id "
            "where m.rowid>? and m.is_from_me=1 and h.id=? order by m.rowid desc", (after_rowid, to)).fetchall()
        con.close()
    except Exception as e:  # noqa: BLE001
        return "unknown", "chat.db read failed: " + type(e).__name__
    if not rows:
        return "pending", "no outgoing row yet"
    if any(r[0] for r in rows):
        return "error", "Messages delivery error code %s" % next(r[0] for r in rows if r[0])
    if any(r[1] or r[2] for r in rows):
        return "ok", "service=%s" % rows[0][3]
    return "pending", "not marked sent yet"


def send_imessage(to, msg, media_path):
    if not Path(OSA).exists():
        return False, "osascript not available"
    before = _max_rowid()
    script = ('on run argv\n set t to item 1 of argv\n set h to item 2 of argv\n set mp to item 3 of argv\n'
              ' tell application "Messages"\n  set s to 1st account whose service type = iMessage\n'
              '  set p to participant h of s\n  if t is not "" then send t to p\n'
              '  if mp is not "" then send (POSIX file mp) to p\n end tell\nend run\n')
    try:
        r = subprocess.run([OSA, "-", msg, to, media_path or ""], input=script, capture_output=True, text=True, timeout=SEND_TIMEOUT)
    except subprocess.TimeoutExpired:
        return False, "Messages did not answer within %ss" % SEND_TIMEOUT
    if r.returncode != 0:
        return False, "osascript exit %s: %s" % (r.returncode, (r.stderr or "").strip()[:120])
    deadline = time.time() + VERIFY_SECONDS
    state, note = "pending", ""
    while time.time() < deadline:
        state, note = _delivery_state(to, before)
        if state in ("ok", "error"):
            break
        time.sleep(1.5)
    if state == "error":
        return False, note
    if state == "ok":
        return True, note
    if state == "unknown":
        return True, "sent by Messages, delivery not verifiable (" + note + ")"
    return False, "no delivery confirmation within %ss (%s)" % (VERIFY_SECONDS, note)


# ---------- Step 2: provider API (Twilio or Telnyx) ----------
def _http(url, data, headers, timeout=30):
    req = urllib.request.Request(url, data=data, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read().decode("utf-8") or "{}")
    except urllib.error.HTTPError as e:
        try:
            body = json.loads(e.read().decode("utf-8") or "{}")
        except Exception:  # noqa: BLE001
            body = {}
        return e.code, body


def send_provider(to, msg, public_media_url, env):
    prov = (env.get("SMS_PROVIDER") or "").lower()
    if prov == "twilio":
        sid = env.get("TWILIO_ACCOUNT_SID", "")
        ksid, ksec, tok = env.get("TWILIO_API_KEY_SID", ""), env.get("TWILIO_API_KEY_SECRET", ""), env.get("TWILIO_AUTH_TOKEN", "")
        frm = env.get("TWILIO_FROM_NUMBER", "")
        user, pw = (ksid, ksec) if ksid and ksec else (sid, tok)
        if not (sid and user and pw and frm):
            return False, "twilio credentials incomplete in sms_provider.env (need TWILIO_ACCOUNT_SID, key or token, TWILIO_FROM_NUMBER)", ""
        base = os.environ.get("SEND_TEXT_API_BASE", "https://api.twilio.com")
        form = {"From": frm, "To": to, "Body": msg}
        if public_media_url:
            form["MediaUrl"] = public_media_url
        hdr = {"Authorization": "Basic " + base64.b64encode(("%s:%s" % (user, pw)).encode()).decode(),
               "Content-Type": "application/x-www-form-urlencoded"}
        code, body = _http("%s/2010-04-01/Accounts/%s/Messages.json" % (base, sid), urllib.parse.urlencode(form).encode(), hdr)
        if code in (200, 201) and body.get("sid"):
            return True, "twilio status=%s" % body.get("status"), body["sid"]
        return False, "twilio http %s code=%s %s" % (code, body.get("code"), str(body.get("message", ""))[:100]), ""
    if prov == "telnyx":
        key, frm = env.get("TELNYX_API_KEY", ""), env.get("TELNYX_FROM_NUMBER", "")
        if not (key and frm):
            return False, "telnyx credentials incomplete in sms_provider.env (need TELNYX_API_KEY, TELNYX_FROM_NUMBER)", ""
        base = os.environ.get("SEND_TEXT_API_BASE", "https://api.telnyx.com")
        payload = {"from": frm, "to": to, "text": msg}
        if env.get("TELNYX_MESSAGING_PROFILE_ID"):
            payload["messaging_profile_id"] = env["TELNYX_MESSAGING_PROFILE_ID"]
        if public_media_url:
            payload["media_urls"] = [public_media_url]
            payload["type"] = "MMS"
        hdr = {"Authorization": "Bearer " + key, "Content-Type": "application/json"}
        code, body = _http(base + "/v2/messages", json.dumps(payload).encode(), hdr)
        mid = (body.get("data") or {}).get("id")
        if code in (200, 201, 202) and mid:
            return True, "telnyx accepted", mid
        errs = body.get("errors") or [{}]
        return False, "telnyx http %s %s" % (code, str(errs[0].get("title", ""))[:100]), ""
    return False, "SMS_PROVIDER is not set to twilio or telnyx in sms_provider.env", ""


def classify(to, ref):
    if to in INTERNAL:
        return "internal:" + INTERNAL[to], ""
    r = (ref or "").strip()
    if r.lower() in BAD_REFS or len(r) < 3:
        return "real-person", "a text to a real person needs Rodney's explicit approval: pass --approved-by <approval card id or his message id>"
    return "real-person", ""


def main(argv=None):
    ap = argparse.ArgumentParser(description="Send a text: iMessage first, provider number as fallback.")
    ap.add_argument("--to", required=True, help="E.164 or 10-digit number, or Instinct, Dots")
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--message")
    g.add_argument("--message-file")
    ap.add_argument("--media", help="public URL or local file (a local file can only go by iMessage)")
    ap.add_argument("--approved-by", help="Rodney's approval reference; required for any real person")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--escalation-json", help="escalation gate proof (JSON or file) when the text asks Rodney to act")
    ap.add_argument("--task", default="", help="ticket id, for the escalation gate reroute")
    ap.add_argument("--force-provider", action="store_true", help="skip iMessage (use only if iMessage is known unusable)")
    ap.add_argument("--no-fallback", action="store_true", help="iMessage only")
    ap.add_argument("--allow-duplicate", action="store_true")
    a = ap.parse_args(argv)

    to = normalize(a.to)
    msg = a.message if a.message is not None else Path(a.message_file).read_text(encoding="utf-8").rstrip("\n")
    mode = "dry" if a.dry_run else "live"
    if not to:
        print("REFUSED: recipient is not a valid phone number"); return 2
    if not msg.strip() and not a.media:
        print("REFUSED: empty message"); return 2
    try:
        import presend_lint
        lint_errors = presend_lint.lint(msg, "sms")
    except Exception as exc:  # fail closed at the send boundary
        lint_errors = [f"presend_lint unavailable: {type(exc).__name__}"]
    if lint_errors:
        print("REFUSED: " + "; ".join(lint_errors)); return 2
    if to not in INTERNAL:  # Dec 5 2026: human voice rule; Instinct/Dots handoffs are instructions, not his voice
        import voice_lint
        vl_errs = voice_lint.errors_for(msg, channel="sms")
        if vl_errs:
            log_row(mode, to, "real-person", a.approved_by, "none", "refused", msg, "voice-lint")
            print("REFUSED: " + vl_errs[0]); return 2
    if INTERNAL.get(to) == "rodney-self":  # Dec 5 2026 t2337u: a handback text to Rodney needs the escalation gate's proof
        try:
            import escalation_gate
            esc = None
            if a.escalation_json:
                ej = a.escalation_json
                esc = json.loads(Path(ej).read_text() if Path(ej).exists() else ej)
            ev = escalation_gate.check_outbound(Q, "sms:rodney-self", msg, escalation=esc, task=a.task)
        except Exception as exc:  # noqa: BLE001 - fail closed only for handback-looking text
            ev = None
            try:
                import escalation_gate as _g
                handback = _g.is_handback_text(msg)
            except Exception:  # noqa: BLE001
                handback = True
            if handback:
                log_row(mode, to, "rodney-self", a.approved_by, "none", "refused", msg, "escalation-gate unavailable")
                print("REFUSED: escalation gate unavailable (%s); handback text not sent" % type(exc).__name__); return 2
        if ev is not None and not ev.allowed:
            log_row(mode, to, "rodney-self", a.approved_by, "none", "refused", msg, "escalation-gate:" + ev.reason)
            print("REFUSED: escalation gate: %s; missing %s; rerouted to the queue instead of Rodney" % (ev.reason, ",".join(ev.missing) or "failing_step/evidence")); return 3
    cls, problem = classify(to, a.approved_by)
    if problem:
        log_row(mode, to, cls, a.approved_by, "none", "refused", msg, problem)
        print("REFUSED: " + problem); return 2
    if mode == "live" and not a.allow_duplicate and recent_duplicate(to, msg):
        log_row(mode, to, cls, a.approved_by, "none", "refused", msg, "duplicate within 24h")
        print("REFUSED: identical message already sent to this number in the last 24h (use --allow-duplicate if Rodney wants it)"); return 2

    env, env_problem = load_env()
    route_plan = ([] if a.force_provider else ["imessage"]) + ([] if a.no_fallback else ["provider"])
    if a.force_provider and a.no_fallback:
        print("REFUSED: --force-provider and --no-fallback together leave no route"); return 2
    if a.dry_run:
        plan = "plan=" + ">".join(route_plan) + "; provider=" + (env.get("SMS_PROVIDER", "unset") if not env_problem else "credentials not landed yet (" + env_problem + ")")
        log_row(mode, to, cls, a.approved_by, ">".join(route_plan), "dry-run-ok", msg, plan)
        print("DRY RUN OK to=%s class=%s %s" % (to, cls, plan)); return 0

    media_path = public_url = tmp = None
    try:
        try:
            media_path, public_url, tmp = fetch_media(a.media, download="imessage" in route_plan)
        except Exception as e:  # noqa: BLE001
            log_row(mode, to, cls, a.approved_by, "none", "failed", msg, "media: " + str(e)[:150])
            print("FAILED: media could not be read: " + str(e)[:150]); return 3
        notes = []
        if "imessage" in route_plan:
            ok, note = send_imessage(to, msg, media_path)
            if ok:
                log_row(mode, to, cls, a.approved_by, "imessage", "sent", msg, note)
                print("SENT via iMessage to %s (%s)" % (to, cls)); return 0
            notes.append("imessage: " + note)
            log_row(mode, to, cls, a.approved_by, "imessage", "failed", msg, note)
        if "provider" in route_plan:
            if env_problem:
                notes.append("provider: " + env_problem)
                log_row(mode, to, cls, a.approved_by, "provider", "failed", msg, env_problem)
            elif media_path and not public_url:
                note = "provider MMS needs a public media URL; a local file can only go by iMessage"
                notes.append("provider: " + note)
                log_row(mode, to, cls, a.approved_by, "provider", "failed", msg, note)
            else:
                ok, note, mid = send_provider(to, msg, public_url, env)
                if ok:
                    log_row(mode, to, cls, a.approved_by, "provider:" + env.get("SMS_PROVIDER", ""), "sent", msg, note + " id=" + mid)
                    print("SENT via %s number to %s (%s) id=%s" % (env.get("SMS_PROVIDER"), to, cls, mid)); return 0
                notes.append("provider: " + note)
                log_row(mode, to, cls, a.approved_by, "provider:" + env.get("SMS_PROVIDER", ""), "failed", msg, note)
        print("FAILED: " + " | ".join(notes)); return 3
    finally:
        if tmp:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
