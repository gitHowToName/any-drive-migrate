# -*- coding: utf-8 -*-
"""CLI 子命令实现（全部用户可见文本经 i18n_cli.t 双语化）。"""

from __future__ import annotations

import argparse
import dataclasses
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable

from scripts.cli_helpers import (
    BASE_DIR, as_dict, core, format_size, format_time, get_field, load_plan_file,
    load_plan_from_state, print_checks, print_json, print_table, safe_print,
)
from scripts.i18n_cli import t


def cmd_disks(args: argparse.Namespace, log_fn: Callable[..., None]) -> int:
    log_fn(t("listing_disks"))
    rows = []
    for disk in core.list_disks():
        rows.append([
            str(get_field(disk, "letter", "device", "path", "root", "drive", "name", default="")),
            str(get_field(disk, "label", "volume_label", default="")),
            format_size(get_field(disk, "total_bytes", "total", "capacity", default=0) or 0),
            format_size(get_field(disk, "free_bytes", "free", "available", default=0) or 0),
        ])
    if args.json:
        print_json([{"disk": r[0], "label": r[1], "total": r[2], "free": r[3]} for r in rows])
    else:
        print_table([t("hdr_disk"), t("hdr_label"), t("hdr_total"), t("hdr_free")],
                    rows, ["left", "left", "right", "right"])
    return 0


def cmd_list(args: argparse.Namespace, log_fn: Callable[..., None]) -> int:
    folder = os.path.abspath(args.folder)
    log_fn(t("listing_folder", folder=folder))
    if not os.path.isdir(folder):
        log_fn(t("folder_missing", folder=folder), "ERROR")
        return 1
    entries = core.list_entries(folder, max_seconds=args.max_seconds)
    rows = []
    for entry in entries:
        is_dir = bool(get_field(entry, "is_dir", "isdir", "directory", default=False))
        rows.append([
            str(get_field(entry, "name", default="")),
            t("type_dir") if is_dir else t("type_file"),
            format_size(get_field(entry, "size_bytes", "size", "total_size", default=None)),
            format_time(get_field(entry, "created", "created_at", "ctime", default=None)),
            t("na") if get_field(entry, "file_count", "files", default=None) is None
            else str(get_field(entry, "file_count", "files")),
        ])
    if args.json:
        print_json([{"name": r[0], "type": r[1], "size": r[2],
                     "created": r[3], "file_count": r[4]} for r in rows])
    else:
        print_table([t("hdr_name"), t("hdr_type"), t("hdr_size"),
                     t("hdr_created"), t("hdr_file_count")],
                    rows, ["left", "center", "right", "left", "right"])
    return 0


def cmd_scan(args: argparse.Namespace, log_fn: Callable[..., None]) -> int:
    root = os.path.abspath(args.root)
    old_paths = [os.path.abspath(os.path.join(root, item)) for item in args.items]
    extra_roots = [os.path.abspath(p) for p in (args.extra_root or [])]
    log_fn(t("scanning_deps", root=root, count=len(old_paths)))
    hits = core.scan_dependencies(old_paths, extra_roots=extra_roots or None)
    hit_list = list(hits) if hits is not None else []
    if args.json:
        print_json([as_dict(h) for h in hit_list])
    else:
        safe_print(t("deps_found", count=len(hit_list)))
        for hit in hit_list:
            path = get_field(hit, "path", "file", "config_path", "source", default="")
            kind = get_field(hit, "kind", "type", "category", default="")
            detail = get_field(hit, "snippet", "detail", "match", "value", "description", default="")
            count = get_field(hit, "occurrences", "count", default=None)
            suffix = f" (x{count})" if count is not None else ""
            safe_print(f"  - [{kind}] {path}{suffix}  {detail}")
    return 0


def cmd_migrate(args: argparse.Namespace, log_fn: Callable[..., None],
                progress_fn: Callable[..., None]) -> int:
    plan = load_plan_file(args.plan)
    log_fn(t("migration_start", root=get_field(plan, "root", default=""),
             target=get_field(plan, "target_root", default="")))
    migrator = core.Migrator(plan, log_fn, progress_fn)
    # migrate() 内部已执行 preflight()，此处不再重复预检
    checks = migrator.migrate()
    if not print_checks(checks, log_fn):
        log_fn(t("migration_failed"), "ERROR")
        return 1
    log_fn(t("migration_done"))
    return 0


def cmd_resync(args: argparse.Namespace, log_fn: Callable[..., None],
               progress_fn: Callable[..., None]) -> int:
    plan = load_plan_from_state()
    log_fn(t("resync_start"))
    checks = core.Migrator(plan, log_fn, progress_fn).resync()
    if not print_checks(checks, log_fn):
        log_fn(t("resync_failed"), "ERROR")
        return 1
    log_fn(t("resync_done"))
    return 0


