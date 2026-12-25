"""Scanning utilities for Mods/, top-level entries, nested .bigs, case warnings, and snapshots."""

from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from core.big_files import find_nested_bigs
from core.fs_ops import find_casefold_match, match_entry_name, path_lexists
from core.paths import (
    MANAGER_DIR_NAME,
    METADATA_PREFIX,
    MODS_DIR_NAME,
    AppPaths,
    get_manager_executable_name,
    is_big_filename,
    is_hidden_big_filename,
    is_off_filename,
    is_windows,
    logical_big_key,
    to_long_path,
    validate_mod_name,
)


@dataclass
class ModInfo:
    """Summary metadata for a single mod row in the UI."""

    name: str
    path: Path
    is_prepared: bool
    is_active: bool
    status: str  # "Not prepared" | "Ready" | "Active"
    entry_count: int
    case_warnings: list[str] = field(default_factory=list)
    prepared_at: Optional[str] = None
    last_synced_at: Optional[str] = None


def list_game_root_entries(game_root: Path) -> list[str]:
    """Return sorted direct entry names in GameRoot."""
    if not game_root.is_dir():
        return []
    return sorted(os.listdir(to_long_path(game_root)))


def list_mod_top_level_entries(mod_dir: Path) -> list[str]:
    """Return sorted top-level entry names inside a mod folder, excluding .modmgr_* metadata."""
    if not mod_dir.is_dir():
        return []
    entries = os.listdir(to_long_path(mod_dir))
    return sorted(name for name in entries if not name.startswith(METADATA_PREFIX))


def list_mod_nested_bigs(
    mod_dir: Path,
    app_managed_hidden_rels: Optional[set[str]] = None,
    logger: Optional[logging.Logger] = None,
) -> list[str]:
    """Return logical relative POSIX paths of app-managed nested '.big' files under top-level folders."""
    managed = app_managed_hidden_rels if app_managed_hidden_rels is not None else set()
    nested: list[str] = []
    for top_name in list_mod_top_level_entries(mod_dir):
        full = mod_dir / top_name
        if os.path.islink(to_long_path(full)) or not full.is_dir():
            continue
        for rel in find_nested_bigs(full, include_off=True, logger=logger):
            full_rel = f"{top_name}/{rel}"
            if is_hidden_big_filename(rel) and full_rel not in managed:
                # Ignore pre-existing user-made '.OFF' files.
                continue
            nested.append(logical_big_key(full_rel))
    nested.sort()
    return nested


def detect_case_warnings(
    mod_entries: list[str],
    game_entries: list[str],
    case_sensitive: Optional[bool] = None,
) -> list[str]:
    """Return non-blocking warnings for Linux case-only near-matches (e.g. 'data' vs 'Data')."""
    sensitive = (not is_windows()) if case_sensitive is None else case_sensitive
    if not sensitive:
        return []
    warnings: list[str] = []
    for name in mod_entries:
        logical = logical_big_key(name)
        if match_entry_name(logical, game_entries, case_sensitive=True) is not None:
            continue
        near = find_casefold_match(logical, game_entries)
        if near is not None:
            warnings.append(
                f"Case mismatch on Linux: mod entry '{logical}' does not match game entry '{near}' "
                f"(it will be placed alongside '{near}', not swapped with it)."
            )
    return warnings


def _read_prepared_timestamps(prepared_path: Path) -> tuple[bool, Optional[str], Optional[str]]:
    """Read preparation status and timestamps from .modmgr_prepared.json."""
    if not path_lexists(prepared_path):
        return False, None, None
    try:
        with open(to_long_path(prepared_path), "r", encoding="utf-8") as handle:
            data = json.load(handle)
        if isinstance(data, dict):
            prepared_at = str(data["prepared_at"]) if data.get("prepared_at") else None
            last_synced_at = str(data["last_synced_at"]) if data.get("last_synced_at") else None
            return True, prepared_at, last_synced_at
    except Exception:
        return False, None, None
    return False, None, None


def list_mods(
    paths: AppPaths,
    active_mod: Optional[str] = None,
    *,
    case_sensitive: Optional[bool] = None,
    logger: Optional[logging.Logger] = None,
) -> list[ModInfo]:
    """Scan Mods/ and return metadata for every valid mod folder."""
    if not paths.mods_dir.is_dir():
        return []

    game_entries = list_game_root_entries(paths.game_root)
    result: list[ModInfo] = []

    for name in sorted(os.listdir(to_long_path(paths.mods_dir))):
        if name == MANAGER_DIR_NAME or name.startswith("."):
            continue
        candidate = paths.mods_dir / name
        if os.path.islink(to_long_path(candidate)):
            if logger:
                logger.warning("Skipping symlinked folder in Mods/: %s", candidate)
            continue
        if not candidate.is_dir():
            continue

        entries = list_mod_top_level_entries(candidate)
        is_prepared, prepared_at, last_synced_at = _read_prepared_timestamps(
            paths.prepared_path(name)
        )
        is_active = active_mod == name
        if is_active:
            status = "Active"
        elif is_prepared:
            status = "Ready"
        else:
            status = "Not prepared"

        warnings = detect_case_warnings(entries, game_entries, case_sensitive=case_sensitive)
        result.append(
            ModInfo(
                name=name,
                path=candidate,
                is_prepared=is_prepared,
                is_active=is_active,
                status=status,
                entry_count=len(entries),
                case_warnings=warnings,
                prepared_at=prepared_at,
                last_synced_at=last_synced_at,
            )
        )
    return result


