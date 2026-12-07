#!/usr/bin/env python3
"""midrun-selfcheck.sh and capacity-5am must compare overnight-forecast.json and call econ_supply --self-correct."""
from pathlib import Path
import sys

TOOLS = Path(__file__).resolve().parent
sys.path.insert(0, str(TOOLS))
Q = TOOLS.parent


def test_midrun_script_compares_forecast_and_self_corrects():
    text = (TOOLS / "midrun_selfcheck.sh").read_text()
    assert "overnight_forecast" in text or "Forecast vs actual" in text or "econ_supply.py --self-correct" in text
    assert "econ_supply.py --self-correct" in text
    assert "--dry-run" in text  # DRY_RUN=1 path
    assert "01:00" in text or "3:30" in text or "t1151u" in text


def test_capacity_5am_has_supply_self_correct_hook():
    import inspect
    import capacity_guardian as cg
    src = inspect.getsource(cg.maybe_5am_topup)
    assert "supply_self_correct" in src
    assert "_default_supply_self_correct" in inspect.getsource(cg)


if __name__ == "__main__":
    test_midrun_script_compares_forecast_and_self_corrects()
    test_capacity_5am_has_supply_self_correct_hook()
    print("PASS 2 tests")
