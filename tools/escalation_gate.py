#!/usr/bin/env python3
"""Hard escalation gate: no task is handed back to Rodney without proof the fallbacks were tried.

Rodney, Dec 5 2026 9:18 AM ET (t2337u): "Before any bot hands a task back to me, it must state the exact failing
step and prove it already attempted all viable fallback tools (regular Chrome, Codex, LastPass, connectors, or
your browser)." Enforced in code, not in markdown.

A handback is allowed only when it carries
  failing_step      the exact step that failed (concrete, not "blocked" or "needs Rodney")
  fallbacks_tried   list of {tool, result, evidence}; result is failed|blocked|error|not_viable;
                    evidence is a log path that exists, a URL, or a quoted error (20+ chars);
                    not_viable needs a concrete reason as evidence (codex cannot be not_viable unless it is down)
  covering the viable set for that step (always codex; web/browser/login steps add regular_chrome and
  grok_bot_box_browser; credential steps add lastpass; API/email/Slack/etc. steps add connectors;
  at least two distinct tools in every case),
or a human-only gate with a reason: 2fa_device, spend_over_25, deletion, legal_identity.

A rejected handback becomes a reroute ticket (task_handoff.write + route, or a staged ticket) and never reaches
Rodney. After REROUTE_CAP rejections for one task the handback passes once, stamped UNPROVEN, so he is not left blind.

Gated paths: needs_rodney_guard.append_ask/gate_alert (needs-rodney.tsv, Board blocker, ALERT texts via
raise_alert), slack_post/slack_rate (#needs-rodney), send_text.py + imsg_send.sh (texts to Rodney),
attempts.needs_attention (NEEDS_ATTENTION), self_recovery.exhaust (NEEDS_HUMAN parked), refresh_waiting_on_rodney.

CLI:
  escalation_gate.py check --task T-1 --failing-step "..." --fallback "codex|failed|/path/log" [--human-only kind:reason]
  escalation_gate.py record --task T-1 --tool codex --result failed --evidence /path/log   (log a fallback as you go)
  escalation_gate.py attach <ticket-dir> --failing-step ... --fallback ...                  (writes ESCALATION.json)
  escalation_gate.py text-check --to rodney-self --body-file F                              (used by imsg_send.sh)
  escalation_gate.py dry-run                                                                (one bad, one good, throwaway queue)
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import re
import sys
import tempfile
from dataclasses import dataclass, field, asdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
QUEUE = Path(os.environ.get("AGENT_QUEUE") or Path.home() / "agent-queue")
REROUTE_CAP = 3
EVIDENCE_MIN = 20
REASON_MIN = 15
RESULTS = {"failed", "blocked", "error", "not_viable"}
HUMAN_ONLY = {"2fa_device", "spend_over_25", "deletion", "legal_identity"}

ALIASES = {
    "regular_chrome": ("regular chrome", "regular_chrome", "everyday chrome", "rodney chrome", "regular mini chrome", "desktop_guard"),
    "codex": ("codex", "chatgpt", "codex desktop", "handoff"),
    "lastpass": ("lastpass", "last pass"),
    "connectors": ("connector", "connectors", "mcp", "gmail connector", "slack connector", "api"),
    "grok_bot_box_browser": ("grok bot box browser", "grok_bot_box_browser", "box browser", "grok bot browser", "grok browser", "your browser"),
}
EXTRA_TOOLS = ("claude", "gemini", "instinct", "agent_chrome", "agent-parallel", "browser-parallel", "muse", "screen")

WEB_RX = re.compile(r"\b(browser|web ?site|webpage|page|portal|form|chrome|sign[- ]?in|log[- ]?in|login|checkout|dashboard|app store connect|squire|linkedin|x\.com|website|click|captcha)\b", re.I)
CRED_RX = re.compile(r"\b(sign[- ]?in|log[- ]?in|login|password|credential|2fa|passkey|account|auth|session|cookie|token expired)\b", re.I)
API_RX = re.compile(r"\b(api|email|gmail|slack|calendar|drive|linear|notion|stripe|github|vercel|connector|mcp|twitter|x\.com|webhook|oauth)\b", re.I)
GENERIC_STEP_RX = re.compile(r"^\W*(blocked|failed|stuck|needs? (rodney|human|approval|attention)|cannot (proceed|continue)|unknown|n/?a|tbd|error|waiting( on rodney)?)\W*$", re.I)
# Text that asks Rodney to do or decide something. System status text must not match.
HANDBACK_RX = re.compile(
    r"\b(needs? you|need you to|needs? rodney|waiting on (you|rodney)|your turn|over to you|"
    r"please (sign|log|approve|confirm|tap|reply|decide|click|enter|complete|verify|send)|"
    r"can you (sign|log|approve|confirm|tap|reply|decide|click|enter|complete|verify)|"
    r"(sign|log) in (to|with|on)|approve (it|this|the)|reply (yes|ok|with)|tap (approve|allow|yes)|"
    r"(only|just) you can|human[- ]only|"
    r"you (need|have|must) to)\b", re.I)


@dataclass
class Verdict:
    allowed: bool
    reason: str
    missing: list = field(default_factory=list)
    problems: list = field(default_factory=list)
    required: list = field(default_factory=list)
    human_only: str = ""
    unproven: bool = False
    gate_id: str = ""

    def as_dict(self):
        return asdict(self)


def now_et() -> dt.datetime:
    try:
        from zoneinfo import ZoneInfo
        return dt.datetime.now(ZoneInfo("America/Detroit"))
    except Exception:
        return dt.datetime.now()


def stamp() -> str:
    return now_et().strftime("%Y-%m-%d %H:%M:%S ET")


def enabled(queue=None) -> bool:
    """On for the real queue; throwaway test queues opt in with AQ_ESCALATION_GATE=1; 0 turns it off."""
    flag = os.environ.get("AQ_ESCALATION_GATE", "").strip()
    if flag == "0":
        return False
    if flag == "1":
        return True
    try:
        return Path(queue or QUEUE).resolve() == (Path.home() / "agent-queue").resolve()
    except OSError:
        return False


def _state(queue) -> Path:
    p = Path(queue or QUEUE) / "state"
    p.mkdir(parents=True, exist_ok=True)
    return p


def epoch(queue=None) -> float:
    """Handbacks asked before the gate was installed are grandfathered."""
    p = _state(queue) / "escalation-gate.epoch"
    if not p.exists():
        p.write_text(f"{now_et().timestamp():.0f}\t{stamp()}\n")
    try:
        return float(p.read_text().split()[0])
    except (ValueError, IndexError):
        return 0.0


def _append(path: Path, row: dict) -> None:
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, sort_keys=True, default=str) + "\n")


def _rows(path: Path) -> list:
    out = []
    try:
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                out.append(json.loads(line))
            except ValueError:
                pass
    except OSError:
        pass
    return out


def norm_tool(raw: str) -> str:
    t = (raw or "").strip().lower().replace("-", " ").replace("_", " ")
    for canon, names in ALIASES.items():
        for n in names:
            n2 = n.replace("_", " ").replace("-", " ")
            if t == n2 or (len(n2) > 4 and n2 in t):
                return canon
    for x in EXTRA_TOOLS:
        if x.replace("-", " ").replace("_", " ") in t:
            return x.replace(" ", "_")
    return t.replace(" ", "_")


def parse_fallback(spec: str) -> dict:
    parts = [p.strip() for p in (spec or "").split("|", 2)]
    parts += [""] * (3 - len(parts))
    return {"tool": parts[0], "result": parts[1], "evidence": parts[2]}


def required_tools(failing_step: str, context: str = "") -> list:
    text = f"{failing_step} {context}"
    req = {"codex"}
    if WEB_RX.search(text):
        req |= {"regular_chrome", "grok_bot_box_browser"}
    if CRED_RX.search(text):
        req |= {"lastpass"}
    if API_RX.search(text):
        req |= {"connectors"}
    return sorted(req)


def _evidence_problem(tool: str, result: str, evidence: str, queue) -> str:
    ev = (evidence or "").strip()
    if result == "not_viable":
        if len(ev) < REASON_MIN:
            return f"{tool}: not_viable needs a concrete reason (>= {REASON_MIN} chars)"
        if tool == "codex" and not ((Path(queue or QUEUE) / "ALERT-CODEX-DOWN.flag").exists()
                                    or re.search(r"quota|usage limit|rate limit|down|offline|ALERT-CODEX-DOWN", ev, re.I)):
            return "codex: not_viable only when Codex is down or out of quota; name it"
        return ""
    if re.match(r"https?://\S{6,}", ev):
        return ""
    if ev.startswith(("/", "~", "state/", "handoffs/", "ready/", "running/", "held/", "completed/", "logs/")):
        p = Path(ev.split(":")[0].split("#")[0]).expanduser()
        if not p.is_absolute():
            p = Path(queue or QUEUE) / p
        if p.exists():
            return ""
        return f"{tool}: evidence path does not exist: {ev[:80]}"
    if len(ev) >= EVIDENCE_MIN and re.search(r"error|fail|denied|refus|unavailable|timeout|timed out|expired|blocked|not signed|signed out|403|401|404|429|500|no such|cannot|can't|couldn't|unable", ev, re.I):
        return ""
    return f"{tool}: evidence must be a log path that exists, a URL, or a quoted error (>= {EVIDENCE_MIN} chars)"


def ledger_fallbacks(queue, task: str) -> list:
    if not task:
        return []
    return [r for r in _rows(_state(queue) / "fallbacks-tried.jsonl") if r.get("task") == task]


def record_fallback(queue, task: str, tool: str, result: str, evidence: str) -> dict:
    row = {"at": stamp(), "task": task, "tool": tool, "result": result, "evidence": evidence}
    _append(_state(queue) / "fallbacks-tried.jsonl", row)
    return row


def derive_from_attempts(directory) -> list:
    """Fallbacks proven by the ticket's own attempt history: lane per attempt, evidence = that attempt's verify.log."""
    d = Path(directory)
    out = []
    try:
        data = json.loads((d / "attempts.json").read_text())
    except (OSError, ValueError):
        return out
    lane_tool = {"headless": "codex", "screen": "regular_chrome", "claude": "claude", "gemini": "gemini",
                 "browser-parallel": "agent_chrome"}
    for a in data.get("attempts", []):
        if a.get("stage") not in ("RUN_FAILED", "VERIFY_FAILED", "BLOCKED", "NEEDS_ATTENTION"):
            continue
        tool = lane_tool.get(str(a.get("lane") or "").lower())
        ev = a.get("verify_log") or a.get("evidence") or ""
        p = d / ev
        if tool and ev and p.exists():
            out.append({"tool": tool, "result": "failed", "evidence": str(p)})
    return out


def load_ticket_payload(directory) -> dict:
    try:
        return json.loads((Path(directory) / "ESCALATION.json").read_text())
    except (OSError, ValueError):
        return {}


def evaluate(payload, queue=None, task: str = "", context: str = "", extra_fallbacks=None) -> Verdict:
    """payload: {failing_step, fallbacks_tried: [{tool,result,evidence}], human_only: {kind, reason, amount?}}"""
    payload = payload or {}
    step = " ".join(str(payload.get("failing_step") or "").split())
    problems = []
    if len(step) < 20 or len(step.split()) < 4 or GENERIC_STEP_RX.match(step):
        return Verdict(False, "failing_step_missing", problems=["state the exact failing step (what you tried, on which tool or page, and how it failed)"])
    ho = payload.get("human_only")
    if ho:
        kind = str(ho.get("kind") or "").strip().lower()
        reason = " ".join(str(ho.get("reason") or "").split())
        if kind not in HUMAN_ONLY:
            return Verdict(False, "human_only_kind_invalid", problems=[f"human_only.kind must be one of {sorted(HUMAN_ONLY)}"])
        if len(reason) < REASON_MIN:
            return Verdict(False, "human_only_reason_missing", problems=[f"human_only.reason needs a concrete reason (>= {REASON_MIN} chars)"])
        if kind == "spend_over_25":
            try:
                if float(ho.get("amount")) <= 25:
                    return Verdict(False, "spend_not_over_25", problems=["spend is $25 or less; the standing rule lets you proceed"])
            except (TypeError, ValueError):
                return Verdict(False, "spend_amount_missing", problems=["spend_over_25 needs a numeric amount"])
        return Verdict(True, "human_only", human_only=kind)
    entries = list(payload.get("fallbacks_tried") or []) + list(extra_fallbacks or []) + ledger_fallbacks(queue, task)
    required = required_tools(step, context)
    seen = {}
    for e in entries:
        if not isinstance(e, dict):
            continue
        tool, result = norm_tool(e.get("tool", "")), str(e.get("result") or "").strip().lower()
        if not tool or result not in RESULTS:
            problems.append(f"{e.get('tool') or '?'}: result must be one of {sorted(RESULTS)}")
            continue
        bad = _evidence_problem(tool, result, str(e.get("evidence") or ""), queue)
        if bad:
            problems.append(bad)
            continue
        seen[tool] = e
    missing = [t for t in required if t not in seen]
    if len(seen) < 2 and "need_two_tools" not in problems:
        problems.append("at least two distinct tools must have been tried")
    if missing or problems:
        return Verdict(False, "fallbacks_unproven", missing=missing, problems=problems, required=required)
    return Verdict(True, "fallbacks_proven", required=required)


def _rejections(queue, task: str) -> int:
    return sum(1 for r in _rows(_state(queue) / "escalation-gate.jsonl")
               if r.get("task") == task and r.get("verdict") == "rejected")


def decide(payload, queue=None, task: str = "", context: str = "", channel: str = "", text: str = "",
           extra_fallbacks=None, log: bool = True) -> Verdict:
    """evaluate + cap + audit log. Cap: after REROUTE_CAP rejections the handback passes once as UNPROVEN."""
    queue = Path(queue or QUEUE)
    v = evaluate(payload, queue, task, context, extra_fallbacks)
    if not v.allowed and task and _rejections(queue, task) >= REROUTE_CAP:
        v = Verdict(True, "reroute_cap_reached", missing=v.missing, problems=v.problems, required=v.required, unproven=True)
    v.gate_id = "EG-" + hashlib.sha1(f"{task}|{text}|{stamp()}".encode()).hexdigest()[:10]
    if log:
        _append(_state(queue) / "escalation-gate.jsonl", {
            "at": stamp(), "gate_id": v.gate_id, "task": task, "channel": channel,
            "verdict": "allowed" if v.allowed else "rejected", "reason": v.reason, "missing": v.missing,
            "problems": v.problems[:6], "unproven": v.unproven, "human_only": v.human_only,
            "failing_step": (payload or {}).get("failing_step", "")[:200], "text_sha": hashlib.sha1((text or "").encode()).hexdigest()[:12]})
    return v


def reroute_brief(v: Verdict, text: str = "") -> str:
    lines = ["ESCALATION GATE: this handback to Rodney was rejected. Do not ask him. Finish the work yourself.",
             f"Reason: {v.reason}.", ""]
    if v.missing:
        lines.append("Fallbacks still untried or unproven (try each, then record it):")
        how = {"codex": "hand the failing step to Codex (task_handoff.py write/route)",
               "regular_chrome": "use Rodney's regular signed-in Chrome on the Mini (desktop_guard)",
               "lastpass": "look the login up in LastPass (never print the secret)",
               "connectors": "use the Gmail, Slack, Calendar, Drive, Linear, X or other connector for this step",
               "grok_bot_box_browser": "ask Grok Bot to run the step in its box browser"}
        lines += [f"- {t}: {how.get(t, t)}" for t in v.missing]
    for p in v.problems:
        lines.append(f"- fix: {p}")
    lines += ["", "Record each try:  python3 ~/agent-queue/tools/escalation_gate.py record --task <T-id> --tool <tool> --result failed --evidence <log path or error>",
              "Only a human-only gate (2FA on his device, spend over $25, deletion, legal or identity decision) may go to him, with a reason.",
              "", "Original handback text:", (text or "")[:600]]
    return "\n".join(lines)


def reroute(queue, task: str, text: str, v: Verdict, directory=None, frm: str = "") -> dict:
    """Send a rejected handback back to the queue: handoff + route on the ticket, or a staged ticket."""
    queue = Path(queue or QUEUE)
    brief = reroute_brief(v, text)
    d = Path(directory) if directory else None
    if d is None and task:
        for sub in ("ready", "running", "held", "next-queue"):
            hits = sorted((queue / sub).glob(f"{task}-*")) or sorted((queue / sub).glob(f"{task}"))
            if hits:
                d = hits[0]
                break
    out = {"task": task, "mode": "none"}
    try:
        if d is not None and d.is_dir():
            import task_handoff
            to = "codex" if "codex" in v.missing or not v.missing else "codex"
            h = task_handoff.write(d, frm or task_handoff.tool_of(d), "escalation gate rejected handback: " + v.reason, to,
                                   "Run the missing fallbacks listed in ESCALATION_REROUTE.md before any handback.")
            lane = "screen" if "regular_chrome" in v.missing else task_handoff.route(d, to).get("lane", "headless")
            if lane == "screen":
                (d / "LANE").write_text("screen\n")
            n = 1 + len(list(d.glob("ESCALATION_REROUTE*.md")))
            (d / ("ESCALATION_REROUTE.md" if n == 1 else f"ESCALATION_REROUTE-{n}.md")).write_text(brief + "\n")
            out.update(mode="handoff", dir=str(d), lane=lane, to=h["to"])
            return out
    except Exception as exc:  # noqa: BLE001 - never lose the reroute; fall through to a staged ticket
        out["handoff_error"] = f"{type(exc).__name__}: {exc}"[:200]
    try:
        import needs_rodney_guard as nrg
        staged = nrg.stage_default_ticket(queue, question=text or "escalation without text", context=v.reason,
                                          default=brief, reason="escalation_gate_" + v.reason, task=task,
                                          lane="screen" if "regular_chrome" in v.missing else "headless")
        out.update(mode="staged", staged=staged)
    except Exception as exc:  # noqa: BLE001
        out.update(mode="error", error=f"{type(exc).__name__}: {exc}"[:200])
    return out


# ---- clearance for text that was already gated upstream (Slack digest, iMessage) -------------------------

def _n(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (text or "").lower()).strip()


def clear_text(queue, text: str, gate_id: str = "") -> None:
    if text and text.strip():
        _append(_state(queue) / "escalation-cleared.jsonl", {"at": stamp(), "ts": now_et().timestamp(), "gate_id": gate_id, "norm": _n(text)[:400]})


def is_cleared_text(queue, text: str, max_age_h: float = 72) -> bool:
    body = _n(text)
    cutoff = now_et().timestamp() - max_age_h * 3600
    for r in _rows(_state(queue) / "escalation-cleared.jsonl"):
        if r.get("ts", 0) >= cutoff and r.get("norm") and r["norm"] in body:
            return True
    return False


def is_handback_text(text: str) -> bool:
    return bool(HANDBACK_RX.search(text or ""))


def check_outbound(queue, channel: str, text: str, escalation=None, task: str = "") -> Verdict:
    """Gate for Slack #needs-rodney and texts to Rodney. System status text passes; handback text needs proof."""
    queue = Path(queue or QUEUE)
    if not enabled(queue) or not is_handback_text(text):
        return Verdict(True, "not_a_handback")
    if is_cleared_text(queue, text):
        return Verdict(True, "cleared_upstream")
    if isinstance(escalation, str):
        try:
            escalation = json.loads(Path(escalation).read_text() if Path(escalation).exists() else escalation)
        except (OSError, ValueError):
            escalation = None
    if escalation:
        task = task or str(escalation.get("task") or "")
        v = decide(escalation, queue, task=task, context=text, channel=channel, text=text)
    else:
        v = decide({}, queue, task=task, context=text, channel=channel, text=text)
    if v.allowed:
        clear_text(queue, text, v.gate_id)
    else:
        v.reason = v.reason + " (rerouted)"
        reroute(queue, task, text, v)
    return v



