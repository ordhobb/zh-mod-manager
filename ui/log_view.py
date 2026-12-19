"""Log tab: live log viewer with copy-to-clipboard and open logs folder."""

from __future__ import annotations

from pathlib import Path

import customtkinter as ctk

from core.paths import open_in_file_manager


class LogViewTab(ctk.CTkFrame):
    """Displays live log output mirrored to Mods/_manager/logs/."""

    def __init__(self, master: ctk.CTkBaseClass, logs_dir: Path) -> None:
        super().__init__(master, fg_color="transparent")
        self._logs_dir = logs_dir

        toolbar = ctk.CTkFrame(self)
        toolbar.pack(fill="x", padx=8, pady=(8, 6))

        ctk.CTkButton(
            toolbar,
            text="Copy to clipboard",
            width=140,
            command=self._copy_to_clipboard,
        ).pack(side="left", padx=(8, 6), pady=8)

        ctk.CTkButton(
            toolbar,
            text="Clear view",
            width=95,
            fg_color="#374151",
            hover_color="#4b5563",
            command=self._clear_view,
        ).pack(side="left", padx=6, pady=8)

        ctk.CTkButton(
            toolbar,
            text="Open logs folder",
            width=130,
            fg_color="#374151",
            hover_color="#4b5563",
            command=self._open_logs_folder,
        ).pack(side="right", padx=(6, 8), pady=8)

        self._textbox = ctk.CTkTextbox(
            self,
            wrap="word",
            font=ctk.CTkFont(family="monospace", size=12),
            state="disabled",
        )
        self._textbox.pack(fill="both", expand=True, padx=8, pady=(0, 8))

    def append_line(self, line: str) -> None:
        """Append a single formatted log line and auto-scroll to the bottom."""
        self._textbox.configure(state="normal")
        self._textbox.insert("end", line + "\n")
        self._textbox.see("end")
        self._textbox.configure(state="disabled")

    def _copy_to_clipboard(self) -> None:
        content = self._textbox.get("1.0", "end").strip()
        root = self.winfo_toplevel()
        root.clipboard_clear()
        root.clipboard_append(content)
        root.update_idletasks()

    def _clear_view(self) -> None:
        self._textbox.configure(state="normal")
        self._textbox.delete("1.0", "end")
        self._textbox.configure(state="disabled")

    def _open_logs_folder(self) -> None:
        self._logs_dir.mkdir(parents=True, exist_ok=True)
        open_in_file_manager(self._logs_dir)
