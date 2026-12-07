#!/usr/bin/env python3
"""ship_pr.py: the one way every bot and tool opens a PR in a Rodney repo (PR standard v1, rules/PR_STANDARD_RULE.md).

It creates a type/scope-slug branch from the default branch, inserts the dated README What's new entry,
fills the standard body, opens the PR, waits for every check, then squash-merges (never --auto, per TASK_RULES.md,
and auto-merge is not offered on private repos on this plan). Use --draft or --no-merge to stop after opening.

Example:
  python3 ~/agent-queue/tools/ship_pr.py --repo-dir ~/rodneybot --type feat --scope mcp --summary "add the vercel adapter" \\
    --purpose "..." --alignment "..." --problem "..." --before "..." --now "..." --reasoning "..." \\
    --proof "ran npm test, 14 pass" --paths packages/rodney-mcp/src/vercel.ts --lane codex

Exit codes: 0 ok, 2 bad input, 4 the PR would fail the standard, 5 a check failed, 6 merge refused, 7 git or gh error.
Only the paths you list are committed (use --all for every change). Other files in the working tree are left alone.
Never deletes files. Never prints tokens.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE / "tools"))
import pr_standard as ps  # noqa: E402

try:
    from zoneinfo import ZoneInfo
    ET = ZoneInfo("America/Detroit")
except Exception:  # pragma: no cover
    ET = None

QUEUE = Path(os.environ.get("AGENT_QUEUE", str(Path.home() / "agent-queue")))
LOG = QUEUE / "state" / "ship_pr_log.tsv"


def now_et() -> datetime:
    return datetime.now(ET) if ET else datetime.now()


def real_gh() -> str:
    for p in ("/opt/homebrew/bin/gh", "/usr/local/bin/gh"):
        if os.access(p, os.X_OK):
            return p
    found = [x for x in (shutil.which("gh") or "",) if x and "cache-bin" not in x]
    return found[0] if found else "gh"


GH = real_gh()
ENV = dict(os.environ, AQ_CACHE_BYPASS="1", GH_PROMPT_DISABLED="1")


def run(cmd, cwd=None, check=True, input=None):
    r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, env=ENV, input=input)
    if check and r.returncode != 0:
        sys.stderr.write("command failed: %s\n%s\n" % (" ".join(map(str, cmd[:4])), (r.stderr or r.stdout)[-800:]))
        sys.exit(7)
    return r


def merge_gate(checks, required=None):
    """Return ("fail", names), ("pass", []) or ("hold", names) for a list of {name, bucket} checks.
    A pending check (or a missing required check) always holds; only all pass/skipping permits a merge."""
    bad = [c["name"] for c in checks if c["bucket"] in ("fail", "cancel")]
    if bad:
        return "fail", bad
    if checks and all(c["bucket"] in ("pass", "skipping") for c in checks) and (not required or any(c["name"].endswith(required) for c in checks)):
        return "pass", []
    return "hold", [c["name"] for c in checks if c["bucket"] not in ("pass", "skipping")]


def log_row(lane, repo, number, status, detail=""):
    try:
        LOG.parent.mkdir(parents=True, exist_ok=True)
        with open(LOG, "a") as f:
            f.write("\t".join([now_et().strftime("%Y-%m-%dT%H:%M:%S%z"), lane or "-", repo, str(number or "-"), status, detail.replace("\t", " ")[:200]]) + "\n")
    except Exception:
        pass


def slug(text: str, n: int = 40) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    s = s[:n].rstrip("-")
    return s or "change"


def build_body(a, extra_sections: dict) -> str:
    stamp = now_et().strftime("%Y-%m-%d %H:%M ET")
    parts = []
    for name in ps.SECTIONS:
        val = getattr(a, name.lower()).strip()
        if name == "Reasoning" and not ps.STAMP_RE.search(val):
            val = "Reasoning as of %s. %s" % (stamp, val)
        parts.append("## %s\n\n%s\n" % (name, val))
    readme = "README: updated" if not a.no_readme else "README: not needed, %s" % a.no_readme
    tail = ["Proof: %s" % a.proof.strip(), readme]
    if a.screenshots:
        tail.append("Screenshots: %s" % a.screenshots)
    if a.recordings:
        tail.append("Recordings: %s" % a.recordings)
    body = "\n".join(parts) + "\n" + "\n".join(tail) + "\n"
    for h in ("Changelog", "Testing"):
        if h in extra_sections:
            val = a.changelog if (h == "Changelog" and a.changelog) else (a.proof if h == "Testing" else "Not applicable: internal change")
            body += "\n## %s\n\n%s\n" % (h, val)
    return body


def find_readme(root: Path) -> Path:
    for p in root.iterdir():
        if p.name.lower() == "readme.md":
            return p
    return root / "README.md"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0], formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
    ap.add_argument("--repo-dir", default=".")
    ap.add_argument("--type", required=True, choices=ps.TYPES)
    ap.add_argument("--scope", required=True)
    ap.add_argument("--summary", required=True)
    for s in ps.SECTIONS:
        ap.add_argument("--" + s.lower(), required=True)
    ap.add_argument("--proof", required=True)
    ap.add_argument("--paths", nargs="*", default=[])
    ap.add_argument("--all", action="store_true", help="commit every change in the working tree")
    ap.add_argument("--no-readme", metavar="REASON", help="skip the README entry (adds the no-readme label)")
    ap.add_argument("--changelog", help="text for repos whose template has ## Changelog")
    ap.add_argument("--screenshots")
    ap.add_argument("--recordings")
    ap.add_argument("--base")
    ap.add_argument("--lane", default=os.environ.get("LANE", ""))
    ap.add_argument("--draft", action="store_true")
    ap.add_argument("--no-merge", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--wait-minutes", type=int, default=20)
    ap.add_argument("--admin-merge", action="store_true", help="merge with gh --admin when the repo requires a review (owner practice in phantom-audio-lab); never the default")
    ap.add_argument("--require-check", help="name suffix of a check that must be present and green (default pr-standard when the repo has it)")
    a = ap.parse_args(argv)

    root = Path(a.repo_dir).expanduser().resolve()
    if not (root / ".git").exists():
        print("not a git repo: %s" % root, file=sys.stderr)
        return 2
    if not a.paths and not a.all:
        print("give --paths <files> or --all so only intended files are committed", file=sys.stderr)
        return 2
    title = "%s(%s): %s" % (a.type, a.scope, a.summary.strip())
    repo = run(["git", "remote", "get-url", "origin"], cwd=root).stdout.strip()
    m = re.search(r"github\.com[:/]([^/]+/[^/.]+?)(?:\.git)?$", repo)
    if not m:
        print("origin is not a GitHub remote: %s" % repo, file=sys.stderr)
        return 2
    slug_repo = m.group(1)
    base = a.base or run([GH, "repo", "view", slug_repo, "--json", "defaultBranchRef", "-q", ".defaultBranchRef.name"]).stdout.strip() or "main"
    tpl = root / ".github" / "pull_request_template.md"
    tpl_text = tpl.read_text() if tpl.exists() else ""
    extra = {h: True for h in ("Changelog", "Testing") if re.search(r"(?m)^## %s\s*$" % h, tpl_text)}
    body = build_body(a, extra)
    files = list(a.paths)
    errs = ps.check_title(title) + ps.check_body(body, files)
    entry = "- %s %s" % (now_et().strftime("%Y-%m-%d"), title)
    branch = "%s/%s-%s" % (a.type, slug(a.scope, 20), slug(a.summary))
    if a.dry_run or errs:
        print("TITLE: %s\nBRANCH: %s\nREADME ENTRY: %s\n\n%s" % (title, branch, "(skipped)" if a.no_readme else entry, body))
        for e in errs:
            print("FAIL: " + e)
        print("PASS (dry run)" if not errs else "WOULD FAIL the PR standard")
        return 4 if errs else 0

    run(["git", "fetch", "origin", base, "--quiet"], cwd=root)
    orig = run(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=root).stdout.strip()
    remote_branches = run(["git", "ls-remote", "--heads", "origin", branch], cwd=root).stdout.strip()
    if remote_branches or run(["git", "rev-parse", "--verify", "-q", branch], cwd=root, check=False).returncode == 0:
        branch += "-" + now_et().strftime("%m%d%H%M%S")
    run(["git", "switch", "-c", branch, "origin/" + base], cwd=root)
    try:
        readme = find_readme(root)
        stage = list(a.paths)
        if not a.no_readme:
            text = readme.read_text() if readme.exists() else ps.readme_skeleton(slug_repo.split("/")[1])
            text = ps.ensure_readme_blocks(text)
            text = ps.insert_whats_new(text, entry)
            readme.write_text(text)
            stage.append(str(readme.relative_to(root)))
        if a.all:
            run(["git", "add", "-A"], cwd=root)
            commit_args = []
        else:
            run(["git", "add", "--"] + stage, cwd=root)
            commit_args = ["--"] + stage
        if run(["git", "diff", "--cached", "--quiet"], cwd=root, check=False).returncode == 0:
            print("nothing to commit", file=sys.stderr)
            run(["git", "switch", orig], cwd=root)
            return 2
        run(["git", "commit", "-q", "-m", title] + commit_args, cwd=root)
        run(["git", "push", "-q", "-u", "origin", branch], cwd=root)
        bf = Path(tempfile.mkstemp(prefix="ship_pr_body_", suffix=".md")[1])
        bf.write_text(body)
        cmd = [GH, "pr", "create", "-R", slug_repo, "--base", base, "--head", branch, "--title", title, "--body-file", str(bf)]
        if a.no_readme:
            run([GH, "label", "create", ps.NO_README_LABEL, "-R", slug_repo, "--color", "ededed", "--description", "PR standard: README entry not needed (reason in body)", "--force"], check=False)
            cmd += ["--label", ps.NO_README_LABEL]
        if a.draft:
            cmd.append("--draft")
        url = run(cmd, cwd=root).stdout.strip().splitlines()[-1]
        number = int(url.rstrip("/").split("/")[-1])
        print("opened %s" % url)
    finally:
        run(["git", "switch", orig], cwd=root, check=False)

    log_row(a.lane, slug_repo, number, "opened", title)
    result = {"pr": url, "number": number, "title": title, "branch": branch, "merged": False, "merge_commit": None}
    if a.draft or a.no_merge:
        log_row(a.lane, slug_repo, number, "left-open", "draft" if a.draft else "no-merge")
        print(json.dumps(result))
        return 0

    has_workflow = bool(run([GH, "api", "repos/%s/contents/.github/workflows/pr-standard.yml?ref=%s" % (slug_repo, base)], check=False).returncode == 0)
    required = a.require_check or ("pr-standard" if has_workflow else None)
    deadline = time.time() + a.wait_minutes * 60
    rebased = False
    while True:
        r = run([GH, "pr", "checks", str(number), "-R", slug_repo, "--json", "name,bucket"], check=False)
        try:
            checks = json.loads(r.stdout or "[]")
        except ValueError:
            checks = []
        gate, bad = merge_gate(checks, required)
        if gate == "fail":
            print("checks failed: %s (fix them, then merge by hand)" % ", ".join(bad), file=sys.stderr)
            log_row(a.lane, slug_repo, number, "check-failed", ",".join(bad))
            print(json.dumps(result))
            return 5
        if gate == "pass":
            break
        if not checks and not required and time.time() > deadline - a.wait_minutes * 60 + 180:
            print("note: repo has no checks at all; merging after the local standard check passed")
            break
        if time.time() > deadline:
            print("timed out waiting for checks; PR left open: %s" % url, file=sys.stderr)
            log_row(a.lane, slug_repo, number, "timeout", "")
            print(json.dumps(result))
            return 5
        time.sleep(15)
        st = run([GH, "pr", "view", str(number), "-R", slug_repo, "--json", "mergeable", "-q", ".mergeable"], check=False).stdout.strip()
        if st == "CONFLICTING" and not rebased:
            rebased = True
            if not rebase_readme(root, branch, base, entry, a.no_readme):
                print("merge conflict that is not just the README block; resolve by hand: %s" % url, file=sys.stderr)
                log_row(a.lane, slug_repo, number, "conflict", "")
                print(json.dumps(result))
                return 6

    run(["git", "switch", orig], cwd=root, check=False)
    mr = run([GH, "pr", "merge", str(number), "-R", slug_repo, "--squash", "--delete-branch", *(["--admin"] if a.admin_merge else []), "--subject", "%s (#%d)" % (title, number), "--body", getattr(a, "now").strip()[:500]], cwd=root, check=False)
    if mr.returncode != 0:
        print("merge refused: %s" % (mr.stderr or mr.stdout)[-400:], file=sys.stderr)
        log_row(a.lane, slug_repo, number, "merge-refused", (mr.stderr or "")[:120])
        print(json.dumps(result))
        return 6
    sha = run([GH, "pr", "view", str(number), "-R", slug_repo, "--json", "mergeCommit", "-q", ".mergeCommit.oid"], check=False).stdout.strip()
    result.update(merged=True, merge_commit=sha)
    log_row(a.lane, slug_repo, number, "merged", sha[:10])
    if orig == base:
        run(["git", "fetch", "origin", base, "--quiet"], cwd=root, check=False)
        run(["git", "merge", "--ff-only", "origin/" + base], cwd=root, check=False)
    print("merged %s as %s" % (url, sha[:10]))
    print(json.dumps(result))
    return 0


def rebase_readme(root: Path, branch: str, base: str, entry: str, no_readme) -> bool:
    """Rebase onto the base. If only README.md conflicts, keep the base README and re-insert our entry."""
    run(["git", "switch", branch], cwd=root)
    run(["git", "fetch", "origin", base, "--quiet"], cwd=root)
    r = run(["git", "rebase", "origin/" + base], cwd=root, check=False)
    if r.returncode != 0:
        conflicted = run(["git", "diff", "--name-only", "--diff-filter=U"], cwd=root).stdout.split()
        if conflicted != ["README.md"] and [c.lower() for c in conflicted] != ["readme.md"]:
            run(["git", "rebase", "--abort"], cwd=root, check=False)
            return False
        p = find_readme(root)
        run(["git", "checkout", "--ours", "--", p.name], cwd=root)
        text = ps.insert_whats_new(ps.ensure_readme_blocks(p.read_text()), entry)
        p.write_text(text)
        run(["git", "add", p.name], cwd=root)
        env = dict(ENV, GIT_EDITOR="true")
        if subprocess.run(["git", "rebase", "--continue"], cwd=root, env=env, capture_output=True).returncode != 0:
            run(["git", "rebase", "--abort"], cwd=root, check=False)
            return False
    run(["git", "push", "-q", "--force-with-lease", "origin", branch], cwd=root)
    return True


if __name__ == "__main__":
    sys.exit(main())
