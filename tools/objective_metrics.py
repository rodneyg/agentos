#!/usr/bin/env python3
"""Refresh only the metric fields of the Jobs and Launch Lead objectives from live inputs.

Sources (read only): funnels/inputs/jobs.csv + jobs.meta.json, funnels/inputs/stripe.json,
state/bets_scoreboard.json.
Targets: docs/shared-memory/objectives.json (ids jobs, launch-lead) and objectives/job-campaign.json.
Writes only metric_current, metric_change, metric_as_of, metric_checked_at, metric_values,
metric_baseline. Never touches binding_constraint, done_against_constraint or any other key.
A missing or unreadable source leaves that objective untouched (no invented numbers).
No launchd job is installed by this script; see the proposed plist in the task RESULT.md.
"""
from __future__ import annotations
import argparse, csv, datetime as dt, json, os, re, sys, tempfile
from pathlib import Path
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/Detroit")
Q = Path(os.environ.get("AGENT_QUEUE", Path.home() / "agent-queue"))
RECEIPT_RX = re.compile(r"\b1a[0-9a-f]{14}\b")
OWN_KEYS = ("metric_current", "metric_change", "metric_as_of", "metric_checked_at",
            "metric_values", "metric_baseline")


def _json(p: Path):
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _parse(ts):
    try:
        d = dt.datetime.fromisoformat(str(ts))
        return d if d.tzinfo else d.replace(tzinfo=ET)
    except (TypeError, ValueError):
        return None


def _fmt(d: dt.datetime) -> str:
    d = d.astimezone(ET)
    return f"{d:%b} {d.day} {d.hour % 12 or 12}:{d:%M} {'AM' if d.hour < 12 else 'PM'} ET"


def jobs_metric(q: Path):
    meta = _json(q / "funnels/inputs/jobs.meta.json")
    asof = _parse((meta or {}).get("as_of"))
    try:
        with (q / "funnels/inputs/jobs.csv").open(encoding="utf-8", errors="replace", newline="") as fh:
            rows = list(csv.DictReader(fh))
    except OSError:
        return None
    if not meta or not asof or not rows or not isinstance(meta.get("applications"), int):
        return None
    receipts = sum(1 for r in rows if RECEIPT_RX.search(r.get("Confirmation") or ""))
    vals = {"receipt_rows": receipts, "application_rows": meta["applications"]}
    text = (f"Jobs Sheet {_fmt(asof)}: {receipts} rows carry a Gmail receipt id; "
            f"{meta['applications']} application rows.")
    sb = _json(q / "state/bets_scoreboard.json") or {}
    ents = sb.get("entries") if isinstance(sb, dict) else None
    ent = {}
    if isinstance(ents, dict) and ents:
        k = sb.get("latest") if sb.get("latest") in ents else sorted(ents)[-1]
        ent = ents[k] if isinstance(ents[k], dict) else {}
    a = ent.get("apps_sent_receipted") or {}
    if isinstance(a.get("week_to_date"), int) and isinstance(a.get("target_week"), int):
        vals["week_receipted"] = a["week_to_date"]
        text += f" Scoreboard: {a['week_to_date']} of {a['target_week']} receipted applications this week."
    return text, vals, asof


def stripe_metric(q: Path):
    s = _json(q / "funnels/inputs/stripe.json")
    asof = _parse((s or {}).get("as_of"))
    accts = (s or {}).get("accounts")
    if not asof or not isinstance(accts, list) or not accts:
        return None
    need = ("checkout_sessions", "paid_sessions", "charges_amount_minor")
    if not all(isinstance(a.get(k), int) for a in accts for k in need):
        return None
    sess = sum(a["checkout_sessions"] for a in accts)
    paid = sum(a["paid_sessions"] for a in accts)
    minor = sum(a["charges_amount_minor"] for a in accts)
    vals = {"checkout_sessions": sess, "paid_sessions": paid, "collected_minor": minor}
    text = (f"${minor / 100:,.2f} collected from {paid} paid Stripe sessions since {s.get('window_start', 'window start')} "
            f"({sess} checkout sessions opened; live Stripe read {_fmt(asof)}).")
    return text, vals, asof


