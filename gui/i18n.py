# -*- coding: utf-8 -*-
"""界面与核心日志共用的双语词典、系统语言探测与用户偏好持久化。"""

from __future__ import annotations

import ctypes
import locale
import os
import tempfile
from pathlib import Path
from typing import Any, Optional

LANGUAGES = ("zh", "en")
DEFAULT_LANG = "zh"
_APP_DIR_NAME = "any-drive-migrate"
_current = DEFAULT_LANG

# 词条表：key -> (简体中文, English)，保持一一对应
_ENTRIES: dict[str, tuple[str, str]] = {
    # 窗口与标签页
    "app_title": ("{app} v{version}", "{app} v{version}"),
    "header_sub": ("   浏览目录 · 保持相对结构 · 安全迁移与一键回滚", "   Browse folders · Keep relative layout · Safe migration & rollback"),
    "badge_ready": ("就绪", "Ready"),
    "badge_busy": ("处理中", "Working"),
    "badge_error": ("出错", "Error"),
    "badge_stats": ("统计中", "Sizing"),
    "tab_browse": ("① 浏览与选择", "1 Browse & Select"),
    "tab_deps": ("② 依赖检测", "2 Dependencies"),
    "tab_log": ("③ 执行与日志", "3 Run & Logs"),
    "tab_verify": ("④ 验证 / 回滚 / 清理", "4 Verify / Rollback / Clean"),
    "core_init_error": ("无法导入核心库：{error}", "Cannot import core module: {error}"),
    "core_missing_title": ("无法启动", "Cannot start"),
    "core_missing_msg": ("缺少核心库，请确认核心模块与界面位于同一目录。{detail}",
                         "Core module is missing. Place it next to the GUI package. {detail}"),

    # 浏览与选择
    "browse_root": ("浏览根目录", "Browse root"),
    "browse_folder": ("浏览文件夹…", "Browse folder…"),
    "browse_root_title": ("选择要浏览的根目录", "Select root folder to browse"),
    "scan_root": ("扫描当前层", "Scan level"),
    "disk_select": ("磁盘选择", "Drive"),
    "refresh_disks": ("刷新磁盘", "Refresh drives"),
    "scan_summary_init": ("尚未扫描", "Not scanned yet"),
    "scan_summary_fmt": ("已加载 {count} 项 · 勾选 {checked} 项", "Loaded {count} items · {checked} checked"),
    "scan_summary_top_fmt": ("已加载 {count} 个顶层项 · 勾选 {checked} 项",
                             "Loaded {count} top-level items · {checked} checked"),
    "scan_failed_fmt": ("扫描失败：{error}", "Scan failed: {error}"),
    "tree_title": ("目录内容（文件夹可展开懒加载）", "Folder contents (expand folders to load lazily)"),
    "select_all": ("全选当前层", "Select level"),
    "clear_checks": ("清空勾选", "Clear checks"),
    "sort_name": ("名称", "Name"),
    "sort_size": ("大小", "Size"),
    "sort_fmt": ("排序：{field} {arrow}", "Sort: {field} {arrow}"),
    "col_check": ("勾选", "Check"),
    "col_name": ("名称", "Name"),
    "col_type": ("类型", "Type"),
    "col_size": ("大小", "Size"),
    "col_created": ("创建时间", "Created"),
    "col_modified": ("修改时间", "Modified"),
    "col_file_count": ("文件数", "Files"),
    "type_dir": ("文件夹", "Folder"),
    "type_file": ("文件", "File"),
    "dash": ("—", "—"),
    "loading": ("计算中…", "Calculating…"),
    "load_error": ("读取失败：{error}", "Read failed: {error}"),
    "checked_mark": ("☑", "☑"),
    "unchecked_mark": ("☐", "☐"),
    "partial_mark": ("(部分)", "(partial)"),
    "at_least_fmt": ("≥ {size}（统计中）", "≥ {size} (scanning)"),
    "access_denied": ("无权限", "Access denied"),
    "scan_stats_progress_fmt": ("后台统计 {done}/{total} 项…", "Calculating sizes {done}/{total}…"),
    "stats_desc": ("目录大小统计", "Folder size calculation"),
    "scan_stats_done_fmt": ("已加载 {count} 项 · 勾选 {checked} 项 · 大小统计完成",
                            "Loaded {count} items · {checked} checked · Sizes ready"),
    "selected_title": ("已选项目（相对结构保持不变）", "Selected items (relative structure preserved)"),
    "sel_summary_init": ("已选 0 项 · 合计 0 B", "0 selected · Total 0 B"),
    "sel_summary_fmt": ("已选 {count} 项 · 合计 {total}{partial}", "{count} selected · Total {total}{partial}"),
    "sel_partial": ("（含部分统计）", " (partial sizes)"),
    "col_relative": ("相对路径", "Relative path"),
    "col_mapping": ("迁移映射（旧路径 → 新路径）", "Migration mapping (old → new)"),
    "target_placeholder": ("<目标新目录>", "<target folder>"),
    "target_label": ("目标新目录", "Target folder"),
    "browse_target": ("浏览…", "Browse…"),
    "browse_target_title": ("选择目标父目录", "Select target parent folder"),
    "target_free_init": ("目标盘可用：—", "Target free: —"),
    "target_free_unknown": ("目标盘可用：—", "Target free: —"),
    "target_free_fmt": ("目标盘可用：{free}", "Target free: {free}"),
    "target_hint_cross_disk": ("建议跨盘迁移：目标位于另一块磁盘，空间更充足。",
                               "Cross-drive target suggested: another drive with more free space."),
    "target_hint_single_disk": ("仅检测到一块磁盘，已避开源目录；跨盘迁移更安全、更快捷。",
                                "Single drive detected; source overlap avoided. A second drive is strongly preferred."),
    "target_hint_conflict": ("浏览根目录覆盖整块磁盘：请缩小浏览根目录或接入另一块磁盘（跨盘更优）。",
                             "Browse root covers the whole drive: narrow the root or attach another drive (cross-drive is better)."),
    "strategy_label": ("迁移策略", "Strategy"),
    "strategy_rewrite": ("统一更改引用（推荐）：自动检测依赖并改写注册表 / 环境变量 / 配置文件",
                         "Rewrite all references (recommended): detect dependencies and update registry / env / config files"),
    "strategy_shortcut": ("原位置保留快捷方式 / Junction（备选）：不改写引用，原位置留快捷方式或目录联接",
                          "Keep shortcut / Junction at origin (alternative): no rewrite; forward old path to new location"),
    "junction_fallback": ("同时保留 Junction / 快捷方式兜底", "Also keep Junction / shortcut as fallback"),
    "safety_tip": ("安全提示：迁移前请先关闭依赖程序（IDE、终端、占用相关文件的软件）；示例路径 <盘符>\\<目录名>。",
                   "Safety: close dependent apps (IDE, terminals, file holders) first. Example path <drive>\\<folder>."),
    "scan_deps": ("扫描依赖", "Scan deps"),
    "migrate": ("开始迁移", "Start migration"),
    "preflight": ("预检", "Preflight"),

    # 依赖检测
    "deps_title": ("旧路径引用扫描", "Old path reference scan"),
    "rescan_deps": ("重新扫描", "Rescan"),
    "deps_summary_init": ("尚未扫描依赖", "Dependencies not scanned"),
    "deps_extra_label": ("额外扫描根目录（可选，多个用 ; ； | ｜ 分隔）",
                         "Extra scan roots (optional, separate with ; or |)"),
    "browse_extra": ("浏览…", "Browse…"),
    "browse_extra_title": ("选择额外扫描根目录", "Select extra scan root"),
    "col_kind": ("类别", "Kind"),
    "col_count": ("命中数", "Hits"),
    "col_path": ("位置", "Location"),
    "col_snippet": ("片段", "Snippet"),
    "deps_strategy_note": ("策略说明：①「统一更改引用」直接改写注册表、环境变量与配置文件中的旧路径，并可选保留 Junction 兜底；"
                           "②「原位置保留快捷方式 / Junction」不改写引用，通过目录联接或快捷方式把旧路径透明转发到新位置。",
                           "Strategy notes: (1) Rewrite references updates registry, environment and config files, with optional Junction fallback; "
                           "(2) Keep shortcut / Junction leaves references untouched and transparently forwards the old path."),
    "deps_scanning": ("正在扫描依赖…", "Scanning dependencies…"),
    "deps_scanning_placeholder": ("正在扫描注册表、环境变量与配置文件，请稍候…",
                                  "Scanning registry, environment and config files, please wait…"),
    "deps_no_hits": ("未发现旧路径引用命中", "No old-path references found"),
    "deps_summary_fmt": ("共 {groups} 处命中 · 命中总数 {total}",
                         "{groups} hit groups · {total} occurrences"),
    "deps_failed_fmt": ("扫描失败：{error}", "Scan failed: {error}"),
    "deps_no_paths": ("请先浏览并勾选要迁移的项目，或扫描一个根目录。",
                      "Browse and check items to migrate, or scan a root folder first."),
    "deps_scan_title": ("扫描依赖", "Scan dependencies"),

    # 执行与日志
    "log_status_init": ("就绪", "Ready"),
    "clear_log": ("清空显示", "Clear view"),
    "log_file_fmt": ("日志文件：{path}", "Log file: {path}"),
    "status_done_fmt": ("{action}完成", "{action} completed"),
    "status_fail_fmt": ("{action}失败：{error}", "{action} failed: {error}"),
    "busy_fmt": ("正在{action}…", "Running {action}…"),
    "progress_count_fmt": ("{current}/{total}  {desc}", "{current}/{total}  {desc}"),
    "progress_percent_fmt": ("{percent}%  {desc}", "{percent}%  {desc}"),
    "log_scan_root_ok": ("已扫描根目录一层，共 {count} 项。", "Scanned root level: {count} items."),
    "log_scan_root_fail": ("扫描目录失败：{error}", "Folder scan failed: {error}"),
    "log_children_fail": ("加载子目录失败：{error}", "Failed to load subfolder: {error}"),
    "log_deps_ok": ("依赖扫描完成，共命中 {count} 处引用。", "Dependency scan finished: {count} reference groups."),
    "log_deps_fail": ("依赖扫描失败：{error}", "Dependency scan failed: {error}"),
    "log_env_warn": ("广播环境变量变更时提示：{error}", "Environment broadcast note: {error}"),
    "log_done": ("{action}完成。", "{action} completed."),
    "log_failed_detail": ("{action}失败：{detail}", "{action} failed: {detail}"),
    "log_state_fail": ("读取迁移状态失败：{error}", "Failed to read migration state: {error}"),
    "log_preflight_ok": ("预检完成：{ok}/{total} 项通过。", "Preflight finished: {ok}/{total} checks passed."),
    "log_preflight_warn": ("预检完成：{ok}/{total} 项通过，{warn} 项警告。",
                           "Preflight finished: {ok}/{total} passed, {warn} warnings."),
    "log_preflight_fail": ("预检失败：{error}", "Preflight failed: {error}"),
    "log_verify_ok": ("体检完成：{ok}/{total} 项通过。", "Verification finished: {ok}/{total} checks passed."),
    "log_verify_fail": ("体检失败：{error}", "Verification failed: {error}"),

    # 验证 / 回滚 / 清理
    "state_title": ("迁移状态", "Migration state"),
    "state_none": ("尚未执行迁移，当前处于原始状态。", "No migration performed yet; original state intact."),
    "state_status": ("状态", "status"),
    "state_timestamp": ("时间戳", "timestamp"),
    "state_root": ("源根目录", "root"),
    "state_target_root": ("目标根目录", "target_root"),
    "state_strategy": ("策略", "strategy"),
    "state_backups": ("备份", "backups"),
    "state_cleanup_done": ("清理完成", "cleanup_done"),
    "state_pairs": ("映射数", "pairs"),
    "state_links": ("链接数", "links"),
    "state_true": ("是", "Yes"),
    "state_false": ("否", "No"),
    "refresh_state": ("刷新状态", "Refresh state"),
    "verify_title": ("运行体检（根据当前迁移计划逐项验证）", "Run verification (checks the current migration plan)"),
    "run_verify": ("运行体检", "Run verification"),
    "results_title_verify": ("体检结果", "Verification results"),
    "results_title_preflight": ("预检结果", "Preflight results"),
    "col_result": ("结果", "Result"),
    "col_item": ("检查项", "Check"),
    "col_detail": ("详情", "Details"),
    "recovery_title": ("恢复与清理", "Recovery & cleanup"),
    "recovery_tip": ("回滚会恢复原路径、引用配置与目录结构；清理默认把旧备份移入回收站，也可选择永久清除（不可恢复）。"
                     "清空回收站后将无法恢复，请务必先运行体检确认新位置稳定可用。",
                     "Rollback restores original paths, references and layout. Cleanup moves old backups to the Recycle Bin by default; "
                     "permanent purge is also available and cannot be undone. Always run verification first."),
    "rollback": ("一键回滚", "Rollback"),
    "resync": ("重新同步引用", "Resync references"),
    "cleanup": ("清理旧备份（回收站 / 永久）", "Cleanup backups (Recycle / Purge)"),
    "tag_ok": ("[OK]", "[OK]"),
    "tag_warn": ("[WARN]", "[WARN]"),
    "tag_error": ("[ERROR]", "[ERROR]"),
    "result_pass": ("✓ 通过", "[OK] Pass"),
    "result_fail": ("✗ 未通过", "[ERROR] Fail"),
    "result_warn": ("! 警告", "[WARN] Warning"),
    "verify_need_plan": ("请先勾选迁移项目并填写目标目录，或刷新已有迁移状态，再运行体检。",
                         "Check items and set a target, or refresh existing migration state before verification."),
    "rollback_need_plan": ("无法确定回滚计划：请先勾选迁移项目或刷新迁移状态。",
                           "Cannot determine rollback plan: check items or refresh migration state first."),
    "resync_need_plan": ("无法确定同步计划：请先勾选迁移项目并填写目标目录，或刷新迁移状态。",
                         "Cannot determine resync plan: check items or refresh migration state first."),
    "verify_title_dlg": ("运行体检", "Run verification"),

    # 对话框与确认
    "dlg_invalid_dir_title": ("目录无效", "Invalid folder"),
    "dlg_invalid_dir": ("请选择一个有效的浏览根目录。", "Please select a valid browse root folder."),
    "dlg_incomplete_title": ("参数不完整", "Incomplete parameters"),
    "dlg_missing_root": ("请先浏览并扫描要迁移的根目录。", "Browse and scan the root folder first."),
    "dlg_missing_target": ("请填写目标新目录。", "Please enter the target folder."),
    "dlg_no_selection_title": ("未选择项目", "Nothing selected"),
    "dlg_no_selection": ("请先在目录树中勾选至少一个要迁移的项目。", "Check at least one item in the folder tree."),
    "dlg_path_conflict_title": ("路径冲突", "Path conflict"),
    "dlg_path_conflict": ("目标目录不能与浏览根目录相同或互为父子目录。",
                          "Target folder must not be the browse root or its parent/child."),
    "dlg_target_invalid_title": ("目标无效", "Invalid target"),
    "dlg_target_invalid": ("目标盘符不存在，请选择有效的目标新目录。",
                           "Target drive does not exist; choose a valid target folder."),
    "dlg_confirm_migrate_title": ("确认迁移", "Confirm migration"),
    "confirm_intro": ("即将执行磁盘内容迁移，请仔细核对以下信息：",
                      "Review the following details before migrating:"),
    "confirm_count": ("选中项数量：{count} 项", "Selected items: {count}"),
    "confirm_total": ("合计大小：{total}", "Total size: {total}"),
    "confirm_target": ("目标目录：{target}", "Target folder: {target}"),
    "confirm_target_free": ("目标盘可用：{free}", "Target free: {free}"),
    "confirm_strategy_rewrite": ("统一更改引用（推荐）", "Rewrite all references (recommended)"),
    "confirm_strategy_shortcut": ("原位置保留快捷方式 / Junction（备选）", "Keep shortcut / Junction (alternative)"),
    "confirm_fallback_on": ("同时保留 Junction / 快捷方式兜底", "Keep Junction / shortcut fallback"),
    "confirm_fallback_off": ("无兜底", "No fallback"),
    "confirm_mapping_header": ("每个选中项的「旧路径 → 新路径」映射：",
                               "Old path → new path for each selected item:"),
    "confirm_more_fmt": ("  … 其余 {count} 项（保持相同相对结构）",
                         "  … {count} more items (same relative layout)"),
    "confirm_warn1": ("⚠ 安全提示：请先关闭所有依赖程序（IDE、终端、占用源文件的软件），",
                      "⚠ Safety: close all dependent apps (IDE, terminals, software holding source files),"),
    "confirm_warn2": ("  并在迁移过程中不要操作勾选的目录。迁移完成后请重启相关程序。",
                      "  do not touch checked folders during migration, and restart apps afterwards."),
    "confirm_question": ("确定开始迁移吗？", "Start migration now?"),
    "dlg_migrate_done_title": ("迁移完成", "Migration complete"),
    "dlg_migrate_done": ("迁移已完成！建议重启依赖程序与终端以加载新路径。\n是否立即运行体检验证？",
                         "Migration finished! Restart dependent apps and terminals to load new paths.\nRun verification now?"),
    "dlg_rollback_title": ("确认一键回滚", "Confirm rollback"),
    "dlg_rollback_msg": ("将撤销已执行的迁移：恢复原路径、引用配置与目录结构。\n"
                         "请先关闭依赖程序；新位置副本是否保留以核心库规则为准，详见日志。\n\n确定继续吗？",
                         "Undo the performed migration: restore original paths, references and layout.\n"
                         "Close dependent apps first. See logs for how new-location copies are handled.\n\nContinue?"),
    "dlg_cleanup_title": ("⚠ 高危操作确认", "⚠ High-risk operation"),
    "dlg_cleanup_msg": ("⚠ 数据丢失风险：此操作会把旧备份移入回收站，清空回收站后将永久无法恢复！\n\n"
                        "请确认：\n"
                        "  1. 迁移后的新路径已稳定运行，且体检全部通过；\n"
                        "  2. 不再需要旧备份中的任何文件；\n"
                        "  3. 已关闭所有依赖程序。\n\n"
                        "核心库会先校验迁移状态、目标副本、原位置链接与备份所在目录，任何一项异常都会拒绝清理。\n\n"
                        "确定继续吗？",
                        "⚠ Data loss risk: old backups will be moved to the Recycle Bin and cannot be recovered "
                        "once the bin is emptied!\n\nConfirm:\n"
                        "  1. New paths are stable and all verification checks passed;\n"
                        "  2. No file in the old backups is needed anymore;\n"
                        "  3. All dependent apps are closed.\n\n"
                        "The core checks migration state, target copies, origin links and backup locations, and refuses on any anomaly.\n\n"
                        "Continue?"),
    "dlg_cleanup_final_title": ("最后确认", "Final confirmation"),
    "dlg_cleanup_final_msg": ("再次确认：真的要把旧备份移入回收站吗？\n此操作存在数据丢失风险。",
                              "Confirm again: move old backups to the Recycle Bin?\nThis risks data loss."),
    "dlg_cleanup_mode_title": ("选择清理方式", "Choose cleanup mode"),
    "dlg_cleanup_mode_msg": ("是否永久删除旧备份以立即释放磁盘空间？\n\n"
                            "「是」= 永久清除（不可恢复，需二次确认）\n"
                            "「否」= 移入回收站（可恢复，但需清空回收站才释放空间）\n"
                            "「取消」= 暂不清理",
                            "Permanently delete old backups to free disk space immediately?\n\n"
                            "Yes = Permanent delete (irreversible, needs a second confirmation)\n"
                            "No = Move to Recycle Bin (recoverable; space freed only when bin is emptied)\n"
                            "Cancel = Do not clean up"),
    "dlg_cleanup_perm_title": ("⚠ 永久删除警告", "⚠ Permanent delete warning"),
    "dlg_cleanup_perm_msg": ("此操作将直接永久删除受控备份，无法撤销、无法从回收站恢复！\n\n"
                            "请确认迁移结果已体检通过且不再需要旧备份。确定永久删除吗？",
                            "This will permanently delete the guarded backups without Recycle Bin recovery!\n\n"
                            "Make sure verification passed and backups are no longer needed. Delete permanently?"),
    "dlg_preflight_title": ("预检", "Preflight"),
    "dlg_preflight_need": ("请先浏览并勾选要迁移的项目并填写目标目录，再运行预检。",
                           "Browse, check items and enter a target folder before running preflight."),
    "dlg_preflight_fail": ("预检未通过：{error}\n请查看「预检结果」中的 [ERROR] 条目。",
                           "Preflight failed: {error}\nSee [ERROR] entries in Preflight results."),
    "dlg_preflight_ok": ("预检完成，{ok}/{total} 项通过。可继续执行迁移。",
                         "Preflight finished: {ok}/{total} checks passed. Ready to migrate."),
    "dlg_close_busy_title": ("任务进行中", "Task in progress"),
    "dlg_close_busy": ("后台任务仍在执行，请等待其完成后再关闭窗口，以免迁移状态不完整。",
                       "A background task is still running. Wait for it to finish before closing, "
                       "otherwise the migration state may be left incomplete."),

    # 动作名与状态栏
    "act_scan_root": ("扫描当前层", "Scan level"),
    "act_refresh_disks": ("刷新磁盘", "Refresh drives"),
    "act_read_disks": ("读取磁盘", "Read drives"),
    "act_scan_deps": ("扫描依赖", "Scan dependencies"),
    "act_migrate": ("迁移", "Migration"),
    "act_verify": ("体检", "Verification"),
    "act_rollback": ("回滚", "Rollback"),
    "act_resync": ("重新同步", "Resync"),
    "act_cleanup": ("清理旧备份", "Cleanup"),
    "act_preflight": ("预检", "Preflight"),
    "status_ready": ("就绪", "Ready"),
    "status_ready_full": ("就绪 · 等待操作", "Ready · Waiting"),
    "lang_zh": ("中文", "中文"),
    "lang_en": ("EN", "EN"),
    "lang_tooltip": ("切换界面语言", "Switch interface language"),
    "disk_label_fmt": ("{letter}  可用 {free} / 总 {total}{label}", "{letter}  Free {free} / Total {total}{label}"),
    "disk_label_suffix": ("  [{label}]", "  [{label}]"),
    "unknown_error": ("未知错误", "Unknown error"),

    # 侧栏导航与磁盘概览
    "sidebar_brand": ("Any Drive", "Any Drive"),
    "sidebar_subtitle": ("通用磁盘内容迁移工具", "General-purpose disk migration"),
    "sidebar_group_flow": ("迁移流程", "WORKFLOW"),
    "nav_browse": ("01  浏览与选择", "01  Browse & Select"),
    "nav_deps": ("02  依赖检测", "02  Dependencies"),
    "nav_log": ("03  执行与日志", "03  Run & Logs"),
    "nav_verify": ("04  验证 / 回滚 / 清理", "04  Verify / Rollback"),
    "sidebar_disk_title": ("磁盘概览", "Drive overview"),
    "sidebar_source_disk": ("源盘", "Source drive"),
    "sidebar_target_disk": ("目标盘", "Target drive"),
    "sidebar_disk_caption": ("{drive} · {free} / {total}",
                             "{drive} · {free} / {total}"),
    "sidebar_disk_unavailable": ("—", "—"),
    "sidebar_status_prefix": ("● {text}", "● {text}"),
    "sidebar_language": ("语言", "Language"),
    "lang_zh_short": ("中文", "中文"),
    "lang_en_short": ("EN", "EN"),
}

