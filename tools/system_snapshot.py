#!/usr/bin/env python3
"""Encrypted, versioned snapshot of the whole agent operating environment (Rodney, Dec 4 2026 7:35 PM ET,
directive area 4: "A private GitHub repository alone is not a complete backup of our operating environment").

Layer 2 of the backup system. Layer 1 is tools/system_backup.py (secret-free git mirror, 3:00 AM, history in
rodneyg/agent-system-backup). This layer adds what the git mirror deliberately leaves out: runtime state, task
records, ticket metadata, log tails, Codex/Claude memory databases, crontab and launchd runtime listing, and the
credentials the system needs to come back (rclone, gh, tokens, .env files), all encrypted. Runbook:
runbooks/BACKUP_AND_RESTORE.md.

Each run writes ~/Backups/agentos/<YYYYMMDD-HHMM>/ with:
  agentos-<id>.main.tar.zst.gpg     everything except credentials
  agentos-<id>.secrets.tar.zst.gpg  credentials only (rclone.conf, gh hosts, *.env, keys, auth.json)
  manifest.json                      archive sha256/md5/bytes, file counts, coverage by area (no paths, no values)
Each archive carries MANIFEST.tsv (path, bytes, sha256, mode) as its last member, so every restored file can be
checked. Files are read into memory, hashed and streamed tar -> zstd -> gpg (AES256, symmetric); plaintext never
touches the disk. The passphrase lives only in the macOS login Keychain (service agentos-backup-key) and is passed
to gpg on a private pipe, never on argv, never printed.

Rotation: the newest KEEP_LOCAL snapshots stay in ~/Backups/agentos; older ones are MOVED to
~/Backups/agentos/archive (never deleted). Off machine: the snapshot folder (encrypted archives + manifest only)
is copied with rclone (copy, never sync, never delete) to the Drive folder that docs/drive_filing_map.json gives for
kind "system backup" (06 Agent OS and Operations/System Backups (encrypted)) and checked with rclone check (md5).

Usage:
  system_snapshot.py init-key                 create the Keychain passphrase once (never prints it)
  system_snapshot.py run [--no-upload] [--verify] [--dry-run]
  system_snapshot.py restore --snapshot DIR --dest DIR      decrypt main archive into DEST (secrets stay sealed)
  system_snapshot.py restore-secrets --snapshot DIR --dest DIR   explicit, for a real recovery only
  system_snapshot.py verify-restore [--snapshot DIR]          isolated restore test (see runbook)
Read only on every live source. Never deletes anything.
"""
import argparse, csv, fcntl, fnmatch, hashlib, io, json, os, re, secrets as pysecrets, shutil, subprocess, sys
import tarfile, tempfile, time
import datetime as dt
from pathlib import Path

HOME = Path(os.environ.get("SNAPSHOT_HOME", str(Path.home())))
Q = Path(os.environ.get("AGENT_QUEUE", str(HOME / "agent-queue")))
DEST_ROOT = Path(os.environ.get("SNAPSHOT_DIR", str(HOME / "Backups" / "agentos")))
ARCHIVE_DIR = DEST_ROOT / "archive"
KEEP_LOCAL = int(os.environ.get("SNAPSHOT_KEEP_LOCAL", "14"))
KC_SERVICE, KC_ACCOUNT = "agentos-backup-key", "agentos-backup"
DRIVE_KIND = "system backup"   # folder comes from docs/drive_filing_map.json (rules/DRIVE_FILING_RULE.md), one source of truth
RCLONE_REMOTE = "gdrive:"
GPG = shutil.which("gpg") or "/opt/homebrew/bin/gpg"
ZSTD = shutil.which("zstd") or "/opt/homebrew/bin/zstd"
RCLONE = shutil.which("rclone") or "/opt/homebrew/bin/rclone"
SECURITY = "/usr/bin/security"
VERSION = 1

MAX_FILE = 25_000_000          # per file, state and knowledge
TICKET_META_MAX = 64_000       # per ticket metadata file
LOG_TAIL = 64_000              # bytes kept from the end of each log
MAX_MAIN_RAW = 1_500_000_000   # refuse runaway selections

SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", "cache", ".cache", "Cache", "caches", "tmp",
             "profiles", "session-env", "sessions", "shell-snapshots", "telemetry", "plugins", ".trash", "downloads",
             "screenshots", "browse-logs", "events-archive", "monshots", ".bp", "build", "DerivedData",
             "Default"}
JUNK_GLOBS = ["*.bak", "*.bak-*", "*.bak.*", "*.bak[0-9]*", "*.pre-*", "*.snap.*", "*.tmp", "*.tmp.*", "*.pyc",
              ".DS_Store", "*.sock", "*.pid", "*.lock", "*.gz", "*.tgz", "*.zip", "*.dmg", "*.png", "*.jpg", "*.jpeg",
              "*.gif", "*.webp", "*.webm", "*.mkv", "*.heic", "*.mp4", "*.mov", "*.m4a", "*.wav", "*.sqlite", "*.sqlite-*", "*.db",
              "*.db-*", ".metadata_never_index"]
# Saved third party web pages; sp.html is a saved copy of someone else's 404 page (COS-309), kept out on purpose.
EXCLUDE_REL = ["agent-queue/*.html", "agent-queue/state/tranco-top-1m.csv", "agent-queue/state/discovery-dirs.json",
               "agent-queue/state/postmortems.jsonl.*", "agent-queue/state/taskboard/board-live-*.csv"]
SECRET_GLOBS = ["*.env", ".env", ".env.*", "*.env.*", "auth.json", "*.pem", "*.key", "*.p12", "*.pfx", "*token*",
                "*secret*", "*credential*", "*cookie*", "*oauth*", "*passw*", "*api-key*", "*api_key*", "*apikey*",
                "rclone.conf", "hosts.yml"]
