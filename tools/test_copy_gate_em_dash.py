"""copy_gate hard-fails Unicode U+2014 (em dash) in outgoing copy (Rodney, Dec 3 2026)."""
from pathlib import Path
import subprocess
import sys
import tempfile
sys.path.insert(0, str(Path(__file__).resolve().parent))
import copy_gate as cg

EM = "\u2014"
EN = "\u2013"
TOOLS = Path(__file__).resolve().parent

def _item(subject="Quick question - Alex", body=None):
    if body is None:
        body = (
            "Hi Alex,\n\nI wanted to ask about the role. Are you free Friday?\n\n"
            "Thanks,\nRodney\n"
        )
    return {
        "to": "alex@example.com",
        "subject": subject,
        "body": body,
        "mode": "reply",
        "company": "Example",
        "recipient": {"name": "Alex Example"},
    }


def test_em_dash_in_body_is_hard_fail():
    res = cg.evaluate(_item(body="Hi Alex,\n\nThis is great" + EM + "let us talk Friday.\n"))
    assert "em or en dash in copy" in res["hard_fails"], res
    assert res["passed"] is False, res


def test_em_dash_in_subject_is_hard_fail():
    res = cg.evaluate(_item(subject="Quick question " + EM + " Alex"))
    assert "em or en dash in copy" in res["hard_fails"], res
    assert res["passed"] is False, res


def test_plain_hyphen_is_not_em_dash_fail():
    res = cg.evaluate(_item())
    assert "em or en dash in copy" not in res["hard_fails"], res
    assert not any("em dash (U+2014)" in h for h in res["hard_fails"]), res


def test_ai_spam_check_hard_fails_em_dash():
    body = "Hi Alex,\n\nThis is great" + EM + "let us talk Friday.\n"
    res = cg.ai_spam_check("Quick question - Alex", body, {"company": "Example"}, "reply")
    assert any("em dash (U+2014)" in h for h in res["hard"]), res
    assert "em or en dash" not in res["soft"], res


def test_ai_spam_check_en_dash_is_not_the_em_dash_hard_fail():
    body = "Hi Alex,\n\nThis is great" + EN + "let us talk Friday.\n"
    res = cg.ai_spam_check("Quick question - Alex", body, {"company": "Example"}, "reply")
    assert not any("em dash (U+2014)" in h for h in res["hard"]), res
    assert "em or en dash" in res["soft"], res


def test_spam_cli_exits_16_on_em_dash():
    with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False, encoding="utf-8") as f:
        f.write("Hi Alex,\n\nThis is great" + EM + "let us talk Friday.\n")
        path = f.name
    proc = subprocess.run(
        [sys.executable, str(TOOLS / "copy_gate.py"), "spam",
         "--subject", "Quick question - Alex", "--body-file", path, "--mode", "reply"],
        capture_output=True, text=True,
    )
    assert proc.returncode == 16, (proc.returncode, proc.stdout, proc.stderr)
    assert "em dash (U+2014)" in (proc.stdout + proc.stderr), (proc.stdout, proc.stderr)


if __name__ == "__main__":
    test_em_dash_in_body_is_hard_fail()
    test_em_dash_in_subject_is_hard_fail()
    test_plain_hyphen_is_not_em_dash_fail()
    test_ai_spam_check_hard_fails_em_dash()
    test_ai_spam_check_en_dash_is_not_the_em_dash_hard_fail()
    test_spam_cli_exits_16_on_em_dash()
    print("ok")
