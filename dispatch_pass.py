"""One opt-in headless dispatch pass. Called under the watchdog lock."""
import sys
from pathlib import Path
import csv
import ctypes
import datetime as dt
import fcntl
import json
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
    import value_dispatch  # Nov 26 2026 review: execute > qualify > product > template; template cap
except Exception:
    value_dispatch = None
try:
    import gemini_quota  # Nov 20 4:46 PM ET: skip gemini launches while individual quota is exhausted
except Exception:
    gemini_quota = None
try:
    import claude_quota  # 2026-11-24 T-13604: Claude Max lane, own quota, not Codex
except Exception:
    claude_quota = None
try:
    import codex_quota  # COS audit Nov 20 2026: Codex usage-limit circuit breaker
except Exception:
    codex_quota = None
try:
    import lane_breaker  # Fault tests Nov 20 2026: 5xx/network outage breaker (quota stays in codex_quota)
except Exception:
    lane_breaker = None
try:
    import desktop_guard  # t1107u: queue screen/GUI work while Rodney is at the Mac
except Exception:
    desktop_guard = None
try:
    import verify_gate  # Nov 22 2026 (t1140u): task-specific evidence; blocked and empty never PASS
except Exception:
    verify_gate = None
try:
    import proof_of_work  # Dec 4 2026 (Rodney): done needs a passing type-specific smoke test, not a process exit
except Exception:
    proof_of_work = None

try:
    import host_probe  # Advisor S4: hold screen tickets whose required browser host is unreachable
except Exception:
    host_probe = None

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


def _dwyw_app_grace_ok(entry):
    """t1596u: a DWYW app ticket (DWYW_UI) may start after a short no-input grace instead of the 2-minute gate."""
    if desktop_guard is None or not hasattr(desktop_guard, "threshold_for"):
        return False
    try:
        grace = desktop_guard.threshold_for(entry)
        if grace is None:
            return False
        return not desktop_guard.must_queue(queue=QUEUE, idle_sec=grace)
    except Exception as error:
        log("watchdog", "desktop-guard-error", f"{type(error).__name__}: {error}")
        return False


def meeting_screen_hold():
    """t1915u: meeting_guard's screen-only hold. Screen-intrusive lanes wait; headless/Claude/cloud keep running."""
    return (QUEUE / "MEETING_SCREEN_HOLD").exists()


def meeting_headless_cap(cap):
    """t1915u: during a screen-only meeting hold, clamp new headless launches (default 4, MEETING_CAP file)."""
    if not meeting_screen_hold():
        return cap
    try:
        limit = int((QUEUE / "MEETING_CAP").read_text().split()[0])
    except (OSError, ValueError, IndexError):
        limit = 4
    try:
        return max(0, min(int(cap), limit))
    except (TypeError, ValueError):
        return cap


def desktop_holds_screen():
    """True if screen-lane jobs must wait because Rodney is using the Mac.

    Headless and browser-parallel work is not held. Fail closed on the live
    Mini if the guard cannot be imported; stay open in the regression sandbox
    so existing screen-lane tests keep launching.
    """
    if meeting_screen_hold():
        return True
    if desktop_guard is None:
        return os.environ.get("AQ_TEST_NO_IMSG") != "1"
    try:
        return desktop_guard.must_queue(queue=QUEUE)
    except Exception as error:
        log("watchdog", "desktop-guard-error", f"{type(error).__name__}: {error}")
        return os.environ.get("AQ_TEST_NO_IMSG") != "1"


CODEX_FREE_RUNNERS = {"handoff_runner.sh", "outreach_runner.sh"}
NON_CODEX_AI_RUNNERS = {"gemini.sh", "claude.sh"}


def uses_codex_budget(runner):
    """Gemini and Claude have their own quotas and must not increment Codex launches."""
    name = str(runner or "headless.sh")
    return name not in CODEX_FREE_RUNNERS and name not in NON_CODEX_AI_RUNNERS



def _mark_resume(entry, why):
    """COS-42: a task held only for Codex is DEFERRED with a resume-when, never relaunched into the limit."""
    try:
        p = Path(entry) / "RESUME_WHEN"
        text = f"DEFERRED: {why or 'codex held'}; resumes automatically when Codex is allowed again\n"
        if not p.exists() or p.read_text(errors="replace") != text:
            p.write_text(text)
    except OSError:
        pass
def _a11y_outreach_paused(queue: Path) -> str:
    """Return pause reason if a11y-audit outreach is ZERO in yield-flags.json or paused in outreach-experiment.json."""
    import json
    try:
        yf = Path(queue) / "state" / "yield-flags.json"
        if yf.is_file():
            data = json.loads(yf.read_text(encoding="utf-8"))
            for f in data.get("flags") or []:
                if f.get("kind") == "outreach" and f.get("source") == "a11y-audit" and str(f.get("state") or "").upper() == "ZERO":
                    return "a11y outreach paused (yield-flags ZERO)"
    except Exception:
        pass
    try:
        ef = Path(queue) / "config" / "outreach-experiment.json"
        if ef.is_file():
            cfg = (json.loads(ef.read_text(encoding="utf-8")).get("templates") or {}).get("a11y-audit") or {}
            if cfg.get("paused") or int(cfg.get("max_daily") or 1) <= 0:
                return "a11y outreach paused (outreach-experiment.json)"
    except Exception:
        pass
    return ""


OUTREACH_RE = re.compile(r"^T-\d+[a-z]?-ada-outreach-send-")
HANDOFF_RE = re.compile(r"^T-\d+[a-z]?-handoff-(instinct|dots)(-apply)?-")


def schedule_closed_outreach(entry, now=None):
    """t1265u: 198 ada-outreach-send launches overnight Nov 25 each deferred in seconds and were filed RUN_FAILED.
    A send ticket outside the send window or on a holiday/recovery day is scheduled ONCE (NOT_BEFORE = earliest
    permitted time) and stays in ready/ without launching. Returns the scheduled stamp, or None if open now."""
    try:
        import holidays as _hol
        import outreach_sender as _os
        start_h, end_h = _os.WINDOW_START_H, _os.WINDOW_END_H
    except Exception:
        try:
            import holidays as _hol
        except Exception:
            return None
        start_h, end_h = 8, 20
    cur = dt.datetime.now(_hol.ET) if now is None else now
    when = _hol.next_send_time(cur, start_h=start_h, end_h=end_h)
    if when <= cur + dt.timedelta(seconds=59):
        return None
    stamp_nb = when.strftime("%Y-%m-%d %H:%M")
    nb = Path(entry) / "NOT_BEFORE"
    try:
        old = nb.read_text(errors="replace").strip() if nb.exists() else ""
    except OSError:
        old = ""
    if old[:16] != stamp_nb:
        nb.write_text(stamp_nb + "\n")
        log(Path(entry).name.split("-", 2)[0] + "-" + Path(entry).name.split("-", 2)[1], "dispatch-outreach-scheduled",
            f"{Path(entry).name}: send window closed; scheduled once for {stamp_nb} ET")
    return stamp_nb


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


# Opportunity slugs: applications/apply handoffs, outreach, proposals, customer
# conversations, releases. Does not match apply-prep, live-verify, or PR/sweep work.
_OPPORTUNITY_SLUG_RE = re.compile(
    r"(handoff-(dots|instinct)|dots-apply|instinct-apply|"
    r"ada-outreach-send|outreach-send|(^|-)outreach(-|$)|"
    r"acq-monday|monday-pack|monday-surge|leads-monday|"
    r"proposal|rfp-resp|(^|-)apply-(?!prep))"
)
_OPPORTUNITY_KIND = {
    "application", "apply", "outreach", "proposal", "customer",
    "customer-conversation", "release", "constraint", "acquisition",
    "acquisition-prep",
}


def _is_opportunity_or_constraint(entry):
    """CONSTRAINT tickets and opportunity work (applications, outreach, proposals,
    customer conversations, releases). Uses existing fields only. CoS 8:04 PM Nov 29."""
    path = Path(entry)
    try:
        if value_tier is not None and value_tier.has_constraint_tag(path):
            return True
    except Exception:
        pass
    if "constraint" in path.name.lower() or "-cfix-" in path.name.lower():
        return True
    for name in ("KIND", "TYPE"):
        raw = ""
        try:
            if (path / name).is_file():
                raw = (path / name).read_text(errors="replace").splitlines()[0].strip().lower()
        except OSError:
            raw = ""
        if raw in _OPPORTUNITY_KIND or any(s in raw for s in ("outreach", "proposal", "application", "handoff")):
            return True
    slug = path.name.lower()
    slug = re.sub(r"^(t-\d+[a-z]?(?:\.a\d+)?|os-\d+-\d+)-", "", slug)
    if _OPPORTUNITY_SLUG_RE.search(slug) or _OPPORTUNITY_SLUG_RE.search(path.name.lower()):
        return True
    try:
        task = path / "TASK.md"
        if task.is_file():
            for line in task.read_text(errors="replace").splitlines()[:16]:
                low = line.strip().lower()
                if line.startswith("#") or low.startswith("purpose:") or low.startswith("work type:"):
                    if re.search(r"(apply via dots|apply via instinct|outreach brief|outreach pack|"
                                 r"reply-ready packets|customer conversation|website proposal)", low):
                        return True
    except OSError:
        pass
    return False


def _opportunity_first_rank(entry):
    """0 = CONSTRAINT or opportunity work; 1 = product/ops and everything else."""
    return 0 if _is_opportunity_or_constraint(entry) else 1


def _dispatch_rank(entry):
    """Nov 26 2026 review (tools/value_dispatch.py): work class first (execute, qualify, product, template), then the
    value_tier key. Templates sort last, so they launch only when no higher-value ticket is eligible.
    Nov 29 8:04 PM ET CoS (Rodney workweek rule): a leading opportunity/CONSTRAINT key ranks those tickets
    ahead of product and ops PR work. Existing (class, VALUE) order is kept within each group."""
    vr = _value_rank(entry)
    try:
        base = int(value_tier.base_rank(entry)) if value_tier is not None else None
    except Exception:
        base = None
    try:
        cls = value_dispatch.rank(entry, base) if value_dispatch is not None else 2
    except Exception:
        cls = 2
    try:  # outcome_engine blocker-loop penalty (+5): a doomed duplicate still goes after everything, templates too
        if float(vr) >= 5:
            cls = 4
    except (TypeError, ValueError):
        pass
    try:  # t1460u operating loop: pathway allocation bias INSIDE a work class (never reorders classes)
        import operating_loop as _oploop
        vr = float(vr) + float(_oploop.rank_bias(entry))
    except Exception:
        pass
    return (_opportunity_first_rank(entry), cls, vr)

QUEUE = Path(sys.argv[1]).resolve()
HOME = Path.home()
STATE = QUEUE / "dispatch"
CLAIMED = STATE / "claimed"
READY = QUEUE / "ready"
LEDGER = STATE / "launched.tsv"
OUTCOMES = STATE / "outcomes.tsv"
# Nov 21 2026 9:55 PM ET: optional trailing "-" accepted. discover_expand._slug cut slugs after
# stripping, so folders like T-10781-...-wave-4-10-2- failed fullmatch, were silently counted as
# "unmanaged", and headless idled while the guard counted them eligible. Folders are never renamed.
TASK_NAME = re.compile(r"(T-[0-9]{3,})-[a-z0-9]+(?:-[a-z0-9]+)*-?")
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
# Nov 29 2026: swap filled to 7 GB (342 MB free) while memory_pressure -Q still
# printed ~64% free — the same pattern as the Nov 28 watchdog panic. Hold new
# launches when swap free is under ~1 GB. Pressure level is recorded too
# (0 normal, 1 warn, 2 urgent, 3 critical); a missing reading does not block
# the swap-free floor.
SWAP_FREE_HOLD_MB = 1024.0
PRESSURE_NORMAL = 0
PRESSURE_WARN = 1
PRESSURE_URGENT = 2
PRESSURE_CRITICAL = 3
# Dec 1 2026: macOS really reports 1 normal, 2 warn, 4 critical for this sysctl.
PRESSURE_ELEVATED = 2
SWAP_FREE_HARD_MB = 512.0       # under this, always hold (no trust in the next swap chunk)
# t2012u (Dec 3 2026): 20 GiB pinned the headless cap at 0-1 all morning with 67% RAM free and kernel
# pressure normal, because the Mini sits at 17-18 GiB free. macOS swapfiles grow in 1 GiB chunks, so
# 14 GiB still leaves 4 GiB of swap growth above the 10 GiB launch floor (MIN_FREE_GIB) that stops launches.
SWAP_GROW_MIN_DISK_GIB = float(os.environ.get("AQ_SWAP_GROW_MIN_DISK_GIB", "14.0"))  # swapfiles can only grow with disk headroom
SWAP_USED_HARD_MB = 12288.0     # half of the 24 GB Mini: treat as real exhaustion
SWAP_SOFT_CAP = 8               # chunk-boundary cap (same as CAP_STRAINED)
MEM_STRAIN_PCT = 15.0
MEM_HEALTHY_PCT = 25.0
LOAD_STRAIN_RATIO = 1.5
LOAD_HEALTHY_RATIO = 0.8
BP_CAP_DEFAULT = 4
BP_CAP_STRAINED = 1
CLOUD_CAP_DEFAULT = 6
CAPACITY_STATE = STATE / "capacity.state"
HEADLESS_LANES = {b"headless", b"headless\n", b"gemini", b"gemini\n", b"claude", b"claude\n"}  # gemini / claude: own runners, not Codex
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


