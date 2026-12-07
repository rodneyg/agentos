#!/usr/bin/env python3
"""Rebuild state/waiting_on_rodney.json from Mini-side sources.

Auto entries come from the Needs Rodney tab and an active AGENT-QUESTION
alert that still passes the Nov 27 human-only gate. Unapproved held/
folders are not imported as asks (approve-or-skip-held is not human-only). Manual entries (gmail, slack, cos,
calendar, or anything with manual=true) are preserved across refreshes.
Overrides keyed by id are also preserved so a resolved or stale flag
survives the next rebuild.

t1761u escalation standard (Rodney, Nov 30 2026): Rodney is the last resort.
Every item carries an audit_class (execute_now, recover_delegate,
external_wait, human_only). Only human_only items that pass the 5-step gate
and carry all 5 required escalation fields stay status=open (shown to him).
execute_now / recover_delegate become returned_to_execution and count as
false escalations; external_wait stays with the named owner. Unaudited or
incomplete human-only asks become needs_gate_fields (not shown to Rodney)
until the responsible agent fills the fields. Five metrics are tracked in
this same state file (metrics, metrics_daily, escalation_ledger).

Environment:
  AQ_ROOT  queue root (default: ~/agent-queue)

Usage:
  python3 tools/refresh_waiting_on_rodney.py
  python3 tools/refresh_waiting_on_rodney.py --dry-run
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import re
import tempfile
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from needs_rodney_guard import classify as classify_ask

ET = ZoneInfo("America/Detroit")
SCHEMA_VERSION = 1
AUTO_SOURCES = {"mini-tab", "mini-alert", "mini-held"}
SLUG_RE = re.compile(r"[^a-z0-9]+")

# t1761u (Nov 30 2026) escalation gate
AUDIT_CLASSES = {
    "execute_now": "Agent can execute now",
    "recover_delegate": "Agent can recover or delegate",
    "external_wait": "Waiting on an external party",
    "human_only": "Genuine human-only action",
}
FALSE_ESCALATION_CLASSES = {"execute_now", "recover_delegate"}
# Only these bases may keep an item in front of Rodney.
HUMAN_ONLY_BASES = {
    "authenticator",          # unavailable biometric / passkey / authenticator on his device
    "identity_check",         # identity verification only he can pass
    "legal_signature",        # legally binding signature or new legal agreement
    "new_spending",           # spending beyond authorized limits
    "new_personal_authority", # decision needing new personal authority
    "personal_presence",      # he must personally attend or perform (interview, take-home)
}
ESCALATION_FIELDS = (
    "only_rodney_action",          # 1) exact action only Rodney can perform
    "why_no_agent",                # 2) why no authorized agent or tool can do it
    "alternatives_checked",        # 3) alternatives already checked or attempted
    "one_step_link",               # 4) direct https link or "one-step: ..."
    "independent_work_continues",  # 5) confirmation other work continues
)
GATE_STEPS = (
    "searched_records",             # memory, decisions, email, texts, files, services
    "checked_agents_tools",         # any agent or tool that can do it
    "checked_standing_permissions", # never re-ask granted approval
    "attempted_execution",          # API, browser, GUI, terminal, another agent
    "attempted_recovery",           # Mini Ops or another worker after a failure
)
AUDIT_KEYS = (
    "audit_class", "owner", "human_only_basis", "outcome", "resolved_by",
    "audited_at_et", "action_taken", "gate_steps", "conditional_on",
) + ESCALATION_FIELDS



def passes_human_only_gate(item: dict) -> bool:
    """Keep only asks the Nov 27 gate still allows through to Rodney."""
    question = (item.get("rodney_must_do") or item.get("who_what") or "").strip()
    context = " ".join(
        part for part in (
            item.get("who_what") or "",
            item.get("link") or "",
            item.get("task") or "",
            item.get("note") or "",
        ) if part
    )
    if not question:
        return False
    try:
        decision = classify_ask(question, context)
    except Exception:
        return True
    return decision.action == "ALLOW"


def maybe_refresh(root: Path | None = None, max_age_min: int = 45) -> dict | None:
    """Rebuild waiting_on_rodney.json when it is missing or older than max_age_min.

    Used by the operating loop so the list does not go stale after night-watch
    unloads. Failures return None and never raise.
    """
    root = root or queue_root()
    path = root / "state" / "waiting_on_rodney.json"
    try:
        if path.is_file():
            age_min = (now_et().timestamp() - path.stat().st_mtime) / 60.0
            if age_min < max_age_min:
                return None
        return refresh(root)
    except Exception:
        return None

def queue_root() -> Path:
    return Path(os.environ.get("AQ_ROOT") or Path.home() / "agent-queue")


def now_et() -> datetime:
    return datetime.now(ET)


def now_et_str() -> str:
    return now_et().strftime("%Y-%m-%d %H:%M ET")


def slug(text: str, limit: int = 48) -> str:
    s = SLUG_RE.sub("-", (text or "").lower()).strip("-")
    return (s[:limit] or "item").strip("-")



def parse_since(value: str, now: datetime | None = None) -> datetime | None:
    raw = (value or "").strip()
    if not raw:
        return None
    now = now or now_et()
    # Date only
    for fmt in ("%Y-%m-%d", "%Y-%m-%d %H:%M ET", "%Y-%m-%d %H:%M:%S ET",
                "%Y-%m-%d %H:%M EST", "%Y-%m-%d %H:%M:%S EST",
                "%Y-%m-%d %H:%M EDT", "%Y-%m-%d %H:%M:%S EDT"):
        try:
            dt = datetime.strptime(raw.replace("  ", " "), fmt)
            return dt.replace(tzinfo=ET)
        except ValueError:
            continue
    # Asked-at style: 2026-11-20 16:45 ET
    m = re.match(r"(\d{4}-\d{2}-\d{2})(?:\s+(\d{1,2}:\d{2}(?::\d{2})?))?", raw)
    if m:
        try:
            clock = m.group(2) or "00:00"
            if clock.count(":") == 1:
                clock += ":00"
            dt = datetime.strptime(f"{m.group(1)} {clock}", "%Y-%m-%d %H:%M:%S")
            return dt.replace(tzinfo=ET)
        except ValueError:
            return None
    return None


def days_waiting(since: str, now: datetime | None = None) -> int | None:
    parsed = parse_since(since, now=now)
    if not parsed:
        return None
    now = now or now_et()
    delta = now.date() - parsed.date()
    return max(0, delta.days)


def tsv_asked_at(root: Path) -> dict[str, str]:
    """Map task id -> earliest open asked_at stamp."""
    path = root / "needs-rodney.tsv"
    if not path.is_file():
        return {}
    out: dict[str, str] = {}
    with path.open(newline="") as f:
        for row in csv.DictReader(f, delimiter="\t"):
            status = (row.get("status") or "").strip().lower()
            if status not in {"open", "pending"} and not status.startswith("open") and not status.startswith("pending"):
                continue
            task = (row.get("task") or "").strip()
            asked = (row.get("asked_at_et") or "").strip()
            if task and asked and task not in out:
                out[task] = asked
    return out


def priority_rank(item: dict) -> int:
    """1 is highest cost of forgetting, 4 is lowest."""
    if item.get("priority_rank") in (1, 2, 3, 4):
        # Honor a manual pin unless stale
        if not item.get("stale") and item.get("status") == "open":
            pass
    cost = (item.get("cost_rank") or "").lower()
    source = item.get("source") or ""
    category = (item.get("category") or "").lower()
    text = f"{item.get('who_what') or ''} {item.get('rodney_must_do') or ''}".lower()
    deadline = (item.get("deadline") or "")
    if item.get("stale") or item.get("status") in {"resolved", "stale"}:
        return 4
    if cost == "high":
        return 1
    if any(k in text for k in ("benefits", "hardship", "unemployment", "edd", "insurance", "company-04 trial", "company-09", "hiringcafe", "Person-51", "contact07")):
        return 1
    if cost == "medium" or "deadline" in text.lower() or deadline:
        return 2
    if source in {"calendar", "alert", "mini-alert"}:
        return 2
    if category in {"legal_signature", "id_or_passkey", "fact_only_he_knows", "send_in_his_name"}:
        return 3
    if source == "mini-held":
        return 3
    if category == "purchase":
        return 4
    if cost == "low":
        return 4
    return 3


def annotate(item: dict, asked_at: dict[str, str] | None = None) -> dict:
    out = dict(item)
    asked_at = asked_at or {}
    if not out.get("since"):
        task = (out.get("task") or "").strip()
        if task and task in asked_at:
            out["since"] = asked_at[task]
    out["days_waiting"] = days_waiting(out.get("since") or "")
    # Do not overwrite a manual pin already in 1-4 unless missing
    if out.get("priority_rank") not in (1, 2, 3, 4):
        out["priority_rank"] = priority_rank(out)
    else:
        # still recompute if stale/resolved should drop to 4
        if out.get("stale") or out.get("status") in {"resolved", "stale"}:
            out["priority_rank"] = 4
    return out


def load_json(path: Path) -> dict:
    if not path.is_file():
        return {"schema_version": SCHEMA_VERSION, "overrides": {}, "items": []}
    try:
        data = json.loads(path.read_text())
    except (OSError, json.JSONDecodeError):
        return {"schema_version": SCHEMA_VERSION, "overrides": {}, "items": []}
    if not isinstance(data, dict):
        return {"schema_version": SCHEMA_VERSION, "overrides": {}, "items": []}
    data.setdefault("overrides", {})
    data.setdefault("items", [])
    return data


def is_manual(item: dict) -> bool:
    if item.get("manual") is True:
        return True
    return (item.get("source") or "") not in AUTO_SOURCES


def item_id(source: str, key: str) -> str:
    return f"{source}:{key}"



def is_noninterview_draft_approval(item: dict) -> bool:
    """Standing rule (t1752u-t1754u, Nov 30): do not ask Rodney to reapprove
    non-interview Gmail drafts or actions already authorized by standing
    instructions. Interview / take-home / recruiter-reply asks still go through.
    """
    blob = " ".join(
        part for part in (
            item.get("id") or "",
            item.get("who_what") or "",
            item.get("rodney_must_do") or "",
            item.get("source") or "",
        ) if part
    ).lower()
    if "interview" in blob or "take-home" in blob or "recruiter" in blob or "assessment" in blob:
        return False
    draftish = (
        "gmail-draft" in blob
        or "unsent gmail draft" in blob
        or "leftover gmail draft" in blob
        or ("draft" in blob and "approv" in blob and "gmail" in blob)
    )
    return bool(draftish)


def apply_override(item: dict, overrides: dict) -> dict:
    ov = overrides.get(item.get("id")) or {}
    if not ov:  # t2012u: ids moved to ticket+category; keep decisions recorded under the old per-wording ids
        for lid in item.get("legacy_ids") or []:
            if overrides.get(lid):
                ov = overrides[lid]
                break
    if not ov:
        return item
    out = dict(item)
    for key in ("stale", "status", "agent_can_finish", "rodney_must_do", "who_what", "note") + AUDIT_KEYS:
        if key in ov:
            out[key] = ov[key]
    return out


def _filled(value) -> bool:
    if isinstance(value, (list, tuple, dict)):
        return bool(value)
    if isinstance(value, bool):
        return value
    return bool(str(value or "").strip())


def gate_missing(item: dict) -> list[str]:
    """Return what a human-only escalation still lacks under t1761u."""
    missing = [f for f in ESCALATION_FIELDS if not _filled(item.get(f))]
    link = str(item.get("one_step_link") or "").strip()
    if "one_step_link" not in missing and not (
        link.startswith("https://") or link.lower().startswith("one-step:")
    ):
        missing.append("one_step_link:https-or-one-step")
    if item.get("human_only_basis") not in HUMAN_ONLY_BASES:
        missing.append("human_only_basis")
    steps = item.get("gate_steps") or {}
    for step in GATE_STEPS:
        if not _filled(steps.get(step) if isinstance(steps, dict) else None):
            missing.append(f"gate_step:{step}")
    return missing


def enforce_gate(item: dict) -> dict:
    """Apply the t1761u 4-way classification and 5-field gate to one item."""
    out = dict(item)
    status = (out.get("status") or "open").strip()
    cls = (out.get("audit_class") or "").strip()
    out["audit_label"] = AUDIT_CLASSES.get(cls, "Unaudited")
    if out.get("stale") or status not in {"open", "needs_gate_fields"}:
        return out
    if cls in FALSE_ESCALATION_CLASSES:
        out["status"] = "returned_to_execution"
        out["escalation_valid"] = False
        out.pop("gate_missing", None)
        return out
    if cls == "external_wait":
        out["status"] = "external_wait"
        out["escalation_valid"] = False
        out.pop("gate_missing", None)
        return out
    missing = gate_missing(out)
    try:  # Dec 5 2026 t2337u: also needs the escalation gate's proof (failing step + fallbacks tried) or a cleared ask
        import escalation_gate as _eg
        ok, why = _eg.waiting_item_ok(queue_root(), out)
        if not ok:
            missing = list(missing) + ["escalation_gate:" + why]
    except Exception:
        pass
    if missing:
        # Not shown to Rodney until the responsible agent completes the gate.
        out["status"] = "needs_gate_fields"
        out["escalation_valid"] = False
        out["gate_missing"] = missing
    else:
        out["status"] = "open"
        out["escalation_valid"] = True
        out.pop("gate_missing", None)
    return out


def _hours_between(start: str, end: str) -> float:
    a = parse_since(start or "")
    b = parse_since(end or "")
    if not a or not b:
        return 0.0
    return round(max(0.0, (b - a).total_seconds() / 3600.0), 1)


def update_ledger(existing: dict, items: list[dict], now_str: str) -> dict:
    """Cumulative per-item record so metrics survive items leaving the list."""
    ledger = dict(existing.get("escalation_ledger") or {})
    for it in items:
        cls = it.get("audit_class")
        if not cls or not it.get("id"):
            continue
        entry = dict(ledger.get(it["id"]) or {})
        entry.setdefault("first_seen_et", it.get("since") or now_str)
        entry["who_what"] = (it.get("who_what") or "")[:160]
        if entry.get("audit_class") != cls:
            entry["audit_class"] = cls
            entry["classified_at_et"] = it.get("audited_at_et") or now_str
        if cls in FALSE_ESCALATION_CLASSES and "hours_lost" not in entry:
            entry["hours_lost"] = _hours_between(entry["first_seen_et"], entry.get("classified_at_et") or now_str)
        resolved_by = (it.get("resolved_by") or "").strip().lower()
        if resolved_by:
            entry["resolved_by"] = resolved_by
        if it.get("outcome"):
            entry["outcome"] = str(it["outcome"])[:240]
        entry["status"] = it.get("status")
        ledger[it["id"]] = entry
    return ledger


def compute_metrics(items: list[dict], ledger: dict, now_str: str) -> dict:
    entries = list(ledger.values())
    by_rodney = lambda e: (e.get("resolved_by") or "") == "rodney"
    return {
        "as_of_et": now_str,
        "genuine_human_only_escalations": sum(
            1 for i in items
            if i.get("status") == "open" and i.get("escalation_valid") and i.get("audit_class") == "human_only"
        ),
        "false_escalations_agents_could_handle": sum(
            1 for e in entries if e.get("audit_class") in FALSE_ESCALATION_CLASSES
        ),
        "tasks_completed_without_rodney": sum(
            1 for e in entries if e.get("status") == "resolved" and not by_rodney(e)
        ),
        "hours_lost_waiting_unnecessarily": round(sum(
            float(e.get("hours_lost") or 0) for e in entries if e.get("audit_class") in FALSE_ESCALATION_CLASSES
        ), 1),
        "outcomes_advanced_autonomously": sum(
            1 for e in entries if e.get("outcome") and not by_rodney(e)
        ),
        "needs_gate_fields": sum(1 for i in items if i.get("status") == "needs_gate_fields"),
        "external_waits": sum(1 for i in items if i.get("status") == "external_wait"),
        "returned_to_execution_open": sum(1 for i in items if i.get("status") == "returned_to_execution"),
    }


def read_tab(root: Path) -> list[dict]:
    path = root / "needs-rodney-tab.tsv"
    if not path.is_file():
        return []
    items = []
    seen_ids: dict[str, dict] = {}
    with path.open(newline="") as f:
        rows = csv.DictReader(f, delimiter="\t")
        for row in rows:
            ask = (row.get("exact_ask") or "").strip()
            if not ask:
                continue
            src = (row.get("source") or "tab").strip()
            link = (row.get("link") or "").strip()
            deadline = (row.get("deadline") or "").strip()
            category = (row.get("category") or "").strip()
            # t2012u (Dec 3 2026): one ticket raising the same kind of ask in three wordings produced three
            # items (T-...550159 scan-quota purchase). Key by ticket + category when a category is set.
            iid = item_id("mini-tab", f"{src}:{slug(category)}" if category else f"{src}:{slug(ask)}")
            if iid in seen_ids:
                prev = seen_ids[iid]
                if link and link not in (prev.get("link") or ""):
                    prev["link"] = ((prev.get("link") or "") + " " + link).strip()
                    prev["who_what"] = prev["who_what"] + f" {link}"
                prev["duplicate_asks"] = prev.get("duplicate_asks", 1) + 1
                prev.setdefault("legacy_ids", []).append(item_id("mini-tab", f"{src}:{slug(ask)}"))
                continue
            one_line = ask
            if "Link:" in one_line:
                one_line = one_line.split("Link:", 1)[0].strip()
            if deadline:
                one_line = f"{one_line} Deadline: {deadline}."
            items.append({
                "id": iid,
                "source": "mini-tab",
                "who_what": f"{category or 'needs Rodney'} ({src})" + (f" {link}" if link else ""),
                "rodney_must_do": one_line,
                "since": "",
                "agent_can_finish": "no",
                "stale": False,
                "status": "open",
                "manual": False,
                "category": category,
                "link": link,
                "deadline": deadline,
                "task": src,
                "legacy_ids": [item_id("mini-tab", f"{src}:{slug(ask)}")] if category else [],
            })
            seen_ids[iid] = items[-1]
    return items


def read_alert(root: Path) -> list[dict]:
    flag = root / "ALERT-AGENT-QUESTION.flag"
    text_path = root / "ALERT-AGENT-QUESTION.txt"
    if not flag.is_file():
        return []
    body = ""
    if text_path.is_file():
        body = text_path.read_text(errors="replace").strip()
    else:
        body = flag.read_text(errors="replace").strip()
    # Prefer the question line.
    question = body
    for line in body.splitlines():
        if "Uncovered" in line or "needs a human" in line or "?" in line:
            question = line.strip()
            break
    return [{
        "id": item_id("mini-alert", "agent-question"),
        "source": "mini-alert",
        "who_what": "Active AGENT-QUESTION alert",
        "rodney_must_do": question[:300],
        "since": "",
        "agent_can_finish": "no",
        "stale": False,
        "status": "open",
        "manual": False,
    }]


def read_held(root: Path) -> list[dict]:
    """Held folders are not Needs-Rodney asks (Nov 27 2026).

    Unapproved held work is routed by standing rules, not by asking Rodney to
    approve or skip each folder. Approved held folders were already ignored.
    """
    return []


def merge(existing: dict, auto_items: list[dict]) -> dict:
    overrides = dict(existing.get("overrides") or {})
    old_items = existing.get("items") or []
    preserved = []
    seen = set()
    for item in old_items:
        if not isinstance(item, dict) or not item.get("id"):
            continue
        if is_manual(item):
            merged = apply_override(item, overrides)
            if is_noninterview_draft_approval(merged) and (merged.get("status") or "open") == "open":
                merged = dict(merged)
                merged["status"] = "resolved"
                merged["agent_can_finish"] = "yes"
                merged["note"] = (merged.get("note") or "") + (
                    " Resolved Nov 30 2026: standing rule, do not re-ask Rodney to approve non-interview Gmail drafts."
                )
                overrides.setdefault(merged["id"], {})
                overrides[merged["id"]] = {**overrides.get(merged["id"], {}), "status": "resolved"}
            preserved.append(merged)
            seen.add(merged["id"])
    auto_out = []
    for item in auto_items:
        iid = item["id"]
        if iid in seen:
            continue
        auto_out.append(apply_override(item, overrides))
        seen.add(iid)
    return {
        "schema_version": SCHEMA_VERSION,
        "generated_at_et": now_et_str(),
        "overrides": overrides,
        "items": preserved + auto_out,
    }


def atomic_write(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = json.dumps(data, indent=2, ensure_ascii=True) + "\n"
    fd, tmp = tempfile.mkstemp(prefix="waiting_on_rodney.", suffix=".json", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w") as f:
            f.write(raw)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise



def reclassify_false_escalations(items: list, overrides: dict) -> list:
    """t1789u: re-run classify on still-open items, including manual ones.

    Manual entries used to be preserved forever even when tools had not been
    checked or agents could already finish the work. Rejected items are returned
    to execution (or marked resolved if already handled / not due).
    """
    out = []
    for it in items:
        row = dict(it)
        status = (row.get("status") or "open").strip()
        if row.get("stale") or status not in {"open", "needs_gate_fields"}:
            out.append(row)
            continue
        # Leave already-classified audit classes to enforce_gate.
        if (row.get("audit_class") or "").strip() in FALSE_ESCALATION_CLASSES | {"external_wait"}:
            out.append(row)
            continue
        question = (row.get("rodney_must_do") or row.get("who_what") or "").strip()
        context = " ".join(
            part for part in (
                row.get("who_what") or "",
                row.get("link") or "",
                row.get("task") or "",
                row.get("note") or "",
                row.get("alternatives_checked") and (
                    " ".join(row["alternatives_checked"])
                    if isinstance(row.get("alternatives_checked"), list)
                    else str(row.get("alternatives_checked"))
                ) or "",
            ) if part
        )
        if not question:
            out.append(row)
            continue
        try:
            decision = classify_ask(question, context)
        except Exception:
            out.append(row)
            continue
        if decision.action == "ALLOW" or decision.reason not in {
            "instinct_unqueried", "agent_doable", "already_handled_or_not_due",
        }:
            out.append(row)
            continue
        new_status = "resolved" if decision.reason == "already_handled_or_not_due" else "returned_to_execution"
        note = (
            (row.get("note") or "").strip()
            + ((" | " if row.get("note") else "")
               + f"t1789u classify({decision.reason}): {decision.default or decision.reason}")
        )
        row["status"] = new_status
        row["stale"] = True
        row["escalation_valid"] = False
        row["note"] = note
        row["agent_can_finish"] = f"yes: {decision.default or decision.reason}"
        oid = row.get("id")
        if oid:
            overrides[oid] = {
                **overrides.get(oid, {}),
                "status": new_status,
                "stale": True,
                "note": note,
                "agent_can_finish": row["agent_can_finish"],
            }
        out.append(row)
    return out


def refresh(root: Path | None = None, dry_run: bool = False) -> dict:
    root = root or queue_root()
    state_path = root / "state" / "waiting_on_rodney.json"
    existing = load_json(state_path)
    auto = [it for it in (read_tab(root) + read_alert(root) + read_held(root)) if passes_human_only_gate(it)]
    data = merge(existing, auto)
    # Drop leftover auto held-asks from older refreshes that predate the Nov 27 gate.
    data["items"] = [
        it for it in data["items"]
        if not (
            (it.get("source") == "mini-held" and not it.get("manual"))
            or (
                not it.get("manual")
                and (it.get("source") or "") in AUTO_SOURCES
                and it.get("status") == "open"
                and not it.get("stale")
                and not passes_human_only_gate(it)
            )
        )
    ]
    data["items"] = reclassify_false_escalations(data["items"], data.setdefault("overrides", {}))
    asked = tsv_asked_at(root)
    data["items"] = [enforce_gate(annotate(item, asked)) for item in data["items"]]
    stamp = data.get("generated_at_et") or now_et_str()
    data["escalation_ledger"] = update_ledger(existing, data["items"], stamp)
    data["metrics"] = compute_metrics(data["items"], data["escalation_ledger"], stamp)
    daily = dict(existing.get("metrics_daily") or {})
    daily[stamp[:10]] = data["metrics"]
    data["metrics_daily"] = {k: daily[k] for k in sorted(daily)[-60:]}
    # Stable nudge order: priority, then days waiting (longest first), then id
    data["items"].sort(key=lambda i: (
        i.get("priority_rank") if isinstance(i.get("priority_rank"), int) else 9,
        -(i.get("days_waiting") or 0),
        i.get("id") or "",
    ))
    if not dry_run:
        atomic_write(state_path, data)
    return data


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    data = refresh(dry_run=args.dry_run)
    open_items = [i for i in data["items"] if i.get("status") == "open" and not i.get("stale")]
    print(f"wrote {len(data['items'])} items ({len(open_items)} open) at {data['generated_at_et']}")
    m = data.get("metrics") or {}
    print("t1761u metrics: " + ", ".join(f"{k}={v}" for k, v in m.items() if k != "as_of_et"))
    for item in open_items:
        if not item.get("escalation_valid"):
            print(f"GATE FAIL (still open without 5 fields): {item.get('id')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
