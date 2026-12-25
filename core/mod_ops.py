"""Mod lifecycle operations: rename, uninstall (trash-first), orphan cleanup, stale lock pruning."""

from __future__ import annotations

import logging
import os
import shutil
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from core.config import AppConfig, save_config
from core.errors import (
    DirtyStateError,
    ModManagerError,
    TrashFailedError,
    ValidationError,
)
from core.fs_ops import (
    path_lexists,
    refresh_old_backup,
    replace_file_atomic,
    safe_move,
    write_temp_json,
)
from core.manifest import ManifestState, load_state, save_state
from core.paths import (
    MANAGER_DIR_NAME,
    AppPaths,
    is_strictly_inside,
    to_long_path,
    validate_mod_name,
)


@dataclass
class RenameModResult:
    """Outcome of rename_mod."""

    old_name: str
    new_name: str
    dry_run: bool = False


@dataclass
class UninstallModResult:
    """Outcome of uninstall_mod."""

    mod_name: str
    size_bytes: int
    used_permanent_delete: bool = False
    dry_run: bool = False


@dataclass
class OrphanCleanupResult:
    """Outcome of cleanup_orphaned_records."""

    removed_mods: list[str] = field(default_factory=list)
    dry_run: bool = False


def get_folder_size_bytes(folder: Path) -> int:
    """Compute total size of regular files inside folder without following symlinks."""
    if not folder.is_dir():
        return 0
    total = 0
    for root, dirs, files in os.walk(to_long_path(folder), followlinks=False):
        root_path = Path(root)
        dirs[:] = [d for d in dirs if not os.path.islink(root_path / d)]
        for fname in files:
            fpath = root_path / fname
            if os.path.islink(fpath):
                continue
            try:
                total += fpath.stat().st_size
            except OSError:
                continue
    return total


def format_size(size_bytes: int) -> str:
    """Format a byte count into a human-readable string."""
    size = float(max(0, size_bytes))
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024.0 or unit == "TB":
            return f"{size:.1f} {unit}" if unit != "B" else f"{int(size)} B"
        size /= 1024.0
    return f"{int(size_bytes)} B"


def _default_trash_fn(path: Path) -> None:
    """Move path to the system trash using send2trash (never silently deletes)."""
    try:
        from send2trash import send2trash
    except ImportError as exc:
        raise TrashFailedError(
            "The 'send2trash' library is not installed. "
            "Install it with 'pip install send2trash' or choose permanent delete explicitly."
        ) from exc
    try:
        send2trash(str(path))
    except Exception as exc:
        raise TrashFailedError(f"Failed to move '{path}' to system trash: {exc}") from exc


def _cleanup_temp_file(path: Optional[Path]) -> None:
    if path is not None and path_lexists(path):
        try:
            os.remove(to_long_path(path))
        except OSError:
            pass


