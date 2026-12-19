"""Entry point for the C&C Generals: Zero Hour Mod Manager."""

from __future__ import annotations

from pathlib import Path

from core.paths import AppPaths
from ui.app import ModManagerApp


def main() -> None:
    """Resolve GameRoot relative to this executable/script and launch the UI."""
    paths = AppPaths.from_entrypoint(Path(__file__))
    app = ModManagerApp(paths)
    app.mainloop()


if __name__ == "__main__":
    main()
