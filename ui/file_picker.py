"""Modal dialog to choose top-level mod entries and nested .big toggles."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any, Optional

import customtkinter as ctk

from core.scanner import build_mod_tree


class FilePickerDialog(ctk.CTkToplevel):
    """Tree view with checkboxes on top-level entries AND nested .big files only.

    Other files inside folders remain read-only because folders are always swapped whole.
    An unticked nested .big stays '.OFF' inside the folder after swapping.
    """

    def __init__(
        self,
        master: ctk.CTkBaseClass,
        mod_name: str,
        mod_dir: Path,
        selected_entries: list[str],
        on_save: Callable[[list[str], list[str], list[str], list[str]], None],
        *,
        app_managed_hidden_rels: Optional[set[str]] = None,
        selected_nested_bigs: Optional[list[str]] = None,
    ) -> None:
        super().__init__(master)
        self.title(f"Choose files — {mod_name}")
        self.geometry("600x540")
        self.minsize(460, 380)
        self.transient(master)
        self.grab_set()

        self._on_save = on_save
        self._tree_data = build_mod_tree(
            mod_dir,
            app_managed_hidden_rels=app_managed_hidden_rels,
        )
        self._all_top_names = [
            node["logical_name"] for node in self._tree_data if not node["is_user_off"]
        ]
        self._all_nested_bigs: list[str] = []
        for node in self._tree_data:
            for nb in node.get("nested_bigs", []):
                self._all_nested_bigs.append(nb["rel_path"])

        selected_set = set(selected_entries)
        selected_nested_set = (
            set(selected_nested_bigs)
            if selected_nested_bigs is not None
            else set(self._all_nested_bigs)
        )

        self._check_vars: dict[str, ctk.BooleanVar] = {}
        self._nested_vars: dict[str, ctk.BooleanVar] = {}
        self._expanded: set[str] = set()
        self._child_containers: dict[str, ctk.CTkFrame] = {}
        self._toggle_buttons: dict[str, ctk.CTkButton] = {}

        header = ctk.CTkLabel(
            self,
            text=(
                "Check which top-level entries to swap when playing this mod.\n"
                "Folders swap whole, so inner files are read-only — except nested .big files,\n"
                "which can be toggled individually (unticked .big files stay '.OFF')."
            ),
            justify="left",
            anchor="w",
            font=ctk.CTkFont(size=12),
        )
        header.pack(fill="x", padx=14, pady=(12, 8))

        controls = ctk.CTkFrame(self, fg_color="transparent")
        controls.pack(fill="x", padx=14, pady=(0, 6))

        ctk.CTkButton(controls, text="Select all", width=95, command=self._select_all).pack(
            side="left", padx=(0, 6)
        )
        ctk.CTkButton(controls, text="Reset", width=85, command=self._reset).pack(
            side="left", padx=6
        )

        self._scroll = ctk.CTkScrollableFrame(self)
        self._scroll.pack(fill="both", expand=True, padx=14, pady=(0, 10))

        if not self._tree_data:
            ctk.CTkLabel(
                self._scroll,
                text="This mod folder has no swappable entries (empty or only .modmgr_ metadata).",
                text_color="#9ca3af",
            ).pack(pady=32)
        else:
            for node in self._tree_data:
                self._render_top_node(
                    node,
                    checked=(node["logical_name"] in selected_set),
                    selected_nested_set=selected_nested_set,
                )

        footer = ctk.CTkFrame(self, fg_color="transparent")
        footer.pack(fill="x", padx=14, pady=(0, 12))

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
            width=120,
            command=self._save_and_close,
        ).pack(side="right", padx=6)

    def _render_top_node(
        self,
        node: dict[str, Any],
        checked: bool,
        selected_nested_set: set[str],
    ) -> None:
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
                text="▸",
                width=26,
                height=26,
                fg_color="transparent",
                hover_color="#374151",
                command=lambda n=name, nd=node: self._toggle_expand(n, nd),
            )
            toggle_btn.pack(side="left", padx=(4, 0), pady=4)
            self._toggle_buttons[name] = toggle_btn
        else:
            spacer = ctk.CTkLabel(row, text="", width=30)
            spacer.pack(side="left")

        if is_user_off:
            suffix = " (user .OFF — untouched)"
            lbl = ctk.CTkLabel(
                row,
                text=f"{name}{suffix}",
                text_color="#9ca3af",
                font=ctk.CTkFont(size=12),
                anchor="w",
            )
            lbl.pack(side="left", padx=(6, 8), pady=6)
        else:
            suffix = " (symlink)" if is_symlink else ("/" if is_dir else "")
            var = ctk.BooleanVar(value=checked)
            self._check_vars[logical_name] = var

            chk = ctk.CTkCheckBox(
                row,
                text=f"{logical_name}{suffix}",
                variable=var,
                font=ctk.CTkFont(size=13, weight="bold" if is_dir else "normal"),
            )
            chk.pack(side="left", padx=(4, 8), pady=6)

        # Show nested .big toggle section ONLY when this folder actually contains .big files.
        if nested_bigs:
            nb_frame = ctk.CTkFrame(wrapper, fg_color="#1f2937")
            nb_frame.pack(fill="x", padx=(34, 6), pady=(2, 2))
            ctk.CTkLabel(
                nb_frame,
                text="Nested .big files (unticked stay .OFF inside the folder):",
                anchor="w",
                text_color="#93c5fd",
                font=ctk.CTkFont(size=11, weight="bold"),
            ).pack(fill="x", padx=8, pady=(5, 2))
            for nb in nested_bigs:
                rel_key = nb["rel_path"]
                nb_var = ctk.BooleanVar(value=(rel_key in selected_nested_set))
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

    def _toggle_expand(self, top_name: str, node: dict[str, Any]) -> None:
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
                self._populate_readonly_children(container, node["children"], depth=1)
            container.pack(fill="x", padx=(34, 4), pady=(2, 4))

    def _populate_readonly_children(
        self,
        parent: ctk.CTkFrame,
        children: list[dict[str, Any]],
        depth: int,
    ) -> None:
        max_items = 250
        for item in children[:max_items]:
            indent = "  " * (depth - 1)
            icon = "📁" if item["is_dir"] else ("🔗" if item["is_symlink"] else "📄")
            suffix = "/" if item["is_dir"] else (" (symlink)" if item["is_symlink"] else "")
            lbl = ctk.CTkLabel(
                parent,
                text=f"{indent}{icon} {item['name']}{suffix}",
                anchor="w",
                text_color="#9ca3af",
                font=ctk.CTkFont(size=12),
            )
            lbl.pack(fill="x", pady=1)
            if item["is_dir"] and item["children"] and depth < 5:
                self._populate_readonly_children(parent, item["children"], depth + 1)

        if len(children) > max_items:
            ctk.CTkLabel(
                parent,
                text=f"  … and {len(children) - max_items} more item(s)",
                anchor="w",
                text_color="#6b7280",
                font=ctk.CTkFont(size=11),
            ).pack(fill="x", pady=1)

    def _select_all(self) -> None:
        for var in self._check_vars.values():
            var.set(True)
        for var in self._nested_vars.values():
            var.set(True)

    def _reset(self) -> None:
        self._select_all()

    def _save_and_close(self) -> None:
        selected_top = [name for name in self._all_top_names if self._check_vars[name].get()]
        selected_nested = [
            rel for rel in self._all_nested_bigs if self._nested_vars[rel].get()
        ]
        self._on_save(
            selected_top,
            self._all_top_names,
            selected_nested,
            self._all_nested_bigs,
        )
        self.destroy()
