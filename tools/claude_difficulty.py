#!/usr/bin/env python3
"""Hybrid Claude model routing (Rodney, 2026-11-24 1:41 PM ET).

Default every Claude job to Sonnet. Route to Opus only when the job is flagged
hard, either explicitly or by an automatic difficulty score.

Explicit hard flags (always Opus):
  - a one-line DIFFICULTY file whose first line is hard / high / opus
  - a one-line MODEL file whose first line is opus (or a claude-opus-* id)
  - TASK.md / BRIEF.md / TITLE text containing DIFFICULTY=hard or MODEL=opus
    (also accepts a colon, and "Difficulty: hard")

Automatic score (Opus when score >= THRESHOLD, which is 5):
  +3  multi-file or complex PR (keywords, or 4+ path-like tokens)
  +3  architecture or design decision
  +3  cross-repo work
  +3  large diff estimate (large refactor, 500+ / 1000+ lines, extensive rewrite)
  +5  a prior Sonnet attempt on this ticket failed VERIFY (auto-escalate)

Explicit MODEL=sonnet / haiku / fable, or DIFFICULTY=easy / normal, wins over
the automatic score and keeps that model. Never enables usage credits.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
from pathlib import Path
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/Detroit")
THRESHOLD = 5
DEFAULT_MODEL = "sonnet"
LOG_REL = "claude/model_log.jsonl"

MULTI_FILE_RE = re.compile(
    r"\b(multi[- ]?file|multiple files|several files|many files|complex prs?|"
    r"multi[- ]?pr)\b",
    re.I,
)
ARCH_RE = re.compile(
    r"\b(architecture|architectural|system design|design decision|api design|"
    r"\brfc\b|architect(?:ing|ed)?)\b",
    re.I,
)
CROSS_REPO_RE = re.compile(
    r"\b(cross[- ]repo|cross[- ]repository|multiple repos(?:itories)?|"
    r"two repos(?:itories)?|several repos(?:itories)?|across repos(?:itories)?)\b",
    re.I,
)
LARGE_DIFF_RE = re.compile(
    r"\b(large diffs?|large refactor|huge patch|extensive rewrite|"
    r"(?:500|1000|2000)\+?\s*lines|hundreds of files)\b",
    re.I,
)
PATH_RE = re.compile(
    r"(?:^|[\s`'\"(])([A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+){1,8}\.[A-Za-z0-9]{1,8})",
    re.M,
)
EXPLICIT_HARD_RE = re.compile(
    r"\b(?:DIFFICULTY\s*[=:]\s*(hard|high|opus)|MODEL\s*[=:]\s*(opus|claude-opus[\w.-]*))\b",
    re.I,
)
EXPLICIT_EASY_RE = re.compile(
    r"\b(?:DIFFICULTY\s*[=:]\s*(easy|normal|low|sonnet)|MODEL\s*[=:]\s*(sonnet|haiku|fable|claude-sonnet[\w.-]*|claude-haiku[\w.-]*))\b",
    re.I,
)
OPUS_IDS = {"opus", "claude-opus-5-5", "claude-opus-5", "claude-opus-4-5"}
LIGHT_IDS = {
    "sonnet": "sonnet",
    "haiku": "haiku",
    "fable": "fable",
    "claude-sonnet-5-5": "claude-sonnet-5-5",
    "claude-sonnet-4-6": "claude-sonnet-4-6",
    "claude-sonnet-5": "claude-sonnet-5",
    "claude-haiku-4-5": "haiku",
}


def now_et() -> str:
    return dt.datetime.now(ET).strftime("%Y-%m-%d %H:%M:%S ET")


def _first_line(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace").splitlines()[0].strip()
    except (OSError, IndexError):
        return ""


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def _ticket_text(task: Path) -> str:
    parts = [task.name]
    for name in ("TITLE", "DIFFICULTY", "MODEL", "TASK.md", "BRIEF.md", "PROMPT.md"):
        p = task / name
        if p.is_file():
            # Cap each file so a huge log cannot dominate scoring.
            parts.append(_read(p)[:20000])
    return "\n".join(parts)


def prior_sonnet_verify_failed(task: Path) -> bool:
    """True when a previous Sonnet run on this ticket failed VERIFY."""
    vout = _first_line(task / "VERIFY_OUT.md").upper()
    if vout.startswith("FAIL"):
        # A current or leftover VERIFY fail. If we already retried Opus, still
        # counts as a failed Sonnet attempt for scoring the retry.
        sonnet_marker = (
            (task / "RESULT-sonnet.md").exists()
            or (task / "RETRIED_OPUS").exists()
            or "sonnet" in _first_line(task / "MODEL").lower()
            or ((task / "claude-difficulty.json").exists()
                and "sonnet" in _read(task / "claude-difficulty.json").lower())
        )
        # Even without a marker, a FAIL plus no RETRIED_OPUS means the run
        # that just failed should be escalated.
        if sonnet_marker or not (task / "RETRIED_OPUS").exists():
            # If the failed attempt was already Opus, do not keep escalating.
            chosen = ""
            diff = task / "claude-difficulty.json"
            if diff.is_file():
                try:
                    chosen = str(json.loads(_read(diff)).get("model") or "").lower()
                except (json.JSONDecodeError, TypeError):
                    chosen = ""
            if chosen.startswith("opus") or chosen in OPUS_IDS:
                # VERIFY failed on Opus already; scoring still reports the fail
                # but callers should not loop. Treat as escalate only if we
                # have evidence the fail was from Sonnet.
                return bool(sonnet_marker and not chosen.startswith("opus"))
            return True
    if (task / "RESULT-sonnet.md").exists() and vout.startswith("FAIL"):
        return True
    return False


def score_task(task: Path) -> dict:
    task = Path(task)
    text = _ticket_text(task)
    reasons: list[str] = []
    score = 0
    explicit = False
    model = DEFAULT_MODEL

    difficulty_file = _first_line(task / "DIFFICULTY").lower().strip()
    model_file = _first_line(task / "MODEL").lower().strip()

    if difficulty_file in {"hard", "high", "opus"}:
        explicit = True
        model = "opus"
        reasons.append(f"explicit DIFFICULTY={difficulty_file}")
    if model_file in OPUS_IDS or model_file.startswith("claude-opus"):
        explicit = True
        model = "opus"
        reasons.append(f"explicit MODEL={model_file}")

    hard_m = EXPLICIT_HARD_RE.search(text)
    if hard_m and not explicit:
        explicit = True
        model = "opus"
        reasons.append(f"explicit flag in ticket text: {hard_m.group(0)}")

    # Automatic signals (recorded even when an explicit flag already decided).
    if MULTI_FILE_RE.search(text):
        score += 3
        reasons.append("multi-file or complex PR (+3)")
    paths = {m.group(1) for m in PATH_RE.finditer(text)}
    if len(paths) >= 4:
        score += 3
        reasons.append(f"{len(paths)} file paths in ticket, treated as multi-file (+3)")
    if ARCH_RE.search(text):
        score += 3
        reasons.append("architecture or design decision (+3)")
    if CROSS_REPO_RE.search(text):
        score += 3
        reasons.append("cross-repo work (+3)")
    if LARGE_DIFF_RE.search(text):
        score += 3
        reasons.append("large diff estimate (+3)")
    if prior_sonnet_verify_failed(task):
        score += 5
        reasons.append("prior Sonnet attempt failed VERIFY, auto-escalate (+5)")

    if not explicit and score >= THRESHOLD:
        model = "opus"
        reasons.append(f"score {score} >= threshold {THRESHOLD}")

    # Explicit easy / light-model wins over the automatic score.
    if difficulty_file in {"easy", "normal", "low", "sonnet"}:
        explicit = True
        model = DEFAULT_MODEL
        reasons.append(f"explicit DIFFICULTY={difficulty_file} keeps Sonnet")
    if model_file in LIGHT_IDS:
        explicit = True
        model = LIGHT_IDS[model_file]
        reasons.append(f"explicit MODEL={model_file}")
    easy_m = EXPLICIT_EASY_RE.search(text)
    # Only let ticket-text easy override when there was no file-level hard flag.
    file_forced_opus = (
        difficulty_file in {"hard", "high", "opus"}
        or model_file in OPUS_IDS
        or model_file.startswith("claude-opus")
    )
    if easy_m and not file_forced_opus and "opus" not in (easy_m.group(0).lower()):
        # If the same text also has MODEL=opus, hard already won above.
        if not EXPLICIT_HARD_RE.search(text):
            token = (easy_m.group(2) or easy_m.group(1) or "sonnet").lower()
            model = LIGHT_IDS.get(token, DEFAULT_MODEL)
            explicit = True
            reasons.append(f"explicit light flag in ticket text: {easy_m.group(0)}")

    if not reasons:
        reasons.append("default Sonnet (below difficulty threshold)")

    return {
        "task": str(task),
        "task_name": task.name,
        "model": model,
        "score": score,
        "threshold": THRESHOLD,
        "reasons": reasons,
        "explicit": explicit,
        "ts_et": now_et(),
    }


def log_path(queue: Path) -> Path:
    return Path(queue) / LOG_REL


def log_decision(queue: Path, rec: dict) -> Path:
    path = log_path(queue)
    path.parent.mkdir(parents=True, exist_ok=True)
    row = {
        "ts_et": rec.get("ts_et") or now_et(),
        "task": rec.get("task_name") or Path(str(rec.get("task") or "")).name,
        "task_path": rec.get("task") or "",
        "model": rec.get("model") or DEFAULT_MODEL,
        "score": rec.get("score") or 0,
        "threshold": rec.get("threshold") or THRESHOLD,
        "reasons": rec.get("reasons") or [],
        "explicit": bool(rec.get("explicit")),
        "cost_usd": rec.get("cost_usd"),
        "event": rec.get("event") or "launch",
    }
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    return path


def finalize_cost(queue: Path, task: Path, log_file: Path | None = None) -> float | None:
    """Append a cost row to the model log from a Claude JSON log, if present."""
    task = Path(task)
    cost = None
    model = ""
    path = Path(log_file) if log_file else task / "claude.log"
    if path.is_file():
        try:
            data = json.loads(path.read_text(encoding="utf-8", errors="replace"))
        except (OSError, json.JSONDecodeError):
            data = None
        if isinstance(data, dict):
            if data.get("total_cost_usd") is not None:
                try:
                    cost = float(data["total_cost_usd"])
                except (TypeError, ValueError):
                    cost = None
            mu = data.get("modelUsage") or {}
            if isinstance(mu, dict) and mu:
                model = str(next(iter(mu)))
    # Also fold in an opus-retry log if present.
    retry = task / "claude-opus-retry.log"
    if retry.is_file():
        try:
            data = json.loads(retry.read_text(encoding="utf-8", errors="replace"))
            if isinstance(data, dict) and data.get("total_cost_usd") is not None:
                extra = float(data["total_cost_usd"])
                cost = (cost or 0.0) + extra
        except (OSError, json.JSONDecodeError, TypeError, ValueError):
            pass
    rec = {
        "task": str(task),
        "task_name": task.name,
        "model": model or _first_line(task / "MODEL") or DEFAULT_MODEL,
        "score": None,
        "threshold": THRESHOLD,
        "reasons": ["finalize cost from claude log"],
        "explicit": False,
        "cost_usd": cost,
        "event": "complete",
    }
    # Prefer the launch-time model if we saved it.
    diff = task / "claude-difficulty.json"
    if diff.is_file():
        try:
            saved = json.loads(_read(diff))
            rec["model"] = saved.get("model") or rec["model"]
            rec["score"] = saved.get("score")
            rec["reasons"] = saved.get("reasons") or rec["reasons"]
            rec["explicit"] = bool(saved.get("explicit"))
        except (json.JSONDecodeError, TypeError):
            pass
    if (task / "RETRIED_OPUS").exists():
        rec["model"] = "opus"
        rec["reasons"] = list(rec["reasons"] or []) + ["completed after Opus VERIFY retry"]
    log_decision(queue, rec)
    return cost


def decide_and_log(task: Path, queue: Path, json_out: Path | None = None, log: bool = True) -> dict:
    rec = score_task(task)
    if json_out is not None:
        Path(json_out).write_text(json.dumps(rec, indent=2) + "\n", encoding="utf-8")
    if log:
        log_decision(queue, rec)
    return rec


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Score a Claude ticket and choose Sonnet or Opus")
    ap.add_argument("--task", required=True)
    ap.add_argument("--queue", default=str(Path.home() / "agent-queue"))
    ap.add_argument("--log", action="store_true")
    ap.add_argument("--json-out", default="")
    ap.add_argument("--finalize-cost", action="store_true")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    task = Path(args.task)
    queue = Path(args.queue)
    if args.finalize_cost:
        cost = finalize_cost(queue, task)
        print("" if cost is None else f"{cost:.6f}")
        return 0
    rec = decide_and_log(task, queue, Path(args.json_out) if args.json_out else None, log=args.log)
    if args.json or args.json_out:
        if not args.json_out:
            print(json.dumps(rec, indent=2))
    else:
        print(rec["model"])
        print(f"score={rec['score']} threshold={rec['threshold']} explicit={rec['explicit']}")
        for r in rec["reasons"]:
            print(f"- {r}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
