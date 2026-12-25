"""Safe filesystem primitives enforcing no-overwrite, dry-run, and atomic writes."""

from __future__ import annotations

import errno
import json
import logging
import os
import shutil
import threading
import time
from collections.abc import Iterable
from pathlib import Path
from typing import Any, Optional

from core.errors import CollisionError
from core.paths import is_windows, to_long_path


def path_lexists(path: Path) -> bool:
    """Return True if path exists (including broken symlinks)."""
    return os.path.lexists(to_long_path(path))


def match_entry_name(
    name: str,
    candidates: Iterable[str],
    case_sensitive: Optional[bool] = None,
) -> Optional[str]:
    """Match a top-level entry name against candidates.

    Linux: exact case-sensitive string comparison.
    Windows: case-insensitive comparison returning the original on-disk casing.
    """
    sensitive = (not is_windows()) if case_sensitive is None else case_sensitive
    if sensitive:
        return name if name in candidates else None
    target = name.casefold()
    for candidate in candidates:
        if candidate.casefold() == target:
            return candidate
    return None


def find_casefold_match(name: str, candidates: Iterable[str]) -> Optional[str]:
    """Find a candidate matching only by letter case (not exact match)."""
    target = name.casefold()
    for candidate in candidates:
        if candidate != name and candidate.casefold() == target:
            return candidate
    return None


def write_temp_json(path: Path, data: Any) -> Path:
    """Write JSON payload to a fsynced sibling temp file and return its Path."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_name = f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp"
    tmp_path = path.parent / tmp_name
    payload = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
    tmp_long = to_long_path(tmp_path)
    with open(tmp_long, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(payload)
        handle.flush()
        os.fsync(handle.fileno())
    return tmp_path


def replace_file_atomic(tmp_path: Path, target_path: Path, retries: int = 5) -> None:
    """Atomically replace target_path with tmp_path, retrying briefly on Windows locks."""
    tmp_long = to_long_path(tmp_path)
    dst_long = to_long_path(target_path)
    last_err: Optional[OSError] = None
    for attempt in range(retries):
        try:
            os.replace(tmp_long, dst_long)
            return
        except PermissionError as exc:
            last_err = exc
            if not is_windows() or attempt == retries - 1:
                break
            time.sleep(0.05 * (attempt + 1))
    if last_err is not None:
        raise last_err


def refresh_old_backup(path: Path) -> Optional[Path]:
    """Copy path to '<path>.old' before rewriting it. Returns backup path or None if absent."""
    if not path_lexists(path):
        return None
    backup_path = path.with_name(f"{path.name}.old")
    shutil.copy2(to_long_path(path), to_long_path(backup_path))
    return backup_path


def atomic_write_json(path: Path, data: Any, retries: int = 5) -> None:
    """Write JSON atomically using temp file + flush + fsync + os.replace."""
    tmp_path = write_temp_json(path, data)
    replace_file_atomic(tmp_path, path, retries=retries)


def safe_move(
    src: Path,
    dst: Path,
    *,
    dry_run: bool = False,
    logger: Optional[logging.Logger] = None,
) -> str:
    """Move src to dst without ever overwriting an existing destination.

    Prefers atomic os.rename; falls back to shutil.move only on EXDEV (cross-device).
    Returns one of: 'dry_run', 'rename', 'cross_device_move'.
    """
    if not path_lexists(src):
        raise FileNotFoundError(f"Source does not exist: {src}")
    if path_lexists(dst):
        raise CollisionError(f"Destination already exists (refusing to overwrite): {dst}")

    if dry_run:
        if logger:
            logger.info("[DRY RUN] Would move '%s' -> '%s'", src, dst)
        return "dry_run"

    src_long = to_long_path(src)
    dst_long = to_long_path(dst)
    try:
        os.rename(src_long, dst_long)
        if logger:
            logger.debug("Renamed '%s' -> '%s'", src, dst)
        return "rename"
    except OSError as exc:
        if exc.errno != errno.EXDEV:
            raise
        if logger:
            logger.warning(
                "Cross-device move required (EXDEV); falling back to shutil.move: '%s' -> '%s'",
                src,
                dst,
            )
        # Re-check destination before fallback move.
        if path_lexists(dst):
            raise CollisionError(
                f"Destination appeared before cross-device move (refusing to overwrite): {dst}"
            ) from exc
        shutil.move(src_long, dst_long)
        return "cross_device_move"


def safe_copy2(
    src: Path,
    dst: Path,
    *,
    dry_run: bool = False,
    logger: Optional[logging.Logger] = None,
) -> str:
    """Copy a file with metadata (shutil.copy2) without ever overwriting dst.

    Never mutates original file permissions or attributes.
    """
    if not path_lexists(src):
        raise FileNotFoundError(f"Source file does not exist: {src}")
    if path_lexists(dst):
        raise CollisionError(f"Destination already exists (refusing to overwrite): {dst}")

    if dry_run:
        if logger:
            logger.info("[DRY RUN] Would copy '%s' -> '%s'", src, dst)
        return "dry_run"

    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(to_long_path(src), to_long_path(dst))
    if logger:
        logger.debug("Copied '%s' -> '%s'", src, dst)
    return "copy2"
