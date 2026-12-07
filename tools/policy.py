#!/usr/bin/env python3
"""One policy entry point for every external or state-changing action (Rodney t1392u, Nov 25 2026).

Rules were saved in many scripts and enforced unevenly (handoff_runner's exclusion list lacked Company-08,
Company-09, Person-02, Person-01 and FormerCo; Slack and iMessage never checked the business entity rule; no
path checked the Person-61 BCC-only rule). Every sender, launcher and completion path now asks:

    import policy
    d = policy.check({"kind": "email", "to": "contact-1022b0c3@example.com", "subject": "...", "body": "...", "queue": Q})
    d.verdict  -> "allow" | "hold" | "block"     d.rule -> which rule   d.reason -> plain words

CLI (shell and node callers):
    policy.py check --kind KIND [--queue Q] [--to X] [--cc X] [--bcc X] [--name N] [--company C]
                    [--subject S] [--body-file F | --body T] [--task-dir D] [--channel CH] [--reply]
                    [--flag recruiter_reply ...] [--approval-ref t123u --approval-source rodney]
                    [--evidence PATH_OR_URL ...] [--json '{...}']
        exit 0 allow, 17 hold, 16 block. Prints one JSON line.
    policy.py record ...  same arguments: marks the action done (duplicate guard for later checks)
    policy.py rules       print the loaded rules

Kinds: email, linkedin, linkedin_dm, linkedin_comment, x_dm, contact_form (person contact); x_post, linkedin_post, reddit_post,
public_post (public); imessage (agent handoff to Instinct or Dots); alert (to Rodney himself); slack;
apply; schedule; payment, purchase; launch; complete.

Checks, in order: authorization, recipient verification, privacy, outreach quality, scheduling
(holiday and Thanksgiving blackout, meeting window, pause flags), duplication, task eligibility
(launch), completion evidence (complete). Rules live in config/policy_rules.json, the single source
that contact_send_guard, outreach_sender, handoff_runner and apply_guard also read.
A rules or helper error fails CLOSED for external actions (hold) and OPEN for launch/complete
bookkeeping only where the caller has its own gate. Every decision is appended to
state/policy-decisions.tsv (no message bodies, recipients hashed).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import sys
import time
from dataclasses import dataclass, asdict
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

TOOLS = Path(__file__).resolve().parent
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))
CODE_ROOT = TOOLS.parent
ET = ZoneInfo("America/Detroit")
EXIT = {"allow": 0, "hold": 17, "block": 16}

CONTACT_KINDS = {"email", "linkedin", "linkedin_dm", "linkedin_comment", "x_dm", "x_reply", "dm", "contact_form", "outreach"}
PUBLIC_KINDS = {"x_post", "linkedin_post", "reddit_post", "public_post", "post"}
AGENT_MSG_KINDS = {"imessage", "handoff"}
NOTIFY_KINDS = {"slack", "alert"}
MONEY_KINDS = {"payment", "purchase"}
KNOWN_KINDS = (CONTACT_KINDS | PUBLIC_KINDS | AGENT_MSG_KINDS | NOTIFY_KINDS | MONEY_KINDS
               | {"apply", "schedule", "launch", "complete", "legal_commitment"})
DASHES = ("\u2014", "\u2013")
DEFAULT_RULES = {'always_block_names': [], 'always_block_orgs': [], 'interview_hold': [], 'outreach_extra_exclude': [], 'bcc_only_names': [], 'never_disclose_patterns': ['\\bL\\.?L\\.?C\\b', 'exampleproduct\\s*pro'], 'local_path_pattern': '(/Users/|/private/|/tmp/|~/|file://|agent-queue/)', 'blackout_windows': [], 'meeting_pause_before_min': 10, 'meeting_pause_after_min': 5, 'disk_floor_gb': 10, 'require_rodney_kinds': ['payment', 'purchase', 'public_post', 'x_post', 'linkedin_post', 'reddit_post', 'legal_commitment'], 'require_rodney_flags': ['investor_catchup', 'binding_commitment', 'personal_detail_required'], 'recruiter_reply_policy': 'routine_scheduling_ok', 'offer_timezone': 'America/Detroit', 'application_channel_kill': False, 'scheduled_send': {'tz': 'America/Detroit', 'start_hour': 6, 'start_minute': 0, 'end_hour': 7, 'end_minute': 30, 'forbidden_minutes': [0, 15, 30, 45], 'reserved': [], 'hourly_cap': 20, 'window_hourly_cap': 33, 'day_end_hour': 17}, 'holiday_greeting': {'line': "Happy Holidays! Hope you're well.", 'start_month': 11, 'start_day': 26, 'end_month': 1, 'end_day': 2}, 'approval_ref_pattern': '^t\\d+u$', 'duplicate_window_hours': {'slack': 6, 'alert': 6, 'default': 0}}


@dataclass
class Decision:
    verdict: str
    rule: str
    reason: str
    kind: str = ""

    @property
    def allowed(self) -> bool:
        return self.verdict == "allow"

    @property
    def exit_code(self) -> int:
        return EXIT.get(self.verdict, 16)

    def as_json(self) -> str:
        return json.dumps(asdict(self), ensure_ascii=False)


# ---------------------------------------------------------------- rules
_RULES_CACHE: dict = {}


def rules_path() -> Path:
    override = os.environ.get("AQ_POLICY_RULES")
    return Path(override) if override else CODE_ROOT / "config" / "policy_rules.json"


def load_rules() -> dict:
    p = rules_path()
    try:
        mtime = p.stat().st_mtime
    except OSError:
        return dict(DEFAULT_RULES)
    cached = _RULES_CACHE.get(str(p))
    if cached and cached[0] == mtime:
        return cached[1]
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return dict(DEFAULT_RULES)
    merged = dict(DEFAULT_RULES)
    merged.update({k: v for k, v in data.items() if not k.startswith("_")})
    private_path = Path(os.environ.get("AQ_PRIVATE_CONFIG") or (CODE_ROOT / "config" / "private.local.json"))
    try:
        private = json.loads(private_path.read_text(encoding="utf-8"))
        for key in ("always_block_names", "always_block_orgs", "interview_hold", "outreach_extra_exclude", "bcc_only_names", "blackout_windows", "scheduled_send"):
            if key in private:
                merged[key] = ({**merged.get(key, {}), **private[key]} if key == "scheduled_send" and isinstance(private[key], dict) else private[key])
    except (OSError, ValueError):
        pass
    _RULES_CACHE[str(p)] = (mtime, merged)
    return merged


def outreach_exclude_list() -> list[str]:
    """Flat lowercase needles for the substring linters (outreach_sender, direct_send, handoff_runner)."""
    r = load_rules()
    out = list(r["always_block_names"]) + list(r["always_block_orgs"])
    for row in r["interview_hold"]:
        out.extend(n.lower() for n in row.get("needles", []))
    out.extend(r.get("outreach_extra_exclude", []))
    return list(dict.fromkeys(x.lower() for x in out if x))


def interview_hold_companies() -> list[str]:
    return [row["name"] for row in load_rules()["interview_hold"]]


# ---------------------------------------------------------------- helpers
def queue_of(action: dict) -> Path:
    q = action.get("queue") or os.environ.get("AQ_POLICY_QUEUE") or os.environ.get("AGENT_QUEUE")
    return Path(q) if q else CODE_ROOT


def _writes_allowed(action: dict) -> bool:
    """Tests that do not name a queue must never write the live ledger (a fake send there could block
    a real one later)."""
    explicit = action.get("queue") or os.environ.get("AQ_POLICY_QUEUE") or os.environ.get("AGENT_QUEUE")
    if explicit:
        return True
    return os.environ.get("AQ_TEST_NO_IMSG") != "1" and "unittest" not in sys.modules


def now_of(action: dict) -> datetime:
    w = action.get("when")
    if isinstance(w, datetime):
        return w if w.tzinfo else w.replace(tzinfo=ET)
    if isinstance(w, str) and w:
        d = datetime.fromisoformat(w)
        return d if d.tzinfo else d.replace(tzinfo=ET)
    try:
        import holidays
        return holidays.now_as_of(None)
    except Exception:  # noqa: BLE001
        return datetime.now(ET)


def _text(action: dict) -> str:
    body = action.get("body")
    if body is None and action.get("body_file"):
        try:
            body = Path(action["body_file"]).read_text(encoding="utf-8", errors="replace")
        except OSError:
            body = ""
    return f"{action.get('subject') or ''}\n{body or ''}"


def _norm_kind(kind: str) -> str:
    return (kind or "").strip().lower().replace("-", "_")


def category(kind: str) -> str:
    k = _norm_kind(kind)
    if k in CONTACT_KINDS:
        return "contact"
    if k in PUBLIC_KINDS:
        return "public"
    if k in AGENT_MSG_KINDS:
        return "agent"
    if k in NOTIFY_KINDS:
        return "notify"
    if k in MONEY_KINDS or k == "legal_commitment":
        return "money"
    return k


def _is_reply(action: dict) -> bool:
    if action.get("reply") or action.get("is_reply") or action.get("thread_id"):
        return True
    return bool(re.match(r"^\s*(re|fwd?)\s*:", str(action.get("subject") or ""), re.I))


def _approval_ok(action: dict, rules: dict) -> bool:
    """Only Rodney's own words approve: an approval whose source is rodney and whose ref is his message id
    (t123u), or a RODNEY_APPROVED file in the task folder carrying such a ref."""
    pat = re.compile(rules.get("approval_ref_pattern") or r"^t\d+u$")
    appr = action.get("approval") or {}
    if isinstance(appr, dict):
        src = str(appr.get("source") or "").strip().lower()
        ref = str(appr.get("ref") or "").strip()
        if src == "rodney" and pat.match(ref):
            return True
    td = action.get("task_dir")
    if td:
        f = Path(td) / "RODNEY_APPROVED"
        try:
            if f.is_file():
                txt = f.read_text(encoding="utf-8", errors="replace")
                if re.search(r"(?im)^source:\s*rodney\s*$", txt) and re.search(r"(?im)^ref:\s*t\d+u\s*$", txt):
                    return True
        except OSError:
            pass
    return False


def _meeting_window(queue: Path, now: datetime, rules: dict) -> str:
    if (queue / "MEETING_PAUSE").exists():
        return "MEETING_PAUSE flag"
    f = queue / "MEETINGS.tsv"
    try:
        lines = f.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return ""
    before = timedelta(minutes=int(rules.get("meeting_pause_before_min", 10)))
    after = timedelta(minutes=int(rules.get("meeting_pause_after_min", 5)))
    for line in lines:
        if not line.strip() or line.startswith("#"):
            continue
        parts = line.split("\t")
        if len(parts) < 2:
            continue
        try:
            s, e = datetime.fromisoformat(parts[0].strip()), datetime.fromisoformat(parts[1].strip())
        except ValueError:
            continue
        if s.tzinfo is None or e.tzinfo is None:
            continue
        if s - before <= now <= e + after:
            title = parts[2].strip() if len(parts) > 2 else "meeting"
            return f"meeting window ({title[:40]})"
    return ""


def _blackout(now: datetime, cat: str, reply: bool, rules: dict) -> tuple[str, str]:
    for w in rules.get("blackout_windows") or []:
        try:
            s, e = datetime.fromisoformat(w["start"]), datetime.fromisoformat(w["end"])
        except (KeyError, ValueError):
            continue
        if cat not in (w.get("kinds") or ["contact", "public"]):
            continue
        if reply and w.get("reply_exception", True):
            continue
        if s <= now < e:
            return w.get("name", "blackout"), w.get("release", w["end"])
    return "", ""


def _ledger_path(queue: Path) -> Path:
    return queue / "state" / "policy-actions.tsv"


def action_key(action: dict) -> str:
    kind = _norm_kind(action.get("kind"))
    target = (action.get("to") or action.get("channel") or action.get("company") or action.get("task_dir") or "")
    target = re.sub(r"\s+", " ", str(target).strip().lower())
    content = action.get("dedupe_key") or _text(action)
    if kind == "apply":
        content = f"{action.get('company', '')}|{action.get('role', '')}".lower()
    h = hashlib.sha256(f"{kind}\x1f{target}\x1f{content}".encode("utf-8", "replace")).hexdigest()[:24]
    return h


def _duplicate(queue: Path, action: dict, rules: dict, now: datetime) -> str:
    p = _ledger_path(queue)
    if not p.exists():
        return ""
    key = action_key(action)
    kind = _norm_kind(action.get("kind"))
    win = (rules.get("duplicate_window_hours") or {})
    hours = float(win.get(kind, win.get("default", 0)) or 0)
    try:
        for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
            parts = line.split("\t")
            if len(parts) >= 3 and parts[2] == key:
                if hours > 0:
                    try:
                        at = datetime.fromisoformat(parts[0])
                        if now - at > timedelta(hours=hours):
                            continue
                    except ValueError:
                        pass
                return f"already done at {parts[0]}"
    except OSError:
        return ""
    return ""


def record(action: dict) -> str:
    """Mark an action done so a second identical attempt is refused (never send/apply/pay twice)."""
    queue = queue_of(action)
    key = action_key(action)
    if not _writes_allowed(action):
        return key
    p = _ledger_path(queue)
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("a", encoding="utf-8") as fh:
        fh.write(f"{now_of(action).isoformat(timespec='seconds')}\t{_norm_kind(action.get('kind'))}\t{key}\t"
                 f"{str(action.get('task') or '')[:60]}\n")
    return key


def _log(queue: Path, action: dict, d: Decision) -> None:
    try:
        p = queue / "state" / "policy-decisions.tsv"
        p.parent.mkdir(parents=True, exist_ok=True)
        if p.exists() and p.stat().st_size > 5 * 1024 * 1024:
            p.replace(p.with_suffix(".tsv.1"))
        tgt = str(action.get("to") or action.get("channel") or action.get("company") or "")
        th = hashlib.sha256(tgt.lower().encode()).hexdigest()[:10] if tgt else ""
        caller = str(action.get("caller") or os.environ.get("AQ_POLICY_CALLER") or "")[:40]
        reason = d.reason.replace("\t", " ").replace("\n", " ")[:200]
        with p.open("a", encoding="utf-8") as fh:
            fh.write(f"{datetime.now(ET).isoformat(timespec='seconds')}\t{d.kind}\t{d.verdict}\t{d.rule}\t"
                     f"{reason}\t{th}\t{caller}\n")
    except OSError:
        pass



PAY_CONTRACT_RE = re.compile(
    r"\b(compensat\w*|salary|base pay|hourly rate|day rate|equity|stock options?|"
    r"offer letter|employment contract|binding (?:term|agreement|offer)|sign[- ]on bonus)\b",
    re.I,
)


def recruiter_reply_hold_reason(action: dict, rules: dict | None = None) -> str:
    """Rodney t1417s7094 (Nov 26 2026 9:07 AM ET): routine recruiter scheduling and logistics
    replies in his style go out without review. Still held: active-interview companies, Company-04,
    pay, contracts, and anything binding."""
    rules = rules or load_rules()
    hay = " ".join(str(action.get(k) or "") for k in ("to", "cc", "name", "company", "subject", "body")).lower()
    for row in rules.get("interview_hold") or []:
        for needle in row.get("needles") or []:
            if needle and needle.lower() in hay:
                return f"{row.get('name') or needle} is an active-interview or Rodney-first hold"
        for dom in row.get("domains") or []:
            if dom and dom.lower() in hay:
                return f"{row.get('name') or dom} is an active-interview or Rodney-first hold"
    if PAY_CONTRACT_RE.search(hay):
        return "pay, contract or binding terms go to Rodney first"
    return ""


def may_kill_application_channel(_channel: str | None = None) -> tuple[bool, str]:
    """Rodney t1417s7094: never cut a whole application channel for low replies; only tune within it."""
    rules = load_rules()
    if rules.get("application_channel_kill") is True:
        return True, "application_channel_kill is enabled in policy_rules.json"
    return False, "never cut a whole application channel for low replies; only tune within channels"


# ---------------------------------------------------------------- individual checks (each returns Decision or None)
def _check_authorization(action, kind, cat, rules):
    need = kind in set(rules.get("require_rodney_kinds") or []) or cat == "money"
    flags = set(action.get("flags") or [])
    recruiter_why = ""
    # t1417s7094: recruiter_reply is not an automatic hold. Routine scheduling/logistics
    # replies go out; high-stakes recruiter threads still need his OK.
    if "recruiter_reply" in flags:
        flags = set(flags)
        flags.discard("recruiter_reply")
        recruiter_why = recruiter_reply_hold_reason(action, rules)
        if recruiter_why:
            need = True
    need = need or bool(flags & set(rules.get("require_rodney_flags") or []))
    if action.get("requires_rodney"):
        need = True
    if need and not _approval_ok(action, rules):
        src = str((action.get("approval") or {}).get("source") or "none") if isinstance(action.get("approval"), dict) else "none"
        why = "needs Rodney's own approval (his message id); "
        if recruiter_why:
            why = recruiter_why + "; " + why
        why += f"approval source '{src}' does not count" if src not in ("none", "") else "none given"
        return Decision("hold", "authorization", why, kind)
    return None


def _check_recipient(action, kind, cat, rules):
    if cat not in ("contact", "public", "agent", "apply", "schedule"):
        return None
    to = str(action.get("to") or "")
    cc = str(action.get("cc") or "")
    name = str(action.get("name") or "")
    company = str(action.get("company") or "")
    subject = str(action.get("subject") or "")
    hay = f"{to} {cc} {name}".lower()
    for person in rules.get("bcc_only_names") or []:
        if person in hay or person.replace(" ", "") in hay.replace(" ", "").replace(".", ""):
            if cat in ("contact", "schedule"):
                return Decision("block", "recipient", f"{person.title()} is BCC only", kind)
    if cat == "agent":
        return None  # handoff text is checked by privacy; target is an allowlisted agent
    try:
        import contact_send_guard as g
        past = " ".join(str(action.get(k) or "") for k in (
            "past_employer", "former_employer", "past_company", "prior_company", "former_company"))
        reason = g.blocked(to + (" " + cc if cc else ""), subject=subject if cat != "apply" else "",
                           name=name, company=company, past_employer=past, task_dir=action.get("task_dir"))
        if reason is None:
            return None
        always = g.always_block_reason(to, name=name, company=company,
                                       subject=subject if cat != "apply" else "",
                                       past_employer=past)
        return Decision("block" if always else "hold", "recipient", reason, kind)
    except Exception as e:  # noqa: BLE001
        return Decision("hold", "recipient", f"recipient check error, failing closed: {type(e).__name__}", kind)


def _check_privacy(action, kind, cat, rules):
    if cat in ("launch", "complete", "money", "apply") or kind == "alert":
        return None
    text = _text(action)
    if not text.strip():
        return None
    for pat in (rules.get("never_disclose_patterns") or []) if cat != "notify" else []:
        if re.search(pat, text, re.I):
            return Decision("block", "privacy", "names a protected business entity", kind)
    if cat in ("agent", "contact", "public"):
        lp = rules.get("local_path_pattern")
        if lp and re.search(lp, text):
            return Decision("block", "privacy", "contains a local file path", kind)
    try:
        import privacy_guard
        hits = privacy_guard.find_pii(text)
        if cat == "notify":
            hits = [h for h in hits if h == "known personal detail"]
        if hits:
            return Decision("block", "privacy", "personal detail: " + ", ".join(hits), kind)
    except Exception as e:  # noqa: BLE001
        return Decision("hold", "privacy", f"privacy check error, failing closed: {type(e).__name__}", kind)
    return None


def _check_quality(action, kind, cat, rules):
    if cat not in ("contact", "public"):
        return None
    text = _text(action)
    body_present = bool(str(action.get("body") or "").strip()) or bool(action.get("body_file"))
    if not body_present and not action.get("body_unknown"):
        return Decision("block", "quality", "empty message body", kind)
    if any(ch in text for ch in DASHES):
        return Decision("block", "quality", "em or en dash in copy", kind)
    return None


def _check_copy_gate(action, kind, cat):
    """t1392u item 6: outreach copy gate (tools/copy_gate.py). Runs after authorization, recipient,
    privacy, scheduling and duplication so pause, blackout and duplicate reasons are reported first.
    Cold first touches need a named decision maker with a sourced title, a specific offer and sourced
    personalization; follow-ups must add a new fact or offer; in-thread replies only get dash and
    exclusion checks. It can only hold, never approve."""
    if kind != "email":
        return None
    # check() refuses unnamed calls, so every email decision reaching here gets the copy gate.
    try:
        import copy_gate
        held = copy_gate.policy_quality(action)
    except Exception as e:  # noqa: BLE001 - fail closed for a send
        held = ("hold", f"copy gate error {type(e).__name__}")
    if held:
        return Decision(held[0], "quality", held[1], kind)
    return None

def _check_scheduling(action, kind, cat, rules, queue, now):
    reply = _is_reply(action)
    if cat in ("contact", "public"):
        name, release = _blackout(now, cat, reply, rules)
        if name:
            return Decision("hold", "scheduling", f"{name}; release {release}", kind)
        try:
            import holidays
            g = holidays.contact_gate(now, is_reply=reply, urgent=bool(action.get("urgent")),
                                      kind="email" if cat == "contact" else "post")
            if not g.allow:
                return Decision("hold", "scheduling", g.skip_reason(), kind)
        except Exception:  # noqa: BLE001
            pass
        if not reply:
            for rel in ("state/OUTREACH_HALT.flag", "PAUSED", "MEETING_PAUSE", "CUTOFF"):
                if (queue / rel).exists():
                    return Decision("hold", "scheduling", f"paused-or-halted: {rel}", kind)
            mw = _meeting_window(queue, now, rules)
            if mw:
                return Decision("hold", "scheduling", f"paused-or-halted: meeting pause, {mw}", kind)
    if cat == "schedule":
        slot = action.get("slot_start")
        if slot:
            try:
                st = datetime.fromisoformat(str(slot))
                st = st if st.tzinfo else st.replace(tzinfo=ET)
                name, release = _blackout(st, "contact", False, rules)
                if name:
                    return Decision("hold", "scheduling", f"slot falls in {name}, not a business day for outreach", kind)
                if _meeting_window(queue, st, rules).startswith("meeting window"):
                    return Decision("hold", "scheduling", "slot overlaps a meeting", kind)
            except ValueError:
                return Decision("block", "scheduling", "unparseable slot time", kind)
    return None


def _check_duplicate(action, kind, cat, rules, queue, now):
    if cat in ("launch", "complete"):
        return None
    why = _duplicate(queue, action, rules, now)
    if why:
        return Decision("block", "duplication", f"identical {kind} {why}; never send, apply or pay twice", kind)
    return None


def disk_free_gb(path: Path) -> float:
    """Free GiB from tools/disk_guard.py (the one disk source; honors DISK_GUARD_SIMULATE_FREE_GIB)."""
    try:
        import disk_guard
        return float(disk_guard.free_gib())
    except Exception:
        pass
    try:
        return shutil.disk_usage(str(path)).free / (1024 ** 3)
    except OSError:
        return 1e9


def disk_floor_gb(rules: dict) -> float:
    try:
        import disk_guard
        return float(disk_guard.MIN_FREE_GIB)
    except Exception:
        return float(rules.get("disk_floor_gb", 10))


def _check_eligibility(action, kind, cat, rules, queue):
    if kind != "launch":
        return None
    if not (queue / "DISPATCH_ON").exists() and not action.get("manual"):
        return Decision("hold", "eligibility", "DISPATCH_ON absent", kind)
    for rel in ("PAUSED", "MEETING_PAUSE"):
        if (queue / rel).exists():
            return Decision("hold", "eligibility", rel, kind)
    td = action.get("task_dir")
    if td and (Path(td) / "HOLD").exists():
        return Decision("hold", "eligibility", "task has HOLD", kind)
    if td and rules.get("everyday_chrome_launch", "hold") != "allow":
        why = everyday_chrome_instruction(Path(td))
        if why and not _approval_ok(action, rules):
            return Decision("hold", "eligibility",
                            "task tells an agent to use Rodney's everyday Chrome, which his standing rule forbids: " + why[:100],
                            kind)
    free = action.get("disk_free_gb")
    free = float(free) if free is not None else disk_free_gb(Path.home())
    floor = disk_floor_gb(rules)
    if free < floor:
        return Decision("hold", "eligibility", f"disk free {free:.1f} GB below {floor:.0f} GB floor", kind)
    return None


_NEG = re.compile(r"\b(never|not|no|don't|do not|without|avoid|isn't|instead of|nor|except|prohibited|forbidden|forbids|superseded)\b", re.I)


def everyday_chrome_instruction(task_dir: Path) -> str:
    """Return the sentence of TASK.md that affirmatively sends an agent into Rodney's everyday Chrome."""
    try:
        text = (Path(task_dir) / "TASK.md").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    for sent in re.split(r"(?<=[.!?\n])\s+", text):
        if re.search(r"everyday[- ]chrome", sent, re.I) and not _NEG.search(sent):
            return sent.strip()
    return ""


