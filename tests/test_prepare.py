"""Tests for core/prepare.py (Prepare and Re-sync, including .big.OFF fillers)."""

from __future__ import annotations

import json
from pathlib import Path

from core.config import AppConfig
from core.paths import AppPaths
from core.prepare import load_prepared_record, prepare_mod
from tests.conftest import write_bytes


def test_prepare_copies_fillers_without_overwriting_mod_files(fake_game: AppPaths) -> None:
    progress_events: list[tuple[int, int, str]] = []
    res = prepare_mod(
        fake_game,
        "ModA",
        progress_cb=lambda c, t, p: progress_events.append((c, t, p)),
        case_sensitive=True,
    )

    assert not res.is_resync
    assert not res.dry_run
    assert res.copied_count == 2  # Weapon.ini and Skirmish.scb
    assert res.already_present_count == 1  # GameData.ini

    mod_a = fake_game.mod_dir("ModA")
    # Mod's own file MUST win and never be overwritten.
    assert (mod_a / "Data" / "INI" / "GameData.ini").read_bytes() == b"modA-gamedata"
    assert (mod_a / "Data" / "INI" / "ModAOnly.ini").read_bytes() == b"modA-only-ini"
    # Missing vanilla files MUST be real copies (not symlinks).
    weapon = mod_a / "Data" / "INI" / "Weapon.ini"
    skirmish = mod_a / "Data" / "Scripts" / "Skirmish.scb"
    assert weapon.is_file() and not weapon.is_symlink()
    assert weapon.read_bytes() == b"vanilla-weapon"
    assert skirmish.is_file() and not skirmish.is_symlink()
    assert skirmish.read_bytes() == b"vanilla-skirmish"

    # Preparation manifest records exact filler files at schema v2.
    record = load_prepared_record(fake_game.prepared_path("ModA"), mod_name="ModA")
    assert record is not None
    assert record.schema_version == 2
    assert record.filler_files == [
        "Data/INI/Weapon.ini",
        "Data/Scripts/Skirmish.scb",
    ]
    assert record.prepared_at
    assert record.last_synced_at
    assert len(progress_events) == 2
    assert progress_events[-1][0] == progress_events[-1][1] == 2


def test_prepare_and_resync_write_filler_bigs_as_off_and_match_both(fake_game: AppPaths) -> None:
    # Add two original .big files inside Data/.
    write_bytes(fake_game.game_root / "Data" / "ArchiveOne.big", b"orig-one")
    write_bytes(fake_game.game_root / "Data" / "ArchiveTwo.big", b"orig-two")
    # ModA already has a live copy of ArchiveTwo.big (legacy or freshly added).
    write_bytes(fake_game.mod_dir("ModA") / "Data" / "ArchiveTwo.big", b"mod-two")

    res = prepare_mod(fake_game, "ModA", case_sensitive=True)
    mod_a = fake_game.mod_dir("ModA")

    # Missing ArchiveOne.big is copied as ArchiveOne.big.OFF.
    assert (mod_a / "Data" / "ArchiveOne.big.OFF").read_bytes() == b"orig-one"
    assert not (mod_a / "Data" / "ArchiveOne.big").exists()
    # Existing ArchiveTwo.big is recognized as already present and NOT duplicated as .OFF.
    assert (mod_a / "Data" / "ArchiveTwo.big").read_bytes() == b"mod-two"
    assert not (mod_a / "Data" / "ArchiveTwo.big.OFF").exists()

    record = load_prepared_record(fake_game.prepared_path("ModA"), mod_name="ModA")
    assert record is not None
    assert "Data/ArchiveOne.big.OFF" in record.filler_files
    assert "Data/ArchiveTwo.big.OFF" not in record.filler_files

    # Re-sync after ArchiveOne.big.OFF exists treats X.big and X.big.OFF as the same file.
    res2 = prepare_mod(fake_game, "ModA", case_sensitive=True)
    assert res2.is_resync
    assert res2.copied_count == 0
    assert not (mod_a / "Data" / "ArchiveOne.big").exists()


def test_resync_only_copies_newly_missing_originals(fake_game: AppPaths) -> None:
    prepare_mod(fake_game, "ModA", case_sensitive=True)
    mod_a = fake_game.mod_dir("ModA")

    # Simulate user editing a filler file and a game patch adding a new original file.
    (mod_a / "Data" / "INI" / "Weapon.ini").write_bytes(b"user-edited-weapon")
    write_bytes(fake_game.game_root / "Data" / "INI" / "Patched.ini", b"patch-v1.04")

    res = prepare_mod(fake_game, "ModA", case_sensitive=True)
    assert res.is_resync
    assert res.copied_count == 1
    assert (mod_a / "Data" / "INI" / "Patched.ini").read_bytes() == b"patch-v1.04"
    # Existing mod file AND existing filler file are untouched.
    assert (mod_a / "Data" / "INI" / "GameData.ini").read_bytes() == b"modA-gamedata"
    assert (mod_a / "Data" / "INI" / "Weapon.ini").read_bytes() == b"user-edited-weapon"

    raw = json.loads(fake_game.prepared_path("ModA").read_text(encoding="utf-8"))
    assert "Data/INI/Patched.ini" in raw["filler_files"]
    assert "Data/INI/Weapon.ini" in raw["filler_files"]
    assert "Data/Scripts/Skirmish.scb" in raw["filler_files"]


def test_prepare_dry_run_changes_nothing(fake_game: AppPaths) -> None:
    cfg = AppConfig(dry_run=True)
    res = prepare_mod(fake_game, "ModA", config=cfg, case_sensitive=True)
    assert res.dry_run
    assert res.copied_count == 2
    assert not (fake_game.mod_dir("ModA") / "Data" / "INI" / "Weapon.ini").exists()
    assert not fake_game.prepared_path("ModA").exists()


def test_prepare_skips_and_logs_symlinks(fake_game: AppPaths, tmp_path: Path) -> None:
    external_file = tmp_path / "secret.ini"
    external_file.write_bytes(b"external-secret")
    link_path = fake_game.game_root / "Data" / "INI" / "link.ini"
    link_path.symlink_to(external_file)

    res = prepare_mod(fake_game, "ModA", case_sensitive=True)
    assert res.skipped_symlinks == 1
    assert not (fake_game.mod_dir("ModA") / "Data" / "INI" / "link.ini").exists()
