"""Tests for .big/.OFF ordering, auto-hide, parked original .bigs, and nested .big toggles."""

from __future__ import annotations

import logging

import pytest

from core.activate import activate_mod
from core.big_files import hide_bigs_in_mods
from core.config import AppConfig, load_config, save_config
from core.manifest import ManifestState, Operation, load_state
from core.paths import AppPaths
from core.prepare import load_prepared_record, prepare_mod
from core.restore import restore_all
from tests.conftest import never_running, tree_snapshot, write_bytes


def test_top_level_big_enable_and_disable_order_never_live_early(fake_game: AppPaths) -> None:
    """Assert via hooks that ModA.big moves while '.OFF' and strips '.OFF' last;
    on disable, '.OFF' is added back first before moving back into Mods/.
    """
    cfg = AppConfig()
    prepare_mod(fake_game, "ModA", config=cfg, case_sensitive=True)
    hide_bigs_in_mods(fake_game, config=cfg)

    seen_enable_ops: list[tuple[str, bool, bool]] = []

    def after_enable_op(op: Operation, state: ManifestState) -> None:
        mod_a_live = (fake_game.game_root / "ModA.big").exists()
        mod_a_hidden = (fake_game.game_root / "ModA.big.OFF").exists()
        seen_enable_ops.append((f"{op.type}:{op.dst}", mod_a_live, mod_a_hidden))
        # ModA.big must NEVER be live in GameRoot until its enable_big op runs!
        if op.type != "enable_big" and not (
            op.type == "enable_nested_big" and (fake_game.game_root / "ModA.big").exists()
        ):
            assert not mod_a_live, f"ModA.big became live too early at op {op}"

    activate_mod(
        fake_game,
        "ModA",
        cfg,
        case_sensitive=True,
        running_check_fn=never_running,
        _after_op_hook=after_enable_op,
    )
    # Conflicting original INIZH.big is parked with .OFF while active.
    assert (fake_game.game_root / "INIZH.big.OFF").read_bytes() == b"vanilla-inizh-big"
    assert (fake_game.game_root / "INIZH.big").read_bytes() == b"modA-inizh-big"
    assert (fake_game.game_root / "ModA.big").read_bytes() == b"modA-new-big"
    # Confirm enable_big ran AFTER move_mod_in.
    move_idx = next(i for i, x in enumerate(seen_enable_ops) if x[0] == "move_mod_in:ModA.big.OFF")
    enable_idx = next(i for i, x in enumerate(seen_enable_ops) if x[0] == "enable_big:ModA.big")
    assert enable_idx > move_idx
    assert seen_enable_ops[move_idx][1] is False and seen_enable_ops[move_idx][2] is True

    seen_disable_ops: list[tuple[str, bool, bool]] = []

    def after_disable_op(op: Operation) -> None:
        mod_a_live = (fake_game.game_root / "ModA.big").exists()
        mod_a_hidden = (fake_game.game_root / "ModA.big.OFF").exists()
        seen_disable_ops.append((f"{op.type}:{op.src}", mod_a_live, mod_a_hidden))
        if op.type == "enable_big" and op.dst == "ModA.big":
            # Immediately after reversing enable_big, ModA.big is back to .OFF in GameRoot.
            assert not mod_a_live and mod_a_hidden
        if op.type == "move_mod_in" and op.entry_name == "ModA.big":
            # Moving back happens only after .OFF was restored.
            assert not mod_a_live and not mod_a_hidden
            assert (fake_game.mod_dir("ModA") / "ModA.big.OFF").exists()

    restore_all(fake_game, config=cfg, _after_op_hook=after_disable_op)
    rev_enable_idx = next(i for i, x in enumerate(seen_disable_ops) if x[0] == "enable_big:ModA.big.OFF")
    rev_move_idx = next(i for i, x in enumerate(seen_disable_ops) if x[0] == "move_mod_in:Mods/ModA/ModA.big.OFF")
    assert rev_enable_idx < rev_move_idx
    assert (fake_game.game_root / "INIZH.big").read_bytes() == b"vanilla-inizh-big"
    assert not (fake_game.game_root / "INIZH.big.OFF").exists()