def _change(vals: dict, base: dict | None, base_asof: str | None) -> str:
    if not base or not base_asof:
        return ""
    bits = []
    for k, label in (("receipt_rows", "receipt rows"), ("application_rows", "application rows"),
                     ("week_receipted", "receipted this week"), ("paid_sessions", "paid sessions"),
                     ("checkout_sessions", "checkout sessions")):
        if isinstance(vals.get(k), int) and isinstance(base.get(k), int):
            bits.append(f"{vals[k] - base[k]:+d} {label}")
    if isinstance(vals.get("collected_minor"), int) and isinstance(base.get("collected_minor"), int):
        bits.append(f"{(vals['collected_minor'] - base['collected_minor']) / 100:+,.2f} USD collected")
    return (f"{', '.join(bits)} since {base_asof}") if bits else ""


def apply_metric(obj: dict, metric, now: dt.datetime) -> bool:
    """Set metric fields on obj in place. Returns True if obj changed."""
    if not metric:
        return False
    text, vals, asof = metric
    before = {k: obj.get(k) for k in OWN_KEYS}
    prev_vals, prev_asof = obj.get("metric_values"), _parse(obj.get("metric_as_of"))
    base = obj.get("metric_baseline") if isinstance(obj.get("metric_baseline"), dict) else None
    # Roll the baseline once per ET day: yesterday's last known values become today's baseline.
    if prev_vals and prev_asof and prev_asof.astimezone(ET).date() < asof.astimezone(ET).date():
        if not base or _parse(base.get("as_of")) is None or \
                _parse(base["as_of"]).astimezone(ET).date() < asof.astimezone(ET).date():
            base = {"as_of": _fmt(prev_asof), "values": prev_vals}
    obj["metric_current"] = text
    obj["metric_as_of"] = asof.astimezone(ET).isoformat(timespec="seconds")
    obj["metric_checked_at"] = now.astimezone(ET).isoformat(timespec="seconds")
    obj["metric_values"] = vals
    if base:
        obj["metric_baseline"] = base
        ch = _change(vals, base.get("values"), base.get("as_of"))
        if ch:
            obj["metric_change"] = ch
        else:
            obj.pop("metric_change", None)
    else:
        obj.pop("metric_change", None)
    return before != {k: obj.get(k) for k in OWN_KEYS}


def _atomic_write(p: Path, data) -> None:
    fd, tmp = tempfile.mkstemp(dir=str(p.parent), prefix=p.name + ".", suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2, ensure_ascii=False, sort_keys=p.name == "job-campaign.json")
        fh.write("\n")
    os.replace(tmp, p)


def run(q: Path = Q, now: dt.datetime | None = None, dry: bool = False) -> dict:
    now = now or dt.datetime.now(ET)
    jm, sm = jobs_metric(q), stripe_metric(q)
    report = {"jobs": bool(jm), "launch-lead": bool(sm), "written": []}
    objs_p = q / "docs/shared-memory/objectives.json"
    data = _json(objs_p)
    if isinstance(data, dict):
        changed = False
        for o in data.get("objectives") or []:
            if isinstance(o, dict) and o.get("id") == "jobs":
                changed |= apply_metric(o, jm, now)
            elif isinstance(o, dict) and o.get("id") == "launch-lead":
                changed |= apply_metric(o, sm, now)
        if changed and not dry:
            _atomic_write(objs_p, data); report["written"].append(str(objs_p))
    jc_p = q / "objectives/job-campaign.json"
    jc = _json(jc_p)
    if isinstance(jc, dict) and apply_metric(jc, jm, now) and not dry:
        _atomic_write(jc_p, jc); report["written"].append(str(jc_p))
    return report


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--queue", default=str(Q))
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)
    print(json.dumps(run(Path(a.queue), dry=a.dry_run)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
