"""One-time Prepare / Re-sync logic copying missing original files into a mod folder."""

from __future__ import annotations

import json
import logging
import os
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from core.config import AppConfig
from core.errors import PreflightError
from core.fs_ops import atomic_write_json, match_entry_name, path_lexists, safe_copy2
from core.manifest import utc_now_iso
from core.paths import BACKUP_SUFFIX, AppPaths, is_big_filename, to_long_path
from core.scanner import (
    detect_case_warnings,
    list_game_root_entries,
    list_mod_top_level_entries,
)

PREPARED_SCHEMA_VERSION = 2

# callback(current_index, total_count, current_relative_path)
ProgressCallback = Callable[[int, int, str], None]


@dataclass
class PreparedRecord:
    """Contents of Mods/<ModName>/.modmgr_prepared.json."""

    schema_version: int = PREPARED_SCHEMA_VERSION
    mod_name: str = ""
    prepared_at: str = ""
    last_synced_at: str = ""
    filler_files: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "mod_name": self.mod_name,
            "prepared_at": self.prepared_at,
            "last_synced_at": self.last_synced_at,
            "filler_files": sorted(set(self.filler_files)),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any], mod_name: str) -> PreparedRecord:
        raw_files = data.get("filler_files", [])
        fillers = [str(f) for f in raw_files] if isinstance(raw_files, list) else []
        return cls(
            schema_version=int(data.get("schema_version", 1)),
            mod_name=str(data.get("mod_name", mod_name)),
            prepared_at=str(data.get("prepared_at", "")),
            last_synced_at=str(data.get("last_synced_at", "")),
            filler_files=sorted(set(fillers)),
        )


@dataclass
class PrepareResult:
    """Summary returned by prepare_mod / re-sync."""

    mod_name: str
    copied_count: int
    already_present_count: int
    skipped_symlinks: int
    case_warnings: list[str]
    dry_run: bool
    is_resync: bool
    skipped_locked_folders: list[str] = field(default_factory=list)


def load_prepared_record(prepared_path: Path, mod_name: str = "") -> Optional[PreparedRecord]:
    """Load .modmgr_prepared.json (supports both v1 and v2) if it exists and is valid."""
    if not path_lexists(prepared_path):
        return None
    try:
        with open(to_long_path(prepared_path), "r", encoding="utf-8") as handle:
            data = json.load(handle)
        if not isinstance(data, dict):
            return None
        return PreparedRecord.from_dict(data, mod_name=mod_name)
    except Exception:
        return None


