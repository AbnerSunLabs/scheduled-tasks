"""面向政府及公开金融站点的轻量 HTTP 工具（默认强校验 TLS 与域名白名单）。"""

from __future__ import annotations

import subprocess
from collections.abc import Collection, Mapping
from urllib.parse import urlparse


def validate_official_url(url: str, allowed_hosts: Collection[str]) -> str:
    """校验 URL 仅使用 http/https 且主机名位于显式官方白名单内，防 SSRF 与 userinfo 绕过。"""
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        raise ValueError(f"unsupported URL scheme: {parsed.scheme!r}")
    if parsed.username or parsed.password:
        raise ValueError("URL must not contain userinfo")
    host = (parsed.hostname or "").lower()
    allowed = {h.lower() for h in allowed_hosts}
    if not host or host not in allowed:
        raise ValueError(f"host not in allowlist: {host!r}")
    return url


def fetch_text(
    url: str,
    *,
    allowed_hosts: Collection[str],
    method: str = "GET",
    headers: Mapping[str, str] | None = None,
    body: str | None = None,
    timeout: int = 15,
    insecure: bool = False,
) -> str:
    """用系统 curl 拉取文本，默认强制 TLS 校验、限制协议与重定向，HTTP >= 400 直接报错。"""
    validate_official_url(url, allowed_hosts)
    cmd = [
        "curl",
        "-sfL",
        "--max-time",
        str(timeout),
        "--max-redirs",
        "5",
        "--proto",
        "=http,https",
        "--proto-redir",
        "=http,https",
    ]
    if insecure:
        cmd.append("-k")
    if method.upper() != "GET":
        cmd.extend(["-X", method.upper()])
    default_headers = {
        "User-Agent": (
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
        )
    }
    if headers:
        default_headers.update(headers)
    for k, v in default_headers.items():
        cmd.extend(["-H", f"{k}: {v}"])
    if body is not None:
        cmd.extend(["--data-raw", body])
    cmd.extend(["--", url])
    return subprocess.check_output(
        cmd,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout + 5,
    )
