"""Helpers for hiding/tracking '.big' archives using the exact case-sensitive '.OFF' suffix."""

from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from core.config import AppConfig
from core.fs_ops import atomic_write_json, path_lexists, safe_move
from core.manifest import AutoHideEntry, load_state, save_state, utc_now_iso
from core.paths import (
    BACKUP_SUFFIX,
    MANAGER_DIR_NAME,
    MODS_DIR_NAME,
    AppPaths,
    is_big_filename,
    is_hidden_big_filename,
    to_long_path,
)


@dataclass
class AutoHideResult:
    """Summary returned by hide_bigs_in_mods."""

    hidden_count: int = 0
    skipped_collisions: list[str] = field(default_factory=list)
    skipped_due_to_state: bool = False
    dry_run: bool = False
    renamed_pairs: list[tuple[str, str]] = field(default_factory=list)


def find_live_bigs(folder: Path, logger: Optional[logging.Logger] = None) -> list[str]:
    """Return sorted POSIX relative paths of live '.big' files under folder.

    Does NOT follow symlinks. Ignores files ending in '.OFF' or '.off'.
    """
    if not folder.is_dir():
        return []

    base_long = to_long_path(folder)
    found: list[str] = []

    for root, dirs, files in os.walk(base_long, followlinks=False):
        root_path = Path(root)
        kept_dirs: list[str] = []
        for dname in sorted(dirs):
            dpath = root_path / dname
            if os.path.islink(dpath):
                if logger:
                    logger.warning("Skipping symlink directory while scanning .big files: %s", dpath)
                continue
            kept_dirs.append(dname)
        dirs[:] = kept_dirs

        for fname in sorted(files):
            fpath = root_path / fname
            if os.path.islink(fpath):
                if logger:
                    logger.warning("Skipping symlink file while scanning .big files: %s", fpath)
                continue
            if is_big_filename(fname):
                found.append(os.path.relpath(fpath, base_long).replace(os.sep, "/"))

    found.sort()
    return found


def find_nested_bigs(
    folder: Path,
    *,
    include_off: bool = True,
    logger: Optional[logging.Logger] = None,
) -> list[str]:
    """Return sorted POSIX relative paths of '.big' (and optionally '.big.OFF') files inside folder.

    Does NOT follow symlinks. Case-sensitive '.OFF' only (ignores '.off').
    """
    if not folder.is_dir():
        return []

    base_long = to_long_path(folder)
    found: list[str] = []

    for root, dirs, files in os.walk(base_long, followlinks=False):
        root_path = Path(root)
        kept_dirs: list[str] = []
        for dname in sorted(dirs):
            dpath = root_path / dname
            if os.path.islink(dpath):
                if logger:
                    logger.warning("Skipping symlink directory while scanning .big files: %s", dpath)
                continue
            kept_dirs.append(dname)
        dirs[:] = kept_dirs

        for fname in sorted(files):
            fpath = root_path / fname
            if os.path.islink(fpath):
                if logger:
                    logger.warning("Skipping symlink file while scanning .big files: %s", fpath)
                continue
            if is_big_filename(fname) or (include_off and is_hidden_big_filename(fname)):
                found.append(os.path.relpath(fpath, base_long).replace(os.sep, "/"))

    found.sort()
    return found


def load_filler_files_set(paths: AppPaths, mod_name: str) -> set[str]:
    """Return the filler_files set from Mods/<mod_name>/.modmgr_prepared.json."""
    prepared_path = paths.prepared_path(mod_name)
    if not path_lexists(prepared_path):
        return set()
    try:
        with open(to_long_path(prepared_path), "r", encoding="utf-8") as handle:
            data = json.load(handle)
        if isinstance(data, dict) and isinstance(data.get("filler_files"), list):
            return {str(x) for x in data["filler_files"]}
    except Exception:
        return set()
    return set()


def get_app_managed_hidden_rel_paths(
    paths: AppPaths,
    mod_name: str,
    app_hidden_dsts: set[str],
) -> set[str]:
    """Return relative POSIX paths (under Mods/<mod_name>/) of app-created '.big.OFF' files."""
    prefix = f"{MODS_DIR_NAME}/{mod_name}/"
    managed: set[str] = set()
    for dst in app_hidden_dsts:
        if dst.startswith(prefix):
            managed.add(dst[len(prefix) :])
    for filler in load_filler_files_set(paths, mod_name):
        if is_hidden_big_filename(filler):
            managed.add(filler)
    return managed


