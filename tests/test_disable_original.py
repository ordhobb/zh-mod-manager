"""Tests for Feature 2: Disable original files per mod."""

from __future__ import annotations

import logging
import os
from pathlib import Path

import pytest

from core.activate import activate_mod
from core.big_files import hide_bigs_in_mods
from core.config import AppConfig
from core.errors import ActivationError, CollisionError
from core.fs_ops import safe_move
from core.manifest import ManifestState, Operation, load_state, save_state
from core.paths import AppPaths
from core.prepare import prepare_mod
from core.restore import restore_all
from core.scanner import build_game_root_tree
from tests.conftest import never_running, tree_snapshot, write_bytes


def test_disable_original_file_and_folder_swap_and_restore_byte_identical(
    fake_game: AppPaths,
    vanilla_snapshot: dict[str, str],
) -> None:
    write_bytes(fake_game.game_root / "ExtraDir" / "old.ini", b"old-dir-file")
    expected_vanilla = tree_snapshot(fake_game.game_root, ignore_names={"Mods"})

    cfg = AppConfig()
    cfg.set_disable_original("ModA", ["Art/Textures/tank.dds", "ExtraDir"])
    prepare_mod(fake_game, "ModA", config=cfg, case_sensitive=True)
    hide_bigs_in_mods(fake_game, config=cfg)

    activate_mod(fake_game, "ModA", cfg, case_sensitive=True, running_check_fn=never_running)

    assert not (fake_game.game_root / "Art" / "Textures" / "tank.dds").exists()
    assert (fake_game.game_root / "Art" / "Textures" / "tank.dds.OFF").read_bytes() == b"vanilla-tank"
    assert not (fake_game.game_root / "ExtraDir").exists()
    assert (fake_game.game_root / "ExtraDir.OFF" / "old.ini").read_bytes() == b"old-dir-file"

    res = restore_all(fake_game, config=cfg)
    assert res.success
    assert tree_snapshot(fake_game.game_root, ignore_names={"Mods"}) == expected_vanilla


def test_disable_original_missing_and_overlap_skip_with_warning(
    fake_game: AppPaths,
    vanilla_snapshot: dict[str, str],
) -> None:
    cfg = AppConfig()
    # Data/INI/GameData.ini overlaps swapped folder Data/ -> skipped with warning.
    # DoesNotExist.ini is missing -> skipped with warning.
    cfg.set_disable_original("ModA", ["Data/INI/GameData.ini", "DoesNotExist.ini"])
    prepare_mod(fake_game, "ModA", config=cfg, case_sensitive=True)
    hide_bigs_in_mods(fake_game, config=cfg)

    act = activate_mod(
        fake_game, "ModA", cfg, case_sensitive=True, running_check_fn=never_running
    )
    assert any("Redundant" in w and "Data/INI/GameData.ini" in w for w in act.warnings)
    assert any("no longer exists" in w and "DoesNotExist.ini" in w for w in act.warnings)

    res = restore_all(fake_game, config=cfg)
    assert res.success
    assert tree_snapshot(fake_game.game_root, ignore_names={"Mods"}) == vanilla_snapshot


def test_disable_original_existing_off_aborts_before_any_change(
    fake_game: AppPaths,
) -> None:
    write_bytes(fake_game.game_root / "Art" / "Textures" / "tank.dds.OFF", b"user-made-off")
    cfg = AppConfig()
    cfg.set_disable_original("ModA", ["Art/Textures/tank.dds"])
    prepare_mod(fake_game, "ModA", config=cfg, case_sensitive=True)
    hide_bigs_in_mods(fake_game, config=cfg)

    with pytest.raises(CollisionError, match="already exists"):
        activate_mod(fake_game, "ModA", cfg, case_sensitive=True, running_check_fn=never_running)

    assert load_state(fake_game.state_path).is_clean
    assert (fake_game.game_root / "Art" / "Textures" / "tank.dds").read_bytes() == b"vanilla-tank"
    assert (fake_game.game_root / "Art" / "Textures" / "tank.dds.OFF").read_bytes() == b"user-made-off"


def test_disable_original_crash_recovery_and_dry_run(
    fake_game: AppPaths,
    vanilla_snapshot: dict[str, str],
) -> None:
    cfg = AppConfig()
    cfg.set_disable_original("ModA", ["Art/Textures/tank.dds"])
    prepare_mod(fake_game, "ModA", config=cfg, case_sensitive=True)
    hide_bigs_in_mods(fake_game, config=cfg)

    # Dry run changes nothing.
    dry_cfg = cfg.clone()
    dry_cfg.dry_run = True
    activate_mod(fake_game, "ModA", dry_cfg, case_sensitive=True, running_check_fn=never_running)
    assert (fake_game.game_root / "Art" / "Textures" / "tank.dds").exists()
    assert not (fake_game.game_root / "Art" / "Textures" / "tank.dds.OFF").exists()

    # Fail right after Phase 0 disable_original executed.
    call_count = 0

    def fail_on_second(src: Path, dst: Path, **kw: object) -> str:
        nonlocal call_count
        call_count += 1
        if call_count == 2:
            raise OSError("Simulated crash after disable_original")
        return safe_move(src, dst, dry_run=bool(kw.get("dry_run", False)))

    with pytest.raises(ActivationError) as exc_info:
        activate_mod(
            fake_game,
            "ModA",
            cfg,
            case_sensitive=True,
            running_check_fn=never_running,
            _move_fn=fail_on_second,
        )
    assert exc_info.value.rollback_result is not None
    assert exc_info.value.rollback_result.success
    assert tree_snapshot(fake_game.game_root, ignore_names={"Mods"}) == vanilla_snapshot


def test_game_root_browser_excludes_mods_off_and_metadata(fake_game: AppPaths) -> None:
    write_bytes(fake_game.game_root / "Old.big.OFF", b"hidden")
    write_bytes(fake_game.game_root / ".modmgr_marker", b"meta")
    tree = build_game_root_tree(fake_game.game_root)
    top_names = {node["name"] for node in tree}
    assert "Mods" not in top_names
    assert "Old.big.OFF" not in top_names
    assert ".modmgr_marker" not in top_names
    assert "Data" in top_names
    assert "INIZH.big" in top_names
