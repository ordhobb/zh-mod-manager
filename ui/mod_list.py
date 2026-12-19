"""Main tab widget: global actions, mod list rows, status badges, and progress bar."""

from __future__ import annotations

from collections.abc import Callable
from typing import Optional

import customtkinter as ctk

from core.scanner import ModInfo

_BADGE_COLORS: dict[str, tuple[str, str]] = {
    "Not prepared": ("#6b7280", "#ffffff"),
    "Ready": ("#2563eb", "#ffffff"),
    "Active": ("#16a34a", "#ffffff"),
}


class ModListTab(ctk.CTkFrame):
    """Displays global controls and one row per discovered mod folder."""

    def __init__(
        self,
        master: ctk.CTkBaseClass,
        *,
        on_add_mod: Callable[[], None],
        on_refresh: Callable[[], None],
        on_restore: Callable[[], None],
        on_play: Callable[[str], None],
        on_prepare: Callable[[str], None],
        on_choose_files: Callable[[str], None],
        on_open_folder: Callable[[str], None],
    ) -> None:
        super().__init__(master, fg_color="transparent")
        self._on_play = on_play
        self._on_prepare = on_prepare
        self._on_choose_files = on_choose_files
        self._on_open_folder = on_open_folder
        self._row_buttons: list[ctk.CTkButton] = []
        self._busy = False
        self._dirty_blocked = False

        # Top toolbar with global actions.
        toolbar = ctk.CTkFrame(self)
        toolbar.pack(fill="x", padx=8, pady=(8, 6))

        self._btn_add = ctk.CTkButton(toolbar, text="Add mod", width=110, command=on_add_mod)
        self._btn_add.pack(side="left", padx=(8, 6), pady=8)

        self._btn_refresh = ctk.CTkButton(toolbar, text="Refresh", width=100, command=on_refresh)
        self._btn_refresh.pack(side="left", padx=6, pady=8)

        self._btn_restore = ctk.CTkButton(
            toolbar,
            text="Restore originals",
            width=145,
            fg_color="#b45309",
            hover_color="#92400e",
            command=on_restore,
        )
        self._btn_restore.pack(side="right", padx=(6, 8), pady=8)

        # Scrollable list of mods.
        self._scroll = ctk.CTkScrollableFrame(self, label_text="Mods")
        self._scroll.pack(fill="both", expand=True, padx=8, pady=(0, 6))

        # Progress bar + caption (hidden/reset when idle).
        prog_frame = ctk.CTkFrame(self)
        prog_frame.pack(fill="x", padx=8, pady=(0, 8))

        self._progress_label = ctk.CTkLabel(
            prog_frame, text="Idle", anchor="w", font=ctk.CTkFont(size=12)
        )
        self._progress_label.pack(fill="x", padx=10, pady=(6, 2))

        self._progress_bar = ctk.CTkProgressBar(prog_frame)
        self._progress_bar.pack(fill="x", padx=10, pady=(0, 8))
        self._progress_bar.set(0.0)

        self._mods: list[ModInfo] = []

    def set_progress(self, value: float, text: str) -> None:
        """Update progress bar (0.0 to 1.0) and caption text."""
        clamped = max(0.0, min(1.0, value))
        self._progress_bar.set(clamped)
        self._progress_label.configure(text=text)

    def set_busy(self, busy: bool, dirty_blocked: Optional[bool] = None) -> None:
        """Enable or disable controls while an operation is running or state is dirty."""
        self._busy = busy
        if dirty_blocked is not None:
            self._dirty_blocked = dirty_blocked

        global_state = "disabled" if busy else "normal"
        self._btn_add.configure(state=global_state)
        self._btn_refresh.configure(state=global_state)
        # Restore originals stays available whenever not actively running another operation.
        self._btn_restore.configure(state=global_state)

        for btn in self._row_buttons:
            role = getattr(btn, "_mod_btn_role", "")
            if busy:
                btn.configure(state="disabled")
            elif role == "play":
                can_play = bool(getattr(btn, "_mod_is_prepared", False)) and not self._dirty_blocked
                btn.configure(state="normal" if can_play else "disabled")
            else:
                btn.configure(state="normal")

    def render_mods(self, mods: list[ModInfo], dirty_blocked: bool = False) -> None:
        """Rebuild the mod rows from a fresh scan."""
        self._mods = mods
        self._dirty_blocked = dirty_blocked
        self._row_buttons.clear()

        for child in self._scroll.winfo_children():
            child.destroy()

        if not mods:
            empty_label = ctk.CTkLabel(
                self._scroll,
                text=(
                    "No mods found in Mods/.\n"
                    "Click 'Add mod' to create a mod folder and extract your mod files into it."
                ),
                justify="center",
                text_color="#9ca3af",
            )
            empty_label.pack(pady=36)
            return

        for mod in mods:
            row = ctk.CTkFrame(self._scroll)
            row.pack(fill="x", padx=4, pady=4)

            info_frame = ctk.CTkFrame(row, fg_color="transparent")
            info_frame.pack(side="left", fill="x", expand=True, padx=10, pady=8)

            top_line = ctk.CTkFrame(info_frame, fg_color="transparent")
            top_line.pack(fill="x")

            name_lbl = ctk.CTkLabel(
                top_line,
                text=mod.name,
                font=ctk.CTkFont(size=14, weight="bold"),
                anchor="w",
            )
            name_lbl.pack(side="left")

            bg, fg = _BADGE_COLORS.get(mod.status, ("#6b7280", "#ffffff"))
            badge = ctk.CTkLabel(
                top_line,
                text=f"  {mod.status}  ",
                fg_color=bg,
                text_color=fg,
                corner_radius=6,
                font=ctk.CTkFont(size=11, weight="bold"),
            )
            badge.pack(side="left", padx=(10, 0))

            meta_text = f"{mod.entry_count} top-level item(s)"
            if mod.case_warnings:
                meta_text += f"  •  ⚠ {len(mod.case_warnings)} case warning(s) (see Log)"
            meta_lbl = ctk.CTkLabel(
                info_frame,
                text=meta_text,
                font=ctk.CTkFont(size=11),
                text_color="#f59e0b" if mod.case_warnings else "#9ca3af",
                anchor="w",
            )
            meta_lbl.pack(fill="x", pady=(2, 0))

            actions = ctk.CTkFrame(row, fg_color="transparent")
            actions.pack(side="right", padx=8, pady=8)

            btn_play = ctk.CTkButton(
                actions,
                text="Play",
                width=72,
                fg_color="#16a34a",
                hover_color="#15803d",
                command=lambda n=mod.name: self._on_play(n),
            )
            btn_play._mod_btn_role = "play"  # type: ignore[attr-defined]
            btn_play._mod_is_prepared = mod.is_prepared  # type: ignore[attr-defined]
            if (not mod.is_prepared) or dirty_blocked or self._busy:
                btn_play.configure(state="disabled")
            btn_play.pack(side="left", padx=3)

            prep_label = "Re-sync" if mod.is_prepared else "Prepare"
            btn_prepare = ctk.CTkButton(
                actions,
                text=prep_label,
                width=84,
                command=lambda n=mod.name: self._on_prepare(n),
            )
            btn_prepare._mod_btn_role = "prepare"  # type: ignore[attr-defined]
            if self._busy:
                btn_prepare.configure(state="disabled")
            btn_prepare.pack(side="left", padx=3)

            btn_choose = ctk.CTkButton(
                actions,
                text="Choose files",
                width=102,
                fg_color="#374151",
                hover_color="#4b5563",
                command=lambda n=mod.name: self._on_choose_files(n),
            )
            btn_choose._mod_btn_role = "choose"  # type: ignore[attr-defined]
            if self._busy:
                btn_choose.configure(state="disabled")
            btn_choose.pack(side="left", padx=3)

            btn_open = ctk.CTkButton(
                actions,
                text="Open folder",
                width=98,
                fg_color="#374151",
                hover_color="#4b5563",
                command=lambda n=mod.name: self._on_open_folder(n),
            )
            btn_open._mod_btn_role = "open"  # type: ignore[attr-defined]
            if self._busy:
                btn_open.configure(state="disabled")
            btn_open.pack(side="left", padx=3)

            self._row_buttons.extend([btn_play, btn_prepare, btn_choose, btn_open])
