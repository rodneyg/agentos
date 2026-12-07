#!/usr/bin/env python3
"""Local read-through cache for repeated GitHub and Notion lookups (Rodney, voice, Dec 4 2026 7:32 PM ET).

Problem: lanes and tools re-ran the same `gh pr list`, `gh pr view`, `gh api repos/...` and Notion page
fetches many times a minute (each agent session re-asks; pr_sweep, feeder and attempts poll), costing GitHub
rate limit, Notion rate limit and 1 to 3 s per call. Fix: sqlite cache at state/cache/lookup.sqlite with TTLs.

TTLs: PR / issue / CI state 300 s, repo metadata and Notion pages 3600 s. Only successful (exit 0) READS are
cached. Writes (pr create/merge/edit/comment, api with a method or fields, ...) pass straight through and
invalidate cached GitHub PR/CI state. The key includes the current git HEAD of the working repo, so a new
local commit or push never reads CI state cached for the old commit. Never cached: gh auth/secret/variable/
ssh-key/gpg-key/config/codespace, api paths with secrets|keys|tokens|hooks|installations|emails, any output that
looks like a credential. Tokens are never part of a key or a value.

Bypass: env AQ_CACHE_BYPASS=1, a leading --no-cache flag, or the file state/cache/BYPASS.

  lookup_cache.py gh [--no-cache] -- <gh args...>     (tools/cache-bin/gh calls this; runners put it on PATH)
  lookup_cache.py notion [--no-cache] GET <api path>  (NOTION_TOKEN from env, never stored)
  lookup_cache.py run --kind K --ttl S -- <cmd...>    (generic read command, e.g. a Notion export script)
  lookup_cache.py stats [--json]  |  invalidate [--kind K]  |  prune
Python: import lookup_cache; lookup_cache.gh(["pr","list","-R","o/r","--json","number"]) -> (rc, out, err, hit)
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

Q = Path(os.environ.get("AGENT_QUEUE") or Path.home() / "agent-queue")
DB = Path(os.environ.get("AQ_CACHE_DB") or Q / "state" / "cache" / "lookup.sqlite")
SHIM_DIR = Path(__file__).resolve().parent / "cache-bin"
TTL_PR = 300
TTL_META = 3600
NEVER_GH = {"auth", "secret", "variable", "ssh-key", "gpg-key", "config", "codespace", "extension", "alias",
            "attestation", "cache", "ruleset", "browse", "completion", "help", "--help", "-h", "--version", "version"}
WRITE_VERBS = {"create", "merge", "edit", "comment", "close", "reopen", "ready", "review", "delete", "lock", "unlock",
               "rerun", "cancel", "transfer", "pin", "unpin", "develop", "archive", "unarchive", "rename", "fork",
               "clone", "sync", "set-default", "checkout", "run", "enable", "disable", "upload", "download", "deploy-key", "update-branch"}
SENSITIVE_PATH = re.compile(r"(?i)(secret|keys?\b|/keys|token|hooks|installation|/emails|credential|/variables|oauth|/invitations|actions/runners)")
SECRET_OUT = re.compile(r"(gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|sk-[A-Za-z0-9_-]{20,}|xox[abprs]-[A-Za-z0-9-]{10,}"
                        r"|AKIA[0-9A-Z]{16}|ntn_[A-Za-z0-9]{20,}|secret_[A-Za-z0-9]{30,}|-----BEGIN [A-Z ]*PRIVATE KEY-----)")
WATCH = {"--watch", "-w", "--web", "--interactive"}


def _conn():
    DB.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(str(DB), timeout=10)
    c.execute("PRAGMA journal_mode=WAL")
    c.execute("CREATE TABLE IF NOT EXISTS entries (key TEXT PRIMARY KEY, kind TEXT, created REAL, ttl REAL, "
              "rc INTEGER, out BLOB, err BLOB, label TEXT)")
    c.execute("CREATE TABLE IF NOT EXISTS stats (kind TEXT PRIMARY KEY, hits INTEGER DEFAULT 0, misses INTEGER DEFAULT 0, "
              "bypass INTEGER DEFAULT 0, uncacheable INTEGER DEFAULT 0, saved_ms INTEGER DEFAULT 0)")
    return c


def _bump(kind: str, field: str, n: int = 1):
    try:
        with _conn() as c:
            c.execute("INSERT OR IGNORE INTO stats(kind) VALUES (?)", (kind,))
            c.execute(f"UPDATE stats SET {field} = {field} + ? WHERE kind = ?", (int(n), kind))
    except sqlite3.Error:
        pass


def bypassed(flag: bool = False) -> bool:
    return flag or os.environ.get("AQ_CACHE_BYPASS") == "1" or (DB.parent / "BYPASS").exists()


def get(key: str):
    try:
        with _conn() as c:
            row = c.execute("SELECT created, ttl, rc, out, err FROM entries WHERE key = ?", (key,)).fetchone()
    except sqlite3.Error:
        return None
    if not row or time.time() - row[0] > row[1]:
        return None
    return row[2], bytes(row[3] or b""), bytes(row[4] or b""), row[0]


def put(key: str, kind: str, ttl: float, rc: int, out: bytes, err: bytes, label: str = "") -> bool:
    if rc != 0 or SECRET_OUT.search(out.decode("utf-8", "replace")) or SECRET_OUT.search(err.decode("utf-8", "replace")):
        _bump(kind, "uncacheable")
        return False
    try:
        with _conn() as c:
            c.execute("INSERT OR REPLACE INTO entries VALUES (?,?,?,?,?,?,?,?)",
                      (key, kind, time.time(), ttl, rc, out, err, label[:200]))
        return True
    except sqlite3.Error:
        return False


def invalidate(kinds=None) -> int:
    try:
        with _conn() as c:
            if kinds:
                cur = c.execute(f"DELETE FROM entries WHERE kind IN ({','.join('?' * len(kinds))})", list(kinds))
            else:
                cur = c.execute("DELETE FROM entries")
            return cur.rowcount
    except sqlite3.Error:
        return 0


def prune() -> int:
    try:
        with _conn() as c:
            return c.execute("DELETE FROM entries WHERE created + ttl < ?", (time.time(),)).rowcount
    except sqlite3.Error:
        return 0


# ---------------------------------------------------------------- GitHub
def real_gh() -> str:
    env = os.environ.get("AQ_REAL_GH")
    if env:
        return env
    for d in os.environ.get("PATH", "").split(os.pathsep):
        if not d or Path(d).resolve() == SHIM_DIR:
            continue
        p = Path(d) / "gh"
        if p.is_file() and os.access(p, os.X_OK) and p.resolve() != (SHIM_DIR / "gh").resolve():
            return str(p)
    for p in ("/opt/homebrew/bin/gh", "/usr/local/bin/gh"):
        if Path(p).is_file():
            return p
    return "gh"


def _api_method_and_path(args):
    method, path, has_fields = "GET", "", False
    i = 1
    while i < len(args):
        a = args[i]
        if a in ("-X", "--method") and i + 1 < len(args):
            method = args[i + 1].upper(); i += 2; continue
        if a.startswith("--method="):
            method = a.split("=", 1)[1].upper()
        elif a in ("-f", "-F", "--field", "--raw-field", "--input"):
            has_fields = True; i += 2; continue
        elif a.startswith(("--field=", "--raw-field=", "--input=", "-f=", "-F=")):
            has_fields = True
        elif a in ("-H", "--header", "-q", "--jq", "-t", "--template", "--hostname", "--cache", "-p", "--preview"):
            i += 2; continue
        elif not a.startswith("-") and not path:
            path = a
        i += 1
    if has_fields and method == "GET":
        method = "POST"  # gh api turns fields into a POST unless -X GET is given; be safe
    if "--paginate" in args and method == "GET":
        pass
    return method, path


def classify_gh(args):
    """-> (cacheable, kind, ttl, is_write)."""
    if not args or any(a in WATCH for a in args):
        return False, "gh-other", 0, False
    top = args[0]
    if top in NEVER_GH:
        return False, "gh-never", 0, False
    if top == "api":
        method, path = _api_method_and_path(args)
        if method != "GET":
            return False, "gh-api-write", 0, True
        if not path or SENSITIVE_PATH.search(path) or path.startswith("graphql"):
            return False, "gh-api-never", 0, False
        p = path.lower()
        if re.search(r"/(pulls|issues|checks|check-runs|check-suites|status|statuses|actions|commits|compare|deployments)", p):
            return True, "gh-api-state", TTL_PR, False
        return True, "gh-api-meta", TTL_META, False
    sub = args[1] if len(args) > 1 else ""
    if top in ("pr", "issue", "run", "workflow", "release", "label", "search", "repo", "status"):
        if sub in WRITE_VERBS:
            return False, f"gh-{top}-write", 0, True
        if top == "repo":
            return (sub in ("view", "list")), "gh-repo", TTL_META, False
        if top in ("pr", "issue", "run", "workflow", "release", "label") and sub in ("list", "view", "checks", "status", "diff"):
            return True, ("gh-ci" if top in ("run", "workflow") or sub == "checks" else f"gh-{top}"), TTL_PR, False
        if top in ("search", "status"):
            return True, f"gh-{top}", TTL_PR, False
    return False, "gh-other", 0, False


def _repo_identity(cwd: str) -> str:
    """Remote URL (credentials stripped) and HEAD of the working repo, so `gh pr view` with no -R and CI state for a
    new commit never collide with an old entry."""
    try:
        url = subprocess.run(["git", "-C", cwd, "remote", "get-url", "origin"], capture_output=True, text=True, timeout=5).stdout.strip()
        head = subprocess.run(["git", "-C", cwd, "rev-parse", "HEAD"], capture_output=True, text=True, timeout=5).stdout.strip()
        br = subprocess.run(["git", "-C", cwd, "branch", "--show-current"], capture_output=True, text=True, timeout=5).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""
    return re.sub(r"//[^@/]+@", "//", url) + "@" + head + "#" + br


def gh_key(args, cwd: str) -> str:
    env = {k: os.environ.get(k, "") for k in ("GH_REPO", "GH_HOST")}
    blob = json.dumps({"argv": list(args), "repo": _repo_identity(cwd), "env": env}, sort_keys=True)
    return "gh:" + hashlib.sha256(blob.encode()).hexdigest()


def gh(args, cwd: str | None = None, no_cache: bool = False, timeout: int = 120):
    """Run gh with the cache. Returns (rc, stdout_bytes, stderr_bytes, hit)."""
    args = list(args)
    cwd = cwd or os.getcwd()
    ok, kind, ttl, is_write = classify_gh(args)
    if bypassed(no_cache):
        _bump(kind, "bypass")
        ok = False
    if ok:
        key = gh_key(args, cwd)
        cached = get(key)
        if cached:
            _bump(kind, "hits")
            return cached[0], cached[1], cached[2], True
    t0 = time.time()
    p = subprocess.run([real_gh()] + args, cwd=cwd, capture_output=True, timeout=timeout)
    if is_write and p.returncode == 0:
        invalidate(["gh-pr", "gh-ci", "gh-issue", "gh-api-state", "gh-status", "gh-search", "gh-run", "gh-workflow", "gh-release", "gh-label"])
    if ok:
        _bump(kind, "misses")
        if put(key, kind, ttl, p.returncode, p.stdout, p.stderr, " ".join(args)[:200]):
            pass
    else:
        _bump(kind, "uncacheable" if not bypassed(no_cache) else "bypass", 0)
    _ = t0
    return p.returncode, p.stdout, p.stderr, False


def gh_cli(argv) -> int:
    no_cache = False
    if argv and argv[0] == "--no-cache":
        no_cache, argv = True, argv[1:]
    if argv and argv[0] == "--":
        argv = argv[1:]
    ok, _kind, _ttl, is_write = classify_gh(argv)
    if not is_write and (not ok or bypassed(no_cache)):
        if bypassed(no_cache):
            _bump(_kind, "bypass")
        os.execv(real_gh(), [real_gh()] + argv)  # streaming / interactive / never-cached: hand over the process
    try:
        rc, out, err, _hit = gh(argv, no_cache=no_cache)
    except Exception:  # noqa: BLE001  the cache must never break gh
        os.execv(real_gh(), [real_gh()] + argv)
    sys.stdout.buffer.write(out)
    sys.stderr.buffer.write(err)
    sys.stdout.flush()
    return rc


# ---------------------------------------------------------------- Notion
def notion_get(path: str, token: str | None = None, no_cache: bool = False, ttl: int = TTL_META):
    """GET https://api.notion.com/v1/<path> with cache. Token is read from NOTION_TOKEN, never stored or keyed."""
    path = path.lstrip("/")
    kind = "notion"
    key = "notion:" + hashlib.sha256(path.encode()).hexdigest()
    if not bypassed(no_cache):
        cached = get(key)
        if cached:
            _bump(kind, "hits")
            return cached[0], cached[1], True
    else:
        _bump(kind, "bypass")
    token = token or os.environ.get("NOTION_TOKEN", "")
    if not token:
        raise SystemExit("NOTION_TOKEN not set")
    req = urllib.request.Request("https://api.notion.com/v1/" + path, headers={
        "Authorization": "Bearer " + token, "Notion-Version": "2022-06-28"})
    with urllib.request.urlopen(req, timeout=60) as r:
        body = r.read()
    if not bypassed(no_cache):
        _bump(kind, "misses")
        put(key, kind, ttl, 0, body, b"", "GET " + path)
    return 0, body, False


