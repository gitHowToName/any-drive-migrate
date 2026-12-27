# -*- coding: utf-8 -*-
"""③ 执行与日志视图：状态文案、彩色滚动日志与日志路径。"""

from __future__ import annotations

import tkinter as tk
from tkinter import ttk
from typing import Any

from .. import i18n, theme
from ..utils import core

_TAGS = (("info", "#CBD5E1"), ("ok", "#4ADE80"),
         ("warn", "#FBBF24"), ("error", "#F87171"))


class LogsView:
    def __init__(self, parent: tk.Widget, app: Any) -> None:
        self.app = app
        self._labels: list[tuple[tk.Widget, str]] = []
        self._buttons: list[tuple[ttk.Button, str]] = []
        self._build(parent)

    def _label(self, parent: tk.Widget, key: str, **kw: Any) -> tk.Widget:
        widget_kw = {k: kw.pop(k) for k in ("font", "justify", "wraplength") if k in kw}
        widget = ttk.Label(parent, **widget_kw)
        self._labels.append((widget, key))
        widget.pack(**kw)
        return widget

    def _button(self, parent: tk.Widget, key: str, command: Any,
                width: int = 0, **kw: Any) -> ttk.Button:
        btn = theme.button(parent, "", command, width=width)
        self._buttons.append((btn, key))
        btn.pack(**kw)
        return btn

    def _build(self, parent: tk.Widget) -> None:
        card = theme.card(parent, expand=True)
        top = ttk.Frame(card, style="Card.TFrame")
        top.pack(fill="x")
        self.lbl_status = ttk.Label(top, textvariable=self.app.statusbar.var_status,
                                    font=theme.fnt(10, True))
        self.lbl_status.pack(side="left")
        self.btn_clear = self._button(top, "clear_log", self.clear_log,
                                      width=10, side="right")

        self.log_text = tk.Text(card, height=20, wrap="word", bg=theme.LOG_BG,
                                fg=theme.LOG_FG, font=("Consolas", 10),
                                insertbackground="#FFFFFF", relief="flat",
                                padx=10, pady=8)
        self.log_text.pack(fill="both", expand=True, pady=(8, 0))
        for tag, color in _TAGS:
            self.log_text.tag_configure(tag, foreground=color)
        self.log_text.configure(state="disabled")
        theme.bind_mousewheel(self.log_text)
        self.lbl_log_file = ttk.Label(card, style="Muted.TLabel")
        self.lbl_log_file.pack(anchor="w", pady=(6, 0))

    def interactive_widgets(self) -> list[tk.Widget]:
        return [self.btn_clear]

    def append_log(self, message: str, level: str = "info") -> None:
        tag = level if level in ("info", "ok", "warn", "error") else "info"
        try:
            self.log_text.configure(state="normal")
            self.log_text.insert("end", f"[{tag.upper()}] {message}\n", tag)
            self.log_text.see("end")
            self.log_text.configure(state="disabled")
        except tk.TclError:
            pass

    def clear_log(self) -> None:
        try:
            self.log_text.configure(state="normal")
            self.log_text.delete("1.0", "end")
            self.log_text.configure(state="disabled")
        except tk.TclError:
            pass

    def refresh_texts(self) -> None:
        for widget, key in self._labels:
            widget.configure(text=i18n.t(key))
        for btn, key in self._buttons:
            btn.configure(text=i18n.t(key))
        self.lbl_status.configure(font=theme.fnt(10, True))
        path = str(getattr(core, "LOG_FILE", "") or "")
        if len(path) > 96:
            path = "…" + path[-93:]
        self.lbl_log_file.configure(text=i18n.t("log_file_fmt", path=path))
