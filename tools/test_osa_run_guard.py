#!/usr/bin/env python3
"""osa_run must go through desktop_guard so it cannot steal desktop focus (lint + runtime)."""
import sys
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import desktop_guard as dg  # noqa: E402
import osa_run  # noqa: E402


def test_lint_does_not_flag_osa_run():
    root = Path(__file__).resolve().parent.parent
    findings = [f for f in dg.lint_unguarded(root) if f.get("file", "").endswith("osa_run.py")]
    assert findings == [], findings


def test_run_osascript_defers_when_desktop_busy():
    with mock.patch.object(dg, "must_queue", return_value=True):
        try:
            osa_run.run_osascript('return "hi"')
        except RuntimeError as err:
            assert "desktop busy" in str(err)
        else:
            raise AssertionError("expected desktop busy RuntimeError")


def test_run_osascript_calls_osascript_when_idle():
    with mock.patch.object(dg, "must_queue", return_value=False), \
         mock.patch("osa_run.subprocess.run") as run:
        run.return_value = mock.Mock(returncode=0, stdout="ok\n", stderr="")
        out = osa_run.run_osascript('return "hi"')
        assert out == "ok"
        assert run.call_args.args[0][0] == "osascript"


if __name__ == "__main__":
    test_lint_does_not_flag_osa_run()
    test_run_osascript_defers_when_desktop_busy()
    test_run_osascript_calls_osascript_when_idle()
    print("PASS 3 tests")
