#!/usr/bin/env python3
"""Deterministic one-page Mini status brief for Grok monitor checks (zero AI spend)."""
from __future__ import annotations

import csv
import datetime as dt
import time
import os
import shutil
from collections import Counter
from pathlib import Path
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/Detroit")


def parse_timestamp(value: str) -> dt.datetime | None:
    """Read staged ET timestamps and ISO markers; unparseable values stay pending."""
    value = value.strip()
    if value.endswith((" EST", " EDT")):
        value = value[:-4]
    try:
        parsed = dt.datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed.replace(tzinfo=ET) if parsed.tzinfo is None else parsed


def tail_lines(path: Path, n: int, max_bytes: int = 2_000_000) -> list[str]:
    """Return the last n lines of path without reading a multi-megabyte log fully."""
    try:
        with path.open("rb") as fh:
            fh.seek(0, 2)
            size = fh.tell()
            fh.seek(max(0, size - max_bytes))
            data = fh.read().decode("utf-8", "replace")
        return data.splitlines()[-n:]
    except OSError:
        return []


def _count_pending_file(path: Path) -> tuple[int, int]:
    applied = pending = 0
    marker = parse_timestamp(firstline(path.parent / "APPLIED_AT"))
    with path.open(errors="replace", newline="") as fh:
        for row in csv.DictReader(fh, delimiter="\t"):
            timestamp = parse_timestamp(row.get("recorded_at_et") or "")
            if marker is not None and timestamp is not None and timestamp <= marker:
                applied += 1
            else:
                pending += 1
    return applied, pending



def _pending_update_paths(home: Path, kind: str, cache: dict) -> list[Path]:
    """Find pending-*-update.tsv files without globbing every leftover T-* dir.

    Stat known cache paths (cheap) and scandir only recently touched ticket
    dirs for new files. A cold start with an empty cache still scans home
    once, but that is a single scandir, not a Path.glob of 10k prefixes.
    """
    found: dict[str, Path] = {}
    for key in list(cache):
        path = Path(key)
        try:
            if path.is_file():
                found[str(path)] = path
        except OSError:
            continue
    cutoff = time.time() - 7 * 24 * 3600
    cold = not cache
    try:
        with os.scandir(home) as it:
            for entry in it:
                try:
                    if not entry.is_dir(follow_symlinks=False):
                        continue
                    if not entry.name.startswith("T-"):
                        continue
                    if not cold and entry.stat(follow_symlinks=False).st_mtime < cutoff:
                        continue
                    path = Path(entry.path) / f"pending-{kind}-update.tsv"
                    if path.is_file():
                        found[str(path)] = path
                except OSError:
                    continue
    except OSError:
        pass
    return list(found.values())


def staged_counts(home: Path, kind: str, cache_path: Path | None = None) -> tuple[int, int]:
    """Count applied vs pending board/jobs rows across ticket dirs.

    A naive glob-and-read of every T-*/pending-*-update.tsv took several
    minutes at ~90% CPU once ~8k leftover ticket copies accumulated
    (Nov 27 2026). Cache per-file counts keyed by mtime/size/APPLIED_AT
    so unchanged files are not re-parsed.
    """
    if cache_path is None and home == Path.home():
        cache_path = Path.home() / "agent-queue" / "state" / f"staged-counts-{kind}.json"
    cache: dict = {}
    if cache_path is not None:
        try:
            import json as _json
            cache = _json.loads(cache_path.read_text(encoding="utf-8"))
            if not isinstance(cache, dict):
                cache = {}
        except (OSError, ValueError):
            cache = {}
    applied = pending = 0
    seen: set[str] = set()
    for path in _pending_update_paths(home, kind, cache):
        try:
            st = path.stat()
            try:
                am = (path.parent / "APPLIED_AT").stat().st_mtime
            except OSError:
                am = None
            key = str(path)
            seen.add(key)
            prev = cache.get(key) if isinstance(cache.get(key), dict) else None
            if (
                prev
                and prev.get("mtime") == st.st_mtime
                and prev.get("size") == st.st_size
                and prev.get("am") == am
            ):
                applied += int(prev.get("applied") or 0)
                pending += int(prev.get("pending") or 0)
                continue
            a, pcount = _count_pending_file(path)
            cache[key] = {
                "mtime": st.st_mtime,
                "size": st.st_size,
                "am": am,
                "applied": a,
                "pending": pcount,
            }
            applied += a
            pending += pcount
        except OSError:
            continue
    if cache_path is not None:
        for stale in [k for k in cache if k not in seen]:
            cache.pop(stale, None)
        try:
            import json as _json
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = cache_path.with_suffix(cache_path.suffix + ".tmp")
            tmp.write_text(_json.dumps(cache) + "\n", encoding="utf-8")
            tmp.replace(cache_path)
        except OSError:
            pass
    return applied, pending