def create_mod_folder(paths: AppPaths, mod_name: str) -> Path:
    """Validate mod_name and create Mods/<mod_name>/."""
    paths.ensure_manager_dirs()
    clean_name = validate_mod_name(mod_name, mods_dir=paths.mods_dir)
    target = paths.mod_dir(clean_name)
    target.mkdir(parents=False, exist_ok=False)
    return target


def snapshot_files(directory: Path, logger: Optional[logging.Logger] = None) -> list[str]:
    """Return sorted POSIX relative paths of all regular files inside directory.

    Does NOT follow symlinks; logs any symlink encountered.
    """
    if not directory.is_dir():
        return []

    base_long = to_long_path(directory)
    files_found: list[str] = []

    for root, dirs, files in os.walk(base_long, followlinks=False):
        root_path = Path(root)
        kept_dirs: list[str] = []
        for dname in sorted(dirs):
            dpath = root_path / dname
            if os.path.islink(dpath):
                if logger:
                    logger.warning("Skipping symlink directory during scan: %s", dpath)
                continue
            kept_dirs.append(dname)
        dirs[:] = kept_dirs

        for fname in sorted(files):
            fpath = root_path / fname
            if os.path.islink(fpath):
                if logger:
                    logger.warning("Skipping symlink file during scan: %s", fpath)
                continue
            rel = os.path.relpath(fpath, base_long).replace(os.sep, "/")
            files_found.append(rel)

    files_found.sort()
    return files_found


def build_mod_tree(
    mod_dir: Path,
    app_managed_hidden_rels: Optional[set[str]] = None,
) -> list[dict[str, Any]]:
    """Build a tree representation for the 'Choose files' dialog.

    Top-level entries exclude .modmgr_* metadata.
    Auto-hidden top-level '.big.OFF' entries expose their logical '.big' name.
    Pre-existing user-made '.OFF' entries are flagged `is_user_off=True` (never touched).
    Folders containing nested '.big' files include a `nested_bigs` list so the UI can
    render individual toggles ONLY when present.
    """
    managed = app_managed_hidden_rels if app_managed_hidden_rels is not None else set()

    def _walk_children(directory: Path) -> list[dict[str, Any]]:
        nodes: list[dict[str, Any]] = []
        try:
            names = sorted(os.listdir(to_long_path(directory)))
        except OSError:
            return nodes
        for name in names:
            full = directory / name
            is_link = os.path.islink(to_long_path(full))
            is_dir = (not is_link) and full.is_dir()
            node: dict[str, Any] = {
                "name": name,
                "is_dir": is_dir,
                "is_symlink": is_link,
                "children": _walk_children(full) if is_dir else [],
            }
            nodes.append(node)
        return nodes

    top_nodes: list[dict[str, Any]] = []
    for name in list_mod_top_level_entries(mod_dir):
        full = mod_dir / name
        is_link = os.path.islink(to_long_path(full))
        is_dir = (not is_link) and full.is_dir()

        is_app_managed_off = is_hidden_big_filename(name) and name in managed
        is_user_off = is_off_filename(name) and not is_app_managed_off
        logical_name = logical_big_key(name) if (is_app_managed_off or is_big_filename(name)) else name

        nested_bigs: list[dict[str, Any]] = []
        if is_dir and not is_user_off:
            for rel in find_nested_bigs(full, include_off=True):
                full_rel = f"{name}/{rel}"
                is_hid = is_hidden_big_filename(rel)
                if is_hid and full_rel not in managed:
                    # User-made '.OFF' inside a folder is left untouched and not toggleable.
                    continue
                nested_bigs.append(
                    {
                        "rel_path": logical_big_key(full_rel),
                        "disk_rel": full_rel,
                        "display_rel": logical_big_key(rel),
                        "is_hidden": is_hid,
                    }
                )

        top_nodes.append(
            {
                "name": name,
                "logical_name": logical_name,
                "is_dir": is_dir,
                "is_symlink": is_link,
                "is_app_managed_off": is_app_managed_off,
                "is_user_off": is_user_off,
                "nested_bigs": nested_bigs,
                "children": _walk_children(full) if is_dir else [],
            }
        )
    return top_nodes


def build_game_root_tree(
    game_root: Path,
    excluded_top_level: Optional[set[str]] = None,
) -> list[dict[str, Any]]:
    """Build a tree of GameRoot entries for the 'Disable original files' browser.

    Excludes Mods/, the manager executable, any item already ending in '.OFF',
    and any item starting with '.modmgr_'. Does not follow symlinks.
    """
    excluded = set(excluded_top_level) if excluded_top_level is not None else set()
    excluded.add(MODS_DIR_NAME)
    excluded.add(get_manager_executable_name())
    excluded.add("main.py")

    def _walk(directory: Path, rel_prefix: str, is_root: bool) -> list[dict[str, Any]]:
        nodes: list[dict[str, Any]] = []
        try:
            names = sorted(os.listdir(to_long_path(directory)))
        except OSError:
            return nodes
        for name in names:
            if is_root and name in excluded:
                continue
            if name.startswith(METADATA_PREFIX) or is_off_filename(name):
                continue
            full = directory / name
            is_link = os.path.islink(to_long_path(full))
            if is_link:
                continue
            is_dir = full.is_dir()
            rel_path = f"{rel_prefix}/{name}" if rel_prefix else name
            nodes.append(
                {
                    "name": name,
                    "rel_path": rel_path,
                    "is_dir": is_dir,
                    "children": _walk(full, rel_path, False) if is_dir else [],
                }
            )
        return nodes

    if not game_root.is_dir():
        return []
    return _walk(game_root, "", True)
