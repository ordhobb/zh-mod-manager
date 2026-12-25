"""Tests for Feature 5: 'Make as .big' batch conversion, rollback, undo, and auto-hide."""

from __future__ import annotations

from pathlib import Path

import pytest

from core.activate import activate_mod
from core.big_files import hide_bigs_in_mods
from core.config import AppConfig, load_config
from core.errors import DirtyStateError, ModManagerError, ValidationError
from core.fs_ops import safe_move
from core.make_big import (
    apply_make_big_batch,
    compute_big_target_name,
    undo_make_big_batch,
)
from core.paths import AppPaths
from core.prepare import prepare_mod
from tests.conftest import never_running, write_bytes


def test_compute_big_target_name_rules() -> None:
    assert compute_big_target_name("Mod.gib") == "Mod.big"
    assert compute_big_target_name("Mod.big.txt") == "Mod.big"
    assert compute_big_target_name("Mod.BIG.bak") == "Mod.big"
    assert compute_big_target_name("Extensionless") == "Extensionless.big"
    assert compute_big_target_name("Already.big") is None
    assert compute_big_target_name("Already.BIG") is None
    assert compute_big_target_name("Hidden.big.OFF") is None


def test_make_big_batch_auto_hide_and_undo_and_replace_record(fake_game: AppPaths) -> None:
    mod_a = fake_game.mod_dir("ModA")
    write_bytes(mod_a / "Pack.gib", b"pack-gib")
    write_bytes(mod_a / "Data" / "Patch.big.txt", b"patch-txt")
    write_bytes(mod_a / "Sub" / "NoExt", b"noext-data")
    write_bytes(mod_a / "Existing.big", b"already-big")

    cfg = AppConfig()
    res = apply_make_big_batch(
        fake_game,
        "ModA",
        ["Pack.gib", "Data/Patch.big.txt", "Sub/NoExt", "Existing.big"],
        cfg,
    )
    assert not res.dry_run
    assert len(res.renamed) == 3
    assert res.skipped_already_big == ["Existing.big"]

    assert (mod_a / "Pack.big").read_bytes() == b"pack-gib"
    assert (mod_a / "Data" / "Patch.big").read_bytes() == b"patch-txt"
    assert (mod_a / "Sub" / "NoExt.big").read_bytes() == b"noext-data"

    # Auto-hide hides newly created .big files with .OFF for inactive mod.
    hide_bigs_in_mods(fake_game, config=cfg)
    assert (mod_a / "Pack.big.OFF").exists()
    assert (mod_a / "Data" / "Patch.big.OFF").exists()
    assert (mod_a / "Sub" / "NoExt.big.OFF").exists()

    # Undo reverses the batch cleanly even after auto-hide appended '.OFF'!
    undo_res = undo_make_big_batch(fake_game, "ModA", cfg)
    assert len(undo_res.restored) == 3
    assert (mod_a / "Pack.gib").read_bytes() == b"pack-gib"
    assert (mod_a / "Data" / "Patch.big.txt").read_bytes() == b"patch-txt"
    assert (mod_a / "Sub" / "NoExt").read_bytes() == b"noext-data"
    assert load_config(fake_game.config_path).get_make_big_undo("ModA") is None

    # Starting a new batch replaces the previous undo record.
    apply_make_big_batch(fake_game, "ModA", ["Pack.gib"], cfg)
    apply_make_big_batch(fake_game, "ModA", ["Sub/NoExt"], cfg)
    rec = load_config(fake_game.config_path).get_make_big_undo("ModA")
    assert rec is not None
    assert [r["from"] for r in rec["renames"]] == ["Sub/NoExt"]


def test_make_big_batch_validation_all_or_nothing(fake_game: AppPaths) -> None:
    mod_a = fake_game.mod_dir("ModA")
    write_bytes(mod_a / "a.gib", b"a-gib")
    write_bytes(mod_a / "a.txt", b"a-txt")
    write_bytes(mod_a / "taken.gib", b"taken-gib")
    write_bytes(mod_a / "taken.big", b"existing-big")
    write_bytes(mod_a / "hidden.gib", b"hidden-gib")
    write_bytes(mod_a / "hidden.big.OFF", b"existing-off")

    cfg = AppConfig()
    with pytest.raises(ValidationError) as exc_info:
        apply_make_big_batch(
            fake_game,
            "ModA",
            ["a.gib", "a.txt", "taken.gib", "hidden.gib"],
            cfg,
        )
    msg = str(exc_info.value)
    assert "Collision in batch" in msg
    assert "taken.big" in msg
    assert "hidden.big.OFF" in msg
    # Zero files changed!
    assert (mod_a / "a.gib").exists()
    assert (mod_a / "a.txt").exists()
    assert (mod_a / "taken.gib").exists()
    assert (mod_a / "hidden.gib").exists()


def test_make_big_rollback_on_mid_batch_failure_and_blocked_when_active(
    fake_game: AppPaths,
) -> None:
    mod_a = fake_game.mod_dir("ModA")
    write_bytes(mod_a / "one.gib", b"1")
    write_bytes(mod_a / "two.gib", b"2")
    cfg = AppConfig()

    count = 0

    def fail_second(src: Path, dst: Path, **kw: object) -> str:
        nonlocal count
        count += 1
        if count == 2:
            raise OSError("Simulated mid-batch failure")
        return safe_move(src, dst, dry_run=bool(kw.get("dry_run", False)))

    with pytest.raises(ModManagerError, match="rolled back"):
        apply_make_big_batch(
            fake_game,
            "ModA",
            ["one.gib", "two.gib"],
            cfg,
            _rename_fn=fail_second,
        )
    assert (mod_a / "one.gib").exists()
    assert not (mod_a / "one.big").exists()
    assert (mod_a / "two.gib").exists()

    # Blocked while the mod is active.
    prepare_mod(fake_game, "ModA", config=cfg, case_sensitive=True)
    hide_bigs_in_mods(fake_game, config=cfg)
    activate_mod(fake_game, "ModA", cfg, case_sensitive=True, running_check_fn=never_running)
    with pytest.raises(DirtyStateError, match="Deactivate"):
        apply_make_big_batch(fake_game, "ModA", ["notes.txt"], cfg)
