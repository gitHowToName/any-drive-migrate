# -*- coding: utf-8 -*-
"""注册表解析/写入、配置与 .lnk 引用改写计划、应用与快照还原。"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import winreg

from .constants import CREATE_NO_WINDOW, MAX_CONFIG_BYTES
from .discovery import _decode_text_bytes, _encode_text, _is_internal_path
from .env_process import _SYSTEM_ENV_KEY, _USER_ENV_KEY
from .i18n import t as T
from .links import _link_points_to
from .paths import norm
from .state import _log
from .variants import (
    _apply_reverse_replacements, _build_variant_matcher, _path_variants, _replace_text,
)

_SHORTCUT_FIELDS = ("TargetPath", "WorkingDirectory", "Arguments", "IconLocation")


def _parse_reg_display(display: str) -> tuple[str, str, str] | None:
    """把 'HKCU\\Environment\\Path' 形式解析为 (hive_name, key_path, value_name)。"""
    parts = display.split("\\", 1)
    if len(parts) != 2:
        return None
    hive_name, rest = parts[0], parts[1]
    if hive_name not in ("HKCU", "HKLM"):
        return None
    sys_prefix = _SYSTEM_ENV_KEY.lower() + "\\"
    if rest.lower().startswith(sys_prefix):
        return hive_name, _SYSTEM_ENV_KEY, rest[len(_SYSTEM_ENV_KEY) + 1:]
    idx = rest.rfind("\\")
    if idx < 0:
        return hive_name, rest, ""
    return hive_name, rest[:idx], rest[idx + 1:]


def _hive_from_name(name: str):
    return winreg.HKEY_CURRENT_USER if name == "HKCU" else winreg.HKEY_LOCAL_MACHINE


def _registry_write(hive_name: str, key_path: str, value_name: str, value: object, vtype: int) -> None:
    if hive_name not in ("HKCU", "HKLM"):
        raise ValueError(T(f"不支持的注册表根键: {hive_name}", f"Unsupported registry hive: {hive_name}"))
    with winreg.CreateKeyEx(_hive_from_name(hive_name), key_path, 0, winreg.KEY_SET_VALUE) as key:
        winreg.SetValueEx(key, value_name, 0, vtype, value)


def _ps_run(script: str, env_values: dict[str, str] | None = None) -> subprocess.CompletedProcess:
    """运行 PowerShell 脚本；路径与字段值一律经环境变量传入，不拼接进脚本文本。"""
    env = None
    if env_values:
        env = os.environ.copy()
        env.update({str(key): str(value) for key, value in env_values.items()})
    return subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
         "-Command", "[Console]::OutputEncoding=[System.Text.Encoding]::UTF8; " + script],
        capture_output=True, creationflags=CREATE_NO_WINDOW, timeout=60, env=env,
    )


def _read_shortcut_fields(lnk_path: str) -> dict[str, str] | None:
    """通过 COM 读取 .lnk 的字段，避免直接改写二进制长度字段。"""
    script = (
        "$ws = New-Object -ComObject WScript.Shell; "
        "$sc = $ws.CreateShortcut($env:ADM_LNK); "
        "[PSCustomObject]@{"
        + "; ".join(f"{name}=$sc.{name}" for name in _SHORTCUT_FIELDS)
        + "} | ConvertTo-Json -Compress"
    )
    try:
        proc = _ps_run(script, {"ADM_LNK": lnk_path})
        if proc.returncode != 0:
            return None
        data = json.loads(proc.stdout.decode("utf-8-sig", errors="replace").strip())
        return {key: str(data.get(key) or "") for key in _SHORTCUT_FIELDS} if isinstance(data, dict) else None
    except Exception:
        return None


def _rewrite_shortcut_fields(lnk_path: str, fields: dict[str, str]) -> None:
    """通过 COM 仅更新给定字段；失败抛出 RuntimeError 以便如实报告。

    快捷方式路径与各字段值都经环境变量传入 PowerShell，
    避免路径中的单引号、弯引号（PowerShell 同样视为引号）等字符破坏脚本或被注入命令。
    """
    env_values: dict[str, str] = {"ADM_LNK": str(lnk_path)}
    assignments: list[str] = []
    for index, (name, value) in enumerate(fields.items()):
        if name not in _SHORTCUT_FIELDS:
            continue
        var = f"ADM_FIELD_{index}"
        env_values[var] = str(value)
        assignments.append(f"$sc.{name} = $env:{var}")
    if not assignments:
        return
    script = (
        "$ws = New-Object -ComObject WScript.Shell; "
        "$sc = $ws.CreateShortcut($env:ADM_LNK); "
        + "; ".join(assignments) + "; $sc.Save()"
    )
    proc = _ps_run(script, env_values)
    if proc.returncode != 0:
        stderr = proc.stderr.decode("utf-8", errors="replace").strip()[:400]
        raise RuntimeError(T(
            f"改写快捷方式失败: {lnk_path}; {stderr}",
            f"Failed to rewrite shortcut: {lnk_path}; {stderr}",
        ))


def _single_pass_map(text: str, mapping: dict[str, str]) -> str:
    """单次合并正则 + 回调替换，boundary 与 variants 模块一致。"""
    keys = sorted((k for k in mapping if k), key=len, reverse=True)
    if not keys:
        return text
    branches = [
        re.escape(k) + ("" if k.endswith(("\\", "/")) else r"(?![A-Za-z0-9_])")
        for k in keys
    ]
    pattern = re.compile(r"(?<![A-Za-z0-9_])(?:" + "|".join(branches) + ")", re.IGNORECASE)
    return pattern.sub(lambda m: mapping.get(m.group(0).lower(), m.group(0)), text)


def _plan_shortcut_change(lnk_path: str, variants: dict[str, str], pattern) -> dict | None:
    fields = _read_shortcut_fields(lnk_path)
    if not fields:
        return None
    changed: dict[str, str] = {}
    reps: list[list[str]] = []
    for name, value in fields.items():
        if not value:
            continue
        updated, piece = _replace_text(value, variants, pattern)
        if updated != value:
            changed[name] = updated
            reps.extend(piece)
    if not changed:
        return None
    with open(lnk_path, "rb") as handle:
        raw = handle.read()
    return {
        "path": lnk_path,
        "changed_fields": changed,
        "replacements": reps,
        "original_sha256": hashlib.sha256(raw).hexdigest(),
    }


def _plan_reg_change(hive_name: str, key_path: str, value_name: str, variants, pattern) -> tuple[str, dict] | None:
    try:
        with winreg.OpenKey(_hive_from_name(hive_name), key_path) as key:
            current, vtype = winreg.QueryValueEx(key, value_name)
    except OSError:
        return None
    if vtype not in (winreg.REG_SZ, winreg.REG_EXPAND_SZ, winreg.REG_MULTI_SZ):
        return None
    bucket = "env" if key_path.lower() in (_USER_ENV_KEY.lower(), _SYSTEM_ENV_KEY.lower()) else "registry"
    base = {"hive": hive_name, "key": key_path, "value": value_name, "type": vtype}
    if isinstance(current, (list, tuple)):
        new_parts: list[str] = []
        repl_parts: list[list[list[str]]] = []
        for item in current:
            updated, reps = _replace_text(item, variants, pattern)
            new_parts.append(updated)
            repl_parts.append(reps)
        if new_parts == list(current):
            return None
        base.update({"old": list(current), "new": new_parts, "replacements": repl_parts})
        return bucket, base
    if isinstance(current, str):
        updated, reps = _replace_text(current, variants, pattern)
        if updated == current:
            return None
        base.update({"old": current, "new": updated, "replacements": reps})
        return bucket, base
    return None


def _plan_reference_changes(
    pairs: list[tuple[str, str]],
    hits: list,
    exact_pairs: list[tuple[str, str]] | None = None,
) -> dict[str, list[dict]]:
    """根据扫描命中生成 env / registry / config / shortcut 精确改写计划。"""
    variants, pattern = _build_variant_matcher(pairs, exact_pairs)
    changes: dict[str, list[dict]] = {"env": [], "registry": [], "config": []}
    if not variants or not pattern:
        return changes
    # 正向精确变体对应的新路径：回滚时据此保持同样的精确边界，避免多替换未迁移子路径
    normal_keys = set()
    for old, new in pairs:
        normal_keys.update(_path_variants(old, new))
    exact_new_keys: set[str] = set()
    for old, new in (exact_pairs or []):
        for key, value in _path_variants(old, new).items():
            if key not in normal_keys:
                exact_new_keys.add(value.lower())
    seen_reg: set[tuple[str, str, str]] = set()
    seen_files: set[str] = set()
    for hit in hits:
        if hit.kind in ("env", "registry"):
            parsed = _parse_reg_display(hit.path)
            if not parsed:
                continue
            hive_name, key_path, value_name = parsed
            reg_key = (hive_name, key_path.lower(), value_name.lower())
            if reg_key in seen_reg:
                continue
            seen_reg.add(reg_key)
            planned = _plan_reg_change(hive_name, key_path, value_name, variants, pattern)
            if planned:
                bucket, entry = planned
                changes[bucket].append(entry)
        elif hit.kind == "config":
            file_path = os.path.normpath(hit.path)
            key = norm(file_path)
            if key in seen_files:
                continue
            seen_files.add(key)
            # 工具自身状态/日志与本工具不负责的 .lnk 二进制绝不按文本配置改写
            if _is_internal_path(file_path) or os.path.splitext(file_path)[1].lower() == ".lnk":
                continue
            try:
                st = os.stat(file_path)
                if not stat.S_ISREG(st.st_mode) or st.st_size >= MAX_CONFIG_BYTES:
                    continue
                with open(file_path, "rb") as handle:
                    raw = handle.read()
                text, encoding = _decode_text_bytes(raw)
                if not text:
                    continue
                updated, reps = _replace_text(text, variants, pattern)
                if updated == text or not reps:
                    continue
                new_raw = _encode_text(updated, encoding)
                # 内存计划携带 new_bytes_b64 供写入；落盘 state.json 前会剥离全文
                changes["config"].append({
                    "path": file_path,
                    "encoding": encoding,
                    "forward": reps,
                    "replacements": reps,
                    "original_sha256": hashlib.sha256(raw).hexdigest(),
                    "rewritten_sha256": hashlib.sha256(new_raw).hexdigest(),
                    "new_bytes_b64": base64.b64encode(new_raw).decode("ascii"),
                })
            except OSError:
                continue
        elif hit.kind == "shortcut":
            lnk_path = os.path.normpath(hit.path)
            key = norm(lnk_path)
            if key in seen_files:
                continue
            seen_files.add(key)
            if _is_internal_path(lnk_path):
                continue
            if os.path.isfile(lnk_path) and os.path.getsize(lnk_path) < MAX_CONFIG_BYTES:
                planned = _plan_shortcut_change(lnk_path, variants, pattern)
                if planned:
                    changes.setdefault("shortcut", []).append(planned)
    for items in changes.values():
        for entry in items:
            entry["exact_new_keys"] = sorted(exact_new_keys)
    return changes


def _strip_snapshot_secrets(changes: dict[str, list[dict]]) -> dict[str, list[dict]]:
    """落盘 state.json 前剥离配置文件改写后的全文，仅保留哈希与替换记录。"""
    clean: dict[str, list[dict]] = {}
    for bucket, items in changes.items():
        clean[bucket] = [
            {key: value for key, value in item.items() if key != "new_bytes_b64"}
            for item in items
        ]
    return clean


def _apply_reference_changes(changes: dict[str, list[dict]], log_fn=None) -> int:
    """写入改写结果；env/registry 保持 REG_SZ / REG_EXPAND_SZ 类型不变。"""
    applied = 0
    for bucket in ("env", "registry"):
        for item in changes.get(bucket, []):
            target = f"{item['hive']}\\{item['key']}\\{item['value']}"
            try:
                _registry_write(item["hive"], item["key"], item["value"], item["new"], int(item["type"]))
                applied += 1
                _log(T(f"改写注册表 {target}", f"Rewrote registry {target}"), "INFO", log_fn)
            except Exception as exc:
                _log(T(f"改写注册表失败 {target}: {exc}", f"Failed to rewrite registry {target}: {exc}"),
                     "WARN", log_fn)
    for item in changes.get("config", []):
        path = item["path"]
        try:
            if item.get("new_bytes_b64"):
                new_raw = base64.b64decode(item["new_bytes_b64"])
            else:
                with open(path, "rb") as handle:
                    raw = handle.read()
                text, encoding = _decode_text_bytes(raw)
                if not text:
                    raise RuntimeError(T("配置文件无法解码", "Cannot decode config file"))
                mapping = {str(old).lower(): str(new)
                           for old, new in item.get("forward", item["replacements"])}
                updated = _single_pass_map(text, mapping)
                new_raw = _encode_text(updated, encoding or item.get("encoding", "utf-8"))
            if hashlib.sha256(new_raw).hexdigest() != item.get("rewritten_sha256"):
                raise RuntimeError(T("改写后内容校验不匹配，跳过以防破坏文件",
                                     "Rewritten content hash mismatch; skipped to avoid corruption"))
            tmp = os.path.join(os.path.dirname(path),
                               f".{os.path.basename(path)}.migrate-tmp-{os.getpid()}")
            try:
                with open(tmp, "wb") as handle:
                    handle.write(new_raw)
                try:
                    shutil.copystat(path, tmp)
                except OSError:
                    pass
                os.replace(tmp, path)
            finally:
                if os.path.exists(tmp):
                    try:
                        os.remove(tmp)
                    except OSError:
                        pass
            applied += 1
            _log(T(f"改写配置文件 {path}", f"Rewrote config file {path}"), "INFO", log_fn)
        except Exception as exc:
            _log(T(f"改写配置文件失败 {path}: {exc}", f"Failed to rewrite config file {path}: {exc}"),
                 "WARN", log_fn)
    for item in changes.get("shortcut", []):
        path = item["path"]
        try:
            _rewrite_shortcut_fields(path, item["changed_fields"])
            applied += 1
            _log(T(f"改写快捷方式 {path}", f"Rewrote shortcut {path}"), "INFO", log_fn)
        except Exception as exc:
            message = T(f"改写快捷方式失败 {path}: {exc}", f"Failed to rewrite shortcut {path}: {exc}")
            _log(message, "ERROR", log_fn)
            raise RuntimeError(message) from exc
    return applied


def _restore_snapshots(snapshots: dict, log_fn=None) -> int:
    """回滚 env / registry / config / shortcut 快照；返回成功还原数。"""
    restored = 0
    for bucket in ("env", "registry"):
        for item in reversed(snapshots.get(bucket, [])):
            target = f"{item['hive']}\\{item['key']}\\{item['value']}"
            try:
                _registry_write(item["hive"], item["key"], item["value"], item["old"], int(item["type"]))
                restored += 1
                _log(T(f"还原注册表 {target}", f"Restored registry {target}"), "INFO", log_fn)
            except Exception as exc:
                _log(T(f"还原注册表失败 {target}: {exc}", f"Failed to restore registry {target}: {exc}"),
                     "WARN", log_fn)
    for item in reversed(snapshots.get("config", [])):
        path = item["path"]
        try:
            with open(path, "rb") as handle:
                raw = handle.read()
            text, encoding = _decode_text_bytes(raw)
            if not text:
                raise RuntimeError(T("配置文件无法解码，无法安全还原",
                                     "Cannot decode config file; unsafe to restore"))
            old_text = _apply_reverse_replacements(
                text, item["replacements"], item.get("exact_new_keys") or (),
            )
            new_raw = _encode_text(old_text, encoding or item.get("encoding", "utf-8"))
            if hashlib.sha256(new_raw).hexdigest() != item["original_sha256"]:
                raise RuntimeError(T("还原后内容校验不匹配，跳过以防破坏文件",
                                     "Restored content hash mismatch; skipped to avoid corruption"))
            tmp = os.path.join(
                os.path.dirname(path),
                f".{os.path.basename(path)}.rollback-tmp-{os.getpid()}",
            )
            try:
                with open(tmp, "wb") as handle:
                    handle.write(new_raw)
                os.replace(tmp, path)
            finally:
                if os.path.exists(tmp):
                    try:
                        os.remove(tmp)
                    except OSError:
                        pass
            restored += 1
            _log(T(f"还原配置文件 {path}", f"Restored config file {path}"), "INFO", log_fn)
        except Exception as exc:
            _log(T(f"还原配置文件失败 {path}: {exc}", f"Failed to restore config file {path}: {exc}"),
                 "WARN", log_fn)
    for item in reversed(snapshots.get("shortcut", [])):
        path = item["path"]
        try:
            fields = _read_shortcut_fields(path)
            if not fields:
                raise RuntimeError(T("无法读取快捷方式字段", "Cannot read shortcut fields"))
            original = {
                key: _apply_reverse_replacements(
                    value, item["replacements"], item.get("exact_new_keys") or (),
                )
                for key, value in fields.items()
            }
            _rewrite_shortcut_fields(path, original)
            with open(path, "rb") as handle:
                if hashlib.sha256(handle.read()).hexdigest() != item["original_sha256"]:
                    raise RuntimeError(T("快捷方式还原校验不匹配", "Shortcut restore hash mismatch"))
            restored += 1
            _log(T(f"还原快捷方式 {path}", f"Restored shortcut {path}"), "INFO", log_fn)
        except Exception as exc:
            _log(T(f"还原快捷方式失败 {path}: {exc}", f"Failed to restore shortcut {path}: {exc}"),
                 "WARN", log_fn)
    return restored