def prepare_mod(
    paths: AppPaths,
    mod_name: str,
    *,
    config: Optional[AppConfig] = None,
    logger: Optional[logging.Logger] = None,
    progress_cb: Optional[ProgressCallback] = None,
    case_sensitive: Optional[bool] = None,
) -> PrepareResult:
    """Prepare or re-sync a mod folder by copying missing original files.

    - Only walks top-level folders in Mods/<mod_name>/ that match an original folder in GameRoot.
    - Never overwrites files already present in the mod folder (mod files always win).
    - Uses real file copies (shutil.copy2), never symlinks (for Flatpak compatibility).
    - Filler copies of original '.big' files are written as '<name>.big.OFF' so the game
      never loads them while the mod is disabled.
    - Treats 'X.big' and 'X.big.OFF' as the same logical file when checking what is missing.
    - Does not follow symlinks; logs and skips them.
    - Emits non-blocking case-mismatch warnings on Linux.
    - Records every copied filler file in Mods/<mod_name>/.modmgr_prepared.json.
    """
    dry_run = bool(config.dry_run) if config is not None else False
    mod_dir = paths.mod_dir(mod_name)
    if not mod_dir.is_dir():
        raise PreflightError(f"Mod folder does not exist: {mod_dir}")

    prepared_path = paths.prepared_path(mod_name)
    existing_record = load_prepared_record(prepared_path, mod_name=mod_name)
    is_resync = existing_record is not None
    existing_fillers = set(existing_record.filler_files) if existing_record else set()

    game_entries = list_game_root_entries(paths.game_root)
    mod_entries = list_mod_top_level_entries(mod_dir)

    case_warnings = detect_case_warnings(
        mod_entries, game_entries, case_sensitive=case_sensitive
    )
    if logger:
        for warn in case_warnings:
            logger.warning("[%s] %s", mod_name, warn)

    # First pass: collect missing files so progress reporting has an exact total.
    to_copy: list[tuple[Path, Path, str]] = []
    already_present = 0
    skipped_symlinks = 0
    skipped_locked: list[str] = []
    locked_set = set(config.get_locked_folders(mod_name)) if config is not None else set()

    for entry_name in mod_entries:
        mod_entry = mod_dir / entry_name
        if os.path.islink(to_long_path(mod_entry)):
            skipped_symlinks += 1
            if logger:
                logger.warning("[%s] Skipping top-level symlink: %s", mod_name, mod_entry)
            continue
        if not mod_entry.is_dir():
            continue

        # Exact, case-sensitive locked-folder skip (Feature 6).
        if entry_name in locked_set:
            skipped_locked.append(entry_name)
            if logger:
                prefix = "[DRY RUN] " if dry_run else ""
                logger.info(
                    "%s[%s] Skipping locked folder '%s'.",
                    prefix,
                    mod_name,
                    entry_name,
                )
            continue

        matched_game_name = match_entry_name(
            entry_name, game_entries, case_sensitive=case_sensitive
        )
        if matched_game_name is None:
            continue

        orig_dir = paths.game_root / matched_game_name
        if os.path.islink(to_long_path(orig_dir)):
            skipped_symlinks += 1
            if logger:
                logger.warning("[%s] Skipping symlinked game folder: %s", mod_name, orig_dir)
            continue
        if not orig_dir.is_dir():
            if logger:
                logger.warning(
                    "[%s] Type mismatch: mod entry '%s' is a folder, "
                    "but game entry '%s' is a file. Nothing copied for it.",
                    mod_name,
                    entry_name,
                    matched_game_name,
                )
            continue

        orig_long = to_long_path(orig_dir)
        for root, dirs, files in os.walk(orig_long, followlinks=False):
            root_path = Path(root)
            kept_dirs: list[str] = []
            for dname in sorted(dirs):
                dpath = root_path / dname
                if os.path.islink(dpath):
                    skipped_symlinks += 1
                    if logger:
                        logger.warning("[%s] Skipping symlink directory: %s", mod_name, dpath)
                    continue
                kept_dirs.append(dname)
            dirs[:] = kept_dirs

            for fname in sorted(files):
                src = root_path / fname
                if os.path.islink(src):
                    skipped_symlinks += 1
                    if logger:
                        logger.warning("[%s] Skipping symlink file: %s", mod_name, src)
                    continue
                rel_in_folder = os.path.relpath(src, orig_long).replace(os.sep, "/")

                if is_big_filename(fname):
                    # Treat 'X.big' and 'X.big.OFF' as the same logical file; write fillers as '.OFF'.
                    dst_live = mod_entry / Path(*rel_in_folder.split("/"))
                    rel_off = f"{rel_in_folder}{BACKUP_SUFFIX}"
                    dst_off = mod_entry / Path(*rel_off.split("/"))
                    if path_lexists(dst_live) or path_lexists(dst_off):
                        already_present += 1
                    else:
                        to_copy.append((src, dst_off, f"{entry_name}/{rel_off}"))
                else:
                    dst = mod_entry / Path(*rel_in_folder.split("/"))
                    rel_key = f"{entry_name}/{rel_in_folder}"
                    if path_lexists(dst):
                        already_present += 1
                    else:
                        to_copy.append((src, dst, rel_key))

    total = len(to_copy)
    copied_fillers: list[str] = []

    if logger:
        action = "Re-syncing" if is_resync else "Preparing"
        prefix = "[DRY RUN] " if dry_run else ""
        if skipped_locked:
            logger.info(
                "%s[%s] Skipped %d locked folder(s): %s",
                prefix,
                mod_name,
                len(skipped_locked),
                ", ".join(skipped_locked),
            )
        logger.info(
            "%s%s mod '%s': %d file(s) to copy, %d already present.",
            prefix,
            action,
            mod_name,
            total,
            already_present,
        )

    for idx, (src, dst, rel_key) in enumerate(to_copy, start=1):
        safe_copy2(src, dst, dry_run=dry_run, logger=logger)
        copied_fillers.append(rel_key)
        if progress_cb is not None:
            progress_cb(idx, total, rel_key)

    if total == 0 and progress_cb is not None:
        progress_cb(0, 0, "")

    if not dry_run:
        now = utc_now_iso()
        record = PreparedRecord(
            schema_version=PREPARED_SCHEMA_VERSION,
            mod_name=mod_name,
            prepared_at=(
                existing_record.prepared_at
                if existing_record and existing_record.prepared_at
                else now
            ),
            last_synced_at=now,
            filler_files=sorted(existing_fillers | set(copied_fillers)),
        )
        atomic_write_json(prepared_path, record.to_dict())
        if logger:
            logger.info(
                "Saved preparation record for '%s' (%d copied now, %d total filler files).",
                mod_name,
                len(copied_fillers),
                len(record.filler_files),
            )
    elif logger:
        logger.info(
            "[DRY RUN] Would write '%s' with %d new filler file(s).",
            prepared_path,
            len(copied_fillers),
        )

    return PrepareResult(
        mod_name=mod_name,
        copied_count=len(copied_fillers),
        already_present_count=already_present,
        skipped_symlinks=skipped_symlinks,
        case_warnings=case_warnings,
        dry_run=dry_run,
        is_resync=is_resync,
        skipped_locked_folders=skipped_locked,
    )
