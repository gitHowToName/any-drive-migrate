# -*- coding: utf-8 -*-
"""沙箱自测套件（仅标准库，Python 3.9+ / 3.14）。

全部测试在 %TEMP% 下的独立临时目录中进行，结束后清理；
仅在内存中把核心引擎的状态/日志路径重定向到沙箱，不触碰真实用户数据。

用法：
    python tools/selftest.py
"""

from __future__ import annotations

import base64
import configparser
import ctypes
from ctypes import wintypes
import hashlib
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import time
import urllib.parse

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

_REQUIRED_API = (
    "norm", "is_same_or_child", "format_size", "MigrationPlan", "Migrator",
    "SelectionItem", "RefHit", "list_entries", "_walk_dir_stats",
    "_path_size_quick", "_same_path", "_path_variants", "_build_variant_matcher",
    "_count_matches", "_replace_text", "_apply_reverse_replacements",
    "_decode_text_bytes", "_encode_text", "_parse_reg_display", "_SYSTEM_ENV_KEY",
    "_ENV_ROOT_VARS", "_plan_reference_changes", "_apply_reference_changes",
    "_restore_snapshots", "create_junction", "remove_reparse_point",
    "_is_junction", "_junction_target", "_link_points_to", "_load_state_internal",
)


def _load_core():
    """导入模块化核心引擎 core 包。"""
    import core as candidate
    missing = [name for name in _REQUIRED_API if not hasattr(candidate, name)]
    if missing:
        raise ImportError("core package is missing API: " + ", ".join(missing))
    return candidate


mcore = _load_core()

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")


# ---------------------------------------------------------------------------
# 断言与分组汇总
# ---------------------------------------------------------------------------
class Suite:
    def __init__(self) -> None:
        self.total = 0
        self.passed = 0
        self.failed = 0
        self.group = ""
        self.group_total = 0
        self.group_passed = 0
        self.failures: list[str] = []

    def begin(self, title: str) -> None:
        self.end_group()
        self.group = title
        self.group_total = 0
        self.group_passed = 0
        print(f"\n=== {title} ===", flush=True)

    def end_group(self) -> None:
        if not self.group:
            return
        print(
            f"--- 分组汇总 / Group summary: {self.group}: "
            f"{self.group_passed}/{self.group_total} PASS ---",
            flush=True,
        )
        self.group = ""

    def check(self, ok: object, name: str, detail: str = "") -> bool:
        ok = bool(ok)
        self.total += 1
        self.group_total += 1
        tag = "PASS" if ok else "FAIL"
        if ok:
            self.passed += 1
            self.group_passed += 1
        else:
            self.failed += 1
            self.failures.append(f"{self.group} :: {name}" + (f" | {detail}" if detail else ""))
        line = f"  [{tag}] {name}"
        if detail and not ok:
            line += f" -> {detail}"
        print(line, flush=True)
        return ok

    def eq(self, actual: object, expected: object, name: str) -> bool:
        return self.check(
            actual == expected, name, f"expected={expected!r}, actual={actual!r}"
        )

    def raises(self, exc_type, fn, name: str, needle="") -> bool:
        needles = (needle,) if isinstance(needle, str) else tuple(needle)
        try:
            fn()
        except exc_type as exc:
            if needles:
                return self.check(any(n in str(exc) for n in needles), name,
                                  f"缺少任一 {needles!r}: {exc}")
            return self.check(True, name)
        except Exception as exc:
            return self.check(False, name, f"异常类型不符: {type(exc).__name__}: {exc}")
        return self.check(False, name, "未抛出异常")


SUITE = Suite()
_CREATED_JUNCTIONS: list[str] = []
_ORIG_STATE: dict[tuple[object, str], object] = {}


# ---------------------------------------------------------------------------
# 沙箱辅助
# ---------------------------------------------------------------------------
def _write(path: Path, content, encoding: str = "utf-8") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = content if isinstance(content, bytes) else content.encode(encoding)
    with open(path, "wb") as handle:
        handle.write(raw)


def _read_bytes(path: Path) -> bytes:
    with open(path, "rb") as handle:
        return handle.read()


def _sha256(path: Path) -> str:
    return hashlib.sha256(_read_bytes(path)).hexdigest()


def _short_path(path: str) -> str:
    """查询 Windows 8.3 短路径；卷未启用短名时返回原路径。"""
    try:
        k32 = ctypes.windll.kernel32
        k32.GetShortPathNameW.argtypes = [
            wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD,
        ]
        k32.GetShortPathNameW.restype = wintypes.DWORD
        size = k32.GetShortPathNameW(os.path.normpath(path), None, 0)
        if not size:
            return os.path.normpath(path)
        buf = ctypes.create_unicode_buffer(size)
        k32.GetShortPathNameW(os.path.normpath(path), buf, size)
        return os.path.normpath(buf.value)
    except Exception:
        return os.path.normpath(path)


def _redirect_state_paths(sandbox: Path) -> None:
    """把状态/日志/备份根目录在内存中指向沙箱（兼容 core 包与单文件模块）。"""
    values = {
        "STATE_DIR": sandbox / "state",
        "STATE_FILE": sandbox / "state" / "state.json",
        "LOG_FILE": sandbox / "selftest.log",
        "BACKUP_ROOT": sandbox / "state" / "backups",
    }
    prefix = mcore.__name__ + "."
    modules = [mcore] + [
        mod for name, mod in list(sys.modules.items())
        if name.startswith(prefix) and mod is not None
    ]
    for mod in modules:
        for key, value in values.items():
            if hasattr(mod, key):
                _ORIG_STATE.setdefault((mod, key), getattr(mod, key))
                setattr(mod, key, value)


def _restore_state_paths() -> None:
    for (mod, key), value in _ORIG_STATE.items():
        setattr(mod, key, value)
    _ORIG_STATE.clear()


def _make_junction(link: Path, target: Path) -> None:
    mcore.create_junction(str(link), str(target))
    _CREATED_JUNCTIONS.append(str(link))


def _cleanup_sandbox(sandbox: Path) -> None:
    # 先移除本测试创建的重解析点，确保只删链接本身而不递归目标内容
    for link in list(_CREATED_JUNCTIONS):
        try:
            mcore.remove_reparse_point(link)
        except Exception:
            pass
    _CREATED_JUNCTIONS.clear()
    shutil.rmtree(str(sandbox), ignore_errors=True)


