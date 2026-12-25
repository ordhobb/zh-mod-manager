"""Tests for case-sensitive matching (.OFF vs .off), near-match warnings, and name validation."""

from __future__ import annotations

import pytest

from core.activate import activate_mod
from core.big_files import hide_bigs_in_mods
from core.config import AppConfig
from core.errors import ValidationError
from core.fs_ops import find_casefold_match, match_entry_name
from core.paths import (
    AppPaths,
    is_hidden_big_filename,
    is_off_filename,
    logical_big_key,
    validate_mod_name,
)
from core.prepare import prepare_mod
from core.restore import restore_all
from tests.conftest import never_running, write_bytes


def test_off_suffix_is_strictly_case_sensitive(fake_game: AppPaths) -> None:
    assert is_off_filename("ModA.big.OFF")
    assert not is_off_filename("ModA.big.off")
    assert not is_off_filename("ModA.big.Off")
    assert is_hidden_big_filename("ModA.big.OFF")
    assert not is_hidden_big_filename("ModA.big.off")
    assert logical_big_key("Data/ModA.big.OFF") == "Data/ModA.big"
    assert logical_big_key("Data/ModA.big.off") == "Data/ModA.big.off"

    # A file ending in lowercase '.off' is completely ignored by auto-hide.
    lower_off = fake_game.mod_dir("ModA") / "Ignored.big.off"
    write_bytes(lower_off, b"lowercase-off")
    hide_bigs_in_mods(fake_game)
    assert lower_off.exists()
    assert not (fake_game.mod_dir("ModA") / "Ignored.big.off.OFF").exists()


def test_case_sensitive_matching_and_near_match_warning_on_linux(fake_game: AppPaths) -> None:
    write_bytes(fake_game.mod_dir("LowerCaseMod") / "data" / "INI" / "x.ini", b"lowercase-x")

    assert match_entry_name("data", ["Data", "Art"], case_sensitive=True) is None
    assert match_entry_name("data", ["Data", "Art"], case_sensitive=False) == "Data"
    assert find_casefold_match("data", ["Data", "Art"]) == "Data"

    cfg = AppConfig()
    prep = prepare_mod(fake_game, "LowerCaseMod", config=cfg, case_sensitive=True)
    assert prep.copied_count == 0
    assert len(prep.case_warnings) == 1
    assert "'data'" in prep.case_warnings[0] and "'Data'" in prep.case_warnings[0]

    act = activate_mod(
        fake_game,
        "LowerCaseMod",
        cfg,
        case_sensitive=True,
        running_check_fn=never_running,
    )
    assert len(act.warnings) == 1
    assert (fake_game.game_root / "Data" / "INI" / "GameData.ini").read_bytes() == b"vanilla-gamedata"
    assert not (fake_game.game_root / "Data.OFF").exists()
    assert (fake_game.game_root / "data" / "INI" / "x.ini").read_bytes() == b"lowercase-x"

    res = restore_all(fake_game, config=cfg)
    assert res.success
    assert not (fake_game.game_root / "data").exists()
    assert (fake_game.mod_dir("LowerCaseMod") / "data" / "INI" / "x.ini").exists()


@pytest.mark.parametrize(
    "bad_name",
    [
        "",
        "   ",
        " leading space",
        "trailing space ",
        "ends-with-dot.",
        "has/slash",
        "has\\backslash",
        ".",
        "..",
        ".hidden",
        ".modmgr_temp",
        "_manager",
        "_custom",
        "CON",
        "nul.txt",
        "bad:name",
        "foo.OFF",
        "foo.modmgr_bak",
    ],
)
def test_validate_mod_name_rejects_unsafe_names(bad_name: str) -> None:
    with pytest.raises(ValidationError):
        validate_mod_name(bad_name)


def test_validate_mod_name_rejects_existing_mod(fake_game: AppPaths) -> None:
    with pytest.raises(ValidationError, match="already exists"):
        validate_mod_name("ModA", mods_dir=fake_game.mods_dir)
    assert validate_mod_name("Brand New Mod 2", mods_dir=fake_game.mods_dir) == "Brand New Mod 2"
