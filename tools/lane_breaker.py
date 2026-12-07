#!/usr/bin/env python3
"""Provider circuit breaker for the Mini dispatcher (fault-injection fix, Nov 20 2026).

Problem (tests/fault_injection codex-err, LESSONS Nov 20 1:09-1:25 PM ET): when Codex or
Antigravity is down (5xx, lost network, usage limit) every job exits in seconds and the
dispatcher keeps launching. A 10-task backlog burned 60 Codex calls and ended NEEDS_ATTENTION
in about a minute, and the only stop was a person reading codex.log and running pause.sh.

Behaviour (no model calls, no network):
  * classify(): reads the job's own runner log tail and RESULT.md. Only real runner error
    lines count ("ERROR: You've hit your usage limit", "ERROR: unexpected status 5xx",
    stream/connection errors, AGY_ERROR, agy not installed). A report that merely mentions
    429 or a usage limit is not a provider failure.
  * record_failure(): a usage-limit line opens the breaker until the reset time it names.
    Other outages open it after FAILS_TO_OPEN failures inside WINDOW_SEC, for a backoff that
    doubles per trip (BASE_BACKOFF_SEC up to MAX_BACKOFF_SEC).
  * allow(): closed -> launch. Open -> no launches for that provider. After open_until the
    breaker is half-open: exactly one probe launch; its success closes it, its failure
    re-opens it with a longer backoff. No infinite retry loop, no tight relaunch loop.
  * One ALERT per incident (closed -> open). Re-trips inside the same incident only log.
    The alert clears when the breaker closes.
State: dispatch/breaker.json (survives restarts). CLI: lane_breaker.py --status [--queue Q]
"""
from __future__ import annotations

import argparse
import datetime as dt
import fcntl
import json
import re
import sys
import time
from pathlib import Path

WINDOW_SEC = 10 * 60
FAILS_TO_OPEN = 3
BASE_BACKOFF_SEC = 5 * 60
MAX_BACKOFF_SEC = 60 * 60
PROBE_STALE_SEC = 45 * 60
QUOTA_MAX_SEC = 8 * 24 * 3600
FAST_FAIL_SEC = 180  # an infra failure that ends this fast never did the task's work

LANE_PROVIDER = {"headless": "codex", "screen": "codex", "browser-parallel": "codex", "cloud": "codex", "gemini": "agy"}
ALERT_KIND = {"codex": "CODEX-DOWN", "agy": "GEMINI-DOWN"}

CODEX_QUOTA = re.compile(r"^ERROR: You[\u2019']ve hit your usage limit\b.*$", re.M)
CODEX_RESET = re.compile(r"try again at ([A-Z][a-z]{2}) (\d{1,2})(?:st|nd|rd|th)?, (\d{4}) (\d{1,2}):(\d{2}) ?([AP]M)")
OUTAGE = re.compile(
    r"^(?:ERROR|Error|error): (?:unexpected status (?:5\d\d|429)|stream error|.*error sending request|"
    r".*[Cc]onnection (?:refused|reset)|.*(?:timed out|timeout) (?:connecting|waiting for)|.*network is unreachable|"
    r".*Could not resolve host|.*upstream unavailable).*$",
    re.M,
)
AGY_DOWN = re.compile(r"AGY_ERROR|Antigravity CLI \(agy\) is not installed|^ERROR: Antigravity", re.M)
MONTHS = {m: i for i, m in enumerate(("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"), 1)}


def _path(queue: Path) -> Path:
    return Path(queue) / "dispatch" / "breaker.json"


