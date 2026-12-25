# -*- coding: utf-8 -*-
"""通用磁盘内容迁移核心引擎（仅依赖 Python 标准库，Windows 平台）。

安全理念：完整复制 + 目标校验 + 不删除源数据 + 占用探测 + 状态记录 + 可回滚
+ 仅移入回收站。与迁移内容无关，可用于任意文件夹、文件、缓存或运行时目录。

所有示例路径均使用占位符，例如 C:\\Users\\<用户名>\\AppData\\Local\\Python。
"""

from __future__ import annotations

import base64
import ctypes
from ctypes import wintypes
from dataclasses import dataclass, field
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import struct
import subprocess
import sys
import time
import traceback
import urllib.parse
import winreg

# ---------------------------------------------------------------------------
# 在模块导入期预加载可能用到的标准库模块：
# 迁移 Python 运行时目录时，重命名源目录会使 Lib 暂时不可见，
# 若此时再惰性导入未加载的标准库会失败。
# ---------------------------------------------------------------------------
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

APP_NAME = "any-drive-migrate"
APP_VERSION = "1.0.0"
STATE_DIR = Path(os.environ.get("LOCALAPPDATA", "")) / APP_NAME
STATE_FILE = STATE_DIR / "state.json"
LOG_FILE = Path(os.environ.get("TEMP", "")) / f"{APP_NAME}.log"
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


# ---------------------------------------------------------------------------
# 数据类
# ---------------------------------------------------------------------------
@dataclass
class DiskInfo:
    letter: str
    total: int
    free: int
    label: str = ""


@dataclass
class EntryInfo:
    name: str
    path: str
    is_dir: bool
    size: int
    created: float
    modified: float
    file_count: int = 0
    size_partial: bool = False


@dataclass
class RefHit:
    path: str
    kind: str  # env / registry / config / shortcut / process
    occurrences: int
    snippet: str = ""


@dataclass
class SelectionItem:
    source: str
    relative: str
    is_dir: bool


@dataclass
class CheckResult:
    name: str
    ok: bool
    detail: str


@dataclass
class MigrationPlan:
    root: str
    target_root: str
    selections: list[SelectionItem] = field(default_factory=list)
    strategy: str = "rewrite"  # rewrite | shortcut
    create_junction: bool = True
    rewrite_refs: bool = True
    extra_roots: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        if self.strategy not in ("rewrite", "shortcut"):
            raise ValueError("strategy 只能是 'rewrite' 或 'shortcut'")

    def pairs(self) -> list[tuple[str, str]]:
        """返回每个选中项 (旧绝对路径, 新绝对路径)。"""
        result: list[tuple[str, str]] = []
        target_root = os.path.normpath(self.target_root)
        for item in self.selections:
            old = os.path.normpath(item.source)
            new = os.path.normpath(os.path.join(target_root, item.relative))
            result.append((old, new))
        return result

    def target_of(self, source: str) -> str:
        """返回 source 对应的迁移目标路径；未匹配时按相对 root 的位置推断。"""
        key = norm(source)
        for old, new in self.pairs():
            if norm(old) == key:
                return new
        root = os.path.normpath(self.root)
        src = os.path.normpath(source)
        try:
            rel = os.path.relpath(src, root)
        except ValueError:
            rel = os.path.basename(src)
        if rel == ".":
            rel = os.path.basename(src)
        return os.path.normpath(os.path.join(os.path.normpath(self.target_root), rel))


# ---------------------------------------------------------------------------
# 日志与状态
# ---------------------------------------------------------------------------
_LOG_LOCK = __import__("threading").Lock()


def _log(msg: str, level: str = "INFO", log_fn=None) -> None:
    """同时写入 LOG_FILE 与外部回调；日志失败不影响主流程。"""
    stamp = time.strftime("%Y-%m-%d %H:%M:%S")
    line = f"[{stamp}] [{level}] {msg}"
    try:
        with _LOG_LOCK:
            log_path = Path(LOG_FILE)
            if log_path.parent:
                log_path.parent.mkdir(parents=True, exist_ok=True)
            with open(log_path, "a", encoding="utf-8") as handle:
                handle.write(line + "\n")
    except Exception:
        pass
    if callable(log_fn):
        try:
            log_fn(msg, level)
        except Exception:
            pass


def _progress(progress_fn, cur: int, total: int, desc: str) -> None:
    if callable(progress_fn):
        try:
            progress_fn(cur, total, desc)
        except Exception:
            pass


def _save_state(state: dict) -> None:
    """原子写入 state.json。"""
    try:
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        tmp = STATE_FILE.with_suffix(".json.tmp")
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(state, handle, ensure_ascii=False, indent=2)
        os.replace(tmp, STATE_FILE)
    except Exception as exc:
        _log(f"保存状态失败: {exc}", "ERROR")


def _new_state(plan: MigrationPlan) -> dict:
    return {
        "app": APP_NAME,
        "version": APP_VERSION,
        "status": "idle",
        "timestamp": time.time(),
        "root": os.path.normpath(plan.root),
        "target_root": os.path.normpath(plan.target_root),
        "strategy": plan.strategy,
        "create_junction": bool(plan.create_junction),
        "rewrite_refs": bool(plan.rewrite_refs),
        "pairs": [[os.path.normpath(a), os.path.normpath(b)] for a, b in plan.pairs()],
        "snapshots": {"env": [], "registry": [], "config": []},
        "backups": [],
        "links": [],
        "cleanup_done": False,
    }


def _load_state_internal() -> dict | None:
    try:
        if not STATE_FILE.is_file():
            return None
        with open(STATE_FILE, "r", encoding="utf-8") as handle:
            data = json.load(handle)
        if not isinstance(data, dict):
            return None
        if data.get("app") != APP_NAME:
            return None
        data.setdefault("snapshots", {"env": [], "registry": [], "config": []})
        data.setdefault("backups", [])
        data.setdefault("links", [])
        return data
    except Exception:
        return None


# ---------------------------------------------------------------------------
# 基础路径与磁盘工具
# ---------------------------------------------------------------------------
def norm(path: str) -> str:
    """统一路径用于比较：规范化 + 去尾部反斜杠 + 小写。"""
    if not path:
        return ""
    return os.path.normpath(path).rstrip("\\").lower()


def is_same_or_child(path: str, parent: str) -> bool:
    """判断 path 是否与 parent 相同，或位于 parent 之下。"""
    p = norm(path)
    par = norm(parent)
    if not p or not par:
        return False
    if p == par:
        return True
    return p.startswith(par + "\\")


def format_size(num_bytes: int) -> str:
    """人类可读的文件大小。"""
    try:
        value = float(num_bytes)
    except (TypeError, ValueError):
        return "0 B"
    sign = "-" if value < 0 else ""
    value = abs(value)
    for unit in ("B", "KB", "MB", "GB", "TB", "PB"):
        if value < 1024.0 or unit == "PB":
            if unit == "B":
                return f"{sign}{int(value)} B"
            return f"{sign}{value:.1f} {unit}"
        value /= 1024.0
    return f"{sign}{value:.1f} PB"


def get_drive_free_bytes(path: str) -> int:
    """返回 path 所在卷的可用字节数；path 不存在时向上寻找已存在父目录。"""
    if not isinstance(path, str) or not path:
        return 0
    probe = os.path.abspath(os.path.normpath(path))
    while probe and not os.path.exists(probe):
        parent = os.path.dirname(probe)
        if parent == probe:
            return 0
        probe = parent
    if not probe:
        return 0
    try:
        free = ctypes.c_ulonglong(0)
        total = ctypes.c_ulonglong(0)
        total_free = ctypes.c_ulonglong(0)
        ok = ctypes.windll.kernel32.GetDiskFreeSpaceExW(
            ctypes.c_wchar_p(probe),
            ctypes.byref(free),
            ctypes.byref(total),
            ctypes.byref(total_free),
        )
        return int(free.value) if ok else 0
    except Exception:
        return 0


def list_disks() -> list[DiskInfo]:
    """枚举本机固定磁盘（DRIVE_FIXED），返回盘符、容量、可用空间与卷标。"""
    disks: list[DiskInfo] = []
    try:
        kernel32 = ctypes.windll.kernel32
        # 逐盘符探测比 GetLogicalDriveStringsW 更可靠（部分环境下后者返回不全）
        entries = [chr(code) + ":\\" for code in range(ord("A"), ord("Z") + 1)]
        for drive in entries:
            letter = drive.rstrip("\\").upper()
            try:
                if kernel32.GetDriveTypeW(ctypes.c_wchar_p(drive)) != DRIVE_FIXED:
                    continue
                label_buf = ctypes.create_unicode_buffer(256)
                kernel32.GetVolumeInformationW(
                    ctypes.c_wchar_p(drive), label_buf, 256, None, None, None, None, 0
                )
                free = ctypes.c_ulonglong(0)
                total = ctypes.c_ulonglong(0)
                total_free = ctypes.c_ulonglong(0)
                if not kernel32.GetDiskFreeSpaceExW(
                    ctypes.c_wchar_p(drive),
                    ctypes.byref(free),
                    ctypes.byref(total),
                    ctypes.byref(total_free),
                ):
                    continue
                disks.append(
                    DiskInfo(
                        letter=letter,
                        total=int(total.value),
                        free=int(free.value),
                        label=label_buf.value or "",
                    )
                )
            except Exception:
                continue
    except Exception as exc:
        _log(f"枚举磁盘失败: {exc}", "WARN")
    return disks


def _has_reparse_attr(st: os.stat_result) -> bool:
    return bool(getattr(st, "st_file_attributes", 0) & FILE_ATTRIBUTE_REPARSE_POINT)


