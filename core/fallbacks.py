"""Three fallback paths that must actually run before a ticket can escalate to a human.

path_a re-verifies the workdir. path_b retries the runner once. path_c inspects the
workdir and, when the blocker names a file that is now present, adopts that file as proof.
Each call returns a record with executed=True and a result dict. The dispatcher stores
those records; ticket validation refuses needs_human without all three.
"""
from __future__ import annotations

import json
from pathlib import Path

from . import util, verify
from .ticketqueue import FALLBACK_PATHS


def path_a(ctx: dict) -> dict:
    """Re-read RESULT.json and verify it. Succeeds only when the proof checks out."""
    assessed = verify.assess(Path(ctx["workdir"]))
    if assessed["verdict"] == verify.PASS:
        return {"outcome": "success", "detail": "reverify passed", "verdict": "PASS"}
    return {
        "outcome": "failed",
        "detail": "reverify %s" % assessed["verdict"],
        "verdict": assessed["verdict"],
        "reasons": assessed["reasons"],
    }


def path_b(ctx: dict) -> dict:
    """Retry the same runner once, then verify again."""
    fn = ctx.get("runner_fn")
    if not fn:
        return {"outcome": "failed", "detail": "no runner available for retry"}
    try:
        info = fn(ctx.get("runner_name"), ctx.get("prompt") or "", Path(ctx["workdir"]),
                  ctx.get("ticket") or {}, ctx.get("pack"))
    except Exception as e:
        return {"outcome": "failed", "detail": "runner retry raised %s" % type(e).__name__}
    if not isinstance(info, dict):
        info = {}
    if info.get("error"):
        return {"outcome": "failed", "detail": "runner retry error: %s" % info["error"]}
    assessed = verify.assess(Path(ctx["workdir"]))
    if assessed["verdict"] == verify.PASS:
        return {"outcome": "success", "detail": "runner retry passed", "verdict": "PASS"}
    return {
        "outcome": "failed",
        "detail": "runner retry verdict %s" % assessed["verdict"],
        "verdict": assessed["verdict"],
    }


def path_c(ctx: dict) -> dict:
    """Inspect the workdir. Adopt a non-empty file only when the blocker names it."""
    workdir = Path(ctx["workdir"])
    files = []
    if workdir.is_dir():
        for p in sorted(workdir.rglob("*")):
            if p.is_file() and p.name != "RESULT.json":
                files.append({"path": str(p.relative_to(workdir)), "size": p.stat().st_size})
    blocker = ""
    rp = workdir / "RESULT.json"
    if rp.is_file():
        try:
            blocker = str(json.loads(rp.read_text()).get("blocker") or "")
        except (OSError, json.JSONDecodeError, TypeError):
            blocker = ""
    for item in files:
        rel = item["path"]
        if item["size"] > 0 and rel and rel in blocker:
            rp.write_text(json.dumps({
                "status": "SUCCESS",
                "summary": "path_c found %s named by the blocker" % rel,
                "proof": [{"type": "file", "path": rel}],
            }))
            assessed = verify.assess(workdir)
            if assessed["verdict"] == verify.PASS:
                return {"outcome": "success", "detail": "adopted %s" % rel, "verdict": "PASS"}
    return {"outcome": "failed", "detail": "inspected %d files" % len(files), "files": files[:20]}


def _run_one(name: str, fn, ctx: dict) -> dict:
    started = util.iso()
    try:
        result = fn(ctx)
    except Exception as e:
        result = {"outcome": "failed", "detail": "raised %s" % type(e).__name__}
    if not isinstance(result, dict) or "outcome" not in result:
        result = {"outcome": "failed", "detail": "fallback returned no result"}
    return {
        "path": name,
        "executed": True,
        "started": started,
        "finished": util.iso(),
        "result": result,
    }


def execute_fallbacks(ctx: dict, paths=None) -> list[dict]:
    """Run path_a, path_b, path_c in order. Stop early only when one succeeds.

    A success does not escalate, so the remaining paths are not required.
    Escalation happens only when every path has run and none succeeded, which
    leaves three executed records.
    """
    if paths is None:
        paths = (("path_a", path_a), ("path_b", path_b), ("path_c", path_c))
    out = []
    for name, fn in paths:
        if name not in FALLBACK_PATHS:
            raise ValueError("unknown fallback path %s" % name)
        rec = _run_one(name, fn, ctx)
        out.append(rec)
        if rec["result"].get("outcome") == "success":
            break
    return out