def rename_mod(
    paths: AppPaths,
    old_name: str,
    new_name: str,
    *,
    config: AppConfig,
    logger: Optional[logging.Logger] = None,
    _rename_fn: Optional[Callable[..., str]] = None,
    _replace_fn: Optional[Callable[[Path, Path], None]] = None,
) -> RenameModResult:
    """Safely rename a mod folder and migrate every config.json / state.json record.

    Safe sequence:
      1. Back up config.json and state.json as '.old'.
      2. Write updated config and state to sibling temp files.
      3. Rename Mods/<old_name> -> Mods/<new_name>.
      4. Atomically replace config.json and state.json with os.replace.
         If step 3 fails, keep old files and report.
         If step 4 fails after step 3, rename the folder back and restore files.
    """
    state = load_state(paths.state_path)
    if not state.is_clean:
        raise DirtyStateError(
            f"Cannot rename '{old_name}': state is '{state.status}'. Restore originals first."
        )
    if state.active_mod == old_name:
        raise DirtyStateError(f"Cannot rename '{old_name}' while it is active.")

    old_dir = paths.mod_dir(old_name)
    if not old_dir.is_dir():
        raise ValidationError(f"Mod folder does not exist: {old_dir}")
    if not is_strictly_inside(old_dir, paths.mods_dir) or old_name == MANAGER_DIR_NAME:
        raise ValidationError(f"Refusing to rename protected folder: {old_dir}")

    validated_new = validate_mod_name(new_name, mods_dir=paths.mods_dir)
    new_dir = paths.mod_dir(validated_new)

    if config.dry_run:
        if logger:
            logger.info(
                "[DRY RUN] Would rename mod '%s' -> '%s' ('%s' -> '%s') and update config/state records.",
                old_name,
                validated_new,
                old_dir,
                new_dir,
            )
        return RenameModResult(old_name=old_name, new_name=validated_new, dry_run=True)

    # Prepare updated in-memory copies without mutating caller objects until commit succeeds.
    new_config = config.clone()
    new_config.rename_mod_records(old_name, validated_new)
    new_config.schema_version = config.schema_version

    new_state = state.clone()
    new_state.rename_mod_history(old_name, validated_new)

    # Step 1: back up config.json and state.json as '.old'.
    cfg_backup = refresh_old_backup(paths.config_path)
    st_backup = refresh_old_backup(paths.state_path)

    # Step 2: write new config and state to sibling temp files.
    cfg_tmp: Optional[Path] = None
    st_tmp: Optional[Path] = None
    try:
        from core.config import CONFIG_SCHEMA_VERSION
        from core.manifest import STATE_SCHEMA_VERSION, utc_now_iso

        new_config.schema_version = CONFIG_SCHEMA_VERSION
        new_state.schema_version = STATE_SCHEMA_VERSION
        new_state.updated_at = utc_now_iso()
        cfg_tmp = write_temp_json(paths.config_path, new_config.to_dict())
        st_tmp = write_temp_json(paths.state_path, new_state.to_dict())
    except Exception as exc:
        _cleanup_temp_file(cfg_tmp)
        _cleanup_temp_file(st_tmp)
        raise ModManagerError(f"Failed preparing config/state for rename: {exc}") from exc

    rename_impl = safe_move if _rename_fn is None else _rename_fn
    replace_impl = replace_file_atomic if _replace_fn is None else _replace_fn

    # Step 3: rename the mod folder.
    try:
        rename_impl(old_dir, new_dir, dry_run=False, logger=logger)
    except Exception as exc:
        _cleanup_temp_file(cfg_tmp)
        _cleanup_temp_file(st_tmp)
        if logger:
            logger.error(
                "Rename failed for mod folder '%s' -> '%s': %s. Config and state unchanged.",
                old_dir,
                new_dir,
                exc,
            )
        raise ModManagerError(f"Failed to rename mod folder '{old_name}' -> '{validated_new}': {exc}") from exc

    # Step 4: atomically replace config.json and state.json.
    cfg_replaced = False
    try:
        replace_impl(cfg_tmp, paths.config_path)
        cfg_replaced = True
        cfg_tmp = None
        replace_impl(st_tmp, paths.state_path)
        st_tmp = None
    except Exception as exc:
        # Roll back folder rename and restore replaced config file if step 4 failed midway.
        _cleanup_temp_file(cfg_tmp)
        _cleanup_temp_file(st_tmp)
        rollback_errors: list[str] = []
        try:
            if path_lexists(new_dir) and not path_lexists(old_dir):
                os.rename(to_long_path(new_dir), to_long_path(old_dir))
        except OSError as rb_exc:
            rollback_errors.append(f"folder rollback failed: {rb_exc}")
        if cfg_replaced and cfg_backup is not None and path_lexists(cfg_backup):
            try:
                shutil.copy2(to_long_path(cfg_backup), to_long_path(paths.config_path))
            except OSError as rb_exc:
                rollback_errors.append(f"config rollback failed: {rb_exc}")
        if st_backup is not None and path_lexists(st_backup):
            try:
                shutil.copy2(to_long_path(st_backup), to_long_path(paths.state_path))
            except OSError:
                pass
        detail = f" ({'; '.join(rollback_errors)})" if rollback_errors else " (rolled back cleanly)"
        if logger:
            logger.error(
                "Failed switching config/state after renaming '%s' -> '%s': %s%s",
                old_name,
                validated_new,
                exc,
                detail,
            )
        raise ModManagerError(
            f"Failed updating config/state while renaming '{old_name}' -> '{validated_new}': {exc}{detail}"
        ) from exc

    # Commit updated records into the caller's live AppConfig instance.
    config.rename_mod_records(old_name, validated_new)

    if logger:
        logger.info("Renamed mod '%s' -> '%s' and updated config/state records.", old_name, validated_new)
    return RenameModResult(old_name=old_name, new_name=validated_new, dry_run=False)


