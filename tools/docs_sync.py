#!/usr/bin/env python3
"""t1151u: Codex-free sync of the three Google Docs (Lessons Learned, Learning Log, Delegation Log).

Lessons Learned and Learning Log are views of local markdown (docs/SOURCES.tsv). New "## " sections
are queued as doc_append ops; google_outbox runs them on tools/docs_code_writer.mjs (agent-parallel
profile). The Delegation Log gets one deterministic delegation entry per run, built from the dispatcher
ledger and handoff results. No Codex call anywhere. State: state/docs-sync.json.

Usage: docs_sync.py [--queue Q] [--dry-run] [--since YYYY-MM-DD]
"""
import argparse, datetime as dt, hashlib, json, re, sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
DOCS = {
    "lessons": ("1dxdpw_eSLE6xQFQVlCZgY1izapfb7BePNcFhP_G4K48", "agent-queue/LESSONS.md"),
    "learning": ("1vOHt5GWtAQiwAsisYyTJW09ZJZQd7fE_nHVP3kt2Avg", "Work/LEARNING_LOG.md"),
}
DELEGATION_ID = "EXAMPLE_DOC_ID_02"
MONTHS = {m: i for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}
CHUNK = 3500


def section_date(heading: str):
    m = re.search(r"(20\d\d)-(\d\d)-(\d\d)", heading)
    if m:
        return dt.date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    m = re.search(r"\b(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.? (\d{1,2}),? (20\d\d)", heading, re.I)
    if m:
        return dt.date(int(m.group(3)), MONTHS[m.group(1).lower()[:3]], int(m.group(2)))
    return None


def sections(text: str):
    out, cur = [], None
    for line in text.splitlines():
        if line.startswith("## "):
            if cur:
                out.append(cur)
            cur = [line]
        elif cur is not None:
            cur.append(line)
    if cur:
        out.append(cur)
    return ["\n".join(s).strip() for s in out]


def chunks(text: str):
    text = text.replace("\u2014", " - ").replace("\u2013", " - ")  # house style: no em or en dashes
    if len(text) <= CHUNK:
        return [text]
    parts, buf = [], ""
    for para in text.split("\n"):
        if len(buf) + len(para) + 1 > CHUNK and buf:
            parts.append(buf); buf = ""
        buf += para + "\n"
    if buf.strip():
        parts.append(buf)
    head = text.splitlines()[0]
    return [p if i == 0 else f"{head} (part {i + 1})\n{p}" for i, p in enumerate(parts)]


def delegation_entry(queue: Path, now: dt.datetime, since: dt.datetime) -> str:
    home = queue.parent
    launched = 0; by_kind = {}
    try:
        for line in (queue / "dispatch" / "launched.tsv").read_text().splitlines():
            cols = line.split("\t")
            if len(cols) < 3 or not cols[2][:19] >= since.strftime("%Y-%m-%dT%H:%M:%S"):
                continue
            launched += 1
            name = cols[1].rsplit("/", 1)[-1]
            kind = "instinct handoff" if "handoff-instinct" in name else "dots handoff" if "handoff-dots" in name else \
                "outreach send" if "outreach-send" in name else "apply" if "apply" in name else "other"
            by_kind[kind] = by_kind.get(kind, 0) + 1
    except OSError:
        pass
    sent = []
    for d in sorted(home.glob("T-*-handoff-*")):
        try:
            if d.stat().st_mtime < since.timestamp():
                continue
            lines = (d / "RESULT.md").read_text().splitlines()
        except OSError:
            continue
        if len(lines) > 1 and lines[1].startswith("Sent "):
            sent.append(f"{d.name.split('-handoff')[0]}: {lines[1][:110]}")
    kinds = ", ".join(f"{k} {v}" for k, v in sorted(by_kind.items())) or "none"
    body = [f"{now.strftime('%Y-%m-%d %H:%M')} ET delegation update (docs_sync.py, no Codex)",
            f"Launched since {since.strftime('%Y-%m-%d %H:%M')} ET: {launched} ({kinds}).",
            f"Handoffs delivered to Instinct or Dots: {len(sent)}."]
    body += [f"- {s}" for s in sent[:12]]
    return "\n".join(body)


def run(queue: Path, dry_run=False, since_day=None, now=None, enqueue=None):
    import google_outbox as go
    now = now or dt.datetime.now()
    enqueue = enqueue or (lambda op: go.enqueue(queue, op))
    st_path = queue / "state" / "docs-sync.json"
    try:
        st = json.loads(st_path.read_text())
    except (OSError, ValueError):
        st = {}
    since = dt.date.fromisoformat(since_day or st.get("since") or "2026-11-21")
    done = set(st.get("done") or [])
    queued = []
    home = queue.parent
    for name, (doc_id, rel) in DOCS.items():
        try:
            text = (home / rel).read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for sec in sections(text):
            d = section_date(sec.splitlines()[0])
            if not d or d < since:
                continue
            h = hashlib.sha1(f"{name}|{sec.splitlines()[0]}".encode()).hexdigest()[:16]
            if h in done:
                continue
            for i, part in enumerate(chunks(re.sub(r"^## ", "", sec))):
                op = {"kind": "doc_append", "document_id": doc_id, "text": part,
                      "key": f"docs-sync:{name}:{h}:{i}", "source": "docs_sync.py"}
                queued.append(op)
                if not dry_run:
                    enqueue(op)
            done.add(h)
    last = st.get("delegation_last")
    d_since = dt.datetime.fromisoformat(last) if last else now - dt.timedelta(hours=12)
    entry = delegation_entry(queue, now, d_since)
    op = {"kind": "doc_append", "document_id": DELEGATION_ID, "text": entry,
          "key": f"docs-sync:delegation:{now.strftime('%Y%m%d%H%M')}", "source": "docs_sync.py"}
    queued.append(op)
    if not dry_run:
        enqueue(op)
        st.update({"since": st.get("since") or since.isoformat(), "done": sorted(done),
                   "delegation_last": now.isoformat(timespec="seconds")})
        st_path.parent.mkdir(parents=True, exist_ok=True)
        st_path.write_text(json.dumps(st, indent=1))
    return queued


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--queue", default=str(Path.home() / "agent-queue"))
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--since")
    a = ap.parse_args(argv)
    q = run(Path(a.queue), dry_run=a.dry_run, since_day=a.since)
    print(json.dumps({"queued": len(q), "keys": [o["key"] for o in q][:40]}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
