#!/usr/bin/env python3
"""Real travel-time lookup so no agent guesses a drive again (Rodney, Dec 4 2026, comms coverage audit).

Why: the hit/miss log recorded a drive-time miss on Dec 4 (guessed 20 to 25 min Birmingham to Example City,
actual about 30 min for 18.6 mi). scheduling.py also used a flat 15 minute "travel" buffer. This tool asks Apple Maps
on the Mini (MapKit via tools/travel/mk_eta, traffic aware, no API key, nothing leaves the Mini except the place
query Apple Maps would see on any iPhone) and returns a PLANNING time: the raw drive plus parking and walking margin.

  travel_time.py "origin" "destination" [--depart ISO] [--json]

Failure is loud, never a silent guess: ok=false, plan_minutes=null, a Google Maps link to verify by eye, and the
assumption that the caller must flag. Callers that need a number anyway use FALLBACK_UNVERIFIED_MIN and say it is
unverified. Origin that is "home" or empty is the city only (Example City, MI): an assumption to flag, because
Rodney's real start point may be a venue, the gym, or a stop that the calendar does not show.
Results are cached 6 h per origin, destination and weekday-hour bucket (state/travel-cache.json) and every lookup
is appended to state/travel-lookups.jsonl so estimates can be scored against reality with hitmiss_log.py.
"""
from __future__ import annotations

import argparse, datetime as dt, json, math, os, subprocess, sys, time, urllib.parse
from pathlib import Path

HERE = Path(__file__).resolve().parent
Q = Path(os.environ.get("AQ_ROOT", HERE.parent))
BIN = HERE / "travel" / "mk_eta"
SRC = HERE / "travel" / "mk_eta.swift"
HOME_CITY = "Example City, MI"
FALLBACK_UNVERIFIED_MIN = 45
CACHE_TTL_S = 6 * 3600
MARGIN_MIN = 5            # parking, walking in, parking lot variance
MARGIN_FRAC = 0.15
ROUND_TO = 5


def _norm(s: str) -> str:
    return " ".join((s or "").lower().replace(",", " ").split())


def maps_url(origin: str, dest: str) -> str:
    return "https://www.google.com/maps/dir/?api=1&travelmode=driving&origin=%s&destination=%s" % (
        urllib.parse.quote(origin or HOME_CITY), urllib.parse.quote(dest))


def plan_minutes_from_raw(raw: float) -> int:
    pad = max(MARGIN_MIN, math.ceil(raw * MARGIN_FRAC))
    return int(math.ceil((raw + pad) / ROUND_TO) * ROUND_TO)


def _ensure_bin() -> bool:
    if BIN.exists() and os.access(BIN, os.X_OK):
        return True
    if not SRC.exists():
        return False
    try:
        subprocess.run(["swiftc", "-O", str(SRC), "-o", str(BIN)], capture_output=True, timeout=120, check=True)
        return True
    except Exception:  # noqa: BLE001
        return False


def _bucket(depart: dt.datetime | None) -> str:
    d = depart or dt.datetime.now()
    return f"{d.weekday()}-{d.hour}"


def _cache_path(queue) -> Path:
    return Path(queue or Q) / "state" / "travel-cache.json"


def _load_cache(queue) -> dict:
    try:
        return json.loads(_cache_path(queue).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _save_cache(queue, cache: dict) -> None:
    p = _cache_path(queue)
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(cache), encoding="utf-8")
        tmp.replace(p)
    except OSError:
        pass


def _log(queue, rec: dict) -> None:
    try:
        p = Path(queue or Q) / "state" / "travel-lookups.jsonl"
        p.parent.mkdir(parents=True, exist_ok=True)
        with p.open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec) + "\n")
    except OSError:
        pass


def lookup(origin: str, dest: str, depart: dt.datetime | None = None, queue=None, runner=None, use_cache: bool = True) -> dict:
    """Return {ok, plan_minutes, raw_minutes, miles, source, maps_url, assumptions[]}. Never raises, never guesses."""
    assumptions = []
    o = (origin or "").strip()
    if not o or o.lower() in {"home", "house"}:
        o = HOME_CITY
        assumptions.append("origin assumed to be home (%s): Rodney may be starting from a venue or stop the calendar does not show" % HOME_CITY)
    if not (dest or "").strip():
        return {"ok": False, "plan_minutes": None, "error": "no destination", "assumptions": assumptions, "maps_url": ""}
    key = _norm(o) + "|" + _norm(dest) + "|" + _bucket(depart)
    cache = _load_cache(queue) if use_cache else {}
    hit = cache.get(key)
    if hit and time.time() - hit.get("at", 0) < CACHE_TTL_S:
        return dict(hit["res"], cached=True, assumptions=assumptions + hit["res"].get("assumptions", []))
    run = runner or _run_mk
    res = run(o, dest, depart)
    out = {"maps_url": maps_url(o, dest), "assumptions": assumptions}
    if res.get("ok"):
        raw = float(res["minutes"])
        out.update(ok=True, raw_minutes=int(raw), plan_minutes=plan_minutes_from_raw(raw), miles=res.get("miles"),
                   source=res.get("source", "apple-mapkit"), traffic_aware=bool(res.get("traffic_aware")))
        if use_cache:
            cache[key] = {"at": time.time(), "res": {k: v for k, v in out.items() if k != "assumptions"}}
            _save_cache(queue, cache)
    else:
        out.update(ok=False, plan_minutes=None, error=res.get("error", "lookup failed"),
                   note="do not guess a drive time: open maps_url, or flag the number as unverified")
    _log(queue, {"ts": dt.datetime.now().isoformat(timespec="seconds"), "origin": o, "dest": dest,
                 "ok": out["ok"], "raw": out.get("raw_minutes"), "plan": out.get("plan_minutes"), "miles": out.get("miles")})
    return out


def _run_mk(o: str, d: str, depart) -> dict:
    if not _ensure_bin():
        return {"ok": False, "error": "mk_eta binary unavailable"}
    cmd = [str(BIN), o, d] + ([str(int(depart.timestamp()))] if depart else [])
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
        for line in reversed((r.stdout or "").strip().splitlines()):
            if line.startswith("{"):
                return json.loads(line)
        return {"ok": False, "error": "no output: " + (r.stderr or "")[-120:]}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": type(exc).__name__}


def plan_minutes(origin: str, dest: str, depart=None, queue=None):
    """Convenience for scheduling.py: planning minutes or None when the lookup failed."""
    return lookup(origin, dest, depart, queue).get("plan_minutes")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("origin"); ap.add_argument("dest")
    ap.add_argument("--depart"); ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    dep = dt.datetime.fromisoformat(a.depart) if a.depart else None
    r = lookup(a.origin, a.dest, dep)
    print(json.dumps(r) if a.json else
          ("PLAN %s min (raw %s, %s mi, %s)%s" % (r["plan_minutes"], r["raw_minutes"], r["miles"], r["source"], "".join("\nASSUMPTION: " + x for x in r["assumptions"]))
           if r["ok"] else "LOOKUP FAILED (%s). Do not guess. Verify: %s" % (r.get("error"), r.get("maps_url"))))
    return 0 if r["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
