#!/usr/bin/env python3
"""One allocator for Agent Task Board row IDs (T-<n>), Nov 27 2026.

Why: specialists minted Board IDs as "live max + 1" at the same time. Launch Lead's row landed on
Jobs' T-21370, IDs clashed at T-21374 and T-21391, and T-21353..T-21399 were all already used by
rows that existed before the Nov 26 wipe. Every Board ID now comes from one counter on the Mini.

  board_id.py next --agent NAME [--count N]        allocate N fresh IDs (default 1)
  board_id.py reserve-block --agent NAME [--size 100]  reserve a contiguous block for a no-Shell agent
  board_id.py blocks                               list reserved blocks
  board_id.py owner T-22001                        who allocated or holds that ID
  board_id.py seed [--floor N] [--ids-file F]      raise the counter above every known ID (never lowers it)
  board_id.py verify                               check the ledger has no duplicate or overlapping IDs

A named agent with a reserved block (Jobs, Products, Launch Lead, and the other reserved agents)
always receives the next unused ID inside that block. If the block is exhausted, next refuses
loudly and never falls back to the Mini counter. Agents with no reserved block still use the Mini
counter, which itself never issues an ID inside someone else's block.

Files: state/board-id/counter (next free number outside reserved blocks), dispatch/board-id-ledger.jsonl
(every allocation and block), state/board-id/lock (fcntl). Each allocation also gets one events.log line.
Mini ticket folder IDs (T-99484...) stay with tools/task_ids.py; this is only the Board series.
No network, no model calls.
"""
from __future__ import annotations

import argparse
import datetime as dt
import fcntl
import json
import os
import re
import sys
from pathlib import Path

QUEUE = Path(os.environ.get("AQ_ROOT") or (Path.home() / "agent-queue"))
DEFAULT_FLOOR = 22000  # above every ID seen in live Board + caches + recovery on Nov 27 (max T-21788)
SHORT = re.compile(r"\bT-(\d{1,7})\b")


def paths(queue=None):
    q = Path(queue or QUEUE)
    d = q / "state" / "board-id"
    return {"q": q, "dir": d, "counter": d / "counter", "lock": d / "lock",
            "ledger": q / "dispatch" / "board-id-ledger.jsonl", "events": q / "events.log"}


def now_et():
    return dt.datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S ET")


class Locked:
    def __init__(self, p):
        self.p = p

    def __enter__(self):
        self.p["dir"].mkdir(parents=True, exist_ok=True)
        self.p["ledger"].parent.mkdir(parents=True, exist_ok=True)
        self.fh = open(self.p["lock"], "a")
        fcntl.flock(self.fh, fcntl.LOCK_EX)
        return self

    def __exit__(self, *a):
        fcntl.flock(self.fh, fcntl.LOCK_UN)
        self.fh.close()


def ledger(p):
    out = []
    try:
        with open(p["ledger"]) as fh:
            for line in fh:
                line = line.strip()
                if line:
                    try:
                        out.append(json.loads(line))
                    except ValueError:
                        pass
    except OSError:
        pass
    return out


def ledger_max(p):
    m = 0
    for r in ledger(p):
        m = max(m, int(r.get("last") or r.get("n") or 0))
    return m


def known_files(p, extra_files=()):
    q = p["q"]
    files = [q / "state" / "board-ids-cache.json", q / "pending-board-update.tsv",
             q / "taskboard-recovery" / "rebuilt.csv", q / "taskboard-recovery" / "known-missing-ids.txt"]
    rec = q / "taskboard-recovery"
    if rec.is_dir():
        files.extend(sorted(rec.glob("id-renumber-map*.tsv")))
    files += [Path(f) for f in extra_files]
    return files


def known_max(p, extra_files=()):
    """Highest short Board ID in local caches (cheap greps; never reads the network)."""
    m = 0
    for f in known_files(p, extra_files):
        try:
            for x in SHORT.findall(Path(f).read_text(errors="replace")):
                m = max(m, int(x))
        except OSError:
            continue
    return m


def normalize_agent(name):
    return re.sub(r"\s+", " ", name or "").strip().casefold()


def reserved_blocks(p):
    return [r for r in ledger(p) if r.get("kind") == "block"]


