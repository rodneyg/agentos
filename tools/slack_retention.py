#!/usr/bin/env python3
"""Delete the agent system's own Slack messages after a short window (t1409u).

The Example Owner workspace is on Slack's Free plan. Workspace retention
can only be set to 90 days or one year, so this sweep enforces a much
shorter bot-side policy with chat.delete:

  default    24 hours
  #ci-and-prs and #alerts    8 hours

It only deletes messages posted by the same bot (never human messages),
honors Slack rate limits and Retry-After, and exits quickly so it cannot
block other Mini work. The bot token is read from the existing env file
and is never printed or included in errors.

Usage:
  python3 tools/slack_retention.py [--queue DIR] [--dry-run] [--force]
"""
from __future__ import annotations

import argparse
import fcntl
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

DEFAULT_ENV_PATH = Path.home() / ".config" / "slack-webhooks.env"
BOT_ENV_PATH = Path.home() / ".config" / "slack-bot.env"
DEFAULT_TTL_HOURS = 24
NOISY_TTL_HOURS = 8
DEFAULT_BUDGET_SEC = 12
TICK_BUDGET_SEC = 5
MAX_DELETES_PER_RUN = 20
MIN_DELETE_GAP_SEC = 1.2  # chat.delete is tier 3 (50+/min); stay well under.
COOLDOWN_SEC = 900
HISTORY_LIMIT = 200
TOKEN_RE = re.compile(r"xox[a-zA-Z]-[\w-]+")

# Public system channels only. Never sweep social or all-hands.
CHANNELS = {
    "ci-and-prs": {"id": "C0CLVKTJVPD", "ttl_hours": NOISY_TTL_HOURS},
    "alerts": {"id": "C0CMW812Q8Y", "ttl_hours": NOISY_TTL_HOURS},
    "needs-rodney": {"id": "C0CMW7XT85N", "ttl_hours": DEFAULT_TTL_HOURS},
}


class RetentionError(Exception):
    """Sweep configuration or API failure. Message must never contain a token."""


def _queue_default() -> Path:
    return Path(os.environ.get("AGENT_QUEUE") or Path.home() / "agent-queue")


def _redact(text: str) -> str:
    return TOKEN_RE.sub("[redacted]", text or "")


def _load_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.is_file():
        return values
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise RetentionError("could not read Slack env file") from exc
    for line in raw.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip().strip('"').strip("'")
        if key:
            values[key] = val
    return values


def load_bot_token(env_path: Path | None = None) -> str:
    """Return the bot token or "". Never logs or raises with the token value."""
    if os.environ.get("SLACK_BOT_TOKEN"):
        return os.environ["SLACK_BOT_TOKEN"].strip()
    paths = []
    if env_path:
        paths.append(Path(env_path))
    env_override = os.environ.get("SLACK_BOT_ENV") or os.environ.get("SLACK_WEBHOOKS_ENV")
    if env_override:
        paths.append(Path(env_override))
    paths.extend([BOT_ENV_PATH, DEFAULT_ENV_PATH])
    seen = set()
    for path in paths:
        resolved = path.resolve() if path.exists() else path
        if resolved in seen:
            continue
        seen.add(resolved)
        values = _load_env_file(path)
        token = (values.get("SLACK_BOT_TOKEN") or values.get("SLACK_TOKEN") or "").strip()
        if token:
            return token
    return ""


def token_present(env_path: Path | None = None) -> bool:
    token = load_bot_token(env_path)
    return bool(token) and token.startswith("xox") and len(token) > 20


