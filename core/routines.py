"""Interval routines declared by the pack. tick() creates a ticket for each routine that is due.

pack.json: "routines": [{"name": "daily-digest", "every_minutes": 1440, "template": "github-digest"}]
State: <state_dir>/routines.json (last run per routine).
"""
from __future__ import annotations

import datetime as dt

from . import util
from .ticketqueue import TicketQueue


def new_from_template(cfg, pack, template: str, **overrides) -> dict:
    tpl = dict(pack.templates.get(template) or {})
    if not tpl:
        raise KeyError("pack %s has no template %r" % (pack.name, template))
    tpl.update({k: v for k, v in overrides.items() if v is not None})
    meta = {k: (v.replace("{pack_dir}", str(pack.path)) if isinstance(v, str) else v)
            for k, v in (tpl.get("meta") or {}).items()}
    return TicketQueue(cfg.state_dir).create(
        title=tpl.get("title", template), kind=template, lane=tpl.get("lane", "default"),
        prompt=tpl.get("prompt", ""), playbook=tpl.get("playbook", ""), meta=meta)


def tick(cfg, pack, now: dt.datetime | None = None) -> list[dict]:
    now = now or util.now()
    path = cfg.state_dir / "routines.json"
    created = []
    with util.locked(path):
        last = util.read_json(path, default={}) or {}
        for r in pack.routines:
            name = r["name"]
            prev = last.get(name)
            due = prev is None or now >= util.parse_iso(prev) + dt.timedelta(minutes=int(r.get("every_minutes", 1440)))
            if due:
                created.append(new_from_template(cfg, pack, r["template"]))
                last[name] = util.iso(now)
        util.write_json(path, last)
    return created
