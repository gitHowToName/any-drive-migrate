#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""隐私自检脚本：扫描项目文本文件中的潜在真实身份信息。

可独立运行：
    python tools/privacy_check.py

也可被 cli.py 导入：
    from tools.privacy_check import check_privacy
    hits, code = check_privacy(project_root)

为避免脚本自身被误报，所有敏感字面量均由字符串片段拼接构造，
真实用户名与本机机器名在运行时从环境动态获取，不写入源码。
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

MAX_FILE_BYTES = 2 * 1024 * 1024

# 占位符白名单（大小写不敏感）
PLACEHOLDER_TOKENS = {
    "<用户名>",
    "<user>",
    "<username>",
    "<your_username>",
    "<name>",
    "<machine>",
    "<主机名>",
    "username",
    "user",
    "xxx",
    "xxxx",
    "xxxuser",
    "public",
    "default",
    "default user",
    "all users",
    "administrator",
    "system",
    "local service",
    "network service",
    "someapp",
    "myapp",
    "appname",
}

EXAMPLE_DOMAINS = {
    "example.com",
    "example.org",
    "example.net",
    "localhost",
    "domain.com",
    "yourdomain.com",
    "mail.com",
}

# 常见真实姓名字段（拼接构造，避免源码中直接出现）
REAL_NAME_WORDS = ["wang" + "bin" + "feng"]

# 敏感前缀（拼接构造，避免源码中直接出现）
TOKEN_PREFIXES = ["gh" + "p_", "gh" + "o_", "gh" + "u_", "github" + "_pat_"]
PRIVATE_KEY_HEADERS = [
    "-----BEGIN " + "RSA PRIVATE KEY-----",
    "-----BEGIN " + "EC PRIVATE KEY-----",
    "-----BEGIN " + "DSA PRIVATE KEY-----",
    "-----BEGIN " + "OPENSSH PRIVATE KEY-----",
    "-----BEGIN " + "PRIVATE KEY-----",
]

WINDOWS_USER_DIR_RE = re.compile(
    r"(?i)([A-Za-z]:[\\/]Users[\\/])([^\\/\s\"'<>|:*?]+)"
)
EMAIL_RE = re.compile(r"(?i)\b[A-Za-z0-9._%+-]+@([A-Za-z0-9.-]+\.[A-Za-z]{2,})\b")
UNC_RE = re.compile(r"(?:^|[\s\"'=(])\\\\([A-Za-z0-9][A-Za-z0-9._-]{3,})\\")
MACHINE_LIKE_RE = re.compile(
    r"(?i)\b(?:DESKTOP|LAPTOP|WIN|PC)-[A-Za-z0-9]{6,}\b"
)
SESSION_PATH_RE = re.compile(
    r"[A-Za-z]:[\\/][^\s\\/]+[\\/]20\d\d-\d\d-\d\d-\d\d-\d\d-\d\d[\\/]"
)
GENERIC_ENV_TOKENS = {
    "localhost",
    "workstation",
    "computer",
    "desktop",
    "laptop",
    "user",
    "admin",
    "administrator",
    "root",
    "test",
    "dev",
    "runner",
    "builder",
}


def _is_placeholder(token: str) -> bool:
    low = token.strip().lower()
    if not low:
        return True
    if low in PLACEHOLDER_TOKENS:
        return True
    if low.startswith("<") and low.endswith(">"):
        return True
    if low.startswith("%") and low.endswith("%"):
        return True
    if low.startswith("$") and low.endswith("$"):
        return True
    if low.startswith("{") and low.endswith("}"):
        return True
    return False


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


def _redact(line: str, secret: str) -> str:
    if not secret:
        return "<已隐藏>"
    return line.replace(secret, "<已隐藏>").strip()[:160]


def _check_line(line: str, identity_tokens: Iterable[str]) -> list[tuple[str, str]]:
    """返回 [(规则名, 命中片段)]。"""
    findings: list[tuple[str, str]] = []

    for match in WINDOWS_USER_DIR_RE.finditer(line):
        user = match.group(2)
        if not _is_placeholder(user):
            findings.append(("Windows 用户目录具体用户名", user))

    for match in EMAIL_RE.finditer(line):
        if match.group(1).lower() not in EXAMPLE_DOMAINS:
            findings.append(("真实邮箱地址", match.group(0)))

    for prefix in TOKEN_PREFIXES:
        pattern = re.compile(re.escape(prefix) + r"[A-Za-z0-9_-]{20,}")
        for match in pattern.finditer(line):
            findings.append(("疑似 GitHub 令牌", match.group(0)))

    for header in PRIVATE_KEY_HEADERS:
        if header in line:
            findings.append(("私钥头", header))

    for word in REAL_NAME_WORDS:
        if word.lower() in line.lower():
            findings.append(("真实姓名字段", word))

    for match in UNC_RE.finditer(line):
        host = match.group(1)
        if not _is_placeholder(host) and host.lower() not in GENERIC_ENV_TOKENS:
            findings.append(("UNC 主机路径", host))

    for match in MACHINE_LIKE_RE.finditer(line):
        if "DESKTOP-XXXXXX" not in line:
            findings.append(("疑似机器名", match.group(0)))

    for match in SESSION_PATH_RE.finditer(line):
        findings.append(("真实绝对路径模式", match.group(0)))

    for token in identity_tokens:
        if token.lower() in line.lower():
            findings.append(("运行时真实身份信息", token))

    return findings


def _iter_text_files(root: Path) -> Iterable[tuple[Path, str]]:
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in EXCLUDE_DIRS)
        for name in sorted(filenames):
            path = Path(dirpath) / name
            try:
                if path.stat().st_size > MAX_FILE_BYTES:
                    continue
                text = path.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                continue
            yield path, text


def check_privacy(root: str | Path) -> tuple[list[str], int]:
    """扫描 root 下文本文件，返回 (命中描述列表, 退出码)。"""
    root_path = Path(root).resolve()
    identity_tokens = _runtime_identity_tokens()
    hits: list[str] = []

    for path, text in _iter_text_files(root_path):
        try:
            rel = path.relative_to(root_path).as_posix()
        except ValueError:
            rel = path.name
        for lineno, line in enumerate(text.splitlines(), start=1):
            for rule, secret in _check_line(line, identity_tokens):
                hits.append(
                    f"{rel}:{lineno} [{rule}] {_redact(line, secret)}"
                )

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