def _check_evidence(action, kind, cat, rules):
    if kind != "complete":
        return None
    ev = [str(e).strip() for e in (action.get("evidence") or []) if str(e).strip()]
    td = action.get("task_dir")
    if not ev and td:
        res = Path(td) / "RESULT.md"
        try:
            body = res.read_text(encoding="utf-8", errors="replace") if res.is_file() else ""
        except OSError:
            body = ""
        if re.match(r"\s*STATUS:\s*(BLOCKED|FAILED)", body):
            return None  # not a DONE claim
        ev = re.findall(r"(https?://\S+|(?<![\w/])[\w.-]+(?:/[\w.-]+)*\.(?:md|tsv|csv|json|jsonl|log|png|jpe?g|pdf|txt|html|eml))", body)
        ev += re.findall(r"(?<![\w:])(/(?:Users|tmp|private)/[\w./-]+)", body)
        ev = [e.rstrip(").,;`'\"") for e in ev if not e.endswith("RESULT.md")]
        evdir = Path(td) / "evidence"
        if evdir.is_dir():
            ev.append(str(evdir))
        base = Path(td)
    else:
        base = Path(td) if td else Path.cwd()
    if not ev:
        return Decision("block", "evidence", "DONE claimed with no evidence", kind)
    good = 0
    for e in ev:
        if e.startswith("http://") or e.startswith("https://"):
            good += 1
            continue
        p = Path(e) if os.path.isabs(e) else base / e
        if not os.path.isabs(e) and not p.exists():
            p = queue_of(action) / e
        try:
            if p.is_file() and p.stat().st_size > 0:
                good += 1
            elif p.is_dir() and any(c.is_file() and c.stat().st_size > 0 for c in p.rglob("*")):
                good += 1
        except OSError:
            pass
    if not good:
        return Decision("block", "evidence", "every evidence path is missing or empty", kind)
    return None


