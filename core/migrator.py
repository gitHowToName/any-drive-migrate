# -*- coding: utf-8 -*-
"""体检、复制校验、同卷备份切换、引用改写、回滚与清理。"""

from __future__ import annotations

import hashlib
import os
import shutil
import stat
import subprocess
import time
import traceback

from .cleanup import cleanup_backup
from .constants import CREATE_NO_WINDOW, VERIFY_TIMEOUT_SECONDS
from .disk_browse import _walk_dir_stats
from .discovery import scan_dependencies
from .env_process import effective_environ, find_blocking_processes
from .i18n import t as T
from .links import (
    _get_reparse_tag, _link_path_for, _link_points_to, create_junction,
    create_shortcut, remove_reparse_point,
)
from .models import CheckResult, MigrationPlan, SelectionItem, _has_parent_child_overlap
from .paths import _path_size_quick_info, format_size, get_drive_free_bytes, is_same_or_child, norm
from .refs import (
    _apply_reference_changes, _plan_reference_changes, _restore_snapshots,
    _strip_snapshot_secrets,
)
from .state import (
    _load_state_internal, _log, _new_state, _progress, _runtime_path, _save_state,
)
from .variants import _ENV_ROOT_VARS

# 这些环境变量指向盘根或用户主目录等「宽泛根目录」，不能整体映射到 target_root
_PROTECTED_ROOT_VARS = tuple(dict.fromkeys(_ENV_ROOT_VARS + ("SystemDrive",)))


def _is_broad_root(root: str) -> bool:
    """判断 root 是否为盘根、用户主目录等宽泛根。

    把这类根目录整体映射到 target_root，会让引用中所有位于该根之下、
    并未迁移的路径（例如 %SystemRoot% 下的系统文件、%LOCALAPPDATA% 下的其他应用目录）被误改写，
    因此不为它们生成「浏览根 -> 目标根」兜底映射。
    """
    if not root:
        return True
    path = os.path.normpath(root)
    _drive, tail = os.path.splitdrive(path)
    if not tail.strip("\\/"):
        return True
    protected: list[str] = []
    try:
        env = effective_environ()
    except Exception:
        env = {}
    for var in _PROTECTED_ROOT_VARS:
        value = env.get(var) or ""
        if not value:
            continue
        protected.append(value if var != "SystemDrive" else value.rstrip("\\/") + "\\")
    home = os.path.expanduser("~")
    if home:
        protected.append(home)
        for sub in ("Desktop", "Documents", "Downloads"):
            protected.append(os.path.join(home, sub))
    return any(is_same_or_child(item, path) for item in protected if item)


def _root_reference_pair(plan: MigrationPlan) -> tuple[str, str] | None:
    """浏览根 -> 目标根的兜底映射对；宽泛根不生成（仅精确匹配路径本身）。"""
    root = os.path.normpath(plan.root) if plan.root else ""
    target_root = os.path.normpath(plan.target_root) if plan.target_root else ""
    if not root or not target_root:
        return None
    if any(norm(old) == norm(root) for old, _new in plan.pairs()):
        return None
    if _is_broad_root(root):
        return None
    return root, target_root


def _plan_from_state(state: dict) -> MigrationPlan:
    """依据 state.json 重建与已迁移记录一致的计划，避免 resync 混用当前浏览根。"""
    saved = state.get("plan") if isinstance(state.get("plan"), dict) else {}
    root = str(saved.get("root") or state.get("root") or "")
    target_root = str(saved.get("target_root") or state.get("target_root") or "")
    selections: list[SelectionItem] = []
    for old, new in state.get("pairs", []):
        old_s, new_s = str(old), str(new)
        try:
            rel = os.path.relpath(new_s, target_root) if target_root else os.path.basename(old_s)
        except ValueError:
            rel = os.path.basename(old_s)
        selections.append(SelectionItem(
            source=old_s, relative=rel, is_dir=os.path.isdir(new_s) if new_s else False,
        ))
    return MigrationPlan(
        root=root,
        target_root=target_root,
        selections=selections,
        strategy=str(saved.get("strategy") or state.get("strategy") or "rewrite"),
        create_junction=bool(saved.get("create_junction", state.get("create_junction", True))),
        rewrite_refs=bool(saved.get("rewrite_refs", state.get("rewrite_refs", True))),
        extra_roots=list(saved.get("extra_roots") or state.get("extra_roots") or []),
    )


