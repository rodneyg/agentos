#!/usr/bin/env python3
import sys, json, tempfile, io, contextlib
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent))
import action_log_check as c
reg = "bot,role,allowed_tools,owner_login,secrets_folder,notes\nCodex,Operator,Gmail;GitHub,x,y,z\nChief of Staff,Operator,*,x,y,z\n"
def line(m, bot="Codex", tool="Gmail", action="send", count=1):
    return json.dumps({"ts": f"2026-12-04T17:{m:02d}:00-05:00", "bot": bot, "tool": tool, "action": action, "count": count})
def run(lines):
    with tempfile.TemporaryDirectory() as d:
        Path(d, "log").write_text("\n".join(lines) + "\n"); Path(d, "reg").write_text(reg)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = c.main(["--log", str(Path(d, "log")), "--register", str(Path(d, "reg"))])
        return rc, buf.getvalue()
rc, out = run([line(i) for i in range(5)]); assert rc == 0, out
rc, out = run([line(i % 9, count=3) for i in range(8)]); assert rc == 1 and "MASS send" in out, out
rc, out = run([line(i * 11, count=15) for i in range(3)]); assert rc == 0, out  # spread out, under limit per window
rc, out = run([line(1, action="delete", count=11)]); assert "MASS delete" in out
rc, out = run([line(1, tool="Vercel")]); assert "UNEXPECTED ACCESS: Codex used Vercel" in out
rc, out = run([line(1, bot="Mystery")]); assert "UNKNOWN BOT" in out
rc, out = run([line(1, bot="Chief of Staff", tool="Anything")]); assert rc == 0, out
rc, out = run(["not json"]); assert "MALFORMED" in out
rc, out = run([]); assert rc == 0
print("test_action_log_check: OK")
