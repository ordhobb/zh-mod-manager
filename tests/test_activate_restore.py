"""Tests for activation, deactivation, switching, selection, dry run, and new play files."""

from __future__ import annotations

import logging
import shutil
from pathlib import Path

import pytest

from core.activate import activate_mod, switch_and_activate_mod
from core.big_files import hide_bigs_in_mods
from core.config import AppConfig
from core.errors import CollisionError, DirtyStateError, PreflightError
from core.manifest import load_state
from core.paths import AppPaths
from core.prepare import prepare_mod
from core.restore import restore_all
from tests.conftest import never_running, tree_snapshot, write_bytes


def test_activate_and_restore_returns_byte_identical_vanilla(
    fake_game: AppPaths,
    vanilla_snapshot: dict[str, str],
) -> None:
    cfg = AppConfig()
    prepare_mod(fake_game, "ModA", config=cfg, case_sensitive=True)
    hide_bigs_in_mods(fake_game, config=cfg)

    act_res = activate_mod(
        fake_game, "ModA", cfg, case_sensitive=True, running_check_fn=never_running
    )
    assert not act_res.dry_run
    state = load_state(fake_game.state_path)
    assert state.status == "active"
    assert state.active_mod == "ModA"

    # Conflicting folder (Data), conflicting file (INIZH.big), and new file (ModA.big) active.
    assert (fake_game.game_root / "Data" / "INI" / "GameData.ini").read_bytes() == b"modA-gamedata"
    assert (fake_game.game_root / "Data" / "INI" / "Weapon.ini").read_bytes() == b"vanilla-weapon"
    assert (fake_game.game_root / "Data.OFF" / "INI" / "GameData.ini").read_bytes() == b"vanilla-gamedata"
    assert (fake_game.game_root / "INIZH.big").read_bytes() == b"modA-inizh-big"
    assert (fake_game.game_root / "INIZH.big.OFF").read_bytes() == b"vanilla-inizh-big"
    assert (fake_game.game_root / "ModA.big").read_bytes() == b"modA-new-big"
    assert not (fake_game.game_root / ".modmgr_prepared.json").exists()

    restore_res = restore_all(fake_game, config=cfg)
    assert restore_res.success
    assert load_state(fake_game.state_path).is_clean
    assert tree_snapshot(fake_game.game_root, ignore_names={"Mods"}) == vanilla_snapshot
    # ModA's own files returned safely; disabled .big files remain hidden with '.OFF'.
    assert (fake_game.mod_dir("ModA") / "Data" / "INI" / "GameData.ini").read_bytes() == b"modA-gamedata"
    assert (fake_game.mod_dir("ModA") / "INIZH.big.OFF").read_bytes() == b"modA-inizh-big"
    assert (fake_game.mod_dir("ModA") / "ModA.big.OFF").read_bytes() == b"modA-new-big"
    assert not (fake_game.mod_dir("ModA") / "INIZH.big").exists()
    assert not (fake_game.mod_dir("ModA") / "ModA.big").exists()
    assert fake_game.prepared_path("ModA").is_file()


def test_switch_from_mod_a_to_mod_b_deactivates_a_first(
    fake_game: AppPaths,
    vanilla_snapshot: dict[str, str],
) -> None:
    cfg = AppConfig()
    prepare_mod(fake_game, "ModA", config=cfg, case_sensitive=True)
    prepare_mod(fake_game, "ModB", config=cfg, case_sensitive=True)
    hide_bigs_in_mods(fake_game, config=cfg)

    activate_mod(fake_game, "ModA", cfg, case_sensitive=True, running_check_fn=never_running)
    assert (fake_game.game_root / "ModA.big").exists()

    switch_and_activate_mod(
        fake_game, "ModB", cfg, case_sensitive=True, running_check_fn=never_running
    )
    state = load_state(fake_game.state_path)
    assert state.status == "active"
    assert state.active_mod == "ModB"
    # ModA is completely gone from GameRoot and back in Mods/ModA (with .OFF on .bigs).
    assert not (fake_game.game_root / "ModA.big").exists()
    assert not (fake_game.game_root / "Data.OFF").exists()
    assert (fake_game.game_root / "Data" / "INI" / "GameData.ini").read_bytes() == b"vanilla-gamedata"
    assert (fake_game.mod_dir("ModA") / "ModA.big.OFF").exists()
    # ModB is active.
    assert (fake_game.game_root / "ModB.big").exists()
    assert (fake_game.game_root / "Art" / "Textures" / "tank.dds").read_bytes() == b"modB-tank"

    restore_all(fake_game, config=cfg)
    assert tree_snapshot(fake_game.game_root, ignore_names={"Mods"}) == vanilla_snapshot


