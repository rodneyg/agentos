#!/usr/bin/env python3
"""Turn finished discovery output into apply-batch tickets, with no Grok in the loop.

Rodney (Nov 20 2026, t1085u): discovery, dispatch, execution and replenishment must
work together overnight. Discovery tickets (T-2159 style waves, am-discover-roles,
pipeline-ahead-jobs hunts) write TSVs of new roles. This stages every full batch of
5 not-yet-queued roles as a headless apply ticket cloned from the verified T-2413
template (same standing apply answers, same VERIFY.sh, same screen-backlog routing).

Filters (identical rules to the existing batches): url not in any prior
candidates.tsv/apply.tsv or ready/next-queue batch, company cap 2 counting the Jobs
export plus queued batches (apply_guard), apply-exclusions.txt, active-interview and
no-go companies, non-US locations. Leftovers under 5 wait for the next wave.
"""
from __future__ import annotations

import csv
import datetime as dt
import json
import os
import re
import sys
import time
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

BATCH = 5
MAX_BATCHES_PER_CALL = 6
COOLDOWN_SEC = 10 * 60
PARTIAL_AFTER_SEC = 90 * 60  # t1146u: after this long with no apply batch, stage whatever eligible roles exist
STATE_REL = "dispatch/apply-stager-state.json"
SRC_NAME = re.compile(r"(discover-roles|dedupe-discovery|job-discovery|pipeline-ahead-jobs|"
                      r"hunt-the-next-jobs|discovery-tsvs|source-roles|funding-news-careers)", re.I)
EXCLUDED = ("company-11", "company-01", "company-02", "company-03", "company-07", "company-04", "company-08", "formerco",
            "partnerco", "Person-01", "Person-02", "company-05", "company-06", "company-13", "company-14")
NONUS = re.compile(
    r"(canada|united kingdom|\buk\b|london|toronto|india|europe|emea|apac|latam|brazil|pakistan|"
    r"argentina|colombia|mexico|philippines|poland|portugal|spain|germany|ukraine|romania|serbia|"
    r"lithuania|nigeria|kenya|australia|singapore|on-?site only|hybrid)", re.I)
NONUS_MARK = re.compile(r"(\(all genders\)|\b[mwfd]\s*/\s*[mwfd]\s*/\s*[mwfdx]\b|\b(eu|europe|emea|uk|apac|latam)[- ]only\b|\bonly (in )?(the )?(eu|europe|emea|uk)\b)", re.I)

IN_PERSON = re.compile(
    r"(in[- ]person|in[- ]office|\bon-?site\b|(sf|san francisco|nyc|new york|seattle|los angeles|austin|bay area) only|"
    r"not remote|no remote|office[- ]only|must be on.?site)",
    re.I,
)
HAS_REMOTE = re.compile(r"\b(remote|work from (home|anywhere)|wfh)\b", re.I)
CONSENT_STOP = re.compile(r"consent|intro video|video intro|record a (short )?video", re.I)


def workplace_skip_reason(location: str, title: str = "") -> str:
    """Pre-stage workplace screen (PM-020): skip explicit in-person / on-site / city-only roles."""
    blob = f"{title} {location}".strip()
    if not blob:
        return ""
    if IN_PERSON.search(blob) and not HAS_REMOTE.search(blob):
        return "in-person/on-site workplace"
    return ""


DATE_COLS = ("posted", "date_posted", "posted_at", "published", "datePosted",
             "first_published", "posted_date", "published_date", "date_posted_et")


def posting_age_skip_reason(row: dict, today: dt.date | None = None, max_age_days=None) -> str:
    """Mandatory posting-age rule (PM-046). A task brief cannot waive this."""
    import apply_guard as ag
    today = today or dt.datetime.now(ag.ET).date()
    limit = ag.resolve_max_age_days(max_age_days=max_age_days, today=today)
    raw = _pick(row, *DATE_COLS)
    if not raw:
        return ""
    now = dt.datetime.combine(today, dt.time(), tzinfo=ag.ET)
    parsed = ag.parse_posting_datetime(raw, now=now)
    if parsed is None:
        return f"posting date unparseable ({raw}); mandatory age guard will not submit"
    posted = parsed.astimezone(ag.ET).date()
    age = (today - posted).days
    if age > limit:
        return f"posting is {age} days old (limit {limit})"
    return ""


def consent_blocked_urls(home: Path) -> set[str]:
    """URLs already stopped for a consent/video form so they are not restaged (PM-020)."""
    urls: set[str] = set()
    for path in (home / "handoffs" / "form-blockers.tsv", home / "form-blockers.tsv"):
        for row in _read_tsv(path):
            reason = " ".join(str(v or "") for v in row.values())
            url = _pick(row, "url", "posting", "link")
            if url and CONSENT_STOP.search(reason):
                urls.add(url)
    return urls

TITLE_BAD = re.compile(r"(intern\b|internship|new grad|junior|manager|director|head of|\bvp\b|sales|"
                       r"account exec|recruit|designer|marketing|support engineer|\bqa\b|data analyst|"
                       r"android|kotlin|hardware|firmware|embedded)", re.I)
TITLE_OK = re.compile(
    r"^(?=.*\b(engineer|developer)\b)(?=.*(ios|swift|react|expo|mobile|full.?stack|frontend|front.end|"
    r"product engineer|\bai\b|llm|applied|agent|forward deployed|typescript|node|software engineer|"
    r"backend|back.end|platform|infrastructure)).*", re.I)
TEMPLATE_GLOB = "T-2413-*"
FORM_POLICY_STEP = (
    "Before entering data or drafting form answers, read the live application instructions. "
    "If the employer prohibits AI assistance, record the role as self-service and stop on that role. "
    "Keep it out of agent application handoffs and leave any acknowledgment for the applicant."
)

TAILOR_STEP = (
    "Resume tailoring gate (Rodney, Dec 5 2026; rules/RESUME_TAILORING_RULE.md): for every role, before the posting-date gate and before any submit, run "
    "`python3 ~/agent-queue/tools/resume_tailor_gate.py ensure --company \"<Company>\" --role \"<Role>\" --url \"<posting URL>\" --lane headless`. "
    "It prints the exact tailored PDF path, or NEEDS_TAILOR. Upload exactly that file and no other resume. Then run apply_guard.py with "
    "`--resume <that PDF path> --require-resume` added to the posting-date gate command. If either step prints NEEDS_TAILOR or exits 3 with NEEDS_TAILOR, "
    "do not submit: record the role as skipped with reason NEEDS_TAILOR (it is requeued in state/needs-tailor.tsv). Tailoring only reorders and emphasizes real resume facts."
)


def _read_tsv(path: Path) -> list[dict]:
    try:
        with path.open(encoding="utf-8-sig", newline="") as fh:
            return list(csv.DictReader(fh, delimiter="\t"))
    except (OSError, csv.Error, UnicodeDecodeError):
        return []


def _pick(row: dict, *names: str) -> str:
    low = {(k or "").strip().lower(): (v or "").strip() for k, v in row.items() if k}
    for n in names:
        if low.get(n):
            return low[n]
    return ""


DISCOVERY_CACHE_REL = "state/discovery-dirs.json"


def _load_json(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data) + "\n", encoding="utf-8")
    tmp.replace(path)


def _write_state(queue: Path, st: dict) -> None:
    path = Path(queue) / STATE_REL
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(st, indent=2) + "\n")


def discovery_dirs(home: Path, cache_path: Path | None = None) -> list[Path]:
    """Successful discovery task dirs, without re-reading every leftover RESULT.md.

    Only folders whose names match SRC_NAME are considered. Unchanged dirs are
    served from an mtime-keyed cache so a normal tick does not open ~10k leftover
    RESULT.md files (Nov 27 2026, apply_stager phase ran 345s).
    """
    home = Path(home)
    if cache_path is None:
        cache_path = home / "agent-queue" / DISCOVERY_CACHE_REL
        if not (home / "agent-queue").is_dir():
            cache_path = None
    cache = _load_json(cache_path) if cache_path is not None else {}
    out: list[Path] = []
    seen: set[str] = set()
    try:
        with os.scandir(home) as it:
            for entry in it:
                try:
                    if not entry.is_dir(follow_symlinks=False):
                        continue
                    if not entry.name.startswith("T-") or not SRC_NAME.search(entry.name):
                        continue
                    path = Path(entry.path)
                    key = str(path)
                    seen.add(key)
                    mtime = entry.stat(follow_symlinks=False).st_mtime
                    prev = cache.get(key) if isinstance(cache.get(key), dict) else None
                    if prev and prev.get("mtime") == mtime:
                        if prev.get("ok"):
                            out.append(path)
                        continue
                    ok = False
                    try:
                        ok = (path / "RESULT.md").read_text(errors="replace").startswith("STATUS: SUCCESS")
                    except OSError:
                        ok = False
                    cache[key] = {"mtime": mtime, "ok": ok}
                    if ok:
                        out.append(path)
                except OSError:
                    continue
    except OSError:
        return sorted(out)
    if cache_path is not None:
        for stale in [k for k in cache if k not in seen]:
            cache.pop(stale, None)
        try:
            _write_json(cache_path, cache)
        except OSError:
            pass
    return sorted(out)


