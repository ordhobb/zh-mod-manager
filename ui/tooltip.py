"""Lightweight hover tooltip helper for CustomTkinter widgets (including disabled buttons)."""

from __future__ import annotations

from typing import Optional

import customtkinter as ctk


class ToolTip:
    """Shows a small floating tooltip on hover when text is non-empty."""

    def __init__(self, widget: ctk.CTkBaseClass, text: str = "") -> None:
        self._widget = widget
        self._text = text
        self._tip_window: Optional[ctk.CTkToplevel] = None
        widget.bind("<Enter>", self._on_enter, add="+")
        widget.bind("<Leave>", self._on_leave, add="+")
        widget.bind("<Destroy>", self._on_leave, add="+")

    def set_text(self, text: str) -> None:
        self._text = text
        if not text:
            self._hide()

    def _on_enter(self, _event: object) -> None:
        if not self._text or self._tip_window is not None:
            return
        x = self._widget.winfo_rootx() + 12
        y = self._widget.winfo_rooty() + self._widget.winfo_height() + 4
        win = ctk.CTkToplevel(self._widget)
        win.wm_overrideredirect(True)
        win.wm_geometry(f"+{x}+{y}")
        try:
            win.attributes("-topmost", True)
        except Exception:
            pass
        lbl = ctk.CTkLabel(
            win,
            text=self._text,
            fg_color="#111827",
            text_color="#f9fafb",
            corner_radius=6,
            padx=8,
            pady=4,
            font=ctk.CTkFont(size=11),
        )
        lbl.pack()
        self._tip_window = win

    def _on_leave(self, _event: object) -> None:
        self._hide()

    def _hide(self) -> None:
        if self._tip_window is not None:
            try:
                self._tip_window.destroy()
            except Exception:
                pass
            self._tip_window = None
