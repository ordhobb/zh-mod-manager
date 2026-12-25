"""Manifest-driven deactivation, crash recovery, legacy .modmgr_bak support, and new-file detection."""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from core.config import AppConfig
from core.fs_ops import match_entry_name, path_lexists, safe_move
from core.manifest import (
    Operation,
    clean_state,
    clear_baseline,
    load_baseline,
    load_state,
    save_state,
)
from core.paths import AppPaths, from_rel_posix, logical_big_key
from core.scanner import snapshot_files

# callback(current_index, total_count, description)
ProgressCallback = Callable[[int, int, str], None]
# Optional test hook invoked immediately after each reverse op executes & is persisted.
AfterReverseOpHook = Callable[[Operation], None]


@dataclass
class RestoreResult:
    """Outcome summary of restore_all."""

    success: bool
    already_clean: bool = False
    dry_run: bool = False
    restored_ops: int = 0
    new_files_created: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


def _upstream_op_never_ran(
    op: Operation,
    all_ops: list[Operation],
    game_root: Path,
    _visited: Optional[set[int]] = None,
) -> bool:
    """Return True if a pending op's src & dst are both absent only because an earlier
    pending prerequisite op never executed (e.g. rename_original -> hide_original_big,
    or hide_mod_big -> move_mod_in -> enable_big).
    """
    visited = _visited if _visited is not None else set()
    if op.id in visited:
        return False
    visited.add(op.id)

    for candidate in all_ops:
        if candidate.id >= op.id or candidate.status != "pending":
            continue
        # Direct match: candidate.dst == op.src (e.g. hide_mod_big -> move_mod_in -> enable_big).
        # Prefix match: candidate.dst is a parent folder of op.src (e.g. rename_original -> hide_original_big).
        is_direct = candidate.dst == op.src
        is_parent = op.src.startswith(candidate.dst + "/")
        if not (is_direct or is_parent):
            continue

        cand_src_path = from_rel_posix(candidate.src, game_root)
        cand_dst_path = from_rel_posix(candidate.dst, game_root)
        if path_lexists(cand_src_path) and not path_lexists(cand_dst_path):
            return True
        if not path_lexists(cand_src_path) and not path_lexists(cand_dst_path):
            if _upstream_op_never_ran(candidate, all_ops, game_root, visited):
                return True
    return False