def roles_from(folder: Path) -> list[dict]:
    roles = []
    ev = folder / "evidence"
    files = list(ev.glob("*.tsv")) if ev.is_dir() else []
    for f in files:
        if re.search(r"(dedup|posting-check|screen|source-check|exclusion|failed)", f.name, re.I):
            continue
        for row in _read_tsv(f):
            url = _pick(row, "url", "posting_url", "apply_url", "job_url")
            company = _pick(row, "company", "employer")
            title = _pick(row, "title", "role", "job_title")
            if not (url.startswith("http") and company and title):
                continue
            roles.append({
                "company": company, "title": title,
                "location": _pick(row, "location", "loc"),
                "url": url, "source": _pick(row, "source", "source_url", "board") or folder.name,
                "source_task": folder.name.split("-")[0] + "-" + folder.name.split("-")[1],
            })
    return roles


def roles_from_dirs(folders: list[Path], cache_path: Path | None = None) -> list[dict]:
    """roles_from for discovery dirs, reusing cached roles when dir mtime is unchanged."""
    cache = _load_json(cache_path) if cache_path is not None else {}
    out: list[dict] = []
    changed = False
    for folder in folders:
        folder = Path(folder)
        key = str(folder)
        try:
            mtime = folder.stat().st_mtime
        except OSError:
            continue
        prev = cache.get(key) if isinstance(cache.get(key), dict) else None
        if prev and prev.get("mtime") == mtime and "roles" in prev:
            out.extend(prev["roles"] or [])
            continue
        got = roles_from(folder)
        if prev is None:
            cache[key] = {"mtime": mtime, "ok": True, "roles": got}
        else:
            prev["mtime"] = mtime
            prev["roles"] = got
        changed = True
        out.extend(got)
    if changed and cache_path is not None:
        try:
            _write_json(cache_path, cache)
        except OSError:
            pass
    return out


def _index_cache_path(home: Path, queue: Path | None = None) -> Path | None:
    try:
        import home_t_index as hti
    except ImportError:
        return None
    return hti.default_cache_path(home, queue)


def _home_index(home: Path, cache_path: Path | None = None, queue: Path | None = None):
    try:
        import home_t_index as hti
    except ImportError:
        return None
    if cache_path is None:
        cache_path = hti.default_cache_path(home, queue)
    return hti.refresh(home, cache_path)


def _home_named_files(home: Path, names: tuple[str, ...], cache_path: Path | None = None,
                      queue: Path | None = None) -> list[Path]:
    """Find named files in T-* dirs via the mtime index, not a fresh glob of leftovers."""
    idx = _home_index(home, cache_path, queue)
    if idx is not None:
        return idx.files_named(names)
    found: list[Path] = []
    name_set = set(names)
    try:
        with os.scandir(home) as it:
            for entry in it:
                try:
                    if not entry.is_dir(follow_symlinks=False) or not entry.name.startswith("T-"):
                        continue
                    for name in name_set:
                        path = Path(entry.path) / name
                        if path.is_file():
                            found.append(path)
                except OSError:
                    continue
    except OSError:
        return found
    return found


def used_urls(queue: Path, home: Path) -> tuple[set[str], dict[str, int]]:
    """URLs already in any batch, plus per-company counts in queued or run batches."""
    import apply_guard as ag
    urls: set[str] = set()
    counts: dict[str, int] = {}
    paths = list(_home_named_files(home, ("candidates.tsv", "apply.tsv"), queue=queue))
    for sub in ("ready", "next-queue"):
        paths += list((queue / sub).glob("T-*/candidates.tsv"))
    seen_pair = set()
    phone_ok = False
    try:
        import job_rules
        import phone_requeue
        phone_ok = job_rules.phone_fill_allowed()
    except Exception:  # noqa: BLE001
        phone_ok = False
    for p in paths:
        for row in _read_tsv(p):
            if phone_ok and str(row.get("status") or "").strip().lower().startswith("skip"):
                # jobbet Dec 4 2026: a role skipped only for a required phone is not used; it can be re-queued.
                if phone_requeue.classify(" ".join(str(row.get(c) or "") for c in ("reason", "status"))) == "":
                    continue
            u = _pick(row, "url")
            if u:
                urls.add(u)
            c = _pick(row, "company")
            if c and u and (c, u) not in seen_pair:
                seen_pair.add((c, u))
                for k in ag.company_keys(c):
                    counts[k] = counts.get(k, 0) + 1
                    break
    return urls, counts


def headless_apply_idle(queue: Path, home: Path) -> bool:
    """True when no apply-auto batch is queued or running (Nov 23 20:16: headless sat idle with 3 eligible roles
    because the partial-batch rule waited 90 minutes after the last batch even though nothing was running)."""
    queued = [f for sub in ("ready", "next-queue") for f in (Path(queue) / sub).glob("T-*-apply-auto-*")]
    running = []
    try:
        with os.scandir(home) as it:
            for entry in it:
                try:
                    if not entry.is_dir(follow_symlinks=False) or "apply-auto" not in entry.name:
                        continue
                    if not entry.name.startswith("T-"):
                        continue
                    if not (Path(entry.path) / "RESULT.md").exists():
                        running.append(Path(entry.path))
                except OSError:
                    continue
    except OSError:
        pass
    return not queued and not running


def batch_size_for(st: dict, when, n_good: int, lane_idle: bool = False) -> int:
    """Nov 22 2026 (t1146u): 3 eligible roles sat waiting for a batch of 5 for 6 hours (last batch 05:43), so the
    Mini submitted nothing on its own. After PARTIAL_AFTER_SEC with no apply batch, a smaller batch goes out."""
    last = float(st.get("last_epoch") or 0)
    if n_good >= 1 and (lane_idle or not last or when.timestamp() - last >= PARTIAL_AFTER_SEC):
        return max(1, min(BATCH, n_good))
    return BATCH


def eligible(roles: list[dict], queue: Path, home: Path, today: dt.date, *, self_service=None) -> list[dict]:
    import apply_guard as ag
    from apply_form_gate import SELF_SERVICE, public_form_policy_reason
    urls, counts = used_urls(queue, home)
    try:
        cap_state = ag.load_usage(path=ag.jobs_export(), queue=queue, home=home)
    except Exception:  # noqa: BLE001
        cap_state = {"usage": {}, "tokens": set(), "path": ""}
        for company, n in (counts or {}).items():
            cap_state["usage"][company] = cap_state["usage"].get(company, 0) + n
    try:
        exclusions = ag.active_exclusions(ag.EXCLUSIONS, today)
    except Exception:  # noqa: BLE001
        exclusions = {}
    consent_blocked = consent_blocked_urls(home)
    out, seen = [], set()
    for r in roles:
        u, comp = r["url"], r["company"]
        if u in urls or u in seen:
            continue
        if any(x in (comp + " " + r["title"]).lower() for x in EXCLUDED):
            continue
        try:
            import apply_prefilter as pf
            keys = ag.company_keys(pf.employer_name(comp))
        except Exception:
            keys = ag.company_keys(comp)
        if any(k in exclusions for k in keys):
            continue
        if not TITLE_OK.search(r["title"]) or TITLE_BAD.search(r["title"]) or (r["location"] and NONUS.search(r["location"])) or NONUS_MARK.search(r["title"] + " " + (r["location"] or "")):
            continue
        if workplace_skip_reason(r.get("location") or "", r.get("title") or ""):
            continue
        if u in consent_blocked:
            continue
        if posting_age_skip_reason(r, today):
            continue
        if ag.cap_reason(comp, u, cap_state):
            continue
        try:
            import apply_prefilter as pf
            if pf.held_reason(comp, {"queue": queue}):
                continue
        except Exception:
            pass
        seen.add(u)
        reason = public_form_policy_reason(u)
        if reason:
            if reason == SELF_SERVICE and self_service is not None:
                self_service.append(dict(r, disposition="self-service", reason=reason))
            continue
        ag.note_batch_item(cap_state, comp, u, r.get("title") or r.get("role") or "")
        out.append(r)
    try:
        import apply_prefilter as pf
        return pf.sort_highest_fit_first(out)
    except Exception:
        return out


