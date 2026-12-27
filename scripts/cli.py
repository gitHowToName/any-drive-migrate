#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""any-drive-migrate 命令行入口（仅使用 Python 标准库）。

用法示例：
    python scripts/cli.py --lang zh disks
    python scripts/cli.py --lang en list "<源目录>"
    python scripts/cli.py scan --root "<源目录>" --items "Config"
    python scripts/cli.py migrate --plan plan.json
    python scripts/cli.py verify --plan plan.json
    python scripts/cli.py resync
    python scripts/cli.py rollback
    python scripts/cli.py cleanup --confirm
    python scripts/cli.py privacy
    python scripts/cli.py selftest
"""

from __future__ import annotations

import argparse
import sys
import traceback
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from scripts import cli_commands as cmds
from scripts.cli_format import make_logger, make_progress, safe_print, setup_console
from scripts.cli_helpers import core, t
from scripts.i18n_cli import (
    LANG_ENV, normalize_lang, resolve_lang, set_language,
    sync_core_language, sync_gui_language,
)


def _peek_lang(argv: list[str]) -> str | None:
    """在解析参数前探测 --lang，确保 --help 按指定语言输出。"""
    for idx, item in enumerate(argv):
        if item == "--lang" and idx + 1 < len(argv):
            return argv[idx + 1]
        if item.startswith("--lang="):
            return item.split("=", 1)[1]
    return None


def _apply_lang(lang: str) -> str:
    """同步 CLI 词典、环境变量、GUI 语言状态与 core 日志语言。"""
    normalized = set_language(lang)
    import os
    os.environ[LANG_ENV] = normalized
    sync_gui_language(normalized)
    sync_core_language(normalized)
    return normalized


def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--verbose", action="store_true", default=argparse.SUPPRESS,
                        help=t("help_verbose"))
    common.add_argument("--lang", default=argparse.SUPPRESS, metavar="zh|en",
                        help=t("help_lang"))

    parser = argparse.ArgumentParser(
        prog="cli.py",
        description=t("desc", app=core.APP_NAME, version=core.APP_VERSION),
    )
    parser.add_argument("--verbose", action="store_true", help=t("help_verbose"))
    parser.add_argument("--lang", default=None, metavar="zh|en", help=t("help_lang"))
    subs = parser.add_subparsers(dest="command", required=True)

    p = subs.add_parser("disks", parents=[common], help=t("help_disks"))
    p.add_argument("--json", action="store_true", help=t("help_json"))
    p.set_defaults(func=lambda a, log, prog: cmds.cmd_disks(a, log))

    p = subs.add_parser("list", parents=[common], help=t("help_list"))
    p.add_argument("folder", help=t("help_folder"))
    p.add_argument("--json", action="store_true", help=t("help_json"))
    p.add_argument("--max-seconds", type=float, default=20.0, help=t("help_max_seconds"))
    p.set_defaults(func=lambda a, log, prog: cmds.cmd_list(a, log))

    p = subs.add_parser("scan", parents=[common], help=t("help_scan"))
    p.add_argument("--root", required=True, help=t("help_root"))
    p.add_argument("--items", action="append", required=True, help=t("help_items"))
    p.add_argument("--extra-root", action="append", help=t("help_extra_root"))
    p.add_argument("--json", action="store_true", help=t("help_json"))
    p.set_defaults(func=lambda a, log, prog: cmds.cmd_scan(a, log))

    p = subs.add_parser("migrate", parents=[common], help=t("help_migrate"))
    p.add_argument("--plan", required=True, help=t("help_plan"))
    p.set_defaults(func=cmds.cmd_migrate)

    p = subs.add_parser("resync", parents=[common], help=t("help_resync"))
    p.set_defaults(func=lambda a, log, prog: cmds.cmd_resync(a, log, prog))

    p = subs.add_parser("verify", parents=[common], help=t("help_verify"))
    p.add_argument("--plan", help=t("help_plan_opt"))
    p.add_argument("--json", action="store_true", help=t("help_json"))
    p.set_defaults(func=lambda a, log, prog: cmds.cmd_verify(a, log))

    p = subs.add_parser("rollback", parents=[common], help=t("help_rollback"))
    p.set_defaults(func=lambda a, log, prog: cmds.cmd_rollback(a, log, prog))

    p = subs.add_parser("cleanup", parents=[common], help=t("help_cleanup"))
    p.add_argument("--confirm", action="store_true", help=t("help_confirm"))
    p.add_argument("--permanent", action="store_true", help=t("help_permanent"))
    p.set_defaults(func=lambda a, log, prog: cmds.cmd_cleanup(a, log))

    p = subs.add_parser("privacy", parents=[common], help=t("help_privacy"))
    p.add_argument("--root", help=t("help_privacy_root"))
    p.set_defaults(func=lambda a, log, prog: cmds.cmd_privacy(a, log))

    p = subs.add_parser("selftest", parents=[common], help=t("help_selftest"),
                        epilog=t("help_selftest_note"))
    p.add_argument("extra", nargs=argparse.REMAINDER, help=t("help_selftest_extra"))
    p.set_defaults(func=lambda a, log, prog: cmds.cmd_selftest(a, log))

    return parser


def main(argv: list[str] | None = None) -> int:
    raw = list(sys.argv[1:] if argv is None else argv)
    setup_console()
    _apply_lang(resolve_lang(_peek_lang(raw)))
    parser = build_parser()
    args = parser.parse_args(raw)
    explicit = normalize_lang(getattr(args, "lang", None))
    if explicit:
        _apply_lang(explicit)
    verbose = bool(getattr(args, "verbose", False))
    log_fn = make_logger(verbose)
    progress_fn = make_progress(verbose)
    log_fn(t("cmd_start", command=args.command))
    try:
        code = int(args.func(args, log_fn, progress_fn))
    except KeyboardInterrupt:
        log_fn(t("user_interrupt"), "WARN")
        return 130
    except Exception as exc:
        log_fn(t("exec_failed", error=exc), "ERROR")
        if verbose:
            safe_print(traceback.format_exc(), file=sys.stderr)
        return 1
    log_fn(t("cmd_end", command=args.command, code=code))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
