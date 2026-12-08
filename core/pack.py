"""The pack interface.

A pack is a folder (packs/<name>/ or any path in AGENTOS_PACK_DIR) holding everything that is
specific to one person or team. Core never hardcodes any of it.

packs/<name>/
  pack.json        name, lanes and caps, ticket templates, routines, copy rules, targets file
  playbooks/*.md   instructions handed to the agent for a ticket kind
  guards.py        optional: check_outbound(item, pack) -> list[str] of block reasons
  actions.py       optional: send(item, pack, approval) -> dict proof; the only place anything leaves
  targets.json     optional: who outbound may go to (allow list)
"""
from __future__ import annotations

import importlib.util
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from types import ModuleType

EM_DASH = "\u2014"


@dataclass
class Pack:
    name: str
    path: Path
    data: dict = field(default_factory=dict)
    guards: ModuleType | None = None
    actions: ModuleType | None = None

    @property
    def lanes(self) -> dict:
        return self.data.get("lanes", {})

    @property
    def templates(self) -> dict:
        return self.data.get("templates", {})

    @property
    def routines(self) -> list:
        return self.data.get("routines", [])

    @property
    def copy_rules(self) -> dict:
        return self.data.get("copy_rules", {})

    def playbook(self, name: str) -> str:
        if not name:
            return ""
        p = (self.path / "playbooks" / name)
        if p.suffix != ".md":
            p = p.with_suffix(".md")
        if not p.resolve().is_relative_to(self.path.resolve()):
            raise ValueError("playbook path escapes the pack")
        return p.read_text() if p.exists() else ""

    def targets(self) -> list[str]:
        f = self.data.get("targets_file")
        if not f:
            return []
        p = self.path / f
        if not p.exists():
            return []
        return [str(x).lower() for x in json.loads(p.read_text()).get("allow", [])]

    def check_outbound(self, item: dict) -> list[str]:
        """Core copy rules from pack.json, the target allow list, then the pack's own guards."""
        reasons = []
        body = "%s\n%s" % (item.get("subject", ""), item.get("body", ""))
        rules = self.copy_rules
        if rules.get("no_em_dash", True) and EM_DASH in body:
            reasons.append("copy: em dash")
        mx = rules.get("max_chars")
        if mx and len(item.get("body", "")) > int(mx):
            reasons.append("copy: body over %s chars" % mx)
        for pat in rules.get("banned_patterns", []):
            if re.search(pat, body, re.I):
                reasons.append("copy: banned pattern %r" % pat)
        allow = self.targets()
        to = str(item.get("to", "")).lower()
        if allow and to not in allow:
            reasons.append("target: %r not in pack allow list" % to)
        if self.guards and hasattr(self.guards, "check_outbound"):
            reasons += list(self.guards.check_outbound(item, self) or [])
        return reasons

    def send(self, item: dict, approval: dict) -> dict:
        if not self.actions or not hasattr(self.actions, "send"):
            raise RuntimeError("pack %s has no actions.send; nothing can leave the box" % self.name)
        proof = self.actions.send(item, self, approval)
        validate_provider_proof(proof)
        return proof


def validate_provider_proof(proof: object) -> dict:
    """Require the provider's message id before an action can count as sent."""
    if not isinstance(proof, dict) or proof.get("type") != "provider":
        raise ValueError("pack action must return provider proof with a message_id")
    provider = proof.get("provider")
    message_id = proof.get("message_id")
    if not isinstance(provider, str) or not provider.strip():
        raise ValueError("provider proof needs a provider name")
    if not isinstance(message_id, str) or not message_id.strip():
        raise ValueError("provider proof needs a message_id")
    return proof


def _load_module(path: Path, name: str) -> ModuleType | None:
    if not path.exists():
        return None
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)  # type: ignore[union-attr]
    return mod


def load_pack(path: Path) -> Pack:
    path = Path(path)
    manifest = path / "pack.json"
    if not manifest.exists():
        raise FileNotFoundError("no pack.json in %s (set \"pack\" in agentos.json or AGENTOS_PACK_DIR)" % path)
    data = json.loads(manifest.read_text())
    name = data.get("name") or path.name
    safe = re.sub(r"\W", "_", name)
    return Pack(
        name=name,
        path=path,
        data=data,
        guards=_load_module(path / "guards.py", "agentos_pack_%s_guards" % safe),
        actions=_load_module(path / "actions.py", "agentos_pack_%s_actions" % safe),
    )