def _state(queue: Path) -> dict:
    try:
        return json.loads((queue / STATE_REL).read_text())
    except (OSError, ValueError):
        return {"last_epoch": 0, "batches": []}


def _template(home: Path) -> Path | None:
    prefix = TEMPLATE_GLOB.replace("*", "")
    found = []
    try:
        with os.scandir(home) as it:
            for entry in it:
                try:
                    if entry.is_dir(follow_symlinks=False) and entry.name.startswith(prefix):
                        found.append(Path(entry.path))
                except OSError:
                    continue
    except OSError:
        return None
    found.sort()
    return found[0] if found else None


ROWS_ASSERT = re.compile(r"assert len\(rows\)\s*>=\s*5, \('rows',len\(rows\)\)")
ROWS_BY_CANDIDATES = (
    "_need=max(1,sum(1 for _ in csv.DictReader(open('candidates.tsv',encoding='utf-8-sig'),delimiter='\\t'))) "
    "if Path('candidates.tsv').exists() else 1\n"
    "assert len(rows)>=_need, ('rows',len(rows),'need',_need)"
)


def fix_verify_row_count(verify: str) -> str:
    """t1140u: the T-2413 template asserted >=5 apply.tsv rows, so T-11578 (4 candidates, Stitch Fix
    and Company-14 submitted with receipts) was marked BLOCKED. Require one row per candidate instead."""
    return ROWS_ASSERT.sub(lambda _m: ROWS_BY_CANDIDATES, verify)


# R1 (Nov 23 2026): 107 Instinct/Dots handoffs today ended "zero roles sent" because the stager counted raw
# backlog rows (len(rows) >= 3) while build_batch drops every row already sent, already in the Jobs Sheet,
# excluded, dead or low-pay. Now the stager runs build_batch's own filters as a dry-run first, backs off
# 60 minutes after an empty result, and marks backlog rows that sent.tsv shows were already handed off.
EMPTY_BACKOFF_SEC = 60 * 60
PRECHECK_MAX = 3
PRECHECK_FETCH_BUDGET = 15
PRECHECK_CACHE_REL = "state/precheck-cache.json"
PRECHECK_TTL_SEC = 30 * 60
PRECHECK_BUDGET_SEC = 15
HOOK_BUDGET_SEC = 45
FORM_POLICY_BUDGET_SEC = 15
FORM_POLICY_CACHE_REL = "state/form-policy-cache.json"
EMPTY_RESULT_RE = re.compile(r"(no eligible roles|zero roles|0 roles sent|no roles sent)", re.I)


def _precheck_input_mtimes(agent: str, queue: Path) -> dict[str, float]:
    queue = Path(queue)
    names = ["handoffs/sent.tsv"]
    if agent == "dots":
        names.append("handoffs/ashby-captcha.tsv")
    else:
        names.extend(["handoffs/instinct-apply-backlog.tsv", "handoffs/screen-apply-backlog-1120.tsv"])
    paths = [queue / n for n in names]
    verify = queue / "verify"
    if verify.is_dir():
        try:
            jobs = max(verify.glob("jobs-all-2*.csv"), key=lambda f: f.stat().st_mtime, default=None)
        except OSError:
            jobs = None
        if jobs is not None:
            paths.append(jobs)
    out: dict[str, float] = {}
    for path in paths:
        out[str(path)] = _mtime(path)
    return out


def _precheck_live(agent: str, max_roles: int, fetch_budget: int) -> int:
    """Run build_batch's real filters without side effects and return how many roles would be sent."""
    import argparse
    import build_batch as bb
    cursors = {}
    for name in ("ashby-slug-cursor", "lever-site-cursor"):
        c = bb.H / name
        cursors[c] = c.read_text() if c.exists() else None
    saved_note = bb.note_form_blockers
    bb.note_form_blockers = lambda *a, **k: None
    try:
        seen, jurls, _src = bb.jobs_seen()
        skeys, surls = bb.sent_rows()
        args = argparse.Namespace(agent=agent, task="precheck", max=max_roles, out=None, fetch_budget=fetch_budget)
        roles, _skipped = (bb.dots if agent == "dots" else bb.instinct)(args, seen, jurls, skeys, surls)
        return len(roles)
    finally:
        bb.note_form_blockers = saved_note
        for c, text in cursors.items():
            try:
                if text is None:
                    c.unlink(missing_ok=True)
                else:
                    c.write_text(text)
            except OSError:
                pass


def precheck_eligible(agent: str, max_roles: int = PRECHECK_MAX, fetch_budget: int = PRECHECK_FETCH_BUDGET,
                      queue: Path | None = None, now=None, live=None, budget_sec: float | None = None) -> int | None:
    """Return how many roles would be sent, or None if the check did not finish.

    A cached count is reused while the backlog, sent ledger, and jobs export
    mtimes are unchanged and the cache is younger than PRECHECK_TTL_SEC.
    A live check is capped so a 20s apply_guard call cannot hold a guardian
    tick for minutes. Incomplete results must not be treated as zero
    (that would wrongly start the 60-minute empty backoff).
    """
    queue = Path(queue) if queue is not None else Path.home() / "agent-queue"
    when_ts = now if isinstance(now, (int, float)) else time.time()
    inputs = _precheck_input_mtimes(agent, queue)
    cache_path = queue / PRECHECK_CACHE_REL
    cache = _load_json(cache_path)
    rec = cache.get(agent) if isinstance(cache.get(agent), dict) else None
    if (
        rec
        and rec.get("complete")
        and rec.get("inputs") == inputs
        and when_ts - float(rec.get("epoch") or 0) < PRECHECK_TTL_SEC
        and "n_ok" in rec
    ):
        return int(rec["n_ok"])
    budget = PRECHECK_BUDGET_SEC if budget_sec is None else float(budget_sec)
    runner = live or _precheck_live
    prev_mode = os.environ.get("AQ_PRECHECK")
    prev_deadline = os.environ.get("AQ_PRECHECK_DEADLINE")
    prev_timeout = os.environ.get("AQ_APPLY_GUARD_TIMEOUT")
    os.environ["AQ_PRECHECK"] = "1"
    os.environ["AQ_PRECHECK_DEADLINE"] = str(time.monotonic() + max(0.5, budget))
    os.environ["AQ_APPLY_GUARD_TIMEOUT"] = "3"
    started = time.monotonic()
    complete = True
    n_ok: int | None = None
    try:
        n_ok = runner(agent, max_roles, fetch_budget)
    finally:
        elapsed = time.monotonic() - started
        if elapsed >= budget:
            complete = False
        def _restore(key, prev):
            if prev is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = prev
        _restore("AQ_PRECHECK", prev_mode)
        _restore("AQ_PRECHECK_DEADLINE", prev_deadline)
        _restore("AQ_APPLY_GUARD_TIMEOUT", prev_timeout)
    if complete and n_ok is not None:
        cache[agent] = {"inputs": inputs, "n_ok": int(n_ok), "epoch": when_ts, "complete": True}
        try:
            _write_json(cache_path, cache)
        except OSError:
            pass
        return int(n_ok)
    return int(rec["n_ok"]) if rec and rec.get("complete") and "n_ok" in rec else None


def last_result_empty(home: Path, slug: str, when, backlog: Path | None = None,
                      queue: Path | None = None) -> bool:
    """True when the newest finished handoff of this kind ended empty less than EMPTY_BACKOFF_SEC ago
    and its backlog file has not changed since (new rows waive the backoff)."""
    pattern = f"T-*-{slug}*"
    idx = _home_index(home, queue=queue)
    if idx is not None:
        candidates = idx.dirs_matching(pattern, has_result=True)
    else:
        candidates = list(Path(home).glob(pattern))
    done = sorted((f for f in candidates if (f / "RESULT.md").exists()),
                  key=lambda f: (f / "RESULT.md").stat().st_mtime)
    if not done:
        return False
    res = done[-1] / "RESULT.md"
    if when.timestamp() - res.stat().st_mtime >= EMPTY_BACKOFF_SEC:
        return False
    if backlog is not None and _mtime(backlog) > res.stat().st_mtime:
        return False
    try:
        return bool(EMPTY_RESULT_RE.search(res.read_text(errors="replace")[:4000]))
    except OSError:
        return False


