"""Pre-flight validation and manifest-driven mod activation with .OFF archive ordering."""

from __future__ import annotations

import logging
import os
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Optional

from core.big_files import (
    find_live_bigs,
    find_nested_bigs,
    get_app_managed_hidden_rel_paths,
)
from core.config import AppConfig, save_config
from core.errors import ActivationError, CollisionError, DirtyStateError, PreflightError
from core.fs_ops import match_entry_name, path_lexists, safe_move
from core.launcher import is_game_running
from core.manifest import (
    ManifestState,
    Operation,
    load_state,
    save_baseline,
    save_state,
    utc_now_iso,
)
from core.paths import (
    BACKUP_SUFFIX,
    LEGACY_BACKUP_SUFFIX,
    MODS_DIR_NAME,
    MOD_BIG_STAGING_SUFFIX,
    RESERVED_TOP_LEVEL_NAMES,
    AppPaths,
    from_rel_posix,
    get_manager_executable_name,
    is_big_filename,
    is_hidden_big_filename,
    is_off_filename,
    logical_big_key,
    strip_off_suffix,
    to_long_path,
    to_rel_posix,
)
from core.restore import restore_all
from core.scanner import (
    detect_case_warnings,
    list_game_root_entries,
    list_mod_top_level_entries,
    snapshot_files,
)

# callback(current_index, total_count, description)
ProgressCallback = Callable[[int, int, str], None]
# Returns (is_running, description_of_process_or_None)
RunningCheckFn = Callable[[AppConfig], tuple[bool, Optional[str]]]
# Optional test hook invoked immediately after each op executes & is persisted as 'done'.
AfterOpHook = Callable[[Operation, ManifestState], None]


@dataclass
class ActivationPlan:
    """Validated, ordered plan produced by preflight_check before touching disk."""

    mod_name: str
    selected_entries: list[str]  # logical names of selected top-level entries
    operations: list[Operation]
    warnings: list[str] = field(default_factory=list)
    # Maps top-level directory entry_name -> list of (old_rel, new_rel) renames performed inside it
    # before move_mod_in, so active_baseline.json matches the post-disable on-disk folder state.
    baseline_overrides: dict[str, dict[str, str]] = field(default_factory=dict)


@dataclass
class ActivationResult:
    """Outcome summary of activate_mod."""

    mod_name: str
    operations_count: int
    warnings: list[str]
    dry_run: bool