HOME = Path.home()
QUEUE = HOME / "agent-queue"
READY = QUEUE / "ready"
EVENTS = QUEUE / "events.log"
OUTCOMES = QUEUE / "dispatch" / "outcomes.tsv"  # Nov 20 2026: was QUEUE/outcomes.tsv, which never existed
SEND_QUEUE = QUEUE / "send-queue.tsv"


def pid_alive(pid_text: str) -> bool:
    try:
        pid = int(pid_text.strip())
        if pid <= 0:
            return False
        os.kill(pid, 0)
        return True
    except PermissionError:
        return True
    except (ValueError, OSError):
        return False


def firstline(path: Path) -> str:
    try:
        return path.read_text(errors="replace").splitlines()[0].strip()
    except (OSError, IndexError):
        return ""


def charter_metrics(day: str | None = None) -> list[str]:
    """Four charter lines for the 8:30 PM report (Rodney charter, Nov 20 2026 1:09 PM ET).

    Real data only. Mini sources: dispatch/attempts.tsv, needs-rodney.tsv, PAUSE_WINDOWS,
    screen.log, gmail-sent-index.tsv. Facts the Mini cannot read (Stripe revenue, Gmail
    application receipts, recruiter/investor replies, cards and corrections in chat) come
    from dispatch/econ-today.tsv (key<TAB>value, written by the Chief of Staff from Stripe,
    Gmail and the chat log). A missing value prints "n/a", never an estimate.
    """
    day = day or dt.datetime.now(ET).strftime("%Y-%m-%d")
    econ = {}
    try:
        for line in (QUEUE / "dispatch" / "econ-today.tsv").read_text(errors="replace").splitlines():
            parts = line.split("\t")
            if len(parts) >= 3 and parts[0] == day:
                econ[parts[1].strip()] = parts[2].strip()
    except OSError:
        pass
    g = lambda key: econ.get(key, "n/a")
    # Economic progress
    interviews = 0
    try:
        for line in (QUEUE / "PAUSE_WINDOWS").read_text(errors="replace").splitlines():
            low = line.lower()
            if line[:10] >= day and any(w in low for w in ("interview", "intro", "screen", "call")):
                interviews += 1
    except OSError:
        pass
    econ_line = (f"Economic progress: interviews/intros on calendar from today={interviews} | "
                 f"recruiter replies={g('recruiter_replies')} investor replies={g('investor_replies')} | "
                 f"revenue today=${g('revenue_usd')} (Stripe) | applications receipted={g('apps_receipted')} (Gmail)")
    # Reliability and cost from attempts.tsv
    rows = []
    try:
        with (QUEUE / "dispatch" / "attempts.tsv").open(newline="") as fh:
            rows = [r for r in csv.DictReader(fh, delimiter="\t") if (r.get("started") or "")[:10] == day]
    except OSError:
        pass
    verified = {r["task_id"] for r in rows if r.get("stage") == "VERIFIED"}
    vfail = [r for r in rows if r.get("stage") == "VERIFY_FAILED"]
    runfail = sum(1 for r in rows if r.get("stage") == "RUN_FAILED")
    blocked = sum(1 for r in rows if r.get("stage") == "BLOCKED")
    causes = Counter()
    for r in vfail:
        c = (r.get("cause") or "unknown").lower()
        if "fix.tsv" in c or "pr.tsv" in c:
            c = "cloud output contract (fix.tsv vs pr.tsv)"
        elif "empty diff" in c:
            c = "cloud empty diff"
        elif "open pr" in c or "merged" in c:
            c = "verify accepted only OPEN PR"
        causes[c[:50]] += 1
    rate = f"{100 * len(verified) / len(rows):.0f}%" if rows else "n/a"
    per = f"{len(rows) / len(verified):.2f}" if verified else "n/a"
    top = ", ".join(f"{k} {v}" for k, v in causes.most_common(3)) or "none"
    rel_line = (f"Reliability: verified tasks={len(verified)} of {len(rows)} attempts ({rate}) | all attempts (incl. blocked and failed) per verified task={per} | "
                f"verify-failed={len(vfail)} ({top}) | run-failed={runfail} blocked={blocked}")
    lane_secs, lane_n = Counter(), Counter()
    for r in rows:
        lane = r.get("lane") or "?"
        lane_n[lane] += 1
        try:
            a = dt.datetime.fromisoformat(r["started"])
            b = dt.datetime.fromisoformat(r["finished"])
            lane_secs[lane] += max(0.0, (b - a).total_seconds())
        except (KeyError, ValueError, TypeError):
            pass
    try:
        gem = sum(1 for ln in (QUEUE / "screen.log").read_text(errors="replace").splitlines()
                  if "gemini" in ln.lower() and " start " in ln
                  and dt.datetime.now(ET).strftime("%a %b %d").replace(" 0", "  ") in ln.replace(" 0", "  "))
    except OSError:
        gem = 0
    local_h = (lane_secs["headless"] + lane_secs["screen"]) / 3600
    mix = " ".join(f"{k}={v}" for k, v in sorted(lane_n.items()))
    cost_line = (f"Operating cost: Mini job-hours={local_h:.1f} cloud job-hours={lane_secs['cloud'] / 3600:.1f} "
                 f"cloud runs={lane_n['cloud']} | paid spend today=${g('spend_usd')} | lane mix: {mix} gemini={gem}")
    # Independence
    created = resolved_agent = still_open = 0
    try:
        with (QUEUE / "needs-rodney.tsv").open(newline="") as fh:
            for r in csv.reader(fh, delimiter="\t"):
                if len(r) < 6 or r[0] == "asked_at_et":
                    continue
                st = r[5].strip()
                if r[0][:10] == day:
                    created += 1
                if st.startswith("resolved") and day in st[:20]:
                    resolved_agent += 1
                if st in ("", "open", "pending"):
                    still_open += 1
    except OSError:
        pass
    ind_line = (f"Independence: needs-rodney rows created today={created}, resolved by agents today={resolved_agent}, "
                f"open now={still_open} | cards Rodney acted on={g('cards')} | corrections he gave={g('corrections')}")
    return [econ_line, rel_line, cost_line, ind_line]


