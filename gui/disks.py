# -*- coding: utf-8 -*-
"""磁盘、目标建议与根目录扫描 Mixin。"""

from __future__ import annotations

import os
import threading
import traceback
import tkinter as tk
from tkinter import filedialog, messagebox
from typing import Any

from . import i18n
from .utils import core, is_inside, norm_path


class DiskMixin:
    def refresh_disks(self, initial: bool = False) -> None:
        def worker() -> None:
            try:
                self._post("disks", core.list_disks())
            except Exception as exc:
                self._post("done", "read_disks", str(exc), traceback.format_exc())

        if initial:
            threading.Thread(target=worker, daemon=True).start()
        else:
            self._run_task("refresh_disks", worker)

    def _apply_disks(self, disks: list[Any]) -> None:
        self.disks = list(disks)
        first = not self.var_root.get().strip()
        self.browse.update_disk_labels(self.disks, select_first=first)
        if first and self.disks:
            letter = self.disks[0].letter.rstrip("\\/") + os.sep
            self.var_root.set(letter)
            self._suggest_target(letter)
            self.start_scan_root()
        elif self.disks:
            letter = self._disk_letter_of(self.root_path())
            for idx, disk in enumerate(self.disks):
                if disk.letter.rstrip("\\/").upper() == letter.rstrip("\\/").upper():
                    self.browse.combo_disk.current(idx)
                    break
            self._refresh_target_free()
        else:
            self.var_disk.set("")
        self.sidebar.update_disks()

    @staticmethod
    def _disk_letter_of(path: str) -> str:
        try:
            drive = os.path.splitdrive(os.path.abspath(path))[0]
            return (drive + os.sep).upper() if drive else ""
        except Exception:
            return ""

    def _suggest_target(self, root: str) -> None:
        """单盘时绝不把目标建议为浏览根目录的子目录，并明确提示跨盘更优。"""
        root_letter = self._disk_letter_of(root).rstrip("\\/").upper()
        others = [d for d in self.disks
                  if d.letter.rstrip("\\/").upper() != root_letter]
        if others:
            best = max(others, key=lambda d: d.free)
            suggestion = os.path.join(best.letter.rstrip("\\/") + os.sep,
                                      "MigratedItems")
            hint = "target_hint_cross_disk"
        else:
            home = os.path.join(os.path.expanduser("~"), "MigratedItems")
            drive = (root_letter + os.sep) if root_letter else os.sep
            suggestion = ""
            if not is_inside(home, root) and not is_inside(root, home):
                suggestion = home
            else:
                for name in ("MigratedItems", "MigratedItemsTarget"):
                    candidate = os.path.join(drive, name)
                    if not is_inside(candidate, root) and not is_inside(root, candidate):
                        suggestion = candidate
                        break
            hint = ("target_hint_single_disk" if suggestion
                    else "target_hint_conflict")
        self.var_target.set(suggestion)
        self.browse.set_target_hint(hint)
        self._refresh_target_free()

    def _on_target_changed(self) -> None:
        self._refresh_target_free()
        self.browse.refresh_selected_list()
        self.sidebar.update_disks()

    def _refresh_target_free(self) -> None:
        """目标盘剩余空间在后台线程查询，避免主线程阻塞。"""
        target = norm_path(self.var_target.get())
        self._target_free_seq += 1
        seq = self._target_free_seq
        self._target_free_bytes = None
        self.browse.set_target_free(None)
        if not target:
            return

        def worker() -> None:
            try:
                free = core.get_drive_free_bytes(target)
            except Exception:
                free = None
            self._post("target_free", seq, target, free)

        threading.Thread(target=worker, daemon=True).start()

    def browse_root(self) -> None:
        chosen = filedialog.askdirectory(title=i18n.t("browse_root_title"))
        if chosen:
            path = norm_path(chosen)
            self.var_root.set(path)
            self._suggest_target(path)
            self.start_scan_root()

    def browse_target(self) -> None:
        chosen = filedialog.askdirectory(title=i18n.t("browse_target_title"))
        if chosen:
            self.var_target.set(norm_path(chosen))

    def browse_extra_root(self, entry: tk.Widget) -> None:
        chosen = filedialog.askdirectory(title=i18n.t("browse_extra_title"))
        if chosen:
            current = self.var_extra_roots.get().strip()
            self.var_extra_roots.set(
                (current + " ; " if current else "") + norm_path(chosen))

    def on_disk_selected(self) -> None:
        idx = self.browse.combo_disk.current()
        if 0 <= idx < len(self.disks):
            letter = self.disks[idx].letter.rstrip("\\/") + os.sep
            self.var_root.set(letter)
            self._suggest_target(letter)
            self.start_scan_root()

    def start_scan_root(self) -> None:
        root = self.root_path()
        if not root or not os.path.isdir(root):
            messagebox.showwarning(i18n.t("dlg_invalid_dir_title"),
                                   i18n.t("dlg_invalid_dir"))
            return
        self.var_root.set(root)
        self.gen += 1
        gen = self.gen
        self._refresh_target_free()

        def worker() -> None:
            try:
                # 第一阶段：立即列出整层；第二阶段：并行统计各目录并逐行刷新
                entries = core.list_entries(root, with_stats=False)
                self._post("entries", gen, root, entries, None)
                self._log(i18n.t("log_scan_root_ok", count=len(entries)), "ok")
                dirs = [entry.path for entry in entries if entry.is_dir]

                def on_result(full_path: str, size: int, count: int,
                              partial: bool, denied: bool) -> None:
                    self._post("entry_stats", gen, norm_path(full_path),
                               size, count, partial, denied)

                def on_progress(done: int, total: int) -> None:
                    self._post("stats_progress", gen, done, total)

                core.stats_batch(dirs, on_result=on_result, on_progress=on_progress)
                self._post("stats_complete", gen)
            except Exception as exc:
                self._post("entries", gen, root, [], str(exc))
                self._log(i18n.t("log_scan_root_fail", error=exc), "error")

        # 浏览与统计不占用任务锁：用户仍可勾选、切换页签与操作
        if self.busy:
            return
        threading.Thread(target=worker, daemon=True).start()
        self.notebook.select(self.tab_browse)
