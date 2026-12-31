# -*- coding: utf-8 -*-
"""目录树组件：一层展示、懒加载展开、勾选与排序。"""

from __future__ import annotations

import threading
import tkinter as tk
import zlib
from tkinter import ttk
from typing import Any, Optional

from .. import i18n, theme
from ..utils import core, fmt_size, fmt_time, norm_path

HEADINGS = (
    ("check", "col_check", 68, "center", False),
    ("name", "col_name", 325, "w", True),
    ("type", "col_type", 76, "center", False),
    ("size", "col_size", 105, "e", False),
    ("created", "col_created", 190, "center", False),
    ("modified", "col_modified", 190, "center", False),
    ("file_count", "col_file_count", 76, "e", False),
)


class EntryTree:
    def __init__(self, parent: tk.Widget, app: Any) -> None:
        self.app = app
        self.sort_button: Optional[ttk.Button] = None
        self._child_errors: dict[str, str] = {}
        frame = ttk.Frame(parent, style="Card.TFrame")
        frame.pack(fill="both", pady=(7, 0))
        self.widget = ttk.Treeview(frame, columns=theme.COLUMNS,
                                   show="tree headings", height=8,
                                   selectmode="extended")
        self.widget.column("#0", width=20, stretch=False)
        self.widget.heading("#0", text="")
        for key, _k, width, anchor, stretch in HEADINGS:
            self.widget.column(key, width=width, anchor=anchor, stretch=stretch)
        self.widget.tag_configure("even", background=theme.CARD)
        self.widget.tag_configure("odd", background=theme.ROW_ODD)
        self.widget.tag_configure("pending", foreground=theme.MUTED,
                                  background=theme.ROW_PENDING)
        self.widget.tag_configure("denied", foreground=theme.RED,
                                  background=theme.ROW_DENIED)
        self.widget.tag_configure("partial", foreground="#B45309",
                                  background=theme.ROW_PARTIAL)
        self.widget.pack(side="left", fill="both", expand=True)
        scroll = ttk.Scrollbar(frame, orient="vertical", command=self.widget.yview)
        self.widget.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        theme.bind_mousewheel(self.widget)
        self.widget.bind("<Button-1>", self._on_click)
        self.widget.bind("<<TreeviewOpen>>", self._on_open)
        self.widget.bind("<space>", self._on_key)
        self.widget.bind("<Return>", self._on_key)
        self.refresh_headings()

    def _row_tag(self, entry: Any) -> str:
        if getattr(entry, "stats_pending", False):
            return "pending"
        if getattr(entry, "access_denied", False):
            return "denied"
        if getattr(entry, "size_partial", False):
            return "partial"
        return "even" if zlib.crc32(entry.path.encode("utf-8", "ignore")) % 2 == 0 else "odd"

    def _row_values(self, entry: Any, iid: str) -> tuple[str, ...]:
        checked = i18n.t("checked_mark" if iid in self.app.checked
                         else "unchecked_mark")
        pending = bool(getattr(entry, "stats_pending", False))
        denied = bool(getattr(entry, "access_denied", False))
        partial = bool(getattr(entry, "size_partial", False))
        size_text = (i18n.t("loading") if pending
                     else fmt_size(entry.size, partial, denied=denied))
        if entry.is_dir:
            if pending:
                count_text = i18n.t("loading")
            elif denied:
                count_text = i18n.t("dash")
            else:
                count_text = ("≥ " if partial else "") + str(entry.file_count)
        else:
            count_text = i18n.t("dash")
        return (
            checked, entry.name,
            i18n.t("type_dir" if entry.is_dir else "type_file"),
            size_text,
            fmt_time(entry.created), fmt_time(entry.modified),
            count_text,
        )

    def update_entry_stats(self, gen: int, iid: str, size: int,
                           count: int, partial: bool,
                           denied: bool = False) -> None:
        """后台逐目录统计完成后，只刷新对应行的大小、文件数与状态标签。"""
        if gen != self.app.gen:
            return
        entry = self.app.entries.get(iid)
        if entry is None:
            return
        entry.size = int(size)
        entry.file_count = int(count)
        entry.size_partial = bool(partial)
        entry.access_denied = bool(denied)
        entry.stats_pending = False
        if self.widget.exists(iid):
            values = list(self.widget.item(iid, "values"))
            updated = self._row_values(entry, iid)
            values[3:7] = updated[3:7]
            self.widget.item(iid, values=values, tags=(self._row_tag(entry),))

    def _insert(self, parent: str, entry: Any) -> str:
        iid = norm_path(entry.path)
        self.app.entries[iid] = entry
        self.widget.insert(parent, "end", iid=iid,
                           values=self._row_values(entry, iid),
                           tags=(self._row_tag(entry),), open=False)
        if entry.is_dir:
            self.widget.insert(iid, "end", iid=f"{iid}::__loading__",
                               values=("", i18n.t("loading"), "", "", "", "", ""))
        return iid

    def apply_root_entries(self, root: str, entries: list[Any],
                           error: Optional[str], gen: int, lbl_scan: tk.Widget) -> None:
        if gen != self.app.gen:
            return
        if error:
            lbl_scan.configure(text=i18n.t("scan_failed_fmt", error=error))
            return
        root = norm_path(root)
        changed = root != self.app.current_root
        self.app.current_root = root
        if changed:
            self.app.checked.clear()
            self.app.lazy_loaded.clear()
            self.app.loading.clear()
            self._child_errors.clear()
        self.app.entries.clear()
        self.widget.delete(*self.widget.get_children())
        for entry in entries:
            self._insert("", entry)
        self._sort_children("")
        self.refresh_summaries(lbl_scan)

    def _needs_load(self, iid: str) -> bool:
        return (iid in self.app.entries
                and iid not in self.app.lazy_loaded
                and iid not in self.app.loading)

    def _on_open(self, event: tk.Event) -> None:
        """基于真实展开状态定位节点，不依赖 focus()。"""
        tree = event.widget
        y = getattr(event, "y", None)
        candidate = tree.identify_row(y) if isinstance(y, int) and y >= 0 else ""
        if candidate and tree.item(candidate, "open") and self._needs_load(candidate):
            self._request_children(candidate)
            return
        stack = list(tree.get_children(""))
        while stack:
            iid = stack.pop(0)
            if self._needs_load(iid) and tree.item(iid, "open"):
                self._request_children(iid)
                return
            stack.extend(tree.get_children(iid))

    def _request_children(self, iid: str) -> None:
        entry = self.app.entries.get(iid)
        if not entry or not entry.is_dir:
            return
        self.app.loading.add(iid)
        placeholder = f"{iid}::__loading__"
        if self.widget.exists(placeholder):
            values = list(self.widget.item(placeholder, "values"))
            values[1] = i18n.t("loading")
            self.widget.item(placeholder, values=values)
        else:
            self.widget.insert(iid, "end", iid=placeholder,
                               values=("", i18n.t("loading"), "", "", "", "", ""))
        gen = self.app.gen
        path = entry.path

        def worker() -> None:
            try:
                # 先秒出一层列表，随后并行逐目录统计，避免一个慢目录拖累整层显示
                children = core.list_entries(path, with_stats=False)
                self.app._post("children", gen, iid, children, None)
                dirs = [child.path for child in children if child.is_dir]

                def on_result(full_path: str, size: int, count: int,
                              partial: bool, denied: bool) -> None:
                    self.app._post("entry_stats", gen, norm_path(full_path),
                                   size, count, partial, denied)

                core.stats_batch(dirs, on_result=on_result)
            except Exception as exc:
                self.app._post("children", gen, iid, [], str(exc))
                self.app._log(i18n.t("log_children_fail", error=exc), "error")

        threading.Thread(target=worker, daemon=True).start()

    def apply_children(self, parent: str, entries: list[Any],
                       error: Optional[str], gen: int, lbl_scan: tk.Widget) -> None:
        if gen != self.app.gen:
            return  # 切换根目录后丢弃在途请求
        self.app.loading.discard(parent)
        placeholder = f"{parent}::__loading__"
        if self.widget.exists(placeholder):
            self.widget.delete(placeholder)
        if error:
            self._child_errors[parent] = str(error)
            if self.widget.exists(parent):
                self.widget.insert(
                    parent, "end", iid=f"{parent}::__error__",
                    values=("", i18n.t("load_error", error=error), "", "", "", "", ""),
                )
            return
        self._child_errors.pop(parent, None)
        self.app.lazy_loaded.add(parent)
        if not self.widget.exists(parent):
            return
        for entry in entries:
            self._insert(parent, entry)
        self._sort_children(parent)
        self.refresh_summaries(lbl_scan)

    def _on_click(self, event: tk.Event) -> None:
        if self.app.busy or self.widget.identify_column(event.x) != "#1":
            return
        row = self.widget.identify_row(event.y)
        if row in self.app.entries:
            self.toggle_check(row)

    def _on_key(self, _event: tk.Event) -> None:
        if self.app.busy:
            return
        rows = [r for r in self.widget.selection() if r in self.app.entries]
        if not rows:
            focus = self.widget.focus()
            rows = [focus] if focus in self.app.entries else []
        for row in rows:
            self.toggle_check(row)

    def toggle_check(self, iid: str) -> None:
        if iid in self.app.checked:
            self.app.checked.remove(iid)
        else:
            self.app.checked.add(iid)
        values = list(self.widget.item(iid, "values"))
        values[0] = i18n.t("checked_mark" if iid in self.app.checked
                           else "unchecked_mark")
        self.widget.item(iid, values=values)
        self.app.browse.refresh_summaries()
        self.app.browse.refresh_selected_list()

    def select_current_level(self) -> None:
        for iid in self.widget.get_children(""):
            if iid in self.app.entries and iid not in self.app.checked:
                self.toggle_check(iid)

    def clear_checks(self) -> None:
        self.app.checked.clear()
        self.refresh_items_texts()
        self.app.browse.refresh_summaries()
        self.app.browse.refresh_selected_list()

    def toggle_sort(self) -> None:
        if self.app.sort_key == "name":
            self.app.sort_key, self.app.sort_desc = "size", True
        else:
            self.app.sort_key, self.app.sort_desc = "name", False
        self.refresh_sort_text()
        self._sort_children("")

    def _sort_children(self, parent: str) -> None:
        children = [c for c in self.widget.get_children(parent)
                    if c in self.app.entries]
        if self.app.sort_key == "name":
            children.sort(key=lambda iid: self.app.entries[iid].name.lower(),
                          reverse=self.app.sort_desc)
        else:
            children.sort(key=lambda iid: float(getattr(
                self.app.entries[iid], "size", 0) or 0), reverse=self.app.sort_desc)
        for index, iid in enumerate(children):
            self.widget.move(iid, parent, index)

    def refresh_sort_text(self) -> None:
        if self.sort_button is not None:
            self.sort_button.configure(text=i18n.t(
                "sort_fmt", field=i18n.t("sort_" + self.app.sort_key),
                arrow="↓" if self.app.sort_desc else "↑"))

    def refresh_summaries(self, lbl_scan: tk.Widget) -> None:
        count = len(self.widget.get_children(""))
        checked = len(self.app.checked)
        pending = sum(1 for entry in self.app.entries.values()
                      if getattr(entry, "stats_pending", False))
        if pending == 0 and any(e.is_dir for e in self.app.entries.values()):
            lbl_scan.configure(text=i18n.t(
                "scan_stats_done_fmt", count=count, checked=checked))
        else:
            lbl_scan.configure(text=i18n.t(
                "scan_summary_top_fmt", count=count, checked=checked))

    def refresh_items_texts(self) -> None:
        for iid, entry in self.app.entries.items():
            if self.widget.exists(iid):
                fresh = self._row_values(entry, iid)
                values = list(self.widget.item(iid, "values"))
                values[:] = list(fresh)
                self.widget.item(iid, values=values, tags=(self._row_tag(entry),))
        stack = list(self.widget.get_children(""))
        while stack:
            iid = stack.pop(0)
            if iid.endswith("::__loading__"):
                values = list(self.widget.item(iid, "values"))
                values[1] = i18n.t("loading")
                self.widget.item(iid, values=values)
            elif iid.endswith("::__error__"):
                parent = iid[:-len("::__error__")]
                values = list(self.widget.item(iid, "values"))
                values[1] = i18n.t("load_error",
                                   error=self._child_errors.get(parent, ""))
                self.widget.item(iid, values=values)
            stack.extend(self.widget.get_children(iid))

    def refresh_headings(self) -> None:
        for key, label_key, _w, _a, _s in HEADINGS:
            self.widget.heading(key, text=i18n.t(label_key))