def learning_questions(q: Path = QUEUE, now: dt.datetime | None = None) -> list[str]:
    """Rodney directive Nov 24 2026, section 9: eight questions answered only from records (lessons, alerts, yields,
    demand log, counterparty flags, safe_change log, auto-answers). 'none observed' when there is no evidence."""
    import json as _json
    import sys as _sys
    _sys.path.insert(0, str(Path(__file__).resolve().parent))
    now = now or dt.datetime.now(ET)
    naive = now.replace(tzinfo=None)
    since = naive - dt.timedelta(hours=24)
    out = ["=== LEARNING (last 24h, evidence only) ==="]
    try:
        import docs_index
        rows = docs_index.write_learning(q, naive)
    except Exception as exc:  # noqa: BLE001
        rows = []
        out.append("lessons unavailable (" + type(exc).__name__ + ")")
    def recent(r):
        return r.get("date") and r["date"] >= since.strftime("%Y-%m-%d %H:%M")
    new = [r for r in rows if recent(r)]
    applied = [r for r in new if r["change_files"] or r["tests"] or r["rule"]]
    changes = []
    for line in docs_index.rd(q / "known-good" / "CHANGES.tsv").splitlines() if rows else []:
        p = line.split("\t")
        if len(p) >= 6 and p[1] in ("apply", "check") and p[5].startswith("pass") and p[0][:16] >= since.strftime("%Y-%m-%d %H:%M"):
            changes.append(p[2])
    out.append("1. Learned: " + ("; ".join(f"{r['id']} {r['title'][:70]} [{r['status']}]" for r in new[:5]) or "none observed")
               + (f" (+{len(new) - 5} more)" if len(new) > 5 else ""))
    out.append("2. Changed operation: " + (f"{len(applied)} new lessons tied to code/test/rule; {len(changes)} gated code changes passed: "
               + ", ".join(sorted(set(changes))[:8]) if (applied or changes) else "none observed"))
    fixed = [r for r in rows if r["status"] == "proven" and "stopped" in r["why"]]
    rep = [r for r in rows if "REPEAT" in r["flags"]]
    out.append("3. Recurring mistake corrected: " + ("; ".join(f"{r['alert']} ({r['why']}, {r['id']})" for r in fixed[:4]) or "none observed")
               + (" | still recurring: " + ", ".join(sorted({r['alert'] for r in rep})) if rep else ""))
    try:
        import discovery_strategies as ds
        yr = ds.yield_report(q, now.timestamp())
        ds.write_yield_flags(q, yr)
        y1 = ds.yield_report(q, now.timestamp(), days=1.0)
        up = [d for d in y1["discovery"] if d["staged"] and d["runs"] >= 6]
        out.append("4. Strategy improved: " + ("; ".join(f"{d['source']} {d['staged']} staged from {d['runs']} runs (24h)" for d in up[:4])
                   or "none observed") + " | outreach 24h: " + ("; ".join(f"{t['template']} {t['reply_rate']}" for t in y1["outreach"]) or "no sends"))
    except Exception as exc:  # noqa: BLE001
        yr = {"flags": []}
        out.append("4. Strategy improved: unavailable (" + type(exc).__name__ + ")")
    demand = []
    try:
        for line in (q / "demand" / "actions.jsonl").read_text(errors="replace").splitlines():
            try:
                d = _json.loads(line)
            except ValueError:
                continue
            if (d.get("ts_et") or "")[:16] >= since.strftime("%Y-%m-%d %H:%M"):
                demand.append(d)
    except OSError:
        pass
    opp = [d for d in demand if d.get("status") in ("drafted", "needs-rodney", "approved", "sent")]
    out.append("5. New economic opportunities: " + (f"{len(opp)} demand actions logged: " + "; ".join(
        f"{d.get('target','?')[:30]} ({d.get('status')})" for d in opp[:5]) if opp else "none observed"))
    out.append("6. Returns declining: " + ("; ".join(f"{f['kind']} {f['source']} {f['state']} ({f['evidence']}) -> {f['rotate_to']}"
               for f in yr["flags"][:4]) or "none observed"))
    cps = []
    try:
        for line in (q / "state" / "counterparty-flags.jsonl").read_text(errors="replace").splitlines():
            try:
                c = _json.loads(line)
            except ValueError:
                continue
            if c.get("ts", 0) >= now.timestamp() - 86400:
                cps.append(c)
    except OSError:
        pass
    out.append("7. Adversarial or unfavorable terms: " + ("; ".join(
        f"{c['where']} {'HOLD' if c.get('hold') else 'note'} {','.join(sorted(c.get('flags', {})))}" for c in cps[:5]) or "none observed"))
    auto = 0
    try:
        for line in (q / "dispatch" / "agent-auto-answer.tsv").read_text(errors="replace").splitlines()[1:]:
            c = line.split("\t")
            if len(c) >= 5 and c[2].startswith("answer") and c[4][:16] >= since.strftime("%Y-%m-%d %H:%M"):
                auto += 1
    except OSError:
        pass
    proven_new = [r for r in rows if r["status"] == "proven" and recent(r)]
    out.append("8. Decided without Rodney: " + (f"{auto} agent questions auto-answered from standing rules"
               + (f"; newly proven rules: {', '.join(r['id'] for r in proven_new[:5])}" if proven_new else "") if (auto or proven_new) else "none observed"))
    return out


