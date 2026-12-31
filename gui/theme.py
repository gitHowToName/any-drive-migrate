# -*- coding: utf-8 -*-
"""配色、字体、ttk 样式、DPI 感知与可复用界面组件。"""

from __future__ import annotations

import ctypes
import os
import tkinter as tk
from tkinter import font, ttk
from typing import Any, Callable, Optional

from . import i18n

BG = "#F6F8FB"
CARD = "#FFFFFF"
BORDER = "#E2E8F0"
TEXT = "#0F172A"
MUTED = "#64748B"
ACCENT = "#2563EB"
ACCENT_HOVER = "#1D4ED8"
GREEN = "#16A34A"
RED = "#DC2626"
AMBER = "#D97706"
HEADER_BG = "#1E293B"
HEADER_SUB = "#94A3B8"
LOG_BG = "#0F172A"
LOG_FG = "#E2E8F0"
SIDEBAR_BG = "#1E293B"
ROW_ODD = "#F8FAFC"
ROW_PENDING = "#F1F5F9"
ROW_DENIED = "#FEF2F2"
ROW_PARTIAL = "#FFFBEB"
WRAP_WIDTH = 900

COLUMNS = ("check", "name", "type", "size", "created", "modified", "file_count")


def enable_dpi_awareness() -> None:
    """Windows 下尽力启用 DPI 感知（必须在创建 Tk 根窗口之前调用），失败时静默回退。"""
    if os.name != "nt" or not hasattr(ctypes, "windll"):
        return
    # per-monitor v2：SetProcessDpiAwarenessContext 由 user32 导出（shcore 没有该函数），
    # 参数是伪句柄 DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = (HANDLE)-4，须按指针宽度传递
    try:
        set_ctx = ctypes.windll.user32.SetProcessDpiAwarenessContext
        set_ctx.argtypes = [ctypes.c_void_p]
        set_ctx.restype = ctypes.c_int
        if set_ctx(ctypes.c_void_p(-4)):
            return
    except Exception:
        pass
    # Windows 10 1607：PROCESS_PER_MONITOR_DPI_AWARE = 2
    try:
        set_awareness = ctypes.windll.shcore.SetProcessDpiAwareness
        set_awareness.argtypes = [ctypes.c_int]
        set_awareness.restype = ctypes.c_long
        if set_awareness(2) == 0:
            return
    except Exception:
        pass
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass


def font_family(lang: Optional[str] = None) -> str:
    chosen = lang or i18n.get_lang()
    if os.name != "nt":
        return "DejaVu Sans"
    return "Microsoft YaHei UI" if chosen == "zh" else "Segoe UI"


def fnt(size: int = 10, bold: bool = False, lang: Optional[str] = None) -> font.Font:
    return font.Font(family=font_family(lang), size=size,
                     weight="bold" if bold else "normal")


def init_style(root: tk.Misc) -> ttk.Style:
    """创建或刷新全部 ttk 样式（语言切换时重调以更新字体）。"""
    style = ttk.Style(root)
    try:
        style.theme_use("clam")
    except tk.TclError:
        pass
    style.configure("TNotebook", background=BG, borderwidth=0)
    style.configure("TNotebook.Tab", padding=(14, 8), font=fnt(10, True),
                    background="#E9EEF7", foreground=MUTED, borderwidth=0)
    style.map("TNotebook.Tab", background=[("selected", CARD)],
              foreground=[("selected", ACCENT)])
    style.configure("TFrame", background=BG)
    style.configure("Card.TFrame", background=CARD, relief="solid", borderwidth=1,
                    bordercolor=BORDER)
    style.configure("TLabel", background=CARD, foreground=TEXT, font=fnt(10))
    style.configure("Bg.TLabel", background=BG, foreground=TEXT, font=fnt(10))
    style.configure("Muted.TLabel", background=CARD, foreground=MUTED, font=fnt(9))
    style.configure("Title.TLabel", background=CARD, foreground=TEXT, font=fnt(11, True))
    style.configure("Section.TLabel", background=BG, foreground=TEXT, font=fnt(10, True))
    style.configure("TCheckbutton", background=CARD, foreground=TEXT, font=fnt(10))
    style.configure("TRadiobutton", background=CARD, foreground=TEXT, font=fnt(10))
    style.configure("TEntry", padding=5, fieldbackground=CARD)
    style.configure("TCombobox", padding=4, fieldbackground=CARD)
    style.configure("Treeview", background=CARD, fieldbackground=CARD,
                    foreground=TEXT, font=fnt(10), rowheight=30, borderwidth=0)
    style.configure("Treeview.Heading", background="#F1F5F9", foreground=TEXT,
                    font=fnt(10, True), borderwidth=0, padding=(6, 8))
    style.map("Treeview", background=[("selected", "#DBEAFE")],
              foreground=[("selected", "#1E3A8A")])
    style.configure("TButton", padding=(10, 6), font=fnt(9))
    style.map("TButton", background=[("active", "#EFF6FF")])
    style.configure("Primary.TButton", padding=(11, 6), font=fnt(9, True),
                    background=ACCENT, foreground="#FFFFFF", borderwidth=0)
    style.map("Primary.TButton", background=[("active", ACCENT_HOVER)])
    style.configure("Danger.TButton", padding=(10, 6), font=fnt(9, True),
                    background="#FEE2E2", foreground=RED, borderwidth=0)
    style.map("Danger.TButton", background=[("active", "#FECACA")])
    style.configure("TScrollbar", background="#CBD5E1", troughcolor="#F1F5F9",
                    borderwidth=0, arrowcolor=MUTED, relief="flat")
    style.configure("Horizontal.TProgressbar", background=ACCENT,
                    troughcolor="#E2E8F0", borderwidth=0, thickness=8)
    return style


