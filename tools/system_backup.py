#!/usr/bin/env python3
"""Daily versioned backup of the agent system to a PRIVATE GitHub repo (Rodney, voice, Dec 4 2026).

What it does (see runbooks/RESTORE_FROM_BACKUP.md):
  1. Selects files from ~/agent-queue, bot config (~/.codex, ~/.claude) and the com.exampleowner.* launchd
     plists, with exclusions for secrets, logs, caches, binaries and big files.
  2. Copies them into a separate mirror (~/agent-system-backup). It only READS the sources and never
     deletes or changes anything in them. Files that vanished from the sources are simply left out of the
     next commit (no deletion anywhere); git history keeps every earlier state.
  3. Scans every staged file with tools/secret_scan.py patterns, then scans the new commit with gitleaks.
     Any finding aborts before the push (value never printed).
  4. Verifies the remote repo is PRIVATE, commits with a dated message, tags backup-YYYYMMDD-HHMM, pushes.
  5. Appends a row to state/backup_log.tsv. On failure raises ALERT-BACKUP-FAILED through tools/raise_alert.py
     (one flag, 30 minute iMessage cooldown, quiet overnight). On success clears that alert.
Idempotent: if the selected tree equals the last commit, no commit or tag is made (row status no-change).
Usage: system_backup.py [--dry-run] [--no-push] [--no-alert]
"""
import argparse, fcntl, fnmatch, hashlib, json, os, re, shutil, subprocess, sys, time
import datetime as dt
from pathlib import Path
from zoneinfo import ZoneInfo

HOME = Path.home()
Q = Path(os.environ.get("AGENT_QUEUE", HOME / "agent-queue"))
MIRROR = Path(os.environ.get("BACKUP_MIRROR", HOME / "agent-system-backup"))
REPO = "rodneyg/agent-system-backup"
REMOTE = "https://github.com/%s.git" % REPO
ET = ZoneInfo("America/Detroit")
MAX_FILE = int(os.environ.get("BACKUP_MAX_FILE_BYTES", 1_000_000))
MAX_TOTAL = int(os.environ.get("BACKUP_MAX_TOTAL_BYTES", 400_000_000))
LOG = Q / "state" / "backup_log.tsv"
LOG_HEADER = "date_et\tstatus\tcommit\ttag\tstaged_bytes\tfile_count\tskipped_count\tnote\n"
ALLOW = Q / "config" / "backup_scan_allowlist.txt"      # lines: relative/path:line  (confirmed fake test data only)
GITLEAKS_CFG = Q / "config" / "gitleaks_backup.toml"
RUNBOOK = Q / "runbooks" / "RESTORE_FROM_BACKUP.md"
EXCLUDE = Q / "config" / "backup_exclude.txt"            # glob patterns on the path inside the backup tree
# Built in (lives in the repo, not only in local config) so the Dec 5 3 AM failure cannot come back:
# state/batches/<id>/shared/<project> holds full working copies of product repos (Safe, SafeDose, vouch, agent-os)
# that batch runs clone. They have their own GitHub remotes, are not agent system state, add GBs, and carry
# test fixtures plus public client config that trip the scanner (416 hits on Dec 5, none a stored credential).
# Batch metadata next to them (manifest.json, state.json, leader.log) is still backed up.
BUILTIN_EXCLUDE = ["state/batches/*/shared/*"]

ROOT_DIRS = ["rules", "config", "state", "tools", "runbooks", "reports", "docs", "templates", "playbooks",
             "style", "objectives", "agents"]
SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", "cache", ".cache", "Cache", "tmp",
             "profiles", "agent-os-sync", "session-env", "sessions", "projects", "backups", "shell-snapshots",
             "telemetry", "plugins", ".system", ".trash", "synced", "downloads", ".ssh", ".gnupg"}
CODE_EXT = {".py", ".sh", ".mjs", ".js", ".ts", ".md"}
SKIP_NAMES = ["*.env", "*.env.*", ".env", ".env.*", "auth.json*", "*.pem", "*.key", "*.p12", "*.pfx",
              "*.keychain*", "*keychain*", "id_rsa*", "id_ed25519*", "*lastpass*", "*.sqlite*", "*.db",
              "*.log", "*.log.*", "*.gz", "*.tgz", "*.zip", "*.dmg", "*.lock", "*.bak", "*.bak-*", "*.bak.*",
              "*.png", "*.jpg", "*.jpeg", "*.gif", "*.webp", "*.heic", "*.mp4", "*.mov", "*.m4a", "*.wav",
              "*.pdf", "*.docx", "*.xlsx", "*.pptx", ".DS_Store", "*.pyc", "*.sock", "*.pid"]
