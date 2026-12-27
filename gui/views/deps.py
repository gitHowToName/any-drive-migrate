# -*- coding: utf-8 -*-
"""② 依赖检测视图：旧路径引用命中列表与额外扫描根目录。"""

from __future__ import annotations

import tkinter as tk
from tkinter import ttk
from typing import Any, Optional

from .. import i18n, theme

_COLUMNS = (
    ("kind", "col_kind", 100, "w", False),
    ("count", "col_count", 72, "center", False),
    ("path", "col_path", 380, "w", True),
    ("snippet", "col_snippet", 350, "w", True),
)


class DepsView:
    def __init__(self, parent: tk.Widget, app: Any) -> None:
        self.app = app
        self._labels: list[tuple[tk.Widget, str]] = []
        self._buttons: list[tuple[ttk.Button, str]] = []
        self._hits: list[Any] = []
        self._error: Optional[str] = None
        self._build(parent)

    def _label(self, parent: tk.Widget, key: str, style: str = "TLabel",
               **kw: Any) -> tk.Widget:
        widget_kw = {k: kw.pop(k) for k in ("font", "justify", "wraplength") if k in kw}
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

    def _build(self, parent: tk.Widget) -> None:
        card = theme.card(parent, expand=True)
        bar = ttk.Frame(card, style="Card.TFrame")
        bar.pack(fill="x")
        self._label(bar, "deps_title", font=theme.fnt(11, True), side="left")
        self.lbl_summary = self._label(
            bar, "deps_summary_init", style="Muted.TLabel", side="right", padx=(0, 10))
        self.btn_rescan = self._button(
            bar, "rescan_deps", self.app.start_scan_deps, primary=True,
            width=12, side="right")

        extra = ttk.Frame(card, style="Card.TFrame")
        extra.pack(fill="x", pady=(8, 0))
        self._label(extra, "deps_extra_label", font=theme.fnt(9), side="left")
        self.entry_extra = ttk.Entry(extra, textvariable=self.app.var_extra_roots)
        self.entry_extra.pack(side="left", fill="x", expand=True, padx=(8, 6))
        self.btn_browse_extra = self._button(
            extra, "browse_extra", self.browse_extra, width=8, side="left")

        frame = ttk.Frame(card, style="Card.TFrame")
        frame.pack(fill="both", expand=True, pady=(8, 0))
        self.dep_tree = ttk.Treeview(frame,
                                     columns=tuple(c[0] for c in _COLUMNS),
                                     show="headings", height=13)
        for key, _k, width, anchor, stretch in _COLUMNS:
            self.dep_tree.column(key, width=width, anchor=anchor, stretch=stretch)
        self.dep_tree.pack(side="left", fill="both", expand=True)
        scroll = ttk.Scrollbar(frame, orient="vertical", command=self.dep_tree.yview)
        self.dep_tree.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        theme.bind_mousewheel(self.dep_tree)

        self._label(card, "deps_strategy_note", style="Muted.TLabel",
                    justify="left", wraplength=theme.WRAP_WIDTH,
                    anchor="w", pady=(8, 0))

    def interactive_widgets(self) -> list[tk.Widget]:
        return [self.btn_rescan, self.entry_extra, self.btn_browse_extra]

    def browse_extra(self) -> None:
        self.app.browse_extra_root(self.entry_extra)

    def set_scanning(self) -> None:
        self.lbl_summary.configure(text=i18n.t("deps_scanning"))
        self.dep_tree.delete(*self.dep_tree.get_children())
        self.dep_tree.insert("", "end", values=(
            "", "", i18n.t("deps_scanning_placeholder"), ""))

    def apply_deps(self, hits: list[Any], error: Optional[str]) -> None:
        self._hits, self._error = list(hits or []), error
        self._render()

    def _render(self) -> None:
        self.dep_tree.delete(*self.dep_tree.get_children())
        if self._error:
            self.lbl_summary.configure(
                text=i18n.t("deps_failed_fmt", error=self._error))
            return
        if not self._hits:
            self.dep_tree.insert("", "end", values=(
                "", "", i18n.t("deps_no_hits"), ""))
            total = 0
            self.lbl_summary.configure(text=i18n.t(
                "deps_summary_fmt", groups=0, total=total))
            return
        for hit in self._hits:
            self.dep_tree.insert("", "end", values=(
                hit.kind, hit.occurrences, hit.path,
                getattr(hit, "snippet", "") or ""))
        total = sum(int(getattr(h, "occurrences", 0) or 0) for h in self._hits)
        self.lbl_summary.configure(text=i18n.t(
            "deps_summary_fmt", groups=len(self._hits), total=total))

    def refresh_texts(self) -> None:
        for widget, key in self._labels:
            widget.configure(text=i18n.t(key))
        for btn, key in self._buttons:
            btn.configure(text=i18n.t(key))
        for key, label_key, _w, _a, _s in _COLUMNS:
            self.dep_tree.heading(key, text=i18n.t(label_key))
        self._render()
