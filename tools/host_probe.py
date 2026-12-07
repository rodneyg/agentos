#!/usr/bin/env python3
"""Required-host probe for screen-lane dispatch (Advisor Loop S4, T-994841232299592121795516480765).

A ticket may name the browser host it needs in a REQUIRES_HOST file (first word: regular-chrome or
agent-chrome; optional second word: the existing incident id, for example L-0001). Before the dispatcher
claims it, hold(entry, key, queue) probes that host. If the host is unreachable the ticket is held in
ready/ with a reason: no claimed marker, no attempt row, no launch. One blocker row is recorded per
outage episode (not per dispatch pass). When the host returns, the next pass claims the ticket through
the normal launch path (its own duplicate guard keeps that to exactly one claim).

Probe sources, first match wins: env AQ_HOST_<HOST>=up|down (tests), flag file
<queue>/state/host_down/<host> (manual outage), then the live check (pgrep for regular Chrome). A probe
error counts as down (fail closed, nothing is spent).
"""
import json
import os
import subprocess
import time
from pathlib import Path

KNOWN = {"regular-chrome", "agent-chrome"}


def requirement(entry):
    """(host, incident) from the ticket's REQUIRES_HOST file, or (None, None)."""
    f = Path(entry) / "REQUIRES_HOST"
    try:
        words = f.read_text(errors="replace").split()
    except OSError:
        return None, None
    if not words or words[0] not in KNOWN:
        return None, None
    return words[0], (words[1] if len(words) > 1 else "")


def host_up(host, queue):
    env = os.environ.get("AQ_HOST_" + host.upper().replace("-", "_"))
    if env in ("up", "down"):
        return env == "up", "env override"
    if (Path(queue) / "state" / "host_down" / host).exists():
        return False, "host_down flag"
    try:
        if host == "regular-chrome":
            r = subprocess.run(["/usr/bin/pgrep", "-x", "Google Chrome"], capture_output=True, timeout=10)
            return r.returncode == 0, "pgrep Google Chrome"
        if host == "agent-chrome":
            r = subprocess.run(["/usr/bin/pgrep", "-f", "agent-parallel"], capture_output=True, timeout=10)
            return r.returncode == 0, "pgrep agent-parallel"
    except (OSError, subprocess.SubprocessError) as error:
        return False, f"probe error {type(error).__name__}"
    return False, "unknown host"


def _state_path(queue):
    return Path(queue) / "dispatch" / "host_hold.json"


def _load(queue):
    try:
        return json.loads(_state_path(queue).read_text())
    except (OSError, ValueError):
        return {}


def _save(queue, data):
    p = _state_path(queue)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=1, sort_keys=True))
    tmp.replace(p)


def _stamp():
    return time.strftime("%Y-%m-%d %H:%M:%S")


def hold(entry, key, queue, log=None):
    """Return a reason string when the ticket must be held (host down), else None. Never raises."""
    try:
        host, incident = requirement(entry)
        if not host:
            return None
        up, how = host_up(host, queue)
        data = _load(queue)
        rec = data.get(key)
        if up:
            if rec:
                if log:
                    log(key, "dispatch-host-restored", f"{host} reachable again after {rec.get('checks', 0)} held checks; claiming")
                data.pop(key, None)
                _save(queue, data)
            return None
        if not rec:
            rec = {"host": host, "incident": incident, "since": _stamp(), "checks": 0}
            row = "\t".join([_stamp(), key, host, incident or "-", how])
            bl = Path(queue) / "dispatch" / "host_blockers.tsv"
            bl.parent.mkdir(parents=True, exist_ok=True)
            with bl.open("a") as fh:
                fh.write(row + "\n")
        rec["checks"] = rec.get("checks", 0) + 1
        data[key] = rec
        _save(queue, data)
        reason = f"required host {host} unreachable ({how}); held since {rec['since']}, check {rec['checks']}, no attempt used"
        if log:
            log(key, "dispatch-host-held", reason)
        return reason
    except Exception as error:  # noqa: BLE001
        if log:
            log(key, "dispatch-host-probe-error", f"{type(error).__name__}: {error}")
        return None
