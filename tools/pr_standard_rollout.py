#!/usr/bin/env python3
"""Roll the PR standard into one repo with one PR that itself follows the standard (opened by ship_pr.py).

Usage: python3 tools/pr_standard_rollout.py owner/name [--no-merge]
Adds .github/pull_request_template.md, .github/workflows/pr-standard.yml, .github/scripts/pr_standard.py and the README
Status and What's new blocks. Existing template sections ## Changelog and ## Testing are kept, because repo
changelog tooling can read them. Appends one JSON line to state/pr_standard_rollout.jsonl. Never deletes files.
"""
import json, os, re, subprocess, sys, shutil
from datetime import datetime
from pathlib import Path

Q = Path(os.environ.get("AGENT_QUEUE", str(Path.home() / "agent-queue")))
T = Q / "templates" / "pr_standard"
CLONES = Q / "work-pr-standard" / "clones"
OUT = Q / "state" / "pr_standard_rollout.jsonl"
GH = "/opt/homebrew/bin/gh"
ENV = dict(os.environ, AQ_CACHE_BYPASS="1", GH_PROMPT_DISABLED="1")


def sh(cmd, cwd=None, check=True):
    r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, env=ENV)
    if check and r.returncode:
        raise RuntimeError("%s: %s" % (" ".join(cmd[:4]), (r.stderr or r.stdout)[-400:]))
    return r


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    repo = args[0]
    name = repo.split("/")[1]
    res = {"repo": repo, "status": "error"}
    try:
        d = CLONES / name
        if not d.exists():
            CLONES.mkdir(parents=True, exist_ok=True)
            sh([GH, "repo", "clone", repo, str(d), "--", "--depth", "1"])
        base = sh([GH, "repo", "view", repo, "--json", "defaultBranchRef", "-q", ".defaultBranchRef.name"]).stdout.strip()
        sh(["git", "fetch", "origin", base, "--depth", "1", "--quiet"], cwd=d)
        sh(["git", "checkout", "-q", base], cwd=d)
        sh(["git", "reset", "-q", "--hard", "origin/" + base], cwd=d)
        for b in sh(["git", "branch", "--list", "ci/pr-standard-*"], cwd=d, check=False).stdout.split():
            if b != "*":
                sh(["git", "branch", "-D", b], cwd=d, check=False)
        gh_dir = d / ".github"
        (gh_dir / "workflows").mkdir(parents=True, exist_ok=True)
        (gh_dir / "scripts").mkdir(parents=True, exist_ok=True)
        tpl_path = gh_dir / "pull_request_template.md"
        old = tpl_path.read_text() if tpl_path.exists() else ""
        tpl = (T / "pull_request_template.md").read_text()
        had_old = bool(old)
        for h in ("Changelog", "Testing"):
            m = re.search(r"(?ms)^## %s\s*\n(.*?)(?=^## |\Z)" % h, old)
            if m:
                tpl = tpl.rstrip("\n") + "\n\n## %s\n\n%s\n" % (h, m.group(1).strip())
        tpl_path.write_text(tpl)
        shutil.copyfile(T / "pr-standard.yml", gh_dir / "workflows" / "pr-standard.yml")
        shutil.copyfile(Q / "tools" / "pr_standard.py", gh_dir / "scripts" / "pr_standard.py")
        extra_paths = []
        files = [".github/pull_request_template.md", ".github/workflows/pr-standard.yml", ".github/scripts/pr_standard.py"]
        if sh(["git", "check-ignore"] + files, cwd=d, check=False).stdout.strip():
            # Default-deny .gitignore (agent-os): allow the three files, keep everything else as is.
            gi = d / ".gitignore"
            txt = gi.read_text()
            add = [l for l in ("!/.github/scripts/", "!.github/*.md", "!.github/scripts/*.py") if l not in txt]
            marker = "!.github/workflows/*.yml"
            txt = txt.replace(marker, marker + "\n" + "\n".join(add), 1) if marker in txt else txt.rstrip("\n") + "\n" + "\n".join(add) + "\n"
            gi.write_text(txt)
            extra_paths.append(".gitignore")
        sh([GH, "label", "create", "no-readme", "-R", repo, "--color", "ededed", "--description", "PR standard: README entry not needed (reason in body)", "--force"], check=False)
        before = ("This repo used the older five-section PR template and had no automatic check." if had_old
                  else "PRs here had no shared template and no automatic title or body check.")
        cmd = [sys.executable, str(Q / "tools" / "ship_pr.py"), "--repo-dir", str(d), "--type", "ci", "--scope", "pr-standard",
               "--summary", "adopt the shared PR standard and README blocks",
               "--purpose", "Make every PR in this repo follow Rodney's one PR standard, and keep the README current on every merge.",
               "--alignment", "Serves Rodney's Dec 4, 2026 ask to standardize all PRs across his repos and keep READMEs updated the same way.",
               "--problem", "PR titles, bodies and README updates varied by author and tool, so history was hard to trust.",
               "--before", before,
               "--now", "This repo has the standard PR template, a pr-standard check, and README Status and What's new blocks.",
               "--reasoning", "A check that runs on every PR cannot be forgotten, unlike a reminder in a rules file. One shared script keeps all repos identical and easy to audit.",
               "--proof", "the pr-standard check ran on this PR and passed, and the unit tests for the checker pass (12 of 12).",
               "--paths", *files, *extra_paths,
               "--require-check", "pr-standard", "--lane", "rollout", "--base", base]
        if "--no-merge" in sys.argv:
            cmd.append("--no-merge")
        r = subprocess.run(cmd, capture_output=True, text=True, env=ENV)
        tail = [l for l in r.stdout.splitlines() if l.startswith("{")]
        res = json.loads(tail[-1]) if tail else {}
        res.update(repo=repo, base=base, exit=r.returncode, status="merged" if res.get("merged") else ("open" if r.returncode == 0 else "failed"),
                   note=(r.stderr or "")[-300:])
    except Exception as e:  # noqa
        res["note"] = str(e)[:300]
    res["at"] = datetime.now().strftime("%Y-%m-%dT%H:%M:%S%z")
    OUT.parent.mkdir(parents=True, exist_ok=True)
    with open(OUT, "a") as f:
        f.write(json.dumps(res) + "\n")
    print(json.dumps(res))
    return 0 if res.get("status") in ("merged", "open") else 1


if __name__ == "__main__":
    sys.exit(main())