def _num(value, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _load(queue: Path) -> dict:
    """Breaker state, with malformed parts dropped so the breaker keeps working.

    A non-object file or a non-object provider entry used to raise AttributeError in allow()
    and record_failure(). dispatch_pass caught it as breaker-error and launched anyway, and
    record_failure() never reached _save(), so the bad file stayed and the outage breaker was
    off for good. Dropping the bad entry lets the next failure or success rewrite clean state."""
    try:
        data = json.loads(_path(queue).read_text())
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    clean = {}
    for provider, st in data.items():
        if not isinstance(st, dict):
            continue
        if not isinstance(st.get("fails"), list):
            st["fails"] = []
        st["fails"] = [t for t in st["fails"] if isinstance(t, (int, float)) and not isinstance(t, bool)]
        if not isinstance(st.get("probe", {}), dict):
            st.pop("probe", None)
        clean[provider] = st
    return clean


def _save(queue: Path, data: dict) -> None:
    p = _path(queue)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(".breaker.json.tmp")
    tmp.write_text(json.dumps(data, indent=1, sort_keys=True))
    tmp.replace(p)


class _Lock:
    def __init__(self, queue: Path):
        self.p = Path(queue) / "dispatch" / ".breaker.lock"

    def __enter__(self):
        self.p.parent.mkdir(parents=True, exist_ok=True)
        self.f = self.p.open("a")
        fcntl.flock(self.f, fcntl.LOCK_EX)
        return self

    def __exit__(self, *a):
        fcntl.flock(self.f, fcntl.LOCK_UN)
        self.f.close()


def _tail(path: Path, n: int = 6000) -> str:
    try:
        with path.open("rb") as fh:
            fh.seek(0, 2)
            size = fh.tell()
            fh.seek(max(0, size - n))
            return fh.read().decode(errors="replace")
    except OSError:
        return ""


def provider_for_lane(lane: str) -> str | None:
    return LANE_PROVIDER.get((lane or "headless").strip().lower())


def prestart_exit(directory, lane: str, status: str, launched: str) -> str:
    """T-15407 (Nov 24 2026): reason string when a claude.sh run died before its body started, else "".

    Nine Claude tickets exited MISSING in seconds with no claude start line, no DEFERRED.md and an
    untouched .metadata_never_index (claude.sh touches it before anything else that can fail). The
    dispatcher filed each as a plain RUN_FAILED, which is never retried for non-repo work. The job
    did nothing, so it is INFRA_FAIL and a retry repeats nothing."""
    if str(status).upper() != "MISSING" or (lane or "").strip().lower() != "claude":
        return ""
    d = Path(directory)
    try:
        t0 = dt.datetime.fromisoformat(str(launched)).timestamp()
    except (TypeError, ValueError):
        return ""
    for name in ("claude.log", "claude.json", "claude-auth-status.json", "claude-cmd.log", "RESULT.md", "TIMEOUT.md"):
        if (d / name).exists():
            return ""
    try:
        touched = (d / ".metadata_never_index").stat().st_mtime
    except OSError:
        touched = 0.0
    if touched >= t0 - 1:
        return ""
    return "claude.sh exited before its first step (no claude.log, no auth status, .metadata_never_index untouched)"


def parse_codex_reset(text: str, now: float | None = None) -> float | None:
    m = CODEX_RESET.search(text or "")
    if not m:
        return None
    mon, day, year, hh, mm, ap = m.groups()
    h = int(hh) % 12 + (12 if ap == "PM" else 0)
    try:
        when = dt.datetime(int(year), MONTHS[mon], int(day), h, int(mm)).astimezone()
    except (KeyError, ValueError):
        return None
    ts = when.timestamp()
    now = now or time.time()
    return min(ts, now + QUOTA_MAX_SEC) if ts > now else None


def classify(directory: Path, lane: str, status: str, run_seconds: float | None = None):
    """Return (provider, kind, reset_ts) for a provider/infra failure, else None."""
    provider = provider_for_lane(lane)
    if not provider or str(status).upper() == "SUCCESS":
        return None
    d = Path(directory)
    logs = ["codex.log", "codex-continue.log"] if provider == "codex" else ["gemini.log", "gemini-continue.log", "RESULT.md"]
    text = "\n".join(_tail(d / name) for name in logs)
    if provider == "codex":
        if CODEX_QUOTA.search(text):
            return provider, "quota", parse_codex_reset(text)
        if OUTAGE.search(text) and (run_seconds is None or run_seconds <= FAST_FAIL_SEC):
            return provider, "outage", None
        return None
    if AGY_DOWN.search(text) or (OUTAGE.search(text) and (run_seconds is None or run_seconds <= FAST_FAIL_SEC)):
        return provider, "outage", None
    return None


def _alert(queue: Path, provider: str, reason: str, log=None) -> None:
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import raise_alert
        raise_alert.raise_alert(Path(queue), ALERT_KIND.get(provider, provider.upper() + "-DOWN"), reason, send_imsg=True)
    except Exception as error:  # an alert failure must never break dispatch
        if log:
            log("watchdog", "breaker-alert-error", f"{type(error).__name__}: {error}")


def _clear(queue: Path, provider: str) -> None:
    try:
        import raise_alert
        raise_alert.clear_alert(Path(queue), ALERT_KIND.get(provider, provider.upper() + "-DOWN"))
    except Exception:
        pass


def record_failure(queue: Path, provider: str, kind: str, reset_ts: float | None = None, task: str = "",
                   log=None, now: float | None = None) -> dict:
    now = now or time.time()
    with _Lock(queue):
        data = _load(queue)
        st = data.setdefault(provider, {"state": "closed", "fails": [], "backoff": BASE_BACKOFF_SEC, "trips": 0})
        st["fails"] = [t for t in st.get("fails", []) if now - t <= WINDOW_SEC] + [now]
        st["last_failure"] = {"at": now, "kind": kind, "task": task}
        was = st.get("state", "closed")
        opened = False
        if kind == "quota":
            until = reset_ts or (now + MAX_BACKOFF_SEC)
            st.update(state="open", open_until=until, reason=f"{provider} usage limit (real runner error) on {task}")
            opened = True
        elif was == "half-open" or len(st["fails"]) >= FAILS_TO_OPEN:
            prior = _num(st.get("backoff"), BASE_BACKOFF_SEC) or BASE_BACKOFF_SEC
            back = prior if was != "half-open" else min(MAX_BACKOFF_SEC, 2 * prior)
            st.update(state="open", open_until=now + back, backoff=back,
                      reason=f"{provider} outage: {len(st['fails'])} fast runner failures in {WINDOW_SEC // 60} min, last {task}")
            opened = True
        st.pop("probe", None) if opened else None
        if opened:
            st["trips"] = int(_num(st.get("trips"))) + 1
            st.setdefault("incident_started", now)
        _save(queue, data)
    if opened and log:
        log(task or "watchdog", "breaker-open",
            f"provider={provider} kind={kind} until={dt.datetime.fromtimestamp(st['open_until']).strftime('%Y-%m-%d %H:%M ET')} trips={st['trips']}")
    if opened and was == "closed":
        _alert(queue, provider, st["reason"] + f". New {provider} launches are held until "
               + dt.datetime.fromtimestamp(st["open_until"]).strftime("%Y-%m-%d %H:%M ET")
               + "; one probe runs then, and other lanes keep working.", log)
    return st


def record_success(queue: Path, provider: str, task: str = "", log=None) -> None:
    with _Lock(queue):
        data = _load(queue)
        st = data.get(provider)
        if not st:
            return
        was = st.get("state", "closed")
        data[provider] = {"state": "closed", "fails": [], "backoff": BASE_BACKOFF_SEC, "trips": 0,
                          "last_success": {"at": time.time(), "task": task}}
        _save(queue, data)
    if was != "closed":
        if log:
            log(task or "watchdog", "breaker-closed", f"provider={provider} probe or job succeeded")
        _clear(queue, provider)


def allow(queue: Path, provider: str, task: str = "", now: float | None = None) -> tuple[bool, str]:
    """True if a launch on this provider may start now. Claims the single half-open probe."""
    if not provider:
        return True, ""
    now = now or time.time()
    with _Lock(queue):
        data = _load(queue)
        st = data.get(provider)
        if not st or st.get("state", "closed") == "closed":
            return True, ""
        until = _num(st.get("open_until"))
        if st["state"] == "open" and now < until:
            return False, f"{provider} breaker open until {dt.datetime.fromtimestamp(until).strftime('%H:%M ET')}: {st.get('reason', '')}"
        probe = st.get("probe") or {}
        if probe and now - _num(probe.get("at")) < PROBE_STALE_SEC:
            return False, f"{provider} breaker half-open: waiting on probe {probe.get('task')}"
        st["state"] = "half-open"
        st["probe"] = {"at": now, "task": task}
        _save(queue, data)
        return True, f"{provider} breaker half-open: probe {task}"


def release_probe(queue: Path, provider: str, task: str = "") -> None:
    """Give back a half-open probe claim when the launch did not actually start."""
    with _Lock(queue):
        data = _load(queue)
        st = data.get(provider) or {}
        if st.get("probe", {}).get("task") == task:
            st.pop("probe", None)
            _save(queue, data)


def is_open(queue: Path, provider: str, now: float | None = None) -> tuple[bool, str]:
    """Read-only view (no probe claim) for reroute decisions."""
    now = now or time.time()
    st = _load(queue).get(provider) or {}
    if st.get("state") == "open" and now < _num(st.get("open_until")):
        return True, st.get("reason", "")
    if st.get("state") == "half-open" and st.get("probe"):
        return True, "half-open probe in flight"
    return False, ""


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--queue", default=str(Path.home() / "agent-queue"))
    ap.add_argument("--status", action="store_true")
    ap.add_argument("--reset", default="", help="provider to force closed (manual recovery)")
    a = ap.parse_args(argv)
    if a.reset:
        record_success(Path(a.queue), a.reset, task="manual-reset")
    print(json.dumps(_load(Path(a.queue)), indent=1, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
