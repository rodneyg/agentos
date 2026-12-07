#!/usr/bin/env python3
"""Read-only extractor: authoritative per-task Board records from the Mini's task folders.

Never touches the queue. Emits TSV (Board Tasks columns A..S + review flags) for a T-ID range.
Authoritative sources, in order: <task>/attempts.json state + STAGE, RESULT.md, VERIFIED.md,
dispatch/outcomes.tsv, ready/ held/ parked/ canceled/ folders. Status vocabulary matches Board:
Done, Failed, Blocked, Verify failed, Needs attention, Ready, In progress, Backlog, Cancelled.
Usage: board_backfill_extract.py START END [--skip-ids FILE] > out.tsv
"""
import argparse, csv, glob, json, os, re, sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/Detroit")
H = Path.home()
Q = H / "agent-queue"
LOCS = [("home", H), ("superseded", Q / "superseded"), ("ready", Q / "ready"), ("held", Q / "held"),
        ("parked", Q / "parked"), ("canceled", Q / "canceled"), ("cancelled", Q / "cancelled")]
URL = re.compile(r"https?://[^\s<>\])\"']+")
PR = re.compile(r"https?://github\.com/[^\s/<>\])]+/[^\s/<>\])]+/(?:pull|issues)/\d+")
AREAS = [("apply", "Jobs"), ("applic", "Jobs"), ("recruiter", "Jobs"), ("linkedin", "Jobs"), ("resume", "Jobs"),
         ("discover-roles", "Jobs"), ("roles", "Jobs"), ("safedose", "SafeDose"), ("vouch", "Vouch"),
         ("templetoss", "TempleToss"), ("screenhawk", "ScreenHawk"), ("phantom", "Phantom"),
         ("seenclearly", "SeenClearly"), ("distribution", "Distribution"), ("reddit", "Distribution"),
         ("directory", "Distribution"), ("producthunt", "Distribution"), ("-ph-", "Distribution"),
         ("fiverr", "Revenue"), ("offer", "Revenue"), ("revenue", "Revenue"), ("stripe", "Revenue"),
         ("investor", "Revenue"), ("prod-smoke", "Operations"), ("gemini", "Operations"),
         ("docs", "Operations"), ("queue", "Operations"), ("overnight", "Operations"), ("guard", "Operations")]


def rd(p):
    try:
        return Path(p).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def clean(s, n=None):
    s = " ".join((s or "").replace("\u2014", "-").replace("\u2013", "-").replace("\t", " ").split())
    return s[:n].rstrip() if n else s


def ts(epoch):
    return datetime.fromtimestamp(epoch, ET).strftime("%Y-%m-%d %H:%M") if epoch else ""


def iso_et(s):
    try:
        return datetime.fromisoformat(s).astimezone(ET).strftime("%Y-%m-%d %H:%M")
    except Exception:
        return ""


def outcomes():
    out = {}
    for row in csv.reader(open(Q / "dispatch" / "outcomes.tsv", encoding="utf-8", errors="replace"), delimiter="\t"):
        if len(row) >= 7 and re.match(r"T-\d+", row[0]):
            out[row[0]] = row  # last attempt wins
    return out


_FOLDER_INDEX = None


def _build_folder_index():
    """One scandir per LOCS root, bucketed by ticket number. Avoids globbing
    home once per id (10k globs of ~10k leftovers, Nov 27 2026)."""
    index = {}
    for name, root in LOCS:
        try:
            with os.scandir(root) as it:
                for entry in it:
                    try:
                        if not entry.is_dir(follow_symlinks=False):
                            continue
                        m = re.match(r"T-(\d+)", entry.name)
                        if not m:
                            continue
                        index.setdefault(int(m.group(1)), []).append((name, Path(entry.path)))
                    except OSError:
                        continue
        except OSError:
            continue
    return index


