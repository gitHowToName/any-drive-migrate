# -*- coding: utf-8 -*-
"""
通用磁盘内容迁移工具 - 图形界面（仅使用 Python 标准库）

四个标签页：
    ① 浏览与选择：按层浏览磁盘目录、懒加载子层大小、勾选多项、目标映射与迁移策略
    ② 依赖检测：展示旧路径引用命中，说明不同策略的处理方式
    ③ 执行与日志：进度条、状态标签与彩色滚动日志
    ④ 验证 / 回滚 / 清理：体检、回滚、重新同步与旧备份回收站清理

所有耗时操作均在后台线程执行，通过 queue.Queue + root.after(80, poll) 回到主线程刷新界面。
本文件不包含任何真实用户名、真实绝对路径、邮箱或令牌，示例统一使用 <占位符>。
"""

from __future__ import annotations

import os
import queue
import threading
import time
import tkinter as tk
import traceback
from tkinter import filedialog, font, messagebox, ttk
from typing import Any, Callable, Optional

# ---------------------------------------------------------------------------
# 核心库导入：缺失时给出清晰提示，而不是抛出难以理解的 traceback
# ---------------------------------------------------------------------------
try:
    import migrate_core as core

    CORE_IMPORT_ERROR: Optional[Exception] = None
except Exception as exc:  # pragma: no cover - 仅在缺少核心库时触发
    core = None
    CORE_IMPORT_ERROR = exc

# 迁移策略取值（与 migrate_core.MigrationPlan.strategy 保持一致）
STRATEGY_REWRITE = "rewrite"
STRATEGY_JUNCTION = "shortcut"

# ---------------------------------------------------------------------------
# 配色与字体
# ---------------------------------------------------------------------------
BG = "#F5F7FB"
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
FONT_FAMILY = "Microsoft YaHei UI"

CHECK_OFF = "☐"
CHECK_ON = "☑"
LOADING_TEXT = "计算中…"

COLUMNS = ("check", "name", "type", "size", "created", "modified", "file_count")


def fnt(size: int = 10, bold: bool = False) -> font.Font:
    """统一创建界面字体。"""
    return font.Font(
        family=FONT_FAMILY,
        size=size,
        weight="bold" if bold else "normal",
    )


def norm_path(path: str) -> str:
    """规范化路径字符串，便于作为 Treeview 的 iid 与集合键。"""
    if not path:
        return ""
    return os.path.normpath(path.strip())


def fmt_time(value: Any) -> str:
    """将时间戳格式化为 YYYY-MM-DD HH:MM；无法解析时显示占位符。"""
    if value is None or value == "":
        return "—"
    if isinstance(value, str):
        return value
    try:
        return time.strftime("%Y-%m-%d %H:%M", time.localtime(float(value)))
    except (TypeError, ValueError, OSError, OverflowError):
        return "—"


def fmt_size(size: Any, partial: bool = False) -> str:
    """调用核心库的 format_size，并在部分统计结果后追加提示。"""
    try:
        text = core.format_size(size)
    except Exception:
        text = "—"
    return text + (" (部分)" if partial else "")


def rel_of(path: str, root: str) -> str:
    """计算选中项相对浏览根目录的路径。"""
    try:
        return os.path.relpath(path, root)
    except ValueError:
        return os.path.basename(path)


def is_inside(child: str, parent: str) -> bool:
    """判断 child 是否位于 parent 之内（含相等），用于防止目标目录与源目录冲突。"""
    try:
        common = os.path.commonpath([os.path.abspath(child), os.path.abspath(parent)])
        return os.path.normcase(common) == os.path.normcase(os.path.abspath(parent))
    except ValueError:
        return False


def safe_str(value: Any) -> str:
    """将任意状态值转为可显示文本。"""
    if value is None:
        return "—"
    return str(value)