def policy_launch_block(directory, task_id):
    """Rodney t1392u: launch eligibility goes through the one shared policy entry point (tools/policy.py):
    pause flags, HOLD, and the 10 GB disk floor. A policy error never stops dispatch (fail open here;
    every sender behind the job still checks policy itself).
    """
    try:
        code_tools = str(Path(__file__).resolve().parent / "tools")
        if code_tools not in sys.path:
            sys.path.insert(0, code_tools)
        import policy
        d = policy.check({
            "kind": "launch",
            "queue": str(QUEUE),
            "task_dir": str(directory),
            "caller": "dispatch_pass",
        })
        if d.allowed:
            return None
        return f"policy {d.verdict}: {d.reason}"
    except Exception as error:
        log(task_id or "watchdog", "dispatch-policy-error", f"{type(error).__name__}: {error}")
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
    if not reason:
        reason = policy_launch_block(directory, task_id)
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


_PS_SNAP = {"t": -1e9, "map": {}}
_PS_SNAP_TTL = 3.0  # seconds; Dec 4 2026 cpu: one `ps -ax` replaces ~8,000 `ps -p` spawns per pass
_LANE_CACHE = {}
_LANE_CACHE_TTL = 30.0


def _ps_snapshot():
    """{pid: command} for every process, reused for _PS_SNAP_TTL seconds."""
    now = time.monotonic()
    if now - _PS_SNAP["t"] <= _PS_SNAP_TTL:
        return _PS_SNAP["map"]
    table = {}
    try:
        out = subprocess.check_output(["/bin/ps", "-axo", "pid=,command="], text=True,
                                      timeout=10, stderr=subprocess.DEVNULL)
        for line in out.splitlines():
            parts = line.strip().split(None, 1)
            if len(parts) == 2 and parts[0].isdigit():
                table[int(parts[0])] = parts[1].strip()
    except (OSError, subprocess.SubprocessError):
        table = {}
    _PS_SNAP["t"], _PS_SNAP["map"] = now, table
    return table


def process_args(pid):
    """Command line for a live pid, or empty if it cannot be read."""
    try:
        want = int(pid)
    except (ValueError, TypeError):
        return ""
    hit = _ps_snapshot().get(want)
    if hit:
        return hit
    try:  # not in the snapshot (born after it, or ps failed): ask for this pid directly, as before
        return subprocess.check_output(
            ["/bin/ps", "-p", str(want), "-o", "command="],
            text=True, timeout=2, stderr=subprocess.DEVNULL,
        ).strip()
    except (ValueError, OSError, subprocess.SubprocessError):
        return ""


def args_match_job(args, key="", dest=""):
    """True when ps args belong to this ticket, not a recycled PID.

    Nov 21 2026 1:20 PM ET: launched.tsv still listed 3000 historical PIDs.
    After PID reuse, live_count treated imklaunchagent, Chrome Helper, and other
    system processes as live headless jobs (24 claimed live vs cap 8, 0 real
    headless pid files).
    """
    blob = (args or "").lower()
    if not blob:
        return False
    dest = str(dest or "")
    if dest and dest.lower() in blob:
        return True
    name = Path(dest).name.lower() if dest else ""
    if name and name in blob:
        return True
    m = re.match(r"(T-[0-9]+)", str(key or ""), re.I)
    if m:
        token = m.group(1).lower()
        if re.search(re.escape(token) + r"(?![0-9])", blob):
            return True
    return False


def pid_is_job(pid, key="", dest=""):
    return alive(str(pid)) and args_match_job(process_args(pid), key=key, dest=dest)


def job_lane(directory):
    try:
        return Path(directory).joinpath("LANE").read_text().strip().lower() or "headless"
    except OSError:
        return "headless"


def ledger_lane(directory):
    """job_lane with a short cache: live_count walks the whole ledger 60+ times per pass."""
    key = str(directory)
    now = time.monotonic()
    hit = _LANE_CACHE.get(key)
    if hit is not None and now - hit[0] <= _LANE_CACHE_TTL:
        return hit[1]
    lane = job_lane(directory)
    _LANE_CACHE[key] = (now, lane)
    return lane


def gemini_cap():
    try:
        digits = "".join(ch for ch in (QUEUE / "GEMINI_CAP").read_text().splitlines()[0] if ch.isdigit())
        return int(digits) if digits else 3
    except (OSError, IndexError, ValueError):
        return 3


def claude_cap():
    """Single source of truth: tools/claude_machine_guard.effective_cap (default 3, 2 when strained)."""
    try:
        tools_dir = str(QUEUE / "tools")
        if tools_dir not in sys.path:
            sys.path.insert(0, tools_dir)
        import claude_machine_guard as _cmg
        return int(_cmg.effective_cap(QUEUE))
    except Exception:
        return 3


LINEAR_POST_RE = re.compile(
    r"(post(ing)? (a |the )?(comment|update) (to|on) linear|"
    r"linear comment|save_comment|create (a |an )?(new )?linear issue|"
    r"open (a |an )?linear issue|post to linear|"
    r"comment on (an? )?(existing )?linear)",
    re.I,
)


def _task_purpose_text(text):
    """Inspect the ticket purpose only: drop Rules/addendum boilerplate and negated phrases."""
    for marker in ("\n## Rules", "\n## Claude window addendum", "\n## Claude batch-1 addendum"):
        idx = text.find(marker)
        if idx >= 0:
            text = text[:idx]
    kept = []
    for sent in re.split(r"(?<=[.!\n])\s+", text):
        if re.search(r"\b(do not|don't|never|no)\b.{0,60}\b(linear|merge|send|share)\b", sent, re.I):
            continue
        kept.append(sent)
    return " ".join(kept)


def is_linear_post(directory):
    """True when the ticket is asking a runner to post to Linear.

    Ignores standing-rules boilerplate and negated lines such as 'Do not use Linear'.
    Linear work is not routed to Claude; the Task Board is the source of truth.
    """
    path = Path(directory)
    name = path.name.lower()
    if any(token in name for token in ("-linear-comment", "-linear-post", "-linear-issue", "linear-comment")):
        return True
    try:
        text = (path / "TASK.md").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    return bool(LINEAR_POST_RE.search(_task_purpose_text(text)))



# Names that must not be auto-moved onto Claude when Codex is exhausted.
# Mirrors tools/claude_window_supervisor.SKIP_NAME (apply, outreach, protected merges).
CODEX_TO_CLAUDE_SKIP_RE = re.compile(
    r"(?i)(-apply-|easy-apply|outreach-send|ada-outreach|"
    r"phantom-audio-lab|safe-ios|safeapi|"
    r"linear-comment|linear-post|linear-issue|"
    r"handoff-instinct|handoff-dots|hardship-)"
)


def _learned_route(key, entry):
    """t1809u Reflexion: before attempt 1, prefer the lane that demonstrably verifies this kind of task.

    Only headless <-> claude (interchangeable runners); never screen, browser, cloud, handoffs, Linear posts or
    protected merges (claude_fallback_ok), never a ticket pinned with LANE_PIN or CLAUDE_ONLY, never a retry
    (attempts.py owns retries and returns to LANE.original on failure). Sparse or pre-fix data never routes."""
    try:
        if (entry / "LANE.original").exists() or (entry / "LANE_PIN").exists() or (entry / "CLAUDE_ONLY").exists():
            return None
        if (entry / "attempts.json").exists() or firstline(entry / "ATTEMPT") not in ("", "1"):
            return None
        lane = job_lane(entry)
        if lane not in ("headless", "claude"):
            return None
        if lane == "headless" and not claude_fallback_ok(entry):
            return None
        sys.path.insert(0, str(QUEUE / "tools"))
        import postmortem as _pm
        r = _pm.route_lane(entry, lane, queue=QUEUE, mode="initial")
        if not r or r.get("lane") == lane:
            return None
        if r["lane"] == "claude" and not (QUEUE / "claude.sh").is_file():
            return None
        (entry / "LANE.original").write_text(lane + "\n", encoding="utf-8")
        (entry / "LANE").write_text(r["lane"] + "\n", encoding="utf-8")
        (entry / "LEARNED_ROUTE.md").write_text(
            f"Initial lane {lane} -> {r['lane']} by dispatch_pass.py learned routing (Reflexion t1809u).\n"
            f"Why: {r['why']}\nIf this lane fails, attempts.py returns the retry to LANE.original={lane}.\n", encoding="utf-8")
        log(key, "dispatch-learned-route", f"{entry.name}: {lane} -> {r['lane']} ({r['why']})"[:300])
        try:
            _pm.bump_metric("learned_routes", key=f"{entry.name}", detail=f"{lane}->{r['lane']}", queue=QUEUE)
        except Exception:  # noqa: BLE001
            pass
        return r
    except Exception as error:  # noqa: BLE001 - routing advice never blocks a launch
        log(key, "dispatch-learned-route-error", f"{type(error).__name__}: {error}"[:200])
        return None


def claude_fallback_ok(entry):
    """True when a Codex-held headless ticket may run on claude.sh instead.

    Inverse of the t1444u Claude-to-Codex reroute. Never used for screen/browser
    lanes (those stay on the Mini Codex path), send/apply handoffs, Linear posts,
    or protected-merge tickets (Phantom Audio Lab, Safe, SafeAPI).
    """
    path = Path(entry)
    if is_linear_post(path):
        return False
    if CODEX_TO_CLAUDE_SKIP_RE.search(path.name):
        return False
    if (path / "HOLD").exists():
        return False
    return True



def claude_machine_blocked(entry=None):
    """True when tools/claude_machine_guard.py would defer this ticket.

    t1579u: call this BEFORE launch()/claim so a load deferral never creates a
    claimed marker or an attempt. Research/writing/docs use the light load line.
    """
    try:
        tools_dir = str(QUEUE / "tools")
        if tools_dir not in sys.path:
            sys.path.insert(0, tools_dir)
        import claude_machine_guard as _cmg
        code, why = _cmg.evaluate(QUEUE, task=Path(entry) if entry is not None else None)
        return (code != 0), (why or "claude machine guard")
    except Exception as error:
        log("watchdog", "dispatch-claude-guard-error", f"{type(error).__name__}: {error}")
        # Fail closed: a guard error must not claim a ticket that would then defer and burn.
        return True, f"claude machine guard error: {type(error).__name__}: {error}"


def claude_quota_blocked(entry=None):
    """True when tools/claude_quota.py says a weekly or 5-hour gate is in effect."""
    if (QUEUE / "state" / "CLAUDE_AUTH_MISSING").exists():
        return True, "Claude Code is not signed in (state/CLAUDE_AUTH_MISSING)"
    if claude_quota is None:
        return False, ""
    try:
        blocked_now, _reset, reason = claude_quota.is_blocked(QUEUE, Path(entry) if entry is not None else None)
        return bool(blocked_now), reason or "claude quota exhausted"
    except Exception as error:
        log("watchdog", "dispatch-claude-quota-error", f"{type(error).__name__}: {error}")
        return False, ""


