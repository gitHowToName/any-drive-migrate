# -*- coding: utf-8 -*-
"""运行时中英双语支持：T("中文", "English") 只输出所选语言。"""

from __future__ import annotations

import ctypes
import os
import threading

_LOCK = threading.Lock()
_LANG = "zh"


def _detect_default_language() -> str:
    """优先级：ANY_DRIVE_MIGRATE_LANG → Windows 系统 UI 语言 → POSIX locale → zh。"""
    explicit = os.environ.get("ANY_DRIVE_MIGRATE_LANG", "").strip().lower()
    if explicit:
        if explicit.startswith("en"):
            return "en"
        if explicit.startswith("zh"):
            return "zh"
    try:
        lang_id = ctypes.windll.kernel32.GetUserDefaultUILanguage()
        primary = lang_id & 0x3FF
        if primary == 0x04:  # zh-CN / zh-TW / zh-HK
            return "zh"
        if primary == 0x09:  # en-*
            return "en"
    except Exception:
        pass
    for key in ("LC_ALL", "LC_MESSAGES", "LANG"):
        value = os.environ.get(key, "").strip().lower()
        if value.startswith("zh"):
            return "zh"
        if value.startswith("en"):
            return "en"
    return "zh"


_LANG = _detect_default_language()


def set_language(lang: str) -> str:
    """设置日志/界面语言，返回规范化后的 'zh' 或 'en'。"""
    global _LANG
    text = str(lang or "").strip().lower()
    if text.startswith("en") or text in ("english", "英文", "英语"):
        chosen = "en"
    elif text.startswith("zh") or text in ("chinese", "中文"):
        chosen = "zh"
    else:
        chosen = _LANG
    with _LOCK:
        _LANG = chosen
    return chosen


def get_language() -> str:
    """返回当前语言代码：'zh' 或 'en'。"""
    with _LOCK:
        return _LANG


def t(zh: str, en: str) -> str:
    """按当前语言返回单语文案；机器可读协议与路径不要传入本函数。"""
    with _LOCK:
        lang = _LANG
    return en if lang == "en" else zh


# 兼容别名
set_lang = set_language
T = t
