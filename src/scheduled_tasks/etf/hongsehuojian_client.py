"""红色火箭（hongsehuojian.com）行情 client — 直调 fundex-quote JSON API。

非官方接口，可能改版；本模块供 fill/validate job 使用，不爬页面。
"""

from __future__ import annotations

import http.client
import json
import math
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from datetime import date, datetime, timedelta
from typing import Any, TypeVar

import certifi

from scheduled_tasks.market.ashare_trading_day import shanghai_today

T = TypeVar("T")

DEFAULT_BASE_URL = "https://www.hongsehuojian.com"
DEFAULT_HISTORY_START = date(2004, 1, 1)
PRICE_SOURCE = "hongsehuojian"
VALUATION_SOURCE = "hongsehuojian"

# 红色火箭 /fundex-quote/index/valuation 的 timeInterval
VALUATION_INTERVAL_MAX = "max"  # 上市以来全量
VALUATION_INTERVAL_RECENT = "last_10_years"  # 增量默认窗口
VALUATION_INTERVAL_5Y = "last_5_years"
VALUATION_INTERVAL_10Y = "last_10_years"

# kline adjust: 0 不复权 / 1 前复权
ADJUST_NONE = "0"
ADJUST_QFQ = "1"
TRUNCATED_ROW_KEY = "_truncated"

DEFAULT_PAGE_COUNT = 2000
DEFAULT_PAGE_DELAY_SEC = 0.3
DEFAULT_HTTP_TIMEOUT_SEC = 15.0
USER_AGENT = "scheduled-tasks-hongsehuojian/1.0"


class HongsehuojianUpstreamError(RuntimeError):
    """红色火箭上游网络、HTTP 或接口响应异常（非程序崩溃，可按常规拉取失败走末档告警闸门）。"""


class HongsehuojianTruncationError(HongsehuojianUpstreamError):
    """红色火箭返回缺日或复权列不完整（疑似静默截断）。"""


def to_security_code(code: str, *, kind: str) -> str:
    """库内代码 → 红色火箭 securityCode。

    kind: ``etf``（六位数字）或 ``index``（``*.SH|SZ|CSI|HI|NASDAQ|OTH``）。
    """
    raw = code.strip().upper()
    if kind == "etf":
        if len(raw) != 6 or not raw.isdigit():
            raise ValueError(f"invalid etf_code: {code}")
        if raw.startswith("5"):
            return f"{raw}.SH"
        if raw.startswith("1"):
            return f"{raw}.SZ"
        raise ValueError(f"unsupported etf exchange prefix: {code}")
    if kind == "index":
        if raw.count(".") != 1:
            raise ValueError(f"invalid index_code: {code}")
        left, suffix = raw.split(".", 1)
        if not left or len(left) > 12 or suffix not in {"SH", "SZ", "CSI", "HI", "NASDAQ", "OTH"}:
            raise ValueError(f"invalid index_code: {code}")
        # 境内/中证数字码；跨境 H 前缀 CSI；港股 HI；美股 NASDAQ/OTH
        if left.isdigit():
            if len(left) != 6:
                raise ValueError(f"invalid index_code: {code}")
        elif not left.isalnum():
            raise ValueError(f"invalid index_code: {code}")
        return f"{left}.{suffix}"
    raise ValueError(f"unsupported kind: {kind}")


def parse_trade_date(value: Any) -> date:
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    if isinstance(value, datetime):
        return value.date()
    text = str(value).strip()
    if len(text) == 8 and text.isdigit():
        return date(int(text[:4]), int(text[4:6]), int(text[6:8]))
    return date.fromisoformat(text[:10])


def retry_call(
    fn: Callable[[], T],
    *,
    attempts: int = 3,
    base_delay_sec: float = 1.0,
) -> T:
    last_error: BaseException | None = None
    for i in range(attempts):
        try:
            return fn()
        except Exception as error:  # noqa: BLE001
            last_error = error
            if i + 1 >= attempts:
                break
            time.sleep(base_delay_sec * (i + 1))
    assert last_error is not None
    raise last_error


def _ssl_context() -> ssl.SSLContext:
    return ssl.create_default_context(cafile=certifi.where())


