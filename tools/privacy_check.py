#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""隐私自检脚本：扫描项目文件中的潜在真实身份信息。

可独立运行：
    python tools/privacy_check.py [项目根目录]

也可被命令行入口导入：
    from tools.privacy_check import check_privacy
    hits, code = check_privacy(project_root)

本脚本不含任何真实用户名、机器名或令牌字面量；运行时身份信息从环境动态读取。
"""

from __future__ import annotations

import getpass
import os
import re
import socket
import sys
from pathlib import Path
from typing import Iterable

EXCLUDE_DIRS = {
    ".git",
    "__pycache__",
    ".venv",
    "venv",
    "node_modules",
    "backups",
    "_selftest",
}

MAX_FILE_BYTES = 8 * 1024 * 1024

# 占位符白名单（大小写不敏感），仅豁免明显的示例/环境变量写法
PLACEHOLDER_TOKENS = {
    "<用户名>", "<user>", "<username>", "<your_username>", "<name>",
    "<machine>", "<主机名>", "<盘符>", "<path>", "<your_path>",
    "username", "user", "xxx", "xxxx", "xxxuser",
    "public", "default", "default user", "all users",
    "administrator", "system", "local service", "network service",
    "someapp", "myapp", "appname", "migrated", "migrateditems",
    "migratedapps", "targetroot", "sourceroot", "example", "sample",
    "...", "..", "…", "演示", "示例",
}

# 明显的示例路径片段：仅当整条示例路径全部由这些片段组成时才豁免
EXAMPLE_PATH_SEGMENTS = {
    "migrated", "someapp", "myapp", "appname", "targetroot", "sourceroot",
    "example", "sample", "demo", "test", "data", "cache", "config",
}

EXAMPLE_DOMAINS = {
    "example.com", "example.org", "example.net",
    "localhost", "domain.com", "yourdomain.com", "mail.com",
}

GENERIC_ENV_TOKENS = {
    "localhost", "workstation", "computer", "desktop", "laptop",
    "user", "admin", "administrator", "root", "test", "dev",
    "runner", "builder", "public", "system",
}

# 敏感字面量均以片段拼接构造，避免源码自身出现真实格式令牌
TOKEN_PREFIXES = [
    "gh" + "p_", "gh" + "o_", "gh" + "u_", "gh" + "s_", "gh" + "r_",
    "github" + "_pat_", "glpat-", "sk-", "AKIA", "xox" + "b-",
    "xox" + "p-", "xox" + "a-", "xox" + "s-",
]
PRIVATE_KEY_HEADERS = [
    "-----BEGIN " + "RSA PRIVATE KEY-----",
    "-----BEGIN " + "EC PRIVATE KEY-----",
    "-----BEGIN " + "DSA PRIVATE KEY-----",
    "-----BEGIN " + "OPENSSH PRIVATE KEY-----",
    "-----BEGIN " + "PRIVATE KEY-----",
]
AUTH_HEADER_RE = re.compile(
    r"(?i)\b(?:Bearer\s+[A-Za-z0-9._-]{20,}|Basic\s+[A-Za-z0-9+/=]{20,})\b"
)
_PLACEHOLDER_SEGMENT = r"(?:<[^>]+>|%[^%]+%|\$[^$]+\$|\{[^}]+\})"
_PATH_CHUNK = r"(?:[^\s\"'<>|:*?]|" + _PLACEHOLDER_SEGMENT + r")"
WINDOWS_USER_DIR_RE = re.compile(
    r"(?i)([A-Za-z]:[\\/]Users[\\/])(" + _PATH_CHUNK + r"+)"
)
WINDOWS_ABS_PATH_RE = re.compile(
    r"(?i)\b([A-Za-z]:[\\/]" + _PATH_CHUNK + r"+)"
)
EMAIL_RE = re.compile(r"(?i)\b[A-Za-z0-9._%+-]+@([A-Za-z0-9.-]+\.[A-Za-z]{2,})\b")
PHONE_RE = re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")
ID_CARD_RE = re.compile(r"(?<!\d)\d{17}[\dXx](?!\d)")
UNC_RE = re.compile(r"(?:^|[\s\"'=(])\\\\([A-Za-z0-9][A-Za-z0-9._-]{3,})\\")
MACHINE_LIKE_RE = re.compile(
    r"(?i)\b(?:DESKTOP|LAPTOP|WIN|PC)-[A-Za-z0-9]{6,}\b"
)
SESSION_PATH_RE = re.compile(
    r"[A-Za-z]:[\\/][^\s\\/]+[\\/]20\d\d-\d\d-\d\d-\d\d-\d\d-\d\d[\\/]"
)
JWT_RE = re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b")
DPAPI_RE = re.compile(r"(?i)secrets[\\/]github_token\.enc")
SECRET_ENV_PATH_RE = re.compile(r"(?i)(?:APPDATA|LOCALAPPDATA)[\\/][^\\/\s]+[\\/]secrets[\\/]")


def _is_placeholder(token: str) -> bool:
    low = token.strip().lower()
    if not low:
        return True
    if low in PLACEHOLDER_TOKENS:
        return True
    return bool(
        (low.startswith("<") and low.endswith(">"))
        or (low.startswith("%") and low.endswith("%"))
        or (low.startswith("$") and low.endswith("$"))
        or (low.startswith("{") and low.endswith("}"))
    )


def _runtime_identity_tokens() -> list[str]:
    """从当前运行环境读取真实用户名与机器名，不写入源码。"""
    tokens: list[str] = []
    for candidate in (
        getpass.getuser(),
        os.environ.get("USERNAME", ""),
        os.environ.get("USER", ""),
        socket.gethostname(),
    ):
        cleaned = candidate.strip()
        low = cleaned.lower()
        if len(cleaned) >= 4 and low not in GENERIC_ENV_TOKENS and not _is_placeholder(cleaned):
            if cleaned not in tokens:
                tokens.append(cleaned)
    return tokens


def _redact(line: str, secrets: Iterable[str]) -> str:
    """对同一行内全部命中片段分别脱敏，避免遗漏。"""
    result = line.strip()
    for secret in sorted({s for s in secrets if s}, key=len, reverse=True):
        result = result.replace(secret, "<已隐藏>")
    return result[:180]


def _check_line(line: str, identity_tokens: Iterable[str]) -> list[tuple[str, str]]:
    """返回 [(规则名, 命中片段)]。"""
    findings: list[tuple[str, str]] = []

    for match in WINDOWS_USER_DIR_RE.finditer(line):
        user = re.split(r"[\\/]", match.group(2))[0]
        if not _is_placeholder(user) and user.lower() not in {"windows", "program files", "program files (x86)"}:
            findings.append(("Windows 用户目录具体用户名", user))

    for match in WINDOWS_ABS_PATH_RE.finditer(line):
        path = match.group(1).rstrip("\\/`。，、；：\"')]>")
        if re.search(_PLACEHOLDER_SEGMENT, path):
            continue
        segments = [s for s in re.split(r"[\\/]+", path) if s]
        # 盘根或纯 C:\Users 属于系统通用路径，不含身份信息
        if len(segments) <= 1:
            continue
        if segments[1].lower() == "users" and len(segments) <= 2:
            continue
        if any(_is_placeholder(seg) for seg in segments[1:]):
            continue
        if len(segments) > 2 and segments[2].lower() in {"windows", "program files", "program files (x86)"}:
            continue
        # 通用解释器安装目录 python3XX/python.exe，不含身份信息
        if (len(segments) <= 3 and re.fullmatch(r"python3\d\d", segments[1].lower())
                and (len(segments) == 2 or segments[2].lower() == "python.exe")):
            continue
        # 整条路径仅由示例片段构成（例如 D:\Migrated\SomeApp）
        if segments[1:] and all(seg.lower() in EXAMPLE_PATH_SEGMENTS for seg in segments[1:]):
            continue
        # C:\Users\... 已由上一规则处理，避免重复
        if not re.match(r"(?i)^[A-Za-z]:[\\/]Users[\\/]", path):
            findings.append(("真实绝对路径", path))

    for match in EMAIL_RE.finditer(line):
        if match.group(1).lower() not in EXAMPLE_DOMAINS:
            findings.append(("真实邮箱地址", match.group(0)))

    for match in PHONE_RE.finditer(line):
        findings.append(("疑似手机号", match.group(0)))

    for match in ID_CARD_RE.finditer(line):
        findings.append(("疑似身份证号", match.group(0)))

    for prefix in TOKEN_PREFIXES:
        pattern = re.compile(re.escape(prefix) + r"[A-Za-z0-9_-]{20,}")
        for match in pattern.finditer(line):
            findings.append(("疑似访问令牌", match.group(0)))

    for match in JWT_RE.finditer(line):
        findings.append(("疑似 JWT", match.group(0)))

    for match in AUTH_HEADER_RE.finditer(line):
        findings.append(("认证头", match.group(0)))

    for header in PRIVATE_KEY_HEADERS:
        if header in line:
            findings.append(("私钥头", header))

    for match in DPAPI_RE.finditer(line):
        findings.append(("凭据存储路径", match.group(0)))
    for match in SECRET_ENV_PATH_RE.finditer(line):
        findings.append(("凭据目录路径", match.group(0)))

    for match in UNC_RE.finditer(line):
        host = match.group(1)
        if not _is_placeholder(host) and host.lower() not in GENERIC_ENV_TOKENS:
            findings.append(("UNC 主机路径", host))

    for match in MACHINE_LIKE_RE.finditer(line):
        if "DESKTOP-XXXXXX" not in line:
            findings.append(("疑似机器名", match.group(0)))

    for match in SESSION_PATH_RE.finditer(line):
        findings.append(("真实会话绝对路径", match.group(0)))

    for token in identity_tokens:
        if token.lower() in line.lower():
            findings.append(("运行时真实身份信息", token))

    return findings


def _decode_candidates(raw: bytes) -> list[str]:
    """返回可检查的文本候选：UTF-8（含 BOM）与 UTF-16LE 可打印片段。"""
    candidates: list[str] = []
    try:
        candidates.append(raw.decode("utf-8-sig"))
    except UnicodeDecodeError:
        pass
    # 二进制/UTF-16LE 文件中提取连续可打印 ASCII 片段
    ascii_chunks = re.findall(rb"[\x20-\x7e]{6,}", raw)
    if ascii_chunks:
        candidates.append("\n".join(chunk.decode("ascii") for chunk in ascii_chunks))
    try:
        utf16 = raw.decode("utf-16-le", errors="ignore")
        chunks = re.findall(r"[ -~]{6,}", utf16)
        if chunks:
            candidates.append("\n".join(chunks))
    except Exception:
        pass
    return candidates


def _iter_files(root: Path) -> Iterable[tuple[Path, list[str]]]:
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in EXCLUDE_DIRS)
        for name in sorted(filenames):
            path = Path(dirpath) / name
            try:
                if path.stat().st_size > MAX_FILE_BYTES:
                    continue
                text_list = _decode_candidates(path.read_bytes())
            except OSError:
                continue
            if text_list:
                yield path, text_list


def check_privacy(root: str | Path) -> tuple[list[str], int]:
    """扫描 root 下文件，返回 (命中描述列表, 退出码)。"""
    root_path = Path(root).resolve()
    identity_tokens = _runtime_identity_tokens()
    hits: list[str] = []

    for path, text_list in _iter_files(root_path):
        try:
            rel = path.relative_to(root_path).as_posix()
        except ValueError:
            rel = path.name
        seen: set[str] = set()
        for text in text_list:
            for lineno, line in enumerate(text.splitlines(), start=1):
                found = _check_line(line, identity_tokens)
                if not found:
                    continue
                secrets = [secret for _rule, secret in found]
                desc = "、".join(sorted({rule for rule, _secret in found}))
                entry = f"{rel}:{lineno} [{desc}] {_redact(line, secrets)}"
                if entry not in seen:
                    seen.add(entry)
                    hits.append(entry)

    return hits, (1 if hits else 0)


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    root = Path(args[0]).resolve() if args else Path(__file__).resolve().parent.parent
    hits, code = check_privacy(root)
    if hits:
        print(f"发现 {len(hits)} 处疑似隐私数据：")
        for item in hits:
            print("  " + item)
    else:
        print("未发现隐私数据")
    return code


if __name__ == "__main__":
    raise SystemExit(main())
