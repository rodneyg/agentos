#!/usr/bin/env python3
"""Post to Rodney's agent Slack channels via incoming webhooks.

Usage:
  python3 tools/slack_post.py CHANNEL TEXT
  python3 tools/slack_post.py --channel alerts --text "message"

CHANNEL is needs-rodney, alerts, or ci-and-prs (ci is accepted as an alias).
Do not post to #onboarding, #announcements (formerly #all-rodney-Owner),
#social, or #new-channel; those names are rejected. See docs/SLACK_CHANNELS.md.
Every post is sanitized to strip local file paths, email addresses, and
phone numbers, then passed through slack_format.finalize so messages stay
short and readable. Non-200 responses fail loudly. Webhook URLs are never
printed or included in error messages.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path

DEFAULT_ENV_PATH = Path.home() / ".config" / "slack-webhooks.env"

CHANNEL_ENV = {
    "needs-rodney": "SLACK_WEBHOOK_NEEDS_RODNEY",
    "#needs-rodney": "SLACK_WEBHOOK_NEEDS_RODNEY",
    "alerts": "SLACK_WEBHOOK_ALERTS",
    "#alerts": "SLACK_WEBHOOK_ALERTS",
    "ci": "SLACK_WEBHOOK_CI",
    "ci-and-prs": "SLACK_WEBHOOK_CI",
    "#ci-and-prs": "SLACK_WEBHOOK_CI",
}

# Local paths, including home, tmp, and relative evidence paths. The
# lookbehind avoids stripping URL paths such as example.com/home/foo.
PATH_RE = re.compile(
    r"(?<![A-Za-z0-9])"
    r"(?:file://)?"
    r"(?:"
    r"(?:/Users/|/home/[A-Za-z]|/private/(?:tmp|var)/|/opt/homebrew/|/var/folders/"
    r"|/var/tmp/|/tmp/|/Volumes/|~/)"
    r"[^\s,;<>)\"']+"
    r"|"
    r"(?:\./|evidence/|kits/)[^\s,;<>)\"']+\.(?:md|html|tsv|txt|pdf|csv|json|zip)"
    r")"
)
EMAIL_RE = re.compile(r"\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b", re.I)
# US-style numbers only, so dates and ticket ids are left alone.
PHONE_RE = re.compile(
    r"(?<!\d)(?:\+1[\s.\-]?)?(?:\(\d{3}\)[\s.\-]?\d{3}[\s.\-]?\d{4}|\d{3}[\s.\-]\d{3}[\s.\-]\d{4})(?!\d)"
)


class SlackPostError(Exception):
    """Raised when a Slack webhook post fails or is misconfigured."""


def sanitize(text: str) -> str:
    """Strip local file paths, emails, and phone numbers from outbound text."""
    cleaned = PATH_RE.sub("[path]", text or "")
    cleaned = EMAIL_RE.sub("[email]", cleaned)
    cleaned = PHONE_RE.sub("[phone]", cleaned)
    cleaned = re.sub(r"[ \t]{2,}", " ", cleaned)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    return cleaned.strip()


# Workspace channels that exist (or are archived) but must never receive bot
# webhook posts. #all-rodney-Owner was renamed to #announcements (C0CM3J82T8R)
# and the old name stays rejected as a legacy alias. See docs/SLACK_CHANNELS.md.
NO_POST_CHANNELS = {
    "onboarding": "docs and questions only; onboarding sync logs locally",
    "#onboarding": "docs and questions only; onboarding sync logs locally",
    "all-rodney-Owner": "legacy name of #announcements (C0CM3J82T8R); bots do not post there",
    "#all-rodney-Owner": "legacy name of #announcements (C0CM3J82T8R); bots do not post there",
    "announcements": "workspace announcements only; bots do not post there",
    "#announcements": "workspace announcements only; bots do not post there",
    "social": "archived; bots do not post there",
    "#social": "archived; bots do not post there",
    "new-channel": "archived; bots do not post there",
    "#new-channel": "archived; bots do not post there",
}


def normalize_channel(channel: str) -> str:
    name = (channel or "").strip().lower()
    if name in NO_POST_CHANNELS:
        raise SlackPostError(
            "do not post to %s (%s); use needs-rodney, alerts, or ci-and-prs"
            % (channel, NO_POST_CHANNELS[name])
        )
    if name not in CHANNEL_ENV:
        raise SlackPostError(
            "unknown Slack channel %r (use needs-rodney, alerts, or ci-and-prs)"
            % (channel,)
        )
    # Canonical public names.
    if CHANNEL_ENV[name] == "SLACK_WEBHOOK_NEEDS_RODNEY":
        return "needs-rodney"
    if CHANNEL_ENV[name] == "SLACK_WEBHOOK_ALERTS":
        return "alerts"
    return "ci-and-prs"


def load_webhook_env(path: Path | None = None) -> dict[str, str]:
    env_path = Path(path) if path else Path(os.environ.get("SLACK_WEBHOOKS_ENV") or DEFAULT_ENV_PATH)
    values: dict[str, str] = {}
    if env_path.is_file():
        try:
            raw = env_path.read_text(encoding="utf-8")
        except OSError as exc:
            raise SlackPostError("could not read Slack webhook env file") from exc
        for line in raw.splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, val = line.split("=", 1)
            key = key.strip()
            val = val.strip().strip('"').strip("'")
            if key:
                values[key] = val
    # Process env can override the file, still never logged.
    for key in ("SLACK_WEBHOOK_NEEDS_RODNEY", "SLACK_WEBHOOK_ALERTS", "SLACK_WEBHOOK_CI"):
        if os.environ.get(key):
            values[key] = os.environ[key].strip()
    return values


def webhook_for(channel: str, env_path: Path | None = None) -> str:
    name = normalize_channel(channel)
    key = CHANNEL_ENV[name]
    values = load_webhook_env(env_path)
    url = (values.get(key) or "").strip()
    if not url or "hooks.slack.com" not in url:
        raise SlackPostError("missing or invalid webhook for #%s" % name)
    return url


BREAKER_SECONDS = int(os.environ.get("SLACK_BREAKER_SECONDS", "600"))


def _state_dir() -> Path | None:
    """Outbox and breaker live in the queue's state dir. Tests that do not name one never touch live state."""
    explicit = os.environ.get("SLACK_OUTBOX_DIR")
    if explicit:
        return Path(explicit)
    if os.environ.get("AQ_TEST_NO_IMSG") == "1" or "unittest" in sys.modules:
        return None
    q = os.environ.get("AGENT_QUEUE") or str(Path(__file__).resolve().parent.parent)
    return Path(q) / "state"


