"""把跟踪指数的收盘写入 index_daily_metrics.close。"""

from __future__ import annotations

import json
import math
import os
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from datetime import time as dt_time
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from scheduled_tasks.config import load_settings
from scheduled_tasks.db import (
    connect,
    create_sync_run,
    ensure_index_row,
    fetch_index_daily_price_sources_on_date,
    fetch_sync_run_success_codes_for_session,
    finish_sync_run,
    upsert_index_daily_metrics,
)
from scheduled_tasks.etf.csindex_client import fetch_index_daily_bars
from scheduled_tasks.etf.hongsehuojian_client import (
    ADJUST_NONE as HONGSEHUOJIAN_ADJUST_NONE,
)
from scheduled_tasks.etf.hongsehuojian_client import (
    DEFAULT_PAGE_COUNT as HONGSEHUOJIAN_PAGE_COUNT,
)
from scheduled_tasks.etf.hongsehuojian_client import (
    PRICE_SOURCE as HONGSEHUOJIAN_PRICE_SOURCE,
)
from scheduled_tasks.etf.hongsehuojian_client import (
    TRUNCATED_ROW_KEY as HONGSEHUOJIAN_TRUNCATED_ROW_KEY,
)
from scheduled_tasks.etf.hongsehuojian_client import (
    fetch_kline_history,
    parse_trade_date,
    to_security_code,
)
from scheduled_tasks.etf.sina_forex_client import (
    PRICE_SOURCE as SINA_PRICE_SOURCE,
)
from scheduled_tasks.etf.sina_forex_client import (
    fetch_usdcnh_daily_closes,
)
from scheduled_tasks.http_retry import is_retryable_http_error
from scheduled_tasks.market.ashare_trading_day import shanghai_today

JOB_NAME = "sync_index_levels"
SUMMARY_PATH = Path("artifacts/sync_index_levels_summary.json")
DEFAULT_LOOKBACK_DAYS = 45
SHANGHAI = ZoneInfo("Asia/Shanghai")
HONG_KONG = ZoneInfo("Asia/Hong_Kong")
# A 股（15:00）与港股（16:00）均已收盘并留 5 分钟缓冲；早于此时刻启动的运行不得参与晚间跳重或判停
POST_CLOSE_CUTOFF = dt_time(16, 5)
# 中证官网偶发命中未同步完成的旧缓存节点，遇到未覆盖当天收盘时短暂退避重拉（与底层共用 3 次预算）
STALE_CSINDEX_RETRIES = 2
STALE_CSINDEX_RETRY_BASE_SEC = 2.0
# A 股交易日收盘后必须覆盖当天日期的后缀；港股/离岸汇率休市日与收盘时区不同，不强求上海当日
ASHARE_INDEX_SUFFIXES = frozenset({"SH", "SZ", "CSI"})
# 红色火箭指数的收盘时区与钟点：盘中也会返回当日临时价，收盘前必须过滤掉当天。
HONGSEHUOJIAN_INDEX_SESSIONS: dict[str, tuple[ZoneInfo, int]] = {
    "HSI.HI": (HONG_KONG, 16),
    "HSHCI.HI": (HONG_KONG, 16),
    "399006.SZ": (SHANGHAI, 15),
    "399606.SZ": (SHANGHAI, 15),
}

# 6 位中证样本走官网 perf。
INDEX_LEVEL_SPECS: tuple[tuple[str, str, str, str], ...] = (
    ("000905.SH", "中证500", "宽基", "csindex"),
    # 同花顺行情代码 1B0510。官网与指数表用 000510。
    ("000510.SH", "中证A500", "宽基", "csindex"),
    ("000922.SH", "中证红利", "策略", "csindex"),
    ("399989.SZ", "中证医疗", "行业", "csindex"),
    ("000991.SH", "全指医药", "行业", "csindex"),
    ("000990.SH", "全指消费", "行业", "csindex"),
    ("000942.SH", "内地消费", "行业", "csindex"),
    ("000815.SH", "中证细分食品饮料", "行业", "csindex"),
    ("399971.SZ", "中证传媒", "行业", "csindex"),
    ("000993.SH", "全指信息", "行业", "csindex"),
    ("399975.SZ", "证券公司", "行业", "csindex"),
    ("930955.CSI", "中证红利低波动100", "策略", "csindex"),
    # 恒生、恒生医疗、创业板指、创业板R 不在中证官网样本，走红色火箭日 K。
    ("HSI.HI", "恒生指数", "宽基", HONGSEHUOJIAN_PRICE_SOURCE),
    ("399006.SZ", "创业板指", "宽基", HONGSEHUOJIAN_PRICE_SOURCE),
    ("399606.SZ", "创业板R", "宽基", HONGSEHUOJIAN_PRICE_SOURCE),
    ("HSHCI.HI", "恒生医疗", "行业", HONGSEHUOJIAN_PRICE_SOURCE),
    ("000300.SH", "沪深300", "宽基", "csindex"),
    ("000852.SH", "中证1000", "宽基", "csindex"),
    # indices.code 必须带交易所后缀。离岸没有沪深代码，用已有的 OTH。
    ("USDCNH.OTH", "美元兑人民币", "汇率", SINA_PRICE_SOURCE),
)


