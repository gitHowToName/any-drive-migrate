# -*- coding: utf-8 -*-
"""深色侧栏：分步导航、磁盘概览与语言切换。"""

from __future__ import annotations

import os
import tkinter as tk
from typing import Any

from . import i18n, theme
from .utils import fmt_size

SIDEBAR_BG = "#1E293B"
SIDEBAR_ACTIVE = "#334155"
SIDEBAR_TEXT = "#E2E8F0"
SIDEBAR_MUTED = "#94A3B8"
SIDEBAR_FAINT = "#64748B"
CARD_BG = "#0F172A"
SOURCE_COLOR = "#38BDF8"
TARGET_COLOR = "#34D399"

NAV_ITEMS = (
    ("browse", "nav_browse"),
    ("deps", "nav_deps"),
    ("log", "nav_log"),
    ("verify", "nav_verify"),
)


class SidebarView(tk.Frame):
    """左侧深色导航区，风格与 workbuddy-migrate 保持一致。"""

    def __init__(self, parent: tk.Widget, app: Any) -> None:
        super().__init__(parent, bg=SIDEBAR_BG, width=244)
        self.pack_propagate(False)
        self.app = app
        self.active_key = "browse"
        self.busy = False
        self._labels: list[tuple[tk.Widget, str]] = []
        self._nav_buttons: dict[str, tk.Button] = {}
        self._lang_buttons: dict[str, tk.Button] = {}
        self._build()

    def _label(self, parent: tk.Widget, key: str, **kw: Any) -> tk.Label:
        widget = tk.Label(parent, bg=kw.pop("bg", SIDEBAR_BG),
                          fg=kw.pop("fg", SIDEBAR_MUTED), **kw)
        self._labels.append((widget, key))
        return widget

    def _build(self) -> None:
        head = tk.Frame(self, bg=SIDEBAR_BG)
        head.pack(fill="x", padx=16, pady=(16, 10))
        icon = getattr(self.app, "_icon_image", None)
        if icon is not None:
            tk.Label(head, image=icon, bg=SIDEBAR_BG).pack(anchor="w", pady=(0, 6))
        brand = self._label(head, "sidebar_brand", fg=SIDEBAR_TEXT,
                            font=theme.fnt(15, True))
        brand.pack(anchor="w")
        sub = self._label(head, "sidebar_subtitle", fg=SIDEBAR_MUTED,
                          font=theme.fnt(8))
        sub.pack(anchor="w", pady=(3, 0))

        tk.Frame(self, bg="#334155", height=1).pack(fill="x", padx=16, pady=(0, 10))
        group = self._label(self, "sidebar_group_flow", fg=SIDEBAR_FAINT,
                            font=theme.fnt(8, True), anchor="w")
        group.pack(fill="x", padx=18, pady=(0, 4))

        for key, label_key in NAV_ITEMS:
            btn = tk.Button(
                self, bg=SIDEBAR_BG, fg=SIDEBAR_MUTED,
                activebackground=SIDEBAR_ACTIVE, activeforeground="#FFFFFF",
                relief="flat", anchor="w", font=theme.fnt(10),
                padx=16, pady=7, cursor="hand2",
                command=lambda item=key: self.app.show_tab(item),
            )
            self._labels.append((btn, label_key))
            btn.pack(fill="x", padx=8, pady=1)
            self._nav_buttons[key] = btn

        # 磁盘概览卡
        disk_box = tk.Frame(self, bg=CARD_BG,
                            highlightbackground="#334155", highlightthickness=1)
        disk_box.pack(fill="x", padx=12, pady=(16, 0))
        title = self._label(disk_box, "sidebar_disk_title", bg=CARD_BG,
                            fg=SIDEBAR_MUTED, font=theme.fnt(8, True), anchor="w")
        title.pack(fill="x", padx=10, pady=(9, 6))
        self._disk_rows: dict[str, tuple[tk.Frame, tk.Label]] = {}
        for key, label_key, color in (
            ("source", "sidebar_source_disk", SOURCE_COLOR),
            ("target", "sidebar_target_disk", TARGET_COLOR),
        ):
            row = tk.Frame(disk_box, bg=CARD_BG)
            row.pack(fill="x", padx=10, pady=(0, 8))
            self._label(row, label_key, bg=CARD_BG, fg=SIDEBAR_TEXT,
                        font=theme.fnt(8), anchor="w").pack(fill="x")
            track = tk.Frame(row, bg="#334155", height=5)
            track.pack(fill="x", pady=(4, 3))
            fill = tk.Frame(track, bg=color, height=5)
            fill.place(relwidth=0.01, relheight=1)
            caption = tk.Label(row, text=i18n.t("sidebar_disk_unavailable"),
                               bg=CARD_BG, fg=SIDEBAR_MUTED,
                               font=theme.fnt(8), anchor="w")
            caption.pack(fill="x")
            self._disk_rows[key] = (fill, caption)

        # 底部状态与语言切换
        bottom = tk.Frame(self, bg=SIDEBAR_BG)
        bottom.pack(side="bottom", fill="x", padx=8, pady=(0, 10))
        self.status_label = tk.Label(self, bg=SIDEBAR_BG, fg=SIDEBAR_MUTED,
                                     font=theme.fnt(8), anchor="w")
        self.status_label.pack(side="bottom", fill="x", padx=18, pady=(0, 6))

        lang_row = tk.Frame(bottom, bg=SIDEBAR_BG)
        lang_row.pack(fill="x")
        self._label(lang_row, "sidebar_language", fg=SIDEBAR_MUTED,
                    font=theme.fnt(8), anchor="w").pack(side="left", padx=(8, 6))
        for code, label_key in (("zh", "lang_zh_short"), ("en", "lang_en_short")):
            btn = tk.Button(
                lang_row, bg=SIDEBAR_BG, fg=SIDEBAR_MUTED,
                activebackground=SIDEBAR_ACTIVE, activeforeground="#FFFFFF",
                relief="flat", font=theme.fnt(8, True), width=4,
                padx=4, pady=2, cursor="hand2",
                command=lambda c=code: self.app.set_language(c),
            )
            self._labels.append((btn, label_key))
            btn.pack(side="left", padx=(0, 4))
            self._lang_buttons[code] = btn

        self.refresh_texts()
        self.set_active(self.active_key)
        self._sync_lang_buttons()

    def _sync_lang_buttons(self) -> None:
        current = i18n.get_lang()
        for code, btn in self._lang_buttons.items():
            active = code == current
            btn.configure(
                bg=theme.ACCENT if active else SIDEBAR_BG,
                fg="#FFFFFF" if active else SIDEBAR_MUTED,
                state="disabled" if self.busy else "normal",
                cursor="arrow" if self.busy else "hand2",
            )

    def set_busy(self, busy: bool) -> None:
        self.busy = busy
        self._sync_lang_buttons()

    def set_active(self, key: str) -> None:
        self.active_key = key
        tab_names = {"browse": "nav_browse", "deps": "nav_deps",
                     "log": "nav_log", "verify": "nav_verify"}
        for name, btn in self._nav_buttons.items():
            active = name == key
            btn.configure(bg=SIDEBAR_ACTIVE if active else SIDEBAR_BG,
                          fg="#FFFFFF" if active else SIDEBAR_MUTED)
        self.app.set_content_title(i18n.t(tab_names.get(key, "nav_browse")))

    def set_status(self, text: str, color: str | None = None) -> None:
        self.status_label.configure(
            text=i18n.t("sidebar_status_prefix", text=text),
            fg=color or SIDEBAR_MUTED,
        )

    def refresh_texts(self) -> None:
        for widget, key in self._labels:
            widget.configure(text=i18n.t(key))
        self.set_active(self.active_key)
        self._sync_lang_buttons()
        self.update_disks()

    @staticmethod
    def _disk_of(disks: list[Any], path: str) -> Any | None:
        if not path:
            return None
        try:
            letter = os.path.splitdrive(os.path.abspath(path))[0].rstrip("\\/").upper()
        except Exception:
            return None
        if not letter:
            return None
        for disk in disks:
            if (disk.letter or "").rstrip("\\/").upper() == letter:
                return disk
        return None

    def update_disks(self) -> None:
        """根据源根目录与目标目录刷新磁盘使用率条。"""
        disks = getattr(self.app, "disks", [])
        try:
            root = self.app.root_path()
            target = self.app.var_target.get()
        except Exception:
            root, target = "", ""
        for key, path in (("source", root), ("target", target)):
            fill, caption = self._disk_rows[key]
            disk = self._disk_of(disks, path)
            if disk is None or disk.total <= 0:
                fill.place(relwidth=0.01)
                caption.configure(text=i18n.t("sidebar_disk_unavailable"))
                continue
            used_pct = max(0.0, min(100.0, (disk.total - disk.free) * 100.0 / disk.total))
            fill.place(relwidth=max(0.01, used_pct / 100.0))
            caption.configure(text=i18n.t(
                "sidebar_disk_caption",
                drive=(disk.letter or "").rstrip("\\/") + ":",
                free=fmt_size(disk.free),
                total=fmt_size(disk.total),
            ))


class ViewSwitcher:
    """轻量视图切换器，保留 .select() / .tab() 兼容接口，替代顶部页签。"""

    def __init__(self, parent: tk.Widget) -> None:
        self.parent = parent
        self.current: tk.Widget | None = None
        self._titles: list[str] = []

    def add_view(self, widget: tk.Widget, title: str) -> None:
        self._titles.append(title)

    def select(self, widget: tk.Widget) -> None:
        if self.current is widget:
            return
        if self.current is not None:
            self.current.pack_forget()
        self.current = widget
        widget.pack(fill="both", expand=True)

    def tab(self, _index: int, text: str | None = None) -> None:
        # 标题由侧栏统一维护，此处仅保留接口兼容
        return None
