"""面向政府及公开金融站点的轻量 HTTP 工具。"""

from __future__ import annotations

import subprocess
from typing import Mapping


def fetch_text(
    url: str,
    *,
    method: str = "GET",
    headers: Mapping[str, str] | None = None,
    body: str | None = None,
    timeout: int = 15,
    insecure: bool = False,
) -> str:
    """用系统 curl 拉取文本，兼容 macOS/Linux 系统证书与政府站点 TLS 配置。"""
    cmd = ["curl", "-sL", "--max-time", str(timeout)]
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
        cmd.extend(["-d", body])
    cmd.append(url)
    return subprocess.check_output(cmd, text=True, errors="replace")