SECRETISH = ["*token*", "*secret*", "*credential*", "*cookie*", "*oauth*", "*passw*", "*api-key*", "*api_key*", "*apikey*"]


def now():
    return dt.datetime.now(tz=ET)


def sh(cmd, cwd=None, env=None, check=True):
    e = dict(os.environ)
    if env:
        e.update(env)
    r = subprocess.run(cmd, cwd=str(cwd) if cwd else None, env=e, capture_output=True, text=True)
    if check and r.returncode != 0:
        raise RuntimeError("%s failed (%d): %s" % (" ".join(cmd[:3]), r.returncode, redact((r.stderr or r.stdout)[-300:])))
    return r


def redact(s):
    return re.sub(r"[A-Za-z0-9_\-]{24,}", "<redacted>", s or "").replace("\n", " ")


def skip_reason(p, name):
    low = name.lower()
    if name.startswith("."):
        return "hidden-file"
    for g in SKIP_NAMES:
        if fnmatch.fnmatch(low, g.lower()):
            return "excluded-name"
    if Path(name).suffix not in CODE_EXT:
        for g in SECRETISH:
            if fnmatch.fnmatch(low, g):
                return "secret-ish-name"
    return None


def walk(base, dest_prefix, out, skipped, root_files_only=False):
    base = Path(base)
    if not base.exists():
        return
    if base.is_file():
        entries = [(base.parent, [], [base.name])]
    else:
        entries = os.walk(base, followlinks=False)
    for dirpath, dirnames, filenames in entries:
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS)
        if root_files_only:
            dirnames[:] = []
        for fn in sorted(filenames):
            p = Path(dirpath) / fn
            rel = p.relative_to(base if base.is_dir() else base.parent)
            if p.is_symlink():
                skipped["symlink"] = skipped.get("symlink", 0) + 1
                continue
            if fn.startswith("ALERT-") and dest_prefix == "agent-queue":
                skipped["runtime-alert"] = skipped.get("runtime-alert", 0) + 1
                continue
            r = skip_reason(p, fn)
            if r:
                skipped[r] = skipped.get(r, 0) + 1
                continue
            try:
                size = p.stat().st_size
            except OSError:
                skipped["unreadable"] = skipped.get("unreadable", 0) + 1
                continue
            if size > MAX_FILE:
                skipped["too-large"] = skipped.get("too-large", 0) + 1
                continue
            out.append((p, "%s/%s" % (dest_prefix, rel.as_posix()), size))


def select_files():
    out, skipped = [], {}
    walk(Q, "agent-queue", out, skipped, root_files_only=True)
    for d in ROOT_DIRS:
        walk(Q / d, "agent-queue/" + d, out, skipped)
    walk(HOME / ".codex" / "AGENTS.md", "bot-config/codex", out, skipped)
    walk(HOME / ".codex" / "config.toml", "bot-config/codex", out, skipped)
    walk(HOME / ".codex" / "high.config.toml", "bot-config/codex", out, skipped)
    walk(HOME / ".codex" / "skills", "bot-config/codex/skills", out, skipped)
    walk(HOME / ".claude" / "CLAUDE.md", "bot-config/claude", out, skipped)
    for f in ("settings.json", "settings.local.json"):
        walk(HOME / ".claude" / f, "bot-config/claude", out, skipped)
    walk(HOME / ".claude" / "skills", "bot-config/claude/skills", out, skipped)
    la = HOME / "Library" / "LaunchAgents"
    if la.exists():
        for p in sorted(la.glob("com.exampleowner.*")):
            if p.is_file() and not p.is_symlink() and (p.suffix == ".plist" or ".plist.disabled" in p.name):
                out.append((p, "launchagents/" + p.name, p.stat().st_size))
            else:
                skipped["launchagent-other"] = skipped.get("launchagent-other", 0) + 1
    return out, skipped


def load_exclude():
    pats = list(BUILTIN_EXCLUDE)
    if EXCLUDE.exists():
        for ln in EXCLUDE.read_text().splitlines():
            ln = ln.strip()
            if ln and not ln.startswith("#"):
                pats.append(ln)
    return pats


def apply_exclude(files, skipped):
    pats = load_exclude()
    keep = []
    for f in files:
        rel = f[1]
        if any(fnmatch.fnmatch(rel, "agent-queue/" + g) or fnmatch.fnmatch(rel, g) for g in pats):
            skipped["listed-exclude"] = skipped.get("listed-exclude", 0) + 1
        else:
            keep.append(f)
    return keep


