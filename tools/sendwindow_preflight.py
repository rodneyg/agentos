#!/usr/bin/env python3
"""5:35 AM ET Mon Nov 30 preflight for the shared send browser.

Makes Chrome for Testing (profiles/agent-parallel, CDP 9460) steady before
the 5:45-7:30 AM quiet window. If the browser is bloated (family RSS at or
over 3072 MB) or CDP is unhealthy, do one clean restart, then confirm CDP
answers and a Gmail page loads. Writes state/sendwindow-preflight-20261130.json.

Read-only toward the send jobs: does not load, unload, or run them, and
sends nothing. --dry-run reports what it would do and still probes CDP
and Gmail when the browser is already up.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
import time
from pathlib import Path
from urllib.request import urlopen
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/Detroit")
Q_DEFAULT = Path(os.environ.get("AQ_ROOT") or os.environ.get("AGENT_QUEUE") or (Path.home() / "agent-queue"))
sys.path.insert(0, str(Q_DEFAULT / "tools"))

import sendwindow_quiet as sw  # noqa: E402
import chrome_reaper as cr  # noqa: E402

OUT_REL = "state/sendwindow-preflight-20261130.json"
GMAIL_URL = "https://mail.google.com/mail/u/0/"


def now_et(now=None) -> dt.datetime:
    return sw.as_datetime(now)


def cft_snapshot(queue: Path) -> dict:
    procs = cr.list_processes()
    rss, pids = cr.shared_cft_family_rss_mb(procs)
    port = sw.cdp_port(queue)
    answering = sw.cdp_answers(port=port, queue=queue)
    return {
        "family_rss_mb": rss,
        "root_pids": pids,
        "port": port,
        "cdp_ok": answering,
        "bloated": rss >= float(sw.BLOAT_RSS_MB),
        "unhealthy": (not answering) or not pids,
    }


def _graceful_restart(queue: Path, pids: list[int], dry_run: bool) -> dict:
    """One clean restart of shared CFT only. Never everyday Chrome, never SIGKILL."""
    result = {"action": "would-restart" if dry_run else "restart", "stopped": [], "started": False, "error": ""}
    if dry_run:
        return result
    import signal as sig
    stopped = True
    for pid in pids:
        # Refuse everyday Chrome.
        # classify via live process list
        procs = cr.list_processes()
        for row in procs:
            if int(row.get("pid") or 0) == int(pid):
                cmd = cr.command_for_classify(row.get("cmd") or "")
                if cr.classify_root(cmd) == "user-chrome" or (cr.USER_CHROME_RE.search(cmd) and "for Testing" not in cmd):
                    result["action"] = "refused"
                    result["error"] = "refused: pid classified as everyday Chrome"
                    return result
        if not cr._graceful_stop_cft(int(pid), lambda p: os.kill(int(p), sig.SIGTERM)):
            stopped = False
            result["action"] = "stop-failed"
            result["error"] = f"pid {pid} did not exit after SIGTERM; left running (no SIGKILL)"
            break
        result["stopped"].append(int(pid))
    if stopped:
        cr._start_shared_cft(queue)
        result["started"] = True
        # Wait for CDP to answer, up to ~20s.
        port = sw.cdp_port(queue)
        for _ in range(40):
            if sw.cdp_answers(port=port, queue=queue):
                break
            time.sleep(0.5)
    return result


def probe_gmail(queue: Path, port: int, timeout: float = 20.0) -> dict:
    """Open a background Gmail tab over CDP, confirm it loads, close only that tab. No send."""
    out = {"ok": False, "url": "", "title": "", "error": ""}
    try:
        with urlopen(f"http://127.0.0.1:{port}/json/version", timeout=5) as resp:
            info = json.loads(resp.read().decode())
        ws = info.get("webSocketDebuggerUrl")
        if not ws:
            out["error"] = "no webSocketDebuggerUrl"
            return out
        sock, leftover = cr._ws_handshake(ws, timeout=timeout)
        try:
            mid = 1
            created, leftover = cr._cdp_call(
                sock, leftover, mid, "Target.createTarget",
                {"url": GMAIL_URL, "background": True},
            )
            target_id = ((created.get("result") or {}).get("targetId")) or ""
            if not target_id:
                out["error"] = f"createTarget failed: {str(created)[:240]}"
                return out
            # Poll target info / list pages until Gmail is in the URL or timeout.
            deadline = time.time() + timeout
            url = ""
            title = ""
            while time.time() < deadline:
                mid += 1
                listed, leftover = cr._cdp_call(sock, leftover, mid, "Target.getTargets")
                targets = (listed.get("result") or {}).get("targetInfos") or []
                for t in targets:
                    if t.get("targetId") == target_id:
                        url = t.get("url") or ""
                        title = t.get("title") or ""
                        break
                if "mail.google.com" in url and "accounts.google.com" not in url:
                    break
                # Sign-in page also means the profile loaded a Google property; still report it.
                if "accounts.google.com" in url and "signin" in url.lower():
                    break
                time.sleep(0.5)
            mid += 1
            cr._cdp_call(sock, leftover, mid, "Target.closeTarget", {"targetId": target_id})
            out["url"] = url
            out["title"] = title
            if "mail.google.com" in url or "accounts.google.com" in url:
                out["ok"] = "accounts.google.com" not in url or "mail.google.com" in url
                if "accounts.google.com" in url and "mail.google.com" not in url:
                    out["ok"] = False
                    out["error"] = "gmail redirected to sign-in; profile may be signed out"
            else:
                out["error"] = f"gmail did not load within {timeout}s; last url={url!r}"
        finally:
            try:
                sock.close()
            except OSError:
                pass
    except Exception as exc:  # noqa: BLE001
        out["error"] = f"{type(exc).__name__}: {exc}"[:300]
    return out


def run(queue: Path, dry_run: bool = False, now=None, do_lanes: bool | None = None) -> dict:
    current = now_et(now)
    before = cft_snapshot(queue)
    # Hold heavy lanes during the preflight slot or when the caller is the 5:35 job.
    if do_lanes is None:
        do_lanes = sw.in_preflight_slot(current) and not dry_run
    lanes = {"action": "skipped", "reason": "not in 5:30-5:45 preflight slot or dry-run"}
    if do_lanes or (sw.in_preflight_slot(current) and dry_run):
        lanes = sw.hold_heavy_lanes(queue, now=current, dry_run=dry_run or not do_lanes)
    need_restart = bool(before["bloated"] or before["unhealthy"])
    restart = {"action": "none", "reason": "cdp healthy and family RSS below bloated line"}
    if need_restart:
        why = []
        if before["bloated"]:
            why.append(f"family RSS {before['family_rss_mb']} MB >= {sw.BLOAT_RSS_MB} MB")
        if before["unhealthy"]:
            why.append("CDP unhealthy or no shared CFT root")
        restart = _graceful_restart(queue, list(before["root_pids"] or []), dry_run=dry_run)
        restart["reason"] = "; ".join(why)
        # If there is no root and CDP is down, start without a stop.
        if not before["root_pids"] and before["unhealthy"] and not dry_run and restart.get("action") != "refused":
            cr._start_shared_cft(queue)
            restart["action"] = "started"
            restart["started"] = True
            port = sw.cdp_port(queue)
            for _ in range(40):
                if sw.cdp_answers(port=port, queue=queue):
                    break
                time.sleep(0.5)
    after = cft_snapshot(queue)
    gmail = {"ok": False, "error": "skipped: CDP not answering", "url": "", "title": ""}
    if after["cdp_ok"]:
        gmail = probe_gmail(queue, after["port"])
    elif dry_run and not after["cdp_ok"]:
        gmail = {"ok": False, "error": "CDP not answering; would confirm Gmail after a real restart", "url": "", "title": ""}
    ok = bool(after["cdp_ok"] and gmail.get("ok"))
    # A dry-run that would restart cannot claim the post-restart Gmail proof.
    if dry_run and need_restart:
        ok = False
    result = {
        "ts": current.strftime("%Y-%m-%d %H:%M:%S ET"),
        "dry_run": dry_run,
        "ok": ok,
        "bloat_line_mb": sw.BLOAT_RSS_MB,
        "before": before,
        "restart": restart,
        "after": after,
        "gmail": gmail,
        "lanes": lanes,
        "browser": {
            "profile": "profiles/agent-parallel",
            "cdp_port": after["port"],
            "shared_with_board_and_other_lanes": True,
        },
        "notes": (
            "Bloat line is 3072 MB, same as chrome_reaper. Tonight (Nov 29 ~20:00-20:18 ET) "
            "a soft restart cut RSS then it returned to 7-10 GB and swap free fell to 925 MB "
            "(headless cap 0). Preflight restarts once if bloated or unhealthy; the 5:45-7:30 "
            "quiet window then blocks further soft restarts."
        ),
    }
    return result


def write_result(queue: Path, result: dict, dest: Path | None = None) -> Path:
    path = dest or (queue / OUT_REL)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(result, indent=2) + "\n")
    return path


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Mon Nov 30 5:35 AM send-browser preflight")
    parser.add_argument("--queue", default="")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--as-of", default="")
    parser.add_argument("--output", default="")
    parser.add_argument("--hold-lanes", action="store_true", help="hold board-steps even outside the 5:35 slot")
    parser.add_argument("--no-hold-lanes", action="store_true")
    args = parser.parse_args(argv)
    queue = Path(args.queue) if args.queue else Q_DEFAULT
    sys.path.insert(0, str(queue / "tools"))
    now = args.as_of or None
    do_lanes = True if args.hold_lanes else False if args.no_hold_lanes else None
    result = run(queue, dry_run=args.dry_run, now=now, do_lanes=do_lanes)
    dest = Path(args.output) if args.output else None
    path = write_result(queue, result, dest=dest)
    print(json.dumps(result, indent=2))
    print(f"wrote {path}")
    return 0 if result.get("ok") or args.dry_run else 1


if __name__ == "__main__":
    raise SystemExit(main())
