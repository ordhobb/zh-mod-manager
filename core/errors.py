"""Typed exceptions for the mod manager core."""

from __future__ import annotations

from typing import TYPE_CHECKING, Optional

if TYPE_CHECKING:
    from core.restore import RestoreResult


class ModManagerError(Exception):
    """Base exception for all mod manager errors."""


class ValidationError(ModManagerError):
    """Raised when a user-supplied name or config value is invalid."""


class DirtyStateError(ModManagerError):
    """Raised when an activation is attempted while state.json is not clean."""


class CorruptStateError(DirtyStateError):
    """Raised when state.json cannot be parsed or fails schema validation."""


class CollisionError(ModManagerError):
    """Raised when a filesystem destination already exists (never overwrite)."""


class PreflightError(ModManagerError):
    """Raised when pre-flight validation fails before activation."""


class LaunchError(ModManagerError):
    """Raised when resolving or starting the game launch command fails."""


class ActivationError(ModManagerError):
    """Raised when activation fails after mutating the filesystem."""

    def __init__(
        self,
        message: str,
        cause: Optional[Exception] = None,
        rollback_result: Optional[RestoreResult] = None,
    ) -> None:
        super().__init__(message)
        self.cause = cause
        self.rollback_result = rollback_result


class RestoreError(ModManagerError):
    """Raised when restoring originals completes with unresolved errors."""

    def __init__(self, message: str, errors: Optional[list[str]] = None) -> None:
        super().__init__(message)
        self.errors: list[str] = errors or []


class TrashFailedError(ModManagerError):
    """Raised when moving a mod folder to the system trash fails or is unavailable."""