def gemini_quota_blocked():
    """True when tools/gemini_quota.py says the individual agy quota is exhausted."""
    if (QUEUE / "state" / "AGY_AUTH_EXPIRED").exists():
        return True, "Antigravity sign-in expired (state/AGY_AUTH_EXPIRED); agy would open an OAuth window"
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
            if pid_is_job(pid, key=path.stem, dest=path.stem):
                pids.add(pid)
    for row in ledger:
        if len(row) >= 4 and alive(str(row[3])) and ledger_lane(row[1]) == "gemini" and pid_is_job(row[3], key=row[0], dest=row[1]):
            pids.add(row[3])
    return len(pids)


def live_count(ledger, report_stale=False, lane="headless"):
    pid_root = QUEUE / {"cloud": "cloud", "gemini": "gemini", "claude": "claude"}.get(lane, "headless")
    pids = set()
    if pid_root.is_dir():
        for path in pid_root.glob("*.pid"):
            try:
                pid = (path.read_text().strip().splitlines() or [""])[0].strip()
            except FileNotFoundError:
                continue
            if not pid:  # Dec 5 2026 01:08 ET: an empty pid file (runner mid-write) crashed the whole pass
                continue
            stem = path.stem
            key_m = TASK_NAME.fullmatch(stem) or re.match(r"(T-[0-9]+)", stem)
            key = key_m.group(1) if key_m else stem
            if pid_is_job(pid, key=key, dest=stem):
                pids.add(pid)
            elif report_stale:
                if not alive(pid):
                    log(path.stem, "dispatch-stale-pid", path.name)
                else:
                    log(path.stem, "dispatch-stale-pid-reused", f"{path.name} pid={pid} not this job")
                # Nov 19 2026 8 PM ET: quarantine (never delete) a dead pid file older than 10 minutes,
                # so a stale T-773-style file stops being logged every pass.
                # Nov 21 1:20 PM ET: also quarantine a live PID that is not this job (reuse).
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
    # Only count a ledger PID that still belongs to this ticket. A reused PID of
    # an unrelated process must not consume a cap slot (Nov 21 1:20 PM ET).
    ledger_pids = set()
    for row in ledger:
        if len(row) < 4:
            continue
        if not alive(str(row[3])):  # cheap kill(0) first: most ledger pids are long dead
            continue
        if ledger_lane(row[1]) != lane:
            continue
        if pid_is_job(row[3], key=row[0], dest=row[1]):
            ledger_pids.add(row[3])
    return len(pids | ledger_pids)


def regular(path):
    return path.is_file() and not path.is_symlink()


def scheduled_for(directory, now=None):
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
    current = dt.datetime.now() if now is None else now
    return m[1] if target > current else None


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


NOINDEX_ROOT = HOME / "agent-work.noindex"


def _claim_move(source, dest):
    """Move source to dest. Dec 4 2026 cpu: when state/NOINDEX_TICKETS exists, the folder really lives in
    ~/agent-work.noindex/ (Spotlight skips *.noindex) and dest becomes a symlink to it. Off by default:
    tools/disk_cleanup.py, disk_hygiene.py, never_index.py and attempts.py refuse symlinked job dirs,
    so cleanup would silently skip every new ticket until they are made symlink aware."""
    if not (QUEUE / "state" / "NOINDEX_TICKETS").is_file() or Path(dest).parent != HOME:
        rename_exclusive(source, dest)
        return
    NOINDEX_ROOT.mkdir(exist_ok=True)
    real = NOINDEX_ROOT / Path(dest).name
    rename_exclusive(source, real)
    try:
        os.symlink(real, dest)
    except OSError:
        rename_exclusive(real, source)  # put it back; nothing is lost and the caller retains its marker
        raise


