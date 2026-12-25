"""Path resolution, relative path conversion, and name validation."""

from __future__ import annotations

import os
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Optional

from core.errors import ValidationError

# Fixed layout constants (relative to GameRoot).
MODS_DIR_NAME = "Mods"
MANAGER_DIR_NAME = "_manager"
CONFIG_FILENAME = "config.json"
STATE_FILENAME = "state.json"
BASELINE_FILENAME = "active_baseline.json"
LOGS_DIR_NAME = "logs"
PREPARED_FILENAME = ".modmgr_prepared.json"
BACKUP_SUFFIX = ".OFF"
LEGACY_BACKUP_SUFFIX = ".modmgr_bak"
MOD_BIG_STAGING_SUFFIX = ".modtmp.OFF"
METADATA_PREFIX = ".modmgr_"

RESERVED_TOP_LEVEL_NAMES = frozenset({MODS_DIR_NAME, MANAGER_DIR_NAME, "main.py"})

WINDOWS_RESERVED_DEVICE_NAMES = frozenset(
    {"CON", "PRN", "AUX", "NUL"}
    | {f"COM{i}" for i in range(1, 10)}
    | {f"LPT{i}" for i in range(1, 10)}
)

_WINDOWS_LONG_PATH_THRESHOLD = 240


def is_windows(platform: Optional[str] = None) -> bool:
    """Return True when targeting Windows."""
    target = sys.platform if platform is None else platform
    return target.startswith("win")


def get_os_key(platform: Optional[str] = None) -> str:
    """Return the config key for the active OS ('windows' or 'linux')."""
    return "windows" if is_windows(platform) else "linux"


def resolve_game_root(entrypoint_file: Optional[Path] = None) -> Path:
    """Resolve the game root relative to the manager executable or main.py.

    When packaged with PyInstaller (frozen), uses sys.executable's directory.
    Otherwise uses the directory of entrypoint_file (or two levels up from this file).
    """
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    if entrypoint_file is not None:
        return entrypoint_file.resolve().parent
    return Path(__file__).resolve().parent.parent