# ---------------------------------------------------------------------------
# 1. 路径工具
# ---------------------------------------------------------------------------
def test_path_utils(sandbox: Path) -> None:
    SUITE.begin("1. 路径工具 / Path utilities")
    old = str(sandbox / "Legacy" / "AppCore")
    new = str(sandbox / "NewVolume" / "AppCore")
    sibling = str(sandbox / "Legacy" / "OtherCore")

    # norm
    SUITE.eq(mcore.norm(""), "", "norm 空字符串")
    SUITE.eq(mcore.norm(old + "\\"), mcore.norm(old), "norm 去除尾部反斜杠")
    SUITE.eq(mcore.norm(old + "/"), mcore.norm(old), "norm 去除尾部斜杠")
    SUITE.eq(mcore.norm(old.upper()), mcore.norm(old), "norm 大小写折叠")
    SUITE.eq(mcore.norm(old.replace("\\", "/")), mcore.norm(old), "norm 统一斜杠")

    # is_same_or_child
    SUITE.check(mcore.is_same_or_child(old, old), "is_same_or_child 相同路径")
    SUITE.check(
        mcore.is_same_or_child(old + "\\sub\\deep", old + "\\"),
        "is_same_or_child 子路径（含尾部斜杠）",
    )
    SUITE.check(
        mcore.is_same_or_child(old.replace("\\", "/") + "/sub", old),
        "is_same_or_child 斜杠混合形式",
    )
    SUITE.check(not mcore.is_same_or_child(old, old + "\\sub"), "is_same_or_child 父路径不算子路径")
    SUITE.check(not mcore.is_same_or_child(sibling, old), "is_same_or_child 同前缀兄弟目录不误判")
    SUITE.check(not mcore.is_same_or_child("", old), "is_same_or_child 空路径为 False")

    # format_size
    SUITE.eq(mcore.format_size(0), "0 B", "format_size 0")
    SUITE.eq(mcore.format_size(512), "512 B", "format_size B")
    SUITE.eq(mcore.format_size(1024), "1.0 KB", "format_size KB")
    SUITE.eq(mcore.format_size(1024 ** 2), "1.0 MB", "format_size MB")
    SUITE.eq(mcore.format_size("bad"), "0 B", "format_size 非法输入兜底")

    # _same_path（含 8.3 短名）
    SUITE.check(mcore._same_path(old, old.upper()), "_same_path 大小写等价")
    SUITE.check(mcore._same_path(old, old.replace("\\", "/")), "_same_path 斜杠等价")
    SUITE.check(mcore._same_path(old, old + "\\"), "_same_path 尾部斜杠等价")
    SUITE.check(not mcore._same_path(old, sibling), "_same_path 不同路径")
    short_dir = sandbox / "ShortNameProbeDirectory"
    short_dir.mkdir(parents=True, exist_ok=True)
    short = _short_path(str(short_dir))
    if short.lower() != str(short_dir).lower():
        SUITE.check(mcore._same_path(str(short_dir), short), "_same_path 8.3 短名等价")
        SUITE.check(mcore._same_path(short, str(short_dir)), "_same_path 8.3 短名反向等价")
    else:
        SUITE.check(
            mcore._same_path(str(short_dir), short),
            "_same_path 8.3 短名（卷未启用 8.3，验证回退路径）",
        )

    # _path_variants
    variants = mcore._path_variants(old, new)
    old_n = os.path.normpath(old)
    new_n = os.path.normpath(new)
    SUITE.eq(variants.get(mcore.norm(old)), new_n, "_path_variants 标准 Windows 路径")
    SUITE.eq(
        variants.get(old_n.replace("\\", "/").lower()),
        new_n.replace("\\", "/"),
        "_path_variants 正斜杠形式",
    )
    SUITE.eq(
        variants.get(old_n.replace("\\", "\\\\").lower()),
        new_n.replace("\\", "\\\\"),
        "_path_variants JSON 转义双反斜杠",
    )
    SUITE.eq(
        variants.get(old_n.replace("\\", "%5C").lower()),
        new_n.replace("\\", "%5C"),
        "_path_variants URL 转义 %5C",
    )
    SUITE.eq(
        variants.get(("file:///" + old_n.replace("\\", "/")).lower()),
        "file:///" + new_n.replace("\\", "/"),
        "_path_variants file:/// URL",
    )
    old_space = str(sandbox / "Legacy" / "App Core")
    new_space = str(sandbox / "NewVolume" / "App Core")
    space_vars = mcore._path_variants(old_space, new_space)
    quoted_key = urllib.parse.quote("file:///" + old_space.replace("\\", "/"), safe="/:").lower()
    SUITE.eq(
        space_vars.get(quoted_key),
        urllib.parse.quote("file:///" + new_space.replace("\\", "/"), safe="/:"),
        "_path_variants 含百分号编码 file URL",
    )

    home = os.path.normpath(os.path.expanduser("~"))
    home_old = os.path.join(home, "SelftestHomeOld")
    home_new = os.path.join(home, "SelftestHomeNew")
    home_vars = mcore._path_variants(home_old, home_new)
    SUITE.eq(
        home_vars.get("$user_home$/selftesthomeold"),
        "$USER_HOME$/SelftestHomeNew",
        "_path_variants $USER_HOME$/ 形式",
    )
    SUITE.eq(
        home_vars.get("${user_home}/selftesthomeold"),
        "${USER_HOME}/SelftestHomeNew",
        "_path_variants ${USER_HOME}/ 形式",
    )
    SUITE.eq(
        home_vars.get("~/selftesthomeold"),
        "~/SelftestHomeNew",
        "_path_variants ~/ 形式",
    )

    # _build_variant_matcher
    vmap, pattern = mcore._build_variant_matcher([(old, new)])
    SUITE.check(isinstance(vmap, dict) and len(vmap) >= 5, "_build_variant_matcher 生成多个变体")
    SUITE.check(pattern is not None and pattern.search(old) is not None, "_build_variant_matcher 匹配原路径")
    SUITE.check(
        pattern is not None and pattern.search(old.replace("\\", "/")) is not None,
        "_build_variant_matcher 匹配斜杠路径",
    )
    SUITE.check(
        pattern is not None and pattern.search(old.upper()) is not None,
        "_build_variant_matcher 忽略大小写",
    )
    SUITE.check(
        pattern is not None and pattern.search("nothing-to-match-here") is None,
        "_build_variant_matcher 不误匹配无关文本",
    )

    # _count_matches
    text = f"a={old}; b={old.upper()}; c={old.replace(chr(92), '/')}; d={sibling}"
    count, snippet = mcore._count_matches(text, vmap, pattern)
    SUITE.eq(count, 3, "_count_matches 统计大小写与斜杠变体")
    SUITE.check(bool(snippet) and old.lower() in snippet.lower(), "_count_matches 返回上下文片段")
    zero, empty_snip = mcore._count_matches("no paths here", vmap, pattern)
    SUITE.eq((zero, empty_snip), (0, ""), "_count_matches 无命中时返回 0 与空片段")

    # _replace_text 与 _apply_reverse_replacements
    sample = f'path="{old}" slash="{old.replace(chr(92), "/")}" other="{sibling}"'
    replaced, reps = mcore._replace_text(sample, vmap, pattern)
    SUITE.check(old.lower() not in replaced.lower() and new in replaced, "_replace_text 替换原路径与斜杠路径")
    SUITE.check(sibling in replaced, "_replace_text 不替换兄弟路径")
    SUITE.eq(mcore._apply_reverse_replacements(replaced, reps), sample, "_apply_reverse_replacements 精确还原")

    # 父子重叠路径：长变体优先，避免二次改写
    child_old = os.path.join(old, "plugins")
    child_new = str(sandbox / "NewVolume" / "PluginsOnly")
    v2, p2 = mcore._build_variant_matcher([(old, new), (child_old, child_new)])
    overlap = f"root={old}; child={child_old}"
    r2, reps2 = mcore._replace_text(overlap, v2, p2)
    SUITE.check(child_new in r2 and (child_new + "\\") not in r2, "_replace_text 长变体优先，父子路径不串改")
    SUITE.eq(mcore._apply_reverse_replacements(r2, reps2), overlap, "_apply_reverse_replacements 父子路径还原")

    # UTF-8 / UTF-16 编解码往返
    for encoding, bom in (("utf-8", b""), ("utf-8-sig", b"\xef\xbb\xbf"), ("utf-16-le-bom", b"\xff\xfe")):
        raw_text = f"中文配置={old}; 值={new}"
        raw = mcore._encode_text(raw_text, encoding)
        SUITE.check(raw.startswith(bom), f"_encode_text {encoding} BOM 正确")
        decoded, detected = mcore._decode_text_bytes(raw)
        SUITE.eq((decoded, detected), (raw_text, encoding), f"_decode_text_bytes {encoding} 往返一致")
    binary = b"\x00\x01\x02" + old.encode("utf-8") + b"\x00"
    SUITE.eq(mcore._decode_text_bytes(binary), (None, ""), "_decode_text_bytes 拒绝含 NUL 的二进制内容")


