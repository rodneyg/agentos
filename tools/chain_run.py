#!/usr/bin/env python3
"""Multi-agent chain runner (Rodney, voice, Nov 24, 2026).

A task folder may contain CHAIN.json:
  {
    "steps": [
      {"id": "draft", "agent": "Claude", "skill": "writing", "kind": "prompt", "prompt": "...",
       "output": "evidence/draft.md"},
      {"id": "review", "agent": "auto", "skill": "writing", "kind": "review",
       "input_from": "draft", "output": "evidence/review.md"},
      {"id": "file", "agent": "script", "skill": "sheets_drive", "kind": "drive_upload",
       "input_from": "review", "output": "evidence/drive.json"}
    ]
  }

agent may be a name, "auto" (pick from the capability map), or "script" (deterministic).
Each step receives the prior step's output path as $INPUT. Results go to CHAIN_RESULT.json.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import capabilities

QUEUE_DEFAULT = Path.home() / "agent-queue"


def load_chain(path):
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not data.get("steps"):
        raise ValueError("CHAIN.json has no steps")
    return data


def pick(step, cmap):
    agent = (step.get("agent") or "auto").strip()
    skill = step.get("skill") or "ops_scripts"
    if agent.lower() in {"auto", "best", ""}:
        return capabilities.pick_agent(cmap, skill)
    if agent.lower() == "script":
        return "script"
    # honor preferred when it is not a hard no
    return capabilities.pick_agent(cmap, skill, preferred=agent)


def _run_prompt(agent, prompt, out_path, workdir, timeout=180):
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    env = os.environ.copy()
    if agent == "Claude":
        exe = shutil.which("claude") or str(Path.home() / ".local" / "bin" / "claude")
        cmd = [exe, "-p", prompt, "--output-format", "text", "--permission-mode", "dontAsk"]
    elif agent == "Gemini":
        # Do not launch gemini.sh here during tests; write a placeholder when missing.
        exe = shutil.which("gemini")
        if not exe:
            raise RuntimeError("gemini CLI not available")
        cmd = [exe, "-p", prompt]
    else:
        exe = shutil.which("codex") or "codex"
        cmd = [exe, "exec", "--skip-git-repo-check", prompt]
    r = subprocess.run(cmd, cwd=str(workdir), capture_output=True, text=True, timeout=timeout, env=env)
    text = (r.stdout or "").strip() or (r.stderr or "").strip()
    if r.returncode != 0 and not text:
        raise RuntimeError(f"{agent} prompt failed: {(r.stderr or '')[:400]}")
    out_path.write_text(text + "\n", encoding="utf-8")
    return {"ok": r.returncode == 0, "path": str(out_path), "bytes": out_path.stat().st_size}


def _run_review(inp, out_path, rules=None):
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    text = Path(inp).read_text(encoding="utf-8", errors="replace") if inp and Path(inp).is_file() else ""
    issues = []
    if len(text.strip()) < 200:
        issues.append("draft is shorter than 200 characters")
    if "\u2013" in text or "\u2014" in text:
        issues.append("draft contains an em or en dash")
    required = rules or []
    lower = text.lower()
    for needle in required:
        if needle.lower() not in lower:
            issues.append(f"draft is missing expected topic: {needle}")
    body = ["# Review", "", f"Input: {inp}", f"Characters: {len(text)}", f"Issues: {len(issues)}", ""]
    if issues:
        body.append("## Issues")
        body.extend(f"- {i}" for i in issues)
        body.append("")
        status = "FAIL"
    else:
        body.append("No issues found. The draft is clear and complete enough to file.")
        body.append("")
        status = "PASS"
    out_path.write_text("\n".join(body) + "\n", encoding="utf-8")
    # also copy a clean file-ready version next to it
    ready = out_path.parent / "file-ready.md"
    if status == "PASS":
        ready.write_text(text if text.endswith("\n") else text + "\n", encoding="utf-8")
    return {"ok": status == "PASS", "path": str(out_path), "status": status, "issues": issues,
            "file_ready": str(ready) if status == "PASS" else ""}


def _run_drive_upload(inp, out_path, queue):
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    src = Path(inp) if inp else None
    if not src or not src.is_file():
        raise FileNotFoundError(f"no input file to upload: {inp}")
    uploader = Path(queue) / "tools" / "drive_resume_upload.mjs"
    if not uploader.is_file():
        raise FileNotFoundError("tools/drive_resume_upload.mjs missing")
    payload = json.dumps({"files": [{"path": str(src), "name": src.name}]})
    r = subprocess.run(["node", str(uploader)], input=payload, capture_output=True, text=True,
                       timeout=180)
    raw = (r.stdout or "").strip()
    try:
        parsed = json.loads(raw) if raw else {"error": (r.stderr or "no output")[:400]}
    except ValueError:
        parsed = {"error": raw[:400] or (r.stderr or "")[:400], "ok": False}
    out_path.write_text(json.dumps(parsed, indent=2) + "\n", encoding="utf-8")
    results = parsed.get("results") or []
    ok = bool(results) and all(x.get("ok") and x.get("link") for x in results)
    link = results[0].get("link") if results else ""
    return {"ok": ok, "path": str(out_path), "link": link, "raw": parsed}


def run_chain(task_dir, queue=None, cmap=None, execute=True, prompt_fn=None, review_fn=None, upload_fn=None):
    task_dir = Path(task_dir)
    queue = Path(queue or QUEUE_DEFAULT)
    spec = load_chain(task_dir / "CHAIN.json")
    if cmap is None:
        cap_path = queue / "agents" / "capabilities.json"
        if cap_path.is_file():
            cmap = json.loads(cap_path.read_text(encoding="utf-8"))
        else:
            cmap = capabilities.build(queue)
    outputs = {}
    steps_out = []
    for step in spec["steps"]:
        sid = step["id"]
        agent = pick(step, cmap)
        kind = (step.get("kind") or "prompt").lower()
        inp = None
        if step.get("input_from"):
            prev = outputs.get(step["input_from"])
            if not prev:
                raise RuntimeError(f"step {sid} missing input from {step['input_from']}")
            inp = prev
        dest = task_dir / (step.get("output") or f"evidence/{sid}.txt")
        dest.parent.mkdir(parents=True, exist_ok=True)
        rec = {"id": sid, "agent": agent, "kind": kind, "input": inp, "output": str(dest)}
        if not execute:
            outputs[sid] = str(dest)
            rec["skipped"] = True
            steps_out.append(rec)
            continue
        if kind == "prompt":
            fn = prompt_fn or (lambda a, p, o, w: _run_prompt(a, p, o, w))
            rec.update(fn(agent, step.get("prompt") or "", dest, task_dir))
            outputs[sid] = rec.get("path") or str(dest)
        elif kind == "review":
            fn = review_fn or _run_review
            rec.update(fn(inp, dest, step.get("require") or []))
            outputs[sid] = rec.get("file_ready") or rec.get("path") or str(dest)
        elif kind in {"drive_upload", "upload"}:
            fn = upload_fn or (lambda i, o: _run_drive_upload(i, o, queue))
            rec.update(fn(inp, dest))
            outputs[sid] = rec.get("link") or rec.get("path") or str(dest)
        else:
            raise ValueError(f"unknown step kind {kind}")
        rec["ok"] = bool(rec.get("ok", True))
        steps_out.append(rec)
        if not rec["ok"] and kind != "review":
            break
        if kind == "review" and not rec["ok"]:
            break
    result = {"ok": all(s.get("ok", True) and not s.get("skipped") for s in steps_out) and len(steps_out) == len(spec["steps"]),
              "steps": steps_out, "outputs": outputs}
    (task_dir / "CHAIN_RESULT.json").write_text(json.dumps(result, indent=2, default=str) + "\n", encoding="utf-8")
    return result


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("task_dir")
    ap.add_argument("--queue", default=str(QUEUE_DEFAULT))
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)
    res = run_chain(a.task_dir, queue=a.queue, execute=not a.dry_run)
    print(json.dumps(res, indent=2, default=str))
    return 0 if res.get("ok") or a.dry_run else 1


if __name__ == "__main__":
    sys.exit(main())