def launch(key, source, dest, ledger, runner="headless.sh"):
    # Calibrate staged estimates once before launch so capacity readers see the learned value.
    estimate_hook = QUEUE / "tools" / "estimate_review.py"
    if estimate_hook.is_file() and (source / "ESTIMATE_MIN").is_file() and not (source / "ESTIMATE_CALIBRATED").is_file():
        try:
            subprocess.run(["/usr/bin/python3", str(estimate_hook), "--calibrate-folder", str(source)],
                           env=ENV, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, timeout=20, check=False)
        except (OSError, subprocess.SubprocessError) as error:
            log(key, "estimate-calibration-error", f"{type(error).__name__}: {error}")
    marker = CLAIMED / key
    if marker.exists() or any(row[0] == key for row in ledger if row):
        log(key, "duplicate-refused", source.name)
        return False
    if not (QUEUE / runner).is_file():
        # t1392u: one missing or broken agent wrapper must not burn tickets; other lanes keep launching.
        log(key, "dispatch-runner-missing", f"{runner} not found; ticket left in ready/")
        return False
    if not allowed(key, source):
        return False
    try:
        marker.mkdir()
    except FileExistsError:
        log(key, "duplicate-refused", source.name)
        return False
    try:
        _claim_move(source, dest)
    except OSError as error:
        log(key, "dispatch-claim-failed", f"{source.name}, errno={error.errno}; marker retained")
        return False
    log(key, "dispatch-claimed", dest)
    try:  # t1807u Reflexion: retrieve relevant lessons into TASK.md before the actor runs (never blocks a launch)
        tools_dir = str(QUEUE / "tools")
        if tools_dir not in sys.path:
            sys.path.insert(0, tools_dir)
        import postmortem as _pm
        _hits = _pm.preaction(dest, queue=QUEUE)
        if _hits:
            log(key, "dispatch-lessons-retrieved", ",".join(str(h.get("id")) for h in _hits))
    except Exception as error:  # noqa: BLE001
        log(key, "dispatch-lessons-error", f"{type(error).__name__}: {error}")
    try:  # Agent OS defaults (Rodney, Dec 2 2026, permanent): every dispatched agent inherits ambitious output and
        # aggressive 24/7 operation from code; writes AGENT_OS_DEFAULTS.md into the task folder, never overwrites or deletes.
        tools_dir = str(QUEUE / "tools")
        if tools_dir not in sys.path:
            sys.path.insert(0, tools_dir)
        import agent_os_defaults as _aod
        if _aod.inherit(dest, QUEUE):
            log(key, "dispatch-os-defaults", f"{dest.name} {_aod.VERSION}")
    except Exception as error:  # noqa: BLE001  never blocks a launch
        log(key, "dispatch-os-defaults-error", f"{type(error).__name__}: {error}")
    try:  # control_guard (t1098u lesson): hash verifier-controlled files at claim time
        import control_guard as _cg
        _cg.record(marker, dest)
    except Exception:  # noqa: BLE001
        pass
    if not allowed(key, dest):
        log(key, "dispatch-claim-held", "cutoff or pause changed after claim; review manually")
        return False
    launched = stamp()
    try:
        tools_dir = str(QUEUE / "tools")
        if tools_dir not in sys.path:
            sys.path.insert(0, tools_dir)
        import lane_lock
        runner_lane = Path(runner).stem
        if not lane_lock.acquire(QUEUE, dest.name, runner_lane, dest):
            log(key, "dispatch-lane-locked", f"{dest.name} already held by another lane")
            return False
    except Exception as error:  # noqa: BLE001
        log(key, "dispatch-lane-lock-error", f"{type(error).__name__}: {error}")
    # Detached session survives launchd's cleanup of the watchdog process group.
    child = subprocess.Popen(
        ["/bin/bash", "-c", 'read -r gate && [[ "$gate" == launch ]] && exec /usr/bin/nohup /bin/bash "$@" </dev/null',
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


def gate_verdict(key, directory, result, verdict, output):
    """Nov 22 2026 (t1140u): the VERIFY.sh templates exit 0 for BLOCKED and FAILED results and accept
    empty output. verify_gate decides what the result is worth for its work type. Never raises."""
    try:
        status = firstline(result).removeprefix("STATUS: ") if result.is_file() else "MISSING"
        final, gate = verify_gate.final_verdict(status, verdict, directory)
        if final != verdict:
            output += f"\nverify_gate: {verdict} -> {final} ({gate['work_type']}): " + "; ".join(gate["failures"] + gate["notes"])[:400]
            log(key, "verify-gate-override", f"{verdict}->{final} status={status} type={gate['work_type']}")
        if final == "FAIL" and gate.get("no_retry"):
            # External actions (applications, sends, listings) are never auto-retried: a retry could duplicate them.
            (directory / "NO_RETRY").write_text(f"verify_gate: {'; '.join(gate['failures'])[:300]}\n")
        return final, output, gate
    except Exception as error:
        log(key, "verify-gate-error", f"{type(error).__name__}: {error}")
        return verdict, output, None



def proof_gate_verdict(key, directory, verdict, output):
    """rules/PROOF_OF_WORK_RULE.md. A PASS only stands when the type-specific smoke test passes
    (deploy URL serves the app, PR CI green, booking id found, permalink exists, file has its section,
    migration counts match, unknown types carry an explicit proof field). Evidence is stored in the ticket
    (PROOF_EVIDENCE.json) and on its delegation log row. In enforce mode a failed or missing proof becomes
    FAIL with RESULT.md rewritten to STATUS: FAILED, so attempts.py records RUN_FAILED and self_recovery
    picks it up. Never raises. Returns (verdict, output)."""
    try:
        g = proof_of_work.dispatch_gate(directory, verdict, queue=QUEUE)
        ev = g.get("evidence")
        if ev is None:
            return verdict, output
        did = ""
        if ev.get("ok"):
            log(key, "proof-gate-pass", ev.get("evidence_line", "")[:300])
            did = proof_of_work.update_delegation_row(directory, True, "", queue=QUEUE)
        elif g["proof_failed"]:
            log(key, "proof-gate-fail", f"{verdict}->FAIL type={ev.get('type')} {g['reason'][:300]}")
            output += f"\nproof_gate: PASS -> FAIL ({ev.get('type')}): {g['reason'][:400]}"
            if g.get("no_retry"):
                (directory / "NO_RETRY").write_text(f"proof_gate: {g['reason'][:300]}\n")
            proof_of_work.apply_failure(directory, g["reason"])
            did = proof_of_work.update_delegation_row(directory, False, g["reason"], queue=QUEUE)
        else:
            log(key, "proof-gate-warn", f"not enforced type={ev.get('type')} {g['reason'][:300]}")
            output += f"\nproof_gate: WARN not enforced ({ev.get('type')}): {g['reason'][:300]}"
        if did:
            log(key, "proof-gate-delegation-row", did)
        return g["verdict"], output
    except Exception as error:
        log(key, "proof-gate-error", f"{type(error).__name__}: {error}")
        return verdict, output


def fresh_deferral(directory, launched):
    """t1553u: text of DEFERRED.md when it was written during this launch, else empty.

    claude.sh exits 75 after a cutoff or machine-guard deferral and writes DEFERRED.md without
    RESULT.md. finish() used to record that as MISSING/FAIL and burn an attempt. Three load
    deferrals then became NEEDS_ATTENTION (58716, 58831).
    """
    path = Path(directory) / "DEFERRED.md"
    try:
        if path.is_file() and path.stat().st_mtime >= dt.datetime.fromisoformat(str(launched)).timestamp() - 1:
            return path.read_text(errors="replace").strip()
    except (OSError, ValueError, TypeError):
        return ""
    return ""


def finish(key, directory, launched, result, method, seconds, verdict, output):
    marker = CLAIMED / key
    marker.mkdir(exist_ok=True)
    receipt = marker / "verified.md"
    gate = None
    if verify_gate is not None and not receipt.exists() and not key.endswith("-verify"):
        verdict, output, gate = gate_verdict(key, directory, result, verdict, output)
    if proof_of_work is not None and not receipt.exists() and not key.endswith("-verify"):
        verdict, output = proof_gate_verdict(key, directory, verdict, output)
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
    defer_why = fresh_deferral(directory, launched)
    if defer_why and status.upper() in ("", "MISSING"):
        status = "DEFERRED"
        verdict = "DEFERRED"
        if not (output or "").strip():
            output = defer_why
    append(OUTCOMES, [key, launched, finished, status, method, seconds, verdict])
    # Estimate learning (T-994841232299592121514963): capture every terminal verified outcome.
    estimate_hook = QUEUE / "tools" / "estimate_review.py"
    if estimate_hook.is_file() and not key.endswith("-verify") and verdict in ("PASS", "FAIL", "BLOCKED", "EMPTY", "DEFERRED"):
        try:
            subprocess.run(["/usr/bin/python3", str(estimate_hook), "--record", "--folder", str(directory),
                            "--key", key, "--started", launched, "--finished", finished,
                            "--status", status, "--agent-model", method, "--why", output or ""],
                           env=ENV, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, timeout=20, check=False)
        except (OSError, subprocess.SubprocessError) as error:
            log(key, "estimate-review-error", f"{type(error).__name__}: {error}")
    log(key, "dispatch-verified", f"status={status} method={method} seconds={seconds} verdict={verdict}")
    if verify_gate is not None and not key.endswith("-verify"):
        try:
            verify_gate.record(QUEUE, key, directory, finished, gate=gate, launched=launched, verdict=verdict)
        except Exception as error:
            log(key, "verify-gate-record-error", f"{type(error).__name__}: {error}")
    # t1725u: post-verify auto-advance. Reads docs/shared-memory/objectives.json
    # and stages the next eligible step. Does not edit verify_gate. A SUCCESS
    # result followed by a verify FAIL in <= 0.08 s is a gate contract bug
    # (Mini Ops, Nov 29): do not auto-advance.
    if not key.endswith("-verify"):
        try:
            import specialist_objectives as _so
            _so.after_verify(QUEUE, directory, status=status, verdict=verdict, seconds=seconds, key=key)
        except Exception as error:
            log(key, "specialist-objectives-error", f"{type(error).__name__}: {error}")
    # Disk hygiene completion hook (Rodney t1394u, PM-005): drop rebuildable output (node_modules,
    # .next, dist next to a manifest, caches) as soon as the job is verified, and record the job's
    # size against its disk budget. Runs detached so a slow du never holds the dispatcher.
    disk_hook = QUEUE / "tools" / "disk_hygiene.py"
    if disk_hook.is_file() and not key.endswith("-verify"):
        try:
            subprocess.Popen(
                ["/usr/bin/python3", str(disk_hook), "reap-job", str(directory), "--key", key],
                env=ENV, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, start_new_session=True,
            )
        except OSError as error:
            log(key, "disk-hygiene-hook-error", f"{type(error).__name__}: {error}")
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
    if codex_quota is not None:
        try:
            hit = False
            if verdict != "PASS":
                hit, reset_at = codex_quota.record_from_dir(QUEUE, directory)
            if hit:
                log(key, "codex-quota-detected", f"usage limit; Codex launches paused until {reset_at}")
                (directory / "INFRA_FAIL").write_text(f"codex quota {stamp()}\n")
                # t1397u: a runner that exits on the Codex usage limit did no failed work. Append a
                # correcting outcome (latest row wins) so checkers report DEFERRED, never FAIL.
                append(OUTCOMES, [key, launched, stamp(), "DEFERRED_QUOTA", method, seconds, "DEFERRED"])
            elif hasattr(codex_quota, "probe_finished_clean") and codex_quota.probe_finished_clean(QUEUE, key):
                # COS-30 Nov 22 2026: the single probe ran without the limit; reopen all Codex lanes.
                log(key, "codex-quota-cleared", "probe finished without a usage-limit error; Codex lanes reopened")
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
            elif not hit and lane_breaker.prestart_exit(directory, lane, status, launched):
                # T-15407: claude.sh died before its first step. No work was done; requeue as INFRA_FAIL.
                why = lane_breaker.prestart_exit(directory, lane, status, launched)
                (directory / "INFRA_FAIL").write_text(f"runner prestart exit {stamp()}: {why}\n")
                log(key, "dispatch-runner-prestart-exit", why)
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
    for sub in ("headless", "cloud", "claude", "gemini"):
        registered = QUEUE / sub / (directory.name + ".pid")
        try:
            if alive(registered.read_text().strip()):
                return True
        except FileNotFoundError:
            continue
    return False


def _reused_id_key(key, entry, ledger):
    """t2012u (Dec 3 2026): T-13019 (Burien), T-18356 (IACET), T-1483 and T-12791 were staged Dec 1 as new
    tickets that reused IDs an older, finished ticket had already launched under. The ledger check refused
    them every pass (213 duplicate-refused each by 8 AM Dec 3), so approved work never ran. A key whose
    ledger rows all belong to a different folder name is a new ticket, so it gets its own key T-N.nK.
    A relaunch of the same folder is still refused as a duplicate."""
    def folders(k):
        return [Path(r[1]).name for r in ledger if r and r[0] == k and len(r) > 1]
    own = folders(key)
    if not own and not (CLAIMED / key).exists():
        return key
    if entry.name in own:
        return key
    if not own:  # claimed marker without a ledger row: leave the existing refusal in place
        return key
    for n in range(2, 50):
        k = f"{key}.n{n}"
        fk = folders(k)
        if entry.name in fk:
            return k
        if not fk and not (CLAIMED / k).exists():
            log(key, "dispatch-id-reuse", f"{entry.name} reuses {key} of {own[-1]}; launch key {k}")
            return k
    return key


def _yield_launch_key(key, entry):
    """Unique launch key after a mid-job yield, without incrementing ATTEMPT."""
    if desktop_guard is not None:
        try:
            return desktop_guard.launch_key_with_yield(key, entry)
        except Exception:
            pass
    path = Path(entry) / "YIELD_COUNT"
    try:
        n = int(path.read_text(encoding="utf-8").strip().split()[0])
    except (OSError, ValueError, IndexError):
        return key
    return f"{key}.y{n}" if n > 0 else key


def park_yielded(key, directory, launched):
    """Park a mid-job yield back in ready/ without failing or burning an attempt.

    Writes an outcomes row of YIELDED (not FAIL) so verify stops revisiting the
    old launch key, then moves the folder to ready/ for the next idle window.
    ATTEMPT is left unchanged. The next launch uses key.yN.
    """
    directory = Path(directory)
    seconds = 0
    try:
        if launched:
            seconds = max(0, round(time.time() - dt.datetime.fromisoformat(launched).timestamp(), 3))
    except (ValueError, TypeError):
        seconds = 0
    try:
        append(OUTCOMES, [key, launched, stamp(), "YIELDED", "desktop_yield", seconds, "YIELD"])
    except OSError as error:
        log(key, "dispatch-error", f"outcomes yield: {error}")
        return False
    log(key, "dispatch-yielded", "user input mid-job; parked for next idle window")
    dest = READY / directory.name
    try:
        if directory.resolve() == dest.resolve():
            return True
    except OSError:
        pass
    if dest.exists():
        log(key, "dispatch-yield-park-skipped", f"{dest} already exists")
        return True
    try:
        os.rename(directory, dest)
    except OSError as error:
        log(key, "dispatch-yield-park-failed", str(error))
    return True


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
        # Mid-job yield: the runner stopped input because Rodney came back.
        # Do not treat a missing RESULT.md as FAIL, and do not increment ATTEMPT.
        if (directory / "YIELD.md").is_file() and not result.is_file() and not has_receipt:
            if park_yielded(key, directory, launched):
                completed.add(key)
            continue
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


# COS-271 (Dec 4 2026): macOS load average counts threads blocked in IO (Spotlight, FileProvider, Photos analysis),
# so load alone read 30 to 70 while the CPU was 40% idle and collapsed the cap to 1 to 4 with RAM free. A load-only
# strain reading now needs the CPU to be actually busy (idle under IDLE_OVERRIDE_MIN_IDLE_PCT) or load above
# IDLE_OVERRIDE_MAX_LOAD_RATIO x cores. Memory strain is never overridden. AQ_IDLE_OVERRIDE=0 restores load-only.
IDLE_OVERRIDE = os.environ.get("AQ_IDLE_OVERRIDE", "1") != "0"
IDLE_OVERRIDE_MIN_IDLE_PCT = float(os.environ.get("AQ_IDLE_OVERRIDE_MIN_IDLE_PCT", "30"))
IDLE_OVERRIDE_MAX_LOAD_RATIO = float(os.environ.get("AQ_IDLE_OVERRIDE_MAX_LOAD_RATIO", "6.0"))


def cpu_idle_pct():
    """Instantaneous CPU idle % from the second top sample (the first is since boot). None if unreadable."""
    try:
        result = subprocess.run(["/usr/bin/top", "-l", "2", "-s", "1", "-n", "0"], capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.SubprocessError):
        return None
    hits = re.findall(r"CPU usage:.*?([0-9.]+)% idle", result.stdout or "")
    return float(hits[-1]) if hits else None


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


def swap_free_mb():
    out = _cmd(["/usr/sbin/sysctl", "vm.swapusage"])
    match = re.search(r"free = (\d+(?:\.\d+)?)M", out)
    return float(match[1]) if match else None


def memory_pressure_level():
    """xnu kern.memorystatus_vm_pressure_level: 0 normal, 1 warn, 2 urgent, 3 critical."""
    out = _cmd(["/usr/sbin/sysctl", "-n", "kern.memorystatus_vm_pressure_level"]).strip()
    try:
        return int(out)
    except (TypeError, ValueError):
        return None


def swap_pressure_hold(swap_free, pressure_level, floor_mb=SWAP_FREE_HOLD_MB, warn_level=PRESSURE_WARN,
                       mem_free=None, swap_used=None, disk_free_gib=None):
    """Hold new launches when swap is nearly exhausted.

    Primary trigger is swap free under ~1 GB (the Nov 28 panic pattern). memory_pressure -Q can
    still report a high free percentage in that state, so a normal-looking percentage alone never
    overrides the floor.

    Dec 1 2026 (CoS, MO swap-pressure fix): macOS adds and drops 1 GB swapfiles on demand, so
    vm.swapusage free sits under 1 GB at every chunk boundary while RAM is plentiful (9:22-9:30 PM
    ET: 666-720 MB free, 48-58% RAM free, kernel level 1) and pinned the headless cap to 1. Under
    the floor we now still hold when ANY of these is true:
      - kernel pressure (kern.memorystatus_vm_pressure_level; macOS 1 normal, 2 warn, 4 critical)
        is elevated (>= PRESSURE_ELEVATED) or unknown
      - free RAM is unknown or below MEM_HEALTHY_PCT
      - swap cannot grow: disk free unknown or below SWAP_GROW_MIN_DISK_GIB, or swap used at or
        above SWAP_USED_HARD_MB
      - swap free is below SWAP_FREE_HARD_MB (too close to the edge to trust a new chunk)
    Otherwise it is a chunk boundary: not a hold (decide_cap applies the softer swap-soft cap).
    Callers that pass only (swap_free, pressure) keep the old always-hold-under-floor behavior.
    """
    if swap_free is None:
        return False
    if swap_free >= floor_mb:
        return False
    if swap_free < SWAP_FREE_HARD_MB:
        return True
    if pressure_level is None or pressure_level >= PRESSURE_ELEVATED:
        return True
    if mem_free is None or mem_free < MEM_HEALTHY_PCT:
        return True
    if disk_free_gib is None or disk_free_gib < SWAP_GROW_MIN_DISK_GIB:
        return True
    if swap_used is not None and swap_used >= SWAP_USED_HARD_MB:
        return True
    return False


def swap_chunk_boundary(swap_free, floor_mb=SWAP_FREE_HOLD_MB):
    """Swap free under the floor without a hold (see swap_pressure_hold)."""
    return swap_free is not None and swap_free < floor_mb


def disk_free_gib():
    try:
        import shutil
        return shutil.disk_usage(str(Path.home())).free / (1024 ** 3)
    except OSError:
        return None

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


def cloud_admit(occupied, cap):
    """Cloud reservation decision (advisor S2): admit only while occupied slots (live + in flight
    this pass) are below the effective cap. Returns (admitted, occupied)."""
    return int(occupied) < int(cap), int(occupied)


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
        f"SWAP_FREE_MB={metrics.get('swap_free_mb', '')}\n"
        f"PRESSURE_LEVEL={metrics.get('pressure_level', '')}\n"
        f"UPDATED={dt.datetime.now().astimezone().strftime('%Y-%m-%d %H:%M:%S ET')}\n"
    )
    CAPACITY_STATE.parent.mkdir(parents=True, exist_ok=True)
    temporary = CAPACITY_STATE.with_name(".capacity.state.tmp")
    temporary.write_text(body)
    temporary.replace(CAPACITY_STATE)


def post_clear_ramp_cap(cap, queue, now=None, window_sec=30 * 60, ramp_cap=3):
    """t1150u: for 30 minutes after CODEX_QUOTA.txt.cleared, hold the headless cap at 3 so the
    first wave does not refill all 20 slots (COS-30 lesson)."""
    cleared = Path(queue) / "CODEX_QUOTA.txt.cleared"
    try:
        if not cleared.is_file():
            return cap, False
        if "NO_RAMP=1" in cleared.read_text(encoding="utf-8", errors="replace"):
            return cap, False
        stamp = now if now is not None else time.time()
        age = stamp - cleared.stat().st_mtime
        # t1151u: step up instead of jumping from 3 to 20 at minute 30: 3, then 5, then 8 until 2 h.
        for limit, step_cap in ((window_sec, ramp_cap), (2 * window_sec, 5), (4 * window_sec, 8)):
            if age < limit:
                return min(cap, step_cap), True
    except OSError:
        return cap, False
    return cap, False



STRAIN_EXIT_NORMAL_SEC = int(os.environ.get("AQ_STRAIN_EXIT_NORMAL_SEC", "900"))
STRAIN_BAND_FILE = QUEUE / "state" / "headless-strain-band.json"


def normal_band_age(raw_state, now=None, path=None):
    """t1915u: seconds the raw (pre-hysteresis) headless state has stayed in the normal band without a strained
    sample. Daytime load on the Mini sits at 10-13 on 12 cores (Rodney's desktop apps), which is never "healthy"
    (< 9.6), so the Nov 29 hysteresis pinned the cap at strained all day. Persisted as JSON (overwritten, never
    deleted)."""
    path = Path(path) if path is not None else STRAIN_BAND_FILE
    stamp = time.time() if now is None else float(now)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    since = data.get("normal_since")
    if raw_state == "normal":
        if not since:
            since = stamp
    else:
        since = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"normal_since": since, "raw_state": raw_state, "at": stamp}), encoding="utf-8")
    except OSError:
        pass
    return 0.0 if not since else max(0.0, stamp - float(since))


