"""新浪离岸美元兑人民币日线。

接口（非公开 SLA，可能改版）：
``GET https://vip.stock.finance.sina.com.cn/forex/api/jsonp.php/var/NewForexService.getDayKLine?symbol=fx_susdcnh``

正文是 JSONP，每根为 ``日期,开,低,高,收``。收盘按 1 美元计，不是银行牌价的 100 美元。
"""

from __future__ import annotations

import math
import ssl
import urllib.request
from collections.abc import Callable
from datetime import date
from typing import Any

import certifi

PRICE_SOURCE = "sina"
SYMBOL = "fx_susdcnh"
DEFAULT_URL = (
    "https://vip.stock.finance.sina.com.cn/forex/api/jsonp.php/"
    f"var/NewForexService.getDayKLine?symbol={SYMBOL}"
)
USER_AGENT = "scheduled-tasks-sina-forex/1.0"


def _ssl_context() -> ssl.SSLContext:
    return ssl.create_default_context(cafile=certifi.where())


def _http_get_text(url: str, *, timeout: float = 60.0) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT}, method="GET")
    with urllib.request.urlopen(req, timeout=timeout, context=_ssl_context()) as resp:
        return resp.read().decode("utf-8")


def parse_usdcnh_kline(
    payload: str,
    *,
    start: date | None = None,
    end: date | None = None,
) -> list[dict[str, Any]]:
    """从 JSONP 正文取出按日期排序的收盘。高低字段顺序是低、高，这里只用收盘。"""
    body_start = payload.find('"')
    body_end = payload.rfind('"')
    if body_start < 0 or body_end <= body_start:
        raise RuntimeError("sina USDCNH kline has no quoted body")
    rows: list[dict[str, Any]] = []
    for part in payload[body_start + 1 : body_end].split("|"):
        raw = part.strip()
        if not raw:
            continue
        bits = [bit.strip() for bit in raw.split(",")]
        if not bits[0]:
            continue
        try:
            trade_date = date.fromisoformat(bits[0])
        except ValueError:
            continue
        if start is not None and trade_date < start:
            continue
        if end is not None and trade_date > end:
            continue
        close_raw = bits[4] if len(bits) >= 5 else ""
        if not close_raw:
            raise RuntimeError(
                f"sina USDCNH kline invalid close on {trade_date.isoformat()}: {close_raw!r}"
            )
        try:
            close = float(close_raw)
        except ValueError as exc:
            raise RuntimeError(
                f"sina USDCNH kline invalid close on {trade_date.isoformat()}: {close_raw!r}"
            ) from exc
        if not math.isfinite(close) or close <= 0:
            raise RuntimeError(
                f"sina USDCNH kline invalid close on {trade_date.isoformat()}: {close_raw!r}"
            )
        rows.append({"trade_date": trade_date.isoformat(), "close": close})
    if not rows:
        if start is not None or end is not None:
            raise RuntimeError(f"sina returned no USDCNH close between {start} and {end}")
        raise RuntimeError("sina USDCNH kline parsed no closes")
    rows.sort(key=lambda row: str(row["trade_date"]))
    return rows


def fetch_usdcnh_daily_closes(
    *,
    start: date,
    end: date,
    http_get_text: Callable[[str], str] | None = None,
) -> list[dict[str, Any]]:
    """拉取窗口内的离岸美元兑人民币收盘。新浪一次返回全历史，这里先按日期裁剪再校验。"""
    if end < start:
        return []
    getter = http_get_text or _http_get_text
    return parse_usdcnh_kline(getter(DEFAULT_URL), start=start, end=end)