SECRET_OK_SUFFIX = {".py", ".sh", ".mjs", ".js", ".ts", ".md", ".tsv", ".json", ".jsonl", ".txt", ".csv", ".yaml"}
OLD_KEY_GLOBS = ["*.old.*", "*.old"]   # rotated credentials are not carried forward

AQ_FULL_DIRS = ["rules", "runbooks", "docs", "tools", "config", "agents", "objectives", "coordination", "templates",
                "playbooks", "style", "reports", "constraints", "tickets", "inbox", "taskboard-recovery", "tasks",
                "handoffs", "known-good", "dispatch", "state", "WatchdogRunner.app", "muse-out", "lab", "flywheels",
                "experiments"]
TICKET_QUEUES = ["ready", "completed", "parked", "canceled", "cancelled", "held", "failed"]
TICKET_META_EXT = {".md", ".json", ".tsv", ".txt", ".yaml", ".yml", ""}
LOG_DIRS = ["agent-queue", "agent-queue/logs", "agent-queue/dispatch", "agent-queue/tools"]

# Home relative extra sources: (path, mode) mode: "file", "tree"
EXTRA = [(".codex/AGENTS.md", "file"), (".codex/config.toml", "file"), (".codex/high.config.toml", "file"),
         (".codex/version.json", "file"), (".codex/skills", "tree"),
         (".claude/CLAUDE.md", "file"), (".claude/settings.json", "file"), (".claude/settings.local.json", "file"),
         (".claude/skills", "tree"), (".gemini/config", "tree"), (".gemini/GEMINI.md", "file"),
         (".gemini/settings.json", "file"),
         (".config/gh/config.yml", "file"), (".config/configstore", "tree"),
         (".local/bin", "scripts")]
SQLITE_DUMPS = [".codex/memories_1.sqlite", ".codex/goals_1.sqlite"]
SECRET_FILES = [".config/rclone/rclone.conf", ".config/gh/hosts.yml", ".config/slack-webhooks.env",
                ".config/screenhawk/openai.env", ".config/vouch/stats_token", ".config/safedose/stripe-live.key",
                ".config/safedose/stripe-test.key", ".config/stripe/config.toml", ".codex/auth.json"]
SECRET_SCAN_DIRS = ["agent-queue", ".config"]   # depth limited walk for *.env and friends

REQUIRED = ["agent-queue/TASKS.tsv", "agent-queue/AGENTS.md", "agent-queue/TASK_RULES.md", "agent-queue/CLOUD_CAP",
            "agent-queue/CLAUDE_CAP", "agent-queue/state/delegation_log.tsv", "agent-queue/rules",
            "agent-queue/runbooks/BACKUP_AND_RESTORE.md", "agent-queue/tools/system_snapshot.py",
            "agent-queue/tools/system_backup.py", "agent-queue/tools/incident_log.py",
            "agent-queue/state/taskboard/cos_tasks.tsv", "agent-queue/LEARNING_LOG.md", "agent-queue/state/learning_log.tsv",
            "system/symlinks.tsv",
            "Library/LaunchAgents/com.exampleowner.agentqueue.system-snapshot.plist",
            "Library/LaunchAgents/com.exampleowner.agentqueue.dispatcher.plist",
            ".codex/config.toml", "system/crontab.txt", "system/launchctl-list.txt"]
KEY_TSVS = ["agent-queue/TASKS.tsv", "agent-queue/state/delegation_log.tsv", "agent-queue/CAPABILITIES.tsv",
            "agent-queue/state/taskboard/cos_tasks.tsv", "agent-queue/state/backup_log.tsv"]
HELP_TOOLS = ["system_snapshot.py", "system_backup.py", "incident_log.py", "delegation_log.py", "agent_os_sync.py",
              "board_reconcile.py", "capacity_report.py", "raise_alert.py", "secret_scan.py"]


def now():
    return dt.datetime.now().astimezone()


def redact(s):
    return re.sub(r"[A-Za-z0-9_\-+/=]{24,}", "<redacted>", s or "").replace("\n", " ")


def matches(name, globs):
    low = name.lower()
    return any(fnmatch.fnmatch(low, g.lower()) for g in globs)


def is_secret_name(name):
    if not matches(name, SECRET_GLOBS):
        return False
    if name in ("rclone.conf", "hosts.yml", "auth.json") or matches(name, ["*.env", ".env", ".env.*", "*.env.*",
                                                                          "*.pem", "*.key", "*.p12", "*.pfx"]):
        return True
    return Path(name).suffix.lower() not in SECRET_OK_SUFFIX


# ---------------------------------------------------------------- selection
class Sel:
    def __init__(self):
        self.main = {}      # arcname -> ("path", Path) | ("bytes", bytes)
        self.secrets = {}
        self.skipped = {}
        self.area = {}
        self.links = []

    def skip(self, why):
        self.skipped[why] = self.skipped.get(why, 0) + 1

    def add(self, arc, src, area, secret=False, limit=MAX_FILE):
        target = self.secrets if secret else self.main
        if arc in target:
            return
        if isinstance(src, Path):
            try:
                st = src.stat()
            except OSError:
                return self.skip("unreadable")
            if st.st_size > limit:
                return self.skip("too-large")
        target[arc] = src
        k = "secrets" if secret else area
        self.area[k] = self.area.get(k, 0) + 1


def rel_home(p):
    return Path(p).relative_to(HOME).as_posix()


def walk_tree(sel, base, area, depth=None, limit=MAX_FILE):
    base = Path(base)
    if not base.exists():
        return
    if base.is_file():
        consider(sel, base, area, limit)
        return
    bd = len(base.parts)
    for dirpath, dirnames, filenames in os.walk(base, followlinks=False):
        dp = Path(dirpath)
        if depth is not None and len(dp.parts) - bd >= depth:
            dirnames[:] = []
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS and not matches(d, JUNK_GLOBS))
        for fn in sorted(filenames):
            consider(sel, dp / fn, area, limit)


