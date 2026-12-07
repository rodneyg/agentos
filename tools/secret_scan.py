#!/usr/bin/env python3
"""Plaintext secret scan (ADAPTIVE_SECURITY_RULE, Dec 4 2026). READ ONLY.
Walks the given roots (default ~/agent-queue rules, docs, config, tools, runbooks, state) and reports
file, line number and pattern NAME for anything that looks like a stored secret. It never prints the
matched value. Exit 1 when findings exist, 0 when clean. Changes nothing."""
import argparse, os, re, sys
from pathlib import Path

Q = Path(os.environ.get("AGENT_QUEUE", Path.home() / "agent-queue"))
PATTERNS = {
    "aws_access_key": re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    "github_token": re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}\b"),
    "slack_token": re.compile(r"\bxox[abposr]-[A-Za-z0-9-]{10,}\b"),
    "stripe_secret": re.compile(r"\b[sr]k_live_[A-Za-z0-9]{16,}\b"),
    "openai_style_key": re.compile(r"\bsk-[A-Za-z0-9_-]{32,}\b"),
    "google_api_key": re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b"),
    # Dec 4 2026 drive token incident: Google OAuth access and refresh tokens were not detected before.
    "google_oauth_access_token": re.compile(r"\bya29\.[0-9A-Za-z_-]{20,}"),
    "google_oauth_refresh_token": re.compile(r"(?<![\w/])1//0[0-9A-Za-z_-]{30,}"),
    "oauth_token_json": re.compile(r"\"(access_token|refresh_token)\"\s*:\s*\"[^\"<]{20,}\""),
    "private_key_block": re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    "password_assignment": re.compile(r"(?i)\b(password|passwd|api_key|apikey|secret|auth_token)\s*[:=]\s*['\"]?[^\s'\"$<{]{8,}"),
}
SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv"}
MAX_BYTES = 2_000_000

def scan_text(text, code=False):
    hits = []
    for n, line in enumerate(text.splitlines(), 1):
        if "secret-scan: ignore" in line:
            continue
        for name, rx in PATTERNS.items():
            m = rx.search(line)
            if not m:
                continue
            if name == "password_assignment":
                raw = m.group(0).split("=", 1)[-1] if "=" in m.group(0) else m.group(0).split(":", 1)[-1]
                if code and not raw.strip()[:1] in ("'", '"'):
                    continue  # in source code only a quoted literal can be a stored secret
                val = re.split(r"[:=]", m.group(0), maxsplit=1)[1].strip().strip("'\"")
                # code references (variables, calls, attribute lookups) are not stored secrets
                if "(" in val or "(" in line[m.end():m.end() + 2] or re.fullmatch(r"[A-Za-z_][\w.\[\]]*", val):
                    continue
            hits.append((n, name))
    return hits

def scan_paths(roots):
    out = []
    for root in roots:
        root = Path(root)
        files = [root] if root.is_file() else (p for p in root.rglob("*") if p.is_file())
        for p in files:
            if any(part in SKIP_DIRS for part in p.parts):
                continue
            try:
                if p.stat().st_size > MAX_BYTES:
                    continue
                text = p.read_text(encoding="utf-8")
            except (UnicodeDecodeError, OSError):
                continue
            for n, name in scan_text(text, code=p.suffix in (".py", ".sh", ".js", ".ts")):
                out.append((str(p), n, name))
    return out

def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("roots", nargs="*")
    a = ap.parse_args(argv)
    roots = a.roots or [Q / d for d in ("rules", "docs", "config", "tools", "runbooks", "state")]
    roots = [r for r in roots if Path(r).exists()]
    hits = scan_paths(roots)
    for f, n, name in hits:
        print(f"{f}:{n}: possible {name} (value not shown)")
    print(f"secret_scan: {len(hits)} finding(s) in {len(roots)} root(s)")
    return 1 if hits else 0

if __name__ == "__main__":
    sys.exit(main())
