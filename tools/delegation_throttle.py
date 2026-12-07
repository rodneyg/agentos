#!/usr/bin/env python3
"""Delegation throttle and reconciler (Rodney Dec 4 2026 9:10 PM: stop the zombie delegation loop).

Generators (tools/work_feeder.py, tools/cloud_fill.py) ask allowance(q, lane) before they stage anything:
  * per lane, open (pending) delegation rows must stay below the lane's real capacity:
      local = LOCAL_CAP (first line; 0 = gate off, then the dispatcher's HEADLESS_CAP),
      cloud = the dispatcher's measured CLOUD_CAP in dispatch/capacity.state (else the CLOUD_CAP file).
  * nothing is staged on any lane while total pending is at or above the global ceiling
    (DELEG_PENDING_CEILING file, default 16).
reconcile(q) closes pending rows whose ticket finished (RESULT.md), was parked or vanished, through
tools/delegation_log.py update (append only, explicit reasons, success only through the proof gate).

CLI:
  delegation_throttle.py status              counts, caps and allowance per lane (JSON)
  delegation_throttle.py reconcile [--apply] [--orphan-min 120]
Never deletes files. No secrets.
"""
from __future__ import annotations

import argparse, glob, json, os, re, subprocess, sys, time
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))
import delegation_log as dl  # noqa: E402

DEFAULT_CEILING = 16
TID_RE = re.compile(r"T-[0-9A-Za-z]{6,}(?=[-.\s:;,]|$)")
TICKET_SUBDIRS = ("ready", "next-queue", "parked", "held", "completed", "failed", "cancelled", "superseded")


def _first_int(p: Path):
    try:
        m = re.search(r"\d+", p.read_text().splitlines()[0])
        return int(m.group()) if m else None
    except (OSError, IndexError):
        return None


def _dispatch_state(q: Path) -> dict:
    out = {}
    try:
        for line in (q / "dispatch" / "capacity.state").read_text().splitlines():
            if "=" in line:
                k, v = line.split("=", 1)
                out[k.strip()] = v.strip()
    except OSError:
        pass
    return out


def lane_of(row: dict) -> str:
    blob = f"{row.get('bot','')} {row.get('tool','')}".lower()
    return "cloud" if "cloud" in blob else "local"


def caps(q: Path) -> dict:
    ds = _dispatch_state(q)
    def ds_int(k):
        try:
            return int(re.search(r"\d+", ds.get(k, "")).group())
        except (AttributeError, ValueError):
            return None
    local = _first_int(q / "LOCAL_CAP")
    if not local:  # 0 or missing = gate off: fall back to what the dispatcher actually runs
        local = ds_int("HEADLESS_CAP") or 2
    cloud = ds_int("CLOUD_CAP") or _first_int(q / "CLOUD_CAP") or 6
    ceiling = _first_int(q / "DELEG_PENDING_CEILING") or DEFAULT_CEILING
    return {"local": local, "cloud": cloud, "ceiling": ceiling}


def pending_rows(q: Path) -> list[dict]:
    return [r for r in dl.current(dl.read_rows(q)) if r.get("outcome") == "pending"]


def pending_counts(q: Path, rows=None) -> dict:
    """Open delegations that occupy dispatcher lanes (rows naming a T- ticket). Human or browser tasks with no
    ticket (a haircut booking, a Slack cleanup) do not use lane slots, so they are reported but not counted."""
    rows = pending_rows(q) if rows is None else rows
    c = {"local": 0, "cloud": 0, "unticketed": 0}
    for r in rows:
        if not ticket_id(r):
            c["unticketed"] += 1
            continue
        c[lane_of(r)] += 1
    c["total"] = c["local"] + c["cloud"]
    return c


def allowance(q: Path, lane: str, rows=None) -> tuple[int, str]:
    """(how many new delegations this lane may stage now, reason)."""
    q = Path(q)
    cp, pc = caps(q), pending_counts(q, rows)
    if pc["total"] >= cp["ceiling"]:
        return 0, f"global ceiling: {pc['total']} pending >= {cp['ceiling']}"
    cap = cp["cloud" if lane == "cloud" else "local"]
    room = min(cap - pc["cloud" if lane == "cloud" else "local"], cp["ceiling"] - pc["total"])
    if room <= 0:
        return 0, f"{lane} lane full: {pc[lane if lane == 'cloud' else 'local']} pending >= cap {cap}"
    return room, f"{lane} room {room} (pending {pc[lane if lane == 'cloud' else 'local']} of cap {cap}, total {pc['total']} of {cp['ceiling']})"


# ---------------------------------------------------------------- reconcile
def ticket_id(row: dict) -> str:
    m = TID_RE.search(f"{row.get('task','')} {row.get('evidence','')}")
    return m.group() if m else ""


def locate(q: Path, tid: str) -> list[Path]:
    home = Path.home()
    dirs = [Path(p) for p in glob.glob(str(home / f"{tid}-*")) if Path(p).is_dir()]
    for sub in TICKET_SUBDIRS:
        dirs += [Path(p) for p in glob.glob(str(q / sub / f"{tid}-*")) if Path(p).is_dir()]
    return dirs


def alive(q: Path, tid: str) -> bool:
    for pf in glob.glob(str(q / "cloud" / f"{tid}*.pid")):
        try:
            os.kill(int(Path(pf).read_text().split()[0]), 0)
            return True
        except (OSError, ValueError, IndexError):
            pass
    return False


def newest_mtime(d: Path) -> float:
    try:
        return max([d.stat().st_mtime] + [f.stat().st_mtime for f in d.iterdir()])
    except OSError:
        return 0.0