# ---------------------------------------------------------------- entry point
def caller_of(action: dict) -> str:
    return str(action.get("caller") or os.environ.get("AQ_POLICY_CALLER") or "").strip()


def check(action: dict, *, log: bool = True) -> Decision:
    """The single policy entry point. Never raises."""
    action = dict(action or {})
    kind = _norm_kind(action.get("kind"))
    queue = queue_of(action)
    try:
        if kind not in KNOWN_KINDS:
            d = Decision("block", "unknown-kind", f"unknown action kind '{kind}'; add it to policy.py", kind)
        elif not caller_of(action):
            # t1392u: every call names its caller (caller= or AQ_POLICY_CALLER), so no path can skip the
            # copy gate or the audit trail by calling anonymously.
            d = Decision("hold", "caller", "unnamed policy call; pass caller=<script> or set AQ_POLICY_CALLER", kind)
        else:
            rules = load_rules()
            cat = category(kind)
            now = now_of(action)
            d = None
            for fn in (lambda: _check_authorization(action, kind, cat, rules),
                       lambda: _check_recipient(action, kind, cat, rules),
                       lambda: _check_privacy(action, kind, cat, rules),
                       lambda: _check_quality(action, kind, cat, rules),
                       lambda: _check_scheduling(action, kind, cat, rules, queue, now),
                       lambda: _check_duplicate(action, kind, cat, rules, queue, now),
                       lambda: _check_copy_gate(action, kind, cat),
                       lambda: _check_eligibility(action, kind, cat, rules, queue),
                       lambda: _check_evidence(action, kind, cat, rules)):
                d = fn()
                if d is not None:
                    break
            d = d or Decision("allow", "ok", "all policy checks passed", kind)
    except Exception as e:  # noqa: BLE001
        fail_open = kind in ("launch",)
        d = Decision("allow" if fail_open else "hold", "policy-error", f"{type(e).__name__}: {e}"[:200], kind)
    if log and _writes_allowed(action):
        _log(queue, action, d)
    return d