def load_allow():
    s = set()
    if ALLOW.exists():
        for ln in ALLOW.read_text().splitlines():
            ln = ln.strip()
            if ln and not ln.startswith("#"):
                s.add(ln)
    return s


def read_text(p):
    try:
        return p.read_text(encoding="utf-8")
    except (UnicodeDecodeError, OSError):
        return None


def drop_binary(files, skipped):
    keep = []
    for f in files:
        if read_text(f[0]) is None:
            skipped["non-text"] = skipped.get("non-text", 0) + 1
        else:
            keep.append(f)
    return keep


def scan_files(files):
    sys.path.insert(0, str(Q / "tools"))
    import secret_scan
    allow = load_allow()
    hits = []
    for p, dest, size in files:
        text = read_text(p)
        if text is None:
            continue
        rel = dest.split("/", 1)[1] if dest.startswith("agent-queue/") else dest
        for n, name in secret_scan.scan_text(text, code=p.suffix in (".py", ".sh", ".js", ".ts")):
            if ("%s:%d" % (rel, n)) in allow:
                continue
            hits.append((dest, n, name))
    return hits


def copy_to_mirror(files):
    total = 0
    for p, dest, size in files:
        d = MIRROR / dest
        d.parent.mkdir(parents=True, exist_ok=True)
        st = p.stat()
        if d.exists():
            ds = d.stat()
            if ds.st_size == st.st_size and int(ds.st_mtime) == int(st.st_mtime):
                total += size
                continue
        shutil.copy2(str(p), str(d))
        total += size
    return total


def git(*a, **k):
    return sh(["git", "-C", str(MIRROR)] + list(a), **k)


def ensure_repo():
    MIRROR.mkdir(parents=True, exist_ok=True)
    if not (MIRROR / ".git").exists():
        sh(["git", "init", "-q", "-b", "main", str(MIRROR)])
        git("remote", "add", "origin", REMOTE)
    git("config", "user.name", "Rodney agent system backup")
    git("config", "user.email", "6868495+rodneyg@users.noreply.github.com")
    git("config", "commit.gpgsign", "false")
    r = git("fetch", "-q", "origin", check=False)
    return r


def check_private():
    r = sh(["gh", "repo", "view", REPO, "--json", "visibility", "-q", ".visibility"])
    if r.stdout.strip() != "PRIVATE":
        raise RuntimeError("backup repo visibility is %s, refusing to push" % r.stdout.strip())


def write_log(status, commit="", tag="", size=0, count=0, skipped=0, note=""):
    LOG.parent.mkdir(parents=True, exist_ok=True)
    new = not LOG.exists()
    with LOG.open("a", encoding="utf-8") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        if new:
            fh.write(LOG_HEADER)
        fh.write("%s\t%s\t%s\t%s\t%d\t%d\t%d\t%s\n" % (now().strftime("%Y-%m-%d %H:%M ET"), status, commit, tag,
                                                        size, count, skipped, note.replace("\t", " ").replace("\n", " ")[:300]))


def alert(kind_reason, clear=False):
    cmd = [sys.executable, str(Q / "tools" / "raise_alert.py"), "--queue", str(Q), "--kind", "BACKUP-FAILED"]
    cmd += ["--clear"] if clear else ["--reason", kind_reason]
    subprocess.run(cmd, capture_output=True, text=True)


