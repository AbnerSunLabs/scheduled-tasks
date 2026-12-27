"""A 股交易日探针：供 GHA schedule（定时触发）闸门使用。

主源：GitHub ``NateScarlet/holiday-cn``（国务院放假安排 JSON）+ 周末规则。
备源：腾讯财经 ``sh000001``（上证综指）日 K 是否含该日。

失败语义：查询异常时 ``should_run=true``（fail-open），``is_trading_day=unknown``。
"""

from __future__ import annotations

import argparse
import json
import os
import ssl
import urllib.request
from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import certifi

SHANGHAI_TZ = ZoneInfo("Asia/Shanghai")
USER_AGENT = "scheduled-tasks-ashare-trading-day/1.0"
HOLIDAY_CN_URL = (
    "https://raw.githubusercontent.com/NateScarlet/holiday-cn/master/{year}.json"
)
TENCENT_KLINE_URL = (
    "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get"
    "?param=sh000001,day,{start},{end},40,"
)
HTTP_TIMEOUT_SEC = 8.0


@dataclass(frozen=True)
class TradingDayCheck:
    """单日交易日判定结果。"""

    cal_date: str
    should_run: bool
    is_trading_day: str  # true | false | unknown
    source: str
    error: str = ""
    prev_trading_day: str = ""


def shanghai_today(*, now: datetime | None = None) -> date:
    current = now or datetime.now(tz=SHANGHAI_TZ)
    if current.tzinfo is None:
        current = current.replace(tzinfo=SHANGHAI_TZ)
    else:
        current = current.astimezone(SHANGHAI_TZ)
    return current.date()


def _ssl_context() -> ssl.SSLContext:
    return ssl.create_default_context(cafile=certifi.where())


def _http_get_text(url: str, *, timeout: float = HTTP_TIMEOUT_SEC) -> str:
    req = urllib.request.Request(
        url,
        headers={
            "Accept": "*/*",
            "User-Agent": USER_AGENT,
        },
        method="GET",
    )
    with urllib.request.urlopen(req, timeout=timeout, context=_ssl_context()) as resp:
        return resp.read().decode("utf-8", errors="replace")


def _http_get_json(url: str, *, timeout: float = HTTP_TIMEOUT_SEC) -> Any:
    return json.loads(_http_get_text(url, timeout=timeout))


def fetch_holiday_cn_off_days(year: int) -> set[date]:
    """返回该年 ``isOffDay=true``（放假日）集合。"""
    payload = _http_get_json(HOLIDAY_CN_URL.format(year=year))
    days = payload.get("days")
    if not isinstance(days, list):
        raise ValueError(f"holiday-cn {year}: missing days list")
    off: set[date] = set()
    for item in days:
        if not isinstance(item, dict):
            continue
        if item.get("isOffDay") is not True:
            continue
        raw = item.get("date")
        if not raw:
            continue
        off.add(date.fromisoformat(str(raw)[:10]))
    return off


def is_trading_day_holiday_cn(cal_date: date, *, off_days: set[date]) -> bool:
    """周末休市；国务院放假日休市；调休周六即使 isOffDay=false 也因周末休市。"""
    if cal_date.weekday() >= 5:
        return False
    return cal_date not in off_days


def prev_weekday(cal_date: date) -> date:
    """回退到严格早于 cal_date 的最近一个工作日（周一→周五，其余→昨天）。"""
    cursor = cal_date - timedelta(days=1)
    while cursor.weekday() >= 5:
        cursor -= timedelta(days=1)
    return cursor


def find_prev_trading_day_holiday_cn(
    cal_date: date,
    *,
    off_days_by_year: dict[int, set[date]],
) -> date:
    """按 holiday-cn 放假表回溯严格早于 cal_date 的最近一个 A 股交易日（支持跨年）。"""
    cursor = cal_date - timedelta(days=1)
    for _ in range(31):
        if cursor.weekday() < 5:
            year_off = off_days_by_year.get(cursor.year)
            if year_off is None:
                year_off = fetch_holiday_cn_off_days(cursor.year)
                off_days_by_year[cursor.year] = year_off
            if is_trading_day_holiday_cn(cursor, off_days=year_off):
                return cursor
        cursor -= timedelta(days=1)
    raise ValueError(f"no A-share trading day found within 31 days before {cal_date.isoformat()}")


def fetch_tencent_index_trade_dates(start: date, end: date) -> set[date]:
    """拉取上证综指日 K 日期集合（备源）。"""
    url = TENCENT_KLINE_URL.format(start=start.isoformat(), end=end.isoformat())
    payload = _http_get_json(url)
    series = (((payload or {}).get("data") or {}).get("sh000001") or {}).get("day")
    if not isinstance(series, list):
        raise ValueError("tencent kline: missing data.sh000001.day")
    out: set[date] = set()
    for row in series:
        if not row:
            continue
        out.add(date.fromisoformat(str(row[0])[:10]))
    return out


