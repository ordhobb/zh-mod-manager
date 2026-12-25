"""Batch 'Make as .big' renaming with all-or-nothing validation, rollback, and undo."""

from __future__ import annotations

import logging
import os
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Optional

from core.config import AppConfig, save_config
from core.errors import DirtyStateError, ModManagerError, ValidationError
from core.fs_ops import path_lexists, safe_move
from core.manifest import load_state, save_state, utc_now_iso
from core.paths import (
    BACKUP_SUFFIX,
    METADATA_PREFIX,
    MODS_DIR_NAME,
    AppPaths,
    is_big_filename,
    is_hidden_big_filename,
    is_strictly_inside,
    to_long_path,
)


@dataclass
class MakeBigRenameItem:
    """Single validated rename inside a mod folder."""

    old_rel: str
    new_rel: str


@dataclass
class MakeBigPlan:
    """Result of validating a 'Make as .big' batch before touching disk."""

    renames: list[MakeBigRenameItem] = field(default_factory=list)
    skipped_already_big: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    @property
    def is_valid(self) -> bool:
        return len(self.errors) == 0


@dataclass
class MakeBigResult:
    """Outcome of apply_make_big_batch."""

    renamed: list[MakeBigRenameItem] = field(default_factory=list)
    skipped_already_big: list[str] = field(default_factory=list)
    dry_run: bool = False


@dataclass
class MakeBigUndoResult:
    """Outcome of undo_make_big_batch."""

    restored: list[MakeBigRenameItem] = field(default_factory=list)
    dry_run: bool = False


def compute_big_target_name(filename: str) -> Optional[str]:
    """Compute the new lowercase '.big' filename, or None if already '.big'/'.big.OFF'.

    Examples:
      Mod.gib     -> Mod.big
      Mod.big.txt -> Mod.big
      NoExt       -> NoExt.big
      Already.big -> None (skip)
      Foo.big.OFF -> None (skip)
    """
    if is_big_filename(filename) or is_hidden_big_filename(filename):
        return None

    # Dotfile with no second dot (e.g. '.data') is treated as extensionless.
    if "." not in filename or (filename.startswith(".") and filename.count(".") == 1):
        return f"{filename}.big"

    stem, _ext = filename.rsplit(".", 1)
    if stem.lower().endswith(".big"):
        # Avoid 'Mod.big.big' when stripping e.g. '.txt' from 'Mod.big.txt'.
        return f"{stem[:-4]}.big"
    return f"{stem}.big"


def plan_make_big_batch(mod_dir: Path, rel_paths: list[str]) -> MakeBigPlan:
    """Validate the entire 'Make as .big' batch (all-or-nothing) without touching disk."""
    plan = MakeBigPlan()
    seen_targets: dict[str, str] = {}

    for raw_rel in rel_paths:
        rel_posix = raw_rel.replace("\\", "/").strip("/")
        pure = PurePosixPath(rel_posix)
        if not rel_posix or pure.is_absolute() or ".." in pure.parts:
            plan.errors.append(f"Invalid relative path: {raw_rel!r}")
            continue
        if pure.parts[0].startswith(METADATA_PREFIX):
            plan.errors.append(f"Refusing to rename manager metadata file: '{rel_posix}'")
            continue

        src_path = mod_dir.joinpath(*pure.parts)
        if not is_strictly_inside(src_path, mod_dir):
            plan.errors.append(f"Path escapes mod folder: '{rel_posix}'")
            continue
        if not path_lexists(src_path):
            plan.errors.append(f"File does not exist: '{rel_posix}'")
            continue
        if os.path.islink(to_long_path(src_path)):
            plan.errors.append(f"Refusing to rename symlink: '{rel_posix}'")
            continue
        if src_path.is_dir():
            plan.errors.append(f"Cannot convert a folder to .big: '{rel_posix}'")
            continue

        target_name = compute_big_target_name(pure.name)
        if target_name is None:
            plan.skipped_already_big.append(rel_posix)
            continue

        new_pure = pure.with_name(target_name)
        new_rel = new_pure.as_posix()
        dst_path = mod_dir.joinpath(*new_pure.parts)
        dst_off_path = mod_dir.joinpath(*new_pure.with_name(f"{target_name}{BACKUP_SUFFIX}").parts)

        # Intra-batch collision check (e.g. a.gib and a.txt both becoming a.big).
        if new_rel in seen_targets:
            plan.errors.append(
                f"Collision in batch: '{seen_targets[new_rel]}' and '{rel_posix}' "
                f"would both become '{new_rel}'."
            )
            continue
        seen_targets[new_rel] = rel_posix

        if path_lexists(dst_path):
            plan.errors.append(f"Target already exists: '{new_rel}' (from '{rel_posix}')")
            continue
        if path_lexists(dst_off_path):
            plan.errors.append(
                f"Hidden target already exists: '{new_rel}{BACKUP_SUFFIX}' (from '{rel_posix}')"
            )
            continue

        plan.renames.append(MakeBigRenameItem(old_rel=rel_posix, new_rel=new_rel))

    return plan