# ---------------------------------------------------------------------------
# 2. 目录扫描与大小统计
# ---------------------------------------------------------------------------
def test_scan_and_size(sandbox: Path) -> None:
    SUITE.begin("2. 目录扫描与大小统计 / Directory scan & size")
    scan = sandbox / "ScanFixture"
    _write(scan / "alpha.txt", b"A" * 100)
    _write(scan / "beta.bin", b"B" * 250)
    _write(scan / "sub" / "one.txt", b"1" * 40)
    _write(scan / "sub" / "two.txt", b"2" * 60)
    _write(scan / "sub" / "nested" / "deep.txt", b"D" * 17)
    (scan / "empty").mkdir(parents=True, exist_ok=True)

    entries = mcore.list_entries(str(scan))
    by_name = {e.name: e for e in entries}
    SUITE.eq(set(by_name), {"alpha.txt", "beta.bin", "sub", "empty"}, "list_entries 只列出一层条目")
    SUITE.check(entries[0].is_dir and entries[1].is_dir, "list_entries 目录排在文件之前")
    SUITE.check(entries[2].name.lower() < entries[3].name.lower(), "list_entries 同类按名字排序")
    alpha = by_name["alpha.txt"]
    SUITE.eq((alpha.is_dir, alpha.size, alpha.file_count), (False, 100, 0), "list_entries 文件大小与文件数")
    SUITE.check(alpha.created > 0 and alpha.modified > 0, "list_entries 创建/修改时间有效")
    SUITE.eq(os.path.normpath(alpha.path), str(scan / "alpha.txt"), "list_entries 条目路径规范化")
    sub = by_name["sub"]
    SUITE.eq((sub.is_dir, sub.size, sub.file_count, sub.size_partial), (True, 117, 3, False),
             "list_entries 子目录递归统计大小与文件数")
    empty = by_name["empty"]
    SUITE.eq((empty.size, empty.file_count), (0, 0), "list_entries 空目录统计")

    quick = {e.name: e for e in mcore.list_entries(str(scan), with_stats=False)}
    SUITE.check(quick["sub"].stats_pending and not quick["sub"].size_partial,
                "with_stats=False 标记子目录为待统计")
    SUITE.check(not quick["alpha.txt"].stats_pending,
                "with_stats=False 文件本身不标记待统计")

    SUITE.eq(mcore._walk_dir_stats(str(scan), 5.0), (467, 5, False), "_walk_dir_stats 全量大小/文件数")
    SUITE.eq(mcore._walk_dir_stats(str(scan / "empty"), 5.0), (0, 0, False), "_walk_dir_stats 空目录")
    SUITE.eq(mcore._path_size_quick(str(scan)), 467, "_path_size_quick 目录大小")
    SUITE.eq(mcore._path_size_quick(str(scan / "alpha.txt")), 100, "_path_size_quick 单文件大小")
    SUITE.eq(mcore._path_size_quick(str(scan / "missing")), 0, "_path_size_quick 不存在路径为 0")
    SUITE.eq(mcore.list_entries(str(scan / "missing")), [], "list_entries 不存在目录返回空列表")

    # 大目录超时保护：生成大量小文件，验证能及时返回且不卡死
    big = sandbox / "BigDirTimeout"
    big.mkdir(parents=True, exist_ok=True)
    for idx in range(1200):
        with open(big / f"f_{idx:04d}.txt", "wb") as handle:
            handle.write(b"x")
    started = time.monotonic()
    size, count, partial = mcore._walk_dir_stats(str(big), 0.05)
    elapsed = time.monotonic() - started
    SUITE.check(elapsed < 5.0, f"_walk_dir_stats 超时保护及时返回 ({elapsed:.2f}s)")
    SUITE.check(0 <= count <= 1200 and size == count, "_walk_dir_stats 超时统计结果自洽")
    SUITE.check(not partial or count < 1200, "_walk_dir_stats 标记 partial 时统计未全部完成")
    started = time.monotonic()
    top_entries = mcore.list_entries(str(sandbox), 0.05)
    SUITE.check(time.monotonic() - started < 5.0 and len(top_entries) >= 1,
                "list_entries 大目录超时保护不卡死")

    # 四态统计详情与并行批量统计
    SUITE.eq(mcore._dir_stats_detail(str(scan), 5.0), (467, 5, False, False),
             "_dir_stats_detail 返回准确的四态统计")
    SUITE.eq(mcore._dir_stats_detail(str(scan / "empty"), 5.0), (0, 0, False, False),
             "_dir_stats_detail 空目录不误报无权限")
    results: list[tuple[str, int, int, bool, bool]] = []
    progress: list[tuple[int, int]] = []
    mcore.stats_batch([str(scan), str(scan / "sub"), str(scan / "empty")],
                      workers=3,
                      on_result=lambda p, s, c, partial, denied: results.append(
                          (p, s, c, partial, denied)),
                      on_progress=lambda d, t: progress.append((d, t)))
    SUITE.eq(len(results), 3, "stats_batch 逐目录回调覆盖全部路径")
    SUITE.check(progress and progress[-1] == (3, 3), "stats_batch 进度最终达到 3/3")
    SUITE.check(all(s == 467 and c == 5 and not partial and not denied
                    for p, s, c, partial, denied in results if p == str(scan)),
                "stats_batch 结果与串行统计一致")


# ---------------------------------------------------------------------------
# 3. 多选相对路径规划
# ---------------------------------------------------------------------------
def test_migration_plan(sandbox: Path) -> None:
    SUITE.begin("3. 多选相对路径规划 / Multi-select relative plan")
    root = sandbox / "PlanRoot"
    target = sandbox / "PlanTarget"
    app = root / "App"
    (app / "plugins").mkdir(parents=True, exist_ok=True)
    (app / "data").mkdir(parents=True, exist_ok=True)
    (root / "Tools").mkdir(parents=True, exist_ok=True)
    _write(app / "config.json", b"{}")

    single = mcore.MigrationPlan(
        root=str(root),
        target_root=str(target),
        selections=[mcore.SelectionItem(source=str(app), relative="App", is_dir=True)],
    )
    SUITE.eq(single.pairs(), [(str(app), str(target / "App"))], "单选 pairs 保持相对层级")
    SUITE.eq(single.target_of(str(app)), str(target / "App"), "单选 target_of 精确匹配")
    SUITE.eq(single.target_of(str(app / "config.json")), str(target / "App" / "config.json"),
             "target_of 未选中子路径按相对 root 推断")

    multi = mcore.MigrationPlan(
        root=str(root),
        target_root=str(target),
        selections=[
            mcore.SelectionItem(source=str(app), relative="App", is_dir=True),
            mcore.SelectionItem(source=str(app / "plugins"), relative="App/plugins", is_dir=True),
            mcore.SelectionItem(source=str(root / "Tools"), relative="Tools", is_dir=True),
        ],
    )
    expected = [
        (str(app), str(target / "App")),
        (str(app / "plugins"), str(target / "App" / "plugins")),
        (str(root / "Tools"), str(target / "Tools")),
    ]
    SUITE.eq(multi.pairs(), expected, "多选 pairs 逐项保持相对层级")
    SUITE.eq(multi.target_of(str(app / "plugins")), str(target / "App" / "plugins"),
             "多选 target_of 命中子目录选中项")
    SUITE.eq(multi.target_of(str(root / "Tools")), str(target / "Tools"), "多选 target_of 命中并列选中项")
    SUITE.check(
        mcore.is_same_or_child(expected[1][1], expected[0][1]),
        "父子选中项的目标路径保持父子层级",
    )
    SUITE.raises(ValueError, lambda: mcore.MigrationPlan(root=str(root), target_root=str(target),
                                                         strategy="invalid"),
                 "非法 strategy 被拒绝")

    # 父子路径冲突检测（preflight 只读检查）
    conflict_root = mcore.MigrationPlan(
        root=str(root), target_root=str(root / "App"),
        selections=[mcore.SelectionItem(source=str(root / "Tools"), relative="Tools", is_dir=True)],
    )
    SUITE.check(
        mcore.is_same_or_child(conflict_root.target_root, conflict_root.root),
        "目标根目录位于源根目录内被识别为父子冲突",
    )
    SUITE.raises(
        RuntimeError,
        lambda: mcore.Migrator(conflict_root).preflight(require_apps_closed=False),
        "preflight 拒绝目标根目录落在源目录内",
        ("目标根目录位于源根目录内", "Target root is inside source root"),
    )
    overlap = mcore.MigrationPlan(
        root=str(root), target_root=str(root),
        selections=[mcore.SelectionItem(source=str(app), relative="App", is_dir=True)],
    )
    SUITE.raises(
        RuntimeError,
        lambda: mcore.Migrator(overlap).preflight(require_apps_closed=False),
        "preflight 拒绝迁移目标与源路径重叠",
        ("位于源目录内", "inside source directory"),
    )
    checks = mcore.Migrator(single).preflight(require_apps_closed=False)
    SUITE.check(all(c.ok for c in checks), "无冲突计划 preflight 全部通过")


