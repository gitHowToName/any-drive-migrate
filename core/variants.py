# -*- coding: utf-8 -*-
"""路径变体生成与单次合并替换（避免多轮二次改写）。"""

from __future__ import annotations

import os
import re
import urllib.parse
from typing import Iterable

from .env_process import effective_environ
from .paths import is_same_or_child

_ENV_ROOT_VARS = (
    "USERPROFILE", "LOCALAPPDATA", "APPDATA", "TEMP", "TMP",
    "ProgramFiles", "ProgramFiles(x86)", "PUBLIC", "OneDrive", "ProgramData",
)

_BOUNDARY_PREFIX = r"(?<![A-Za-z0-9_])"
_BOUNDARY_SUFFIX = r"(?![A-Za-z0-9_])"


def _branch(key: str) -> str:
    """盘根/以分隔符结尾的变体自身即边界，允许紧跟 'C:\\Users' 等子路径。"""
    escaped = re.escape(key)
    if key.endswith(("\\", "/")):
        return escaped
    return escaped + _BOUNDARY_SUFFIX


def _combined_pattern(keys: list[str], exact_keys: Iterable[str] = ()) -> re.Pattern:
    ordered = sorted(set(keys), key=len, reverse=True)
    exact = set(exact_keys)
    branches: list[str] = []
    for key in ordered:
        if key in exact:
            # 精确匹配变体：只匹配路径本身，后面不能再跟路径分隔符或标识符字符，
            # 避免把未迁移的子路径（如 root\Other）误当成 root 整体替换。
            branches.append(re.escape(key) + r"(?![A-Za-z0-9_\\/])")
        else:
            branches.append(_branch(key))
    return re.compile(
        _BOUNDARY_PREFIX + "(?:" + "|".join(branches) + ")",
        re.IGNORECASE,
    )


def _path_variants(old: str, new: str) -> dict[str, str]:
    """生成同一路径的常见书写形式 -> 目标书写形式（键为小写）。"""
    old_n = os.path.normpath(old)
    new_n = os.path.normpath(new)
    variants: dict[str, str] = {}
    env = effective_environ()

    def add(left: str, right: str) -> None:
        if left and len(left) >= 3:
            variants.setdefault(left.lower(), right)

    add(old_n, new_n)
    add(old_n.replace("\\", "/"), new_n.replace("\\", "/"))
    add(old_n.replace("\\", "\\\\"), new_n.replace("\\", "\\\\"))
    add(old_n.replace("\\", "%5C"), new_n.replace("\\", "%5C"))

    old_url = "file:///" + old_n.replace("\\", "/")
    new_url = "file:///" + new_n.replace("\\", "/")
    add(old_url, new_url)
    add(urllib.parse.quote(old_url, safe="/:"), urllib.parse.quote(new_url, safe="/:"))

    # 通用编辑器/配置写法：$USER_HOME$ / ${USER_HOME} / ~
    home = os.path.normpath(os.path.expanduser("~"))
    if is_same_or_child(old_n, home):
        rel_old = old_n[len(home.rstrip("\\")):].lstrip("\\").replace("\\", "/")
        if is_same_or_child(new_n, home):
            rel_new = new_n[len(home.rstrip("\\")):].lstrip("\\").replace("\\", "/")
            add("$USER_HOME$/" + rel_old, "$USER_HOME$/" + rel_new)
            add("${USER_HOME}/" + rel_old, "${USER_HOME}/" + rel_new)
            add("~/" + rel_old, "~/" + rel_new)
        else:
            add("$USER_HOME$/" + rel_old, new_n.replace("\\", "/"))
            add("${USER_HOME}/" + rel_old, new_n.replace("\\", "/"))
            add("~/" + rel_old, new_n.replace("\\", "/"))

    # %USERPROFILE% / %LOCALAPPDATA% 等环境变量写法（含盘根与移出原根的场景）
    for var in _ENV_ROOT_VARS:
        root = env.get(var)
        if not root or len(root) < 2:
            continue
        root_n = os.path.normpath(root)
        if len(root_n) < 3 or not is_same_or_child(old_n, root_n):
            continue
        rel_old = old_n[len(root_n.rstrip("\\")):].lstrip("\\")
        token = "%" + var + "%"
        old_win = token + ("\\" + rel_old if rel_old else "")
        old_slash = token + "/" + rel_old.replace("\\", "/")
        old_brace = "${" + var + "}/" + rel_old.replace("\\", "/")
        if is_same_or_child(new_n, root_n):
            rel_new = new_n[len(root_n.rstrip("\\")):].lstrip("\\")
            new_win = token + ("\\" + rel_new if rel_new else "")
            new_slash = token + "/" + rel_new.replace("\\", "/")
            add(old_win, new_win)
            add(old_slash, new_slash)
            add(old_brace, "${" + var + "}/" + rel_new.replace("\\", "/"))
        else:
            add(old_win, new_n)
            add(old_slash, new_n.replace("\\", "/"))
            add(old_brace, new_n.replace("\\", "/"))

    # %SystemDrive% 盘根写法
    old_drive, _old_tail = os.path.splitdrive(old_n)
    new_drive, _new_tail = os.path.splitdrive(new_n)
    system_drive = env.get("SystemDrive", "").rstrip("\\")
    if old_drive and old_drive.lower() != new_drive.lower() \
            and system_drive.lower() == old_drive.lower():
        add("%SystemDrive%" + old_n[len(old_drive):], new_n)
    return variants