def update_prepared_filler_after_hide(
    paths: AppPaths,
    mod_name: str,
    old_rel: str,
    new_rel: str,
    logger: Optional[logging.Logger] = None,
) -> bool:
    """Update a mod's .modmgr_prepared.json filler entry from 'X.big' to 'X.big.OFF'."""
    prepared_path = paths.prepared_path(mod_name)
    if not path_lexists(prepared_path):
        return False
    try:
        with open(to_long_path(prepared_path), "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except Exception:
        return False
    if not isinstance(data, dict) or not isinstance(data.get("filler_files"), list):
        return False

    fillers = [str(f) for f in data["filler_files"]]
    if old_rel not in fillers:
        return False

    updated = sorted({new_rel if f == old_rel else f for f in fillers})
    data["filler_files"] = updated
    data["schema_version"] = 2
    atomic_write_json(prepared_path, data)
    if logger:
        logger.info(
            "[%s] Updated .modmgr_prepared.json filler record: '%s' -> '%s'.",
            mod_name,
            old_rel,
            new_rel,
        )
    return True


def hide_bigs_in_mods(
    paths: AppPaths,
    *,
    config: Optional[AppConfig] = None,
    logger: Optional[logging.Logger] = None,
    skip_mod: Optional[str] = None,
) -> AutoHideResult:
    """Append '.OFF' to every live '.big' under Mods/ outside the currently active mod.

    - Runs safely on startup, Refresh, after Add mod, and after Prepare/Re-sync.
    - Never runs while an activation or restore is in progress.
    - Never overwrites an existing '.OFF' file (logs warning and skips).
    - Records every rename in state.json's `auto_hidden` ledger (pending -> done).
    - Updates .modmgr_prepared.json if a renamed file was a legacy live filler '.big'.
    - Respects dry run mode (logs only; modifies nothing on disk or manifest).
    """
    dry_run = bool(config.dry_run) if config is not None else False
    state = load_state(paths.state_path)

    if state.is_interrupted:
        if logger:
            logger.info(
                "Skipping auto-hide of .big files while state is '%s'.",
                state.status,
            )
        return AutoHideResult(skipped_due_to_state=True, dry_run=dry_run)

    if not paths.mods_dir.is_dir():
        return AutoHideResult(dry_run=dry_run)

    active_mod = skip_mod if skip_mod is not None else (
        state.active_mod if state.status == "active" else None
    )

    hidden_count = 0
    skipped_collisions: list[str] = []
    renamed_pairs: list[tuple[str, str]] = []

    for mod_name in sorted(os.listdir(to_long_path(paths.mods_dir))):
        if mod_name == MANAGER_DIR_NAME or mod_name.startswith("."):
            continue
        if active_mod is not None and mod_name == active_mod:
            continue

        mod_dir = paths.mods_dir / mod_name
        if os.path.islink(to_long_path(mod_dir)) or not mod_dir.is_dir():
            continue

        live_bigs = find_live_bigs(mod_dir, logger=logger)
        for rel_inside_mod in live_bigs:
            src_path = mod_dir.joinpath(*rel_inside_mod.split("/"))
            dst_rel_inside_mod = f"{rel_inside_mod}{BACKUP_SUFFIX}"
            dst_path = mod_dir.joinpath(*dst_rel_inside_mod.split("/"))

            if path_lexists(dst_path):
                skipped_collisions.append(str(src_path))
                if logger:
                    logger.warning(
                        "[%s] Both '%s' and '%s' exist; skipping auto-hide (never overwrite).",
                        mod_name,
                        src_path,
                        dst_path,
                    )
                continue

            src_manifest = f"{MODS_DIR_NAME}/{mod_name}/{rel_inside_mod}"
            dst_manifest = f"{MODS_DIR_NAME}/{mod_name}/{dst_rel_inside_mod}"

            if dry_run:
                if logger:
                    logger.info(
                        "[DRY RUN] Would auto-hide .big: '%s' -> '%s'",
                        src_path,
                        dst_path,
                    )
                hidden_count += 1
                renamed_pairs.append((src_manifest, dst_manifest))
                continue

            next_id = max((e.id for e in state.auto_hidden), default=0) + 1
            entry = AutoHideEntry(
                id=next_id,
                src=src_manifest,
                dst=dst_manifest,
                status="pending",
                timestamp=utc_now_iso(),
            )
            state.auto_hidden.append(entry)
            save_state(paths.state_path, state)

            safe_move(src_path, dst_path, dry_run=False, logger=logger)
            entry.status = "done"
            save_state(paths.state_path, state)

            if logger:
                logger.info(
                    "Auto-hidden .big file: '%s' -> '%s'",
                    src_manifest,
                    dst_manifest,
                )

            update_prepared_filler_after_hide(
                paths,
                mod_name,
                rel_inside_mod,
                dst_rel_inside_mod,
                logger=logger,
            )

            hidden_count += 1
            renamed_pairs.append((src_manifest, dst_manifest))

    return AutoHideResult(
        hidden_count=hidden_count,
        skipped_collisions=skipped_collisions,
        dry_run=dry_run,
        renamed_pairs=renamed_pairs,
    )
