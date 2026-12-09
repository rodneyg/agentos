"""Interface-neutral intents, manifest validation, and client rendering."""
from __future__ import annotations

import fcntl
import json
import os
import re
import tempfile
import datetime as dt
from pathlib import Path

APPROVAL_MODES = {"ui_card", "text_code"}
ROUTES = {"native", "mini_bridge", "gmail_draft"}
INTENTS = {
    "request_approval": {"code", "summary", "item_id", "content_hash"},
    "send_email": {"to", "subject", "body"},
    "post_brief": {"title", "body"},
    "check_mini_health": set(),
}
MANIFEST_FIELDS = {"approval_mode", "tool_routes", "max_chars", "trigger_mode"}
TRIGGERS = {"chat_turn", "sms", "scheduled", "app_event"}


class ManifestError(ValueError):
    pass


def load_manifest(path: str | Path) -> dict:
    try:
        manifest = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ManifestError(f"cannot read manifest: {exc}") from exc
    validate_manifest(manifest)
    return manifest


def validate_manifest(m: dict) -> None:
    if not isinstance(m, dict) or set(m) != MANIFEST_FIELDS:
        raise ManifestError("manifest must contain exactly approval_mode, tool_routes, max_chars, trigger_mode")
    if not isinstance(m["approval_mode"], str) or m["approval_mode"] not in APPROVAL_MODES:
        raise ManifestError("unknown approval_mode")
    if type(m["max_chars"]) is not int or m["max_chars"] < 32:
        raise ManifestError("max_chars must be an integer of at least 32")
    if not isinstance(m["trigger_mode"], str) or m["trigger_mode"] not in TRIGGERS:
        raise ManifestError("unknown trigger_mode")
    routes = m["tool_routes"]
    if not isinstance(routes, dict) or set(routes) != set(INTENTS):
        raise ManifestError("tool_routes must define every supported intent exactly once")
    if any(not isinstance(route, str) or route not in ROUTES for route in routes.values()):
        raise ManifestError("unknown tool route")


def intent(name: str, **payload) -> dict:
    if not isinstance(name, str) or name not in INTENTS or set(payload) != INTENTS[name]:
        raise ValueError(f"invalid payload fields for intent {name!r}")
    return {"name": name, "payload": payload}


def adapt(emitted: list[dict], manifest: dict) -> list[dict]:
    validate_manifest(manifest)
    out = []
    for item in emitted:
        name, payload = item.get("name"), item.get("payload")
        if name not in INTENTS or not isinstance(payload, dict) or set(payload) != INTENTS[name]:
            raise ValueError("malformed intent")
        rendered = {"intent": name, "payload": payload, "route": manifest["tool_routes"][name]}
        if name == "request_approval":
            if manifest["approval_mode"] == "ui_card":
                rendered["rendering"] = {"type": "card", "title": payload["summary"][:manifest["max_chars"]],
                                          "short_code": payload["code"], "actions": ["approve", "skip"]}
            else:
                code = payload["code"]
                text = f"Approve {payload['summary']}? Reply OK {code} or SKIP {code}."
                if len(text) > manifest["max_chars"]:
                    text = text[:manifest["max_chars"] - len(f" Reply OK {code} or SKIP {code}.")] + f" Reply OK {code} or SKIP {code}."
                rendered["rendering"] = {"type": "text", "text": text, "short_code": code}
                if len(text) > manifest["max_chars"]:
                    raise ValueError("approval text exceeds max_chars")
        elif manifest["approval_mode"] == "text_code":
            text = json.dumps({"intent": name, "payload": payload}, ensure_ascii=False, separators=(",", ":"))
            if len(text) > manifest["max_chars"]:
                text = text[:manifest["max_chars"]]
            rendered["rendering"] = {"type": "text", "text": text}
        else:
            rendered["rendering"] = {"type": "app", "payload": payload}
        out.append(rendered)
    return out


class SharedApprovalQueue:
    """Locked short-code index over core ApprovalLedger's hash-bound approval records."""
    REPLY = re.compile(r"\b(OK|SKIP)\s+(A\d+)\b", re.I)

    def __init__(self, path: str | Path, ledger):
        self.path, self.ledger = Path(path), ledger
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.lock_path = self.path.with_suffix(self.path.suffix + ".lock")

    def _read(self):
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ValueError("approval queue unreadable") from exc
        if not isinstance(data, dict) or not isinstance(data.get("items"), list):
            raise ValueError("approval queue malformed")
        return data

    def _write(self, data):
        fd, temp = tempfile.mkstemp(prefix=".approvals-", dir=self.path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2)
                f.write("\n")
                f.flush(); os.fsync(f.fileno())
            os.replace(temp, self.path)
        finally:
            if os.path.exists(temp):
                os.unlink(temp)

    def _locked(self):
        return open(self.lock_path, "a", encoding="utf-8")

    def add(self, item_id: str, content_hash: str, summary: str) -> str:
        with self._locked() as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            if not self.path.exists():
                self._write({"items": []})
            data = self._read()
            if any(x["item_id"] == item_id and x["status"] == "pending" for x in data["items"]):
                raise ValueError("approval is already pending")
            nums = [int(x["code"][1:]) for x in data["items"] if re.fullmatch(r"A\d+", x.get("code", ""))]
            code = f"A{max(nums, default=0) + 1}"
            expires = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=24)).isoformat()
            data["items"].append({"code": code, "item_id": item_id, "content_hash": content_hash,
                                  "summary": summary, "status": "pending", "expires_at": expires})
            self._write(data)
            return code

    def resolve(self, reply: str, approver: str = "interface") -> dict:
        matches = list(self.REPLY.finditer(reply or ""))
        if len(matches) != 1:
            raise ValueError("reply must contain exactly one approval command")
        action, code = matches[0].group(1).upper(), matches[0].group(2).upper()
        with self._locked() as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            data = self._read()
            rows = [x for x in data["items"] if x.get("code", "").upper() == code]
            if len(rows) != 1 or rows[0].get("status") != "pending":
                raise ValueError("unknown or resolved approval code")
            row = rows[0]
            if dt.datetime.now(dt.timezone.utc) > dt.datetime.fromisoformat(row["expires_at"]):
                row["status"] = "expired"
                self._write(data)
                raise ValueError("approval code expired")
            staged = self.ledger.get(row["item_id"])
            if staged.get("hash") != row["content_hash"] or self.ledger.status(row["item_id"]) != "pending":
                raise ValueError("approval record changed or is no longer pending")
            if action == "OK":
                result = {"status": "approved", "approval_id": self.ledger.approve(row["item_id"], approver)}
            else:
                self.ledger.reject(row["item_id"], approver, "short-code skip")
                result = {"status": "skipped"}
            row["status"] = result["status"]
            self._write(data)
            return {"code": code, **result}