def _live_queue(queue: Path) -> bool:
    """build_batch reads the live ~/agent-queue handoffs; fixture queues skip the network precheck
    (tests patch precheck_eligible / _live_queue to exercise it)."""
    try:
        return Path(queue).resolve() == (Path.home() / "agent-queue").resolve()
    except OSError:
        return False


def _mtime(path) -> float:
    try:
        return Path(path).stat().st_mtime
    except OSError:
        return 0.0


def _empty_backoff(st: dict, key: str, when, backlog: Path | None = None) -> bool:
    """Active while now < {key}_empty_until, unless the backlog file changed after the backoff was set
    (t1166u: fresh ats-probe rows landed during a backoff and sat unsent)."""
    until = float(st.get(f"{key}_empty_until") or 0)
    if when.timestamp() >= until:
        return False
    seen = st.get(f"{key}_empty_backlog_mtime")
    if backlog is not None and seen is not None and _mtime(backlog) > float(seen):
        return False
    return True


def _set_empty_backoff(queue: Path, st: dict, key: str, when, dry_run: bool, backlog: Path | None = None) -> None:
    if dry_run:
        return
    st[f"{key}_empty_until"] = when.timestamp() + EMPTY_BACKOFF_SEC
    if backlog is not None:
        st[f"{key}_empty_backlog_mtime"] = _mtime(backlog)
    (queue / STATE_REL).parent.mkdir(parents=True, exist_ok=True)
    (queue / STATE_REL).write_text(json.dumps(st, indent=2) + "\n")


def _url_key(u: str) -> str:
    return re.sub(r"/(application|apply)$", "", (u or "").strip().rstrip("/")).lower()


def mark_sent_rows(queue: Path, dry_run: bool = False) -> dict:
    """Set status 'sent T-xxxx' on ashby-captcha.tsv pending/queued rows and instinct-apply-backlog.tsv rows
    whose URL is already in handoffs/sent.tsv. Returns {file: rows_marked}."""
    h = Path(queue) / "handoffs"
    sent = {}
    try:
        with (h / "sent.tsv").open(encoding="utf-8", errors="replace") as fh:
            for r in csv.reader(fh, delimiter="\t"):
                if len(r) >= 6 and r[0] != "sent_at" and r[5].startswith("http"):
                    sent.setdefault(_url_key(r[5]), r[1])
    except OSError:
        return {}
    # t1909u (Dec 2 2026): 200 of 260 "pending" backlog rows could never be sent (already applied per the Jobs
    # Sheet, already in sent.tsv under another URL form, or the company already has cap-many real applications),
    # yet every one counted as jobs backlog, so supply_gate kept job discovery closed ("backlog 265") while
    # build_batch found 0 eligible roles. Close rows whose block is permanent; the cap check here counts real
    # applications only (include_pending=False), so rows blocked only by other pending rows stay pending.
    applied_why = None
    try:
        import build_batch as _bb
        import apply_guard as _ag
        _seen, _jurls, _src = _bb.jobs_seen()
        _skeys, _surls = _bb.sent_rows()
        _cap = _ag.load_usage(queue=Path(queue), include_pending=False)

        def applied_why(r):
            k = (_bb.norm(r.get("company")), _bb.norm(r.get("role")))
            u = _bb.base_url(r.get("url") or "")
            if k in _seen or u in _jurls:
                return "done: already applied per Jobs Sheet (t1909u reconcile)"
            if k in _skeys or u in _surls:
                return "done: already sent in an earlier batch (t1909u reconcile)"
            why = _ag.cap_reason(r.get("company") or "", r.get("url") or "", _cap)
            return f"skip: {why} by real applications (t1909u reconcile)" if why else ""
    except Exception:  # noqa: BLE001 - never block the sent marking on the dedupe sources
        applied_why = None
    out = {}
    for name, only_status in (("ashby-captcha.tsv", ("pending", "queued")), ("instinct-apply-backlog.tsv", ("",))):
        p = h / name
        try:
            with p.open(encoding="utf-8", errors="replace", newline="") as fh:
                reader = csv.DictReader(fh, delimiter="\t")
                fields = list(reader.fieldnames or [])
                rows = list(reader)
        except (OSError, csv.Error):
            continue
        if not fields or "url" not in fields:
            continue
        if "status" not in fields:
            fields.append("status")
        n = 0
        for r in rows:
            status = str(r.get("status") or "").strip().lower()
            task = sent.get(_url_key(r.get("url") or ""))
            if task and status in only_status:
                r["status"] = f"sent {task}"
                n += 1
            elif applied_why is not None and status in only_status and (r.get("url") or "").startswith("http"):
                why = applied_why(r)
                if why:
                    r["status"] = why
                    n += 1
        out[name] = n
        if n and not dry_run:
            tmp = p.with_suffix(p.suffix + ".tmp")
            with tmp.open("w", encoding="utf-8", newline="") as fh:
                w = csv.DictWriter(fh, fieldnames=fields, delimiter="\t", lineterminator="\n", extrasaction="ignore")
                w.writeheader()
                for r in rows:
                    w.writerow({k: (r.get(k) or "") for k in fields})
            tmp.replace(p)
    return out


JOBS_EXPORT_MAX_AGE_SEC = 4 * 3600
JOBS_EXPORT_RETRY_SEC = 60 * 60


