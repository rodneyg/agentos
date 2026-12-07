"""One opt-in headless dispatch pass. Called under the watchdog lock."""
import sys
from pathlib import Path
import csv
import ctypes
import datetime as dt
import fcntl
import os
import re
import shutil
import signal
import subprocess
import time
sys.path.insert(0, str(Path(__file__).resolve().parent / 'tools'))
import stage_lint
try:
    import attempts as task_attempts  # Rodney Nov 20 10:52 AM ET: attempt lifecycle
except Exception:  # never let a broken helper stop dispatch
    task_attempts = None
try:
    import value_tier  # Rodney charter Nov 20 1:09 PM ET: value-weighted sort key only
except Exception:
    value_tier = None
try:
    import gemini_quota  # Nov 20 4:46 PM ET: skip gemini launches while individual quota is exhausted
except Exception:
    gemini_quota = None
try:
    import codex_quota  # COS audit Nov 20 2026: Codex usage-limit circuit breaker
except Exception:
    codex_quota = None
try:
    import lane_breaker  # Fault tests Nov 20 2026: 5xx/network outage breaker (quota stays in codex_quota)
except Exception:
    lane_breaker = None

_BREAKER_LOGGED = set()


def breaker_ok(provider, key):
    """Launch gate per provider. Never raises; a broken breaker never blocks dispatch."""
    if lane_breaker is None or not provider:
        return True
    try:
        ok, why = lane_breaker.allow(QUEUE, provider, task=key)
    except Exception as error:
        log(key, "breaker-error", f"{type(error).__name__}: {error}")
        return True
    if not ok:
        if provider not in _BREAKER_LOGGED:
            _BREAKER_LOGGED.add(provider)
            log(key, "dispatch-breaker-hold", why)
    elif why:
        log(key, "breaker-probe", why)
    return ok


def breaker_release(provider, key):
    if lane_breaker is not None and provider:
        try:
            lane_breaker.release_probe(QUEUE, provider, task=key)
        except Exception:
            pass


def codex_quota_blocked():
    """(blocked, reason). While CODEX_QUOTA.txt is in the future, do not start Codex runners:
    every run exits in seconds and burns an approved task and an attempt."""
    if codex_quota is None:
        return False, ""
    try:
        blocked_now, _reset, why = codex_quota.is_blocked(QUEUE)
        return bool(blocked_now), why
    except Exception as error:
        log("watchdog", "dispatch-codex-quota-error", f"{type(error).__name__}: {error}")
        return False, ""


def _value_rank(entry):
    try:
        return value_tier.rank(entry) if value_tier is not None else 2
    except Exception:
        return 2

QUEUE = Path(sys.argv[1]).resolve()
HOME = Path.home()
STATE = QUEUE / "dispatch"
CLAIMED = STATE / "claimed"
READY = QUEUE / "ready"
LEDGER = STATE / "launched.tsv"
OUTCOMES = STATE / "outcomes.tsv"
TASK_NAME = re.compile(r"(T-[0-9]{3,})-[a-z0-9]+(?:-[a-z0-9]+)*")
CAP = 16
CAP_MAX = 20
CAP_STRAINED = 8
# Rodney Nov 19 5:24 PM: tasks with a SMALL marker file (quick sends/texts) may run over the cap.
# Rodney Nov 19 5:39 PM t768u: load-aware cap between CAP_STRAINED and CAP_MAX.
# Rodney Nov 19 6:26 PM t778u: raise headless cap; strain uses free-memory % and load,
# not swap growth. Swap/browser memory only throttles the browser-parallel lane.
# Rodney Nov 19 6:48 PM t782u: tried base 20, healthy 30, ceiling min(30, 2.5x cores).
# Stepped back 6:57 PM ET: launching to 30 pushed 1-min load above 100 and swap to ~10 GB.
SMALL_EXTRA = 4
LOAD_CSV = QUEUE / "load.csv"
SWAP_FAST_MB = 128.0
SWAP_STABLE_MB = 16.0
MEM_STRAIN_PCT = 15.0
MEM_HEALTHY_PCT = 25.0
LOAD_STRAIN_RATIO = 1.5
LOAD_HEALTHY_RATIO = 0.8
BP_CAP_DEFAULT = 4
BP_CAP_STRAINED = 1
CLOUD_CAP_DEFAULT = 6
CAPACITY_STATE = STATE / "capacity.state"
HEADLESS_LANES = {b"headless", b"headless\n", b"gemini", b"gemini\n"}  # gemini: opt-in LANE=gemini, runs gemini.sh
CLOUD_LANES = {b"cloud", b"cloud\n"}
SCREEN_LANES = {b"screen", b"screen\n"}
BP_LANES = {b"browser-parallel", b"browser-parallel\n"}
SCREEN_CAP_DEFAULT = 1  # screen.sh is a single-display FIFO lock
ENV = dict(os.environ, HOME=str(HOME), AGENT_QUEUE=str(QUEUE),
           PATH="/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin")


def log(task, event, detail):
    fields = [str(field).replace("\t", " ").replace("\n", " ") for field in (task, event, detail)]
    print("\t".join(fields), flush=True)


def stamp(epoch=None):
    return dt.datetime.fromtimestamp(time.time() if epoch is None else epoch).astimezone().isoformat(timespec="seconds")


def rows(path):
    if not path.exists():
        return []
    with path.open(newline="") as source:
        return list(csv.reader(source, delimiter="\t"))


def append(path, fields):
    with path.open("a", newline="") as target:
        csv.writer(target, delimiter="\t", lineterminator="\n").writerow(fields)
        target.flush()
        os.fsync(target.fileno())


def blocked():
    if not (QUEUE / "DISPATCH_ON").exists():
        return "DISPATCH_ON absent"
    if (QUEUE / "PAUSED").exists():
        return "PAUSED"
    # Fault test Nov 20 2026 (holds): MEETING_PAUSE alone (PAUSED removed mid-meeting)
    # still launched headless work because blocked() did not know about the flag.
    if (QUEUE / "MEETING_PAUSE").exists():
        return "MEETING_PAUSE"
    config = QUEUE / "CUTOFF"
    if not config.exists():
        return None
    try:
        settings = dict(line.split("=", 1) for line in config.read_text().splitlines()
                        if "=" in line and not line.lstrip().startswith("#"))
        parse = lambda value: dt.datetime.strptime(value.strip(), "%Y-%m-%d %H:%M")
        now = parse(os.environ["CUTOFF_NOW"]) if os.environ.get("CUTOFF_NOW") else dt.datetime.now()
        start = min(parse(settings[key]) for key in ("no_start_after", "hard_end"))
        if start <= now < parse(settings["quiet_until"]):
            return "active CUTOFF window"
    except (KeyError, ValueError, OSError):
        return "invalid CUTOFF configuration"
    return None