def apply_cap_hysteresis(computed_cap, computed_state, prev_cap=None, prev_state=None,
                         strained_cap=CAP_STRAINED, normal_age_sec=0.0):
    """Do not raise off the strained cap on a single unstrained (normal-band) sample.

    Nov 29 2026: decide_cap used instant 1-minute load. When load briefly dipped
    under 1.5x cores but stayed in the normal band (for example 17.8 on 12 cores
    at 09:45 ET), cap jumped 8 -> 16, a burst launched, then cap dropped back
    to 8 with 12+ jobs still running. Stay at CAP_STRAINED until the host is
    healthy (load < 0.8x cores and memory is healthy), not merely unstrained.
    Drops from 16/20 down to 8 still happen immediately when strained.
    """
    try:
        computed_cap = int(computed_cap)
    except (TypeError, ValueError):
        return computed_cap, computed_state
    try:
        prev = int(prev_cap)
    except (TypeError, ValueError):
        prev = 0
    prev_state = (prev_state or "").strip()
    was_strained = prev > 0 and prev <= int(strained_cap) and prev_state.startswith("strained")
    sustained_normal = computed_state == "normal" and float(normal_age_sec or 0) >= STRAIN_EXIT_NORMAL_SEC
    if was_strained and computed_cap > int(strained_cap) and computed_state != "healthy" and not sustained_normal:
        return int(strained_cap), "strained"
    return computed_cap, computed_state


def _previous_headless_cap_state():
    cap, state = None, ""
    try:
        for line in CAPACITY_STATE.read_text().splitlines():
            if line.startswith("HEADLESS_CAP="):
                try:
                    cap = int(line.split("=", 1)[1].strip())
                except ValueError:
                    cap = None
            elif line.startswith("HEADLESS_STATE="):
                state = line.split("=", 1)[1].strip()
    except OSError:
        return None, ""
    return cap, state


def decide_cap():
    mem = mem_free_pct()
    swap = swap_used_mb()
    swap_free = swap_free_mb()
    pressure = memory_pressure_level()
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
    idle_override = False
    if (IDLE_OVERRIDE and headless_strained and load1 is not None and cores
            and not (mem is not None and mem < MEM_STRAIN_PCT)
            and load1 <= IDLE_OVERRIDE_MAX_LOAD_RATIO * cores):
        _idle = cpu_idle_pct()
        if _idle is not None and _idle >= IDLE_OVERRIDE_MIN_IDLE_PCT:
            headless_strained = False
            idle_override = True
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

    prev_cap, prev_state = _previous_headless_cap_state()
    try:
        _normal_age = normal_band_age(state)
    except Exception:  # noqa: BLE001
        _normal_age = 0.0
    cap, state = apply_cap_hysteresis(cap, state, prev_cap, prev_state, normal_age_sec=_normal_age)
    if idle_override:
        state = f"{state}+idle-ok"

    # Swap-free floor: hold new launches immediately (after hysteresis so a
    # brief healthy sample cannot raise the cap, and so this drop is not
    # delayed). Does not kill running jobs.
    swap_hold = swap_pressure_hold(swap_free, pressure, mem_free=mem, swap_used=swap, disk_free_gib=disk_free_gib())
    swap_soft = (not swap_hold) and swap_chunk_boundary(swap_free)
    if swap_soft and cap > SWAP_SOFT_CAP:
        cap = SWAP_SOFT_CAP
    if swap_soft:
        state = f"{state}+swap-soft"
    if swap_hold:
        cap, state = 0, "swap-pressure"

    cap, ramped = post_clear_ramp_cap(cap, QUEUE)
    if ramped:
        state = f"{state}+codex-ramp"
    if swap_hold:
        cap, state = 0, "swap-pressure"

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
        # Nov 23 2026 (t1163u): unused tabs must be cleaned up, not used to
        # block work. Reap idle/duplicate tabs first, then re-check.
        relieved = chrome_reaper.relieve_if_heavy(QUEUE)
        chrome = (relieved or {}).get("metrics") or chrome_reaper.snapshot_metrics(QUEUE) or {}
    except Exception:
        chrome = {}
    chrome_heavy = bool(chrome.get("heavy"))
    if chrome_heavy:
        bp_cap, bp_state = 0, "chrome-heavy"
    elif swap_hold:
        bp_cap, bp_state = 0, "swap-pressure"
    elif browser_strained:
        bp_cap, bp_state = min(BP_CAP_STRAINED, bp_configured), "strained"
    else:
        bp_cap, bp_state = bp_configured, "normal"

    # Growth-based early disk throttle: scale caps as free space falls from the
    # target buffer toward the 10 GiB floor. Hard stop at the floor stays in
    # ensure_disk_headroom. A failure here must never block dispatch.
    disk_meta = {}
    try:
        import disk_guard
        try:
            disk_guard.sample_df(note="dispatch")
        except Exception:
            pass
        cap, bp_cap, disk_meta = disk_guard.apply_disk_throttle(cap, bp_cap)
        if disk_meta.get("throttled"):
            state = f"{state}+disk"
        if disk_meta.get("bp_throttled") and bp_state != "chrome-heavy":
            bp_state = f"{bp_state}+disk"
    except Exception:
        disk_meta = {}

    return cap, {
        "load": load1,
        "cores": cores,
        "mem_free": mem,
        "swap_mb": swap,
        "swap_free_mb": swap_free,
        "swap_delta_mb": delta,
        "pressure_level": pressure,
        "swap_hold": swap_hold,
        "state": state,
        "bp_cap": bp_cap,
        "bp_state": bp_state,
        "bp_configured": bp_configured,
        "ceiling": ceiling,
        "chrome_tabs": chrome.get("tabs"),
        "chrome_rss_mb": chrome.get("rss_mb"),
        "chrome_heavy": chrome_heavy,
        "chrome_renderers": chrome.get("renderers"),
        "disk_free_gib": disk_meta.get("free_gib"),
        "disk_target_gib": disk_meta.get("target_gib"),
        "disk_cap_factor": disk_meta.get("factor"),
    }



MIN_FREE_GIB = 10.0  # Raised from 5.0 on Nov 20 10:50 AM ET; keep in sync with tools/disk_guard.py
LAUNCH_DEFER_GIB = 10.5  # Defer new launches a margin above the hard floor; do not change MIN_FREE_GIB
PRUNE_BELOW_GIB = 15.0
CACHE_CLEAN_GAP_SEC = 180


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


def _disk_defer_threshold():
    try:
        import disk_guard
        return float(getattr(disk_guard, "LAUNCH_DEFER_GIB", LAUNCH_DEFER_GIB))
    except Exception:
        return LAUNCH_DEFER_GIB


def _run_cache_cleanup(free_gib):
    """Rate-limited cache-only cleanup when we are in the launch-defer margin."""
    stamp_path = STATE / "disk-cache-cleanup.stamp"
    try:
        last = float(stamp_path.read_text().strip())
    except (OSError, ValueError):
        last = 0.0
    if time.time() - last < CACHE_CLEAN_GAP_SEC:
        return
    try:
        import disk_cleanup
        disk_cleanup.run(dry_run=False, cache_only=True)
        stamp_path.parent.mkdir(parents=True, exist_ok=True)
        stamp_path.write_text(f"{time.time():.0f}\n")
        log("watchdog", "dispatch-disk-cache-cleanup", f"free_gib={free_gib:.2f}")
    except Exception as error:
        log("watchdog", "dispatch-disk-cache-cleanup-error", f"{type(error).__name__}: {error}")


def ensure_disk_headroom():
    free_gib, floor = _disk_free_and_floor()
    defer = _disk_defer_threshold()
    if free_gib < PRUNE_BELOW_GIB:
        removed = prune_finished_worktrees()
        if removed:
            free_gib, floor = _disk_free_and_floor()
            log("watchdog", "dispatch-disk-pruned", f"removed={removed} free_gib={free_gib:.2f}")
    if free_gib < defer:
        _run_cache_cleanup(free_gib)
        free_gib, floor = _disk_free_and_floor()
    if free_gib < defer:
        if free_gib < floor:
            log("watchdog", "dispatch-low-disk", f"free_gib={free_gib:.2f} below {floor:.1f} GiB; deferring new launches")
            try:
                import disk_guard
                disk_guard.mark_low(free_gib)
            except Exception as error:
                log("watchdog", "dispatch-disk-alert-error", f"{type(error).__name__}: {error}")
        else:
            log("watchdog", "dispatch-launch-deferred", f"free_gib={free_gib:.2f} below {defer:.1f} GiB defer margin (floor {floor:.1f})")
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


def _run_outcome_engine():
    """t1102u: learn from results, stage deduped follow-ups (throttled inside). Never breaks dispatch."""
    try:
        import outcome_engine
        outcome_engine.after_pass(QUEUE, log=log)
    except Exception as error:
        log("watchdog", "outcome-engine-error", f"{type(error).__name__}: {error}")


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


DEP_BUDGET_S = float(os.environ.get("AQ_DEP_BUDGET_S", "45"))


def _budgeted(name, fn, seconds=None):
    """Rodney t1392u: a side dependency (Slack, Google Sheets, reporting, needs-Rodney staging) gets a time
    budget, so a hang or crash never blocks launching unrelated work. fn runs in a daemon thread; on a timeout
    or error the pass logs it and moves on. Health goes to state/dep-health.tsv; the local ledgers stay
    authoritative and the dependency retries on the next pass."""
    import threading
    seconds = DEP_BUDGET_S if seconds is None else float(seconds)
    box = {}

    def _run():
        try:
            box["result"] = fn()
        except BaseException as error:  # noqa: BLE001
            box["error"] = f"{type(error).__name__}: {error}"

    worker = threading.Thread(target=_run, name=f"dep-{name}", daemon=True)
    worker.start()
    worker.join(seconds)
    if worker.is_alive():
        status = "timeout"
        log("watchdog", "dependency-timeout", f"{name} exceeded {seconds:.0f}s; dispatch continued without it")
    elif "error" in box:
        status = "error"
        log("watchdog", "dependency-error", f"{name}: {box['error'][:200]}")
    else:
        status = "ok"
    try:
        (QUEUE / "state").mkdir(exist_ok=True)
        append(QUEUE / "state" / "dep-health.tsv", [stamp(), name, status])
    except OSError:
        pass
    return box.get("result")