class App(tk.Tk):
    """通用磁盘内容迁移工具主窗口。"""

    def __init__(self) -> None:
        super().__init__()
        if core is None:
            raise ImportError(
                "无法导入核心库 migrate_core：请确认 migrate_core.py 与本文件位于同一目录。"
                + (f" 原始错误：{CORE_IMPORT_ERROR}" if CORE_IMPORT_ERROR else "")
            )

        self.title(f"{core.APP_NAME} v{core.APP_VERSION}")
        self.geometry("1180x760")
        self.minsize(1020, 680)
        self.configure(bg=BG)

        # 线程间通信与状态
        self.msg_queue: "queue.Queue[tuple]" = queue.Queue()
        self.busy = False
        self.disks: list[Any] = []
        self.entries: dict[str, Any] = {}          # iid(绝对路径) -> EntryInfo
        self.checked: set[str] = set()             # 已勾选的绝对路径
        self.lazy_loaded: set[str] = set()         # 已懒加载子层的文件夹
        self.loading: set[str] = set()             # 正在懒加载的文件夹
        self.current_root = ""
        self.sort_key = "name"
        self.sort_desc = False

        # 界面变量
        self.var_root = tk.StringVar()
        self.var_disk = tk.StringVar()
        self.var_target = tk.StringVar()
        self.var_target_free = tk.StringVar(value="目标盘可用：—")
        self.var_strategy = tk.StringVar(value=STRATEGY_REWRITE)
        self.var_junction_fallback = tk.BooleanVar(value=True)
        self.var_extra_roots = tk.StringVar()
        self.var_status = tk.StringVar(value="就绪")
        self.var_scan_summary = tk.StringVar(value="尚未扫描")
        self.var_selection_summary = tk.StringVar(value="已选 0 项 · 合计 0 B")
        self.var_dep_summary = tk.StringVar(value="尚未扫描依赖")
        self.var_state = tk.StringVar(value="尚未执行迁移，当前处于原始状态。")

        self._init_style()
        self._build_header()
        self._build_tabs()
        self._start_poller()
        self._refresh_disks(initial=True)

    # -----------------------------------------------------------------------
    # 样式与公共组件
    # -----------------------------------------------------------------------

    def _init_style(self) -> None:
        style = ttk.Style(self)
        style.theme_use("clam")
        style.configure("TNotebook", background=BG, borderwidth=0)
        style.configure("TNotebook.Tab", padding=(16, 9), font=fnt(10, True),
                        background="#E9EEF7", foreground=MUTED, borderwidth=0)
        style.map("TNotebook.Tab",
                  background=[("selected", CARD)],
                  foreground=[("selected", ACCENT)])
        style.configure("TFrame", background=BG)
        style.configure("Card.TFrame", background=CARD, relief="solid", borderwidth=1)
        style.configure("TLabel", background=CARD, foreground=TEXT, font=fnt(10))
        style.configure("Bg.TLabel", background=BG, foreground=TEXT, font=fnt(10))
        style.configure("Muted.TLabel", background=CARD, foreground=MUTED, font=fnt(9))
        style.configure("Title.TLabel", background=CARD, foreground=TEXT, font=fnt(11, True))
        style.configure("Section.TLabel", background=BG, foreground=TEXT, font=fnt(10, True))
        style.configure("TCheckbutton", background=CARD, foreground=TEXT, font=fnt(9))
        style.configure("TRadiobutton", background=CARD, foreground=TEXT, font=fnt(10, True))
        style.configure("TEntry", padding=5)
        style.configure("TCombobox", padding=4)
        style.configure("Treeview", background=CARD, fieldbackground=CARD,
                        foreground=TEXT, font=fnt(9), rowheight=24, borderwidth=0)
        style.configure("Treeview.Heading", background="#EFF3FA", foreground=TEXT,
                        font=fnt(9, True), borderwidth=0)
        style.map("Treeview", background=[("selected", "#DBEAFE")])
        style.configure("TButton", padding=(10, 6), font=fnt(9))
        style.configure("Primary.TButton", padding=(12, 7), font=fnt(9, True),
                        background=ACCENT, foreground="#FFFFFF", borderwidth=0)
        style.map("Primary.TButton", background=[("active", ACCENT_HOVER)])
        style.configure("Danger.TButton", padding=(12, 7), font=fnt(9, True),
                        background="#FEE2E2", foreground=RED, borderwidth=0)
        style.map("Danger.TButton", background=[("active", "#FECACA")])
        style.configure("Horizontal.TProgressbar", background=ACCENT,
                        troughcolor="#E2E8F0", borderwidth=0, thickness=8)

    def _card(self, parent: tk.Widget, **pack_kw) -> ttk.Frame:
        """创建卡片式容器。"""
        frame = ttk.Frame(parent, style="Card.TFrame", padding=12)
        frame.pack(fill="x", padx=14, pady=(10, 0), **pack_kw)
        return frame

    def _button(self, parent: tk.Widget, text: str, command: Callable[[], None],
                primary: bool = False, danger: bool = False, width: int = 0) -> ttk.Button:
        style = "Primary.TButton" if primary else ("Danger.TButton" if danger else "TButton")
        btn = ttk.Button(parent, text=text, command=command, style=style)
        if width:
            btn.configure(width=width)
        return btn

    def _build_header(self) -> None:
        header = tk.Frame(self, bg=HEADER_BG, height=64)
        header.pack(fill="x")
        header.pack_propagate(False)
        tk.Label(header, text=f"  {core.APP_NAME}", bg=HEADER_BG, fg="#FFFFFF",
                 font=fnt(15, True)).pack(side="left", pady=14)
        tk.Label(header, text="   浏览目录 · 保持相对结构 · 安全迁移与一键回滚",
                 bg=HEADER_BG, fg=HEADER_SUB, font=fnt(9)).pack(side="left", pady=18)
        self.header_badge = tk.Label(header, text="就绪", bg=HEADER_BG, fg="#38BDF8",
                                     font=fnt(10, True))
        self.header_badge.pack(side="right", padx=18)

    def _build_tabs(self) -> None:
        self.notebook = ttk.Notebook(self)
        self.notebook.pack(fill="both", expand=True, pady=(8, 0))
        self.tab_browse = ttk.Frame(self.notebook)
        self.tab_deps = ttk.Frame(self.notebook)
        self.tab_log = ttk.Frame(self.notebook)
        self.tab_verify = ttk.Frame(self.notebook)
        for tab, title in ((self.tab_browse, "① 浏览与选择"),
                           (self.tab_deps, "② 依赖检测"),
                           (self.tab_log, "③ 执行与日志"),
                           (self.tab_verify, "④ 验证 / 回滚 / 清理")):
            self.notebook.add(tab, text=title)
        self._build_browse_tab()
        self._build_deps_tab()
        self._build_log_tab()
        self._build_verify_tab()

    # -----------------------------------------------------------------------
    # ① 浏览与选择
    # -----------------------------------------------------------------------

    def _build_browse_tab(self) -> None:
        # 顶部：浏览根目录、磁盘下拉与扫描按钮
        card = self._card(self.tab_browse)
        row1 = ttk.Frame(card, style="Card.TFrame")
        row1.pack(fill="x")
        tk.Label(row1, text="浏览根目录", font=fnt(10, True)).pack(side="left")
        ttk.Entry(row1, textvariable=self.var_root).pack(
            side="left", fill="x", expand=True, padx=(10, 8))
        self._button(row1, "浏览文件夹…", self._browse_root, width=13).pack(side="left", padx=(0, 8))
        self.btn_scan = self._button(row1, "扫描当前层", self._start_scan_root,
                                     primary=True, width=13)
        self.btn_scan.pack(side="left")

        row2 = ttk.Frame(card, style="Card.TFrame")
        row2.pack(fill="x", pady=(8, 0))
        tk.Label(row2, text="磁盘选择", font=fnt(10, True)).pack(side="left")
        self.combo_disk = ttk.Combobox(row2, textvariable=self.var_disk,
                                       state="readonly", width=66)
        self.combo_disk.pack(side="left", padx=(10, 8))
        self.combo_disk.bind("<<ComboboxSelected>>", lambda _e: self._on_disk_selected())
        self.btn_refresh_disks = self._button(row2, "刷新磁盘", self._refresh_disks, width=11)
        self.btn_refresh_disks.pack(side="left", padx=(0, 12))
        ttk.Label(row2, textvariable=self.var_scan_summary, style="Muted.TLabel").pack(side="left")

        # 中央：目录树（默认仅一层，展开文件夹时懒加载下一层）
        tree_card = self._card(self.tab_browse)
        tree_card.pack(fill="both", expand=True)
        toolbar = ttk.Frame(tree_card, style="Card.TFrame")
        toolbar.pack(fill="x")
        tk.Label(toolbar, text="目录内容（文件夹可展开懒加载）",
                 font=fnt(10, True)).pack(side="left")
        self.btn_select_all = self._button(toolbar, "全选当前层", self._select_current_level)
        self.btn_select_all.pack(side="right", padx=(6, 0))
        self.btn_clear_checks = self._button(toolbar, "清空勾选", self._clear_checks)
        self.btn_clear_checks.pack(side="right", padx=(6, 0))
        self.btn_sort = self._button(toolbar, "排序：名称 ↑", self._toggle_sort)
        self.btn_sort.pack(side="right", padx=(6, 0))

        tree_frame = ttk.Frame(tree_card, style="Card.TFrame")
        tree_frame.pack(fill="both", expand=True, pady=(8, 0))
        self.entry_tree = ttk.Treeview(
            tree_frame,
            columns=COLUMNS,
            show="tree headings",
            height=8,
            selectmode="extended",
        )
        # #0 为展开箭头列，不显示标题
        self.entry_tree.column("#0", width=22, stretch=False)
        self.entry_tree.heading("#0", text="")
        headings = {
            "check": ("勾选", 48, "center"),
            "name": ("名称", 290, "w"),
            "type": ("类型", 68, "center"),
            "size": ("大小", 110, "e"),
            "created": ("创建时间", 130, "center"),
            "modified": ("修改时间", 130, "center"),
            "file_count": ("文件数", 76, "e"),
        }
        for key, (title, width, anchor) in headings.items():
            self.entry_tree.heading(key, text=title)
            self.entry_tree.column(key, width=width, anchor=anchor, stretch=(key == "name"))
        self.entry_tree.pack(side="left", fill="both", expand=True)
        tree_scroll = ttk.Scrollbar(tree_frame, orient="vertical",
                                    command=self.entry_tree.yview)
        self.entry_tree.configure(yscrollcommand=tree_scroll.set)
        tree_scroll.pack(side="right", fill="y")
        self.entry_tree.bind("<Button-1>", self._on_tree_click)
        self.entry_tree.bind("<<TreeviewOpen>>", self._on_tree_open)

        # 底部：已选项目与目标映射预览
        sel_card = self._card(self.tab_browse)
        sel_bar = ttk.Frame(sel_card, style="Card.TFrame")
        sel_bar.pack(fill="x")
        tk.Label(sel_bar, text="已选项目（相对结构保持不变）",
                 font=fnt(10, True)).pack(side="left")
        ttk.Label(sel_bar, textvariable=self.var_selection_summary,
                  style="Muted.TLabel").pack(side="right")
        sel_frame = ttk.Frame(sel_card, style="Card.TFrame")
        sel_frame.pack(fill="x", pady=(6, 0))
        self.sel_tree = ttk.Treeview(sel_frame, columns=("relative", "size", "mapping"),
                                     show="headings", height=3)
        self.sel_tree.heading("relative", text="相对路径")
        self.sel_tree.heading("size", text="大小")
        self.sel_tree.heading("mapping", text="迁移映射（旧路径 → 新路径）")
        self.sel_tree.column("relative", width=170, anchor="w")
        self.sel_tree.column("size", width=95, anchor="e")
        self.sel_tree.column("mapping", width=760, anchor="w", stretch=True)
        self.sel_tree.pack(side="left", fill="both", expand=True)
        sel_scroll = ttk.Scrollbar(sel_frame, orient="vertical", command=self.sel_tree.yview)
        self.sel_tree.configure(yscrollcommand=sel_scroll.set)
        sel_scroll.pack(side="right", fill="y")

        # 目标目录、迁移策略与操作按钮
        plan_card = self._card(self.tab_browse)
        target_row = ttk.Frame(plan_card, style="Card.TFrame")
        target_row.pack(fill="x")
        tk.Label(target_row, text="目标新目录", font=fnt(10, True)).pack(side="left")
        ttk.Entry(target_row, textvariable=self.var_target).pack(
            side="left", fill="x", expand=True, padx=(10, 8))
        self._button(target_row, "浏览…", self._browse_target, width=8).pack(
            side="left", padx=(0, 10))
        ttk.Label(target_row, textvariable=self.var_target_free,
                  style="Muted.TLabel").pack(side="left")

        strategy_row = ttk.Frame(plan_card, style="Card.TFrame")
        strategy_row.pack(fill="x", pady=(8, 0))
        tk.Label(strategy_row, text="迁移策略", font=fnt(10, True)).pack(
            side="left", anchor="n", pady=2)
        right = ttk.Frame(strategy_row, style="Card.TFrame")
        right.pack(side="left", fill="x", expand=True, padx=(10, 0))
        ttk.Radiobutton(
            right,
            text="统一更改引用（推荐）：自动检测依赖并改写注册表 / 环境变量 / 配置文件",
            variable=self.var_strategy,
            value=STRATEGY_REWRITE,
            command=self._on_strategy_changed,
        ).pack(anchor="w")
        fallback_row = ttk.Frame(right, style="Card.TFrame")
        fallback_row.pack(anchor="w", padx=(24, 0))
        self.chk_junction = ttk.Checkbutton(
            fallback_row,
            text="同时保留 Junction / 快捷方式兜底",
            variable=self.var_junction_fallback,
        )
        self.chk_junction.pack(anchor="w")
        ttk.Radiobutton(
            right,
            text="原位置保留快捷方式 / Junction（备选）：不改写引用，原位置留快捷方式或目录联接",
            variable=self.var_strategy,
            value=STRATEGY_JUNCTION,
            command=self._on_strategy_changed,
        ).pack(anchor="w", pady=(2, 0))

        action_row = ttk.Frame(plan_card, style="Card.TFrame")
        action_row.pack(fill="x", pady=(8, 0))
        ttk.Label(action_row,
                  text="安全提示：迁移前请先关闭依赖程序（IDE、终端、占用相关文件的软件）；示例路径 <盘符>\\<目录名>。",
                  style="Muted.TLabel").pack(side="left")
        self.btn_scan_deps = self._button(action_row, "扫描依赖", self._start_scan_deps, width=12)
        self.btn_scan_deps.pack(side="right", padx=(8, 0))
        self.btn_migrate = self._button(action_row, "开始迁移", self._start_migrate,
                                        primary=True, width=14)
        self.btn_migrate.pack(side="right")
        self._on_strategy_changed()

    # -----------------------------------------------------------------------
    # ② 依赖检测
    # -----------------------------------------------------------------------

    def _build_deps_tab(self) -> None:
        card = self._card(self.tab_deps)
        card.pack(fill="both", expand=True)
        bar = ttk.Frame(card, style="Card.TFrame")
        bar.pack(fill="x")
        tk.Label(bar, text="旧路径引用扫描", font=fnt(11, True)).pack(side="left")
        self.btn_rescan_deps = self._button(bar, "重新扫描", self._start_scan_deps,
                                            primary=True, width=12)
        self.btn_rescan_deps.pack(side="right")
        ttk.Label(bar, textvariable=self.var_dep_summary,
                  style="Muted.TLabel").pack(side="right", padx=(0, 12))

        extra = ttk.Frame(card, style="Card.TFrame")
        extra.pack(fill="x", pady=(8, 0))
        tk.Label(extra, text="额外扫描根目录（可选，多个用分号分隔）",
                 font=fnt(9)).pack(side="left")
        ttk.Entry(extra, textvariable=self.var_extra_roots).pack(
            side="left", fill="x", expand=True, padx=(8, 8))
        self._button(extra, "浏览…", self._browse_extra_root, width=8).pack(side="left")

        self.dep_tree = ttk.Treeview(card, columns=("kind", "count", "path", "snippet"),
                                     show="headings", height=15)
        for key, title, width, anchor in (
            ("kind", "类别", 110, "w"),
            ("count", "命中数", 75, "center"),
            ("path", "位置", 460, "w"),
            ("snippet", "片段", 400, "w"),
        ):
            self.dep_tree.heading(key, text=title)
            self.dep_tree.column(key, width=width, anchor=anchor, stretch=(key in ("path", "snippet")))
        self.dep_tree.pack(fill="both", expand=True, pady=(8, 0))
        dep_scroll = ttk.Scrollbar(card, orient="vertical", command=self.dep_tree.yview)
        self.dep_tree.configure(yscrollcommand=dep_scroll.set)
        dep_scroll.pack(side="right", fill="y")

        ttk.Label(card,
                  text="策略说明：①「统一更改引用」直接改写注册表、环境变量与配置文件中的旧路径，并可选保留 Junction 兜底；"
                       "②「原位置保留快捷方式 / Junction」不改写引用，通过目录联接或快捷方式把旧路径透明转发到新位置。",
                  style="Muted.TLabel", justify="left", wraplength=1080).pack(
            anchor="w", pady=(8, 0))

    # -----------------------------------------------------------------------
    # ③ 执行与日志
    # -----------------------------------------------------------------------

    def _build_log_tab(self) -> None:
        card = self._card(self.tab_log)
        card.pack(fill="both", expand=True)
        top = ttk.Frame(card, style="Card.TFrame")
        top.pack(fill="x")
        tk.Label(top, textvariable=self.var_status, font=fnt(10, True)).pack(side="left")
        self._button(top, "清空显示", self._clear_log, width=10).pack(side="right")

        self.progress = ttk.Progressbar(card, orient="horizontal",
                                        mode="determinate", maximum=100)
        self.progress.pack(fill="x", pady=(10, 6))

        self.log_text = tk.Text(card, height=24, wrap="word", bg=LOG_BG, fg=LOG_FG,
                                font=("Consolas", 10), insertbackground="#FFFFFF",
                                relief="flat", padx=12, pady=10)
        self.log_text.pack(fill="both", expand=True)
        for tag, color in (("info", "#CBD5E1"), ("ok", "#4ADE80"),
                           ("warn", "#FBBF24"), ("error", "#F87171")):
            self.log_text.tag_configure(tag, foreground=color)
        self.log_text.configure(state="disabled")
        ttk.Label(card, text=f"日志文件：{core.LOG_FILE}",
                  style="Muted.TLabel").pack(anchor="w", pady=(6, 0))

    # -----------------------------------------------------------------------
    # ④ 验证 / 回滚 / 清理
    # -----------------------------------------------------------------------

    def _build_verify_tab(self) -> None:
        card = self._card(self.tab_verify)
        tk.Label(card, text="迁移状态", font=fnt(11, True)).pack(anchor="w")
        ttk.Label(card, textvariable=self.var_state, style="Muted.TLabel",
                  justify="left", wraplength=1080).pack(anchor="w", pady=(6, 8))
        self.btn_refresh_state = self._button(card, "刷新状态", self._refresh_state, width=12)
        self.btn_refresh_state.pack(anchor="w")

        verify_card = self._card(self.tab_verify)
        verify_card.pack(fill="both", expand=True)
        bar = ttk.Frame(verify_card, style="Card.TFrame")
        bar.pack(fill="x")
        tk.Label(bar, text="运行体检（根据当前迁移计划逐项验证）",
                 font=fnt(11, True)).pack(side="left")
        self.btn_verify = self._button(bar, "运行体检", self._start_verify,
                                       primary=True, width=12)
        self.btn_verify.pack(side="right")
        self.verify_tree = ttk.Treeview(verify_card, columns=("ok", "name", "detail"),
                                        show="headings", height=10)
        self.verify_tree.heading("ok", text="结果")
        self.verify_tree.heading("name", text="检查项")
        self.verify_tree.heading("detail", text="详情")
        self.verify_tree.column("ok", width=85, anchor="center")
        self.verify_tree.column("name", width=240, anchor="w")
        self.verify_tree.column("detail", width=700, anchor="w", stretch=True)
        self.verify_tree.pack(fill="both", expand=True, pady=(8, 0))
        self.verify_tree.tag_configure("ok", foreground=GREEN)
        self.verify_tree.tag_configure("bad", foreground=RED)
        verify_scroll = ttk.Scrollbar(verify_card, orient="vertical",
                                      command=self.verify_tree.yview)
        self.verify_tree.configure(yscrollcommand=verify_scroll.set)
        verify_scroll.pack(side="right", fill="y")

        action_card = self._card(self.tab_verify)
        tk.Label(action_card, text="恢复与清理", font=fnt(11, True)).pack(anchor="w")
        ttk.Label(action_card,
                  text="回滚会恢复原路径、引用配置与目录结构；清理仅把旧备份移入回收站，"
                       "清空回收站后将无法恢复，请务必先运行体检确认新位置稳定可用。",
                  style="Muted.TLabel", justify="left", wraplength=1080).pack(anchor="w", pady=(6, 8))
        ops = ttk.Frame(action_card, style="Card.TFrame")
        ops.pack(fill="x")
        self.btn_rollback = self._button(ops, "一键回滚", self._start_rollback, width=14)
        self.btn_rollback.pack(side="left", padx=(0, 10))
        self.btn_resync = self._button(ops, "重新同步引用", self._start_resync, width=16)
        self.btn_resync.pack(side="left", padx=(0, 10))
        self.btn_cleanup = self._button(ops, "清理旧备份到回收站", self._start_cleanup,
                                        danger=True, width=22)
        self.btn_cleanup.pack(side="left")

    # -----------------------------------------------------------------------
    # 消息泵与线程任务框架
    # -----------------------------------------------------------------------

    def _post(self, kind: str, *payload: Any) -> None:
        """工作线程向主线程投递消息的唯一入口。"""
        self.msg_queue.put((kind,) + payload)

    def _log(self, message: str, level: str = "info") -> None:
        """供核心库与界面共用的日志回调，不直接操作 Tk 控件。"""
        normalized = str(level or "info").lower()
        normalized = {"success": "ok", "warning": "warn"}.get(normalized, normalized)
        if normalized not in ("info", "ok", "warn", "error"):
            normalized = "info"
        self._post("log", str(message), normalized)

    def _progress(self, *args: Any) -> None:
        """兼容核心库可能采用的多种进度回调签名。"""
        desc = ""
        current: Optional[float] = None
        total: Optional[float] = None
        if len(args) == 3:
            current, total, desc = args
        elif len(args) == 2:
            first, second = args
            if isinstance(first, (int, float)) and isinstance(second, (int, float)):
                current, total = float(first), float(second)
            else:
                desc = str(second)
                if isinstance(first, (int, float)):
                    current = float(first)
        elif len(args) == 1:
            desc = str(args[0])
        self._post("progress", current, total, desc)

    def _start_poller(self) -> None:
        """每 80ms 把队列中的消息同步到主线程控件。"""

        def poll() -> None:
            try:
                while True:
                    item = self.msg_queue.get_nowait()
                    self._handle_message(item)
            except queue.Empty:
                pass
            self.after(80, poll)

        poll()

    def _handle_message(self, item: tuple) -> None:
        kind = item[0]
        if kind == "log":
            _, message, level = item
            tag = level if level in ("info", "ok", "warn", "error") else "info"
            self.log_text.configure(state="normal")
            self.log_text.insert("end", f"[{tag.upper()}] {message}\n", tag)
            self.log_text.see("end")
            self.log_text.configure(state="disabled")
        elif kind == "progress":
            _, current, total, desc = item
            if total is not None and total > 0:
                self.progress.configure(mode="determinate", maximum=total)
                value = min(max(current or 0, 0), total)
                self.progress["value"] = value
                text = f"{int(value)}/{int(total)}  {desc}" if desc else f"{int(value)}/{int(total)}"
            elif current is not None and current > 0:
                percent = current if current > 1 else current * 100
                self.progress.configure(mode="determinate", maximum=100)
                self.progress["value"] = min(percent, 100)
                text = f"{int(min(percent, 100))}%  {desc}"
            else:
                self.progress.configure(mode="indeterminate")
                if desc:
                    self.progress.start(12)
                text = desc
            if text:
                self.var_status.set(text)
                self.header_badge.configure(text=text[:24])
        elif kind == "disks":
            self._apply_disks(item[1])
        elif kind == "entries":
            _, root, entries, error = item
            self._apply_root_entries(root, entries, error)
        elif kind == "children":
            _, parent, entries, error = item
            self._apply_children(parent, entries, error)
        elif kind == "deps":
            _, hits, error = item
            self._apply_deps(hits, error)
        elif kind == "verify":
            _, results, error = item
            self._apply_verify(results, error)
        elif kind == "state":
            self._apply_state(item[1])
        elif kind == "done":
            _, action, error, detail = item
            self.busy = False
            self._update_buttons()
            if error:
                self.var_status.set(f"{action}失败：{error}")
                self.header_badge.configure(text="出错")
                self._log(f"{action}失败：{detail}", "error")
                messagebox.showerror(f"{action}失败", error)
            else:
                self.var_status.set(f"{action}完成")
                self.header_badge.configure(text="就绪")
                self._log(f"{action}完成。", "ok")
                self._refresh_state()
                if action == "迁移":
                    self._after_migrate()
            self.progress.stop()
            if self.progress["mode"] == "indeterminate":
                self.progress.configure(mode="determinate")

    def _run_task(self, action: str, func: Callable[[], None]) -> None:
        """在后台线程执行耗时操作，期间禁用操作按钮防止重复提交。"""
        if self.busy:
            return
        self.busy = True
        self._update_buttons()
        self.var_status.set(f"正在{action}…")
        self.header_badge.configure(text=f"正在{action}")

        def worker() -> None:
            try:
                func()
                self._post("done", action, None, "")
            except Exception as exc:
                self._post("done", action, str(exc), traceback.format_exc())

        threading.Thread(target=worker, daemon=True).start()

    def _action_widgets(self) -> list[tk.Widget]:
        """返回需要在忙碌期间禁用的按钮列表。"""
        return [
            self.btn_scan, self.btn_refresh_disks, self.btn_select_all,
            self.btn_clear_checks, self.btn_sort, self.btn_scan_deps,
            self.btn_migrate, self.btn_rescan_deps, self.btn_verify,
            self.btn_refresh_state, self.btn_rollback, self.btn_resync,
            self.btn_cleanup,
        ]

    def _update_buttons(self) -> None:
        state = "disabled" if self.busy else "normal"
        for widget in self._action_widgets():
            widget.configure(state=state)

    # -----------------------------------------------------------------------
    # 磁盘、根目录与懒加载
    # -----------------------------------------------------------------------

    def _refresh_disks(self, initial: bool = False) -> None:
        def worker() -> None:
            try:
                disks = core.list_disks()
                self._post("disks", disks)
            except Exception as exc:
                self._post("done", "读取磁盘", str(exc), traceback.format_exc())

        if initial:
            worker()
        else:
            self._run_task("刷新磁盘", worker)

    def _apply_disks(self, disks: list) -> None:
        self.disks = list(disks)
        labels: list[str] = []
        for disk in self.disks:
            label = getattr(disk, "label", "") or ""
            suffix = f"  [{label}]" if label else ""
            labels.append(
                f"{disk.letter}  可用 {fmt_size(disk.free)} / 总 {fmt_size(disk.total)}{suffix}"
            )
        self.combo_disk["values"] = labels
        if labels:
            self.combo_disk.current(0)
            if not self.var_root.get().strip():
                first_letter = self.disks[0].letter.rstrip("\\/") + os.sep
                self.var_root.set(first_letter)
                self._suggest_target(first_letter)
        else:
            self.var_disk.set("")

    def _disk_letter_of(self, path: str) -> str:
        try:
            drive = os.path.splitdrive(os.path.abspath(path))[0]
            return (drive + os.sep).upper() if drive else ""
        except Exception:
            return ""

    def _suggest_target(self, root: str) -> None:
        """自动给出一个空间充足且与源盘不同的目标盘建议（不含真实路径）。"""
        root_letter = self._disk_letter_of(root).upper()
        candidates = [d for d in self.disks
                      if d.letter.rstrip("\\/").upper() != root_letter.rstrip("\\/").upper()]
        if candidates:
            best = max(candidates, key=lambda d: d.free)
            suggestion = os.path.join(best.letter.rstrip("\\/") + os.sep, "MigratedItems")
        else:
            suggestion = os.path.join(root_letter or os.sep, "MigratedItems")
        self.var_target.set(suggestion)
        self._refresh_target_free()

    def _refresh_target_free(self) -> None:
        target = self.var_target.get().strip()
        if not target:
            self.var_target_free.set("目标盘可用：—")
            return
        try:
            self.var_target_free.set(
                f"目标盘可用：{fmt_size(core.get_drive_free_bytes(target))}"
            )
        except Exception:
            self.var_target_free.set("目标盘可用：—")

    def _browse_root(self) -> None:
        chosen = filedialog.askdirectory(title="选择要浏览的根目录")
        if chosen:
            self.var_root.set(os.path.normpath(chosen))
            self._suggest_target(chosen)
            self._start_scan_root()

    def _browse_target(self) -> None:
        chosen = filedialog.askdirectory(title="选择目标父目录")
        if chosen:
            self.var_target.set(os.path.normpath(chosen))
            self._refresh_target_free()
            self._refresh_selected_list()

    def _on_disk_selected(self) -> None:
        idx = self.combo_disk.current()
        if 0 <= idx < len(self.disks):
            letter = self.disks[idx].letter.rstrip("\\/") + os.sep
            self.var_root.set(letter)
            self._suggest_target(letter)
            self._start_scan_root()

    def _start_scan_root(self) -> None:
        root = self.var_root.get().strip()
        if not root or not os.path.isdir(root):
            messagebox.showwarning("目录无效", "请选择一个有效的浏览根目录。")
            return
        root = norm_path(root)
        self.var_root.set(root)
        self.notebook.select(self.tab_browse)
        self._refresh_target_free()

        def worker() -> None:
            try:
                entries = core.list_entries(root)
                self._post("entries", root, entries, None)
                self._log(f"已扫描根目录一层，共 {len(entries)} 项。", "ok")
            except Exception as exc:
                self._post("entries", root, [], str(exc))
                self._log(f"扫描目录失败：{exc}", "error")

        self._run_task("扫描当前层", worker)

    def _apply_root_entries(self, root: str, entries: list, error: Optional[str]) -> None:
        if error:
            self.var_scan_summary.set(f"扫描失败：{error}")
            return
        changed_root = norm_path(root) != self.current_root
        self.current_root = norm_path(root)
        if changed_root:
            self.checked.clear()
            self.lazy_loaded.clear()
            self.loading.clear()
        self.entries.clear()
        self.entry_tree.delete(*self.entry_tree.get_children())
        for entry in entries:
            self._insert_entry("", entry)
        self._sort_entry_tree()
        self.var_scan_summary.set(f"已加载 {len(entries)} 项 · 勾选 {len(self.checked)} 项")
        self._refresh_selected_list()

    def _insert_entry(self, parent: str, entry: Any) -> str:
        """把一条 EntryInfo 插入目录树；文件夹附加占位子节点以显示展开箭头。"""
        iid = norm_path(entry.path)
        self.entries[iid] = entry
        size_text = fmt_size(entry.size, bool(getattr(entry, "size_partial", False)))
        count_text = (str(entry.file_count) if entry.is_dir else "—")
        values = (
            CHECK_ON if iid in self.checked else CHECK_OFF,
            entry.name,
            "文件夹" if entry.is_dir else "文件",
            size_text,
            fmt_time(entry.created),
            fmt_time(entry.modified),
            count_text,
        )
        self.entry_tree.insert(parent, "end", iid=iid, values=values, open=False)
        if entry.is_dir:
            # 占位子节点让 Treeview 出现展开箭头，展开前显示「计算中…」
            self.entry_tree.insert(
                iid, "end", iid=f"{iid}::__loading__",
                values=("", LOADING_TEXT, "", "", "", "", ""),
            )
        return iid

    def _on_tree_click(self, event: tk.Event) -> None:
        """点击「勾选」列切换勾选状态。"""
        column = self.entry_tree.identify_column(event.x)
        row = self.entry_tree.identify_row(event.y)
        if column != "#1" or not row or row not in self.entries:
            return
        if row in self.checked:
            self.checked.remove(row)
            mark = CHECK_OFF
        else:
            self.checked.add(row)
            mark = CHECK_ON
        values = list(self.entry_tree.item(row, "values"))
        values[0] = mark
        self.entry_tree.item(row, values=values)
        self._refresh_selected_list()

    def _on_tree_open(self, event: tk.Event) -> None:
        """展开文件夹时后台懒加载下一层条目。"""
        iid = self.entry_tree.focus()
        if iid not in self.entries:
            selected = self.entry_tree.selection()
            iid = selected[0] if selected else ""
        entry = self.entries.get(iid)
        if not entry or not entry.is_dir:
            return
        if iid in self.lazy_loaded or iid in self.loading:
            return
        self.loading.add(iid)
        # 确保占位行显示「计算中…」
        placeholder = f"{iid}::__loading__"
        if self.entry_tree.exists(placeholder):
            values = list(self.entry_tree.item(placeholder, "values"))
            values[1] = LOADING_TEXT
            self.entry_tree.item(placeholder, values=values)
        else:
            self.entry_tree.insert(iid, "end", iid=placeholder,
                                   values=("", LOADING_TEXT, "", "", "", "", ""))

        def worker() -> None:
            try:
                children = core.list_entries(entry.path)
                self._post("children", iid, children, None)
            except Exception as exc:
                self._post("children", iid, [], str(exc))
                self._log(f"加载子目录失败：{exc}", "error")

        threading.Thread(target=worker, daemon=True).start()

    def _apply_children(self, parent: str, entries: list, error: Optional[str]) -> None:
        self.loading.discard(parent)
        placeholder = f"{parent}::__loading__"
        if self.entry_tree.exists(placeholder):
            self.entry_tree.delete(placeholder)
        if error:
            if self.entry_tree.exists(parent):
                self.entry_tree.insert(
                    parent, "end", iid=f"{parent}::__error__",
                    values=("", f"读取失败：{error}", "", "", "", "", ""),
                )
            return
        self.lazy_loaded.add(parent)
        if not self.entry_tree.exists(parent):
            return
        for entry in entries:
            self._insert_entry(parent, entry)
        self._sort_children(parent)
        self.var_scan_summary.set(
            f"已加载 {len(self.entry_tree.get_children(''))} 个顶层项 · 勾选 {len(self.checked)} 项"
        )

    def _select_current_level(self) -> None:
        """全选当前根目录一层条目。"""
        for iid in self.entry_tree.get_children(""):
            if iid not in self.entries:
                continue
            self.checked.add(iid)
            values = list(self.entry_tree.item(iid, "values"))
            values[0] = CHECK_ON
            self.entry_tree.item(iid, values=values)
        self._refresh_selected_list()

    def _clear_checks(self) -> None:
        """清空所有勾选（含已展开的层级）。"""
        self.checked.clear()
        for iid in self.entries:
            if self.entry_tree.exists(iid):
                values = list(self.entry_tree.item(iid, "values"))
                values[0] = CHECK_OFF
                self.entry_tree.item(iid, values=values)
        self._refresh_selected_list()

    def _toggle_sort(self) -> None:
        """按名称/大小切换顶层条目排序方向。"""
        if self.sort_key == "name":
            self.sort_key = "size"
            self.sort_desc = True
        else:
            self.sort_key = "name"
            self.sort_desc = False
        self.btn_sort.configure(text=f"排序：{'名称' if self.sort_key == 'name' else '大小'} "
                                     f"{'↓' if self.sort_desc else '↑'}")
        for parent in self.entry_tree.get_children(""):
            self._sort_children(parent)

    def _sort_children(self, parent: str) -> None:
        """按当前排序键重排指定父节点下的真实条目（保留懒加载子节点）。"""
        children = [c for c in self.entry_tree.get_children(parent) if c in self.entries]
        if self.sort_key == "name":
            children.sort(key=lambda iid: self.entries[iid].name.lower(),
                          reverse=self.sort_desc)
        else:
            children.sort(key=lambda iid: float(getattr(self.entries[iid], "size", 0) or 0),
                          reverse=self.sort_desc)
        for index, iid in enumerate(children):
            self.entry_tree.move(iid, parent, index)

    def _sort_entry_tree(self) -> None:
        for parent in self.entry_tree.get_children(""):
            self._sort_children(parent)

    # -----------------------------------------------------------------------
    # 已选项目与迁移计划
    # -----------------------------------------------------------------------

    def _selected_entries(self) -> list[Any]:
        """返回按勾选顺序排列的 EntryInfo 列表。"""
        return [self.entries[iid] for iid in sorted(self.checked) if iid in self.entries]

    def _refresh_selected_list(self) -> None:
        self.sel_tree.delete(*self.sel_tree.get_children())
        root = self.current_root
        target_root = self.var_target.get().strip()
        total = 0
        items = self._selected_entries()
        for entry in items:
            rel = rel_of(entry.path, root) if root else entry.name
            size = int(getattr(entry, "size", 0) or 0)
            total += size
            new_path = os.path.join(target_root, rel) if target_root else "<目标新目录>\\" + rel
            self.sel_tree.insert(
                "", "end",
                values=(rel, fmt_size(size, bool(getattr(entry, "size_partial", False))),
                        f"{entry.path}  →  {new_path}"),
            )
        self.var_selection_summary.set(
            f"已选 {len(items)} 项 · 合计 {fmt_size(total)}"
            + ("（含部分统计）" if any(getattr(e, "size_partial", False) for e in items) else "")
        )
        if self.var_scan_summary.get().startswith("已加载"):
            self.var_scan_summary.set(
                f"已加载 {len(self.entry_tree.get_children(''))} 个顶层项 · 勾选 {len(self.checked)} 项"
            )

    def _on_strategy_changed(self) -> None:
        """统一更改引用策略下才允许勾选兜底选项。"""
        self.chk_junction.configure(
            state="normal" if self.var_strategy.get() == STRATEGY_REWRITE else "disabled"
        )

    def _build_plan(self) -> Any:
        """根据当前界面构造 MigrationPlan。"""
        root = norm_path(self.var_root.get())
        target_root = norm_path(self.var_target.get())
        selections = [
            core.SelectionItem(
                source=norm_path(entry.path),
                relative=rel_of(entry.path, root),
                is_dir=bool(entry.is_dir),
            )
            for entry in self._selected_entries()
        ]
        rewrite = self.var_strategy.get() == STRATEGY_REWRITE
        create_junction = bool(self.var_junction_fallback.get()) if rewrite else True
        return core.MigrationPlan(
            root=root,
            target_root=target_root,
            selections=selections,
            strategy=self.var_strategy.get(),
            create_junction=create_junction,
            rewrite_refs=rewrite,
            extra_roots=self._extra_roots_for_scan() or [],
        )

    def _plan_pairs(self, plan: Any) -> list[tuple[str, str]]:
        """优先使用 plan.pairs()，并兼容不同返回元素形态；失败时按相对路径推算。"""
        pairs: list[tuple[str, str]] = []
        try:
            raw_pairs = list(plan.pairs())
            for item in raw_pairs:
                if isinstance(item, (tuple, list)) and len(item) >= 2:
                    pairs.append((str(item[0]), str(item[1])))
                elif hasattr(item, "source") and hasattr(item, "target"):
                    pairs.append((str(item.source), str(item.target)))
                elif hasattr(item, "old") and hasattr(item, "new"):
                    pairs.append((str(item.old), str(item.new)))
        except Exception:
            pairs = []
        if pairs:
            return pairs
        for selection in getattr(plan, "selections", []) or []:
            old = str(selection.source)
            new = os.path.join(plan.target_root, selection.relative)
            pairs.append((old, new))
        return pairs

    # -----------------------------------------------------------------------
    # 依赖检测
    # -----------------------------------------------------------------------

    def _old_paths_for_scan(self) -> list[str]:
        selected = [norm_path(e.path) for e in self._selected_entries()]
        return selected or ([self.current_root] if self.current_root else [])

    def _extra_roots_for_scan(self) -> Optional[list[str]]:
        raw = self.var_extra_roots.get().strip()
        if not raw:
            return None
        return [norm_path(part) for part in raw.replace(";", "｜").split("｜") if part.strip()]

    def _browse_extra_root(self) -> None:
        chosen = filedialog.askdirectory(title="选择额外扫描根目录")
        if chosen:
            current = self.var_extra_roots.get().strip()
            self.var_extra_roots.set(
                (current + " ; " if current else "") + os.path.normpath(chosen)
            )

    def _start_scan_deps(self) -> None:
        old_paths = self._old_paths_for_scan()
        if not old_paths:
            messagebox.showinfo("扫描依赖", "请先浏览并勾选要迁移的项目，或扫描一个根目录。")
            return
        extra_roots = self._extra_roots_for_scan()
        self.notebook.select(self.tab_deps)
        self.var_dep_summary.set("正在扫描依赖…")

        def worker() -> None:
            try:
                hits = core.scan_dependencies(old_paths, extra_roots=extra_roots)
                self._post("deps", hits, None)
                self._log(f"依赖扫描完成，共命中 {len(hits)} 处引用。", "ok")
            except Exception as exc:
                self._post("deps", [], str(exc))
                self._log(f"依赖扫描失败：{exc}", "error")

        self._run_task("扫描依赖", worker)

    def _apply_deps(self, hits: list, error: Optional[str]) -> None:
        self.dep_tree.delete(*self.dep_tree.get_children())
        if error:
            self.var_dep_summary.set(f"扫描失败：{error}")
            return
        for hit in hits:
            self.dep_tree.insert(
                "", "end",
                values=(hit.kind, hit.occurrences, hit.path, getattr(hit, "snippet", "")),
            )
        self.var_dep_summary.set(f"共 {len(hits)} 处命中 · 命中总数 "
                                 f"{sum(int(getattr(h, 'occurrences', 0) or 0) for h in hits)}")

    # -----------------------------------------------------------------------
    # 迁移执行
    # -----------------------------------------------------------------------

    def _start_migrate(self) -> None:
        if not self.current_root or not self.var_root.get().strip():
            messagebox.showwarning("参数不完整", "请先浏览并扫描要迁移的根目录。")
            return
        selected = self._selected_entries()
        if not selected:
            messagebox.showwarning("未选择项目", "请先在目录树中勾选至少一个要迁移的项目。")
            return
        target_root = norm_path(self.var_target.get())
        if not target_root:
            messagebox.showwarning("参数不完整", "请填写目标新目录。")
            return
        root = norm_path(self.var_root.get())
        if is_inside(target_root, root) or is_inside(root, target_root):
            messagebox.showerror("路径冲突", "目标目录不能与浏览根目录相同或互为父子目录。")
            return
        if not os.path.isdir(target_root) and not os.path.isdir(os.path.splitdrive(target_root)[0] + os.sep):
            messagebox.showerror("目标无效", "目标盘符不存在，请选择有效的目标新目录。")
            return

        plan = self._build_plan()
        pairs = self._plan_pairs(plan)
        total = sum(int(getattr(e, "size", 0) or 0) for e in selected)
        strategy_text = ("统一更改引用（推荐）" if self.var_strategy.get() == STRATEGY_REWRITE
                         else "原位置保留快捷方式 / Junction（备选）")
        fallback_text = ("同时保留 Junction / 快捷方式兜底"
                         if (self.var_strategy.get() == STRATEGY_REWRITE
                             and self.var_junction_fallback.get()) else "无兜底")

        lines = [
            "即将执行磁盘内容迁移，请仔细核对以下信息：",
            "",
            f"选中项数量：{len(selected)} 项",
            f"合计大小：{fmt_size(total)}",
            f"目标目录：{target_root}",
            f"目标盘可用：{fmt_size(core.get_drive_free_bytes(target_root))}",
            f"迁移策略：{strategy_text}",
            f"兜底选项：{fallback_text}",
            "",
            "每个选中项的「旧路径 → 新路径」映射：",
        ]
        for old, new in pairs[:20]:
            lines.append(f"  {old}  →  {new}")
        if len(pairs) > 20:
            lines.append(f"  … 其余 {len(pairs) - 20} 项（保持相同相对结构）")
        lines.extend([
            "",
            "⚠ 安全提示：请先关闭所有依赖程序（IDE、终端、占用源文件的软件），",
            "  并在迁移过程中不要操作勾选的目录。迁移完成后请重启相关程序。",
            "",
            "确定开始迁移吗？",
        ])
        if not messagebox.askokcancel("确认迁移", "\n".join(lines), icon="warning"):
            return

        self.notebook.select(self.tab_log)

        def worker() -> None:
            migrator = core.Migrator(plan, self._log, self._progress)
            # migrate() 内部会自动执行 preflight()；这里直接执行并接收体检结果
            results = migrator.migrate()
            if isinstance(results, (list, tuple)) and results:
                self._post("verify", list(results), None)
            try:
                core.broadcast_env_change()
            except Exception as exc:
                self._log(f"广播环境变量变更时提示：{exc}", "warn")

        self._run_task("迁移", worker)

    def _after_migrate(self) -> None:
        self._refresh_state()
        if messagebox.askyesno(
            "迁移完成",
            "迁移已完成！建议重启依赖程序与终端以加载新路径。\n是否立即运行体检验证？",
        ):
            self._start_verify()

    # -----------------------------------------------------------------------
    # 验证、回滚、重新同步与清理
    # -----------------------------------------------------------------------

    def _current_plan_or_state(self) -> Any:
        """优先根据界面构造计划；无勾选时返回 None。"""
        if self._selected_entries() and self.var_root.get().strip() and self.var_target.get().strip():
            return self._build_plan()
        return None

    def _refresh_state(self) -> None:
        """后台刷新状态，不占用忙碌状态，也不覆盖当前操作提示。"""
        def worker() -> None:
            try:
                state = core.Migrator.load_state()
                self._post("state", state)
            except Exception as exc:
                self._post("state", None)
                self._log(f"读取迁移状态失败：{exc}", "warn")

        threading.Thread(target=worker, daemon=True).start()

    def _apply_state(self, state: Any) -> None:
        if not state:
            self.var_state.set("尚未执行迁移，当前处于原始状态。")
            return
        if isinstance(state, dict):
            lines = []
            for key in ("status", "stamp", "root", "target_root", "backup", "strategy"):
                if key in state:
                    lines.append(f"{key}：{safe_str(state.get(key))}")
            if not lines:
                lines = [f"{k}：{safe_str(v)}" for k, v in state.items()]
            self.var_state.set("\n".join(lines))
        else:
            self.var_state.set(safe_str(state))

    def _start_verify(self) -> None:
        plan = self._current_plan_or_state()
        if plan is None:
            messagebox.showinfo("运行体检", "请先勾选迁移项目并填写目标目录，再运行体检。")
            return
        self.notebook.select(self.tab_verify)

        def worker() -> None:
            try:
                results = core.verify_plan(plan)
                self._post("verify", results, None)
                ok_count = sum(1 for r in results if r.ok)
                level = "ok" if ok_count == len(results) else "warn"
                self._log(f"体检完成：{ok_count}/{len(results)} 项通过。", level)
            except Exception as exc:
                self._post("verify", [], str(exc))
                self._log(f"体检失败：{exc}", "error")

        self._run_task("体检", worker)

    def _apply_verify(self, results: list, error: Optional[str]) -> None:
        self.verify_tree.delete(*self.verify_tree.get_children())
        if error:
            self.var_status.set(f"体检失败：{error}")
            return
        for item in results:
            self.verify_tree.insert(
                "", "end",
                values=("✓ 通过" if item.ok else "✗ 未通过", item.name, item.detail),
                tags=("ok" if item.ok else "bad"),
            )

    def _start_rollback(self) -> None:
        if not messagebox.askokcancel(
            "确认一键回滚",
            "将撤销已执行的迁移：恢复原路径、引用配置与目录结构。\n"
            "请先关闭依赖程序；新位置副本是否保留以核心库规则为准，详见日志。\n\n确定继续吗？",
            icon="warning",
        ):
            return
        self.notebook.select(self.tab_log)

        def worker() -> None:
            plan = self._current_plan_or_state()
            if plan is None:
                raise RuntimeError("无法确定回滚计划：请先勾选迁移项目或刷新迁移状态。")
            migrator = core.Migrator(plan, self._log, self._progress)
            migrator.rollback()
            try:
                core.broadcast_env_change()
            except Exception as exc:
                self._log(f"广播环境变量变更时提示：{exc}", "warn")

        self._run_task("回滚", worker)

    def _start_resync(self) -> None:
        self.notebook.select(self.tab_log)

        def worker() -> None:
            plan = self._current_plan_or_state()
            if plan is None:
                raise RuntimeError("无法确定同步计划：请先勾选迁移项目并填写目标目录。")
            core.Migrator(plan, self._log, self._progress).resync()

        self._run_task("重新同步", worker)

    def _start_cleanup(self) -> None:
        first = messagebox.askokcancel(
            "⚠️ 高危操作确认",
            "⚠️ 数据丢失风险：此操作会把旧备份移入回收站，清空回收站后将永久无法恢复！\n\n"
            "请确认：\n"
            "  1. 迁移后的新路径已稳定运行，且体检全部通过；\n"
            "  2. 不再需要旧备份中的任何文件；\n"
            "  3. 已关闭所有依赖程序。\n\n"
            "核心库会先校验迁移状态与体检结果，任何一项异常都会拒绝清理。\n\n"
            "确定继续吗？",
            icon="warning",
        )
        if not first:
            return
        if not messagebox.askyesno(
            "最后确认",
            "再次确认：真的要把旧备份移入回收站吗？\n此操作存在数据丢失风险。",
            icon="warning",
        ):
            return
        self.notebook.select(self.tab_log)

        def worker() -> None:
            core.Migrator.cleanup_backup(confirm=True, log_fn=self._log)

        self._run_task("清理旧备份", worker)

    def _clear_log(self) -> None:
        self.log_text.configure(state="normal")
        self.log_text.delete("1.0", "end")
        self.log_text.configure(state="disabled")


def main() -> None:
    if core is None:
        messagebox.showerror(
            "无法启动",
            "缺少核心库 migrate_core.py，请将其与本文件放在同一目录后重试。"
            + (f"\n原始错误：{CORE_IMPORT_ERROR}" if CORE_IMPORT_ERROR else ""),
        )
        return
    app = App()
    app.mainloop()


if __name__ == "__main__":
    main()