def consider(sel, p, area, limit=MAX_FILE):
    name = p.name
    arc = rel_home(p)
    if p.is_symlink():
        # Keep the link itself (system/symlinks.tsv) and, for a regular file inside the home folder, its content
        # at the link path, so data reached through links (agent-queue/LEARNING_LOG.md -> ~/Work) is not lost.
        try:
            target = os.readlink(p)
            real = p.resolve()
        except OSError:
            return sel.skip("symlink-or-special")
        sel.links.append((arc, target))
        if not (real.is_file() and str(real).startswith(str(HOME) + "/")):
            return sel.skip("symlink-or-special")
        p = real
    elif not p.is_file():
        return sel.skip("symlink-or-special")
    if fnmatch.fnmatch(arc, "agent-queue/ALERT-*"):
        return sel.skip("runtime-alert")
    if any(fnmatch.fnmatch(arc, g) for g in EXCLUDE_REL):
        return sel.skip("listed-exclude")
    if matches(name, OLD_KEY_GLOBS) and is_secret_name(name.replace(".old", "")):
        return sel.skip("rotated-credential")
    if matches(name, JUNK_GLOBS):
        return sel.skip("junk-or-backup-copy")
    if is_secret_name(name) and not matches(name, ["*.example", "*.sample", "*.template"]):
        return sel.add(arc, p, area, secret=True, limit=1_000_000)
    if name.endswith(".log") or ".log." in name or name.endswith(".nohup"):
        return sel.skip("log-taken-as-tail")
    if matches(name, JUNK_GLOBS):
        return sel.skip("junk-or-backup-copy")
    sel.add(arc, p, area, limit=limit)


def tail_bytes(p, n=LOG_TAIL):
    with open(p, "rb") as fh:
        fh.seek(0, 2)
        size = fh.tell()
        fh.seek(max(0, size - n))
        data = fh.read()
    if size > n:
        nl = data.find(b"\n")
        data = b"[trimmed: last %d of %d bytes]\n" % (len(data) - nl - 1, size) + data[nl + 1:]
    return data


def sqlite_dump(p):
    import sqlite3
    con = sqlite3.connect("file:%s?mode=ro" % p, uri=True, timeout=10)
    try:
        return ("\n".join(con.iterdump()) + "\n").encode("utf-8")
    finally:
        con.close()


def run_out(cmd):
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
        return (r.stdout or "") + (("\n# stderr: " + r.stderr.strip()) if r.returncode and r.stderr else "")
    except Exception as e:
        return "# failed: %s\n" % e


def select():
    sel = Sel()
    # 1. agent-queue root files (rules, caps, TASKS.tsv, ledgers, scripts)
    for p in sorted(Q.iterdir()):
        if p.is_file():
            consider(sel, p, "agent-queue-root")
    # 2. whole trees
    for d in AQ_FULL_DIRS:
        area = "state" if d == "state" else ("dispatch" if d == "dispatch" else "agent-queue/" + d)
        walk_tree(sel, Q / d, area, depth=1 if d == "dispatch" else None)
    # 3. ticket metadata only (TASK.md, CHECKPOINT.md, RESULT.md, attempts.json ...), never bulky outputs
    for qd in TICKET_QUEUES:
        base = Q / qd
        if not base.is_dir():
            continue
        for t in sorted(base.iterdir()):
            files = [t] if t.is_file() else sorted(x for x in t.iterdir() if x.is_file()) if t.is_dir() else []
            for f in files:
                if f.name.startswith(".") or f.suffix.lower() not in TICKET_META_EXT:
                    continue
                consider(sel, f, "ticket-metadata", limit=TICKET_META_MAX)
    # 4. Task Board local mirror: newest live export only (older dated exports are redundant)
    tb = sorted((Q / "state" / "taskboard").glob("board-live-*.csv"))
    if tb:
        sel.add(rel_home(tb[-1]), tb[-1], "task-board")
    # 5. log tails
    for ld in LOG_DIRS:
        d = HOME / ld
        if not d.is_dir():
            continue
        for p in sorted(d.iterdir()):
            if p.is_file() and not p.is_symlink() and (p.name.endswith(".log") or p.name.endswith(".nohup")):
                try:
                    sel.add("logs-tail/" + rel_home(p) + ".tail", tail_bytes(p), "logs-tail")
                except OSError:
                    sel.skip("unreadable")
    # 6. launchd jobs (all com.exampleowner.* incl. disabled ones), crontab, live launchctl table, brew list
    la = HOME / "Library" / "LaunchAgents"
    for p in sorted(la.glob("com.exampleowner.*")):
        if p.is_file() and (p.name.endswith(".plist") or ".plist.disabled" in p.name):
            sel.add(rel_home(p), p, "launchagents")
    sel.add("system/crontab.txt", (run_out(["crontab", "-l"]) or "# no crontab\n").encode(), "system")
    lc = "\n".join(l for l in run_out(["launchctl", "list"]).splitlines() if "exampleowner" in l or l.startswith("PID"))
    sel.add("system/launchctl-list.txt", (lc + "\n").encode(), "system")
    sel.add("system/brew-formulae.txt", run_out(["/opt/homebrew/bin/brew", "list", "--formula", "-1"]).encode(), "system")
    sel.add("system/brew-casks.txt", run_out(["/opt/homebrew/bin/brew", "list", "--cask", "-1"]).encode(), "system")
    sel.add("system/sw_vers.txt", run_out(["sw_vers"]).encode(), "system")
    # 7. bot config and organisational memory (no caches, no session transcripts)
    for rel, mode in EXTRA:
        p = HOME / rel
        if mode == "file" and p.is_file():
            consider(sel, p, "bot-config")
        elif mode == "tree":
            walk_tree(sel, p, "bot-config")
        elif mode == "scripts" and p.is_dir():
            for f in sorted(p.iterdir()):
                if f.is_file() and not f.is_symlink() and f.stat().st_size < 200_000:
                    try:
                        f.read_text(encoding="utf-8")
                    except (UnicodeDecodeError, OSError):
                        continue   # binaries are reinstalled, scripts are kept
                    consider(sel, f, "bot-config")
    for mem in sorted((HOME / ".claude" / "projects").glob("*/memory")):
        walk_tree(sel, mem, "org-memory")
    for rel in SQLITE_DUMPS:
        p = HOME / rel
        if p.exists():
            try:
                sel.add(rel + ".sql", sqlite_dump(p), "org-memory")
            except Exception:
                sel.skip("sqlite-dump-failed")
    # 7b. organisational knowledge in ~/Work (LEARNING_LOG.md, Agents, Jobs, Products ...); Work/Archive stays out
    w = HOME / "Work"
    if w.is_dir():
        for c in sorted(w.iterdir()):
            if c.name == "Archive":
                sel.skip("work-archive")
                continue
            if c.is_dir() and not c.is_symlink():
                if c.name not in SKIP_DIRS:
                    walk_tree(sel, c, "org-knowledge", limit=5_000_000)
            else:
                consider(sel, c, "org-knowledge", limit=5_000_000)
    sel.add("system/symlinks.tsv", ("link\ttarget\n" + "".join("%s\t%s\n" % l for l in sorted(set(sel.links)))).encode(),
            "system")
    # 8. credentials (secrets archive only)
    for rel in SECRET_FILES:
        p = HOME / rel
        if p.is_file() and not p.is_symlink():
            sel.add(rel, p, "secrets", secret=True, limit=1_000_000)
    for d in SECRET_SCAN_DIRS:
        base = HOME / d
        bd = len(base.parts)
        for dirpath, dirnames, filenames in os.walk(base):
            dp = Path(dirpath)
            if len(dp.parts) - bd >= 2:
                dirnames[:] = []
            dirnames[:] = [x for x in dirnames if x not in SKIP_DIRS and x not in TICKET_QUEUES and not x.startswith("staging")]
            for fn in filenames:
                if matches(fn, ["*.env", ".env", ".env.*", "*.env.*"]) and not matches(fn, OLD_KEY_GLOBS + JUNK_GLOBS + ["*.example", "*.sample", "*.template"]):
                    p = dp / fn
                    if p.is_file() and not p.is_symlink():
                        sel.add(rel_home(p), p, "secrets", secret=True, limit=1_000_000)
    return sel