def _needs_rodney_pass():
    try:
        import needs_rodney_guard
        needs_rodney_guard.guard_pass(QUEUE, stage=True, dry_run=False)
    except Exception as error:
        log("watchdog", "needs-rodney-gate-error", f"{type(error).__name__}: {error}")



def _record_phase(phases, name, t0):
    dur = round(time.perf_counter() - t0, 3)
    phases[name] = dur
    try:
        log("watchdog", "dispatch-phase", f"{name}={dur:.3f}s")
    except Exception:
        pass
    try:
        path = QUEUE / "state" / "dispatch-phases.tsv"
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            fh.write(f"{stamp()}\t{name}\t{dur:.3f}\n")
    except OSError:
        pass
    return dur


def _dispatch_phase(phases, name, fn):
    t0 = time.perf_counter()
    try:
        return fn()
    finally:
        dur = round(time.perf_counter() - t0, 3)
        phases[name] = dur
        try:
            log("watchdog", "dispatch-phase", f"{name}={dur:.3f}s")
        except Exception:
            pass
        try:
            path = QUEUE / "state" / "dispatch-phases.tsv"
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as fh:
                fh.write(f"{stamp()}\t{name}\t{dur:.3f}\n")
        except OSError:
            pass


def dwyw_fast():
    """t1634u: Do What You Want app tickets (DWYW_UI, local engine) are claimed within seconds of Send instead of
    waiting for the full pass (80 to 140 s, then up to 60 s for the next interval: 2m38s to 3m42s measured).
    Same gates as the full pass for these tickets: DISPATCH_ON/PAUSED/MEETING_PAUSE/CUTOFF, HOLD, NOT_BEFORE,
    RESULT.md, lint, screen-lane APPROVED, duplicate refusal, desktop guard DWYW grace, screen cap and the
    3-waiting limit. The claim itself is the same launch() (marker mkdir + atomic rename), so a full pass and
    this fast path can never both start one ticket. Hosted-engine tickets are left to the full pass (Codex budget)."""
    reason = blocked()
    if reason or meeting_screen_hold():
        return 0
    ledger = rows(LEDGER)
    screen_cap = screen_configured_cap()
    screen_live = screen_lock_live()
    screen_waiting = screen_waiting_live()
    picks = []
    for entry in READY.iterdir():
        try:
            if not entry.is_dir() or not (entry / "DWYW_UI").is_file():
                continue
            if (entry / "RESULT.md").is_file() or (entry / "HOLD").exists():
                continue
            engine = (entry / "ENGINE").read_text(errors="replace").strip() if (entry / "ENGINE").is_file() else "local"
            if engine != "local":
                continue
            match = TASK_NAME.fullmatch(entry.name)
            if not match:
                continue
            key = match[1]
            if task_attempts is not None:
                key = task_attempts.attempt_key(key, entry)
            key = _yield_launch_key(key, entry)
            if (CLAIMED / key).exists() or any(row and row[0] == key for row in ledger):
                continue
            if scheduled_for(entry) is not None:
                continue
            if stage_lint.lint(entry, QUEUE):
                continue  # the full pass reports and parks lint failures
            approved = approval_time(entry, match[1], SCREEN_LANES)
            if approved is None:
                continue
            picks.append((approved, entry.stat().st_mtime_ns, key, entry))
        except OSError:
            continue
    launched = 0
    for _, _, key, entry in sorted(picks, key=lambda c: (c[0], c[1], c[2])):
        if desktop_holds_screen() and not _dwyw_app_grace_ok(entry):
            log(key, "dispatch-waiting", f"{entry.name}: desktop busy (user active or screen locked) [dwyw-fast]")
            continue
        if screen_live + screen_waiting >= screen_cap + 1 or screen_waiting >= SCREEN_WAITING_MAX:
            log(key, "dispatch-waiting", f"{entry.name}: screen cap {screen_cap} (running={screen_live} waiting={screen_waiting}) [dwyw-fast]")
            continue
        try:
            if launch(key, entry, HOME / entry.name, ledger, runner="screen.sh"):
                screen_waiting += 1
                launched += 1
                log(key, "dispatch-dwyw-fast", f"{entry.name}: claimed by the DWYW fast path")
        except (OSError, subprocess.SubprocessError) as error:
            log(key, "dispatch-error", f"{type(error).__name__}: {error}")
    return launched


LOCAL_CAP_FILE = QUEUE / "LOCAL_CAP"
LOCAL_STEPUP_MIN_FREE_GIB = 50.0
LOCAL_STEPUP_MAX_LOAD = 12.0


def local_cap_gate(cap, metrics):
    """Rodney Dec 4 2026 8:56 PM ET via Chief of Staff: cloud and external lanes get the volume, the Mini stays
    small. LOCAL_CAP (file, default off when missing) is the most local jobs that run at once across headless,
    browser-parallel and screen (3). It lifts, and the load-aware cap above applies unchanged, only while free disk
    is over LOCAL_STEPUP_MIN_FREE_GIB AND load1 is under LOCAL_STEPUP_MAX_LOAD. Headless gets what browser-parallel
    and screen are not using (at least 1), browser-parallel is held to 1, so Priority 1 apply tickets (ranked first
    by _dispatch_rank) take the slots. Cloud, claude and gemini are never touched. Never raises."""
    try:
        text = LOCAL_CAP_FILE.read_text().split()
        ceiling = int(text[0]) if text else 0
    except (OSError, ValueError, IndexError):
        return cap, metrics
    if ceiling <= 0:
        return cap, metrics
    try:
        free = metrics.get("disk_free_gib")
        if free is None:
            free = disk_free_gib()
        load = metrics.get("load")
        stepped_up = free is not None and load is not None and free > LOCAL_STEPUP_MIN_FREE_GIB and load < LOCAL_STEPUP_MAX_LOAD
        other = bp_live_count() + screen_lock_live()
        if stepped_up:
            new_cap = cap
        else:
            new_cap = min(cap, max(1, ceiling - other))
            metrics = dict(metrics)
            metrics["bp_cap"] = min(int(metrics.get("bp_cap") or 0), 1)
        metrics = dict(metrics)
        metrics["local_cap"] = {"ceiling": ceiling, "stepped_up": stepped_up, "free_gib": None if free is None else round(free, 1),
                                "load1": load, "other_live": other}
        log("watchdog", "dispatch-local-cap",
            f"ceiling={ceiling} stepped_up={stepped_up} headless_cap {cap}->{new_cap} other_live={other} "
            f"free_gib={'na' if free is None else round(free, 1)} (need >{LOCAL_STEPUP_MIN_FREE_GIB:g}) "
            f"load1={'na' if load is None else round(load, 1)} (need <{LOCAL_STEPUP_MAX_LOAD:g})")
        return new_cap, metrics
    except Exception as error:  # noqa: BLE001
        log("watchdog", "dispatch-local-cap-error", f"{type(error).__name__}: {error}")
        return cap, metrics


