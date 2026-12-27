# -*- coding: utf-8 -*-
"""① 浏览与选择视图：磁盘、目录树、勾选、映射预览与策略。"""

from __future__ import annotations

import os
import tkinter as tk
from tkinter import ttk
from typing import Any, Optional

from .. import i18n, theme
from ..utils import fmt_size, norm_path, rel_of
from .tree import EntryTree


class BrowseView:
    def __init__(self, parent: tk.Widget, app: Any) -> None:
        self.app = app
        self._labels: list[tuple[tk.Widget, str]] = []
        self._buttons: list[tuple[ttk.Button, str]] = []
        self._target_hint_key = "target_hint_cross_disk"
        self.scroll = theme.ScrollFrame(parent)
        self.scroll.pack(fill="both", expand=True)
        body = self.scroll.body
        self._build_top(body)
        self._build_tree(body)
        self._build_selected(body)
        self._build_plan(body)
        self.refresh_texts()

    def _label(self, parent: tk.Widget, key: str, style: str = "TLabel",
               **kw: Any) -> tk.Widget:
        widget_kw = {k: kw.pop(k) for k in ("font", "justify", "wraplength", "width")
                     if k in kw}
        widget = ttk.Label(parent, style=style, **widget_kw)
        self._labels.append((widget, key))
        widget.pack(**kw)
        return widget

    def _button(self, parent: tk.Widget, key: str, command: Any,
                primary: bool = False, width: int = 0, **kw: Any) -> ttk.Button:
        btn = theme.button(parent, "", command, primary=primary, width=width)
        self._buttons.append((btn, key))
        btn.pack(**kw)
        return btn

    def _build_top(self, body: tk.Widget) -> None:
        card = theme.card(body)
        r1 = ttk.Frame(card, style="Card.TFrame")
        r1.pack(fill="x")
        self._label(r1, "browse_root", font=theme.fnt(10, True), side="left")
        self.entry_root = ttk.Entry(r1, textvariable=self.app.var_root)
        self.entry_root.pack(side="left", fill="x", expand=True, padx=(8, 6))
        self.btn_browse_root = self._button(
            r1, "browse_folder", self.app.browse_root, width=13,
            side="left", padx=(0, 6))
        self.btn_scan = self._button(
            r1, "scan_root", self.app.start_scan_root, primary=True,
            width=13, side="left")

        r2 = ttk.Frame(card, style="Card.TFrame")
        r2.pack(fill="x", pady=(7, 0))
        self._label(r2, "disk_select", font=theme.fnt(10, True), side="left")
        self.combo_disk = ttk.Combobox(r2, textvariable=self.app.var_disk,
                                       state="readonly", width=38)
        self.combo_disk.pack(side="left", padx=(8, 6))
        self.combo_disk.bind("<<ComboboxSelected>>",
                             lambda _e: self.app.on_disk_selected())
        self.btn_refresh_disks = self._button(
            r2, "refresh_disks", self.app.refresh_disks, width=14,
            side="left", padx=(0, 10))
        self.lbl_scan = self._label(card, "scan_summary_init", style="Muted.TLabel",
                                    anchor="w", pady=(6, 0))
        self.lbl_hint = ttk.Label(card, style="Muted.TLabel", justify="left",
                                  wraplength=theme.WRAP_WIDTH)
        self.lbl_hint.pack(anchor="w", pady=(3, 0))

    def _build_tree(self, body: tk.Widget) -> None:
        card = theme.card(body)
        bar = ttk.Frame(card, style="Card.TFrame")
        bar.pack(fill="x")
        self._label(bar, "tree_title", font=theme.fnt(10, True), side="left")
        self.btn_sort = self._button(bar, "sort_fmt", self._toggle_sort,
                                     side="right", padx=(5, 0))
        self.btn_clear = self._button(bar, "clear_checks", self._clear_checks,
                                      side="right", padx=(5, 0))
        self.btn_select_all = self._button(bar, "select_all", self._select_all,
                                           side="right", padx=(5, 0))
        self.tree = EntryTree(card, self.app)
        self.tree.sort_button = self.btn_sort

    def _build_selected(self, body: tk.Widget) -> None:
        card = theme.card(body)
        bar = ttk.Frame(card, style="Card.TFrame")
        bar.pack(fill="x")
        self._label(bar, "selected_title", font=theme.fnt(10, True), side="left")
        self.lbl_sel = self._label(bar, "sel_summary_init", style="Muted.TLabel",
                                   side="right")
        frame = ttk.Frame(card, style="Card.TFrame")
        frame.pack(fill="x", pady=(6, 0))
        self.sel_tree = ttk.Treeview(frame, columns=("relative", "size", "mapping"),
                                     show="headings", height=3)
        self.sel_tree.column("relative", width=165, anchor="w")
        self.sel_tree.column("size", width=95, anchor="e")
        self.sel_tree.column("mapping", width=590, anchor="w", stretch=True)
        self.sel_tree.pack(side="left", fill="both", expand=True)
        scroll = ttk.Scrollbar(frame, orient="vertical", command=self.sel_tree.yview)
        self.sel_tree.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        theme.bind_mousewheel(self.sel_tree)

    def _build_plan(self, body: tk.Widget) -> None:
        card = theme.card(body)
        r1 = ttk.Frame(card, style="Card.TFrame")
        r1.pack(fill="x")
        self._label(r1, "target_label", font=theme.fnt(10, True), side="left")
        self.entry_target = ttk.Entry(r1, textvariable=self.app.var_target)
        self.entry_target.pack(side="left", fill="x", expand=True, padx=(8, 6))
        self.btn_browse_target = self._button(
            r1, "browse_target", self.app.browse_target, width=8,
            side="left", padx=(0, 8))
        self.lbl_free = self._label(r1, "target_free_init", style="Muted.TLabel",
                                    side="left")

        r2 = ttk.Frame(card, style="Card.TFrame")
        r2.pack(fill="x", pady=(7, 0))
        self._label(r2, "strategy_label", font=theme.fnt(10, True),
                    side="left", anchor="n", pady=2)
        right = ttk.Frame(r2, style="Card.TFrame")
        right.pack(side="left", fill="x", expand=True, padx=(8, 0))
        self.radio_rewrite = ttk.Radiobutton(
            right, variable=self.app.var_strategy, value=self.app.STRATEGY_REWRITE,
            command=self.on_strategy_changed)
        self.radio_rewrite.pack(anchor="w")
        self.chk_junction = ttk.Checkbutton(right, variable=self.app.var_junction_fallback)
        self.chk_junction.pack(anchor="w", padx=(22, 0))
        self.radio_shortcut = ttk.Radiobutton(
            right, variable=self.app.var_strategy, value=self.app.STRATEGY_JUNCTION,
            command=self.on_strategy_changed)
        self.radio_shortcut.pack(anchor="w", pady=(2, 0))

        r3 = ttk.Frame(card, style="Card.TFrame")
        r3.pack(fill="x", pady=(8, 0))
        self._label(r3, "safety_tip", style="Muted.TLabel", side="left",
                    justify="left", wraplength=theme.WRAP_WIDTH)
        self.btn_preflight = self._button(
            r3, "preflight", self.app.start_preflight, width=10,
            side="right", padx=(6, 0))
        self.btn_scan_deps = self._button(
            r3, "scan_deps", self.app.start_scan_deps, width=12,
            side="right", padx=(6, 0))
        self.btn_migrate = self._button(
            r3, "migrate", self.app.start_migrate, primary=True,
            width=13, side="right")
        self.on_strategy_changed()

    def interactive_widgets(self) -> list[tk.Widget]:
        return [self.entry_root, self.combo_disk, self.btn_browse_root,
                self.btn_scan, self.btn_refresh_disks, self.btn_select_all,
                self.btn_clear, self.btn_sort, self.entry_target,
                self.btn_browse_target, self.radio_rewrite, self.radio_shortcut,
                self.chk_junction, self.btn_preflight, self.btn_scan_deps,
                self.btn_migrate]

    # 委托目录树事件
    def _toggle_sort(self) -> None: self.tree.toggle_sort()
    def _clear_checks(self) -> None: self.tree.clear_checks()
    def _select_all(self) -> None: self.tree.select_current_level()
    def apply_root_entries(self, root: str, entries: list[Any],
                           error: Optional[str], gen: int) -> None:
        self.tree.apply_root_entries(root, entries, error, gen, self.lbl_scan)
        self.refresh_selected_list()

    def apply_children(self, parent: str, entries: list[Any],
                       error: Optional[str], gen: int) -> None:
        self.tree.apply_children(parent, entries, error, gen, self.lbl_scan)

    def update_entry_stats(self, gen: int, iid: str, size: int,
                           count: int, partial: bool,
                           denied: bool = False) -> None:
        self.tree.update_entry_stats(gen, iid, size, count, partial, denied)
        self.refresh_summaries()

    def refresh_summaries(self) -> None:
        self.tree.refresh_summaries(self.lbl_scan)

    # -----------------------------------------------------------------------
    # 目标、磁盘与预览
    # -----------------------------------------------------------------------

    def update_disk_labels(self, disks: list[Any], select_first: bool = False) -> None:
        labels = []
        for disk in disks:
            label = getattr(disk, "label", "") or ""
            suffix = i18n.t("disk_label_suffix", label=label) if label else ""
            labels.append(i18n.t("disk_label_fmt", letter=disk.letter,
                                 free=fmt_size(disk.free), total=fmt_size(disk.total),
                                 label=suffix))
        self.combo_disk["values"] = labels
        if labels and select_first:
            self.combo_disk.current(0)
        elif not labels:
            self.app.var_disk.set("")

    def set_target_hint(self, key: str) -> None:
        """记录提示词条 key，切换语言时同步刷新。"""
        self._target_hint_key = key
        self.lbl_hint.configure(text=i18n.t(key))

    def set_target_free(self, free: Optional[int]) -> None:
        self.lbl_free.configure(
            text=i18n.t("target_free_fmt", free=fmt_size(free))
            if free is not None else i18n.t("target_free_unknown"))

    def refresh_selected_list(self) -> None:
        self.sel_tree.delete(*self.sel_tree.get_children())
        root = self.app.root_path()
        target_root = norm_path(self.app.var_target.get())
        total = 0
        items = self.app._selected_entries()
        partial_any = False
        for entry in items:
            rel = rel_of(entry.path, root) if root else entry.name
            size = int(getattr(entry, "size", 0) or 0)
            total += size
            partial = bool(getattr(entry, "size_partial", False))
            denied = bool(getattr(entry, "access_denied", False))
            partial_any = partial_any or partial
            new_path = (os.path.join(target_root, rel) if target_root
                        else i18n.t("target_placeholder") + os.sep + rel)
            self.sel_tree.insert("", "end", values=(
                rel, fmt_size(size, partial, denied=denied),
                f"{entry.path}  →  {new_path}"))
        self.lbl_sel.configure(text=i18n.t(
            "sel_summary_fmt", count=len(items), total=fmt_size(total),
            partial=i18n.t("sel_partial") if partial_any else ""))
        self.refresh_summaries()

    def on_strategy_changed(self) -> None:
        enabled = (self.app.var_strategy.get() == self.app.STRATEGY_REWRITE
                   and not self.app.busy)
        self.chk_junction.configure(state="normal" if enabled else "disabled")

    def refresh_texts(self) -> None:
        for widget, key in self._labels:
            widget.configure(text=i18n.t(key))
        for btn, key in self._buttons:
            btn.configure(text=i18n.t(key))
        self.radio_rewrite.configure(text=i18n.t("strategy_rewrite"))
        self.radio_shortcut.configure(text=i18n.t("strategy_shortcut"))
        self.chk_junction.configure(text=i18n.t("junction_fallback"))
        self.sel_tree.heading("relative", text=i18n.t("col_relative"))
        self.sel_tree.heading("size", text=i18n.t("col_size"))
        self.sel_tree.heading("mapping", text=i18n.t("col_mapping"))
        self.lbl_hint.configure(text=i18n.t(self._target_hint_key))
        self.update_disk_labels(self.app.disks)
        self.tree.refresh_headings()
        self.tree.refresh_sort_text()
        self.tree.refresh_items_texts()
        self.refresh_selected_list()
        self.on_strategy_changed()