def list_entries(folder: str, max_seconds: float = 20.0) -> list[EntryInfo]:
    """只扫描 folder 一层；子目录递归统计大小与文件数，带超时保护与静默容错。"""
    results: list[EntryInfo] = []
    try:
        top = os.scandir(folder)
    except OSError as exc:
        _log(f"读取目录失败 {folder}: {exc}", "WARN")
        return results

    with top:
        for entry in top:
            try:
                st = entry.stat(follow_symlinks=False)
                created = float(getattr(st, "st_ctime", 0.0))
                modified = float(getattr(st, "st_mtime", 0.0))
                is_symlink = entry.is_symlink() or _has_reparse_attr(st)
                if entry.is_dir(follow_symlinks=False) and not is_symlink:
                    size, file_count, partial = _walk_dir_stats(entry.path, max_seconds)
                    results.append(
                        EntryInfo(
                            name=entry.name,
                            path=os.path.normpath(entry.path),
                            is_dir=True,
                            size=size,
                            created=created,
                            modified=modified,
                            file_count=file_count,
                            size_partial=partial,
                        )
                    )
                else:
                    results.append(
                        EntryInfo(
                            name=entry.name,
                            path=os.path.normpath(entry.path),
                            is_dir=False,
                            size=int(st.st_size),
                            created=created,
                            modified=modified,
                            file_count=0,
                            size_partial=False,
                        )
                    )
            except OSError:
                continue
    results.sort(key=lambda x: (not x.is_dir, x.name.lower()))
    return results


def _walk_dir_stats(root: str, max_seconds: float) -> tuple[int, int, bool]:
    """递归统计目录大小与文件数，跳过 Junction/符号链接，超时返回已统计数据。"""
    deadline = time.monotonic() + max(0.05, max_seconds)
    total_size = 0
    file_count = 0
    partial = False
    stack = [root]
    checked = 0
    while stack:
        current = stack.pop()
        try:
            with os.scandir(current) as it:
                for entry in it:
                    try:
                        st = entry.stat(follow_symlinks=False)
                        if _has_reparse_attr(st) or entry.is_symlink():
                            continue
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(entry.path)
                        else:
                            total_size += int(st.st_size)
                            file_count += 1
                    except OSError:
                        continue
                    checked += 1
                    if (checked & 63) == 0 and time.monotonic() > deadline:
                        partial = True
                        break
        except OSError:
            continue
        if partial or time.monotonic() > deadline:
            partial = True
            break
    return total_size, file_count, partial


def _path_size_quick(path: str, max_seconds: float = 10.0) -> int:
    """快速估算单个路径占用字节数（用于磁盘空间预检）。"""
    try:
        st = os.stat(path)
        if _has_reparse_attr(st) or not stat.S_ISDIR(st.st_mode):
            return 0 if _has_reparse_attr(st) else int(st.st_size)
    except OSError:
        return 0
    size, _count, _partial = _walk_dir_stats(path, max_seconds)
    return size


# ---------------------------------------------------------------------------
# 纯 struct 的 UTF-16LE 编码（避免触发编解码器惰性加载）
# ---------------------------------------------------------------------------
def _utf16le(text: str) -> bytes:
    return b"".join(struct.pack("<H", ord(ch)) for ch in text)


def _configure_kernel32():
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateFileW.argtypes = [
        wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
        wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
    ]
    k32.CreateFileW.restype = wintypes.HANDLE
    k32.DeviceIoControl.argtypes = [
        wintypes.HANDLE, wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD,
        wintypes.LPVOID, wintypes.DWORD, wintypes.LPDWORD, wintypes.LPVOID,
    ]
    k32.DeviceIoControl.restype = wintypes.BOOL
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    k32.CloseHandle.restype = wintypes.BOOL
    k32.GetFileAttributesW.argtypes = [wintypes.LPCWSTR]
    k32.GetFileAttributesW.restype = wintypes.DWORD
    return k32


def _win_error() -> OSError:
    return ctypes.WinError(ctypes.get_last_error())


def _get_reparse_tag(path: str) -> int | None:
    """读取路径的 reparse tag；非重解析点返回 None。"""
    k32 = _configure_kernel32()
    attrs = k32.GetFileAttributesW(ctypes.c_wchar_p(os.path.normpath(path)))
    if attrs == 0xFFFFFFFF or not (attrs & FILE_ATTRIBUTE_REPARSE_POINT):
        return None
    handle = k32.CreateFileW(
        ctypes.c_wchar_p(os.path.normpath(path)),
        GENERIC_READ,
        FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE,
        None,
        OPEN_EXISTING,
        FILE_FLAG_OPEN_REPARSE_POINT | FILE_FLAG_BACKUP_SEMANTICS,
        None,
    )
    if handle == wintypes.HANDLE(-1).value or not handle:
        return None
    try:
        out = ctypes.create_string_buffer(16384)
        returned = wintypes.DWORD(0)
        ok = k32.DeviceIoControl(
            handle, FSCTL_GET_REPARSE_POINT, None, 0,
            out, len(out), ctypes.byref(returned), None,
        )
        if not ok or returned.value < 8:
            return None
        return struct.unpack_from("<I", out.raw, 0)[0]
    except Exception:
        return None
    finally:
        k32.CloseHandle(handle)


def _is_junction(path: str) -> bool:
    return _get_reparse_tag(path) == IO_REPARSE_TAG_MOUNT_POINT


def _junction_target(path: str) -> str | None:
    """解析 NTFS Junction 指向的目标路径。"""
    k32 = _configure_kernel32()
    attrs = k32.GetFileAttributesW(ctypes.c_wchar_p(os.path.normpath(path)))
    if attrs == 0xFFFFFFFF or not (attrs & FILE_ATTRIBUTE_REPARSE_POINT):
        return None
    handle = k32.CreateFileW(
        ctypes.c_wchar_p(os.path.normpath(path)),
        GENERIC_READ,
        FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE,
        None, OPEN_EXISTING,
        FILE_FLAG_OPEN_REPARSE_POINT | FILE_FLAG_BACKUP_SEMANTICS,
        None,
    )
    if handle == wintypes.HANDLE(-1).value or not handle:
        return None
    try:
        out = ctypes.create_string_buffer(16384)
        returned = wintypes.DWORD(0)
        ok = k32.DeviceIoControl(
            handle, FSCTL_GET_REPARSE_POINT, None, 0,
            out, len(out), ctypes.byref(returned), None,
        )
        if not ok or returned.value < 16:
            return None
        tag, data_len, _reserved, sub_off, sub_len, _pr_off, _pr_len = struct.unpack_from(
            "<IHHHHHH", out.raw, 0
        )
        if tag != IO_REPARSE_TAG_MOUNT_POINT:
            return None
        raw = out.raw[16 + sub_off: 16 + sub_off + sub_len]
        text = raw.decode("utf-16-le", errors="ignore").rstrip("\x00")
        if text.startswith("\\??\\"):
            text = text[4:]
        return os.path.normpath(text)
    except Exception:
        return None
    finally:
        k32.CloseHandle(handle)


def _lnk_target(lnk_path: str, preferred: str | None = None) -> str | None:
    """从 .lnk 文件中尽力提取目标路径（可能为 UTF-16LE 或 ANSI 字符串）。"""
    try:
        with open(lnk_path, "rb") as handle:
            data = handle.read()
        pattern = r"[A-Za-z]:\\[^\x00-\x1f\"<>|]{1,400}"
        candidates: list[str] = []
        for encoding in ("utf-16-le", "cp1252"):
            text = data.decode(encoding, errors="ignore")
            for match in re.findall(pattern, text):
                candidate = os.path.normpath(match.split("\x01")[0].rstrip(" \x00"))
                if len(candidate) >= 3 and candidate not in candidates:
                    candidates.append(candidate)
        if not candidates:
            return None
        if preferred:
            for candidate in candidates:
                if _same_path(candidate, preferred):
                    return candidate
        return max(candidates, key=len)
    except Exception:
        return None


def _long_path(path: str) -> str:
    """把 8.3 短路径展开为长路径，用于等价路径比较。"""
    try:
        k32 = ctypes.windll.kernel32
        k32.GetLongPathNameW.argtypes = [
            wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD,
        ]
        k32.GetLongPathNameW.restype = wintypes.DWORD
        size = k32.GetLongPathNameW(ctypes.c_wchar_p(os.path.normpath(path)), None, 0)
        if size:
            buf = ctypes.create_unicode_buffer(size)
            k32.GetLongPathNameW(ctypes.c_wchar_p(os.path.normpath(path)), buf, size)
            return os.path.normpath(buf.value)
    except Exception:
        pass
    return os.path.normpath(path)


def _same_path(left: str, right: str) -> bool:
    if norm(left) == norm(right):
        return True
    return norm(_long_path(left)) == norm(_long_path(right))


def _link_path_for(source: str, is_dir: bool) -> str:
    """计算原位置的链接路径：目录用原路径建 Junction，文件用 <原名>.lnk。"""
    source = os.path.abspath(os.path.normpath(source))
    if is_dir:
        return source
    if os.path.splitext(source)[1].lower() == ".lnk":
        return source
    return source + ".lnk"


def _link_points_to(link_path: str, target_path: str) -> bool:
    """判断链接（Junction 或 .lnk）是否指向 target_path。"""
    if not target_path:
        return False
    if os.path.splitext(link_path)[1].lower() == ".lnk":
        got = _lnk_target(link_path, target_path)
        if got:
            return _same_path(got, target_path)
        try:
            with open(link_path, "rb") as handle:
                data = handle.read()
            normalized = os.path.normpath(target_path)
            return (
                _utf16le(normalized).lower() in data.lower()
                or normalized.lower().encode("cp1252", errors="ignore") in data.lower()
            )
        except Exception:
            return False
    got = _junction_target(link_path)
    return bool(got and _same_path(got, target_path))


