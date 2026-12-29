"""Checkpoint DAG, selective invalidation, and protected-control rollback.

Directly implements CEGame-Bench Game Completion Boost (arXiv:2610.26098v2):
- File/instance dependency fingerprinting
- Selective invalidation of modified checkpoints and transitive dependents
- Rollback-aware candidate trials that retain changes only when both target and
  all protected passing checkpoints pass on fresh execution
"""

from __future__ import annotations

import hashlib
import json
import shutil
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any


@dataclass
class Checkpoint:
    id: str
    description: str
    depends_on: list[str] = field(default_factory=list)
    files: list[str] = field(default_factory=list)
    studio_paths: list[str] = field(default_factory=list)
    htn_path: str | None = None
    status: str = "unverified"  # passing | failing | stale | unverified
    fingerprint: str | None = None
    last_checked_at: str | None = None
    last_error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "description": self.description,
            "depends_on": list(self.depends_on),
            "files": list(self.files),
            "studio_paths": list(self.studio_paths),
            "htn_path": self.htn_path,
            "status": self.status,
            "fingerprint": self.fingerprint,
            "last_checked_at": self.last_checked_at,
            "last_error": self.last_error,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Checkpoint:
        return cls(
            id=str(data["id"]),
            description=str(data.get("description") or ""),
            depends_on=[str(x) for x in (data.get("depends_on") or [])],
            files=[str(x) for x in (data.get("files") or [])],
            studio_paths=[str(x) for x in (data.get("studio_paths") or [])],
            htn_path=str(data["htn_path"]) if data.get("htn_path") else None,
            status=str(data.get("status") or "unverified"),
            fingerprint=str(data["fingerprint"]) if data.get("fingerprint") else None,
            last_checked_at=str(data["last_checked_at"]) if data.get("last_checked_at") else None,
            last_error=str(data["last_error"]) if data.get("last_error") else None,
        )


@dataclass
class RepairTrial:
    trial_id: str
    target_checkpoint: str
    hypothesis: str
    protected_checkpoints: list[str]
    snapshot_dir: str
    created_at: str
    status: str = "active"  # active | committed | rolled_back
    outcome_note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "trial_id": self.trial_id,
            "target_checkpoint": self.target_checkpoint,
            "hypothesis": self.hypothesis,
            "protected_checkpoints": list(self.protected_checkpoints),
            "snapshot_dir": self.snapshot_dir,
            "created_at": self.created_at,
            "status": self.status,
            "outcome_note": self.outcome_note,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> RepairTrial:
        return cls(
            trial_id=str(data["trial_id"]),
            target_checkpoint=str(data["target_checkpoint"]),
            hypothesis=str(data.get("hypothesis") or ""),
            protected_checkpoints=[str(x) for x in (data.get("protected_checkpoints") or [])],
            snapshot_dir=str(data["snapshot_dir"]),
            created_at=str(data["created_at"]),
            status=str(data.get("status") or "active"),
            outcome_note=str(data.get("outcome_note") or ""),
        )