ASHARE_INDEX_CODES: tuple[str, ...] = tuple(
    spec[0] for spec in INDEX_LEVEL_SPECS if spec[0].rsplit(".", 1)[-1] in ASHARE_INDEX_SUFFIXES
)


def is_ashare_index(index_code: str) -> bool:
    return index_code.rsplit(".", 1)[-1] in ASHARE_INDEX_SUFFIXES


def is_post_close_session(session_day: date, *, now: datetime | None = None) -> bool:
    """判定本次运行启动时刻是否在当日 A 股与港股均已收盘（上海 16:05）之后。"""
    now_sh = (now or datetime.now(SHANGHAI)).astimezone(SHANGHAI)
    return now_sh.date() > session_day or (
        now_sh.date() == session_day and now_sh.time() >= POST_CLOSE_CUTOFF
    )


def covers_session(rows: list[dict[str, Any]], session_day: date) -> bool:
    target = session_day.isoformat()
    return any(str(row.get("trade_date"))[:10] == target for row in rows)


@dataclass
class SyncSummary:
    status: str = "running"
    run_id: int | None = None
    success_codes: list[str] = field(default_factory=list)
    skipped_codes: list[str] = field(default_factory=list)
    failure_codes: list[str] = field(default_factory=list)
    errors: list[dict[str, Any]] = field(default_factory=list)
    row_counts: dict[str, int] = field(default_factory=dict)
    latest_trade_dates: dict[str, str] = field(default_factory=dict)
    price_sources: dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "job": JOB_NAME,
            "status": self.status,
            "run_id": self.run_id,
            "success_codes": self.success_codes,
            "skipped_codes": self.skipped_codes,
            "failure_codes": self.failure_codes,
            "errors": self.errors,
            "row_counts": self.row_counts,
            "latest_trade_dates": self.latest_trade_dates,
            "price_sources": self.price_sources,
        }


def _window(today: date, lookback_days: int) -> tuple[date, date]:
    if lookback_days < 1:
        raise RuntimeError("lookback_days must be >= 1")
    return today - timedelta(days=lookback_days), today


def _without_start_placeholder(rows: list[dict[str, Any]], start: date) -> list[dict[str, Any]]:
    """起点早于发布日时，官网会把首日收盘贴在请求起点上，这根不能入库。"""
    if len(rows) < 2:
        return rows
    ordered = sorted(rows, key=lambda row: str(row["trade_date"]))
    first = date.fromisoformat(str(ordered[0]["trade_date"])[:10])
    second = date.fromisoformat(str(ordered[1]["trade_date"])[:10])
    if first == start and (second - first).days > 10:
        return ordered[1:]
    return ordered


def _close_row(index_code: str, trade_date: str, close: float, source: str) -> dict[str, Any]:
    # pe/pb 传 None，让既有估值 coalesce 保留，本任务只更新收盘。
    return {
        "index_code": index_code,
        "trade_date": trade_date,
        "close": close,
        "pe_ttm": None,
        "pb": None,
        "price_source": source,
        "valuation_source": None,
    }


class _EmptyCsindexCloseError(RuntimeError):
    """中证官网 HTTP 200 但未返回可用收盘（可能命中未同步完成的缓存节点）。"""


def _is_unclosed_trade_date(
    trade_date: date,
    *,
    now: datetime,
    zone: ZoneInfo,
    close_hour: int,
) -> bool:
    local = now.astimezone(zone)
    session_close = local.replace(hour=close_hour, minute=0, second=0, microsecond=0)
    if local >= session_close:
        return False
    return trade_date >= local.date()


