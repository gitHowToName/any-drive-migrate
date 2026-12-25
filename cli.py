#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""any-drive-migrate 命令行入口（仅使用 Python 标准库）。

用法示例：
    python cli.py disks
    python cli.py list "C:\\Users\\<用户名>\\AppData\\Local\\SomeApp"
    python cli.py scan --root "C:\\Users\\<用户名>\\AppData\\Local\\SomeApp" --items "Config"
    python cli.py migrate --plan plan.json
    python cli.py verify --plan plan.json
    python cli.py resync
    python cli.py rollback
    python cli.py cleanup --confirm
    python cli.py privacy
"""

from __future__ import annotations

import argparse
import dataclasses
import datetime
import json
import os
import sys
import traceback
from pathlib import Path
from typing import Any, Callable

BASE_DIR = Path(__file__).resolve().parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

try:
    import migrate_core as core
except ImportError as exc:  # pragma: no cover - 仅在运行环境缺文件时触发
    print(f"[ERROR] 无法加载 migrate_core.py：{exc}", file=sys.stderr)
    raise SystemExit(2)


# --------------------------------------------------------------------------- #
# 日志与通用工具
# --------------------------------------------------------------------------- #

def make_logger(verbose: bool = False) -> Callable[..., None]:
    """同时写入 core.LOG_FILE 与控制台（verbose 时输出全部级别）。"""
    log_path = Path(core.LOG_FILE)
    log_path.parent.mkdir(parents=True, exist_ok=True)

    def emit(message: str, level: str = "info") -> None:
        level = str(level or "info").lower()
        stamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        try:
            with log_path.open("a", encoding="utf-8") as fh:
                fh.write(f"[{stamp}] [{level}] {message}\n")
        except OSError:
            pass
        if verbose or level in {"error", "warn", "warning", "success", "result"}:
            stream = sys.stderr if level in {"error", "warn", "warning"} else sys.stdout
            print(f"[{level}] {message}", file=stream)

    return emit


def make_progress(verbose: bool = False) -> Callable[..., None]:
    def progress(*args: Any) -> None:
        if not verbose:
            return
        if len(args) >= 3:
            print(f"  [{args[0]}/{args[1]}] {args[2]}")
        elif args:
            print("  " + " ".join(str(a) for a in args))

    return progress


def as_dict(obj: Any) -> Any:
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        return dataclasses.asdict(obj)
    if isinstance(obj, dict):
        return obj
    if hasattr(obj, "__dict__"):
        return {k: v for k, v in vars(obj).items() if not k.startswith("_")}
    return str(obj)


def get_field(obj: Any, *names: str, default: Any = None) -> Any:
    data = as_dict(obj)
    if isinstance(data, dict):
        for name in names:
            if name in data:
                return data[name]
        lower_map = {str(k).lower(): v for k, v in data.items()}
        for name in names:
            if name.lower() in lower_map:
                return lower_map[name.lower()]
    return default


def dump_json(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, indent=2, default=str)


def build_dataclass(cls: type, data: dict[str, Any], **extra: Any) -> Any:
    """按 dataclass 字段构造对象，忽略未知键并补齐缺失字段。"""
    merged = dict(data)
    merged.update(extra)
    if not dataclasses.is_dataclass(cls):
        return cls(**merged)
    accepted = {f.name for f in dataclasses.fields(cls)}
    kwargs = {k: v for k, v in merged.items() if k in accepted}
    for field in dataclasses.fields(cls):
        if field.name in kwargs:
            continue
        if field.default is not dataclasses.MISSING:
            kwargs[field.name] = field.default
        elif field.default_factory is not dataclasses.MISSING:  # type: ignore[attr-defined]
            kwargs[field.name] = field.default_factory()  # type: ignore[misc]
        elif field.name in {"size_bytes", "size", "file_count", "total_bytes", "free_bytes"}:
            kwargs[field.name] = 0
        elif field.name in {"is_dir", "create_junction", "rewrite_refs", "is_junction"}:
            kwargs[field.name] = False
        else:
            kwargs[field.name] = ""
    return cls(**kwargs)


def build_plan(data: dict[str, Any]) -> Any:
    selections = []
    for item in data.get("selections", []) or []:
        if not isinstance(item, dict):
            selections.append(item)
            continue
        source = item.get("source")
        relative = item.get("relative", "")
        if not source and relative:
            source = os.path.join(data.get("root", ""), relative)
        selections.append(build_dataclass(core.SelectionItem, item, source=source, relative=relative))
    return build_dataclass(
        core.MigrationPlan,
        data,
        selections=selections,
    )


def load_plan_file(path: str) -> Any:
    with open(path, "r", encoding="utf-8") as fh:
        data = json.load(fh)
    if not isinstance(data, dict):
        raise ValueError("计划文件必须为 JSON 对象")
    return build_plan(data)


def load_plan_from_state() -> Any:
    state = core.Migrator.load_state()
    if not state:
        raise RuntimeError("未找到 state.json，无法恢复迁移计划；请先执行 migrate 或使用 --plan 指定计划文件")
    if isinstance(state, dict) and isinstance(state.get("plan"), dict):
        return build_plan(state["plan"])
    if isinstance(state, dict):
        data = dict(state)
        selections = data.get("selections")
        if not selections and data.get("pairs"):
            target_root = os.path.normpath(data.get("target_root", ""))
            selections = []
            for pair in data["pairs"]:
                if not isinstance(pair, (list, tuple)) or len(pair) < 2:
                    continue
                source, new = pair[0], pair[1]
                try:
                    relative = os.path.relpath(new, target_root)
                except ValueError:
                    relative = os.path.basename(source)
                selections.append({
                    "source": source,
                    "relative": relative,
                    "is_dir": os.path.isdir(source) or not os.path.splitext(source)[1],
                })
            data["selections"] = selections
        return build_plan(data)
    raise RuntimeError("state.json 格式无法识别")


def print_checks(checks: Any, log_fn: Callable[..., None]) -> bool:
    """打印 CheckResult 列表，全部通过返回 True。"""
    if not isinstance(checks, (list, tuple)):
        return True
    all_ok = True
    for check in checks:
        ok = bool(get_field(check, "ok", "passed", "success", default=True))
        name = get_field(check, "name", "title", default="检查")
        detail = get_field(check, "detail", "message", default="")
        all_ok = all_ok and ok
        mark = "PASS" if ok else "FAIL"
        log_fn(f"[{mark}] {name}: {detail}", "info" if ok else "error")
    return all_ok


def format_time(value: Any) -> str:
    if value is None or value == "":
        return "-"
    if isinstance(value, (int, float)):
        if value > 1e12:
            value /= 1000.0
        try:
            return datetime.datetime.fromtimestamp(value).strftime("%Y-%m-%d %H:%M")
        except (OSError, OverflowError, ValueError):
            return str(value)
    return str(value)[:16]


def format_size(value: Any) -> str:
    if value is None:
        return "-"
    if isinstance(value, (int, float)):
        try:
            return core.format_size(int(value))
        except Exception:
            return str(value)
    return str(value)


# --------------------------------------------------------------------------- #
# 子命令实现
# --------------------------------------------------------------------------- #

def cmd_disks(args: argparse.Namespace, log_fn: Callable[..., None]) -> int:
    log_fn("列出磁盘")
    disks = core.list_disks()
    rows = []
    for disk in disks:
        total = get_field(disk, "total_bytes", "total", "capacity", default=0) or 0
        free = get_field(disk, "free_bytes", "free", "available", default=0) or 0
        name = get_field(disk, "letter", "device", "path", "root", "drive", "name", default="")
        label = get_field(disk, "label", "volume_label", default="")
        rows.append({
            "disk": str(name),
            "label": str(label),
            "total": format_size(total),
            "free": format_size(free),
        })
    if args.json:
        print(dump_json(rows))
    else:
        print(f"{'磁盘':<10} {'卷标':<20} {'总容量':>12} {'可用空间':>12}")
        print("-" * 58)
        for row in rows:
            print(f"{row['disk']:<10} {row['label']:<20} {row['total']:>12} {row['free']:>12}")
    return 0


def cmd_list(args: argparse.Namespace, log_fn: Callable[..., None]) -> int:
    folder = os.path.abspath(args.folder)
    log_fn(f"列出目录：{folder}")
    if not os.path.isdir(folder):
        log_fn(f"目录不存在：{folder}", "error")
        return 1
    entries = core.list_entries(folder, max_seconds=args.max_seconds)
    rows = []
    for entry in entries:
        is_dir = bool(get_field(entry, "is_dir", "isdir", "directory", default=False))
        rows.append({
            "name": get_field(entry, "name", default=""),
            "type": "目录" if is_dir else "文件",
            "size": format_size(get_field(entry, "size_bytes", "size", "total_size", default=None)),
            "created": format_time(get_field(entry, "created", "created_at", "ctime", default=None)),
            "file_count": get_field(entry, "file_count", "files", default=None),
        })
    if args.json:
        print(dump_json(rows))
    else:
        print(f"{'名称':<36} {'类型':<6} {'大小':>12} {'创建时间':<18} {'文件数':>8}")
        print("-" * 86)
        for row in rows:
            files = "-" if row["file_count"] is None else str(row["file_count"])
            print(
                f"{str(row['name']):<36} {row['type']:<6} {row['size']:>12} "
                f"{row['created']:<18} {files:>8}"
            )
    return 0


def cmd_scan(args: argparse.Namespace, log_fn: Callable[..., None]) -> int:
    root = os.path.abspath(args.root)
    old_paths = [os.path.abspath(os.path.join(root, item)) for item in args.items]
    extra_roots = [os.path.abspath(p) for p in (args.extra_root or [])]
    log_fn(f"扫描依赖引用：root={root}, items={len(old_paths)}")
    hits = core.scan_dependencies(old_paths, extra_roots=extra_roots or None)
    hit_list = list(hits) if hits is not None else []
    if args.json:
        print(dump_json([as_dict(h) for h in hit_list]))
    else:
        print(f"发现 {len(hit_list)} 处依赖引用：")
        for hit in hit_list:
            path = get_field(hit, "path", "file", "config_path", "source", default="")
            kind = get_field(hit, "kind", "type", "category", default="")
            detail = get_field(hit, "snippet", "detail", "match", "value", "description", default="")
            count = get_field(hit, "occurrences", "count", default=None)
            suffix = f" (x{count})" if count is not None else ""
            print(f"  - [{kind}] {path}{suffix}  {detail}")
    return 0


def cmd_migrate(args: argparse.Namespace, log_fn: Callable[..., None], progress_fn: Callable[..., None]) -> int:
    plan = load_plan_file(args.plan)
    log_fn(f"开始迁移：root={get_field(plan, 'root', default='')} -> target={get_field(plan, 'target_root', default='')}")
    migrator = core.Migrator(plan, log_fn, progress_fn)
    print_checks(migrator.preflight(), log_fn)
    checks = migrator.migrate()
    print_checks(checks, log_fn)
    log_fn("迁移完成", "success")
    return 0


def cmd_resync(args: argparse.Namespace, log_fn: Callable[..., None], progress_fn: Callable[..., None]) -> int:
    plan = load_plan_from_state()
    log_fn("开始增量同步")
    print_checks(core.Migrator(plan, log_fn, progress_fn).resync(), log_fn)
    log_fn("增量同步完成", "success")
    return 0


def cmd_verify(args: argparse.Namespace, log_fn: Callable[..., None]) -> int:
    plan = load_plan_file(args.plan) if args.plan else load_plan_from_state()
    log_fn("执行迁移校验")
    result = core.verify_plan(plan)
    if args.json:
        print(dump_json(result if isinstance(result, (list, dict)) else as_dict(result)))
    else:
        if isinstance(result, (list, tuple)):
            if not result:
                print("校验结果：无异常")
            for item in result:
                ok = bool(get_field(item, "ok", "passed", "success", default=True))
                name = get_field(item, "name", "title", default="检查")
                detail = get_field(item, "detail", "message", default="")
                print(f"  [{'PASS' if ok else 'FAIL'}] {name}: {detail}")
        elif isinstance(result, dict) or dataclasses.is_dataclass(result):
            data = as_dict(result)
            ok = get_field(data, "ok", "passed", "success", "valid", default=None)
            print("校验结果：" + ("通过" if ok else "请检查以下详情"))
            for key, value in data.items():
                if key not in {"ok", "passed", "success", "valid"}:
                    print(f"  {key}: {value}")
        else:
            print("校验结果：" + str(result))
    ok = get_field(result, "ok", "passed", "success", "valid", default=True)
    if isinstance(result, (list, tuple)) and result:
        ok = all(get_field(item, "ok", "passed", "success", default=True) for item in result)
    if ok is False:
        log_fn("校验未通过", "error")
        return 1
    log_fn("校验通过", "success")
    return 0


def cmd_rollback(args: argparse.Namespace, log_fn: Callable[..., None], progress_fn: Callable[..., None]) -> int:
    plan = load_plan_from_state()
    log_fn("开始回滚")
    print_checks(core.Migrator(plan, log_fn, progress_fn).rollback(), log_fn)
    log_fn("回滚完成", "success")
    return 0


def cmd_cleanup(args: argparse.Namespace, log_fn: Callable[..., None]) -> int:
    log_fn("执行备份清理" + ("（已确认）" if args.confirm else "（预演）"))
    result = core.Migrator.cleanup_backup(confirm=args.confirm, log_fn=log_fn)
    if result:
        print(str(result))
    return 0


def cmd_privacy(args: argparse.Namespace, log_fn: Callable[..., None]) -> int:
    sys.path.insert(0, str(BASE_DIR / "tools"))
    from privacy_check import check_privacy

    root = Path(args.root).resolve() if args.root else BASE_DIR
    log_fn(f"执行隐私自检：{root}")
    hits, code = check_privacy(root)
    if hits:
        print(f"发现 {len(hits)} 处疑似隐私数据：")
        for hit in hits:
            print("  " + hit)
        log_fn(f"隐私自检发现 {len(hits)} 处疑似隐私数据", "error")
    else:
        print("未发现隐私数据")
        log_fn("隐私自检通过", "success")
    return code


# --------------------------------------------------------------------------- #
# 参数解析
# --------------------------------------------------------------------------- #

def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--verbose", action="store_true", default=argparse.SUPPRESS, help="输出详细日志")

    parser = argparse.ArgumentParser(
        prog="cli.py",
        description=f"{core.APP_NAME} {core.APP_VERSION} - Windows 通用磁盘内容迁移工具命令行",
    )
    parser.add_argument("--verbose", action="store_true", help="输出详细日志")
    subs = parser.add_subparsers(dest="command", required=True)

    p = subs.add_parser("disks", parents=[common], help="列出磁盘与可用空间")
    p.add_argument("--json", action="store_true", help="以 JSON 输出")
    p.set_defaults(func=lambda a, log, prog: cmd_disks(a, log))

    p = subs.add_parser("list", parents=[common], help="列出目录一层条目")
    p.add_argument("folder", help="目标目录")
    p.add_argument("--json", action="store_true", help="以 JSON 输出")
    p.add_argument("--max-seconds", type=float, default=20.0, help="大小统计超时（秒）")
    p.set_defaults(func=lambda a, log, prog: cmd_list(a, log))

    p = subs.add_parser("scan", parents=[common], help="扫描选中项的依赖引用")
    p.add_argument("--root", required=True, help="迁移根目录")
    p.add_argument("--items", action="append", required=True, help="相对路径，可重复指定")
    p.add_argument("--extra-root", action="append", help="额外扫描范围，可重复指定")
    p.add_argument("--json", action="store_true", help="以 JSON 输出")
    p.set_defaults(func=lambda a, log, prog: cmd_scan(a, log))

    p = subs.add_parser("migrate", parents=[common], help="按 JSON 计划执行迁移")
    p.add_argument("--plan", required=True, help="plan.json 路径")
    p.set_defaults(func=cmd_migrate)

    p = subs.add_parser("resync", parents=[common], help="从 state.json 执行增量同步")
    p.set_defaults(func=lambda a, log, prog: cmd_resync(a, log, prog))

    p = subs.add_parser("verify", parents=[common], help="校验迁移结果")
    p.add_argument("--plan", help="plan.json 路径；省略时从 state.json 恢复")
    p.add_argument("--json", action="store_true", help="以 JSON 输出")
    p.set_defaults(func=lambda a, log, prog: cmd_verify(a, log))

    p = subs.add_parser("rollback", parents=[common], help="按快照回滚迁移")
    p.set_defaults(func=lambda a, log, prog: cmd_rollback(a, log, prog))

    p = subs.add_parser("cleanup", parents=[common], help="清理备份（需 --confirm 才真正删除）")
    p.add_argument("--confirm", action="store_true", help="确认删除备份")
    p.set_defaults(func=lambda a, log, prog: cmd_cleanup(a, log))

    p = subs.add_parser("privacy", parents=[common], help="运行项目隐私自检")
    p.add_argument("--root", help="待检查目录，默认为项目根目录")
    p.set_defaults(func=lambda a, log, prog: cmd_privacy(a, log))

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    verbose = bool(getattr(args, "verbose", False))
    log_fn = make_logger(verbose)
    progress_fn = make_progress(verbose)
    log_fn(f"命令开始：{args.command}")
    try:
        code = args.func(args, log_fn, progress_fn)
    except KeyboardInterrupt:
        log_fn("用户中断操作", "warn")
        return 130
    except Exception as exc:
        log_fn(f"执行失败：{exc}", "error")
        if verbose:
            traceback.print_exc()
        return 1
    log_fn(f"命令结束：{args.command} (code={code})")
    return code


if __name__ == "__main__":
    raise SystemExit(main())
