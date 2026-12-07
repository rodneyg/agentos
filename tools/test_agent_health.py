#!/usr/bin/env python3
"""Tests for agent_health.py: alert dedupe, sanitization, status rules. Uses a temp queue and a stub slack_post."""
import json
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import agent_health as ah  # noqa: E402


def mkq():
    q = Path(tempfile.mkdtemp())
    (q / "tools").mkdir()
    (q / "state").mkdir()
    (q / "tools" / "slack_post.py").write_text(
        "import sys\nopen(%r,'a').write(' '.join(sys.argv[1:])+'\\n')\n" % str(q / "posts.txt"))
    return q


def doc(**status):
    return {"agents": [{"id": k, "name": k.title(), "status": v, "reasons": ["boom " + k]} for k, v in status.items()]}


def posts(q):
    p = q / "posts.txt"
    return p.read_text().splitlines() if p.exists() else []


def test_alert_dedupe():
    q = mkq()
    now = time.time()
    assert ah.alert_pass(q, doc(a="red", b="green"), now, False) == []          # first run seeds, no post
    assert posts(q) == []
    assert ah.alert_pass(q, doc(a="red", b="green"), now + 300, False) == []     # still red: no repeat
    assert ah.alert_pass(q, doc(a="red", b="red"), now + 600, False) == ["b"]    # b newly red: one post
    assert len(posts(q)) == 1 and "needs-rodney" in posts(q)[0]
    assert ah.alert_pass(q, doc(a="red", b="red"), now + 900, False) == []       # no spam
    ah.alert_pass(q, doc(a="red", b="green"), now + 1200, False)                  # b recovers
    assert ah.alert_pass(q, doc(a="red", b="red"), now + 1500, False) == []       # flap inside 60 min: suppressed
    ah.alert_pass(q, doc(a="red", b="green"), now + 1800, False)
    assert ah.alert_pass(q, doc(a="red", b="red"), now + 5000, False) == ["b"]   # after the gap: allowed
    print("alert dedupe ok")


def test_sanitize():
    assert "[email]" in ah.clean("mail me at rg@example.com now")
    assert "[phone]" in ah.clean("call 734-555-0199 please")
    assert ah.clean("T-994841232299592121795516480731") == "T-994841232299592121795516480731"
    assert "[redacted]" in ah.clean("token=abc123secret")
    assert "\u2014" not in ah.clean("a \u2014 b")
    assert ah.short_ref("T-994841232299592121795516480731.a2") == "T-...0731"
    print("sanitize ok")


def test_failure_rules():
    now = time.time()
    ag = ah.Agent("x", "X", "lane")
    ag.events = [(now - 600, "ok", "T-1", ""), (now - 60, "fail", "T-2", "RUN_FAILED")]
    ah.eval_events(ag, now, lambda a, e: False)
    assert any(f["level"] == "red" for f in ag.d["flags"])                        # failed last run, no success since
    ag = ah.Agent("x", "X", "lane")
    ag.events = [(now - 600, "fail", "T-1", "a"), (now - 300, "ok", "T-2", ""), (now - 100, "fail", "T-3", "b")]
    ah.eval_events(ag, now, lambda a, e: False)
    assert any("repeat" in f["text"] for f in ag.d["flags"])                      # 2 failures in 24 h
    ag = ah.Agent("x", "X", "lane")
    ag.events = [(now - 600, "fail", "T-1", "a"), (now - 300, "ok", "T-1", "")]
    ah.eval_events(ag, now, lambda a, e: e[2] == "T-1")
    assert not ag.d["flags"]                                                      # retried and passed: clean
    print("failure rules ok")


if __name__ == "__main__":
    test_alert_dedupe(); test_sanitize(); test_failure_rules(); print("ALL PASS")