def test_parked_original_folder_bigs_get_off_and_restore(
    fake_game: AppPaths,
) -> None:
    write_bytes(fake_game.game_root / "Data" / "VanillaSub.big", b"vanilla-sub-big")
    expected_vanilla = tree_snapshot(fake_game.game_root, ignore_names={"Mods"})
    cfg = AppConfig()
    prepare_mod(fake_game, "ModA", config=cfg, case_sensitive=True)
    hide_bigs_in_mods(fake_game, config=cfg)

    activate_mod(fake_game, "ModA", cfg, case_sensitive=True, running_check_fn=never_running)

    # Parked original folder Data.OFF must have VanillaSub.big hidden as VanillaSub.big.OFF.
    assert (fake_game.game_root / "Data.OFF" / "VanillaSub.big.OFF").read_bytes() == b"vanilla-sub-big"
    assert not (fake_game.game_root / "Data.OFF" / "VanillaSub.big").exists()
    # ModA's prepared folder Data has filler VanillaSub.big enabled as VanillaSub.big.
    assert (fake_game.game_root / "Data" / "VanillaSub.big").read_bytes() == b"vanilla-sub-big"
    assert not (fake_game.game_root / "Data" / "VanillaSub.big.OFF").exists()

    restore_res = restore_all(fake_game, config=cfg)
    assert restore_res.success
    assert restore_res.new_files_created == []  # Enabling filler .big is NOT a "new file".
    assert tree_snapshot(fake_game.game_root, ignore_names={"Mods"}) == expected_vanilla
    assert (fake_game.mod_dir("ModA") / "Data" / "VanillaSub.big.OFF").exists()
    assert not (fake_game.mod_dir("ModA") / "Data" / "VanillaSub.big").exists()


def test_nested_big_toggle_stays_off_and_persists_in_config(
    fake_game: AppPaths,
    vanilla_snapshot: dict[str, str],
) -> None:
    write_bytes(fake_game.mod_dir("ModA") / "Data" / "EnabledPack.big", b"enabled-pack")
    write_bytes(fake_game.mod_dir("ModA") / "Data" / "OptionalPack.big", b"optional-pack")
    cfg = AppConfig()
    prepare_mod(fake_game, "ModA", config=cfg, case_sensitive=True)
    hide_bigs_in_mods(fake_game, config=cfg)

    # Untick OptionalPack.big, leave EnabledPack.big ticked.
    cfg.set_mod_selection(
        "ModA",
        selected_entries=["Data", "INIZH.big", "ModA.big", "notes.txt"],
        current_entries=["Data", "INIZH.big", "ModA.big", "notes.txt"],
        selected_nested_bigs=["Data/EnabledPack.big"],
        current_nested_bigs=["Data/EnabledPack.big", "Data/OptionalPack.big"],
    )
    save_config(fake_game.config_path, cfg)

    reloaded = load_config(fake_game.config_path)
    assert reloaded.get_effective_nested_bigs(
        "ModA", ["Data/EnabledPack.big", "Data/OptionalPack.big"]
    ) == ["Data/EnabledPack.big"]

    activate_mod(fake_game, "ModA", reloaded, case_sensitive=True, running_check_fn=never_running)
    assert (fake_game.game_root / "Data" / "EnabledPack.big").read_bytes() == b"enabled-pack"
    assert not (fake_game.game_root / "Data" / "EnabledPack.big.OFF").exists()
    # Unticked nested .big stays hidden with '.OFF' inside the moved folder.
    assert (fake_game.game_root / "Data" / "OptionalPack.big.OFF").read_bytes() == b"optional-pack"
    assert not (fake_game.game_root / "Data" / "OptionalPack.big").exists()

    res = restore_all(fake_game, config=reloaded)
    assert res.success
    assert tree_snapshot(fake_game.game_root, ignore_names={"Mods"}) == vanilla_snapshot
    assert (fake_game.mod_dir("ModA") / "Data" / "EnabledPack.big.OFF").exists()
    assert (fake_game.mod_dir("ModA") / "Data" / "OptionalPack.big.OFF").exists()