# ---------------------------------------------------------------------------
# 4. 引用改写与还原（JSON / INI / 纯文本 / UTF-8 / UTF-16）
# ---------------------------------------------------------------------------
def test_reference_rewrite(sandbox: Path) -> None:
    SUITE.begin("4. 引用改写与还原 / Reference rewrite & restore")
    cfg = sandbox / "ConfigFixture"
    old = str(sandbox / "Legacy" / "AppCore")
    new = str(sandbox / "NewVolume" / "AppCore")
    pairs = [(old, new)]

    json_path = cfg / "settings.json"
    ini_path = cfg / "app.ini"
    txt_path = cfg / "notes.txt"
    u16_path = cfg / "utf16.ini"
    sig_path = cfg / "utf8sig.txt"
    bin_path = cfg / "binary.dat"

    json_text = json.dumps(
        {"root": old, "slash": old.replace("\\", "/"), "note": "中文配置"},
        ensure_ascii=False, indent=2,
    )
    ini_text = f"[paths]\nroot={old}\ntrailing={old}\\\nnote=中文说明\n"
    txt_text = f"旧路径: {old}\n斜杠路径: {old.replace(chr(92), '/')}\n"
    u16_text = f"[paths]\nroot={old}\nlabel=中文UTF16\n"
    sig_text = f"path={old}\n中文UTF8BOM\n"
    _write(json_path, json_text)
    _write(ini_path, ini_text)
    _write(txt_path, txt_text)
    _write(u16_path, mcore._encode_text(u16_text, "utf-16-le-bom"))
    _write(sig_path, mcore._encode_text(sig_text, "utf-8-sig"))
    _write(bin_path, b"\x00\x01\x02" + old.encode("utf-8") + b"\x00\xff\x00")

    originals = {p: _sha256(p) for p in (json_path, ini_path, txt_path, u16_path, sig_path, bin_path)}
    hits = [mcore.RefHit(path=str(p), kind="config", occurrences=1)
            for p in (json_path, ini_path, txt_path, u16_path, sig_path, bin_path)]
    changes = mcore._plan_reference_changes(pairs, hits)

    SUITE.eq(set(changes), {"env", "registry", "config"}, "改写计划包含三类存储桶")
    SUITE.eq(len(changes["config"]), 5, "_plan_reference_changes 跳过二进制，生成 5 项配置改写")
    SUITE.check(all(c["original_sha256"] != c["rewritten_sha256"] for c in changes["config"]),
                "每项改写记录含前后 SHA256 且内容确有变化")
    SUITE.check(all(base64.b64decode(c["new_bytes_b64"]) for c in changes["config"]),
                "每项改写记录含 new_bytes_b64")

    applied = mcore._apply_reference_changes(changes)
    SUITE.eq(applied, 5, "_apply_reference_changes 写入 5 个配置文件")

    data = json.loads(_read_bytes(json_path).decode("utf-8"))
    SUITE.eq(data["root"], new, "JSON 转义路径改写正确且仍是合法 JSON")
    SUITE.eq(data["slash"], new.replace("\\", "/"), "JSON 斜杠路径改写正确")
    SUITE.eq(data["note"], "中文配置", "JSON 中文内容保持不变")

    parser = configparser.ConfigParser()
    parser.read_string(_read_bytes(ini_path).decode("utf-8"))
    SUITE.eq(parser["paths"]["root"], new, "INI 路径改写正确")
    SUITE.eq(parser["paths"]["trailing"], new + "\\", "INI 尾部斜杠保留")
    SUITE.eq(parser["paths"]["note"], "中文说明", "INI 中文内容保持不变")

    SUITE.check(new in _read_bytes(txt_path).decode("utf-8") and "旧路径" in _read_bytes(txt_path).decode("utf-8"),
                "纯文本 UTF-8 改写且中文保留")
    u16_raw = _read_bytes(u16_path)
    SUITE.check(u16_raw.startswith(b"\xff\xfe"), "UTF-16 LE BOM 改写后保留 BOM")
    SUITE.check(new in u16_raw.decode("utf-16") and "中文UTF16" in u16_raw.decode("utf-16"),
                "UTF-16 LE 配置文件改写成功")
    sig_raw = _read_bytes(sig_path)
    SUITE.check(sig_raw.startswith(b"\xef\xbb\xbf"), "UTF-8 BOM 改写后保留 BOM")
    SUITE.check(new in sig_raw.decode("utf-8-sig") and "中文UTF8BOM" in sig_raw.decode("utf-8-sig"),
                "UTF-8 BOM 配置文件改写成功")
    SUITE.eq(_sha256(bin_path), originals[bin_path], "二进制文件未被改写")

    restored = mcore._restore_snapshots({"config": changes["config"]})
    SUITE.eq(restored, 5, "_restore_snapshots 还原 5 个配置文件")
    for path, digest in originals.items():
        SUITE.eq(_sha256(path), digest, f"还原后字节完全一致: {path.name}")

    # 还原护栏：被外部改坏的文件不得按旧哈希写回
    _write(txt_path, "external modification only")
    SUITE.eq(mcore._restore_snapshots({"config": changes["config"]}), 4,
             "_restore_snapshots 对内容不匹配的文件跳过还原")
    SUITE.eq(_read_bytes(txt_path), b"external modification only", "跳过还原时保留外部修改，不破坏文件")


# ---------------------------------------------------------------------------
# 5. 注册表显示解析与环境变量路径变体
# ---------------------------------------------------------------------------
def test_registry_display_and_env_variants(sandbox: Path) -> None:
    SUITE.begin("5. 注册表显示解析与路径变体 / Registry display & env variants")
    SUITE.eq(mcore._parse_reg_display("HKCU\\Environment\\Path"), ("HKCU", "Environment", "Path"),
             "_parse_reg_display 用户环境变量")
    sys_key = mcore._SYSTEM_ENV_KEY
    SUITE.eq(
        mcore._parse_reg_display(f"HKLM\\{sys_key}\\Path"),
        ("HKLM", sys_key, "Path"),
        "_parse_reg_display 系统环境变量长键",
    )
    SUITE.eq(
        mcore._parse_reg_display(f"HKLM\\{sys_key.lower()}\\path"),
        ("HKLM", sys_key, "path"),
        "_parse_reg_display 系统键前缀大小写不敏感",
    )
    SUITE.eq(
        mcore._parse_reg_display(f"hklm\\{sys_key}\\path"),
        None,
        "_parse_reg_display 严格校验 hive 名称大小写",
    )
    SUITE.eq(
        mcore._parse_reg_display("HKCU\\Software\\SelftestApp\\InstallDir"),
        ("HKCU", "Software\\SelftestApp", "InstallDir"),
        "_parse_reg_display 普通注册表键值",
    )
    SUITE.eq(
        mcore._parse_reg_display("HKCU\\Environment"),
        ("HKCU", "Environment", ""),
        "_parse_reg_display 无值名时返回空字符串",
    )
    SUITE.eq(mcore._parse_reg_display("HKLM64\\Environment\\Path"), None, "_parse_reg_display 拒绝未知 hive")
    SUITE.eq(mcore._parse_reg_display("Environment\\Path"), None, "_parse_reg_display 拒绝缺少 hive")
    SUITE.eq(mcore._parse_reg_display(""), None, "_parse_reg_display 拒绝空字符串")

    env = mcore.effective_environ() if hasattr(mcore, "effective_environ") else dict(os.environ)
    checked_vars = 0
    for var in mcore._ENV_ROOT_VARS:
        root = env.get(var)
        if not root or len(root) < 3:
            continue
        checked_vars += 1
        root_n = os.path.normpath(root)
        old_in = os.path.join(root_n, "SelftestOldPath")
        new_in = os.path.join(root_n, "SelftestNewPath")
        vin = mcore._path_variants(old_in, new_in)
        token = "%" + var + "%"
        SUITE.eq(
            vin.get((token + "\\SelftestOldPath").lower()),
            token + "\\SelftestNewPath",
            f"_path_variants {token} 同根反斜杠形式",
        )
        SUITE.eq(
            vin.get((token + "/SelftestOldPath").lower()),
            token + "/SelftestNewPath",
            f"_path_variants {token} 同根斜杠形式",
        )
        SUITE.eq(
            vin.get(("${" + var + "}/SelftestOldPath").lower()),
            "${" + var + "}/SelftestNewPath",
            f"_path_variants ${{{var}}} 同根形式",
        )
        drive = os.path.splitdrive(root_n)[0] + os.sep
        new_out = os.path.join(drive, "SelftestExternalTarget", "App")
        if not mcore.is_same_or_child(new_out, root_n):
            vout = mcore._path_variants(old_in, new_out)
            SUITE.eq(
                vout.get((token + "\\SelftestOldPath").lower()),
                os.path.normpath(new_out),
                f"_path_variants {token} 移出环境变量根时映射为绝对目标",
            )
    SUITE.check(checked_vars >= 3, f"已覆盖 {checked_vars} 个环境变量根")