def drop_unclosed_session(
    rows: list[dict[str, Any]],
    *,
    now: datetime,
    zone: ZoneInfo,
    close_hour: int,
) -> list[dict[str, Any]]:
    """收盘时刻前，最后一根还是盘中价。时区按该指数的交易时段。"""
    return [
        row
        for row in rows
        if not _is_unclosed_trade_date(
            row["trade_date"],
            now=now,
            zone=zone,
            close_hour=close_hour,
        )
    ]


def _valid_positive_close(raw: Any) -> float | None:
    if raw is None or isinstance(raw, bool):
        return None
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(value) or value <= 0:
        return None
    return value


def fetch_hongsehuojian_index_closes(
    index_code: str,
    *,
    start: date,
    end: date,
    now: datetime | None = None,
    clock_fn: Callable[[ZoneInfo], datetime] = datetime.now,
) -> list[dict[str, Any]]:
    """按指数代码从红色火箭拉取收盘；在请求前固定判定时刻，且对已收盘行的无效值直接报错。"""
    session = HONGSEHUOJIAN_INDEX_SESSIONS.get(index_code)
    if session is None:
        raise RuntimeError(f"no hongsehuojian session for {index_code}")
    if end < start:
        return []
    zone, close_hour = session
    # 请求发起前锁定判定时刻，防止 14:59:59 发起、15:00:01 返回时误把盘中快照当收盘
    checked_at = now or clock_fn(zone)
    span = (end - start).days + 5
    max_bars = span if span <= HONGSEHUOJIAN_PAGE_COUNT else None
    security = to_security_code(index_code, kind="index")
    raw_rows = fetch_kline_history(
        security,
        adjust=HONGSEHUOJIAN_ADJUST_NONE,
        end=end,
        max_bars=max_bars,
    )
    rows: list[dict[str, Any]] = []
    for row in raw_rows:
        td = parse_trade_date(row["tradeDate"])
        if not (start <= td <= end):
            continue
        if _is_unclosed_trade_date(td, now=checked_at, zone=zone, close_hour=close_hour):
            continue
        if row.get(HONGSEHUOJIAN_TRUNCATED_ROW_KEY):
            raise RuntimeError(
                f"hongsehuojian returned truncated kline row for {index_code} on {td.isoformat()}"
            )
        close = _valid_positive_close(row.get("close"))
        if close is None:
            raise RuntimeError(
                f"hongsehuojian returned invalid close for {index_code} on {td.isoformat()}: "
                f"{row.get('close')!r}"
            )
        rows.append({"trade_date": td, "close": close})
    if not rows:
        raise RuntimeError(f"hongsehuojian returned no close for {index_code}")
    return rows


def fetch_closes(
    index_code: str,
    source: str,
    *,
    start: date,
    end: date,
    csindex_retry_attempts: int | None = None,
) -> list[dict[str, Any]]:
    if source == HONGSEHUOJIAN_PRICE_SOURCE:
        bars = fetch_hongsehuojian_index_closes(index_code, start=start, end=end)
        return [
            _close_row(
                index_code,
                str(bar["trade_date"]),
                float(bar["close"]),
                HONGSEHUOJIAN_PRICE_SOURCE,
            )
            for bar in bars
        ]
    if source == SINA_PRICE_SOURCE:
        bars = fetch_usdcnh_daily_closes(start=start, end=end)
        rows: list[dict[str, Any]] = []
        for bar in bars:
            close = _valid_positive_close(bar.get("close"))
            if close is None:
                raise RuntimeError(
                    f"sina returned invalid close for {index_code} on {bar.get('trade_date')}: "
                    f"{bar.get('close')!r}"
                )
            rows.append(_close_row(index_code, str(bar["trade_date"]), close, SINA_PRICE_SOURCE))
        if not rows:
            raise RuntimeError(f"sina returned no valid close for {index_code}")
        return rows
    if source == "csindex":
        if csindex_retry_attempts is not None:
            bars = fetch_index_daily_bars(
                index_code,
                start=start,
                end=end,
                retry_attempts=csindex_retry_attempts,
            )
        else:
            bars = fetch_index_daily_bars(index_code, start=start, end=end)
        rows = [
            _close_row(index_code, str(bar["trade_date"]), close, "csindex")
            for bar in bars
            if (close := _valid_positive_close(bar.get("close"))) is not None
        ]
        if not rows:
            raise _EmptyCsindexCloseError(f"csindex returned no close for {index_code}")
        return _without_start_placeholder(rows, start)
    raise RuntimeError(f"unknown price source {source} for {index_code}")


