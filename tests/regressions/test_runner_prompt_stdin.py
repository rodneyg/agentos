"""Incident class: T-18658 attempts 1-2 (Nov 25 2026) received an empty Codex prompt.
Dispatch starts screen.sh under nohup with stdin=/dev/null. Codex exec then reads
stdin as the user prompt (or appends an empty <stdin> block) and gpt-6.2-sol asks
what to do and exits without reading TASK.md.
Guard: run_with_timeout.py --stdin-file feeds the runner prompt on stdin, overriding
the inherited /dev/null, so Codex sees "Read ... TASK.md".
"""
import os
import stat
import subprocess
import tempfile
from pathlib import Path

from _rt import Base, run

QUEUE = Path(__file__).resolve().parents[2]


class RunnerPromptStdin(Base):
    def test_stdin_file_overrides_devnull(self):
        td = Path(tempfile.mkdtemp(prefix="prompt-stdin-"))
        fake = td / "fake_cli"
        fake.write_text(
            "#!/bin/bash\n"
            "echo ARGV=\"$*\"\n"
            "echo -n STDIN=\n"
            "cat\n"
            "echo\n"
        )
        fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
        prompt = td / "prompt.txt"
        prompt.write_text("Read TASK.md and do exactly what they say.\n")
        out = td / "out.txt"
        rc = subprocess.run(
            [
                "/usr/bin/python3",
                str(QUEUE / "tools" / "run_with_timeout.py"),
                "--dir", str(td),
                "--default-min", "1",
                "--lane", "headless",
                "--queue", str(QUEUE),
                "--cwd", str(td),
                "--stdout", str(out),
                "--stdin-file", str(prompt),
                "--",
                str(fake), "exec", "-C", str(td), "-",
            ],
            stdin=subprocess.DEVNULL,
        )
        self.assertEqual(rc.returncode, 0, out.read_text() if out.is_file() else "no output")
        text = out.read_text()
        self.assertIn("Read TASK.md and do exactly what they say.", text)
        self.assertIn("ARGV=exec -C", text)

    def test_without_stdin_file_devnull_is_empty(self):
        # Documents the pre-fix failure mode: inherited /dev/null yields empty stdin.
        td = Path(tempfile.mkdtemp(prefix="prompt-empty-"))
        fake = td / "fake_cli"
        fake.write_text("#!/bin/bash\necho -n STDIN=\ncat\necho\n")
        fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
        out = td / "out.txt"
        rc = subprocess.run(
            [
                "/usr/bin/python3",
                str(QUEUE / "tools" / "run_with_timeout.py"),
                "--dir", str(td),
                "--default-min", "1",
                "--lane", "headless",
                "--queue", str(QUEUE),
                "--cwd", str(td),
                "--stdout", str(out),
                "--",
                str(fake), "exec",
            ],
            stdin=subprocess.DEVNULL,
        )
        self.assertEqual(rc.returncode, 0)
        self.assertEqual(out.read_text().strip(), "STDIN=")

    def test_prompt_assignment_uses_heredoc_not_nested_quotes(self):
        for name in ("screen.sh", "headless.sh"):
            text = (QUEUE / name).read_text()
            self.assertIn("read -r -d """, text, name)
            # The phrase that previously closed a double-quoted assignment and
            # invoked the Cursor `agent` CLI must not appear inside VAR="...".
            self.assertNotRegex(text, r'(SCREEN_PROMPT|HL_PROMPT)="[^"]*"Collective agent capability"')
            self.assertIn("Collective agent capability", text)

    def test_headless_sh_feeds_stdin_file(self):
        text = (QUEUE / "headless.sh").read_text()
        self.assertIn("--stdin-file", text)
        self.assertIn(".runner-prompt.txt", text)
        self.assertIn(".runner-prompt-continue.txt", text)
        self.assertGreaterEqual(text.count(' -C "$DIR" -'), 2)
        # Prompt is written to the stdin file, not passed as the final argv after -C.
        self.assertIn('printf', text)
        self.assertNotIn('"${ROUTE[@]}" -C "$DIR" "${PBTEXT}${HL_PROMPT}"', text)
        self.assertNotIn('"${ROUTE[@]}" -C "$DIR" "${PBTEXT}${CONT_PROMPT}"', text)

    def test_screen_prompt_write_is_nonempty(self):
        import subprocess, tempfile
        td = Path(tempfile.mkdtemp(prefix="prompt-write-"))
        script = (QUEUE / "screen.sh").read_text()
        begin = script.find("PROMPT_TAIL=\"")
        stop = script.find("\nrun_screen_job()", begin)
        self.assertGreater(stop, begin)
        (td / "assign.sh").write_text(script[begin:stop] + "\n")
        dest = td / "out"
        dest.mkdir()
        r = subprocess.run(
            [
                "/bin/bash", "-c",
                'set +e; DIR="$1"; . "$2"; printf %s "$SCREEN_PROMPT" > "$1/.runner-prompt.txt"; wc -c < "$1/.runner-prompt.txt"',
                "prompt-write",
                str(dest),
                str(td / "assign.sh"),
            ],
            capture_output=True,
            text=True,
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        n = int((r.stdout or "0").strip() or 0)
        self.assertGreater(n, 200, f"prompt was {n} bytes; stderr={r.stderr!r}")
        self.assertNotIn("agent login", r.stderr or "")


if __name__ == "__main__":
    run()