def _api(method: str, token: str, fields: dict, timeout: int = 12) -> dict:
    """POST to a Slack Web API method. Redacts tokens from every error."""
    body = urllib.parse.urlencode({k: v for k, v in fields.items() if v is not None}).encode("utf-8")
    request = urllib.request.Request(
        "https://slack.com/api/%s" % method,
        data=body,
        headers={
            "Authorization": "Bearer %s" % token,
            "Content-Type": "application/x-www-form-urlencoded",
            "User-Agent": "agent-queue-slack-retention",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            headers = {k.lower(): v for k, v in resp.headers.items()}
            status = int(resp.getcode() or 0)
    except urllib.error.HTTPError as exc:
        retry_after = exc.headers.get("Retry-After") if exc.headers is not None else None
        try:
            raw = exc.read().decode("utf-8", errors="replace")
        except Exception:
            raw = ""
        if exc.code == 429:
            return {"ok": False, "error": "ratelimited", "retry_after": retry_after, "status": 429}
        raise RetentionError(_redact("Slack %s failed: HTTP %s" % (method, exc.code))) from None
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise RetentionError(_redact("Slack %s failed: network error" % method)) from exc
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise RetentionError("Slack %s returned a non-JSON body" % method) from exc
    if not isinstance(data, dict):
        raise RetentionError("Slack %s returned an unexpected payload" % method)
    data.setdefault("status", status)
    if "retry_after" not in data and headers.get("retry-after"):
        data["retry_after"] = headers.get("retry-after")
    # Never let a token leak via Slack's error metadata.
    if data.get("error"):
        data["error"] = _redact(str(data["error"]))
    return data


def auth_identity(token: str, client=_api) -> dict:
    data = client("auth.test", token, {})
    if not data.get("ok"):
        raise RetentionError("Slack auth.test failed: %s" % (data.get("error") or "unknown"))
    return {
        "bot_id": (data.get("bot_id") or "").strip(),
        "user_id": (data.get("user_id") or "").strip(),
        "user": (data.get("user") or "").strip(),
        "team_id": (data.get("team_id") or "").strip(),
    }


def is_own_message(msg: dict, identity: dict) -> bool:
    """True only for messages authored by this bot, never a human user."""
    if not isinstance(msg, dict):
        return False
    if msg.get("subtype") in {"channel_join", "channel_leave", "tombstone", "message_deleted"}:
        return False
    bot_id = (identity.get("bot_id") or "").strip()
    user_id = (identity.get("user_id") or "").strip()
    msg_bot = (msg.get("bot_id") or "").strip()
    msg_user = (msg.get("user") or msg.get("user_id") or "").strip()
    if bot_id and msg_bot and msg_bot == bot_id:
        return True
    # Bot-user posts sometimes only have user set to the bot's user id.
    if user_id and msg_user and msg_user == user_id and (msg_bot == bot_id or msg.get("subtype") == "bot_message" or msg.get("app_id")):
        return True
    return False


def message_age_ok(msg: dict, cutoff_ts: float) -> bool:
    try:
        ts = float(msg.get("ts") or 0)
    except (TypeError, ValueError):
        return False
    return 0 < ts <= cutoff_ts


def ttl_hours_for(channel: str, overrides: dict | None = None) -> float:
    meta = dict(CHANNELS.get(channel) or {})
    if overrides and channel in overrides:
        meta.update(overrides[channel] if isinstance(overrides[channel], dict) else {"ttl_hours": overrides[channel]})
    hours = meta.get("ttl_hours", DEFAULT_TTL_HOURS)
    try:
        return float(hours)
    except (TypeError, ValueError):
        return float(DEFAULT_TTL_HOURS)


def channel_id(channel: str, overrides: dict | None = None) -> str:
    meta = dict(CHANNELS.get(channel) or {})
    env_key = "SLACK_CHANNEL_ID_%s" % channel.upper().replace("-", "_")
    if os.environ.get(env_key):
        return os.environ[env_key].strip()
    if overrides and channel in overrides and isinstance(overrides[channel], dict):
        meta.update(overrides[channel])
    return str(meta.get("id") or "").strip()


class RateClock:
    """Honor Retry-After and a per-run time budget without busy-waiting."""

    def __init__(self, budget_sec: float, gap_sec: float = MIN_DELETE_GAP_SEC, sleeper=time.sleep, monotonic=time.monotonic):
        self.budget_sec = max(0.1, float(budget_sec))
        self.gap_sec = max(0.0, float(gap_sec))
        self.sleeper = sleeper
        self.monotonic = monotonic
        self.started = monotonic()
        self.next_ok = self.started
        self.stopped = False

    def remaining(self) -> float:
        return self.budget_sec - (self.monotonic() - self.started)

    def exhausted(self) -> bool:
        return self.stopped or self.remaining() <= 0

    def wait(self, seconds: float) -> bool:
        if seconds <= 0:
            return not self.exhausted()
        if seconds > self.remaining():
            self.stopped = True
            return False
        self.sleeper(seconds)
        return not self.exhausted()

    def before_call(self) -> bool:
        delay = self.next_ok - self.monotonic()
        if delay > 0 and not self.wait(delay):
            return False
        return not self.exhausted()

    def after_success(self) -> None:
        self.next_ok = max(self.next_ok, self.monotonic() + self.gap_sec)

    def after_ratelimit(self, retry_after) -> bool:
        try:
            seconds = float(retry_after)
        except (TypeError, ValueError):
            seconds = 3.0
        seconds = min(max(seconds, 0.5), 10.0)
        return self.wait(seconds)


def _parse_cursor(data: dict) -> str:
    meta = data.get("response_metadata") or {}
    if isinstance(meta, dict):
        return (meta.get("next_cursor") or "").strip()
    return ""


def list_old_own_messages(token: str, channel_id_value: str, cutoff_ts: float, identity: dict,
                          client=_api, clock: RateClock | None = None, limit: int = HISTORY_LIMIT) -> list[dict]:
    """Return this bot's messages older than cutoff, oldest first."""
    found = []
    cursor = ""
    while True:
        if clock and not clock.before_call():
            break
        fields = {
            "channel": channel_id_value,
            "latest": "%.6f" % cutoff_ts,
            "inclusive": "true",
            "limit": str(min(max(int(limit), 1), 200)),
        }
        if cursor:
            fields["cursor"] = cursor
        data = client("conversations.history", token, fields)
        if clock:
            clock.after_success()
        if not data.get("ok"):
            err = data.get("error") or "unknown"
            if err == "ratelimited":
                if clock and clock.after_ratelimit(data.get("retry_after")):
                    continue
                break
            if err in {"not_in_channel", "channel_not_found", "missing_scope", "invalid_auth", "not_authed"}:
                raise RetentionError("conversations.history failed: %s" % err)
            break
        messages = data.get("messages") or []
        for msg in messages:
            if is_own_message(msg, identity) and message_age_ok(msg, cutoff_ts):
                found.append({"ts": str(msg.get("ts") or ""), "channel": channel_id_value})
        cursor = _parse_cursor(data)
        if not cursor or not data.get("has_more"):
            break
    # History is newest-first; delete oldest first.
    found.sort(key=lambda row: float(row["ts"] or 0))
    return found


def _policy_allows_delete(channel: str, ts: str, queue: Path | None = None) -> tuple[bool, str]:
    """Gate chat.delete through the shared policy entry point (t1392u)."""
    try:
        import policy
        action = {
            "kind": "slack",
            "channel": channel,
            "body": "delete own #%s message %s" % (channel, ts),
            "caller": "slack_retention",
            "action": "delete",
        }
        if queue is not None:
            action["queue"] = str(queue)
        decision = policy.check(action)
        if decision.allowed:
            return True, "ok"
        return False, "%s: %s" % (decision.verdict, decision.reason)
    except Exception as exc:  # noqa: BLE001 - never block the tick on a policy bug; fail closed on writes
        return False, "policy-error: %s" % type(exc).__name__


def delete_message(token: str, channel_id_value: str, ts: str, client=_api) -> dict:
    data = client("chat.delete", token, {"channel": channel_id_value, "ts": ts})
    if data.get("ok"):
        return {"ok": True, "ts": ts, "channel": channel_id_value}
    return {"ok": False, "ts": ts, "channel": channel_id_value, "error": data.get("error") or "unknown", "retry_after": data.get("retry_after")}


def sweep_channel(token: str, name: str, identity: dict, now_ts: float, dry_run: bool,
                  client=_api, clock: RateClock | None = None, max_deletes: int = MAX_DELETES_PER_RUN,
                  ttl_hours: float | None = None, queue: Path | None = None) -> dict:
    cid = channel_id(name)
    hours = ttl_hours if ttl_hours is not None else ttl_hours_for(name)
    result = {
        "channel": name,
        "channel_id": cid,
        "ttl_hours": hours,
        "qualifying": 0,
        "deleted": 0,
        "dry_run": bool(dry_run),
        "ok": True,
    }
    if not cid:
        result["ok"] = False
        result["error"] = "missing channel id"
        return result
    cutoff = now_ts - (hours * 3600.0)
    try:
        messages = list_old_own_messages(token, cid, cutoff, identity, client=client, clock=clock)
    except RetentionError as exc:
        result["ok"] = False
        result["error"] = str(exc)
        return result
    result["qualifying"] = len(messages)
    if dry_run:
        return result
    deleted = 0
    errors = []
    for msg in messages:
        if deleted >= max_deletes or (clock and clock.exhausted()):
            result["capped"] = True
            break
        if clock and not clock.before_call():
            result["capped"] = True
            break
        allowed, why = _policy_allows_delete(name, msg["ts"], queue=queue)
        if not allowed:
            errors.append(_redact(why))
            continue
        response = delete_message(token, cid, msg["ts"], client=client)
        if response.get("ok"):
            if clock:
                clock.after_success()
            deleted += 1
            continue
        if response.get("error") == "ratelimited":
            if clock and clock.after_ratelimit(response.get("retry_after")):
                # Retry this same message once after the wait.
                retry = delete_message(token, cid, msg["ts"], client=client)
                if retry.get("ok"):
                    if clock:
                        clock.after_success()
                    deleted += 1
                    continue
            result["capped"] = True
            break
        if response.get("error") in {"message_not_found", "already_deleted"}:
            continue
        errors.append(_redact(str(response.get("error"))))
        if len(errors) >= 3:
            break
    result["deleted"] = deleted
    if errors:
        result["errors"] = errors
        result["ok"] = False
    return result


def maybe_sweep(queue: Path | None = None, dry_run: bool = False, force: bool = False,
                budget_sec: float = DEFAULT_BUDGET_SEC, env_path: Path | None = None,
                now_ts: float | None = None, client=None, token: str | None = None,
                identity: dict | None = None, channels: list[str] | None = None) -> dict:
    """Non-blocking entry point for launchd or a capacity_guardian tick."""
    queue = Path(queue) if queue else _queue_default()
    state_dir = queue / "state"
    state_dir.mkdir(parents=True, exist_ok=True)
    lock_path = state_dir / "slack-retention.lock"
    state_path = state_dir / "slack-retention.json"
    now_ts = time.time() if now_ts is None else float(now_ts)
    result = {
        "ok": True,
        "action": "ok",
        "dry_run": bool(dry_run),
        "channels": [],
        "qualifying": 0,
        "deleted": 0,
    }

    lock_fh = lock_path.open("a+", encoding="utf-8")
    try:
        try:
            fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            result["action"] = "locked"
            return result
        if not force and not dry_run and state_path.is_file():
            try:
                previous = json.loads(state_path.read_text(encoding="utf-8"))
                last = float(previous.get("last_epoch") or 0)
                if last and now_ts - last < COOLDOWN_SEC:
                    result["action"] = "cooldown"
                    result["age_sec"] = int(now_ts - last)
                    return result
            except (OSError, ValueError, TypeError, json.JSONDecodeError):
                pass

        # Never reach Slack from a regression or unit test unless the test
        # passed an explicit client (live network is blocked).
        if (
            client is None
            and token is None
            and os.environ.get("AQ_TEST_NO_IMSG") == "1"
            and not os.environ.get("SLACK_RETENTION_ALLOW")
        ):
            result["action"] = "skipped-test"
            return result

        resolved_token = token if token is not None else load_bot_token(env_path)
        if not resolved_token or not str(resolved_token).startswith("xox"):
            result["action"] = "skipped-no-token"
            result["ok"] = True
            return result

        api = client or _api
        clock = RateClock(budget_sec)
        try:
            ident = identity or auth_identity(resolved_token, client=api)
        except RetentionError as exc:
            result["action"] = "auth-failed"
            result["ok"] = False
            result["error"] = str(exc)
            return result

        names = list(channels or CHANNELS.keys())
        rows = []
        for name in names:
            if clock.exhausted():
                break
            row = sweep_channel(
                resolved_token, name, ident, now_ts, dry_run=dry_run,
                client=api, clock=clock, max_deletes=MAX_DELETES_PER_RUN,
                queue=queue,
            )
            rows.append(row)
            result["qualifying"] += int(row.get("qualifying") or 0)
            result["deleted"] += int(row.get("deleted") or 0)
            if not row.get("ok", True):
                result["ok"] = False
        result["channels"] = rows
        result["action"] = "dry-run" if dry_run else "ok"
        if not dry_run:
            state_path.write_text(
                json.dumps({
                    "last_epoch": now_ts,
                    "qualifying": result["qualifying"],
                    "deleted": result["deleted"],
                    "ok": result["ok"],
                    "action": result["action"],
                }, indent=2)
                + "\n",
                encoding="utf-8",
            )
        return result
    finally:
        try:
            fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
        lock_fh.close()


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--queue", type=Path, default=None)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--env", dest="env_path", default=None)
    parser.add_argument("--budget-sec", type=float, default=DEFAULT_BUDGET_SEC)
    args = parser.parse_args(argv)
    env_path = Path(args.env_path) if args.env_path else None
    result = maybe_sweep(
        queue=args.queue,
        dry_run=args.dry_run,
        force=args.force,
        budget_sec=args.budget_sec,
        env_path=env_path,
    )
    # Public output is counts only; never dump env or tokens.
    printable = {
        "ok": result.get("ok"),
        "action": result.get("action"),
        "dry_run": result.get("dry_run"),
        "qualifying": result.get("qualifying"),
        "deleted": result.get("deleted"),
        "channels": [
            {
                "channel": row.get("channel"),
                "ttl_hours": row.get("ttl_hours"),
                "qualifying": row.get("qualifying"),
                "deleted": row.get("deleted"),
                "ok": row.get("ok"),
                "error": row.get("error"),
            }
            for row in (result.get("channels") or [])
        ],
    }
    if result.get("error"):
        printable["error"] = _redact(str(result["error"]))
    if result.get("action") == "cooldown":
        printable["age_sec"] = result.get("age_sec")
    print(json.dumps(printable))
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
