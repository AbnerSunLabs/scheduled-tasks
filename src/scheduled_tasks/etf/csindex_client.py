"""中证指数官网 — 指数日 OHLC（官网校验源）与前十大权重（主写 ``index_top_holdings``）。

接口（非公开 SLA，可能改版）：
``GET https://www.csindex.com.cn/csindex-home/perf/index-perf?indexCode=399989&startDate=YYYYMMDD&endDate=YYYYMMDD``

响应 ``data[]`` 含 open/high/low/close；字段 ``peg`` 数值量级为市盈率（非传统 PEG），
本模块映射为 ``current_pe_ttm``。

``GET https://www.csindex.com.cn/csindex-home/index/weight/top10new/{indexCode}``

响应 ``data`` 含 ``updateDate``（数据日）、``top10Sum``、``weightList``（十大权重，每项带
``preciseWeight`` 未取整权重和 ``cics2ndName`` 行业），见 :func:`fetch_index_top10`。
"""

from __future__ import annotations

import json
import ssl
import urllib.parse
import urllib.request
from collections.abc import Callable
from datetime import date, datetime, timedelta
from typing import Any

import certifi

PRICE_SOURCE = "csindex"
VALUATION_SOURCE = "csindex"
DEFAULT_BASE = "https://www.csindex.com.cn"
USER_AGENT = "scheduled-tasks-csindex/1.0"


def to_csindex_code(index_code: str) -> str:
    """``399989.SZ`` / ``399989`` → ``399989``。"""
    raw = index_code.strip().upper()
    if "." in raw:
        left, _suffix = raw.split(".", 1)
        raw = left
    if len(raw) != 6 or not raw.isdigit():
        raise ValueError(f"invalid index_code for csindex: {index_code}")
    return raw


def parse_trade_date(value: Any) -> date:
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    if isinstance(value, datetime):
        return value.date()
    text = str(value).strip()
    if len(text) == 8 and text.isdigit():
        return date(int(text[:4]), int(text[4:6]), int(text[6:8]))
    return date.fromisoformat(text[:10])


def _ssl_context() -> ssl.SSLContext:
    return ssl.create_default_context(cafile=certifi.where())


