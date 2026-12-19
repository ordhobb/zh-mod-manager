"""Custom launch command expansion, safe arg parsing, and process waiting."""

from __future__ import annotations

import logging
import shlex
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import psutil

from core.config import AppConfig
from core.errors import LaunchError
from core.paths import get_os_key

_COMMON_GAME_NAMES = ("generalsxzh", "generals.exe")


@dataclass(frozen=True)
class ResolvedCommand:
    """Expanded launch command and argument vector (executed with shell=False)."""

    raw_template: str
    resolved_command: str
    args: list[str]
    cwd: Path
    os_key: str


def _strip_outer_quotes(token: str) -> str:
    """Strip a single matching pair of outer quotes left by shlex.split(posix=False)."""
    if len(token) >= 2 and token[0] == token[-1] and token[0] in ('"', "'"):
        return token[1:-1]
    return token


def split_command_args(command: str, os_key: Optional[str] = None) -> list[str]:
    """Safely split a command string into argv tokens without a shell."""
    key = get_os_key() if os_key is None else os_key
    try:
        if key == "windows":
            raw_tokens = shlex.split(command, posix=False)
            args = [_strip_outer_quotes(tok) for tok in raw_tokens if tok != ""]
        else:
            args = shlex.split(command, posix=True)
    except ValueError as exc:
        raise LaunchError(f"Could not parse launch command: {exc}\nCommand: {command}") from exc

    if not args:
        raise LaunchError("Launch command is empty.")
    return args


def resolve_launch_command(
    config: AppConfig,
    game_root: Path,
    mods_dir: Path,
    os_key: Optional[str] = None,
) -> ResolvedCommand:
    """Expand {game_root} and {mods_dir} placeholders and split into safe argv."""
    key = get_os_key() if os_key is None else os_key
    template = config.get_launch_command(os_key=key)
    # Use literal replacement so unrelated '{' or '}' in custom commands never raise KeyError.
    resolved = template.replace("{game_root}", str(game_root)).replace(
        "{mods_dir}", str(mods_dir)
    )
    args = split_command_args(resolved, os_key=key)
    return ResolvedCommand(
        raw_template=template,
        resolved_command=resolved,
        args=args,
        cwd=game_root,
        os_key=key,
    )


def find_running_process_by_name(process_name: str) -> Optional[str]:
    """Return the matching live process name (case-insensitive) if running, else None."""
    target = process_name.strip().casefold()
    if not target:
        return None
    for proc in psutil.process_iter(["name"]):
        try:
            name = proc.info.get("name") or ""
            if name.casefold() == target:
                return name
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            continue
    return None


def is_game_running(
    config: AppConfig,
    os_key: Optional[str] = None,
) -> tuple[bool, Optional[str]]:
    """Check whether the configured game process is currently running."""
    key = get_os_key() if os_key is None else os_key
    candidates: list[str] = []
    if config.wait_for_process.strip():
        candidates.append(config.wait_for_process.strip())
    if key == "windows" and config.windows_executable.strip():
        candidates.append(config.windows_executable.strip())

    for name in candidates:
        matched = find_running_process_by_name(name)
        if matched is not None:
            return True, matched
    return False, None


def find_common_game_process_warning(config: AppConfig) -> Optional[str]:
    """Return a non-blocking warning string if a known Zero Hour process name is detected."""
    configured = config.wait_for_process.strip().casefold()
    for proc in psutil.process_iter(["name"]):
        try:
            name = proc.info.get("name") or ""
            lower = name.casefold()
            if configured and lower == configured:
                continue
            if any(marker in lower for marker in _COMMON_GAME_NAMES):
                return f"Detected possible game process running: '{name}'"
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            continue
    return None


def launch_and_wait(
    resolved: ResolvedCommand,
    config: AppConfig,
    *,
    logger: Optional[logging.Logger] = None,
    poll_interval_sec: float = 0.5,
) -> int:
    """Start the game process WITHOUT a shell and wait until it finishes.

    If config.wait_for_process is configured, also watches for that process name
    (for launchers that exit early), waiting up to wait_for_process_timeout_sec
    for it to appear and then waiting until all matching instances exit.
    """
    if logger:
        logger.info("Launching game: %s", resolved.resolved_command)
        logger.debug("Launch argv (shell=False, cwd='%s'): %r", resolved.cwd, resolved.args)

    try:
        proc = subprocess.Popen(
            resolved.args,
            cwd=str(resolved.cwd),
            shell=False,
        )
    except OSError as exc:
        raise LaunchError(
            f"Failed to launch game command '{resolved.args[0]}': {exc}"
        ) from exc

    target_proc_name = config.wait_for_process.strip()
    seen_target = False

    # Wait for the launched process to finish (also noting if wait_for_process appears meanwhile).
    while proc.poll() is None:
        if target_proc_name and not seen_target:
            if find_running_process_by_name(target_proc_name) is not None:
                seen_target = True
                if logger:
                    logger.info("Detected target process '%s' running.", target_proc_name)
        time.sleep(poll_interval_sec)

    exit_code = proc.returncode if proc.returncode is not None else 0
    if logger:
        logger.info("Launched process exited with code %s.", exit_code)

    # Optional follow-up wait for launchers that spawn the game and exit immediately.
    if target_proc_name:
        if not seen_target:
            deadline = time.monotonic() + max(1, config.wait_for_process_timeout_sec)
            if logger:
                logger.info(
                    "Waiting up to %ds for process '%s' to appear...",
                    config.wait_for_process_timeout_sec,
                    target_proc_name,
                )
            while time.monotonic() < deadline:
                if find_running_process_by_name(target_proc_name) is not None:
                    seen_target = True
                    if logger:
                        logger.info("Detected target process '%s' running.", target_proc_name)
                    break
                time.sleep(poll_interval_sec)

        if seen_target:
            if logger:
                logger.info("Waiting for process '%s' to exit...", target_proc_name)
            while find_running_process_by_name(target_proc_name) is not None:
                time.sleep(poll_interval_sec)
            if logger:
                logger.info("Process '%s' has exited.", target_proc_name)
        elif logger:
            logger.warning(
                "Process '%s' did not appear within %ds; proceeding to restore.",
                target_proc_name,
                config.wait_for_process_timeout_sec,
            )

    return exit_code