def check_via_tencent(cal_date: date) -> bool | None:
    """备源判定。

    - 日 K 含该日 → 交易日
    - 已返回数据且最大日期 ≥ 查询日、但不含该日 → 休市
    - 否则（未来日 / 空数据）→ None（无法判定）
    """
    start = cal_date - timedelta(days=14)
    end = cal_date + timedelta(days=1)
    trade_dates = fetch_tencent_index_trade_dates(start, end)
    if cal_date in trade_dates:
        return True
    if trade_dates and max(trade_dates) >= cal_date:
        return False
    return None


def expected_ashare_trading_days(
    start: date,
    end: date,
    *,
    off_days_by_year: dict[int, set[date]] | None = None,
) -> set[date]:
    """返回闭区间 [start, end] 内应有的 A 股交易日集合（严格模式用）。

    仅信任可独立确定完整交易日历的 ``holiday-cn``（按年缓存）；
    不使用行情序列（如腾讯 K 线）充当区间完备日历，避免端点齐全但内部缺日。
    查询失败时直接抛 RuntimeError，由严格模式失败触发下一档重试。
    """
    if start > end:
        return set()
    cache = off_days_by_year if off_days_by_year is not None else {}
    try:
        out: set[date] = set()
        cursor = start
        while cursor <= end:
            if cursor.weekday() < 5:
                year_off = cache.get(cursor.year)
                if year_off is None:
                    year_off = fetch_holiday_cn_off_days(cursor.year)
                    cache[cursor.year] = year_off
                if is_trading_day_holiday_cn(cursor, off_days=year_off):
                    out.add(cursor)
            cursor += timedelta(days=1)
        return out
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(
            f"cannot resolve expected A-share trading days for {start}..{end} via holiday-cn: {exc}"
        ) from exc


def check_ashare_trading_day(
    cal_date: date | None = None,
    *,
    now: datetime | None = None,
) -> TradingDayCheck:
    """判定 ``cal_date`` 是否为 A 股交易日，同时返回上一个交易日。"""
    target = cal_date or shanghai_today(now=now)
    cal_s = target.isoformat()
    fallback_prev_s = prev_weekday(target).isoformat()
    errors: list[str] = []

    try:
        off_days = fetch_holiday_cn_off_days(target.year)
        opened = is_trading_day_holiday_cn(target, off_days=off_days)
        off_by_year: dict[int, set[date]] = {target.year: off_days}
        prev_error = ""
        try:
            prev_s = find_prev_trading_day_holiday_cn(
                target, off_days_by_year=off_by_year
            ).isoformat()
        except Exception as exc:  # noqa: BLE001 — 跨年回溯失败时降级到前一工作日
            prev_s = fallback_prev_s
            prev_error = f"holiday-cn prev: {exc}"
        return TradingDayCheck(
            cal_date=cal_s,
            should_run=opened,
            is_trading_day="true" if opened else "false",
            source="holiday-cn",
            error=prev_error,
            prev_trading_day=prev_s,
        )
    except Exception as exc:  # noqa: BLE001 — 闸门需吞掉并 fail-open
        errors.append(f"holiday-cn: {exc}")

    try:
        opened = check_via_tencent(target)
        if opened is True:
            return TradingDayCheck(
                cal_date=cal_s,
                should_run=True,
                is_trading_day="true",
                source="tencent",
                error="; ".join(errors),
                prev_trading_day=fallback_prev_s,
            )
        if opened is False:
            return TradingDayCheck(
                cal_date=cal_s,
                should_run=False,
                is_trading_day="false",
                source="tencent",
                error="; ".join(errors),
                prev_trading_day=fallback_prev_s,
            )
        errors.append("tencent: inconclusive")
    except Exception as exc:  # noqa: BLE001
        errors.append(f"tencent: {exc}")

    return TradingDayCheck(
        cal_date=cal_s,
        should_run=True,
        is_trading_day="unknown",
        source="none",
        error="; ".join(errors)[:500],
        prev_trading_day=fallback_prev_s,
    )


def _github_output_value(key: str, value: object) -> str:
    """GITHUB_OUTPUT 契约：布尔一律小写 true/false，供 workflow ``== 'true'`` 比较。"""
    if key == "should_run":
        return "true" if bool(value) else "false"
    return str(value).replace("\n", " ").replace("\r", " ")


def write_github_output(result: TradingDayCheck) -> None:
    path = os.environ.get("GITHUB_OUTPUT")
    if not path:
        return
    with open(path, "a", encoding="utf-8") as fh:
        for key, value in asdict(result).items():
            fh.write(f"{key}={_github_output_value(key, value)}\n")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="判定上海时区日历日是否为 A 股交易日")
    parser.add_argument(
        "--date",
        dest="cal_date",
        default=None,
        help="YYYY-MM-DD；默认上海时区今天",
    )
    parser.add_argument(
        "--github-output",
        action="store_true",
        help="写入 GITHUB_OUTPUT（供 Actions 读取）",
    )
    args = parser.parse_args(argv)
    target = date.fromisoformat(args.cal_date) if args.cal_date else None
    result = check_ashare_trading_day(target)
    print(json.dumps(asdict(result), ensure_ascii=False))
    if args.github_output:
        write_github_output(result)
    # 始终 0：休市/未知由输出字段表达，不把 job 标红
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