def test_auto_hide_skips_collisions_and_preserves_user_off_and_updates_filler(
    fake_game: AppPaths,
    caplog: pytest.LogCaptureFixture,
) -> None:
    logger = logging.getLogger("test_auto_hide")
    logger.setLevel(logging.INFO)

    # Pre-existing user-made '.OFF' file (must NEVER be touched or added to auto_hidden).
    user_off = fake_game.mod_dir("ModA") / "UserDisabled.big.OFF"
    write_bytes(user_off, b"user-made-off")

    # Collision: both Conflict.big and Conflict.big.OFF exist.
    write_bytes(fake_game.mod_dir("ModB") / "Conflict.big", b"live-conflict")
    write_bytes(fake_game.mod_dir("ModB") / "Conflict.big.OFF", b"existing-off-conflict")

    # Legacy live filler record in ModA's .modmgr_prepared.json.
    write_bytes(fake_game.mod_dir("ModA") / "Data" / "LegacyFiller.big", b"legacy-filler")
    prepare_mod(fake_game, "ModA", case_sensitive=True)
    # Manually inject legacy live filler path as v1 would have recorded it.
    rec = load_prepared_record(fake_game.prepared_path("ModA"), mod_name="ModA")
    assert rec is not None
    rec.filler_files.append("Data/LegacyFiller.big")
    fake_game.prepared_path("ModA").write_text(
        __import__("json").dumps(rec.to_dict()), encoding="utf-8"
    )

    with caplog.at_level(logging.WARNING, logger="test_auto_hide"):
        result = hide_bigs_in_mods(fake_game, logger=logger)

    assert len(result.skipped_collisions) == 1
    assert any("Conflict.big" in r.message for r in caplog.records)
    # Collision files untouched and neither overwritten.
    assert (fake_game.mod_dir("ModB") / "Conflict.big").read_bytes() == b"live-conflict"
    assert (fake_game.mod_dir("ModB") / "Conflict.big.OFF").read_bytes() == b"existing-off-conflict"
    # All non-colliding live .bigs hidden with .OFF.
    assert (fake_game.mod_dir("ModA") / "ModA.big.OFF").exists()
    assert (fake_game.mod_dir("ModA") / "INIZH.big.OFF").exists()
    assert (fake_game.mod_dir("ModB") / "ModB.big.OFF").exists()
    # User-made .OFF is untouched and NOT recorded in state.auto_hidden.
    assert user_off.read_bytes() == b"user-made-off"
    state = load_state(fake_game.state_path)
    assert "Mods/ModA/UserDisabled.big.OFF" not in state.app_hidden_dst_set()
    # Legacy filler record updated from .big to .big.OFF.
    updated_rec = load_prepared_record(fake_game.prepared_path("ModA"), mod_name="ModA")
    assert updated_rec is not None
    assert "Data/LegacyFiller.big.OFF" in updated_rec.filler_files
    assert "Data/LegacyFiller.big" not in updated_rec.filler_files


def test_auto_hide_dry_run_changes_nothing(fake_game: AppPaths) -> None:
    cfg = AppConfig(dry_run=True)
    mods_before = tree_snapshot(fake_game.mods_dir)

    res = hide_bigs_in_mods(fake_game, config=cfg)
    assert res.dry_run
    assert res.hidden_count >= 3  # ModA.big, INIZH.big, ModB.big
    assert tree_snapshot(fake_game.mods_dir) == mods_before
    assert load_state(fake_game.state_path).auto_hidden == []