def held_work_line() -> str:
    """t1444u (Nov 26 2026): unresolved unnecessary holds (target falling), median hold age, verified economic
    outcomes. Written each cycle by tools/hold_resolver.py track(); printed in the monitor brief, the 8:30 PM
    report (--charter) and the 5:00 AM brief (--morning)."""
    try:
        import hold_resolver
        return hold_resolver.metric_line(QUEUE)
    except Exception as exc:  # noqa: BLE001
        return "Held work: metric unavailable (" + type(exc).__name__ + ")"


def main() -> None:
    now = dt.datetime.now().astimezone()
    free_gib = shutil.disk_usage(HOME).free / (1024 ** 3)
    total_gib = shutil.disk_usage(HOME).total / (1024 ** 3)
    cap_state = {}
    cap_file = QUEUE / "dispatch" / "capacity.state"
    if cap_file.is_file():
        for line in cap_file.read_text(errors="replace").splitlines():
            if "=" in line:
                k, v = line.split("=", 1)
                cap_state[k.strip()] = v.strip()

    live_headless = [p.stem for p in sorted((QUEUE / "headless").glob("*.pid")) if pid_alive(firstline(p))]
    live_cloud = [p.stem for p in sorted((QUEUE / "cloud").glob("*.pid")) if pid_alive(firstline(p))]

    screen_lock = firstline(QUEUE / "screen.lock" / "task") or "FREE"
    tickets = len(list((QUEUE / "tickets").glob("*"))) if (QUEUE / "tickets").is_dir() else 0

    ready_now, ready_sched, ready_screen = [], [], []
    now_str = now.strftime("%Y-%m-%d %H:%M")
    if READY.is_dir():
        for d in sorted(READY.iterdir()):
            if not d.is_dir() or (d / "RESULT.md").is_file():
                continue
            lane = firstline(d / "LANE").lower() or "headless"
            if lane in ("screen", "browser-parallel"):
                ready_screen.append(d.name)
                continue
            nb = firstline(d / "NOT_BEFORE")
            if nb and nb > now_str:
                ready_sched.append((nb, d.name, lane))
            else:
                ready_now.append((d.name, lane))

    # Prominent first line when the 10 GiB floor is breached (Nov 20 10:50 AM ET).
    threshold = 10.0
    try:
        import disk_guard
        threshold = disk_guard.MIN_FREE_GIB
    except Exception:
        pass
    if free_gib < threshold or (QUEUE / "DISK_LOW").exists():
        print(f"DISK LOW: {free_gib:.1f} GiB free, new launches paused")
    print(f"=== MINI BRIEF @ {now.strftime('%Y-%m-%d %H:%M %Z')} ===")
    # Nov 20 2026 3:45 PM ET: alerts must reach Rodney and the Chief of Staff, never only a log.
    try:   # a CODEX-DOWN alert without a live quota hold is stale (Nov 23: it claimed exhaustion until Nov 28 after the reset)
        import sys as _sys
        _sys.path.insert(0, str(Path(__file__).resolve().parent))
        import codex_quota as _cq
        _cq.reconcile_alert(QUEUE)
    except Exception:  # noqa: BLE001
        pass
    for _flag in sorted(QUEUE.glob("ALERT-*.flag")):
        try:
            print("!!! ALERT " + _flag.stem.replace("ALERT-", "") + " (text Rodney, then fix): " + _flag.read_text().strip().split("\t")[-1][:400])
        except OSError:
            pass
    print(f"Disk: {free_gib:.1f} GiB free / {total_gib:.1f} GiB | Cap: headless={cap_state.get('HEADLESS_CAP','?')}({cap_state.get('HEADLESS_STATE','?')}) cloud={cap_state.get('CLOUD_CAP','?')} bp={cap_state.get('BP_EFFECTIVE_CAP','?')}")
    print(f"Live: headless={len(live_headless)} cloud={len(live_cloud)} | Screen: {os.path.basename(screen_lock)} (tickets={tickets})")
    _launchable = "?"
    try:  # 1123-2100: eligible_now ignored the Codex budget gate (147 shown vs guard eligible=5)
        import capacity_guardian as _cg
        _launchable = len(_cg._eligible_ready(QUEUE, lanes={"headless", "cloud", "gemini"}))
    except Exception:  # noqa: BLE001
        pass
    _claude_ok = "?"
    try:  # PM-075: while Codex is held, the Claude window is the runnable supply; show it so 'launchable 0' is not misread
        import claude_window_supervisor as _cws
        _claude_ok = sum(1 for _p in (QUEUE / "ready").iterdir() if _cws.eligible(_p))
    except Exception:  # noqa: BLE001
        pass
    _held = ""
    try:
        if _cq.launch_allowance(QUEUE)[0] == 0:
            _held = " codex_held=yes (headless/cloud launch 0 until quota resets)"
    except Exception:  # noqa: BLE001
        pass
    print(f"Ready: dirs_not_scheduled={len(ready_now)} launchable_now={_launchable} claude_window_eligible={_claude_ok} scheduled={len(ready_sched)} screen_dirs={len(ready_screen)}{_held}")
    try:  # t1909u: the same agent-hour snapshot and definition the operating loop status uses
        import json as _json
        _cv = _json.loads((QUEUE / "state" / "capacity-view.json").read_text(encoding="utf-8"))
        print(f"Agent-h (capacity_view {_cv.get('when')}): eligible {_cv.get('eligible_h_total')} / target "
              f"{_cv.get('target_h_total')} h; blocked {_cv.get('blocked_h_total')} h; held tickets "
              f"{sum((_cv.get('held_n') or {}).values())}; launchable {_cv.get('executable_now_total')}")
    except Exception:  # noqa: BLE001
        pass
    if ready_sched:
        next_up = ", ".join(f"{name}@{nb[11:]}" for nb, name, _ in sorted(ready_sched)[:8])
        print(f"Next scheduled: {next_up}")

    if OUTCOMES.is_file():
        counts = Counter()
        recent_bad = []
        cutoff = (now - dt.timedelta(hours=12)).strftime("%Y-%m-%d %H:%M")
        # Positional rows: key, launched, finished, RESULT status, method, seconds, verdict.
        # Lifecycle view (Nov 20 2026): RUN_OK + PASS = VERIFIED; RUN_OK + FAIL = VERIFY_FAILED.
        with OUTCOMES.open(errors="replace") as fh:
            for row in csv.reader(fh, delimiter="\t"):
                if len(row) < 4:
                    continue
                ts = row[2].replace("T", " ")[:16]
                status = row[3].strip().upper()
                verdict = (row[6] if len(row) > 6 else "").strip().upper()
                if status == "SUCCESS":
                    # R6 (Nov 23 2026): DEFERRED and BLOCKED verdicts were printed as VERIFY_FAILED.
                    status = {"PASS": "VERIFIED", "EMPTY": "EMPTY", "DEFERRED": "DEFERRED",
                              "BLOCKED": "BLOCKED"}.get(verdict, "VERIFY_FAILED")
                elif status == "BLOCKED" and verdict == "PASS":
                    verdict = "BLOCKED"  # legacy rows: a blocked result never passed verification
                if ts >= cutoff:
                    counts[status] += 1
                    if status in ("FAILED", "MISSING", "TIMEOUT", "VERIFY_FAILED"):
                        recent_bad.append(f"{row[0]}:{status}")
        print(f"Outcomes (12h, only VERIFIED is done): {dict(counts)}")
        if recent_bad:
            print(f"Recent failures/missing (12h): {', '.join(recent_bad[-10:])}")
        # Nov 22 2026 (t1140u): seven verification states and the no-Grok recount from the task_states ledger.
        try:
            import verify_gate
            for line in verify_gate.format_window_report(verify_gate.window_report(QUEUE, now - dt.timedelta(hours=12), now)):
                if line.strip():
                    print(line)
        except Exception:
            pass
        # Nov 21 2026 (t1101u): five delivery states, same module as the morning proof.
        try:
            import delivery_outcomes
            dw = delivery_outcomes.delivery_for_window(QUEUE, (now - dt.timedelta(hours=12)).timestamp(), now.timestamp())
            if dw.get("unevidenced"):
                print(f"Delivery: {dw['unevidenced']} PR tasks (12h) have no verifier evidence yet; their states are unknown, not verified")
            if dw["reported"]:
                st = dw["five"]["states"]
                print("Delivery (12h, " + str(dw["reported"]) + " PR/deploy tasks; verified/unverified): "
                      + ", ".join(f"{k}={st[k]['verified']}/{st[k]['unverified']}" for k in delivery_outcomes.STATE_KEYS)
                      + f"; reachable HTTP only={dw['five']['reachable_http_only']} (not proof)")
                if dw["overstated"]:
                    print("OVERSTATED delivery claims: " + ", ".join(o["key"] for o in dw["overstated"][:8]))
        except Exception:
            pass

    if EVENTS.is_file():
        lines = tail_lines(EVENTS, 120)
        anomalies = [l for l in lines if any(tag in l for tag in ("dispatch-low-disk", "dispatch-lint-failed", "verdict=FAIL", "cloud-failed", "cloud-apply-failed"))]
        if anomalies:
            print("Recent anomalies:")
            for a in anomalies[-8:]:
                print("  " + a)

    # Rodney t813u/t815u: flag SUCCESS claims with no external evidence and
    # leftover task windows. Model-free: reads events.log and the window ledger.
    if EVENTS.is_file():
        tail = tail_lines(EVENTS, 3000)
        swe = [l for l in tail if "success-without-evidence" in l]
        if swe:
            print(f"SUCCESS WITHOUT EVIDENCE ({len(swe)} recent): requeue or fix each")
            for l in swe[-8:]:
                print("  " + l[:300])
    ledger = QUEUE / "windows" / "ledger.tsv"
    if ledger.is_file():
        with ledger.open(errors="replace") as fh:
            still_open = [r for r in csv.DictReader(fh, delimiter="\t") if (r.get("state") or "") == "open"]
        if still_open:
            print(f"Task windows still open: {len(still_open)} ({', '.join(sorted({r.get('task','?') for r in still_open}))[:200]})")

    applied_board, pending_board = staged_counts(HOME, "board")
    applied_jobs, pending_jobs = staged_counts(HOME, "jobs")
    sq_counts = Counter()
    if SEND_QUEUE.is_file():
        with SEND_QUEUE.open(errors="replace") as fh:
            for row in csv.DictReader(fh, delimiter="\t"):
                sq_counts[(row.get("status") or "unknown").lower()] += 1
    print(f"TSV rows: applied board={applied_board} jobs={applied_jobs} | pending board={pending_board} jobs={pending_jobs} | send-queue: {dict(sq_counts)}")

    # Headless capacity guard status for every monitor/reply-watch/midday check.
    try:
        import headless_guard
        print("Headless guard: " + headless_guard.status_line(QUEUE))
        try:
            import attempts  # Nov 20 2026 attempt lifecycle
            print("Attempts: " + attempts.status_line(QUEUE))
        except Exception as exc:
            print("Attempts: status unavailable (" + type(exc).__name__ + ")")
    except Exception as exc:
        last = ""
        log_path = QUEUE / "headless-guard.log"
        try:
            lines = [ln.strip() for ln in log_path.read_text(errors="replace").splitlines() if ln.strip()]
            last = lines[-1] if lines else ""
        except OSError:
            last = ""
        if last:
            print("Headless guard: status unavailable (" + type(exc).__name__ + ") | last: " + last)
        else:
            print("Headless guard: status unavailable (" + type(exc).__name__ + ")")

    # t1167u: every monitor check (incl. 1 AM and 5 AM) compares verified economic progress with plan.
    try:
        import econ_supply
        print(econ_supply.status_line(QUEUE))
        live = econ_supply.executable_econ(QUEUE)
        lanes = ", ".join(f"{k} {v['n']} ({v['min']} min)" for k, v in sorted(live["lanes"].items()))
        print(f"Econ supply now: {live['total']} executable economic tickets on Mini runners, {live['total_min']} min "
              f"(floor {econ_supply.load_plan(QUEUE)['floor_exec_min']} min); held by Codex pace: {live['gated']}; "
              f"by lane: {lanes or 'none'}")
    except Exception as exc:
        print("Econ supply: status unavailable (" + type(exc).__name__ + ": " + str(exc)[:160] + ")")

    # t1169u: real-quota Codex allocation and the classified idle cause (not just "IDLE") on every check.
    try:
        import codex_quota as _cqa
        print(_cqa.allocation_status(QUEUE))
    except Exception as exc:
        print("Codex allocation: status unavailable (" + type(exc).__name__ + ")")
    try:
        import idle_cause
        print(idle_cause.status_line(QUEUE))
    except Exception as exc:
        print("Idle cause: status unavailable (" + type(exc).__name__ + ")")
    try:  # t1460u: the autonomous operating loop (observe, score, allocate, verify, adapt, learn)
        import operating_loop
        print(operating_loop.status_line(QUEUE))
    except Exception as exc:
        print("Operating loop: status unavailable (" + type(exc).__name__ + ")")

    try:  # derived docs: AGENTS.md pointers and the search indexes follow the authoritative records
        # Nov 27 2026: docs_index + board_backfill_extract previously globbed every
        # leftover T-* under HOME on every brief, so the refresh ran 15-20+ minutes.
        # Rebuild at most every 30 minutes; the index itself is now incremental.
        import gen_agents_md, docs_index
        import contextlib, io
        stamp = QUEUE / "state" / "derived-docs.stamp"
        due = True
        try:
            due = (not stamp.is_file()) or (time.time() - stamp.stat().st_mtime > 30 * 60)
        except OSError:
            due = True
        if due:
            with contextlib.redirect_stdout(io.StringIO()):
                gen_agents_md.main(["--rules", str(QUEUE / "TASK_RULES.md")])
                docs_index.main(["--queue", str(QUEUE)])
                import sync_application_answers
                sync_application_answers.main(["--queue", str(QUEUE)])
            try:
                stamp.parent.mkdir(parents=True, exist_ok=True)
                stamp.write_text(dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S ET") + "\n")
            except OSError:
                pass
        else:
            print("Derived docs: skipped (rebuilt within 30 min)")
    except BaseException as exc:  # never block the brief; SystemExit from a stale pointer is reported
        print("Derived docs: regeneration failed (" + type(exc).__name__ + ": " + str(exc)[:160] + ")")

    try:
        import docs_freshness
        print(docs_freshness.format_report(docs_freshness.check_all(QUEUE)).rstrip())
    except Exception as exc:
        print("Docs freshness: status unavailable (" + type(exc).__name__ + ": " + str(exc)[:200] + ")")



    # t1237u: 6 AM / morning brief compares actual results with tonight's forecast.
    try:
        import overnight_forecast as _of
        print(_of.format_comparison(QUEUE))
    except Exception as exc:
        print("Overnight forecast: status unavailable (" + type(exc).__name__ + ": " + str(exc)[:160] + ")")

    try:
        import odds_morning
        print(odds_morning.format_brief(QUEUE))
    except Exception as exc:
        print("Odds brief unavailable (" + type(exc).__name__ + ": " + str(exc)[:200] + ")")

    print(held_work_line())



if __name__ == "__main__":
    import sys
    try:
        os.nice(15)
    except OSError:
        pass
    if "--charter" in sys.argv:  # 8:30 PM report: the four charter lines, then the held-work metric (t1444u)
        print("\n".join(charter_metrics()))
        print(held_work_line())
    elif "--learning" in sys.argv:  # just the eight learning questions
        print("\n".join(learning_questions()))
    else:
        main()
        try:
            print("Charter: " + " || ".join(charter_metrics()))
        except Exception as exc:
            print("Charter metrics unavailable (" + type(exc).__name__ + ")")
        if "--morning" in sys.argv:  # 5:00 AM brief: prove the organization is getting smarter (Nov 24 2026)
            try:
                print("\n".join(learning_questions()))
            except Exception as exc:  # noqa: BLE001
                print("Learning questions unavailable (" + type(exc).__name__ + ": " + str(exc)[:160] + ")")
