# -*- coding: utf-8 -*-
"""业务动作 Mixin：依赖扫描、预检、迁移、体检、回滚、重新同步与清理。"""

from __future__ import annotations

import os
import threading
from tkinter import messagebox
from typing import Any

from . import i18n
from .utils import core, fmt_size, is_inside, norm_path


class ActionMixin:
    def start_scan_deps(self) -> None:
        old_paths = self._old_paths_for_scan()
        if not old_paths:
            messagebox.showinfo(i18n.t("deps_scan_title"), i18n.t("deps_no_paths"))
            return
        extra_roots = self._extra_roots_for_scan()

        def worker() -> None:
            try:
                hits = core.scan_dependencies(old_paths, extra_roots=extra_roots)
                self._post("deps", hits, None)
                self._log(i18n.t("log_deps_ok", count=len(hits)), "ok")
            except Exception as exc:
                self._post("deps", [], str(exc))
                self._log(i18n.t("log_deps_fail", error=exc), "error")
                raise

        if not self._run_task("scan_deps", worker):
            return
        self.deps.set_scanning()
        self.show_tab("deps")

    def start_preflight(self) -> None:
        if (not self._selected_entries() or not self.root_path()
                or not norm_path(self.var_target.get())):
            messagebox.showinfo(i18n.t("dlg_preflight_title"),
                                i18n.t("dlg_preflight_need"))
            return
        plan = self._build_plan()

        def worker() -> None:
            try:
                results = core.Migrator(plan, self._log, self._progress).preflight()
            except Exception as exc:
                self._post("preflight", [], str(exc), "preflight")
                raise
            self._post("preflight", results, None, "preflight")
            ok = sum(1 for r in results if getattr(r, "ok", False))
            warn = sum(1 for r in results
                       if self.verify._level_of(r, "preflight") == "warn")
            if warn:
                self._log(i18n.t("log_preflight_warn", ok=ok,
                                 total=len(results), warn=warn), "warn")
            else:
                self._log(i18n.t("log_preflight_ok", ok=ok,
                                 total=len(results)), "ok")
            for r in results:
                level = self.verify._level_of(r, "preflight")
                self._log(f"{i18n.t('tag_' + level)} {r.name}: {r.detail}", level)

        if not self._run_task("preflight", worker):
            return
        self.show_tab("verify")

    def start_migrate(self) -> None:
        root = self.root_path()
        target_root = norm_path(self.var_target.get())
        selected = self._selected_entries()
        if not root or not self.current_root:
            messagebox.showwarning(i18n.t("dlg_incomplete_title"),
                                   i18n.t("dlg_missing_root"))
            return
        if not selected:
            messagebox.showwarning(i18n.t("dlg_no_selection_title"),
                                   i18n.t("dlg_no_selection"))
            return
        if not target_root:
            messagebox.showwarning(i18n.t("dlg_incomplete_title"),
                                   i18n.t("dlg_missing_target"))
            return
        if is_inside(target_root, root) or is_inside(root, target_root):
            messagebox.showerror(i18n.t("dlg_path_conflict_title"),
                                 i18n.t("dlg_path_conflict"))
            return
        drive = os.path.splitdrive(target_root)[0] + os.sep
        if not os.path.isdir(target_root) and not os.path.isdir(drive):
            messagebox.showerror(i18n.t("dlg_target_invalid_title"),
                                 i18n.t("dlg_target_invalid"))
            return
        plan = self._build_plan()
        pairs = self._plan_pairs(plan)
        total = sum(int(getattr(e, "size", 0) or 0) for e in selected)
        rewrite = self.var_strategy.get() == self.STRATEGY_REWRITE
        free_text = (fmt_size(self._target_free_bytes)
                     if self._target_free_bytes is not None else i18n.t("dash"))
        lines = [
            i18n.t("confirm_intro"), "",
            i18n.t("confirm_count", count=len(selected)),
            i18n.t("confirm_total", total=fmt_size(total)),
            i18n.t("confirm_target", target=target_root),
            i18n.t("confirm_target_free", free=free_text),
            i18n.t("confirm_strategy_rewrite" if rewrite
                   else "confirm_strategy_shortcut"),
            i18n.t("confirm_fallback_on" if (rewrite and self.var_junction_fallback.get())
                   else "confirm_fallback_off"), "",
            i18n.t("confirm_mapping_header"),
        ]
        lines.extend(f"  {old}  →  {new}" for old, new in pairs[:20])
        if len(pairs) > 20:
            lines.append(i18n.t("confirm_more_fmt", count=len(pairs) - 20))
        lines.extend(["", i18n.t("confirm_warn1"), i18n.t("confirm_warn2"),
                      "", i18n.t("confirm_question")])
        if not messagebox.askokcancel(i18n.t("dlg_confirm_migrate_title"),
                                      "\n".join(lines), icon="warning"):
            return

        def worker() -> None:
            migrator = core.Migrator(plan, self._log, self._progress)
            results = migrator.migrate()
            if isinstance(results, (list, tuple)) and results:
                self._post("verify", list(results), None, "verify")
            try:
                core.broadcast_env_change()
            except Exception as exc:
                self._log(i18n.t("log_env_warn", error=exc), "warn")

        if not self._run_task("migrate", worker):
            return
        self.show_tab("log")

    def _after_migrate(self) -> None:
        if messagebox.askyesno(i18n.t("dlg_migrate_done_title"),
                               i18n.t("dlg_migrate_done")):
            self.start_verify()

    def refresh_state(self) -> None:
        def worker() -> None:
            try:
                self._post("state", core.Migrator.load_state())
            except Exception as exc:
                self._post("state", None)
                self._log(i18n.t("log_state_fail", error=exc), "warn")

        threading.Thread(target=worker, daemon=True).start()

    def start_verify(self) -> None:
        plan = self._current_plan_or_state()
        if plan is None:
            messagebox.showinfo(i18n.t("verify_title_dlg"), i18n.t("verify_need_plan"))
            return

        def worker() -> None:
            try:
                results = core.verify_plan(plan)
                self._post("verify", results, None, "verify")
                ok = sum(1 for r in results if getattr(r, "ok", False))
                self._log(i18n.t("log_verify_ok", ok=ok, total=len(results)),
                          "ok" if ok == len(results) else "warn")
            except Exception as exc:
                self._post("verify", [], str(exc), "verify")
                self._log(i18n.t("log_verify_fail", error=exc), "error")
                raise

        if not self._run_task("verify", worker):
            return
        self.show_tab("verify")

    def start_rollback(self) -> None:
        if not messagebox.askokcancel(i18n.t("dlg_rollback_title"),
                                      i18n.t("dlg_rollback_msg"), icon="warning"):
            return
        plan = self._current_plan_or_state()
        if plan is None:
            messagebox.showinfo(i18n.t("dlg_rollback_title"),
                                i18n.t("rollback_need_plan"))
            return

        def worker() -> None:
            core.Migrator(plan, self._log, self._progress).rollback()
            try:
                core.broadcast_env_change()
            except Exception as exc:
                self._log(i18n.t("log_env_warn", error=exc), "warn")

        if not self._run_task("rollback", worker):
            return
        self.show_tab("log")

    def start_resync(self) -> None:
        plan = self._current_plan_or_state()
        if plan is None:
            messagebox.showinfo(i18n.t("act_resync"), i18n.t("resync_need_plan"))
            return

        def worker() -> None:
            core.Migrator(plan, self._log, self._progress).resync()

        if not self._run_task("resync", worker):
            return
        self.show_tab("log")

    def start_cleanup(self) -> None:
        mode = messagebox.askyesnocancel(i18n.t("dlg_cleanup_mode_title"),
                                         i18n.t("dlg_cleanup_mode_msg"), icon="warning")
        if mode is None:
            return
        permanent = bool(mode)
        if permanent:
            if not messagebox.askyesno(i18n.t("dlg_cleanup_perm_title"),
                                       i18n.t("dlg_cleanup_perm_msg"), icon="warning"):
                return
        else:
            if not messagebox.askokcancel(i18n.t("dlg_cleanup_title"),
                                          i18n.t("dlg_cleanup_msg"), icon="warning"):
                return
            if not messagebox.askyesno(i18n.t("dlg_cleanup_final_title"),
                                       i18n.t("dlg_cleanup_final_msg"), icon="warning"):
                return

        def worker() -> None:
            # cleanup_backup 用返回值报告护栏结果（日志只记录实际发生的删除），必须写进日志供用户核对
            result = core.Migrator.cleanup_backup(confirm=True, log_fn=self._log,
                                                  permanent=permanent)
            if result:
                text = str(result)
                low = text.lower()
                aborted = any(marker in low for marker in ("中止", "失败", "aborted", "failed"))
                self._log(text, "warn" if aborted else "info")

        if not self._run_task("cleanup", worker):
            return
        self.show_tab("log")
