#!/usr/bin/env python3
"""Zero-AI daily check for paid Stripe charges on the Inbox Fix and n8n offers.

Looks only at the two live payment links from the Nov 20, 2026 revenue test.
Does not print secrets. Reads STRIPE_API_KEY or STRIPE_SECRET_KEY if present.

Kill rule: if at least one public placement has been recorded, the kill date is
5 days later at 5:00 PM America/Detroit. 0 paid charges by that time means KILL.
If placement has not been recorded yet, do not kill; keep checking.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/Detroit")
QUEUE = Path(os.environ.get("AGENT_QUEUE", str(Path.home() / "agent-queue")))
STATE_DIR = QUEUE / "revenue" / "offer-receipts-1120"
STATE_PATH = STATE_DIR / "state.json"
LOG_DIR = STATE_DIR / "logs"

LINKS = (
    {
        "name": "Inbox Fix",
        "experiment": "inbox-fix-1120",
        "plink": "plink_1UdzdRHt9IYnE5Io3NkVFsTX",
        "url": "https://buy.stripe.com/3cI9ATcAugNU2nc4ik0gw09",
        "amount": 14900,
    },
    {
        "name": "One n8n workflow",
        "experiment": "n8n-workflow-1120",
        "plink": "plink_1UdzdUHt9IYnE5IotPOncUKZ",
        "url": "https://buy.stripe.com/8x2eVddEycxEaTIeWY0gw0a",
        "amount": 29900,
    },
)


def now_et(ts: datetime | None = None) -> datetime:
    if ts is None:
        return datetime.now(ET)
    if ts.tzinfo is None:
        return ts.replace(tzinfo=ET)
    return ts.astimezone(ET)


def parse_et(text: str) -> datetime:
    text = text.strip().replace(" ET", "")
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(text, fmt).replace(tzinfo=ET)
        except ValueError:
            continue
    raise ValueError(f"could not parse ET timestamp: {text}")


def stamp(ts: datetime) -> str:
    ts = now_et(ts)
    return ts.strftime("%Y-%m-%d %H:%M:%S ET")


def kill_at_from_placement(placement: datetime) -> datetime:
    day = now_et(placement).date() + timedelta(days=5)
    return datetime(day.year, day.month, day.day, 17, 0, 0, tzinfo=ET)


def default_state() -> dict:
    return {
        "placement_at": None,
        "kill_at": None,
        "placement_urls": [],
        "verdict": "PENDING",
        "last_check_at": None,
        "paid_total": 0,
        "by_link": {},
    }


def load_state(path: Path = STATE_PATH) -> dict:
    if not path.exists():
        return default_state()
    data = json.loads(path.read_text())
    base = default_state()
    base.update(data)
    return base


def save_state(state: dict, path: Path = STATE_PATH) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2, sort_keys=True) + "\n")
    tmp.replace(path)


def record_placement(state: dict, when: datetime, urls: list[str]) -> dict:
    """Append placement URLs. Never reset an existing kill clock.

    Later Fiverr (or other) URLs can be added after the first r/forhire
    placement without changing placement_at or kill_at.
    """
    if not state.get("placement_at"):
        state["placement_at"] = stamp(when)
    if not state.get("kill_at"):
        placed = parse_et(state["placement_at"]) if state.get("placement_at") else when
        state["kill_at"] = stamp(kill_at_from_placement(placed))
    existing = list(state.get("placement_urls") or [])
    for url in urls:
        if url and url not in existing:
            existing.append(url)
    state["placement_urls"] = existing
    return state


def stripe_key() -> str:
    return (os.environ.get("STRIPE_API_KEY") or os.environ.get("STRIPE_SECRET_KEY") or "").strip()


def list_paid_sessions(
    api_key: str,
    plink: str,
    fetch: Callable[..., object] | None = None,
) -> list[dict]:
    """Return paid Checkout Sessions for one payment link."""
    opener = fetch or _fetch
    paid: list[dict] = []
    starting_after = None
    for _ in range(20):
        query = {"payment_link": plink, "limit": 100}
        if starting_after:
            query["starting_after"] = starting_after
        payload = opener(
            "https://api.stripe.com/v1/checkout/sessions?" + urlencode(query),
            api_key,
        )
        items = payload.get("data") or []
        for item in items:
            if item.get("payment_status") == "paid":
                paid.append(item)
        if not payload.get("has_more") or not items:
            break
        starting_after = items[-1].get("id")
        if not starting_after:
            break
    return paid


def _fetch(url: str, api_key: str) -> dict:
    request = Request(
        url,
        headers={"Authorization": f"Bearer {api_key}", "Accept": "application/json"},
        method="GET",
    )
    try:
        with urlopen(request, timeout=20) as response:
            return json.loads(response.read().decode("utf-8"))
    except HTTPError as error:
        raise RuntimeError(f"Stripe HTTP {error.code}") from error
    except URLError as error:
        raise RuntimeError(f"Stripe connection failed: {error.reason}") from error


def summarize_paid(sessions: list[dict], expected_amount: int) -> dict:
    total = 0
    amounts = []
    ids = []
    for item in sessions:
        amount = item.get("amount_total")
        if amount is None:
            continue
        total += int(amount)
        amounts.append(int(amount))
        sid = item.get("id")
        if sid:
            ids.append(sid)
    return {
        "paid_count": len(sessions),
        "amount_total": total,
        "expected_amount": expected_amount,
        "session_ids": ids,
        "amounts": amounts,
    }


def exposure_for_plinks(queue: Path, plinks: list[str], state: dict | None = None) -> dict | None:
    """Count non-self-test checkout sessions (via checkout_classify) + recorded visits/clicks."""
    st_exp = (state or {}).get("exposure") if isinstance((state or {}).get("exposure"), dict) else None
    sessions_path = Path(queue) / "funnels" / "inputs" / "checkout-sessions.json"
    possible_real = int((st_exp or {}).get("possible_real") or 0)
    self_generated = int((st_exp or {}).get("self_generated") or 0)
    visits = int((st_exp or {}).get("visits") or 0)
    has_data = st_exp is not None
    if sessions_path.is_file():
        try:
            import checkout_classify as cc
            raw = json.loads(sessions_path.read_text(encoding="utf-8"))
            rows = raw if isinstance(raw, list) else raw.get("sessions") or raw.get("data") or []
            filtered = [r for r in rows if not plinks or (r.get("payment_link") in set(plinks))]
            classified = cc.classify_sessions(filtered)
            possible_real = max(possible_real, sum(1 for r in classified if r.get("classification") == "possible_real"))
            self_generated = max(self_generated, sum(1 for r in classified if r.get("classification") == "self_generated"))
            has_data = True
        except Exception:  # noqa: BLE001
            pass
    if not has_data:
        return None
    return {"possible_real": possible_real, "self_generated": self_generated, "visits": visits}


def verdict_for(state: dict, paid_total: int, when: datetime, exposure: dict | None = None) -> str:
    if paid_total > 0:
        return "PASS"
    if state.get("verdict") == "KILL":
        return "KILL"
    kill_raw = state.get("kill_at")
    if not state.get("placement_at") or not kill_raw:
        return "WAITING_PLACEMENT"
    kill = parse_et(kill_raw)
    if when >= kill and paid_total == 0:
        if exposure is not None and int(exposure.get("possible_real") or 0) == 0 and int(exposure.get("visits") or 0) == 0:
            return "INSUFFICIENT_EXPOSURE"
        return "KILL"
    return "PENDING"


def check(state: dict, when: datetime, fetch: Callable[..., object] | None = None, queue: Path | None = None) -> dict:
    key = stripe_key()
    by_link = {}
    paid_total = 0
    source = "stripe"
    error = None
    if not key:
        source = "none"
        error = "STRIPE_API_KEY and STRIPE_SECRET_KEY are unset; paid count is unconfirmed"
    else:
        try:
            for link in LINKS:
                sessions = list_paid_sessions(key, link["plink"], fetch=fetch)
                summary = summarize_paid(sessions, link["amount"])
                by_link[link["experiment"]] = {"name": link["name"], "plink": link["plink"], **summary}
                paid_total += summary["paid_count"]
        except Exception as exc:  # noqa: BLE001
            source = "error"
            error = str(exc)
            paid_total = int(state.get("paid_total") or 0)
            by_link = state.get("by_link") or {}

    exposure = exposure_for_plinks(queue or QUEUE, [l["plink"] for l in LINKS], state)
    verdict = verdict_for(state, paid_total if source == "stripe" else int(state.get("paid_total") or 0), when, exposure=exposure)
    if exposure is not None:
        state["exposure_checked"] = exposure
    if source != "stripe":
        # Do not flip to KILL or PASS without a confirmed Stripe read.
        if verdict in {"KILL", "PASS"}:
            verdict = "UNCONFIRMED"
        elif not state.get("placement_at"):
            verdict = "WAITING_PLACEMENT"
        else:
            verdict = "UNCONFIRMED"

    state["last_check_at"] = stamp(when)
    if source == "stripe":
        state["paid_total"] = paid_total
        state["by_link"] = by_link
        state["verdict"] = verdict
    else:
        state["verdict"] = verdict
    state["source"] = source
    if error:
        state["error"] = error
    else:
        state.pop("error", None)
    return state


def write_log(state: dict, when: datetime, path: Path | None = None) -> Path:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    path = path or (LOG_DIR / f"{now_et(when).strftime('%Y-%m-%d')}.md")
    lines = [
        f"# Offer receipt check, {stamp(when)}",
        "",
        f"- Verdict: {state.get('verdict')}",
        f"- Source: {state.get('source')}",
        f"- Paid sessions: {state.get('paid_total')}",
        f"- Placement at: {state.get('placement_at') or 'not recorded'}",
        f"- Kill at: {state.get('kill_at') or 'not set (waiting on first live placement)'}",
    ]
    if state.get("placement_urls"):
        lines.append("- Placement URLs: " + ", ".join(state["placement_urls"]))
    if state.get("error"):
        lines.append(f"- Error: {state['error']}")
    lines.append("")
    for link in LINKS:
        info = (state.get("by_link") or {}).get(link["experiment"]) or {}
        lines.append(
            f"- {link['name']}: paid={info.get('paid_count', 'n/a')} "
            f"amount={info.get('amount_total', 'n/a')} plink={link['plink']}"
        )
    lines.append("")
    path.write_text("\n".join(lines) + "\n")
    return path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--record-placement", metavar="WHEN", help="ET timestamp of the first live placement")
    parser.add_argument("--url", action="append", default=[], help="Live Fiverr or r/forhire URL (repeatable)")
    parser.add_argument("--state", type=Path, default=STATE_PATH)
    parser.add_argument("--now", help="Override current ET time (tests)")
    args = parser.parse_args(argv)

    when = parse_et(args.now) if args.now else now_et()
    state_path = args.state
    state = load_state(state_path)
    if args.record_placement:
        record_placement(state, parse_et(args.record_placement), args.url)
        save_state(state, state_path)
    state = check(state, when)
    save_state(state, state_path)
    log_path = write_log(state, when)
    print(
        f"{stamp(when)} verdict={state.get('verdict')} paid={state.get('paid_total')} "
        f"placement={state.get('placement_at') or 'none'} kill={state.get('kill_at') or 'unset'} "
        f"source={state.get('source')} log={log_path.name}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
