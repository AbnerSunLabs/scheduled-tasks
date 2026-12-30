"""Sync ETF daily bars from Hongsehuojian (红色火箭) into Supabase PostgreSQL.

海外 GitHub Actions runner 可直接拉红色火箭；ETF 价格主源为 hongsehuojian。
"""

from __future__ import annotations

import argparse
import json
import re
import time
import traceback
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from datetime import time as dt_time
from pathlib import Path
from typing import Any

from scheduled_tasks.config import load_settings
from scheduled_tasks.db import (
    connect,
    count_complete_etf_daily_bars,
    count_etf_rows,
    create_sync_run,
    existing_trade_dates,
    fetch_etf_pool,
    fetch_etf_trade_dates_in_range,
    finish_sync_run,
    get_etf_anchor_qfq,
    get_etf_max_trade_date,
    update_etf_adj_columns,
    upsert_etf_daily_bars,
)
from scheduled_tasks.etf.hongsehuojian_client import (
    DEFAULT_HISTORY_START,
    PRICE_SOURCE,
    HongsehuojianTruncationError,
    build_adj_only,
    fetch_anchor_close_qfq,
    fetch_etf_daily_bundle,
)
from scheduled_tasks.market.ashare_trading_day import (
    SHANGHAI_TZ,
    expected_ashare_trading_days,
)

JOB_NAME = "sync_etf_kline_hongsehuojian"
EXCLUDED_CODES = frozenset({"512660", "159992", "513500"})
EXPECTED_POOL_SIZE = 19
ETF_CODE_RE = re.compile(r"^\d{6}$")
SUMMARY_PATH = Path("artifacts/sync_etf_kline_summary.json")
DEFAULT_LOOKBACK_DAYS = 5
DEFAULT_ADJ_EPSILON = 0.001
# A 股 15:00 收盘后留 5 分钟缓冲，盘中绝不写入当天未定稿日 K
ASHARE_CLOSE_FINALIZE = dt_time(15, 5)
# 标的间稍作间隔降低红色火箭断连/限流概率
INTER_SYMBOL_DELAY_SEC = 1.0
# 增量单页拉取最大跨度（自然日）；超过则走全量翻页
INCREMENTAL_SINGLE_PAGE_MAX_DAYS = 250


def resolve_effective_end(
    cli_end: date | None,
    *,
    now: datetime | None = None,
) -> date:
    """计算有效截止日（上海时区）；盘中（15:05 前）封顶到昨天，防止写入盘中价。"""
    current = now or datetime.now(tz=SHANGHAI_TZ)
    if current.tzinfo is None:
        current = current.replace(tzinfo=SHANGHAI_TZ)
    else:
        current = current.astimezone(SHANGHAI_TZ)
    today_sh = current.date()
    target = cli_end or today_sh
    if current.time() < ASHARE_CLOSE_FINALIZE and target >= today_sh:
        return today_sh - timedelta(days=1)
    return target


@dataclass
class SyncSummary:
    mode: str
    status: str = "running"
    success_count: int = 0
    failure_count: int = 0
    pool_size: int = 0
    snapshot_date_min: str | None = None
    snapshot_date_max: str | None = None
    max_trade_date: str | None = None
    refreshed_codes: list[str] = field(default_factory=list)
    skipped_codes: list[str] = field(default_factory=list)
    detect_failed_codes: list[str] = field(default_factory=list)
    needs_full_codes: list[str] = field(default_factory=list)
    backfill_codes: list[str] = field(default_factory=list)
    # adj_check 时远端多出、库内尚无主 K 的代码（仍刷已有日期复权，不整只失败）
    adj_gap_codes: list[str] = field(default_factory=list)
    error_summary: list[dict[str, str]] = field(default_factory=list)
    codes: list[str] = field(default_factory=list)
    codes_source: str = "pool"

    def to_dict(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "status": self.status,
            "success_count": self.success_count,
            "failure_count": self.failure_count,
            "pool_size": self.pool_size,
            "snapshot_date_min": self.snapshot_date_min,
            "snapshot_date_max": self.snapshot_date_max,
            "max_trade_date": self.max_trade_date,
            "refreshed_codes": self.refreshed_codes,
            "skipped_codes": self.skipped_codes,
            "detect_failed_codes": self.detect_failed_codes,
            "needs_full_codes": self.needs_full_codes,
            "backfill_codes": self.backfill_codes,
            "adj_gap_codes": self.adj_gap_codes,
            "error_summary": self.error_summary,
            "codes": self.codes,
            "codes_source": self.codes_source,
        }


