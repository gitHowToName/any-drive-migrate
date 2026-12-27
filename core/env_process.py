# -*- coding: utf-8 -*-
"""注册表环境读取、有效环境变量与进程占用枚举。"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import os
import winreg

from .constants import PROCESS_QUERY_LIMITED_INFORMATION, TH32CS_SNAPPROCESS
from .i18n import t as T
from .paths import is_same_or_child, norm
from .state import _log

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
    for hive, key_path in (
        (winreg.HKEY_LOCAL_MACHINE, _SYSTEM_ENV_KEY),
        (winreg.HKEY_CURRENT_USER, _USER_ENV_KEY),
    ):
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
        _log(T(f"枚举进程失败: {exc}", f"Failed to enumerate processes: {exc}"), "WARN")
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