def run(args):
    t = now()
    files, skipped = select_files()
    files = drop_binary(apply_exclude(files, skipped), skipped)
    total = sum(f[2] for f in files)
    nskip = sum(skipped.values())
    if total > MAX_TOTAL:
        raise RuntimeError("staged size %d exceeds cap %d; refusing" % (total, MAX_TOTAL))
    hits = scan_files(files)
    if hits:
        for d, n, name in hits[:20]:
            print("secret-scan: %s:%d possible %s (value not shown)" % (d, n, name))
        raise RuntimeError("secret scan found %d possible secret(s) in the staged files; push aborted. First: %s:%d %s"
                           % (len(hits), hits[0][0], hits[0][1], hits[0][2]))
    print("selected %d files, %d bytes; skipped %d %s; secret scan clean" % (len(files), total, nskip, json.dumps(skipped, sort_keys=True)))
    if args.dry_run:
        return 0
    ensure_repo()
    copy_to_mirror(files)
    (MIRROR / "BACKUP_MANIFEST.json").write_text(json.dumps(
        {"source_host": "Rodney Mac Mini", "file_count": len(files), "staged_bytes": total,
         "skipped_by_reason": skipped, "max_file_bytes": MAX_FILE,
         "restore": "see README.md"}, indent=2, sort_keys=True) + "\n")
    if RUNBOOK.exists():
        shutil.copyfile(str(RUNBOOK), str(MIRROR / "README.md"))
    listing = sorted([d for _, d, _ in files] + ["BACKUP_MANIFEST.json"] + (["README.md"] if RUNBOOK.exists() else []))
    git("read-tree", "--empty")
    r = subprocess.run(["git", "-C", str(MIRROR), "add", "-f", "--pathspec-from-file=-", "--pathspec-file-nul"],
                       input="\0".join(listing) + "\0", capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError("git add failed: " + redact(r.stderr[-300:]))
    tree = git("write-tree").stdout.strip()
    head = git("rev-parse", "--verify", "-q", "HEAD", check=False).stdout.strip()
    old_tree = git("rev-parse", "--verify", "-q", "HEAD^{tree}", check=False).stdout.strip() if head else ""
    if head and tree == old_tree:
        remote_head = git("rev-parse", "--verify", "-q", "refs/remotes/origin/main", check=False).stdout.strip()
        if remote_head != head and not args.no_push:
            # an earlier run committed and tagged but did not push: finish that push now
            check_private()
            git("push", "-q", "origin", "main")
            git("push", "-q", "origin", "--tags")
            write_log("ok", head[:10], "", total, len(listing), nskip, "pushed earlier unpushed commit")
            print("pushed earlier unpushed commit %s" % head[:10])
            if not args.no_alert:
                alert("", clear=True)
            return 0
        write_log("no-change", head[:10], "", total, len(listing), nskip, "tree identical to last backup")
        print("no change since last backup (%s); nothing to commit" % head[:10])
        if not args.no_alert:
            alert("", clear=True)
        return 0
    check_private()
    stamp = t.strftime("%Y%m%d-%H%M")
    tag = "backup-" + stamp
    n = 1
    while git("rev-parse", "-q", "--verify", "refs/tags/" + tag, check=False).returncode == 0:
        n += 1
        tag = "backup-%s-%d" % (stamp, n)
    git("commit", "-q", "-m", "backup %s (%d files, %.1f MB)" % (t.strftime("%Y-%m-%d %H:%M ET"), len(listing), total / 1e6))
    commit = git("rev-parse", "HEAD").stdout.strip()
    # gitleaks on the new commit only; rewind the branch if it finds anything
    rep = Path("/tmp/gitleaks-backup-report.json")
    cmd = ["gitleaks", "git", "--no-banner", "--redact", "--log-opts=-1", "-r", str(rep), str(MIRROR)]
    if GITLEAKS_CFG.exists():
        cmd += ["--config", str(GITLEAKS_CFG)]
    g = subprocess.run(cmd, capture_output=True, text=True)
    if g.returncode != 0:
        if head:
            git("update-ref", "refs/heads/main", head)
        else:
            git("update-ref", "-d", "refs/heads/main")
        try:
            found = json.loads(rep.read_text())
        except Exception:
            found = []
        desc = "; ".join("%s %s:%s" % (x.get("RuleID"), x.get("File"), x.get("StartLine")) for x in found[:5])
        raise RuntimeError("gitleaks flagged %d finding(s) in the new commit (%s); push aborted, branch rewound. "
                           "Fix by listing the file in config/backup_exclude.txt after checking it" % (len(found), desc or "details unavailable"))
    git("tag", "-a", tag, "-m", "agent system backup " + t.strftime("%Y-%m-%d %H:%M ET"))
    if args.no_push:
        write_log("committed-not-pushed", commit[:10], tag, total, len(listing), nskip, "no-push")
        return 0
    git("push", "-q", "origin", "main")
    git("push", "-q", "origin", "--tags")
    write_log("ok", commit[:10], tag, total, len(listing), nskip, "pushed")
    print("backup ok: commit %s tag %s files %d bytes %d" % (commit[:10], tag, len(listing), total))
    if not args.no_alert:
        alert("", clear=True)
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--no-push", action="store_true")
    ap.add_argument("--no-alert", action="store_true")
    args = ap.parse_args(argv)
    lock = open(str(Q / "state" / "system_backup.lock"), "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        print("another backup is running; exiting")
        return 0
    try:
        return run(args)
    except Exception as e:
        msg = redact(str(e))[:300]
        print("BACKUP FAILED: " + msg, file=sys.stderr)
        if not args.dry_run:
            write_log("failed", note=msg)
            if not args.no_alert:
                alert("System backup failed: " + msg + " (see state/backup_log.tsv, runbooks/RESTORE_FROM_BACKUP.md)")
        return 1


if __name__ == "__main__":
    sys.exit(main())