def dispatch():
    phases = {}
    # needs_rodney_guard posts to Slack and queues Sheet rows: budgeted so neither can hold launches.
    _dispatch_phase(phases, "needs-rodney-guard", lambda: _budgeted("needs-rodney-guard", _needs_rodney_pass))
    # Compute the cap once so PAUSED, low-disk, and the launch path all hand the
    # guard the same effective cap this pass uses.
    cap, metrics = _dispatch_phase(phases, "effective_cap", effective_headless_cap)
    cap, metrics = local_cap_gate(cap, metrics)
    if meeting_screen_hold():
        _mcap = meeting_headless_cap(cap)
        if _mcap != cap:
            log("watchdog", "dispatch-meeting-cap", f"screen-only meeting hold: headless cap {cap} -> {_mcap}; claude/cloud unchanged")
            cap = _mcap
    ledger = _dispatch_phase(phases, "ledger", lambda: rows(LEDGER))
    # Dec 5 2026 (Rodney t2328u): free headless slots held by session-batch members that can never run
    # (20 of them held all 20 slots 03:40-08:50 ET with zero Codex processes). Never kills, never deletes.
    def _orphan_guard():
        try:
            import batch_orphan_guard as _bog
            for _o in _bog.orphans(QUEUE):
                _bog.release(_o, QUEUE)
                log("watchdog", "dispatch-orphan-member-released", f"pid={_o['pid']} {_o['bid']}: {_o['why']}")
        except Exception as error:  # noqa: BLE001
            log("watchdog", "dispatch-orphan-guard-error", f"{type(error).__name__}: {error}")
    _dispatch_phase(phases, "orphan_guard", _orphan_guard)
    guard_kw, metrics, cloud_cap, live, cloud_live = _dispatch_phase(
        phases, "guard_caps", lambda: _guard_caps(cap, metrics, ledger)
    )
    reason = blocked()
    if reason:
        log("watchdog", "dispatch-deferred", reason)
        # PAUSED / MEETING_PAUSE: the guard may still stage or rebalance, but it never launches
        # and never removes pause flags.
        if reason == "PAUSED" or (QUEUE / "PAUSED").exists() or (QUEUE / "MEETING_PAUSE").exists():
            _dispatch_phase(phases, "headless_guard", lambda: _run_headless_guard(**guard_kw))
        try:
            log("watchdog", "dispatch-phases",
                " ".join(f"{k}={v:.3f}s" for k, v in phases.items()) + f" total={sum(phases.values()):.3f}s")
        except Exception:
            pass
        return
    if not _dispatch_phase(phases, "disk", ensure_disk_headroom):
        # Still run the guard: it does not launch, and a low-disk defer must not
        # leave the headless ready pile unattended.
        _dispatch_phase(phases, "headless_guard", lambda: _run_headless_guard(**guard_kw))
        try:
            log("watchdog", "dispatch-phases",
                " ".join(f"{k}={v:.3f}s" for k, v in phases.items()) + f" total={sum(phases.values()):.3f}s")
        except Exception:
            pass
        return
    live = _dispatch_phase(phases, "live_count", lambda: live_count(ledger, report_stale=True, lane="headless"))
    # refresh live after stale reporting; cap stays the one computed above
    guard_kw["live"] = live
    def fmt(value, digits=None):
        if value is None:
            return "na"
        return f"{value:.{digits}f}" if digits is not None else str(value)
    def _eligible_ready_count():
        return sum(
            1 for entry in READY.iterdir()
            if entry.is_dir() and not (entry / "RESULT.md").is_file()
            and firstline(entry / "LANE").lower() not in ("screen", "browser-parallel")
            and scheduled_for(entry) is None
            and approval_time(entry, (TASK_NAME.fullmatch(entry.name)[1] if TASK_NAME.fullmatch(entry.name) else "")) is not None
        )
    eligible_ready = _dispatch_phase(phases, "eligible_ready", _eligible_ready_count)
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
    # Reuse live/cloud_live from this pass. A second pair of live_count walks
    # was adding 1-6s to every dispatch (Nov 27 2026).
    guard_kw["cap"] = cap
    guard_kw["live"] = live
    guard_kw["cloud_cap"] = cloud_cap
    guard_kw["cloud_live"] = cloud_live
    _dispatch_phase(phases, "headless_guard", lambda: _run_headless_guard(**guard_kw))
    try:
        append_load_csv(metrics, live, cap)
    except OSError as error:
        log("watchdog", "dispatch-error", f"load.csv: {error}")
    try:
        write_capacity_state(cap, metrics)
    except OSError as error:
        log("watchdog", "dispatch-error", f"capacity.state: {error}")
    _t_collect = time.perf_counter()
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
            if entry.name.startswith("T-"):
                # A T- folder the dispatcher cannot parse must be loud, not a silent "unmanaged" count.
                log("watchdog", "dispatch-unparsed-task-folder", entry.name)
            continue
        if key and task_attempts is not None:
            key = task_attempts.attempt_key(key, entry)  # T-123.a2 for a fresh attempt 2
        if key:
            key = _yield_launch_key(key, entry)
        if key:
            key = _reused_id_key(key, entry, ledger)
        if key and ((CLAIMED / key).exists() or any(row[0] == key for row in ledger if row)):
            log(key, "duplicate-refused", entry.name)
        elif (sched := scheduled_for(entry)) is not None and sched != "invalid":
            pass
        elif OUTREACH_RE.search(entry.name) and (a11y_why := _a11y_outreach_paused(QUEUE)):
            try:
                (entry / "HOLD").write_text(a11y_why + "\n", encoding="utf-8")
                log(key or "watchdog", "dispatch-a11y-paused-held", f"{entry.name}: {a11y_why}")
            except OSError:
                pass
        elif OUTREACH_RE.search(entry.name) and schedule_closed_outreach(entry):
            pass
        else:
            lint_issues = stage_lint.lint(entry, QUEUE)
            # t1921u (Dec 2 2026, permanent): a consequential change without Rodney's explicit approval is
            # held in place (HOLD + CONSEQUENTIAL_HOLD.md + state/consequential-holds.tsv), never launched,
            # never parked as broken and never deleted. Unrelated tickets keep flowing.
            if any(str(i).startswith("CONSEQUENTIAL_HOLD") for i in lint_issues):
                try:
                    import consequential_gate as _cg
                    _cg.write_hold(entry, _cg.check(entry), QUEUE, move_to_held=False)
                    log(key or "watchdog", "dispatch-consequential-held",
                        f"{entry.name}: {'; '.join(i for i in lint_issues if str(i).startswith('CONSEQUENTIAL_HOLD'))[:240]}")
                except Exception as error:  # noqa: BLE001
                    log(key or "watchdog", "dispatch-consequential-error", f"{type(error).__name__}: {error}")
                continue
            # t1592u: reroute GUI/browser tickets off headless-family lanes, then
            # park tickets that still cannot launch so they stop blocking ready/.
            if lint_issues:
                try:
                    import loop_hygiene as _lh
                    rerouted = _lh.reroute_misrouted(entry)
                    if rerouted:
                        log(key or "watchdog", "dispatch-lane-reroute",
                            f"{entry.name}: {rerouted[0]} -> {rerouted[1]}")
                        lint_issues = stage_lint.lint(entry, QUEUE)
                except Exception as error:  # noqa: BLE001
                    log(key or "watchdog", "dispatch-reroute-error", f"{type(error).__name__}: {error}")
            if lint_issues:
                parked = None
                try:
                    import loop_hygiene as _lh
                    if _lh.is_blocked_unlaunchable(lint_issues):
                        parked = _lh.park_blocked(QUEUE, entry, lint_issues)
                except Exception as error:  # noqa: BLE001
                    log(key or "watchdog", "dispatch-park-error", f"{type(error).__name__}: {error}")
                if parked:
                    log(key or "watchdog", "dispatch-parked",
                        f"{entry.name}: {'; '.join(lint_issues)[:240]}")
                    continue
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
    _record_phase(phases, "collect_candidates", _t_collect)
    # Give completed tasks a verification slot ahead of newly queued tasks.
    # Script checks run after launches so their timeout cannot hold an open slot.
    _t_launch = time.perf_counter()
    launched_this = []
    in_flight = {"headless": 0, "cloud": 0, "gemini": 0, "claude": 0, "screen": 0, "browser-parallel": 0}
    def track_launch(key, *args, **kwargs):
        ok = launch(key, *args, **kwargs)
        if ok:
            launched_this.append(key)
            runner = str(kwargs.get("runner") or "headless.sh")
            lane = Path(runner).stem
            if lane in in_flight:
                in_flight[lane] += 1
            else:
                in_flight["headless"] += 1
        return ok
    def used(lane):
        return live_count(ledger, lane=lane) + in_flight.get(lane, 0)
    budget = verify(ledger, cap, launch_only=True, cap=cap)
    codex_blocked, codex_why = codex_quota_blocked()
    codex_deferred = 0
    # COS-30 Nov 22 2026: after a usage-limit pause ends, launch ONE Codex probe, not the whole
    # held batch (each 30-minute wave burned 10 to 12 attempts into the same limit).
    codex_probe = {"armed": False}
    if not codex_blocked and codex_quota is not None and hasattr(codex_quota, "launch_allowance"):
        try:
            allowed, probe_why = codex_quota.launch_allowance(QUEUE)
            if allowed == 0:
                codex_blocked, codex_why = True, probe_why
            elif allowed == 1:
                codex_probe["armed"] = True
                log("watchdog", "dispatch-codex-probe-armed", probe_why)
        except Exception as error:
            log("watchdog", "dispatch-codex-quota-error", f"{type(error).__name__}: {error}")
    _plain_track_launch = track_launch
    def track_launch(key, *args, **kwargs):
        nonlocal codex_blocked, codex_why
        if str(kwargs.get("runner") or "headless.sh") in CODEX_FREE_RUNNERS:
            return _plain_track_launch(key, *args, **kwargs)  # COS-42: no AI, never held by Codex quota
        if codex_blocked and uses_codex_budget(kwargs.get("runner")):
            return False
        if uses_codex_budget(kwargs.get("runner")) and value_dispatch is not None and args:
            try:  # Nov 26 2026 review: templates capped at 15% of Codex launches while the weekly window is > 70%
                t_blocked, t_why = value_dispatch.template_blocked(QUEUE, args[0])
            except Exception:
                t_blocked, t_why = False, ""
            if t_blocked:
                log(key, "dispatch-template-capped", f"{Path(args[0]).name}: {t_why}")
                return False
        if uses_codex_budget(kwargs.get("runner")) and codex_quota is not None and hasattr(codex_quota, "budget_allows"):
            try:  # t1151u: daily Codex budget, economic tiers first
                rank = _value_rank(args[0]) if args else 2
                try:  # t1157u: gate on the TIER (A/B/C/D), not the EV-adjusted sort key; a tier-B job at 1.485 was held as if tier C
                    rank = int(value_tier.base_rank(args[0])) if (args and value_tier is not None) else rank
                except Exception:
                    pass
                try:  # t1166u: economic tickets may use real flat-rate quota past the self-imposed budget
                    econ = bool(args and value_tier is not None and value_tier.is_economic(args[0]))
                except Exception:
                    econ = False
                b_ok, b_why = codex_quota.budget_allows(QUEUE, rank, economic=econ, entry=(args[0] if args else None))
                if not b_ok:
                    log(key, "dispatch-codex-budget-skip", b_why)
                    return False
            except Exception as error:
                log("watchdog", "dispatch-codex-budget-error", f"{type(error).__name__}: {error}")
                rank = 2
        ok = _plain_track_launch(key, *args, **kwargs)
        if ok and uses_codex_budget(kwargs.get("runner")) and value_dispatch is not None and args:
            try:
                value_dispatch.record_launch(QUEUE, key, args[0])
            except Exception:
                pass
        if ok and uses_codex_budget(kwargs.get("runner")) and codex_quota is not None and hasattr(codex_quota, "record_launch"):
            try:
                # t1166u: record the same integer tier the gate used (was the EV-adjusted float sort key)
                _econ = None
                try:  # t1169u: record the allocation class so the per-class hourly rate is exact
                    _econ = bool(args and value_tier is not None and value_tier.is_economic(args[0]))
                except Exception:
                    _econ = None
                codex_quota.record_launch(QUEUE, key, int(value_tier.base_rank(args[0])) if (args and value_tier is not None) else 2,
                                          economic=_econ)
            except Exception:
                pass
        if ok and codex_probe["armed"] and uses_codex_budget(kwargs.get("runner")):
            codex_probe["armed"] = False
            codex_quota.mark_probe(QUEUE, key)
            codex_blocked, codex_why = True, f"codex probe {key} in flight"
            log(key, "dispatch-codex-probe-launched", "one Codex probe after the usage-limit pause; other Codex tasks held")
        return ok
    # Session batching (Rodney, voice, Dec 4 2026 7:32 PM ET; tools/session_batch.py): group similar ready headless
    # tickets (same project/repo and model) so one Codex session handles 2 to 4 of them. Each ticket keeps its own
    # claim, ledger row, VERIFY.sh and result. Any error here just leaves plain per-ticket launches.
    _session_batch = None
    try:
        tools_dir = str(QUEUE / "tools")
        if tools_dir not in sys.path:
            sys.path.insert(0, tools_dir)
        import session_batch as _session_batch
        _session_batch.plan(QUEUE, [c[3] for c in sorted(candidates, key=lambda c: (_dispatch_rank(c[3]), c[0], c[1], c[2]))], log=log)
    except Exception as error:  # noqa: BLE001
        log("watchdog", "session-batch-plan-error", f"{type(error).__name__}: {error}")
    # Value tier first (A live interest > B conversion > C discovery > D maintenance), then approval time.
    for _, _, key, entry in sorted(candidates, key=lambda c: (_dispatch_rank(c[3]), c[0], c[1], c[2])):
        # A same-goal Gemini ticket may have been renamed to superseded/ earlier
        # in this pass. The path in this already-built list is then gone, and
        # job_lane would default it to headless and launch it by mistake.
        if not entry.is_dir():
            continue
        # COS-42 (Nov 22 2026): an Instinct/Dots application handoff is ordinary code (build_batch +
        # template + imsg_send). It ran on Codex, so the Codex limit stopped every batch. Run it on the
        # deterministic runner, outside the headless cap (it only sends one message).
        if HANDOFF_RE.search(entry.name) and (QUEUE / "handoff_runner.sh").is_file():
            try:
                track_launch(key, entry, HOME / entry.name, ledger, runner="handoff_runner.sh")
            except (OSError, subprocess.SubprocessError) as error:
                log(key, "dispatch-error", f"{type(error).__name__}: {error}")
            continue
        # COS-42 (Nov 22 2026): sending a finished outreach draft is mechanical. While Codex is held, run the
        # Codex-free sender (Dots writes the copy, code lints and sends through Gmail web). Otherwise Codex as before.
        if OUTREACH_RE.search(entry.name) and (QUEUE / "outreach_runner.sh").is_file():  # t1151u: always Codex-free
            try:
                track_launch(key, entry, HOME / entry.name, ledger, runner="outreach_runner.sh")
            except (OSError, subprocess.SubprocessError) as error:
                log(key, "dispatch-error", f"{type(error).__name__}: {error}")
            continue
        _learned_route(key, entry)  # t1809u: measured outcomes / proven lessons choose the initial lane
        if job_lane(entry) == "claude":
            # T-13604: Claude Max lane. Own cap and quota. Does not use Codex budget.
            # Linear work stays off this lane (Rodney 2026-11-24 20:49 ET). Board rows are the source of truth.
            if is_linear_post(entry):
                log(key, "dispatch-claude-linear-skipped",
                    f"{entry.name}: Linear posts are not routed to Claude; the Task Board is the source of truth")
                continue
            quota_hit, why = claude_quota_blocked(entry)
            if quota_hit:
                # t1444u (Nov 26 2026): 14 Claude-lane tickets sat deferred at the 5-hour stop line while 17 of 20
                # headless slots were idle. Alternative authorized path: run the same ticket on headless.sh (Codex),
                # the way Gemini-quota tickets already reroute. LANE.original keeps "claude" so a retry returns to
                # Claude (tools/attempts.py). Not when Codex is held, the headless cap is full, the ticket is marked
                # CLAUDE_ONLY, or Claude is not signed in at all.
                if (not codex_blocked and used("headless") < cap and not (entry / "CLAUDE_ONLY").exists()
                        and not os.environ.get("AQ_NO_CLAUDE_REROUTE")):
                    if not breaker_ok("codex", key):
                        continue
                    lane_path = entry / "LANE"
                    try:
                        if not (entry / "LANE.original").exists():
                            (entry / "LANE.original").write_text("claude\n", encoding="utf-8")
                        lane_path.write_text("headless\n", encoding="utf-8")
                        reroute = entry / "REROUTED.md"
                        if not reroute.exists():
                            reroute.write_text(
                                f"{why}\nRelaunched on headless.sh (Codex) by dispatch_pass.py (t1444u alternative path) "
                                "while Claude is at its stop line. LANE.original=claude.\n", encoding="utf-8")
                    except OSError as error:
                        log(key, "dispatch-error", f"claude reroute prep: {error}")
                        continue
                    started = False
                    try:
                        started = track_launch(key, entry, HOME / entry.name, ledger, runner="headless.sh")
                    except (OSError, subprocess.SubprocessError) as error:
                        log(key, "dispatch-error", f"{type(error).__name__}: {error}")
                    if started:
                        log(key, "dispatch-claude-rerouted-codex", f"{entry.name}: {why}")
                    else:
                        breaker_release("codex", key)
                        try:  # not launched (template cap, budget): put the lane back so Claude takes it after reset
                            if entry.is_dir():
                                lane_path.write_text("claude\n", encoding="utf-8")
                                (entry / "LANE.original").unlink()
                        except OSError:
                            pass
                        log(key, "dispatch-claude-quota-deferred", f"{entry.name}: {why}; Codex reroute not launched")
                    continue
                log(key, "dispatch-claude-quota-deferred", f"{entry.name}: {why}")
                continue
            cap_n = claude_cap()
            if live_count(ledger, lane="claude") + in_flight.get("claude", 0) >= cap_n:
                log(key, "dispatch-waiting", f"{entry.name}: claude cap {cap_n}")
                continue
            if not (QUEUE / "claude.sh").is_file():
                log(key, "dispatch-claude-missing", f"{entry.name}: claude.sh not installed")
                continue
            # t1579u: check the machine guard before claim so a load deferral never
            # claims the ticket or burns an attempt (510568/571/577/578 this morning).
            guard_hit, guard_why = claude_machine_blocked(entry)
            if guard_hit:
                log(key, "dispatch-claude-load-deferred", f"{entry.name}: {guard_why}")
                continue
            try:
                started = track_launch(key, entry, HOME / entry.name, ledger, runner="claude.sh")
                if started and claude_quota is not None:
                    try:
                        claude_quota.record_launch(QUEUE, key)
                    except Exception as error:
                        log(key, "dispatch-claude-record-error", f"{type(error).__name__}: {error}")
            except (OSError, subprocess.SubprocessError) as error:
                log(key, "dispatch-error", f"{type(error).__name__}: {error}")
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
                    _mark_resume(entry, codex_why)
                    continue
                if used("headless") >= cap:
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
            if gemini_live_count(ledger) + in_flight.get("gemini", 0) >= gemini_cap():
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
            # Inverse of t1444u: while Codex is exhausted, eligible product and job
            # tickets run on claude.sh (own quota) instead of waiting for the Codex reset.
            # Screen, browser-parallel and cloud keep the Codex deferral (same usage limit).
            quota_hit, why = claude_quota_blocked(entry)
            if (not quota_hit and claude_fallback_ok(entry)
                    and (QUEUE / "claude.sh").is_file()
                    and not os.environ.get("AQ_NO_CODEX_REROUTE")):
                lane_path = entry / "LANE"
                try:
                    if not (entry / "LANE.original").exists():
                        (entry / "LANE.original").write_text("headless\n", encoding="utf-8")
                    lane_path.write_text("claude\n", encoding="utf-8")
                    reroute = entry / "REROUTED.md"
                    orig = (entry / "LANE.original").read_text(encoding="utf-8", errors="replace").strip()
                    note = (
                        f"{codex_why}\nRelaunched on claude.sh by dispatch_pass.py "
                        "(Codex exhausted; alternative authorized path). "
                        f"LANE.original={orig}.\n"
                    )
                    if reroute.exists():
                        prev = reroute.read_text(encoding="utf-8", errors="replace")
                        if "Relaunched on claude.sh" not in prev:
                            reroute.write_text(prev.rstrip() + "\n" + note, encoding="utf-8")
                    else:
                        reroute.write_text(note, encoding="utf-8")
                except OSError as error:
                    log(key, "dispatch-error", f"codex reroute prep: {error}")
                    codex_deferred += 1
                    _mark_resume(entry, codex_why)
                    continue
                cap_n = claude_cap()
                if live_count(ledger, lane="claude") + in_flight.get("claude", 0) >= cap_n:
                    log(key, "dispatch-waiting", f"{entry.name}: claude cap {cap_n} (rerouted from Codex hold)")
                    continue
                guard_hit, guard_why = claude_machine_blocked(entry)
                if guard_hit:
                    log(key, "dispatch-claude-load-deferred", f"{entry.name}: {guard_why} (rerouted from Codex hold)")
                    continue
                try:
                    started = track_launch(key, entry, HOME / entry.name, ledger, runner="claude.sh")
                    if started and claude_quota is not None:
                        try:
                            claude_quota.record_launch(QUEUE, key)
                        except Exception as error:
                            log(key, "dispatch-claude-record-error", f"{type(error).__name__}: {error}")
                    if started:
                        log(key, "dispatch-codex-rerouted-claude", f"{entry.name}: {codex_why}")
                    else:
                        log(key, "dispatch-codex-reroute-not-launched",
                            f"{entry.name}: {codex_why}; lane set to claude for a later slot")
                except (OSError, subprocess.SubprocessError) as error:
                    log(key, "dispatch-error", f"{type(error).__name__}: {error}")
                continue
            codex_deferred += 1
            _mark_resume(entry, codex_why)
            continue
        small = (entry / "SMALL").exists()
        if small:
            if used("headless") >= cap + SMALL_EXTRA:
                log(key, "dispatch-waiting", f"{entry.name}: small-task cap")
                continue
        elif not budget or used("headless") >= cap:
            log(key, "dispatch-waiting", f"{entry.name}: cap or pass budget")
            continue
        if not breaker_ok("codex", key):
            continue
        try:
            _runner = "gemini.sh" if job_lane(entry) == "gemini" else "headless.sh"
            if _session_batch is not None and _runner == "headless.sh":
                _runner = _session_batch.runner_for(entry, _runner, QUEUE)  # session_batch.sh for a planned batch member
            spent = track_launch(key, entry, HOME / entry.name, ledger, runner=_runner)
            if not spent:
                breaker_release("codex", key)
            if not small:
                budget -= spent
        except (OSError, subprocess.SubprocessError) as error:
            log(key, "dispatch-error", f"{type(error).__name__}: {error}")
    for _, _, key, entry in sorted(cloud_candidates, key=lambda c: (_dispatch_rank(c[3]), c[0], c[1], c[2])):
        if codex_blocked:
            codex_deferred += 1
            _mark_resume(entry, codex_why)
            continue
        _cloud_ok, _cloud_used = cloud_admit(used("cloud"), cloud_cap)
        if not _cloud_ok:
            log(key, "dispatch-waiting", f"{entry.name}: cloud cap {cloud_cap} occupied={_cloud_used}")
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
    for _, _, key, entry in sorted(bp_candidates, key=lambda c: (_dispatch_rank(c[3]), c[0], c[1], c[2])):
        if codex_blocked:
            codex_deferred += 1
            _mark_resume(entry, codex_why)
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
    if (QUEUE / "PAUSED").exists() or (QUEUE / "MEETING_PAUSE").exists() or meeting_screen_hold():
        for _, _, key, entry in screen_candidates:
            log(key, "dispatch-waiting", f"{entry.name}: screen paused")
    elif desktop_holds_screen() and not any(_dwyw_app_grace_ok(c[3]) for c in screen_candidates):
        for _, _, key, entry in screen_candidates:
            log(key, "dispatch-waiting", f"{entry.name}: desktop busy (user active or screen locked)")
    else:
        if desktop_holds_screen():
            # t1596u: only DWYW app tickets past their short grace may take the screen now.
            keep = []
            for cand in screen_candidates:
                if _dwyw_app_grace_ok(cand[3]):
                    keep.append(cand)
                else:
                    log(cand[2], "dispatch-waiting", f"{cand[3].name}: desktop busy (user active or screen locked)")
            screen_candidates = keep
        screen_waiting = screen_waiting_live()
        for _, _, key, entry in sorted(screen_candidates, key=lambda c: (_dispatch_rank(c[3]), c[0], c[1], c[2])):
            # One running plus at most one queued behind it keeps the lane hot without
            # piling tickets (each waiting screen.sh also burns a poll loop and a slot).
            if codex_blocked:
                codex_deferred += 1
                _mark_resume(entry, codex_why)
                continue
            if screen_live + screen_waiting >= screen_cap + 1 or screen_waiting >= SCREEN_WAITING_MAX:
                log(key, "dispatch-waiting", f"{entry.name}: screen cap {screen_cap} (running={screen_live} waiting={screen_waiting})")
                continue
            # Advisor S4: probe the required browser host before claiming; a down host holds the ticket, no attempt.
            if host_probe is not None and host_probe.hold(entry, key, QUEUE, log=log):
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
    _record_phase(phases, "launch", _t_launch)
    _dispatch_phase(phases, "outcome_engine", _run_outcome_engine)
    _dispatch_phase(phases, "verify", lambda: verify(ledger, 0, cap=cap))
    # t1592u: jobs verified in this pass have freed headless slots. Fill them up
    # to the existing cap only. Never launch a screen job from this refill
    # (a DWYW or other GUI test may own the screen).
    try:
        import loop_hygiene as _lh
        live_now = live_count(ledger, lane="headless")
        room = _lh.freed_slot_count(used("headless"), cap)
        filled = 0
        if room > 0:
            for _, _, key, entry in sorted(candidates, key=lambda c: (_dispatch_rank(c[3]), c[0], c[1], c[2])):
                if filled >= room:
                    break
                if not entry.is_dir() or (entry / "RESULT.md").is_file() or (entry / "HOLD").exists():
                    continue
                if not _lh.may_refill_lane(job_lane(entry)):
                    continue
                if job_lane(entry) != "headless":
                    continue
                if used("headless") >= cap:
                    break
                if key and ((CLAIMED / key).exists()):
                    continue
                if not breaker_ok("codex", key):
                    continue
                try:
                    if track_launch(key, entry, HOME / entry.name, ledger, runner="headless.sh"):
                        filled += 1
                    else:
                        breaker_release("codex", key)
                except (OSError, subprocess.SubprocessError) as error:
                    log(key, "dispatch-error", f"{type(error).__name__}: {error}")
        log("watchdog", "dispatch-refill-after-verify",
            f"live={live_now} cap={cap} room={room} filled={filled}")
    except Exception as error:  # noqa: BLE001
        log("watchdog", "dispatch-refill-after-verify-error", f"{type(error).__name__}: {error}")
    try:
        log("watchdog", "dispatch-phases",
            " ".join(f"{k}={v:.3f}s" for k, v in phases.items()) + f" total={sum(phases.values()):.3f}s")
    except Exception:
        pass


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
    if len(sys.argv) > 2 and sys.argv[2] == "--dwyw-fast":
        # t1634u: own lock, never pass.lock, so a slow full pass cannot hold a DWYW ticket back.
        with (STATE / "dwyw-fast.lock").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise SystemExit(0)
            dwyw_fast()
        raise SystemExit(0)
    # The existing watchdog lock remains untouched. This kernel lock also
    # covers its mkdir-to-pid race and releases automatically on a crash.
    with (STATE / "pass.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            log("watchdog", "dispatch-skip", "dispatch lock held")
        else:
            if os.environ.get("AQ_PROFILE_DISPATCH") == "1":
                import cProfile, pstats
                prof_path = QUEUE / "state" / "dispatch-profile.pstats"
                cProfile.runctx("dispatch()", globals(), locals(), str(prof_path))
                stats_txt = QUEUE / "state" / "dispatch-profile.txt"
                try:
                    st = pstats.Stats(str(prof_path))
                    st.sort_stats("cumtime")
                    import io as _io
                    buf = _io.StringIO()
                    st.stream = buf
                    st.print_stats(40)
                    stats_txt.write_text(buf.getvalue())
                    log("watchdog", "dispatch-profile", f"wrote {stats_txt}")
                except Exception as error:
                    log("watchdog", "dispatch-profile-error", f"{type(error).__name__}: {error}")
            else:
                dispatch()
