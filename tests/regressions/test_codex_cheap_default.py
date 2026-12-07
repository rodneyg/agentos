"""t1446u (Nov 26 2026): Codex queue jobs must default to the cheaper model.

Rodney: "with codex, use the cheaper model. it doesn't need high intelligence
for most task. that should be a rule." Default dispatch (a ticket with no
MODEL / EFFORT / MODEL_TIER) therefore picks gpt-6-luna at low reasoning
effort. Only an explicit model_tier: high (or MODEL=gpt-6.2-astra) uses the
stronger model. The former implicit default (MODEL=gpt-6.2-sol, EFFORT=medium)
is remapped to the cheap default so already-queued tickets follow the rule.
"""
import os
import tempfile
import unittest
from pathlib import Path
import sys

AQ = Path(os.environ.get("AQ_ROOT") or Path.home() / "agent-queue")
sys.path.insert(0, str(AQ / "tools"))
import codex_model as cm  # noqa: E402


def _ticket(tmp, **files):
    folder = Path(tmp) / "T-1446-sample"
    folder.mkdir(parents=True, exist_ok=True)
    for name, text in files.items():
        (folder / name).write_text(text, encoding="utf-8")
    return folder


class CheapDefault(unittest.TestCase):
    def test_default_dispatch_picks_cheap_model(self):
        # What dispatch launches for ordinary work: a ticket with no model files.
        with tempfile.TemporaryDirectory() as tmp:
            folder = _ticket(tmp, **{"TASK.md": "# T-1446 sample\nBoard row: T-1446\nDo the work.\n"})
            got = cm.resolve(folder)
        self.assertEqual(got["model"], "gpt-6-luna")
        self.assertEqual(got["effort"], "low")
        self.assertEqual(got["tier"], "default")
        self.assertEqual(got["source"], "default")

    def test_legacy_sol_medium_remaps_to_cheap(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = _ticket(tmp, MODEL="gpt-6.2-sol\n", EFFORT="medium\n")
            got = cm.resolve(folder)
        self.assertEqual(got["model"], "gpt-6-luna")
        self.assertEqual(got["effort"], "low")
        self.assertEqual(got["tier"], "default")

    def test_model_tier_file_high(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = _ticket(tmp, MODEL_TIER="high\n")
            got = cm.resolve(folder)
        self.assertEqual(got["model"], "gpt-6.2-astra")
        self.assertEqual(got["effort"], "medium")
        self.assertEqual(got["tier"], "high")
        self.assertEqual(got["source"], "model_tier")

    def test_task_md_model_tier_high(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = _ticket(
                tmp,
                **{"TASK.md": "# Hard debug\n\nmodel_tier: high\n\nInvestigate the architecture.\n"},
            )
            got = cm.resolve(folder)
        self.assertEqual(got["model"], "gpt-6.2-astra")
        self.assertEqual(got["effort"], "medium")
        self.assertEqual(got["tier"], "high")

    def test_high_tier_wins_over_legacy_sol(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = _ticket(tmp, MODEL="gpt-6.2-sol\n", MODEL_TIER="high\n")
            got = cm.resolve(folder)
        self.assertEqual(got["model"], "gpt-6.2-astra")
        self.assertEqual(got["tier"], "high")

    def test_explicit_astra_and_terra_honored(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            astra = _ticket(base / "a", MODEL="gpt-6.2-astra\n")
            got = cm.resolve(astra)
            self.assertEqual(got["model"], "gpt-6.2-astra")
            self.assertEqual(got["tier"], "high")
            terra = _ticket(base / "t", MODEL="gpt-6.1-terra\n")
            got = cm.resolve(terra)
            self.assertEqual(got["model"], "gpt-6.1-terra")
            self.assertEqual(got["tier"], "default")

    def test_explicit_high_effort_honored_on_cheap_tier(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = _ticket(tmp, EFFORT="high\n")
            got = cm.resolve(folder)
        self.assertEqual(got["model"], "gpt-6-luna")
        self.assertEqual(got["effort"], "high")
        self.assertEqual(got["tier"], "default")

    def test_invalid_model_falls_back_to_cheap(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = _ticket(tmp, MODEL="gpt-not-a-real-model\n", EFFORT="turbo\n")
            got = cm.resolve(folder)
        self.assertEqual(got["model"], "gpt-6-luna")
        self.assertEqual(got["effort"], "low")

    def test_print_shell_is_eval_safe(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = _ticket(tmp)
            text = cm.print_shell(folder)
        self.assertEqual(text, "ROUTE_MODEL=gpt-6-luna\nROUTE_EFFORT=low\n")

    def test_runners_wire_the_resolver(self):
        # Default dispatch starts these runners; they must pass the cheap model.
        for rel in ("headless.sh", "screen.sh", "browser.sh", "tools/cloud_run.py"):
            text = (AQ / rel).read_text(encoding="utf-8")
            self.assertIn("codex_model.py", text, f"{rel} must call tools/codex_model.py")
            self.assertIn("ROUTE_MODEL", text, f"{rel} must apply the resolved model")


def run():
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(CheapDefault)
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    raise SystemExit(run())
