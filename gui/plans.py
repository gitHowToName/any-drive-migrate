# -*- coding: utf-8 -*-
"""计划构造 Mixin：统一根目录来源、选择项转换与 state.json 计划恢复。"""

from __future__ import annotations

import os
from typing import Any, Optional

from .utils import core, norm_path, rel_of, split_extra_roots


class PlanMixin:
    def root_path(self) -> str:
        """预览、计划、依赖与校验共用的唯一根目录来源。"""
        return norm_path(self.var_root.get())

    def _selected_entries(self) -> list[Any]:
        return [self.entries[iid] for iid in sorted(self.checked)
                if iid in self.entries]

    def _extra_roots_for_scan(self) -> Optional[list[str]]:
        return split_extra_roots(self.var_extra_roots.get()) or None

    def _old_paths_for_scan(self) -> list[str]:
        selected = [norm_path(e.path) for e in self._selected_entries()]
        return selected or ([self.current_root] if self.current_root else [])

    def _build_plan(self) -> Any:
        root = self.root_path()
        target_root = norm_path(self.var_target.get())
        selections = [core.SelectionItem(
            source=norm_path(e.path),
            relative=rel_of(e.path, root),
            is_dir=bool(e.is_dir),
        ) for e in self._selected_entries()]
        rewrite = self.var_strategy.get() == self.STRATEGY_REWRITE
        return core.MigrationPlan(
            root=root, target_root=target_root, selections=selections,
            strategy=self.var_strategy.get(),
            create_junction=bool(self.var_junction_fallback.get()) if rewrite else True,
            rewrite_refs=rewrite,
            extra_roots=self._extra_roots_for_scan() or [],
        )

    def _plan_pairs(self, plan: Any) -> list[tuple[str, str]]:
        pairs: list[tuple[str, str]] = []
        try:
            for item in plan.pairs():
                if isinstance(item, (tuple, list)) and len(item) >= 2:
                    pairs.append((str(item[0]), str(item[1])))
                elif hasattr(item, "source") and hasattr(item, "target"):
                    pairs.append((str(item.source), str(item.target)))
        except Exception:
            pairs = []
        if pairs:
            return pairs
        for sel in getattr(plan, "selections", []) or []:
            pairs.append((str(sel.source),
                          os.path.join(plan.target_root, sel.relative)))
        return pairs

    def _plan_from_state(self, state: Any) -> Optional[Any]:
        if not isinstance(state, dict):
            return None
        root, target = state.get("root", ""), state.get("target_root", "")
        pairs = state.get("pairs") or []
        if not root or not target or not pairs:
            return None
        selections = []
        for pair in pairs:
            if not isinstance(pair, (list, tuple)) or len(pair) < 2 or not pair[0]:
                continue
            old = str(pair[0])
            selections.append(core.SelectionItem(
                source=norm_path(old), relative=rel_of(old, root),
                is_dir=os.path.isdir(old)))
        if not selections:
            return None
        return core.MigrationPlan(
            root=root, target_root=target, selections=selections,
            strategy=state.get("strategy", self.STRATEGY_REWRITE),
            create_junction=bool(state.get("create_junction", True)),
            rewrite_refs=bool(state.get("rewrite_refs", True)),
        )

    def _current_plan_or_state(self) -> Optional[Any]:
        """优先按勾选构造计划；无勾选时从 state.json 恢复计划供体检/回滚/同步使用。"""
        if self._selected_entries() and self.root_path() and norm_path(self.var_target.get()):
            return self._build_plan()
        try:
            state = core.Migrator.load_state()
        except Exception:
            return None
        return self._plan_from_state(state)
