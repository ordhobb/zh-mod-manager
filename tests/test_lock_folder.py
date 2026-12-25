"""Tests for Feature 6: Lock folder (Prepare/Re-sync protection, stale locks, case sensitivity)."""

from __future__ import annotations

import logging

import pytest

from core.activate import activate_mod
from core.big_files import hide_bigs_in_mods
from core.config import AppConfig, load_config, save_config
from core.errors import ValidationError
from core.mod_ops import prune_stale_locks
from core.paths import AppPaths
from core.prepare import prepare_mod
from core.restore import restore_all
from tests.conftest import never_running, tree_snapshot, write_bytes


def test_locked_folder_skipped_in_prepare_resync_and_dry_run(
    fake_game: AppPaths,
    caplog: pytest.LogCaptureFixture,
) -> None:
    # Add an extra matching top-level folder Art/ to ModA so we test mixed locked + unlocked.
    write_bytes(fake_game.mod_dir("ModA") / "Art" / "custom.dds", b"mod-art")
    write_bytes(fake_game.game_root / "Art" / "orig_extra.dds", b"vanilla-art-extra")
    # Put an existing filler file in Data/ to ensure locking leaves it untouched.
    write_bytes(fake_game.mod_dir("ModA") / "Data" / "INI" / "ExistingFiller.ini", b"keep-me")

    cfg = AppConfig()
    cfg.set_locked_folders("ModA", ["Data"])
    save_config(fake_game.config_path, cfg)

    logger = logging.getLogger("test_lock")
    logger.setLevel(logging.INFO)

    # Dry run lists skipped locked folders and copies nothing.
    dry_cfg = cfg.clone()
    dry_cfg.dry_run = True
    with caplog.at_level(logging.INFO, logger="test_lock"):
        dry_res = prepare_mod(fake_game, "ModA", config=dry_cfg, logger=logger, case_sensitive=True)
    assert dry_res.skipped_locked_folders == ["Data"]
    assert any("Skipped 1 locked folder" in r.message for r in caplog.records)
    assert not (fake_game.mod_dir("ModA") / "Art" / "orig_extra.dds").exists()

    # Real Prepare skips locked Data/ (copies nothing in, keeps ExistingFiller.ini),
    # still prepares unlocked Art/ completely!
    caplog.clear()
    with caplog.at_level(logging.INFO, logger="test_lock"):
        res = prepare_mod(fake_game, "ModA", config=cfg, logger=logger, case_sensitive=True)
    assert res.skipped_locked_folders == ["Data"]
    assert any("Skipped 1 locked folder" in r.message for r in caplog.records)
    assert not (fake_game.mod_dir("ModA") / "Data" / "INI" / "Weapon.ini").exists()
    assert (fake_game.mod_dir("ModA") / "Data" / "INI" / "ExistingFiller.ini").read_bytes() == b"keep-me"
    assert (fake_game.mod_dir("ModA") / "Art" / "orig_extra.dds").read_bytes() == b"vanilla-art-extra"
    assert (fake_game.mod_dir("ModA") / "Art" / "Textures" / "tank.dds").read_bytes() == b"vanilla-tank"
    assert fake_game.prepared_path("ModA").is_file()

    # Re-sync after a new vanilla file in Data/ STILL skips Data/.
    write_bytes(fake_game.game_root / "Data" / "INI" / "NewPatch.ini", b"patch")
    res2 = prepare_mod(fake_game, "ModA", config=cfg, logger=logger, case_sensitive=True)
    assert res2.skipped_locked_folders == ["Data"]
    assert not (fake_game.mod_dir("ModA") / "Data" / "INI" / "NewPatch.ini").exists()


def test_only_top_level_folders_can_be_locked_and_case_sensitive(fake_game: AppPaths) -> None:
    cfg = AppConfig()
    with pytest.raises(ValidationError, match="top-level"):
        cfg.toggle_locked_folder("ModA", "Data/INI")
    with pytest.raises(ValidationError, match="top-level"):
        cfg.set_locked_folders("ModA", ["Data\\Scripts"])

    # Case-sensitive lock: locking 'data' does NOT skip 'Data'!
    cfg.set_locked_folders("ModA", ["data"])
    res = prepare_mod(fake_game, "ModA", config=cfg, case_sensitive=True)
    assert res.skipped_locked_folders == []
    assert (fake_game.mod_dir("ModA") / "Data" / "INI" / "Weapon.ini").exists()


def test_all_locked_still_prepared_and_swaps_and_toggles_while_active(
    fake_game: AppPaths,
    vanilla_snapshot: dict[str, str],
) -> None:
    cfg = AppConfig()
    cfg.set_locked_folders("ModA", ["Data"])
    save_config(fake_game.config_path, cfg)

    prep = prepare_mod(fake_game, "ModA", config=cfg, case_sensitive=True)
    assert prep.skipped_locked_folders == ["Data"]
    assert fake_game.prepared_path("ModA").is_file()

    hide_bigs_in_mods(fake_game, config=cfg)
    activate_mod(fake_game, "ModA", cfg, case_sensitive=True, running_check_fn=never_running)
    assert (fake_game.game_root / "Data" / "INI" / "GameData.ini").read_bytes() == b"modA-gamedata"

    # Toggle lock WHILE the mod is active — touches no files on disk!
    assert cfg.toggle_locked_folder("ModA", "Data") is False
    assert cfg.toggle_locked_folder("ModA", "Data") is True

    res = restore_all(fake_game, config=cfg)
    assert res.success
    assert tree_snapshot(fake_game.game_root, ignore_names={"Mods"}) == vanilla_snapshot


def test_stale_lock_dropped_with_warning_on_refresh(
    fake_game: AppPaths,
    caplog: pytest.LogCaptureFixture,
) -> None:
    cfg = AppConfig()
    cfg.set_locked_folders("ModA", ["Data", "GhostFolder"])
    save_config(fake_game.config_path, cfg)

    logger = logging.getLogger("test_stale_lock")
    logger.setLevel(logging.WARNING)
    with caplog.at_level(logging.WARNING, logger="test_stale_lock"):
        dropped = prune_stale_locks(fake_game, cfg, logger=logger)

    assert dropped == [("ModA", "GhostFolder")]
    assert any("GhostFolder" in r.message for r in caplog.records)
    reloaded = load_config(fake_game.config_path)
    assert reloaded.get_locked_folders("ModA") == ["Data"]
