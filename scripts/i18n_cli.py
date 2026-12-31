# -*- coding: utf-8 -*-
"""CLI 双语词典与语言探测（与 gui/i18n.py 及 core.set_language 保持一致）。"""

from __future__ import annotations

import ctypes
import locale
import os
import sys
from typing import Any

LANG_ENV = "ANY_DRIVE_MIGRATE_LANG"
LANGUAGES = ("zh", "en")
DEFAULT_LANG = "zh"

# 词条表：key -> (简体中文, English)
TEXT: dict[str, tuple[str, str]] = {
    # 参数解析与帮助
    "desc": ("{app} {version} - Windows 通用磁盘内容迁移工具命令行",
             "{app} {version} - cross-drive content migration CLI for Windows"),
    "help_verbose": ("输出详细日志", "Print verbose logs"),
    "help_lang": ("输出语言 zh|en（默认读取环境变量或系统语言）",
                  "Output language zh|en (defaults to env var or system UI language)"),
    "help_json": ("以 JSON 输出", "Output as JSON"),
    "help_disks": ("列出磁盘与可用空间", "List disks and free space"),
    "help_list": ("列出目录一层条目", "List one level of directory entries"),
    "help_scan": ("扫描选中项的依赖引用", "Scan dependency references for selected items"),
    "help_migrate": ("按 JSON 计划执行迁移", "Run migration from a JSON plan"),
    "help_resync": ("从 state.json 执行增量同步", "Resync references using state.json"),
    "help_verify": ("校验迁移结果", "Verify migration results"),
    "help_rollback": ("按快照回滚迁移", "Roll back migration from snapshots"),
    "help_cleanup": ("清理备份（需 --confirm 才真正删除）",
                     "Clean up backups (requires --confirm to delete)"),
    "help_privacy": ("运行项目隐私自检", "Run project privacy self-check"),
    "help_selftest": ("运行项目沙箱自测", "Run project sandbox self-test"),
    "help_folder": ("目标目录", "Target folder"),
    "help_max_seconds": ("大小统计超时（秒）", "Size calculation timeout (seconds)"),
    "help_root": ("迁移根目录", "Migration root directory"),
    "help_items": ("相对路径，可重复指定", "Relative path; may be repeated"),
    "help_extra_root": ("额外扫描范围，可重复指定", "Extra scan root; may be repeated"),
    "help_plan": ("plan.json 路径", "Path to plan.json"),
    "help_plan_opt": ("plan.json 路径；省略时从 state.json 恢复",
                      "Path to plan.json; omit to restore from state.json"),
    "help_confirm": ("确认删除备份", "Confirm backup deletion"),
    "help_permanent": ("永久删除备份以立即释放空间（不可恢复；默认移入回收站）",
                       "Permanently delete backups to free space immediately (irreversible; default: Recycle Bin)"),
    "help_privacy_root": ("待检查目录，默认为项目根目录",
                          "Directory to inspect (default: project root)"),
    "help_selftest_extra": ("透传给 selftest.py 的参数", "Arguments forwarded to selftest.py"),
    "help_selftest_note": ("selftest 子命令会在子进程中运行 tools/selftest.py。",
                           "The selftest command runs tools/selftest.py in a subprocess."),
    # 表格表头与字段
    "hdr_disk": ("磁盘", "Disk"),
    "hdr_label": ("卷标", "Label"),
    "hdr_total": ("总容量", "Total"),
    "hdr_free": ("可用空间", "Free"),
    "hdr_name": ("名称", "Name"),
    "hdr_type": ("类型", "Type"),
    "hdr_size": ("大小", "Size"),
    "hdr_created": ("创建时间", "Created"),
    "hdr_file_count": ("文件数", "Files"),
    "type_dir": ("目录", "Dir"),
    "type_file": ("文件", "File"),
    "na": ("-", "-"),
    "check_default": ("检查", "Check"),
    # 运行状态与日志
    "cmd_start": ("命令开始：{command}", "Command started: {command}"),
    "cmd_end": ("命令结束：{command} (code={code})", "Command finished: {command} (code={code})"),
    "core_load_fail": ("无法加载核心模块：{error}", "Cannot load core module: {error}"),
    "user_interrupt": ("用户中断操作", "Operation interrupted by user"),
    "exec_failed": ("执行失败：{error}", "Execution failed: {error}"),
    "listing_disks": ("列出磁盘", "Listing disks"),
    "listing_folder": ("列出目录：{folder}", "Listing folder: {folder}"),
    "folder_missing": ("目录不存在：{folder}", "Folder does not exist: {folder}"),
    "scanning_deps": ("扫描依赖引用：root={root}, items={count}",
                      "Scanning dependency references: root={root}, items={count}"),
    "deps_found": ("发现 {count} 处依赖引用：", "Found {count} dependency references:"),
    "migration_start": ("开始迁移：root={root} -> target={target}",
                        "Starting migration: root={root} -> target={target}"),
    "migration_done": ("迁移完成", "Migration completed"),
    "migration_failed": ("迁移预检或校验未通过，请检查上方明细",
                         "Migration preflight or verification failed; see details above"),
    "resync_start": ("开始增量同步", "Starting reference resync"),
    "resync_done": ("增量同步完成", "Reference resync completed"),
    "resync_failed": ("增量同步存在失败项，请检查上方明细",
                      "Reference resync reported failures; see details above"),
    "verify_start": ("执行迁移校验", "Verifying migration"),
    "verify_no_issues": ("校验结果：无异常", "Verification: no issues found"),
    "verify_pass": ("校验通过", "Verification passed"),
    "verify_fail": ("校验未通过", "Verification failed"),
    "verify_ok": ("校验结果：通过", "Verification: passed"),
    "verify_review": ("校验结果：请检查以下详情", "Verification: review the details below"),
    "rollback_start": ("开始回滚", "Starting rollback"),
    "rollback_done": ("回滚完成", "Rollback completed"),
    "rollback_failed": ("回滚存在失败项，请检查上方明细",
                        "Rollback reported failures; see details above"),
    "cleanup_dry": ("执行备份清理（预演）", "Running backup cleanup (preview)"),
    "cleanup_confirm": ("执行备份清理（已确认）", "Running backup cleanup (confirmed)"),
    "privacy_start": ("执行隐私自检：{root}", "Running privacy self-check: {root}"),
    "privacy_found": ("发现 {count} 处疑似隐私数据：", "Found {count} possible privacy hits:"),
    "privacy_hit": ("隐私自检发现 {count} 处疑似隐私数据",
                    "Privacy self-check found {count} possible privacy hits"),
    "privacy_clean": ("未发现隐私数据", "No privacy data found"),
    "privacy_pass": ("隐私自检通过", "Privacy self-check passed"),
    "privacy_missing": ("缺少 tools/privacy_check.py，无法执行隐私自检",
                        "tools/privacy_check.py is missing; cannot run privacy check"),
    # 计划文件与状态恢复
    "plan_invalid": ("计划文件必须为 JSON 对象", "Plan file must be a JSON object"),
    "state_missing": ("未找到 state.json，无法恢复迁移计划；请先执行 migrate 或使用 --plan 指定计划文件",
                      "state.json not found; cannot restore plan. Run migrate first or pass --plan"),
    "state_invalid": ("state.json 格式无法识别", "Unrecognized state.json format"),
    # selftest
    "selftest_start": ("运行项目自测：{script}", "Running project self-test: {script}"),
    "selftest_missing": ("未找到 tools/selftest.py，无法执行自测；请确认项目文件完整",
                         "tools/selftest.py not found; cannot run self-test. Check project files"),
    "selftest_spawn_fail": ("无法启动自测进程：{error}", "Cannot start self-test process: {error}"),
}