def preflight_check(
    paths: AppPaths,
    mod_name: str,
    config: AppConfig,
    *,
    case_sensitive: Optional[bool] = None,
    running_check_fn: Optional[RunningCheckFn] = None,
) -> ActivationPlan:
    """Validate everything required to activate mod_name without changing anything on disk.

    Operation order guarantees that NO '.big' file is ever live until everything is in place:
      Phase 1: rename_original   (park conflicting originals with '.OFF')
      Phase 2: hide_original_big (append '.OFF' to live '.big' files inside parked original folders)
      Phase 3: hide_mod_big / move_mod_in (move mod '.big's while '.OFF'; move folders whole)
      Phase 4: enable_big / enable_nested_big (strip '.OFF' as the VERY LAST step)
    """
    state = load_state(paths.state_path)
    if not state.is_clean:
        raise DirtyStateError(
            f"Cannot activate '{mod_name}': state is '{state.status}' "
            f"(active_mod={state.active_mod!r}, {len(state.operations)} operation(s)). "
            "Restore originals first."
        )

    check_fn = is_game_running if running_check_fn is None else running_check_fn
    running, proc_info = check_fn(config)
    if running:
        raise PreflightError(
            f"Cannot activate '{mod_name}': game process appears to be already running ({proc_info})."
        )

    mod_dir = paths.mod_dir(mod_name)
    if not mod_dir.is_dir():
        raise PreflightError(f"Mod folder does not exist: {mod_dir}")

    prepared_path = paths.prepared_path(mod_name)
    if not path_lexists(prepared_path):
        raise PreflightError(
            f"Mod '{mod_name}' is not prepared. Run 'Prepare' before playing."
        )

    all_disk_entries = list_mod_top_level_entries(mod_dir)
    if not all_disk_entries:
        raise PreflightError(
            f"Mod '{mod_name}' has nothing to activate (folder is empty or contains only .modmgr_ metadata)."
        )

    app_managed_rels = get_app_managed_hidden_rel_paths(
        paths, mod_name, state.app_hidden_dst_set()
    )

    # Map logical entry name -> (disk_name, is_top_big, currently_hidden)
    entry_map: dict[str, tuple[str, bool, bool]] = {}
    swappable_logical: list[str] = []

    for disk_name in all_disk_entries:
        if is_off_filename(disk_name):
            if is_hidden_big_filename(disk_name) and disk_name in app_managed_rels:
                logical = strip_off_suffix(disk_name)
                entry_map[logical] = (disk_name, True, True)
                swappable_logical.append(logical)
            else:
                # Pre-existing user-made '.OFF' entry — never touch it.
                continue
        elif is_big_filename(disk_name):
            entry_map[disk_name] = (disk_name, True, False)
            swappable_logical.append(disk_name)
        else:
            entry_map[disk_name] = (disk_name, False, False)
            swappable_logical.append(disk_name)

    if not swappable_logical:
        raise PreflightError(
            f"Mod '{mod_name}' has nothing to activate (only metadata or user-disabled .OFF entries)."
        )

    selected = config.get_effective_selection(mod_name, swappable_logical)
    if not selected:
        raise PreflightError(
            f"Mod '{mod_name}' has nothing to activate (no top-level entries are selected)."
        )

    game_entries = list_game_root_entries(paths.game_root)
    manager_exe = get_manager_executable_name()
    reserved = set(RESERVED_TOP_LEVEL_NAMES) | {manager_exe}

    warnings = detect_case_warnings(selected, game_entries, case_sensitive=case_sensitive)

    phase0_disable_originals: list[tuple[str, bool, str, str]] = []
    phase1_renames: list[tuple[str, bool, str, str]] = []
    phase2_hide_orig_bigs: list[tuple[str, str, str]] = []
    phase3_moves: list[tuple[str, str, bool, str, str]] = []
    phase4_enables: list[tuple[str, str, str, str]] = []
    baseline_overrides: dict[str, dict[str, str]] = {}

    # Track top-level swapped entries (exact names) so Feature 2 overlap check runs cleanly.
    swapped_top_entries: dict[str, bool] = {}  # matched_game_name -> game_is_dir

    for logical_name in selected:
        disk_name, is_top_big, currently_hidden = entry_map[logical_name]
        src_mod = mod_dir / disk_name
        if not path_lexists(src_mod):
            raise PreflightError(
                f"Selected entry is missing from mod '{mod_name}': {src_mod}"
            )
        if os.path.islink(to_long_path(src_mod)):
            raise PreflightError(
                f"Refusing to activate top-level symlink in mod '{mod_name}': {src_mod}"
            )
        if (
            match_entry_name(logical_name, reserved, case_sensitive=case_sensitive) is not None
            or logical_name.endswith(BACKUP_SUFFIX)
            or logical_name.endswith(LEGACY_BACKUP_SUFFIX)
        ):
            raise PreflightError(
                f"Refusing to swap reserved top-level entry '{logical_name}'."
            )

        mod_is_dir = src_mod.is_dir()
        matched_game_name = match_entry_name(
            logical_name, game_entries, case_sensitive=case_sensitive
        )

        if matched_game_name is not None:
            game_entry_path = paths.game_root / matched_game_name
            bak_name = f"{matched_game_name}{BACKUP_SUFFIX}"
            bak_collision = match_entry_name(
                bak_name, game_entries, case_sensitive=case_sensitive
            )
            if bak_collision is not None:
                raise CollisionError(
                    f"Backup collision detected: '{paths.game_root / bak_collision}' already exists. "
                    "Refusing to overwrite; restore originals or inspect manually before activating."
                )

            game_is_dir = game_entry_path.is_dir()
            swapped_top_entries[matched_game_name] = game_is_dir
            if mod_is_dir != game_is_dir:
                warnings.append(
                    f"Type mismatch for '{logical_name}': mod entry is a "
                    f"{'folder' if mod_is_dir else 'file'}, while game entry "
                    f"'{matched_game_name}' is a {'folder' if game_is_dir else 'file'}."
                )

            phase1_renames.append(
                (
                    matched_game_name,
                    game_is_dir,
                    to_rel_posix(game_entry_path, paths.game_root),
                    to_rel_posix(paths.game_root / bak_name, paths.game_root),
                )
            )

            # Phase 2: hide any live '.big' inside a conflicting original folder.
            if game_is_dir:
                for rel_big in find_live_bigs(game_entry_path):
                    src_big = game_entry_path.joinpath(*rel_big.split("/"))
                    dst_big = game_entry_path.joinpath(*(f"{rel_big}{BACKUP_SUFFIX}".split("/")))
                    if path_lexists(dst_big):
                        raise CollisionError(
                            f"Collision inside original folder: '{dst_big}' already exists. "
                            "Refusing to overwrite; inspect manually before activating."
                        )
                    phase2_hide_orig_bigs.append(
                        (
                            matched_game_name,
                            f"{bak_name}/{rel_big}",
                            f"{bak_name}/{rel_big}{BACKUP_SUFFIX}",
                        )
                    )

        # Phase 3 & 4
        if is_top_big:
            if not currently_hidden:
                hidden_mod_path = mod_dir / f"{disk_name}{BACKUP_SUFFIX}"
                if path_lexists(hidden_mod_path):
                    raise CollisionError(
                        f"Collision in mod folder: '{hidden_mod_path}' already exists. "
                        "Refusing to overwrite."
                    )
                phase3_moves.append(
                    (
                        "hide_mod_big",
                        logical_name,
                        False,
                        f"{MODS_DIR_NAME}/{mod_name}/{disk_name}",
                        f"{MODS_DIR_NAME}/{mod_name}/{disk_name}{BACKUP_SUFFIX}",
                    )
                )
                staged_mod_src = f"{MODS_DIR_NAME}/{mod_name}/{disk_name}{BACKUP_SUFFIX}"
            else:
                staged_mod_src = f"{MODS_DIR_NAME}/{mod_name}/{disk_name}"

            # If a conflicting original occupies '<name>.OFF', stage the incoming mod .big
            # under '<name>.modtmp.OFF' so both stay hidden and neither overwrites the other.
            if matched_game_name is not None:
                staged_game_dst = f"{logical_name}{MOD_BIG_STAGING_SUFFIX}"
            else:
                staged_game_dst = f"{logical_name}{BACKUP_SUFFIX}"

            staging_collision = match_entry_name(
                staged_game_dst, game_entries, case_sensitive=case_sensitive
            )
            if staging_collision is not None:
                raise CollisionError(
                    f"Staging collision detected: '{paths.game_root / staging_collision}' already exists. "
                    "Refusing to overwrite."
                )

            phase3_moves.append(
                ("move_mod_in", logical_name, False, staged_mod_src, staged_game_dst)
            )
            phase4_enables.append(
                ("enable_big", logical_name, staged_game_dst, logical_name)
            )
        else:
            if mod_is_dir:
                nested_disk_rels = find_nested_bigs(src_mod, include_off=True)
                nested_managed: list[tuple[str, str, bool]] = []
                for rel_inside_dir in nested_disk_rels:
                    full_rel_in_mod = f"{disk_name}/{rel_inside_dir}"
                    is_hid = is_hidden_big_filename(rel_inside_dir)
                    if is_hid and full_rel_in_mod not in app_managed_rels:
                        # User-made '.OFF' inside folder — leave untouched.
                        continue
                    nested_managed.append(
                        (rel_inside_dir, logical_big_key(full_rel_in_mod), is_hid)
                    )

                all_nested_logical = [item[1] for item in nested_managed]
                selected_nested_set = set(
                    config.get_effective_nested_bigs(mod_name, all_nested_logical)
                )

                for rel_inside_dir, full_logical, is_hid in nested_managed:
                    is_ticked = full_logical in selected_nested_set
                    if not is_hid:
                        # Live nested '.big' inside mod folder: hide it BEFORE moving the folder.
                        hidden_rel = f"{rel_inside_dir}{BACKUP_SUFFIX}"
                        hidden_abs = src_mod.joinpath(*hidden_rel.split("/"))
                        if path_lexists(hidden_abs):
                            raise CollisionError(
                                f"Collision inside mod folder: '{hidden_abs}' already exists. "
                                "Refusing to overwrite."
                            )
                        phase3_moves.append(
                            (
                                "hide_mod_big",
                                logical_name,
                                False,
                                f"{MODS_DIR_NAME}/{mod_name}/{disk_name}/{rel_inside_dir}",
                                f"{MODS_DIR_NAME}/{mod_name}/{disk_name}/{hidden_rel}",
                            )
                        )
                        baseline_overrides.setdefault(logical_name, {})[rel_inside_dir] = hidden_rel
                        if is_ticked:
                            phase4_enables.append(
                                (
                                    "enable_nested_big",
                                    logical_name,
                                    f"{logical_name}/{hidden_rel}",
                                    f"{logical_name}/{rel_inside_dir}",
                                )
                            )
                    elif is_ticked:
                        live_rel_inside_dir = strip_off_suffix(rel_inside_dir)
                        live_abs = src_mod.joinpath(*live_rel_inside_dir.split("/"))
                        if path_lexists(live_abs):
                            raise CollisionError(
                                f"Collision inside mod folder: both '{live_abs}' and "
                                f"'{src_mod.joinpath(*rel_inside_dir.split('/'))}' exist."
                            )
                        phase4_enables.append(
                            (
                                "enable_nested_big",
                                logical_name,
                                f"{logical_name}/{rel_inside_dir}",
                                f"{logical_name}/{live_rel_inside_dir}",
                            )
                        )

            phase3_moves.append(
                (
                    "move_mod_in",
                    logical_name,
                    mod_is_dir,
                    f"{MODS_DIR_NAME}/{mod_name}/{disk_name}",
                    logical_name,
                )
            )

    # Phase 0: Feature 2 — Disable original files listed per mod.
    # Runs BEFORE whole-folder swaps; restore reverses it AFTER swapped folders are restored.
    raw_disable_list = config.get_disable_original(mod_name)
    # Sort shallowest-first so nested duplicates under a disabled folder are skipped cleanly.
    sorted_disable_list = sorted(raw_disable_list, key=lambda p: (p.count("/"), p))
    scheduled_disabled_dirs: list[str] = []

    for rel_path in sorted_disable_list:
        top_segment = rel_path.split("/", 1)[0]
        # Overlap with a swapped whole folder or conflicting file: swap takes precedence.
        matched_swap = match_entry_name(
            top_segment, swapped_top_entries.keys(), case_sensitive=case_sensitive
        )
        if matched_swap is not None:
            is_swap_dir = swapped_top_entries[matched_swap]
            if is_swap_dir or rel_path == top_segment:
                warnings.append(
                    f"Redundant 'disable original' entry '{rel_path}' skipped "
                    f"(the mod swaps '{matched_swap}' whole)."
                )
                continue

        # Overlap with an ancestor directory already scheduled to be disabled.
        if any(rel_path == d or rel_path.startswith(d + "/") for d in scheduled_disabled_dirs):
            warnings.append(
                f"Redundant 'disable original' entry '{rel_path}' skipped "
                "(inside a parent folder already being disabled)."
            )
            continue

        target_path = from_rel_posix(rel_path, paths.game_root)
        if not path_lexists(target_path):
            warnings.append(
                f"Disable original path no longer exists (skipped): '{rel_path}'"
            )
            continue

        off_rel = f"{rel_path}{BACKUP_SUFFIX}"
        off_path = from_rel_posix(off_rel, paths.game_root)
        if path_lexists(off_path):
            raise CollisionError(
                f"Disable original collision: '{off_path}' already exists. "
                "Aborting activation before any change (may be a user-made .OFF item)."
            )

        is_target_dir = target_path.is_dir()
        if is_target_dir:
            scheduled_disabled_dirs.append(rel_path)

        phase0_disable_originals.append((rel_path, is_target_dir, rel_path, off_rel))

    operations: list[Operation] = []
    next_id = 1
    for entry_name, is_dir, src, dst in phase0_disable_originals:
        operations.append(
            Operation(
                id=next_id,
                type="disable_original",
                entry_name=entry_name,
                is_dir=is_dir,
                src=src,
                dst=dst,
                status="pending",
            )
        )
        next_id += 1
    for entry_name, is_dir, src, dst in phase1_renames:
        operations.append(
            Operation(
                id=next_id,
                type="rename_original",
                entry_name=entry_name,
                is_dir=is_dir,
                src=src,
                dst=dst,
                status="pending",
            )
        )
        next_id += 1
    for entry_name, src, dst in phase2_hide_orig_bigs:
        operations.append(
            Operation(
                id=next_id,
                type="hide_original_big",
                entry_name=entry_name,
                is_dir=False,
                src=src,
                dst=dst,
                status="pending",
            )
        )
        next_id += 1
    for op_type, entry_name, is_dir, src, dst in phase3_moves:
        operations.append(
            Operation(
                id=next_id,
                type=op_type,
                entry_name=entry_name,
                is_dir=is_dir,
                src=src,
                dst=dst,
                status="pending",
            )
        )
        next_id += 1
    for op_type, entry_name, src, dst in phase4_enables:
        operations.append(
            Operation(
                id=next_id,
                type=op_type,
                entry_name=entry_name,
                is_dir=False,
                src=src,
                dst=dst,
                status="pending",
            )
        )
        next_id += 1

    return ActivationPlan(
        mod_name=mod_name,
        selected_entries=selected,
        operations=operations,
        warnings=warnings,
        baseline_overrides=baseline_overrides,
    )


