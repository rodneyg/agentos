"""User-facing notifications.

Only VERIFIED_DONE and NEEDS_HUMAN_KEY are delivered. Queued, retry and load-hold
states are appended to dispatch/attempts.tsv and never written to the user inbox.

Every delivered message needs a verified artifact token: a commit SHA, a test pass
count, a file path plus size, an HTTP status, or a Gmail message id. A message
without one is not sent. It is bounced back onto the worker queue as a ticket.
NEEDS_HUMAN_KEY is also rejected unless the three fallback attempts are recorded.
"""
from __future__ import annotations

import re
import secrets
from pathlib import Path

from . import util
from .ticketqueue import EscalationError, TicketQueue, validate_escalation

USER_ALERTS = ("VERIFIED_DONE", "NEEDS_HUMAN_KEY")
LOCAL_STATES = {
    "queued": "queued",
    "retry": "retry",
    "load_hold": "load_hold",
    "load-hold": "load_hold",
    "load hold": "load_hold",
}

SHA_RE = re.compile(r"^[0-9a-fA-F]{7,40}$")
GMAIL_RE = re.compile(r"^[A-Za-z0-9_-]{16,64}$")
ATTEMPTS_HEADER = "at\tticket\tstate\tdetail\n"


def attempts_path(state_dir) -> Path:
    return Path(state_dir) / "dispatch" / "attempts.tsv"


def user_dir(state_dir) -> Path:
    return Path(state_dir) / "notifications" / "user"


def _cell(value) -> str:
    return str(value or "").replace("\t", " ").replace("\n", " ").replace("\r", " ")


def log_attempt(state_dir, ticket: str, state: str, detail: str) -> None:
    """Append one local attempt row. This is not a user-facing send."""
    path = attempts_path(state_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    line = "%s\t%s\t%s\t%s\n" % (util.iso(), _cell(ticket), _cell(state), _cell(detail))
    with util.locked(path):
        if not path.exists() or path.stat().st_size == 0:
            path.write_text(ATTEMPTS_HEADER)
        with open(path, "a") as fh:
            fh.write(line)


def _ticket_id(ticket) -> str:
    if isinstance(ticket, dict):
        return str(ticket.get("id") or "")
    return str(ticket or "")


def verify_artifact(artifact, root=None) -> tuple[bool, str]:
    """Return (ok, reason). File tokens must exist at the stated size. SHAs must be hex."""
    if not isinstance(artifact, dict):
        return False, "missing artifact token"
    kind = str(artifact.get("type") or artifact.get("kind") or "")
    if kind in ("commit_sha", "sha"):
        sha = str(artifact.get("value") or artifact.get("sha") or "")
        if not SHA_RE.fullmatch(sha):
            return False, "commit sha format invalid"
        return True, "sha format valid"
    if kind in ("test_pass_count", "tests"):
        passed = artifact.get("passed", artifact.get("count"))
        if isinstance(passed, bool) or not isinstance(passed, int) or passed < 0:
            return False, "test pass count must be a non-negative integer"
        return True, "%d passed" % passed
    if kind == "file":
        raw = artifact.get("path")
        size = artifact.get("size")
        if not raw or isinstance(size, bool) or not isinstance(size, int) or size < 0:
            return False, "file token needs path and size"
        path = Path(str(raw))
        if root and not path.is_absolute():
            path = Path(root) / path
        if not path.is_file():
            return False, "file does not exist: %s" % path
        actual = path.stat().st_size
        if actual != size:
            return False, "file size %d != %d" % (actual, size)
        return True, "file %s %d bytes" % (path, size)
    if kind in ("http_status", "http"):
        status = artifact.get("status")
        if isinstance(status, bool) or not isinstance(status, int) or not (100 <= status <= 599):
            return False, "http status invalid"
        return True, "http %d" % status
    if kind in ("gmail_id", "gmail"):
        mid = str(artifact.get("id") or artifact.get("value") or "")
        if not GMAIL_RE.fullmatch(mid):
            return False, "gmail message id invalid"
        return True, "gmail %s" % mid
    return False, "unknown artifact type"


def _bounce(state_dir, alert: str, body: str, reason: str, ticket) -> dict:
    q = TicketQueue(state_dir)
    return q.create(
        title="bounced notification: %s" % (alert or "untokened"),
        kind="bounced_notification",
        lane="default",
        prompt=body or "",
        meta={
            "bounced_from": _ticket_id(ticket),
            "reason": reason,
            "alert": alert,
        },
    )


def notify(state_dir, alert: str, body: str, artifact=None, ticket=None) -> dict:
    """Deliver one user alert, or keep it off the user path.

    Queued, retry and load-hold alerts return delivered=False and are only logged.
    NEEDS_HUMAN_KEY raises EscalationError when the three fallbacks are not recorded.
    A real alert with no valid token is bounced onto the queue and not written to
    the user inbox.
    """
    local = LOCAL_STATES.get(str(alert or "").strip().lower())
    if local or alert not in USER_ALERTS:
        state = local or "local"
        log_attempt(state_dir, _ticket_id(ticket), state, body or alert)
        return {"delivered": False, "logged": True, "alert": state, "user_path": None}

    if alert == "NEEDS_HUMAN_KEY":
        if not isinstance(ticket, dict):
            raise EscalationError("escalation rejected: fallback attempts not recorded for path_a, path_b, path_c")
        validate_escalation(ticket)

    ok, why = verify_artifact(artifact)
    if not ok:
        bounced = _bounce(state_dir, alert, body, why, ticket)
        log_attempt(state_dir, bounced["id"], "bounced", "%s: %s" % (alert, why))
        return {
            "delivered": False,
            "logged": True,
            "bounced_ticket": bounced["id"],
            "reason": why,
            "user_path": None,
        }

    nid = "N-%s" % secrets.token_hex(4)
    rec = {
        "id": nid,
        "alert": alert,
        "body": body,
        "artifact": artifact,
        "ticket": _ticket_id(ticket),
        "verified": why,
        "at": util.iso(),
    }
    dest = user_dir(state_dir)
    dest.mkdir(parents=True, exist_ok=True)
    path = dest / ("%s.json" % nid)
    util.write_json(path, rec)
    return {"delivered": True, "logged": False, "id": nid, "path": str(path), "alert": alert}


# Re-exported so callers can catch the escalation failure without importing the queue.
__all__ = ["EscalationError", "log_attempt", "notify", "verify_artifact"]