def _build_variant_matcher(
    pairs: list[tuple[str, str]],
    exact_pairs: list[tuple[str, str]] | None = None,
) -> tuple[dict[str, str] | None, re.Pattern | None]:
    """合并所有旧路径变体，构造一次性匹配正则（长变体优先）。

    exact_pairs 是只允许「精确匹配」的映射（例如浏览根 -> 目标根兜底映射）：
    仅当引用恰好就是该路径本身时才命中，不会匹配其下未迁移的子路径。
    """
    variants: dict[str, str] = {}
    for old, new in pairs:
        variants.update(_path_variants(old, new))
    exact_keys: set[str] = set()
    for old, new in (exact_pairs or []):
        for key, value in _path_variants(old, new).items():
            if key not in variants:
                variants[key] = value
                exact_keys.add(key)
    if not variants:
        return None, None
    return variants, _combined_pattern(list(variants.keys()), exact_keys)


def _count_matches(text: str, variants: dict[str, str], pattern: re.Pattern) -> tuple[int, str]:
    """返回匹配次数与首个命中的上下文片段。"""
    count = 0
    snippet = ""
    for match in pattern.finditer(text):
        if count == 0:
            start = max(0, match.start() - 60)
            end = min(len(text), match.end() + 80)
            snippet = text[start:end].replace("\r", " ").replace("\n", " ").strip()
        count += 1
        if count >= 5000:
            break
    return count, snippet


def _replace_text(
    text: str, variants: dict[str, str], pattern: re.Pattern,
) -> tuple[str, list[list[str]]]:
    """单次合并正则 + 回调替换，杜绝新路径被后续规则二次改写。"""
    replacements: list[list[str]] = []

    def _sub(match: re.Match) -> str:
        matched = match.group(0)
        new_value = variants.get(matched.lower())
        if new_value is None:
            return matched
        replacements.append([matched, new_value])
        return new_value

    return pattern.sub(_sub, text), replacements


def _apply_reverse_replacements(
    text: str,
    replacements: list[list[str]],
    exact_keys: Iterable[str] = (),
) -> str:
    """回滚：单次合并正则 + 词/分隔符边界映射，避免子串误替换。

    exact_keys 是正向「仅精确匹配」变体对应的新路径（小写），回滚时同样只精确匹配，
    与 _build_variant_matcher 的正向边界保持一致；旧版 state.json 无该字段时按普通
    边界处理，并由 original_sha256 哈希兜底。
    """
    mapping: dict[str, str] = {}
    for old_seg, new_seg in replacements:
        if not new_seg:
            continue
        key = str(new_seg).lower()
        if key and key not in mapping:
            mapping[key] = str(old_seg)
    if not mapping:
        return text
    pattern = _combined_pattern(list(mapping.keys()), exact_keys)

    def _sub(match: re.Match) -> str:
        return mapping.get(match.group(0).lower(), match.group(0))

    return pattern.sub(_sub, text)


def _text_occurrences(text: object, variants: dict[str, str], pattern: re.Pattern) -> tuple[int, str]:
    if isinstance(text, str):
        return _count_matches(text, variants, pattern)
    if isinstance(text, (list, tuple)):
        total = 0
        snippet = ""
        for item in text:
            if isinstance(item, str):
                count, snip = _count_matches(item, variants, pattern)
                total += count
                if not snippet:
                    snippet = snip
        return total, snippet
    return 0, ""
