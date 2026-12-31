# -*- coding: utf-8 -*-
"""备份清理护栏与回收站 / 永久删除（默认仅预览）。"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import os

from .constants import (
    BACKUP_DIR_MARKER, FOF_ALLOWUNDO, FOF_NOCONFIRMATION, FOF_NOERRORUI,
    FOF_SILENT, FO_DELETE,
)
from .i18n import t as T
from .links import _contains_reparse, _is_junction, _link_points_to
from .paths import _path_size_quick_info, format_size, is_same_or_child, norm
from .state import _load_state_internal, _log, _runtime_path, _save_state


def cleanup_backup(confirm: bool = False, log_fn=None,
                   permanent: bool = False) -> str:
    """多重护栏校验后清理备份；默认只预览。

    confirm=False 时永远只输出预览；confirm=True 时：
    permanent=False（默认）把备份移入回收站，permanent=True 永久删除以立即释放空间。
    """
    state = _load_state_internal()
    if not state:
        return T("没有找到状态记录，未执行任何操作。",
                 "No state record found; no action taken.")
    if state.get("status") != "migrated":
        return T(
            f"状态为 {state.get('status')}，只有 migrated 状态允许清理备份。",
            f"State is {state.get('status')}; backup cleanup is only allowed in migrated state.",
        )
    backups = state.get("backups", [])
    if not backups:
        return T("没有可清理的备份记录。", "No backup records to clean up.")

    backup_root = norm(str(_runtime_path("BACKUP_ROOT")))
    guarded: list[str] = []
    problems: list[str] = []
    total_bytes = 0
    partial = False
    for entry in backups:
        backup = entry.get("backup", "")
        source = entry.get("source", "")
        target = entry.get("target", "")
        link = entry.get("link", "")
        link_kind = entry.get("link_kind", "")
        if not backup or not os.path.exists(backup):
            problems.append(T(f"备份不存在: {backup}", f"Backup does not exist: {backup}"))
            continue
        if _get_reparse_tag_safe(backup) is not None or os.path.islink(backup):
            problems.append(T(f"备份是链接，拒绝清理: {backup}", f"Backup is a link; refusing cleanup: {backup}"))
            continue
        # 严格按路径边界判断「受控目录」，不能用字符串前缀（backups-evil 不属于 backups）
        in_backup_zone = (
            is_same_or_child(backup, backup_root)
            or os.path.basename(os.path.dirname(backup)).startswith(BACKUP_DIR_MARKER)
            or _in_recorded_backup_zone(backup, entry)
        )
        if not in_backup_zone:
            problems.append(T(
                f"备份不在受控目录内: {backup}",
                f"Backup is outside controlled directories: {backup}",
            ))
            continue
        reparse_inside = _contains_reparse(backup)
        if reparse_inside:
            problems.append(T(
                f"备份树包含链接，拒绝清理: {reparse_inside[0]}",
                f"Backup tree contains a link; refusing cleanup: {reparse_inside[0]}",
            ))
            continue
        if not target or not os.path.exists(target):
            problems.append(T(
                f"目标副本不存在，拒绝清理: {target}",
                f"Target copy does not exist; refusing cleanup: {target}",
            ))
            continue
        if link:
            if not os.path.lexists(link):
                problems.append(T(f"原路径链接不存在: {link}", f"Original link is missing: {link}"))
                continue
            if link_kind == "junction" and not _is_junction(link):
                problems.append(T(f"原路径不是 Junction: {link}", f"Original path is not a Junction: {link}"))
                continue
            if link_kind == "lnk" and os.path.splitext(link)[1].lower() != ".lnk":
                problems.append(T(f"原路径不是 .lnk: {link}", f"Original path is not a .lnk: {link}"))
                continue
            if not _link_points_to(link, target):
                problems.append(T(
                    f"链接未指向目标副本: {link} -> {target}",
                    f"Link does not point to target copy: {link} -> {target}",
                ))
                continue
        try:
            size, is_partial = _path_size_quick_info(backup)
            total_bytes += size
            partial = partial or is_partial
        except Exception:
            pass
        guarded.append(os.path.abspath(backup))

    preview = T(
        f"备份清理校验: {len(guarded)}/{len(backups)} 项通过护栏，合计 {format_size(total_bytes)}。",
        f"Backup cleanup check: {len(guarded)}/{len(backups)} items passed guards, "
        f"total {format_size(total_bytes)}.",
    )
    if partial:
        preview += T("（大小统计不完整，仅供参考）", " (size estimate is partial)")
    if problems:
        preview += T(" 问题: ", " Issues: ") + "; ".join(problems[:5])
    mode_msg = (
        T(" [预览模式，未删除任何内容；确认后将永久删除（不可恢复）]",
          " [Preview mode; nothing deleted. Confirm for permanent deletion]")
        if permanent else
        T(" [预览模式，未删除任何内容；确认后才会移入回收站]",
          " [Preview mode; nothing deleted. Confirm to move to Recycle Bin]")
    )
    if not confirm:
        return preview + mode_msg
    if problems or not guarded:
        return preview + T(" [护栏未全部通过，已中止清理]", " [Guards did not all pass; cleanup aborted]")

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
        flags = (0 if permanent else FOF_ALLOWUNDO) | FOF_NOCONFIRMATION | FOF_SILENT | FOF_NOERRORUI
        op.fFlags = flags
        rc = shell32.SHFileOperationW(ctypes.byref(op))
        if rc != 0 or op.fAnyOperationsAborted:
            return preview + T(f" [清理操作失败: code={rc}]", f" [Cleanup failed: code={rc}]")
        for entry in backups:
            entry["recycled"] = not permanent
            entry["purged"] = permanent
        state["cleanup_done"] = True
        state["cleanup_permanent"] = permanent
        _save_state(state)
        if permanent:
            _log(T(f"已永久删除 {len(guarded)} 项备份",
                   f"Permanently deleted {len(guarded)} backup items"), "INFO", log_fn)
            return preview + T(
                f" [已永久删除 {len(guarded)} 项备份]",
                f" [Permanently deleted {len(guarded)} backup items]",
            )
        _log(T(f"已将 {len(guarded)} 项备份移入回收站",
               f"Moved {len(guarded)} backup items to Recycle Bin"), "INFO", log_fn)
        return preview + T(
            f" [已将 {len(guarded)} 项备份移入回收站]",
            f" [Moved {len(guarded)} backup items to Recycle Bin]",
        )
    except Exception as exc:
        _log(T(f"清理备份失败: {exc}", f"Backup cleanup failed: {exc}"), "ERROR", log_fn)
        return preview + T(f" [清理失败: {exc}]", f" [Cleanup failed: {exc}]")


def _get_reparse_tag_safe(path: str) -> int | None:
    from .links import _get_reparse_tag
    return _get_reparse_tag(path)


def _in_recorded_backup_zone(backup: str, entry: dict) -> bool:
    """仅当备份直接位于状态里记录的 backup_root 之内时才算受控。"""
    record = str(entry.get("backup_root", "") or "")
    if not record:
        return False
    return norm(os.path.dirname(os.path.abspath(backup))) == norm(record)