def _breaker_open() -> bool:
    d = _state_dir()
    if d is None:
        return False
    try:
        data = json.loads((d / "slack-breaker.json").read_text())
        import time as _t
        return _t.time() - float(data.get("failed_at", 0)) < BREAKER_SECONDS
    except (OSError, ValueError):
        return False


def _set_breaker(failed: bool, why: str = "") -> None:
    d = _state_dir()
    if d is None:
        return
    import time as _t
    try:
        d.mkdir(parents=True, exist_ok=True)
        if failed:
            (d / "slack-breaker.json").write_text(json.dumps({"failed_at": _t.time(), "why": why[:200]}))
        else:
            (d / "slack-breaker.json").unlink(missing_ok=True)
    except OSError:
        pass


def _enqueue(channel: str, text: str) -> None:
    """Rodney t1392u: a Slack outage must not lose a post or block the caller. Queue it locally (deduped)."""
    d = _state_dir()
    if d is None:
        return
    import hashlib
    key = hashlib.sha256(f"{channel}\x1f{text}".encode()).hexdigest()[:16]
    p = d / "slack-outbox.jsonl"
    try:
        d.mkdir(parents=True, exist_ok=True)
        if p.exists() and key in p.read_text():
            return
        with p.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"key": key, "channel": channel, "text": text}) + "\n")
    except OSError:
        pass


def flush_outbox(env_path: Path | None = None, limit: int = 10, timeout: int = 8) -> int:
    """Send queued posts (oldest first) until one fails. Returns how many were sent."""
    d = _state_dir()
    if d is None:
        return 0
    p = d / "slack-outbox.jsonl"
    try:
        rows = [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines() if l.strip()]
    except (OSError, ValueError):
        return 0
    sent = 0
    rest = list(rows)
    for row in rows[:limit]:
        try:
            post(row["channel"], row["text"], env_path=env_path, timeout=timeout, _flush=False)
        except SlackPostError:
            break
        rest.pop(0)
        sent += 1
    try:
        tmp = p.with_name(".slack-outbox.tmp")
        tmp.write_text("".join(json.dumps(r) + "\n" for r in rest), encoding="utf-8")
        tmp.replace(p)
    except OSError:
        pass
    return sent


def _gate_queue() -> Path:
    sd = _state_dir()
    if sd:
        return Path(sd).parent
    if os.environ.get("AQ_TEST_NO_IMSG") == "1" or "unittest" in sys.modules:
        return Path("/nonexistent-aq-test-queue")  # tests that name no queue never touch the live one
    return Path(os.environ.get("AGENT_QUEUE") or Path.home() / "agent-queue")


def escalation_gate_is_handback(text: str) -> bool:
    try:
        import escalation_gate
        return escalation_gate.is_handback_text(text)
    except Exception:  # noqa: BLE001
        return True