def _http_get_json(url: str, *, timeout: float = 60.0) -> dict[str, Any]:
    req = urllib.request.Request(
        url,
        headers={
            "Accept": "application/json",
            "User-Agent": USER_AGENT,
            "Referer": "https://www.csindex.com.cn/",
        },
        method="GET",
    )
    with urllib.request.urlopen(req, timeout=timeout, context=_ssl_context()) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _num(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _int(value: Any) -> int | None:
    number = _num(value)
    # 1.5 这样的值不是名次，不当成 1
    if number is None or not number.is_integer():
        return None
    return int(number)


def fetch_index_daily_bars(
    index_code: str,
    *,
    start: date,
    end: date,
    http_get_json: Callable[[str], dict[str, Any]] | None = None,
    base_url: str = DEFAULT_BASE,
) -> list[dict[str, Any]]:
    """拉取中证指数日 OHLC；``index_code`` 可为 ``399989.SZ``。"""
    if end < start:
        return []
    code = to_csindex_code(index_code)
    getter = http_get_json or _http_get_json
    # 官网要求 YYYYMMDD；传 ISO 日期会返回空 data（仍 code=200）
    query = urllib.parse.urlencode(
        {
            "indexCode": code,
            "startDate": start.strftime("%Y%m%d"),
            "endDate": end.strftime("%Y%m%d"),
        }
    )
    url = f"{base_url.rstrip('/')}/csindex-home/perf/index-perf?{query}"
    payload = getter(url)
    # 错误码异常或 success=false 任一即失败（缺 success 字段时仅看 code）
    if str(payload.get("code")) not in {"200", "0"} or payload.get("success") is False:
        raise RuntimeError(f"csindex index-perf failed: {payload.get('msg') or payload}")

    rows: list[dict[str, Any]] = []
    for item in payload.get("data") or []:
        if not isinstance(item, dict):
            continue
        close = _num(item.get("close"))
        if close is None or close <= 0:
            continue
        td = parse_trade_date(item.get("tradeDate"))
        rows.append(
            {
                "index_code": index_code.strip().upper()
                if "." in index_code
                else f"{code}.SZ",
                "trade_date": td,
                "open": _num(item.get("open")),
                "high": _num(item.get("high")),
                "low": _num(item.get("low")),
                "close": close,
                # CSI 字段名 peg，量级为 PE
                "current_pe_ttm": _num(item.get("peg")),
                "price_source": PRICE_SOURCE,
            }
        )
    rows.sort(key=lambda r: r["trade_date"])
    return rows


def fetch_index_window(
    index_code: str,
    *,
    lookback_days: int = 45,
    end: date | None = None,
    http_get_json: Callable[[str], dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    end = end or date.today()
    start = end - timedelta(days=max(lookback_days, 1))
    return fetch_index_daily_bars(
        index_code, start=start, end=end, http_get_json=http_get_json
    )


TOP10_PATH = "/csindex-home/index/weight/top10new/{code}"


def parse_csindex_top10(
    payload: dict[str, Any],
    index_code: str,
) -> dict[str, Any] | None:
    """从十大权重的回包里取出 ``{"as_of_date", "rows"}``。

    ``rows`` 每项是 ``holding_rank``、``security_code``、``security_name``、``weight_pct``
    （公布的权重，两位小数）、``precise_weight``（未取整的权重）、``industry_name``。
    缺数据日或一条权重都没有时返回 ``None``（官网没有这只指数的数据）。
    数据日不是 ISO 的写法时抛 ``ValueError``：不让它带着别的样子进库。
    """
    data = payload.get("data")
    if not isinstance(data, dict):
        return None
    raw_date = str(data.get("updateDate") or "").strip()[:10]
    if not raw_date:
        return None
    try:
        as_of_date = date.fromisoformat(raw_date).isoformat()
    except ValueError as error:
        raise ValueError(f"csindex top10: bad updateDate {raw_date!r}") from error

    weight_list = data.get("weightList")
    if not isinstance(weight_list, list):
        return None
    rows: list[dict[str, Any]] = []
    for item in weight_list:
        if not isinstance(item, dict):
            continue
        rank = _int(item.get("rowNum"))
        security_code = str(item.get("securityCode") or "").strip()
        security_name = str(item.get("securityName") or "").strip()
        weight = _num(item.get("weight"))
        if rank is None or not security_code or not security_name or weight is None:
            continue
        rows.append(
            {
                "holding_rank": rank,
                "security_code": security_code,
                "security_name": security_name,
                "weight_pct": weight,
                "precise_weight": _num(item.get("preciseWeight")),
                "industry_name": str(item.get("cics2ndName") or "").strip(),
            }
        )
    if not rows:
        return None
    return {"index_code": index_code.strip().upper(), "as_of_date": as_of_date, "rows": rows}


def fetch_index_top10(
    index_code: str,
    *,
    http_get_json: Callable[[str], dict[str, Any]] | None = None,
    base_url: str = DEFAULT_BASE,
) -> dict[str, Any] | None:
    """拉取一只指数的前十大权重（官网只给最新一期）。

    ``index_code`` 用带后缀的写法，如 ``000905.SH``。
    """
    code = to_csindex_code(index_code)
    getter = http_get_json or _http_get_json
    payload = getter(f"{base_url.rstrip('/')}{TOP10_PATH.format(code=code)}")
    if not isinstance(payload, dict):
        raise RuntimeError("csindex top10 returned a non-object response")
    # 错误码异常或 success=false 任一即失败（缺 success 字段时仅看 code）。
    # 报错信息会写进 sync_runs，所以截短，不把整个回包带进去
    if str(payload.get("code")) not in {"200", "0"} or payload.get("success") is False:
        raise RuntimeError(f"csindex top10 failed: {str(payload.get('msg') or payload)[:200]}")
    return parse_csindex_top10(payload, index_code)