def reddit_preflight(directory, task_id):
    """Return a block reason for Reddit posting tickets, or None."""
    try:
        import reddit_guard
    except Exception as error:
        log(task_id or "watchdog", "dispatch-reddit-guard-error", f"{type(error).__name__}: {error}")
        return None
    try:
        reason = reddit_guard.preflight_reason(directory, queue=QUEUE)
        if not reason:
            return None
        log(task_id, "dispatch-reddit-blocked", f"{Path(directory).name}: {reason}")
        try:
            reddit_guard.alert_once(QUEUE, task_id or Path(directory).name, reason, send_imsg=True)
        except Exception as error:
            log(task_id or "watchdog", "dispatch-reddit-alert-error", f"{type(error).__name__}: {error}")
        return "reddit_guard: " + reason
    except Exception as error:
        log(task_id or "watchdog", "dispatch-reddit-guard-error", f"{type(error).__name__}: {error}")
        try:
            text = reddit_guard.task_text(directory)
            if reddit_guard.is_reddit_posting_ticket(text):
                return f"reddit_guard error on a Reddit posting ticket: {type(error).__name__}: {error}"
        except Exception:
            pass
        return None


def allowed(task_id, directory):
    reason = blocked()
    if not reason:
        check = subprocess.run(["/usr/bin/python3", str(QUEUE / "cutoff_check.py"), str(directory)],
                               env=ENV, capture_output=True, text=True, timeout=15)
        if check.returncode:
            reason = "cutoff_check.py exit " + str(check.returncode)
    if not reason:
        reason = reddit_preflight(directory, task_id)
    if reason:
        log(task_id, "dispatch-deferred", reason)
    return not reason and not blocked()


def alive(value):
    if not value.isascii() or not value.isdecimal() or int(value) <= 1:
        return False
    try:
        os.kill(int(value), 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def job_lane(directory):
    try:
        return Path(directory).joinpath("LANE").read_text().strip().lower() or "headless"
    except OSError:
        return "headless"


def gemini_cap():
    try:
        digits = "".join(ch for ch in (QUEUE / "GEMINI_CAP").read_text().splitlines()[0] if ch.isdigit())
        return int(digits) if digits else 3
    except (OSError, IndexError, ValueError):
        return 3


def gemini_quota_blocked():
    """True when tools/gemini_quota.py says the individual agy quota is exhausted."""
    if gemini_quota is None:
        return False, ""
    try:
        blocked, _reset, reason = gemini_quota.is_blocked(QUEUE)
        return bool(blocked), reason or "gemini quota exhausted"
    except Exception as error:
        log("watchdog", "dispatch-gemini-quota-error", f"{type(error).__name__}: {error}")
        return False, ""


def gemini_live_count(ledger):
    pids = set()
    root = QUEUE / "gemini"
    if root.is_dir():
        for path in root.glob("*.pid"):
            try:
                pid = path.read_text().strip()
            except OSError:
                continue
            if alive(pid):
                pids.add(pid)
    for row in ledger:
        if len(row) >= 4 and alive(row[3]) and job_lane(row[1]) == "gemini":
            pids.add(row[3])
    return len(pids)


def live_count(ledger, report_stale=False, lane="headless"):
    pid_root = QUEUE / ("cloud" if lane == "cloud" else "headless")
    pids = set()
    if pid_root.is_dir():
        for path in pid_root.glob("*.pid"):
            try:
                pid = path.read_text().strip()
            except FileNotFoundError:
                continue
            if alive(pid):
                pids.add(pid)
            elif report_stale:
                log(path.stem, "dispatch-stale-pid", path.name)
                # Nov 19 2026 8 PM ET: quarantine (never delete) a dead pid file older than 10 minutes,
                # so a stale T-773-style file stops being logged every pass.
                try:
                    import time as _t
                    if _t.time() - path.stat().st_mtime > 600:
                        dest = QUEUE / "superseded" / (path.name + ".stale-" + _t.strftime("%H%M"))
                        dest.parent.mkdir(exist_ok=True)
                        path.rename(dest)
                        log(path.stem, "dispatch-stale-pid-quarantined", str(dest))
                except OSError:
                    pass
    # Also cover the interval between spawn and the runner registering its PID.
    ledger_pids = set()
    for row in ledger:
        if len(row) >= 4 and alive(row[3]) and job_lane(row[1]) == lane:
            ledger_pids.add(row[3])
    return len(pids | ledger_pids)


def regular(path):
    return path.is_file() and not path.is_symlink()


def scheduled_for(directory):
    nb_path = directory / "NOT_BEFORE"
    if not nb_path.exists():
        return None
    m = re.search(r"(\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2})", nb_path.read_text(errors="replace"))
    if not m:
        return "invalid"
    try:
        target = dt.datetime.fromisoformat(m[1])
    except ValueError:
        return "invalid"
    return m[1] if target > dt.datetime.now() else None


def approval_time(directory, task_id, lanes=HEADLESS_LANES):
    if directory.is_symlink() or not directory.is_dir():
        return None
    if (directory / "HOLD").exists():
        return None  # Nov 20 2026 3:45 PM ET: HOLD means not eligible, even if APPROVED is restored
    try:  # grok_budget (t1098u): during a controlled Grok OFFLINE test, Grok-staged folders wait
        import grok_budget as _gbp
        if _gbp.sim_blocks(directory, QUEUE if 'QUEUE' in globals() else None):
            return None
    except Exception:  # noqa: BLE001
        pass
    approval = directory / "APPROVED"
    lane = directory / "LANE"
    if not (all(regular(path) for path in (directory / "TASK.md", approval, lane))
            and lane.read_bytes() in lanes
            and (regular(directory / "VERIFY.sh") or regular(directory / "VERIFY_TASK.md"))):
        return None
    text = approval.read_text(errors="replace")
    match = re.search(r"(?mi)^Approved at:[ \t]*(\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}(?::\d{2})?)", text)
    if not (match and re.search(r"\b" + task_id + r"\b", text)
            and re.search(r"(?mi)^Approved by:[ \t]*\S", text)):
        return None
    # NOT_BEFORE (Nov 19 2026 8:30 PM ET): optional "YYYY-MM-DD HH:MM" local ET; the task stays in ready/
    # and is not eligible until then, so overnight batches are paced in waves instead of draining in an hour.
    not_before = directory / "NOT_BEFORE"
    if not_before.exists():
        nb = re.search(r"(\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2})", not_before.read_text(errors="replace"))
        try:
            if not nb or dt.datetime.fromisoformat(nb[1]) > dt.datetime.now():
                return None
        except ValueError:
            return None
    try:
        return dt.datetime.fromisoformat(match[1])
    except ValueError:
        return None


def rename_exclusive(source, dest):
    # macOS renamex_np(RENAME_EXCL) is a same-filesystem atomic move. It
    # also rejects an existing empty directory and never nests or copies.
    rename = ctypes.CDLL(None, use_errno=True).renamex_np
    if rename(os.fsencode(source), os.fsencode(dest), 4):
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code), str(dest))


def launch(key, source, dest, ledger, runner="headless.sh"):
    marker = CLAIMED / key
    if marker.exists() or any(row[0] == key for row in ledger if row):
        log(key, "duplicate-refused", source.name)
        return False
    if not allowed(key, source):
        return False
    try:
        marker.mkdir()
    except FileExistsError:
        log(key, "duplicate-refused", source.name)
        return False
    try:
        rename_exclusive(source, dest)
    except OSError as error:
        log(key, "dispatch-claim-failed", f"{source.name}, errno={error.errno}; marker retained")
        return False
    log(key, "dispatch-claimed", dest)
    try:  # control_guard (t1098u lesson): hash verifier-controlled files at claim time
        import control_guard as _cg
        _cg.record(marker, dest)
    except Exception:  # noqa: BLE001
        pass
    if not allowed(key, dest):
        log(key, "dispatch-claim-held", "cutoff or pause changed after claim; review manually")
        return False
    launched = stamp()
    # Detached session survives launchd's cleanup of the watchdog process group.
    child = subprocess.Popen(
        ["/bin/bash", "-c", 'read -r gate && [[ "$gate" == launch ]] && exec /usr/bin/nohup "$@" </dev/null',
         "dispatch", str(QUEUE / runner), str(dest)],
        env=ENV, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL, start_new_session=True
    )
    row = [key, str(dest), launched, str(child.pid)]
    # EOF makes the child exit if this pass dies before committing the ledger.
    with child.stdin as gate:
        append(LEDGER, row)
        ledger.append(row)
        gate.write(b"launch\n")
    log(key, "dispatch-launched", f"{dest.name} pid={child.pid} at={launched}")
    return True