def test_unselected_entries_are_not_touched(
    fake_game: AppPaths,
    vanilla_snapshot: dict[str, str],
) -> None:
    cfg = AppConfig()
    prepare_mod(fake_game, "ModA", config=cfg, case_sensitive=True)
    hide_bigs_in_mods(fake_game, config=cfg)

    # Deselect INIZH.big and notes.txt; leave Data and ModA.big selected.
    cfg.set_mod_selection(
        "ModA",
        selected_entries=["Data", "ModA.big"],
        current_entries=["Data", "INIZH.big", "ModA.big", "notes.txt"],
    )
    # Adding a brand-new entry afterwards should default to selected.
    write_bytes(fake_game.mod_dir("ModA") / "Bonus.big", b"bonus")
    hide_bigs_in_mods(fake_game, config=cfg)
    effective = cfg.get_effective_selection(
        "ModA", ["Bonus.big", "Data", "INIZH.big", "ModA.big", "notes.txt"]
    )
    assert effective == ["Bonus.big", "Data", "ModA.big"]

    activate_mod(fake_game, "ModA", cfg, case_sensitive=True, running_check_fn=never_running)
    assert (fake_game.game_root / "INIZH.big").read_bytes() == b"vanilla-inizh-big"
    assert not (fake_game.game_root / "INIZH.big.OFF").exists()
    assert not (fake_game.game_root / "notes.txt").exists()
    assert (fake_game.mod_dir("ModA") / "notes.txt").exists()
    assert (fake_game.game_root / "Bonus.big").read_bytes() == b"bonus"
    assert (fake_game.game_root / "ModA.big").read_bytes() == b"modA-new-big"

    restore_all(fake_game, config=cfg)
    assert tree_snapshot(fake_game.game_root, ignore_names={"Mods"}) == vanilla_snapshot


def test_refuses_activation_on_backup_collision(fake_game: AppPaths) -> None:
    cfg = AppConfig()
    prepare_mod(fake_game, "ModA", config=cfg, case_sensitive=True)
    # Create a pre-existing .OFF collision.
    write_bytes(fake_game.game_root / "INIZH.big.OFF", b"existing-backup")

    with pytest.raises(CollisionError):
        activate_mod(fake_game, "ModA", cfg, case_sensitive=True, running_check_fn=never_running)

    assert load_state(fake_game.state_path).is_clean
    assert (fake_game.game_root / "INIZH.big").read_bytes() == b"vanilla-inizh-big"
    assert (fake_game.game_root / "INIZH.big.OFF").read_bytes() == b"existing-backup"


def test_refuses_activation_when_state_is_dirty(fake_game: AppPaths) -> None:
    cfg = AppConfig()
    prepare_mod(fake_game, "ModA", config=cfg, case_sensitive=True)
    prepare_mod(fake_game, "ModB", config=cfg, case_sensitive=True)
    hide_bigs_in_mods(fake_game, config=cfg)

    activate_mod(fake_game, "ModA", cfg, case_sensitive=True, running_check_fn=never_running)
    with pytest.raises(DirtyStateError):
        activate_mod(fake_game, "ModB", cfg, case_sensitive=True, running_check_fn=never_running)


