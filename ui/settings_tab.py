"""Settings tab: per-OS launch commands, wait-for-process, dry run, and command tester."""

from __future__ import annotations

from collections.abc import Callable
from tkinter import messagebox

import customtkinter as ctk

from core.config import AppConfig
from core.errors import LaunchError
from core.launcher import resolve_launch_command
from core.paths import AppPaths, get_os_key


class SettingsTab(ctk.CTkScrollableFrame):
    """Editable configuration persisted to Mods/_manager/config.json."""

    def __init__(
        self,
        master: ctk.CTkBaseClass,
        paths: AppPaths,
        config: AppConfig,
        on_save: Callable[[AppConfig], None],
    ) -> None:
        super().__init__(master, fg_color="transparent")
        self._paths = paths
        self._config = config
        self._on_save = on_save

        # Placeholder guide.
        help_frame = ctk.CTkFrame(self)
        help_frame.pack(fill="x", padx=8, pady=(8, 6))
        ctk.CTkLabel(
            help_frame,
            text="Launch Command Placeholders",
            font=ctk.CTkFont(size=13, weight="bold"),
            anchor="w",
        ).pack(fill="x", padx=12, pady=(8, 2))
        ctk.CTkLabel(
            help_frame,
            text=(
                "{game_root}  →  Absolute path to the game folder (computed dynamically)\n"
                "{mods_dir}   →  Absolute path to Mods/ folder\n"
                "Commands are parsed safely and executed directly without a shell."
            ),
            justify="left",
            anchor="w",
            text_color="#9ca3af",
            font=ctk.CTkFont(size=12),
        ).pack(fill="x", padx=12, pady=(0, 8))

        # Linux launch command.
        linux_frame = ctk.CTkFrame(self)
        linux_frame.pack(fill="x", padx=8, pady=6)
        hdr_linux = ctk.CTkFrame(linux_frame, fg_color="transparent")
        hdr_linux.pack(fill="x", padx=12, pady=(8, 4))
        ctk.CTkLabel(
            hdr_linux,
            text="Linux launch command",
            font=ctk.CTkFont(size=13, weight="bold"),
        ).pack(side="left")
        ctk.CTkButton(
            hdr_linux,
            text="Test launch command",
            width=155,
            command=lambda: self._test_command("linux"),
        ).pack(side="right")

        self._linux_cmd_box = ctk.CTkTextbox(linux_frame, height=68, wrap="word")
        self._linux_cmd_box.pack(fill="x", padx=12, pady=(0, 10))
        self._linux_cmd_box.insert("1.0", config.get_launch_command("linux"))

        # Windows launch command + editable exe name.
        win_frame = ctk.CTkFrame(self)
        win_frame.pack(fill="x", padx=8, pady=6)
        hdr_win = ctk.CTkFrame(win_frame, fg_color="transparent")
        hdr_win.pack(fill="x", padx=12, pady=(8, 4))
        ctk.CTkLabel(
            hdr_win,
            text="Windows launch command",
            font=ctk.CTkFont(size=13, weight="bold"),
        ).pack(side="left")
        ctk.CTkButton(
            hdr_win,
            text="Test launch command",
            width=155,
            command=lambda: self._test_command("windows"),
        ).pack(side="right")

        exe_row = ctk.CTkFrame(win_frame, fg_color="transparent")
        exe_row.pack(fill="x", padx=12, pady=(0, 6))
        ctk.CTkLabel(exe_row, text="Windows executable name:", anchor="w").pack(
            side="left", padx=(0, 8)
        )
        self._win_exe_var = ctk.StringVar(value=config.windows_executable)
        self._win_exe_entry = ctk.CTkEntry(exe_row, textvariable=self._win_exe_var, width=200)
        self._win_exe_entry.pack(side="left", padx=(0, 8))
        ctk.CTkButton(
            exe_row,
            text="Apply to command",
            width=130,
            fg_color="#374151",
            hover_color="#4b5563",
            command=self._apply_windows_exe,
        ).pack(side="left")

        self._win_cmd_box = ctk.CTkTextbox(win_frame, height=58, wrap="word")
        self._win_cmd_box.pack(fill="x", padx=12, pady=(0, 10))
        self._win_cmd_box.insert("1.0", config.get_launch_command("windows"))

        # Process wait + Dry run.
        misc_frame = ctk.CTkFrame(self)
        misc_frame.pack(fill="x", padx=8, pady=6)

        wait_row = ctk.CTkFrame(misc_frame, fg_color="transparent")
        wait_row.pack(fill="x", padx=12, pady=(10, 6))
        ctk.CTkLabel(
            wait_row,
            text="Also wait for process named (optional):",
            anchor="w",
        ).pack(side="left", padx=(0, 8))
        self._wait_proc_var = ctk.StringVar(value=config.wait_for_process)
        ctk.CTkEntry(
            wait_row,
            textvariable=self._wait_proc_var,
            placeholder_text="e.g. generals.exe",
            width=210,
        ).pack(side="left")

        timeout_row = ctk.CTkFrame(misc_frame, fg_color="transparent")
        timeout_row.pack(fill="x", padx=12, pady=(0, 8))
        ctk.CTkLabel(
            timeout_row,
            text="Process appear timeout (seconds):",
            anchor="w",
        ).pack(side="left", padx=(0, 8))
        self._timeout_var = ctk.StringVar(value=str(config.wait_for_process_timeout_sec))
        ctk.CTkEntry(timeout_row, textvariable=self._timeout_var, width=80).pack(side="left")

        self._dry_run_var = ctk.BooleanVar(value=config.dry_run)
        ctk.CTkCheckBox(
            misc_frame,
            text="Dry run mode (only log what would happen; never modify files)",
            variable=self._dry_run_var,
        ).pack(anchor="w", padx=12, pady=(4, 12))

        # Save button.
        actions = ctk.CTkFrame(self, fg_color="transparent")
        actions.pack(fill="x", padx=8, pady=(6, 12))
        self._save_btn = ctk.CTkButton(
            actions,
            text="Save settings",
            width=140,
            command=self._save_settings,
        )
        self._save_btn.pack(side="right")

        active_os_lbl = ctk.CTkLabel(
            actions,
            text=f"Current OS config key: {get_os_key()}",
            text_color="#9ca3af",
            font=ctk.CTkFont(size=12),
        )
        active_os_lbl.pack(side="left", padx=4)

    def _build_draft_config(self) -> AppConfig:
        try:
            timeout_sec = max(1, int(self._timeout_var.get().strip() or "30"))
        except ValueError as exc:
            raise ValueError("Process appear timeout must be a positive integer.") from exc

        return AppConfig(
            schema_version=self._config.schema_version,
            launch_commands={
                "linux": self._linux_cmd_box.get("1.0", "end").strip(),
                "windows": self._win_cmd_box.get("1.0", "end").strip(),
            },
            windows_executable=self._win_exe_var.get().strip() or "generals.exe",
            wait_for_process=self._wait_proc_var.get().strip(),
            wait_for_process_timeout_sec=timeout_sec,
            dry_run=bool(self._dry_run_var.get()),
            file_selections=self._config.file_selections,
        )

    def _apply_windows_exe(self) -> None:
        exe = self._win_exe_var.get().strip()
        if not exe:
            return
        draft = self._build_draft_config()
        draft.windows_executable = self._config.windows_executable
        draft.set_windows_executable(exe)
        self._win_cmd_box.delete("1.0", "end")
        self._win_cmd_box.insert("1.0", draft.get_launch_command("windows"))

    def _test_command(self, os_key: str) -> None:
        try:
            draft = self._build_draft_config()
            resolved = resolve_launch_command(
                draft,
                self._paths.game_root,
                self._paths.mods_dir,
                os_key=os_key,
            )
        except (ValueError, LaunchError) as exc:
            messagebox.showerror("Invalid launch command", str(exc), parent=self)
            return

        arg_lines = "\n".join(f"  [{i}] {arg}" for i, arg in enumerate(resolved.args))
        messagebox.showinfo(
            f"Test launch command ({os_key})",
            f"Resolved command:\n{resolved.resolved_command}\n\n"
            f"Working directory:\n  {resolved.cwd}\n\n"
            f"Split arguments (shell=False):\n{arg_lines}",
            parent=self,
        )

    def _save_settings(self) -> None:
        try:
            updated = self._build_draft_config()
        except ValueError as exc:
            messagebox.showerror("Invalid setting", str(exc), parent=self)
            return
        self._config = updated
        self._on_save(updated)
