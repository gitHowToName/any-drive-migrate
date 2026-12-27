# -*- coding: utf-8 -*-
"""④ 验证 / 回滚 / 清理视图：状态展示、体检/预检结果与恢复操作。"""

from __future__ import annotations

import tkinter as tk
from tkinter import ttk
from typing import Any, Optional

from .. import i18n, theme
from ..utils import safe_str

_STATE_KEYS = (
    ("status", "state_status"), ("timestamp", "state_timestamp"),
    ("root", "state_root"), ("target_root", "state_target_root"),
    ("strategy", "state_strategy"), ("backups", "state_backups"),
    ("cleanup_done", "state_cleanup_done"),
    ("pairs", "state_pairs"), ("links", "state_links"),
)


class VerifyView:
    def __init__(self, parent: tk.Widget, app: Any) -> None:
        self.app = app
        self._labels: list[tuple[tk.Widget, str]] = []
        self._buttons: list[tuple[ttk.Button, str]] = []
        self._results: list[Any] = []
        self._results_error: Optional[str] = None
        self._results_mode = "verify"
        self._build(parent)
        self.refresh_texts()

    def _label(self, parent: tk.Widget, key: str, style: str = "TLabel",
               **kw: Any) -> tk.Widget:
        widget_kw = {k: kw.pop(k) for k in ("font", "justify", "wraplength") if k in kw}
        widget = ttk.Label(parent, style=style, **widget_kw)
        self._labels.append((widget, key))
        widget.pack(**kw)
        return widget

    def _button(self, parent: tk.Widget, key: str, command: Any,
                primary: bool = False, danger: bool = False,
                width: int = 0, **kw: Any) -> ttk.Button:
        btn = theme.button(parent, "", command, primary=primary,
                           danger=danger, width=width)
        self._buttons.append((btn, key))
        btn.pack(**kw)
        return btn

    def _build(self, parent: tk.Widget) -> None:
        state_card = theme.card(parent)
        self._label(state_card, "state_title", font=theme.fnt(11, True),
                    anchor="w")
        self.lbl_state = ttk.Label(state_card, textvariable=self.app.var_state,
                                   style="Muted.TLabel", justify="left",
                                   wraplength=theme.WRAP_WIDTH)
        self.lbl_state.pack(anchor="w", pady=(6, 8))
        self.btn_refresh_state = self._button(
            state_card, "refresh_state", self.app.refresh_state, width=12,
            anchor="w")

        results_card = theme.card(parent, expand=True)
        bar = ttk.Frame(results_card, style="Card.TFrame")
        bar.pack(fill="x")
        self.lbl_results = self._label(bar, "results_title_verify",
                                       font=theme.fnt(11, True), side="left")
        self.btn_verify = self._button(
            bar, "run_verify", self.app.start_verify, primary=True,
            width=12, side="right")

        frame = ttk.Frame(results_card, style="Card.TFrame")
        frame.pack(fill="both", expand=True, pady=(8, 0))
        self.results_tree = ttk.Treeview(frame, columns=("result", "name", "detail"),
                                         show="headings", height=8)
        self.results_tree.column("result", width=92, anchor="center")
        self.results_tree.column("name", width=210, anchor="w")
        self.results_tree.column("detail", width=590, anchor="w", stretch=True)
        self.results_tree.pack(side="left", fill="both", expand=True)
        for tag, color in (("ok", theme.GREEN), ("warn", theme.AMBER),
                           ("error", theme.RED)):
            self.results_tree.tag_configure(tag, foreground=color)
        scroll = ttk.Scrollbar(frame, orient="vertical",
                               command=self.results_tree.yview)
        self.results_tree.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        theme.bind_mousewheel(self.results_tree)

        action_card = theme.card(parent)
        self._label(action_card, "recovery_title", font=theme.fnt(11, True),
                    anchor="w")
        self._label(action_card, "recovery_tip", style="Muted.TLabel",
                    justify="left", wraplength=theme.WRAP_WIDTH,
                    anchor="w", pady=(6, 8))
        ops = ttk.Frame(action_card, style="Card.TFrame")
        ops.pack(fill="x")
        self.btn_rollback = self._button(
            ops, "rollback", self.app.start_rollback, width=14,
            side="left", padx=(0, 8))
        self.btn_resync = self._button(
            ops, "resync", self.app.start_resync, width=16,
            side="left", padx=(0, 8))
        self.btn_cleanup = self._button(
            ops, "cleanup", self.app.start_cleanup, danger=True, width=22,
            side="left")

    def interactive_widgets(self) -> list[tk.Widget]:
        return [self.btn_refresh_state, self.btn_verify, self.btn_rollback,
                self.btn_resync, self.btn_cleanup]

    def apply_state(self, state: Any) -> None:
        if not state:
            self.app.var_state.set(i18n.t("state_none"))
            return
        if isinstance(state, dict):
            lines = []
            for key, label_key in _STATE_KEYS:
                if key in state:
                    lines.append(f"{i18n.t(label_key)}：{safe_str(state.get(key))}")
            if not lines:
                lines = [f"{k}：{safe_str(v)}" for k, v in state.items()]
            self.app.var_state.set("\n".join(lines))
        else:
            self.app.var_state.set(safe_str(state))

    @staticmethod
    def _level_of(result: Any, mode: str) -> str:
        if not getattr(result, "ok", False):
            return "error"
        if mode == "preflight":
            name = str(getattr(result, "name", "")).lower()
            detail = str(getattr(result, "detail", "")).lower()
            if "警告" in name or "warn" in name or "受限" in detail or "fail" in detail:
                return "warn"
        return "ok"

    def apply_results(self, results: list[Any], error: Optional[str],
                      mode: str = "verify") -> None:
        self._results, self._results_error, self._results_mode = (
            list(results or []), error, mode)
        self._render()

    def _render(self) -> None:
        self.results_tree.delete(*self.results_tree.get_children())
        mode = self._results_mode
        self.lbl_results.configure(text=i18n.t(
            "results_title_preflight" if mode == "preflight"
            else "results_title_verify"))
        if self._results_error:
            self.results_tree.insert("", "end", values=(
                i18n.t("tag_error"), i18n.t("badge_error"), self._results_error),
                tags=("error",))
            return
        for item in self._results:
            level = self._level_of(item, mode)
            if mode == "preflight":
                label = i18n.t("tag_" + level)
            else:
                label = i18n.t("result_pass" if level == "ok" else "result_fail")
            self.results_tree.insert("", "end", values=(
                label, getattr(item, "name", ""), getattr(item, "detail", "")),
                tags=(level,))

    def refresh_texts(self) -> None:
        for widget, key in self._labels:
            widget.configure(text=i18n.t(key))
        for btn, key in self._buttons:
            btn.configure(text=i18n.t(key))
        self.results_tree.heading("result", text=i18n.t("col_result"))
        self.results_tree.heading("name", text=i18n.t("col_item"))
        self.results_tree.heading("detail", text=i18n.t("col_detail"))
        self._render()
