# -*- coding: utf-8 -*-
"""通用配置根、文本编码识别与只读依赖扫描。"""

from __future__ import annotations

import os
import stat
import time
import winreg

from .constants import BACKUP_DIR_MARKER, MAX_CONFIG_BYTES
from .env_process import (
    _USER_ENV_KEY, _SYSTEM_ENV_KEY, _read_reg_values,
    _self_and_parent_pid, _enumerate_processes,
)
from .i18n import t as T
from .models import RefHit
from .paths import _has_reparse_attr, _utf16le, is_same_or_child, norm
from .state import _runtime_path
from .variants import _build_variant_matcher, _count_matches, _text_occurrences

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
    (winreg.HKEY_CURRENT_USER, r"SOFTWARE"),
    (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE"),
    (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths"),
    (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths"),
    (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
    (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
)
# 通用缓存/临时目录名（不含任何产品专属目录）
_CACHE_DIR_NAMES = {
    "logs", "log", "node_modules", ".git", "__pycache__", ".pytest_cache",
    "code cache", "gpucache", "crashpad", "indexeddb", "blob_storage",
    "service worker", "cache", "caches", "tmp", "temp", "snapshots",
    "backup", "backups",
}
_SKIP_EXTENSIONS = {
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".bmp", ".svg",
    ".dll", ".exe", ".sys", ".ocx", ".pyd", ".so", ".zip", ".7z", ".rar",
    ".gz", ".bz2", ".xz", ".pyc", ".pyo", ".woff", ".woff2", ".ttf", ".otf",
    ".db", ".sqlite", ".sqlite3", ".bin", ".dat", ".mp3", ".mp4", ".wav",
    ".pdf", ".jar", ".whl", ".lock", ".pack", ".idx", ".lockfile",
    # 快捷方式二进制由专用 .lnk 流程经 COM 处理，绝不能被当作文本配置改写
    ".lnk",
}


def _is_internal_path(path: str) -> bool:
    """本工具自身的状态目录、备份目录与日志文件不参与引用扫描与改写。"""
    key = norm(path)
    if not key:
        return False
    for name in ("STATE_DIR", "BACKUP_ROOT"):
        try:
            base = norm(str(_runtime_path(name)))
        except Exception:
            base = ""
        if base and is_same_or_child(key, base):
            return True
    try:
        log_file = norm(str(_runtime_path("LOG_FILE")))
    except Exception:
        log_file = ""
    return bool(log_file and key == log_file)


def _config_roots(extra_roots: list[str] | None = None) -> list[str]:
    """通用 Windows 配置位置（AppData/ProgramData/用户目录/公共开始菜单等）。"""
    roots: list[str] = []
    seen: set[str] = set()

    def add(path: str | None) -> None:
        if not path:
            return
        key = norm(path)
        if key and key not in seen:
            seen.add(key)
            roots.append(os.path.normpath(path))

    for item in (extra_roots or []):
        add(item)
    appdata = os.environ.get("APPDATA")
    localappdata = os.environ.get("LOCALAPPDATA")
    programdata = os.environ.get("PROGRAMDATA")
    userprofile = os.environ.get("USERPROFILE")
    public = os.environ.get("PUBLIC")
    for base in (appdata, localappdata, programdata, userprofile, public):
        add(base)
    if appdata:
        add(os.path.join(appdata, "Microsoft", "Windows", "Start Menu", "Programs"))
    if programdata:
        add(os.path.join(programdata, "Microsoft", "Windows", "Start Menu", "Programs"))
    if public:
        add(os.path.join(public, "Desktop"))
        add(os.path.join(public, "Documents"))
    if userprofile:
        add(os.path.join(userprofile, "Desktop"))
        add(os.path.join(userprofile, "Documents"))
        add(os.path.join(userprofile, ".config"))
    return roots


def _should_skip_dir(name: str) -> bool:
    low = name.lower()
    if low.startswith(BACKUP_DIR_MARKER):
        # 迁移时留在源目录旁的改名备份（原始内容含旧路径），不属于活跃配置
        return True
    if low in _CACHE_DIR_NAMES:
        return True
    if "cache" in low or low.endswith("logs") or low.endswith("_stubs"):
        return True
    return False


def _plausible_text(text: str) -> bool:
    if not text:
        return False
    sample = text[:4096]
    bad = sum(1 for ch in sample if ord(ch) < 32 and ch not in "\r\n\t")
    return bad / len(sample) < 0.05


def _detect_bomless_utf16(raw: bytes) -> str | None:
    """启发式识别无 BOM 的 UTF-16LE/BE 文本（ASCII 字符高字节为 NUL）。"""
    if len(raw) < 4 or len(raw) % 2:
        return None
    odd, even = raw[1::2], raw[0::2]
    odd_null, even_null = odd.count(0) / len(odd), even.count(0) / len(even)
    odd_zero, even_zero = odd.count(0), even.count(0)
    encoding = None
    if odd_null >= 0.25 and odd_zero >= 4 and odd_null > even_null:
        encoding = "utf-16-le"
    elif even_null >= 0.25 and even_zero >= 4 and even_null > odd_null:
        encoding = "utf-16-be"
    if not encoding:
        return None
    try:
        text = raw.decode(encoding)
    except UnicodeDecodeError:
        return None
    return encoding if _plausible_text(text) else None


def _decode_text_bytes(raw: bytes) -> tuple[str | None, str]:
    """识别 UTF-8/UTF-16 BOM、无 BOM UTF-16 与 ANSI(mbcs/cp936)，二进制返回 (None, '')。"""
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
        encoding = _detect_bomless_utf16(raw)
        return (raw.decode(encoding), encoding) if encoding else (None, "")
    try:
        return raw.decode("utf-8"), "utf-8"
    except UnicodeDecodeError:
        pass
    for encoding in ("mbcs", "cp936", "cp1252"):
        try:
            text = raw.decode(encoding)
            if _plausible_text(text):
                return text, encoding
        except (UnicodeDecodeError, LookupError):
            continue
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
    exact_paths: list[str] | None = None,
) -> list[RefHit]:
    """只读扫描环境变量、注册表、配置文件、快捷方式与运行中进程的旧路径引用。

    exact_paths 中的路径只按「精确路径本身」匹配（用于浏览根 -> 目标根这类兜底映射），
    不会匹配它们下面未迁移的子路径。
    """
    pairs = [(os.path.normpath(p), os.path.normpath(p)) for p in old_paths if p]
    exact_pairs = [(os.path.normpath(p), os.path.normpath(p))
                   for p in (exact_paths or []) if p]
    variants, pattern = _build_variant_matcher(pairs, exact_pairs)
    if not variants or not pattern:
        return []
    old_norms = [norm(p) for p in list(old_paths) + list(exact_paths or []) if p]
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

    # 3) 配置文件与额外扫描目录（用户显式指定的目录优先）
    scan_targets = _config_roots(extra_roots)

    def scan_file(file_path: str, kind: str = "config") -> None:
        nonlocal scanned_files
        if scanned_files >= 2000 or time.monotonic() > file_deadline:
            return
        if _is_internal_path(file_path):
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
                            if _is_internal_path(entry.path):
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

    # 4) 常见位置的 .lnk 快捷方式（只读字符串探测）
    shortcut_dirs: list[str] = []
    for var in ("APPDATA", "USERPROFILE", "PUBLIC"):
        base = os.environ.get(var)
        if not base:
            continue
        if var == "APPDATA":
            shortcut_dirs.append(os.path.join(base, "Microsoft", "Windows", "Start Menu", "Programs"))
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
                            if _is_internal_path(entry.path):
                                continue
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