_current = DEFAULT_LANG


def normalize_lang(value: Any) -> str | None:
    """将 zh / zh_CN / en_US 等归一化为 zh|en；无法识别返回 None。"""
    text = str(value or "").strip().lower().replace("-", "_")
    if not text:
        return None
    if text.startswith("zh") or text == "cmn" or text.startswith("chinese"):
        return "zh"
    if text.startswith("en"):
        return "en"
    return None


def detect_system_lang() -> str:
    """按 Windows UI 语言优先、locale/env 回退判断系统语言。"""
    try:
        if os.name == "nt" and hasattr(ctypes, "windll"):
            lang_id = int(ctypes.windll.kernel32.GetUserDefaultUILanguage()) & 0xFFFF
            primary = lang_id & 0xFF
            if primary == 0x04:
                return "zh"
            if primary not in (0x00,):
                return "en"
    except Exception:
        pass
    locale_name = ""
    try:
        # getdefaultlocale 已弃用且未来会移除；存在时优先使用（返回 zh_CN 这类值），否则回退 getlocale
        getter = getattr(locale, "getdefaultlocale", None)
        locale_name = (getter()[0] if callable(getter) else locale.getlocale()[0]) or ""
    except Exception:
        locale_name = ""
    for raw in (os.environ.get("LANG"), os.environ.get("LC_ALL"), locale_name):
        found = normalize_lang(raw)
        if found:
            return found
    return DEFAULT_LANG


def resolve_lang(explicit: Any = None) -> str:
    """优先级：--lang > ANY_DRIVE_MIGRATE_LANG > gui 偏好/系统语言 > 内置探测。"""
    for candidate in (explicit, os.environ.get(LANG_ENV)):
        found = normalize_lang(candidate)
        if found:
            return found
    try:
        from gui import i18n as gui_i18n
        found = normalize_lang(gui_i18n.load_lang())
        if found:
            return found
    except Exception:
        pass
    return detect_system_lang()


def set_language(lang: str) -> str:
    global _current
    _current = normalize_lang(lang) or DEFAULT_LANG
    return _current


def get_language() -> str:
    return _current


def t(key: str, **kwargs: Any) -> str:
    pair = TEXT.get(key)
    text = pair[0] if _current == "zh" else (pair[1] if pair else key)
    if pair is None:
        text = key
    if kwargs:
        try:
            return text.format(**kwargs)
        except (KeyError, ValueError, IndexError):
            return text
    return text


def sync_gui_language(lang: str) -> None:
    """同步 gui/i18n.py 的当前语言及 core.set_language，但不改写用户偏好文件。"""
    try:
        from gui import i18n as gui_i18n
        gui_i18n.set_lang(lang, persist=False)
    except Exception:
        pass


def sync_core_language(lang: str) -> None:
    """同步 core 的日志语言；对所有实现差异做防御性兼容。"""
    try:
        import core as mcore
    except ImportError:
        return
    candidates = [mcore]
    try:
        from core import i18n as core_i18n
        candidates.append(core_i18n)
    except Exception:
        pass
    for module in candidates:
        for name in ("set_language", "set_lang"):
            fn = getattr(module, name, None)
            if callable(fn):
                try:
                    fn(lang)
                    return
                except Exception:
                    pass