def _validate_uninstall_target(paths: AppPaths, mod_name: str) -> Path:
    """Strictly verify mod_name resolves to a direct child folder inside Mods/."""
    if not mod_name or "/" in mod_name or "\\" in mod_name or mod_name in {".", ".."}:
        raise ValidationError(f"Unsafe mod name for uninstall: {mod_name!r}")
    if mod_name == MANAGER_DIR_NAME or mod_name.startswith(".") or mod_name.startswith("_"):
        raise ValidationError(f"Refusing to uninstall reserved folder '{mod_name}'.")

    target = paths.mod_dir(mod_name)
    if os.path.islink(to_long_path(target)):
        raise ValidationError(f"Refusing to uninstall symlinked mod entry: {target}")

    mods_resolved = paths.mods_dir.resolve(strict=False)
    target_resolved = target.resolve(strict=False)
    if not is_strictly_inside(target_resolved, mods_resolved):
        raise ValidationError(f"Refusing to uninstall path outside Mods/: {target_resolved}")
    if target_resolved.parent != mods_resolved:
        raise ValidationError(f"Refusing to uninstall nested path: {target_resolved}")
    if target_resolved == (mods_resolved / MANAGER_DIR_NAME):
        raise ValidationError(f"Refusing to uninstall '{MANAGER_DIR_NAME}'.")
    if not target.is_dir():
        raise ValidationError(f"Mod folder does not exist: {target}")
    return target


def uninstall_mod(
    paths: AppPaths,
    mod_name: str,
    confirm_name: str,
    *,
    config: AppConfig,
    logger: Optional[logging.Logger] = None,
    permanent: bool = False,
    _trash_fn: Optional[Callable[[Path], None]] = None,
) -> UninstallModResult:
    """Safely uninstall a mod folder (trash-first) and then remove all its records.

    This is the ONLY place in the application allowed to remove mod files.
    Never falls back silently from system trash to permanent deletion.
    """
    if confirm_name != mod_name:
        raise ValidationError(
            f"Confirmation name '{confirm_name}' does not match mod name '{mod_name}'."
        )

    state = load_state(paths.state_path)
    if not state.is_clean:
        raise DirtyStateError(
            f"Cannot uninstall '{mod_name}': state is '{state.status}'. Restore originals first."
        )
    if state.active_mod == mod_name or state.operations_referencing_mod(mod_name):
        raise DirtyStateError(
            f"Cannot uninstall '{mod_name}': state.json still records moved files or .OFF items "
            "for this mod. Restore originals first."
        )

    target = _validate_uninstall_target(paths, mod_name)
    size_bytes = get_folder_size_bytes(target)

    if config.dry_run:
        method = "permanently delete" if permanent else "move to trash"
        if logger:
            logger.info(
                "[DRY RUN] Would %s mod '%s' (%s) at '%s' and remove all config/state records.",
                method,
                mod_name,
                format_size(size_bytes),
                target,
            )
        return UninstallModResult(
            mod_name=mod_name,
            size_bytes=size_bytes,
            used_permanent_delete=permanent,
            dry_run=True,
        )

    # Remove the folder FIRST. If this fails, zero records are changed.
    if permanent:
        shutil.rmtree(to_long_path(target))
    else:
        trash_impl = _default_trash_fn if _trash_fn is None else _trash_fn
        try:
            trash_impl(target)
        except TrashFailedError:
            raise
        except Exception as exc:
            raise TrashFailedError(
                f"Failed to move '{target}' to system trash: {exc}"
            ) from exc

    # Folder is gone — now atomically remove all records with '.old' backups.
    config.delete_mod_records(mod_name)
    save_config(paths.config_path, config, backup_old=True)

    state.delete_mod_history(mod_name)
    save_state(paths.state_path, state, backup_old=True)

    method_label = "permanently deleted" if permanent else "moved to system trash"
    if logger:
        logger.info(
            "Uninstalled mod '%s' (%s, %s) and removed all config/state records.",
            mod_name,
            format_size(size_bytes),
            method_label,
        )
    return UninstallModResult(
        mod_name=mod_name,
        size_bytes=size_bytes,
        used_permanent_delete=permanent,
        dry_run=False,
    )