# ---------------------------------------------------------------------------
# 6. 备份清理护栏
# ---------------------------------------------------------------------------
def test_cleanup_guards(sandbox: Path) -> None:
    SUITE.begin("6. 备份清理护栏 / Backup cleanup guards")
    _redirect_state_paths(sandbox)
    # 确认隔离生效（不触碰真实 LOCALAPPDATA）
    SUITE.check(str(mcore.STATE_FILE).lower().startswith(str(sandbox).lower()),
                "状态文件已重定向到沙箱")
    SUITE.check(str(mcore.LOG_FILE).lower().startswith(str(sandbox).lower()),
                "日志文件已重定向到沙箱")

    def _any(text: str, *needles: str) -> bool:
        return any(needle in text for needle in needles)

    state_file = Path(mcore.STATE_FILE)
    backup_root = Path(mcore.BACKUP_ROOT)
    SUITE.check(_any(mcore.Migrator.cleanup_backup(),
                     "没有找到状态记录", "No state record found"),
                "无状态记录时 cleanup_backup 安全返回")

    def write_state(status: str, backups: list[dict]) -> None:
        state_file.parent.mkdir(parents=True, exist_ok=True)
        _write(state_file, json.dumps({
            "app": mcore.APP_NAME, "version": mcore.APP_VERSION,
            "status": status, "backups": backups,
        }, ensure_ascii=False))

    write_state("partial", [{"backup": str(backup_root / "x"), "target": str(sandbox / "t")}])
    SUITE.check(_any(mcore.Migrator.cleanup_backup(confirm=True),
                     "只有 migrated 状态允许清理备份", "only allowed in migrated state"),
                "非 migrated 状态即使 --confirm 也拒绝清理")
    SUITE.eq(mcore._load_state_internal().get("status"), "partial", "沙箱状态可被核心引擎读取")

    write_state("migrated", [])
    SUITE.check(_any(mcore.Migrator.cleanup_backup(confirm=True),
                     "没有可清理的备份记录", "No backup records to clean up"),
                "migrated 但无备份记录时拒绝清理")

    # 无效备份：位于受控目录之外
    outside = sandbox / "OutsideBackup" / "item-backup"
    _write(outside / "keep.txt", b"keep")
    bad_entry = {"backup": str(outside), "source": str(sandbox / "orig"),
                 "target": str(sandbox / "target_copy"), "link": "", "link_kind": ""}
    write_state("migrated", [bad_entry])
    dry = mcore.Migrator.cleanup_backup()
    SUITE.check(_any(dry, "[预览模式", "[Preview mode")
                and _any(dry, "不在受控目录内", "outside controlled directories"),
                "默认预演显示护栏问题且不删除")
    SUITE.check(outside.is_dir(), "预演模式不删除备份目录")
    refused = mcore.Migrator.cleanup_backup(confirm=True)
    SUITE.check(_any(refused, "[护栏未全部通过，已中止清理]",
                     "[Guards did not all pass; cleanup aborted]"),
                "--confirm 且无有效备份时中止清理")
    SUITE.check((outside / "keep.txt").is_file(), "护栏拒绝时沙箱文件内容完好")

    # 有效备份的预演：展示 1/1 通过，但默认不删除
    backup = backup_root / "valid-backup"
    _write(backup / "keep.txt", b"backup-data")
    target = sandbox / "target_copy"
    _write(target / "keep.txt", b"backup-data")
    link = sandbox / "link_holder" / "junction_link"
    _make_junction(link, target)
    good_entry = {"backup": str(backup), "source": str(sandbox / "orig"),
                  "target": str(target), "link": str(link), "link_kind": "junction"}
    write_state("migrated", [good_entry])
    preview = mcore.Migrator.cleanup_backup()
    SUITE.check(_any(preview, "1/1 项通过护栏", "1/1 items passed guards")
                and _any(preview, "[预览模式", "[Preview mode"),
                "有效备份预演通过全部护栏并标注预览模式")
    SUITE.check((backup / "keep.txt").is_file(), "有效备份预演后原备份仍存在")

    dry_perm = mcore.Migrator.cleanup_backup(permanent=True)
    SUITE.check(_any(dry_perm, "确认后将永久删除", "Confirm for permanent deletion")
                and _any(dry_perm, "[预览模式", "[Preview mode"),
                "永久模式默认仍只预演且不删除")
    SUITE.check((backup / "keep.txt").is_file(), "永久模式预演后备份仍存在")
    purged = mcore.Migrator.cleanup_backup(confirm=True, permanent=True)
    SUITE.check(_any(purged, "已永久删除 1 项备份", "Permanently deleted 1 backup items"),
                "永久模式确认后删除受控备份")
    SUITE.check(not backup.exists(), "永久删除后沙箱备份目录已消失")
    SUITE.check((target / "keep.txt").is_file(), "永久删除备份不影响目标副本")
    st_after = mcore._load_state_internal()
    SUITE.check(st_after.get("cleanup_permanent") is True
                and st_after["backups"][0].get("purged") is True,
                "状态记录标记永久清理方式")


# ---------------------------------------------------------------------------
# 7. 安全工具 / Junction 不递归穿越
# ---------------------------------------------------------------------------
def test_junction_safety(sandbox: Path) -> None:
    SUITE.begin("7. 安全工具与 Junction / Junction safety")
    target = sandbox / "JunctionTarget"
    holder = sandbox / "JunctionHolder"
    _write(target / "keep.txt", b"DO NOT DELETE THIS CONTENT")
    link = holder / "linked_dir"
    _make_junction(link, target)

    SUITE.check(mcore._is_junction(str(link)), "create_junction 创建的是重解析点")
    SUITE.check(mcore._same_path(mcore._junction_target(str(link) or ""), str(target)),
                "_junction_target 指向预期目标")
    SUITE.check(mcore._link_points_to(str(link), str(target)), "_link_points_to 识别 Junction 目标")
    SUITE.eq(sorted(os.listdir(str(link))), ["keep.txt"], "Junction 可被系统正常穿越列举")
    SUITE.eq(_read_bytes(link / "keep.txt"), b"DO NOT DELETE THIS CONTENT",
             "通过 Junction 可正常读取目标文件内容")

    entries = mcore.list_entries(str(holder), 5.0)
    SUITE.eq(len(entries), 1, "list_entries 列举 Junction 本身")
    SUITE.eq((entries[0].name, entries[0].is_dir, entries[0].file_count),
             ("linked_dir", False, 0), "list_entries 不把 Junction 当作普通目录递归")

    size, count, partial = mcore._walk_dir_stats(str(holder), 5.0)
    SUITE.eq((count, partial), (0, False), "_walk_dir_stats 不递归穿越 Junction")
    SUITE.check(size < len("DO NOT DELETE THIS CONTENT"),
                "_walk_dir_stats 未计入 Junction 目标内文件大小")
    SUITE.eq(mcore._path_size_quick(str(link)), 0, "_path_size_quick 对 Junction 返回 0")

    mcore.remove_reparse_point(str(link))
    if str(link) in _CREATED_JUNCTIONS:
        _CREATED_JUNCTIONS.remove(str(link))
    SUITE.check(not os.path.lexists(str(link)), "remove_reparse_point 仅移除链接本身")
    SUITE.eq(_read_bytes(target / "keep.txt"), b"DO NOT DELETE THIS CONTENT",
             "移除 Junction 后目标内容完好无损")

    normal_dir = sandbox / "NormalDirKeep"
    normal_dir.mkdir(parents=True, exist_ok=True)
    mcore.remove_reparse_point(str(normal_dir))
    SUITE.check(normal_dir.is_dir(), "remove_reparse_point 拒绝删除普通目录")


