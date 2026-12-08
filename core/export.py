"""Compatibility export: core state (.agentos/) to the legacy ledger shape the Dashboard reads.

The legacy Dashboard reads two TSV ledgers under its AQ_ROOT:
  dispatch/task_states.tsv   one row per verified attempt (legacy writer: tools/verify_gate.py)
  dispatch/attempts.tsv      one row per run attempt      (legacy writer: tools/attempts.py)

This module rebuilds both from core's tickets/ and outcomes.jsonl so the Dashboard can show a
core install (shadow mode first) by pointing AQ_ROOT at the export folder. It only reads core state
and only writes inside the export folder. It refuses to overwrite a ledger it did not write, so it
can never clobber a live ~/agent-queue ledger. Output is a full snapshot, rebuilt on every run, and
deterministic for the same input (no wall-clock values in rows).
"""
from __future__ import annotations

import csv
import io
import json
import os
import tempfile
from pathlib import Path

from . import util
from .ticketqueue import TicketQueue

# Column order must match the legacy writers exactly; tests/core/test_export_legacy.py checks it
# against tools/verify_gate.py and tools/attempts.py.
STATE_NAMES = ("attempted", "blocked", "completed", "independently_verified", "deployed",
               "functionally_working", "economically_productive")
TASK_STATES_FIELDS = ["key", "task_id", "attempt", "launched", "finished", "work_type", "verdict", "result_status",
                      *STATE_NAMES, "basis", "grok_assisted", "in_no_grok_window", "launched_in_no_grok_window",
                      "source", "reasons", "recorded"]
ATTEMPTS_FIELDS = ["task_id", "key", "attempt", "lane", "started", "finished", "run_result", "verify_method",
                   "verify_result", "stage", "cause", "folder", "recorded"]
MARKER = ".agentos-export"
SOURCE = "agentos-core"
VERIFY_METHOD = "core.verify"

# Reasons core.verify or core.dispatch give when the run itself did not finish with a SUCCESS result.
_RUN_FAILED_PREFIXES = ("no RESULT.json", "RESULT.json", "status ", "runner error")


class ExportError(RuntimeError):
    pass


def _clean(v) -> str:
    return str(v if v is not None else "").replace("\t", " ").replace("\r", " ").replace("\n", " ")


def _read_outcomes(path: Path) -> list[dict]:
    try:
        return util.read_jsonl(path)
    except OSError as e:  # missing is fine (read_jsonl returns []); unreadable must not look empty
        raise ExportError("cannot read %s: %s" % (path, e)) from e


def _result_status(verdict: str, reasons: list[str]) -> str:
    """The runner's RESULT status implied by core's verdict and reasons (legacy result_status)."""
    if verdict == "BLOCKED":
        return "BLOCKED"
    if verdict in ("PASS", "EMPTY"):
        return "SUCCESS"
    if any(str(r).startswith("no RESULT.json") for r in reasons):
        return "MISSING"
    if any(str(r).startswith(_RUN_FAILED_PREFIXES) for r in reasons):
        return "FAILED"
    return "SUCCESS"  # SUCCESS claimed, proof rejected


def _run_stage(status: str) -> str:
    return {"SUCCESS": "RUN_OK", "BLOCKED": "BLOCKED"}.get(status, "RUN_FAILED")


def _stage(status: str, verdict: str) -> str:
    run = _run_stage(status)
    if run != "RUN_OK":
        return run
    if verdict == "EMPTY":
        return "EMPTY"
    return "VERIFIED" if verdict == "PASS" else "VERIFY_FAILED"


def _launches(ticket: dict) -> list[str]:
    return [h.get("at", "") for h in ticket.get("history") or [] if h.get("state") == "running"]