def _reference_scope(
    plan: MigrationPlan,
) -> tuple[list[tuple[str, str]], list[tuple[str, str]]]:
    """返回 (前缀匹配的选中项映射, 仅精确匹配的浏览根映射)。

    许多程序在配置里记录的是应用根目录（例如 ...\\SomeApp），而用户可能只选中
    其中的 Config / Cache 子目录；把 root -> target_root 作为「精确匹配」映射纳入，
    才能让这类引用被检出并改写，同时不会波及 root 下未被迁移的其他子路径。
    """
    pairs = list(plan.pairs())
    root_pair = _root_reference_pair(plan)
    return pairs, ([root_pair] if root_pair else [])


def _reference_pairs(plan: MigrationPlan) -> list[tuple[str, str]]:
    """前缀匹配的引用映射对（选中项 + 适用的浏览根映射）。"""
    pairs, exact_pairs = _reference_scope(plan)
    return pairs + exact_pairs


def verify_plan(plan: MigrationPlan) -> list[CheckResult]:
    """检查目标项存在、引用是否仍指向旧路径、链接是否生效。"""
    results: list[CheckResult] = []
    pairs = plan.pairs()
    missing = [new for _old, new in pairs if not os.path.exists(new)]
    if pairs and not missing:
        results.append(CheckResult(T("目标副本存在", "Target copies exist"), True,
                                   T(f"全部 {len(pairs)} 项已就位", f"All {len(pairs)} items are in place")))
    else:
        results.append(CheckResult(
            T("目标副本存在", "Target copies exist"), False,
            T(f"缺失 {len(missing)} 项: " + ", ".join(missing[:3]),
              f"Missing {len(missing)} items: " + ", ".join(missing[:3])),
        ))
    old_paths = [old for old, _new in pairs]
    if plan.strategy == "shortcut" or not plan.rewrite_refs:
        results.append(CheckResult(
            T("旧路径引用", "Old path references"), True,
            T("快捷方式策略保留原路径引用，由 Junction / .lnk 透明重定向",
              "Shortcut strategy keeps old references via transparent Junction / .lnk redirection"),
        ))
    elif old_paths:
        ref_pairs, exact_pairs = _reference_scope(plan)
        exact_paths = [old for old, _new in exact_pairs]
        hits = [
            hit for hit in scan_dependencies(
                [old for old, _new in ref_pairs] + exact_paths,
                extra_roots=plan.extra_roots or None,
                exact_paths=exact_paths or None,
            )
            if hit.kind in ("env", "registry", "config", "shortcut")
        ]
        if hits:
            results.append(CheckResult(
                T("旧路径引用", "Old path references"), False,
                T(f"仍有 {len(hits)} 处引用指向旧路径，示例: {hits[0].path}",
                  f"{len(hits)} references still point to old paths, e.g.: {hits[0].path}"),
            ))
        else:
            results.append(CheckResult(
                T("旧路径引用", "Old path references"), True,
                T("未发现指向旧路径的环境/注册表/配置/快捷方式引用",
                  "No env/registry/config/shortcut references to old paths found"),
            ))
    else:
        results.append(CheckResult(T("旧路径引用", "Old path references"), True,
                                   T("无选中项", "No selected items")))

    need_link = plan.strategy == "shortcut" or (plan.strategy == "rewrite" and plan.create_junction)
    if need_link:
        bad_links = [
            _link_path_for(old, os.path.isdir(new))
            for old, new in pairs
            if not os.path.lexists(_link_path_for(old, os.path.isdir(new)))
            or not _link_points_to(_link_path_for(old, os.path.isdir(new)), new)
        ]
        if bad_links:
            results.append(CheckResult(
                T("链接生效", "Links effective"), False,
                T(f"{len(bad_links)} 项链接缺失或指向错误: " + ", ".join(bad_links[:3]),
                  f"{len(bad_links)} links missing or pointing elsewhere: " + ", ".join(bad_links[:3])),
            ))
        else:
            results.append(CheckResult(
                T("链接生效", "Links effective"), True,
                T(f"全部 {len(pairs)} 项链接指向新位置", f"All {len(pairs)} links point to new locations"),
            ))
    else:
        results.append(CheckResult(T("链接策略", "Link policy"), True,
                                   T("未要求创建 Junction/快捷方式", "No Junction/shortcut requested")))
    return results