# ---------------------------------------------------------------------------
# 8. 端到端迁移、引用改写与回滚
# ---------------------------------------------------------------------------
def test_end_to_end_migration(sandbox: Path) -> None:
    SUITE.begin("8. 端到端迁移与回滚 / End-to-end migration & rollback")
    src = sandbox / "E2E" / "src" / "SomeApp"
    dst = sandbox / "E2E" / "dst" / "SomeApp"
    ext = sandbox / "E2E" / "ext"
    (src / "Config").mkdir(parents=True)
    (src / "Cache").mkdir(parents=True)
    ext.mkdir(parents=True)
    _write(src / "Config" / "settings.json", json.dumps(
        {"root": str(src).replace("\\", "\\\\"), "note": "中文"}, ensure_ascii=False),
        encoding="utf-8")
    _write(src / "Cache" / "blob.bin", b"\x00\x01\x02hello")
    _write(ext / "app.ini", f"data={src}\n", encoding="utf-8")
    orig_settings = _read_bytes(src / "Config" / "settings.json")
    orig_blob = _read_bytes(src / "Cache" / "blob.bin")
    orig_ini = _read_bytes(ext / "app.ini")

    plan = mcore.MigrationPlan(
        root=str(src), target_root=str(dst),
        selections=[
            mcore.SelectionItem(source=str(src / "Config"), relative="Config", is_dir=True),
            mcore.SelectionItem(source=str(src / "Cache"), relative="Cache", is_dir=True),
        ],
        strategy="rewrite", create_junction=True, rewrite_refs=True,
        extra_roots=[str(ext)],
    )
    migrator = mcore.Migrator(plan)
    checks = migrator.migrate()
    SUITE.check(all(item.ok for item in checks), "完整迁移校验全部通过",
                "; ".join(item.detail for item in checks if not item.ok))
    SUITE.eq(_read_bytes(dst / "Config" / "settings.json"), orig_settings,
             "目标副本与源文件逐字节一致 (JSON)")
    SUITE.eq(_read_bytes(dst / "Cache" / "blob.bin"), orig_blob,
             "目标副本与源文件逐字节一致 (二进制)")
    for folder in ("Config", "Cache"):
        link = src / folder
        _CREATED_JUNCTIONS.append(str(link))
        SUITE.check(mcore._link_points_to(str(link), str(dst / folder)),
                    f"{folder} 原位置 Junction 指向新位置")
        SUITE.check(os.path.isdir(str(link)), f"{folder} Junction 可正常访问")
    SUITE.check(_read_bytes(ext / "app.ini") != orig_ini
                and str(dst).encode("utf-8") in _read_bytes(ext / "app.ini"),
                "额外扫描目录中的配置引用已改写")

    migrator.rollback()
    saved_state = mcore.Migrator.load_state() or {}
    SUITE.eq(saved_state.get("status"), "rolled_back", "回滚后状态标记为 rolled_back")
    for link in (str(src / "Config"), str(src / "Cache")):
        if link in _CREATED_JUNCTIONS:
            _CREATED_JUNCTIONS.remove(link)
    SUITE.eq(_read_bytes(src / "Config" / "settings.json"), orig_settings,
             "回滚后源配置逐字节还原")
    SUITE.eq(_read_bytes(src / "Cache" / "blob.bin"), orig_blob,
             "回滚后源二进制逐字节还原")
    SUITE.eq(_read_bytes(ext / "app.ini"), orig_ini, "回滚后额外配置逐字节还原")
    SUITE.check(not os.path.lexists(str(src / "Config")) or
                mcore._get_reparse_tag(str(src / "Config")) is None,
                "回滚后源目录不再是 Junction")
    SUITE.eq(_read_bytes(dst / "Config" / "settings.json"), orig_settings,
             "回滚保留目标副本，避免数据丢失")


