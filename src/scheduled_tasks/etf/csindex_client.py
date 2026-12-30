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
import math
import ssl
import urllib.parse
import urllib.request
from collections.abc import Callable
from datetime import date, datetime, timedelta
from typing import Any

import certifi

from scheduled_tasks.http_retry import (
    DEFAULT_RETRY_ATTEMPTS,
    DEFAULT_RETRY_BASE_DELAY_SEC,
    retry_transient_http,
)

PRICE_SOURCE = "csindex"
VALUATION_SOURCE = "csindex"
DEFAULT_BASE = "https://www.csindex.com.cn"
USER_AGENT = "scheduled-tasks-csindex/1.0"
# 单次 socket 阻塞 15s、单只墙钟预算 45s；配合前十大持仓 15 分钟任务软截止，远低于 20 分钟硬上限
REQUEST_TIMEOUT_SEC = 15.0
REQUEST_TOTAL_BUDGET_SEC = 45.0
RETRY_ATTEMPTS = DEFAULT_RETRY_ATTEMPTS
RETRY_BASE_DELAY_SEC = DEFAULT_RETRY_BASE_DELAY_SEC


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


def _http_get_json(
    url: str,
    *,
    timeout: float = REQUEST_TIMEOUT_SEC,
    attempts: int = RETRY_ATTEMPTS,
    max_total_sec: float = REQUEST_TOTAL_BUDGET_SEC,
) -> dict[str, Any]:
    def _do() -> dict[str, Any]:
        req = urllib.request.Request(
            url,
            headers={
                "Accept": "application/json",
                "User-Agent": USER_AGENT,
                "Referer": "https://www.csindex.com.cn/",
                # 每次重试重新建连，避开长连接复用导致粘滞到旧缓存或半关闭节点
                "Connection": "close",
            },
            method="GET",
        )
        with urllib.request.urlopen(req, timeout=timeout, context=_ssl_context()) as resp:
            return json.loads(resp.read().decode("utf-8"))

    return retry_transient_http(
        _do,
        attempts=attempts,
        base_delay_sec=RETRY_BASE_DELAY_SEC,
        max_total_sec=max_total_sec,
    )


def _num(value: Any) -> float | None:
    if value is None or value == "" or isinstance(value, bool):
        return None
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(parsed):
        return None
    return parsed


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
    retry_attempts: int | None = None,
) -> list[dict[str, Any]]:
    """拉取中证指数日 OHLC；``index_code`` 可为 ``399989.SZ``。"""
    if end < start:
        return []
    code = to_csindex_code(index_code)
    if http_get_json is not None:
        getter = http_get_json
    elif retry_attempts is not None:
        getter = lambda u: _http_get_json(u, attempts=retry_attempts)  # noqa: E731
    else:
        getter = _http_get_json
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


def _read_number(value: Any, label: str) -> float | None:
    """缺省返回 ``None``。布尔值、带单位的文字这类写不成数的值抛 ``ValueError``，不当成缺省。"""
    if value is None or value == "":
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        raise ValueError(f"csindex top10: bad {label} {value!r}")
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            return float(text)
        except ValueError as error:
            raise ValueError(f"csindex top10: bad {label} {value!r}") from error
    return float(value)


def _snapshot_date(value: Any, label: str) -> str:
    """完整校验后再收成 ``YYYY-MM-DD``。不先截前十个字符，避免把非法尾巴当成合法日期。"""
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    text = str(value).strip()
    if len(text) == 8 and text.isdigit():
        try:
            parsed = date(int(text[:4]), int(text[4:6]), int(text[6:8]))
        except ValueError as error:
            raise ValueError(f"csindex top10: bad {label} {text!r}") from error
        return parsed.isoformat()
    try:
        return date.fromisoformat(text).isoformat()
    except ValueError:
        pass
    try:
        return datetime.fromisoformat(text).date().isoformat()
    except ValueError as error:
        raise ValueError(f"csindex top10: bad {label} {text!r}") from error


def _text_field(value: Any, label: str) -> str:
    """文本字段。缺省是空字符串。对象、布尔值、数组报错，不转成字面量。"""
    if value is None or value == "":
        return ""
    if not isinstance(value, str):
        raise ValueError(f"csindex top10: bad {label} {value!r}")
    return value.strip()


def _csindex_row(item: dict[str, Any], expected: str, as_of_date: str) -> dict[str, Any] | None:
    """一条能用的持仓。缺字段就跳过；写坏的数字、串了指数、明细日期对不上则报错。"""
    rank_number = _read_number(item.get("rowNum"), "rowNum")
    weight = _read_number(item.get("weight"), "weight")
    precise = _read_number(item.get("preciseWeight"), "preciseWeight")
    security_code = _text_field(item.get("securityCode"), "securityCode")
    security_name = _text_field(item.get("securityName"), "securityName")
    if rank_number is None or weight is None or not security_code or not security_name:
        return None
    if not rank_number.is_integer():
        raise ValueError(f"csindex top10: bad rowNum {item.get('rowNum')!r}")
    bare = str(item.get("indexCode") or "").strip().upper().split(".", 1)[0]
    if bare != expected:
        raise ValueError(
            f"csindex top10: indexCode {item.get('indexCode')!r} does not match {expected}"
        )
    row_day = _snapshot_date(item.get("tradeDate"), "tradeDate")
    if row_day != as_of_date:
        raise ValueError(
            f"csindex top10: tradeDate {row_day} does not match updateDate {as_of_date}"
        )
    return {
        "holding_rank": int(rank_number),
        "security_code": security_code,
        "security_name": security_name,
        "weight_pct": weight,
        "precise_weight": precise,
        "industry_name": _text_field(item.get("cics2ndName"), "cics2ndName"),
    }


def parse_csindex_top10(
    payload: dict[str, Any],
    index_code: str,
) -> dict[str, Any] | None:
    """从十大权重的回包里取出 ``{"as_of_date", "rows"}``。

    ``rows`` 每项是 ``holding_rank``、``security_code``、``security_name``、``weight_pct``
    （公布的权重，两位小数）、``precise_weight``（未取整的权重）、``industry_name``。
    缺数据日或一条权重都没有时返回 ``None``（官网没有这只指数的数据）。
    数据日不是支持的写法、回包不是这只指数、或明细日期和数据日不是同一天时抛 ``ValueError``。
    """
    data = payload.get("data")
    if not isinstance(data, dict):
        return None
    raw_date = data.get("updateDate")
    if raw_date is None or str(raw_date).strip() == "":
        return None
    as_of_date = _snapshot_date(raw_date, "updateDate")
    weight_list = data.get("weightList")
    if not isinstance(weight_list, list):
        return None
    expected = to_csindex_code(index_code)
    rows = [
        row
        for item in weight_list
        if isinstance(item, dict)
        and (row := _csindex_row(item, expected, as_of_date)) is not None
    ]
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
