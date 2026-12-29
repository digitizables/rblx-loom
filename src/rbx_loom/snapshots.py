"""Live Studio subtree snapshot, semantic diff, and undo-wrapped restore.

Backs protected-control rollback across the DataModel (CEGame-Bench GCB) so
failed repair trials revert Studio instances atomically alongside .luau files.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any


def capture_subtree_luau(root: str, *, max_instances: int = 300) -> str:
    """Return read-only Luau that serializes ``root`` and descendants into apply_instances specs."""
    if not root or not root.strip():
        raise ValueError("root path must not be empty")
    if max_instances < 1 or max_instances > 2000:
        raise ValueError("max_instances must be between 1 and 2000")
    safe_root = root.strip().removeprefix("game.")
    return f"""
local HttpService = game:GetService("HttpService")
local function resolve(path)
    local cur = game
    for seg in string.gmatch(path, "[^%.]+") do
        cur = cur:FindFirstChild(seg)
        if cur == nil then return nil end
    end
    return cur
end
local function round4(n)
    return math.floor(n * 10000 + 0.5) / 10000
end
local function encodeVal(v)
    local t = typeof(v)
    if t == "Vector3" then
        return {{ type = "Vector3", x = round4(v.X), y = round4(v.Y), z = round4(v.Z) }}
    elseif t == "Color3" then
        if v.R >= 0 and v.R <= 1 and v.G >= 0 and v.G <= 1 and v.B >= 0 and v.B <= 1 then
            return {{
                type = "Color3",
                r = math.round(v.R * 255),
                g = math.round(v.G * 255),
                b = math.round(v.B * 255),
                scale = "rgb",
            }}
        end
        return {{ type = "Color3", r = round4(v.R), g = round4(v.G), b = round4(v.B), scale = "unit" }}
    elseif t == "UDim2" then
        return {{
            type = "UDim2",
            x_scale = round4(v.X.Scale),
            x_offset = math.round(v.X.Offset),
            y_scale = round4(v.Y.Scale),
            y_offset = math.round(v.Y.Offset),
        }}
    elseif t == "CFrame" then
        local comps = {{ v:GetComponents() }}
        for i, c in ipairs(comps) do comps[i] = round4(c) end
        return {{ type = "CFrame", components = comps }}
    elseif t == "EnumItem" then
        return tostring(v)
    elseif t == "number" or t == "boolean" or t == "string" then
        return v
    end
    return nil
end
local PROP_ALLOW = {{
    BasePart = {{ "Position", "Size", "Anchored", "CanCollide", "Color", "Material", "Transparency" }},
    GuiObject = {{ "Position", "Size", "Visible", "BackgroundColor3", "BackgroundTransparency", "ZIndex" }},
    TextLabel = {{ "Text", "TextColor3", "TextSize" }},
    TextButton = {{ "Text", "TextColor3", "TextSize" }},
    TextBox = {{ "Text", "PlaceholderText", "TextColor3", "TextSize" }},
    LayerCollector = {{ "Enabled" }},
    ValueBase = {{ "Value" }},
}}
local function serialize(inst)
    local parentPath = inst.Parent and inst.Parent ~= game and inst.Parent:GetFullName() or "game"
    local props = {{}}
    for cls, names in pairs(PROP_ALLOW) do
        if inst:IsA(cls) then
            for _, pName in ipairs(names) do
                local ok, val = pcall(function() return inst[pName] end)
                if ok then
                    local enc = encodeVal(val)
                    if enc ~= nil then props[pName] = enc end
                end
            end
        end
    end
    local attrs = {{}}
    for k, v in pairs(inst:GetAttributes()) do
        local enc = encodeVal(v)
        if enc ~= nil then attrs[k] = enc end
    end
    return {{
        path = inst:GetFullName(),
        parent = parentPath,
        name = inst.Name,
        class_name = inst.ClassName,
        properties = props,
        attributes = attrs,
        tags = inst:GetTags(),
    }}
end
local target = resolve({json.dumps(safe_root)})
if target == nil then
    return HttpService:JSONEncode({{ ok = false, error = "root not found: " .. {json.dumps(safe_root)} }})
end
local specs = {{}}
local truncated = false
local function visit(node)
    if #specs >= {int(max_instances)} then
        truncated = true
        return
    end
    if node.Parent ~= game then
        table.insert(specs, serialize(node))
    end
    for _, child in ipairs(node:GetChildren()) do
        visit(child)
    end
