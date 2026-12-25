"""Tests for Feature 1 (Rename), Feature 3 (Uninstall), and Feature 4 (Orphaned records)."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from core.activate import activate_mod
from core.big_files import hide_bigs_in_mods
from core.config import AppConfig, load_config, save_config
from core.errors import DirtyStateError, ModManagerError, TrashFailedError, ValidationError
from core.manifest import load_state, save_state
from core.mod_ops import (
    cleanup_orphaned_records,
    find_orphaned_records,
    rename_mod,
    uninstall_mod,
)
from core.paths import AppPaths
from core.prepare import prepare_mod
from tests.conftest import never_running, write_bytes


def _populate_all_mod_records(paths: AppPaths, cfg: AppConfig, mod_name: str) -> None:
    cfg.set_mod_selection(
        mod_name,
        selected_entries=["Data", "ModA.big"],
        current_entries=["Data", "INIZH.big", "ModA.big", "notes.txt"],
        selected_nested_bigs=["Data/Enabled.big"],
        current_nested_bigs=["Data/Enabled.big", "Data/Optional.big"],
    )
    cfg.set_disable_original(mod_name, ["Art/Textures/tank.dds"])
    cfg.set_locked_folders(mod_name, ["Data"])
    cfg.set_make_big_undo(
        mod_name,
        "2026-12-20T00:00:00Z",
        [{"from": "Data/Mod.gib", "to": "Data/Mod.big"}],
    )
    cfg.last_used_mod = mod_name
    save_config(paths.config_path, cfg)


def test_rename_mod_moves_folder_and_all_records(fake_game: AppPaths) -> None:
    cfg = AppConfig()
    _populate_all_mod_records(fake_game, cfg, "ModA")
    hide_bigs_in_mods(fake_game, config=cfg)

    res = rename_mod(fake_game, "ModA", "ModA_Renamed", config=cfg)
    assert not res.dry_run
    assert not fake_game.mod_dir("ModA").exists()
    assert fake_game.mod_dir("ModA_Renamed").is_dir()

    reloaded = load_config(fake_game.config_path)
    assert "ModA" not in reloaded.file_selections
    assert reloaded.file_selections["ModA_Renamed"]["deselected"] == ["INIZH.big", "notes.txt"]
    assert reloaded.disable_original["ModA_Renamed"] == ["Art/Textures/tank.dds"]
    assert reloaded.locked_folders["ModA_Renamed"] == ["Data"]
    assert reloaded.make_big_undo["ModA_Renamed"]["renames"][0]["to"] == "Data/Mod.big"
    assert reloaded.last_used_mod == "ModA_Renamed"

    state = load_state(fake_game.state_path)
    assert all("Mods/ModA/" not in e.dst for e in state.auto_hidden)
    assert any("Mods/ModA_Renamed/ModA.big.OFF" == e.dst for e in state.auto_hidden)
    assert (fake_game.manager_dir / "config.json.old").exists()
    assert (fake_game.manager_dir / "state.json.old").exists()


def test_rename_refused_while_active_or_dirty_and_validates_names(fake_game: AppPaths) -> None:
    cfg = AppConfig()
    prepare_mod(fake_game, "ModA", config=cfg, case_sensitive=True)
    hide_bigs_in_mods(fake_game, config=cfg)
    activate_mod(fake_game, "ModA", cfg, case_sensitive=True, running_check_fn=never_running)

    with pytest.raises(DirtyStateError):
        rename_mod(fake_game, "ModA", "NewName", config=cfg)
    with pytest.raises(DirtyStateError):
        rename_mod(fake_game, "ModB", "NewB", config=cfg)


@pytest.mark.parametrize(
    "bad_name",
    ["", "  ", "a/b", "a\\b", "_prefixed", ".hidden", ".modmgr_x", "ModB"],
)
def test_rename_validation_rejects_bad_or_existing_names(fake_game: AppPaths, bad_name: str) -> None:
    cfg = AppConfig()
    with pytest.raises(ValidationError):
        rename_mod(fake_game, "ModA", bad_name, config=cfg)
    assert fake_game.mod_dir("ModA").is_dir()


def test_rename_failure_on_folder_and_file_switch_roll_back(fake_game: AppPaths) -> None:
    cfg = AppConfig()
    _populate_all_mod_records(fake_game, cfg, "ModA")
    hide_bigs_in_mods(fake_game, config=cfg)

    def fail_folder_rename(_src: Path, _dst: Path, **_kw: object) -> str:
        raise OSError("Folder rename denied")

    with pytest.raises(ModManagerError, match="Folder rename denied"):
        rename_mod(fake_game, "ModA", "ModA2", config=cfg, _rename_fn=fail_folder_rename)
    assert fake_game.mod_dir("ModA").is_dir()
    assert not fake_game.mod_dir("ModA2").exists()
    assert load_config(fake_game.config_path).locked_folders["ModA"] == ["Data"]

    # Inject failure on second os.replace (state.json) after folder was already renamed.
    replace_calls = 0

    def fail_second_replace(tmp: Path, target: Path) -> None:
        nonlocal replace_calls
        replace_calls += 1
        if replace_calls == 2:
            raise OSError("Simulated state replace failure")
        import os

        os.replace(tmp, target)

    with pytest.raises(ModManagerError, match="Simulated state replace failure"):
        rename_mod(fake_game, "ModA", "ModA3", config=cfg, _replace_fn=fail_second_replace)
    # Folder MUST have been renamed back, and config/state restored!
    assert fake_game.mod_dir("ModA").is_dir()
    assert not fake_game.mod_dir("ModA3").exists()
    assert load_config(fake_game.config_path).locked_folders["ModA"] == ["Data"]
    assert not any("Mods/ModA3/" in e.dst for e in load_state(fake_game.state_path).auto_hidden)


def test_uninstall_uses_trash_removes_only_target_records_and_protects_others(
    fake_game: AppPaths,
) -> None:
    cfg = AppConfig()
    _populate_all_mod_records(fake_game, cfg, "ModA")
    cfg.set_locked_folders(mod_name="ModB", folder_names=["Art"])
    save_config(fake_game.config_path, cfg)
    hide_bigs_in_mods(fake_game, config=cfg)

    trashed: list[Path] = []

    def fake_trash(path: Path) -> None:
        trashed.append(path)
        shutil.rmtree(path)

    res = uninstall_mod(
        fake_game,
        "ModA",
        confirm_name="ModA",
        config=cfg,
        _trash_fn=fake_trash,
    )
    assert not res.dry_run
    assert not res.used_permanent_delete
    assert trashed == [fake_game.mod_dir("ModA")]
    assert not fake_game.mod_dir("ModA").exists()

    reloaded = load_config(fake_game.config_path)
    assert "ModA" not in reloaded.file_selections
    assert "ModA" not in reloaded.disable_original
    assert "ModA" not in reloaded.locked_folders
    assert "ModA" not in reloaded.make_big_undo
    assert reloaded.last_used_mod is None
    # ModB's records are completely untouched!
    assert reloaded.locked_folders["ModB"] == ["Art"]

    state = load_state(fake_game.state_path)
    assert all("Mods/ModA/" not in e.dst for e in state.auto_hidden)
    assert any("Mods/ModB/" in e.dst for e in state.auto_hidden)


def test_uninstall_guards_confirmation_state_paths_and_trash_failure(
    fake_game: AppPaths,
) -> None:
    cfg = AppConfig()
    _populate_all_mod_records(fake_game, cfg, "ModA")

    # Wrong typed confirmation rejected at logic level.
    with pytest.raises(ValidationError, match="does not match"):
        uninstall_mod(fake_game, "ModA", confirm_name="Wrong", config=cfg)

    # Path-safety rejections.
    for bad in ["../Data", "_manager", ".hidden", "Mods/ModA"]:
        with pytest.raises(ValidationError):
            uninstall_mod(fake_game, bad, confirm_name=bad, config=cfg)

    # Trash failure keeps folder AND all records intact (no silent permanent delete!).
    def failing_trash(_path: Path) -> None:
        raise RuntimeError("Trash service unavailable")

    with pytest.raises(TrashFailedError, match="Trash service unavailable"):
        uninstall_mod(
            fake_game,
            "ModA",
            confirm_name="ModA",
            config=cfg,
            _trash_fn=failing_trash,
        )
    assert fake_game.mod_dir("ModA").is_dir()
    assert load_config(fake_game.config_path).locked_folders["ModA"] == ["Data"]

    # Refused while mod is active or state is dirty.
    prepare_mod(fake_game, "ModA", config=cfg, case_sensitive=True)
    hide_bigs_in_mods(fake_game, config=cfg)
    activate_mod(fake_game, "ModA", cfg, case_sensitive=True, running_check_fn=never_running)
    with pytest.raises(DirtyStateError):
        uninstall_mod(fake_game, "ModA", confirm_name="ModA", config=cfg)
    with pytest.raises(DirtyStateError):
        uninstall_mod(fake_game, "ModB", confirm_name="ModB", config=cfg)


def test_orphaned_records_detection_cleanup_dirty_block_and_dry_run(
    fake_game: AppPaths,
) -> None:
    cfg = AppConfig()
    _populate_all_mod_records(fake_game, cfg, "DeletedMod")
    cfg.set_locked_folders("ModA", ["Data"])
    save_config(fake_game.config_path, cfg)

    state = load_state(fake_game.state_path)
    state.record_auto_hidden_done(
        "Mods/DeletedMod/X.big", "Mods/DeletedMod/X.big.OFF"
    )
    save_state(fake_game.state_path, state)

    orphans = find_orphaned_records(fake_game, cfg, state)
    assert orphans == ["DeletedMod"]

    # Dry run changes nothing.
    dry_cfg = cfg.clone()
    dry_cfg.dry_run = True
    dry_res = cleanup_orphaned_records(fake_game, orphans, config=dry_cfg)
    assert dry_res.dry_run
    assert "DeletedMod" in load_config(fake_game.config_path).locked_folders

    # Dirty state referencing DeletedMod blocks cleanup!
    state.status = "activating"
    state.active_mod = "DeletedMod"
    save_state(fake_game.state_path, state)
    with pytest.raises(DirtyStateError, match="Restore everything"):
        cleanup_orphaned_records(fake_game, orphans, config=cfg)

    # Once state is clean, cleanup removes only DeletedMod and preserves ModA.
    state.status = "clean"
    state.active_mod = None
    save_state(fake_game.state_path, state)
    res = cleanup_orphaned_records(fake_game, orphans, config=cfg)
    assert res.removed_mods == ["DeletedMod"]

    reloaded = load_config(fake_game.config_path)
    assert "DeletedMod" not in reloaded.locked_folders
    assert "DeletedMod" not in reloaded.disable_original
    assert reloaded.last_used_mod is None
    assert reloaded.locked_folders["ModA"] == ["Data"]
    assert find_orphaned_records(fake_game, reloaded, load_state(fake_game.state_path)) == []
