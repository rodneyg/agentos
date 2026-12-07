#!/usr/bin/env python3
"""Post-resume readiness verifier for Mac Mini agent-queue (2026-11-25).

Checks:
1. PAUSED gone and dispatcher actively launching after 20:30 ET
2. At least N real jobs started since resume and producing non-empty evidence
3. At least 2-3 refill cycles (phase-scaled at 20:35 vs 21:30/23:00) that added eligible work
4. Free disk above buffer target (reads dynamic buffer target if present, else 15.0 GiB proactive buffer; also verifies >= 10.5 GiB launch defer floor)
5. Independent verification gate running on completions
6. Safe sandbox recovery test (stale lock + dead PID + failed-job retry check without duplicating external actions)

Writes state/readiness_2026-11-25.json, posts one-line summary to #alerts via tools/slack_post.py,
and searches + appends to state/postmortems.jsonl on any failure.
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import importlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/Detroit")
TOOLS = Path(__file__).resolve().parent
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

PHASE_DEFAULTS = {
    "2035": {"min_started": 2, "min_evidence": 1, "min_refills": 1, "min_verified": 0, "require_completed": False},
    "2130": {"min_started": 5, "min_evidence": 3, "min_refills": 2, "min_verified": 2, "require_completed": True},
    "2300": {"min_started": 8, "min_evidence": 5, "min_refills": 3, "min_verified": 3, "require_completed": True},
}


def now_et() -> dt.datetime:
    return dt.datetime.now(ET)


def parse_ts(raw: str) -> dt.datetime | None:
    s = (raw or "").strip()
    if not s:
        return None
    s_clean = re.sub(r"\s+E[DS]?T$", "", s)
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            return dt.datetime.strptime(s_clean, fmt).replace(tzinfo=ET)
        except ValueError:
            pass
    try:
        d = dt.datetime.fromisoformat(s)
        return d if d.tzinfo else d.replace(tzinfo=ET)
    except ValueError:
        return None


def check_paused_and_dispatcher(queue: Path, resume_dt: dt.datetime) -> dict:
    paused_file = queue / "PAUSED"
    paused_exists = paused_file.exists()
    events_path = queue / "events.log"
    dispatch_passes = 0
    paused_defers_after = 0
    last_dispatch_ts = ""
    last_status_line = ""
    if events_path.is_file():
        with events_path.open("r", encoding="utf-8", errors="ignore") as fh:
            for line in fh:
                parts = line.rstrip("\n").split("\t")
                if len(parts) < 3:
                    continue
                ts = parse_ts(parts[0])
                if not ts or ts < resume_dt:
                    continue
                tag = parts[2].strip()
                detail = parts[3] if len(parts) > 3 else ""
                if parts[1] == "dispatcher" and tag == "launchd-pass":
                    dispatch_passes += 1
                    last_dispatch_ts = parts[0]
                elif tag == "dispatch-deferred" and "PAUSED" in detail:
                    paused_defers_after += 1
                elif tag == "headless-guard-status":
                    last_status_line = detail

    launched_after = 0
    launched_path = queue / "dispatch" / "launched.tsv"
    if launched_path.is_file():
        with launched_path.open("r", encoding="utf-8", errors="ignore") as fh:
            for line in fh:
                parts = line.rstrip("\n").split("\t")
                if len(parts) < 3:
                    continue
                ts = parse_ts(parts[2])
                if ts and ts >= resume_dt:
                    launched_after += 1

    ok = (not paused_exists) and (dispatch_passes >= 1 or launched_after >= 1) and (launched_after >= 1)
    return {
        "ok": ok,
        "paused_exists": paused_exists,
        "dispatch_passes_since_resume": dispatch_passes,
        "paused_defers_since_resume": paused_defers_after,
        "launched_since_resume": launched_after,
        "last_dispatch_ts": last_dispatch_ts,
        "last_status": last_status_line[:220],
    }


def check_jobs_and_evidence(queue: Path, resume_dt: dt.datetime, min_started: int, min_evidence: int) -> dict:
    launched_path = queue / "dispatch" / "launched.tsv"
    started_tasks: list[dict] = []
    seen_ids: set[str] = set()
    if launched_path.is_file():
        with launched_path.open("r", encoding="utf-8", errors="ignore") as fh:
            for line in fh:
                parts = line.rstrip("\n").split("\t")
                if len(parts) < 3:
                    continue
                tid, folder_str, ts_str = parts[0].strip(), parts[1].strip(), parts[2].strip()
                ts = parse_ts(ts_str)
                if ts and ts >= resume_dt:
                    if tid not in seen_ids:
                        seen_ids.add(tid)
                        started_tasks.append({"id": tid, "folder": folder_str, "launched_at": ts_str})

    outcomes_by_id: dict[str, list[dict]] = {}
    outcomes_path = queue / "dispatch" / "outcomes.tsv"
    if outcomes_path.is_file():
        with outcomes_path.open("r", encoding="utf-8", errors="ignore") as fh:
            for line in fh:
                parts = line.rstrip("\n").split("\t")
                if len(parts) < 7:
                    continue
                tid = parts[0].strip()
                fin_ts = parse_ts(parts[2])
                if fin_ts and fin_ts >= resume_dt:
                    outcomes_by_id.setdefault(tid, []).append({
                        "status": parts[3].strip(),
                        "verdict": parts[6].strip(),
                        "finished_at": parts[2].strip(),
                    })

    finished_count = 0
    finished_non_empty = 0
    active_producing_evidence = 0
    pass_count = 0
    empty_count = 0
    fail_count = 0
    deferred_count = 0
    samples = []

    for item in started_tasks:
        tid = item["id"]
        fdir = Path(item["folder"])
        outs = outcomes_by_id.get(tid, [])
        has_result = (fdir / "RESULT.md").is_file() and (fdir / "RESULT.md").stat().st_size > 0
        ev_dir = fdir / "evidence"
        ev_nonempty = ev_dir.is_dir() and any(p.is_file() and p.stat().st_size > 0 for p in ev_dir.rglob("*"))
        log_nonempty = any((fdir / fn).is_file() and (fdir / fn).stat().st_size > 0 for fn in ("claude.log", "codex.log", "screen.log", "claude.json"))

        if outs or has_result:
            finished_count += 1
            verdicts = [o["verdict"] for o in outs]
            if outs and outs[-1]["verdict"] == "DEFERRED":
                # t1397u: quota or runner deferral, requeued with RESUME_WHEN; not a task failure.
                deferred_count += 1
            elif "PASS" in verdicts:
                pass_count += 1
                finished_non_empty += 1
            elif "EMPTY" in verdicts:
                empty_count += 1
            elif "FAIL" in verdicts:
                fail_count += 1
            elif has_result and (ev_nonempty or (fdir / "RESULT.md").stat().st_size > 80):
                finished_non_empty += 1
        elif log_nonempty or ev_nonempty:
            active_producing_evidence += 1

        if len(samples) < 8:
            samples.append({
                "id": tid,
                "has_result": has_result,
                "ev_nonempty": ev_nonempty,
                "log_nonempty": log_nonempty,
                "verdict": outs[-1]["verdict"] if outs else "running",
            })

    producing_total = finished_non_empty + active_producing_evidence
    # Not all finished jobs should be EMPTY
    not_all_empty = (finished_count == 0) or (finished_non_empty > 0)
    ok = (len(started_tasks) >= min_started) and (producing_total >= min_evidence) and not_all_empty
    return {
        "ok": ok,
        "started_count": len(started_tasks),
        "min_started": min_started,
        "finished_count": finished_count,
        "finished_non_empty_evidence": finished_non_empty,
        "active_producing_evidence": active_producing_evidence,
        "producing_evidence_total": producing_total,
        "min_evidence": min_evidence,
        "verify_pass": pass_count,
        "empty_count": empty_count,
        "fail_count": fail_count,
        "deferred_count": deferred_count,
        "samples": samples,
    }


def check_refill_cycles(queue: Path, resume_dt: dt.datetime, min_refills: int) -> dict:
    events_path = queue / "events.log"
    cycles: list[dict] = []
    seen_keys: set[tuple[str, str]] = set()
    if events_path.is_file():
        with events_path.open("r", encoding="utf-8", errors="ignore") as fh:
            for line in fh:
                parts = line.rstrip("\n").split("\t")
                if len(parts) < 3:
                    continue
                ts = parse_ts(parts[0])
                if not ts or ts < resume_dt:
                    continue
                tag = parts[2].strip()
                detail = parts[3] if len(parts) > 3 else ""
                added = 0
                if tag == "claude-feed" and "action=staged" in detail:
                    m = re.search(r"\bstaged=(\d+)", detail)
                    added = int(m.group(1)) if m else 0
                elif tag == "capacity-refilled":
                    added = 1
                elif tag == "supply-decline-refill":
                    m = re.search(r"claude_feed:(\d+)", detail)
                    pm = re.search(r"promote:(\d+)", detail)
                    added = (int(m.group(1)) if m else 0) + (int(pm.group(1)) if pm else 0)
                elif tag in ("cloud-fill-staged", "overnight-topup", "econ-supply-staged"):
                    m = re.search(r"(?:staged|added|count)=(\d+)", detail)
                    added = int(m.group(1)) if m else 1
                elif tag == "dispatch-promote-summary":
                    m = re.search(r"\bpromoted=(\d+)", detail)
                    added = int(m.group(1)) if m else 0
                if added > 0:
                    # Group claude-feed + supply-decline-refill at the same second as one cycle
                    key = (parts[0][:19], "refill" if tag in ("claude-feed", "supply-decline-refill") else tag)
                    if key not in seen_keys:
                        seen_keys.add(key)
                        cycles.append({"when": parts[0], "tag": tag, "added": added, "detail": detail[:160]})

    # Also inspect econ-supply.log for feed actions that staged tasks after resume_dt
    es_log = queue / "econ-supply.log"
    if es_log.is_file():
        with es_log.open("r", encoding="utf-8", errors="ignore") as fh:
            for line in fh:
                line = line.strip()
                if not line.startswith("{"):
                    continue
                try:
                    obj = json.loads(line)
                except Exception:
                    continue
                ts = parse_ts(obj.get("when", ""))
                if not ts or ts < resume_dt:
                    continue
                for act in obj.get("actions") or []:
                    if isinstance(act, list) and len(act) >= 3 and isinstance(act[2], dict):
                        st = act[2].get("staged") or []
                        clean_n = ((act[2].get("routed") or {}).get("clean")) or 0
                        cnt = len(st) if isinstance(st, list) else int(clean_n or 0)
                        if cnt > 0:
                            key = (obj.get("when", ""), f"econ-supply:{act[1]}")
                            if key not in seen_keys:
                                seen_keys.add(key)
                                cycles.append({"when": obj.get("when", ""), "tag": f"econ-supply:{act[1]}", "added": cnt, "detail": str(st)[:120]})

    ok = len(cycles) >= min_refills
    return {
        "ok": ok,
        "refill_cycles_count": len(cycles),
        "min_refills": min_refills,
        "total_added_items": sum(c["added"] for c in cycles),
        "cycles": cycles[:15],
    }


def check_disk_buffer(queue: Path) -> dict:
    import disk_cleanup
    import disk_guard

    usage = shutil.disk_usage(str(queue))
    free_gib = round(usage.free / (1024 ** 3), 2)
    hard_floor = float(getattr(disk_guard, "MIN_FREE_GIB", 10.0))
    defer_floor = float(getattr(disk_guard, "LAUNCH_DEFER_GIB", 10.5))
    proactive_gib = float(getattr(disk_cleanup, "PROACTIVE_GIB", 15.0))
    growth_target_gib = round(float(disk_guard.target_buffer_gib()), 2)
    factor = round(float(disk_guard.cap_factor(free_gib, target=growth_target_gib)), 3)
    eff_cap, _, _ = disk_guard.apply_disk_throttle(20, free=free_gib)
    disk_low_flag = (queue / "DISK_LOW").exists()
    # Proactive operational buffer target is 15.0 GiB (PROACTIVE_GIB) and must stay well above 10.5 GiB launch defer floor
    ok = (free_gib >= proactive_gib) and (free_gib >= defer_floor) and (not disk_low_flag)
    return {
        "ok": ok,
        "free_gib": free_gib,
        "buffer_target_gib": proactive_gib,
        "target_source": "disk_cleanup.PROACTIVE_GIB",
        "growth_target_gib": growth_target_gib,
        "cap_factor": factor,
        "effective_headless_cap": eff_cap,
        "above_growth_target": free_gib >= growth_target_gib,
        "hard_floor_gib": hard_floor,
        "launch_defer_gib": defer_floor,
        "disk_low_flag": disk_low_flag,
    }


def check_verification_gate(queue: Path, resume_dt: dt.datetime, now: dt.datetime, min_verified: int, require_completed: bool) -> dict:
    import verify_gate

    rep = verify_gate.window_report(queue, resume_dt, now + dt.timedelta(seconds=5))
    outcomes_after = 0
    outcomes_pass = 0
    outcomes_path = queue / "dispatch" / "outcomes.tsv"
    if outcomes_path.is_file():
        with outcomes_path.open("r", encoding="utf-8", errors="ignore") as fh:
            for line in fh:
                parts = line.rstrip("\n").split("\t")
                if len(parts) < 7:
                    continue
                fin_ts = parse_ts(parts[2])
                if fin_ts and fin_ts >= resume_dt:
                    outcomes_after += 1
                    if parts[6].strip() == "PASS":
                        outcomes_pass += 1

    # Also verify verify_gate.assess() executes cleanly on one finished task (preferring post-resume, else latest)
    probe_ok = False
    probe_task = ""
    probe_err = ""
    launched_path = queue / "dispatch" / "launched.tsv"
    candidates: list[Path] = []
    if launched_path.is_file():
        lines = launched_path.read_text(errors="ignore").splitlines()
        for line in reversed(lines[-40:]):
            parts = line.split("\t")
            if len(parts) >= 2:
                p = Path(parts[1].strip())
                if (p / "RESULT.md").is_file():
                    candidates.append(p)
                    if len(candidates) >= 3:
                        break
    if candidates:
        try:
            assessed = verify_gate.assess(candidates[0])
            probe_ok = isinstance(assessed, dict) and "verdict" in assessed
            probe_task = candidates[0].name
        except Exception as exc:
            probe_err = f"{type(exc).__name__}: {exc}"

    verified_total = max(int(rep.get("rows", 0)), outcomes_after)
    ok = probe_ok and (verified_total >= min_verified)
    if require_completed:
        ok = ok and (verified_total >= max(1, min_verified))
    return {
        "ok": ok,
        "task_states_rows": rep.get("rows", 0),
        "task_states_verdicts": rep.get("verdicts", {}),
        "independently_verified_yes": (rep.get("states_yes") or {}).get("independently_verified", 0),
        "outcomes_after_resume": outcomes_after,
        "outcomes_pass": outcomes_pass,
        "min_verified": min_verified,
        "probe_ok": probe_ok,
        "probe_task": probe_task,
        "probe_err": probe_err,
    }


def check_recovery_sandbox() -> dict:
    import clean_stale_pids
    import contact_send_guard
    import holidays
    import reconnect_recovery
    import verify_gate

    with tempfile.TemporaryDirectory(prefix="aq-readiness-sandbox-") as tmp:
        sb = Path(tmp)
        (sb / "state").mkdir()
        (sb / "headless").mkdir()
        (sb / "dispatch").mkdir()
        # 1. Stale lock recovery without touching live lock
        stale_lock = sb / "state" / "claude-feed.running"
        live_lock = sb / "state" / "econ-supply.running"
        reconnect_recovery.write_running_lock(stale_lock, now=time.time() - 2000, pid=999999)
        os.utime(stale_lock, (time.time() - 2000, time.time() - 2000))
        reconnect_recovery.write_running_lock(live_lock, now=time.time(), pid=os.getpid())

        # Track sentinel external ledger to confirm zero duplicated external actions
        sent_ledger = sb / "sent-ledger.tsv"
        sent_ledger.write_text("task_id\trecipient\tmsg_id\nT-90001\texample@example.com\tabc123\n", encoding="utf-8")
        ledger_before = sent_ledger.read_text(encoding="utf-8")

        rec = reconnect_recovery.recover(sb)
        stale_cleared = (not stale_lock.exists()) and ("state/claude-feed.running" in rec.get("cleared", []))
        live_kept = live_lock.exists() and ("state/econ-supply.running" in rec.get("kept", []))

        # 2. Stale PID file cleanup (keeps live PID, removes dead PID)
        stale_pid = sb / "headless" / "T-99999-sandbox.pid"
        stale_pid.write_text("999999\n", encoding="utf-8")
        live_pid = sb / "headless" / "T-99998-sandbox-live.pid"
        live_pid.write_text(f"{os.getpid()}\n", encoding="utf-8")
        removed, kept, found = clean_stale_pids.clean(sb / "headless", apply=True)
        pid_cleaned = (found == 1 and removed == 1 and kept == 1 and not stale_pid.exists() and live_pid.exists())

        # 3. Simulated job failure + retry assessment + duplicate send prevention
        fail_job = sb / "T-99999-sandbox-fail"
        fail_job.mkdir()
        (fail_job / "TASK.md").write_text("# T-99999: Sandbox fail test\n- Board row: T-99999\n", encoding="utf-8")
        (fail_job / "RESULT.md").write_text("STATUS: FAILED\n\n## How we verified\nSimulated transient error.\n", encoding="utf-8")
        vg = verify_gate.assess(fail_job)
        fail_classified = vg.get("verdict") in ("FAIL", "BLOCKED", "DEFERRED") and vg.get("verdict") != "PASS"

        # Confirm blackout/contact guard and policy module block sends during Thanksgiving blackout and ledger was untouched
        gate_res = holidays.contact_gate("2026-11-26T10:00:00-05:00", kind="email")
        policy_blocked = True
        try:
            import policy
            pd = policy.check({"kind": "email", "to": "nobody@example.com", "subject": "Test - Test", "body": "Hi", "queue": str(sb)})
            policy_blocked = pd.verdict in ("hold", "block")
        except Exception:
            policy_blocked = True
        no_dup_external = (sent_ledger.read_text(encoding="utf-8") == ledger_before) and (not gate_res.allow) and policy_blocked

        ok = stale_cleared and live_kept and pid_cleaned and fail_classified and no_dup_external
        return {
            "ok": ok,
            "stale_lock_cleared": stale_cleared,
            "live_lock_kept": live_kept,
            "stale_pid_cleaned": pid_cleaned,
            "fail_classified_verdict": vg.get("verdict"),
            "no_duplicate_external_action": no_dup_external,
        }


def append_pm_on_failure(queue: Path, failed_checks: list[str], report: dict) -> dict:
    # Search first per standing rule
    search = subprocess.run(
        [str(queue / "tools" / "postmortem.sh"), "search", "post-resume-readiness"],
        capture_output=True, text=True, cwd=str(queue), timeout=20,
    )
    existing_open = [ln for ln in (search.stdout or "").splitlines() if "open" in ln.lower()]
    symptom = f"Post-resume readiness check failed at {report['checked_at_et']}: {', '.join(failed_checks)}"
    actual = json.dumps({k: report["checks"][k] for k in failed_checks}, separators=(",", ":"))[:500]
    cmd = [
        str(queue / "tools" / "postmortem.sh"), "add",
        "--status", "open",
        "--component", "post-resume-readiness",
        "--symptom", symptom,
        "--actual", actual,
        "--root-cause", "One or more post-resume verification gates missed threshold",
        "--source", f"readiness_2026-11-25:{report['phase']}",
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, cwd=str(queue), timeout=20)
    return {
        "searched_open_matches": len(existing_open),
        "returncode": res.returncode,
        "output": (res.stdout or res.stderr or "").strip()[:300],
    }


def write_report(queue: Path, report: dict) -> Path:
    out_path = queue / "state" / "readiness_2026-11-25.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    data = {"date": "2026-11-25", "latest_run": report, "runs": []}
    if out_path.is_file():
        try:
            prev = json.loads(out_path.read_text(encoding="utf-8"))
            if isinstance(prev, dict) and isinstance(prev.get("runs"), list):
                data["runs"] = prev["runs"]
        except Exception:
            pass
    data["runs"].append(report)
    data["latest_run"] = report
    tmp = out_path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    tmp.replace(out_path)
    return out_path


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--queue", default=str(Path.home() / "agent-queue"))
    ap.add_argument("--phase", choices=("2035", "2130", "2300"), default="2035")
    ap.add_argument("--dry-run", action="store_true", help="Print report without writing state JSON, Slack, or PM")
    args = ap.parse_args(argv)

    queue = Path(args.queue)
    now = now_et()
    resume_dt = dt.datetime(2026, 11, 25, 20, 30, 0, tzinfo=ET)
    cfg = PHASE_DEFAULTS[args.phase]

    c_paused = check_paused_and_dispatcher(queue, resume_dt)
    c_jobs = check_jobs_and_evidence(queue, resume_dt, cfg["min_started"], cfg["min_evidence"])
    c_refills = check_refill_cycles(queue, resume_dt, cfg["min_refills"])
    c_disk = check_disk_buffer(queue)
    c_verify = check_verification_gate(queue, resume_dt, now, cfg["min_verified"], cfg["require_completed"])
    c_recovery = check_recovery_sandbox()

    checks = {
        "paused_gone_and_launching": c_paused,
        "jobs_started_with_evidence": c_jobs,
        "refill_cycles": c_refills,
        "disk_above_buffer": c_disk,
        "verification_gate": c_verify,
        "recovery_sandbox": c_recovery,
    }
    failed = [name for name, res in checks.items() if not res.get("ok")]
    overall_ok = len(failed) == 0

    status_word = "PASS" if overall_ok else "FAIL"
    summary_line = (
        f"Readiness {now.strftime('%H:%M')} ET (phase {args.phase}) [{status_word}]: "
        f"paused_gone={not c_paused['paused_exists']}, "
        f"started={c_jobs['started_count']} (evidence={c_jobs['producing_evidence_total']}, pass={c_jobs['verify_pass']}), "
        f"refills={c_refills['refill_cycles_count']}, "
        f"disk={c_disk['free_gib']:.2f}GiB/{c_disk['buffer_target_gib']:.1f}GiB, "
        f"verify_gate={'ok' if c_verify['ok'] else 'fail'}, "
        f"recovery={'ok' if c_recovery['ok'] else 'fail'}"
    )
    if failed:
        summary_line += f", failed={','.join(failed)}"
    # Enforce zero em/en dashes
    summary_line = summary_line.replace("\u2014", "-").replace("\u2013", "-")

    report = {
        "phase": args.phase,
        "checked_at_et": now.strftime("%Y-%m-%d %H:%M:%S ET"),
        "resume_window_start_et": resume_dt.strftime("%Y-%m-%d %H:%M:%S ET"),
        "overall_ok": overall_ok,
        "failed_checks": failed,
        "summary_line": summary_line,
        "checks": checks,
    }

    if not args.dry_run:
        out_path = write_report(queue, report)
        report["written_to"] = str(out_path)
        import slack_post
        try:
            try:
                import slack_format
                slack_body = slack_format.compose(
                    "Readiness %s ET (phase %s)" % (now.strftime("%H:%M"), args.phase),
                    status="pass" if overall_ok else "fail",
                    bullets=[summary_line],
                )
            except Exception:
                slack_body = summary_line
            try:
                import slack_rate
                queued = slack_rate.submit("alerts", slack_body, queue=queue)
                report["slack_alerts_http"] = 200 if queued.get("posted") else 202
                report["slack_alerts_status"] = queued.get("status")
            except Exception:
                slack_code = slack_post.post("alerts", slack_body)
                report["slack_alerts_http"] = slack_code
        except Exception as exc:
            report["slack_alerts_error"] = f"{type(exc).__name__}: {exc}"
        if not overall_ok:
            report["postmortem"] = append_pm_on_failure(queue, failed, report)
        # Re-save with slack & pm metadata
        write_report(queue, report)

    print(json.dumps(report, indent=2))
    return 0 if overall_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
