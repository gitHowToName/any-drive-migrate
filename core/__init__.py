# -*- coding: utf-8 -*-
"""通用磁盘内容迁移核心引擎（仅依赖 Python 标准库，Windows 平台）。

安全理念：完整复制 + SHA256 校验 + 不删除源数据 + 占用探测 + 状态记录 + 可回滚
+ 仅移入回收站。与迁移内容无关，可用于任意文件夹、文件、缓存或运行时目录。
"""

from __future__ import annotations

from .cleanup import cleanup_backup
from .constants import (
    APP_NAME, APP_VERSION, BACKUP_DIR_MARKER, BACKUP_ROOT, LOG_FILE,
    MAX_CONFIG_BYTES, STATE_DIR, STATE_FILE, _PRELOAD_MODULES,
    _preload_stdlib_modules,
)
from .disk_browse import (list_disks, list_entries, stats_batch,
                          _dir_stats_detail, _walk_dir_stats)
from .discovery import (
    _CACHE_DIR_NAMES, _REG_SCAN_ROOTS, _SKIP_EXTENSIONS, _SKIP_REG_KEY_NAMES,
    _config_roots, _decode_text_bytes, _encode_text, _is_internal_path, _merge_hits,
    _should_skip_dir, scan_dependencies,
)
from .env_process import (
    _SYSTEM_ENV_KEY, _USER_ENV_KEY, _PROCESSENTRY32W, _enumerate_processes,
    _read_reg_values, _self_and_parent_pid, effective_environ,
    find_blocking_processes,
)
from .i18n import T, get_language, set_lang, set_language, t
from .links import (
    _cleanup_empty_dir, _configure_kernel32, _contains_reparse,
    _get_reparse_tag, _has_reparse_attr_file, _is_junction, _junction_target,
    _link_path_for, _link_points_to, _lnk_target, _long_path, _same_path,
    _win_error, broadcast_env_change, create_junction, create_shortcut,
    remove_reparse_point,
)
from .migrator import (
    Migrator, _is_broad_root, _reference_pairs, _reference_scope,
    _root_reference_pair, verify_plan,
)
from .models import (
    CheckResult, DiskInfo, EntryInfo, MigrationPlan, RefHit, SelectionItem,
    _has_parent_child_overlap, _safe_relative,
)
from .paths import (
    _has_reparse_attr, _path_size_quick, _path_size_quick_info, _utf16le,
    format_size, get_drive_free_bytes, is_same_or_child, norm,
)
from .refs import (
    _apply_reference_changes, _parse_reg_display, _plan_reference_changes,
    _read_shortcut_fields, _registry_write, _restore_snapshots,
    _rewrite_shortcut_fields, _hive_from_name,
)
from .state import (
    _load_state_internal, _log, _new_state, _progress, _save_state,
)
from .variants import (
    _ENV_ROOT_VARS, _apply_reverse_replacements, _build_variant_matcher,
    _count_matches, _path_variants, _replace_text, _text_occurrences,
)

__all__ = [
    "APP_NAME", "APP_VERSION", "STATE_DIR", "STATE_FILE", "LOG_FILE", "BACKUP_ROOT",
    "DiskInfo", "EntryInfo", "RefHit", "SelectionItem", "CheckResult", "MigrationPlan",
    "list_disks", "list_entries", "get_drive_free_bytes", "format_size", "norm",
    "is_same_or_child", "scan_dependencies", "find_blocking_processes", "verify_plan",
    "Migrator", "create_junction", "remove_reparse_point", "create_shortcut",
    "broadcast_env_change", "effective_environ",
    "set_language", "get_language", "t", "set_lang", "T", "cleanup_backup",
    "_ENV_ROOT_VARS", "_SYSTEM_ENV_KEY", "_USER_ENV_KEY", "_CACHE_DIR_NAMES",
    "_REG_SCAN_ROOTS", "_SKIP_EXTENSIONS", "_SKIP_REG_KEY_NAMES", "BACKUP_DIR_MARKER",
    "MAX_CONFIG_BYTES", "_PRELOAD_MODULES", "_preload_stdlib_modules",
    "_path_variants", "_build_variant_matcher", "_count_matches", "_replace_text",
    "_apply_reverse_replacements", "_text_occurrences", "_walk_dir_stats",
    "_dir_stats_detail", "stats_batch",
    "_path_size_quick", "_path_size_quick_info", "_utf16le", "_same_path",
    "_long_path", "_link_path_for", "_link_points_to", "_is_junction",
    "_junction_target", "_lnk_target", "_get_reparse_tag", "_has_reparse_attr",
    "_has_reparse_attr_file", "_cleanup_empty_dir", "_configure_kernel32",
    "_contains_reparse", "_win_error", "_plan_reference_changes",
    "_apply_reference_changes", "_restore_snapshots", "_registry_write",
    "_parse_reg_display", "_decode_text_bytes", "_encode_text", "_new_state",
    "_load_state_internal", "_save_state", "_log", "_progress", "_config_roots",
    "_should_skip_dir", "_merge_hits", "_read_reg_values", "_enumerate_processes",
    "_self_and_parent_pid", "_PROCESSENTRY32W", "_hive_from_name",
    "_read_shortcut_fields", "_rewrite_shortcut_fields",
    "_has_parent_child_overlap", "_safe_relative",
    "_is_internal_path", "_is_broad_root", "_root_reference_pair",
    "_reference_scope", "_reference_pairs",
]