def _list_existing_mod_folder_names(paths: AppPaths) -> set[str]:
    if not paths.mods_dir.is_dir():
        return set()
    names: set[str] = set()
    for name in os.listdir(to_long_path(paths.mods_dir)):
        if name == MANAGER_DIR_NAME or name.startswith("."):
            continue
        candidate = paths.mods_dir / name
        if candidate.is_dir() and not os.path.islink(to_long_path(candidate)):
            names.add(name)
    return names


def find_orphaned_records(
    paths: AppPaths,
    config: AppConfig,
    state: ManifestState,
) -> list[str]:
    """Return sorted mod names referenced in config.json/state.json with no folder in Mods/."""
    existing = _list_existing_mod_folder_names(paths)
    referenced = config.all_referenced_mod_names() | state.referenced_mod_names()
    return sorted(name for name in referenced if name not in existing)


def cleanup_orphaned_records(
    paths: AppPaths,
    orphan_names: list[str],
    *,
    config: AppConfig,
    logger: Optional[logging.Logger] = None,
) -> OrphanCleanupResult:
    """Remove config.json and state.json records for mods whose folders no longer exist.

    Refuses to clean any mod still named in a dirty state.json (its files may be in GameRoot).
    Never touches anything in GameRoot/ or Mods/.
    """
    state = load_state(paths.state_path)
    targets = sorted(set(orphan_names))
    if not targets:
        return OrphanCleanupResult(removed_mods=[], dry_run=config.dry_run)

    # Safety check: never drop records of a mod involved in a dirty state!
    if not state.is_clean:
        blocked = [
            name
            for name in targets
            if name == state.active_mod or state.operations_referencing_mod(name)
        ]
        if blocked:
            raise DirtyStateError(
                "Cannot clean up orphaned records for mod(s) still referenced in dirty state.json: "
                f"{', '.join(blocked)}. Use 'Restore everything' first."
            )

    if config.dry_run:
        if logger:
            logger.info(
                "[DRY RUN] Would remove orphaned records for %d mod(s): %s",
                len(targets),
                ", ".join(targets),
            )
        return OrphanCleanupResult(removed_mods=targets, dry_run=True)

    for name in targets:
        config.delete_mod_records(name)
        state.delete_mod_history(name)

    save_config(paths.config_path, config, backup_old=True)
    save_state(paths.state_path, state, backup_old=True)

    if logger:
        logger.info(
            "Cleaned up orphaned records for %d mod(s): %s",
            len(targets),
            ", ".join(targets),
        )
    return OrphanCleanupResult(removed_mods=targets, dry_run=False)


def prune_stale_locks(
    paths: AppPaths,
    config: AppConfig,
    *,
    logger: Optional[logging.Logger] = None,
) -> list[tuple[str, str]]:
    """Drop locked_folders entries whose top-level folder no longer exists (exact case-sensitive).

    Returns list of (mod_name, dropped_folder_name) pairs.
    """
    dropped: list[tuple[str, str]] = []
    changed = False

    for mod_name in sorted(list(config.locked_folders.keys())):
        mod_dir = paths.mod_dir(mod_name)
        if not mod_dir.is_dir():
            # Leave orphaned mod records for the orphan-cleanup banner flow.
            continue
        actual_entries = set(os.listdir(to_long_path(mod_dir)))
        locks = config.get_locked_folders(mod_name)
        kept: list[str] = []
        for folder_name in locks:
            folder_path = mod_dir / folder_name
            if folder_name in actual_entries and folder_path.is_dir():
                kept.append(folder_name)
            else:
                dropped.append((mod_name, folder_name))
                changed = True
                if logger:
                    logger.warning(
                        "[%s] Dropped stale folder lock '%s' (folder no longer exists).",
                        mod_name,
                        folder_name,
                    )
        if kept != locks:
            config.set_locked_folders(mod_name, kept)

    if changed and not config.dry_run:
        save_config(paths.config_path, config, backup_old=True)
    return dropped
