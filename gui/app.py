# -*- coding: utf-8 -*-
"""通用磁盘内容迁移工具主窗口：组合视图、消息泵、任务调度与语言切换。"""

from __future__ import annotations

import os
import queue
import threading
import traceback
import tkinter as tk
from tkinter import messagebox, ttk
from typing import Any, Callable

from . import i18n, theme
from .actions import ActionMixin
from .disks import DiskMixin
from .plans import PlanMixin
from .sidebar import SidebarView, ViewSwitcher
from .statusbar import StatusBar
from .utils import CORE_IMPORT_ERROR, core, norm_path
from .views import BrowseView, DepsView, LogsView, VerifyView

TAB_KEYS = ("tab_browse", "tab_deps", "tab_log", "tab_verify")
TAB_TO_KEY = {"tab_browse": "browse", "tab_deps": "deps",
              "tab_log": "log", "tab_verify": "verify"}


class App(PlanMixin, DiskMixin, ActionMixin, tk.Tk):
    STRATEGY_REWRITE = "rewrite"
    STRATEGY_JUNCTION = "shortcut"

    def __init__(self) -> None:
        if core is None:
            raise ImportError(i18n.t("core_init_error", error=CORE_IMPORT_ERROR))
        i18n.set_lang(i18n.load_lang())
        super().__init__()
        self._icon_image = self._load_icon()
        self.title(i18n.t("app_title", app=core.APP_NAME, version=core.APP_VERSION))
        self.geometry("1320x800")
        self.minsize(1120, 720)
        self.configure(bg=theme.BG)

        self.msg_queue: "queue.Queue[tuple]" = queue.Queue()
        self.busy = False
        self._busy_action = ""
        self.gen = 0
        self._target_free_seq = 0
        self._target_free_bytes: Any = None
        self.disks: list[Any] = []
        self.entries: dict[str, Any] = {}
        self.checked: set[str] = set()
        self.lazy_loaded: set[str] = set()
        self.loading: set[str] = set()
        self.current_root = ""
        self.sort_key, self.sort_desc = "name", False

        self.var_root = tk.StringVar()
        self.var_disk = tk.StringVar()
        self.var_target = tk.StringVar()
        self.var_strategy = tk.StringVar(value=self.STRATEGY_REWRITE)
        self.var_junction_fallback = tk.BooleanVar(value=True)
        self.var_extra_roots = tk.StringVar()
        self.var_state = tk.StringVar(value=i18n.t("state_none"))

        theme.init_style(self)
        self.sidebar = SidebarView(self, self)
        self.sidebar.pack(side="left", fill="y")

        right = tk.Frame(self, bg=theme.BG)
        right.pack(side="right", fill="both", expand=True)
        self._build_content_header(right)
        self.statusbar = StatusBar(right, self.set_language)
        self.statusbar.pack(side="bottom", fill="x")
        self._build_tabs(right)
        # 各视图在构造时只登记词条键，首次渲染必须在此显式刷新
        self.browse.refresh_texts()
        self.deps.refresh_texts()
        self.logs.refresh_texts()
        self.verify.refresh_texts()
        self.show_tab("browse")
        self.var_target.trace_add("write", lambda *_a: self._on_target_changed())
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self._start_poller()
        self.refresh_disks(initial=True)

    def _load_icon(self):
        """设置窗口图标，并在标题栏显示小图标；失败时静默降级。"""
        assets = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "assets")
        ico = os.path.join(assets, "app.ico")
        png = os.path.join(assets, "app.png")
        image = None
        try:
            if os.path.isfile(ico):
                self.iconbitmap(ico)
            if os.path.isfile(png):
                image = tk.PhotoImage(file=png).subsample(7, 7)
        except (tk.TclError, OSError):
            image = None
        return image

    def _build_content_header(self, parent: tk.Widget) -> None:
        header = tk.Frame(parent, bg=theme.CARD, height=52,
                          highlightbackground=theme.BORDER, highlightthickness=1)
        header.pack(fill="x")
        header.pack_propagate(False)
        self.lbl_app = tk.Label(header, bg=theme.CARD, fg=theme.TEXT,
                                font=theme.fnt(13, True), anchor="w")
        self.lbl_app.pack(side="left", padx=(20, 14))
        self.lbl_sub = tk.Label(header, bg=theme.CARD, fg=theme.MUTED,
                                text=i18n.t("header_sub"), font=theme.fnt(9),
                                anchor="w")
        self.lbl_sub.pack(side="left", fill="x", expand=True)
        self.header_badge = tk.Label(header, bg=theme.CARD, fg=theme.GREEN,
                                     text=i18n.t("badge_ready"), font=theme.fnt(9, True))
        self.header_badge.pack(side="right", padx=18)

    def _build_tabs(self, parent: tk.Widget) -> None:
        self.notebook = ViewSwitcher(parent)
        self.tabs: list[tk.Frame] = []
        for key in TAB_KEYS:
            tab = tk.Frame(parent, bg=theme.BG)
            self.notebook.add_view(tab, i18n.t(key))
            self.tabs.append(tab)
        self.tab_browse, self.tab_deps, self.tab_log, self.tab_verify = self.tabs
        self.browse = BrowseView(self.tab_browse, self)
        self.deps = DepsView(self.tab_deps, self)
        self.logs = LogsView(self.tab_log, self)
        self.verify = VerifyView(self.tab_verify, self)

    def set_content_title(self, title: str) -> None:
        if hasattr(self, "lbl_app"):
            self.lbl_app.configure(text=title)

    def show_tab(self, key: str) -> None:
        mapping = {"browse": self.tab_browse, "deps": self.tab_deps,
                   "log": self.tab_log, "verify": self.tab_verify}
        if key in mapping:
            self.notebook.select(mapping[key])
            self.sidebar.set_active(key)

    # -----------------------------------------------------------------------
    # 消息泵与任务调度
    # -----------------------------------------------------------------------

    def _post(self, kind: str, *payload: Any) -> None:
        self.msg_queue.put((kind,) + payload)

    def _log(self, message: str, level: str = "info") -> None:
        """供核心库与界面共用的线程安全日志回调。"""
        low = str(level or "info").lower()
        normalized = {"success": "ok", "warning": "warn"}.get(low, low)
        if normalized not in ("info", "ok", "warn", "error"):
            normalized = "info"
        self._post("log", str(message), normalized)

    def _progress(self, *args: Any) -> None:
        self._post("progress", *args)

    def _start_poller(self) -> None:
        """每 80ms 消费队列；单条坏消息也绝不中断 after 链。"""
        def poll() -> None:
            try:
                while True:
                    item = self.msg_queue.get_nowait()
                    try:
                        self._handle_message(item)
                    except Exception:
                        traceback.print_exc()
            except queue.Empty:
                pass
            except Exception:
                traceback.print_exc()
            finally:
                try:
                    self.after(80, poll)
                except tk.TclError:
                    pass
        poll()

    def _handle_message(self, item: tuple) -> None:
        kind = item[0]
        if kind == "log":
            self.logs.append_log(item[1], item[2])
        elif kind == "progress":
            self.statusbar.set_progress(*item[1:])
        elif kind == "disks":
            self._apply_disks(item[1])
        elif kind == "entries":
            self.browse.apply_root_entries(item[2], item[3], item[4], item[1])
        elif kind == "children":
            self.browse.apply_children(item[2], item[3], item[4], item[1])
        elif kind == "entry_stats":
            denied = item[6] if len(item) > 6 else False
            self.browse.update_entry_stats(item[1], item[2], item[3], item[4],
                                           item[5], denied)
        elif kind == "stats_progress":
            if item[1] == self.gen:
                self.statusbar.set_progress(item[2], item[3],
                                            i18n.t("stats_desc"))
        elif kind == "stats_complete":
            if item[1] == self.gen:
                self.statusbar.reset_progress()
                self.statusbar.set_status(i18n.t("status_ready_full"),
                                          i18n.t("status_ready"))
        elif kind == "deps":
            self.deps.apply_deps(item[1], item[2])
        elif kind == "preflight":
            self.verify.apply_results(item[1], item[2], item[3])
        elif kind == "verify":
            self.verify.apply_results(item[1], item[2], item[3])
        elif kind == "state":
            self.verify.apply_state(item[1])
        elif kind == "target_free":
            if item[1] == self._target_free_seq and item[2] == norm_path(self.var_target.get()):
                self._target_free_bytes = item[3]
                self.browse.set_target_free(item[3])
        elif kind == "done":
            self._finish_task(item[1], item[2], item[3])

    def _action_widgets(self) -> list[tk.Widget]:
        return (self.browse.interactive_widgets()
                + self.deps.interactive_widgets()
                + self.logs.interactive_widgets()
                + self.verify.interactive_widgets())

    def _update_buttons(self) -> None:
        state = "disabled" if self.busy else "normal"
        for widget in self._action_widgets():
            try:
                widget.configure(state=state)
            except tk.TclError:
                pass
        self.statusbar.set_busy(self.busy)
        self.sidebar.set_busy(self.busy)
        self.browse.on_strategy_changed()

    def _on_close(self) -> None:
        """后台任务运行期间拒绝关闭窗口，避免进程被中断导致迁移状态不完整。"""
        if self.busy:
            messagebox.showinfo(i18n.t("dlg_close_busy_title"), i18n.t("dlg_close_busy"))
            return
        self.destroy()

    def _set_badge(self, text: str) -> None:
        color = theme.RED if text == i18n.t("badge_error") else (
            theme.AMBER if text == i18n.t("badge_busy") else theme.GREEN)
        self.header_badge.configure(text=text, fg=color)
        self.sidebar.set_status(text, color)

    def _run_task(self, action_key: str, func: Callable[[], None]) -> bool:
        """忙碌检查通过后才切换状态与页面；worker 不触碰任何 Tk 变量。"""
        if self.busy:
            return False
        self.busy, self._busy_action = True, action_key
        self._update_buttons()
        self.statusbar.set_status(
            i18n.t("busy_fmt", action=i18n.t("act_" + action_key)),
            i18n.t("badge_busy"))
        self._set_badge(i18n.t("badge_busy"))

        def worker() -> None:
            try:
                func()
                self._post("done", action_key, None, "")
            except Exception as exc:
                self._post("done", action_key, str(exc), traceback.format_exc())

        threading.Thread(target=worker, daemon=True).start()
        return True

    def _finish_task(self, action_key: str, error: str | None, detail: str) -> None:
        self.busy, self._busy_action = False, ""
        self._update_buttons()
        self.statusbar.reset_progress()
        action = i18n.t("act_" + action_key)
        if error:
            self.statusbar.set_status(i18n.t("status_fail_fmt", action=action,
                                             error=error), i18n.t("badge_error"))
            self._set_badge(i18n.t("badge_error"))
            self.logs.append_log(i18n.t("log_failed_detail", action=action,
                                        detail=detail), "error")
            if action_key == "preflight":
                messagebox.showwarning(i18n.t("dlg_preflight_title"),
                                       i18n.t("dlg_preflight_fail", error=error))
            else:
                messagebox.showerror(f"{action} · {i18n.t('badge_error')}", error)
        else:
            self.statusbar.set_status(i18n.t("status_done_fmt", action=action),
                                      i18n.t("status_ready"))
            self._set_badge(i18n.t("badge_ready"))
            self.logs.append_log(i18n.t("log_done", action=action), "ok")
            self.refresh_state()
            if action_key == "migrate":
                self._after_migrate()

    # -----------------------------------------------------------------------
    # 语言原地刷新
    # -----------------------------------------------------------------------

    def set_language(self, lang: str) -> None:
        if lang not in i18n.LANGUAGES or lang == i18n.get_lang():
            return
        i18n.set_lang(lang)  # 同步 core.set_language(lang)（若存在）
        theme.init_style(self)
        self.title(i18n.t("app_title", app=core.APP_NAME, version=core.APP_VERSION))
        self.lbl_sub.configure(text=i18n.t("header_sub"))
        self.sidebar.refresh_texts()
        self.browse.refresh_texts()
        self.browse.set_target_free(self._target_free_bytes)
        self.deps.refresh_texts()
        self.logs.refresh_texts()
        self.verify.refresh_texts()
        self.statusbar.refresh_texts()
        self.statusbar.set_status(
            i18n.t("status_ready_full") if not self.busy
            else i18n.t("busy_fmt", action=i18n.t("act_" + self._busy_action)),
            i18n.t("badge_busy" if self.busy else "status_ready"))
        self._set_badge(i18n.t("badge_busy" if self.busy else "badge_ready"))
        self._apply_disks(self.disks)
        self.refresh_state()


def main() -> None:
    theme.enable_dpi_awareness()
    if core is None:
        messagebox.showerror(i18n.t("core_missing_title"),
                             i18n.t("core_missing_msg", detail=CORE_IMPORT_ERROR or ""))
        return
    App().mainloop()


if __name__ == "__main__":
    main()