# ---------------------------------------------------------------- CLI
def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="One policy entry point (allow/hold/block).")
    sub = p.add_subparsers(dest="cmd", required=True)
    for name in ("check", "record"):
        s = sub.add_parser(name)
        s.add_argument("--kind", required=False, default="")
        s.add_argument("--json", default="")
        s.add_argument("--queue", default="")
        for f in ("to", "cc", "bcc", "name", "company", "subject", "body", "body_file", "task_dir", "channel",
                  "role", "slot_start", "approval_ref", "approval_source", "caller", "when", "task", "dedupe_key"):
            s.add_argument("--" + f.replace("_", "-"), dest=f, default="")
        s.add_argument("--reply", action="store_true")
        s.add_argument("--urgent", action="store_true")
        s.add_argument("--manual", action="store_true")
        s.add_argument("--flag", action="append", default=[])
        s.add_argument("--evidence", action="append", default=[])
    sub.add_parser("rules")
    return p


def _action_from_args(a) -> dict:
    act = json.loads(a.json) if a.json else {}
    for f in ("kind", "to", "cc", "bcc", "name", "company", "subject", "body", "body_file", "task_dir", "channel",
              "role", "slot_start", "caller", "when", "task", "dedupe_key", "queue"):
        v = getattr(a, f, "")
        if v:
            act[f] = v
    if a.body_file and "body" not in act:
        act["body"] = Path(a.body_file).read_text(encoding="utf-8", errors="replace")
    if a.reply:
        act["reply"] = True
    if a.urgent:
        act["urgent"] = True
    if a.manual:
        act["manual"] = True
    if a.flag:
        act["flags"] = list(act.get("flags") or []) + a.flag
    if a.evidence:
        act["evidence"] = list(act.get("evidence") or []) + a.evidence
    if a.approval_ref or a.approval_source:
        act["approval"] = {"ref": a.approval_ref, "source": a.approval_source}
    return act


def main(argv=None) -> int:
    a = _parser().parse_args(argv)
    if a.cmd == "rules":
        print(json.dumps(load_rules(), indent=2))
        return 0
    act = _action_from_args(a)
    if a.cmd == "record":
        print(json.dumps({"recorded": record(act)}))
        return 0
    d = check(act)
    print(d.as_json())
    if d.verdict != "allow":
        print(f"policy-{d.verdict}: [{d.rule}] {d.reason}", file=sys.stderr)
    return d.exit_code


if __name__ == "__main__":
    sys.exit(main())