def get_manager_executable_name() -> str:
    """Return the filename of the manager executable (never treated as game/mod data)."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).name
    return "main.py"


def to_long_path(path: Path | str, platform: Optional[str] = None) -> str:
    """Apply the Windows extended-length path prefix when needed."""
    raw = str(path)
    if not is_windows(platform):
        return raw
    if raw.startswith("\\\\?\\"):
        return raw
    abs_path = os.path.abspath(raw)
    if len(abs_path) < _WINDOWS_LONG_PATH_THRESHOLD:
        return abs_path
    if abs_path.startswith("\\\\"):
        return "\\\\?\\UNC\\" + abs_path[2:]
    return "\\\\?\\" + abs_path


def to_rel_posix(path: Path, base: Path) -> str:
    """Convert an absolute path under base into a portable relative POSIX string."""
    rel = path.resolve(strict=False).relative_to(base.resolve(strict=False))
    return rel.as_posix()


def from_rel_posix(rel_posix: str, base: Path) -> Path:
    """Resolve a stored relative POSIX path back onto the given base directory."""
    pure = PurePosixPath(rel_posix)
    if pure.is_absolute() or ".." in pure.parts:
        raise ValidationError(f"Unsafe relative path in manifest/config: {rel_posix!r}")
    return base.joinpath(*pure.parts)


def is_off_filename(name: str) -> bool:
    """Return True if name ends with the exact case-sensitive '.OFF' suffix.

    Lowercase '.off' (or mixed case) is intentionally ignored.
    """
    return name.endswith(BACKUP_SUFFIX)


def is_big_filename(name: str) -> bool:
    """Return True if name is a live '.big' archive (does not end in '.OFF')."""
    return name.lower().endswith(".big")


def is_hidden_big_filename(name: str) -> bool:
    """Return True if name is a '.big' archive hidden with the exact '.OFF' suffix."""
    return is_off_filename(name) and is_big_filename(name[: -len(BACKUP_SUFFIX)])


def strip_off_suffix(name: str) -> str:
    """Strip a trailing case-sensitive '.OFF' suffix from name if present."""
    if is_off_filename(name):
        return name[: -len(BACKUP_SUFFIX)]
    return name


def logical_big_key(rel_posix: str) -> str:
    """Normalize a '.big.OFF' relative path to its logical '.big' name.

    Non-'.OFF' names (including lowercase '.off') are returned unchanged.
    """
    if is_hidden_big_filename(rel_posix):
        return rel_posix[: -len(BACKUP_SUFFIX)]
    return rel_posix


def is_strictly_inside(child: Path, parent: Path) -> bool:
    """Return True if resolved child is strictly inside resolved parent (never equal)."""
    resolved_parent = parent.resolve(strict=False)
    resolved_child = child.resolve(strict=False)
    if resolved_child == resolved_parent:
        return False
    try:
        resolved_child.relative_to(resolved_parent)
        return True
    except ValueError:
        return False


def validate_mod_name(name: str, mods_dir: Optional[Path] = None) -> str:
    """Validate a new mod folder name. Raises ValidationError on unsafe names."""
    cleaned = name.strip()
    if not cleaned:
        raise ValidationError("Mod name cannot be empty.")
    if cleaned != name:
        raise ValidationError("Mod name cannot start or end with whitespace.")
    if cleaned.endswith("."):
        raise ValidationError("Mod name cannot end with a period.")
    if "/" in cleaned or "\\" in cleaned or "\x00" in cleaned:
        raise ValidationError("Mod name cannot contain path separators or null bytes.")
    if cleaned in {".", ".."}:
        raise ValidationError("Mod name cannot be '.' or '..'.")
    if cleaned.startswith("."):
        raise ValidationError("Mod name cannot start with '.' (hidden or manager metadata).")
    if cleaned.startswith("_"):
        raise ValidationError("Mod name cannot start with '_' (reserved prefix).")
    if cleaned.lower() == MANAGER_DIR_NAME.lower():
        raise ValidationError(f"Mod name '{MANAGER_DIR_NAME}' is reserved.")
    if cleaned.endswith(BACKUP_SUFFIX):
        raise ValidationError(f"Mod name cannot end with '{BACKUP_SUFFIX}'.")
    if cleaned.endswith(LEGACY_BACKUP_SUFFIX):
        raise ValidationError(f"Mod name cannot end with '{LEGACY_BACKUP_SUFFIX}'.")
    if cleaned.split(".")[0].upper() in WINDOWS_RESERVED_DEVICE_NAMES:
        raise ValidationError(f"Mod name '{cleaned}' is reserved on Windows.")
    if any(ch in '<>:"|?*' for ch in cleaned):
        raise ValidationError('Mod name cannot contain any of <>:"|?*.')

    if mods_dir is not None:
        candidate = mods_dir / cleaned
        if os.path.lexists(to_long_path(candidate)):
            raise ValidationError(f"A mod named '{cleaned}' already exists at {candidate}.")

    return cleaned


def open_in_file_manager(path: Path) -> None:
    """Open a directory in the OS file manager without invoking a shell."""
    target = str(path.resolve())
    if is_windows():
        # os.startfile is Windows-only.
        os.startfile(target)  # type: ignore[attr-defined]
    else:
        subprocess.Popen(["xdg-open", target], shell=False)


@dataclass(frozen=True)
class AppPaths:
    """Centralized relative-path layout anchored to GameRoot."""

    game_root: Path

    @classmethod
    def from_entrypoint(cls, entrypoint_file: Optional[Path] = None) -> AppPaths:
        """Build AppPaths anchored to the manager executable or script folder."""
        return cls(game_root=resolve_game_root(entrypoint_file))

    @property
    def mods_dir(self) -> Path:
        return self.game_root / MODS_DIR_NAME

    @property
    def manager_dir(self) -> Path:
        return self.mods_dir / MANAGER_DIR_NAME

    @property
    def config_path(self) -> Path:
        return self.manager_dir / CONFIG_FILENAME

    @property
    def state_path(self) -> Path:
        return self.manager_dir / STATE_FILENAME

    @property
    def baseline_path(self) -> Path:
        return self.manager_dir / BASELINE_FILENAME

    @property
    def logs_dir(self) -> Path:
        return self.manager_dir / LOGS_DIR_NAME

    def mod_dir(self, mod_name: str) -> Path:
        return self.mods_dir / mod_name

    def prepared_path(self, mod_name: str) -> Path:
        return self.mod_dir(mod_name) / PREPARED_FILENAME

    def ensure_manager_dirs(self) -> None:
        """Ensure Mods/, Mods/_manager/, and Mods/_manager/logs/ exist."""
        self.mods_dir.mkdir(parents=True, exist_ok=True)
        self.manager_dir.mkdir(parents=True, exist_ok=True)
        self.logs_dir.mkdir(parents=True, exist_ok=True)
