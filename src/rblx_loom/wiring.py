"""Static and live Luau wiring & dependency indexer.

Operationalizes the OpenGameEval finding that observing a task's specific script
and instance dependencies before editing predicts task success (+13.4 pp scene,
+9.8 pp script), plus cross-file contract checks for tags, attributes, and
RemoteEvents/RemoteFunctions.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

_REQUIRE_RE = re.compile(r"""require\s*\(\s*([^)]+?)\s*\)""")
_TAG_ADD_RE = re.compile(
    r""":\s*AddTag\s*\(\s*(?:[^,)]+,\s*)?["']([^"']+)["']\s*\)"""
)
_TAG_READ_RE = re.compile(
    r""":\s*(?:HasTag|RemoveTag|GetTagged|GetInstanceAddedSignal|GetInstanceRemovedSignal)\s*\(\s*(?:[^,)]+,\s*)?["']([^"']+)["']\s*\)"""
)
_ATTR_WRITE_RE = re.compile(r""":\s*SetAttribute\s*\(\s*["']([^"']+)["']""")
_ATTR_READ_RE = re.compile(
    r""":\s*(?:GetAttribute|GetAttributeChangedSignal)\s*\(\s*["']([^"']+)["']\s*\)"""
)
_REMOTE_FIRE_RE = re.compile(
    r"""([A-Za-z_][A-Za-z0-9_]*)\s*:\s*(?:FireServer|FireClient|FireAllClients|InvokeServer|InvokeClient)\s*\("""
)
_REMOTE_LISTEN_RE = re.compile(
    r"""([A-Za-z_][A-Za-z0-9_]*)\s*\.\s*(?:OnServerEvent|OnClientEvent|OnServerInvoke|OnClientInvoke)\b"""
)


@dataclass
class ScriptWiring:
    identifier: str
    file_path: str | None = None
    requires: list[str] = field(default_factory=list)
    tags_added: list[str] = field(default_factory=list)
    tags_read: list[str] = field(default_factory=list)
    attributes_written: list[str] = field(default_factory=list)
    attributes_read: list[str] = field(default_factory=list)
    remotes_fired: list[str] = field(default_factory=list)
    remotes_handled: list[str] = field(default_factory=list)


@dataclass
class WiringGraph:
    scripts: dict[str, ScriptWiring] = field(default_factory=dict)
    studio_tags: set[str] = field(default_factory=set)
    studio_attributes: set[str] = field(default_factory=set)

    def to_dict(self) -> dict[str, Any]:
        return {
            "scripts": {
                key: {
                    "identifier": s.identifier,
                    "file_path": s.file_path,
                    "requires": s.requires,
                    "tags_added": s.tags_added,
                    "tags_read": s.tags_read,
                    "attributes_written": s.attributes_written,
                    "attributes_read": s.attributes_read,
                    "remotes_fired": s.remotes_fired,
                    "remotes_handled": s.remotes_handled,
                }
                for key, s in sorted(self.scripts.items())
            },
            "studio_tags": sorted(self.studio_tags),
            "studio_attributes": sorted(self.studio_attributes),
            "mismatches": self.find_contract_mismatches(),
        }

    def find_contract_mismatches(self) -> list[dict[str, str]]:
        """Flag tags, attributes, or remotes referenced on one side with no producer/consumer."""
        mismatches: list[dict[str, str]] = []
        all_tags_added = set(self.studio_tags)
        all_attrs_written = set(self.studio_attributes)
        all_remotes_fired: set[str] = set()
        all_remotes_handled: set[str] = set()

        for s in self.scripts.values():
            all_tags_added.update(s.tags_added)
            all_attrs_written.update(s.attributes_written)
            all_remotes_fired.update(s.remotes_fired)
            all_remotes_handled.update(s.remotes_handled)

        for key, s in sorted(self.scripts.items()):
            for tag in s.tags_read:
                if tag not in all_tags_added:
                    mismatches.append({
                        "kind": "orphan_tag_read",
                        "script": key,
                        "symbol": tag,
                        "detail": (
                            f"{key} queries tag {tag!r}, which is not added in scanned scripts or Studio."
                        ),
                    })
            for attr in s.attributes_read:
                if attr not in all_attrs_written:
                    mismatches.append({
                        "kind": "orphan_attribute_read",
                        "script": key,
                        "symbol": attr,
                        "detail": (
                            f"{key} reads attribute {attr!r}, which is never set "
                            "in scanned scripts or Studio."
                        ),
                    })
            for remote in s.remotes_fired:
                if remote not in all_remotes_handled:
                    mismatches.append({
                        "kind": "unhandled_remote_fire",
                        "script": key,
                        "symbol": remote,
                        "detail": (
                            f"{key} fires/invokes {remote!r}, but no OnServer/OnClient handler was found."
                        ),
                    })
        return mismatches

    def dependency_bundle(self, target: str) -> dict[str, Any]:
        """Return all scripts & symbols sharing requires, tags, attributes, or remotes with ``target``."""
        matched_key = _resolve_script_key(self.scripts, target)
        if matched_key is None:
            return {
                "target": target,
                "found": False,
                "related_scripts": [],
                "shared_tags": [],
                "shared_attributes": [],
                "shared_remotes": [],
                "mismatches": [],
            }
        root = self.scripts[matched_key]
        root_tags = set(root.tags_added) | set(root.tags_read)
        root_attrs = set(root.attributes_written) | set(root.attributes_read)
        root_remotes = set(root.remotes_fired) | set(root.remotes_handled)

        related: list[str] = []
        root_stem = Path(matched_key).stem.lower()
        for key, other in sorted(self.scripts.items()):
            if key == matched_key:
                continue
            other_tags = set(other.tags_added) | set(other.tags_read)
            other_attrs = set(other.attributes_written) | set(other.attributes_read)
            other_remotes = set(other.remotes_fired) | set(other.remotes_handled)
            other_stem = Path(key).stem.lower()
            req_hit = any(root_stem in req.lower() for req in other.requires)
            reverse_req = any(other_stem in req.lower() for req in root.requires)
            if (
                (root_tags & other_tags)
                or (root_attrs & other_attrs)
                or (root_remotes & other_remotes)
                or req_hit
                or reverse_req
            ):
                related.append(key)

        relevant_scripts = {matched_key, *related}
        relevant_mismatches = [m for m in self.find_contract_mismatches() if m["script"] in relevant_scripts]
        return {
            "target": matched_key,
            "found": True,
            "direct": {
                "file_path": root.file_path,
                "requires": root.requires,
                "tags": sorted(root_tags),
                "attributes": sorted(root_attrs),
                "remotes": sorted(root_remotes),
            },
            "related_scripts": related,
            "shared_tags": sorted(root_tags),
            "shared_attributes": sorted(root_attrs),
            "shared_remotes": sorted(root_remotes),
            "mismatches": relevant_mismatches,
        }


class PreEditGate:
    """Tracks task-specific dependency observations prior to first mutation (OpenGameEval)."""

    def __init__(self, graph: WiringGraph) -> None:
        self.graph = graph
        self.observed: set[str] = set()

    def record_observed(self, paths: list[str] | set[str]) -> None:
        for raw in paths:
            resolved = _resolve_script_key(self.graph.scripts, str(raw))
            self.observed.add(resolved or str(raw))

    def required_dependencies(self, target: str) -> list[str]:
        bundle = self.graph.dependency_bundle(target)
        if not bundle["found"]:
            return []
        return [str(bundle["target"]), *[str(s) for s in bundle["related_scripts"]]]

    def check(self, target: str) -> dict[str, Any]:
        required = self.required_dependencies(target)
        if not required:
            return {"target": target, "found": False, "ready": False, "required": [], "missing": []}
        missing = [dep for dep in required if dep not in self.observed]
        return {
            "target": required[0],
            "found": True,
            "ready": len(missing) == 0,
            "required": required,
            "observed": [dep for dep in required if dep in self.observed],
            "missing": missing,
        }


def analyze_source(identifier: str, source: str, *, file_path: str | None = None) -> ScriptWiring:
    """Extract static dependencies and contract symbols from one Luau source string."""
    cleaned = _strip_comments(source)
    requires = _dedupe(m.group(1).strip() for m in _REQUIRE_RE.finditer(cleaned))
    tags_added = _dedupe(_first_group(m) for m in _TAG_ADD_RE.finditer(cleaned))
    tags_read = _dedupe(_first_group(m) for m in _TAG_READ_RE.finditer(cleaned))
    attrs_written = _dedupe(m.group(1) for m in _ATTR_WRITE_RE.finditer(cleaned))
    attrs_read = _dedupe(m.group(1) for m in _ATTR_READ_RE.finditer(cleaned))
    remotes_fired = _dedupe(m.group(1) for m in _REMOTE_FIRE_RE.finditer(cleaned))
    remotes_handled = _dedupe(m.group(1) for m in _REMOTE_LISTEN_RE.finditer(cleaned))
    return ScriptWiring(
        identifier=identifier,
        file_path=file_path,
        requires=requires,
        tags_added=tags_added,
        tags_read=tags_read,
        attributes_written=attrs_written,
        attributes_read=attrs_read,
        remotes_fired=remotes_fired,
        remotes_handled=remotes_handled,
    )


def scan_luau_dir(
    project_dir: Path,
    *,
    studio_tags: set[str] | None = None,
    studio_attributes: set[str] | None = None,
) -> WiringGraph:
    """Scan all ``.luau`` / ``.lua`` files under ``project_dir`` into a ``WiringGraph``."""
    root = project_dir.resolve()
    scripts: dict[str, ScriptWiring] = {}
    files = sorted(
        p
        for p in root.rglob("*")
        if p.is_file()
        and p.suffix.lower() in {".luau", ".lua"}
        and not any(part in {".git", ".venv", "Packages", "node_modules", ".rblx-loom"} for part in p.parts)
    )
    for file in files:
        rel = file.relative_to(root).as_posix()
        source = file.read_text(encoding="utf-8", errors="replace")
        scripts[rel] = analyze_source(rel, source, file_path=str(file))
    return WiringGraph(
        scripts=scripts,
        studio_tags=set(studio_tags or ()),
        studio_attributes=set(studio_attributes or ()),
    )


def _strip_comments(source: str) -> str:
    out_lines: list[str] = []
    for line in source.splitlines():
        idx = line.find("--")
        out_lines.append(line if idx < 0 else line[:idx])
    return "\n".join(out_lines)


def _first_group(match: re.Match[str]) -> str:
    for g in match.groups():
        if g is not None:
            return g
    return ""


def _dedupe(items: Any) -> list[str]:
    seen: list[str] = []
    for item in items:
        if item and item not in seen:
            seen.append(item)
    return seen


def _resolve_script_key(scripts: dict[str, ScriptWiring], target: str) -> str | None:
    if target in scripts:
        return target
    needle = target.lower().removesuffix(".luau").removesuffix(".lua")
    for key in sorted(scripts):
        norm = key.lower().removesuffix(".luau").removesuffix(".lua")
        if norm == needle or norm.endswith("/" + needle) or norm.endswith("." + needle):
            return key
    leaf = needle.rsplit(".", 1)[-1].rsplit("/", 1)[-1]
    for key in sorted(scripts):
        key_leaf = key.lower().rsplit("/", 1)[-1].rsplit(".", 1)[0]
        if key_leaf == leaf:
            return key
    return None
