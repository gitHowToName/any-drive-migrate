# -*- coding: utf-8 -*-
"""常量、Win32 标志与标准库预加载。"""

from __future__ import annotations

import os
from pathlib import Path
import tempfile

APP_NAME = "any-drive-migrate"
APP_VERSION = "1.0.0"


def _fallback_temp() -> Path:
    for key in ("TEMP", "TMP"):
        value = os.environ.get(key, "")
        if value and value.strip():
            return Path(value)
    return Path(tempfile.gettempdir())


def _state_dir() -> Path:
    local = os.environ.get("LOCALAPPDATA", "")
    if local and local.strip():
        return Path(local) / APP_NAME
    # 环境变量缺失时回退 %TEMP%，避免把状态写进当前工作目录
    return _fallback_temp() / APP_NAME


STATE_DIR = _state_dir()
STATE_FILE = STATE_DIR / "state.json"
LOG_FILE = _fallback_temp() / f"{APP_NAME}.log"
BACKUP_ROOT = STATE_DIR / "backups"

# Windows 常量
FILE_ATTRIBUTE_REPARSE_POINT = 0x400
IO_REPARSE_TAG_MOUNT_POINT = 0xA0000003
FSCTL_SET_REPARSE_POINT = 0x000900A4
FSCTL_GET_REPARSE_POINT = 0x000900A8
FSCTL_DELETE_REPARSE_POINT = 0x000900AC
GENERIC_READ = 0x80000000
GENERIC_WRITE = 0x40000000
FILE_SHARE_READ = 0x00000001
FILE_SHARE_WRITE = 0x00000002
FILE_SHARE_DELETE = 0x00000004
OPEN_EXISTING = 3
FILE_FLAG_OPEN_REPARSE_POINT = 0x00200000
FILE_FLAG_BACKUP_SEMANTICS = 0x02000000
HWND_BROADCAST = 0xFFFF
WM_SETTINGCHANGE = 0x001A
SMTO_ABORTIFHUNG = 0x0002
CREATE_NO_WINDOW = 0x08000000
FO_DELETE = 3
FOF_SILENT = 0x0004
FOF_NOCONFIRMATION = 0x0010
FOF_ALLOWUNDO = 0x0040
FOF_NOERRORUI = 0x0400
DRIVE_FIXED = 3
TH32CS_SNAPPROCESS = 0x00000002
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000

MAX_CONFIG_BYTES = 4 * 1024 * 1024
BACKUP_DIR_MARKER = ".any-drive-migrate-backup-"
LOG_MAX_BYTES = 2 * 1024 * 1024
LOG_BACKUP_COUNT = 5
VERIFY_TIMEOUT_SECONDS = 120.0
LIST_ENTRIES_BUDGET_SECONDS = 8.0
# 单个目录的递归统计预算与并行线程数（C 盘等大目录需要更长预算）
DIR_STATS_BUDGET_SECONDS = 45.0
DIR_STATS_WORKERS = 4

# 在模块导入期预加载可能用到的标准库模块：
# 迁移 Python 运行时目录时，重命名源目录会使 Lib 暂时不可见，
# 若此时再惰性导入未加载的标准库会失败。
_PRELOAD_MODULES = (
    "abc", "argparse", "ast", "base64", "bz2", "calendar", "codecs", "collections",
    "contextlib", "copy", "csv", "ctypes", "datetime", "decimal", "difflib",
    "email", "encodings", "enum", "errno", "fnmatch", "fractions", "functools",
    "gc", "getopt", "glob", "gzip", "hashlib", "heapq", "hmac", "html",
    "http", "importlib", "inspect", "io", "itertools", "json", "keyword",
    "locale", "logging", "math", "mimetypes", "operator", "os", "pathlib",
    "pickle", "platform", "pprint", "queue", "random", "re", "representation",
    "shlex", "shutil", "signal", "socket", "sqlite3", "ssl", "stat", "string",
    "struct", "subprocess", "sys", "tarfile", "tempfile", "textwrap", "threading",
    "time", "token", "tokenize", "traceback", "types", "typing", "unicodedata",
    "urllib", "uuid", "warnings", "weakref", "xml", "zipfile", "zlib",
)


def _preload_stdlib_modules() -> None:
    """提前导入核心标准库，避免 Python Lib 目录被临时改名期间触发惰性导入。"""
    for module_name in _PRELOAD_MODULES:
        try:
            __import__(module_name)
        except Exception:
            pass


_preload_stdlib_modules()
