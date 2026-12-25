"""Tests for crash simulation, rollback, pending op recovery, and legacy .modmgr_bak migration."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from core.activate import activate_mod
from core.big_files import hide_bigs_in_mods
from core.config import AppConfig, migrate_config_if_needed
from core.errors import ActivationError, CorruptStateError, DirtyStateError
from core.fs_ops import safe_move
from core.manifest import (
    ManifestState,
    Operation,
    load_state,
    migrate_state_if_needed,
    save_state,
)
from core.paths import AppPaths
from core.prepare import prepare_mod
from core.restore import restore_all
from tests.conftest import never_running, tree_snapshot


def test_exception_halfway_through_activation_rolls_back_to_vanilla(
    fake_game: AppPaths,
    vanilla_snapshot: dict[str, str],
) -> None:
    cfg = AppConfig()
    prepare_mod(fake_game, "ModA", config=cfg, case_sensitive=True)
    hide_bigs_in_mods(fake_game, config=cfg)

    call_count = 0

    def flaky_move(src: Path, dst: Path, **kwargs: object) -> str:
        nonlocal call_count
        call_count += 1
        if call_count == 3:
            raise OSError("Simulated disk failure halfway through activation")
        return safe_move(src, dst, dry_run=bool(kwargs.get("dry_run", False)))

    with pytest.raises(ActivationError) as exc_info:
        activate_mod(
            fake_game,
            "ModA",
            cfg,
            case_sensitive=True,
            running_check_fn=never_running,
            _move_fn=flaky_move,
        )

    assert exc_info.value.rollback_result is not None
    assert exc_info.value.rollback_result.success
    assert load_state(fake_game.state_path).is_clean
    assert tree_snapshot(fake_game.game_root, ignore_names={"Mods"}) == vanilla_snapshot


def test_crash_between_move_and_manifest_flip_recovers_cleanly(
    fake_game: AppPaths,
    vanilla_snapshot: dict[str, str],
) -> None:
    """Simulate a hard kill right after os.rename succeeds but BEFORE status flips to 'done'."""
    cfg = AppConfig()
    prepare_mod(fake_game, "ModA", config=cfg, case_sensitive=True)

    os.rename(fake_game.game_root / "Data", fake_game.game_root / "Data.OFF")
    os.rename(fake_game.mod_dir("ModA") / "Data", fake_game.game_root / "Data")

    crashed_state = ManifestState(
        status="activating",
        active_mod="ModA",
        operations=[
            Operation(
                id=1,
                type="rename_original",
                entry_name="Data",
                is_dir=True,
                src="Data",
                dst="Data.OFF",
                status="done",
            ),
            Operation(
                id=2,
                type="move_mod_in",
                entry_name="Data",
                is_dir=True,
                src="Mods/ModA/Data",
                dst="Data",
                status="pending",
            ),
            Operation(
                id=3,
                type="rename_original",
                entry_name="INIZH.big",
                is_dir=False,
                src="INIZH.big",
                dst="INIZH.big.OFF",
                status="pending",
            ),
        ],
    )
    save_state(fake_game.state_path, crashed_state)

    loaded = load_state(fake_game.state_path)
    assert not loaded.is_clean
    with pytest.raises(DirtyStateError):
        activate_mod(fake_game, "ModA", cfg, case_sensitive=True, running_check_fn=never_running)

    res = restore_all(fake_game, config=cfg, is_recovery=True)
    assert res.success
    assert load_state(fake_game.state_path).is_clean
    assert tree_snapshot(fake_game.game_root, ignore_names={"Mods"}) == vanilla_snapshot
    assert (fake_game.mod_dir("ModA") / "Data" / "INI" / "GameData.ini").read_bytes() == b"modA-gamedata"


def test_crash_between_big_move_and_enable_both_directions(
    fake_game: AppPaths,
    vanilla_snapshot: dict[str, str],
) -> None:
    """Crash between move_mod_in and enable_big (enable direction) AND during disable."""
    cfg = AppConfig()
    prepare_mod(fake_game, "ModA", config=cfg, case_sensitive=True)
    hide_bigs_in_mods(fake_game, config=cfg)

    # Direction 1 (enable): ModA.big.OFF moved into GameRoot, crashed before strip '.OFF'.
    os.rename(fake_game.mod_dir("ModA") / "ModA.big.OFF", fake_game.game_root / "ModA.big.OFF")
    state_en = load_state(fake_game.state_path)
    state_en.status = "activating"
    state_en.active_mod = "ModA"
    state_en.operations = [
        Operation(
            id=1,
            type="move_mod_in",
            entry_name="ModA.big",
            is_dir=False,
            src="Mods/ModA/ModA.big.OFF",
            dst="ModA.big.OFF",
            status="done",
        ),
        Operation(
            id=2,
            type="enable_big",
            entry_name="ModA.big",
            is_dir=False,
            src="ModA.big.OFF",
            dst="ModA.big",
            status="pending",
        ),
    ]
    save_state(fake_game.state_path, state_en)

    res1 = restore_all(fake_game, config=cfg, is_recovery=True)
    assert res1.success
    assert load_state(fake_game.state_path).is_clean
    assert (fake_game.mod_dir("ModA") / "ModA.big.OFF").exists()
    assert not (fake_game.game_root / "ModA.big.OFF").exists()
    assert not (fake_game.game_root / "ModA.big").exists()

    # Direction 2 (disable): '.OFF' was re-added on disk, crashed before moving back to Mods/.
    os.rename(fake_game.mod_dir("ModA") / "ModA.big.OFF", fake_game.game_root / "ModA.big.OFF")
    state_dis = load_state(fake_game.state_path)
    state_dis.status = "restoring"
    state_dis.active_mod = "ModA"
    state_dis.operations = [
        Operation(
            id=1,
            type="move_mod_in",
            entry_name="ModA.big",
            is_dir=False,
            src="Mods/ModA/ModA.big.OFF",
            dst="ModA.big.OFF",
            status="done",
        ),
        Operation(
            id=2,
            type="enable_big",
            entry_name="ModA.big",
            is_dir=False,
            src="ModA.big.OFF",
            dst="ModA.big",
            status="done",
        ),
    ]
    save_state(fake_game.state_path, state_dis)

    res2 = restore_all(fake_game, config=cfg, is_recovery=True)
    assert res2.success
    assert load_state(fake_game.state_path).is_clean
    assert tree_snapshot(fake_game.game_root, ignore_names={"Mods"}) == vanilla_snapshot
    assert (fake_game.mod_dir("ModA") / "ModA.big.OFF").exists()


def test_corrupt_state_json_is_backed_up_and_blocks_play(fake_game: AppPaths) -> None:
    fake_game.state_path.write_text("{not valid json", encoding="utf-8")

    with pytest.raises(CorruptStateError):
        load_state(fake_game.state_path)

    backups = list(fake_game.manager_dir.glob("state.corrupt.*.json"))
    assert len(backups) == 1
    assert backups[0].read_text(encoding="utf-8") == "{not valid json"
    assert fake_game.state_path.read_text(encoding="utf-8") == "{not valid json"


def test_recovery_stops_safely_when_both_src_and_dst_exist_for_pending_op(
    fake_game: AppPaths,
) -> None:
    (fake_game.game_root / "INIZH.big.OFF").write_bytes(b"partial-copy")
    crashed_state = ManifestState(
        status="activating",
        active_mod="ModA",
        operations=[
            Operation(
                id=1,
                type="rename_original",
                entry_name="INIZH.big",
                is_dir=False,
                src="INIZH.big",
                dst="INIZH.big.OFF",
                status="pending",
            )
        ],
    )
    save_state(fake_game.state_path, crashed_state)

    res = restore_all(fake_game, is_recovery=True)
    assert not res.success
    assert len(res.errors) == 1
    assert (fake_game.game_root / "INIZH.big").exists()
    assert (fake_game.game_root / "INIZH.big.OFF").exists()
    assert load_state(fake_game.state_path).status == "restoring"


def test_migration_from_v1_state_with_modmgr_bak_and_v1_config(
    fake_game: AppPaths,
    vanilla_snapshot: dict[str, str],
) -> None:
    # Simulate an existing v1 config.json and a dirty v1 state.json using .modmgr_bak.
    v1_config = {
        "schema_version": 1,
        "launch_commands": {"linux": "echo hi", "windows": "generals.exe"},
        "windows_executable": "generals.exe",
        "wait_for_process": "",
        "wait_for_process_timeout_sec": 30,
        "dry_run": False,
        "file_selections": {"ModA": {"deselected": ["notes.txt"]}},
    }
    fake_game.config_path.write_text(json.dumps(v1_config), encoding="utf-8")

    os.rename(fake_game.game_root / "Data", fake_game.game_root / "Data.modmgr_bak")
    os.rename(fake_game.mod_dir("ModA") / "Data", fake_game.game_root / "Data")
    v1_state = {
        "schema_version": 1,
        "status": "active",
        "active_mod": "ModA",
        "started_at": "2026-12-01T00:00:00Z",
        "updated_at": "2026-12-01T00:00:00Z",
        "operations": [
            {
                "id": 1,
                "type": "rename_original",
                "entry_name": "Data",
                "is_dir": True,
                "src": "Data",
                "dst": "Data.modmgr_bak",
                "status": "done",
            },
            {
                "id": 2,
                "type": "move_mod_in",
                "entry_name": "Data",
                "is_dir": True,
                "src": "Mods/ModA/Data",
                "dst": "Data",
                "status": "done",
            },
        ],
    }
    fake_game.state_path.write_text(json.dumps(v1_state), encoding="utf-8")

    cfg, cfg_migrated = migrate_config_if_needed(fake_game.config_path)
    assert cfg_migrated
    assert cfg.schema_version == 3
    assert (fake_game.manager_dir / "config.json.old").exists()
    assert json.loads((fake_game.manager_dir / "config.json.old").read_text())["schema_version"] == 1
    assert json.loads(fake_game.config_path.read_text())["schema_version"] == 3
    assert cfg.get_locked_folders("ModA") == []
    assert cfg.get_disable_original("ModA") == []
    assert cfg.get_make_big_undo("ModA") is None

    st, st_migrated = migrate_state_if_needed(fake_game.state_path)
    assert st_migrated
    assert st.schema_version == 3
    assert (fake_game.manager_dir / "state.json.old").exists()
    assert json.loads((fake_game.manager_dir / "state.json.old").read_text())["schema_version"] == 1
    assert json.loads(fake_game.state_path.read_text())["schema_version"] == 3

    # Legacy .modmgr_bak state restores cleanly back to byte-identical vanilla.
    res = restore_all(fake_game, config=cfg, is_recovery=True)
    assert res.success
    assert load_state(fake_game.state_path).is_clean
    assert tree_snapshot(fake_game.game_root, ignore_names={"Mods"}) == vanilla_snapshot
    assert not (fake_game.game_root / "Data.modmgr_bak").exists()


def test_migration_from_v2_to_v3_preserves_existing_records(fake_game: AppPaths) -> None:
    v2_config = {
        "schema_version": 2,
        "launch_commands": {"linux": "echo hi", "windows": "generals.exe"},
        "windows_executable": "generals.exe",
        "wait_for_process": "",
        "wait_for_process_timeout_sec": 30,
        "dry_run": False,
        "file_selections": {
            "ModA": {
                "deselected": ["notes.txt"],
                "deselected_nested_bigs": ["Data/Opt.big"],
            }
        },
    }
    fake_game.config_path.write_text(json.dumps(v2_config), encoding="utf-8")
    v2_state = {
        "schema_version": 2,
        "status": "clean",
        "active_mod": None,
        "operations": [],
        "auto_hidden": [
            {
                "id": 1,
                "src": "Mods/ModA/ModA.big",
                "dst": "Mods/ModA/ModA.big.OFF",
                "status": "done",
                "timestamp": "2026-12-19T00:00:00Z",
            }
        ],
    }
    fake_game.state_path.write_text(json.dumps(v2_state), encoding="utf-8")

    cfg, cfg_mig = migrate_config_if_needed(fake_game.config_path)
    assert cfg_mig and cfg.schema_version == 3
    assert cfg.file_selections["ModA"]["deselected"] == ["notes.txt"]
    assert cfg.file_selections["ModA"]["deselected_nested_bigs"] == ["Data/Opt.big"]
    assert cfg.get_locked_folders("ModA") == []
    assert cfg.get_disable_original("ModA") == []
    assert cfg.get_make_big_undo("ModA") is None
    assert (fake_game.manager_dir / "config.json.old").exists()

    st, st_mig = migrate_state_if_needed(fake_game.state_path)
    assert st_mig and st.schema_version == 3
    assert "Mods/ModA/ModA.big.OFF" in st.app_hidden_dst_set()
    assert (fake_game.manager_dir / "state.json.old").exists()