def create_junction(link_path: str, target_path: str) -> None:
    """用 DeviceIoControl(FSCTL_SET_REPARSE_POINT) 创建 NTFS Junction，等价 mklink /J。"""
    link = os.path.abspath(os.path.normpath(link_path))
    target = os.path.abspath(os.path.normpath(target_path))
    if not os.path.isdir(target):
        raise FileNotFoundError(f"Junction 目标目录不存在: {target}")
    if os.path.lexists(link):
        raise FileExistsError(f"链接位置已存在: {link}")
    parent = os.path.dirname(link)
    if parent and not os.path.isdir(parent):
        os.makedirs(parent, exist_ok=True)

    os.mkdir(link)  # 先创建空目录；失败则无需清理
    k32 = _configure_kernel32()
    # MOUNT_POINT_REPARSE_BUFFER：两个字符串均为 UTF-16LE 且以 NUL 结尾，
    # SubstituteName 与 PrintName 之间需保留一个 WCHAR 间隔（双 NUL），
    # 尾部保留 2 字节对齐填充；PrintNameOffset 以字节计。
    substitute = "\\??\\" + target
    sub_bytes = _utf16le(substitute) + b"\x00\x00"
    print_bytes = _utf16le(target) + b"\x00\x00"
    print_offset = len(sub_bytes) + 2
    reparse_len = 8 + print_offset + len(print_bytes) + 2
    header = struct.pack(
        "<IHHHHHH",
        IO_REPARSE_TAG_MOUNT_POINT,
        reparse_len,
        0,
        0,
        len(sub_bytes),
        print_offset,
        len(print_bytes),
    )
    payload = header + sub_bytes + b"\x00\x00" + print_bytes + b"\x00\x00"

    handle = k32.CreateFileW(
        ctypes.c_wchar_p(link),
        GENERIC_WRITE,
        FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE,
        None, OPEN_EXISTING,
        FILE_FLAG_OPEN_REPARSE_POINT | FILE_FLAG_BACKUP_SEMANTICS,
        None,
    )
    if handle == wintypes.HANDLE(-1).value or not handle:
        err = _win_error()
        _cleanup_empty_dir(link)
        raise err
    try:
        returned = wintypes.DWORD(0)
        buffer = ctypes.create_string_buffer(payload, len(payload))
        ok = k32.DeviceIoControl(
            handle, FSCTL_SET_REPARSE_POINT,
            buffer, len(payload),
            None, 0, ctypes.byref(returned), None,
        )
        if not ok:
            err = _win_error()
            _cleanup_empty_dir(link)
            raise err
    finally:
        k32.CloseHandle(handle)
    _log(f"已创建 Junction: {link} -> {target}")


def _cleanup_empty_dir(path: str) -> None:
    try:
        if os.path.isdir(path) and not os.path.islink(path) and not os.listdir(path):
            os.rmdir(path)
    except Exception:
        pass


def create_shortcut(lnk_path: str, target_path: str) -> None:
    """用 PowerShell WScript.Shell COM 创建 .lnk 快捷方式。"""
    lnk = os.path.abspath(os.path.normpath(lnk_path))
    target = os.path.abspath(os.path.normpath(target_path))
    if not os.path.exists(target):
        raise FileNotFoundError(f"快捷方式目标不存在: {target}")
    if os.path.lexists(lnk):
        raise FileExistsError(f"快捷方式位置已存在: {lnk}")
    parent = os.path.dirname(lnk)
    if parent and not os.path.isdir(parent):
        os.makedirs(parent, exist_ok=True)

    def ps_quote(value: str) -> str:
        return "'" + value.replace("'", "''") + "'"

    work_dir = target if os.path.isdir(target) else os.path.dirname(target)
    script = (
        "$ws = New-Object -ComObject WScript.Shell; "
        f"$sc = $ws.CreateShortcut({ps_quote(lnk)}); "
        f"$sc.TargetPath = {ps_quote(target)}; "
        f"$sc.WorkingDirectory = {ps_quote(work_dir)}; "
        "$sc.Save()"
    )
    proc = subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
         "-Command", script],
        capture_output=True,
        text=True,
        errors="replace",
        creationflags=CREATE_NO_WINDOW,
        timeout=60,
    )
    if proc.returncode != 0 or not os.path.isfile(lnk):
        raise RuntimeError(
            f"创建快捷方式失败: {lnk}; returncode={proc.returncode}; "
            f"stderr={(proc.stderr or '').strip()[:400]}"
        )
    _log(f"已创建快捷方式: {lnk} -> {target}")


def remove_reparse_point(path: str) -> None:
    """仅删除本工具创建的 Junction / .lnk，绝不触碰目标内容。"""
    target = os.path.abspath(os.path.normpath(path))
    if os.path.splitext(target)[1].lower() == ".lnk":
        if os.path.isfile(target) and not _has_reparse_attr_file(target):
            os.remove(target)
            _log(f"已移除快捷方式: {target}")
        else:
            _log(f"跳过非普通 .lnk 文件: {target}", "WARN")
        return
    if _is_junction(target):
        os.rmdir(target)  # 仅移除重解析点目录本身，不跟随目标
        _log(f"已移除 Junction: {target}")
    else:
        _log(f"跳过非 Junction 路径（不执行删除）: {target}", "WARN")


def _has_reparse_attr_file(path: str) -> bool:
    try:
        return _get_reparse_tag(path) is not None
    except Exception:
        return False


# ---------------------------------------------------------------------------
# 环境变量广播与进程枚举
# ---------------------------------------------------------------------------
def broadcast_env_change() -> None:
    """广播 WM_SETTINGCHANGE(Environment)，通知其他进程刷新环境变量。"""
    try:
        user32 = ctypes.windll.user32
        user32.SendMessageTimeoutW.argtypes = [
            wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM,
            wintypes.UINT, wintypes.UINT, ctypes.POINTER(wintypes.DWORD_PTR),
        ]
        user32.SendMessageTimeoutW.restype = wintypes.LPARAM
        result = wintypes.DWORD_PTR(0)
        user32.SendMessageTimeoutW(
            HWND_BROADCAST, WM_SETTINGCHANGE, 0,
            ctypes.cast(ctypes.c_wchar_p("Environment"), wintypes.LPARAM),
            SMTO_ABORTIFHUNG, 3000, ctypes.byref(result),
        )
    except Exception as exc:
        _log(f"广播环境变更失败: {exc}", "WARN")


_SYSTEM_ENV_KEY = r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment"
_USER_ENV_KEY = "Environment"


def _read_reg_values(hive, key_path: str) -> list[tuple[str, object, int]]:
    items: list[tuple[str, object, int]] = []
    try:
        with winreg.OpenKey(hive, key_path) as key:
            index = 0
            while True:
                try:
                    name, value, vtype = winreg.EnumValue(key, index)
                except OSError:
                    break
                index += 1
                items.append((name, value, vtype))
                if index > 5000:
                    break
    except OSError:
        pass
    return items


def effective_environ() -> dict[str, str]:
    """合并 HKLM + HKCU 的 Path 与当前进程环境，并展开 %VAR% 变量。"""
    env = dict(os.environ)
    path_parts: list[str] = []
    for hive, key_path in ((winreg.HKEY_LOCAL_MACHINE, _SYSTEM_ENV_KEY),
                           (winreg.HKEY_CURRENT_USER, _USER_ENV_KEY)):
        for name, value, _vtype in _read_reg_values(hive, key_path):
            if not isinstance(value, str):
                continue
            expanded = os.path.expandvars(value)
            if name.lower() == "path":
                path_parts.append(expanded)
            else:
                env[name] = expanded
    current_path = env.get("Path") or env.get("PATH") or ""
    if current_path:
        path_parts.append(current_path)
    seen: set[str] = set()
    ordered: list[str] = []
    for chunk in path_parts:
        for part in chunk.split(";"):
            item = part.strip().strip('"')
            if not item:
                continue
            key = norm(item)
            if key not in seen:
                seen.add(key)
                ordered.append(item)
    if ordered:
        env["Path"] = ";".join(ordered)
    return {k: (os.path.expandvars(v) if isinstance(v, str) else v) for k, v in env.items()}


class _PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD),
        ("cntUsage", wintypes.DWORD),
        ("th32ProcessID", wintypes.DWORD),
        ("th32DefaultHeapID", ctypes.POINTER(ctypes.c_ulong)),
        ("th32ModuleID", wintypes.DWORD),
        ("cntThreads", wintypes.DWORD),
        ("th32ParentProcessID", wintypes.DWORD),
        ("pcPriClassBase", ctypes.c_long),
        ("dwFlags", wintypes.DWORD),
        ("szExeFile", wintypes.WCHAR * 260),
    ]


def _enumerate_processes() -> list[tuple[int, int, str]]:
    """返回 (pid, parent_pid, exe_path) 列表；失败时返回空列表。"""
    result: list[tuple[int, int, str]] = []
    try:
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
        k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
        k32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_PROCESSENTRY32W)]
        k32.Process32FirstW.restype = wintypes.BOOL
        k32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_PROCESSENTRY32W)]
        k32.Process32NextW.restype = wintypes.BOOL
        k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        k32.OpenProcess.restype = wintypes.HANDLE
        k32.QueryFullProcessImageNameW.argtypes = [
            wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD),
        ]
        k32.QueryFullProcessImageNameW.restype = wintypes.BOOL
        k32.CloseHandle.argtypes = [wintypes.HANDLE]

        snapshot = k32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
        if snapshot == wintypes.HANDLE(-1).value or not snapshot:
            return result
        try:
            entry = _PROCESSENTRY32W()
            entry.dwSize = ctypes.sizeof(_PROCESSENTRY32W)
            ok = k32.Process32FirstW(snapshot, ctypes.byref(entry))
            while ok:
                pid = int(entry.th32ProcessID)
                parent = int(entry.th32ParentProcessID)
                exe = ""
                if pid > 0:
                    handle = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
                    if handle and handle != wintypes.HANDLE(-1).value:
                        try:
                            size = wintypes.DWORD(2048)
                            buf = ctypes.create_unicode_buffer(size.value)
                            if k32.QueryFullProcessImageNameW(
                                handle, 0, buf, ctypes.byref(size)
                            ):
                                exe = os.path.normpath(buf.value)
                        finally:
                            k32.CloseHandle(handle)
                if not exe and entry.szExeFile:
                    exe = entry.szExeFile
                result.append((pid, parent, exe))
                ok = k32.Process32NextW(snapshot, ctypes.byref(entry))
        finally:
            k32.CloseHandle(snapshot)
    except Exception as exc:
        _log(f"枚举进程失败: {exc}", "WARN")
    return result


def _self_and_parent_pid() -> set[int]:
    exclude = {os.getpid()}
    try:
        k32 = ctypes.windll.kernel32
        current = int(k32.GetCurrentProcessId())
        exclude.add(current)
        for pid, parent, _exe in _enumerate_processes():
            if pid == current and parent > 0:
                exclude.add(parent)
                break
    except Exception:
        pass
    return exclude