def block_for_agent(p, agent):
    key = normalize_agent(agent)
    if not key:
        return None
    for r in reserved_blocks(p):
        if normalize_agent(r.get("agent")) == key:
            return int(r["first"]), int(r["last"]), r.get("agent")
    return None


def used_in_range(p, first, last, extra_files=()):
    """Every ID already taken inside [first, last], from the ledger and local caches."""
    used = set()
    for r in ledger(p):
        if r.get("kind") != "id":
            continue
        a, b = int(r.get("first") or 0), int(r.get("last") or 0)
        lo, hi = max(a, first), min(b, last)
        if lo <= hi:
            used.update(range(lo, hi + 1))
    for f in known_files(p, extra_files):
        try:
            for x in SHORT.findall(Path(f).read_text(errors="replace")):
                n = int(x)
                if first <= n <= last:
                    used.add(n)
        except OSError:
            continue
    return used


def take_from_block(first, last, used, count, agent):
    ids = []
    n = first
    while n <= last and len(ids) < count:
        if n not in used:
            ids.append(n)
        n += 1
    if len(ids) < count:
        free = sum(1 for i in range(first, last + 1) if i not in used)
        raise SystemExit(
            f"board_id: {agent} block T-{first}..T-{last} exhausted or too small "
            f"(need {count}, {free} free). Refusing to allocate outside the reserved block."
        )
    return ids


def read_counter(p):
    try:
        return int(p["counter"].read_text().strip())
    except (OSError, ValueError):
        return 0


def write_counter(p, n):
    tmp = p["counter"].with_suffix(".tmp")
    tmp.write_text(f"{n}\n")
    os.replace(tmp, p["counter"])


def append(p, rec):
    with open(p["ledger"], "a") as fh:
        fh.write(json.dumps(rec, sort_keys=True) + "\n")
        fh.flush()
        os.fsync(fh.fileno())


def event(p, agent, kind, detail):
    line = "\t".join(str(x).replace("\t", " ").replace("\n", " ") for x in (now_et(), agent, kind, detail))
    try:
        with open(p["events"], "a") as fh:
            fh.write(line + "\n")
    except OSError:
        pass


def _raw_counter(p, floor=None):
    n = read_counter(p)
    if n <= 0:  # first run: seed above everything known
        n = max(DEFAULT_FLOOR, known_max(p) + 1)
    return max(n, ledger_max(p) + 1, int(floor or 0))


def _skip_reserved(p, n, count=1):
    """Advance n until [n, n+count-1] sits entirely outside every reserved block."""
    reserved = sorted((int(r["first"]), int(r["last"])) for r in reserved_blocks(p))
    changed = True
    while changed:
        changed = False
        end = n + count - 1
        for a, b in reserved:
            if not (end < a or n > b):
                n = b + 1
                changed = True
                break
    return n


def _next_free(p, floor=None, count=1):
    return _skip_reserved(p, _raw_counter(p, floor), count)


def allocate(agent, count=1, queue=None):
    if not agent or not re.match(r"^[A-Za-z0-9 ._-]{2,40}$", agent):
        raise SystemExit("board_id: --agent NAME is required (letters, digits, space, dot, dash)")
    count = max(1, min(int(count), 100))
    p = paths(queue)
    with Locked(p):
        blk = block_for_agent(p, agent)
        if blk:
            first, last, canon = blk
            used = used_in_range(p, first, last)
            nums = take_from_block(first, last, used, count, canon)
            ids = [f"T-{n}" for n in nums]
            rec = {"ts": now_et(), "kind": "id", "agent": agent, "first": nums[0],
                   "last": nums[-1], "ids": ids, "block": f"T-{first}..T-{last}"}
            append(p, rec)
            # Do not move the Mini counter. It was already advanced past every reserved
            # block when the block was reserved. Lowering it would be a new collision bug.
        else:
            start = _next_free(p, count=count)
            ids = [f"T-{n}" for n in range(start, start + count)]
            append(p, {"ts": now_et(), "kind": "id", "agent": agent, "first": start,
                       "last": start + count - 1, "ids": ids})
            write_counter(p, start + count)
    event(p, agent, "board-id-allocated", " ".join(ids))
    return ids