def _fetch_closes_with_stale_retry(
    index_code: str,
    source: str,
    *,
    start: date,
    end: date,
    session_day: date,
    require_session_date: bool,
    stale_retries: int,
    retry_base_sec: float,
    sleep_fn: Callable[[float], None],
) -> tuple[list[dict[str, Any]], BaseException | None]:
    allow_stale_retry = (
        require_session_date and source == "csindex" and is_ashare_index(index_code)
    )
    total_attempts = 1 + (max(stale_retries, 0) if allow_stale_retry else 0)
    # 开启外层多轮重拉时，把底层 csindex_client 重试次数设为 1，两层共用 1+stale_retries 总额度
    inner_attempts = 1 if allow_stale_retry and total_attempts > 1 else None
    last_rows: list[dict[str, Any]] | None = None
    last_error: BaseException | None = None

    for attempt in range(total_attempts):
        try:
            rows = fetch_closes(
                index_code,
                source,
                start=start,
                end=end,
                csindex_retry_attempts=inner_attempts,
            )
        except Exception as exc:  # noqa: BLE001
            retryable = allow_stale_retry and (
                isinstance(exc, _EmptyCsindexCloseError) or is_retryable_http_error(exc)
            )
            if not retryable:
                raise
            last_error = exc
            if attempt + 1 < total_attempts:
                sleep_fn(retry_base_sec * (attempt + 1))
                continue
            break

        last_rows = rows
        last_error = None
        if not allow_stale_retry or covers_session(rows, session_day):
            return rows, None
        if attempt + 1 < total_attempts:
            sleep_fn(retry_base_sec * (attempt + 1))

    if last_rows is not None:
        return last_rows, last_error
    assert last_error is not None
    raise last_error


