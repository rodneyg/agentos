#!/usr/bin/env python3
"""Read-only view of one iMessage thread (Instinct or Dots), both directions.
Usage: imsg_read.py <handle> <since-minutes> [--json]
Prints: time ET <TAB> who (me/Instinct/Dots) <TAB> rowid <TAB> text [attachments: names]
Decodes attributedBody when text is NULL. Attachments are listed by file name only.
Opens chat.db with mode=ro; if locked, copies db+wal to a temp dir and reads the copy.
Standalone 6-8 digit numbers are redacted (could be codes). Exit 2 = chat.db not readable (no Full Disk Access).
Appends one line per run to ~/agent-queue/fda-audit.log."""
import sqlite3, sys, os, json, shutil, tempfile, datetime, re
from pathlib import Path
from zoneinfo import ZoneInfo

NAMES = {"+15555550101": "Instinct", "+15555550102": "Dots"}
Q = Path(os.environ.get("AGENT_QUEUE", Path.home() / "agent-queue"))
DB = Path.home() / "Library/Messages/chat.db"
ET = ZoneInfo("America/Detroit")

def audit(msg):
    try:
        with open(Q / "fda-audit.log", "a") as f:
            f.write(f"{datetime.datetime.now(ET):%Y-%m-%d %H:%M:%S} ET\timsg_read.py\tread-only\t{msg}\n")
    except OSError:
        pass

def decode(blob):
    if not blob:
        return ""
    b = bytes(blob)
    i = b.find(b"NSString")
    if i < 0:
        return ""
    i = b.find(b"+", i)
    if i < 0:
        return ""
    i += 1
    n = b[i]; i += 1
    if n == 0x81:
        n = int.from_bytes(b[i:i+2], "little"); i += 2
    elif n == 0x82:
        n = int.from_bytes(b[i:i+4], "little"); i += 4
    return b[i:i+n].decode("utf-8", "replace")

def connect():
    try:
        con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True, timeout=2)
        con.execute("select 1 from message limit 1").fetchone()
        return con, None
    except sqlite3.OperationalError as e:
        if "locked" not in str(e).lower():
            raise
    tmp = Path(tempfile.mkdtemp(prefix="imsg-"))
    for suf in ("", "-wal", "-shm"):
        src = Path(str(DB) + suf)
        if src.exists():
            shutil.copy2(src, tmp / ("chat.db" + suf))
    return sqlite3.connect(f"file:{tmp/'chat.db'}?mode=ro", uri=True), tmp

def main():
    if len(sys.argv) < 3 or sys.argv[1] not in NAMES:
        print("usage: imsg_read.py <+15555550101|+15555550102> <since-minutes> [--json]", file=sys.stderr)
        sys.exit(64)
    handle, mins = sys.argv[1], float(sys.argv[2])
    as_json = "--json" in sys.argv
    since = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(minutes=mins)
    apple_since = int((since.timestamp() - 978307200) * 1e9)
    try:
        con, tmp = connect()
    except (sqlite3.OperationalError, PermissionError) as e:
        audit(f"handle={NAMES[handle]} error=db-denied ({type(e).__name__})")
        print("ERROR: chat.db not readable from this process (Full Disk Access missing)", file=sys.stderr)
        sys.exit(2)
    q = """
      SELECT DISTINCT m.ROWID, m.date, m.is_from_me, m.text, m.attributedBody
      FROM message m
      LEFT JOIN handle h ON m.handle_id = h.ROWID
      LEFT JOIN chat_message_join cmj ON cmj.message_id = m.ROWID
      LEFT JOIN chat c ON c.ROWID = cmj.chat_id
      WHERE (h.id = ? OR c.chat_identifier = ?) AND m.date > ?
        AND (c.ROWID IS NULL OR c.chat_identifier = ?)
      ORDER BY m.date ASC"""
    rows = con.execute(q, (handle, handle, apple_since, handle)).fetchall()
    out = []
    for rowid, date, from_me, text, body in rows:
        t = text if text else decode(body)
        atts = [Path(a or b or "").name for a, b in con.execute(
            "SELECT a.transfer_name, a.filename FROM attachment a JOIN message_attachment_join j "
            "ON j.attachment_id = a.ROWID WHERE j.message_id = ?", (rowid,))]
        t = (t or "").replace("\ufffc", "").strip()
        t = re.sub(r"(?<![0-9A-Za-z/_-])\d{6,8}(?![0-9A-Za-z/_-])", "[redacted]", t)
        when = datetime.datetime.fromtimestamp(date / 1e9 + 978307200, ET)
        out.append({"rowid": rowid, "time": when.strftime("%Y-%m-%d %H:%M:%S ET"),
                    "epoch": int(date / 1e9 + 978307200),
                    "who": "me" if from_me else NAMES[handle], "text": t, "attachments": atts})
    con.close()
    if tmp:
        shutil.rmtree(tmp, ignore_errors=True)
    audit(f"handle={NAMES[handle]} since_min={mins:g} messages={len(out)} status=ok")
    if as_json:
        print(json.dumps(out, ensure_ascii=False, indent=1))
    else:
        for r in out:
            a = f" [attachments: {', '.join(r['attachments'])}]" if r["attachments"] else ""
            print(f"{r['time']}\t{r['who']}\t{r['rowid']}\t{r['text']}{a}")

if __name__ == "__main__":
    main()
