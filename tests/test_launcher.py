"""Tests for core/launcher.py (placeholder expansion, safe argv splitting, no shell)."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock, patch

from core.config import AppConfig, DEFAULT_LINUX_CMD, DEFAULT_WINDOWS_CMD
from core.launcher import launch_and_wait, resolve_launch_command


def test_linux_flatpak_default_command_with_spaces_in_path() -> None:
    cfg = AppConfig()
    assert cfg.get_launch_command("linux") == DEFAULT_LINUX_CMD

    game_root = Path("/home/user/My Games/Command & Conquer Zero Hour")
    mods_dir = game_root / "Mods"
    resolved = resolve_launch_command(cfg, game_root, mods_dir, os_key="linux")

    assert resolved.args == [
        "flatpak",
        "run",
        f"--filesystem={game_root}",
        f"--env=CNC_GENERALS_INSTALLPATH={game_root}",
        "com.fbraz3.GeneralsXZH",
        "-win",
    ]
    assert resolved.cwd == game_root


def test_windows_default_command_with_spaces_and_exe_rename() -> None:
    cfg = AppConfig()
    assert cfg.get_launch_command("windows") == DEFAULT_WINDOWS_CMD

    cfg.set_windows_executable("generals_patched.exe")
    game_root = Path(r"C:\Program Files (x86)\EA Games\Zero Hour")
    mods_dir = game_root / "Mods"
    resolved = resolve_launch_command(cfg, game_root, mods_dir, os_key="windows")

    assert resolved.args == [
        f"{game_root}\\generals_patched.exe",
        "-win",
    ]


def test_mods_dir_placeholder_and_no_shell_execution(tmp_path: Path) -> None:
    cfg = AppConfig(
        launch_commands={
            "linux": 'custom-runner --mods "{mods_dir}" --root "{game_root}"',
            "windows": '"{game_root}\\generals.exe" -win',
        }
    )
    game_root = tmp_path / "Game Root"
    mods_dir = game_root / "Mods"
    resolved = resolve_launch_command(cfg, game_root, mods_dir, os_key="linux")

    assert resolved.args == [
        "custom-runner",
        "--mods",
        str(mods_dir),
        "--root",
        str(game_root),
    ]

    mock_proc = MagicMock()
    mock_proc.poll.return_value = 0
    mock_proc.returncode = 0

    with patch("core.launcher.subprocess.Popen", return_value=mock_proc) as popen_mock:
        exit_code = launch_and_wait(resolved, cfg, poll_interval_sec=0.01)

    assert exit_code == 0
    popen_mock.assert_called_once()
    call_args, call_kwargs = popen_mock.call_args
    assert call_args[0] == resolved.args
    assert call_kwargs["shell"] is False
    assert call_kwargs["cwd"] == str(game_root)