class CheckpointStore:
    """Persistent checkpoint DAG + rollback trial manager."""

    def __init__(self, state_path: Path) -> None:
        self.state_path = state_path
        self.checkpoints: dict[str, Checkpoint] = {}
        self.trials: list[RepairTrial] = []
        if self.state_path.is_file():
            self.load()

    def load(self) -> None:
        data = json.loads(self.state_path.read_text(encoding="utf-8"))
        self.checkpoints = {
            row["id"]: Checkpoint.from_dict(row)
            for row in (data.get("checkpoints") or [])
            if isinstance(row, dict)
        }
        self.trials = [
            RepairTrial.from_dict(row) for row in (data.get("trials") or []) if isinstance(row, dict)
        ]

    def save(self) -> None:
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "schema": "rblx-loom.checkpoints/1",
            "checkpoints": [self.checkpoints[k].to_dict() for k in sorted(self.checkpoints)],
            "trials": [t.to_dict() for t in self.trials],
        }
        self.state_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")

    def register(self, checkpoint: Checkpoint) -> None:
        self.checkpoints[checkpoint.id] = checkpoint

    def mark_result(
        self,
        checkpoint_id: str,
        *,
        passed: bool,
        project_dir: Path | None = None,
        studio_hashes: dict[str, str] | None = None,
        error: str | None = None,
    ) -> Checkpoint:
        cp = self.checkpoints[checkpoint_id]
        cp.status = "passing" if passed else "failing"
        cp.last_error = None if passed else (error or "check failed")
        cp.last_checked_at = _now()
        cp.fingerprint = compute_fingerprint(cp, project_dir=project_dir, studio_hashes=studio_hashes)
        return cp

    def invalidate_stale(
        self,
        *,
        project_dir: Path | None = None,
        studio_hashes: dict[str, str] | None = None,
    ) -> list[str]:
        """Mark checkpoints whose dependency fingerprint changed, plus all transitive dependents, as stale."""
        directly_stale: list[str] = []
        for cp_id, cp in self.checkpoints.items():
            if cp.status != "passing":
                continue
            current = compute_fingerprint(cp, project_dir=project_dir, studio_hashes=studio_hashes)
            if current != cp.fingerprint:
                directly_stale.append(cp_id)

        # Propagate transitively downstream along depends_on edges.
        reverse_deps: dict[str, list[str]] = {k: [] for k in self.checkpoints}
        for cp_id, cp in self.checkpoints.items():
            for upstream in cp.depends_on:
                if upstream in reverse_deps:
                    reverse_deps[upstream].append(cp_id)

        invalidated: list[str] = []
        queue = list(directly_stale)
        seen: set[str] = set()
        while queue:
            cur = queue.pop(0)
            if cur in seen or cur not in self.checkpoints:
                continue
            seen.add(cur)
            cp = self.checkpoints[cur]
            if cp.status == "passing":
                cp.status = "stale"
                invalidated.append(cur)
            for downstream in reverse_deps.get(cur, []):
                if downstream not in seen:
                    queue.append(downstream)
        return invalidated

    def ready_checkpoints(self) -> list[Checkpoint]:
        """Checkpoints whose prerequisites are all passing and that need verification."""
        ready: list[Checkpoint] = []
        for cp_id in sorted(self.checkpoints):
            cp = self.checkpoints[cp_id]
            if cp.status == "passing":
                continue
            if all(
                dep in self.checkpoints and self.checkpoints[dep].status == "passing"
                for dep in cp.depends_on
            ):
                ready.append(cp)
        return ready

    def begin_trial(
        self,
        target_checkpoint: str,
        *,
        hypothesis: str,
        project_dir: Path,
        tracked_files: list[str],
        studio_snapshot: dict[str, Any] | None = None,
    ) -> RepairTrial:
        """Snapshot files & optional Studio subtree and lock passing checkpoints as protected controls."""
        if target_checkpoint not in self.checkpoints:
            raise KeyError(f"Unknown checkpoint: {target_checkpoint}")
        trial_id = f"trial-{len(self.trials) + 1:03d}"
        snap_root = self.state_path.parent / "snapshots" / trial_id
        files_dir = snap_root / "files"
        files_dir.mkdir(parents=True, exist_ok=True)

        manifest: list[dict[str, Any]] = []
        for rel in tracked_files:
            src = (project_dir / rel).resolve()
            if src.is_file():
                dst = files_dir / rel
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dst)
                manifest.append({"rel": rel, "existed": True})
            else:
                manifest.append({"rel": rel, "existed": False})

        (snap_root / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        if studio_snapshot is not None:
            (snap_root / "studio.json").write_text(json.dumps(studio_snapshot, indent=2), encoding="utf-8")

        protected = [cp.id for cp in self.checkpoints.values() if cp.status == "passing"]
        trial = RepairTrial(
            trial_id=trial_id,
            target_checkpoint=target_checkpoint,
            hypothesis=hypothesis,
            protected_checkpoints=protected,
            snapshot_dir=str(snap_root),
            created_at=_now(),
        )
        self.trials.append(trial)
        return trial

    def commit_or_rollback(
        self,
        trial_id: str,
        *,
        results: dict[str, bool],
        project_dir: Path,
        studio_restore_fn: Any | None = None,
    ) -> dict[str, Any]:
        """Retain edits iff target and every protected checkpoint passed; otherwise restore snapshot."""
        trial = next((t for t in self.trials if t.trial_id == trial_id), None)
        if trial is None:
            raise KeyError(f"Unknown trial: {trial_id}")
        if trial.status != "active":
            raise ValueError(f"Trial {trial_id} is already {trial.status}.")

        required = [trial.target_checkpoint, *trial.protected_checkpoints]
        failed = [cp_id for cp_id in required if results.get(cp_id) is not True]
        if not failed:
            trial.status = "committed"
            trial.outcome_note = f"Target and {len(trial.protected_checkpoints)} protected check(s) passed."
            for cp_id in required:
                if cp_id in self.checkpoints:
                    self.mark_result(cp_id, passed=True, project_dir=project_dir)
            return {"committed": True, "rolled_back": False, "failed": [], "trial": trial.to_dict()}

        # Roll back files (and Studio snapshot if callback provided).
        snap_root = Path(trial.snapshot_dir)
        manifest = json.loads((snap_root / "manifest.json").read_text(encoding="utf-8"))
        for entry in manifest:
            rel = entry["rel"]
            target = (project_dir / rel).resolve()
            if entry["existed"]:
                backup = snap_root / "files" / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(backup, target)
            elif target.is_file():
                target.unlink()

        studio_file = snap_root / "studio.json"
        if studio_restore_fn is not None and studio_file.is_file():
            studio_restore_fn(json.loads(studio_file.read_text(encoding="utf-8")))

        trial.status = "rolled_back"
        trial.outcome_note = f"Rolled back; failed checks: {', '.join(failed)}"
        return {"committed": False, "rolled_back": True, "failed": failed, "trial": trial.to_dict()}


def compute_fingerprint(
    checkpoint: Checkpoint,
    *,
    project_dir: Path | None = None,
    studio_hashes: dict[str, str] | None = None,
) -> str:
    """Deterministic SHA-256 fingerprint across mapped files and Studio subtree hashes."""
    hasher = hashlib.sha256()
    for rel in sorted(checkpoint.files):
        hasher.update(f"file:{rel}\0".encode())
        if project_dir is not None:
            path = (project_dir / rel).resolve()
            if path.is_file():
                hasher.update(path.read_bytes())
            else:
                hasher.update(b"<missing>")
    for spath in sorted(checkpoint.studio_paths):
        val = (studio_hashes or {}).get(spath, "<unknown>")
        hasher.update(f"studio:{spath}={val}\0".encode())
    for dep in sorted(checkpoint.depends_on):
        hasher.update(f"dep:{dep}\0".encode())
    return hasher.hexdigest()[:16]


def _now() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")
