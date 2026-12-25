"""Main tab widget: global actions, orphan banner, mod list rows, tooltips, and progress bar."""

from __future__ import annotations

from collections.abc import Callable
from typing import Optional

import customtkinter as ctk

from core.scanner import ModInfo
from ui.tooltip import ToolTip

_BADGE_COLORS: dict[str, tuple[str, str]] = {
    "Not prepared": ("#6b7280", "#ffffff"),
    "Ready": ("#2563eb", "#ffffff"),
    "Active": ("#16a34a", "#ffffff"),
}


class ModListTab(ctk.CTkFrame):
    """Displays global controls, orphan banner, and one row per discovered mod folder."""

    def __init__(
        self,
        master: ctk.CTkBaseClass,
        *,
        on_add_mod: Callable[[], None],
        on_refresh: Callable[[], None],
        on_restore: Callable[[], None],
        on_cleanup_orphans: Callable[[], None],
        on_play: Callable[[str], None],
        on_prepare: Callable[[str], None],
        on_choose_files: Callable[[str], None],
        on_rename: Callable[[str], None],
        on_uninstall: Callable[[str], None],
        on_open_folder: Callable[[str], None],
    ) -> None:
        super().__init__(master, fg_color="transparent")
        self._on_play = on_play
        self._on_prepare = on_prepare
        self._on_choose_files = on_choose_files
        self._on_rename = on_rename
        self._on_uninstall = on_uninstall
        self._on_open_folder = on_open_folder
        self._row_buttons: list[ctk.CTkButton] = []
        self._tooltips: list[ToolTip] = []
        self._busy = False
        self._dirty_blocked = False

        # Top toolbar with global actions.
        toolbar = ctk.CTkFrame(self)
        toolbar.pack(fill="x", padx=8, pady=(8, 6))

        self._btn_add = ctk.CTkButton(toolbar, text="Add mod", width=105, command=on_add_mod)
        self._btn_add.pack(side="left", padx=(8, 6), pady=8)

        self._btn_refresh = ctk.CTkButton(toolbar, text="Refresh", width=95, command=on_refresh)
        self._btn_refresh.pack(side="left", padx=6, pady=8)

        self._btn_restore = ctk.CTkButton(
            toolbar,
            text="Restore originals",
            width=140,
            fg_color="#b45309",
            hover_color="#92400e",
            command=on_restore,
        )
        self._btn_restore.pack(side="right", padx=(6, 8), pady=8)

        # Non-blocking orphaned-records banner (hidden when count == 0).
        self._orphan_banner = ctk.CTkFrame(self, fg_color="#78350f")
        self._orphan_label = ctk.CTkLabel(
            self._orphan_banner,
            text="",
            text_color="#fef3c7",
            font=ctk.CTkFont(size=12, weight="bold"),
            anchor="w",
        )
        self._orphan_label.pack(side="left", fill="x", expand=True, padx=10, pady=6)
        self._btn_cleanup_orphans = ctk.CTkButton(
            self._orphan_banner,
            text="Clean up",
            width=95,
            fg_color="#b45309",
            hover_color="#92400e",
            command=on_cleanup_orphans,
        )
        self._btn_cleanup_orphans.pack(side="right", padx=(6, 10), pady=6)

        # Scrollable list of mods.
        self._scroll = ctk.CTkScrollableFrame(self, label_text="Mods")
        self._scroll.pack(fill="both", expand=True, padx=8, pady=(0, 6))

        # Progress bar + caption.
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

    def set_orphan_count(self, count: int) -> None:
        """Show or hide the orphaned-records banner above the mod list."""
        if count > 0:
            word = "record belongs" if count == 1 else "records belong"
            self._orphan_label.configure(
                text=f"{count} {word} to mods that no longer exist"
            )
            if not self._orphan_banner.winfo_ismapped():
                self._orphan_banner.pack(
                    fill="x", padx=8, pady=(0, 6), before=self._scroll
                )
        else:
            if self._orphan_banner.winfo_ismapped():
                self._orphan_banner.pack_forget()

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
        self._btn_restore.configure(state=global_state)
        self._btn_cleanup_orphans.configure(state=global_state)

        for btn in self._row_buttons:
            role = getattr(btn, "_mod_btn_role", "")
            tip: Optional[ToolTip] = getattr(btn, "_mod_tooltip", None)
            if busy:
                btn.configure(state="disabled")
                if tip:
                    tip.set_text("Wait for the current operation to finish")
            elif role == "play":
                can_play = bool(getattr(btn, "_mod_is_prepared", False)) and not self._dirty_blocked
                btn.configure(state="normal" if can_play else "disabled")
                if tip:
                    if self._dirty_blocked:
                        tip.set_text("Restore dirty state first")
                    elif not getattr(btn, "_mod_is_prepared", False):
                        tip.set_text("Prepare the mod first")
                    else:
                        tip.set_text("")
            elif role in ("rename", "uninstall"):
                is_active = bool(getattr(btn, "_mod_is_active", False))
                blocked_reason = ""
                if is_active:
                    blocked_reason = "Deactivate the mod first"
                elif self._dirty_blocked:
                    blocked_reason = "Restore dirty state first"
                btn.configure(state="disabled" if blocked_reason else "normal")
                if tip:
                    tip.set_text(blocked_reason)
            else:
                btn.configure(state="normal")
                if tip:
                    tip.set_text("")

    def render_mods(self, mods: list[ModInfo], dirty_blocked: bool = False) -> None:
        """Rebuild the mod rows from a fresh scan."""
        self._mods = mods
        self._dirty_blocked = dirty_blocked
        self._row_buttons.clear()
        self._tooltips.clear()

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

            # Play
            btn_play = ctk.CTkButton(
                actions,
                text="Play",
                width=64,
                fg_color="#16a34a",
                hover_color="#15803d",
                command=lambda n=mod.name: self._on_play(n),
            )
            btn_play._mod_btn_role = "play"  # type: ignore[attr-defined]
            btn_play._mod_is_prepared = mod.is_prepared  # type: ignore[attr-defined]
            play_tip_text = (
                "Restore dirty state first"
                if dirty_blocked
                else ("" if mod.is_prepared else "Prepare the mod first")
            )
            play_tip = ToolTip(btn_play, play_tip_text)
            btn_play._mod_tooltip = play_tip  # type: ignore[attr-defined]
            if (not mod.is_prepared) or dirty_blocked or self._busy:
                btn_play.configure(state="disabled")
            btn_play.pack(side="left", padx=2)

            # Prepare / Re-sync
            prep_label = "Re-sync" if mod.is_prepared else "Prepare"
            btn_prepare = ctk.CTkButton(
                actions,
                text=prep_label,
                width=74,
                command=lambda n=mod.name: self._on_prepare(n),
            )
            btn_prepare._mod_btn_role = "prepare"  # type: ignore[attr-defined]
            if self._busy:
                btn_prepare.configure(state="disabled")
            btn_prepare.pack(side="left", padx=2)

            # Choose files
            btn_choose = ctk.CTkButton(
                actions,
                text="Choose files",
                width=94,
                fg_color="#374151",
                hover_color="#4b5563",
                command=lambda n=mod.name: self._on_choose_files(n),
            )
            btn_choose._mod_btn_role = "choose"  # type: ignore[attr-defined]
            if self._busy:
                btn_choose.configure(state="disabled")
            btn_choose.pack(side="left", padx=2)

            # Rename (next to Choose files)
            blocked_reason = (
                "Deactivate the mod first"
                if mod.is_active
                else ("Restore dirty state first" if dirty_blocked else "")
            )
            btn_rename = ctk.CTkButton(
                actions,
                text="Rename",
                width=68,
                fg_color="#374151",
                hover_color="#4b5563",
                command=lambda n=mod.name: self._on_rename(n),
            )
            btn_rename._mod_btn_role = "rename"  # type: ignore[attr-defined]
            btn_rename._mod_is_active = mod.is_active  # type: ignore[attr-defined]
            rename_tip = ToolTip(btn_rename, blocked_reason)
            btn_rename._mod_tooltip = rename_tip  # type: ignore[attr-defined]
            if blocked_reason or self._busy:
                btn_rename.configure(state="disabled")
            btn_rename.pack(side="left", padx=2)

            # Uninstall (red danger style, next to Rename)
            btn_uninstall = ctk.CTkButton(
                actions,
                text="Uninstall",
                width=74,
                fg_color="#b91c1c",
                hover_color="#991b1b",
                command=lambda n=mod.name: self._on_uninstall(n),
            )
            btn_uninstall._mod_btn_role = "uninstall"  # type: ignore[attr-defined]
            btn_uninstall._mod_is_active = mod.is_active  # type: ignore[attr-defined]
            uninstall_tip = ToolTip(btn_uninstall, blocked_reason)
            btn_uninstall._mod_tooltip = uninstall_tip  # type: ignore[attr-defined]
            if blocked_reason or self._busy:
                btn_uninstall.configure(state="disabled")
            btn_uninstall.pack(side="left", padx=2)

            # Open folder
            btn_open = ctk.CTkButton(
                actions,
                text="Open",
                width=58,
                fg_color="#374151",
                hover_color="#4b5563",
                command=lambda n=mod.name: self._on_open_folder(n),
            )
            btn_open._mod_btn_role = "open"  # type: ignore[attr-defined]
            if self._busy:
                btn_open.configure(state="disabled")
            btn_open.pack(side="left", padx=2)

            self._row_buttons.extend(
                [btn_play, btn_prepare, btn_choose, btn_rename, btn_uninstall, btn_open]
            )
            self._tooltips.extend([play_tip, rename_tip, uninstall_tip])
