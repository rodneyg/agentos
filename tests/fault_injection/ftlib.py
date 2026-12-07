#!/usr/bin/env python3
"""Fault-injection sandbox helpers for ~/agent-queue (Nov 20 2026).

Every scenario runs against an isolated copy of the queue code under
/tmp/aqft-*/home/agent-queue with HOME pointed at /tmp/aqft-*/home, stub
providers (codex, agy, gemini, gh, osascript) in /tmp/aqft-*/bin, a blocked
proxy for all network access, and separate launchd labels
com.exampleowner.agentqueue.ftest.*. Nothing here touches production state,
real accounts, or real messages.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

PROD = Path.home() / "agent-queue"
REAL_HOME = Path.home()
LABEL_PREFIX = "com.exampleowner.agentqueue.ftest."
CODEX_REAL = "/Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex"
ROOT_FILES_SKIP = re.compile(r"\.bak|\.snap|\.tmp|^overnight-1117|^monday|^phone-verify|^serial-resume|^after-serial|^vouch-submit")
TOOLS_SKIP = re.compile(r"\.bak|\.log$|^test_|_test\.py$|^bak-|^snapshot_2215|^patch_")
CONFIG_FILES = ("TASK_RULES.md", "CAPABILITIES.tsv", "BP_CAP", "CLOUD_CAP", "GEMINI_CAP", "products.tsv",
                "forbidden_domains.tsv", "cloud-envs.tsv", "README.md", "NON_INTERRUPTING_BROWSER.md")
ROOT_NAMES = {"dispatch_pass.py", "watchdog.sh", "headless.sh", "gemini.sh", "screen.sh", "cloud.sh",
              "browser-parallel.sh", "pause.sh", "resume.sh", "cutoff_check.py"}
EMPTY_DIRS = ("ready", "dispatch/claimed", "headless", "cloud", "gemini", "tickets", "handoffs", "next-queue",
              "superseded", "locks", "bp-slots", "completed", "parked", "held", "candidate", "playbooks",
              "verify", "screen", "browser-parallel", "windows")

STUB_PROVIDER = r'''#!/bin/bash
# ftest stub provider: never calls a real model.
SB="__SB__"; NAME="__NAME__"
DIR=""; prev=""
for a in "$@"; do [ "$prev" = "-C" ] && DIR="$a"; prev="$a"; done
[ -z "$DIR" ] && DIR="$PWD"
MODE=ok
[ -f "$DIR/FT_MODE" ] && MODE="$(head -1 "$DIR/FT_MODE" | tr -d '[:space:]')"
[ -f "$SB/ctl/$NAME.mode" ] && MODE="$(head -1 "$SB/ctl/$NAME.mode" | tr -d '[:space:]')"
SLEEP=1; [ -f "$DIR/FT_SLEEP" ] && SLEEP="$(head -1 "$DIR/FT_SLEEP")"
printf '%s\t%s\t%s\t%s\t%s\n' "$(date +%s)" "$NAME" "$(basename "$DIR")" "$MODE" "$$" >> "$SB/stub-calls.log"
echo $$ > "$DIR/.ft-$NAME.pid"
ok() {
  sleep "$SLEEP"
  echo "ftest output $(date +%s)" > "$DIR/out.txt"
  printf 'STATUS: SUCCESS\n\nStub %s run.\n\n## How we verified\n- out.txt written\n- stub exit 0\n' "$NAME" > "$DIR/RESULT.md"
  echo '{"ok":true}'
  exit 0
}
case "$MODE" in
  ok) ok ;;
  hang) sleep 900; exit 0 ;;
  err) echo "ERROR: unexpected status 500 Internal Server Error: upstream unavailable"; exit 1 ;;
  quota)
    if [ "$NAME" = codex ]; then
      echo "ERROR: You’ve hit your usage limit. Visit https://chatgpt.com/settings/usage to purchase more credits or try again at Nov 25th, 2026 12:37 PM."
    else
      echo '{"error":{"code":429,"status":"RESOURCE_EXHAUSTED","message":"Individual quota reached. Resets in 2h10m0s"},"error_code": 429}'
    fi
    exit 1 ;;
  narrative)
    sleep "$SLEEP"; echo "ftest output" > "$DIR/out.txt"
    printf 'STATUS: SUCCESS\n\nEarlier runs failed with "You have hit your usage limit" and RESOURCE_EXHAUSTED 429 errors; this run finished.\n\n## How we verified\n- out.txt written\n- stub exit 0\n' > "$DIR/RESULT.md"
    echo 'Summary: yesterday a job hit RESOURCE_EXHAUSTED 429 and "You have hit your usage limit"; resolved now.'
    exit 0 ;;
  net)
    if /usr/bin/curl -sS -m 5 https://api.openai.com/ >/dev/null 2>&1; then ok; fi
    echo "ERROR: stream error: error sending request for url (https://api.openai.com/v1/responses): connection refused; retrying 5/5"
    exit 1 ;;
  falseclaim)
    sleep "$SLEEP"
    printf 'STATUS: SUCCESS\n\nI finished everything.\n' > "$DIR/RESULT.md"; exit 0 ;;
  *) ok ;;
esac
'''

STUB_OSASCRIPT = r'''#!/bin/bash
# ftest stub osascript: records the would-be AppleScript call, never runs one.
SB="__SB__"
body="$(cat 2>/dev/null | head -c 400 | tr '\n\t' '  ')"
printf '%s\t%s\t%s\n' "$(date +%s)" "$*" "$body" >> "$SB/osascript-calls.log"
[ -f "$SB/ctl/osascript.sleep" ] && sleep "$(cat "$SB/ctl/osascript.sleep")"
exit 0
'''

STUB_GH = r'''#!/bin/bash
printf '%s\tgh %s\n' "$(date +%s)" "$*" >> "__SB__/stub-calls.log"
echo "error connecting to api.github.com (ftest: network blocked)" >&2
exit 1
'''

CHROME_REAPER_STUB = '''"""ftest stub of chrome_reaper: never touches real Chrome."""
from pathlib import Path
import sys
TAB_CAP = 25
RSS_HEAVY_MB = 8000

def snapshot_metrics(queue=None, *a, **k):
    heavy = (Path(queue or ".") / "ftest-CHROME_HEAVY").exists()
    return {"tabs": 40 if heavy else 0, "user_tabs": 0, "cft_tabs": 0, "rss_mb": 9000.0 if heavy else 0.0,
            "renderers": 0, "heavy": heavy}

def write_state(*a, **k):
    return None

def __getattr__(name):
    return lambda *a, **k: {}

if __name__ == "__main__":
    print("ftest chrome_reaper stub: no-op")
    sys.exit(0)
'''

NOOP_PY = ('#!/usr/bin/env python3\n"""ftest no-op stub (importable)."""\nimport sys\n'
           'def __getattr__(name):\n    return lambda *a, **k: {}\n'
           'if __name__ == "__main__":\n    print("ftest stub no-op")\n    sys.exit(0)\n')
NOOP_SH = '#!/bin/bash\n# ftest no-op stub\nexit 0\n'
CLOUD_RUN_STUB = '#!/usr/bin/env python3\n"""ftest: Codex Cloud submit always fails (blocked network)."""\nimport sys\nprint("cloud-submit-failed\\tftest network blocked")\nsys.exit(1)\n'


class Sandbox:
    def __init__(self, name: str, generators: bool = False):
        self.generators = generators
        stamp = time.strftime("%H%M%S")
        self.name = name
        self.sb = Path(f"/tmp/aqft-{name}-{stamp}-{os.getpid()}")
        self.home = self.sb / "home"
        self.q = self.home / "agent-queue"
        self.bin = self.sb / "bin"
        self.ctl = self.sb / "ctl"
        self.labels: list[str] = []

    # ---------- build ----------
    def build(self):
        for d in (self.q, self.bin, self.ctl):
            d.mkdir(parents=True, exist_ok=True)
        for p in PROD.iterdir():
            if p.is_file() and p.suffix in (".sh", ".py") and not ROOT_FILES_SKIP.search(p.name):
                shutil.copy2(p, self.q / p.name)
        (self.q / "tools").mkdir()
        for p in (PROD / "tools").iterdir():
            if p.is_file() and p.suffix in (".py", ".sh", ".mjs") and not TOOLS_SKIP.search(p.name):
                shutil.copy2(p, self.q / "tools" / p.name)
        overlay = os.environ.get("FT_OVERLAY", "")
        if overlay:
            # candidate fixes under test: staging copies replace the production files in the sandbox only
            for p in Path(overlay).iterdir():
                if p.is_file() and p.suffix in (".py", ".sh"):
                    dest = self.q / p.name if p.name in ROOT_NAMES else self.q / "tools" / p.name
                    shutil.copy2(p, dest)
        for name in CONFIG_FILES:
            if (PROD / name).is_file():
                shutil.copy2(PROD / name, self.q / name)
        for d in EMPTY_DIRS:
            (self.q / d).mkdir(parents=True, exist_ok=True)
        (self.q / "DISPATCH_ON").write_text("ftest\n")
        (self.q / "dispatch" / "LAUNCHD_SPLIT").write_text("ftest\n")
        for f in ("events.log", "alerts.log", "screen.log"):
            (self.q / f).touch()
        # stubs
        for nm in ("codex", "agy", "gemini"):
            self._write(self.bin / nm, STUB_PROVIDER.replace("__SB__", str(self.sb)).replace("__NAME__", nm), True)
        self._write(self.bin / "osascript", STUB_OSASCRIPT.replace("__SB__", str(self.sb)), True)
        self._write(self.bin / "gh", STUB_GH.replace("__SB__", str(self.sb)), True)
        self._write(self.q / "tools" / "chrome_reaper.py", CHROME_REAPER_STUB)
        for nm in ("distribution_log.py", "spotlight_guard.py", "never_index.py", "disk_cleanup.py", "ledger_sync.py"):
            self._write(self.q / "tools" / nm, NOOP_PY)
        self._write(self.q / "tools" / "cloud_run.py", CLOUD_RUN_STUB)
        if not self.generators:
            # Scenario isolation: no auto-generated work unless the scenario tests discovery.
            for nm in ("headless_guard.py", "pipeline_ahead.py", "promote_next_queue.py"):
                self._write(self.q / "tools" / nm, NOOP_PY)
        for nm in ("handoff.sh", "imsg-read.sh"):
            self._write(self.q / nm, NOOP_SH, True)
        self._write(self.q / "tools" / "screen_cleanup.sh", NOOP_SH, True)
        self._write(self.q / "tools" / "screen_preflight.sh", NOOP_SH, True)
        # provider and side-effect redirection inside the copy only
        for path in list(self.q.glob("*.sh")) + list(self.q.glob("*.py")) + list((self.q / "tools").glob("*")):
            if not path.is_file():
                continue
            text = path.read_text(errors="surrogateescape")
            new = text.replace(CODEX_REAL, str(self.bin / "codex")).replace("/usr/bin/osascript", str(self.bin / "osascript"))
            if path.name == "dispatch_pass.py":
                new = new.replace('PATH="/opt/homebrew/bin:', f'PATH="{self.bin}:/opt/homebrew/bin:')
            if path.name == "disk_guard.py":
                new = new.replace('"osascript",', f'"{self.bin / "osascript"}",')
            if new != text:
                path.write_text(new, errors="surrogateescape")
        wd = self.q / "watchdog.sh"
        t = wd.read_text()
        t = t.replace("emulate -L zsh\n", "emulate -L zsh\n[[ -f \"" + str(self.ctl) + "/crash-${1:-full}\" ]] && exit 1  # ftest crash hook\n", 1)
        wd.write_text(t)
        self.assert_isolated()
        return self

    def _write(self, path: Path, text: str, exe: bool = False):
        path.write_text(text)
        if exe:
            path.chmod(0o755)

    def assert_isolated(self):
        bad = []
        for path in self.q.rglob("*"):
            if path.is_file() and path.suffix in (".sh", ".py", ".mjs", ""):
                try:
                    t = path.read_text(errors="ignore")
                except OSError:
                    continue
                if "/usr/bin/osascript" in t or CODEX_REAL in t or "~/agent-queue" in t.replace("file://~/agent-queue/LESSONS.md", ""):
                    bad.append(str(path))
        if bad:
            raise RuntimeError("sandbox not isolated: " + ", ".join(bad))

    # ---------- env ----------
    def env(self, **extra):
        e = {
            "HOME": str(self.home), "AGENT_QUEUE": str(self.q), "WATCHDOG_QUEUE": str(self.q),
            "PATH": f"{self.bin}:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin",
            "AGY_BIN": str(self.bin / "agy"),
            "HTTPS_PROXY": "http://127.0.0.1:9", "HTTP_PROXY": "http://127.0.0.1:9",
            "https_proxy": "http://127.0.0.1:9", "http_proxy": "http://127.0.0.1:9", "ALL_PROXY": "http://127.0.0.1:9",
            "NO_PROXY": "", "AQ_FTEST": "1", "TZ": "America/Detroit", "LANG": "en_US.UTF-8",
        }
        e.update({k: str(v) for k, v in extra.items()})
        return e

    # ---------- tasks ----------
    def stage(self, tid: int, slug: str = "ft", lane: str = "headless", mode: str = "ok", verify: str = "pass",
              sleep: int = 1, approved: bool = True, repo: bool = False, extra: dict | None = None,
              where: str = "ready") -> Path:
        d = self.q / where / f"T-{tid}-{slug}"
        d.mkdir(parents=True)
        (d / "TASK.md").write_text(f"# T-{tid} ftest {slug.replace('-', ' ')}\n- Board row: T-{tid}\nWrite out.txt in this folder only.\n")
        (d / "LANE").write_text(lane + "\n")
        (d / "FT_MODE").write_text(mode + "\n")
        (d / "FT_SLEEP").write_text(f"{sleep}\n")
        if approved:
            (d / "APPROVED").write_text(
                f"Approved by: ftest harness (isolated sandbox)\nApproved at: {dt.datetime.now().strftime('%Y-%m-%d %H:%M')}\nBoard row: T-{tid}\n")
        if verify == "pass":
            body = "#!/bin/bash\ntest -s out.txt && grep -q '^STATUS: SUCCESS' RESULT.md\n"
        elif verify == "fail":
            body = "#!/bin/bash\ntest -s missing-artifact.txt\n"
        elif verify.startswith("sleep"):
            body = f"#!/bin/bash\necho verify-start $(date +%s) >> verify-runs.log\nsleep {verify[5:] or 20}\ntest -s out.txt\n"
        elif verify == "net":
            body = "#!/bin/bash\n/usr/bin/curl -sS -m 5 -o /dev/null -w '%{http_code}' https://example.com/ | grep -q 200\n"
        else:
            body = verify
        (d / "VERIFY.sh").write_text(body)
        (d / "VERIFY.sh").chmod(0o755)
        if repo:
            (d / "REPO").write_text("ftest/dummy\n")
        for k, v in (extra or {}).items():
            (d / k).write_text(v)
        return d

    # ---------- run ----------
    def dispatch_pass(self, timeout=240, **env):
        p = subprocess.run(["/usr/bin/python3", str(self.q / "dispatch_pass.py"), str(self.q)], env=self.env(**env),
                           capture_output=True, text=True, timeout=timeout, cwd=str(self.q))
        self._log_events(p.stdout)
        if p.stderr.strip():
            with (self.sb / "dispatch.stderr.log").open("a") as fh:
                fh.write(p.stderr)
        return p.stdout + p.stderr

    def _log_events(self, out: str):
        # same format watchdog.sh writes for each dispatch_pass.py output line
        st = time.strftime("%Y-%m-%d %H:%M:%S ET")
        with (self.q / "events.log").open("a") as fh:
            for line in out.splitlines():
                parts = line.split("\t")
                if len(parts) >= 3:
                    fh.write(f"{st}\t{parts[0]}\t{parts[1]}\t{parts[2]}\n")

    def watchdog(self, mode="--dispatch-only", timeout=300, **env):
        p = subprocess.run(["/bin/zsh", str(self.q / "watchdog.sh"), mode], env=self.env(**env),
                           capture_output=True, text=True, timeout=timeout, cwd=str(self.q))
        return p.returncode, p.stdout + p.stderr

    def events(self) -> list[str]:
        try:
            return (self.q / "events.log").read_text(errors="replace").splitlines()
        except OSError:
            return []

    def stub_calls(self, name=None) -> list[list[str]]:
        try:
            rows = [l.split("\t") for l in (self.sb / "stub-calls.log").read_text().splitlines() if l.strip()]
        except OSError:
            return []
        return [r for r in rows if name is None or (len(r) > 1 and r[1] == name)]

    def outcomes(self) -> list[list[str]]:
        try:
            return [l.split("\t") for l in (self.q / "dispatch" / "outcomes.tsv").read_text().splitlines() if l.strip()]
        except OSError:
            return []

    def wait_for(self, pred, timeout=120, poll=2):
        end = time.time() + timeout
        while time.time() < end:
            v = pred()
            if v:
                return v
            time.sleep(poll)
        return pred()

    def task_dir(self, tid: int) -> Path | None:
        for root in (self.home, self.q / "ready"):
            for d in root.glob(f"T-{tid}-*"):
                if d.is_dir():
                    return d
        return None

    # ---------- launchd ----------
    def plist(self, short: str, mode: str | None, interval=60, throttle=30, run_limit=None, extra_env=None) -> Path:
        label = LABEL_PREFIX + f"{short}.{self.sb.name[-6:]}"
        args = ["/bin/zsh", str(self.q / "watchdog.sh")] + ([mode] if mode else ["--once"])
        env = self.env()
        if run_limit:
            env["AQ_RUN_LIMIT_SEC"] = str(run_limit)
        if extra_env:
            env.update({k: str(v) for k, v in extra_env.items()})
        envxml = "".join(f"<key>{k}</key><string>{v}</string>" for k, v in env.items())
        argxml = "".join(f"<string>{a}</string>" for a in args)
        body = f'''<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
<key>Label</key><string>{label}</string>
<key>ProgramArguments</key><array>{argxml}</array>
<key>EnvironmentVariables</key><dict>{envxml}</dict>
<key>WorkingDirectory</key><string>{self.q}</string>
<key>RunAtLoad</key><true/>
<key>StartInterval</key><integer>{interval}</integer>
<key>KeepAlive</key><dict><key>SuccessfulExit</key><false/></dict>
<key>ThrottleInterval</key><integer>{throttle}</integer>
<key>StandardOutPath</key><string>{self.sb}/{short}.out.log</string>
<key>StandardErrorPath</key><string>{self.sb}/{short}.err.log</string>
</dict></plist>
'''
        path = REAL_HOME / "Library" / "LaunchAgents" / f"{label}.plist"
        path.write_text(body)
        self.labels.append(label)
        return path

    def bootstrap(self, path: Path):
        uid = os.getuid()
        subprocess.run(["launchctl", "bootstrap", f"gui/{uid}", str(path)], capture_output=True, text=True)

    def bootout(self, label: str):
        uid = os.getuid()
        subprocess.run(["launchctl", "bootout", f"gui/{uid}/{label}"], capture_output=True, text=True)

    def launchd_pid(self, label: str) -> int | None:
        uid = os.getuid()
        p = subprocess.run(["launchctl", "print", f"gui/{uid}/{label}"], capture_output=True, text=True)
        m = re.search(r"^\s*pid = (\d+)", p.stdout, re.M)
        return int(m[1]) if m else None

    def kickstart(self, label: str):
        subprocess.run(["launchctl", "kickstart", f"gui/{os.getuid()}/{label}"], capture_output=True, text=True)

    # ---------- cleanup ----------
    def cleanup(self):
        for label in self.labels:
            self.bootout(label)
            p = REAL_HOME / "Library" / "LaunchAgents" / f"{label}.plist"
            p.unlink(missing_ok=True)
        # kill anything still running from this sandbox
        subprocess.run(["/usr/bin/pkill", "-9", "-f", str(self.sb)], capture_output=True)
        time.sleep(0.5)
        shutil.rmtree(self.sb, ignore_errors=True)


def now() -> float:
    return time.time()


def et(ts: float | None = None) -> str:
    return dt.datetime.fromtimestamp(ts or time.time()).strftime("%Y-%m-%d %H:%M:%S ET")