def firstline(path):
    if not path.is_file():
        return ""
    with path.open(errors="replace") as source:
        return source.readline().strip()


def finish(key, directory, launched, result, method, seconds, verdict, output):
    marker = CLAIMED / key
    marker.mkdir(exist_ok=True)
    receipt = marker / "verified.md"
    if not receipt.exists():
        temporary = marker / ".verified.tmp"
        temporary.write_text(f"VERDICT: {verdict}\nMethod: {method}\nSeconds: {seconds}\n\n{output}\n")
        temporary.replace(receipt)
    else:
        # Reconcile a crash between writing proof and appending its outcome.
        lines = receipt.read_text().splitlines()
        verdict = lines[0].removeprefix("VERDICT: ")
        method = lines[1].removeprefix("Method: ")
        seconds = lines[2].removeprefix("Seconds: ")
    temporary = directory / ".dispatch-verified.tmp"
    # Exclusive creation avoids following any symlink left by a task.
    temporary.unlink(missing_ok=True)
    with temporary.open("x") as proof:
        proof.write(receipt.read_text())
    temporary.replace(directory / "VERIFIED.md")
    finished = stamp(result.stat().st_mtime) if result.is_file() else stamp()
    status = firstline(result).removeprefix("STATUS: ") or "MISSING"
    append(OUTCOMES, [key, launched, finished, status, method, seconds, verdict])
    log(key, "dispatch-verified", f"status={status} method={method} seconds={seconds} verdict={verdict}")
    # Distribution Log: update the TSV when a distribution ticket completes.
    dist_hook = QUEUE / "tools" / "distribution_log.py"
    if dist_hook.is_file():
        try:
            subprocess.run(
                ["/usr/bin/python3", str(dist_hook), "--queue", str(QUEUE),
                 "record", str(directory), "--event", "complete"],
                env=ENV, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, timeout=30, check=False,
            )
        except (OSError, subprocess.SubprocessError) as error:
            log(key, "distribution-log-error", f"{type(error).__name__}: {error}")
    if codex_quota is not None and verdict != "PASS":
        try:
            hit, reset_at = codex_quota.record_from_dir(QUEUE, directory)
            if hit:
                log(key, "codex-quota-detected", f"usage limit; Codex launches paused until {reset_at}")
                (directory / "INFRA_FAIL").write_text(f"codex quota {stamp()}\n")
        except Exception as error:
            log(key, "dispatch-codex-quota-error", f"{type(error).__name__}: {error}")
    # Provider outage breaker (fault tests Nov 20 2026): 5xx/network, not usage-limit (codex_quota).
    if lane_breaker is not None and not key.endswith("-verify"):
        try:
            lane = job_lane(directory)
            if lane == "gemini" and (directory / "REROUTED.md").exists():
                lane = "headless"
            try:
                run_s = ((result.stat().st_mtime if result.is_file() else time.time())
                         - dt.datetime.fromisoformat(launched).timestamp())
            except (OSError, ValueError, TypeError):
                run_s = None
            hit = lane_breaker.classify(directory, lane, status, run_s)
            deferred = directory / "DEFERRED.md"
            if (not hit and status.upper() == "MISSING" and deferred.is_file()
                    and deferred.stat().st_mtime >= dt.datetime.fromisoformat(launched).timestamp() - 1):
                (directory / "INFRA_FAIL").write_text(f"runner deferred {stamp()}\n")
                log(key, "dispatch-runner-deferred",
                    deferred.read_text(errors="replace").strip().splitlines()[-1][:200])
            elif hit and hit[1] != "quota":
                (directory / "INFRA_FAIL").write_text(f"{hit[0]} {hit[1]} {stamp()}\n")
                lane_breaker.record_failure(QUEUE, hit[0], hit[1], hit[2], task=key, log=log)
            elif status.upper() == "SUCCESS" and lane_breaker.provider_for_lane(lane):
                lane_breaker.record_success(QUEUE, lane_breaker.provider_for_lane(lane), task=key, log=log)
        except Exception as error:
            log(key, "breaker-error", f"{type(error).__name__}: {error}")
    # Attempt lifecycle (Rodney Nov 20 10:52 AM ET): RUN_OK is not done; only VERIFIED counts.
    # A VERIFY_FAILED attempt is archived to attempt-N/ and requeued as a fresh attempt N+1 (cap 3).
    if task_attempts is not None:
        try:
            stage = task_attempts.after_finish(QUEUE, key, directory, launched, finished, status, method,
                                               seconds, verdict, receipt.read_text(errors="replace"))
            log(key, "dispatch-attempt-stage", stage)
        except Exception as error:
            log(key, "attempts-error", f"{type(error).__name__}: {error}")


def run_script(directory):
    start = time.monotonic()
    with subprocess.Popen(["/bin/bash", "VERIFY.sh"], cwd=directory, env=ENV,
                          stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT, start_new_session=True) as process:
        try:
            output, _ = process.communicate(timeout=300)
            verdict = "PASS" if process.returncode == 0 else "FAIL"
        except subprocess.TimeoutExpired:
            os.killpg(process.pid, signal.SIGKILL)
            output, _ = process.communicate()
            output += b"\nTimed out after 300 seconds."
            verdict = "FAIL"
    text = output.decode(errors="replace")
    # Rodney t813u/t815u: a SUCCESS claim needs external evidence, not RESULT.md.
    checker = QUEUE / "tools" / "check_task_evidence.py"
    if verdict == "PASS" and checker.is_file():
        try:
            gate = subprocess.run(["/usr/bin/python3", str(checker), str(directory)], env=ENV,
                                  stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60)
            text += "\n" + gate.stdout + gate.stderr
            if gate.returncode != 0:
                verdict = "FAIL"
                log(directory.name.split("-")[0] + "-" + directory.name.split("-")[1],
                    "success-without-evidence", gate.stdout.strip().replace("\n", " | ")[:500])
        except (OSError, subprocess.SubprocessError) as error:
            text += f"\nEvidence checker error: {error}"
    return round(time.monotonic() - start, 3), verdict, text


def running(directory, pid):
    if alive(pid):
        return True
    for sub in ("headless", "cloud"):
        registered = QUEUE / sub / (directory.name + ".pid")
        try:
            if alive(registered.read_text().strip()):
                return True
        except FileNotFoundError:
            continue
    return False


