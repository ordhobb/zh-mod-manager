"""Persistent configuration (Mods/_manager/config.json, schema v3)."""

from __future__ import annotations

import json
import logging
import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any, Optional

from core.errors import ValidationError
from core.fs_ops import atomic_write_json, path_lexists, refresh_old_backup
from core.paths import get_os_key, logical_big_key, to_long_path

CONFIG_SCHEMA_VERSION = 3

DEFAULT_LINUX_CMD = (
    'flatpak run --filesystem="{game_root}" '
    '--env=CNC_GENERALS_INSTALLPATH="{game_root}" '
    "com.fbraz3.GeneralsXZH -win"
)
DEFAULT_WINDOWS_EXE = "generals.exe"
DEFAULT_WINDOWS_CMD = f'"{{game_root}}\\{DEFAULT_WINDOWS_EXE}" -win'


def _normalize_rel_posix(raw_path: str) -> str:
    """Validate and normalize a relative POSIX path."""
    cleaned = raw_path.replace("\\", "/").strip("/")
    pure = PurePosixPath(cleaned)
    if not cleaned or cleaned == "." or pure.is_absolute() or ".." in pure.parts:
        raise ValidationError(f"Unsafe or invalid relative path: {raw_path!r}")
    return pure.as_posix()


@dataclass
class AppConfig:
    """User settings and per-mod configuration (selections, locks, disable lists, undo)."""

    schema_version: int = CONFIG_SCHEMA_VERSION
    last_used_mod: Optional[str] = None
    launch_commands: dict[str, str] = field(
        default_factory=lambda: {
            "linux": DEFAULT_LINUX_CMD,
            "windows": DEFAULT_WINDOWS_CMD,
        }
    )
    windows_executable: str = DEFAULT_WINDOWS_EXE
    wait_for_process: str = ""
    wait_for_process_timeout_sec: int = 30
    dry_run: bool = False
    # Maps mod_name -> {
    #   "deselected": [logical top-level entry names],
    #   "deselected_nested_bigs": [logical relative POSIX paths like "Data/Extra.big"],
    # }.
    file_selections: dict[str, dict[str, list[str]]] = field(default_factory=dict)
    # Maps mod_name -> sorted relative POSIX paths in GameRoot to disable with '.OFF' while active.
    disable_original: dict[str, list[str]] = field(default_factory=dict)
    # Maps mod_name -> sorted exact, case-sensitive top-level folder names protected from Prepare/Re-sync.
    locked_folders: dict[str, list[str]] = field(default_factory=dict)
    # Maps mod_name -> {"timestamp": str, "renames": [{"from": rel_old, "to": rel_new}]}.
    make_big_undo: dict[str, dict[str, Any]] = field(default_factory=dict)

    def get_launch_command(self, os_key: Optional[str] = None) -> str:
        """Return the raw launch command template for the given OS key."""
        key = get_os_key() if os_key is None else os_key
        if key == "windows":
            return self.launch_commands.get("windows", DEFAULT_WINDOWS_CMD)
        return self.launch_commands.get("linux", DEFAULT_LINUX_CMD)

    def set_windows_executable(self, exe_name: str) -> None:
        """Update windows_executable and reflect it in the Windows launch command template."""
        cleaned = exe_name.strip()
        if not cleaned:
            return
        old_exe = self.windows_executable
        self.windows_executable = cleaned
        cmd = self.launch_commands.get("windows", DEFAULT_WINDOWS_CMD)
        if old_exe and old_exe in cmd:
            self.launch_commands["windows"] = cmd.replace(old_exe, cleaned, 1)
        else:
            self.launch_commands["windows"] = re.sub(
                r"(\{game_root\}[\\/])([^\"'\s]+)",
                lambda m: f"{m.group(1)}{cleaned}",
                cmd,
                count=1,
            )

    # --- Top-level & nested .big selections ---

    def get_deselected_entries(self, mod_name: str, current_entries: list[str]) -> set[str]:
        """Return currently existing top-level entries marked deselected for mod_name."""
        raw = self.file_selections.get(mod_name, {}).get("deselected", [])
        present = {logical_big_key(e) for e in current_entries}
        return {logical_big_key(entry) for entry in raw if logical_big_key(entry) in present}

    def get_effective_selection(self, mod_name: str, current_entries: list[str]) -> list[str]:
        """Return ordered list of selected top-level entries (new entries default selected)."""
        deselected = self.get_deselected_entries(mod_name, current_entries)
        return [entry for entry in current_entries if logical_big_key(entry) not in deselected]

    def get_deselected_nested_bigs(
        self,
        mod_name: str,
        current_nested_bigs: list[str],
    ) -> set[str]:
        """Return currently existing nested .big logical paths marked deselected."""
        raw = self.file_selections.get(mod_name, {}).get("deselected_nested_bigs", [])
        present = {logical_big_key(p) for p in current_nested_bigs}
        return {logical_big_key(p) for p in raw if logical_big_key(p) in present}

    def get_effective_nested_bigs(
        self,
        mod_name: str,
        current_nested_bigs: list[str],
    ) -> list[str]:
        """Return selected nested .big logical paths (new files default to ticked)."""
        deselected = self.get_deselected_nested_bigs(mod_name, current_nested_bigs)
        return [
            logical_big_key(p)
            for p in current_nested_bigs
            if logical_big_key(p) not in deselected
        ]

    def set_mod_selection(
        self,
        mod_name: str,
        selected_entries: list[str],
        current_entries: list[str],
        *,
        selected_nested_bigs: Optional[list[str]] = None,
        current_nested_bigs: Optional[list[str]] = None,
    ) -> None:
        """Persist a mod's top-level and optional nested-.big selections."""
        selected_set = {logical_big_key(e) for e in selected_entries}
        deselected = sorted(
            {
                logical_big_key(entry)
                for entry in current_entries
                if logical_big_key(entry) not in selected_set
            }
        )

        record: dict[str, list[str]] = {}
        if deselected:
            record["deselected"] = deselected

        if selected_nested_bigs is not None and current_nested_bigs is not None:
            sel_nested_set = {logical_big_key(p) for p in selected_nested_bigs}
            deselected_nested = sorted(
                {
                    logical_big_key(p)
                    for p in current_nested_bigs
                    if logical_big_key(p) not in sel_nested_set
                }
            )
            if deselected_nested:
                record["deselected_nested_bigs"] = deselected_nested
        else:
            existing_nested = self.file_selections.get(mod_name, {}).get(
                "deselected_nested_bigs", []
            )
            if existing_nested:
                record["deselected_nested_bigs"] = sorted(
                    {logical_big_key(p) for p in existing_nested}
                )

        if record:
            self.file_selections[mod_name] = record
        else:
            self.file_selections.pop(mod_name, None)

    def reset_mod_selection(self, mod_name: str) -> None:
        """Reset a mod's selection back to all top-level and nested-.big entries selected."""
        self.file_selections.pop(mod_name, None)

    def prune_mod_selection(
        self,
        mod_name: str,
        current_entries: list[str],
        current_nested_bigs: Optional[list[str]] = None,
    ) -> bool:
        """Drop missing entries from a mod's stored selection. Returns True if changed."""
        if mod_name not in self.file_selections:
            return False
        old_record = self.file_selections[mod_name]
        new_record: dict[str, list[str]] = {}

        present_top = {logical_big_key(e) for e in current_entries}
        old_top = old_record.get("deselected", [])
        new_top = sorted({logical_big_key(e) for e in old_top if logical_big_key(e) in present_top})
        if new_top:
            new_record["deselected"] = new_top

        old_nested = old_record.get("deselected_nested_bigs", [])
        if current_nested_bigs is not None:
            present_nested = {logical_big_key(p) for p in current_nested_bigs}
            new_nested = sorted(
                {
                    logical_big_key(p)
                    for p in old_nested
                    if logical_big_key(p) in present_nested
                }
            )
        else:
            new_nested = sorted({logical_big_key(p) for p in old_nested})
        if new_nested:
            new_record["deselected_nested_bigs"] = new_nested

        if new_record == old_record:
            return False
        if new_record:
            self.file_selections[mod_name] = new_record
        else:
            self.file_selections.pop(mod_name, None)
        return True

    # --- Disable original files (Feature 2) ---

    def get_disable_original(self, mod_name: str) -> list[str]:
        """Return the sorted list of relative GameRoot paths to disable for mod_name."""
        return list(self.disable_original.get(mod_name, []))

    def set_disable_original(self, mod_name: str, rel_paths: list[str]) -> None:
        """Save the per-mod list of original GameRoot relative paths to disable."""
        cleaned = sorted({_normalize_rel_posix(p) for p in rel_paths})
        if cleaned:
            self.disable_original[mod_name] = cleaned
        else:
            self.disable_original.pop(mod_name, None)

    # --- Locked folders (Feature 6) ---

    def get_locked_folders(self, mod_name: str) -> list[str]:
        """Return the sorted exact, case-sensitive list of locked top-level folder names."""
        return list(self.locked_folders.get(mod_name, []))

    def is_folder_locked(self, mod_name: str, folder_name: str) -> bool:
        """Return True if folder_name is locked for mod_name (exact case-sensitive match)."""
        return folder_name in self.locked_folders.get(mod_name, [])

    @staticmethod
    def _validate_top_level_folder_name(folder_name: str) -> str:
        if not folder_name or folder_name in {".", ".."}:
            raise ValidationError(f"Invalid folder name for lock: {folder_name!r}")
        if "/" in folder_name or "\\" in folder_name or "\x00" in folder_name:
            raise ValidationError(
                f"Only top-level folders can be locked (nested path rejected): {folder_name!r}"
            )
        return folder_name

    def set_locked_folders(self, mod_name: str, folder_names: list[str]) -> None:
        """Persist locked top-level folder names for mod_name."""
        cleaned = sorted({self._validate_top_level_folder_name(n) for n in folder_names})
        if cleaned:
            self.locked_folders[mod_name] = cleaned
        else:
            self.locked_folders.pop(mod_name, None)

    def toggle_locked_folder(self, mod_name: str, folder_name: str) -> bool:
        """Toggle the lock state of a top-level folder. Returns the new locked state."""
        valid = self._validate_top_level_folder_name(folder_name)
        current = set(self.locked_folders.get(mod_name, []))
        if valid in current:
            current.remove(valid)
            new_state = False
        else:
            current.add(valid)
            new_state = True
        if current:
            self.locked_folders[mod_name] = sorted(current)
        else:
            self.locked_folders.pop(mod_name, None)
        return new_state

    # --- Make as .big undo record (Feature 5) ---

    def get_make_big_undo(self, mod_name: str) -> Optional[dict[str, Any]]:
        """Return the last 'Make as .big' undo record for mod_name, if any."""
        rec = self.make_big_undo.get(mod_name)
        if not rec or not rec.get("renames"):
            return None
        return rec

    def set_make_big_undo(
        self,
        mod_name: str,
        timestamp: str,
        renames: list[dict[str, str]],
    ) -> None:
        """Store (replacing any previous record) the undo batch for 'Make as .big'."""
        if renames:
            self.make_big_undo[mod_name] = {
                "timestamp": timestamp,
                "renames": [{"from": r["from"], "to": r["to"]} for r in renames],
            }
        else:
            self.make_big_undo.pop(mod_name, None)

    def clear_make_big_undo(self, mod_name: str) -> None:
        """Clear the 'Make as .big' undo record for mod_name."""
        self.make_big_undo.pop(mod_name, None)

    # --- Per-mod lifecycle helpers (Features 1, 3, 4) ---

    def rename_mod_records(self, old_name: str, new_name: str) -> None:
        """Move every per-mod config record from old_name to new_name."""
        if old_name in self.file_selections:
            self.file_selections[new_name] = self.file_selections.pop(old_name)
        if old_name in self.disable_original:
            self.disable_original[new_name] = self.disable_original.pop(old_name)
        if old_name in self.locked_folders:
            self.locked_folders[new_name] = self.locked_folders.pop(old_name)
        if old_name in self.make_big_undo:
            self.make_big_undo[new_name] = self.make_big_undo.pop(old_name)
        if self.last_used_mod == old_name:
            self.last_used_mod = new_name

    def delete_mod_records(self, mod_name: str) -> bool:
        """Remove every per-mod config record for mod_name. Returns True if anything was removed."""
        removed = False
        if self.file_selections.pop(mod_name, None) is not None:
            removed = True
        if self.disable_original.pop(mod_name, None) is not None:
            removed = True
        if self.locked_folders.pop(mod_name, None) is not None:
            removed = True
        if self.make_big_undo.pop(mod_name, None) is not None:
            removed = True
        if self.last_used_mod == mod_name:
            self.last_used_mod = None
            removed = True
        return removed

    def all_referenced_mod_names(self) -> set[str]:
        """Return every mod name referenced anywhere in this config."""
        names: set[str] = set()
        names.update(self.file_selections.keys())
        names.update(self.disable_original.keys())
        names.update(self.locked_folders.keys())
        names.update(self.make_big_undo.keys())
        if self.last_used_mod:
            names.add(self.last_used_mod)
        return names

    def clone(self) -> AppConfig:
        """Return a deep copy of this AppConfig."""
        return AppConfig.from_dict(self.to_dict())

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "last_used_mod": self.last_used_mod,
            "launch_commands": {
                "linux": self.launch_commands.get("linux", DEFAULT_LINUX_CMD),
                "windows": self.launch_commands.get("windows", DEFAULT_WINDOWS_CMD),
            },
            "windows_executable": self.windows_executable,
            "wait_for_process": self.wait_for_process,
            "wait_for_process_timeout_sec": int(self.wait_for_process_timeout_sec),
            "dry_run": bool(self.dry_run),
            "file_selections": self.file_selections,
            "disable_original": self.disable_original,
            "locked_folders": self.locked_folders,
            "make_big_undo": self.make_big_undo,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> AppConfig:
        raw_cmds = data.get("launch_commands", {})
        launch_commands = {
            "linux": str(raw_cmds.get("linux", DEFAULT_LINUX_CMD)),
            "windows": str(raw_cmds.get("windows", DEFAULT_WINDOWS_CMD)),
        }

        raw_selections = data.get("file_selections", {})
        file_selections: dict[str, dict[str, list[str]]] = {}
        if isinstance(raw_selections, dict):
            for mod_name, entry in raw_selections.items():
                if not isinstance(entry, dict):
                    continue
                mod_rec: dict[str, list[str]] = {}
                if isinstance(entry.get("deselected"), list):
                    cleaned = sorted({logical_big_key(str(x)) for x in entry["deselected"]})
                    if cleaned:
                        mod_rec["deselected"] = cleaned
                if isinstance(entry.get("deselected_nested_bigs"), list):
                    cleaned_nested = sorted(
                        {logical_big_key(str(x)) for x in entry["deselected_nested_bigs"]}
                    )
                    if cleaned_nested:
                        mod_rec["deselected_nested_bigs"] = cleaned_nested
                if mod_rec:
                    file_selections[str(mod_name)] = mod_rec

        raw_disable = data.get("disable_original", {})
        disable_original: dict[str, list[str]] = {}
        if isinstance(raw_disable, dict):
            for mod_name, paths in raw_disable.items():
                if isinstance(paths, list):
                    cleaned_dis = sorted({str(p).replace("\\", "/").strip("/") for p in paths if str(p).strip()})
                    if cleaned_dis:
                        disable_original[str(mod_name)] = cleaned_dis

        raw_locked = data.get("locked_folders", {})
        locked_folders: dict[str, list[str]] = {}
        if isinstance(raw_locked, dict):
            for mod_name, folders in raw_locked.items():
                if isinstance(folders, list):
                    cleaned_lock = sorted(
                        {
                            str(f)
                            for f in folders
                            if str(f) and "/" not in str(f) and "\\" not in str(f)
                        }
                    )
                    if cleaned_lock:
                        locked_folders[str(mod_name)] = cleaned_lock

        raw_undo = data.get("make_big_undo", {})
        make_big_undo: dict[str, dict[str, Any]] = {}
        if isinstance(raw_undo, dict):
            for mod_name, rec in raw_undo.items():
                if not isinstance(rec, dict) or not isinstance(rec.get("renames"), list):
                    continue
                renames: list[dict[str, str]] = []
                for item in rec["renames"]:
                    if isinstance(item, dict) and "from" in item and "to" in item:
                        renames.append({"from": str(item["from"]), "to": str(item["to"])})
                if renames:
                    make_big_undo[str(mod_name)] = {
                        "timestamp": str(rec.get("timestamp", "")),
                        "renames": renames,
                    }

        last_used_raw = data.get("last_used_mod")
        last_used_mod = str(last_used_raw) if last_used_raw else None

        try:
            timeout_sec = max(1, int(data.get("wait_for_process_timeout_sec", 30)))
        except (TypeError, ValueError):
            timeout_sec = 30

        return cls(
            schema_version=int(data.get("schema_version", 1)),
            last_used_mod=last_used_mod,
            launch_commands=launch_commands,
            windows_executable=str(data.get("windows_executable", DEFAULT_WINDOWS_EXE)),
            wait_for_process=str(data.get("wait_for_process", "")),
            wait_for_process_timeout_sec=timeout_sec,
            dry_run=bool(data.get("dry_run", False)),
            file_selections=file_selections,
            disable_original=disable_original,
            locked_folders=locked_folders,
            make_big_undo=make_big_undo,
        )