def restore_all(
    paths: AppPaths,
    *,
    config: Optional[AppConfig] = None,
    logger: Optional[logging.Logger] = None,
    progress_cb: Optional[ProgressCallback] = None,
    is_recovery: bool = False,
    _after_op_hook: Optional[AfterReverseOpHook] = None,
) -> RestoreResult:
    """Undo manifest operations in strict reverse order to return GameRoot to vanilla.

    Handles:
    - Normal deactivation after play (status == 'active').
    - Rollback after a failed activation (status == 'activating').
    - Recovery after a crash, power loss, or force-close (including 'pending' ops).
    - Idempotent re-entry if a previous restore crashed mid-way (status == 'restoring').
    - Both '.OFF' (current) and legacy '.modmgr_bak' (v1 migration) backup entries.
    - Detection and logging of new files created during play (never deletes them).
    - Keeps disabled '.big' files inside Mods/ hidden with '.OFF'.
    """
    dry_run = bool(config.dry_run) if config is not None else False
    state = load_state(paths.state_path)

    if state.is_clean:
        if logger:
            logger.info("Restore requested, but state is already clean.")
        return RestoreResult(success=True, already_clean=True, dry_run=dry_run)

    total = len(state.operations)

    if dry_run:
        if logger:
            logger.info(
                "[DRY RUN] Would restore %d operation(s) for mod '%s' in reverse order:",
                total,
                state.active_mod,
            )
            for op in reversed(state.operations):
                action_note = (
                    " (keep .OFF in Mods/)" if op.type == "hide_mod_big" else ""
                )
                logger.info(
                    "[DRY RUN]   reverse #%d %s (%s): '%s' -> '%s'%s",
                    op.id,
                    op.type,
                    op.status,
                    paths.game_root / op.dst,
                    paths.game_root / op.src,
                    action_note,
                )
        return RestoreResult(success=True, dry_run=True)

    label = "Recovering unfinished session" if is_recovery else "Restoring originals"
    if logger:
        logger.info(
            "%s (mod=%r, previous_status=%s, %d operation(s))...",
            label,
            state.active_mod,
            state.status,
            total,
        )

    state.status = "restoring"
    save_state(paths.state_path, state)

    baseline = load_baseline(paths.baseline_path)
    new_files_created: list[str] = []
    errors: list[str] = []
    restored_count = 0

    # Index rename_original ops so a pending move_mod_in can recognize an untouched vanilla file
    # (works for both '.OFF' and legacy '.modmgr_bak' backup paths).
    rename_ops_by_entry = {
        op.entry_name: op
        for op in state.operations
        if op.type == "rename_original"
    }

    ops_reversed = list(reversed(state.operations))

    for idx, op in enumerate(ops_reversed, start=1):
        try:
            src_path = from_rel_posix(op.src, paths.game_root)
            dst_path = from_rel_posix(op.dst, paths.game_root)
        except Exception as exc:
            msg = f"Invalid path in manifest op #{op.id}: {exc}"
            errors.append(msg)
            if logger:
                logger.error(msg)
            continue

        # hide_mod_big renames a live '.big' inside Mods/ to '.big.OFF'.
        # On restore we intentionally keep it hidden as '.OFF' so the game never loads it.
        if op.type == "hide_mod_big":
            if op.status == "done":
                state.record_auto_hidden_done(op.src, op.dst)
                state.operations = [o for o in state.operations if o.id != op.id]
                save_state(paths.state_path, state)
                restored_count += 1
                if _after_op_hook is not None:
                    _after_op_hook(op)
                if progress_cb is not None:
                    progress_cb(idx, total, f"Kept hidden: {op.dst}")
                continue
            # Pending hide_mod_big: verify disk state safely.
            src_exists = path_lexists(src_path)
            dst_exists = path_lexists(dst_path)
            if dst_exists and not src_exists:
                state.record_auto_hidden_done(op.src, op.dst)
                state.operations = [o for o in state.operations if o.id != op.id]
                save_state(paths.state_path, state)
                continue
            if src_exists and not dst_exists:
                state.operations = [o for o in state.operations if o.id != op.id]
                save_state(paths.state_path, state)
                continue
            if src_exists and dst_exists:
                msg = (
                    f"Op #{op.id} (hide_mod_big) is pending and BOTH paths exist: "
                    f"src='{src_path}', dst='{dst_path}'. Neither file was touched."
                )
                errors.append(msg)
                if logger:
                    logger.error(msg)
                continue
            msg = (
                f"Op #{op.id} (hide_mod_big) is pending and NEITHER path exists: "
                f"src='{src_path}', dst='{dst_path}'. Manual check required."
            )
            errors.append(msg)
            if logger:
                logger.error(msg)
            continue

        src_exists = path_lexists(src_path)
        dst_exists = path_lexists(dst_path)

        if op.status == "pending":
            if src_exists and not dst_exists:
                if logger:
                    logger.info(
                        "Pending op #%d (%s) never executed (%s -> %s); removing from manifest.",
                        op.id,
                        op.type,
                        op.src,
                        op.dst,
                    )
                state.operations = [o for o in state.operations if o.id != op.id]
                save_state(paths.state_path, state)
                if progress_cb is not None:
                    progress_cb(idx, total, f"Skipped pending #{op.id}")
                continue

            if dst_exists and not src_exists:
                # For a pending enable_big on a conflicting archive (e.g. INIZH.big.modtmp.OFF -> INIZH.big),
                # dst_path is the untouched vanilla original if the paired rename_original/move_mod_in never ran!
                if op.type == "enable_big":
                    paired_key = match_entry_name(op.entry_name, rename_ops_by_entry.keys())
                    paired_rename = (
                        rename_ops_by_entry.get(paired_key) if paired_key is not None else None
                    )
                    if (
                        paired_rename is not None
                        and paired_rename.status == "pending"
                        and match_entry_name(paired_rename.src, [op.dst]) is not None
                        and not path_lexists(from_rel_posix(paired_rename.dst, paths.game_root))
                    ):
                        if logger:
                            logger.info(
                                "Pending enable_big op #%d never executed (paired rename #%d never ran; "
                                "'%s' is still the vanilla original); removing from manifest.",
                                op.id,
                                paired_rename.id,
                                op.dst,
                            )
                        state.operations = [o for o in state.operations if o.id != op.id]
                        save_state(paths.state_path, state)
                        if progress_cb is not None:
                            progress_cb(idx, total, f"Skipped pending #{op.id}")
                        continue

                if logger:
                    logger.warning(
                        "Pending op #%d (%s) actually moved on disk before interruption; "
                        "reversing '%s' -> '%s'.",
                        op.id,
                        op.type,
                        op.dst,
                        op.src,
                    )
                op.status = "done"
                save_state(paths.state_path, state)
            elif src_exists and dst_exists:
                # Special case: if move_mod_in is pending and its paired rename_original never ran,
                # dst_path is the untouched vanilla original (not a partial cross-device copy).
                paired_key = match_entry_name(op.entry_name, rename_ops_by_entry.keys())
                paired_rename = (
                    rename_ops_by_entry.get(paired_key)
                    if op.type == "move_mod_in" and paired_key is not None
                    else None
                )
                if (
                    paired_rename is not None
                    and paired_rename.status == "pending"
                    and match_entry_name(paired_rename.src, [op.dst]) is not None
                    and not path_lexists(from_rel_posix(paired_rename.dst, paths.game_root))
                ):
                    if logger:
                        logger.info(
                            "Pending move_mod_in op #%d never executed (paired rename #%d never ran; "
                            "'%s' is still the vanilla original); removing from manifest.",
                            op.id,
                            paired_rename.id,
                            op.dst,
                        )
                    state.operations = [o for o in state.operations if o.id != op.id]
                    save_state(paths.state_path, state)
                    if progress_cb is not None:
                        progress_cb(idx, total, f"Skipped pending #{op.id}")
                    continue

                msg = (
                    f"Op #{op.id} ({op.type}) is pending and BOTH paths exist on disk "
                    f"(possible interrupted cross-device move). Manual check required: "
                    f"src='{src_path}', dst='{dst_path}'. Neither file was touched."
                )
                errors.append(msg)
                if logger:
                    logger.error(msg)
                continue
            else:
                if _upstream_op_never_ran(op, state.operations, paths.game_root):
                    if logger:
                        logger.info(
                            "Pending op #%d (%s) never executed (prerequisite pending op never ran); "
                            "removing from manifest.",
                            op.id,
                            op.type,
                        )
                    state.operations = [o for o in state.operations if o.id != op.id]
                    save_state(paths.state_path, state)
                    if progress_cb is not None:
                        progress_cb(idx, total, f"Skipped pending #{op.id}")
                    continue

                msg = (
                    f"Op #{op.id} ({op.type}) is pending and NEITHER path exists on disk. "
                    f"Manual check required: src='{src_path}', dst='{dst_path}'."
                )
                errors.append(msg)
                if logger:
                    logger.error(msg)
                continue

        # op.status == 'done'
        if src_exists and not dst_exists:
            if logger:
                logger.info(
                    "Done op #%d (%s) already reversed on disk ('%s' exists, '%s' absent); clearing.",
                    op.id,
                    op.type,
                    op.src,
                    op.dst,
                )
            state.operations = [o for o in state.operations if o.id != op.id]
            save_state(paths.state_path, state)
            restored_count += 1
            if _after_op_hook is not None:
                _after_op_hook(op)
            if progress_cb is not None:
                progress_cb(idx, total, f"Confirmed #{op.id}")
            continue

        if src_exists and dst_exists:
            msg = (
                f"Cannot reverse op #{op.id} ({op.type}): destination '{src_path}' already exists "
                f"while '{dst_path}' also exists. Refusing to overwrite; manual check required."
            )
            errors.append(msg)
            if logger:
                logger.error(msg)
            continue

        if not dst_exists and not src_exists:
            msg = (
                f"Cannot reverse op #{op.id} ({op.type}): neither '{dst_path}' nor '{src_path}' exists. "
                "Manual check required."
            )
            errors.append(msg)
            if logger:
                logger.error(msg)
            continue

        # Log any new files created during play inside moved-in folders before moving back.
        # Compare normalized logical keys so '.big' <-> '.big.OFF' state flips are never
        # misreported as newly created files.
        if (
            op.type == "move_mod_in"
            and op.is_dir
            and baseline is not None
            and op.entry_name in baseline.directories
            and dst_path.is_dir()
        ):
            before_logical = {logical_big_key(f) for f in baseline.directories[op.entry_name]}
            after = snapshot_files(dst_path, logger=logger)
            created = sorted(f for f in after if logical_big_key(f) not in before_logical)
            for rel_file in created:
                display = f"{op.entry_name}/{rel_file}"
                new_files_created.append(display)
                if logger:
                    logger.info("New file created during play (kept in mod folder): %s", display)

        try:
            safe_move(dst_path, src_path, dry_run=False, logger=logger)
            state.operations = [o for o in state.operations if o.id != op.id]
            save_state(paths.state_path, state)
            restored_count += 1
            if _after_op_hook is not None:
                _after_op_hook(op)
            if progress_cb is not None:
                progress_cb(idx, total, f"{op.dst} -> {op.src}")
        except Exception as exc:
            msg = f"Failed reversing op #{op.id} ({op.type}: '{dst_path}' -> '{src_path}'): {exc}"
            errors.append(msg)
            if logger:
                logger.error(msg)

    if errors:
        # Leave state as 'restoring' with unresolved ops intact so recovery can be retried.
        if logger:
            logger.error(
                "Restore finished with %d error(s). State remains 'restoring'.",
                len(errors),
            )
        return RestoreResult(
            success=False,
            restored_ops=restored_count,
            new_files_created=new_files_created,
            errors=errors,
        )

    clear_baseline(paths.baseline_path)
    save_state(paths.state_path, clean_state(auto_hidden=state.auto_hidden))
    if logger:
        if new_files_created:
            logger.info(
                "Restore complete. %d new file(s) created during play were kept in the mod folder.",
                len(new_files_created),
            )
        logger.info("Game folder restored to clean vanilla state.")

    return RestoreResult(
        success=True,
        restored_ops=restored_count,
        new_files_created=new_files_created,
    )