# ---------------------------------------------------------------------------
# 9. 安全加固回归（宽根、精确映射、内部路径、护栏、预检状态、快捷方式、GUI 源码）
# ---------------------------------------------------------------------------
def test_hardening(sandbox: Path) -> None:
    SUITE.begin("9. 安全加固回归 / Hardening regressions")
    base = sandbox / "Hardening"
    base.mkdir(parents=True, exist_ok=True)
    state_file = Path(mcore.STATE_FILE)

    def _any(text: str, *needles: str) -> bool:
        return any(needle in text for needle in needles)

    def write_state(status: str, backups: list[dict], **extra: object) -> None:
        state_file.parent.mkdir(parents=True, exist_ok=True)
        payload: dict = {
            "app": mcore.APP_NAME, "version": mcore.APP_VERSION,
            "status": status, "backups": backups,
        }
        payload.update(extra)
        _write(state_file, json.dumps(payload, ensure_ascii=False))

    # 盘根 norm 与父子判断
    system_drive = (os.environ.get("SystemDrive") or "C:").rstrip("\\/")
    drive_root = system_drive + "\\"
    under_drive = os.path.join(drive_root, "Users", "x")
    users_dir = os.path.join(drive_root, "Users")
    SUITE.eq(mcore.norm(drive_root), system_drive.lower() + "\\", "norm 保留盘根反斜杠")
    SUITE.check(mcore.is_same_or_child(under_drive, drive_root), "is_same_or_child 识别盘根父路径")
    SUITE.check(not mcore.is_same_or_child(drive_root, users_dir), "is_same_or_child 盘根不是子路径")

    # 宽泛根不生成兜底映射；普通浏览根只生成精确匹配映射
    home = os.path.expanduser("~")
    SUITE.check(mcore._is_broad_root(system_drive + "\\"), "_is_broad_root 识别盘根")
    SUITE.check(mcore._is_broad_root(home), "_is_broad_root 识别用户主目录")
    SUITE.check(mcore._is_broad_root(os.path.join(home, "Documents")), "_is_broad_root 识别文档目录")
    app_dir = base / "Apps" / "SomeApp"
    _write(app_dir / "config.json", b"{}")
    SUITE.check(not mcore._is_broad_root(str(base / "Apps")), "_is_broad_root 普通目录不是宽泛根")
    broad_plan = mcore.MigrationPlan(
        root=system_drive + "\\", target_root=str(base / "DriveTarget"),
        selections=[mcore.SelectionItem(source=str(app_dir), relative="Apps/SomeApp", is_dir=True)],
    )
    SUITE.eq(mcore._root_reference_pair(broad_plan), None, "宽泛根不生成浏览根兜底映射")
    broad_pairs, broad_exact = mcore._reference_scope(broad_plan)
    SUITE.check(len(broad_pairs) == 1 and broad_exact == [], "_reference_scope 宽泛根仅保留选中项映射")

    narrow_root = base / "Apps"
    new_root = base / "NewDrive"
    narrow_plan = mcore.MigrationPlan(
        root=str(narrow_root), target_root=str(new_root),
        selections=[mcore.SelectionItem(source=str(app_dir), relative="SomeApp", is_dir=True)],
    )
    SUITE.eq(mcore._root_reference_pair(narrow_plan), (str(narrow_root), str(new_root)),
             "普通浏览根生成兜底映射")
    narrow_pairs, narrow_exact = mcore._reference_scope(narrow_plan)
    SUITE.check(len(narrow_pairs) == 1 and narrow_exact == [(str(narrow_root), str(new_root))],
                "_reference_scope 普通浏览根映射为仅精确匹配")

    app_old, app_new = str(app_dir), str(new_root / "SomeApp")
    vmap, pattern = mcore._build_variant_matcher([(app_old, app_new)], [(str(narrow_root), str(new_root))])
    sample = f'app="{app_old}"; root="{narrow_root}"; other="{narrow_root}\\OtherApp"'
    replaced, _reps = mcore._replace_text(sample, vmap, pattern)
    SUITE.check(app_new in replaced and ('root="' + str(new_root) + '"') in replaced,
                "精确映射替换浏览根路径本身")
    SUITE.check(('other="' + str(narrow_root) + '\\OtherApp"') in replaced,
                "精确映射不波及未迁移的同级子路径")

    # 工具自身状态/日志/备份目录与 .lnk 不参与引用改写
    SUITE.check(mcore._is_internal_path(str(mcore.STATE_FILE)) and mcore._is_internal_path(str(mcore.STATE_DIR)),
                "状态目录与状态文件被识别为内部路径")
    SUITE.check(mcore._is_internal_path(os.path.join(str(mcore.BACKUP_ROOT), "pkg")),
                "备份目录内路径被识别为内部路径")
    SUITE.check(mcore._is_internal_path(str(mcore.LOG_FILE)), "日志文件被识别为内部路径")
    SUITE.check(not mcore._is_internal_path(str(base / "Apps" / "settings.json")), "普通配置路径不是内部路径")
    SUITE.check(".lnk" in mcore._SKIP_EXTENSIONS, ".lnk 被排除在文本配置扫描之外")
    legacy_old, legacy_new = str(base / "Legacy" / "AppCore"), str(base / "NewVolume" / "AppCore")
    internal_file = Path(mcore.STATE_DIR) / "probe_state.json"
    _write(internal_file, json.dumps({"root": legacy_old}))
    fake_lnk = base / "probe_shortcut.lnk"
    _write(fake_lnk, b"\x00\x00" + legacy_old.encode("utf-16-le"))
    probe_hits = [mcore.RefHit(str(internal_file), "config", 1), mcore.RefHit(str(fake_lnk), "config", 1)]
    probe_changes = mcore._plan_reference_changes([(legacy_old, legacy_new)], probe_hits)
    SUITE.eq(len(probe_changes["config"]), 0, "状态目录与 .lnk 的配置命中不生成改写计划")
    SUITE.eq(json.loads(_read_bytes(internal_file).decode("utf-8")).get("root"), legacy_old,
             "内部状态候选文件未被改写")

    # 清理护栏：字符串前缀伪造（backups-evil）不得通过
    spoof_backup = Path(mcore.BACKUP_ROOT).parent / "backups-evil" / "pkg"
    _write(spoof_backup / "keep.txt", b"evil-keep")
    spoof_target = base / "spoof_target"
    _write(spoof_target / "keep.txt", b"x")
    write_state("migrated", [{
        "backup": str(spoof_backup), "backup_root": str(mcore.BACKUP_ROOT),
        "source": str(base / "spoof_orig"), "target": str(spoof_target),
        "link": "", "link_kind": "",
    }])
    spoof_result = mcore.Migrator.cleanup_backup(confirm=True)
    SUITE.check(_any(spoof_result, "不在受控目录内", "outside controlled directories")
                and _any(spoof_result, "已中止清理", "cleanup aborted"),
                "cleanup 拒绝前缀伪造的备份目录 (backups-evil)")
    SUITE.check((spoof_backup / "keep.txt").is_file(), "前缀伪造目录被拒后内容完好")

    # 预检失败不覆盖上一次成功迁移的状态记录
    write_state("migrated",
                [{"source": str(base / "prev_src"), "backup": str(base / "prev_backup")}],
                root=str(base / "PrevRoot"), target_root=str(base / "PrevTarget"), marker="keep-me")
    bad_plan = mcore.MigrationPlan(
        root=str(base / "MissingRoot"), target_root=str(base / "MissingTarget"),
        selections=[mcore.SelectionItem(source=str(base / "MissingApp"), relative="MissingApp", is_dir=True)],
    )
    raised = False
    try:
        mcore.Migrator(bad_plan).migrate()
    except RuntimeError:
        raised = True
    SUITE.check(raised, "源缺失时 migrate 抛出 RuntimeError")
    after_fail = mcore._load_state_internal() or {}
    SUITE.eq((after_fail.get("status"), after_fail.get("marker")), ("migrated", "keep-me"),
             "预检失败不覆盖上一次成功迁移的状态记录")

    # 中断切替（copying 且已有备份）允许回滚；无备份时仍拒绝
    int_root = base / "Interrupted" / "App"
    int_backup_parent = base / "Interrupted" / (mcore.BACKUP_DIR_MARKER + "test")
    int_backup = int_backup_parent / "001_App"
    _write(int_backup / "data.txt", b"backup-payload")
    int_target = base / "Interrupted" / "target" / "App"
    _write(int_target / "data.txt", b"backup-payload")
    int_plan = mcore.MigrationPlan(
        root=str(base / "Interrupted"), target_root=str(base / "Interrupted" / "target"),
        selections=[mcore.SelectionItem(source=str(int_root), relative="App", is_dir=True)],
        strategy="shortcut",
    )
    int_entry = {"source": str(int_root), "backup": str(int_backup), "backup_root": str(int_backup_parent),
                 "link": str(int_root) + ".lnk", "target": str(int_target), "link_kind": "lnk"}
    write_state("copying", [int_entry], root=str(base / "Interrupted"),
                target_root=str(base / "Interrupted" / "target"), links=[str(int_root) + ".lnk"])
    mcore.Migrator(int_plan).rollback()
    SUITE.eq((mcore._load_state_internal() or {}).get("status"), "rolled_back",
             "copying 且已有备份的中断切替状态允许回滚")
    SUITE.check((int_root / "data.txt").is_file() and not int_backup_parent.exists(),
                "中断切替回滚后备份归位且空备份目录被清理")
    write_state("copying", [], root=str(base / "Interrupted"),
                target_root=str(base / "Interrupted" / "target"))
    SUITE.raises(RuntimeError, lambda: mcore.Migrator(int_plan).rollback(),
                 "无备份的 copying 状态仍拒绝回滚", ("当前状态不可回滚", "cannot be rolled back"))

    # 注册表写入白名单
    SUITE.raises(ValueError, lambda: mcore._registry_write("HKCR", "Software\\Selftest", "x", "y", 1),
                 "_registry_write 拒绝白名单外的根键", ("不支持的注册表根键", "Unsupported registry hive"))

    # 快捷方式：中文/单引号/弯引号路径，环境变量传参，非 ASCII 目标解析
    tricky_dir = base / "快捷方式’目录"
    tricky_target = tricky_dir / "it's a ’test’.txt"
    _write(tricky_target, b"hello")
    tricky_lnk = base / "HardeningLinks" / "快捷方式.lnk"
    mcore.create_shortcut(str(tricky_lnk), str(tricky_target))
    SUITE.check(tricky_lnk.is_file(), "含中文/单引号/弯引号的路径可创建 .lnk")
    SUITE.check(mcore._link_points_to(str(tricky_lnk), str(tricky_target)),
                "_link_points_to 识别非 ASCII 目标的 .lnk")
    parsed_target = mcore._lnk_target(str(tricky_lnk), str(tricky_target)) or ""
    SUITE.check(mcore._same_path(parsed_target, str(tricky_target)),
                "_lnk_target 正确解析中文/弯引号目标路径")
    arg_value = '--name "a b" \'q\' ’x’'
    mcore._rewrite_shortcut_fields(str(tricky_lnk), {"Arguments": arg_value, "WorkingDirectory": str(tricky_dir)})
    fields = mcore._read_shortcut_fields(str(tricky_lnk)) or {}
    SUITE.eq(fields.get("Arguments"), arg_value, "含引号的快捷方式字段经环境变量安全写入并读回")
    SUITE.check(mcore._same_path(fields.get("WorkingDirectory") or "", str(tricky_dir)),
                "快捷方式字段改写保留中文目录（含 8.3 短路径等价）")
    SUITE.check(mcore._link_points_to(str(tricky_lnk), str(tricky_target)),
                "改写字段后 .lnk 目标仍指向原目标")
    mcore.remove_reparse_point(str(tricky_lnk))
    SUITE.check(not tricky_lnk.exists(), "remove_reparse_point 仅移除 .lnk 文件本身")

    # GUI / CLI 关键修复的源码级回归护栏
    app_py = (PROJECT_ROOT / "gui" / "app.py").read_bytes()
    SUITE.check(b"WM_DELETE_WINDOW" in app_py and b"def _on_close" in app_py,
                "GUI 关闭窗口经过忙碌状态确认")
    SUITE.check(b'kind == "preflight"' in app_py, "GUI 处理并显示预检结果消息")
    SUITE.check(b"self.browse.set_target_free" in app_py, "GUI 切换语言时同步目标盘可用空间")
    tree_py = (PROJECT_ROOT / "gui" / "views" / "tree.py").read_bytes()
    SUITE.check(b"self.app.browse.refresh_summaries()" in tree_py
                and b"self.app.refresh_summaries" not in tree_py,
                "树视图勾选后刷新汇总调用存在的视图方法")
    theme_py = (PROJECT_ROOT / "gui" / "theme.py").read_bytes()
    SUITE.check(b"user32.SetProcessDpiAwarenessContext" in theme_py
                and b"shcore.SetProcessDpiAwarenessContext" not in theme_py
                and b"shcore.SetProcessDpiAwareness" in theme_py,
                "DPI 感知调用 user32 导出并按 shcore/user32 逐级回退")
    cli_helpers = (PROJECT_ROOT / "scripts" / "cli_helpers.py").read_bytes()
    SUITE.check(b"utf-8-sig" in cli_helpers, "计划文件读取兼容 UTF-8 BOM")
    refs_py = (PROJECT_ROOT / "core" / "refs.py").read_bytes()
    links_py = (PROJECT_ROOT / "core" / "links.py").read_bytes()
    SUITE.check(b"ADM_FIELD_" in refs_py and b"_ps_quote" not in refs_py,
                "快捷方式改写脚本不拼接路径与字段值字面量")
    SUITE.check(b"ADM_TARGET" in links_py and b"ps_quote" not in links_py,
                "创建快捷方式经环境变量传参")


