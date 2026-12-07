#!/usr/bin/env python3
"""One-shot guarded send for an approved demand-push email (Nov 24 2026).
Run by a launchd plist. Sends at most once, ever:
  marker file / demand log status 'sent' / holiday + window checks / new-reply check / Gmail Sent dedupe (dedupe_q)
then gmail_web_send.mjs (agent-parallel headless profile, never Rodney's Chrome), logs result to demand_log,
and boots its own plist out of launchd.
  demand_oneshot.py JOB.json [--dry-run]
"""
import datetime as dt, json, subprocess, sys
from pathlib import Path
from zoneinfo import ZoneInfo
Q = Path.home() / "agent-queue"
sys.path.insert(0, str(Q / "tools"))
import demand_log as dl
ET = ZoneInfo("America/Detroit")
NODE = "/opt/homebrew/bin/node" if Path("/opt/homebrew/bin/node").exists() else "node"


def web(req, timeout=240):
    p = subprocess.run([NODE, str(Q / "tools/gmail_web_send.mjs")], input=json.dumps(req), capture_output=True, text=True, timeout=timeout)
    try:
        return json.loads((p.stdout or "").strip().splitlines()[-1])
    except Exception:
        return {"ok": False, "error": f"no output rc={p.returncode} {(p.stderr or '')[-200:]}"}


def search(q):
    for _ in range(3):
        r = web({"mode": "search", "q": q})
        if r.get("ok"):
            return r["rows"]
    raise RuntimeError("search failed: " + str(r)[:200])


def finish(job, label):
    Path(job["marker"]).write_text(dt.datetime.now(ET).isoformat() + " " + label + "\n")
    subprocess.run(["launchctl", "bootout", f"gui/{__import__('os').getuid()}/{job['label']}"], capture_output=True)


def main(argv):
    job = json.loads(Path(argv[1]).read_text()); dry = "--dry-run" in argv
    now = dt.datetime.now(ET); log = lambda s: print(now.strftime("%Y-%m-%d %H:%M:%S ET"), job["label"], s, flush=True)
    if Path(job["marker"]).exists():
        return log("marker exists, already handled") or 0
    # Nov 30 2026 (Rodney: an email must never be lost): the approved job must carry its exact envelope and body.
    # If it does not (or body_sha256 is set and does not match), stop and alert Chief of Staff; never skip quietly.
    import send_body_guard as sbg
    jrow = {"task": job.get("log_id") or job.get("label") or "", "to": job.get("to") or "",
            "subject": job.get("subject") or "", "send_at_et": job.get("send_at") or ""}
    want = (job.get("body_sha256") or "").strip()
    rec = {"to": jrow["to"], "cc": job.get("cc") or "", "bcc": job.get("bcc") or "", "subject": jrow["subject"],
           "body": job.get("body") or ""}
    why = ("missing to/subject" if not (jrow["to"] and jrow["subject"]) else
           "empty body" if not (job.get("body") or "").strip() else
           "checksum-mismatch" if want and sbg.digest(rec) != want else "")
    if why:
        sbg.alert(jrow, why, "demand_oneshot", dry_run=dry)
        log(f"STOP body check failed ({why}); ALERT-SEND-BODY raised, nothing sent")
        return 1
    if now.date() == dt.date(2026, 11, 26):
        return log("Thanksgiving: no person-to-person contact, not sending") or 0
    if now > dt.datetime.fromisoformat(job["not_after"]).replace(tzinfo=ET):
        log("send window passed, not sending"); dl.update(job["log_id"], status="needs-rodney", result=f"one-shot missed window ({job['not_after']}), nothing sent")
        return finish(job, "missed-window") or 0
    cur = {r["id"]: r for r in dl.latest()}.get(job["log_id"], {})
    if cur.get("status") in ("sent", "cancelled", "replied", "meeting"):
        log(f"demand log status {cur.get('status')}, not sending"); return finish(job, "log-" + cur.get("status")) or 0
    new = search(job["new_reply_q"])
    if new:
        log(f"new reply seen {new}, not sending; needs adapted reply")
        dl.update(job["log_id"], status="needs-rodney", result=f"one-shot held: new message from target since draft ({new[0].get('subject','')}); adapt reply")
        (Q / f"ALERT-DEMAND-{job['label'].split('.')[-1]}.txt").write_text(f"{now} new reply from {job['to']} before scheduled send; nothing sent\n")
        return finish(job, "held-new-reply") or 0
    import relationship_guard as rg  # counterparty check, outbound (Nov 24 2026): no binding commitments without Rodney
    cp = rg.counterparty_check(job["subject"] + "\n" + job["body"], "outbound")
    if cp["hold"]:
        rg.log_counterparty("demand_oneshot", job["log_id"], cp)
        log("counterparty hold: " + cp["summary"] + "; not sending")
        dl.update(job["log_id"], status="needs-rodney", result="one-shot held by counterparty check: " + cp["summary"][:120])
        return finish(job, "held-counterparty") or 0
    if dry:
        return log("dry run: checks passed, would send") or 0
    r = web({"mode": "send", "to": job["to"], "subject": job["subject"], "body": job["body"], "dedupe_q": job["dedupe_q"]}, timeout=300)
    log("send result " + json.dumps(r)[:400])
    if r.get("sent"):
        dl.update(job["log_id"], status="sent", result=f"sent {now.strftime('%H:%M ET')} by Mini one-shot, gmail id {r.get('id','')} thread {r.get('thread_id','')}")
        return finish(job, "sent " + str(r.get("id"))) or 0
    if r.get("error") == "already-in-sent":
        dl.update(job["log_id"], status="sent", result="already in Gmail Sent; one-shot did not resend")
        return finish(job, "already-in-sent") or 0
    dl.update(job["log_id"], status="blocked", result="one-shot send failed, nothing confirmed: " + str(r.get("error"))[:160])
    (Q / f"ALERT-DEMAND-{job['label'].split('.')[-1]}.txt").write_text(f"{now} send failed: {r}\n")
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