def test_refuses_empty_or_metadata_only_mod(fake_game: AppPaths) -> None:
    cfg = AppConfig()
    empty_mod = fake_game.mod_dir("EmptyMod")
    empty_mod.mkdir(parents=True)
    prepare_mod(fake_game, "EmptyMod", config=cfg, case_sensitive=True)

    with pytest.raises(PreflightError, match="nothing to activate"):
        activate_mod(
            fake_game, "EmptyMod", cfg, case_sensitive=True, running_check_fn=never_running
        )


def test_new_files_created_during_play_are_kept_and_logged(
    fake_game: AppPaths,
    caplog: pytest.LogCaptureFixture,
) -> None:
    cfg = AppConfig()
    logger = logging.getLogger("test_new_play_files")
    logger.setLevel(logging.INFO)

    prepare_mod(fake_game, "ModA", config=cfg, logger=logger, case_sensitive=True)
    hide_bigs_in_mods(fake_game, config=cfg, logger=logger)
    activate_mod(
        fake_game,
        "ModA",
        cfg,
        logger=logger,
        case_sensitive=True,
        running_check_fn=never_running,
    )

    # Simulate the game creating a new file inside the swapped Data folder during play.
    write_bytes(fake_game.game_root / "Data" / "INI" / "GeneratedCache.bin", b"runtime-data")

    with caplog.at_level(logging.INFO, logger="test_new_play_files"):
        res = restore_all(fake_game, config=cfg, logger=logger)

    assert res.success
    assert res.new_files_created == ["Data/INI/GeneratedCache.bin"]
    assert (fake_game.mod_dir("ModA") / "Data" / "INI" / "GeneratedCache.bin").read_bytes() == b"runtime-data"
    assert not (fake_game.game_root / "Data" / "INI" / "GeneratedCache.bin").exists()
    assert any("GeneratedCache.bin" in rec.message for rec in caplog.records)


def test_dry_run_activate_and_restore_change_nothing(
    fake_game: AppPaths,
    vanilla_snapshot: dict[str, str],
) -> None:
    prepare_mod(fake_game, "ModA", case_sensitive=True)
    mod_before = tree_snapshot(fake_game.mod_dir("ModA"))

    dry_cfg = AppConfig(dry_run=True)
    res = activate_mod(
        fake_game, "ModA", dry_cfg, case_sensitive=True, running_check_fn=never_running
    )
    assert res.dry_run
    assert load_state(fake_game.state_path).is_clean
    assert tree_snapshot(fake_game.game_root, ignore_names={"Mods"}) == vanilla_snapshot
    assert tree_snapshot(fake_game.mod_dir("ModA")) == mod_before


def test_moving_entire_game_folder_keeps_everything_working(tmp_path: Path) -> None:
    orig_root = tmp_path / "Location One"
    write_bytes(orig_root / "Data" / "INI" / "GameData.ini", b"vanilla")
    write_bytes(orig_root / "Mods" / "ModA" / "Data" / "INI" / "GameData.ini", b"modded")
    orig_paths = AppPaths(game_root=orig_root)
    orig_paths.ensure_manager_dirs()

    cfg = AppConfig()
    prepare_mod(orig_paths, "ModA", config=cfg, case_sensitive=True)
    activate_mod(orig_paths, "ModA", cfg, case_sensitive=True, running_check_fn=never_running)

    moved_root = tmp_path / "Moved Folder" / "New Zero Hour"
    shutil.move(str(orig_root), str(moved_root))
    moved_paths = AppPaths(game_root=moved_root)

    assert load_state(moved_paths.state_path).status == "active"
    restore_res = restore_all(moved_paths, config=cfg)
    assert restore_res.success
    assert (moved_root / "Data" / "INI" / "GameData.ini").read_bytes() == b"vanilla"
    assert (moved_paths.mod_dir("ModA") / "Data" / "INI" / "GameData.ini").read_bytes() == b"modded"
