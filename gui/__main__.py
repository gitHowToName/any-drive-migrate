# -*- coding: utf-8 -*-
"""支持 `python -m gui` / `pythonw -m gui` 直接启动图形界面。"""

import os
import sys
import tempfile
import traceback
from pathlib import Path

# 双击 .cmd 时工作目录可能是任意位置，切回项目根目录更稳妥
_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))
try:
    os.chdir(_ROOT)
except OSError:
    pass


def _report_unexpected_error(exc: BaseException) -> None:
    """pythonw 没有控制台，异常必须落盘并尽量弹窗提示。"""
    detail = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
    log_path = Path(tempfile.gettempdir()) / "any-drive-migrate-gui-error.log"
    try:
        log_path.write_text(detail, encoding="utf-8")
    except OSError:
        pass
    try:
        import tkinter.messagebox as mb
        mb.showerror("Any Drive Migrate", f"{type(exc).__name__}: {exc}\n\nLog: {log_path}")
    except Exception:
        pass


def main() -> None:
    try:
        from .app import main as app_main
        app_main()
    except BaseException as exc:  # noqa: BLE001 - 顶层兜底，避免静默退出
        _report_unexpected_error(exc)
        raise


if __name__ == "__main__":
    main()
