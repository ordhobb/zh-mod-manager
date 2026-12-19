"""Main CustomTkinter application window orchestrating core workflows safely."""

from __future__ import annotations

import logging
import queue
import threading
from collections.abc import Callable
from tkinter import messagebox
from typing import Any

import customtkinter as ctk

from core.activate import switch_and_activate_mod
from core.big_files import get_app_managed_hidden_rel_paths, hide_bigs_in_mods
from core.config import AppConfig, migrate_config_if_needed, save_config
from core.errors import CorruptStateError, ModManagerError
from core.launcher import (
    find_common_game_process_warning,
    launch_and_wait,
    resolve_launch_command,
)
from core.logger import setup_logger
from core.manifest import ManifestState, load_state, migrate_state_if_needed
from core.paths import AppPaths, is_hidden_big_filename, is_off_filename, logical_big_key, open_in_file_manager
from core.prepare import prepare_mod
from core.restore import restore_all
from core.scanner import create_mod_folder, list_mod_nested_bigs, list_mod_top_level_entries, list_mods
from ui.file_picker import FilePickerDialog
from ui.log_view import LogViewTab
from ui.mod_list import ModListTab
from ui.settings_tab import SettingsTab


class ModManagerApp(ctk.CTk):
    """Top-level GUI controller keeping all filesystem I/O off the UI thread."""

    def __init__(self, paths: AppPaths) -> None:
        super().__init__()
        self._paths = paths
        self._paths.ensure_manager_dirs()

        ctk.set_appearance_mode("system")
        ctk.set_default_color_theme("blue")

        self.title("C&C Generals: Zero Hour — Mod Manager")
        self.geometry("860x600")
        self.minsize(720, 480)

        # Thread-safe queues for log lines and worker-thread UI updates.
        self._log_queue: queue.Queue[str] = queue.Queue()
        self._ui_queue: queue.Queue[Callable[[], None]] = queue.Queue()

        self._logger = setup_logger(
            self._paths.logs_dir,
            ui_callback=self._log_queue.put,
        )
        self._config, _cfg_migrated = migrate_config_if_needed(
            self._paths.config_path,
            logger=self._logger,
        )
        self._busy = False
        self._game_running = False
        self._dirty_blocked = False
        self._corrupt_state = False

        # Status banner across the top.
        self._banner = ctk.CTkFrame(self, corner_radius=0, height=34)
        self._banner.pack(fill="x")
        self._banner_label = ctk.CTkLabel(
            self._banner,
            text="Ready",
            font=ctk.CTkFont(size=12, weight="bold"),
        )
        self._banner_label.pack(pady=6, padx=12)

        # Tab view.
        self._tabs = ctk.CTkTabview(self)
        self._tabs.pack(fill="both", expand=True, padx=10, pady=(6, 10))
        tab_main = self._tabs.add("Main")
        tab_settings = self._tabs.add("Settings")
        tab_log = self._tabs.add("Log")

        self._mod_list = ModListTab(
            tab_main,
            on_add_mod=self._handle_add_mod,
            on_refresh=self._refresh_mods,
            on_restore=self._handle_restore,
            on_play=self._handle_play,
            on_prepare=self._handle_prepare,
            on_choose_files=self._handle_choose_files,
            on_open_folder=self._handle_open_folder,
        )
        self._mod_list.pack(fill="both", expand=True)

        self._settings_tab = SettingsTab(
            tab_settings,
            self._paths,
            self._config,
            on_save=self._handle_save_settings,
        )
        self._settings_tab.pack(fill="both", expand=True)

        self._log_tab = LogViewTab(tab_log, self._paths.logs_dir)
        self._log_tab.pack(fill="both", expand=True)

        self.protocol("WM_DELETE_WINDOW", self._on_close_requested)

        self._logger.info("Mod Manager started. GameRoot: %s", self._paths.game_root)
        if self._config.dry_run:
            self._logger.warning("Dry run mode is ENABLED. No files will be modified.")

        self._poll_queues()
        self._check_startup_state()

    def _poll_queues(self) -> None:
        """Drain background log and UI event queues on the Tk main thread."""
        while True:
            try:
                line = self._log_queue.get_nowait()
            except queue.Empty:
                break
            self._log_tab.append_line(line)

        while True:
            try:
                fn = self._ui_queue.get_nowait()
            except queue.Empty:
                break
            try:
                fn()
            except Exception as exc:
                self._logger.exception("UI callback error: %s", exc)

        self.after(50, self._poll_queues)

    def _post_ui(self, fn: Callable[[], None]) -> None:
        self._ui_queue.put(fn)

    def _set_banner(self, text: str, color: str = "#1f2937") -> None:
        self._banner.configure(fg_color=color)
        self._banner_label.configure(text=text)

    def _update_banner_for_state(self, state: ManifestState | None) -> None:
        if self._game_running:
            self._set_banner("GAME RUNNING — DON'T CLOSE THIS WINDOW", "#b91c1c")
        elif self._corrupt_state:
            self._set_banner("CORRUPT STATE.JSON — INSPECT BACKUP BEFORE PLAYING", "#b91c1c")
        elif state is not None and not state.is_clean:
            self._set_banner(
                f"DIRTY STATE ({state.status}, mod={state.active_mod}) — RESTORE REQUIRED",
                "#b45309",
            )
        elif self._config.dry_run:
            self._set_banner("DRY RUN MODE ACTIVE — NO FILES WILL BE CHANGED", "#4338ca")
        else:
            self._set_banner("Clean — Ready", "#14532d")

    def _check_startup_state(self) -> None:
        """Migrate old v1 manifests, auto-hide live .bigs under Mods/, and detect dirty state."""
        try:
            state, _state_migrated = migrate_state_if_needed(
                self._paths.state_path,
                logger=self._logger,
            )
        except CorruptStateError as exc:
            self._corrupt_state = True
            self._dirty_blocked = True
            self._logger.critical("%s", exc)
            self._refresh_mods(run_auto_hide=False)
            messagebox.showerror(
                "Corrupt state manifest",
                f"{exc}\n\nPlay is blocked until you inspect and resolve state.json.",
                parent=self,
            )
            return

        # Auto-hide any live '.big' files under Mods/ outside the active mod (skipped if interrupted).
        if not state.is_interrupted:
            hide_bigs_in_mods(self._paths, config=self._config, logger=self._logger)
            state = load_state(self._paths.state_path)

        self._refresh_mods(run_auto_hide=False)
        if not state.is_clean:
            self._dirty_blocked = True
            self._logger.warning(
                "Unfinished session detected on startup (status=%s, active_mod=%r, ops=%d).",
                state.status,
                state.active_mod,
                len(state.operations),
            )
            self._refresh_mods(run_auto_hide=False)
            self._show_dirty_recovery_dialog(state)

    def _show_dirty_recovery_dialog(self, state: ManifestState) -> None:
        """Blocking modal prompting one-click restoration of an unfinished session."""
        modal = ctk.CTkToplevel(self)
        modal.title("Unfinished session detected")
        modal.geometry("460x210")
        modal.resizable(False, False)
        modal.transient(self)
        modal.grab_set()

        ctk.CTkLabel(
            modal,
            text="Unfinished session detected",
            font=ctk.CTkFont(size=16, weight="bold"),
        ).pack(pady=(18, 6))

        ctk.CTkLabel(
            modal,
            text=(
                f"Previous state: {state.status}  |  Mod: {state.active_mod or 'unknown'}\n"
                f"Pending/done operations recorded: {len(state.operations)}\n\n"
                "Play is disabled until everything is restored to vanilla."
            ),
            justify="center",
        ).pack(padx=16, pady=(0, 14))

        btn_row = ctk.CTkFrame(modal, fg_color="transparent")
        btn_row.pack(pady=(0, 14))

        def do_restore() -> None:
            modal.destroy()
            self._handle_restore(is_recovery=True)

        ctk.CTkButton(
            btn_row,
            text="Restore everything",
            width=155,
            fg_color="#b45309",
            hover_color="#92400e",
            command=do_restore,
        ).pack(side="left", padx=8)

        ctk.CTkButton(
            btn_row,
            text="Close (stay locked)",
            width=135,
            fg_color="#374151",
            hover_color="#4b5563",
            command=modal.destroy,
        ).pack(side="left", padx=8)

    def _refresh_mods(self, run_auto_hide: bool = True) -> None:
        state: ManifestState | None = None
        if not self._corrupt_state:
            try:
                state = load_state(self._paths.state_path)
                if run_auto_hide and not state.is_interrupted:
                    hide_bigs_in_mods(self._paths, config=self._config, logger=self._logger)
                    state = load_state(self._paths.state_path)
                self._dirty_blocked = not state.is_clean
            except CorruptStateError as exc:
                self._corrupt_state = True
                self._dirty_blocked = True
                self._logger.critical("%s", exc)

        active_mod = state.active_mod if state and state.status == "active" else None
        mods = list_mods(self._paths, active_mod=active_mod, logger=self._logger)

        # Log any Linux case-mismatch warnings once per refresh.
        for mod in mods:
            for warn in mod.case_warnings:
                self._logger.warning("[%s] %s", mod.name, warn)

        self._mod_list.render_mods(mods, dirty_blocked=self._dirty_blocked)
        self._update_banner_for_state(state)

    def _run_worker(
        self,
        task_name: str,
        fn: Callable[[], Any],
        on_success: Callable[[Any], None],
        on_error: Callable[[Exception], None] | None = None,
    ) -> None:
        """Run fn on a background thread while disabling UI buttons."""
        if self._busy:
            return
        self._busy = True
        self._mod_list.set_busy(True, dirty_blocked=self._dirty_blocked)
        self._mod_list.set_progress(0.0, f"{task_name}...")

        def runner() -> None:
            try:
                result = fn()
            except Exception as exc:
                def handle_err() -> None:
                    self._busy = False
                    self._game_running = False
                    self._mod_list.set_progress(0.0, f"Failed: {task_name}")
                    self._refresh_mods()
                    self._mod_list.set_busy(False, dirty_blocked=self._dirty_blocked)
                    if on_error is not None:
                        on_error(exc)
                    else:
                        self._logger.error("%s failed: %s", task_name, exc)
                        messagebox.showerror(f"{task_name} failed", str(exc), parent=self)

                self._post_ui(handle_err)
                return

            def handle_ok() -> None:
                self._busy = False
                self._game_running = False
                self._mod_list.set_progress(1.0, f"Done: {task_name}")
                self._refresh_mods()
                self._mod_list.set_busy(False, dirty_blocked=self._dirty_blocked)
                on_success(result)

            self._post_ui(handle_ok)

        thread = threading.Thread(target=runner, name=f"worker-{task_name}", daemon=True)
        thread.start()

    def _handle_add_mod(self) -> None:
        dialog = ctk.CTkInputDialog(
            text="Enter a name for the new mod folder:",
            title="Add mod",
        )
        raw_name = dialog.get_input()
        if raw_name is None:
            return
        try:
            created = create_mod_folder(self._paths, raw_name)
        except ModManagerError as exc:
            self._logger.error("Add mod failed: %s", exc)
            messagebox.showerror("Invalid mod name", str(exc), parent=self)
            return

        self._logger.info("Created mod folder: %s", created)
        self._refresh_mods()
        try:
            open_in_file_manager(created)
        except OSError as exc:
            self._logger.warning("Could not open folder '%s': %s", created, exc)
            messagebox.showwarning(
                "Folder created",
                f"Created '{created}', but could not open file manager automatically:\n{exc}",
                parent=self,
            )

    def _handle_open_folder(self, mod_name: str) -> None:
        mod_dir = self._paths.mod_dir(mod_name)
        try:
            open_in_file_manager(mod_dir)
        except OSError as exc:
            self._logger.error("Could not open mod folder '%s': %s", mod_dir, exc)
            messagebox.showerror("Open folder failed", str(exc), parent=self)

    def _handle_choose_files(self, mod_name: str) -> None:
        mod_dir = self._paths.mod_dir(mod_name)
        try:
            state = load_state(self._paths.state_path)
            app_hidden = state.app_hidden_dst_set()
        except CorruptStateError:
            app_hidden = set()

        managed_rels = get_app_managed_hidden_rel_paths(self._paths, mod_name, app_hidden)
        disk_entries = list_mod_top_level_entries(mod_dir)
        logical_entries: list[str] = []
        for name in disk_entries:
            if is_off_filename(name):
                if is_hidden_big_filename(name) and name in managed_rels:
                    logical_entries.append(logical_big_key(name))
                continue
            logical_entries.append(name)

        nested_bigs = list_mod_nested_bigs(mod_dir, app_managed_hidden_rels=managed_rels)
        selected_top = self._config.get_effective_selection(mod_name, logical_entries)
        selected_nested = self._config.get_effective_nested_bigs(mod_name, nested_bigs)

        def on_save(
            new_selected_top: list[str],
            all_top: list[str],
            new_selected_nested: list[str],
            all_nested: list[str],
        ) -> None:
            self._config.set_mod_selection(
                mod_name,
                new_selected_top,
                all_top,
                selected_nested_bigs=new_selected_nested,
                current_nested_bigs=all_nested,
            )
            save_config(self._paths.config_path, self._config)
            self._logger.info(
                "Updated selection for '%s': %d/%d top-level entry(s), %d/%d nested .big(s) selected.",
                mod_name,
                len(new_selected_top),
                len(all_top),
                len(new_selected_nested),
                len(all_nested),
            )

        FilePickerDialog(
            self,
            mod_name,
            mod_dir,
            selected_top,
            on_save,
            app_managed_hidden_rels=managed_rels,
            selected_nested_bigs=selected_nested,
        )

    def _handle_prepare(self, mod_name: str) -> None:
        def progress_cb(current: int, total: int, rel_path: str) -> None:
            if total == 0:
                self._post_ui(lambda: self._mod_list.set_progress(1.0, "No missing files to copy"))
            else:
                frac = current / total
                self._post_ui(
                    lambda f=frac, c=current, t=total, p=rel_path: self._mod_list.set_progress(
                        f, f"Copying ({c}/{t}): {p}"
                    )
                )

        def task() -> Any:
            prep_res = prepare_mod(
                self._paths,
                mod_name,
                config=self._config,
                logger=self._logger,
                progress_cb=progress_cb,
            )
            # Also auto-hide any live '.big' files (including legacy live filler .bigs).
            hide_bigs_in_mods(self._paths, config=self._config, logger=self._logger)
            return prep_res

        def on_ok(res: Any) -> None:
            prefix = "[DRY RUN] " if res.dry_run else ""
            action = "Re-sync" if res.is_resync else "Prepare"
            msg = (
                f"{prefix}{action} finished for '{res.mod_name}'.\n"
                f"Files copied: {res.copied_count}\n"
                f"Already present (kept): {res.already_present_count}"
            )
            if res.skipped_symlinks:
                msg += f"\nSymlinks skipped: {res.skipped_symlinks}"
            if res.case_warnings:
                msg += f"\nCase warnings: {len(res.case_warnings)} (see Log tab)"
            messagebox.showinfo(f"{action} complete", msg, parent=self)

        self._run_worker(
            f"Preparing {mod_name}",
            task,
            on_success=on_ok,
        )

    def _handle_restore(self, is_recovery: bool = False) -> None:
        def progress_cb(current: int, total: int, desc: str) -> None:
            frac = (current / total) if total else 1.0
            self._post_ui(
                lambda f=frac, c=current, t=total, d=desc: self._mod_list.set_progress(
                    f, f"Restoring ({c}/{t}): {d}"
                )
            )

        def on_ok(res: Any) -> None:
            if res.already_clean:
                messagebox.showinfo("Restore", "State is already clean.", parent=self)
                return
            if res.dry_run:
                messagebox.showinfo(
                    "Dry run", "Dry run complete. Check the Log tab for planned actions.", parent=self
                )
                return
            if not res.success:
                details = "\n".join(res.errors[:10])
                messagebox.showerror(
                    "Restore completed with errors",
                    f"Some operations could not be reversed safely:\n\n{details}\n\n"
                    "Check the Log tab for exact paths. Nothing was deleted.",
                    parent=self,
                )
                return
            msg = f"Restored vanilla game state ({res.restored_ops} operation(s))."
            if res.new_files_created:
                msg += (
                    f"\n\n{len(res.new_files_created)} new file(s) created during play "
                    "were kept inside the mod folder (see Log tab)."
                )
            messagebox.showinfo("Restore complete", msg, parent=self)

        self._run_worker(
            "Restoring originals",
            lambda: restore_all(
                self._paths,
                config=self._config,
                logger=self._logger,
                progress_cb=progress_cb,
                is_recovery=is_recovery,
            ),
            on_success=on_ok,
        )

    def _handle_play(self, mod_name: str) -> None:
        if self._dirty_blocked:
            messagebox.showerror(
                "Blocked",
                "Cannot play while state is dirty. Restore originals first.",
                parent=self,
            )
            return

        # Optional non-blocking warning on Linux if a known game binary is spotted.
        proc_warn = find_common_game_process_warning(self._config)
        if proc_warn:
            self._logger.warning("%s", proc_warn)

        def progress_cb(current: int, total: int, desc: str) -> None:
            frac = (current / total) if total else 1.0
            self._post_ui(
                lambda f=frac, c=current, t=total, d=desc: self._mod_list.set_progress(
                    f, f"Activating ({c}/{t}): {d}"
                )
            )

        def task() -> dict[str, Any]:
            act_res = switch_and_activate_mod(
                self._paths,
                mod_name,
                self._config,
                logger=self._logger,
                progress_cb=progress_cb,
            )
            resolved = resolve_launch_command(
                self._config,
                self._paths.game_root,
                self._paths.mods_dir,
            )
            if self._config.dry_run:
                self._logger.info("[DRY RUN] Would launch command: %s", resolved.resolved_command)
                self._logger.info("[DRY RUN] Split argv: %r", resolved.args)
                return {"dry_run": True, "warnings": act_res.warnings, "exit_code": 0}

            self._post_ui(self._mark_game_running)
            try:
                exit_code = launch_and_wait(resolved, self._config, logger=self._logger)
            except Exception as launch_exc:
                self._logger.error(
                    "Launch failed: %s. Automatically restoring originals...", launch_exc
                )
                restore_all(
                    self._paths,
                    config=self._config,
                    logger=self._logger,
                    is_recovery=True,
                )
                raise

            self._post_ui(
                lambda: self._mod_list.set_progress(0.5, "Game exited — restoring originals...")
            )
            restore_res = restore_all(
                self._paths,
                config=self._config,
                logger=self._logger,
                is_recovery=False,
            )
            return {
                "dry_run": False,
                "warnings": act_res.warnings,
                "exit_code": exit_code,
                "restore_result": restore_res,
            }

        def on_ok(payload: dict[str, Any]) -> None:
            if payload["dry_run"]:
                messagebox.showinfo(
                    "Dry run",
                    f"Dry run complete for '{mod_name}'. No files were modified.\n"
                    "See the Log tab for planned operations and the launch command.",
                    parent=self,
                )
                return
            restore_res = payload["restore_result"]
            if not restore_res.success:
                details = "\n".join(restore_res.errors[:10])
                messagebox.showerror(
                    "Auto-restore reported errors",
                    f"The game exited, but restore had errors:\n\n{details}\n\n"
                    "State remains dirty. Check the Log tab.",
                    parent=self,
                )
            elif restore_res.new_files_created:
                self._logger.info(
                    "Session finished; %d new file(s) logged.",
                    len(restore_res.new_files_created),
                )

        self._run_worker(f"Playing {mod_name}", task, on_success=on_ok)

    def _mark_game_running(self) -> None:
        self._game_running = True
        self._mod_list.set_progress(1.0, "Game running — don't close this window")
        self._set_banner("GAME RUNNING — DON'T CLOSE THIS WINDOW", "#b91c1c")

    def _handle_save_settings(self, updated: AppConfig) -> None:
        self._config = updated
        save_config(self._paths.config_path, updated)
        self._logger.info(
            "Settings saved (dry_run=%s, wait_for_process=%r).",
            updated.dry_run,
            updated.wait_for_process,
        )
        self._refresh_mods()
        messagebox.showinfo("Settings saved", "Configuration saved to Mods/_manager/config.json.", parent=self)

    def _on_close_requested(self) -> None:
        """Warn if a mod is active or the game is still running before closing."""
        if self._game_running:
            proceed = messagebox.askyesno(
                "Game is running",
                "The game is currently running and a mod is active!\n\n"
                "Closing now leaves the mod active until the next time you open the manager "
                "(which will detect the unfinished session and offer one-click restore).\n\n"
                "Close anyway?",
                parent=self,
            )
            if not proceed:
                return
        elif self._busy:
            proceed = messagebox.askyesno(
                "Operation in progress",
                "A filesystem operation is currently running.\n"
                "Interrupting it can leave state.json dirty (recoverable on next launch).\n\n"
                "Close anyway?",
                parent=self,
            )
            if not proceed:
                return
        else:
            try:
                state = load_state(self._paths.state_path)
                if not state.is_clean:
                    proceed = messagebox.askyesno(
                        "Mod still active / dirty state",
                        f"State is currently '{state.status}' (mod: {state.active_mod or 'none'}).\n"
                        "Your game folder is NOT in vanilla state yet.\n\n"
                        "Close anyway?",
                        parent=self,
                    )
                    if not proceed:
                        return
            except CorruptStateError:
                pass

        self.destroy()