def activate_mod(
    paths: AppPaths,
    mod_name: str,
    config: AppConfig,
    *,
    logger: Optional[logging.Logger] = None,
    progress_cb: Optional[ProgressCallback] = None,
    case_sensitive: Optional[bool] = None,
    running_check_fn: Optional[RunningCheckFn] = None,
    _move_fn: Optional[Callable[..., str]] = None,
    _after_op_hook: Optional[AfterOpHook] = None,
) -> ActivationResult:
    """Activate a prepared mod atomically with manifest journaling and auto-rollback.

    _move_fn and _after_op_hook are optional hooks used by unit tests to inspect
    intermediate filesystem states or inject crash/error simulations.
    """
    existing_state = load_state(paths.state_path)
    plan = preflight_check(
        paths,
        mod_name,
        config,
        case_sensitive=case_sensitive,
        running_check_fn=running_check_fn,
    )

    if logger:
        for warn in plan.warnings:
            logger.warning("[%s] %s", mod_name, warn)

    if config.dry_run:
        if logger:
            logger.info(
                "[DRY RUN] Would activate mod '%s' (%d operation(s)):",
                mod_name,
                len(plan.operations),
            )
            for op in plan.operations:
                logger.info(
                    "[DRY RUN]   #%d %s: '%s' -> '%s'",
                    op.id,
                    op.type,
                    paths.game_root / op.src,
                    paths.game_root / op.dst,
                )
        return ActivationResult(
            mod_name=mod_name,
            operations_count=len(plan.operations),
            warnings=plan.warnings,
            dry_run=True,
        )

    # Capture directory file baselines so play-generated files can be logged on restore.
    # Apply any Phase 3 hide_mod_big overrides so renamed '.big' -> '.big.OFF' files
    # match the state of GameRoot/<dir> right after Phase 4 is reversed on deactivation.
    mod_dir = paths.mod_dir(mod_name)
    dir_baselines: dict[str, list[str]] = {}
    for entry_name in plan.selected_entries:
        entry_path = mod_dir / entry_name
        if entry_path.is_dir():
            overrides = plan.baseline_overrides.get(entry_name, {})
            raw_files = snapshot_files(entry_path, logger=logger)
            dir_baselines[entry_name] = sorted(overrides.get(f, f) for f in raw_files)
    save_baseline(paths.baseline_path, mod_name, dir_baselines)

    # Persist all planned operations as 'pending' BEFORE making any filesystem change.
    state = ManifestState(
        status="activating",
        active_mod=mod_name,
        started_at=utc_now_iso(),
        operations=plan.operations,
        auto_hidden=list(existing_state.auto_hidden),
    )
    save_state(paths.state_path, state)

    move_impl = safe_move if _move_fn is None else _move_fn
    total = len(state.operations)
    current_op: Optional[Operation] = None

    if logger:
        logger.info("Activating mod '%s' (%d operation(s))...", mod_name, total)

    try:
        for idx, op in enumerate(state.operations, start=1):
            current_op = op
            src_path = paths.game_root / op.src
            dst_path = paths.game_root / op.dst
            # op is already persisted as 'pending' in state.json before moving.
            move_impl(src_path, dst_path, dry_run=False, logger=logger)
            op.status = "done"
            if op.type == "hide_mod_big":
                state.record_auto_hidden_done(op.src, op.dst)
            save_state(paths.state_path, state)
            if _after_op_hook is not None:
                _after_op_hook(op, state)
            if progress_cb is not None:
                progress_cb(idx, total, f"{op.src} -> {op.dst}")

        state.status = "active"
        save_state(paths.state_path, state)
        config.last_used_mod = mod_name
        save_config(paths.config_path, config)
        if logger:
            logger.info("Mod '%s' is now ACTIVE.", mod_name)
        return ActivationResult(
            mod_name=mod_name,
            operations_count=total,
            warnings=plan.warnings,
            dry_run=False,
        )
    except Exception as exc:
        failed_desc = (
            f"{current_op.src} -> {current_op.dst}" if current_op is not None else "unknown op"
        )
        if logger:
            logger.error(
                "Activation of '%s' failed during '%s': %s. Rolling back...",
                mod_name,
                failed_desc,
                exc,
            )
        rollback_result = restore_all(
            paths,
            config=config,
            logger=logger,
            is_recovery=True,
        )
        raise ActivationError(
            f"Activation of '{mod_name}' failed on '{failed_desc}': {exc}",
            cause=exc,
            rollback_result=rollback_result,
        ) from exc


