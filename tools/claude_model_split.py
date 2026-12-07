#!/usr/bin/env python3
"""Summarize Claude Sonnet/Opus split by job count and list cost.

Reads ~/agent-queue/claude/model_log.jsonl (latest launch row per task, plus
complete-event costs when present). List cost is the Claude CLI accounting
figure, not a card charge and not extra usage credits.

  python3 tools/claude_model_split.py [--queue DIR] [--json] [--since YYYY-MM-DD]
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from pathlib import Path

# Reuse the log path constant when the scorer is available.
try:
    from claude_difficulty import LOG_REL
except Exception:
    LOG_REL = "claude/model_log.jsonl"


def _norm_model(name: str) -> str:
    raw = (name or "sonnet").strip().lower()
    if "opus" in raw:
        return "opus"
    if "haiku" in raw:
        return "haiku"
    if "fable" in raw:
        return "fable"
    return "sonnet"


def load_rows(queue: Path) -> list[dict]:
    path = Path(queue) / LOG_REL
    if not path.is_file():
        return []
    rows = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return rows


def summarize(queue: Path, since: str = "") -> dict:
    launches = {}
    costs = defaultdict(float)
    cost_known = defaultdict(int)
    order = []
    for rec in load_rows(queue):
        ts = str(rec.get("ts_et") or "")
        if since and ts < since:
            continue
        event = rec.get("event") or "launch"
        task = rec.get("task") or rec.get("task_name") or rec.get("task_path") or ""
        model = _norm_model(str(rec.get("model") or "sonnet"))
        if event == "complete":
            if rec.get("cost_usd") is not None:
                try:
                    costs[model] += float(rec["cost_usd"])
                    cost_known[model] += 1
                except (TypeError, ValueError):
                    pass
            # If we never saw a launch row, still count the complete as a job.
            if task and task not in launches:
                launches[task] = rec
                order.append(task)
            elif task in launches:
                # Prefer complete-row model (may have escalated to Opus).
                launches[task] = {**launches[task], **{k: rec[k] for k in rec if rec[k] is not None}}
            continue
        if task and task not in launches:
            order.append(task)
        if task:
            launches[task] = rec

    counts = defaultdict(int)
    jobs = defaultdict(list)
    for task in order:
        rec = launches[task]
        model = _norm_model(str(rec.get("model") or "sonnet"))
        counts[model] += 1
        jobs[model].append({
            "task": task,
            "model": model,
            "score": rec.get("score"),
            "reasons": rec.get("reasons") or [],
            "ts_et": rec.get("ts_et") or "",
            "explicit": rec.get("explicit"),
        })

    models = sorted(set(list(counts) + list(costs)), key=lambda m: {"sonnet": 0, "opus": 1}.get(m, 9))
    return {
        "counts": dict(counts),
        "costs_usd": {m: round(costs[m], 6) for m in models},
        "jobs_with_cost": dict(cost_known),
        "total_jobs": sum(counts.values()),
        "total_cost_usd": round(sum(costs.values()), 6),
        "jobs": {m: jobs[m] for m in models},
        "models": models,
    }


def render(summary: dict) -> str:
    lines = []
    total = summary["total_jobs"]
    lines.append(f"Claude model split: {total} jobs, list cost ${summary['total_cost_usd']:.4f}")
    if not total and not summary["costs_usd"]:
        lines.append("No rows in claude/model_log.jsonl yet.")
        return "\n".join(lines) + "\n"
    for model in summary["models"] or ["sonnet", "opus"]:
        n = summary["counts"].get(model, 0)
        cost = summary["costs_usd"].get(model, 0.0)
        known = summary["jobs_with_cost"].get(model, 0)
        pct = (100.0 * n / total) if total else 0.0
        lines.append(f"  {model}: {n} jobs ({pct:.0f}%), list cost ${cost:.4f} ({known} with a recorded cost)")
    return "\n".join(lines) + "\n"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Show Claude Sonnet/Opus split by count and list cost")
    ap.add_argument("--queue", default=str(Path.home() / "agent-queue"))
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--since", default="")
    args = ap.parse_args(argv)
    summary = summarize(Path(args.queue), since=args.since)
    if args.json:
        json.dump(summary, sys.stdout, indent=2)
        sys.stdout.write("\n")
    else:
        sys.stdout.write(render(summary))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