def _http_get_json(url: str, *, timeout: float = DEFAULT_HTTP_TIMEOUT_SEC) -> dict[str, Any]:
    req = urllib.request.Request(
        url,
        headers={"Accept": "application/json", "User-Agent": USER_AGENT},
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=_ssl_context()) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise HongsehuojianUpstreamError(f"hongsehuojian HTTP {exc.code}: {body}") from exc
    except ssl.SSLCertVerificationError as exc:
        raise RuntimeError(f"hongsehuojian SSL error: {exc}") from exc
    except urllib.error.URLError as exc:
        if isinstance(exc.reason, ssl.SSLCertVerificationError):
            raise RuntimeError(f"hongsehuojian SSL error: {exc}") from exc
        raise HongsehuojianUpstreamError(f"hongsehuojian network error: {exc}") from exc
    except (TimeoutError, ConnectionError, ssl.SSLError, http.client.HTTPException) as exc:
        raise HongsehuojianUpstreamError(f"hongsehuojian network error: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise HongsehuojianUpstreamError(f"hongsehuojian invalid JSON: {exc}") from exc
    if not isinstance(payload, dict):
        raise HongsehuojianUpstreamError("hongsehuojian response is not a JSON object")
    return payload


def _api_get(
    path: str,
    params: dict[str, Any],
    *,
    base_url: str = DEFAULT_BASE_URL,
) -> dict[str, Any]:
    query = urllib.parse.urlencode({k: v for k, v in params.items() if v is not None})
    url = f"{base_url.rstrip('/')}{path}?{query}"
    payload = retry_call(lambda: _http_get_json(url))
    code = str(payload.get("code", ""))
    if code and code != "200":
        raise HongsehuojianUpstreamError(
            f"hongsehuojian API error code={code} msg={payload.get('msg')}"
        )
    data = payload.get("data")
    if data is None:
        raise HongsehuojianUpstreamError(f"hongsehuojian empty data for {path}")
    if not isinstance(data, dict):
        raise HongsehuojianUpstreamError(
            f"hongsehuojian unexpected data type for {path}: {type(data)}"
        )
    return data


def parse_kline_items(data: dict[str, Any]) -> list[dict[str, Any]]:
    """解析 ``columns`` + 分号分隔 ``items`` 字符串为行 dict。"""
    columns_raw = data.get("columns")
    items_raw = data.get("items")
    if not isinstance(columns_raw, str) or not columns_raw:
        return []
    columns = columns_raw.split(",")
    if items_raw is None or items_raw == "":
        return []
    if not isinstance(items_raw, str):
        raise RuntimeError(f"unexpected kline items type: {type(items_raw)}")
    rows: list[dict[str, Any]] = []
    for line in items_raw.split(";"):
        if not line:
            continue
        parts = line.split(",")
        if len(parts) < len(columns):
            row: dict[str, Any] = {
                col: (parts[i] if i < len(parts) else "") for i, col in enumerate(columns)
            }
            if not row.get("tradeDate"):
                continue
            row[TRUNCATED_ROW_KEY] = True
            rows.append(row)
            continue
        rows.append(dict(zip(columns, parts[: len(columns)], strict=False)))
    return rows


def fetch_kline_page(
    security_code: str,
    *,
    period: str = "day",
    begin: date,
    count: int = DEFAULT_PAGE_COUNT,
    adjust: str = ADJUST_NONE,
    base_url: str = DEFAULT_BASE_URL,
) -> list[dict[str, Any]]:
    """拉取以 begin 为终点、向前 |count| 根 K 线的一页。"""
    if count >= 0:
        raise ValueError("count must be negative (API convention: -N means last N bars)")
    data = _api_get(
        "/fundex-quote/line/kline",
        {
            "securityCode": security_code,
            "period": period,
            "count": count,
            "begin": begin.strftime("%Y%m%d"),
            "adjust": adjust,
        },
        base_url=base_url,
    )
    return parse_kline_items(data)


def fetch_kline_history(
    security_code: str,
    *,
    period: str = "day",
    adjust: str = ADJUST_NONE,
    end: date | None = None,
    page_count: int = DEFAULT_PAGE_COUNT,
    max_pages: int = 20,
    max_bars: int | None = None,
    base_url: str = DEFAULT_BASE_URL,
) -> list[dict[str, Any]]:
    """分页拉日 K，按 tradeDate 升序去重。

    ``max_bars`` 若给定：只拉一页最近 N 根（增量快路径），不翻页。
    """
    end_date = end or shanghai_today()
    if max_bars is not None:
        if max_bars <= 0:
            raise ValueError("max_bars must be positive")
        page = fetch_kline_page(
            security_code,
            period=period,
            begin=end_date,
            count=-max_bars,
            adjust=adjust,
            base_url=base_url,
        )
        by_date = {parse_trade_date(r["tradeDate"]): r for r in page}
        return [by_date[d] for d in sorted(by_date)]

    by_date: dict[date, dict[str, Any]] = {}
    cursor = end_date
    abs_count = abs(page_count)
    for page_idx in range(max_pages):
        if page_idx > 0 and DEFAULT_PAGE_DELAY_SEC > 0:
            time.sleep(DEFAULT_PAGE_DELAY_SEC)
        page = fetch_kline_page(
            security_code,
            period=period,
            begin=cursor,
            count=-abs_count,
            adjust=adjust,
            base_url=base_url,
        )
        if not page:
            if page_idx == 0:
                break
            raise HongsehuojianTruncationError(
                f"{security_code} adjust={adjust}: empty continuation page at {cursor}; "
                "possible hongsehuojian truncation"
            )
        for row in page:
            td = parse_trade_date(row["tradeDate"])
            by_date[td] = row
        earliest = min(parse_trade_date(r["tradeDate"]) for r in page)
        if len(page) < abs_count:
            # 遇到非空短页时，用 earliest - 1d 轻量探针确认是否真到上市首日；
            # 若更早仍有数据，说明本页被服务端静默截断，直接抛截断异常。
            probe_end = earliest - timedelta(days=1)
            if DEFAULT_PAGE_DELAY_SEC > 0:
                time.sleep(DEFAULT_PAGE_DELAY_SEC)
            probe = fetch_kline_page(
                security_code,
                period=period,
                begin=probe_end,
                count=-5,
                adjust=adjust,
                base_url=base_url,
            )
            if probe:
                raise HongsehuojianTruncationError(
                    f"{security_code} adjust={adjust}: short page ({len(page)}<{abs_count}) "
                    f"at {earliest}, but earlier bars exist (probe={len(probe)}); "
                    "possible hongsehuojian truncation"
                )
            break
        # 下一页：以最早日为终点再向前翻（API 会含该日，调用方去重）
        if earliest >= cursor:
            break
        cursor = earliest
    return [by_date[d] for d in sorted(by_date)]


def _num(value: Any) -> float | None:
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        raise ValueError(f"invalid boolean numeric value: {value!r}")
    parsed = float(value)
    if not math.isfinite(parsed):
        raise ValueError(f"non-finite numeric value: {value!r}")
    return parsed


def build_etf_daily_rows(
    etf_code: str,
    raw_rows: list[dict[str, Any]],
    qfq_rows: list[dict[str, Any]],
    *,
    price_source: str = PRICE_SOURCE,
) -> list[dict[str, Any]]:
    """合并不复权与前复权日 K → etf_daily 行（volume 已为手）。"""
    for label, source_rows in (("raw", raw_rows), ("qfq", qfq_rows)):
        for item in source_rows:
            if item.get(TRUNCATED_ROW_KEY):
                raise HongsehuojianTruncationError(
                    f"{etf_code} {item.get('tradeDate')}: truncated {label} kline row"
                )
    qfq_by = {parse_trade_date(r["tradeDate"]): r for r in qfq_rows}
    out: list[dict[str, Any]] = []
    for raw in raw_rows:
        td = parse_trade_date(raw["tradeDate"])
        qfq = qfq_by.get(td, {})
        close = _num(raw.get("close"))
        if close is None or close <= 0:
            continue
        out.append(
            {
                "etf_code": etf_code,
                "trade_date": td,
                "open": _num(raw.get("open")),
                "high": _num(raw.get("high")),
                "low": _num(raw.get("low")),
                "close": close,
                "volume": _num(raw.get("volume")),
                "open_qfq": _num(qfq.get("open")),
                "high_qfq": _num(qfq.get("high")),
                "low_qfq": _num(qfq.get("low")),
                "close_qfq": _num(qfq.get("close")),
                "price_source": price_source,
            }
        )
    return out


def is_flat_zero_volume_bar(row: dict[str, Any]) -> bool:
    """识别异常平盘零成交量行（OHLC 全相等且成交量为 0）。"""
    volume = row.get("volume")
    if volume is not None and volume != 0:
        return False
    open_ = row.get("open")
    high = row.get("high")
    low = row.get("low")
    close = row.get("close")
    if open_ is None or high is None or low is None or close is None:
        return False
    return open_ == high == low == close


def build_adj_only(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """从日 K 行提取仅前复权列（adj_check 用）；与主写口径一致，四列 qfq 缺一即报错。"""
    out: list[dict[str, Any]] = []
    for r in rows:
        for col in ("open_qfq", "high_qfq", "low_qfq", "close_qfq"):
            if r.get(col) is None:
                raise HongsehuojianTruncationError(
                    f"{r.get('etf_code')} {r.get('trade_date')}: missing {col} in adj_only row"
                )
        out.append(
            {
                "etf_code": r["etf_code"],
                "trade_date": r["trade_date"],
                "open_qfq": r["open_qfq"],
                "high_qfq": r["high_qfq"],
                "low_qfq": r["low_qfq"],
                "close_qfq": r["close_qfq"],
            }
        )
    return out


def fetch_etf_daily_bundle(
    etf_code: str,
    *,
    end: date | None = None,
    max_bars: int | None = None,
    base_url: str = DEFAULT_BASE_URL,
    require_qfq_complete: bool = False,
) -> list[dict[str, Any]]:
    """拉取 ETF 不复权 + 前复权日 K 并合并（串行拉取，避免对端 TLS 断连）。

    ``require_qfq_complete=True`` 时，要求不复权与前复权日期集合完全对齐且全部 OHLC/qfq 非空；
    仅对截断类异常做有限次整组重试，不套娃放大底层网络超时。
    """
    security = to_security_code(etf_code, kind="etf")

    def _fetch_aligned() -> list[dict[str, Any]]:
        raw = fetch_kline_history(
            security, adjust=ADJUST_NONE, end=end, max_bars=max_bars, base_url=base_url
        )
        if DEFAULT_PAGE_DELAY_SEC > 0:
            time.sleep(DEFAULT_PAGE_DELAY_SEC)
        qfq = fetch_kline_history(
            security, adjust=ADJUST_QFQ, end=end, max_bars=max_bars, base_url=base_url
        )
        merged = build_etf_daily_rows(etf_code, raw, qfq)
        if require_qfq_complete:
            raw_dates = {
                parse_trade_date(r["tradeDate"])
                for r in raw
                if (_num(r.get("close")) or 0) > 0
            }
            # 前复权价在长期分红后理论上可为 0 或负，仅按是否非空判齐
            qfq_dates = {
                parse_trade_date(r["tradeDate"])
                for r in qfq
                if _num(r.get("close")) is not None
            }
            if raw_dates != qfq_dates:
                raise HongsehuojianTruncationError(
                    f"{etf_code}: hongsehuojian raw/qfq dates mismatch "
                    f"(raw={len(raw_dates)}, qfq={len(qfq_dates)}); possible truncation"
                )
            for row in merged:
                for col in (
                    "open",
                    "high",
                    "low",
                    "close",
                    "open_qfq",
                    "high_qfq",
                    "low_qfq",
                    "close_qfq",
                ):
                    if row.get(col) is None:
                        raise HongsehuojianTruncationError(
                            f"{etf_code} {row['trade_date']}: incomplete bar (missing {col})"
                        )
        return merged

    if not require_qfq_complete:
        return _fetch_aligned()

    last_error: HongsehuojianTruncationError | None = None
    for attempt in range(2):
        try:
            return _fetch_aligned()
        except HongsehuojianTruncationError as err:
            last_error = err
            if attempt + 1 >= 2:
                break
            time.sleep(1.5 * (attempt + 1))
    assert last_error is not None
    raise last_error


def fetch_anchor_close_qfq(
    etf_code: str,
    anchor: date,
    *,
    base_url: str = DEFAULT_BASE_URL,
) -> float | None:
    """查单个锚点交易日在红色火箭的前复权收盘价（adj_check 用）。"""
    security = to_security_code(etf_code, kind="etf")
    page = fetch_kline_page(
        security,
        begin=anchor,
        count=-5,
        adjust=ADJUST_QFQ,
        base_url=base_url,
    )
    for row in page:
        if parse_trade_date(row["tradeDate"]) == anchor:
            if row.get(TRUNCATED_ROW_KEY):
                raise HongsehuojianTruncationError(
                    f"{etf_code} {anchor}: truncated qfq anchor row"
                )
            return _num(row.get("close"))
    return None


def fetch_index_daily_prices(
    index_code: str,
    *,
    end: date | None = None,
    max_bars: int | None = None,
    base_url: str = DEFAULT_BASE_URL,
) -> list[dict[str, Any]]:
    """拉取指数日收盘，映射为 index_daily_metrics 行片段。"""
    security = to_security_code(index_code, kind="index")
    rows = fetch_kline_history(
        security, adjust=ADJUST_NONE, end=end, max_bars=max_bars, base_url=base_url
    )
    out: list[dict[str, Any]] = []
    for row in rows:
        if row.get(TRUNCATED_ROW_KEY):
            raise HongsehuojianTruncationError(
                f"{index_code} {row.get('tradeDate')}: truncated index kline row"
            )
        close = _num(row.get("close"))
        if close is None or close <= 0:
            continue
        out.append(
            {
                "index_code": index_code,
                "trade_date": parse_trade_date(row["tradeDate"]),
                "close": close,
                "pe_ttm": None,
                "pb": None,
                "price_source": PRICE_SOURCE,
                "valuation_source": None,
            }
        )
    return out


def _mean_positive_valuations(items: list[Any]) -> float | None:
    vals: list[float] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        value = _num(item.get("valuationValue"))
        if value is not None and value > 0:
            vals.append(value)
    if not vals:
        return None
    return sum(vals) / len(vals)


def _fetch_valuation_window(
    security_code: str,
    valuation_type: str,
    time_interval: str,
    *,
    base_url: str,
) -> dict[str, Any]:
    metric = valuation_type.strip().upper()
    if metric not in {"PE", "PB"}:
        raise ValueError(f"unsupported valuation_type: {valuation_type}")
    data = _api_get(
        "/fundex-quote/index/valuation",
        {
            "securityCode": security_code,
            "valuationType": metric,
            "timeInterval": time_interval,
        },
        base_url=base_url,
    )
    items = data.get("items") or []
    if not isinstance(items, list):
        raise RuntimeError("valuation items must be a list")
    return data


def _fetch_pe_window(
    security_code: str,
    time_interval: str,
    *,
    base_url: str,
) -> dict[str, Any]:
    return _fetch_valuation_window(security_code, "PE", time_interval, base_url=base_url)


def fetch_index_valuation_history(
    index_code: str,
    valuation_type: str,
    *,
    time_interval: str = VALUATION_INTERVAL_RECENT,
    base_url: str = DEFAULT_BASE_URL,
) -> list[dict[str, Any]]:
    """拉取指数 PE 或 PB 日序列，映射为 index_daily_metrics 行片段。

    ``time_interval`` 传给红色火箭 ``timeInterval``：``max``=全量，
    ``last_10_years`` / ``last_5_years`` 为滚动窗口。
    """
    metric = valuation_type.strip().upper()
    field = "pe_ttm" if metric == "PE" else "pb"
    if metric not in {"PE", "PB"}:
        raise ValueError(f"unsupported valuation_type: {valuation_type}")
    security = to_security_code(index_code, kind="index")
    data = _fetch_valuation_window(security, metric, time_interval, base_url=base_url)
    out: list[dict[str, Any]] = []
    for item in data.get("items") or []:
        if not isinstance(item, dict):
            continue
        value = _num(item.get("valuationValue"))
        if value is None or value <= 0:
            continue
        row: dict[str, Any] = {
            "index_code": index_code,
            "trade_date": parse_trade_date(item["tradeDate"]),
            "close": None,
            "pe_ttm": None,
            "pb": None,
            "price_source": None,
            "valuation_source": "hongsehuojian",
        }
        row[field] = value
        out.append(row)
    return out


def merge_index_metric_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """按 (index_code, trade_date) 合并 close/PE/PB 片段行。"""
    merged: dict[tuple[str, date], dict[str, Any]] = {}
    for row in rows:
        key = (str(row["index_code"]), row["trade_date"])
        target = merged.setdefault(
            key,
            {
                "index_code": row["index_code"],
                "trade_date": row["trade_date"],
                "close": None,
                "pe_ttm": None,
                "pb": None,
                "price_source": None,
                "valuation_source": None,
            },
        )
        for field_name in ("close", "pe_ttm", "pb", "price_source", "valuation_source"):
            value = row.get(field_name)
            if value is not None:
                target[field_name] = value
    return [merged[key] for key in sorted(merged.keys(), key=lambda item: (item[0], item[1]))]


def fetch_index_daily_metrics_bundle(
    index_code: str,
    *,
    time_interval: str = VALUATION_INTERVAL_RECENT,
    include_prices: bool = True,
    max_price_bars: int | None = None,
    end: date | None = None,
    base_url: str = DEFAULT_BASE_URL,
) -> list[dict[str, Any]]:
    """并行拉取 PE/PB（及可选收盘）历史并合并为日指标行。"""
    from concurrent.futures import ThreadPoolExecutor

    with ThreadPoolExecutor(max_workers=3) as pool:
        fut_pe = pool.submit(
            fetch_index_valuation_history,
            index_code,
            "PE",
            time_interval=time_interval,
            base_url=base_url,
        )
        fut_pb = pool.submit(
            fetch_index_valuation_history,
            index_code,
            "PB",
            time_interval=time_interval,
            base_url=base_url,
        )
        fut_px = (
            pool.submit(
                fetch_index_daily_prices,
                index_code,
                end=end,
                max_bars=max_price_bars,
                base_url=base_url,
            )
            if include_prices
            else None
        )
        pe_rows = fut_pe.result()
        pb_rows = fut_pb.result()
        price_rows = fut_px.result() if fut_px is not None else []
    return merge_index_metric_rows([*pe_rows, *pb_rows, *price_rows])


def _latest_valid_valuation_point(items: Any) -> tuple[date, float] | None:
    """从估值日序列中取出日期最新且 valuationValue > 0 的 (trade_date, pe)。"""
    if not isinstance(items, list):
        return None
    latest: tuple[date, float] | None = None
    for item in items:
        if not isinstance(item, dict):
            continue
        raw_date = item.get("tradeDate")
        value = _num(item.get("valuationValue"))
        if not raw_date or value is None or value <= 0:
            continue
        td = parse_trade_date(raw_date)
        if latest is None or td > latest[0]:
            latest = (td, value)
    return latest


def fetch_index_pe_snapshot(
    index_code: str,
    *,
    base_url: str = DEFAULT_BASE_URL,
) -> dict[str, Any]:
    """拉取指数 PE 快照：当日 + 近 5 年均值 + 近 10 年均值。

    对应表 ``index_valuation``（不落日估值序列）。5y/10y 两路并行。
    trade_date 与 current_pe_ttm 强制绑定到同一条有效正数记录，避免日期与 PE 错配。
    """
    from concurrent.futures import ThreadPoolExecutor

    security = to_security_code(index_code, kind="index")
    with ThreadPoolExecutor(max_workers=2) as pool:
        fut_5y = pool.submit(_fetch_pe_window, security, VALUATION_INTERVAL_5Y, base_url=base_url)
        fut_10y = pool.submit(_fetch_pe_window, security, VALUATION_INTERVAL_10Y, base_url=base_url)
        pe_5y = fut_5y.result()
        pe_10y = fut_10y.result()

    items_5y = pe_5y.get("items") or []
    items_10y = pe_10y.get("items") or []
    point_5y = _latest_valid_valuation_point(items_5y)
    point_10y = _latest_valid_valuation_point(items_10y)
    candidates = [p for p in (point_5y, point_10y) if p is not None]
    if not candidates:
        raise RuntimeError(f"missing valid dated PE record for {index_code}")
    trade_date, current = max(candidates, key=lambda p: p[0])

    avg_5y = _mean_positive_valuations(items_5y if isinstance(items_5y, list) else [])
    avg_10y = _mean_positive_valuations(items_10y if isinstance(items_10y, list) else [])
    if avg_5y is None and avg_10y is None:
        raise RuntimeError(f"missing valuation history averages for {index_code}")
    return {
        "tracking_index_code": index_code,
        "trade_date": trade_date,
        "current_pe_ttm": current,
        "pe_ttm_avg_5y": avg_5y,
        "pe_ttm_avg_10y": avg_10y,
    }


# 红色火箭 industryLevel 参数 → 本库 sw_level
_INDUSTRY_LEVEL_PARAM_TO_SW = {
    2: "sw1",
    3: "sw2",
    4: "sw3",
}


def fetch_index_industry_weights(
    index_code: str,
    *,
    base_url: str = DEFAULT_BASE_URL,
) -> list[dict[str, Any]]:
    """拉取指数「最新」行业权重（sw1/sw2/sw3），写入 ``index_industry_weights``。"""
    from concurrent.futures import ThreadPoolExecutor

    security = to_security_code(index_code, kind="index")

    def _one(level_param: int) -> tuple[str, dict[str, Any]]:
        data = _api_get(
            "/fundex-quote/security/component/industryDistribution",
            {"securityCode": security, "industryLevel": level_param},
            base_url=base_url,
        )
        return _INDUSTRY_LEVEL_PARAM_TO_SW[level_param], data

    with ThreadPoolExecutor(max_workers=3) as pool:
        futs = [pool.submit(_one, p) for p in _INDUSTRY_LEVEL_PARAM_TO_SW]
        payloads = [f.result() for f in futs]

    rows: list[dict[str, Any]] = []
    for sw_level, data in payloads:
        result_map = data.get("resultMap") or {}
        if not isinstance(result_map, dict):
            raise RuntimeError(f"industryDistribution resultMap invalid for {index_code}")
        latest_items = result_map.get("最新")
        if not latest_items:
            # 无「最新」时退回 latestDate 对应 report
            latest_date_raw = data.get("latestDate")
            latest_items = []
            if latest_date_raw:
                for bucket in result_map.values():
                    if not isinstance(bucket, list) or not bucket:
                        continue
                    if str(bucket[0].get("report")) == str(latest_date_raw):
                        latest_items = bucket
                        break
        if not isinstance(latest_items, list) or not latest_items:
            raise RuntimeError(f"empty industry weights for {index_code} {sw_level}")

        for item in latest_items:
            if not isinstance(item, dict):
                raise RuntimeError(f"invalid industry weight item for {index_code} {sw_level}")
            name = str(item.get("industryName") or "").strip()
            weight = _num(item.get("weight"))
            report = item.get("report") or data.get("latestDate")
            if not name:
                continue
            if weight is None:
                raise RuntimeError(
                    f"missing industry weight for {index_code} {sw_level} {name}"
                )
            if weight <= 0:
                continue
            # 约束 weight_pct <= 100；偶发浮点可略超则截断到 100
            if weight > 100:
                weight = 100.0
            rows.append(
                {
                    "index_code": index_code,
                    "as_of_date": parse_trade_date(report),
                    "sw_level": sw_level,
                    "industry_name": name,
                    "weight_pct": weight,
                }
            )

    if not rows:
        raise RuntimeError(f"no industry weight rows for {index_code}")
    return rows


def default_history_end() -> date:
    return shanghai_today()


def lookback_start(days: int, *, end: date | None = None) -> date:
    end_date = end or shanghai_today()
    return end_date - timedelta(days=max(days, 0))