def switch_and_activate_mod(
    paths: AppPaths,
    target_mod: str,
    config: AppConfig,
    *,
    logger: Optional[logging.Logger] = None,
    progress_cb: Optional[ProgressCallback] = None,
    case_sensitive: Optional[bool] = None,
    running_check_fn: Optional[RunningCheckFn] = None,
) -> ActivationResult:
    """Activate target_mod; if another mod is cleanly active, deactivate it first.

    If state is interrupted ('activating' or 'restoring'), raises DirtyStateError
    so the user must run Restore explicitly.
    """
    state = load_state(paths.state_path)
    if state.is_interrupted:
        raise DirtyStateError(
            f"Unfinished session detected (status='{state.status}', active_mod={state.active_mod!r}). "
            "Restore originals before activating a mod."
        )

    if state.status == "active":
        if logger:
            logger.info(
                "Mod '%s' is currently active; restoring it before activating '%s'.",
                state.active_mod,
                target_mod,
            )
        restore_res = restore_all(paths, config=config, logger=logger)
        if not restore_res.success:
            raise DirtyStateError(
                f"Failed to deactivate current mod '{state.active_mod}': "
                + "; ".join(restore_res.errors)
            )
        if config.dry_run and logger:
            logger.info(
                "[DRY RUN] Would proceed to activate '%s' after restoring '%s'.",
                target_mod,
                state.active_mod,
            )
            return ActivationResult(
                mod_name=target_mod,
                operations_count=0,
                warnings=[],
                dry_run=True,
            )

    return activate_mod(
        paths,
        target_mod,
        config,
        logger=logger,
        progress_cb=progress_cb,
        case_sensitive=case_sensitive,
        running_check_fn=running_check_fn,
    )
