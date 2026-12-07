#!/usr/bin/env python3
"""t1151u readiness forecast: executable work only, per agent, from measured supply x historical
throughput x pass rate, capped by availability in the window. Includes a backtest against a past night.

Nov 22 lesson: the 9 agent-hour figure counted Codex lanes that were held and assumed discovery would
refill Instinct/Dots. Here Codex counts only when not held and only within the daily budget, and apply
lanes count only roles that exist now (no assumed refill unless discovery yield history supports it).

Usage: readiness_forecast.py [--window-start HH:MM] [--window-end HH:MM] [--backtest YYYY-MM-DD]
"""
import argparse, datetime as dt, json, re, sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
# Measured Nov 22 21:30 to Nov 23 06:00 (handoff RESULT.md + DONE replies).
THROUGHPUT = {  # minutes of agent time per unit, and share of units that end in a real outcome
    "instinct": {"min_per_unit": 6.0, "pass": 0.30},   # 36 roles handed, ~215 busy min, 11 submitted
    "dots": {"min_per_unit": 2.0, "pass": 0.10},       # 51 roles, ~100 busy min, about 5 confirmed
    "outreach": {"min_per_unit": 3.0, "pass": 1.0},    # 12 sends in 10 min; 3-min spacing
    "headless": {"min_per_unit": 25.0, "pass": 0.55},  # Codex ticket ~25 min, ~55% verify PASS (28 PASS / 58 scored)
}
REFILL_PER_HOUR = {"instinct": 0.0, "dots": 0.0}  # Nov 22 sweeps: 7 fresh roles in 9 runs; treat as zero


def forecast(supply: dict, window_min: float, availability: dict) -> dict:
    out, total = {}, 0.0
    for agent, units in supply.items():
        t = THROUGHPUT[agent]
        need = (units + REFILL_PER_HOUR.get(agent, 0) * window_min / 60) * t["min_per_unit"]
        busy = min(need, window_min * availability.get(agent, 1.0))
        out[agent] = {"units": units, "busy_h": round(busy / 60, 2), "outcomes": round(busy / t["min_per_unit"] * t["pass"], 1)}
        total += busy
    out["total_agent_h"] = round(total / 60, 2)
    out["economic_h"] = round(sum(out[a]["busy_h"] for a in ("instinct", "dots", "outreach") if a in out), 2)
    out["maintenance_h"] = out.get("headless", {}).get("busy_h", 0.0)
    return out


def current_supply(queue: Path, now=None, window_min=630) -> dict:
    home = queue.parent
    def last_sent(agent):
        rows = sorted(home.glob(f"T-*-handoff-{agent}-apply-*"), key=lambda p: p.stat().st_mtime)[-6:]
        n = 0
        for d in rows:
            try:
                m = re.search(r"Sent \w+ (\d+) applications", (d / "RESULT.md").read_text())
            except OSError:
                continue
            n = int(m.group(1)) if m else 0
        return n
    try:
        dots_rows = sum(1 for l in (queue / "handoffs" / "ashby-captcha.tsv").read_text().splitlines()[1:] if l.rstrip().endswith(("pending", "queued")))
    except OSError:
        dots_rows = 0
    try:
        import outreach_stager as o
        w = o.now_et(None)
        import outreach_cap
        room = max(0, outreach_cap.daily_cap(queue) - o.sent_today(queue, w))
        import inspect
        n = len(inspect.signature(o.candidates).parameters)
        leads = len(o.candidates(*(queue, home, w)[:n]))
    except Exception:
        room, leads = 25, 0
    try:
        import codex_quota
        # t1285u: no daily count or percentage pacing; Codex is out only on a real provider usage-limit/429.
        held = codex_quota.is_blocked(queue)[0]
    except Exception:
        held = True
    codex_ready = len([p for p in (queue / "ready").glob("T-*") if not re.search(r"handoff|outreach-send|missing-link", p.name)])
    if not outreach_open(now, window_min):
        room = 0  # t1287u: Thanksgiving forecast counted 149 sends in a night when outreach is closed until Mon
    return {"instinct": last_sent("instinct"), "dots": dots_rows + last_sent("dots"),
            "outreach": min(room, leads), "headless": 0 if held else codex_ready}


def outreach_open(now=None, window_min=630) -> bool:
    """True if any permitted send time falls inside the forecast window (holidays.next_send_time)."""
    try:
        import holidays
        now = now or dt.datetime.now(holidays.ET)
        return holidays.next_send_time(now) <= now + dt.timedelta(minutes=window_min)
    except Exception:  # noqa: BLE001
        return True


def actual(home: Path, day: str) -> dict:
    start = dt.datetime.fromisoformat(day + "T21:30").timestamp(); end = start + 8.5 * 3600
    res = {"instinct": 0, "dots": 0, "outreach": 0}
    for agent in ("instinct", "dots"):
        for d in home.glob(f"T-*-handoff-{agent}-apply-*"):
            try:
                if not (start <= d.stat().st_mtime <= end):
                    continue
                m = re.search(r"Sent \w+ (\d+) applications", (d / "RESULT.md").read_text())
            except OSError:
                continue
            res[agent] += int(m.group(1)) if m else 0
    for d in home.glob("T-*-ada-outreach-send-*"):
        try:
            if start <= d.stat().st_mtime <= end:
                res["outreach"] += len(re.findall(r"\b1a2[0-9a-f]{13}\b", (d / "RESULT.md").read_text().split("##")[0]))
        except OSError:
            pass
    hours = {a: round(n * THROUGHPUT[a]["min_per_unit"] / 60, 2) for a, n in res.items()}
    return {"units": res, "busy_h": hours, "total_agent_h": round(sum(hours.values()), 2)}


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--queue", default=str(Path.home() / "agent-queue"))
    ap.add_argument("--window-min", type=float, default=630)
    ap.add_argument("--backtest")
    a = ap.parse_args(argv); q = Path(a.queue)
    if a.backtest:
        # Supply as recorded at 21:30 in reports/overnight-readiness-1122.md: Instinct 40 roles, Dots 17, 25 sends, Codex held
        fc = forecast({"instinct": 40, "dots": 17, "outreach": 25, "headless": 0}, a.window_min, {})
        print(json.dumps({"backtest_day": a.backtest, "forecast": fc, "actual": actual(q.parent, a.backtest)}, indent=1))
        return 0
    sup = current_supply(q, window_min=a.window_min)
    print(json.dumps({"supply": sup, "forecast": forecast(sup, a.window_min, {"headless": 8})}, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