def folders_for(n):
    global _FOLDER_INDEX
    if _FOLDER_INDEX is None:
        _FOLDER_INDEX = _build_folder_index()
    return list(_FOLDER_INDEX.get(int(n), []))


def area(slug, title):
    low = (slug + " " + title).lower()
    for k, v in AREAS:
        if k in low:
            return v
    return "Operations"


def summary_probe(rlines):
    for l in rlines[1:]:
        t = l.strip()
        if t and not t.startswith(("#", "|", "---", "```")):
            return t[:200]
    return ""


def record(n, oc):
    found = folders_for(n)
    if not found:
        return None
    primary = next((f for f in found if f[0] == "home"), found[0])
    loc, d = primary
    dups = [f"{a}:{p.name}" for a, p in found if p != d]
    slug = d.name
    task_md = rd(d / "TASK.md")
    first = next((l for l in task_md.splitlines() if l.strip()), "")
    title = clean(re.sub(r"^#\s*T-\d+\s*[-:]?\s*", "", first)) or clean(slug)
    lane = rd(d / "LANE").strip() or ("screen" if (d / "SCREEN").exists() else "")
    model = rd(d / "MODEL").strip()
    agent = {"headless": "Codex headless", "cloud": "Codex cloud", "screen": "Codex screen",
             "gemini": "Gemini"}.get(lane, "Codex" if not lane else lane)
    if model:
        agent += f" ({model})"
    low_title = (slug + " " + title).lower()
    result = rd(d / "RESULT.md")
    rlines = result.splitlines()
    rstat = ""
    if rlines and rlines[0].upper().startswith("STATUS:"):
        rstat = rlines[0].split(":", 1)[1].strip().upper()
    verified = rd(d / "VERIFIED.md")
    vm = re.search(r"^VERDICT:\s*(\S+)", verified, re.M | re.I)
    verdict = vm.group(1).upper() if vm else ""
    att = {}
    try:
        att = json.loads(rd(d / "attempts.json") or "{}")
    except ValueError:
        pass
    if isinstance(att, list):
        att = {"attempts": att, "attempt_count": len(att), "state": (att[-1].get("stage") if att and isinstance(att[-1], dict) else "")}
    if not isinstance(att, dict):
        att = {}
    state = (att.get("state") or rd(d / "STAGE").strip()).upper()
    n_att = att.get("attempt_count") or 1
    running = any(os.path.exists(p) for p in glob.glob(f"{Q}/headless/T-{n}-*.pid") + glob.glob(f"{Q}/cloud/T-{n}-*.pid"))
    flags = []
    if loc == "ready":
        status = "Ready"
    elif loc == "parked":
        status = "Backlog"; flags.append("parked, not run")
    elif loc == "held":
        status = "Blocked"; flags.append("held, not run")
    elif loc in ("canceled", "cancelled"):
        status = "Cancelled"
    elif (d / "NEEDS_ATTENTION").is_file() or state == "NEEDS_ATTENTION":
        status = "Needs attention"
    elif rstat == "SUCCESS":
        if verdict == "FAIL" or state == "VERIFY_FAILED":
            status = "Verify failed"
        elif verdict == "PASS" or state == "VERIFIED":
            status = "Done"
        else:
            status = "Done"; flags.append("RESULT SUCCESS but no VERIFIED verdict")
    elif rstat == "FAILED":
        status = "Failed"
    elif rstat == "BLOCKED":
        status = "Blocked"
    elif running:
        status = "In progress"
    elif not result:
        status = "Failed" if verified else "Ready"
        flags.append("no RESULT.md" + (" but VERIFIED.md present" if verified else " and not running"))
    elif verdict == "PASS" or (result.strip() and URL.search(result) and re.search(r"instinct|dots|muse", low_title)):
        status = "Done"; flags.append("no STATUS line; Done from VERIFIED PASS or published evidence link")
    else:
        status = "Needs attention"; flags.append("RESULT.md has no STATUS line")
    # review checks
    body = result
    urls = URL.findall(body)
    prs = PR.findall(body)
    link = prs[0] if prs else (urls[0].rstrip(".,;") if urls else "")
    ev = d / "evidence"
    has_ev = ev.is_dir() and any(ev.iterdir())
    if not link:
        link = f"Mini ~/{d.name}/RESULT.md" if result else ""
    low = (slug + " " + title).lower()
    if status == "Done":
        if not (urls or has_ev or result.strip()):
            flags.append("Done without link or evidence")
        if re.match(r"^T-\d+-(apply|gh-apply)|^apply", slug.split("-",2)[-1] if slug.startswith("T-") else slug) and not re.search(r"submitted|receipt|confirmation|applied|no application", body, re.I):
            flags.append("apply task: no submit/receipt wording in RESULT.md")
        if re.search(r"\b(could not|unable to|not completed|did not (?:finish|submit|complete))\b", body[:700], re.I):
            flags.append("review: Done but RESULT.md opening mentions an inability")
    if status == "Blocked" and loc == "home" and re.search(r"\b(produced|reviewed|analy[sz]ed|recorded|found)\b", summary_probe(rlines), re.I):
        flags.append("review: RESULT says BLOCKED but summary reports produced output")
    if oc and oc[3] == "SUCCESS" and oc[6] == "FAIL" and status == "Done":
        flags.append("outcomes.tsv verify FAIL (later attempt passed)")
    if oc and oc[3] != "SUCCESS" and status == "Done" and not (n_att and int(n_att) > 1):
        flags.append(f"outcomes.tsv says {oc[3]} but final RESULT is SUCCESS and verified")
    if n_att and int(n_att) > 1:
        flags.append(f"{n_att} attempts")
    if dups:
        flags.append("also found: " + ", ".join(dups))
    if "dup-idcollision" in slug:
        flags.append("id collision duplicate")
    summary = ""
    for l in rlines[1:]:
        t = l.strip()
        if t and not t.startswith(("#", "|", "---", "```", "Board row")):
            summary = clean(re.sub(r"[*_`]|\[([^\]]*)\]\([^)]*\)", r"\1", t), 160)
            break
    started = iso_et(oc[1]) if oc else ""
    finished = iso_et(oc[2]) if oc else ""
    try:
        rm = (d / "RESULT.md").stat().st_mtime
    except OSError:
        rm = 0
    created = started or ts((d / "TASK.md").stat().st_mtime if (d / "TASK.md").exists() else 0)
    done_at = finished or ts(rm)
    turn = ""
    if started and finished:
        try:
            m = (datetime.strptime(finished, "%Y-%m-%d %H:%M") - datetime.strptime(started, "%Y-%m-%d %H:%M")).total_seconds() / 60
            turn = f"{int(m)} min"
        except ValueError:
            pass
    return dict(id=f"T-{n}", title=title[:200], area=area(slug, title), status=status, agent=agent,
                sent=started, done=done_at if status in ("Done", "Failed", "Verify failed", "Blocked", "Needs attention") else "",
                turn=turn, link=link, summary=summary, created=created, started=started,
                finished=finished if status != "Ready" else "", flags="; ".join(flags), folder=d.name, loc=loc)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("start", type=int); ap.add_argument("end", type=int)
    ap.add_argument("--skip-ids", help="file of IDs already on the Board")
    a = ap.parse_args()
    skip = set(rd(a.skip_ids).split()) if a.skip_ids else set()
    oc = outcomes()
    cols = "id title area status agent sent done turn link summary created started finished flags folder loc".split()
    w = csv.writer(sys.stdout, delimiter="\t", lineterminator="\n")
    w.writerow(cols)
    for n in range(a.start, a.end + 1):
        if f"T-{n}" in skip:
            continue
        r = record(n, oc.get(f"T-{n}"))
        if r:
            w.writerow([r[c] for c in cols])


if __name__ == "__main__":
    main()
