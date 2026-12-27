# -*- coding: utf-8 -*-
"""数据模型与迁移计划校验。"""

from __future__ import annotations

from dataclasses import dataclass, field
import os
import re

from .i18n import t as T
from .paths import is_same_or_child, norm


@dataclass
class DiskInfo:
    letter: str
    total: int
    free: int
    label: str = ""


@dataclass
class EntryInfo:
    name: str
    path: str
    is_dir: bool
    size: int
    created: float
    modified: float
    file_count: int = 0
    size_partial: bool = False
    stats_pending: bool = False
    access_denied: bool = False


@dataclass
class RefHit:
    path: str
    kind: str  # env / registry / config / shortcut / process
    occurrences: int
    snippet: str = ""


@dataclass
class SelectionItem:
    source: str
    relative: str
    is_dir: bool


@dataclass
class CheckResult:
    name: str
    ok: bool
    detail: str


def _safe_relative(relative: str) -> str:
    """校验相对路径：拒绝绝对路径与 '..' 越界。"""
    if not isinstance(relative, str) or not relative.strip():
        raise ValueError(T("相对路径不能为空", "Relative path must not be empty"))
    value = relative.strip()
    if os.path.isabs(value) or value.startswith(("/", "\\")) or re.match(r"^[A-Za-z]:", value):
        raise ValueError(T(
            f"相对路径不允许使用绝对路径: {relative}",
            f"Absolute path is not allowed as relative path: {relative}",
        ))
    parts: list[str] = []
    for piece in value.replace("/", "\\").split("\\"):
        if piece in ("", "."):
            continue
        if piece == "..":
            if not parts:
                raise ValueError(T(
                    f"相对路径越界，包含 '..': {relative}",
                    f"Relative path escapes root with '..': {relative}",
                ))
            parts.pop()
        else:
            parts.append(piece)
    if not parts:
        raise ValueError(T(
            f"相对路径无效: {relative}",
            f"Invalid relative path: {relative}",
        ))
    return os.path.normpath(os.path.join(*parts))


def _has_parent_child_overlap(paths: list[str]) -> tuple[str, str] | None:
    norms = [norm(p) for p in paths]
    for i, left in enumerate(norms):
        for j, right in enumerate(norms):
            if i == j or left == right:
                continue
            if is_same_or_child(left, right):
                return paths[i], paths[j]
    return None


@dataclass
class MigrationPlan:
    root: str
    target_root: str
    selections: list[SelectionItem] = field(default_factory=list)
    strategy: str = "rewrite"  # rewrite | shortcut
    create_junction: bool = True
    rewrite_refs: bool = True
    extra_roots: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        if self.strategy not in ("rewrite", "shortcut"):
            raise ValueError(T(
                "strategy 只能是 'rewrite' 或 'shortcut'",
                "strategy must be 'rewrite' or 'shortcut'",
            ))

    def pairs(self, strict: bool = False) -> list[tuple[str, str]]:
        """返回每个选中项 (旧绝对路径, 新绝对路径)。strict=True 时同时拒绝父子重叠。"""
        if strict:
            return self.validate()
        result: list[tuple[str, str]] = []
        target_root = os.path.normpath(self.target_root)
        for item in self.selections:
            rel = _safe_relative(item.relative)
            old = os.path.normpath(item.source) if item.source else os.path.normpath(
                os.path.join(self.root, rel)
            )
            new = os.path.normpath(os.path.join(target_root, rel))
            result.append((old, new))
        return result

    def validate(self) -> list[tuple[str, str]]:
        """完整校验：相对路径越界、重复项与父子路径重叠；返回安全的 pairs。"""
        if not self.root or not self.target_root:
            raise ValueError(T("源根目录与目标根目录不能为空", "Root and target root must not be empty"))
        root = os.path.normpath(self.root)
        target_root = os.path.normpath(self.target_root)
        pairs: list[tuple[str, str]] = []
        seen_old: set[str] = set()
        seen_new: set[str] = set()
        for item in self.selections:
            rel = _safe_relative(item.relative)
            old = os.path.normpath(item.source) if item.source else os.path.normpath(
                os.path.join(root, rel)
            )
            new = os.path.normpath(os.path.join(target_root, rel))
            norm_old, norm_new = norm(old), norm(new)
            if not is_same_or_child(norm_old, root):
                raise ValueError(T(
                    f"选中项不在源根目录下: {old}",
                    f"Selection is outside root: {old}",
                ))
            if norm_old in seen_old or norm_new in seen_new:
                raise ValueError(T(
                    f"存在重复选中项: {old} -> {new}",
                    f"Duplicate selection: {old} -> {new}",
                ))
            seen_old.add(norm_old)
            seen_new.add(norm_new)
            pairs.append((old, new))
        overlap_old = _has_parent_child_overlap([old for old, _new in pairs])
        if overlap_old:
            raise ValueError(T(
                f"父子路径不能同时选中，否则切开会破坏备份层级: {overlap_old[0]} / {overlap_old[1]}",
                f"Parent and child paths cannot both be selected: {overlap_old[0]} / {overlap_old[1]}",
            ))
        overlap_new = _has_parent_child_overlap([new for _old, new in pairs])
        if overlap_new:
            raise ValueError(T(
                f"目标路径存在父子重叠: {overlap_new[0]} / {overlap_new[1]}",
                f"Target paths overlap as parent and child: {overlap_new[0]} / {overlap_new[1]}",
            ))
        return pairs

    def target_of(self, source: str) -> str:
        """返回 source 对应的迁移目标路径；未匹配时按相对 root 的位置推断。"""
        key = norm(source)
        for old, new in self.pairs():
            if norm(old) == key:
                return new
        root = os.path.normpath(self.root)
        src = os.path.normpath(source)
        try:
            rel = os.path.relpath(src, root)
        except ValueError:
            rel = os.path.basename(src)
        if rel == ".":
            rel = os.path.basename(src)
        return os.path.normpath(os.path.join(os.path.normpath(self.target_root), rel))
