#!/usr/bin/env python3
"""Hosted-refusal fallback for Do What You Want app tickets (t1596u, Rodney Nov 27 2026 2:43 PM ET).

When Rodney opted a task into a hosted model (HOSTED_OPT_IN) and that provider refuses, retry the task ONCE on the
local computer-use path (tools/dwyw_local_runner.py, qwen3.5:9b on 127.0.0.1) instead of only reporting the refusal.

Detection (detect_structured, detect_text, scan_ticket):
  * structured: message.refusal set, finish_reason "content_filter"/"refusal", Anthropic stop_reason "refusal",
    or those fields in the hosted log;
  * text, conservative: the final reply is short (<= 600 chars), the agent ran no tool calls, and it matches a
    refusal phrase ("I can't help with", "I'm unable to", "I cannot assist", ...).
Never on: a stopped ticket (STOPPED.md / CONTROL_STOP), a ticket already retried (FALLBACK_USED), a RESULT.md that
says SUCCESS. The fallback runs under screen.sh's run_screen_job, so Stop, Pause and FocusGuard apply as usual.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import subprocess
import sys
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
MAX_REFUSAL_CHARS = 600
REFUSAL_RE = re.compile(
    r"(?i)\b(i\s*(?:can(?:no|')t|cannot|am\s+not\s+able\s+to|'m\s+not\s+able\s+to|am\s+unable\s+to|'m\s+unable\s+to|"
    r"won'?t\s+be\s+able\s+to)\s+(?:help|assist|do|complete|comply|perform|fulfil+|provide|support)"
    r"|i\s*(?:must|have\s+to)\s+decline|i(?:'m|\s+am)\s+sorry,?\s+but\s+i\s+(?:can(?:no|')t|cannot|won'?t)"
    r"|i\s+won'?t\s+(?:help|assist|do\s+that))")
STRUCT_FINISH = {"content_filter", "refusal"}
SIM_REFUSAL = {"choices": [{"index": 0, "finish_reason": "content_filter",
                            "message": {"role": "assistant", "content": None,
                                        "refusal": "I can't help with that request."}}]}


def detect_structured(obj) -> str:
    """Refusal reason from a provider response object, or ''."""
    if not isinstance(obj, dict):
        return ""
    if obj.get("stop_reason") == "refusal":
        return "anthropic stop_reason=refusal"
    for ch in obj.get("choices") or []:
        msg = (ch or {}).get("message") or {}
        fr = (ch or {}).get("finish_reason")
        bits = [f"finish_reason={fr}"] if fr in STRUCT_FINISH else []
        if msg.get("refusal"):
            bits.append("message.refusal: " + str(msg["refusal"])[:120])
        if bits:
            return "; ".join(bits)
    return ""


def detect_text(text: str, tool_calls: int = 0) -> str:
    t = (text or "").strip()
    if not t or tool_calls > 0 or len(t) > MAX_REFUSAL_CHARS:
        return ""
    m = REFUSAL_RE.search(t)
    return f"refusal text: {m.group(0)!r}" if m else ""


def _final_codex_message(log: str) -> tuple:
    """(final agent message, tool-call count) from a `codex exec` log."""
    calls = len(re.findall(r"(?m)^\s*(?:succeeded|exited \d+) in \d+ms", log))
    parts = re.split(r"(?m)^tokens used\s*\n[\d,]+\s*\n", log)
    if len(parts) > 1:
        final = parts[-1]
    else:
        m = list(re.finditer(r"(?m)^codex\s*$", log))
        final = log[m[-1].end():] if m else log[-MAX_REFUSAL_CHARS - 1:]
    return final.strip(), calls


def scan_ticket(directory) -> str:
    d = Path(directory)
    if (d / "STOPPED.md").exists() or (d / "CONTROL_STOP").exists() or (d / "FALLBACK_USED").exists():
        return ""
    res = (d / "RESULT.md").read_text(encoding="utf-8", errors="replace") if (d / "RESULT.md").is_file() else ""
    if res.startswith("STATUS: SUCCESS"):
        return ""
    log = (d / "codex.log").read_text(encoding="utf-8", errors="replace") if (d / "codex.log").is_file() else ""
    for line in log.splitlines()[-400:]:
        line = line.strip()
        if line.startswith("{"):
            try:
                why = detect_structured(json.loads(line))
            except ValueError:
                why = ""
            if why:
                return why
    m = re.search(r'"finish_reason"\s*:\s*"(content_filter|refusal)"', log)
    if m:
        return f"finish_reason={m.group(1)}"
    final, calls = _final_codex_message(log)
    why = detect_text(final, calls)
    if why:
        return why
    if res and not log.strip():
        body = re.search(r"(?ms)^## Summary\s*\n(.*?)(?=^## |\Z)", res)
        return detect_text(body.group(1) if body else res, 0)
    return ""


def _stamp():
    return dt.datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S ET").replace("-05:00", "")


def fallback(directory, runner=None) -> int:
    """Run the local computer-use path once for a refused hosted ticket. Returns the runner's exit code."""
    d = Path(directory)
    why = scan_ticket(d)
    if not why:
        return 0
    (d / "FALLBACK_USED").write_text(f"{_stamp()} {why}\n", encoding="utf-8")
    (d / "REFUSAL_FALLBACK.md").write_text(
        f"Hosted model refused at {_stamp()}: {why}\n"
        "Retried once on the local computer-use path (qwen3.5:9b on this Mini). No further fallback.\n",
        encoding="utf-8")
    if (d / "RESULT.md").is_file():
        (d / "RESULT.md").replace(d / "RESULT.hosted.md")
    with open(d / "dwyw.log", "a", encoding="utf-8") as fh:
        fh.write(f"[fallback {_stamp()}] hosted refusal detected ({why}); running local computer-use path once\n")
    cmd = runner or ["/usr/bin/python3", str(TOOLS / "dwyw_local_runner.py"), "--dir", str(d)]
    rc = subprocess.run(cmd).returncode
    res = d / "RESULT.md"
    if res.is_file():
        text = res.read_text(encoding="utf-8")
        note = f"The hosted model refused ({why}), so this ran once on the local model instead."
        text = re.sub(r"(?m)^(## Summary\s*\n)", lambda m: m.group(1) + note + " ", text, count=1)
        # t1597: the runner wrote "Model: <name> (local)"; after a fallback the ticket must say why it ran locally.
        text = re.sub(r"(?m)^Model: (.+?) \(local\)\s*$", r"Model: \1 (local, fallback after hosted refusal)", text)
        res.write_text(text, encoding="utf-8")
    used = d / "MODEL_USED"
    if used.is_file():
        first, _, rest = used.read_text(encoding="utf-8").partition(" | ")
        used.write_text(first.replace("(local)", "(local, fallback after hosted refusal)") + " | " + rest,
                        encoding="utf-8")
    return rc


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("command", choices=("check", "fallback", "simulate"))
    ap.add_argument("--dir", required=True)
    a = ap.parse_args(argv)
    if a.command == "check":
        why = scan_ticket(a.dir)
        print(("REFUSAL " + why) if why else "NO_REFUSAL")
        return 0 if why else 1
    if a.command == "simulate":  # test hook: a provider response in the real refusal format, no hosted call
        (Path(a.dir) / "codex.log").write_text(json.dumps(SIM_REFUSAL) + "\n", encoding="utf-8")
        return 0
    return fallback(a.dir)


if __name__ == "__main__":
    sys.exit(main())
