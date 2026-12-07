#!/usr/bin/env python3
"""PostGrid secrets and the agent-mailer role (rules/ADAPTIVE_SECURITY_RULE.md, docs/components/POSTGRID_MAILER.md).

Two jobs, both used by tools/send_letter:
  1. keys: where the PostGrid API keys come from. Order: process env override (never persisted, for tests and CI),
     then LastPass item 'PostGrid API (agent-mailer role)', then the 600-mode file secrets/postgrid.env, then the
     legacy file .postgrid-api-key. A key is never printed or logged; callers get it in memory only.
  2. role: which agent may do what. The role is read from state/bot_access_register.csv (column `roles`).
     agent-mailer = may run a dry run or a test-mode letter. A live letter still needs every existing guard
     (live key, card on file, --confirm-cost, duplicate check). No agent gets raw key access; agents call the tool.

CLI: postgrid_auth.py who --agent NAME | keys-status | roles (read only) | store-lastpass (copies secrets/postgrid.env into the LastPass item, never echoed)
"""
import csv, json, os, re, shutil, subprocess, sys
from pathlib import Path

Q = Path(os.environ.get("AQ_ROOT", Path.home() / "agent-queue"))
LP_ITEM = "PostGrid API (agent-mailer role)"
ROLE = "agent-mailer"
ENV_FILE_KEYS = {"POSTGRID_TEST_KEY": "test", "POSTGRID_LIVE_KEY": "live"}
ROLE_ALLOWS = {"dry-run": True, "test": True, "live": "only through the existing approval and cost guard"}


def parse_pairs(text):
    """Parse KEY=VALUE lines (POSTGRID_TEST_KEY / POSTGRID_LIVE_KEY, or test= / live=). Returns {'test':..,'live':..}."""
    out = {}
    for line in (text or "").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k = k.strip()
        name = ENV_FILE_KEYS.get(k.upper()) or (k.lower() if k.lower() in ("test", "live") else None)
        v = v.strip().strip("'\"")
        if name and v:
            out[name] = v
    return out


def lpass_state():
    """'missing', 'logged-out' or 'ready'. Never prompts."""
    exe = os.environ.get("AQ_LPASS") or shutil.which("lpass") or ("/opt/homebrew/bin/lpass" if os.path.exists("/opt/homebrew/bin/lpass") else None)
    if not exe or (os.environ.get("AQ_NO_LASTPASS") and not os.environ.get("AQ_LPASS")):
        return "missing", None
    try:
        p = subprocess.run([exe, "status", "--quiet"], capture_output=True, text=True, timeout=15, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return "logged-out", exe
    return ("ready" if p.returncode == 0 else "logged-out"), exe


def keys_from_lastpass():
    state, exe = lpass_state()
    if state != "ready":
        return {}
    try:
        p = subprocess.run([exe, "show", "--notes", LP_ITEM], capture_output=True, text=True, timeout=30, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return {}
    return parse_pairs(p.stdout) if p.returncode == 0 else {}


def store_in_lastpass():
    """Store both keys from the 600-mode file as one LastPass note, fed on stdin, never echoed. Returns a status word."""
    state, exe = lpass_state()
    if state != "ready":
        return "pending: lpass is " + state
    f = secrets_file()
    if not f.exists():
        return "pending: no secrets file"
    pairs = parse_pairs(f.read_text(encoding="utf-8"))
    if not (pairs.get("test") and pairs.get("live")):
        return "pending: file does not hold both keys"
    with open(f, "rb") as fh:
        p = subprocess.run([exe, "add", "--non-interactive", "--notes", LP_ITEM], stdin=fh, capture_output=True, timeout=60)
    if p.returncode != 0:
        return "failed: lpass add exit %d" % p.returncode
    subprocess.run([exe, "sync"], capture_output=True, timeout=60, stdin=subprocess.DEVNULL)
    return "stored"


def secrets_file():
    return Q / "secrets" / "postgrid.env"


def read_keys(with_source=False):
    """Return {'test': key, 'live': key} (and {'test': source,..} when asked). Sources: env, lastpass, secrets-file, legacy-file."""
    keys = {"test": "", "live": ""}
    src = {"test": "none", "live": "none"}

    def fill(found, label):
        for m in ("test", "live"):
            if not keys[m] and found.get(m):
                keys[m], src[m] = found[m], label

    fill({"test": os.environ.get("POSTGRID_TEST_API_KEY", "").strip(), "live": os.environ.get("POSTGRID_LIVE_API_KEY", "").strip()}, "env")
    if not all(keys.values()):
        fill(keys_from_lastpass(), "lastpass")
    for path, label in ((secrets_file(), "secrets-file"), (Q / ".postgrid-api-key", "legacy-file")):
        if not all(keys.values()) and path.exists():
            try:
                fill(parse_pairs(path.read_text(encoding="utf-8")), label)
            except OSError:
                pass
    return (keys, src) if with_source else keys


def registry_path():
    return Path(os.environ.get("AQ_REGISTRY") or (Q / "state" / "bot_access_register.csv"))


def load_registry():
    rows = {}
    try:
        with open(registry_path(), newline="", encoding="utf-8") as f:
            for r in csv.DictReader(f):
                b = (r.get("bot") or "").strip()
                if b:
                    rows[b.lower()] = r
    except OSError:
        pass
    return rows


def roles_of(row):
    return {x.strip().lower() for x in (row.get("roles") or "").split(";") if x.strip()}


def resolve(agent):
    """Return dict: agent, registered, role, can (dry-run, test, live). Unknown or blank agent has no role."""
    name = (agent or "").strip()
    row = load_registry().get(name.lower()) if name else None
    has = bool(row) and ROLE in roles_of(row)
    return {"agent": name or "unidentified", "registered": bool(row), "role": ROLE if has else None,
            "dry_run": has, "test": has, "live": "through the existing approval and cost guard only" if has else False,
            "registry_role": (row or {}).get("role"), "registry_file": str(registry_path())}


def main(argv=None):
    a = list(sys.argv[1:] if argv is None else argv)
    if not a or a[0] not in ("who", "keys-status", "roles", "store-lastpass"):
        print(__doc__)
        return 2
    if a[0] == "who":
        name = a[a.index("--agent") + 1] if "--agent" in a else ""
        print(json.dumps(resolve(name), indent=2))
    elif a[0] == "store-lastpass":
        print(store_in_lastpass())
    elif a[0] == "keys-status":
        keys, src = read_keys(True)
        print(json.dumps({"test": {"present": bool(keys["test"]), "source": src["test"]},
                          "live": {"present": bool(keys["live"]), "source": src["live"]},
                          "lastpass": lpass_state()[0], "secrets_file": secrets_file().exists()}, indent=2))
    else:
        print(json.dumps({n: {"agent-mailer": ROLE in roles_of(r)} for n, r in sorted(load_registry().items())}, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