def reserve_block(agent, size=100, queue=None):
    size = max(10, min(int(size), 1000))
    p = paths(queue)
    with Locked(p):
        start = _next_free(p, count=size)
        rec = {"ts": now_et(), "kind": "block", "agent": agent, "first": start, "last": start + size - 1}
        append(p, rec)
        write_counter(p, start + size)
    event(p, agent, "board-id-block-reserved", f"T-{start}..T-{start + size - 1}")
    return rec


def blocks(queue=None):
    return reserved_blocks(paths(queue))


def owner(ident, queue=None):
    m = SHORT.search(ident or "")
    if not m:
        return None
    n = int(m.group(1))
    p = paths(queue)
    # Prefer a specific id allocation over the reserved block that contains it.
    found = None
    for r in ledger(p):
        if int(r.get("first") or 0) <= n <= int(r.get("last") or 0):
            if r.get("kind") == "id":
                return r
            if found is None:
                found = r
    return found


def seed(floor=None, ids_file=None, queue=None):
    p = paths(queue)
    with Locked(p):
        cur = read_counter(p)
        extra = [ids_file] if ids_file else []
        new = max(cur, known_max(p, extra) + 1, ledger_max(p) + 1, int(floor or 0), DEFAULT_FLOOR if cur <= 0 else 0)
        new = _skip_reserved(p, new)
        write_counter(p, new)
    event(p, "mini-ops", "board-id-seed", f"counter {cur} -> {new}")
    return {"before": cur, "after": new}


def verify(queue=None):
    p = paths(queue)
    block_spans, block_overlaps = [], []
    for r in reserved_blocks(p):
        a, b = int(r.get("first") or 0), int(r.get("last") or 0)
        for s in block_spans:
            if not (b < s[0] or a > s[1]):
                block_overlaps.append(f"T-{max(a, s[0])}..T-{min(b, s[1])} ({r.get('agent')} vs {s[2]})")
        block_spans.append((a, b, r.get("agent")))
    id_spans, id_overlaps, out_of_block = [], [], []
    for r in ledger(p):
        if r.get("kind") != "id":
            continue
        a, b = int(r.get("first") or 0), int(r.get("last") or 0)
        for s in id_spans:
            if not (b < s[0] or a > s[1]):
                id_overlaps.append(f"T-{max(a, s[0])}..T-{min(b, s[1])} ({r.get('agent')} vs {s[2]})")
        id_spans.append((a, b, r.get("agent")))
        blk = block_for_agent(p, r.get("agent"))
        if not blk:
            continue
        first, last, canon = blk
        for n in range(a, b + 1):
            if not (first <= n <= last):
                out_of_block.append({"id": f"T-{n}", "agent": r.get("agent"), "ts": r.get("ts"),
                                     "block": f"T-{first}..T-{last}"})
    overlaps = block_overlaps + id_overlaps
    return {"records": len(block_spans) + len(id_spans), "overlaps": overlaps,
            "out_of_block": out_of_block, "ok": not overlaps}


def main(argv=None):
    ap = argparse.ArgumentParser(prog="board_id.py")
    sub = ap.add_subparsers(dest="cmd", required=True)
    n = sub.add_parser("next"); n.add_argument("--agent", required=True); n.add_argument("--count", type=int, default=1)
    b = sub.add_parser("reserve-block"); b.add_argument("--agent", required=True); b.add_argument("--size", type=int, default=100)
    sub.add_parser("blocks")
    o = sub.add_parser("owner"); o.add_argument("id")
    s = sub.add_parser("seed"); s.add_argument("--floor", type=int); s.add_argument("--ids-file")
    sub.add_parser("verify")
    a = ap.parse_args(argv)
    if a.cmd == "next":
        print("\n".join(allocate(a.agent, a.count)))
    elif a.cmd == "reserve-block":
        r = reserve_block(a.agent, a.size); print(f"{r['agent']}: T-{r['first']}..T-{r['last']}")
    elif a.cmd == "blocks":
        for r in blocks():
            print(f"{r['agent']}\tT-{r['first']}..T-{r['last']}\t{r['ts']}")
    elif a.cmd == "owner":
        print(json.dumps(owner(a.id)))
    elif a.cmd == "seed":
        print(json.dumps(seed(a.floor, a.ids_file)))
    elif a.cmd == "verify":
        r = verify(); print(json.dumps(r)); return 0 if r["ok"] else 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
