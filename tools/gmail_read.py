#!/usr/bin/env python3
"""Read-only Gmail search helper via the Mini's isolated agent-parallel profile (no Grok, no everyday Chrome)."""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

QUEUE = Path(os.environ.get("AQ_ROOT") or os.environ.get("AGENT_QUEUE") or (Path.home() / "agent-queue"))
NODE_BIN = os.environ.get("NODE_BIN") or ("/opt/homebrew/bin/node" if Path("/opt/homebrew/bin/node").exists() else "node")


def read_gmail(query: str, queue: Path = QUEUE, key: str = "query", timeout: int = 120) -> dict:
    script = Path(queue) / "tools" / "econ_fetch_google.mjs"
    if not script.is_file():
        return {"ok": False, "error": f"missing {script}"}
    req_fd, req_path = tempfile.mkstemp(prefix="gmail-read-req-", suffix=".json")
    out_fd, out_path = tempfile.mkstemp(prefix="gmail-read-out-", suffix=".json")
    os.close(req_fd)
    os.close(out_fd)
    try:
        Path(req_path).write_text(json.dumps({"kind": "gmail", "queries": [{"key": key, "q": query}]}), encoding="utf-8")
        proc = subprocess.run(
            [NODE_BIN, str(script), req_path, out_path],
            capture_output=True, text=True, timeout=timeout, check=False,
        )
        raw = Path(out_path).read_text(encoding="utf-8", errors="replace").strip() if Path(out_path).exists() else ""
        if not raw:
            return {"ok": False, "error": (proc.stderr or proc.stdout or f"rc={proc.returncode}").strip()}
        return json.loads(raw)
    finally:
        for p in (req_path, out_path):
            try:
                Path(p).unlink(missing_ok=True)
            except OSError:
                pass


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--query", "-q", required=True, help="Gmail search query (read-only)")
    ap.add_argument("--max-rows", type=int, default=20)
    ap.add_argument("--queue", default=str(QUEUE))
    args = ap.parse_args(argv)
    res = read_gmail(args.query, queue=Path(args.queue))
    if not res.get("ok"):
        print(json.dumps(res, indent=2))
        return 1
    qres = (res.get("results") or {}).get("query") or {}
    rows = (qres.get("rows") or [])[: max(1, args.max_rows)]
    print(json.dumps({"ok": True, "total": qres.get("total", len(rows)), "rows": rows}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