MESSAGES: dict[str, dict[str, str]] = {
    key: {"zh": zh, "en": en} for key, (zh, en) in _ENTRIES.items()
}


def _lang_file() -> Path:
    """语言偏好文件：LOCALAPPDATA 优先，APPDATA 回退，绝不写项目目录。"""
    base = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA") or ""
    return (Path(base) if base else Path(tempfile.gettempdir())) / _APP_DIR_NAME / "lang.txt"


def detect_system_lang() -> str:
    """GetUserDefaultUILanguage + locale 回退探测系统语言。"""
    _en_primary = (0x09, 0x0A, 0x0C, 0x07, 0x08, 0x0B, 0x0D, 0x10, 0x11, 0x12, 0x13, 0x14)
    try:
        if os.name == "nt" and hasattr(ctypes, "windll"):
            primary = int(ctypes.windll.kernel32.GetUserDefaultUILanguage()) & 0xFF
            if primary == 0x04:
                return "zh"
            if primary in _en_primary:
                return "en"
    except Exception:
        pass
    try:
        # locale.getdefaultlocale 自 3.11 起弃用且未来会移除；存在时优先用（返回 zh_CN 这类值），否则回退 getlocale
        getter = getattr(locale, "getdefaultlocale", None)
        name = (getter()[0] if callable(getter) else locale.getlocale()[0]) or ""
        return "zh" if name.lower().startswith(("zh", "chinese")) else "en"
    except Exception:
        return DEFAULT_LANG


