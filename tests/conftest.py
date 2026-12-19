"""Shared pytest fixtures and helpers for headless core tests."""

from __future__ import annotations

import hashlib
import os
import shutil
from pathlib import Path

import pytest

from core.config import AppConfig
from core.paths import AppPaths


def tree_snapshot(root: Path, *, ignore_names: set[str] | None = None) -> dict[str, str]:
    """Return {relative_posix_path: sha256_hex} for every regular file under root."""
    ignored = ignore_names or set()
    snap: dict[str, str] = {}
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dp = Path(dirpath)
        dirnames[:] = sorted(d for d in dirnames if d not in ignored)
        for fname in sorted(filenames):
            if fname in ignored:
                continue
            fpath = dp / fname
            if fpath.is_symlink():
                snap[fpath.relative_to(root).as_posix()] = f"SYMLINK:{os.readlink(fpath)}"
                continue
            digest = hashlib.sha256(fpath.read_bytes()).hexdigest()
            snap[fpath.relative_to(root).as_posix()] = digest
    return snap


def write_bytes(path: Path, data: bytes) -> None:
    """Create parent dirs and write bytes to path."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def never_running(_config: AppConfig) -> tuple[bool, str | None]:
    """Injectable running-check stub for deterministic tests."""
    return False, None


@pytest.fixture()
def fake_game(tmp_path: Path) -> AppPaths:
    """Build a temporary fake Zero Hour game folder with two mods (ModA and ModB)."""
    root = tmp_path / "Zero Hour Game"
    # Vanilla game files
    write_bytes(root / "Data" / "INI" / "GameData.ini", b"vanilla-gamedata")
    write_bytes(root / "Data" / "INI" / "Weapon.ini", b"vanilla-weapon")
    write_bytes(root / "Data" / "Scripts" / "Skirmish.scb", b"vanilla-skirmish")
    write_bytes(root / "Art" / "Textures" / "tank.dds", b"vanilla-tank")
    write_bytes(root / "INIZH.big", b"vanilla-inizh-big")
    write_bytes(root / "generals.exe", b"vanilla-exe")

    # ModA: overrides Data/INI/GameData.ini, overrides INIZH.big, adds ModA.big & extra file
    mod_a = root / "Mods" / "ModA"
    write_bytes(mod_a / "Data" / "INI" / "GameData.ini", b"modA-gamedata")
    write_bytes(mod_a / "Data" / "INI" / "ModAOnly.ini", b"modA-only-ini")
    write_bytes(mod_a / "INIZH.big", b"modA-inizh-big")
    write_bytes(mod_a / "ModA.big", b"modA-new-big")
    write_bytes(mod_a / "notes.txt", b"modA-notes")

    # ModB: overrides Art/Textures/tank.dds and adds ModB.big
    mod_b = root / "Mods" / "ModB"
    write_bytes(mod_b / "Art" / "Textures" / "tank.dds", b"modB-tank")
    write_bytes(mod_b / "ModB.big", b"modB-new-big")

    paths = AppPaths(game_root=root)
    paths.ensure_manager_dirs()
    return paths


@pytest.fixture()
def vanilla_snapshot(fake_game: AppPaths) -> dict[str, str]:
    """Snapshot of the game folder excluding Mods/ before any mod activity."""
    return tree_snapshot(fake_game.game_root, ignore_names={"Mods"})