def _ignore_reparse(directory: str, names: list[str]) -> set[str]:
    """copytree 回退时跳过所有 reparse point，绝不跟随 Junction。"""
    skip: set[str] = set()
    for name in names:
        path = os.path.join(directory, name)
        try:
            st = os.lstat(path)
            if getattr(st, "st_file_attributes", 0) & 0x400 or stat.S_ISLNK(st.st_mode):
                skip.add(name)
        except OSError:
            continue
    return skip


def _sha256_file(path: str, deadline: float) -> tuple[str | None, bool]:
    digest = hashlib.sha256()
    try:
        with open(path, "rb") as handle:
            while True:
                if time.monotonic() > deadline:
                    return None, False
                chunk = handle.read(1024 * 1024)
                if not chunk:
                    break
                digest.update(chunk)
    except OSError:
        return None, False
    return digest.hexdigest(), True


def _collect_files(root: str, deadline: float) -> dict[str, tuple[int, str]] | None:
    files: dict[str, tuple[int, str]] = {}
    stack = [root]
    while stack:
        if time.monotonic() > deadline:
            return None
        current = stack.pop()
        try:
            with os.scandir(current) as it:
                for entry in it:
                    try:
                        st = entry.stat(follow_symlinks=False)
                        if _get_reparse_tag(entry.path) is not None or getattr(
                            st, "st_file_attributes", 0
                        ) & 0x400 or entry.is_symlink():
                            continue
                        rel = os.path.relpath(entry.path, root)
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(entry.path)
                        else:
                            files[rel] = (int(st.st_size), entry.path)
                    except OSError:
                        continue
        except OSError:
            continue
    return files