def load_lang() -> str:
    """优先级：ANY_DRIVE_MIGRATE_LANG > lang.txt 偏好 > 系统 UI 语言。"""
    env_value = os.environ.get("ANY_DRIVE_MIGRATE_LANG", "").strip().lower()
    if env_value.startswith("en") or env_value in ("english", "英文", "英语"):
        return "en"
    if env_value.startswith("zh") or env_value in ("chinese", "中文"):
        return "zh"
    try:
        raw = _lang_file().read_text(encoding="utf-8").strip().lower()
        if raw in LANGUAGES:
            return raw
    except Exception:
        pass
    return detect_system_lang()


def save_lang(lang: str) -> None:
    if lang not in LANGUAGES:
        return
    try:
        path = _lang_file()
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".txt.tmp")
        tmp.write_text(lang, encoding="utf-8")
        os.replace(tmp, path)
    except Exception:
        pass


def get_lang() -> str:
    return _current


def set_lang(lang: str, persist: bool = True) -> str:
    """设置界面语言并同步核心库语言（若核心库已支持）。"""
    global _current
    _current = lang if lang in LANGUAGES else DEFAULT_LANG
    if persist:
        save_lang(_current)
    try:
        import core as core_api
        if hasattr(core_api, "set_language"):
            core_api.set_language(_current)
    except Exception:
        pass
    return _current


def t(key: str, lang: Optional[str] = None, **kwargs: Any) -> str:
    """按当前语言取词条，缺键回退英文，再做安全格式化。"""
    entry = MESSAGES.get(key)
    text = (entry.get(lang or _current) or entry.get("en") or key) if entry else key
    if kwargs:
        try:
            return text.format(**kwargs)
        except (KeyError, IndexError, ValueError, TypeError):
            return text
    return text