# ---------------------------------------------------------------------------
# 路径引用变体与精确前缀替换
# ---------------------------------------------------------------------------
_ENV_ROOT_VARS = (
    "USERPROFILE", "LOCALAPPDATA", "APPDATA", "TEMP", "TMP",
    "ProgramFiles", "ProgramFiles(x86)", "PUBLIC", "OneDrive",
)


def _path_variants(old: str, new: str) -> dict[str, str]:
    """生成同一路径的常见书写形式 -> 目标书写形式（键为小写）。"""
    old_n = os.path.normpath(old)
    new_n = os.path.normpath(new)
    variants: dict[str, str] = {}

    def add(left: str, right: str) -> None:
        if left and len(left) >= 3:
            variants.setdefault(left.lower(), right)

    add(old_n, new_n)
    add(old_n.replace("\\", "/"), new_n.replace("\\", "/"))
    add(old_n.replace("\\", "\\\\"), new_n.replace("\\", "\\\\"))
    add(old_n.replace("\\", "%5C"), new_n.replace("\\", "%5C"))

    old_url = "file:///" + old_n.replace("\\", "/")
    new_url = "file:///" + new_n.replace("\\", "/")
    add(old_url, new_url)
    add(urllib.parse.quote(old_url, safe="/:"), urllib.parse.quote(new_url, safe="/:"))

    # $USER_HOME$/ 形式（常见于 VS Code / WorkBuddy 配置文件）
    home = os.path.normpath(os.path.expanduser("~"))
    if is_same_or_child(old_n, home):
        rel_old = old_n[len(home):].lstrip("\\").replace("\\", "/")
        if is_same_or_child(new_n, home):
            rel_new = new_n[len(home):].lstrip("\\").replace("\\", "/")
            add("$USER_HOME$/" + rel_old, "$USER_HOME$/" + rel_new)
            add("${USER_HOME}/" + rel_old, "${USER_HOME}/" + rel_new)
            add("~/" + rel_old, "~/" + rel_new)
        else:
            add("$USER_HOME$/" + rel_old, new_n.replace("\\", "/"))

    # %USERPROFILE% / %LOCALAPPDATA% 等环境变量写法
    for var in _ENV_ROOT_VARS:
        root = os.environ.get(var)
        if not root or len(root) < 3:
            continue
        root_n = os.path.normpath(root)
        if not is_same_or_child(old_n, root_n):
            continue
        rel_old = old_n[len(root_n):].lstrip("\\")
        token = "%" + var + "%"
        if is_same_or_child(new_n, root_n):
            rel_new = new_n[len(root_n):].lstrip("\\")
            add(token + "\\" + rel_old, token + "\\" + rel_new)
            add(token + "/" + rel_old.replace("\\", "/"),
                token + "/" + rel_new.replace("\\", "/"))
            add("${" + var + "}/" + rel_old.replace("\\", "/"),
                "${" + var + "}/" + rel_new.replace("\\", "/"))
        else:
            add(token + "\\" + rel_old, new_n)
            add(token + "/" + rel_old.replace("\\", "/"), new_n.replace("\\", "/"))
    return variants


def _build_variant_matcher(pairs: list[tuple[str, str]]) -> tuple[dict[str, str] | None, re.Pattern | None]:
    """合并所有旧路径变体，构造一次性匹配正则（长变体优先）。"""
    variants: dict[str, str] = {}
    for old, new in pairs:
        variants.update(_path_variants(old, new))
    if not variants:
        return None, None
    # 长路径优先，避免短前缀抢先匹配
    keys = sorted(variants.keys(), key=len, reverse=True)
    escaped = "|".join(re.escape(k) for k in keys)
    pattern = re.compile(
        r"(?<![A-Za-z0-9_])(" + escaped + r")(?![A-Za-z0-9_])",
        re.IGNORECASE,
    )
    return variants, pattern


def _count_matches(text: str, variants: dict[str, str], pattern: re.Pattern) -> tuple[int, str]:
    """返回匹配次数与首个命中的上下文片段。"""
    count = 0
    snippet = ""
    for match in pattern.finditer(text):
        if count == 0:
            start = max(0, match.start() - 60)
            end = min(len(text), match.end() + 80)
            snippet = text[start:end].replace("\r", " ").replace("\n", " ").strip()
        count += 1
        if count >= 5000:
            break
    return count, snippet


def _replace_text(text: str, variants: dict[str, str], pattern: re.Pattern) -> tuple[str, list[list[str]]]:
    """精确替换文本中的旧路径引用，并生成用于回滚的替换记录。"""
    replacements: list[list[str]] = []
    # 按变体长度降序逐一轮替，避免一个替换结果被后续短规则二次改写
    keys = sorted(variants.keys(), key=len, reverse=True)
    result = text
    for key in keys:
        rule = re.compile(
            r"(?<![A-Za-z0-9_])(" + re.escape(key) + r")(?![A-Za-z0-9_])",
            re.IGNORECASE,
        )
        new_value = variants[key]
        hits: list[tuple[int, int]] = [(m.start(), m.end()) for m in rule.finditer(result)]
        if not hits:
            continue
        for start, end in reversed(hits):
            matched = result[start:end]
            result = result[:start] + new_value + result[end:]
            replacements.append([matched, new_value])
    return result, replacements


def _apply_reverse_replacements(text: str, replacements: list[list[str]]) -> str:
    """回滚：按长度降序把新路径还原为旧路径。"""
    result = text
    for old_seg, new_seg in sorted(replacements, key=lambda pair: len(pair[1]), reverse=True):
        if new_seg:
            result = result.replace(new_seg, old_seg)
    return result


def _text_occurrences(text: object, variants: dict[str, str], pattern: re.Pattern) -> tuple[int, str]:
    if isinstance(text, str):
        return _count_matches(text, variants, pattern)
    if isinstance(text, (list, tuple)):
        total = 0
        snippet = ""
        for item in text:
            if isinstance(item, str):
                count, snip = _count_matches(item, variants, pattern)
                total += count
                if not snippet:
                    snippet = snip
        return total, snippet
    return 0, ""


