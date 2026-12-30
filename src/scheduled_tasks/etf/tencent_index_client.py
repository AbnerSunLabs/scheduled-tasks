"""腾讯财经指数日线（当前用于标普 500 收盘）。

接口（非公开 SLA，可能改版）：
``GET https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param=us.INX,day,{start},{end},{limit},qfq``

每根日线为 ``[日期, 开, 收, 高, 低, 成交量]``，取第 3 列（索引 2）作为收盘。
标普现金盘 16:00（美东）之前，不把当天最后一根当收盘。
"""

from __future__ import annotations

import json
import math
import ssl
import urllib.parse
import urllib.request
from collections.abc import Callable
from datetime import date, datetime
from typing import Any
from zoneinfo import ZoneInfo

import certifi

from scheduled_tasks.http_retry import (
    DEFAULT_RETRY_ATTEMPTS,
    DEFAULT_RETRY_BASE_DELAY_SEC,
    retry_transient_http,
)

PRICE_SOURCE = "tencent"
DEFAULT_URL = "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get"
NY = ZoneInfo("America/New_York")
CLOSE_HOUR = 16
USER_AGENT = "scheduled-tasks-tencent-index/1.0"
REQUEST_TIMEOUT_SEC = 15.0
REQUEST_TOTAL_BUDGET_SEC = 45.0
# 腾讯行情代码、收盘时区、收盘钟点。
INDEX_SESSIONS: dict[str, tuple[str, ZoneInfo, int]] = {
    "SPX.OTH": ("us.INX", NY, CLOSE_HOUR),
}


def _ssl_context() -> ssl.SSLContext:
    return ssl.create_default_context(cafile=certifi.where())


def _http_get_json(url: str, *, timeout: float = REQUEST_TIMEOUT_SEC) -> dict[str, Any]:
    def _do() -> dict[str, Any]:
        req = urllib.request.Request(
            url,
            headers={
                "Accept": "application/json, */*",
                "User-Agent": USER_AGENT,
                "Referer": "https://gu.qq.com/",
                "Connection": "close",
            },
            method="GET",
        )
        with urllib.request.urlopen(req, timeout=timeout, context=_ssl_context()) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        if not isinstance(payload, dict):
            raise RuntimeError("tencent index kline was not an object")
        return payload

    return retry_transient_http(
        _do,
        attempts=DEFAULT_RETRY_ATTEMPTS,
        base_delay_sec=DEFAULT_RETRY_BASE_DELAY_SEC,
        max_total_sec=REQUEST_TOTAL_BUDGET_SEC,
    )


def parse_tencent_klines(payload: dict[str, Any], symbol: str) -> list[dict[str, Any]]:
    """从腾讯日线 JSON 取出按日期升序去重的收盘。数组列顺序为 日期、开、收、高、低、量。"""
    code = payload.get("code")
    if code != 0:
        raise RuntimeError(f"tencent kline error code={code} msg={payload.get('msg')}")
    data = payload.get("data")
    if not isinstance(data, dict):
        return []
    entry = data.get(symbol)
    if not isinstance(entry, dict):
        return []
    bars = entry.get("day") or entry.get("qfqday")
    if not isinstance(bars, list):
        return []

    by_date: dict[date, float] = {}
    for bar in bars:
        if not isinstance(bar, (list, tuple)) or len(bar) < 3:
            continue
        if isinstance(bar[2], bool):
            continue
        try:
            trade_date = date.fromisoformat(str(bar[0])[:10])
            close = float(bar[2])
        except (TypeError, ValueError):
            continue
        if not math.isfinite(close) or close <= 0:
            continue
        by_date[trade_date] = close
    return [{"trade_date": td, "close": by_date[td]} for td in sorted(by_date)]


def drop_unclosed_session(
    rows: list[dict[str, Any]],
    *,
    now: datetime,
    zone: ZoneInfo = NY,
    close_hour: int = CLOSE_HOUR,
) -> list[dict[str, Any]]:
    """收盘时刻前，最后一根还是盘中价。时区按该指数的交易时段。"""
    local = now.astimezone(zone)
    session_close = local.replace(hour=close_hour, minute=0, second=0, microsecond=0)
    if local >= session_close:
        return rows
    return [row for row in rows if row["trade_date"] < local.date()]


def _kline_url(symbol: str, *, start: date, end: date) -> str:
    limit = max((end - start).days + 5, 10)
    param = f"{symbol},day,{start.isoformat()},{end.isoformat()},{limit},qfq"
    return f"{DEFAULT_URL}?{urllib.parse.urlencode({'param': param})}"


def fetch_tencent_index_closes(
    index_code: str,
    *,
    start: date,
    end: date,
    now: datetime | None = None,
    http_get_json: Callable[[str], dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """按指数代码拉取收盘，并丢掉尚未收盘的当天。"""
    session = INDEX_SESSIONS.get(index_code)
    if session is None:
        raise RuntimeError(f"no tencent session for {index_code}")
    if end < start:
        return []
    symbol, zone, hour = session
    getter = http_get_json or _http_get_json
    rows = parse_tencent_klines(getter(_kline_url(symbol, start=start, end=end)), symbol)
    rows = [row for row in rows if start <= row["trade_date"] <= end]
    rows = drop_unclosed_session(rows, now=now or datetime.now(zone), zone=zone, close_hour=hour)
    if not rows:
        raise RuntimeError(f"tencent returned no close for {index_code}")
    return rows