# ---------------------------------------------------------------- crypto plumbing
def get_pass():
    r = subprocess.run([SECURITY, "find-generic-password", "-s", KC_SERVICE, "-a", KC_ACCOUNT, "-w"],
                       capture_output=True, text=True)
    if r.returncode != 0 or not r.stdout.strip():
        raise RuntimeError("backup passphrase not found in the login Keychain (service %s); run init-key" % KC_SERVICE)
    return r.stdout.strip()


def init_key():
    r = subprocess.run([SECURITY, "find-generic-password", "-s", KC_SERVICE, "-a", KC_ACCOUNT],
                       capture_output=True, text=True)
    if r.returncode == 0:
        print("Keychain item %s already exists; left unchanged" % KC_SERVICE)
        return 0
    pw = pysecrets.token_urlsafe(36)
    cmd = 'add-generic-password -s %s -a %s -l "AgentOS backup encryption passphrase" -D "backup key" -w %s\n' % (
        KC_SERVICE, KC_ACCOUNT, pw)
    r = subprocess.run([SECURITY, "-i"], input=cmd, capture_output=True, text=True)   # stdin, never argv
    del pw, cmd
    chk = subprocess.run([SECURITY, "find-generic-password", "-s", KC_SERVICE, "-a", KC_ACCOUNT],
                         capture_output=True, text=True)
    if chk.returncode != 0:
        raise RuntimeError("could not create Keychain item: " + redact(r.stderr)[:200])
    print("created Keychain item %s (login keychain); value not shown" % KC_SERVICE)
    return 0


def _pass_pipe(pw):
    rfd, wfd = os.pipe()
    os.write(wfd, (pw + "\n").encode())
    os.close(wfd)
    return rfd


def gpg_base(fd):
    return [GPG, "--batch", "--quiet", "--no-tty", "--yes", "--pinentry-mode", "loopback", "--no-symkey-cache",
            "--passphrase-fd", str(fd)]


