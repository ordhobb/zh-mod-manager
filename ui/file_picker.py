"""Modal 'Choose files' dialog: top-level selection, nested .big toggles, lock folders,
'Make as .big' batch tool, and 'Disable original files' game-root browser.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from tkinter import messagebox
from typing import Any, Optional

import customtkinter as ctk

from core.make_big import compute_big_target_name
from core.scanner import build_game_root_tree, build_mod_tree
from ui.tooltip import ToolTip


class FilePickerDialog(ctk.CTkToplevel):
    """Per-mod file configuration dialog."""

    def __init__(
        self,
        master: ctk.CTkBaseClass,
        mod_name: str,
        mod_dir: Path,
        game_root: Path,
        selected_entries: list[str],
        on_save: Callable[[list[str], list[str], list[str], list[str], list[str]], None],
        *,
        is_mod_active: bool = False,
        app_managed_hidden_rels: Optional[set[str]] = None,
        selected_nested_bigs: Optional[list[str]] = None,
        locked_folders: Optional[list[str]] = None,
        disable_original: Optional[list[str]] = None,
        has_make_big_undo: bool = False,
        on_toggle_lock: Optional[Callable[[str], bool]] = None,
        on_make_big: Optional[Callable[[list[str]], tuple[bool, set[str], bool]]] = None,
        on_undo_make_big: Optional[Callable[[], tuple[bool, set[str], bool]]] = None,
    ) -> None:
        super().__init__(master)
        self.title(f"Choose files — {mod_name}")
        self.geometry("700x620")
        self.minsize(560, 440)
        self.transient(master)
        self.grab_set()

        self._mod_name = mod_name
        self._mod_dir = mod_dir
        self._game_root = game_root
        self._is_mod_active = is_mod_active
        self._on_save = on_save
        self._on_toggle_lock = on_toggle_lock
        self._on_make_big = on_make_big
        self._on_undo_make_big = on_undo_make_big
        self._managed_rels: set[str] = set(app_managed_hidden_rels or set())
        self._locked_set: set[str] = set(locked_folders or [])
        self._has_undo = has_make_big_undo

        self._selected_top_set: set[str] = set(selected_entries)
        self._selected_nested_set: Optional[set[str]] = (
            set(selected_nested_bigs) if selected_nested_bigs is not None else None
        )
        self._disable_orig_set: set[str] = set(disable_original or [])

        self._all_top_names: list[str] = []
        self._all_nested_bigs: list[str] = []
        self._check_vars: dict[str, ctk.BooleanVar] = {}
        self._nested_vars: dict[str, ctk.BooleanVar] = {}
        self._make_big_vars: dict[str, ctk.BooleanVar] = {}
        self._disable_orig_vars: dict[str, ctk.BooleanVar] = {}
        self._lock_buttons: dict[str, ctk.CTkButton] = {}
        self._expanded: set[str] = set()
        self._child_containers: dict[str, ctk.CTkFrame] = {}
        self._toggle_buttons: dict[str, ctk.CTkButton] = {}

        self._orig_expanded: set[str] = set()
        self._orig_child_containers: dict[str, ctk.CTkFrame] = {}
        self._orig_toggle_buttons: dict[str, ctk.CTkButton] = {}

        self._make_big_mode_var = ctk.BooleanVar(value=False)

        self._tabs = ctk.CTkTabview(self)
        self._tabs.pack(fill="both", expand=True, padx=12, pady=(8, 6))
        self._tab_mod = self._tabs.add("Mod files")
        self._tab_orig = self._tabs.add("Disable original files")

        self._build_mod_tab()
        self._build_disable_orig_tab()

        # Footer buttons.
        footer = ctk.CTkFrame(self, fg_color="transparent")
        footer.pack(fill="x", padx=12, pady=(0, 12))

        ctk.CTkButton(
            footer,
            text="Cancel",
            width=90,
            fg_color="#374151",
            hover_color="#4b5563",
            command=self.destroy,
        ).pack(side="right", padx=(6, 0))
        ctk.CTkButton(
            footer,
            text="Save selection",
            width=125,
            command=self._save_and_close,
        ).pack(side="right", padx=6)

        self._rebuild_mod_tree()

    def _build_mod_tab(self) -> None:
        header = ctk.CTkLabel(
            self._tab_mod,
            text=(
                "Check top-level entries to swap on Play. Top-level folders have a padlock (🔒) "
                "to protect them from Prepare / Re-sync (works anytime, even while active).\n"
                "Toggle 'Make as .big mode' to select any files at any depth to rename to '.big'."
            ),
            justify="left",
            anchor="w",
            font=ctk.CTkFont(size=12),
        )
        header.pack(fill="x", padx=6, pady=(4, 6))

        controls = ctk.CTkFrame(self._tab_mod)
        controls.pack(fill="x", padx=6, pady=(0, 6))

        ctk.CTkButton(controls, text="Select all", width=86, command=self._select_all).pack(
            side="left", padx=(6, 4), pady=6
        )
        ctk.CTkButton(controls, text="Reset", width=70, command=self._reset).pack(
            side="left", padx=4, pady=6
        )

        # Make as .big controls (visually separated on the right).
        self._btn_undo_big = ctk.CTkButton(
            controls,
            text="Undo",
            width=64,
            fg_color="#374151",
            hover_color="#4b5563",
            command=self._handle_undo_make_big,
        )
        self._btn_undo_big.pack(side="right", padx=(4, 6), pady=6)
        self._undo_tip = ToolTip(self._btn_undo_big, "")

        self._btn_make_big = ctk.CTkButton(
            controls,
            text="Make as .big",
            width=105,
            fg_color="#7c3aed",
            hover_color="#6d28d9",
            command=self._handle_make_big,
        )
        self._btn_make_big.pack(side="right", padx=4, pady=6)
        self._make_big_tip = ToolTip(self._btn_make_big, "")

        self._switch_make_big = ctk.CTkSwitch(
            controls,
            text="Make as .big mode",
            variable=self._make_big_mode_var,
            command=self._on_make_big_mode_toggled,
        )
        self._switch_make_big.pack(side="right", padx=(8, 8), pady=6)
        self._switch_tip = ToolTip(self._switch_make_big, "")

        self._update_make_big_buttons()

        self._scroll = ctk.CTkScrollableFrame(self._tab_mod)
        self._scroll.pack(fill="both", expand=True, padx=6, pady=(0, 6))

    def _update_make_big_buttons(self) -> None:
        if self._is_mod_active:
            self._switch_make_big.configure(state="disabled")
            self._btn_make_big.configure(state="disabled")
            self._btn_undo_big.configure(state="disabled")
            self._switch_tip.set_text("Deactivate the mod first")
            self._make_big_tip.set_text("Deactivate the mod first")
            self._undo_tip.set_text("Deactivate the mod first")
        else:
            self._switch_make_big.configure(state="normal")
            self._btn_make_big.configure(state="normal")
            self._switch_tip.set_text("")
            self._make_big_tip.set_text("Rename ticked files to lowercase '.big'")
            if self._has_undo:
                self._btn_undo_big.configure(state="normal")
                self._undo_tip.set_text("Undo the last 'Make as .big' batch")
            else:
                self._btn_undo_big.configure(state="disabled")
                self._undo_tip.set_text("No undo batch available")

    def _on_make_big_mode_toggled(self) -> None:
        # Preserve current selection checkboxes before rebuilding in the other mode.
        self._snapshot_selection_vars()
        self._rebuild_mod_tree()

    def _snapshot_selection_vars(self) -> None:
        if self._check_vars:
            self._selected_top_set = {
                name for name, var in self._check_vars.items() if var.get()
            }
        if self._nested_vars:
            self._selected_nested_set = {
                rel for rel, var in self._nested_vars.items() if var.get()
            }

    def _rebuild_mod_tree(self) -> None:
        for child in self._scroll.winfo_children():
            child.destroy()

        self._check_vars.clear()
        self._nested_vars.clear()
        self._make_big_vars.clear()
        self._lock_buttons.clear()
        self._child_containers.clear()
        self._toggle_buttons.clear()
        self._expanded.clear()

        tree_data = build_mod_tree(
            self._mod_dir,
            app_managed_hidden_rels=self._managed_rels,
        )
        self._all_top_names = [
            node["logical_name"] for node in tree_data if not node["is_user_off"]
        ]
        self._all_nested_bigs = []
        for node in tree_data:
            for nb in node.get("nested_bigs", []):
                self._all_nested_bigs.append(nb["rel_path"])

        if self._selected_nested_set is None:
            self._selected_nested_set = set(self._all_nested_bigs)

        if not tree_data:
            ctk.CTkLabel(
                self._scroll,
                text="This mod folder has no swappable entries (empty or only .modmgr_ metadata).",
                text_color="#9ca3af",
            ).pack(pady=32)
            return

        make_big_mode = bool(self._make_big_mode_var.get()) and not self._is_mod_active
        for node in tree_data:
            self._render_top_node(node, make_big_mode=make_big_mode)

    def _render_top_node(self, node: dict[str, Any], make_big_mode: bool) -> None:
        name = node["name"]
        logical_name = node["logical_name"]
        is_dir = node["is_dir"]
        is_symlink = node["is_symlink"]
        is_user_off = node["is_user_off"]
        nested_bigs: list[dict[str, Any]] = node.get("nested_bigs", [])

        wrapper = ctk.CTkFrame(self._scroll, fg_color="transparent")
        wrapper.pack(fill="x", pady=2)

        row = ctk.CTkFrame(wrapper)
        row.pack(fill="x")

        if is_dir and node["children"]:
            toggle_btn = ctk.CTkButton(
                row,
                text="▾" if make_big_mode else "▸",
                width=26,
                height=26,
                fg_color="transparent",
                hover_color="#374151",
                command=lambda n=name, nd=node, mb=make_big_mode: self._toggle_expand(n, nd, mb),
            )
            toggle_btn.pack(side="left", padx=(4, 0), pady=4)
            self._toggle_buttons[name] = toggle_btn
        else:
            ctk.CTkLabel(row, text="", width=30).pack(side="left")

        if is_user_off:
            ctk.CTkLabel(
                row,
                text=f"{name} (user .OFF — untouched)",
                text_color="#9ca3af",
                font=ctk.CTkFont(size=12),
                anchor="w",
            ).pack(side="left", padx=(6, 8), pady=6)
        elif make_big_mode and not is_dir and not is_symlink:
            # In 'Make as .big' mode, top-level files show a purple conversion checkbox.
            mb_var = ctk.BooleanVar(value=False)
            self._make_big_vars[name] = mb_var
            target_preview = compute_big_target_name(name)
            label_text = (
                f"{name}  →  {target_preview}"
                if target_preview is not None
                else f"{name}  (already .big)"
            )
            ctk.CTkCheckBox(
                row,
                text=label_text,
                variable=mb_var,
                fg_color="#7c3aed",
                hover_color="#6d28d9",
                font=ctk.CTkFont(size=12),
            ).pack(side="left", padx=(4, 8), pady=6)
        else:
            suffix = " (symlink)" if is_symlink else ("/" if is_dir else "")
            var = ctk.BooleanVar(value=(logical_name in self._selected_top_set))
            self._check_vars[logical_name] = var
            ctk.CTkCheckBox(
                row,
                text=f"{logical_name}{suffix}",
                variable=var,
                font=ctk.CTkFont(size=13, weight="bold" if is_dir else "normal"),
            ).pack(side="left", padx=(4, 8), pady=6)

        # Padlock toggle on TOP-LEVEL folders ONLY (always enabled, even while mod is active).
        if is_dir and not is_symlink and not is_user_off:
            is_locked = name in self._locked_set
            lock_btn = ctk.CTkButton(
                row,
                text="🔒 Locked" if is_locked else "🔓 Lock",
                width=88,
                height=26,
                fg_color="#b45309" if is_locked else "#374151",
                hover_color="#92400e" if is_locked else "#4b5563",
                font=ctk.CTkFont(size=11),
                command=lambda n=name: self._toggle_lock(n),
            )
            lock_btn.pack(side="right", padx=(4, 8), pady=4)
            ToolTip(lock_btn, "Protect this top-level folder from Prepare / Re-sync")
            self._lock_buttons[name] = lock_btn

        # Nested .big toggles (shown ONLY when this folder contains app-managed .big files).
        if nested_bigs and not make_big_mode:
            nb_frame = ctk.CTkFrame(wrapper, fg_color="#1f2937")
            nb_frame.pack(fill="x", padx=(34, 6), pady=(2, 2))
            ctk.CTkLabel(
                nb_frame,
                text="Nested .big files (unticked stay .OFF inside the folder):",
                anchor="w",
                text_color="#93c5fd",
                font=ctk.CTkFont(size=11, weight="bold"),
            ).pack(fill="x", padx=8, pady=(5, 2))
            sel_nested = self._selected_nested_set or set()
            for nb in nested_bigs:
                rel_key = nb["rel_path"]
                nb_var = ctk.BooleanVar(value=(rel_key in sel_nested))
                self._nested_vars[rel_key] = nb_var
                ctk.CTkCheckBox(
                    nb_frame,
                    text=nb["display_rel"],
                    variable=nb_var,
                    font=ctk.CTkFont(size=12),
                ).pack(anchor="w", padx=12, pady=2)
            ctk.CTkLabel(nb_frame, text="", height=4).pack()

        if is_dir and node["children"]:
            child_frame = ctk.CTkFrame(wrapper, fg_color="transparent")
            self._child_containers[name] = child_frame
            if make_big_mode:
                # Auto-expand folders in Make as .big mode so nested files are easy to tick.
                self._expanded.add(name)
                self._populate_children(child_frame, node["children"], rel_prefix=name, make_big_mode=True, depth=1)
                child_frame.pack(fill="x", padx=(34, 4), pady=(2, 4))

    def _toggle_lock(self, folder_name: str) -> None:
        if self._on_toggle_lock is None:
            return
        new_locked = self._on_toggle_lock(folder_name)
        if new_locked:
            self._locked_set.add(folder_name)
        else:
            self._locked_set.discard(folder_name)
        btn = self._lock_buttons.get(folder_name)
        if btn is not None:
            btn.configure(
                text="🔒 Locked" if new_locked else "🔓 Lock",
                fg_color="#b45309" if new_locked else "#374151",
                hover_color="#92400e" if new_locked else "#4b5563",
            )

    def _toggle_expand(self, top_name: str, node: dict[str, Any], make_big_mode: bool) -> None:
        container = self._child_containers[top_name]
        btn = self._toggle_buttons[top_name]
        if top_name in self._expanded:
            self._expanded.remove(top_name)
            btn.configure(text="▸")
            container.pack_forget()
        else:
            self._expanded.add(top_name)
            btn.configure(text="▾")
            if not container.winfo_children():
                self._populate_children(
                    container,
                    node["children"],
                    rel_prefix=top_name,
                    make_big_mode=make_big_mode,
                    depth=1,
                )
            container.pack(fill="x", padx=(34, 4), pady=(2, 4))

    def _populate_children(
        self,
        parent: ctk.CTkFrame,
        children: list[dict[str, Any]],
        *,
        rel_prefix: str,
        make_big_mode: bool,
        depth: int,
    ) -> None:
        max_items = 250
        for item in children[:max_items]:
            indent = "  " * (depth - 1)
            full_rel = f"{rel_prefix}/{item['name']}"
            if make_big_mode and not item["is_dir"] and not item["is_symlink"]:
                mb_var = ctk.BooleanVar(value=False)
                self._make_big_vars[full_rel] = mb_var
                target_preview = compute_big_target_name(item["name"])
                label_text = (
                    f"{indent}{item['name']}  →  {target_preview}"
                    if target_preview is not None
                    else f"{indent}{item['name']}  (already .big)"
                )
                ctk.CTkCheckBox(
                    parent,
                    text=label_text,
                    variable=mb_var,
                    fg_color="#7c3aed",
                    hover_color="#6d28d9",
                    font=ctk.CTkFont(size=12),
                ).pack(anchor="w", pady=1)
            else:
                icon = "📁" if item["is_dir"] else ("🔗" if item["is_symlink"] else "📄")
                suffix = "/" if item["is_dir"] else (" (symlink)" if item["is_symlink"] else "")
                ctk.CTkLabel(
                    parent,
                    text=f"{indent}{icon} {item['name']}{suffix}",
                    anchor="w",
                    text_color="#9ca3af",
                    font=ctk.CTkFont(size=12),
                ).pack(fill="x", pady=1)

            if item["is_dir"] and item["children"] and depth < 5:
                self._populate_children(
                    parent,
                    item["children"],
                    rel_prefix=full_rel,
                    make_big_mode=make_big_mode,
                    depth=depth + 1,
                )

        if len(children) > max_items:
            ctk.CTkLabel(
                parent,
                text=f"  … and {len(children) - max_items} more item(s)",
                anchor="w",
                text_color="#6b7280",
                font=ctk.CTkFont(size=11),
            ).pack(fill="x", pady=1)

    def _handle_make_big(self) -> None:
        if self._on_make_big is None:
            return
        if not self._make_big_mode_var.get():
            self._make_big_mode_var.set(True)
            self._on_make_big_mode_toggled()
            messagebox.showinfo(
                "Make as .big",
                "Switched to 'Make as .big mode'. Tick the files you want to rename, "
                "then click 'Make as .big' again.",
                parent=self,
            )
            return

        selected_rels = [rel for rel, var in self._make_big_vars.items() if var.get()]
        if not selected_rels:
            messagebox.showinfo("Make as .big", "No files are ticked.", parent=self)
            return

        ok, new_managed, has_undo = self._on_make_big(selected_rels)
        if ok:
            self._managed_rels = new_managed
            self._has_undo = has_undo
            self._make_big_mode_var.set(False)
            self._update_make_big_buttons()
            self._rebuild_mod_tree()

    def _handle_undo_make_big(self) -> None:
        if self._on_undo_make_big is None:
            return
        ok, new_managed, has_undo = self._on_undo_make_big()
        if ok:
            self._managed_rels = new_managed
            self._has_undo = has_undo
            self._update_make_big_buttons()
            self._rebuild_mod_tree()

    # --- Disable original files tab (Feature 2) ---

    def _build_disable_orig_tab(self) -> None:
        ctk.CTkLabel(
            self._tab_orig,
            text=(
                "Tick original game files or folders to temporarily rename with '.OFF' while "
                "this mod is active (never deleted).\n"
                "Mods/, the manager executable, .OFF items, and .modmgr_* are excluded. "
                "Entries inside a swapped folder are skipped with a warning."
            ),
            justify="left",
            anchor="w",
            font=ctk.CTkFont(size=12),
        ).pack(fill="x", padx=6, pady=(4, 6))

        self._orig_scroll = ctk.CTkScrollableFrame(self._tab_orig)
        self._orig_scroll.pack(fill="both", expand=True, padx=6, pady=(0, 6))

        game_tree = build_game_root_tree(self._game_root)
        if not game_tree:
            ctk.CTkLabel(
                self._orig_scroll,
                text="No eligible original game files found.",
                text_color="#9ca3af",
            ).pack(pady=32)
            return

        for node in game_tree:
            self._render_orig_node(self._orig_scroll, node, depth=0)

    def _render_orig_node(
        self,
        parent: ctk.CTkFrame,
        node: dict[str, Any],
        depth: int,
    ) -> None:
        rel_path = node["rel_path"]
        is_dir = node["is_dir"]
        children = node["children"]

        wrapper = ctk.CTkFrame(parent, fg_color="transparent")
        wrapper.pack(fill="x", pady=1)

        row = ctk.CTkFrame(wrapper)
        row.pack(fill="x")

        if is_dir and children and depth < 4:
            btn = ctk.CTkButton(
                row,
                text="▸",
                width=24,
                height=24,
                fg_color="transparent",
                hover_color="#374151",
                command=lambda r=rel_path, ch=children, d=depth: self._toggle_orig_expand(r, ch, d),
            )
            btn.pack(side="left", padx=(4, 0), pady=2)
            self._orig_toggle_buttons[rel_path] = btn
        else:
            ctk.CTkLabel(row, text="", width=28).pack(side="left")

        suffix = "/" if is_dir else ""
        var = ctk.BooleanVar(value=(rel_path in self._disable_orig_set))
        self._disable_orig_vars[rel_path] = var
        ctk.CTkCheckBox(
            row,
            text=f"{node['name']}{suffix}",
            variable=var,
            font=ctk.CTkFont(size=12, weight="bold" if is_dir else "normal"),
        ).pack(side="left", padx=(4, 8), pady=4)

        if is_dir and children and depth < 4:
            child_frame = ctk.CTkFrame(wrapper, fg_color="transparent")
            self._orig_child_containers[rel_path] = child_frame

    def _toggle_orig_expand(
        self,
        rel_path: str,
        children: list[dict[str, Any]],
        depth: int,
    ) -> None:
        container = self._orig_child_containers[rel_path]
        btn = self._orig_toggle_buttons[rel_path]
        if rel_path in self._orig_expanded:
            self._orig_expanded.remove(rel_path)
            btn.configure(text="▸")
            container.pack_forget()
        else:
            self._orig_expanded.add(rel_path)
            btn.configure(text="▾")
            if not container.winfo_children():
                for child in children[:250]:
                    self._render_orig_node(container, child, depth + 1)
                if len(children) > 250:
                    ctk.CTkLabel(
                        container,
                        text=f"  … and {len(children) - 250} more item(s)",
                        anchor="w",
                        text_color="#6b7280",
                        font=ctk.CTkFont(size=11),
                    ).pack(fill="x", pady=1)
            container.pack(fill="x", padx=(28, 4), pady=(1, 2))

    # --- Actions ---

    def _select_all(self) -> None:
        if self._make_big_mode_var.get() and not self._is_mod_active:
            for var in self._make_big_vars.values():
                var.set(True)
        else:
            for var in self._check_vars.values():
                var.set(True)
            for var in self._nested_vars.values():
                var.set(True)

    def _reset(self) -> None:
        if self._make_big_mode_var.get() and not self._is_mod_active:
            for var in self._make_big_vars.values():
                var.set(False)
        else:
            self._select_all()

    def _save_and_close(self) -> None:
        self._snapshot_selection_vars()
        selected_top = [n for n in self._all_top_names if n in self._selected_top_set]
        sel_nested_set = (
            self._selected_nested_set
            if self._selected_nested_set is not None
            else set(self._all_nested_bigs)
        )
        selected_nested = [r for r in self._all_nested_bigs if r in sel_nested_set]

        # Start from previous disable_original list so un-expanded ticked entries aren't dropped!
        updated_disable = set(self._disable_orig_set)
        for rel_path, var in self._disable_orig_vars.items():
            if var.get():
                updated_disable.add(rel_path)
            else:
                updated_disable.discard(rel_path)

        self._on_save(
            selected_top,
            self._all_top_names,
            selected_nested,
            self._all_nested_bigs,
            sorted(updated_disable),
        )
        self.destroy()