def post(channel: str, text: str, env_path: Path | None = None, timeout: int = 8, _flush: bool = True,
         escalation=None, task: str = "") -> int:
    """Sanitize text, POST it to the channel webhook, and return the HTTP status.

    Raises SlackPostError on a missing webhook or any non-200 response.
    """
    name = normalize_channel(channel)
    cleaned = sanitize(text)
    try:
        import slack_format
        cleaned = slack_format.finalize(cleaned)
    except Exception:
        cleaned = (cleaned or "").strip()
    if not cleaned:
        raise SlackPostError("refusing to post empty text to #%s" % name)
    if name == "needs-rodney":  # Dec 5 2026 t2337u: a handback to Rodney needs the escalation gate's proof
        try:
            import escalation_gate
            verdict = escalation_gate.check_outbound(_gate_queue(), name, cleaned, escalation=escalation, task=task)
        except Exception as exc:  # noqa: BLE001 - fail closed for handback-looking text only
            verdict = None
            if escalation_gate_is_handback(cleaned):
                raise SlackPostError("escalation-gate unavailable (%s); handback not posted" % type(exc).__name__) from None
        if verdict is not None and not verdict.allowed:
            raise SlackPostError("escalation-gate: handback to Rodney rejected (%s; missing %s); rerouted to the queue"
                                 % (verdict.reason, ",".join(verdict.missing) or "failing_step/evidence"))
    try:  # Rodney t1392u: one shared policy entry point
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import policy
        decision = policy.check({"kind": "slack", "channel": name, "body": cleaned, "caller": "slack_post"})
        policy_ok = decision.allowed
    except Exception:  # noqa: BLE001 - policy trouble must not silence Slack alerts; sanitize() already ran
        decision, policy_ok = None, True
    if not policy_ok:
        raise SlackPostError("policy-%s: %s" % (decision.verdict, decision.reason))
    if _flush and _breaker_open():
        _enqueue(name, cleaned)
        raise SlackPostError("Slack post to #%s deferred: Slack failed recently; queued for retry" % name)
    url = webhook_for(name, env_path=env_path)
    payload = json.dumps({"text": cleaned}).encode("utf-8")
    request = urllib.request.Request(
        url,
        data=payload,
        headers={
            "Content-Type": "application/json",
            "User-Agent": "agent-queue-slack-post",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as resp:
            code = int(resp.getcode() or 0)
            resp.read()
    except urllib.error.HTTPError as exc:
        try:
            exc.read()
        except Exception:
            pass
        if exc.code >= 500 or exc.code == 429:
            _set_breaker(True, "HTTP %s" % exc.code)
            _enqueue(name, cleaned)
        raise SlackPostError("Slack post to #%s failed: HTTP %s" % (name, exc.code)) from None
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        _set_breaker(True, type(exc).__name__)
        _enqueue(name, cleaned)
        raise SlackPostError("Slack post to #%s failed: network error (queued for retry)" % name) from exc
    if code != 200:
        raise SlackPostError("Slack post to #%s failed: HTTP %s" % (name, code))
    try:
        import policy
        policy.record({"kind": "slack", "channel": name, "body": cleaned})
    except Exception:  # noqa: BLE001
        pass
    if _flush:
        _set_breaker(False)
        try:
            flush_outbox(env_path=env_path)
        except Exception:  # noqa: BLE001
            pass
    return code


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("channel", nargs="?", help="needs-rodney, alerts, or ci-and-prs")
    parser.add_argument("text", nargs="?", help="message text")
    parser.add_argument("--channel", dest="channel_flag")
    parser.add_argument("--text", dest="text_flag")
    parser.add_argument("--env", dest="env_path", default=None)
    parser.add_argument("--now", action="store_true", help="post immediately, skipping the digest queue")
    parser.add_argument("--escalation-json", dest="escalation_json", default=None,
                        help="escalation gate proof (JSON or file): failing_step, fallbacks_tried, human_only; required for text that asks Rodney to act")
    parser.add_argument("--task", default="")
    parser.add_argument("--urgent", action="store_true", help="treat as a genuine exception if the cap allows")
    args = parser.parse_args(argv)
    channel = args.channel_flag or args.channel
    text = args.text_flag or args.text
    if not channel or text is None:
        parser.error("channel and text are required")
    env_path = Path(args.env_path) if args.env_path else None
    try:
        if args.escalation_json and normalize_channel(channel) == "needs-rodney":
            import escalation_gate
            ej = args.escalation_json
            try:
                esc = json.loads(Path(ej).read_text() if Path(ej).exists() else ej)
            except (OSError, ValueError):
                esc = {}
            v = escalation_gate.check_outbound(_gate_queue(), "needs-rodney", text, escalation=esc, task=args.task)
            if not v.allowed:
                print("escalation-gate: rejected (%s; missing %s); rerouted" % (v.reason, ",".join(v.missing)), file=sys.stderr)
                return 3
        if args.now:
            code = post(channel, text, env_path=env_path)
            print("ok HTTP %s" % code)
            return 0
        import slack_rate
        queue = Path(os.environ.get("AGENT_QUEUE") or Path.home() / "agent-queue")
        result = slack_rate.submit(channel, text, queue=queue, urgent=args.urgent)
    except SlackPostError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    status = result.get("status")
    if result.get("posted"):
        print("ok %s" % status)
        return 0
    print("queued %s" % status)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