# ---------------------------------------------------------------------------
# 依赖与引用只读扫描
# ---------------------------------------------------------------------------
_SKIP_REG_KEY_NAMES = {
    "clsid", "interface", "typelib", "mime", "protocols", "installer",
    "volatile", "cache", "temporary internet files", "eventlog",
    "performance", "previewhandlers", "propertyhandlers", "thumbnailcache",
    "shellex", "shell", "directshow", "media type", "filter", "comctl",
    "extensions", "component categories", "associations", "application",
    "autoplayhandlers", "dragdrophandlers", "iconhandler",
}
_REG_SCAN_ROOTS = (
    (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Classes"),
    (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Classes"),
    (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Python"),
    (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Python"),
    (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths"),
    (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths"),
    (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
    (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
)
_CACHE_DIR_NAMES = {
    "logs", "log", "python_stubs", "changes-detail", "node_modules", ".git",
    "__pycache__", "code cache", "gpucache", "crashpad", "indexeddb",
    "blob_storage", "service worker", "cache", "caches", "tmp", "temp",
    "daemon", "voice", "tts", "snapshots",
}
_SKIP_EXTENSIONS = {
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".bmp", ".svg",
    ".dll", ".exe", ".sys", ".ocx", ".pyd", ".so", ".zip", ".7z", ".rar",
    ".gz", ".bz2", ".xz", ".pyc", ".pyo", ".woff", ".woff2", ".ttf", ".otf",
    ".db", ".sqlite", ".sqlite3", ".bin", ".dat", ".mp3", ".mp4", ".wav",
    ".pdf", ".jar", ".whl", ".lock", ".pack", ".idx", ".lockfile",
}


def _config_roots() -> list[str]:
    roots: list[str] = []
    appdata = os.environ.get("APPDATA")
    localappdata = os.environ.get("LOCALAPPDATA")
    userprofile = os.environ.get("USERPROFILE")
    if appdata:
        roots.append(os.path.join(appdata, "Code", "User"))
        roots.append(os.path.join(appdata, "JetBrains"))
    if userprofile:
        roots.append(os.path.join(userprofile, ".workbuddy"))
    if localappdata:
        py_ini = os.path.join(localappdata, "Python", "py.ini")
        if os.path.isfile(py_ini):
            roots.append(py_ini)
    extra_cfg = os.environ.get("WORKBUDDY_CONFIG_DIR")
    if extra_cfg:
        roots.append(extra_cfg)
    return roots


def _should_skip_dir(name: str) -> bool:
    low = name.lower()
    if low in _CACHE_DIR_NAMES:
        return True
    if "cache" in low or low.endswith("logs") or low.endswith("_stubs"):
        return True
    return False


def _decode_text_bytes(raw: bytes) -> tuple[str | None, str]:
    """识别 UTF-8/UTF-16 BOM，返回 (文本, 编码名)。二进制返回 (None, '')。"""
    if raw.startswith(b"\xff\xfe"):
        try:
            return raw[2:].decode("utf-16-le"), "utf-16-le-bom"
        except UnicodeDecodeError:
            return None, ""
    if raw.startswith(b"\xfe\xff"):
        try:
            return raw[2:].decode("utf-16-be"), "utf-16-be-bom"
        except UnicodeDecodeError:
            return None, ""
    if raw.startswith(b"\xef\xbb\xbf"):
        try:
            return raw[3:].decode("utf-8"), "utf-8-sig"
        except UnicodeDecodeError:
            return None, ""
    sample = raw[:8192]
    if b"\x00" in sample:
        return None, ""
    try:
        return raw.decode("utf-8"), "utf-8"
    except UnicodeDecodeError:
        try:
            return raw.decode("cp1252"), "cp1252"
        except UnicodeDecodeError:
            return None, ""


def _encode_text(text: str, encoding: str) -> bytes:
    if encoding == "utf-16-le-bom":
        return b"\xff\xfe" + text.encode("utf-16-le")
    if encoding == "utf-16-be-bom":
        return b"\xfe\xff" + text.encode("utf-16-be")
    if encoding == "utf-8-sig":
        return b"\xef\xbb\xbf" + text.encode("utf-8")
    return text.encode(encoding or "utf-8", errors="strict")


def _merge_hits(hits: list[RefHit]) -> list[RefHit]:
    combined: dict[tuple[str, str], RefHit] = {}
    for hit in hits:
        key = (norm(hit.path), hit.kind)
        if key in combined:
            combined[key].occurrences += hit.occurrences
            if not combined[key].snippet and hit.snippet:
                combined[key].snippet = hit.snippet
        else:
            combined[key] = RefHit(hit.path, hit.kind, hit.occurrences, hit.snippet)
    return list(combined.values())


def scan_dependencies(
    old_paths: list[str],
    extra_roots: list[str] | None = None,
) -> list[RefHit]:
    """只读扫描环境变量、注册表、配置文件、快捷方式与运行中进程的旧路径引用。"""
    pairs = [(os.path.normpath(p), os.path.normpath(p)) for p in old_paths if p]
    variants, pattern = _build_variant_matcher(pairs)
    if not variants or not pattern:
        return []
    old_norms = [norm(p) for p in old_paths if p]
    hits: list[RefHit] = []
    start = time.monotonic()
    deadline = start + 15.0
    reg_deadline = start + 6.0
    file_deadline = start + 9.0
    shortcut_deadline = start + 12.0
    scanned_files = 0

    # 1) HKCU / HKLM Environment 全部值
    for hive_name, hive, key_path in (
        ("HKCU", winreg.HKEY_CURRENT_USER, _USER_ENV_KEY),
        ("HKLM", winreg.HKEY_LOCAL_MACHINE, _SYSTEM_ENV_KEY),
    ):
        for name, value, _vtype in _read_reg_values(hive, key_path):
            count, snippet = _text_occurrences(value, variants, pattern)
            if count:
                display = f"{hive_name}\\{key_path}\\{name}"
                hits.append(RefHit(display, "env", count, snippet))

    # 2) 常见注册表键（限制深度，跳过易变/庞大键）
    reg_visited = 0
    for hive, root_key in _REG_SCAN_ROOTS:
        if time.monotonic() >= reg_deadline:
            break
        hive_name = "HKCU" if hive == winreg.HKEY_CURRENT_USER else "HKLM"
        stack: list[tuple[str, int]] = [(root_key, 0)]
        while stack and reg_visited < 3000 and time.monotonic() < reg_deadline:
            key_path, depth = stack.pop()
            reg_visited += 1
            try:
                with winreg.OpenKey(hive, key_path) as key:
                    idx = 0
                    while idx < 200:
                        try:
                            name, value, _vtype = winreg.EnumValue(key, idx)
                        except OSError:
                            break
                        idx += 1
                        count, snippet = _text_occurrences(value, variants, pattern)
                        if count:
                            display = f"{hive_name}\\{key_path}\\{name}" if name else f"{hive_name}\\{key_path}\\"
                            hits.append(RefHit(display, "registry", count, snippet))
                    if depth < 3:
                        sub_idx = 0
                        while sub_idx < 150:
                            try:
                                sub_name = winreg.EnumKey(key, sub_idx)
                            except OSError:
                                break
                            sub_idx += 1
                            if sub_name.lower() in _SKIP_REG_KEY_NAMES:
                                continue
                            stack.append((key_path + "\\" + sub_name, depth + 1))
            except OSError:
                continue

    # 3) 配置文件与额外扫描目录（用户显式指定的目录优先，避免被默认配额挤掉）
    scan_targets = [os.path.normpath(p) for p in (extra_roots or []) if p]
    scan_targets.extend(_config_roots())

    def scan_file(file_path: str, kind: str = "config") -> None:
        nonlocal scanned_files
        if scanned_files >= 2000 or time.monotonic() > file_deadline:
            return
        try:
            st = os.stat(file_path)
            if not stat.S_ISREG(st.st_mode) or st.st_size >= MAX_CONFIG_BYTES:
                return
            if os.path.splitext(file_path)[1].lower() in _SKIP_EXTENSIONS:
                return
            with open(file_path, "rb") as handle:
                raw = handle.read()
            text, _enc = _decode_text_bytes(raw)
            scanned_files += 1
            if not text:
                return
            count, snippet = _count_matches(text, variants, pattern)
            if count:
                hits.append(RefHit(os.path.normpath(file_path), kind, count, snippet))
        except OSError:
            return

    for target in scan_targets:
        if not target or not os.path.exists(target):
            continue
        stack_dirs = [os.path.normpath(target)]
        while stack_dirs and time.monotonic() < file_deadline:
            current = stack_dirs.pop()
            try:
                if os.path.isfile(current):
                    scan_file(current)
                    continue
                with os.scandir(current) as it:
                    for entry in it:
                        try:
                            st = entry.stat(follow_symlinks=False)
                            if _has_reparse_attr(st) or entry.is_symlink():
                                continue
                            if entry.is_dir(follow_symlinks=False):
                                if not _should_skip_dir(entry.name):
                                    stack_dirs.append(entry.path)
                            else:
                                scan_file(entry.path)
                        except OSError:
                            continue
            except OSError:
                continue

    # 4) 常见位置的 .lnk 快捷方式（只读字符串探测，不改写二进制格式）
    shortcut_dirs: list[str] = []
    for var in ("APPDATA", "USERPROFILE", "PUBLIC"):
        base = os.environ.get(var)
        if not base:
            continue
        if var == "APPDATA":
            shortcut_dirs.append(os.path.join(base, "Microsoft", "Windows", "Start Menu", "Programs"))
        elif var == "USERPROFILE":
            shortcut_dirs.append(os.path.join(base, "Desktop"))
        else:
            shortcut_dirs.append(os.path.join(base, "Desktop"))
    shortcut_needles = [_utf16le(key).lower() for key in variants]
    for root in shortcut_dirs:
        if not os.path.isdir(root):
            continue
        stack_dirs = [root]
        depth_map = {norm(root): 0}
        while stack_dirs and time.monotonic() < shortcut_deadline:
            current = stack_dirs.pop()
            depth = depth_map.get(norm(current), 0)
            if depth > 4:
                continue
            try:
                with os.scandir(current) as it:
                    for entry in it:
                        try:
                            if entry.is_dir(follow_symlinks=False):
                                if depth < 4 and not _should_skip_dir(entry.name):
                                    stack_dirs.append(entry.path)
                                    depth_map[norm(entry.path)] = depth + 1
                            elif entry.name.lower().endswith(".lnk") and entry.stat().st_size < MAX_CONFIG_BYTES:
                                with open(entry.path, "rb") as handle:
                                    data = handle.read()
                                lowered = data.lower()
                                count = sum(lowered.count(needle) for needle in shortcut_needles)
                                if count:
                                    hits.append(RefHit(os.path.normpath(entry.path), "shortcut", count))
                        except OSError:
                            continue
            except OSError:
                continue

    # 5) 正在运行的进程（可执行文件位于旧路径下）
    exclude_pids = _self_and_parent_pid()
    for pid, _parent, exe in _enumerate_processes():
        if not exe or pid in exclude_pids or pid <= 0:
            continue
        exe_n = norm(exe)
        for old_n in old_norms:
            if is_same_or_child(exe_n, old_n):
                hits.append(RefHit(exe, "process", 1, f"PID {pid}: {exe}"))
                break

    return _merge_hits(hits)


def find_blocking_processes(paths: list[str]) -> list[str]:
    """返回可执行文件位于 paths 之下的运行中进程路径，排除自身与父进程。"""
    old_norms = [norm(p) for p in paths if p]
    if not old_norms:
        return []
    exclude_pids = _self_and_parent_pid()
    found: set[str] = set()
    for pid, _parent, exe in _enumerate_processes():
        if not exe or pid in exclude_pids or pid <= 0:
            continue
        exe_n = norm(exe)
        for old_n in old_norms:
            if is_same_or_child(exe_n, old_n):
                found.add(exe)
                break
    return sorted(found)


# ---------------------------------------------------------------------------
# 注册表引用解析与改写
# ---------------------------------------------------------------------------
def _parse_reg_display(display: str) -> tuple[str, str, str] | None:
    """把 'HKCU\\Environment\\Path' 形式解析为 (hive_name, key_path, value_name)。"""
    parts = display.split("\\", 1)
    if len(parts) != 2:
        return None
    hive_name, rest = parts[0], parts[1]
    if hive_name not in ("HKCU", "HKLM"):
        return None
    sys_prefix = _SYSTEM_ENV_KEY.lower() + "\\"
    if rest.lower().startswith(sys_prefix):
        return hive_name, _SYSTEM_ENV_KEY, rest[len(_SYSTEM_ENV_KEY) + 1:]
    idx = rest.rfind("\\")
    if idx < 0:
        return hive_name, rest, ""
    return hive_name, rest[:idx], rest[idx + 1:]


def _hive_from_name(name: str):
    return winreg.HKEY_CURRENT_USER if name == "HKCU" else winreg.HKEY_LOCAL_MACHINE


def _registry_write(hive_name: str, key_path: str, value_name: str, value: object, vtype: int) -> None:
    with winreg.CreateKeyEx(_hive_from_name(hive_name), key_path, 0, winreg.KEY_SET_VALUE) as key:
        winreg.SetValueEx(key, value_name, 0, vtype, value)


def _plan_reference_changes(
    pairs: list[tuple[str, str]],
    hits: list[RefHit],
) -> dict[str, list[dict]]:
    """根据扫描命中生成 env / registry / config 三类精确改写计划（含快照数据）。"""
    variants, pattern = _build_variant_matcher(pairs)
    if not variants or not pattern:
        return {"env": [], "registry": [], "config": []}
    changes: dict[str, list[dict]] = {"env": [], "registry": [], "config": []}
    seen_reg: set[tuple[str, str, str]] = set()
    seen_files: set[str] = set()

    for hit in hits:
        if hit.kind == "env":
            parsed = _parse_reg_display(hit.path)
            if not parsed:
                continue
            hive_name, key_path, value_name = parsed
            reg_key = (hive_name, key_path.lower(), value_name.lower())
            if reg_key in seen_reg:
                continue
            seen_reg.add(reg_key)
            try:
                with winreg.OpenKey(_hive_from_name(hive_name), key_path) as key:
                    current, vtype = winreg.QueryValueEx(key, value_name)
            except OSError:
                continue
            if vtype not in (winreg.REG_SZ, winreg.REG_EXPAND_SZ, winreg.REG_MULTI_SZ):
                continue
            if isinstance(current, (list, tuple)):
                new_parts: list[str] = []
                repl_parts: list[list[list[str]]] = []
                for item in current:
                    updated, reps = _replace_text(item, variants, pattern)
                    new_parts.append(updated)
                    repl_parts.append(reps)
                if new_parts == list(current):
                    continue
                changes["env" if key_path.lower() in (_USER_ENV_KEY.lower(), _SYSTEM_ENV_KEY.lower()) else "registry"].append({
                    "hive": hive_name, "key": key_path, "value": value_name,
                    "old": list(current), "new": new_parts, "type": vtype,
                    "replacements": repl_parts,
                })
            elif isinstance(current, str):
                updated, reps = _replace_text(current, variants, pattern)
                if updated == current:
                    continue
                bucket = "env" if key_path.lower() in (_USER_ENV_KEY.lower(), _SYSTEM_ENV_KEY.lower()) else "registry"
                changes[bucket].append({
                    "hive": hive_name, "key": key_path, "value": value_name,
                    "old": current, "new": updated, "type": vtype,
                    "replacements": reps,
                })

        elif hit.kind == "registry" and hit.kind != "env":
            parsed = _parse_reg_display(hit.path)
            if not parsed:
                continue
            hive_name, key_path, value_name = parsed
            reg_key = (hive_name, key_path.lower(), value_name.lower())
            if reg_key in seen_reg:
                continue
            seen_reg.add(reg_key)
            try:
                with winreg.OpenKey(_hive_from_name(hive_name), key_path) as key:
                    current, vtype = winreg.QueryValueEx(key, value_name)
            except OSError:
                continue
            if vtype not in (winreg.REG_SZ, winreg.REG_EXPAND_SZ, winreg.REG_MULTI_SZ):
                continue
            if isinstance(current, (list, tuple)):
                new_parts = []
                repl_parts = []
                for item in current:
                    updated, reps = _replace_text(item, variants, pattern)
                    new_parts.append(updated)
                    repl_parts.append(reps)
                if new_parts == list(current):
                    continue
                changes["registry"].append({
                    "hive": hive_name, "key": key_path, "value": value_name,
                    "old": list(current), "new": new_parts, "type": vtype,
                    "replacements": repl_parts,
                })
            elif isinstance(current, str):
                updated, reps = _replace_text(current, variants, pattern)
                if updated == current:
                    continue
                changes["registry"].append({
                    "hive": hive_name, "key": key_path, "value": value_name,
                    "old": current, "new": updated, "type": vtype,
                    "replacements": reps,
                })

        elif hit.kind == "config":
            file_path = os.path.normpath(hit.path)
            key = norm(file_path)
            if key in seen_files:
                continue
            seen_files.add(key)
            try:
                st = os.stat(file_path)
                if not stat.S_ISREG(st.st_mode) or st.st_size >= MAX_CONFIG_BYTES:
                    continue
                with open(file_path, "rb") as handle:
                    raw = handle.read()
                text, encoding = _decode_text_bytes(raw)
                if not text:
                    continue
                updated, reps = _replace_text(text, variants, pattern)
                if updated == text or not reps:
                    continue
                new_raw = _encode_text(updated, encoding)
                changes["config"].append({
                    "path": file_path,
                    "encoding": encoding,
                    "replacements": reps,
                    "original_sha256": hashlib.sha256(raw).hexdigest(),
                    "rewritten_sha256": hashlib.sha256(new_raw).hexdigest(),
                    "new_bytes_b64": base64.b64encode(new_raw).decode("ascii"),
                })
            except OSError:
                continue
    return changes


def _apply_reference_changes(changes: dict[str, list[dict]], log_fn=None) -> int:
    """写入改写结果；env/registry 保持 REG_SZ / REG_EXPAND_SZ 类型不变。"""
    applied = 0
    for bucket in ("env", "registry"):
        for item in changes.get(bucket, []):
            try:
                _registry_write(
                    item["hive"], item["key"], item["value"],
                    item["new"], int(item["type"]),
                )
                applied += 1
                _log(f"改写注册表 {item['hive']}\\{item['key']}\\{item['value']}",
                     "INFO", log_fn)
            except Exception as exc:
                _log(f"改写注册表失败 {item['hive']}\\{item['key']}\\{item['value']}: {exc}",
                     "WARN", log_fn)
    for item in changes.get("config", []):
        path = item["path"]
        try:
            new_raw = base64.b64decode(item["new_bytes_b64"])
            parent = os.path.dirname(path)
            tmp = os.path.join(parent, f".{os.path.basename(path)}.migrate-tmp-{os.getpid()}")
            try:
                with open(tmp, "wb") as handle:
                    handle.write(new_raw)
                try:
                    shutil.copystat(path, tmp)
                except OSError:
                    pass
                os.replace(tmp, path)
            finally:
                if os.path.exists(tmp):
                    try:
                        os.remove(tmp)
                    except OSError:
                        pass
            applied += 1
            _log(f"改写配置文件 {path}", "INFO", log_fn)
        except Exception as exc:
            _log(f"改写配置文件失败 {path}: {exc}", "WARN", log_fn)
    return applied


def _restore_snapshots(snapshots: dict, log_fn=None) -> int:
    """回滚 env / registry / config 快照。"""
    restored = 0
    for bucket in ("env", "registry"):
        for item in reversed(snapshots.get(bucket, [])):
            try:
                _registry_write(
                    item["hive"], item["key"], item["value"],
                    item["old"], int(item["type"]),
                )
                restored += 1
                _log(f"还原注册表 {item['hive']}\\{item['key']}\\{item['value']}",
                     "INFO", log_fn)
            except Exception as exc:
                _log(f"还原注册表失败 {item['hive']}\\{item['key']}\\{item['value']}: {exc}",
                     "WARN", log_fn)
    for item in reversed(snapshots.get("config", [])):
        path = item["path"]
        try:
            with open(path, "rb") as handle:
                raw = handle.read()
            text, encoding = _decode_text_bytes(raw)
            if not text:
                text, encoding = _decode_text_bytes(
                    base64.b64decode(item["new_bytes_b64"])
                )
            if not text:
                raise RuntimeError("配置文件无法解码，无法安全还原")
            old_text = _apply_reverse_replacements(text, item["replacements"])
            new_raw = _encode_text(old_text, encoding or item.get("encoding", "utf-8"))
            if hashlib.sha256(new_raw).hexdigest() != item["original_sha256"]:
                raise RuntimeError("还原后内容校验不匹配，跳过以防破坏文件")
            tmp = os.path.join(
                os.path.dirname(path),
                f".{os.path.basename(path)}.rollback-tmp-{os.getpid()}",
            )
            try:
                with open(tmp, "wb") as handle:
                    handle.write(new_raw)
                os.replace(tmp, path)
            finally:
                if os.path.exists(tmp):
                    try:
                        os.remove(tmp)
                    except OSError:
                        pass
            restored += 1
            _log(f"还原配置文件 {path}", "INFO", log_fn)
        except Exception as exc:
            _log(f"还原配置文件失败 {path}: {exc}", "WARN", log_fn)
    return restored


# ---------------------------------------------------------------------------
# 体检
# ---------------------------------------------------------------------------
def verify_plan(plan: MigrationPlan) -> list[CheckResult]:
    """检查目标项存在、引用是否仍指向旧路径、链接是否生效。"""
    results: list[CheckResult] = []
    pairs = plan.pairs()
    missing_targets = [new for _old, new in pairs if not os.path.exists(new)]
    if pairs and not missing_targets:
        results.append(CheckResult("目标副本存在", True, f"全部 {len(pairs)} 项已就位"))
    else:
        results.append(CheckResult(
            "目标副本存在", False,
            f"缺失 {len(missing_targets)} 项: " + ", ".join(missing_targets[:3]),
        ))

    old_paths = [old for old, _new in pairs]
    if plan.strategy == "shortcut" or not plan.rewrite_refs:
        results.append(CheckResult(
            "旧路径引用", True,
            "快捷方式策略保留原路径引用，由 Junction / .lnk 透明重定向",
        ))
    elif old_paths:
        hits = [
            hit for hit in scan_dependencies(old_paths, extra_roots=plan.extra_roots or None)
            if hit.kind in ("env", "registry", "config")
        ]
        if hits:
            results.append(CheckResult(
                "旧路径引用", False,
                f"仍有 {len(hits)} 处引用指向旧路径，示例: {hits[0].path}",
            ))
        else:
            results.append(CheckResult("旧路径引用", True, "未发现指向旧路径的环境/注册表/配置引用"))
    else:
        results.append(CheckResult("旧路径引用", True, "无选中项"))

    need_link = plan.strategy == "shortcut" or (plan.strategy == "rewrite" and plan.create_junction)
    if need_link:
        bad_links: list[str] = []
        for old, new in pairs:
            link_path = _link_path_for(old, os.path.isdir(new))
            if not os.path.lexists(link_path) or not _link_points_to(link_path, new):
                bad_links.append(link_path)
        if bad_links:
            results.append(CheckResult(
                "链接生效", False,
                f"{len(bad_links)} 项链接缺失或指向错误: " + ", ".join(bad_links[:3]),
            ))
        else:
            results.append(CheckResult("链接生效", True, f"全部 {len(pairs)} 项链接指向新位置"))
    else:
        results.append(CheckResult("链接策略", True, "未要求创建 Junction/快捷方式"))
    return results


# ---------------------------------------------------------------------------
# 迁移执行器
# ---------------------------------------------------------------------------
class Migrator:
    """执行复制、校验、策略切换、引用改写、回滚与备份清理。"""

    def __init__(self, plan: MigrationPlan, log_fn=None, progress_fn=None):
        self.plan = plan
        self.log_fn = log_fn
        self.progress_fn = progress_fn
        self.state: dict = _new_state(plan)
        saved = _load_state_internal()
        if saved and saved.get("status") in ("migrated", "partial", "applying_refs", "failed") \
                and norm(saved.get("root", "")) == norm(plan.root) \
                and norm(saved.get("target_root", "")) == norm(plan.target_root):
            self.state = saved

    def _log(self, msg: str, level: str = "INFO") -> None:
        _log(msg, level, self.log_fn)

    def _progress(self, cur: int, total: int, desc: str) -> None:
        _progress(self.progress_fn, cur, total, desc)

    @staticmethod
    def load_state() -> dict | None:
        """读取 state.json；不存在或损坏时返回 None。"""
        return _load_state_internal()

    def _sync_state_from_plan(self) -> None:
        self.state["pairs"] = [
            [os.path.normpath(a), os.path.normpath(b)] for a, b in self.plan.pairs()
        ]
        self.state["strategy"] = self.plan.strategy
        self.state["create_junction"] = bool(self.plan.create_junction)
        self.state["rewrite_refs"] = bool(self.plan.rewrite_refs)

    def preflight(self, require_apps_closed: bool = True) -> list[CheckResult]:
        """执行迁移前检查；不修改任何数据（瞬时改名探测会立即还原）。"""
        checks: list[CheckResult] = []
        pairs = self.plan.pairs()
        if not pairs:
            checks.append(CheckResult("选中项", False, "没有选中任何待迁移项"))
            return checks
        checks.append(CheckResult("选中项", True, f"共 {len(pairs)} 项"))

        conflicts: list[str] = []
        missing: list[str] = []
        for old, new in pairs:
            if not os.path.exists(old):
                missing.append(old)
            if is_same_or_child(new, old) or is_same_or_child(new, self.plan.root):
                conflicts.append(f"{new} 位于源目录内")
        if is_same_or_child(self.plan.target_root, self.plan.root):
            conflicts.append("目标根目录位于源根目录内")
        if missing:
            checks.append(CheckResult("源路径存在", False, "缺失: " + ", ".join(missing[:3])))
        else:
            checks.append(CheckResult("源路径存在", True, "全部源路径存在"))
        if conflicts:
            checks.append(CheckResult("目标位置", False, "; ".join(conflicts)))
        else:
            checks.append(CheckResult("目标位置", True, "目标与源目录不重叠"))

        needed = sum(_path_size_quick(old) for old, _new in pairs)
        free = get_drive_free_bytes(self.plan.target_root)
        if free < needed:
            checks.append(CheckResult(
                "磁盘空间", False,
                f"需要 {format_size(needed)}，目标可用 {format_size(free)}",
            ))
        else:
            checks.append(CheckResult(
                "磁盘空间", True,
                f"需要 {format_size(needed)}，目标可用 {format_size(free)}",
            ))

        blockers = find_blocking_processes([old for old, _new in pairs])
        if require_apps_closed and blockers:
            checks.append(CheckResult(
                "进程占用", False,
                f"{len(blockers)} 个进程正在使用源目录，请先关闭: " + ", ".join(blockers[:3]),
            ))
        else:
            checks.append(CheckResult("进程占用", True, "未发现占用源目录的进程"))

        if require_apps_closed and not blockers and not missing:
            probe_failures = self._probe_rename(pairs)
            if probe_failures:
                checks.append(CheckResult(
                    "改名探测(警告)", True,
                    "以下路径瞬时改名失败，可能受限: " + ", ".join(probe_failures[:3]),
                ))
            else:
                checks.append(CheckResult("改名探测", True, "源路径可正常改名"))

        if not all(c.ok for c in checks):
            detail = "; ".join(c.detail for c in checks if not c.ok)
            self._log("预检失败: " + detail, "ERROR")
            raise RuntimeError("迁移预检未通过: " + detail)
        return checks

    def _probe_rename(self, pairs: list[tuple[str, str]]) -> list[str]:
        """瞬时改名并立即还原，用于探测源项是否可重命名；绝不遗留改名状态。"""
        _preload_stdlib_modules()
        failures: list[str] = []
        for old, _new in pairs:
            if not os.path.exists(old) or _get_reparse_tag(old) is not None:
                continue
            parent = os.path.dirname(old)
            probe = os.path.join(parent, f".{os.path.basename(old)}.__migrate_probe_{os.getpid()}")
            if os.path.lexists(probe):
                continue
            renamed = False
            try:
                os.rename(old, probe)
                renamed = True
            except OSError as exc:
                failures.append(f"{old}: {exc}")
                continue
            finally:
                if renamed:
                    try:
                        os.rename(probe, old)
                    except OSError as exc:
                        self._log(f"改名探测还原失败 {probe} -> {old}: {exc}", "ERROR")
                        raise
        return failures

    def _copy_items(self, pairs: list[tuple[str, str]]) -> None:
        total = len(pairs)
        for index, (old, new) in enumerate(pairs, 1):
            self._progress(index, total, f"复制 {os.path.basename(old)}")
            self._log(f"开始复制: {old} -> {new}")
            parent = os.path.dirname(new)
            if parent:
                os.makedirs(parent, exist_ok=True)
            if os.path.isdir(old) and not _get_reparse_tag(old):
                cmd = [
                    "robocopy", old, new,
                    "/E", "/COPY:DAT", "/DCOPY:DAT", "/XJ",
                    "/R:1", "/W:1", "/NFL", "/NDL", "/NP", "/MT:8",
                ]
                try:
                    proc = subprocess.run(
                        cmd, capture_output=True, text=True, errors="replace",
                        creationflags=CREATE_NO_WINDOW, timeout=7200,
                    )
                    if proc.returncode >= 8:
                        raise RuntimeError(
                            f"robocopy 失败 (code={proc.returncode}): "
                            + (proc.stdout or proc.stderr or "")[-800:]
                        )
                    self._log(f"robocopy 完成 code={proc.returncode}: {old} -> {new}")
                except FileNotFoundError:
                    shutil.copytree(old, new, dirs_exist_ok=True, symlinks=False)
                    self._log(f"robocopy 不可用，回退 shutil.copytree: {old} -> {new}")
            elif os.path.isfile(old):
                shutil.copy2(old, new)
                self._log(f"文件复制完成: {old} -> {new}")
            else:
                raise RuntimeError(f"跳过非常规源路径（链接或不存在）: {old}")

    def _verify_copies(self, pairs: list[tuple[str, str]]) -> list[CheckResult]:
        checks: list[CheckResult] = []
        total = len(pairs)
        for index, (old, new) in enumerate(pairs, 1):
            self._progress(index, total, f"校验 {os.path.basename(old)}")
            if not os.path.exists(new):
                checks.append(CheckResult(os.path.basename(old), False, f"目标不存在: {new}"))
                continue
            if os.path.isfile(old) and os.path.isfile(new):
                src_size = os.path.getsize(old)
                dst_size = os.path.getsize(new)
                if src_size != dst_size:
                    checks.append(CheckResult(
                        os.path.basename(old), False,
                        f"文件大小不一致: {src_size} != {dst_size}",
                    ))
                else:
                    checks.append(CheckResult(os.path.basename(old), True, f"{format_size(dst_size)} 一致"))
                continue
            src_size, src_count, src_partial = _walk_dir_stats(old, 30.0)
            dst_size, dst_count, dst_partial = _walk_dir_stats(new, 30.0)
            if src_partial or dst_partial:
                checks.append(CheckResult(
                    os.path.basename(old), True,
                    f"统计超时，已抽检文件数 {src_count}/{dst_count}",
                ))
                continue
            if src_count != dst_count or src_size != dst_size:
                checks.append(CheckResult(
                    os.path.basename(old), False,
                    f"文件数/大小不一致: {src_count}/{src_size} vs {dst_count}/{dst_size}",
                ))
            else:
                checks.append(CheckResult(
                    os.path.basename(old), True,
                    f"{src_count} 个文件，{format_size(dst_size)} 一致",
                ))
        failed = [c for c in checks if not c.ok]
        if failed:
            raise RuntimeError(
                "目标校验未通过，源数据保持不变: "
                + "; ".join(f"{c.name}: {c.detail}" for c in failed[:5])
            )
        return checks

    def _create_backup_and_link(self, pairs: list[tuple[str, str]], stamp: str) -> None:
        """同卷瞬时改名备份源项，再在原路径创建 Junction / .lnk。"""
        _preload_stdlib_modules()
        self.state["backups"] = []
        self.state["links"] = []
        _save_state(self.state)

        backup_root = BACKUP_ROOT / stamp
        local_backup_root = os.path.join(
            os.path.dirname(self.plan.root), f"{BACKUP_DIR_MARKER}{stamp}"
        )
        total = len(pairs)
        for index, (old, new) in enumerate(pairs, 1):
            self._progress(index, total, f"切换 {os.path.basename(old)}")
            if not os.path.exists(old):
                raise RuntimeError(f"源路径缺失，无法创建备份: {old}")
            is_dir = os.path.isdir(old)
            link_path = _link_path_for(old, is_dir)
            if os.path.lexists(link_path) and (
                _get_reparse_tag(link_path) is not None
                or os.path.splitext(link_path)[1].lower() == ".lnk"
            ):
                if _link_points_to(link_path, new):
                    self._log(f"原路径已是指向目标的链接，跳过: {link_path}")
                    continue
                raise RuntimeError(f"原路径已是其他链接，拒绝覆盖: {link_path}")

            backup_name = f"{index:03d}_{os.path.basename(old)}"
            backup_path = os.path.join(str(backup_root), backup_name)
            try:
                os.makedirs(str(backup_root), exist_ok=True)
                os.rename(old, backup_path)
            except OSError:
                # BACKUP_ROOT 与源不在同一卷时，退回到源同卷的隐藏备份目录
                backup_path = os.path.join(local_backup_root, backup_name)
                os.makedirs(local_backup_root, exist_ok=True)
                os.rename(old, backup_path)
            self._log(f"同卷改名备份: {old} -> {backup_path}")

            entry = {
                "source": old,
                "backup": backup_path,
                "link": link_path,
                "target": new,
                "link_kind": "junction" if is_dir else "lnk",
            }
            self.state["backups"].append(entry)
            try:
                if is_dir:
                    create_junction(link_path, new)
                else:
                    create_shortcut(link_path, new)
                self.state["links"].append(link_path)
                _save_state(self.state)
            except Exception as exc:
                self._log(f"创建链接失败，立即还原备份 {backup_path} -> {old}: {exc}", "ERROR")
                os.rename(backup_path, old)
                self.state["backups"].pop()
                _save_state(self.state)
                raise

    def migrate(self) -> list[CheckResult]:
        """完整执行迁移，返回体检结果；任何失败都不会删除原始源数据。"""
        self._log(f"=== 开始迁移 root={self.plan.root} -> {self.plan.target_root} ===")
        try:
            # 新一次迁移从全新状态开始，避免继承上一次已回滚的备份/快照记录
            self.state = _new_state(self.plan)
            self._sync_state_from_plan()
            self.state["status"] = "preflight"
            _save_state(self.state)

            self.preflight()
            pairs = self.plan.pairs()
            self._copy_items(pairs)
            self._verify_copies(pairs)

            stamp = time.strftime("%Y%m%d-%H%M%S") + f"-{os.getpid()}"
            need_link = (
                self.plan.strategy == "shortcut"
                or (self.plan.strategy == "rewrite" and self.plan.create_junction)
            )
            if need_link:
                self._create_backup_and_link(pairs, stamp)

            if self.plan.strategy == "rewrite" and self.plan.rewrite_refs:
                self.state["status"] = "applying_refs"
                hits = scan_dependencies([old for old, _new in pairs],
                                         extra_roots=self.plan.extra_roots or None)
                self._log(f"引用扫描命中 {len(hits)} 处")
                changes = _plan_reference_changes(pairs, hits)
                # 先写快照，再执行任何改写
                self.state["snapshots"] = changes
                _save_state(self.state)
                applied = _apply_reference_changes(changes, self.log_fn)
                self._log(f"已应用 {applied} 处引用改写")

            broadcast_env_change()
            self.state["status"] = "migrated"
            self.state["timestamp"] = time.time()
            _save_state(self.state)
            result = verify_plan(self.plan)
            self._log("=== 迁移完成 ===")
            return result
        except Exception as exc:
            self._log(f"迁移失败（源数据未被删除）: {exc}\n{traceback.format_exc()}", "ERROR")
            self.state["status"] = "failed"
            self.state["error"] = str(exc)
            _save_state(self.state)
            raise

    def resync(self) -> list[CheckResult]:
        """幂等重新执行引用改写，用于修复或新增依赖。"""
        self._log("=== 开始引用重同步 ===")
        saved = _load_state_internal()
        if saved:
            self.state = saved
        if self.state.get("status") not in ("migrated", "partial", "applying_refs"):
            raise RuntimeError("当前没有已完成的迁移状态，无法执行 resync")
        if self.plan.strategy != "rewrite" or not self.plan.rewrite_refs:
            self._log("当前策略不要求改写引用，resync 跳过")
            return verify_plan(self.plan)
        pairs = [(str(a), str(b)) for a, b in self.state.get("pairs", [])]
        if not pairs:
            pairs = self.plan.pairs()
        hits = scan_dependencies([old for old, _new in pairs],
                                 extra_roots=self.plan.extra_roots or None)
        changes = _plan_reference_changes(pairs, hits)
        snapshots = self.state.setdefault("snapshots", {"env": [], "registry": [], "config": []})
        for bucket, items in changes.items():
            existing_keys = {
                (it.get("hive"), it.get("key"), it.get("value"))
                if bucket != "config" else it.get("path")
                for it in snapshots.setdefault(bucket, [])
            }
            for item in items:
                key = (
                    (item.get("hive"), item.get("key"), item.get("value"))
                    if bucket != "config" else item.get("path")
                )
                if key not in existing_keys:
                    snapshots[bucket].append(item)
                    existing_keys.add(key)
        _save_state(self.state)
        applied = _apply_reference_changes(changes, self.log_fn)
        broadcast_env_change()
        self._log(f"resync 完成，新应用 {applied} 处改写")
        return verify_plan(self.plan)

    def rollback(self) -> list[CheckResult]:
        """还原引用与备份、移除本工具创建的链接；目标副本保留。"""
        self._log("=== 开始回滚 ===")
        saved = _load_state_internal()
        if saved:
            self.state = saved
        if self.state.get("status") not in ("migrated", "failed", "partial", "applying_refs"):
            raise RuntimeError("当前状态不可回滚")

        snapshots = self.state.get("snapshots", {})
        _restore_snapshots(snapshots, self.log_fn)

        for link in reversed(self.state.get("links", [])):
            if os.path.lexists(link):
                remove_reparse_point(link)

        errors: list[str] = []
        for entry in reversed(self.state.get("backups", [])):
            source = entry["source"]
            backup = entry["backup"]
            if not os.path.exists(backup):
                errors.append(f"备份不存在: {backup}")
                continue
            if os.path.lexists(source):
                errors.append(f"原路径被占用，无法还原: {source}")
                continue
            try:
                os.rename(backup, source)
                self._log(f"还原备份: {backup} -> {source}")
            except OSError as exc:
                errors.append(f"{backup} -> {source}: {exc}")
            # 清理空的备份目录
            for candidate in (os.path.dirname(backup),):
                try:
                    if os.path.isdir(candidate) and not os.listdir(candidate):
                        if os.path.basename(candidate).startswith(BACKUP_DIR_MARKER) \
                                or norm(candidate).startswith(norm(str(BACKUP_ROOT))):
                            os.rmdir(candidate)
                except OSError:
                    pass
        if errors:
            raise RuntimeError("回滚未全部完成: " + "; ".join(errors[:5]))

        broadcast_env_change()
        self.state["status"] = "rolled_back"
        self.state["rollback_timestamp"] = time.time()
        _save_state(self.state)
        self._log("=== 回滚完成 ===")
        return verify_plan(self.plan)

    @staticmethod
    def cleanup_backup(confirm: bool = False, log_fn=None) -> str:
        """多重护栏校验后，把备份移入回收站；默认只预览。"""
        state = _load_state_internal()
        if not state:
            return "没有找到状态记录，未执行任何操作。"
        if state.get("status") != "migrated":
            return f"状态为 {state.get('status')}，只有 migrated 状态允许清理备份。"
        backups = state.get("backups", [])
        if not backups:
            return "没有可清理的备份记录。"

        guarded: list[str] = []
        problems: list[str] = []
        total_bytes = 0
        for entry in backups:
            backup = entry.get("backup", "")
            source = entry.get("source", "")
            target = entry.get("target", "")
            link = entry.get("link", "")
            link_kind = entry.get("link_kind", "")
            if not backup or not os.path.exists(backup):
                problems.append(f"备份不存在: {backup}")
                continue
            if _get_reparse_tag(backup) is not None or os.path.islink(backup):
                problems.append(f"备份是链接，拒绝清理: {backup}")
                continue
            in_backup_zone = (
                norm(backup).startswith(norm(str(BACKUP_ROOT)))
                or BACKUP_DIR_MARKER in os.path.basename(os.path.dirname(backup))
            )
            if not in_backup_zone:
                problems.append(f"备份不在受控目录内: {backup}")
                continue
            if not target or not os.path.exists(target):
                problems.append(f"目标副本不存在，拒绝清理: {target}")
                continue
            if link:
                if not os.path.lexists(link):
                    problems.append(f"原路径链接不存在: {link}")
                    continue
                if link_kind == "junction" and not _is_junction(link):
                    problems.append(f"原路径不是 Junction: {link}")
                    continue
                if link_kind == "lnk" and os.path.splitext(link)[1].lower() != ".lnk":
                    problems.append(f"原路径不是 .lnk: {link}")
                    continue
                if not _link_points_to(link, target):
                    problems.append(f"链接未指向目标副本: {link} -> {target}")
                    continue
            try:
                total_bytes += _path_size_quick(backup)
            except Exception:
                pass
            guarded.append(os.path.abspath(backup))

        preview = (
            f"备份清理校验: {len(guarded)}/{len(backups)} 项通过护栏，"
            f"合计 {format_size(total_bytes)}。"
        )
        if problems:
            preview += " 问题: " + "; ".join(problems[:5])
        if not confirm:
            return preview + " [预览模式，未删除任何内容；确认后才会移入回收站]"
        if problems or not guarded:
            return preview + " [护栏未全部通过，已中止清理]"

        # SHFileOperationW(FO_DELETE + FOF_ALLOWUNDO) 仅移入回收站
        try:
            shell32 = ctypes.WinDLL("shell32", use_last_error=True)

            class SHFILEOPSTRUCTW(ctypes.Structure):
                _fields_ = [
                    ("hwnd", wintypes.HWND),
                    ("wFunc", wintypes.UINT),
                    ("pFrom", wintypes.LPCWSTR),
                    ("pTo", wintypes.LPCWSTR),
                    ("fFlags", wintypes.WORD),
                    ("fAnyOperationsAborted", wintypes.BOOL),
                    ("hNameMappings", wintypes.LPVOID),
                    ("lpszProgressTitle", wintypes.LPCWSTR),
                ]

            op = SHFILEOPSTRUCTW()
            op.hwnd = None
            op.wFunc = FO_DELETE
            op.pFrom = "\x00".join(guarded) + "\x00\x00"
            op.pTo = None
            op.fFlags = FOF_ALLOWUNDO | FOF_NOCONFIRMATION | FOF_SILENT | FOF_NOERRORUI
            rc = shell32.SHFileOperationW(ctypes.byref(op))
            if rc != 0 or op.fAnyOperationsAborted:
                return preview + f" [回收站操作失败: code={rc}]"
            for entry in backups:
                entry["recycled"] = True
            state["cleanup_done"] = True
            _save_state(state)
            _log(f"已将 {len(guarded)} 项备份移入回收站", "INFO", log_fn)
            return preview + f" [已将 {len(guarded)} 项备份移入回收站]"
        except Exception as exc:
            _log(f"清理备份失败: {exc}", "ERROR", log_fn)
            return preview + f" [清理失败: {exc}]"