# ---- ticket and waiting-list helpers -----------------------------------------------------------------------

def gate_ticket(queue, directory, failing_step: str, context: str = "", frm: str = "") -> dict:
    """Gate a ticket-level handback (NEEDS_ATTENTION, NEEDS_HUMAN park). Uses ESCALATION.json if the agent
    attached one, else the proof the attempt history already holds. Returns {allowed, verdict, reroute}."""
    queue, d = Path(queue or QUEUE), Path(directory)
    if not enabled(queue):
        return {"allowed": True, "verdict": None, "reroute": None}
    m = re.match(r"T-\d+", d.name)
    task = m[0] if m else d.name
    payload = load_ticket_payload(d) or {}
    payload = dict(payload)
    payload.setdefault("failing_step", failing_step)
    if not payload.get("failing_step") or len(str(payload["failing_step"])) < 20:
        payload["failing_step"] = failing_step
    v = decide(payload, queue, task=task, context=context or failing_step, channel="ticket", text=failing_step,
               extra_fallbacks=derive_from_attempts(d))
    rr = None if v.allowed else reroute(queue, task, failing_step, v, directory=d, frm=frm)
    return {"allowed": v.allowed, "verdict": v, "reroute": rr}


def waiting_item_ok(queue, item: dict) -> tuple:
    """Waiting-on-Rodney list: an item shows only with gate proof, a cleared ask, a manual entry, or grandfathered."""
    queue = Path(queue or QUEUE)
    if not enabled(queue) or item.get("manual"):
        return True, ""
    gp = _state(queue) / "escalation-gate.grandfathered.json"
    iid = str(item.get("id") or "")
    if not gp.exists():
        gp.write_text(json.dumps({"stamp": stamp(), "ids": []}))
    try:
        gf = json.loads(gp.read_text())
    except ValueError:
        gf = {"ids": []}
    if iid and iid in gf.get("ids", []):
        return True, ""
    text = " ".join(str(item.get(k) or "") for k in ("rodney_must_do", "who_what", "only_rodney_action"))
    if text.strip() and is_cleared_text(queue, text):
        return True, ""
    if item.get("failing_step") and item.get("fallbacks_tried"):
        v = evaluate({"failing_step": item["failing_step"], "fallbacks_tried": item["fallbacks_tried"],
                      "human_only": item.get("human_only")}, queue, task=str(item.get("task") or ""), context=text)
        if v.allowed:
            return True, ""
        return False, v.reason
    return False, "no failing_step/fallbacks_tried proof"