def test_launchers() -> None:
    """启动器必须是 CRLF + 纯 ASCII，且 -m gui 必须有包入口。"""
    SUITE.begin("启动器格式 / Launcher format")
    for name in ("RUN-GUI.cmd", "RUN-CLI.cmd"):
        path = PROJECT_ROOT / name
        SUITE.check(path.is_file(), f"{name} 存在")
        if not path.is_file():
            continue
        raw = path.read_bytes()
        try:
            raw.decode("ascii")
            ascii_ok = True
        except UnicodeDecodeError:
            ascii_ok = False
        SUITE.check(ascii_ok, f"{name} 仅含 ASCII 字符")
        bare_lf = raw.count(b"\n") - raw.count(b"\r\n")
        SUITE.eq(bare_lf, 0, f"{name} 全部使用 CRLF 换行")
        SUITE.check(b"@echo off" in raw, f"{name} 含批处理头")
    gui_main = PROJECT_ROOT / "gui" / "__main__.py"
    SUITE.check(gui_main.is_file(), "gui/__main__.py 包入口存在")
    gui_cmd = (PROJECT_ROOT / "RUN-GUI.cmd").read_bytes()
    SUITE.check(b"-m gui" in gui_cmd, "RUN-GUI.cmd 使用 -m gui 启动")
    SUITE.check((PROJECT_ROOT / "assets" / "app.ico").is_file(), "assets/app.ico 图标资源存在")
    SUITE.check(b"iconbitmap" in (PROJECT_ROOT / "gui" / "app.py").read_bytes(),
                "GUI 绑定窗口图标")
    sidebar = (PROJECT_ROOT / "gui" / "sidebar.py").read_bytes()
    SUITE.check(b"class SidebarView" in sidebar and b"class ViewSwitcher" in sidebar,
                "GUI 使用深色侧栏与视图切换器")
    theme_py = (PROJECT_ROOT / "gui" / "theme.py").read_bytes()
    SUITE.check(b"ROW_PENDING" in theme_py and b"ROW_DENIED" in theme_py,
                "主题定义统计状态行配色")
    browser_py = (PROJECT_ROOT / "core" / "disk_browse.py").read_bytes()
    SUITE.check(b"FindFirstFileExW" in browser_py and b"def stats_batch" in browser_py,
                "目录统计使用 Win32 高速枚举与并行批次")
    i18n_py = (PROJECT_ROOT / "gui" / "i18n.py").read_bytes()
    SUITE.check(b'"access_denied"' in i18n_py and b'"at_least_fmt"' in i18n_py,
                "双语词典包含无权限与部分统计提示")
    SUITE.end_group()


def test_decision_backlog(sandbox: Path) -> None:
    """二轮复审遗留决策项的落地回归。"""
    SUITE.begin("复审遗留项加固 / Review backlog hardening")

    # 1) 正向与回滚的精确边界对称
    exact_root = str(sandbox / "ExactRoot")
    exact_new = str(sandbox / "ExactNew")
    child_old = os.path.join(exact_root, "plugins")
    child_new = str(sandbox / "ExactNew" / "PluginsOnly")
    v3, p3 = mcore._build_variant_matcher([(child_old, child_new)], [(exact_root, exact_new)])
    untouched_child = os.path.join(exact_root, "Other")
    exact_text = f"root={exact_root}; child={child_old}; other={untouched_child}"
    r3, reps3 = mcore._replace_text(exact_text, v3, p3)
    exact_keys = {value.lower() for value in mcore._path_variants(exact_root, exact_new).values()}
    SUITE.eq(r3, f"root={exact_new}; child={child_new}; other={untouched_child}",
             "exact_pairs 正向仅替换浏览根本身")
    SUITE.eq(mcore._apply_reverse_replacements(r3, reps3, exact_keys), exact_text,
             "回滚 exact_keys 精确还原")
    SUITE.eq(mcore._apply_reverse_replacements(exact_new + "\\Other", reps3, exact_keys),
             exact_new + "\\Other", "回滚 exact_keys 不误改未迁移子路径")

    # 2) CLI 计划文件加载即完整校验（拒绝 root 之外的 source）
    import scripts.cli_helpers as cli_helpers
    plan_path = sandbox / "outside_root_plan.json"
    plan_data = {
        "root": str(sandbox / "Root"),
        "target_root": str(sandbox / "Target"),
        "selections": [{"source": str(sandbox / "Elsewhere" / "file.txt"), "relative": "file.txt"}],
    }
    plan_path.write_text(json.dumps(plan_data, ensure_ascii=False), encoding="utf-8")
    try:
        cli_helpers.load_plan_file(str(plan_path))
        SUITE.check(False, "CLI 计划文件拒绝 root 之外的 source")
    except ValueError:
        SUITE.check(True, "CLI 计划文件拒绝 root 之外的 source")

    # 3) resync 以 state.json 重建计划，不受当前浏览根影响
    import core.migrator as core_migrator
    pairs = [(str(sandbox / "Root" / "App"), str(sandbox / "Target" / "App"))]
    state = {
        "status": "migrated",
        "root": str(sandbox / "Root"),
        "target_root": str(sandbox / "Target"),
        "pairs": pairs,
        "strategy": "rewrite",
        "rewrite_refs": True,
        "extra_roots": [str(sandbox / "Extra")],
    }
    rebuilt = core_migrator._plan_from_state(state)
    SUITE.eq(rebuilt.pairs(), pairs, "resync 重建的计划与 state.pairs 一致")
    SUITE.eq(
        (rebuilt.root, rebuilt.target_root, rebuilt.strategy, rebuilt.extra_roots),
        (state["root"], state["target_root"], "rewrite", [str(sandbox / "Extra")]),
        "resync 重建的计划保留 root/target_root/策略/额外扫描根",
    )
    SUITE.end_group()


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------
def main() -> int:
    sandbox = Path(tempfile.mkdtemp(prefix="any-drive-migrate-selftest-"))
    print("沙箱目录 / Sandbox:", sandbox, flush=True)
    try:
        test_launchers()
        test_path_utils(sandbox)
        test_scan_and_size(sandbox)
        test_migration_plan(sandbox)
        test_reference_rewrite(sandbox)
        test_registry_display_and_env_variants(sandbox)
        test_cleanup_guards(sandbox)
        test_junction_safety(sandbox)
        test_end_to_end_migration(sandbox)
        test_hardening(sandbox)
        test_decision_backlog(sandbox)
    except Exception as exc:
        SUITE.check(False, f"自测执行异常: {type(exc).__name__}: {exc}")
    finally:
        SUITE.end_group()
        _cleanup_sandbox(sandbox)
        _restore_state_paths()

    print("\n" + "=" * 60, flush=True)
    print(f"总计 / TOTAL: {SUITE.total} | PASS: {SUITE.passed} | FAIL: {SUITE.failed}", flush=True)
    if SUITE.failures:
        print("失败项 / Failures:", flush=True)
        for item in SUITE.failures:
            print("  - " + item, flush=True)
    code = 0 if SUITE.failed == 0 and SUITE.passed >= 60 else 1
    print(f"退出码 / Exit code: {code}", flush=True)
    return code


if __name__ == "__main__":
    sys.exit(main())
