# -*- coding: utf-8 -*-
"""CLI 控制台编码、东亚宽度表格排版与日志输出。"""

from __future__ import annotations

import datetime
import json
import sys
import unicodedata
from pathlib import Path
from typing import Any, Callable


def setup_console() -> None:
    """尽可能将 stdout/stderr 设为 UTF-8，避免中文控制台乱码。"""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def safe_print(text: Any, file: Any = None) -> None:
    """不因控制台代码页无法表示字符而抛出异常。"""
    stream = file or sys.stdout
    payload = str(text)
    try:
        print(payload, file=stream)
    except UnicodeEncodeError:
        encoding = getattr(stream, "encoding", None) or "ascii"
        try:
            fallback = payload.encode(encoding, "backslashreplace").decode(encoding, "replace")
            print(fallback, file=stream)
        except Exception:
            print(payload.encode("ascii", "backslashreplace").decode("ascii"), file=stream)


def dump_json(obj: Any) -> str:
    """无转义 JSON；与 safe_print 配合保证输出编码安全。"""
    return json.dumps(obj, ensure_ascii=False, indent=2, default=str)


def print_json(obj: Any) -> None:
    safe_print(dump_json(obj))


def display_width(text: str) -> int:
    """按终端单元格宽度计算字符串宽度（东亚全角/宽字符按 2 计）。"""
    return sum(2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1 for ch in str(text))


def clip_cell(text: str, width: int) -> str:
    if display_width(text) <= width:
        return text
    out: list[str] = []
    used = 0
    for ch in str(text):
        step = 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1
        if used + step > width - 1:
            break
        out.append(ch)
        used += step
    return "".join(out) + "~"


def pad_cell(text: str, width: int, align: str = "left") -> str:
    text = clip_cell(str(text), width)
    gap = max(0, width - display_width(text))
    if align == "right":
        return " " * gap + text
    if align == "center":
        left = gap // 2
        return " " * left + text + " " * (gap - left)
    return text + " " * gap


def format_table(headers: list[str], rows: list[list[Any]],
                 aligns: list[str] | None = None, max_width: int = 42) -> list[str]:
    """按显示宽度对齐的表格行（不把 CJK 字符数当作单元格宽度）。"""
    aligns = aligns or ["left"] * len(headers)
    widths = []
    for i, header in enumerate(headers):
        candidates = [display_width(header)] + [display_width(str(r[i])) for r in rows]
        widths.append(min(max(candidates), max_width))
    lines = ["  ".join(pad_cell(h, w, aligns[i]).rstrip()
                       for i, (h, w) in enumerate(zip(headers, widths)))]
    lines.append("-" * (sum(widths) + 2 * (len(widths) - 1)))
    for row in rows:
        lines.append("  ".join(pad_cell(str(row[i]), widths[i], aligns[i]).rstrip()
                               for i in range(len(widths))))
    return lines


def print_table(headers: list[str], rows: list[list[Any]],
                aligns: list[str] | None = None) -> None:
    for line in format_table(headers, rows, aligns):
        safe_print(line)


def normalize_level(level: Any) -> str:
    name = str(level or "INFO").strip().upper()
    if name in ("WARN", "WARNING"):
        return "WARN"
    if name in ("ERROR", "ERR", "FAIL", "CRITICAL", "FATAL"):
        return "ERROR"
    return "INFO"


def make_logger(verbose: bool = False) -> Callable[..., None]:
    """CLI 自身消息经 core._log 写一次日志（含轮转）；core 回调仅输出到控制台。"""
    from scripts import cli_helpers
    core = cli_helpers.core
    log_path = Path(getattr(core, "LOG_FILE", None) or (cli_helpers.BASE_DIR / "cli.log"))

    def emit(message: str, level: str = "INFO") -> None:
        lvl = normalize_level(level)
        core_log = getattr(core, "_log", None)
        try:
            if callable(core_log):
                core_log(message, lvl)
            else:
                raise OSError("core._log unavailable")
        except Exception:
            stamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            try:
                log_path.parent.mkdir(parents=True, exist_ok=True)
                with log_path.open("a", encoding="utf-8") as fh:
                    fh.write(f"[{stamp}] [{lvl}] {message}\n")
            except OSError:
                pass
        if verbose or lvl in {"WARN", "ERROR"}:
            stream = sys.stderr if lvl in {"WARN", "ERROR"} else sys.stdout
            safe_print(f"[{lvl}] {message}", file=stream)

    return emit


def make_progress(verbose: bool = False) -> Callable[..., None]:
    def progress(*args: Any) -> None:
        if not verbose:
            return
        if len(args) >= 3:
            safe_print(f"  [{args[0]}/{args[1]}] {args[2]}")
        elif args:
            safe_print("  " + " ".join(str(a) for a in args))

    return progress