def grandfather_current(queue, ids) -> None:
    """One-time install snapshot: items already on the list keep showing."""
    gp = _state(queue) / "escalation-gate.grandfathered.json"
    data = {"stamp": stamp(), "ids": sorted(set(ids))}
    gp.write_text(json.dumps(data))


def payload_from_args(a) -> dict:
    p = {"failing_step": a.failing_step or "", "fallbacks_tried": [parse_fallback(s) for s in (a.fallback or [])]}
    if getattr(a, "human_only", None):
        kind, _, reason = a.human_only.partition(":")
        p["human_only"] = {"kind": kind, "reason": reason, "amount": getattr(a, "amount", None)}
    return p


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--queue", type=Path, default=None)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("check", "attach"):
        s = sub.add_parser(name)
        if name == "attach":
            s.add_argument("dir")
        s.add_argument("--task", default="")
        s.add_argument("--failing-step", default="")
        s.add_argument("--fallback", action="append", help="tool|result|evidence (repeatable)")
        s.add_argument("--human-only", default=None, help="kind:reason")
        s.add_argument("--amount", type=float, default=None)
        s.add_argument("--context", default="")
    r = sub.add_parser("record")
    r.add_argument("--task", required=True); r.add_argument("--tool", required=True)
    r.add_argument("--result", required=True, choices=sorted(RESULTS)); r.add_argument("--evidence", required=True)
    t = sub.add_parser("text-check")
    t.add_argument("--to", default="rodney-self"); t.add_argument("--body-file", required=True); t.add_argument("--task", default="")
    t.add_argument("--escalation-json", default=None)
    sub.add_parser("dry-run")
    a = ap.parse_args(argv)
    q = a.queue or QUEUE
    if a.cmd == "record":
        print(json.dumps(record_fallback(q, a.task, a.tool, a.result, a.evidence))); return 0
    if a.cmd == "check":
        v = decide(payload_from_args(a), q, task=a.task, context=a.context, channel="cli", log=False)
        print(json.dumps(v.as_dict(), indent=2)); return 0 if v.allowed else 2
    if a.cmd == "attach":
        p = payload_from_args(a); p["task"] = a.task
        (Path(a.dir) / "ESCALATION.json").write_text(json.dumps(p, indent=2) + "\n")
        print("wrote", Path(a.dir) / "ESCALATION.json"); return 0
    if a.cmd == "text-check":
        body = Path(a.body_file).read_text(errors="replace")
        v = check_outbound(q, "imessage:" + a.to, body, a.escalation_json, a.task)
        print(json.dumps(v.as_dict())); return 0 if v.allowed else 2
    if a.cmd == "dry-run":
        return dry_run()
    return 1