def _status(d: Path) -> tuple[str, str]:
    f = d / "RESULT.md"
    if not f.is_file():
        return "", ""
    lines = [l.strip() for l in f.read_text(errors="replace").splitlines() if l.strip()]
    st = lines[0].split(":", 1)[1].strip().upper() if lines and ":" in lines[0] else ""
    why = next((l for l in lines[1:] if not l.startswith("#")), "")
    return st, dl.DASH_RE.sub(",", why)[:220]


def decide(q: Path, row: dict, now: float | None = None, orphan_min: int = 120, proof=None) -> dict:
    """Pure-ish decision for one pending row: {"action": keep|success|failed|partial|cancelled, "reason", "dir"}."""
    now = now or time.time()
    tid = ticket_id(row)
    if not tid:
        return {"action": "keep", "reason": "no ticket id; owner closes it"}
    dirs = locate(q, tid)
    for d in dirs:
        st, why = _status(d)
        if st == "SUCCESS":
            pr = proof(d) if proof else {"ok": True}
            if pr.get("ok"):
                return {"action": "success", "dir": str(d), "reason": ""}
            r = str(pr.get("reason") or "")
            if "pending" in r and "failing []" in r:
                return {"action": "keep", "dir": str(d), "reason": "PR CI still running"}
            if (now - newest_mtime(d)) / 60 < 30:
                return {"action": "keep", "dir": str(d), "reason": f"proof not green yet, CI fix may still run: {r[:120]}"}
            return {"action": "partial", "dir": str(d), "reason": f"RESULT SUCCESS but proof gate failed: {r[:200]}"}
        if st in ("BLOCKED", "FAILED"):
            return {"action": "failed", "dir": str(d), "reason": f"ticket {st}: {why or 'see RESULT.md'}"}
    if alive(q, tid):
        return {"action": "keep", "reason": "cloud run alive"}
    for d in dirs:
        if d.parent.name == "parked":
            p = (d / "PARKED.md").read_text(errors="replace").splitlines()[0] if (d / "PARKED.md").is_file() else ""
            return {"action": "cancelled", "dir": str(d), "reason": f"parked, not launched: {dl.DASH_RE.sub(',', p)[:200] or 'parked/'}"}
        if d.parent.name in ("cancelled", "superseded"):
            return {"action": "cancelled", "dir": str(d), "reason": f"ticket moved to {d.parent.name}/"}
    if not dirs:
        return {"action": "cancelled", "reason": f"orphaned: ticket {tid} has no folder in ~/ or the queue and no live run"}
    age = (now - max(newest_mtime(d) for d in dirs)) / 60
    if age >= orphan_min:
        return {"action": "cancelled", "dir": str(dirs[0]),
                "reason": f"stale: no RESULT.md and no activity for {int(age)} min, no live run ({dirs[0].parent.name}/)"}
    return {"action": "keep", "dir": str(dirs[0]), "reason": f"queued or running, last activity {int(age)} min ago"}


def default_proof(d: Path) -> dict:
    try:
        import proof_of_work as pw
        return pw.check_ticket(str(d), write=False)
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "reason": f"proof gate unavailable: {type(e).__name__}"}


def _update(q: Path, did: str, outcome: str, reason: str = "", proof_dir: str = "", evidence: str = "") -> str:
    cmd = [sys.executable, str(TOOLS / "delegation_log.py"), "--queue", str(q), "update", did, "--outcome", outcome,
           "--no-notify"]
    if reason:
        cmd += ["--failure-reason", reason[:300]]
    if proof_dir:
        cmd += ["--proof-dir", proof_dir]
    if evidence:
        cmd += ["--evidence", evidence[:400]]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=180, cwd=str(q))
    return (r.stdout.strip() or r.stderr.strip())[:200]


def reconcile(q: Path, apply: bool = False, orphan_min: int = 120, only_generated: bool = False, proof=default_proof) -> list[dict]:
    out = []
    for row in pending_rows(q):
        if only_generated and not re.search(r"(Feeder|Cloud fill|Mini Ops|Advisor)", row.get("delegated_by", "")):
            continue
        dec = decide(q, row, orphan_min=orphan_min, proof=proof)
        dec["id"] = row["id"]
        if apply and dec["action"] != "keep":
            ev = (row.get("evidence") or "")
            if dec.get("dir") and dec["dir"] not in ev:
                ev = (ev + "; " if ev else "") + dec["dir"]
            dec["write"] = _update(q, row["id"], dec["action"], dec.get("reason", ""),
                                   proof_dir=dec.get("dir", "") if dec["action"] == "success" else "", evidence=ev)
        out.append(dec)
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--queue", default=str(Path(os.environ.get("AGENT_QUEUE") or Path.home() / "agent-queue")))
    sp = ap.add_subparsers(dest="cmd", required=True)
    sp.add_parser("status")
    r = sp.add_parser("reconcile")
    r.add_argument("--apply", action="store_true")
    r.add_argument("--orphan-min", type=int, default=120)
    a = ap.parse_args(argv)
    q = Path(a.queue)
    if a.cmd == "status":
        print(json.dumps({"caps": caps(q), "pending": pending_counts(q),
                          "allowance": {l: allowance(q, l) for l in ("local", "cloud")}}, indent=1))
        return 0
    res = reconcile(q, apply=a.apply, orphan_min=a.orphan_min)
    for d in res:
        print(f"{d['id']}\t{d['action']}\t{d.get('reason','')[:150]}\t{d.get('write','')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
