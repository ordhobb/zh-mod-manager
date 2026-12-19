"""Persistent configuration (Mods/_manager/config.json)."""

from __future__ import annotations

import json
import logging
import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from core.fs_ops import atomic_write_json, path_lexists
from core.paths import get_os_key, logical_big_key, to_long_path

CONFIG_SCHEMA_VERSION = 2

DEFAULT_LINUX_CMD = (
    'flatpak run --filesystem="{game_root}" '
    '--env=CNC_GENERALS_INSTALLPATH="{game_root}" '
    "com.fbraz3.GeneralsXZH -win"
)
DEFAULT_WINDOWS_EXE = "generals.exe"
DEFAULT_WINDOWS_CMD = f'"{{game_root}}\\{DEFAULT_WINDOWS_EXE}" -win'


@dataclass
class AppConfig:
    """User settings and per-mod top-level & nested-.big file selections."""

    schema_version: int = CONFIG_SCHEMA_VERSION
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
    # Storing only deselected entries guarantees new entries default to selected.
    file_selections: dict[str, dict[str, list[str]]] = field(default_factory=dict)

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
            # Fallback: replace the trailing executable name right after {game_root}\
            self.launch_commands["windows"] = re.sub(
                r"(\{game_root\}[\\/])([^\"'\s]+)",
                lambda m: f"{m.group(1)}{cleaned}",
                cmd,
                count=1,
            )

    def get_deselected_entries(self, mod_name: str, current_entries: list[str]) -> set[str]:
        """Return currently existing top-level entries marked deselected for mod_name."""
        raw = self.file_selections.get(mod_name, {}).get("deselected", [])
        present = {logical_big_key(e) for e in current_entries}
        return {logical_big_key(entry) for entry in raw if logical_big_key(entry) in present}

    def get_effective_selection(self, mod_name: str, current_entries: list[str]) -> list[str]:
        """Return the ordered list of selected top-level entries for mod_name.

        New entries not previously recorded default to selected.
        Missing entries are automatically ignored.
        """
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

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "launch_commands": {
                "linux": self.launch_commands.get("linux", DEFAULT_LINUX_CMD),
                "windows": self.launch_commands.get("windows", DEFAULT_WINDOWS_CMD),
            },
            "windows_executable": self.windows_executable,
            "wait_for_process": self.wait_for_process,
            "wait_for_process_timeout_sec": int(self.wait_for_process_timeout_sec),
            "dry_run": bool(self.dry_run),
            "file_selections": self.file_selections,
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
        try:
            timeout_sec = max(1, int(data.get("wait_for_process_timeout_sec", 30)))
        except (TypeError, ValueError):
            timeout_sec = 30
        return cls(
            schema_version=int(data.get("schema_version", 1)),
            launch_commands=launch_commands,
            windows_executable=str(data.get("windows_executable", DEFAULT_WINDOWS_EXE)),
            wait_for_process=str(data.get("wait_for_process", "")),
            wait_for_process_timeout_sec=timeout_sec,
            dry_run=bool(data.get("dry_run", False)),
            file_selections=file_selections,
        )


def load_config(path: Path) -> AppConfig:
    """Load config.json, returning defaults (schema v2) if it does not exist yet."""
    if not path_lexists(path):
        return AppConfig()
    with open(to_long_path(path), "r", encoding="utf-8") as handle:
        data = json.load(handle)
    if not isinstance(data, dict):
        return AppConfig()
    return AppConfig.from_dict(data)


def save_config(path: Path, config: AppConfig) -> None:
    """Persist config.json atomically at the current schema version."""
    config.schema_version = CONFIG_SCHEMA_VERSION
    atomic_write_json(path, config.to_dict())


def migrate_config_if_needed(
    path: Path,
    logger: Optional[logging.Logger] = None,
) -> tuple[AppConfig, bool]:
    """Upgrade an older config.json to schema v2, preserving a .old backup first.

    Returns (config, migrated). Never overwrites an existing config.json.old.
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