def dry_run() -> int:
    """Throwaway queue: one bad handback blocked and rerouted, one good handback allowed. Nothing reaches Rodney."""
    os.environ["AQ_ESCALATION_GATE"] = "1"
    os.environ["AQ_SLACK_NOTIFY"] = "0"
    with tempfile.TemporaryDirectory() as tmp:
        q = Path(tmp)
        (q / "ready" / "T-9001-dry-run").mkdir(parents=True)
        (q / "ready" / "T-9001-dry-run" / "TASK.md").write_text("# Sign in to App Store Connect and read the review issue\n")
        (q / "ready" / "T-9001-dry-run" / "LANE").write_text("headless\n")
        import needs_rodney_guard as nrg
        q_text = "Approve the Apple ID 2FA prompt on your phone so I can read the rejection reason."
        print("BAD  handback (no failing step, no fallbacks):")
        bad = nrg.append_ask(q_text, context="https://appstoreconnect.apple.com/login", task="T-9001", agent="dry-run", queue=q)
        print("  ", json.dumps({"status": bad["status"], "wrote": bad["wrote"], "gate": bad.get("gate", {}).get("reason"),
                                "missing": bad.get("gate", {}).get("missing"), "reroute": (bad.get("reroute") or {}).get("mode"),
                                "ticket_note": "T-9001/ESCALATION_REROUTE.md written" if (q / "ready" / "T-9001-dry-run" / "ESCALATION_REROUTE.md").exists() else None}))
        log = Path(tempfile.gettempdir()) / "eg-dryrun-evidence.log"
        log.write_text("playwright: net::ERR_ABORTED 403 App Store Connect signed out\n")
        fb = [{"tool": t, "result": "failed", "evidence": str(log)} for t in ("codex", "regular_chrome", "lastpass", "connectors", "grok_bot_box_browser")]
        esc = {"failing_step": "App Store Connect review submissions page returns the Apple ID sign-in wall in the agent Chrome and regular Chrome",
               "fallbacks_tried": fb, "human_only": None}
        good = nrg.append_ask("Approve the Apple ID 2FA prompt on your phone so I can read the rejection reason.",
                              context="2FA on his device; https://appstoreconnect.apple.com/login", task="T-9002", agent="dry-run", queue=q, escalation=esc)
        print("GOOD handback (failing_step + 5 fallbacks with evidence):")
        print("  ", json.dumps({"status": good["status"], "wrote": good["wrote"], "gate": good.get("gate", {}).get("reason")}))
        log.unlink(missing_ok=True)
        ok = bad["status"] == "gate_rejected" and not bad["wrote"] and good["wrote"]
        print("RESULT:", "PASS (bad blocked, good allowed)" if ok else "FAIL")
        return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