class Migrator:
    """执行复制、校验、策略切换、引用改写、回滚与备份清理。"""

    def __init__(self, plan: MigrationPlan, log_fn=None, progress_fn=None):
        self.plan = plan
        self.log_fn = log_fn
        self.progress_fn = progress_fn
        self.state: dict = _new_state(plan)
        saved = _load_state_internal()
        if saved and saved.get("status") in ("migrated", "partial", "applying_refs", "failed") \
                and norm(saved.get("root", "")) == norm(plan.root) \
                and norm(saved.get("target_root", "")) == norm(plan.target_root):
            self.state = saved

    def _log(self, msg: str, level: str = "INFO") -> None:
        _log(msg, level, self.log_fn)

    def _progress(self, cur: int, total: int, desc: str) -> None:
        _progress(self.progress_fn, cur, total, desc)

    @staticmethod
    def load_state() -> dict | None:
        return _load_state_internal()

    def _sync_state_from_plan(self) -> None:
        self.state["pairs"] = [
            [os.path.normpath(a), os.path.normpath(b)] for a, b in self.plan.pairs()
        ]
        self.state["strategy"] = self.plan.strategy
        self.state["create_junction"] = bool(self.plan.create_junction)
        self.state["rewrite_refs"] = bool(self.plan.rewrite_refs)

    def preflight(self, require_apps_closed: bool = True) -> list[CheckResult]:
        """执行迁移前检查；不修改任何数据（瞬时改名探测会立即还原）。"""
        checks: list[CheckResult] = []
        try:
            pairs = self.plan.pairs()
        except ValueError as exc:
            checks.append(CheckResult(T("计划校验", "Plan validation"), False, str(exc)))
            self._fail_preflight(checks)
        if not pairs:
            checks.append(CheckResult(T("选中项", "Selections"), False,
                                      T("没有选中任何待迁移项", "No items selected for migration")))
            self._fail_preflight(checks)
        checks.append(CheckResult(T("选中项", "Selections"), True,
                                  T(f"共 {len(pairs)} 项", f"{len(pairs)} items")))

        overlap = _has_parent_child_overlap([old for old, _new in pairs])
        if overlap:
            checks.append(CheckResult(
                T("父子路径重叠", "Parent-child overlap"), False,
                T(f"父子路径不能同时选中，否则切开会破坏备份层级: {overlap[0]} / {overlap[1]}",
                  f"Parent and child paths cannot both be selected: {overlap[0]} / {overlap[1]}"),
            ))
        conflicts: list[str] = []
        missing: list[str] = []
        existing_targets: list[str] = []
        for old, new in pairs:
            if not os.path.exists(old):
                missing.append(old)
            if is_same_or_child(new, old) or is_same_or_child(new, self.plan.root):
                conflicts.append(T(f"{new} 位于源目录内", f"{new} is inside source directory"))
            if os.path.lexists(new):
                existing_targets.append(new)
        if is_same_or_child(self.plan.target_root, self.plan.root):
            conflicts.append(T("目标根目录位于源根目录内", "Target root is inside source root"))
        if existing_targets:
            conflicts.append(T(
                "目标已存在，拒绝覆盖: " + ", ".join(existing_targets[:3]),
                "Target already exists; refusing to overwrite: " + ", ".join(existing_targets[:3]),
            ))
        if missing:
            checks.append(CheckResult(T("源路径存在", "Sources exist"), False,
                                      T("缺失: ", "Missing: ") + ", ".join(missing[:3])))
        else:
            checks.append(CheckResult(T("源路径存在", "Sources exist"), True,
                                      T("全部源路径存在", "All source paths exist")))
        if conflicts:
            checks.append(CheckResult(T("目标位置", "Target location"), False, "; ".join(conflicts)))
        else:
            checks.append(CheckResult(T("目标位置", "Target location"), True,
                                      T("目标与源目录不重叠且不存在同名项",
                                        "Targets do not overlap sources and do not exist yet")))

        needed = 0
        partial = False
        for old, _new in pairs:
            size, is_partial = _path_size_quick_info(old)
            needed += size
            partial = partial or is_partial
        free = get_drive_free_bytes(self.plan.target_root)
        space_detail = T(f"需要 {format_size(needed)}，目标可用 {format_size(free)}",
                         f"Required {format_size(needed)}, free on target {format_size(free)}")
        if partial:
            space_detail += T("（统计超时，结果不确定，保守拒绝）",
                              " (size scan timed out; uncertain, conservatively blocked)")
        checks.append(CheckResult(T("磁盘空间", "Disk space"), not partial and free >= needed, space_detail))

        blockers = find_blocking_processes([old for old, _new in pairs])
        if require_apps_closed and blockers:
            checks.append(CheckResult(
                T("进程占用", "Blocking processes"), False,
                T(f"{len(blockers)} 个进程正在使用源目录，请先关闭: " + ", ".join(blockers[:3]),
                  f"{len(blockers)} processes are using source paths; close them first: " + ", ".join(blockers[:3])),
            ))
        else:
            checks.append(CheckResult(T("进程占用", "Blocking processes"), True,
                                      T("未发现占用源目录的进程", "No blocking processes found")))

        if require_apps_closed and not blockers and not missing:
            probe_failures = self._probe_rename(pairs)
            if probe_failures:
                checks.append(CheckResult(
                    T("改名探测", "Rename probe"), False,
                    T("以下路径瞬时改名失败，完整模式已阻断: " + ", ".join(probe_failures[:3]),
                      "Temporary rename failed for these paths; full mode blocked: " + ", ".join(probe_failures[:3])),
                ))
            else:
                checks.append(CheckResult(T("改名探测", "Rename probe"), True,
                                          T("源路径可正常改名", "Source paths can be renamed")))
        return self._fail_preflight(checks)

    def _fail_preflight(self, checks: list[CheckResult]) -> list[CheckResult]:
        if not all(c.ok for c in checks):
            detail = "; ".join(c.detail for c in checks if not c.ok)
            self._log(T("预检失败: ", "Preflight failed: ") + detail, "ERROR")
            raise RuntimeError(T("迁移预检未通过: ", "Migration preflight failed: ") + detail)
        return checks

    def _probe_rename(self, pairs: list[tuple[str, str]]) -> list[str]:
        """瞬时改名并立即还原，用于探测源项是否可重命名；绝不遗留改名状态。"""
        from .constants import _preload_stdlib_modules
        _preload_stdlib_modules()
        failures: list[str] = []
        for old, _new in pairs:
            if not os.path.exists(old) or _get_reparse_tag(old) is not None:
                continue
            parent = os.path.dirname(old)
            probe = os.path.join(parent, f".{os.path.basename(old)}.__migrate_probe_{os.getpid()}")
            if os.path.lexists(probe):
                continue
            renamed = False
            try:
                os.rename(old, probe)
                renamed = True
            except OSError as exc:
                failures.append(f"{old}: {exc}")
                continue
            finally:
                if renamed:
                    try:
                        os.rename(probe, old)
                    except OSError as exc:
                        self._log(T(f"改名探测还原失败 {probe} -> {old}: {exc}",
                                    f"Failed to restore rename probe {probe} -> {old}: {exc}"), "ERROR")
                        raise
        return failures

    def _copy_items(self, pairs: list[tuple[str, str]]) -> None:
        total = len(pairs)
        for index, (old, new) in enumerate(pairs, 1):
            self._progress(index, total, T("复制", "Copying") + " " + os.path.basename(old))
            self._log(T(f"开始复制: {old} -> {new}", f"Started copying: {old} -> {new}"))
            parent = os.path.dirname(new)
            if parent:
                os.makedirs(parent, exist_ok=True)
            if os.path.isdir(old) and not _get_reparse_tag(old):
                cmd = ["robocopy", old, new, "/E", "/COPY:DAT", "/DCOPY:DAT", "/XJ",
                       "/R:1", "/W:1", "/NFL", "/NDL", "/NP", "/MT:8"]
                try:
                    proc = subprocess.run(
                        cmd, capture_output=True, text=True, errors="replace",
                        creationflags=CREATE_NO_WINDOW, timeout=7200,
                    )
                    if proc.returncode >= 8:
                        raise RuntimeError(T(
                            f"robocopy 失败 (code={proc.returncode}): " + (proc.stdout or proc.stderr or "")[-800:],
                            f"robocopy failed (code={proc.returncode}): " + (proc.stdout or proc.stderr or "")[-800:],
                        ))
                    self._log(T(f"robocopy 完成 code={proc.returncode}: {old} -> {new}",
                                f"robocopy finished code={proc.returncode}: {old} -> {new}"))
                except FileNotFoundError:
                    shutil.copytree(old, new, dirs_exist_ok=True, symlinks=True, ignore=_ignore_reparse)
                    self._log(T(f"robocopy 不可用，回退 shutil.copytree (symlinks=True): {old} -> {new}",
                                f"robocopy unavailable; fallback shutil.copytree (symlinks=True): {old} -> {new}"))
            elif os.path.isfile(old):
                shutil.copy2(old, new)
                self._log(T(f"文件复制完成: {old} -> {new}", f"File copy finished: {old} -> {new}"))
            else:
                raise RuntimeError(T(f"跳过非常规源路径（链接或不存在）: {old}",
                                     f"Skipping non-regular source path (link or missing): {old}"))

    def _verify_copies(self, pairs: list[tuple[str, str]]) -> list[CheckResult]:
        """逐文件 SHA256 校验；超时一律判失败，绝不标 ok=True。"""
        checks: list[CheckResult] = []
        total = len(pairs)
        for index, (old, new) in enumerate(pairs, 1):
            self._progress(index, total, T("校验", "Verifying") + " " + os.path.basename(old))
            name = os.path.basename(old)
            if not os.path.exists(new):
                checks.append(CheckResult(name, False, T(f"目标不存在: {new}", f"Target missing: {new}")))
                continue
            deadline = time.monotonic() + VERIFY_TIMEOUT_SECONDS
            if os.path.isfile(old) and os.path.isfile(new):
                src_size, dst_size = os.path.getsize(old), os.path.getsize(new)
                if src_size != dst_size:
                    checks.append(CheckResult(name, False, T(
                        f"文件大小不一致: {src_size} != {dst_size}",
                        f"File size mismatch: {src_size} != {dst_size}")))
                    continue
                src_hash, ok1 = _sha256_file(old, deadline)
                dst_hash, ok2 = _sha256_file(new, deadline)
                if not (ok1 and ok2):
                    checks.append(CheckResult(name, False,
                                              T("SHA256 校验超时", "SHA256 verification timed out")))
                elif src_hash != dst_hash:
                    checks.append(CheckResult(name, False, T("SHA256 校验不一致", "SHA256 mismatch")))
                else:
                    checks.append(CheckResult(name, True,
                                              T(f"{format_size(dst_size)} 一致（SHA256 通过）",
                                                f"{format_size(dst_size)} matches (SHA256 verified)")))
                continue
            if os.path.isdir(old) and os.path.isdir(new):
                src_files = _collect_files(old, deadline)
                dst_files = _collect_files(new, deadline)
                if src_files is None or dst_files is None:
                    checks.append(CheckResult(name, False,
                                              T("目录遍历超时，无法完成校验", "Directory walk timed out; verification incomplete")))
                    continue
                if set(src_files) != set(dst_files):
                    checks.append(CheckResult(name, False, T(
                        f"文件清单不一致: {len(src_files)} vs {len(dst_files)}",
                        f"File list mismatch: {len(src_files)} vs {len(dst_files)}")))
                    continue
                mismatch = ""
                timeout = False
                for rel, (src_size, src_path) in src_files.items():
                    dst_size, dst_path = dst_files[rel]
                    if src_size != dst_size:
                        mismatch = rel
                        break
                    h1, ok1 = _sha256_file(src_path, deadline)
                    h2, ok2 = _sha256_file(dst_path, deadline)
                    if not (ok1 and ok2):
                        timeout = True
                        break
                    if h1 != h2:
                        mismatch = rel
                        break
                if timeout:
                    checks.append(CheckResult(name, False,
                                              T("SHA256 校验超时", "SHA256 verification timed out")))
                elif mismatch:
                    checks.append(CheckResult(name, False, T(
                        f"文件内容不一致: {mismatch}", f"File content mismatch: {mismatch}")))
                else:
                    checks.append(CheckResult(name, True, T(
                        f"{len(src_files)} 个文件 SHA256 一致",
                        f"{len(src_files)} files verified by SHA256")))
            else:
                checks.append(CheckResult(name, False,
                                          T("源与目标类型不一致", "Source and target types differ")))
        failed = [c for c in checks if not c.ok]
        if failed:
            raise RuntimeError(T("目标校验未通过，源数据保持不变: ",
                                 "Target verification failed; source data untouched: ")
                               + "; ".join(f"{c.name}: {c.detail}" for c in failed[:5]))
        return checks

    def _create_backup_and_link(self, pairs: list[tuple[str, str]], stamp: str) -> None:
        """同卷瞬时改名备份源项，再在原路径创建 Junction / .lnk；按深度降序避免父子覆盖。"""
        from .constants import _preload_stdlib_modules
        from .constants import BACKUP_DIR_MARKER
        _preload_stdlib_modules()
        self.state["backups"] = []
        self.state["links"] = []
        _save_state(self.state)
        ordered = sorted(pairs, key=lambda p: (-p[0].rstrip("\\/").count("\\"), -len(p[0])))
        processed_olds: list[str] = []
        total = len(ordered)
        for index, (old, new) in enumerate(ordered, 1):
            self._progress(index, total, T("切换", "Cutting over") + " " + os.path.basename(old))
            if any(is_same_or_child(old, done) for done in processed_olds):
                self._log(T(f"跳过已被父项包含的源路径: {old}", f"Skipping source covered by parent: {old}"), "WARN")
                continue
            if not os.path.exists(old):
                raise RuntimeError(T(f"源路径缺失，无法创建备份: {old}", f"Source missing; cannot back up: {old}"))
            is_dir = os.path.isdir(old)
            link_path = _link_path_for(old, is_dir)
            if os.path.lexists(link_path) and (
                _get_reparse_tag(link_path) is not None
                or os.path.splitext(link_path)[1].lower() == ".lnk"
            ):
                if _link_points_to(link_path, new):
                    self._log(T(f"原路径已是指向目标的链接，跳过: {link_path}",
                                f"Original path already links to target; skipping: {link_path}"))
                    processed_olds.append(old)
                    continue
                raise RuntimeError(T(f"原路径已是其他链接，拒绝覆盖: {link_path}",
                                     f"Original path is another link; refusing overwrite: {link_path}"))
            backup_name = f"{index:03d}_{os.path.basename(old)}"
            parent = os.path.dirname(old)
            if norm(parent) == norm(old):
                backup_root = str(_runtime_path("BACKUP_ROOT"))
                if os.path.splitdrive(backup_root)[0].lower() != os.path.splitdrive(old)[0].lower():
                    raise RuntimeError(T("盘根备份目录与源不在同一卷，无法瞬时改名",
                                         "Drive-root backup directory is not on the same volume as source"))
            else:
                backup_root = os.path.join(parent, f"{BACKUP_DIR_MARKER}{stamp}")
            backup_path = os.path.join(backup_root, backup_name)
            os.makedirs(backup_root, exist_ok=True)
            os.rename(old, backup_path)
            processed_olds.append(old)
            self._log(T(f"同卷改名备份: {old} -> {backup_path}",
                        f"Same-volume rename backup: {old} -> {backup_path}"))
            entry = {
                "source": old, "backup": backup_path, "backup_root": backup_root,
                "link": link_path, "target": new,
                "link_kind": "junction" if is_dir else "lnk",
            }
            self.state["backups"].append(entry)
            link_created = False
            try:
                if is_dir:
                    create_junction(link_path, new)
                else:
                    create_shortcut(link_path, new)
                link_created = True
                self.state["links"].append(link_path)
                _save_state(self.state)
            except Exception as exc:
                self._log(T(f"创建链接失败，立即还原备份 {backup_path} -> {old}: {exc}",
                            f"Link creation failed; restoring backup {backup_path} -> {old}: {exc}"), "ERROR")
                # 链接可能已部分建立（或已建立后 _save_state 失败）：先撤掉链接，再把备份改回原名
                if link_created or os.path.lexists(link_path):
                    try:
                        remove_reparse_point(link_path)
                    except Exception as cleanup_exc:
                        self._log(T(f"清理未完成的链接失败 {link_path}: {cleanup_exc}",
                                    f"Failed to clean up incomplete link {link_path}: {cleanup_exc}"), "WARN")
                if link_created and self.state["links"] and self.state["links"][-1] == link_path:
                    self.state["links"].pop()
                os.rename(backup_path, old)
                self.state["backups"].pop()
                _save_state(self.state)
                raise

    def migrate(self) -> list[CheckResult]:
        """完整执行迁移，返回体检结果；任何失败都不会删除原始源数据。"""
        self._log(T(f"=== 开始迁移 root={self.plan.root} -> {self.plan.target_root} ===",
                    f"=== Migration started root={self.plan.root} -> {self.plan.target_root} ==="))
        state_started = False
        try:
            self.state = _new_state(self.plan)
            self._sync_state_from_plan()
            self.state["status"] = "preflight"
            # 预检只读：通过之后才写入 state.json，避免预检失败覆盖上一次成功迁移的状态、快照与备份记录
            self.preflight()
            self.state["status"] = "copying"
            _save_state(self.state)
            state_started = True

            pairs = self.plan.pairs()
            self._copy_items(pairs)
            self._verify_copies(pairs)

            stamp = time.strftime("%Y%m%d-%H%M%S") + f"-{os.getpid()}"
            need_link = (
                self.plan.strategy == "shortcut"
                or (self.plan.strategy == "rewrite" and self.plan.create_junction)
            )
            if need_link:
                self._create_backup_and_link(pairs, stamp)
            if self.plan.strategy == "rewrite" and self.plan.rewrite_refs:
                self.state["status"] = "applying_refs"
                ref_pairs, exact_pairs = _reference_scope(self.plan)
                exact_paths = [old for old, _new in exact_pairs]
                hits = scan_dependencies(
                    [old for old, _new in ref_pairs] + exact_paths,
                    extra_roots=self.plan.extra_roots or None,
                    exact_paths=exact_paths or None,
                )
                self._log(T(f"引用扫描命中 {len(hits)} 处", f"Reference scan found {len(hits)} hits"))
                changes = _plan_reference_changes(ref_pairs, hits, exact_pairs)
                self.state["snapshots"] = _strip_snapshot_secrets(changes)
                _save_state(self.state)
                applied = _apply_reference_changes(changes, self.log_fn)
                self._log(T(f"已应用 {applied} 处引用改写", f"Applied {applied} reference rewrites"))
            from .links import broadcast_env_change
            broadcast_env_change()
            self.state["status"] = "migrated"
            self.state["timestamp"] = time.time()
            _save_state(self.state)
            result = verify_plan(self.plan)
            self._log(T("=== 迁移完成 ===", "=== Migration completed ==="))
            return result
        except Exception as exc:
            self._log(T(f"迁移失败（源数据未被删除）: {exc}\n{traceback.format_exc()}",
                        f"Migration failed (source data untouched): {exc}\n{traceback.format_exc()}"), "ERROR")
            if state_started:
                self.state["status"] = "failed"
                self.state["error"] = str(exc)
                try:
                    _save_state(self.state)
                except Exception:
                    pass
            raise

    def resync(self) -> list[CheckResult]:
        """幂等重新执行引用改写，用于修复或新增依赖。"""
        self._log(T("=== 开始引用重同步 ===", "=== Reference resync started ==="))
        saved = _load_state_internal()
        if saved:
            self.state = saved
        if self.state.get("status") not in ("migrated", "partial", "applying_refs"):
            raise RuntimeError(T("当前没有已完成的迁移状态，无法执行 resync",
                                 "No completed migration state; resync unavailable"))
        # 以 state.json 重建计划：即使 CLI/GUI 用不同浏览根调用 resync，
        # 引用范围与最终校验仍严格对应这一次迁移记录。
        state_plan = _plan_from_state(self.state)
        self.plan = state_plan
        if self.plan.strategy != "rewrite" or not self.plan.rewrite_refs:
            self._log(T("当前策略不要求改写引用，resync 跳过",
                        "Current strategy does not rewrite references; resync skipped"))
            return verify_plan(self.plan)
        ref_pairs, exact_pairs = _reference_scope(self.plan)
        exact_paths = [old for old, _new in exact_pairs]
        hits = scan_dependencies(
            [old for old, _new in ref_pairs] + exact_paths,
            extra_roots=self.plan.extra_roots or None,
            exact_paths=exact_paths or None,
        )
        changes = _plan_reference_changes(ref_pairs, hits, exact_pairs)
        snapshots = self.state.setdefault("snapshots", {"env": [], "registry": [], "config": [], "shortcut": []})
        for bucket, items in _strip_snapshot_secrets(changes).items():
            existing = {
                (it.get("hive"), it.get("key"), it.get("value"))
                if bucket in ("env", "registry") else it.get("path")
                for it in snapshots.setdefault(bucket, [])
            }
            for item in items:
                key = ((item.get("hive"), item.get("key"), item.get("value"))
                       if bucket in ("env", "registry") else item.get("path"))
                if key not in existing:
                    snapshots[bucket].append(item)
                    existing.add(key)
        _save_state(self.state)
        applied = _apply_reference_changes(changes, self.log_fn)
        from .links import broadcast_env_change
        broadcast_env_change()
        self._log(T(f"resync 完成，新应用 {applied} 处改写",
                    f"resync completed; applied {applied} new rewrites"))
        return verify_plan(self.plan)

    def rollback(self) -> list[CheckResult]:
        """还原引用与备份、移除本工具创建的链接；目标副本保留。"""
        self._log(T("=== 开始回滚 ===", "=== Rollback started ==="))
        saved = _load_state_internal()
        if saved:
            self.state = saved
        status = self.state.get("status")
        # 进程若在切替阶段被中断，state.json 仍是 copying/preflight 但已记录了备份，也必须允许回滚
        interrupted_cutover = status in ("preflight", "copying") and bool(self.state.get("backups"))
        if status not in ("migrated", "failed", "partial", "applying_refs") and not interrupted_cutover:
            raise RuntimeError(T("当前状态不可回滚", "Current state cannot be rolled back"))
        snapshots = self.state.get("snapshots", {})
        expected = sum(len(snapshots.get(bucket, [])) for bucket in ("env", "registry", "config", "shortcut"))
        restored = _restore_snapshots(snapshots, self.log_fn)
        errors: list[str] = []
        if restored < expected:
            errors.append(T(
                f"快照还原不完整: {restored}/{expected} 成功",
                f"Incomplete snapshot restore: {restored}/{expected} succeeded",
            ))
        for link in reversed(self.state.get("links", [])):
            if not os.path.lexists(link):
                continue
            try:
                remove_reparse_point(link)
            except OSError as exc:
                errors.append(T(f"移除链接失败 {link}: {exc}", f"Failed to remove link {link}: {exc}"))
        for entry in reversed(self.state.get("backups", [])):
            source = entry["source"]
            backup = entry["backup"]
            if not os.path.exists(backup):
                errors.append(T(f"备份不存在: {backup}", f"Backup missing: {backup}"))
                continue
            if os.path.lexists(source):
                errors.append(T(f"原路径被占用，无法还原: {source}",
                                f"Original path occupied; cannot restore: {source}"))
                continue
            try:
                os.rename(backup, source)
                self._log(T(f"还原备份: {backup} -> {source}", f"Restored backup: {backup} -> {source}"))
            except OSError as exc:
                errors.append(f"{backup} -> {source}: {exc}")
            from .constants import BACKUP_DIR_MARKER
            candidate = os.path.dirname(backup)
            try:
                if os.path.isdir(candidate) and not os.listdir(candidate):
                    if os.path.basename(candidate).startswith(BACKUP_DIR_MARKER) \
                            or is_same_or_child(candidate, str(_runtime_path("BACKUP_ROOT"))):
                        os.rmdir(candidate)
            except OSError:
                pass
        if errors:
            raise RuntimeError(T("回滚未全部完成: ", "Rollback did not complete: ") + "; ".join(errors[:5]))
        from .links import broadcast_env_change
        broadcast_env_change()
        self.state["status"] = "rolled_back"
        self.state["rollback_timestamp"] = time.time()
        _save_state(self.state)
        self._log(T("=== 回滚完成 ===", "=== Rollback completed ==="))
        return verify_plan(self.plan)

    @staticmethod
    def cleanup_backup(confirm: bool = False, log_fn=None,
                       permanent: bool = False) -> str:
        return cleanup_backup(confirm=confirm, log_fn=log_fn, permanent=permanent)
