"""AgentOS command line. Run as ./agentos <command> or python3 -m core <command>."""
from __future__ import annotations

import argparse
import getpass
import json
import shutil
import sys

from . import config, dispatch, export, orchestrator, routines
from .approvals import ApprovalError, ApprovalLedger
from .breaker import Breaker
from .lanes import resource_hold, swap_used_mb
from .pack import load_pack
from .ticketqueue import TicketQueue


def _ctx():
    cfg = config.load()
    return cfg, load_pack(cfg.pack_dir)


def cmd_init(a):
    cfg = config.load()
    p = cfg.root / "agentos.json"
    if p.exists() and not a.force:
        print("agentos.json already exists (use --force to overwrite)")
    else:
        data = {"pack": a.pack, "runner": a.runner, "state_dir": ".agentos",
                "resource_hold": {"pressure_hold_level": 2, "max_load": 12, "min_free_disk_gb": 50,
                                  "max_running_total": 4},
                "orchestrators": orchestrator.DEFAULT_REGISTRY, "active_orchestrator": "human"}
        p.write_text(json.dumps(data, indent=2) + "\n")
        print("wrote %s (pack=%s, runner=%s)" % (p, a.pack, a.runner))
    return cmd_doctor(a)


def cmd_doctor(a):
    cfg, pack = _ctx()
    print("root:   %s" % cfg.root)
    print("pack:   %s (%s)" % (pack.name, pack.path))
    print("state:  %s" % cfg.state_dir)
    print("runner: %s" % cfg.runner)
    from .runners import find_binary
    for c in ("codex", "claude", "gh"):
        print("  %-7s %s" % (c, find_binary(c) or "not found"))
    from .lanes import free_disk_gb, load_average, pressure_level
    sw = swap_used_mb()
    print("pressure: %s (1 normal, 2 warn, 4 critical)" % pressure_level())
    la = load_average()
    print("load:   %s" % ("unknown" if la is None else "%.1f" % la))
    fd = free_disk_gb()
    print("disk:   %s" % ("unknown" if fd is None else "%.0f GB free" % fd))
    print("swap:   %s (hint only)" % ("unknown" if sw is None else "%.0f MB" % sw))
    print("hold:   %s" % (resource_hold(cfg.raw.get("resource_hold", {})) or "none"))
    return 0


def cmd_new(a):
    cfg, pack = _ctx()
    if a.template:
        t = routines.new_from_template(cfg, pack, a.template, title=a.title, lane=a.lane)
    else:
        if not a.title:
            print("give --template or a title", file=sys.stderr)
            return 2
        t = TicketQueue(cfg.state_dir).create(a.title, lane=a.lane or "default", prompt=a.prompt or "",
                                              playbook=a.playbook or "")
    print(t["id"])
    return 0


def cmd_run(a):
    cfg, pack = _ctx()
    n = 0
    while True:
        r = dispatch.run_once(cfg, pack)
        print(json.dumps({k: v for k, v in r.items() if k != "runner_info"}, sort_keys=True))
        n += 1
        if r["action"] != "ran" or a.once or (a.max and n >= a.max):
            return 0 if r["action"] in ("ran", "idle") else 1


def cmd_status(a):
    cfg, pack = _ctx()
    s = orchestrator.snapshot(cfg, pack)
    if a.json:
        print(json.dumps(s, indent=2))
    else:
        print(orchestrator.render(s))
    return 0


def cmd_show(a):
    cfg, _ = _ctx()
    print(json.dumps(TicketQueue(cfg.state_dir).get(a.ticket), indent=2))
    return 0


def cmd_approvals(a):
    cfg, _ = _ctx()
    for r in ApprovalLedger(cfg.state_dir).pending():
        it = r["item"]
        print("%s  ticket=%s  channel=%s  to=%s" % (r["id"], r["ticket"], it.get("channel"), it.get("to")))
        print("  subject: %s" % it.get("subject"))
        print("  body:\n    " + "\n    ".join(str(it.get("body", "")).splitlines()))
        if r["block_reasons"]:
            print("  BLOCKED: %s" % "; ".join(r["block_reasons"]))
    return 0


def cmd_approve(a):
    cfg, _ = _ctx()
    try:
        aid = ApprovalLedger(cfg.state_dir).approve(a.item, approver=a.by or getpass.getuser())
    except ApprovalError as e:
        print("refused: %s" % e, file=sys.stderr)
        return 3
    print(aid)
    return 0