def _error_summary(code: str, error: BaseException) -> dict[str, str]:
    return {
        "code": code,
        "error": str(error),
        "type": error.__class__.__name__,
    }


def write_summary(summary: SyncSummary) -> None:
    SUMMARY_PATH.parent.mkdir(parents=True, exist_ok=True)
    SUMMARY_PATH.write_text(
        json.dumps(summary.to_dict(), ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def parse_codes_arg(raw: str | None) -> tuple[str, ...] | None:
    if raw is None or not raw.strip():
        return None
    codes: list[str] = []
    seen: set[str] = set()
    for item in raw.split(","):
        code = item.strip()
        if not code:
            continue
        if not ETF_CODE_RE.match(code):
            raise ValueError(f"invalid etf code: {code}")
        if code in EXCLUDED_CODES:
            raise ValueError(f"excluded etf code not allowed: {code}")
        if code in seen:
            continue
        seen.add(code)
        codes.append(code)
    if not codes:
        raise ValueError("--codes is empty")
    return tuple(codes)


def resolve_pool_codes(
    conn: Any,
    cli_codes: tuple[str, ...] | None,
) -> tuple[tuple[str, ...], dict[str, Any]]:
    if cli_codes is not None:
        meta = {
            "codes_source": "cli",
            "pool_size": len(cli_codes),
            "codes": list(cli_codes),
        }
        return cli_codes, meta

    rows = fetch_etf_pool(conn, excluded_codes=sorted(EXCLUDED_CODES))
    codes: list[str] = []
    seen: set[str] = set()
    snapshot_dates: list[date] = []
    for row in rows:
        code = str(row["etf_code"]).strip()
        if not ETF_CODE_RE.match(code):
            raise RuntimeError(f"invalid etf_code in pool: {code}")
        if code in EXCLUDED_CODES:
            raise RuntimeError(f"excluded code leaked into pool query: {code}")
        if code in seen:
            continue
        seen.add(code)
        codes.append(code)
        if row.get("snapshot_date") is not None:
            snapshot_dates.append(row["snapshot_date"])

    if len(codes) != EXPECTED_POOL_SIZE:
        raise RuntimeError(
            f"expected {EXPECTED_POOL_SIZE} etf codes after exclusions, got {len(codes)}"
        )

    meta = {
        "codes_source": "pool",
        "pool_size": len(codes),
        "codes": codes,
        "snapshot_date_min": min(snapshot_dates).isoformat() if snapshot_dates else None,
        "snapshot_date_max": max(snapshot_dates).isoformat() if snapshot_dates else None,
    }
    return tuple(codes), meta


def _compute_start(
    *,
    last_date: date | None,
    lookback_days: int,
    cli_start: date | None,
    mode: str,
    end: date | None = None,
) -> date:
    if mode == "full" or last_date is None:
        start = DEFAULT_HISTORY_START
    else:
        # 历史回补指定了早于库内最新日的 --end 时，按 end 回看，避免 start > end 直接跳过
        anchor = min(last_date, end) if end is not None else last_date
        start = max(DEFAULT_HISTORY_START, anchor - timedelta(days=lookback_days))
    if cli_start is not None:
        start = max(start, cli_start)
    return start


def _compute_max_bars(
    *,
    mode: str,
    last_date: date | None,
    start: date,
    end: date,
) -> int | None:
    if mode == "full" or last_date is None:
        return None
    span_days = (end - start).days + 1
    if span_days > INCREMENTAL_SINGLE_PAGE_MAX_DAYS:
        return None
    # 自然日跨度 + 10 缓冲，确保单页覆盖整个回看窗口
    return max(15, span_days + 10)


def _validate_complete_rows(etf_code: str, rows: list[dict[str, Any]]) -> None:
    for row in rows:
        td = row["trade_date"]
        for col in ("open", "high", "low", "close", "open_qfq", "high_qfq", "low_qfq", "close_qfq"):
            if row.get(col) is None:
                raise RuntimeError(f"{etf_code} {td}: incomplete bar (missing {col})")


def _guard_window_coverage(
    etf_code: str,
    remote_dates: set[date],
    expected_db_dates: set[date],
    *,
    mode: str,
) -> None:
    """要求远端在目标窗口内覆盖库内已有全部交易日，防止静默截断覆盖。"""
    missing = sorted(expected_db_dates - remote_dates)
    if missing:
        sample = ", ".join(d.isoformat() for d in missing[:5])
        raise HongsehuojianTruncationError(
            f"{etf_code}: {mode} missing {len(missing)} existing db dates "
            f"(e.g. {sample}); possible hongsehuojian truncation"
        )


def _fetch_scoped_bundle_with_coverage_retry(
    etf_code: str,
    *,
    start: date,
    end: date,
    max_bars: int | None,
    expected_db_dates: set[date],
    mode: str,
    attempts: int = 2,
) -> list[dict[str, Any]]:
    """拉取目标窗口内日 K 并做库日期覆盖校验；仅对瞬时截断异常做有界重试。"""
    last_error: HongsehuojianTruncationError | None = None
    for attempt in range(attempts):
        fetched = fetch_etf_daily_bundle(
            etf_code,
            end=end,
            max_bars=max_bars,
            require_qfq_complete=True,
        )
        rows = [r for r in fetched if start <= r["trade_date"] <= end]
        if not rows:
            raise RuntimeError(
                f"{etf_code}: empty kline for range {start}→{end} (mode={mode}); "
                "possible hongsehuojian outage or symbol mismatch"
            )
        _validate_complete_rows(etf_code, rows)
        try:
            _guard_window_coverage(
                etf_code,
                {r["trade_date"] for r in rows},
                expected_db_dates,
                mode=mode,
            )
            return rows
        except HongsehuojianTruncationError as err:
            last_error = err
            if attempt + 1 >= attempts:
                break
            time.sleep(1.5 * (attempt + 1))
    assert last_error is not None
    raise last_error


def _sync_full_or_incremental_one(
    conn: Any,
    etf_code: str,
    *,
    mode: str,
    lookback_days: int,
    cli_start: date | None,
    cli_end: date | None,
    summary: SyncSummary,
    require_end_date: bool = False,
    off_days_cache: dict[int, set[date]] | None = None,
) -> int:
    last_date = get_etf_max_trade_date(conn, etf_code)
    if mode == "incremental" and last_date is None:
        summary.backfill_codes.append(etf_code)

    end = resolve_effective_end(cli_end)
    if require_end_date and cli_end is not None and end < cli_end:
        raise RuntimeError(
            f"{etf_code}: target date {cli_end.isoformat()} is not closed yet "
            f"(effective_end={end.isoformat()})"
        )
    start = _compute_start(
        last_date=last_date,
        lookback_days=lookback_days,
        cli_start=cli_start,
        mode=mode,
        end=end,
    )
    if start > end:
        if require_end_date:
            raise RuntimeError(
                f"{etf_code}: invalid window start {start} > end {end} in strict mode"
            )
        print(f"[etf] {etf_code}: start {start} > end {end}, skip")
        return 0

    max_bars = _compute_max_bars(mode=mode, last_date=last_date, start=start, end=end)
    expected_dates = fetch_etf_trade_dates_in_range(conn, etf_code, start, end)
    # 发起远端 HTTP 请求前结束只读事务，避免连接长时间 idle in transaction
    conn.commit()

    if mode == "incremental" and require_end_date and last_date is not None and end > last_date:
        # 严格增量：补齐上次入库日到目标日之间应有的 A 股交易日；
        # 若 holiday-cn 日历不可确认，直接失败保留重试机会，绝不静默放行潜在漏日
        gap_start = max(start, last_date + timedelta(days=1))
        expected_new = expected_ashare_trading_days(
            gap_start, end, off_days_by_year=off_days_cache
        )
        expected_dates |= expected_new

    print(f"[etf] {etf_code}: last={last_date} range={start}→{end} mode={mode} max_bars={max_bars}")
    rows = _fetch_scoped_bundle_with_coverage_retry(
        etf_code,
        start=start,
        end=end,
        max_bars=max_bars,
        expected_db_dates=expected_dates,
        mode=mode,
    )

    written = upsert_etf_daily_bars(conn, rows)
    max_d = max(r["trade_date"] for r in rows)
    if summary.max_trade_date is None or max_d.isoformat() > summary.max_trade_date:
        summary.max_trade_date = max_d.isoformat()
    conn.commit()
    if require_end_date and max_d < end:
        raise RuntimeError(
            f"{etf_code}: kline for {end.isoformat()} is not published yet "
            f"(latest={max_d.isoformat()})"
        )
    return written


def _needs_adj_refresh(
    local_qfq: float | None,
    remote_qfq: float | None,
    epsilon: float,
) -> bool:
    if local_qfq is None:
        return True
    if remote_qfq is None:
        raise RuntimeError("remote anchor close_qfq is empty")
    if local_qfq == 0:
        return abs(remote_qfq - local_qfq) > 0
    return abs(remote_qfq - local_qfq) / abs(local_qfq) > epsilon


def _sync_adj_check_one(
    conn: Any,
    etf_code: str,
    *,
    force: bool,
    epsilon: float,
    cli_start: date | None,
    cli_end: date | None,
    summary: SyncSummary,
) -> str:
    def _finish_read(action: str) -> str:
        conn.commit()
        return action

    db_count = count_etf_rows(conn, etf_code)
    if db_count == 0:
        summary.needs_full_codes.append(etf_code)
        return _finish_read("needs_full")

    anchor_info = get_etf_anchor_qfq(conn, etf_code)
    if anchor_info is None:
        summary.needs_full_codes.append(etf_code)
        return _finish_read("needs_full")

    anchor_date, local_qfq = anchor_info
    # 结束只读事务后再发远端请求，避免连接长时间 idle in transaction
    conn.commit()
    if not force:
        try:
            remote_qfq = fetch_anchor_close_qfq(etf_code, anchor_date)
            if not _needs_adj_refresh(local_qfq, remote_qfq, epsilon):
                summary.skipped_codes.append(etf_code)
                return _finish_read("skipped")
        except Exception as error:  # noqa: BLE001
            print(f"[etf] adj detect failed {etf_code}: {error}")
            summary.detect_failed_codes.append(etf_code)
            return _finish_read("detect_failed")

    end = resolve_effective_end(cli_end)
    start = DEFAULT_HISTORY_START
    if cli_start is not None:
        start = max(start, cli_start)
    if start > end:
        summary.skipped_codes.append(etf_code)
        return _finish_read("skipped")

    expected_db_dates = fetch_etf_trade_dates_in_range(conn, etf_code, start, end)
    conn.commit()

    scoped = _fetch_scoped_bundle_with_coverage_retry(
        etf_code,
        start=start,
        end=end,
        max_bars=None,
        expected_db_dates=expected_db_dates,
        mode="adj_check",
    )
    rows = build_adj_only(scoped)
    if not rows:
        raise RuntimeError(
            f"{etf_code}: empty kline for adj_check range {start}→{end}"
        )

    dates = [r["trade_date"] for r in rows]
    existing = existing_trade_dates(conn, etf_code, dates)
    if not existing:
        summary.needs_full_codes.append(etf_code)
        return _finish_read("needs_full")

    # 远端多出的交易日只记提示，已有主 K 的日期照常刷复权
    if len(existing) < len(dates):
        summary.adj_gap_codes.append(etf_code)
        print(
            f"[etf] adj_check {etf_code}: "
            f"{len(dates) - len(existing)} remote dates missing in etf_daily; "
            "refresh existing only"
        )
        rows = [r for r in rows if r["trade_date"] in existing]

    try:
        update_etf_adj_columns(conn, rows)
        conn.commit()
    except Exception:
        conn.rollback()
        raise

    summary.refreshed_codes.append(etf_code)
    return "refreshed"


def run_sync(args: argparse.Namespace) -> int:
    settings = load_settings()
    summary = SyncSummary(mode=args.mode)
    success_codes: list[str] = []
    failures: list[dict[str, str]] = []
    run_id: int | None = None
    exit_code = 0

    try:
        with connect(settings.database_url) as conn:
            cli_codes = parse_codes_arg(args.codes)
            codes, pool_meta = resolve_pool_codes(conn, cli_codes)
            summary.codes = list(codes)
            summary.codes_source = str(pool_meta.get("codes_source", "pool"))
            summary.pool_size = int(pool_meta.get("pool_size", len(codes)))
            summary.snapshot_date_min = pool_meta.get("snapshot_date_min")
            summary.snapshot_date_max = pool_meta.get("snapshot_date_max")

            session_date = getattr(args, "session_date", None)
            backfill_prev_day = bool(getattr(args, "backfill_prev_day", False))
            require_end_date = bool(getattr(args, "require_end_date", False))
            meta: dict[str, Any] = {
                "mode": args.mode,
                "lookback_days": args.lookback_days,
                "adj_epsilon": args.adj_epsilon,
                "force": bool(args.force),
                "session_date": session_date.isoformat() if session_date is not None else None,
                "backfill_prev_day": backfill_prev_day,
                "require_end_date": require_end_date,
                "end": args.end.isoformat() if args.end is not None else None,
                "price_source": PRICE_SOURCE,
                **pool_meta,
            }
            run_id = create_sync_run(conn, JOB_NAME, codes, meta=meta)

            pending_codes = codes
            target = args.end
            if (
                args.mode == "incremental"
                and backfill_prev_day
                and require_end_date
                and not args.force
                and args.start is None
                and target is not None
                and target == resolve_effective_end(target)
                and count_complete_etf_daily_bars(conn, codes, target) == len(codes)
            ):
                summary.skipped_codes.extend(codes)
                summary.max_trade_date = target.isoformat()
                success_codes.extend(codes)
                pending_codes = ()
                print(f"[etf] {target} 日 K 已齐（{len(codes)} 只），跳过补跑")

            off_days_cache: dict[int, set[date]] = {}
            for idx, etf_code in enumerate(pending_codes):
                try:
                    print(f"[etf] syncing {etf_code} mode={args.mode}")
                    if args.mode in {"full", "incremental"}:
                        written = _sync_full_or_incremental_one(
                            conn,
                            etf_code,
                            mode=args.mode,
                            lookback_days=args.lookback_days,
                            cli_start=args.start,
                            cli_end=args.end,
                            summary=summary,
                            require_end_date=require_end_date,
                            off_days_cache=off_days_cache,
                        )
                        conn.commit()
                        success_codes.append(etf_code)
                        print(f"[etf] synced {etf_code}: rows={written}")
                    else:
                        action = _sync_adj_check_one(
                            conn,
                            etf_code,
                            force=args.force,
                            epsilon=args.adj_epsilon,
                            cli_start=args.start,
                            cli_end=args.end,
                            summary=summary,
                        )
                        if action in {"detect_failed", "needs_full"}:
                            reason = (
                                "detect_failed"
                                if action == "detect_failed"
                                else "missing_primary_bars"
                            )
                            failures.append(
                                {
                                    "code": etf_code,
                                    "error": reason,
                                    "type": action,
                                }
                            )
                            print(f"[etf] adj_check {etf_code}: {action}")
                        else:
                            success_codes.append(etf_code)
                            print(f"[etf] adj_check {etf_code}: {action}")
                except Exception as error:
                    conn.rollback()
                    failures.append(_error_summary(etf_code, error))
                    print(f"[etf] failed {etf_code}: {error}")
                    print(traceback.format_exc())
                if idx + 1 < len(pending_codes):
                    time.sleep(INTER_SYMBOL_DELAY_SEC)

            finish_meta: dict[str, Any] = {
                "mode": args.mode,
                "price_source": PRICE_SOURCE,
                "pool_size": summary.pool_size,
                "snapshot_date_min": summary.snapshot_date_min,
                "snapshot_date_max": summary.snapshot_date_max,
                "max_trade_date": summary.max_trade_date,
                "backfill_codes": summary.backfill_codes,
                "refreshed_codes": summary.refreshed_codes,
                "skipped_codes": summary.skipped_codes,
                "detect_failed_codes": summary.detect_failed_codes,
                "needs_full_codes": summary.needs_full_codes,
                "adj_gap_codes": summary.adj_gap_codes,
            }
            if run_id is not None:
                finish_sync_run(conn, run_id, success_codes, failures, meta=finish_meta)

    except Exception as error:
        exit_code = 1
        failures.append(_error_summary("*", error))
        print(f"[etf] fatal: {error}")
        print(traceback.format_exc())
        try:
            if run_id is not None:
                with connect(settings.database_url) as conn:
                    finish_sync_run(
                        conn,
                        run_id,
                        success_codes,
                        failures,
                        meta={"fatal": str(error)},
                    )
        except Exception as finish_error:  # noqa: BLE001
            print(f"[etf] finish_sync_run after fatal failed: {finish_error}")

    summary.success_count = len(success_codes)
    summary.failure_count = len(failures)
    summary.error_summary = failures
    if failures and success_codes:
        summary.status = "partial"
        exit_code = 1
    elif failures:
        summary.status = "failed"
        exit_code = 1
    else:
        summary.status = "success"
        exit_code = 0

    write_summary(summary)
    print(
        f"[etf] finished status={summary.status} "
        f"success={summary.success_count} failures={summary.failure_count}"
    )
    return exit_code


def _parse_date(value: str | None) -> date | None:
    if value is None or not value.strip():
        return None
    return datetime.strptime(value.strip(), "%Y-%m-%d").date()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Sync ETF daily kline from Hongsehuojian")
    parser.add_argument(
        "--mode",
        choices=("full", "incremental", "adj_check"),
        required=True,
        help=(
            "full=全历史不复权+前复权; incremental=近窗不复权+前复权; "
            "adj_check=除权检测后只刷前复权列"
        ),
    )
    parser.add_argument("--start", type=str, default=None, help="全局 start 下限 YYYY-MM-DD")
    parser.add_argument("--end", type=str, default=None, help="end 日期 YYYY-MM-DD，默认今天")
    parser.add_argument(
        "--codes",
        type=str,
        default=None,
        help=f"逗号分隔 6 位 ETF 代码，跳过 {EXPECTED_POOL_SIZE} 只断言",
    )
    parser.add_argument(
        "--lookback-days",
        type=int,
        default=DEFAULT_LOOKBACK_DAYS,
        help="incremental 近窗天数，默认 5",
    )
    parser.add_argument(
        "--adj-epsilon",
        type=float,
        default=DEFAULT_ADJ_EPSILON,
        help="除权判定相对阈值，默认 0.001",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="仅 adj_check：跳过检测，强制重刷 qfq",
    )
    parser.add_argument(
        "--require-end-date",
        action="store_true",
        help="要求每只标的拉取结果覆盖到有效 --end 交易日；未覆盖则记失败触发重试",
    )
    parser.add_argument(
        "--session-date",
        type=str,
        default=None,
        help="闹钟触发时的上海业务日期 YYYY-MM-DD（写入 sync_runs.meta 供闹钟判停）",
    )
    parser.add_argument(
        "--backfill-prev-day",
        action="store_true",
        help="标记本次为早盘补前一交易日任务（写入 sync_runs.meta 供早盘闹钟判停）",
    )
    return parser


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    if args.force and args.mode != "adj_check":
        parser.error("--force 仅可用于 --mode=adj_check")
    args.start = _parse_date(args.start)
    args.end = _parse_date(args.end)
    args.session_date = _parse_date(args.session_date)
    raise SystemExit(run_sync(args))


if __name__ == "__main__":
    main()