def run_cached(cmd, kind: str, ttl: int, no_cache: bool = False):
    key = f"{kind}:" + hashlib.sha256(json.dumps([cmd, os.getcwd()]).encode()).hexdigest()
    if not bypassed(no_cache):
        cached = get(key)
        if cached:
            _bump(kind, "hits")
            return cached[0], cached[1], cached[2], True
    else:
        _bump(kind, "bypass")
    p = subprocess.run(cmd, capture_output=True)
    if not bypassed(no_cache):
        _bump(kind, "misses")
        put(key, kind, ttl, p.returncode, p.stdout, p.stderr, " ".join(cmd)[:200])
    return p.returncode, p.stdout, p.stderr, False


def stats() -> dict:
    try:
        with _conn() as c:
            rows = c.execute("SELECT kind, hits, misses, bypass, uncacheable FROM stats ORDER BY kind").fetchall()
            n = c.execute("SELECT COUNT(*) FROM entries WHERE created + ttl >= ?", (time.time(),)).fetchone()[0]
    except sqlite3.Error:
        return {}
    out = {"live_entries": n, "kinds": {}}
    th = tm = 0
    for k, h, m, b, u in rows:
        out["kinds"][k] = {"hits": h, "misses": m, "bypass": b, "uncacheable": u,
                           "hit_rate": round(h / (h + m), 3) if h + m else None}
        th += h; tm += m
    out["total"] = {"hits": th, "misses": tm, "hit_rate": round(th / (th + tm), 3) if th + tm else None}
    return out


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv:
        print(__doc__)
        return 2
    cmd, rest = argv[0], argv[1:]
    if cmd == "gh":
        return gh_cli(rest)
    if cmd == "notion":
        no_cache = bool(rest and rest[0] == "--no-cache")
        rest = rest[1:] if no_cache else rest
        if len(rest) < 2 or rest[0].upper() != "GET":
            print("only GET is cached: lookup_cache.py notion GET pages/<id>", file=sys.stderr)
            return 2
        rc, body, _hit = notion_get(rest[1], no_cache=no_cache)
        sys.stdout.buffer.write(body)
        return rc
    if cmd == "run":
        kind, ttl, no_cache = "cmd", TTL_PR, False
        while rest and rest[0] != "--":
            if rest[0] == "--kind": kind = rest[1]; rest = rest[2:]
            elif rest[0] == "--ttl": ttl = int(rest[1]); rest = rest[2:]
            elif rest[0] == "--no-cache": no_cache = True; rest = rest[1:]
            else: break
        rest = rest[1:] if rest and rest[0] == "--" else rest
        rc, out, err, _hit = run_cached(rest, kind, ttl, no_cache)
        sys.stdout.buffer.write(out); sys.stderr.buffer.write(err)
        return rc
    if cmd == "stats":
        s = stats()
        if "--json" in rest:
            print(json.dumps(s, indent=2))
        else:
            print(f"live entries {s.get('live_entries')}  total hits {s['total']['hits']} misses {s['total']['misses']} "
                  f"hit rate {s['total']['hit_rate']}")
            for k, v in s["kinds"].items():
                print(f"  {k:16} hits {v['hits']:6} misses {v['misses']:6} bypass {v['bypass']:5} uncacheable {v['uncacheable']:5} rate {v['hit_rate']}")
        return 0
    if cmd == "invalidate":
        kinds = [rest[rest.index("--kind") + 1]] if "--kind" in rest else None
        print(invalidate(kinds))
        return 0
    if cmd == "prune":
        print(prune())
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main())