end
visit(target)
return HttpService:JSONEncode({{
    ok = true,
    root = target:GetFullName(),
    truncated = truncated,
    specs = specs,
}})
""".strip()


def snapshot_hash(snapshot: dict[str, Any]) -> str:
    """Compute a deterministic 16-hex digest for a captured subtree snapshot."""
    specs = snapshot.get("specs") or []
    raw = json.dumps(specs, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:16]


def diff_subtrees(before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
    """Compute semantic additions, removals, and property/tag/attribute changes between two snapshots."""
    before_map = {
        str(s["path"]): s for s in (before.get("specs") or []) if isinstance(s, dict) and "path" in s
    }
    after_map = {
        str(s["path"]): s for s in (after.get("specs") or []) if isinstance(s, dict) and "path" in s
    }

    added = sorted(p for p in after_map if p not in before_map)
    removed = sorted(p for p in before_map if p not in after_map)
    modified: list[dict[str, Any]] = []
    unchanged = 0

    for path in sorted(set(before_map) & set(after_map)):
        b = before_map[path]
        a = after_map[path]
        changes: dict[str, dict[str, Any]] = {}
        if b.get("class_name") != a.get("class_name"):
            changes["class_name"] = {"before": b.get("class_name"), "after": a.get("class_name")}

        b_props = b.get("properties") or {}
        a_props = a.get("properties") or {}
        for k in sorted(set(b_props) | set(a_props)):
            if b_props.get(k) != a_props.get(k):
                changes[f"properties.{k}"] = {"before": b_props.get(k), "after": a_props.get(k)}

        b_attrs = b.get("attributes") or {}
        a_attrs = a.get("attributes") or {}
        for k in sorted(set(b_attrs) | set(a_attrs)):
            if b_attrs.get(k) != a_attrs.get(k):
                changes[f"attributes.{k}"] = {"before": b_attrs.get(k), "after": a_attrs.get(k)}

        b_tags = sorted(str(t) for t in (b.get("tags") or []))
        a_tags = sorted(str(t) for t in (a.get("tags") or []))
        if b_tags != a_tags:
            changes["tags"] = {"before": b_tags, "after": a_tags}

        if changes:
            modified.append({"path": path, "changes": changes})
        else:
            unchanged += 1

    return {
        "root": after.get("root") or before.get("root"),
        "added": added,
        "removed": removed,
        "modified": modified,
        "unchanged_count": unchanged,
        "summary": f"+{len(added)} added, -{len(removed)} removed, ~{len(modified)} modified",
    }


def _decode_for_apply(val: Any) -> Any:
    if isinstance(val, dict) and "__type" in val and "value" in val:
        kind = val["__type"]
        raw = val["value"]
        if kind == "Vector3" and isinstance(raw, list) and len(raw) == 3:
            return {"type": "Vector3", "x": raw[0], "y": raw[1], "z": raw[2]}
        if kind == "Color3" and isinstance(raw, list) and len(raw) == 3:
            return {"type": "Color3", "r": raw[0], "g": raw[1], "b": raw[2], "scale": "unit"}
        if kind == "UDim2" and isinstance(raw, list) and len(raw) == 4:
            return {
                "type": "UDim2",
                "x_scale": raw[0],
                "x_offset": raw[1],
                "y_scale": raw[2],
                "y_offset": raw[3],
            }
        if kind == "CFrame" and isinstance(raw, list) and len(raw) == 12:
            return {"type": "CFrame", "components": raw}
        if kind == "EnumItem":
            return str(raw)
    return val


def restore_specs_from_snapshot(snapshot: dict[str, Any]) -> list[dict[str, Any]]:
    """Convert a captured snapshot into ``apply_instances``-compatible specs."""
    out: list[dict[str, Any]] = []
    for raw in snapshot.get("specs") or []:
        if not isinstance(raw, dict):
            continue
        props = {k: _decode_for_apply(v) for k, v in (raw.get("properties") or {}).items()}
        attrs = {k: _decode_for_apply(v) for k, v in (raw.get("attributes") or {}).items()}
        out.append({
            "parent": str(raw["parent"]),
            "name": str(raw["name"]),
            "class_name": str(raw["class_name"]),
            "properties": props,
            "attributes": attrs,
            "tags": list(raw.get("tags") or []),
        })
    return out


def save_snapshot(snapshot: dict[str, Any], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(snapshot, indent=2), encoding="utf-8")


def load_snapshot(path: Path) -> dict[str, Any]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"Expected JSON object in snapshot {path}")
    return data