def cmd_reject(a):
    cfg, _ = _ctx()
    led = ApprovalLedger(cfg.state_dir)
    led.reject(a.item, approver=a.by or getpass.getuser(), reason=a.reason or "")
    dispatch.settle_ticket(cfg, led.get(a.item)["ticket"])
    print("rejected %s" % a.item)
    return 0


def cmd_send(a):
    cfg, pack = _ctx()
    led = ApprovalLedger(cfg.state_dir)
    try:
        proof = led.send(a.item, a.approval, pack)
    except (ApprovalError, KeyError) as e:
        print("send refused: %s" % e, file=sys.stderr)
        return 3
    dispatch.settle_ticket(cfg, led.get(a.item)["ticket"])
    print(json.dumps({"sent": a.item, "proof": proof}, sort_keys=True))
    return 0


def cmd_handoff(a):
    cfg, pack = _ctx()
    print(orchestrator.write_handoff(cfg, pack))
    return 0


def cmd_routines(a):
    cfg, pack = _ctx()
    for t in routines.tick(cfg, pack):
        print("created %s from routine (%s)" % (t["id"], t["kind"]))
    return 0


def cmd_breaker(a):
    cfg, pack = _ctx()
    br = Breaker(cfg.state_dir)
    for lane in sorted(set(pack.lanes) | {"default"}):
        print(lane, json.dumps(br.state(lane), sort_keys=True))
    return 0


def cmd_export_legacy(a):
    cfg = config.load()
    try:
        res = export.export_legacy(cfg.state_dir, a.out)
    except export.ExportError as e:
        print("export-legacy: %s" % e, file=sys.stderr)
        return 2
    print(export.summary_json(res))
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="agentos", description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("init", help="write agentos.json and check the box")
    p.add_argument("--pack", default="example")
    p.add_argument("--runner", default="auto", choices=["auto", "codex", "claude", "mock"])
    p.add_argument("--force", action="store_true")
    p.set_defaults(f=cmd_init)
    sub.add_parser("doctor", help="show config, CLIs found and the resource hold").set_defaults(f=cmd_doctor)
    p = sub.add_parser("new", help="queue a ticket")
    p.add_argument("title", nargs="?")
    p.add_argument("--template")
    p.add_argument("--lane")
    p.add_argument("--prompt")
    p.add_argument("--playbook")
    p.set_defaults(f=cmd_new)
    p = sub.add_parser("run", help="dispatch queued tickets")
    p.add_argument("--once", action="store_true")
    p.add_argument("--max", type=int, default=0)
    p.set_defaults(f=cmd_run)
    p = sub.add_parser("status", help="print the handoff snapshot")
    p.add_argument("--json", action="store_true")
    p.set_defaults(f=cmd_status)
    p = sub.add_parser("show", help="print one ticket")
    p.add_argument("ticket")
    p.set_defaults(f=cmd_show)
    sub.add_parser("approvals", help="list outbound items waiting on a human").set_defaults(f=cmd_approvals)
    for name, fn in (("approve", cmd_approve), ("reject", cmd_reject)):
        p = sub.add_parser(name)
        p.add_argument("item")
        p.add_argument("--by")
        if name == "reject":
            p.add_argument("--reason")
        p.set_defaults(f=fn)
    p = sub.add_parser("send", help="send one approved item through the pack's action")
    p.add_argument("item")
    p.add_argument("approval")
    p.set_defaults(f=cmd_send)
    sub.add_parser("handoff", help="write the orchestrator handoff file").set_defaults(f=cmd_handoff)
    sub.add_parser("routines", help="create tickets for due routines").set_defaults(f=cmd_routines)
    sub.add_parser("breaker", help="show breaker state per lane").set_defaults(f=cmd_breaker)
    p = sub.add_parser("export-legacy", help="write the legacy Dashboard ledgers (dispatch/*.tsv) from core state")
    p.add_argument("--out", required=True, help="export folder; point the Dashboard's AQ_ROOT at it")
    p.set_defaults(f=cmd_export_legacy)
    a = ap.parse_args(argv)
    return a.f(a)


if __name__ == "__main__":
    sys.exit(main())