def _verify_checks(result: Any) -> tuple[bool, bool]:
    """返回 (是否有结构化结果, 是否全部通过)。"""
    if isinstance(result, (list, tuple)):
        if not result:
            safe_print(t("verify_no_issues"))
            return True, True
        for item in result:
            ok = bool(get_field(item, "ok", "passed", "success", default=True))
            name = get_field(item, "name", "title", default=t("check_default"))
            detail = get_field(item, "detail", "message", default="")
            tail = f": {detail}" if detail else ""
            safe_print(f"  [{'PASS' if ok else 'FAIL'}] {name}{tail}")
        return True, all(get_field(item, "ok", "passed", "success", default=True) for item in result)
    if isinstance(result, dict) or dataclasses.is_dataclass(result):
        data = as_dict(result)
        ok = get_field(data, "ok", "passed", "success", "valid", default=None)
        safe_print(t("verify_ok") if ok is not False else t("verify_review"))
        for key, value in data.items():
            if key not in {"ok", "passed", "success", "valid"}:
                safe_print(f"  {key}: {value}")
        return True, ok is not False
    safe_print(f"{t('verify_start')}: {result}")
    return False, True


def cmd_verify(args: argparse.Namespace, log_fn: Callable[..., None]) -> int:
    plan = load_plan_file(args.plan) if args.plan else load_plan_from_state()
    log_fn(t("verify_start"))
    result = core.verify_plan(plan)
    if args.json:
        print_json(result if isinstance(result, (list, dict)) else as_dict(result))
        ok = True
        if isinstance(result, (list, tuple)):
            ok = all(get_field(item, "ok", "passed", "success", default=True) for item in result)
        elif isinstance(result, dict) or dataclasses.is_dataclass(result):
            ok = get_field(as_dict(result), "ok", "passed", "success", "valid", default=True)
    else:
        _, ok = _verify_checks(result)
    if ok is False:
        log_fn(t("verify_fail"), "ERROR")
        return 1
    log_fn(t("verify_pass"))
    return 0


def cmd_rollback(args: argparse.Namespace, log_fn: Callable[..., None],
                 progress_fn: Callable[..., None]) -> int:
    plan = load_plan_from_state()
    log_fn(t("rollback_start"))
    checks = core.Migrator(plan, log_fn, progress_fn).rollback()
    if not print_checks(checks, log_fn):
        log_fn(t("rollback_failed"), "ERROR")
        return 1
    log_fn(t("rollback_done"))
    return 0


def cmd_cleanup(args: argparse.Namespace, log_fn: Callable[..., None]) -> int:
    log_fn(t("cleanup_confirm") if args.confirm else t("cleanup_dry"))
    result = core.Migrator.cleanup_backup(confirm=args.confirm,
                                          log_fn=log_fn,
                                          permanent=getattr(args, "permanent", False))
    if result:
        safe_print(str(result))
    return 0


def cmd_privacy(args: argparse.Namespace, log_fn: Callable[..., None]) -> int:
    try:
        from privacy_check import check_privacy
    except ImportError as exc:
        log_fn(f"{t('privacy_missing')}: {exc}", "ERROR")
        return 1
    root = Path(args.root).resolve() if args.root else BASE_DIR
    log_fn(t("privacy_start", root=root))
    hits, code = check_privacy(root)
    if hits:
        safe_print(t("privacy_found", count=len(hits)))
        for hit in hits:
            safe_print("  " + hit)
        log_fn(t("privacy_hit", count=len(hits)), "ERROR")
    else:
        safe_print(t("privacy_clean"))
        log_fn(t("privacy_pass"))
    return code


def cmd_selftest(args: argparse.Namespace, log_fn: Callable[..., None]) -> int:
    script = BASE_DIR / "tools" / "selftest.py"
    if not script.is_file():
        log_fn(t("selftest_missing"), "ERROR")
        return 1
    extra = list(getattr(args, "extra", None) or [])
    if extra and extra[0] == "--":
        extra = extra[1:]
    env = os.environ.copy()
    env["PYTHONPATH"] = os.pathsep.join(p for p in (str(BASE_DIR), env.get("PYTHONPATH", "")) if p)
    log_fn(t("selftest_start", script=script))
    try:
        proc = subprocess.run([sys.executable, "-u", str(script), *extra], env=env, check=False)
    except OSError as exc:
        log_fn(t("selftest_spawn_fail", error=exc), "ERROR")
        return 1
    return int(proc.returncode)