def verify(ledger, budget, launch_only=False, cap=None):
    if cap is None:
        cap = CAP
    # A wrapper timeout line is an event, not a final result. The verifier still decides.
    completed = {row[0] for row in rows(OUTCOMES) if row and (len(row) < 4 or str(row[3]).strip().lower() != "timeout")}
    verifier_rows = {row[0]: row for row in ledger if len(row) == 4 and row[0].endswith("-verify")}
    for key, location, launched, pid in [row for row in ledger if len(row) == 4]:
        if blocked():
            break
        if key.endswith("-verify") or key in completed or running(Path(location), pid):
            continue
        directory = Path(location)
        if not directory.is_dir():
            # COS audit Nov 20 2026: a launched folder that was moved or removed was logged
            # every pass forever (T-9102 41 times in 3 hours). Close it once with an
            # outcomes row so verify stops revisiting it; the folder is never recreated.
            log(key, "dispatch-output-missing", directory)
            try:
                append(OUTCOMES, [key, launched, stamp(), "MISSING_FOLDER", "none", "0", "FAIL"])
                completed.add(key)
                log(key, "dispatch-output-missing-closed", directory)
            except OSError as error:
                log(key, "dispatch-error", f"outcomes: {error}")
            continue
        result = directory / "RESULT.md"
        has_receipt = (CLAIMED / key / "verified.md").exists()
        if launch_only and (not result.is_file() or has_receipt or regular(directory / "VERIFY.sh")
                            or not regular(directory / "VERIFY_TASK.md")
                            or key + "-verify" in verifier_rows or (CLAIMED / (key + "-verify")).exists()):
            continue
        if not result.is_file() or has_receipt:
            finish(key, directory, launched, result, "none", 0, "FAIL", "Runner exited without RESULT.md.")
        elif regular(directory / "VERIFY.sh"):
            if not allowed(key, directory):
                continue
            marker = CLAIMED / key
            marker.mkdir(exist_ok=True)
            attempt = marker / "verification-started"
            try:
                attempt.mkdir()
            except FileExistsError:
                # Fault test Nov 20 2026 (verify-interrupted): an interruption is not a verdict.
                # Rerun VERIFY.sh once; never rerun the job.
                rerun = marker / "verification-rerun"
                try:
                    rerun.mkdir()
                except FileExistsError:
                    finish(key, directory, launched, result, "script", 0, "FAIL",
                           "Verification was interrupted twice. It was not rerun again.")
                    continue
                log(key, "dispatch-verification-rerun",
                    "previous VERIFY.sh run was interrupted (dispatcher killed or restarted); verifying again, job not rerun")
            try:  # control_guard (t1098u lesson): a worker must not forge its own verifier inputs
                import control_guard as _cg
                _watched = _cg.changed(marker, directory)
                _changed = _cg.tampered(marker, directory)
            except Exception:  # noqa: BLE001
                _watched, _changed = [], []
            if _watched and not _changed:
                log(key, "dispatch-control-changed", ",".join(_watched) + " (logged only)")
            if _changed:
                log(key, "dispatch-control-tampered", ",".join(_changed))
                finish(key, directory, launched, result, "script", 0, "FAIL",
                       "Verifier control files changed during the run: " + ", ".join(_changed) + ". Verification refused; requeue as a fresh attempt.")
                continue
            log(key, "dispatch-verification-started", "VERIFY.sh")
            finish(key, directory, launched, result, "script", *run_script(directory))
        elif regular(directory / "VERIFY_TASK.md"):
            verifier_key = key + "-verify"
            verifier = verifier_rows.get(verifier_key)
            if verifier:
                if running(Path(verifier[1]), verifier[3]):
                    continue
                proof = Path(verifier[1]) / "RESULT.md"
                text = proof.read_text(errors="replace") if proof.is_file() else ""
                passed = re.search(r"(?m)^(?:VERDICT|STATUS): PASS[ \t]*$", text)
                failed = re.search(r"(?m)^(?:VERDICT|STATUS): (?:FAIL|FAILED|BLOCKED)[ \t]*$", text)
                verdict = "PASS" if passed and not failed else "FAIL"
                seconds = max(0, round(proof.stat().st_mtime - dt.datetime.fromisoformat(verifier[2]).timestamp(), 3)) if text else 0
                finish(key, directory, launched, result, "codex", seconds, verdict,
                       text or "Verifier exited without RESULT.md.")
            elif (CLAIMED / verifier_key).exists():
                finish(key, directory, launched, result, "codex", 0, "FAIL",
                       "Verifier claim has no launch record. It was not retried.")
            elif budget and live_count(ledger) < cap and allowed(verifier_key, directory) and breaker_ok("codex", verifier_key):
                staging = STATE / (directory.name + "-verify")
                staging.mkdir(exist_ok=True)
                instructions = (directory / "VERIFY_TASK.md").read_text()
                (staging / "TASK.md").write_text(
                    f"# {key} independent verification\n\n{instructions}\n\n"
                    f"Read ../{directory.name} outputs. Do not change them. Write RESULT.md with PASS/FAIL "
                    "against the original success criteria. Use STATUS: SUCCESS for a completed assessment "
                    "and include a standalone VERDICT: PASS or VERDICT: FAIL line. Cite evidence. "
                    "Headless and read-only outside this verifier folder.\n")
                log(verifier_key, "dispatch-verifier-staged", staging.name)
                budget -= launch(verifier_key, staging, HOME / staging.name, ledger)
        else:
            finish(key, directory, launched, result, "none", 0, "FAIL", "Verification input missing.")
    return budget