def card(parent: tk.Widget, expand: bool = False, **pack_kw: Any) -> ttk.Frame:
    frame = ttk.Frame(parent, style="Card.TFrame", padding=12)
    frame.pack(fill="both" if expand else "x", expand=expand,
               padx=16, pady=(12, 0), **pack_kw)
    return frame


def button(parent: tk.Widget, text: str, command: Callable[[], None],
           primary: bool = False, danger: bool = False, width: int = 0) -> ttk.Button:
    style = "Primary.TButton" if primary else ("Danger.TButton" if danger else "TButton")
    btn = ttk.Button(parent, text=text, command=command, style=style)
    if width:
        btn.configure(width=width)
    return btn


def on_mousewheel(event: tk.Event) -> None:
    """沿 master 链查找 _scroll_target 并滚动，找不到则忽略。"""
    cur: Any = getattr(event, "widget", None)
    target = None
    while cur is not None:
        found = getattr(cur, "_scroll_target", None)
        if found is not None:
            target = found
            break
        cur = getattr(cur, "master", None)
    if target is None:
        return
    try:
        delta = -1 if int(event.delta) > 0 else 1
        target.yview_scroll(delta, "units")
    except (tk.TclError, TypeError, ValueError):
        pass


def bind_mousewheel(widget: tk.Widget, target: Optional[tk.Widget] = None) -> tk.Widget:
    """为 Treeview / Text / 滚动容器绑定滚轮；默认滚动自身。"""
    widget._scroll_target = target or widget  # type: ignore[attr-defined]
    widget.bind("<MouseWheel>", on_mousewheel, add="+")
    return widget


class ScrollFrame(tk.Frame):
    """带垂直滚动条的通用容器，保证窄窗口下卡片内容不被裁切。"""

    def __init__(self, parent: tk.Widget) -> None:
        super().__init__(parent, bg=BG)
        self.canvas = tk.Canvas(self, bg=BG, highlightthickness=0, bd=0)
        self.scrollbar = ttk.Scrollbar(self, orient="vertical",
                                       command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=self.scrollbar.set)
        self.canvas.pack(side="left", fill="both", expand=True)
        self.scrollbar.pack(side="right", fill="y")
        self.body = ttk.Frame(self.canvas, style="TFrame")
        self._win = self.canvas.create_window((0, 0), window=self.body, anchor="nw")
        self.body.bind("<Configure>", self._on_body_configure)
        self.canvas.bind("<Configure>", self._on_canvas_configure)
        bind_mousewheel(self.canvas)
        bind_mousewheel(self.body, self.canvas)

    def _on_body_configure(self, _event: tk.Event) -> None:
        try:
            self.canvas.configure(scrollregion=self.canvas.bbox("all"))
        except tk.TclError:
            pass

    def _on_canvas_configure(self, event: tk.Event) -> None:
        try:
            self.canvas.itemconfigure(self._win, width=event.width)
            self.canvas.configure(scrollregion=self.canvas.bbox("all"))
        except tk.TclError:
            pass

    def scroll_to_top(self) -> None:
        try:
            self.canvas.yview_moveto(0.0)
        except tk.TclError:
            pass