def build_rows(state_dir: Path) -> tuple[list[dict], list[dict]]:
    """Return (task_states rows, attempts rows) for every recorded outcome, oldest first."""
    state_dir = Path(state_dir)
    tickets = {t["id"]: t for t in TicketQueue(state_dir).all() if t.get("id")}
    outcomes = _read_outcomes(state_dir / "outcomes.jsonl")
    seen_attempt: dict[str, int] = {}
    seen_keys: set[tuple[str, str]] = set()
    states, attempts = [], []
    for o in outcomes:
        tid = o.get("ticket")
        if not tid or not o.get("at"):
            continue
        if (tid, o["at"]) in seen_keys:
            continue
        seen_keys.add((tid, o["at"]))
        t = tickets.get(tid, {})
        n = seen_attempt.get(tid, 0) + 1
        seen_attempt[tid] = n
        launches = _launches(t)
        launched = launches[n - 1] if n <= len(launches) else ""
        verdict = str(o.get("verdict") or "?").upper()
        reasons = [str(r) for r in (o.get("reasons") or [])]
        status = _result_status(verdict, reasons)
        stage = _stage(status, verdict)
        folder = str(t.get("workdir") or (state_dir / "work" / tid))
        reason_text = _clean("; ".join(reasons))[:300]
        row = {
            "key": tid, "task_id": tid, "attempt": n, "launched": launched, "finished": o["at"],
            "work_type": t.get("kind") or "?", "verdict": verdict, "result_status": status,
            "attempted": "yes", "blocked": "yes" if verdict == "BLOCKED" else "no",
            "completed": "yes" if verdict == "PASS" else "no",
            # core.verify checks the runner's own proof; that is not an independent check.
            "independently_verified": "no", "deployed": "?", "functionally_working": "?",
            "economically_productive": "?",
            "basis": "proof checked by core.verify" if verdict == "PASS" else "",
            "grok_assisted": "no", "in_no_grok_window": "no", "launched_in_no_grok_window": "no",
            "source": SOURCE, "reasons": reason_text, "recorded": o["at"],
        }
        states.append({k: _clean(row[k]) for k in TASK_STATES_FIELDS})
        cause = ""
        if stage == "VERIFY_FAILED":
            cause = reason_text or "verify failed after RUN_OK"
        elif stage in ("RUN_FAILED", "BLOCKED", "EMPTY"):
            cause = reason_text or "run ended %s" % status
        att = {
            "task_id": tid, "key": tid, "attempt": n, "lane": o.get("lane") or t.get("lane") or "",
            "started": launched, "finished": o["at"], "run_result": _run_stage(status),
            "verify_method": VERIFY_METHOD, "verify_result": verdict, "stage": stage, "cause": cause,
            "folder": folder, "recorded": o["at"],
        }
        attempts.append({k: _clean(att[k]) for k in ATTEMPTS_FIELDS})
    return states, attempts


def render_tsv(fields: list[str], rows: list[dict]) -> str:
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=fields, delimiter="\t", lineterminator="\n", extrasaction="ignore")
    w.writeheader()
    w.writerows(rows)
    return buf.getvalue()


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".tmp-")
    with os.fdopen(fd, "w", newline="") as f:
        f.write(text)
    os.replace(tmp, path)


def export_legacy(state_dir: Path, out_dir: Path) -> dict:
    """Write dispatch/task_states.tsv and dispatch/attempts.tsv under out_dir. Returns counts and paths."""
    state_dir = Path(state_dir).resolve()
    out_dir = Path(out_dir).expanduser().resolve()
    if out_dir == state_dir or state_dir in out_dir.parents:
        raise ExportError("export folder %s must be outside the core state dir %s" % (out_dir, state_dir))
    targets = {"task_states": out_dir / "dispatch" / "task_states.tsv",
               "attempts": out_dir / "dispatch" / "attempts.tsv"}
    marker = out_dir / MARKER
    if not marker.is_file():
        clash = [str(p) for p in targets.values() if p.exists()]
        if clash:
            raise ExportError("refusing to overwrite a ledger this exporter did not write: %s" % ", ".join(clash))
    states, attempts = build_rows(state_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    util.write_json(marker, {"source": str(state_dir), "writer": "core.export"})
    _atomic_write(targets["task_states"], render_tsv(TASK_STATES_FIELDS, states))
    _atomic_write(targets["attempts"], render_tsv(ATTEMPTS_FIELDS, attempts))
    return {"task_states_rows": len(states), "attempts_rows": len(attempts),
            "task_states": str(targets["task_states"]), "attempts": str(targets["attempts"])}


def summary_json(result: dict) -> str:
    return json.dumps(result, indent=2, sort_keys=True)