def write_archive(items, out_path, pw):
    """items: dict arc -> Path|bytes. Streams tar -> zstd -> gpg into out_path. Returns (count, raw_bytes, skipped)."""
    fd = _pass_pipe(pw)
    out = open(out_path, "wb")
    zstd = subprocess.Popen([ZSTD, "-q", "-9", "-T2", "-c"], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    gpg = subprocess.Popen(gpg_base(fd) + ["--symmetric", "--cipher-algo", "AES256", "--s2k-digest-algo", "SHA512",
                                          "--s2k-mode", "3", "--s2k-count", "65011712", "--compress-algo", "none",
                                          "-o", "-"], stdin=zstd.stdout, stdout=out, pass_fds=(fd,))
    zstd.stdout.close()
    os.close(fd)
    rows, raw, vanished = [], 0, 0
    mtime_default = int(time.time())
    with tarfile.open(fileobj=zstd.stdin, mode="w|", format=tarfile.PAX_FORMAT) as tar:
        for arc in sorted(items):
            src = items[arc]
            if isinstance(src, Path):
                try:
                    data = src.read_bytes()
                    st = src.stat()
                    mode, mtime = st.st_mode & 0o777, int(st.st_mtime)
                except OSError:
                    vanished += 1
                    continue
            else:
                data, mode, mtime = src, 0o600, mtime_default
            ti = tarfile.TarInfo(arc)
            ti.size, ti.mode, ti.mtime, ti.uname, ti.gname = len(data), mode, mtime, "", ""
            tar.addfile(ti, io.BytesIO(data))
            rows.append("%s\t%d\t%s\t%o" % (arc, len(data), hashlib.sha256(data).hexdigest(), mode))
            raw += len(data)
        man = ("path\tbytes\tsha256\tmode\n" + "\n".join(rows) + "\n").encode()
        ti = tarfile.TarInfo("MANIFEST.tsv")
        ti.size, ti.mode, ti.mtime = len(man), 0o600, mtime_default
        tar.addfile(ti, io.BytesIO(man))
    zstd.stdin.close()
    zr, gr = zstd.wait(), gpg.wait()
    out.close()
    if zr or gr:
        raise RuntimeError("archive pipeline failed (zstd %s, gpg %s)" % (zr, gr))
    os.chmod(out_path, 0o600)
    return len(rows), raw, vanished


def open_archive(path, pw):
    fd = _pass_pipe(pw)
    gpg = subprocess.Popen(gpg_base(fd) + ["-d", str(path)], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           pass_fds=(fd,))
    os.close(fd)
    zstd = subprocess.Popen([ZSTD, "-q", "-d", "-c"], stdin=gpg.stdout, stdout=subprocess.PIPE)
    gpg.stdout.close()
    return gpg, zstd


def safe_member(m):
    n = m.name
    return (m.isfile() or m.isdir()) and not n.startswith("/") and ".." not in Path(n).parts


def read_archive(path, pw, dest=None):
    """Stream an archive. With dest, extract regular files under dest; otherwise hash in memory only.
    Returns (manifest_rows dict path->(bytes, sha), actual dict path->(bytes, sha), unsafe_count)."""
    gpg, zstd = open_archive(path, pw)
    actual, manifest, unsafe = {}, {}, 0
    with tarfile.open(fileobj=zstd.stdout, mode="r|") as tar:
        for m in tar:
            if not safe_member(m):
                unsafe += 1
                continue
            if not m.isfile():
                continue
            data = tar.extractfile(m).read()
            if m.name == "MANIFEST.tsv":
                for row in data.decode().splitlines()[1:]:
                    p, b, s, _ = row.split("\t")
                    manifest[p] = (int(b), s)
                continue
            actual[m.name] = (len(data), hashlib.sha256(data).hexdigest())
            if dest is not None:
                t = Path(dest) / m.name
                t.parent.mkdir(parents=True, exist_ok=True)
                with open(t, "wb") as fh:
                    fh.write(data)
                os.chmod(t, m.mode & 0o700 | 0o600)
    zstd.stdout.close()
    gr, zr = gpg.wait(), zstd.wait()
    if gr or zr:
        raise RuntimeError("decrypt pipeline failed (gpg %s: %s, zstd %s)" % (gr, redact(gpg.stderr.read().decode())[:150], zr))
    return manifest, actual, unsafe


def file_hashes(p):
    s, m = hashlib.sha256(), hashlib.md5()
    with open(p, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            s.update(chunk)
            m.update(chunk)
    return s.hexdigest(), m.hexdigest()


# ---------------------------------------------------------------- logging and alerts (shared with layer 1)
def log(status, sid="", where="", size=0, count=0, skipped=0, note=""):
    sys.path.insert(0, str(Q / "tools"))
    try:
        import system_backup as sb
        sb.write_log(status, sid, where, size, count, skipped, note)
    except Exception:
        pass


def alert(reason="", clear=False):
    cmd = [sys.executable, str(Q / "tools" / "raise_alert.py"), "--queue", str(Q), "--kind", "SNAPSHOT-FAILED"]
    cmd += ["--clear"] if clear else ["--reason", reason]
    subprocess.run(cmd, capture_output=True, text=True)


# ---------------------------------------------------------------- run
def rotate():
    snaps = sorted(d for d in DEST_ROOT.iterdir() if d.is_dir() and re.fullmatch(r"\d{8}-\d{4}(-\d+)?", d.name))
    moved = []
    for d in snaps[:-KEEP_LOCAL] if len(snaps) > KEEP_LOCAL else []:
        ARCHIVE_DIR.mkdir(parents=True, exist_ok=True)
        shutil.move(str(d), str(ARCHIVE_DIR / d.name))   # move, never delete
        moved.append(d.name)
    return moved


def drive_folder():
    kinds = json.loads((Q / "docs" / "drive_filing_map.json").read_text())["kinds"]
    k = [x for x in kinds if x.get("kind") == DRIVE_KIND]
    if not k or not k[0].get("folder_id"):
        raise RuntimeError("drive_filing_map.json has no '%s' folder; not uploading" % DRIVE_KIND)
    return k[0]["folder_id"], k[0].get("folder_path", DRIVE_KIND)


def upload(snap):
    fid, fpath = drive_folder()
    base = [RCLONE, "--drive-root-folder-id", fid]
    dst = "%s%s" % (RCLONE_REMOTE, snap.name)
    r = subprocess.run(base + ["copy", "--no-traverse", str(snap), dst], capture_output=True, text=True, timeout=3600)
    if r.returncode:
        raise RuntimeError("rclone copy failed: " + redact(r.stderr)[-200:])
    c = subprocess.run(base + ["check", "--one-way", str(snap), dst], capture_output=True, text=True, timeout=1800)
    if c.returncode:
        raise RuntimeError("rclone check after upload failed: " + redact(c.stderr)[-200:])
    return "drive:%s/%s" % (fpath.split("/", 1)[-1], snap.name)


def run(args):
    t0 = time.time()
    sel = select()
    raw_main = sum(len(v) if isinstance(v, bytes) else v.stat().st_size for v in sel.main.values() if not isinstance(v, Path) or v.exists())
    print("selected main %d files (%.1f MB raw), secrets %d files; skipped %s" % (
        len(sel.main), raw_main / 1e6, len(sel.secrets), json.dumps(sel.skipped, sort_keys=True)))
    print("by area: " + json.dumps(dict(sorted(sel.area.items())), sort_keys=True))
    if raw_main > MAX_MAIN_RAW:
        raise RuntimeError("selection %.0f MB exceeds cap; refusing" % (raw_main / 1e6))
    free = shutil.disk_usage(str(HOME)).free
    if free < 10e9:
        raise RuntimeError("only %.1f GB free; refusing to write a snapshot" % (free / 1e9))
    if args.dry_run:
        return 0
    pw = get_pass()
    sid = now().strftime("%Y%m%d-%H%M")
    DEST_ROOT.mkdir(parents=True, exist_ok=True)
    os.chmod(DEST_ROOT, 0o700)
    snap = DEST_ROOT / sid
    n = 1
    while snap.exists():
        n += 1
        snap = DEST_ROOT / ("%s-%d" % (sid, n))
    tmp = DEST_ROOT / (".partial-" + snap.name)
    tmp.mkdir(mode=0o700)
    arcs = {}
    for kind, items in (("main", sel.main), ("secrets", sel.secrets)):
        out = tmp / ("agentos-%s.%s.tar.zst.gpg" % (snap.name, kind))
        cnt, raw, vanished = write_archive(items, out, pw)
        sha, md5 = file_hashes(out)
        arcs[kind] = {"file": out.name, "bytes": out.stat().st_size, "sha256": sha, "md5": md5, "file_count": cnt,
                      "raw_bytes": raw, "vanished_during_backup": vanished}
    manifest = {"snapshot": snap.name, "created": now().isoformat(timespec="seconds"), "host": os.uname().nodename,
                "tool": "agent-queue/tools/system_snapshot.py", "tool_version": VERSION, "archives": arcs,
                "coverage_by_area": dict(sorted(sel.area.items())), "skipped_by_reason": sel.skipped,
                "encryption": {"tool": "gpg symmetric", "cipher": "AES256", "s2k": "iterated+salted SHA512 65011712",
                               "key": "macOS login Keychain, service %s (escrow copy: see runbook)" % KC_SERVICE},
                "compression": "zstd -9", "restore": "runbooks/BACKUP_AND_RESTORE.md (inside the main archive)"}
    (tmp / "manifest.json").write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n")
    os.rename(str(tmp), str(snap))
    moved = rotate()
    where = "local"
    if not args.no_upload:
        where = upload(snap)
    total = sum(a["bytes"] for a in arcs.values())
    note = "main %d files, secrets %d files, %.1f MB encrypted, %.0fs%s" % (
        arcs["main"]["file_count"], arcs["secrets"]["file_count"], total / 1e6, time.time() - t0,
        (", moved to archive: " + ",".join(moved)) if moved else "")
    log("snapshot-ok", snap.name, where, total, arcs["main"]["file_count"] + arcs["secrets"]["file_count"],
        sum(sel.skipped.values()), note)
    print("snapshot ok: %s -> %s (%s)" % (snap, where, note))
    rc = 0
    if args.verify:
        rc = verify_restore(argparse.Namespace(snapshot=str(snap), keep_going=False))
    if rc == 0:
        alert(clear=True)
    return rc


# ---------------------------------------------------------------- restore and isolated test
def latest_snapshot():
    snaps = sorted(d for d in DEST_ROOT.iterdir() if d.is_dir() and (d / "manifest.json").exists())
    if not snaps:
        raise RuntimeError("no snapshot in %s" % DEST_ROOT)
    return snaps[-1]


def check_outer(snap):
    man = json.loads((snap / "manifest.json").read_text())
    bad = []
    for kind, a in man["archives"].items():
        sha, _ = file_hashes(snap / a["file"])
        if sha != a["sha256"]:
            bad.append(kind)
    return man, bad


def compare(manifest, actual):
    missing = [p for p in manifest if p not in actual]
    mismatch = [p for p in manifest if p in actual and actual[p] != manifest[p]]
    extra = [p for p in actual if p not in manifest]
    return missing, mismatch, extra


def restore(args, secrets=False):
    snap = Path(args.snapshot)
    man, bad = check_outer(snap)
    if bad:
        raise RuntimeError("archive checksum mismatch: %s" % bad)
    dest = Path(args.dest)
    dest.mkdir(parents=True, exist_ok=True)
    os.chmod(dest, 0o700)
    kind = "secrets" if secrets else "main"
    m, a, unsafe = read_archive(snap / man["archives"][kind]["file"], get_pass(), dest=dest)
    missing, mismatch, extra = compare(m, a)
    print("restored %s: %d files into %s; missing %d, checksum mismatch %d, unsafe members skipped %d" % (
        kind, len(a), dest, len(missing), len(mismatch), unsafe))
    return 0 if not (missing or mismatch or unsafe) else 1


LIVE_PROBE = ["Library/LaunchAgents", "agent-queue/rules", "agent-queue/runbooks", "agent-queue/CLOUD_CAP",
              "agent-queue/CLAUDE_CAP", "agent-queue/BP_CAP", "agent-queue/GEMINI_CAP", "agent-queue/MEETING_CAP",
              "agent-queue/AGENTS.md", "agent-queue/TASK_RULES.md", ".codex/config.toml", ".config/rclone"]


def live_fingerprint():
    fp = {}
    for rel in LIVE_PROBE:
        p = HOME / rel
        items = sorted(p.iterdir()) if p.is_dir() else [p]
        for f in items:
            if f.is_file() and not f.is_symlink():
                st = f.stat()
                fp[rel_home(f)] = (st.st_size, st.st_mtime_ns)
    return fp


def sandbox_profile(dest):
    # Everything may be read; writes only inside the restore dir and /dev; no network.
    return ('(version 1)(allow default)(deny network*)(allow network* (local unix))'
            '(deny file-write* (subpath "%s"))'
            '(allow file-write* (subpath "%s") (subpath "/dev") (subpath "/private/var/folders"))') % (HOME, dest)


def verify_restore(args):
    """Isolated restore test. The whole decrypt, extract and check runs in a child process under sandbox-exec:
    it can read, but it can write only inside its own /private/tmp restore dir, and it has no network. So the
    test cannot touch live state even by mistake. Logging happens here in the parent afterwards."""
    t0 = time.time()
    snap = Path(args.snapshot) if getattr(args, "snapshot", None) else latest_snapshot()
    work = Path(tempfile.mkdtemp(prefix="agentos-restore-%s-" % snap.name, dir="/private/tmp"))
    os.chmod(work, 0o700)
    (work / "gnupg").mkdir(mode=0o700)
    before = live_fingerprint()
    env = dict(os.environ, GNUPGHOME=str(work / "gnupg"), PYTHONDONTWRITEBYTECODE="1")
    r = subprocess.run(["sandbox-exec", "-p", sandbox_profile(work), sys.executable, str(Path(__file__).resolve()),
                        "_verify-inner", "--snapshot", str(snap), "--work", str(work)], env=env, timeout=3600)
    after = live_fingerprint()
    try:
        res = json.loads((work / "RESTORE_TEST_RESULT.json").read_text())
    except Exception:
        res = {"snapshot": snap.name, "checks": {"inner-run": {"pass": False, "detail": "sandboxed test exited %d "
                                                                       "without a result" % r.returncode}}, "pass": False}
    changed = sorted(k for k in set(before) | set(after) if before.get(k) != after.get(k))
    res["live_changed_during_window"] = changed
    res["checks"]["live-untouched"] = {"pass": bool(res["checks"].get("sandbox-denies-live", {}).get("pass")),
        "detail": "test ran under sandbox-exec with live home writes denied (probe refused); %d live config files "
                  "fingerprinted, %d changed during the window by other agents%s" % (
                      len(before), len(changed), (": " + ", ".join(changed[:4])) if changed else "")}
    print("%-22s %s  %s" % ("live-untouched", "PASS" if res["checks"]["live-untouched"]["pass"] else "FAIL",
                            res["checks"]["live-untouched"]["detail"]))
    ok = all(c["pass"] for c in res["checks"].values())
    res.update({"pass": ok, "seconds": round(time.time() - t0, 1), "finished": now().isoformat(timespec="seconds"),
                "restore_dir": str(work)})
    hist = Q / "state" / "backup_restore_tests.jsonl"
    with open(hist, "a") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        fh.write(json.dumps(res) + "\n")
    log("restore-test-pass" if ok else "restore-test-FAIL", snap.name, str(work), 0,
        res["checks"].get("main-restore", {}).get("files", 0), 0,
        "isolated restore test: " + ", ".join("%s=%s" % (k, "pass" if v["pass"] else "FAIL") for k, v in res["checks"].items()))
    # Disk fix 2026-12-06: drop the extracted copy (300-570 MB each, 9 were left in /private/tmp); keep the result JSON.
    import shutil as _sh
    for _sub in ("home", "gnupg"):
        _sh.rmtree(work / _sub, ignore_errors=True)
    print("RESTORE TEST %s in %.0fs (details in %s and state/backup_restore_tests.jsonl)" % (
        "PASS" if ok else "FAIL", time.time() - t0, work))
    if not ok:
        alert("Isolated restore test FAILED for snapshot %s (see state/backup_restore_tests.jsonl)" % snap.name)
    return 0 if ok else 1


def verify_inner(args):
    t0 = time.time()
    snap = Path(args.snapshot)
    work = Path(args.work)
    res = {"snapshot": snap.name, "checks": {}}
    ok = True

    def chk(name, passed, detail):
        nonlocal ok
        res["checks"][name] = {"pass": bool(passed), "detail": detail}
        ok = ok and bool(passed)
        print("%-22s %s  %s" % (name, "PASS" if passed else "FAIL", detail))

    man, bad = check_outer(snap)
    chk("archive-checksums", not bad, "sha256 of %d encrypted archives vs manifest.json%s" % (
        len(man["archives"]), (" mismatch: %s" % bad) if bad else ""))
    tree = work / "home"
    tree.mkdir()
    pw = get_pass()
    m, a, unsafe = read_archive(snap / man["archives"]["main"]["file"], pw, dest=tree)
    miss, mism, extra = compare(m, a)
    chk("main-restore", not (miss or mism or unsafe) and len(a) == man["archives"]["main"]["file_count"],
        "decrypted+extracted %d files to isolated dir; per-file sha256 missing %d, mismatch %d, unsafe %d" % (
            len(a), len(miss), len(mism), unsafe))
    res["checks"]["main-restore"]["files"] = len(a)
    sm, sa, sunsafe = read_archive(snap / man["archives"]["secrets"]["file"], pw, dest=None)
    smiss, smism, _ = compare(sm, sa)
    chk("secrets-verify", not (smiss or smism or sunsafe) and len(sa) == man["archives"]["secrets"]["file_count"],
        "decrypted in memory only (never written): %d files, sha256 missing %d, mismatch %d" % (
            len(sa), len(smiss), len(smism)))
    del pw
    req_missing = [r for r in REQUIRED if not (tree / r).exists()]
    chk("key-files", not req_missing, "%d required paths present%s" % (
        len(REQUIRED) - len(req_missing), ("; missing " + ", ".join(req_missing)) if req_missing else ""))
    tsv_bad = []
    tsv_n = 0
    for p in sorted(tree.rglob("*.tsv")):
        tsv_n += 1
        try:
            with open(p, newline="", encoding="utf-8", errors="strict") as fh:
                rows = list(csv.reader(fh, delimiter="\t"))
            if p.relative_to(tree).as_posix() in KEY_TSVS and len(rows) < 2:
                tsv_bad.append(p.relative_to(tree).as_posix() + " (empty)")
        except Exception as e:
            tsv_bad.append("%s (%s)" % (p.relative_to(tree).as_posix(), type(e).__name__))
    keyrows = {}
    for k in KEY_TSVS:
        p = tree / k
        if p.exists():
            with open(p, newline="", encoding="utf-8", errors="replace") as fh:
                keyrows[k] = sum(1 for _ in csv.reader(fh, delimiter="\t")) - 1
    chk("tsv-load", not tsv_bad, "%d TSVs parsed; key row counts %s%s" % (
        tsv_n, json.dumps(keyrows), ("; bad: " + "; ".join(tsv_bad[:5])) if tsv_bad else ""))
    plists = sorted((tree / "Library" / "LaunchAgents").glob("*"))
    pl_bad = [p.name for p in plists if subprocess.run(["plutil", "-lint", "-s", str(p)]).returncode]
    chk("plist-lint", plists and not pl_bad, "%d launchd plists lint clean%s" % (
        len(plists) - len(pl_bad), ("; bad: " + ", ".join(pl_bad[:5])) if pl_bad else ""))
    py = sorted((tree / "agent-queue" / "tools").glob("*.py")) + sorted((tree / "agent-queue").glob("*.py"))
    comp_bad, newer = [], []
    alt = "/opt/homebrew/bin/python3"
    for p in py:
        try:
            compile(p.read_text(encoding="utf-8"), str(p), "exec")
        except Exception as e:
            # some tools target the Homebrew python; a file that only compiles there is not a backup defect
            r = subprocess.run([alt, "-c", "import sys;compile(open(sys.argv[1]).read(),sys.argv[1],'exec')", str(p)],
                               capture_output=True) if os.path.exists(alt) else None
            if r is not None and r.returncode == 0:
                newer.append(p.name)
            else:
                comp_bad.append("%s (%s)" % (p.name, type(e).__name__))
    chk("python-compile", not comp_bad, "%d restored python files compile (%d only under %s: %s)%s" % (
        len(py) - len(comp_bad), len(newer), alt, ", ".join(newer[:3]),
        ("; bad: " + ", ".join(comp_bad[:5])) if comp_bad else ""))
    env = {"HOME": str(tree), "AGENT_QUEUE": str(tree / "agent-queue"), "AQ_ROOT": str(tree / "agent-queue"),
           "PATH": "/opt/homebrew/bin:/usr/bin:/bin", "PYTHONDONTWRITEBYTECODE": "1", "TZ": "America/Detroit",
           "SNAPSHOT_HOME": str(tree), "SNAPSHOT_DIR": str(work / "snapshots"), "BACKUP_MIRROR": str(work / "mirror"),
           "AGENT_OS_REPO": str(work / "agent-os")}
    help_res = {}
    for name in HELP_TOOLS:
        p = tree / "agent-queue" / "tools" / name
        if not p.exists():
            help_res[name] = "absent"
            continue
        r = subprocess.run([sys.executable, str(p), "--help"], cwd=str(tree / "agent-queue"),
                           env=env, capture_output=True, text=True, timeout=60)
        help_res[name] = "ok" if r.returncode == 0 and ("usage" in (r.stdout + r.stderr).lower()) else "rc=%d" % r.returncode
    hb = {k: v for k, v in help_res.items() if v not in ("ok", "absent")}
    chk("tools-help-sandboxed", not hb and any(v == "ok" for v in help_res.values()),
        "--help in restored tree (HOME and AGENT_QUEUE = restored tree, inside the sandbox): %s" % json.dumps(help_res))
    # isolation proof: a write to live state from inside the sandbox must be refused
    probe = Q / "state" / (".restore-isolation-probe-%d" % os.getpid())
    r = subprocess.run(["/usr/bin/touch", str(probe)], capture_output=True, text=True)
    chk("sandbox-denies-live", r.returncode != 0 and not probe.exists(),
        "attempted write to live agent-queue/state from the sandbox was refused (rc=%d)" % r.returncode)
    res.update({"pass": ok, "seconds": round(time.time() - t0, 1)})
    (work / "RESTORE_TEST_RESULT.json").write_text(json.dumps(res, indent=2) + "\n")
    return 0 if ok else 1


def main(argv=None):
    ap = argparse.ArgumentParser(description="Encrypted snapshot of the agent operating environment (layer 2 backup).")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("init-key")
    r = sub.add_parser("run")
    r.add_argument("--no-upload", action="store_true")
    r.add_argument("--verify", action="store_true", help="run the isolated restore test after the snapshot")
    r.add_argument("--dry-run", action="store_true")
    for name in ("restore", "restore-secrets"):
        x = sub.add_parser(name)
        x.add_argument("--snapshot", required=True)
        x.add_argument("--dest", required=True)
    v = sub.add_parser("verify-restore")
    v.add_argument("--snapshot")
    vi = sub.add_parser("_verify-inner")
    vi.add_argument("--snapshot", required=True)
    vi.add_argument("--work", required=True)
    args = ap.parse_args(argv)
    if args.cmd == "init-key":
        return init_key()
    if args.cmd in ("restore", "restore-secrets"):
        return restore(args, secrets=args.cmd == "restore-secrets")
    if args.cmd == "verify-restore":
        return verify_restore(args)
    if args.cmd == "_verify-inner":
        return verify_inner(args)
    DEST_ROOT.mkdir(parents=True, exist_ok=True)
    lock = open(str(DEST_ROOT / ".snapshot.lock"), "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        print("another snapshot is running; exiting")
        return 0
    try:
        return run(args)
    except Exception as e:
        msg = redact(str(e))[:300]
        print("SNAPSHOT FAILED: " + msg, file=sys.stderr)
        if not args.dry_run:
            log("snapshot-failed", note=msg)
            alert("Encrypted system snapshot failed: " + msg + " (runbooks/BACKUP_AND_RESTORE.md)")
        return 1


if __name__ == "__main__":
    sys.exit(main())
