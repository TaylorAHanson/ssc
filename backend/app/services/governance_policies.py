"""What each OmniGuard governance policy requires, read from the shipped ``.rego`` files.

The assistant needs to explain a policy in plain words ("why was my app
stopped?", "what does the apps policy check?"). The rules are code, so this reads
the same files OPA evaluates and pulls out, per policy package:

* each rule's one-line summary from ``rule_metadata``;
* each rule's violation message(s) from its ``violations["<rule>"]`` blocks.

Commented-out rules (disabled ones) are skipped, so the assistant never cites a
rule that isn't enforced. File comments are developer notes, not policy, so
they are left out. Reading text instead of asking OPA keeps this fast,
free of an OPA dependency, and gives the messages, which OPA only produces for
an input that actually violates the rule.
"""
from __future__ import annotations

import logging
import os
import re
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from app.core.config import settings

logger = logging.getLogger(__name__)

# Packages that hold shared helpers or agent-tool gating, not resource policies.
_NOT_RESOURCE_POLICIES = {"common", "agent_tools"}

_PACKAGE_RE = re.compile(r"^package\s+databricks\.governance\.(\w+)\s*$", re.M)
_META_ENTRY_RE = re.compile(r'^\s*"(?P<id>[^"]+)"\s*:\s*"(?P<desc>(?:[^"\\]|\\.)*)"\s*,?\s*$')
_VIOLATION_HEAD_RE = re.compile(r'^violations\["(?P<id>[^"]+)"\]\s+contains\s+msg\s+if\s*\{')
_MSG_RE = re.compile(r'msg\s*:=\s*(?:sprintf\(\s*)?"(?P<msg>(?:[^"\\]|\\.)*)"')


@dataclass
class PolicyRule:
    id: str
    summary: str
    messages: List[str] = field(default_factory=list)


@dataclass
class Policy:
    name: str
    rules: List[PolicyRule]

    def to_dict(self) -> Dict[str, object]:
        return {
            "policy": self.name,
            "rules": [{"id": r.id, "summary": r.summary, "messages": r.messages} for r in self.rules],
        }


def _policies_dir() -> Path:
    raw = (getattr(settings, "OPA_POLICIES_DIR", "") or "policies").strip()
    path = Path(raw)
    if path.is_absolute():
        return path
    # Same resolution as the OPA client (cwd), falling back to the backend dir so
    # tests and scripts run from elsewhere still find the shipped policies.
    cwd = Path(os.getcwd()) / path
    return cwd if cwd.is_dir() else Path(__file__).resolve().parents[2] / path


def _unescape(text: str) -> str:
    return text.replace('\\"', '"').replace("\\\\", "\\")


def _rule_catalog(lines: List[str]) -> List[Tuple[str, str]]:
    entries: List[Tuple[str, str]] = []
    inside = False
    for line in lines:
        stripped = line.strip()
        if not inside:
            if stripped.startswith("rule_metadata") and stripped.endswith("{"):
                inside = True
            continue
        if stripped.startswith("}"):
            break
        if stripped.startswith("#"):
            continue
        m = _META_ENTRY_RE.match(line)
        if m:
            entries.append((m.group("id"), _unescape(m.group("desc"))))
    return entries


def _violation_messages(lines: List[str]) -> Dict[str, List[str]]:
    messages: Dict[str, List[str]] = {}
    current: Optional[str] = None
    for line in lines:
        if line.lstrip().startswith("#"):
            continue
        head = _VIOLATION_HEAD_RE.match(line)
        if head:
            current = head.group("id")
            continue
        if current is None:
            continue
        m = _MSG_RE.search(line)
        if m:
            msg = _unescape(m.group("msg"))
            bucket = messages.setdefault(current, [])
            if msg not in bucket:
                bucket.append(msg)
        if line.startswith("}"):
            current = None
    return messages


def parse_policy(text: str) -> Optional[Policy]:
    """One ``.rego`` file -> :class:`Policy`; ``None`` for a non-policy package."""
    m = _PACKAGE_RE.search(text)
    if not m or m.group(1) in _NOT_RESOURCE_POLICIES:
        return None
    lines = text.splitlines()
    messages = _violation_messages(lines)
    rules = [PolicyRule(rid, summary, messages.get(rid, [])) for rid, summary in _rule_catalog(lines)]
    return Policy(name=m.group(1), rules=rules)


@lru_cache(maxsize=1)
def _load(directory: str) -> Dict[str, Policy]:
    out: Dict[str, Policy] = {}
    root = Path(directory)
    if not root.is_dir():
        logger.warning("Governance policies: directory %s not found", root)
        return out
    for path in sorted(root.glob("*.rego")):
        try:
            policy = parse_policy(path.read_text(encoding="utf-8"))
        except Exception as e:  # noqa: BLE001 - one unreadable file mustn't hide the rest
            logger.warning("Governance policies: could not read %s: %s", path.name, e)
            continue
        if policy is not None:
            out[policy.name] = policy
    return out


def list_policies() -> List[Policy]:
    return list(_load(str(_policies_dir())).values())


def get_policy(name: Optional[str]) -> Optional[Policy]:
    """A policy by package name (``apps``), ignoring case, spaces and dashes."""
    if not name:
        return None
    want = re.sub(r"[\s\-]+", "_", name.strip().lower())
    return _load(str(_policies_dir())).get(want)


def rule_summary(policy: Optional[Policy], rule_id: str) -> Optional[PolicyRule]:
    if policy is None:
        return None
    return next((r for r in policy.rules if r.id == rule_id), None)