def maybe_refresh_jobs_export(queue: Path, when, spawn=None, dry_run: bool = False) -> str:
    """R2 (Nov 23 2026): apply_guard and build_batch read the newest verify/jobs-all*.csv, which was 2 days old
    (Nov 21 14:11), so eligibility ran on stale dedupe data. Refresh it through the agent-parallel profile
    (existing Google sign-in) when it is over 4 h old, at most once an hour, detached."""
    queue = Path(queue)
    files = sorted((queue / "verify").glob("jobs-all-2*.csv"), key=lambda f: f.stat().st_mtime)
    age = when.timestamp() - files[-1].stat().st_mtime if files else 10 ** 9
    if age < JOBS_EXPORT_MAX_AGE_SEC:
        return "fresh"
    mark = queue / "state" / "jobs_export_refresh_last"
    try:
        if when.timestamp() - float(mark.read_text()) < JOBS_EXPORT_RETRY_SEC:
            return "refresh recently attempted"
    except (OSError, ValueError):
        pass
    if dry_run:
        return "would refresh"
    mark.parent.mkdir(parents=True, exist_ok=True)
    mark.write_text(str(when.timestamp()))
    import subprocess
    script = queue / "tools" / "refresh_jobs_export_profile.sh"
    (spawn or subprocess.Popen)(["/bin/bash", str(script)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                start_new_session=True)
    return "refresh spawned"


INSTINCT_SLUG = "handoff-instinct-apply"
INSTINCT_GAP_SEC = 5 * 60  # COS-42: the deterministic runner defers on an open apply batch, so a short gap is safe
INSTINCT_TASK = """Purpose: Keep Instinct applying. Send Instinct (+15555550101) the next batch of 5 to 8 job applications the Mini cannot finish without a real signed-in browser (Workday or other job-site accounts, Lever hCaptcha, YC Work at a Startup login, no headless runner). Instinct uses its own cloud browser and vault and may create job-site accounts.
Outcome: one batch message sent once with tools/imsg_send.sh, rows recorded in handoffs/sent.tsv, batch.json and instinct-message.txt in this folder; or STATUS: SUCCESS with "agent busy" or "no eligible roles" and the reason.
VERIFY: RESULT.md STATUS plus batch.json, and for a send a sent.tsv row with this task ID.

Follow the agent-handoff playbook in this queue (busy check, never send twice, Rodney-active check, never Mini file paths, Drive links only). Build the batch with:
`python3 tools/build_batch.py instinct --task TASK_ID --out batch.json --fetch-budget 60 --max 8`
It reads handoffs/instinct-apply-backlog.tsv and the login, captcha and account rows of handoffs/screen-apply-backlog-1120.tsv first.
Before sending, open each URL once and drop dead ones, and check the live Jobs Sheet and Gmail for a receipt for the exact requisition; drop duplicates. Drop any role already in an open Instinct batch.
Write instinct-message.txt in this folder in the T-10013 / T-11705 format, then send it once with imsg_send.sh to +15555550101. Never put Mini file paths, home-directory paths, or local file links in that message.
Privacy (Rodney, Nov 25; phone updated Dec 4 2026 8:09 PM ET): never enter or send a street or home address; if a form requires an address, skip that role and report SKIP-ADDRESS <company>. If a form requires a phone number, fill it only with the phone number already saved in the application profile or answers you were given; never type a number from anywhere else, never write it in DONE replies, logs or reports; if none is saved, skip and report SKIP-PHONE-NOT-ON-FILE <company>. Message standing answers: legal name Example Owner, FormerCo, Staff Software Engineer, Nov 2025 - Present (per LinkedIn), US citizen, no sponsorship, start date 2 weeks from the day it submits, US remote, heard via Google, no accommodations. Never mention any side company or side business. Skip a role if listed base pay tops out under $170k, if it needs an intro video, or if it asks something not answerable from verified facts (report the question). It may create the job-site account and keep the login in its own vault. Proof for each: confirmation email or confirmation screenshot. Reply DONE TASK_ID with company, role and confirmation, or the skip reason.
Exclude every company in playbooks/apply-exclusions.txt, plus Company-01, Company-02, Company-03, Company-04, Company-05, Company-06, Company-07, Company-08, Company-09 Studios, Company-10, Company-11, Company-12 (employer only, not via Company-12), Company-13, Company-14, Company-15, Company-16, FormerCo, PartnerCo. Never Ashby roles for Instinct.
This handoff is to Rodney's own agent and is allowed by the standing Mini handoff rule. Do not message anyone else. Do not answer Instinct questions about recruiter or interview replies; those go to Rodney. If Instinct asks about the Company-05 reply: Rodney already sent it himself on Nov 22 at 7:04 AM ET, so tell Instinct not to send it.
"""


def maybe_stage_instinct(queue: Path, home: Path, when, log=None, dry_run: bool = False) -> dict:
    """Stage one Instinct application handoff when none is open and the last is over 75 min old.

    Called from maybe_stage each capacity_guardian pass. The ticket follows the playbook
    busy, duplicate, and path rules before any send. Meeting pauses are honored.
    """
    import overnight_topup as ot
    out = {"action": "skip", "reason": "", "staged": []}
    queue = Path(queue)
    if any((queue / f).exists() for f in ("PAUSED", "MEETING_PAUSE", "CUTOFF")):
        out["reason"] = "paused"
        return out
    pending = _open_handoffs(queue, home, f"T-*-{INSTINCT_SLUG}*", when)
    if pending:
        out["reason"] = f"open: {pending[0].name}"
        return out
    try:  # Nov 26: low ATS-confirm share shrinks the next batch; the Instinct channel stays open
        import handoff_reconcile as _hr
        _hr.migrate_pause(queue, "instinct")
        out["tune"] = _hr.channel_tune(queue, "instinct")
    except Exception:  # noqa: BLE001
        pass
    st = _state(queue)
    if when.timestamp() - float(st.get("instinct_last_epoch") or 0) < INSTINCT_GAP_SEC:
        out["reason"] = "instinct cooldown"
        return out
    try:
        import build_batch
        rows = build_batch.screen_backlog_rows()
    except Exception as error:  # noqa: BLE001
        out["reason"] = f"backlog read error {type(error).__name__}"
        return out
    if len(rows) < 3:
        out["reason"] = f"{len(rows)} Instinct-ready rows"
        return out
    _bl = max((queue / "handoffs" / n for n in ("instinct-apply-backlog.tsv", "screen-apply-backlog-1120.tsv")), key=_mtime)
    if _empty_backoff(st, "instinct", when, _bl) or last_result_empty(home, INSTINCT_SLUG, when, _bl, queue=queue):
        out["reason"] = "instinct empty backoff (last batch had no eligible roles)"
        return out
    try:
        n_ok = precheck_eligible("instinct", queue=queue) if _live_queue(queue) else None
    except Exception as error:  # noqa: BLE001
        out["reason"] = f"instinct precheck error {type(error).__name__}"
        return out
    out["eligible"] = n_ok
    if n_ok == 0:
        _set_empty_backoff(queue, st, "instinct", when, dry_run, _bl)
        out["reason"] = f"{len(rows)} Instinct backlog rows, 0 eligible after build_batch filters; backoff 60m"
        return out
    if n_ok is None and _live_queue(queue):
        out["reason"] = f"{len(rows)} Instinct backlog rows, precheck incomplete; retry next cadence"
        return out
    spec = ot._spec(
        slug=f"{INSTINCT_SLUG}-{when.strftime('%m%d-%H%M')}",
        title="Apply via Instinct: next batch of account and captcha roles",
        purpose="Send Instinct the next application batch.",
        outcome="Batch sent once, or a written busy or empty reason.",
        verify="RESULT.md STATUS plus batch.json",
        estimate=10,
        keys=[f"instinct-apply:{when.strftime('%Y%m%d%H%M')}"],
        source="apply_stager.py instinct",
        extra=INSTINCT_TASK,
        category="apply",
        lane="headless",
        model="gpt-6.1-terra",
        area="Jobs",
        value="A",
        score=4.5,
        kind="system",
    )
    staged = ot.stage_specs(queue, [spec], want_minutes=10 ** 6, log=log, dry_run=dry_run, when=when, max_jobs=1)
    for item in staged:
        if not dry_run:
            task = Path(item["folder"]) / "TASK.md"
            task.write_text(task.read_text().replace("TASK_ID", item["id"]))
    out["staged"] = [x["id"] for x in staged]
    out["action"] = "staged" if staged else "none"
    out["reason"] = f"{len(rows)} Instinct-ready rows, {n_ok if n_ok is not None else '?'} eligible"
    if staged and not dry_run:
        st["instinct_last_epoch"] = when.timestamp()
        (queue / STATE_REL).parent.mkdir(parents=True, exist_ok=True)
        (queue / STATE_REL).write_text(json.dumps(st, indent=2) + "\n")
    return out


DOTS_SLUG = "handoff-dots-apply"
DOTS_GAP_SEC = 5 * 60  # COS-44: Dots finished batches in 4 to 25 min tonight and sat idle; the runner still waits for DONE (or 60 min) before the next
DOTS_TASK = """Purpose: Keep Dots applying to Ashby roles whose forms have a CAPTCHA (Dots clicks a plain checkbox once in Rodney's browser; puzzles go to Rodney).
Outcome: one batch message sent once by tools/handoff_runner.py (deterministic, no AI) to Dots (+15555550102), rows in handoffs/sent.tsv; or deferred while the desktop is busy or a Dots batch is open.
VERIFY: RESULT.md STATUS plus batch.json, and for a send a sent.tsv row with this task ID.
Runs only when desktop_guard says the desktop is idle (Dots uses Rodney's real browser). Never Mini file paths in the message.
"""


def maybe_stage_dots(queue: Path, home: Path, when, log=None, dry_run: bool = False) -> dict:
    """COS-42: stage a Dots Ashby-captcha handoff when >=3 rows are pending (T-11915 roles sat in the
    screen backlog behind reCAPTCHA). The runner defers while the desktop is busy."""
    import overnight_topup as ot
    out = {"action": "skip", "reason": "", "staged": []}
    queue = Path(queue)
    pending = _open_handoffs(queue, home, f"T-*-{DOTS_SLUG}*", when)
    try:  # Nov 26: low ATS-confirm share shrinks the next batch; the Dots channel stays open
        import handoff_reconcile as _hr
        _hr.migrate_pause(queue, "dots")
        out["tune"] = _hr.channel_tune(queue, "dots")
    except Exception:  # noqa: BLE001
        pass
    if pending:
        out["reason"] = f"open: {pending[0].name}"
        return out
    st = _state(queue)
    if when.timestamp() - float(st.get("dots_last_epoch") or 0) < DOTS_GAP_SEC:
        out["reason"] = "dots cooldown"
        return out
    rows = [r for r in _read_tsv(queue / "handoffs" / "ashby-captcha.tsv")
            if str(r.get("status", "")).strip().lower() in ("pending", "queued")]
    if len(rows) < 3:
        out["reason"] = f"{len(rows)} Dots-ready rows"
        return out
    _bl = queue / "handoffs" / "ashby-captcha.tsv"
    if _empty_backoff(st, "dots", when, _bl) or last_result_empty(home, DOTS_SLUG, when, _bl, queue=queue):
        out["reason"] = "dots empty backoff (last batch had no eligible roles)"
        return out
    try:
        n_ok = precheck_eligible("dots", queue=queue) if _live_queue(queue) else None
    except Exception as error:  # noqa: BLE001
        out["reason"] = f"dots precheck error {type(error).__name__}"
        return out
    out["eligible"] = n_ok
    if n_ok == 0:
        _set_empty_backoff(queue, st, "dots", when, dry_run, _bl)
        out["reason"] = f"{len(rows)} Dots backlog rows, 0 eligible after build_batch filters; backoff 60m"
        return out
    if n_ok is None and _live_queue(queue):
        out["reason"] = f"{len(rows)} Dots backlog rows, precheck incomplete; retry next cadence"
        return out
    spec = ot._spec(slug=f"{DOTS_SLUG}-{when.strftime('%m%d-%H%M')}", title="Apply via Dots: Ashby captcha roles",
                    purpose="Send Dots the next Ashby captcha batch.", outcome="Batch sent once, or deferred.",
                    verify="RESULT.md STATUS plus batch.json", estimate=10,
                    keys=[f"dots-apply:{when.strftime('%Y%m%d%H%M')}"], source="apply_stager.py dots", extra=DOTS_TASK,
                    category="apply", lane="headless", model="gpt-6.1-terra", area="Jobs", value="A", score=4.5, kind="system")
    staged = ot.stage_specs(queue, [spec], want_minutes=10 ** 6, log=log, dry_run=dry_run, when=when, max_jobs=1)
    out["staged"] = [x["id"] for x in staged]
    out["action"] = "staged" if staged else "none"
    out["reason"] = f"{len(rows)} Dots-ready rows, {n_ok if n_ok is not None else '?'} eligible"
    if staged and not dry_run:
        st["dots_last_epoch"] = when.timestamp()
        (queue / STATE_REL).write_text(json.dumps(st, indent=2) + "\n")
    return out


ALT_GAP_SEC = int(os.environ.get("AQ_ALT_HANDOFF_GAP_SEC", str(20 * 60)))

ALT_TEMPLATES = {
    "instinct": [
        ("job-discovery", "Qualifying job discovery (cloud browser)",
         "In your cloud browser, find 5 fresh US-remote Senior+ AI, iOS, or full-stack roles on Lever, Workday, or Greenhouse "
         "(no degree required, $150K+ floor or about $75/hr+ for contract roles, no intro video, no required home address). "
         "Exclude Company-01, Company-02, Company-03, Company-04, Company-05, Company-06, Company-07, Company-08, Company-09 Studios, Company-10, Company-11, Company-12 (employer only, not via Company-12), Company-13, Company-14, Company-15, Company-16, FormerCo, PartnerCo. "
         "Do not apply yet if blocked; return company, role, pay range, and public URL."),
        ("lead-discovery", "Qualified consulting buyer lead discovery (cloud browser)",
         "In your cloud browser, find 5 recently active startups openly hiring contract AI/mobile builders or shipping without an iOS app. "
         "Exclude FormerCo, PartnerCo, Person-01, Person-02, Company-01, Company-02, Company-03, Company-04, Company-05, Company-06, Company-07, Company-08, Company-09 Studios, Company-10, Company-11, Company-12 (employer only, not via Company-12), Company-13, Company-14, Company-15, Company-16, FormerCo, PartnerCo. "
         "Return company, public URL, buyer need, and any public business email found on an official page. Do not send messages or post."),
        ("conversion-research", "Application and signup conversion research (cloud browser)",
         "In your cloud browser, inspect 5 public ATS or product onboarding flows and list exact required fields, phone/address blockers, and conversion friction. "
         "Do not submit forms, do not spend money, do not post."),
    ],
    "dots": [
        ("vouch-verify", "Independent browser verification of Vouch and ScreenHawk live flows",
         "Open https://vouch.exampleowner.com/ and https://screenhawk.exampleowner.com/ in a clean isolated browser check (prefer the agent profile; fall back to regular Chrome only if that profile is blocked by auth). "
         "Verify page load, CTA buttons, pricing/install links, and any broken assets or console errors. Do not post, submit, send, or buy."),
        ("job-verify", "Verify 5 candidate US-remote Senior+ job URLs in browser",
         "Check 5 recent public job postings (exclude Company-01, Company-02, Company-03, Company-04, Company-05, Company-06, Company-07, Company-08, Company-09 Studios, Company-10, Company-11, Company-12 (employer only, not via Company-12), Company-13, Company-14, Company-15, Company-16, FormerCo, PartnerCo) for open status, "
         "US-remote eligibility, $150K+ pay (contract about $75/hr+), and whether street address or phone is required. Report pass/skip reasons without submitting."),
        ("acquisition-prep", "Check 5 public directory listings for Vouch/ScreenHawk readiness",
         "Inspect 5 public software directory submission pages for Vouch or ScreenHawk (never SafeDose or Phantom) and report exact required fields and login status. "
         "Do not submit or post anything."),
    ],
}


def _startable(folder: Path, when) -> bool:
    """A folder is startable now when it has no RESULT and its NOT_BEFORE (if any) has arrived."""
    folder = Path(folder)
    if (folder / "RESULT.md").is_file():
        return False
    nb_path = folder / "NOT_BEFORE"
    if not nb_path.is_file():
        return True
    try:
        nb = nb_path.read_text(encoding="utf-8", errors="replace").splitlines()[0].strip()
    except (OSError, IndexError):
        return True
    if not nb:
        return True
    stamp = when.strftime("%Y-%m-%d %H:%M") if hasattr(when, "strftime") else str(when)[:16]
    return nb <= stamp


def _is_real_handoff(folder: Path) -> bool:
    """Ignore leftover message-only folders that have no task body."""
    folder = Path(folder)
    return (folder / "TASK.md").is_file() or (folder / "HANDOFF_ALT.json").is_file()


def _open_handoffs(queue: Path, home: Path, pattern: str, when) -> list[Path]:
    found = []
    for sub in ("ready", "next-queue"):
        root = Path(queue) / sub
        if root.is_dir():
            found.extend(root.glob(pattern))
    if Path(home).is_dir():
        idx = _home_index(home, queue=queue)
        if idx is not None:
            home_hits = idx.dirs_matching(pattern, has_result=False)
            # Index has_result is cached; confirm so a just-written RESULT.md is honored.
            found.extend(f for f in home_hits if not (f / "RESULT.md").exists())
        else:
            found.extend(f for f in Path(home).glob(pattern) if not (f / "RESULT.md").exists())
    return [f for f in found if _startable(f, when) and not _stale_apply_handoff(f, queue)]


# jobbet Dec 4 2026 (Rodney 8:33 PM: Jobs is Priority 1, nonstop): an apply handoff with no RESULT.md and no file
# touched for STALE_APPLY_HANDOFF_H hours stopped blocking new handoffs. 16 such folders (56 to 120 h idle) had held
# Dots since Nov 29 and Instinct since Dec 2. The folder is left in place (never moved or deleted); its URLs stay in
# sent.tsv, so used_urls still keeps them out of new batches.
STALE_APPLY_HANDOFF_H = 12


def _stale_apply_handoff(folder: Path, queue: Path | None = None, now_ts: float | None = None) -> bool:
    name = Path(folder).name
    if "-apply" not in name or "handoff-" not in name:
        return False
    import time as _t
    now_ts = now_ts if now_ts is not None else _t.time()
    try:
        latest = max([Path(folder).stat().st_mtime] + [x.stat().st_mtime for x in Path(folder).rglob("*") if x.is_file()])
    except OSError:
        return False
    if now_ts - latest < STALE_APPLY_HANDOFF_H * 3600:
        return False
    if queue is not None:
        try:
            seen_p = Path(queue) / "state" / "stale-apply-handoffs-seen.txt"
            seen = set(seen_p.read_text().split()) if seen_p.exists() else set()
            if name not in seen:
                with seen_p.open("a", encoding="utf-8") as fh:
                    fh.write(name + "\n")
                from mini_watch_common import log_event
                log_event(Path(queue), "apply-stager", "stale-apply-handoff-unblocked",
                          f"{name}: no RESULT.md, idle {int((now_ts - latest) / 3600)} h; no longer blocks new handoffs")
        except Exception:  # noqa: BLE001
            pass
    return True


def _resume_hold(queue: Path) -> bool:
    """t1915u: state/RESUME_INTEGRITY_HOLD.flag pauses job applications only (see tools/policy.py)."""
    return (Path(queue) / "state" / "RESUME_INTEGRITY_HOLD.flag").is_file()


def maybe_stage_alt(agent: str, queue: Path, home: Path, when, log=None, dry_run: bool = False) -> dict:
    """Supply-decline fallback: when Instinct or Dots has 0 eligible apply rows, stage productive alternative handoff work."""
    import overnight_topup as ot
    out = {"action": "skip", "reason": "", "staged": []}
    queue = Path(queue)
    if any((queue / f).exists() for f in ("PAUSED", "MEETING_PAUSE", "CUTOFF")):
        out["reason"] = "paused"
        return out
    pending = [f for f in _open_handoffs(queue, home, f"T-*-handoff-{agent}*", when) if _is_real_handoff(f)]
    if _resume_hold(queue):  # t1915u: held apply handoffs cannot launch, so they must not block alt work
        pending = [f for f in pending if f"handoff-{agent}-apply" not in f.name]
    if pending:
        out["reason"] = f"open: {pending[0].name}"
        return out
    st = _state(queue)
    key_ts = f"{agent}_alt_last_epoch"
    if when.timestamp() - float(st.get(key_ts) or 0) < ALT_GAP_SEC:
        out["reason"] = f"{agent} alt cooldown"
        return out
    idx = int(st.get(f"{agent}_alt_idx") or 0)
    choices = ALT_TEMPLATES[agent]
    if _resume_hold(queue):  # t1915u: no job-application-adjacent alt work while resumes are being fixed
        choices = [c for c in choices if not c[0].startswith("job-")] or choices
    cat, title_short, body = choices[idx % len(choices)]
    slug = f"handoff-{agent}-alt-{cat}-{when.strftime('%m%d-%H%M')}"
    task_desc = (
        f"Purpose: Keep {agent.title()} productive with {title_short} while apply backlog has 0 eligible roles.\n"
        "Outcome: one alt task message sent once via tools/handoff_runner.py -> tools/imsg_send.sh, or deferred when busy.\n"
        "VERIFY: RESULT.md STATUS plus handoffs/sent.tsv row or DEFERRED.md.\n"
        "Never include Mini local file paths, PII, or unapproved sends/posts.\n"
    )
    spec = ot._spec(
        slug=slug,
        title=f"Supply-decline {agent.title()}: {title_short}",
        purpose=f"Keep {agent.title()} productive on {cat} while apply supply is empty.",
        outcome="One verified handoff message sent once (or safely deferred).",
        verify="RESULT.md STATUS plus sent.tsv or DEFERRED.md",
        estimate=15,
        keys=[f"{agent}-alt:{cat}:{when.strftime('%Y%m%d%H%M')}"],
        source=f"apply_stager.py {agent}-alt",
        extra=task_desc,
        category="analysis",
        lane="headless",
        model="gpt-6.1-terra",
        area="Income",
        value="B",
        score=3.8,
        kind="system",
    )
    staged = ot.stage_specs(queue, [spec], want_minutes=10 ** 6, log=log, dry_run=dry_run, when=when, max_jobs=1)
    for item in staged:
        if not dry_run:
            folder = Path(item["folder"])
            (folder / "HANDOFF_ALT.json").write_text(
                json.dumps({"agent": agent, "category": cat, "slug": slug, "body": body}, indent=1) + "\n",
                encoding="utf-8",
            )
    out["staged"] = [x["id"] for x in staged]
    out["action"] = "staged" if staged else "none"
    out["reason"] = f"supply-decline alt {cat}"
    if staged and not dry_run:
        st[key_ts] = when.timestamp()
        st[f"{agent}_alt_idx"] = idx + 1
        (queue / STATE_REL).parent.mkdir(parents=True, exist_ok=True)
        (queue / STATE_REL).write_text(json.dumps(st, indent=2) + "\n")
    return out


def build_spec(batch: list[dict], template: Path, wave_label: str) -> dict:
    import overnight_topup as ot
    text = (template / "TASK.md").read_text(errors="replace")
    body = text.split("\n## Rules", 1)[0]
    body = re.sub(r"^# .*\n", "", body, count=1)
    body = re.sub(r"Board row: T-\d+ on the Agent Task Board \(.*?\)\.\n", "", body)
    body = re.sub(r"(?m)^Source: .*$", f"Source: candidates.tsv in this folder ({len(batch)} roles from {wave_label}, auto-staged by apply_stager.py). Already deduped against every ~/T-*/apply.tsv and candidates.tsv, capped at 2 per company, and filtered for active-interview companies. Apply to every row that is still live and clean. One role at a time; finish or route each before the next.", body, count=1)
    names = ", ".join(sorted({r["company"] for r in batch}))[:80]
    verify = fix_verify_row_count((template / "VERIFY.sh").read_text())
    spec = ot._spec(
        slug=f"apply-auto-{re.sub(r'[^a-z0-9]+', '-', batch[0]['company'].lower()).strip('-')[:24]}",
        title=f"Apply: auto-staged discovery batch ({len(batch)} US-remote roles: {names})",
        purpose="Submit applications for freshly discovered US-remote roles under the standing apply answers.",
        outcome="apply.tsv has one row per role with status applied or skipped plus a reason.",
        verify="RESULT.md STATUS plus apply.tsv rows with status applied or skipped; skipped rows carry a reason.",
        estimate=30,
        keys=[f"applyurl:{r['url']}" for r in batch],
        source="apply_stager.py",
        extra=f"{FORM_POLICY_STEP}\n\n{TAILOR_STEP}\n\n{body}",
        category="apply",
        lane="headless",
        model="gpt-6.1-terra",
        area="Jobs",
        value="A",
        score=4.5,
        kind="system",
    )
    spec["verify"] = verify
    spec["batch"] = batch
    return spec


def headless_submittable(role: dict) -> bool:
    """False for ATSes requiring real-browser CAPTCHA or login accounts (Ashby->Dots; Lever/iCIMS/Workday->Instinct)."""
    u = str(role.get("url") or "").lower()
    return not any(d in u for d in ("ashbyhq.com", "lever.co", "icims.com", "myworkdayjobs.com", "workday.com"))


def route_to_instinct(queue: Path, roles: list[dict], dry_run: bool = False) -> int:
    """Nov 23 20:35: Lever roles need a real browser (hCaptcha). Instinct takes Lever from
    handoffs/instinct-apply-backlog.tsv and sat in empty backoff while Dots had 17 pending, so Lever goes to Instinct."""
    path = Path(queue) / "handoffs" / "instinct-apply-backlog.tsv"
    have = {str(r.get("url") or "").rstrip("/") for r in _read_tsv(path)}
    new = []
    for r in roles:
        u = str(r.get("url") or "").rstrip("/")
        if u and u not in have:
            have.add(u)
            new.append(r)
    if new and not dry_run:
        add = not path.exists()
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8", newline="") as fh:
            w = csv.writer(fh, delimiter="\t", lineterminator="\n")
            if add:
                w.writerow(["company", "role", "url", "reason", "source", "status"])
            for r in new:
                w.writerow([r.get("company", ""), r.get("title", ""), r["url"],
                            "Lever hCaptcha; headless cannot submit", "apply_stager", ""])
    return len(new)


def route_to_dots(queue: Path, roles: list[dict], when, dry_run: bool = False) -> int:
    path = Path(queue) / "handoffs" / "ashby-captcha.tsv"
    have = {str(r.get("url") or "").split("/application")[0].rstrip("/") for r in _read_tsv(path)}
    new = []
    for r in roles:
        u = str(r.get("url") or "").split("/application")[0].rstrip("/")
        if u and u not in have:
            have.add(u)
            new.append(r)
    if new and not dry_run:
        header = "queued_at\ttask\tcompany\trole\turl\trequisition\tstage\tanswers\troute\tstatus\n"
        add = not path.exists()
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            if add:
                fh.write(header)
            for r in new:
                url = str(r["url"]).split("/application")[0].rstrip("/")
                req = url.rsplit("/", 1)[-1]
                fh.write("\t".join([when.strftime("%Y-%m-%dT%H:%M:%S"), str(r.get("source_task") or "apply_stager"),
                                    r.get("company", ""), r.get("title", ""), url + "/application", req, "new", "", "Dots", "pending"]) + "\n")
    return len(new)


def maybe_stage(queue: Path, log=None, dry_run: bool = False, now=None, home: Path | None = None,
                force: bool = False) -> dict:
    import overnight_topup as ot
    queue = Path(queue)
    home = Path(home) if home else Path.home()
    when = ot.now_et(now)
    out = {"action": "skip", "reason": "", "staged": [], "eligible": 0}
    if any((queue / f).exists() for f in ("PAUSED", "MEETING_PAUSE", "CUTOFF")):
        out["reason"] = "paused"
        return out
    # Nov 27 2026: jobs_export, mark_sent, instinct, dots, outreach and discovery
    # used to run on every guardian tick (apply_stager 345s) even when the apply
    # batch itself was on a 10-minute cooldown. The whole hook + discovery body
    # now shares that 10-minute cadence. last_run_epoch is written first so a
    # hung tick does not immediately retry.
    st = _state(queue)
    last_run = float(st.get("last_run_epoch") or 0)
    if not force and last_run and when.timestamp() - last_run < COOLDOWN_SEC:
        out["reason"] = "cooldown"
        out["action"] = "skip"
        return out
    if not dry_run:
        st["last_run_epoch"] = when.timestamp()
        try:
            _write_state(queue, st)
        except OSError:
            pass
    try:  # R2: keep the Jobs export (dedupe source) fresh
        out["jobs_export"] = maybe_refresh_jobs_export(queue, when, dry_run=dry_run)
    except Exception as error:  # noqa: BLE001
        out["jobs_export"] = f"error {type(error).__name__}"
    try:  # R1: keep backlog status honest before counting rows
        out["marked_sent"] = mark_sent_rows(queue, dry_run=dry_run)
    except Exception as error:  # noqa: BLE001
        out["marked_sent"] = {"error": f"{type(error).__name__}: {error}"}
    hook_t0 = time.monotonic()
    hook_budget = HOOK_BUDGET_SEC

    def _hook_remaining() -> float:
        return hook_budget - (time.monotonic() - hook_t0)

    def _run_hook(name, fn):
        if _hook_remaining() <= 0:
            out[name] = {"action": "skip", "reason": "hook budget"}
            return
        try:
            out[name] = fn()
        except Exception as error:  # noqa: BLE001
            out[name] = {"action": "error", "reason": f"{type(error).__name__}: {error}"}

    if _resume_hold(queue):
        # t1915u: resume integrity hold. No new apply batches for Instinct/Dots; keep them busy on non-application
        # alt work (lead discovery, conversion research, live-flow verification) instead of idling.
        out["instinct"] = {"action": "skip", "reason": "resume integrity hold (applications paused)"}
        out["dots"] = {"action": "skip", "reason": "resume integrity hold (applications paused)"}
    else:
        _run_hook("instinct", lambda: maybe_stage_instinct(queue, home, when, log=log, dry_run=dry_run))
        _run_hook("dots", lambda: maybe_stage_dots(queue, home, when, log=log, dry_run=dry_run))
    if out.get("instinct", {}).get("action") == "skip" and not str(out["instinct"].get("reason", "")).startswith(("open:", "paused", "instinct cooldown", "hook budget")):
        _run_hook("instinct_alt", lambda: maybe_stage_alt("instinct", queue, home, when, log=log, dry_run=dry_run))
    if out.get("dots", {}).get("action") == "skip" and not str(out["dots"].get("reason", "")).startswith(("open:", "paused", "dots cooldown", "hook budget")):
        _run_hook("dots_alt", lambda: maybe_stage_alt("dots", queue, home, when, log=log, dry_run=dry_run))
    _run_hook("outreach", lambda: __import__("outreach_stager").stage(queue, home, when=when, dry_run=dry_run, log=log))
    out["hook_sec"] = round(time.monotonic() - hook_t0, 3)
    st = _state(queue)
    if not force and st.get("last_epoch") and when.timestamp() - float(st["last_epoch"]) < COOLDOWN_SEC:
        out["reason"] = "cooldown"
        return out
    template = _template(home)
    if not template:
        out["reason"] = "no T-2413 template folder"
        return out
    found_dirs = discovery_dirs(home, cache_path=queue / DISCOVERY_CACHE_REL)
    roles = roles_from_dirs(found_dirs, cache_path=queue / DISCOVERY_CACHE_REL)
    self_service = []
    import apply_form_gate as afg
    afg.set_form_policy_cache(queue / FORM_POLICY_CACHE_REL)
    afg.begin_fetch_budget(FORM_POLICY_BUDGET_SEC)
    el_t0 = time.monotonic()
    try:
        good = eligible(roles, queue, home, when.date(), self_service=self_service)
    finally:
        afg.begin_fetch_budget(None)
        out["eligible_sec"] = round(time.monotonic() - el_t0, 3)
    if self_service:
        out["self_service"] = self_service
    # t1151u: post-clear apply-auto runs T-12196/97/98 found reCAPTCHA on 14 of 14 Ashby forms and
    # applied 0, burning Codex. Headless never gets Ashby roles; they go to the Dots captcha lane.
    ashby = [r for r in good if not headless_submittable(r)]
    good = [r for r in good if headless_submittable(r)]
    lever = [r for r in ashby if any(d in str(r.get("url") or "").lower() for d in ("lever.co", "icims.com", "myworkdayjobs.com", "workday.com"))]
    ashby = [r for r in ashby if r not in lever]
    out["routed_to_dots"] = route_to_dots(queue, ashby, when, dry_run=dry_run) if ashby else 0
    out["routed_to_instinct"] = route_to_instinct(queue, lever, dry_run=dry_run) if lever else 0
    out["eligible"] = len(good)
    size = batch_size_for(st, when, len(good), lane_idle=headless_apply_idle(queue, home))
    n_batches = min(MAX_BATCHES_PER_CALL, len(good) // size)
    if not n_batches:
        out["action"] = "wait"
        out["reason"] = f"{len(good)} eligible roles, need {size} per batch"
        if log:
            log("watchdog", "apply-stager", out["reason"] +
                f" hook_sec={out.get('hook_sec')} eligible_sec={out.get('eligible_sec')}")
        return out
    specs = []
    for i in range(n_batches):
        specs.append(build_spec(good[i * size:(i + 1) * size], template, f"discovery wave {when.strftime('%m%d-%H%M')}"))
    staged = ot.stage_specs(queue, specs, want_minutes=10 ** 6, log=log, dry_run=dry_run,
                            when=when, max_jobs=n_batches)
    by_slug = {s["slug"]: s for s in specs}
    for item in staged:
        spec = by_slug.get(item["slug"])
        if spec and not dry_run:
            cand = Path(item["folder"]) / "candidates.tsv"
            with cand.open("w", encoding="utf-8", newline="") as fh:
                w = csv.writer(fh, delimiter="\t", lineterminator="\n")
                w.writerow(["company", "title", "location", "url", "source", "source_task"])
                for r in spec["batch"]:
                    w.writerow([r["company"], r["title"], r["location"], r["url"], r["source"], r["source_task"]])
    out["staged"] = [s["id"] for s in staged]
    out["action"] = "staged" if staged else "none"
    out["reason"] = f"{len(good)} eligible roles -> {len(staged)} apply batches"
    if staged and not dry_run:
        st["last_epoch"] = when.timestamp()
        st.setdefault("batches", []).extend(out["staged"])
        (queue / STATE_REL).write_text(json.dumps(st, indent=2) + "\n")
        try:
            import promote_next_queue
            promote_next_queue.promote(queue, log=log)
        except Exception as error:  # noqa: BLE001
            if log:
                log("watchdog", "apply-stager-promote-error", f"{type(error).__name__}: {error}")
    if log:
        log("watchdog", "apply-stager", out["reason"] + f" ids={','.join(out['staged'])}" +
            f" hook_sec={out.get('hook_sec')} eligible_sec={out.get('eligible_sec')}")
    return out


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--queue", default=str(Path.home() / "agent-queue"))
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--force", action="store_true")
    args = ap.parse_args(argv)

    def log(task, event, detail):
        print(f"{task}\t{event}\t{detail}", flush=True)

    print(json.dumps(maybe_stage(Path(args.queue), log=log, dry_run=args.dry_run, force=args.force), default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