def _ensure_mod_inactive(paths: AppPaths, mod_name: str) -> None:
    state = load_state(paths.state_path)
    if state.active_mod == mod_name and not state.is_clean:
        raise DirtyStateError(f"Deactivate '{mod_name}' first before using 'Make as .big'.")
    if state.operations_referencing_mod(mod_name):
        raise DirtyStateError(
            f"Cannot modify files in '{mod_name}' while state.json references it."
        )


def apply_make_big_batch(
    paths: AppPaths,
    mod_name: str,
    rel_paths: list[str],
    config: AppConfig,
    *,
    logger: Optional[logging.Logger] = None,
    _rename_fn: Optional[Callable[..., str]] = None,
) -> MakeBigResult:
    """Validate and execute a batch 'Make as .big' rename with rollback on mid-batch failure."""
    _ensure_mod_inactive(paths, mod_name)
    mod_dir = paths.mod_dir(mod_name)
    if not mod_dir.is_dir():
        raise ValidationError(f"Mod folder does not exist: {mod_dir}")

    plan = plan_make_big_batch(mod_dir, rel_paths)
    if not plan.is_valid:
        raise ValidationError(
            "Cannot run 'Make as .big' due to the following problem(s):\n- "
            + "\n- ".join(plan.errors)
        )

    if config.dry_run:
        if logger:
            for item in plan.renames:
                logger.info(
                    "[DRY RUN] [%s] Would rename '%s' -> '%s'",
                    mod_name,
                    item.old_rel,
                    item.new_rel,
                )
            for skipped in plan.skipped_already_big:
                logger.info(
                    "[DRY RUN] [%s] Skipped (already .big/.big.OFF): '%s'",
                    mod_name,
                    skipped,
                )
        return MakeBigResult(
            renamed=plan.renames,
            skipped_already_big=plan.skipped_already_big,
            dry_run=True,
        )

    if not plan.renames:
        if logger and plan.skipped_already_big:
            logger.info(
                "[%s] Make as .big: skipped %d already-.big file(s).",
                mod_name,
                len(plan.skipped_already_big),
            )
        return MakeBigResult(renamed=[], skipped_already_big=plan.skipped_already_big)

    rename_impl = safe_move if _rename_fn is None else _rename_fn
    done_items: list[MakeBigRenameItem] = []

    try:
        for item in plan.renames:
            src_path = mod_dir.joinpath(*item.old_rel.split("/"))
            dst_path = mod_dir.joinpath(*item.new_rel.split("/"))
            rename_impl(src_path, dst_path, dry_run=False, logger=logger)
            done_items.append(item)
    except Exception as exc:
        # Roll back already-completed renames in reverse order.
        rollback_errors: list[str] = []
        for done in reversed(done_items):
            src_path = mod_dir.joinpath(*done.new_rel.split("/"))
            dst_path = mod_dir.joinpath(*done.old_rel.split("/"))
            try:
                safe_move(src_path, dst_path, dry_run=False, logger=logger)
            except Exception as rb_exc:
                rollback_errors.append(f"{done.new_rel} -> {done.old_rel}: {rb_exc}")
        suffix = (
            f" Rollback errors: {'; '.join(rollback_errors)}"
            if rollback_errors
            else " All completed renames were rolled back."
        )
        if logger:
            logger.error("[%s] Make as .big failed halfway: %s.%s", mod_name, exc, suffix)
        raise ModManagerError(f"Make as .big failed: {exc}.{suffix}") from exc

    config.set_make_big_undo(
        mod_name,
        utc_now_iso(),
        [{"from": item.old_rel, "to": item.new_rel} for item in done_items],
    )
    save_config(paths.config_path, config, backup_old=True)

    if logger:
        logger.info(
            "[%s] Make as .big renamed %d file(s) (skipped %d already-.big).",
            mod_name,
            len(done_items),
            len(plan.skipped_already_big),
        )
        for item in done_items:
            logger.info("[%s]   '%s' -> '%s'", mod_name, item.old_rel, item.new_rel)

    return MakeBigResult(
        renamed=done_items,
        skipped_already_big=plan.skipped_already_big,
        dry_run=False,
    )