def load_config(path: Path) -> AppConfig:
    """Load config.json, returning defaults (schema v3) if it does not exist yet."""
    if not path_lexists(path):
        return AppConfig()
    with open(to_long_path(path), "r", encoding="utf-8") as handle:
        data = json.load(handle)
    if not isinstance(data, dict):
        return AppConfig()
    return AppConfig.from_dict(data)


def save_config(
    path: Path,
    config: AppConfig,
    *,
    backup_old: bool = False,
) -> None:
    """Persist config.json atomically at the current schema version."""
    if backup_old:
        refresh_old_backup(path)
    config.schema_version = CONFIG_SCHEMA_VERSION
    atomic_write_json(path, config.to_dict())


def migrate_config_if_needed(
    path: Path,
    logger: Optional[logging.Logger] = None,
) -> tuple[AppConfig, bool]:
    """Upgrade an older config.json (v1/v2) to schema v3, preserving a .old backup first.

    Returns (config, migrated). Never overwrites an existing config.json.old during migration.
    """
    if not path_lexists(path):
        return AppConfig(), False

    config = load_config(path)
    if config.schema_version >= CONFIG_SCHEMA_VERSION:
        return config, False

    old_version = config.schema_version
    backup_path = path.with_name(f"{path.name}.old")
    if not path_lexists(backup_path):
        shutil.copy2(to_long_path(path), to_long_path(backup_path))
        if logger:
            logger.info(
                "Backed up old config.json (v%d) to '%s'.",
                old_version,
                backup_path,
            )
    elif logger:
        logger.warning(
            "Config backup '%s' already exists; preserving it untouched.",
            backup_path,
        )

    config.schema_version = CONFIG_SCHEMA_VERSION
    save_config(path, config)
    if logger:
        logger.info(
            "Migrated config.json from schema v%d to v%d.",
            old_version,
            CONFIG_SCHEMA_VERSION,
        )
    return config, True