def _cmd(args):
    try:
        result = subprocess.run(args, capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return ""
    return result.stdout if result.returncode == 0 else ""


def mem_free_pct():
    out = _cmd(["/usr/bin/memory_pressure", "-Q"])
    match = re.search(r"free percentage:\s*(\d+(?:\.\d+)?)", out)
    if match:
        return float(match[1])
    vm = _cmd(["/usr/bin/vm_stat"])
    page = _cmd(["/usr/bin/pagesize"]).strip() or _cmd(["/usr/sbin/sysctl", "-n", "hw.pagesize"]).strip()
    mem = _cmd(["/usr/sbin/sysctl", "-n", "hw.memsize"]).strip()
    free = re.search(r"Pages free:\s*(\d+)", vm)
    inactive = re.search(r"Pages inactive:\s*(\d+)", vm)
    try:
        pagesize = int(page)
        total = int(mem) / pagesize
        if total <= 0 or not free or not inactive:
            return None
        return (int(free[1]) + int(inactive[1])) * 100.0 / total
    except (TypeError, ValueError, ZeroDivisionError):
        return None


def swap_used_mb():
    out = _cmd(["/usr/sbin/sysctl", "vm.swapusage"])
    match = re.search(r"used = (\d+(?:\.\d+)?)M", out)
    return float(match[1]) if match else None


def load_and_cores():
    load_out = _cmd(["/usr/sbin/sysctl", "-n", "vm.loadavg"])
    match = re.search(r"\{\s*([0-9.]+)", load_out)
    load1 = float(match[1]) if match else None
    cores_out = _cmd(["/usr/sbin/sysctl", "-n", "hw.ncpu"]).strip()
    try:
        cores = int(cores_out) if cores_out else None
    except ValueError:
        cores = None
    return load1, cores


def last_swap_mb():
    if not LOAD_CSV.exists():
        return None
    try:
        lines = LOAD_CSV.read_text().splitlines()
    except OSError:
        return None
    for line in reversed(lines):
        if not line.strip() or line.lower().startswith("time"):
            continue
        parts = [part.strip() for part in line.split(",")]
        if len(parts) < 5 or parts[4] in ("", "na"):
            continue
        try:
            return float(parts[4])
        except ValueError:
            continue
    return None


def append_load_csv(metrics, live, cap):
    line = ",".join([
        dt.datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S ET"),
        "na" if metrics["load"] is None else f"{metrics['load']:.2f}",
        "na" if metrics["cores"] is None else str(metrics["cores"]),
        "na" if metrics["mem_free"] is None else f"{metrics['mem_free']:.1f}",
        "na" if metrics["swap_mb"] is None else f"{metrics['swap_mb']:.2f}",
        str(live),
        str(cap),
    ])
    new_file = (not LOAD_CSV.exists()) or LOAD_CSV.stat().st_size == 0
    with LOAD_CSV.open("a") as target:
        if new_file:
            target.write("time,cpu_load,cores,mem_free_pct,swap_mb,live_jobs,effective_cap\n")
        target.write(line + "\n")
        target.flush()
        os.fsync(target.fileno())


def bp_configured_cap():
    path = QUEUE / "BP_CAP"
    try:
        line = path.read_text().splitlines()[0]
        digits = "".join(ch for ch in line if ch.isdigit())
        value = int(digits) if digits else 0
        return value if value > 0 else BP_CAP_DEFAULT
    except (OSError, IndexError, ValueError):
        return BP_CAP_DEFAULT



def screen_configured_cap():
    path = QUEUE / "SCREEN_CAP"
    try:
        value = int((path.read_text().strip() if path.is_file() else "") or SCREEN_CAP_DEFAULT)
        # Hard max 1: one physical screen and one screen.lock.
        return 1 if value > 0 else 1
    except ValueError:
        return SCREEN_CAP_DEFAULT


def screen_lock_live():
    lock = QUEUE / "screen.lock"
    pid_path = lock / "pid"
    if not pid_path.is_file():
        return 0
    try:
        pid = int(pid_path.read_text().strip() or "0")
    except ValueError:
        return 0
    try:
        os.kill(pid, 0)
        return 1
    except OSError:
        return 0


SCREEN_WAITING_MAX = 3  # README rule: never add a screen ticket when 3 or more are already waiting


def screen_waiting_live():
    """Live screen.sh waiters (tickets/ files whose owner pid is alive and is not the lock holder).

    COS audit Nov 20 2026: dispatch counted only screen.lock, so every 60 s pass while the
    lock was momentarily free (between jobs, Chrome-heavy wait, cutoff defer) launched another
    screen.sh and the FIFO grew to 8 tickets over the cap of 3.
    """
    tickets = QUEUE / "tickets"
    lock_pid = ""
    try:
        lock_pid = (QUEUE / "screen.lock" / "pid").read_text().strip()
    except OSError:
        pass
    waiting = 0
    if not tickets.is_dir():
        return 0
    for entry in tickets.iterdir():
        if not entry.is_file() or entry.name.startswith("."):
            continue
        pid = entry.name.rsplit("-", 1)[-1]
        if pid == lock_pid:
            continue
        if alive(pid):
            waiting += 1
    return waiting


def bp_live_count():
    slots = QUEUE / "bp-slots"
    live = 0
    if not slots.is_dir():
        return 0
    for entry in slots.iterdir():
        pid_path = entry / "pid"
        if not pid_path.is_file():
            continue
        try:
            pid = int(pid_path.read_text().strip() or "0")
            os.kill(pid, 0)
            live += 1
        except (ValueError, OSError):
            continue
    return live


def cloud_configured_cap():
    path = QUEUE / "CLOUD_CAP"
    try:
        line = path.read_text().splitlines()[0]
        digits = "".join(ch for ch in line if ch.isdigit())
        value = int(digits) if digits else 0
        return value if value > 0 else CLOUD_CAP_DEFAULT
    except (OSError, IndexError, ValueError):
        return CLOUD_CAP_DEFAULT


def write_capacity_state(headless_cap, metrics):
    body = (
        f"HEADLESS_CAP={headless_cap}\n"
        f"HEADLESS_STATE={metrics['state']}\n"
        f"BP_EFFECTIVE_CAP={metrics['bp_cap']}\n"
        f"BP_STATE={metrics['bp_state']}\n"
        f"BP_CONFIGURED={metrics['bp_configured']}\n"
        f"CLOUD_CAP={metrics.get('cloud_cap', CLOUD_CAP_DEFAULT)}\n"
        f"CHROME_TABS={metrics.get('chrome_tabs', '')}\n"
        f"CHROME_RSS_MB={metrics.get('chrome_rss_mb', '')}\n"
        f"CHROME_HEAVY={int(bool(metrics.get('chrome_heavy')))}\n"
        f"CHROME_RENDERERS={metrics.get('chrome_renderers', '')}\n"
        f"UPDATED={dt.datetime.now().astimezone().strftime('%Y-%m-%d %H:%M:%S ET')}\n"
    )
    CAPACITY_STATE.parent.mkdir(parents=True, exist_ok=True)
    temporary = CAPACITY_STATE.with_name(".capacity.state.tmp")
    temporary.write_text(body)
    temporary.replace(CAPACITY_STATE)


def decide_cap():
    mem = mem_free_pct()
    swap = swap_used_mb()
    load1, cores = load_and_cores()
    prev = last_swap_mb()
    if swap is None:
        delta = None
        growing_fast = False
    else:
        delta = 0.0 if prev is None else swap - prev
        growing_fast = prev is not None and delta >= SWAP_FAST_MB

    # Headless strain: free-memory % and load only. Browser swap growth must not
    # throttle cheap Codex jobs.
    headless_strained = False
    if mem is not None and mem < MEM_STRAIN_PCT:
        headless_strained = True
    if load1 is not None and cores and load1 > LOAD_STRAIN_RATIO * cores:
        headless_strained = True
    headless_healthy = (
        mem is not None and mem > MEM_HEALTHY_PCT
        and load1 is not None and cores and load1 < LOAD_HEALTHY_RATIO * cores
        and not headless_strained
    )
    ceiling = CAP_MAX
    if cores:
        ceiling = min(ceiling, max(CAP_STRAINED, int(cores * 2.5)))
    if headless_strained:
        cap, state = min(CAP_STRAINED, ceiling), "strained"
    elif headless_healthy:
        cap, state = min(CAP_MAX, ceiling), "healthy"
    else:
        cap, state = min(CAP, ceiling), "normal"

    # Browser-parallel: swap growth (typical of renderers) plus the same
    # memory/load strain only lowers this lane. BP_CAP file stays the configured max.
    # Nov 20 4:58 PM ET: tab count and Chrome RSS also throttle this lane so
    # new browser jobs are not launched while Chrome is heavy (see chrome_reaper).
    bp_configured = bp_configured_cap()
    browser_strained = growing_fast
    if mem is not None and mem < MEM_STRAIN_PCT:
        browser_strained = True
    if load1 is not None and cores and load1 > LOAD_STRAIN_RATIO * cores:
        browser_strained = True
    chrome = {}
    try:
        import chrome_reaper
        chrome = chrome_reaper.snapshot_metrics(QUEUE) or {}
    except Exception:
        chrome = {}
    chrome_heavy = bool(chrome.get("heavy"))
    if chrome_heavy:
        bp_cap, bp_state = 0, "chrome-heavy"
    elif browser_strained:
        bp_cap, bp_state = min(BP_CAP_STRAINED, bp_configured), "strained"
    else:
        bp_cap, bp_state = bp_configured, "normal"

    return cap, {
        "load": load1,
        "cores": cores,
        "mem_free": mem,
        "swap_mb": swap,
        "swap_delta_mb": delta,
        "state": state,
        "bp_cap": bp_cap,
        "bp_state": bp_state,
        "bp_configured": bp_configured,
        "ceiling": ceiling,
        "chrome_tabs": chrome.get("tabs"),
        "chrome_rss_mb": chrome.get("rss_mb"),
        "chrome_heavy": chrome_heavy,
        "chrome_renderers": chrome.get("renderers"),
    }



MIN_FREE_GIB = 10.0  # Raised from 5.0 on Nov 20 10:50 AM ET; keep in sync with tools/disk_guard.py
PRUNE_BELOW_GIB = 15.0


def prune_finished_worktrees():
    removed = 0
    cutoff = time.time() - 7200
    for d in HOME.glob("T-*"):
        if not d.is_dir():
            continue
        res = d / "RESULT.md"
        if not res.is_file():
            continue
        try:
            if res.stat().st_mtime > cutoff:
                continue
        except OSError:
            continue
        for sub in list(d.iterdir()):
            if not sub.is_dir() or sub.name in ("evidence", "screenshots"):
                continue
            if (sub / ".git").exists() or sub.name in ("worktree", "node_modules", "SafeDose", "vouch", "repo", "clone") or sub.name.startswith("tmp."):
                shutil.rmtree(sub, ignore_errors=True)
                removed += 1
    return removed


def _disk_free_and_floor():
    """Free GiB and floor from tools/disk_guard.py so DISK_GUARD_SIMULATE_FREE_GIB is honored."""
    try:
        import disk_guard
        return float(disk_guard.free_gib()), float(getattr(disk_guard, "MIN_FREE_GIB", MIN_FREE_GIB))
    except Exception:
        return shutil.disk_usage(HOME).free / (1024 ** 3), MIN_FREE_GIB


def ensure_disk_headroom():
    free_gib, floor = _disk_free_and_floor()
    if free_gib < PRUNE_BELOW_GIB:
        removed = prune_finished_worktrees()
        if removed:
            free_gib, floor = _disk_free_and_floor()
            log("watchdog", "dispatch-disk-pruned", f"removed={removed} free_gib={free_gib:.2f}")
    if free_gib < floor:
        log("watchdog", "dispatch-low-disk", f"free_gib={free_gib:.2f} below {floor:.1f} GiB; deferring new launches")
        try:
            import disk_guard
            disk_guard.mark_low(free_gib)
        except Exception as error:
            log("watchdog", "dispatch-disk-alert-error", f"{type(error).__name__}: {error}")
        return False
    try:
        import disk_guard
        recovered = disk_guard.mark_recovered(free_gib)
        if recovered:
            log("watchdog", "dispatch-disk-recovered", f"free_gib={free_gib:.2f}")
    except Exception as error:
        log("watchdog", "dispatch-disk-alert-error", f"{type(error).__name__}: {error}")
    return True


def _run_headless_guard(**kwargs):
    """Fill a headless-ready gap without ever breaking dispatch or removing pause flags."""
    try:
        import headless_guard
        headless_guard.run(QUEUE, log=log, dispatch_mod=sys.modules[__name__], **kwargs)
    except Exception as error:
        log("watchdog", "dispatch-headless-guard-error", f"{type(error).__name__}: {error}")


def effective_headless_cap():
    """Load-aware headless cap for this pass. Shared with tools/headless_guard.py.

    This is the same function dispatch uses to decide how many headless jobs to
    launch. The guard must call this (or receive the cap from this pass) rather
    than CAP_MAX or a stale capacity.state value.
    """
    return decide_cap()


def _guard_caps(cap, metrics, ledger):
    cloud_cap = cloud_configured_cap()
    metrics = dict(metrics)
    metrics["cloud_cap"] = cloud_cap
    live = live_count(ledger, lane="headless") if ledger is not None else 0
    cloud_live = live_count(ledger, lane="cloud") if ledger is not None else 0
    return {
        "cap": cap,
        "live": live,
        "cloud_cap": cloud_cap,
        "cloud_live": cloud_live,
    }, metrics, cloud_cap, live, cloud_live


def dispatch():
    try:
        import needs_rodney_guard
        needs_rodney_guard.guard_pass(QUEUE, stage=True, dry_run=False)
    except Exception as error:
        log("watchdog", "needs-rodney-gate-error", f"{type(error).__name__}: {error}")
    # Compute the cap once so PAUSED, low-disk, and the launch path all hand the
    # guard the same effective cap this pass uses.
    cap, metrics = effective_headless_cap()
    ledger = rows(LEDGER)
    guard_kw, metrics, cloud_cap, live, cloud_live = _guard_caps(cap, metrics, ledger)
    reason = blocked()
    if reason:
        log("watchdog", "dispatch-deferred", reason)
        # PAUSED / MEETING_PAUSE: the guard may still stage or rebalance, but it never launches
        # and never removes pause flags.
        if reason == "PAUSED" or (QUEUE / "PAUSED").exists() or (QUEUE / "MEETING_PAUSE").exists():
            _run_headless_guard(**guard_kw)
        return
    if not ensure_disk_headroom():
        # Still run the guard: it does not launch, and a low-disk defer must not
        # leave the headless ready pile unattended.
        _run_headless_guard(**guard_kw)
        return
    live = live_count(ledger, report_stale=True, lane="headless")
    # refresh live after stale reporting; cap stays the one computed above
    guard_kw["live"] = live
    def fmt(value, digits=None):
        if value is None:
            return "na"
        return f"{value:.{digits}f}" if digits is not None else str(value)
    eligible_ready = sum(
        1 for entry in READY.iterdir()
        if entry.is_dir() and not (entry / "RESULT.md").is_file()
        and firstline(entry / "LANE").lower() not in ("screen", "browser-parallel")
        and scheduled_for(entry) is None
        and approval_time(entry, (TASK_NAME.fullmatch(entry.name)[1] if TASK_NAME.fullmatch(entry.name) else "")) is not None
    )
    log(
        "watchdog",
        "dispatch-capacity",
        f"live={live} cap={cap} base={CAP} max={CAP_MAX} floor={CAP_STRAINED} "
        f"load={fmt(metrics['load'], 2)} "
        f"cores={fmt(metrics['cores'])} mem_free={fmt(metrics['mem_free'], 1)}% "
        f"swap_mb={fmt(metrics['swap_mb'], 2)} swap_delta_mb={fmt(metrics['swap_delta_mb'], 2)} "
        f"state={metrics['state']} bp_cap={metrics['bp_cap']} bp_state={metrics['bp_state']} "
        f"chrome_tabs={fmt(metrics.get('chrome_tabs'))} chrome_rss_mb={fmt(metrics.get('chrome_rss_mb'), 1)} "
        f"chrome_heavy={int(bool(metrics.get('chrome_heavy')))} "
        f"cloud_live={cloud_live} cloud_cap={cloud_cap} "
        f"eligible_ready={eligible_ready} refill_below={2 * cap}",
    )
    if eligible_ready < 2 * cap:
        log(
            "watchdog",
            "dispatch-refill-needed",
            f"eligible_ready={eligible_ready} below 2x cap ({2 * cap}); refill from standing sources in TASK_RULES",
        )
        # Auto-promote reviewed next-queue items instead of only logging the gap
        # (Nov 20 10:25 AM ET). Does not raise caps or start screen jobs.
        try:
            import promote_next_queue
            nxt = QUEUE / "next-queue"
            has_staged = nxt.is_dir() and any(
                d.is_dir() and d.name.startswith("T-") and d.name != "dropped"
                for d in nxt.iterdir()
            )
            if has_staged:
                stats = promote_next_queue.promote(QUEUE, log=log)
                if stats.get("promoted"):
                    eligible_ready = sum(
                        1 for entry in READY.iterdir()
                        if entry.is_dir() and not (entry / "RESULT.md").is_file()
                        and firstline(entry / "LANE").lower() not in ("screen", "browser-parallel")
                        and scheduled_for(entry) is None
                        and approval_time(entry, (TASK_NAME.fullmatch(entry.name)[1] if TASK_NAME.fullmatch(entry.name) else "")) is not None
                    )
                    log(
                        "watchdog",
                        "dispatch-capacity-after-promote",
                        f"eligible_ready={eligible_ready} promoted={stats['promoted']} "
                        f"lint={stats.get('skipped_lint', 0)} cap={cap} refill_below={2 * cap}",
                    )
        except Exception as error:
            log("watchdog", "dispatch-promote-error", f"{type(error).__name__}: {error}")
    # Headless capacity guard (Nov 20 10:32 AM ET standing rule): if headless-eligible
    # ready work is below max(8, 2x free slots), rebalance / promote / generate. A
    # guard error must never break dispatch. The guard never launches and never
    # removes PAUSED or MEETING_PAUSE.
    _run_headless_guard(
        cap=cap,
        live=live_count(ledger, lane="headless"),
        cloud_cap=cloud_cap,
        cloud_live=live_count(ledger, lane="cloud"),
    )
    try:
        append_load_csv(metrics, live, cap)
    except OSError as error:
        log("watchdog", "dispatch-error", f"load.csv: {error}")
    try:
        write_capacity_state(cap, metrics)
    except OSError as error:
        log("watchdog", "dispatch-error", f"capacity.state: {error}")
    candidates = []
    cloud_candidates = []
    screen_candidates = []
    bp_candidates = []
    skipped_held = 0
    skipped_unmanaged = 0
    for entry in READY.iterdir():
        if not entry.is_dir():
            continue
        if (entry / "RESULT.md").is_file():
            continue
        match = TASK_NAME.fullmatch(entry.name)
        key = match[1] if match else None
        task_id = key
        # COS audit Nov 20 2026: HOLD folders and folders without a T-ID (opportunity sweeps
        # launched by their own LaunchAgent) were linted and logged every pass (873
        # dispatch-lint-failed lines in 3 hours), burying real lint failures. They are never
        # dispatch candidates, so count them and move on.
        if (entry / "HOLD").exists():
            skipped_held += 1
            continue
        if key is None:
            skipped_unmanaged += 1
            continue
        if key and task_attempts is not None:
            key = task_attempts.attempt_key(key, entry)  # T-123.a2 for a fresh attempt 2
        if key and ((CLAIMED / key).exists() or any(row[0] == key for row in ledger if row)):
            log(key, "duplicate-refused", entry.name)
        elif (sched := scheduled_for(entry)) is not None and sched != "invalid":
            pass
        else:
            lint_issues = stage_lint.lint(entry, QUEUE)
            if lint_issues:
                log(key or "watchdog", "dispatch-lint-failed", f"{entry.name}: {'; '.join(lint_issues)}")
            elif key and (approved := approval_time(entry, task_id, CLOUD_LANES)) is not None:
                cloud_candidates.append((approved, (entry / "APPROVED").stat().st_mtime_ns, key, entry))
            elif key and (approved := approval_time(entry, task_id, BP_LANES)) is not None:
                bp_candidates.append((approved, (entry / "APPROVED").stat().st_mtime_ns, key, entry))
            elif key and (approved := approval_time(entry, task_id, SCREEN_LANES)) is not None:
                screen_candidates.append((approved, (entry / "APPROVED").stat().st_mtime_ns, key, entry))
            elif key and (approved := approval_time(entry, task_id, HEADLESS_LANES)) is not None:
                candidates.append((approved, (entry / "APPROVED").stat().st_mtime_ns, key, entry))
            else:
                log(key or "watchdog", "dispatch-ineligible", entry.name)
    if skipped_held or skipped_unmanaged:
        log("watchdog", "dispatch-skipped", f"held={skipped_held} unmanaged={skipped_unmanaged}")
    # Give completed tasks a verification slot ahead of newly queued tasks.
    # Script checks run after launches so their timeout cannot hold an open slot.
    launched_this = []
    def track_launch(key, *args, **kwargs):
        ok = launch(key, *args, **kwargs)
        if ok:
            launched_this.append(key)
        return ok
    budget = verify(ledger, cap, launch_only=True, cap=cap)
    codex_blocked, codex_why = codex_quota_blocked()
    codex_deferred = 0
    # Value tier first (A live interest > B conversion > C discovery > D maintenance), then approval time.
    for _, _, key, entry in sorted(candidates, key=lambda c: (_value_rank(c[3]), c[0], c[1], c[2])):
        # A same-goal Gemini ticket may have been renamed to superseded/ earlier
        # in this pass. The path in this already-built list is then gone, and
        # job_lane would default it to headless and launch it by mistake.
        if not entry.is_dir():
            continue
        if job_lane(entry) == "gemini":
            # Nov 20 2026 3:45 PM ET: Antigravity jobs are light on Mini RAM. They have their own cap
            # (GEMINI_CAP file, default 3) and do not wait on the headless cap or load strain.
            # Nov 20 2026 4:46 PM ET: if GEMINI_QUOTA.txt is still in the future,
            # do not call gemini.sh (those runs exit MISSING). Reroute to the
            # cheapest verifying headless model (terra) so the cap still fills.
            quota_hit, why = gemini_quota_blocked()
            if not quota_hit and lane_breaker is not None:
                try:
                    b_open, b_why = lane_breaker.is_open(QUEUE, "agy")
                except Exception:
                    b_open, b_why = False, ""
                if b_open:
                    quota_hit, why = True, "Antigravity breaker: " + b_why
            if quota_hit:
                if codex_blocked:
                    codex_deferred += 1
                    continue
                if live_count(ledger, lane="headless") >= cap:
                    log(key, "dispatch-gemini-quota-deferred", f"{entry.name}: {why}; headless cap full")
                    continue
                reroute = entry / "REROUTED.md"
                if not reroute.exists():
                    reroute.write_text(
                        f"{why}\nRelaunched on headless.sh / gpt-6.1-terra until quota resets.\n",
                        encoding="utf-8",
                    )
                model_path = entry / "MODEL"
                if not model_path.exists() or not model_path.read_text().strip():
                    model_path.write_text("gpt-6.1-terra\n", encoding="utf-8")
                if not breaker_ok("codex", key):
                    continue
                try:
                    if not track_launch(key, entry, HOME / entry.name, ledger, runner="headless.sh"):
                        breaker_release("codex", key)
                except (OSError, subprocess.SubprocessError) as error:
                    log(key, "dispatch-error", f"{type(error).__name__}: {error}")
                log(key, "dispatch-gemini-rerouted", f"{entry.name}: {why}")
                continue
            if gemini_live_count(ledger) >= gemini_cap():
                log(key, "dispatch-waiting", f"{entry.name}: gemini cap {gemini_cap()}")
                continue
            if gemini_quota is not None:
                ok_space, space_why = gemini_quota.spacing_ok(QUEUE)
                if not ok_space:
                    log(key, "dispatch-waiting", f"{entry.name}: {space_why}")
                    continue
                dup, dup_why = gemini_quota.is_duplicate(QUEUE, folder=entry, include_next=False)
                if dup:
                    # Once the oldest same-goal ticket is running or finished, drop this
                    # queued copy (logged reason in DROPPED.md). If it is only queued
                    # behind an older ready peer, leave it until that peer runs.
                    if gemini_quota.winner_already_ran(dup_why):
                        dest = gemini_quota.drop_ticket(QUEUE, entry, dup_why, log=log)
                        if dest is None:
                            log(key, "dispatch-gemini-duplicate", f"{entry.name}: {dup_why}")
                    else:
                        log(key, "dispatch-gemini-duplicate", f"{entry.name}: {dup_why}")
                    continue
            if not breaker_ok("agy", key):
                continue
            try:
                started = track_launch(key, entry, HOME / entry.name, ledger, runner="gemini.sh")
                if not started:
                    breaker_release("agy", key)
                if started and gemini_quota is not None:
                    gemini_quota.record_launch(QUEUE)
                    try:
                        gemini_quota.drop_queued_duplicates(QUEUE, entry, log=log, home=HOME)
                    except Exception as error:
                        log(key, "dispatch-gemini-drop-error", f"{type(error).__name__}: {error}")
            except (OSError, subprocess.SubprocessError) as error:
                log(key, "dispatch-error", f"{type(error).__name__}: {error}")
            continue
        if codex_blocked:
            codex_deferred += 1
            continue
        small = (entry / "SMALL").exists()
        if small:
            if live_count(ledger, lane="headless") >= cap + SMALL_EXTRA:
                log(key, "dispatch-waiting", f"{entry.name}: small-task cap")
                continue
        elif not budget or live_count(ledger, lane="headless") >= cap:
            log(key, "dispatch-waiting", f"{entry.name}: cap or pass budget")
            continue
        if not breaker_ok("codex", key):
            continue
        try:
            spent = track_launch(key, entry, HOME / entry.name, ledger, runner=("gemini.sh" if job_lane(entry) == "gemini" else "headless.sh"))
            if not spent:
                breaker_release("codex", key)
            if not small:
                budget -= spent
        except (OSError, subprocess.SubprocessError) as error:
            log(key, "dispatch-error", f"{type(error).__name__}: {error}")
    for _, _, key, entry in sorted(cloud_candidates, key=lambda c: (_value_rank(c[3]), c[0], c[1], c[2])):
        if codex_blocked:
            codex_deferred += 1
            continue
        if live_count(ledger, lane="cloud") >= cloud_cap:
            log(key, "dispatch-waiting", f"{entry.name}: cloud cap {cloud_cap}")
            continue
        # Fault tests Nov 20 2026 follow-up: cloud is a Codex lane (codex cloud exec) and
        # must honor the same outage breaker as headless. Quota already uses codex_blocked.
        if not breaker_ok("codex", key):
            continue
        try:
            if not track_launch(key, entry, HOME / entry.name, ledger, runner="cloud.sh"):
                breaker_release("codex", key)
        except (OSError, subprocess.SubprocessError) as error:
            log(key, "dispatch-error", f"{type(error).__name__}: {error}")
    # Fault test Nov 20 2026 (chrome-heavy): honor the measured cap (0 when Chrome is heavy)
    # so a job is not claimed, deferred (exit 75), and recorded RUN_FAILED with no retry.
    try:
        bp_cap = min(3, bp_configured_cap(), int(metrics.get("bp_cap", 3)))
    except (TypeError, ValueError):
        bp_cap = min(3, bp_configured_cap())
    bp_live = bp_live_count()
    for _, _, key, entry in sorted(bp_candidates, key=lambda c: (_value_rank(c[3]), c[0], c[1], c[2])):
        if codex_blocked:
            codex_deferred += 1
            continue
        if bp_live >= bp_cap:
            log(key, "dispatch-waiting", f"{entry.name}: browser-parallel cap {bp_cap}")
            continue
        if not breaker_ok("codex", key):
            continue
        try:
            if track_launch(key, entry, HOME / entry.name, ledger, runner="browser-parallel.sh"):
                bp_live += 1
            else:
                breaker_release("codex", key)
        except (OSError, subprocess.SubprocessError) as error:
            log(key, "dispatch-error", f"{type(error).__name__}: {error}")
    screen_live = screen_lock_live()
    screen_cap = screen_configured_cap()
    if (QUEUE / "PAUSED").exists() or (QUEUE / "MEETING_PAUSE").exists():
        for _, _, key, entry in screen_candidates:
            log(key, "dispatch-waiting", f"{entry.name}: screen paused")
    else:
        screen_waiting = screen_waiting_live()
        for _, _, key, entry in sorted(screen_candidates, key=lambda c: (_value_rank(c[3]), c[0], c[1], c[2])):
            # One running plus at most one queued behind it keeps the lane hot without
            # piling tickets (each waiting screen.sh also burns a poll loop and a slot).
            if codex_blocked:
                codex_deferred += 1
                continue
            if screen_live + screen_waiting >= screen_cap + 1 or screen_waiting >= SCREEN_WAITING_MAX:
                log(key, "dispatch-waiting", f"{entry.name}: screen cap {screen_cap} (running={screen_live} waiting={screen_waiting})")
                continue
            if not breaker_ok("codex", key):
                continue
            try:
                if track_launch(key, entry, HOME / entry.name, ledger, runner="screen.sh"):
                    screen_waiting += 1
                else:
                    breaker_release("codex", key)
            except (OSError, subprocess.SubprocessError) as error:
                log(key, "dispatch-error", f"{type(error).__name__}: {error}")
    if codex_deferred:
        log("watchdog", "dispatch-codex-quota-deferred", f"{codex_deferred} Codex tasks held: {codex_why}")
    if launched_this:
        try:
            import pipeline_ahead
            pipeline_ahead.after_dispatch(QUEUE, launched_this, log=log)
        except Exception as error:
            log("watchdog", "pipeline-ahead-error", f"{type(error).__name__}: {error}")
    verify(ledger, 0, cap=cap)


if __name__ == "__main__":
    if len(sys.argv) > 2 and sys.argv[2] in ("--print-caps", "--decide-only"):
        cap, metrics = effective_headless_cap()
        print(f"HEADLESS_CAP={cap}")
        print(f"HEADLESS_STATE={metrics['state']}")
        print(f"BP_EFFECTIVE_CAP={metrics['bp_cap']}")
        print(f"BP_STATE={metrics['bp_state']}")
        print(f"BP_CONFIGURED={metrics['bp_configured']}")
        print(f"CLOUD_CAP={cloud_configured_cap()}")
        raise SystemExit(0)
    # The existing watchdog lock remains untouched. This kernel lock also
    # covers its mkdir-to-pid race and releases automatically on a crash.
    with (STATE / "pass.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            log("watchdog", "dispatch-skip", "dispatch lock held")
        else:
            dispatch()