def undo_make_big_batch(
    paths: AppPaths,
    mod_name: str,
    config: AppConfig,
    *,
    logger: Optional[logging.Logger] = None,
) -> MakeBigUndoResult:
    """Undo the last 'Make as .big' batch for mod_name.

    Handles auto-hidden '.big.OFF' files created by the app after the batch completed.
    Validates every item before reversing anything (all-or-nothing).
    """
    _ensure_mod_inactive(paths, mod_name)
    undo_rec = config.get_make_big_undo(mod_name)
    if not undo_rec:
        raise ValidationError(f"No 'Make as .big' undo record exists for '{mod_name}'.")

    mod_dir = paths.mod_dir(mod_name)
    state = load_state(paths.state_path)
    app_hidden_dsts = state.app_hidden_dst_set()

    planned_ops: list[tuple[str, str, Path, Path, Optional[str]]] = []
    errors: list[str] = []

    for entry in reversed(undo_rec["renames"]):
        old_rel = str(entry["from"])
        new_rel = str(entry["to"])
        orig_path = mod_dir.joinpath(*old_rel.split("/"))
        new_path = mod_dir.joinpath(*new_rel.split("/"))
        new_off_rel = f"{new_rel}{BACKUP_SUFFIX}"
        new_off_path = mod_dir.joinpath(*new_off_rel.split("/"))
        manifest_off_dst = f"{MODS_DIR_NAME}/{mod_name}/{new_off_rel}"

        if path_lexists(orig_path):
            errors.append(f"Original name already exists (cannot overwrite): '{old_rel}'")
            continue

        if path_lexists(new_path):
            planned_ops.append((old_rel, new_rel, new_path, orig_path, None))
        elif path_lexists(new_off_path) and manifest_off_dst in app_hidden_dsts:
            planned_ops.append((old_rel, new_off_rel, new_off_path, orig_path, manifest_off_dst))
        else:
            errors.append(
                f"Renamed file is missing: '{new_rel}' (or app-hidden '{new_off_rel}')"
            )

    if errors:
        raise ValidationError(
            "Cannot undo 'Make as .big' due to the following problem(s):\n- "
            + "\n- ".join(errors)
        )

    if config.dry_run:
        if logger:
            for old_rel, src_rel, _s, _d, _m in planned_ops:
                logger.info(
                    "[DRY RUN] [%s] Would undo rename '%s' -> '%s'",
                    mod_name,
                    src_rel,
                    old_rel,
                )
        return MakeBigUndoResult(
            restored=[MakeBigRenameItem(old_rel=old_r, new_rel=src_r) for old_r, src_r, _, _, _ in planned_ops],
            dry_run=True,
        )

    done_ops: list[tuple[str, str, Path, Path, Optional[str]]] = []
    removed_hidden_dsts: set[str] = set()

    try:
        for op in planned_ops:
            old_rel, src_rel, src_path, dst_path, manifest_off_dst = op
            safe_move(src_path, dst_path, dry_run=False, logger=logger)
            done_ops.append(op)
            if manifest_off_dst is not None:
                removed_hidden_dsts.add(manifest_off_dst)
    except Exception as exc:
        for _old_rel, _src_rel, src_path, dst_path, _m in reversed(done_ops):
            try:
                safe_move(dst_path, src_path, dry_run=False, logger=logger)
            except Exception:
                pass
        raise ModManagerError(f"Undo 'Make as .big' failed: {exc}") from exc

    if removed_hidden_dsts:
        state.remove_auto_hidden_for_dsts(removed_hidden_dsts)
        save_state(paths.state_path, state, backup_old=True)

    config.clear_make_big_undo(mod_name)
    save_config(paths.config_path, config, backup_old=True)

    if logger:
        logger.info("[%s] Undid 'Make as .big' batch (%d file(s) restored).", mod_name, len(done_ops))

    return MakeBigUndoResult(
        restored=[MakeBigRenameItem(old_rel=old_r, new_rel=src_r) for old_r, src_r, _, _, _ in done_ops],
        dry_run=False,
    )