def sync_all_index_levels(
    conn: Any,
    *,
    today: date | None = None,
    lookback_days: int = DEFAULT_LOOKBACK_DAYS,
    require_session_date: bool = True,
    skip_existing: bool | None = None,
    stale_csindex_retries: int = STALE_CSINDEX_RETRIES,
    stale_retry_base_sec: float = STALE_CSINDEX_RETRY_BASE_SEC,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> SyncSummary:
    summary = SyncSummary()
    session_day = today or shanghai_today()
    start, end = _window(session_day, lookback_days)
    # 定时重跑（带 SESSION_DATE）时默认跳过当天已由本任务同步成功的指数，手点不填日期则全量刷新
    should_skip_existing = require_session_date if skip_existing is None else skip_existing
    existing_sources: dict[str, str | None] = {}
    prior_success_codes: set[str] = set()
    if should_skip_existing or require_session_date:
        all_codes = tuple(spec[0] for spec in INDEX_LEVEL_SPECS)
        existing_sources = fetch_index_daily_price_sources_on_date(conn, all_codes, session_day)
    if should_skip_existing:
        expected_sources = {code: src for code, _, _, src in INDEX_LEVEL_SPECS}
        prior_success_codes = fetch_sync_run_success_codes_for_session(
            conn,
            JOB_NAME,
            session_day,
            expected_sources=expected_sources,
        )

    for index_code, name, category, source in INDEX_LEVEL_SPECS:
        # 必须匹配本任务的 price_source，避免把估值任务先写的 000300.SH(hongsehuojian) 误判为已齐；
        # 非 A 股当日若已存在错源收盘行，也不得被旧运行记录屏蔽，必须重新拉取覆盖。
        already_has_today_close = existing_sources.get(index_code) == source
        has_conflicting_today_source = (
            index_code in existing_sources and existing_sources[index_code] != source
        )
        already_synced_non_ashare = (
            not is_ashare_index(index_code)
            and not has_conflicting_today_source
            and index_code in prior_success_codes
        )
        if should_skip_existing and (already_has_today_close or already_synced_non_ashare):
            summary.skipped_codes.append(index_code)
            summary.success_codes.append(index_code)
            summary.price_sources[index_code] = source
            if already_has_today_close:
                summary.latest_trade_dates[index_code] = session_day.isoformat()
            continue

        try:
            rows, last_retry_error = _fetch_closes_with_stale_retry(
                index_code,
                source,
                start=start,
                end=end,
                session_day=session_day,
                require_session_date=require_session_date,
                stale_retries=stale_csindex_retries,
                retry_base_sec=stale_retry_base_sec,
                sleep_fn=sleep_fn,
            )
            ensure_index_row(conn, code=index_code, name=name, category=category)
            written = upsert_index_daily_metrics(conn, rows)
            conn.commit()
            summary.row_counts[index_code] = written
            if rows:
                summary.latest_trade_dates[index_code] = max(
                    str(row["trade_date"])[:10] for row in rows
                )
            need_today_cover = has_conflicting_today_source or (
                require_session_date and is_ashare_index(index_code)
            )
            if need_today_cover and not covers_session(rows, session_day):
                summary.failure_codes.append(index_code)
                err_msg = (
                    f"close for {session_day.isoformat()} is not published yet "
                    f"(latest={summary.latest_trade_dates.get(index_code, 'none')})"
                )
                if has_conflicting_today_source:
                    err_msg = (
                        f"cannot overwrite conflicting price_source="
                        f"{existing_sources.get(index_code)!r} on {session_day.isoformat()}: "
                        f"{err_msg}"
                    )
                if last_retry_error is not None:
                    err_msg += f"; last_retry_error={last_retry_error}"
                summary.errors.append({"index_code": index_code, "error": err_msg})
            else:
                summary.success_codes.append(index_code)
                summary.price_sources[index_code] = source
        except Exception as exc:  # noqa: BLE001 — 单只失败只回滚这一只
            conn.rollback()
            summary.failure_codes.append(index_code)
            summary.errors.append({"index_code": index_code, "error": str(exc)})
    if summary.failure_codes and summary.success_codes:
        summary.status = "partial"
    elif summary.failure_codes:
        summary.status = "failed"
    else:
        summary.status = "success"
    return summary


def resolve_session_date(raw: str | None, *, today: date | None = None) -> date:
    """闹钟叫醒时写死的交易日。没带日期就用上海时区当天。"""
    text = (raw or "").strip()
    if not text:
        return today or shanghai_today()
    try:
        return date.fromisoformat(text)
    except ValueError as exc:
        raise RuntimeError(f"SESSION_DATE must be YYYY-MM-DD, got {text}") from exc


def run(*, lookback_days: int = DEFAULT_LOOKBACK_DAYS) -> SyncSummary:
    settings = load_settings()
    raw_session_date = os.environ.get("SESSION_DATE")
    session_day = resolve_session_date(raw_session_date)
    # 闹钟带 SESSION_DATE 时严格要求 A 股指数覆盖当天；手点未填日期时不强求（如休市日手动补跑）
    require_session_date = bool((raw_session_date or "").strip())
    # 在运行启动时记录是否已过当日港股收盘，避免盘中手填当天日期的运行污染晚间跳重与判停
    post_close_session = is_post_close_session(session_day)
    codes = tuple(spec[0] for spec in INDEX_LEVEL_SPECS)
    conn = connect(settings.database_url)
    summary = SyncSummary()
    run_id: int | None = None
    try:
        run_id = create_sync_run(
            conn,
            JOB_NAME,
            codes,
            meta={
                "lookback_days": lookback_days,
                "index_count": len(codes),
                "session_date": session_day.isoformat(),
                "require_session_date": require_session_date,
                "post_close_session": post_close_session,
            },
        )
        summary = sync_all_index_levels(
            conn,
            today=session_day,
            lookback_days=lookback_days,
            require_session_date=require_session_date,
        )
        summary.run_id = run_id
        finish_sync_run(
            conn,
            run_id,
            success_codes=summary.success_codes,
            failures=summary.errors,
            meta=summary.to_dict(),
        )
    except Exception as exc:  # noqa: BLE001
        conn.rollback()
        summary.status = "failed"
        summary.errors.append({"index_code": "*", "error": str(exc)})
        if run_id is not None:
            summary.run_id = run_id
            try:
                finish_sync_run(
                    conn,
                    run_id,
                    success_codes=summary.success_codes,
                    failures=summary.errors,
                    meta=summary.to_dict(),
                )
            except Exception:  # noqa: BLE001
                conn.rollback()
        raise
    finally:
        conn.close()
        SUMMARY_PATH.parent.mkdir(parents=True, exist_ok=True)
        SUMMARY_PATH.write_text(
            json.dumps(summary.to_dict(), ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
    return summary


def main(_argv: list[str] | None = None) -> int:
    summary = run()
    print(
        f"{JOB_NAME} status={summary.status} "
        f"success={len(summary.success_codes)} "
        f"skipped={len(summary.skipped_codes)} "
        f"failed={len(summary.failure_codes)}"
    )
    return 0 if summary.status == "success" else 1


if __name__ == "__main__":
    raise SystemExit(main())
