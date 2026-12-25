"""Atomic state manifest (state.json) and directory baseline sidecar."""

from __future__ import annotations

import json
import logging
import os
import shutil
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from core.errors import CorruptStateError
from core.fs_ops import atomic_write_json, path_lexists, refresh_old_backup
from core.paths import MODS_DIR_NAME, to_long_path

STATE_SCHEMA_VERSION = 3
BASELINE_SCHEMA_VERSION = 2

VALID_STATES = frozenset({"clean", "activating", "active", "restoring"})
VALID_OP_TYPES = frozenset(
    {
        "disable_original",
        "rename_original",
        "move_mod_in",
        "hide_mod_big",
        "hide_original_big",
        "enable_big",
        "enable_nested_big",
    }
)
VALID_OP_STATUSES = frozenset({"pending", "done"})


def utc_now_iso() -> str:
    """Return the current UTC timestamp in ISO-8601 format."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass
class Operation:
    """Single reversible filesystem operation recorded in state.json."""

    id: int
    type: str
    entry_name: str
    is_dir: bool
    src: str
    dst: str
    status: str = "pending"

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "type": self.type,
            "entry_name": self.entry_name,
            "is_dir": self.is_dir,
            "src": self.src,
            "dst": self.dst,
            "status": self.status,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Operation:
        if not isinstance(data, dict):
            raise ValueError("Operation entry must be a JSON object.")
        op_type = str(data["type"])
        op_status = str(data["status"])
        if op_type not in VALID_OP_TYPES:
            raise ValueError(f"Unknown operation type: {op_type!r}")
        if op_status not in VALID_OP_STATUSES:
            raise ValueError(f"Unknown operation status: {op_status!r}")
        return cls(
            id=int(data["id"]),
            type=op_type,
            entry_name=str(data["entry_name"]),
            is_dir=bool(data["is_dir"]),
            src=str(data["src"]),
            dst=str(data["dst"]),
            status=op_status,
        )


@dataclass
class AutoHideEntry:
    """Audit record for a '.big' -> '.big.OFF' rename performed under Mods/."""

    id: int
    src: str
    dst: str
    status: str = "pending"
    timestamp: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "src": self.src,
            "dst": self.dst,
            "status": self.status,
            "timestamp": self.timestamp,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> AutoHideEntry:
        if not isinstance(data, dict):
            raise ValueError("auto_hidden entry must be a JSON object.")
        status = str(data.get("status", "done"))
        if status not in VALID_OP_STATUSES:
            raise ValueError(f"Unknown auto_hidden status: {status!r}")
        return cls(
            id=int(data["id"]),
            src=str(data["src"]),
            dst=str(data["dst"]),
            status=status,
            timestamp=str(data.get("timestamp", "")),
        )


@dataclass
class ManifestState:
    """Persistent crash-recovery state stored in Mods/_manager/state.json."""

    schema_version: int = STATE_SCHEMA_VERSION
    status: str = "clean"
    active_mod: Optional[str] = None
    started_at: Optional[str] = None
    updated_at: Optional[str] = None
    operations: list[Operation] = field(default_factory=list)
    # Persistent ledger of app-created '.big.OFF' renames under Mods/.
    # Kept separate from `operations` so auto-hiding does not mark state dirty.
    auto_hidden: list[AutoHideEntry] = field(default_factory=list)

    @property
    def is_clean(self) -> bool:
        """True only when no mod is active and no unfinished operations exist."""
        return self.status == "clean" and len(self.operations) == 0

    @property
    def is_interrupted(self) -> bool:
        """True when activation or restoration was interrupted mid-flight."""
        return self.status in ("activating", "restoring")

    def app_hidden_dst_set(self) -> set[str]:
        """Return relative POSIX paths of all '.big.OFF' files created by auto-hide."""
        return {entry.dst for entry in self.auto_hidden if entry.status == "done"}

    def record_auto_hidden_done(self, src: str, dst: str) -> None:
        """Ensure an app-created '.big.OFF' path is tracked in auto_hidden."""
        if dst in self.app_hidden_dst_set():
            return
        next_id = max((e.id for e in self.auto_hidden), default=0) + 1
        self.auto_hidden.append(
            AutoHideEntry(
                id=next_id,
                src=src,
                dst=dst,
                status="done",
                timestamp=utc_now_iso(),
            )
        )

    def remove_auto_hidden_for_dsts(self, dsts: set[str]) -> int:
        """Remove auto_hidden entries whose dst is in dsts. Returns removed count."""
        before = len(self.auto_hidden)
        self.auto_hidden = [e for e in self.auto_hidden if e.dst not in dsts]
        return before - len(self.auto_hidden)

    @staticmethod
    def _extract_mod_name_from_rel(rel_posix: str) -> Optional[str]:
        """Extract '<ModName>' from 'Mods/<ModName>/...' if present."""
        prefix = f"{MODS_DIR_NAME}/"
        if not rel_posix.startswith(prefix):
            return None
        rest = rel_posix[len(prefix) :]
        mod_name = rest.split("/", 1)[0]
        if not mod_name or mod_name == "_manager":
            return None
        return mod_name

    def referenced_mod_names(self) -> set[str]:
        """Return every mod name referenced in active_mod, operations, or auto_hidden."""
        names: set[str] = set()
        if self.active_mod:
            names.add(self.active_mod)
        for op in self.operations:
            for p in (op.src, op.dst):
                m = self._extract_mod_name_from_rel(p)
                if m:
                    names.add(m)
        for entry in self.auto_hidden:
            for p in (entry.src, entry.dst):
                m = self._extract_mod_name_from_rel(p)
                if m:
                    names.add(m)
        return names

    def operations_referencing_mod(self, mod_name: str) -> list[Operation]:
        """Return any active/pending operations touching Mods/<mod_name>/ or owned by mod_name."""
        if self.active_mod == mod_name and self.operations:
            return list(self.operations)
        prefix = f"{MODS_DIR_NAME}/{mod_name}/"
        return [
            op
            for op in self.operations
            if op.src.startswith(prefix) or op.dst.startswith(prefix)
        ]

    def rename_mod_history(self, old_name: str, new_name: str) -> None:
        """Update auto_hidden history paths from Mods/<old_name>/ to Mods/<new_name>/."""
        old_prefix = f"{MODS_DIR_NAME}/{old_name}/"
        new_prefix = f"{MODS_DIR_NAME}/{new_name}/"
        for entry in self.auto_hidden:
            if entry.src.startswith(old_prefix):
                entry.src = new_prefix + entry.src[len(old_prefix) :]
            if entry.dst.startswith(old_prefix):
                entry.dst = new_prefix + entry.dst[len(old_prefix) :]
        if self.active_mod == old_name:
            self.active_mod = new_name

    def delete_mod_history(self, mod_name: str) -> int:
        """Remove auto_hidden history entries referencing Mods/<mod_name>/. Returns removed count."""
        prefix = f"{MODS_DIR_NAME}/{mod_name}/"
        before = len(self.auto_hidden)
        self.auto_hidden = [
            e
            for e in self.auto_hidden
            if not (e.src.startswith(prefix) or e.dst.startswith(prefix))
        ]
        return before - len(self.auto_hidden)

    def clone(self) -> ManifestState:
        """Return a deep copy of this ManifestState."""
        return ManifestState.from_dict(self.to_dict())

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "status": self.status,
            "active_mod": self.active_mod,
            "started_at": self.started_at,
            "updated_at": self.updated_at,
            "operations": [op.to_dict() for op in self.operations],
            "auto_hidden": [entry.to_dict() for entry in self.auto_hidden],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ManifestState:
        if not isinstance(data, dict):
            raise ValueError("state.json root must be a JSON object.")
        status = str(data.get("status", ""))
        if status not in VALID_STATES:
            raise ValueError(f"Invalid state status: {status!r}")
        raw_ops = data.get("operations", [])
        if not isinstance(raw_ops, list):
            raise ValueError("state.json 'operations' must be a list.")
        operations = [Operation.from_dict(item) for item in raw_ops]

        raw_hidden = data.get("auto_hidden", [])
        if raw_hidden is None:
            raw_hidden = []
        if not isinstance(raw_hidden, list):
            raise ValueError("state.json 'auto_hidden' must be a list.")
        auto_hidden = [AutoHideEntry.from_dict(item) for item in raw_hidden]

        active_mod = data.get("active_mod")
        return cls(
            schema_version=int(data.get("schema_version", 1)),
            status=status,
            active_mod=str(active_mod) if active_mod is not None else None,
            started_at=str(data["started_at"]) if data.get("started_at") else None,
            updated_at=str(data["updated_at"]) if data.get("updated_at") else None,
            operations=operations,
            auto_hidden=auto_hidden,
        )


def clean_state(auto_hidden: Optional[list[AutoHideEntry]] = None) -> ManifestState:
    """Create a fresh clean manifest state, preserving the auto_hidden audit ledger."""
    return ManifestState(
        schema_version=STATE_SCHEMA_VERSION,
        status="clean",
        active_mod=None,
        started_at=None,
        updated_at=utc_now_iso(),
        operations=[],
        auto_hidden=list(auto_hidden) if auto_hidden else [],
    )


def load_state(path: Path) -> ManifestState:
    """Load state.json. Returns clean state if missing.

    If state.json exists but is corrupt, copies it to a timestamped backup and
    raises CorruptStateError without overwriting the original file.
    """
    if not path_lexists(path):
        return clean_state()
    try:
        with open(to_long_path(path), "r", encoding="utf-8") as handle:
            data = json.load(handle)
        return ManifestState.from_dict(data)
    except Exception as exc:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        backup_path = path.with_name(f"state.corrupt.{stamp}.json")
        try:
            if not path_lexists(backup_path):
                shutil.copy2(to_long_path(path), to_long_path(backup_path))
        except OSError:
            pass
        raise CorruptStateError(
            f"state.json is corrupted ({path}): {exc}. "
            f"A backup copy was preserved at {backup_path}. Manual inspection required."
        ) from exc


def save_state(
    path: Path,
    state: ManifestState,
    *,
    backup_old: bool = False,
) -> None:
    """Persist state.json atomically with updated UTC timestamp."""
    if backup_old:
        refresh_old_backup(path)
    state.schema_version = STATE_SCHEMA_VERSION
    state.updated_at = utc_now_iso()
    atomic_write_json(path, state.to_dict())


def migrate_state_if_needed(
    path: Path,
    logger: Optional[logging.Logger] = None,
) -> tuple[ManifestState, bool]:
    """Upgrade an older state.json (v1/v2) to schema v3, backing up to state.json.old first.

    Preserves any in-flight operations (including legacy '.modmgr_bak' entries) untouched.
    Never overwrites an existing state.json.old during migration.
    """
    if not path_lexists(path):
        return clean_state(), False

    state = load_state(path)
    if state.schema_version >= STATE_SCHEMA_VERSION:
        return state, False

    old_version = state.schema_version
    backup_path = path.with_name(f"{path.name}.old")
    if not path_lexists(backup_path):
        shutil.copy2(to_long_path(path), to_long_path(backup_path))
        if logger:
            logger.info(
                "Backed up old state.json (v%d) to '%s'.",
                old_version,
                backup_path,
            )
    elif logger:
        logger.warning(
            "State backup '%s' already exists; preserving it untouched.",
            backup_path,
        )

    state.schema_version = STATE_SCHEMA_VERSION
    save_state(path, state)
    if logger:
        logger.info(
            "Migrated state.json from schema v%d to v%d.",
            old_version,
            STATE_SCHEMA_VERSION,
        )
    return state, True


@dataclass
class ActiveBaseline:
    """Snapshot of files present in moved-in directories prior to game launch."""

    schema_version: int = BASELINE_SCHEMA_VERSION
    active_mod: str = ""
    captured_at: str = ""
    # Maps top-level directory name -> sorted list of POSIX relative file paths inside it.
    directories: dict[str, list[str]] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "active_mod": self.active_mod,
            "captured_at": self.captured_at,
            "directories": self.directories,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ActiveBaseline:
        raw_dirs = data.get("directories", {})
        directories: dict[str, list[str]] = {}
        if isinstance(raw_dirs, dict):
            for name, files in raw_dirs.items():
                if isinstance(files, list):
                    directories[str(name)] = [str(f) for f in files]
        return cls(
            schema_version=int(data.get("schema_version", 1)),
            active_mod=str(data.get("active_mod", "")),
            captured_at=str(data.get("captured_at", "")),
            directories=directories,
        )


def save_baseline(path: Path, active_mod: str, directories: dict[str, list[str]]) -> None:
    """Write active_baseline.json atomically."""
    baseline = ActiveBaseline(
        active_mod=active_mod,
        captured_at=utc_now_iso(),
        directories=directories,
    )
    atomic_write_json(path, baseline.to_dict())


def load_baseline(path: Path) -> Optional[ActiveBaseline]:
    """Load active_baseline.json if present and valid; otherwise return None."""
    if not path_lexists(path):
        return None
    try:
        with open(to_long_path(path), "r", encoding="utf-8") as handle:
            data = json.load(handle)
        if not isinstance(data, dict):
            return None
        return ActiveBaseline.from_dict(data)
    except Exception:
        return None


def clear_baseline(path: Path) -> None:
    """Reset the manager's transient baseline file after a clean restore."""
    if path_lexists(path):
        try:
            os.remove(to_long_path(path))
        except OSError:
            atomic_write_json(path, ActiveBaseline().to_dict())
