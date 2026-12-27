# -*- coding: utf-8 -*-
"""底部状态栏：状态徽章、进度条、日志路径与左下角语言切换。"""

from __future__ import annotations

import tkinter as tk
from tkinter import ttk
from typing import Any, Callable, Optional

from . import i18n, theme
from .utils import core


class StatusBar(tk.Frame):
    def __init__(self, parent: tk.Widget, on_lang: Callable[[str], None] | None = None) -> None:
        super().__init__(parent, bg=theme.CARD, height=46,
                         highlightbackground=theme.BORDER, highlightthickness=1)
        self.pack_propagate(False)
        self.on_lang = on_lang
        self.busy = False
        self._badge_text = i18n.t("status_ready")
        self.var_status = tk.StringVar(value=i18n.t("status_ready_full"))
        self._progress_desc = ""
        self._progress_current: Optional[float] = None
        self._progress_total: Optional[float] = None
        self._progress_pct: Optional[float] = None

        self.badge = tk.Label(
            self, text=self._badge_text, bg=theme.CARD, fg=theme.ACCENT,
            font=theme.fnt(9, True), width=12, anchor="w",
        )
        self.badge.pack(side="left", padx=(18, 10))

        self.lbl_status = tk.Label(self, textvariable=self.var_status, bg=theme.CARD,
                                   fg=theme.TEXT, font=theme.fnt(9), anchor="w")
        self.lbl_status.pack(side="left", fill="x", expand=True, padx=(0, 12))

        self.progress = ttk.Progressbar(self, orient="horizontal",
                                        mode="determinate", maximum=100, length=150)
        self.progress.pack(side="right", padx=(0, 12))

        self.lbl_log = tk.Label(self, bg=theme.CARD, fg=theme.MUTED,
                                font=theme.fnt(8), anchor="e")
        self.lbl_log.pack(side="right", padx=(0, 14))
        self.refresh_texts()

    def interactive_widgets(self) -> list[tk.Widget]:
        return []

    def set_busy(self, busy: bool) -> None:
        self.busy = busy
        state = "disabled" if busy else "normal"
        for widget in self.interactive_widgets():
            widget.configure(state=state)

    def set_status(self, text: str, badge: Optional[str] = None) -> None:
        self.var_status.set(text)
        self._badge_text = badge if badge is not None else text[:12]
        color = theme.ACCENT
        if self._badge_text in (i18n.t("badge_error"),):
            color = theme.RED
        elif self._badge_text in (i18n.t("badge_busy"),):
            color = theme.AMBER
        elif self._badge_text == i18n.t("badge_stats"):
            color = theme.AMBER
        elif self._badge_text in (i18n.t("badge_ready"), i18n.t("status_ready")):
            color = theme.GREEN
        self.badge.configure(text=self._badge_text, fg=color)

    def reset_progress(self) -> None:
        try:
            self.progress.stop()
            self.progress.configure(mode="determinate", maximum=100, value=0)
        except tk.TclError:
            pass
        self._progress_desc = ""
        self._progress_current = None
        self._progress_total = None
        self._progress_pct = None

    def set_progress(self, *args: Any) -> None:
        """兼容核心库回调：3/2 参数表示当前值与总量，1 参数表示不确定描述。"""
        desc = ""
        current: Optional[float] = None
        total: Optional[float] = None
        pct: Optional[float] = None
        if len(args) >= 3:
            current, total, desc = float(args[0]), float(args[1]), str(args[2] or "")
        elif len(args) == 2:
            first, second = args
            if isinstance(first, (int, float)) and isinstance(second, (int, float)):
                current, total = float(first), float(second)
            else:
                if isinstance(first, (int, float)):
                    pct = float(first)
                desc = str(second or "")
        elif len(args) == 1:
            desc = str(args[0] or "")
        self._progress_current, self._progress_total = current, total
        self._progress_pct, self._progress_desc = pct, desc

        if current is not None and total is not None and total > 0:
            value = min(max(current, 0), total)
            self.progress.configure(mode="determinate", maximum=total, value=value)
            text = i18n.t("progress_count_fmt", current=int(value),
                          total=int(total), desc=desc).strip()
        elif pct is not None:
            value = pct if pct > 1 else pct * 100
            value = min(max(value, 0), 100)
            self.progress.configure(mode="determinate", maximum=100, value=value)
            text = i18n.t("progress_percent_fmt", percent=int(value), desc=desc).strip()
        else:
            # 不确定模式：即使没有描述文字也要启动滚动动画
            self.progress.configure(mode="indeterminate", maximum=100)
            self.progress.start(12)
            text = desc
        if text:
            badge = i18n.t("badge_busy") if self.busy else i18n.t("badge_stats")
            self.set_status(text, badge)

    def refresh_texts(self) -> None:
        log_path = str(getattr(core, "LOG_FILE", "") or "")
        if len(log_path) > 46:
            log_path = "…" + log_path[-43:]
        self.lbl_log.configure(text=i18n.t("log_file_fmt", path=log_path))
        # 重新格式化最近一次进度文案
        if self._progress_current is not None and self._progress_total is not None:
            self.set_progress(self._progress_current, self._progress_total, self._progress_desc)
        elif self._progress_pct is not None:
            self.set_progress(self._progress_pct, self._progress_desc)
        elif self._progress_desc:
            self.set_progress(self._progress_desc)
