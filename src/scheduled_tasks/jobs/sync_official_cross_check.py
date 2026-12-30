"""官网双源校验：上交所 ETF + 中证估值 vs 库内主写。

默认只比对、不写库；``--apply-official`` 才对 mismatch 行 UPDATE。
缺日不 INSERT（补缺仍归红色火箭）。
指数日线表已删除：指数侧仅校验 ``index_valuation.current_pe_ttm``。
"""

from __future__ import annotations

import argparse
import http.client
import json
import time
import traceback
import urllib.error
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any

from scheduled_tasks.config import load_settings
from scheduled_tasks.db import (
    connect,
    create_sync_run,
    fetch_etf_daily_rows,
    fetch_etf_pool,
    fetch_index_valuation,
    finish_sync_run,
    update_etf_daily_ohlc_official,
    update_index_valuation_pe_official,
)
from scheduled_tasks.etf.csindex_client import (
    fetch_index_daily_bars,
    fetch_index_window,
)
from scheduled_tasks.etf.hongsehuojian_client import DEFAULT_HISTORY_START
from scheduled_tasks.etf.sse_client import SSENetworkError, fetch_etf_daily_bars
from scheduled_tasks.market.ashare_trading_day import shanghai_today

_TRANSIENT_NETWORK_TYPES = (
    SSENetworkError,
    urllib.error.URLError,
    TimeoutError,
    ConnectionError,
    http.client.HTTPException,
)


def _is_transient_network_error(exc: BaseException) -> bool:
    """仅识别明确的网络/HTTP 瞬时异常类型及其 __cause__；其余异常一律返回 False。"""
    if isinstance(exc, _TRANSIENT_NETWORK_TYPES):
        return True
    cause = exc.__cause__
    return cause is not None and isinstance(cause, _TRANSIENT_NETWORK_TYPES)

JOB_NAME = "sync_official_cross_check"
SUMMARY_PATH = Path("artifacts/sync_official_cross_check_summary.json")

DEFAULT_ETF_CODE = "512170"
DEFAULT_INDEX_CODE = "399989.SZ"
DEFAULT_EPSILON = 0.001
# PE 口径跨源常差约 2 点；默认 3.0 滤噪声，收紧用 --pe-epsilon
DEFAULT_PE_EPSILON = 3.0
DEFAULT_LOOKBACK_BARS = 30
DEFAULT_INDEX_LOOKBACK_DAYS = 45
# full：SSE begin=-N；约 40 年交易日，覆盖 510300 等老标的全历史
FULL_ETF_MAX_BARS = 10_000
MAX_MISMATCH_SAMPLES = 50
# 全池连打 yunhq 易断连；标的间稍作间隔
INTER_SYMBOL_DELAY_SEC = 0.8
# 与红色火箭 ETF 日 K 主写 job 一致：池断言与显式入参均排除已下线标的
EXCLUDED_POOL_CODES = frozenset({"512660", "159992", "513500"})
RETIRED_INDEX_CODES = frozenset({"SPX.OTH"})

ETF_COMPARE_FIELDS = ("open", "high", "low", "close")


@dataclass
class SyncSummary:
    status: str = "running"
    success_count: int = 0
    failure_count: int = 0
    etf_code: str = DEFAULT_ETF_CODE
    index_code: str = DEFAULT_INDEX_CODE
    apply_official: bool = False
    from_pool: bool = False
    etf_codes_checked: list[str] = field(default_factory=list)
    etf_codes_skipped_szse: list[str] = field(default_factory=list)
    etf_missing_target_codes: list[str] = field(default_factory=list)
    target_end: str | None = None
    etf_official_fetched: int = 0
    etf_validated: int = 0
    etf_mismatch_count: int = 0
    etf_missing_in_db: int = 0
    etf_applied: int = 0
    index_official_fetched: int = 0
    index_validated: int = 0
    index_mismatch_count: int = 0
    index_missing_in_db: int = 0
    index_applied: int = 0
    valuation_validated: int = 0
    valuation_mismatch_count: int = 0
    valuation_applied: int = 0
    source_errors: list[str] = field(default_factory=list)
    coverage_errors: list[str] = field(default_factory=list)
    processing_errors: list[str] = field(default_factory=list)
    mismatches: list[dict[str, Any]] = field(default_factory=list)
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "job_name": JOB_NAME,
            "status": self.status,
            "etf_code": self.etf_code,
            "index_code": self.index_code,
            "apply_official": self.apply_official,
            "from_pool": self.from_pool,
            "etf_codes_checked": self.etf_codes_checked,
            "etf_codes_skipped_szse": self.etf_codes_skipped_szse,
            "etf_missing_target_codes": self.etf_missing_target_codes,
            "target_end": self.target_end,
            "etf_official_fetched": self.etf_official_fetched,
            "etf_validated": self.etf_validated,
            "etf_mismatch_count": self.etf_mismatch_count,
            "etf_missing_in_db": self.etf_missing_in_db,
            "etf_applied": self.etf_applied,
            "index_official_fetched": self.index_official_fetched,
            "index_validated": self.index_validated,
            "index_mismatch_count": self.index_mismatch_count,
            "index_missing_in_db": self.index_missing_in_db,
            "index_applied": self.index_applied,
            "valuation_validated": self.valuation_validated,
            "valuation_mismatch_count": self.valuation_mismatch_count,
            "valuation_applied": self.valuation_applied,
            "source_errors": self.source_errors,
            "coverage_errors": self.coverage_errors,
            "processing_errors": self.processing_errors,
            "mismatches": self.mismatches,
            "error": self.error,
        }


def values_mismatch(a: Any, b: Any, *, epsilon: float) -> bool:
    if a is None and b is None:
        return False
    if a is None or b is None:
        return True
    try:
        return abs(float(a) - float(b)) > epsilon
    except (TypeError, ValueError):
        return True


def _jsonable_num(value: Any) -> Any:
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return value


def compare_fields(
    db_row: dict[str, Any],
    remote: dict[str, Any],
    fields: tuple[str, ...],
    *,
    epsilon: float,
) -> list[dict[str, Any]]:
    diffs: list[dict[str, Any]] = []
    for name in fields:
        if name not in remote:
            continue
        if values_mismatch(db_row.get(name), remote.get(name), epsilon=epsilon):
            diffs.append(
                {
                    "field": name,
                    "db": _jsonable_num(db_row.get(name)),
                    "official": _jsonable_num(remote.get(name)),
                }
            )
    return diffs


def _append_mismatch(summary: SyncSummary, item: dict[str, Any]) -> None:
    if len(summary.mismatches) < MAX_MISMATCH_SAMPLES:
        summary.mismatches.append(item)


def cross_check_etf(
    conn: Any,
    etf_code: str,
    official_rows: list[dict[str, Any]],
    *,
    epsilon: float,
    apply_official: bool,
    summary: SyncSummary,
) -> None:
    summary.etf_official_fetched += len(official_rows)
    if not official_rows:
        return
    dates = [r["trade_date"] for r in official_rows]
    db_by_date = fetch_etf_daily_rows(conn, etf_code, dates)
    to_apply: list[dict[str, Any]] = []
    for remote in official_rows:
        td = remote["trade_date"]
        db_row = db_by_date.get(td)
        if db_row is None:
            summary.etf_missing_in_db += 1
            if (
                summary.target_end
                and td.isoformat() == summary.target_end
                and etf_code not in summary.etf_missing_target_codes
            ):
                summary.etf_missing_target_codes.append(etf_code)
            continue
        summary.etf_validated += 1
        diffs = compare_fields(db_row, remote, ETF_COMPARE_FIELDS, epsilon=epsilon)
        if not diffs:
            continue
        summary.etf_mismatch_count += 1
        _append_mismatch(
            summary,
            {
                "kind": "etf_daily",
                "etf_code": etf_code,
                "trade_date": td.isoformat(),
                "diffs": diffs,
            },
        )
        if apply_official:
            to_apply.append(remote)
    if apply_official and to_apply:
        summary.etf_applied += update_etf_daily_ohlc_official(conn, to_apply)


def cross_check_index(
    conn: Any,
    index_code: str,
    official_rows: list[dict[str, Any]],
    *,
    epsilon: float,
    pe_epsilon: float,
    apply_official: bool,
    summary: SyncSummary,
) -> None:
    """指数侧仅校验估值 PE（日线表已删除，不再比对 close）。"""
    del epsilon
    summary.index_official_fetched += len(official_rows)
    if not official_rows:
        return

    latest_with_pe = next(
        (r for r in reversed(official_rows) if r.get("current_pe_ttm") is not None),
        None,
    )
    if latest_with_pe is None:
        return
    existing = fetch_index_valuation(conn, index_code)
    if existing is None:
        return
    existing_td = existing.get("trade_date")
    if isinstance(existing_td, datetime):
        existing_td = existing_td.date()
    elif isinstance(existing_td, str):
        existing_td = date.fromisoformat(existing_td[:10])
    # 仅在同交易日下比对与纠偏，避免把另一交易日的 PE 覆盖进不同日期的 5y/10y 均值快照
    if existing_td != latest_with_pe["trade_date"]:
        return
    summary.valuation_validated += 1
    if values_mismatch(
        existing.get("current_pe_ttm"),
        latest_with_pe.get("current_pe_ttm"),
        epsilon=pe_epsilon,
    ):
        summary.valuation_mismatch_count += 1
        _append_mismatch(
            summary,
            {
                "kind": "index_valuation",
                "tracking_index_code": index_code,
                "trade_date": latest_with_pe["trade_date"].isoformat(),
                "diffs": [
                    {
                        "field": "current_pe_ttm",
                        "db": _jsonable_num(existing.get("current_pe_ttm")),
                        "official": _jsonable_num(
                            latest_with_pe.get("current_pe_ttm")
                        ),
                    }
                ],
            },
        )
        if apply_official:
            summary.valuation_applied += update_index_valuation_pe_official(
                conn,
                tracking_index_code=index_code,
                trade_date=latest_with_pe["trade_date"],
                current_pe_ttm=float(latest_with_pe["current_pe_ttm"]),
            )


def write_summary(path: Path, summary: SyncSummary) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)

    def _default(obj: Any) -> Any:
        if isinstance(obj, date):
            return obj.isoformat()
        # psycopg Decimal 等
        try:
            from decimal import Decimal

            if isinstance(obj, Decimal):
                return float(obj)
        except Exception:  # noqa: BLE001
            pass
        raise TypeError(f"Object of type {type(obj).__name__} is not JSON serializable")

    path.write_text(
        json.dumps(summary.to_dict(), ensure_ascii=False, indent=2, default=_default)
        + "\n"
    )


def run(
    *,
    etf_code: str = DEFAULT_ETF_CODE,
    index_code: str = DEFAULT_INDEX_CODE,
    mode: str = "incremental",
    lookback_bars: int = DEFAULT_LOOKBACK_BARS,
    index_lookback_days: int = DEFAULT_INDEX_LOOKBACK_DAYS,
    epsilon: float = DEFAULT_EPSILON,
    pe_epsilon: float = DEFAULT_PE_EPSILON,
    apply_official: bool = False,
    from_pool: bool = False,
    skip_index: bool = False,
    end: date | None = None,
) -> SyncSummary:
    etf_code = etf_code.strip()
    index_code = index_code.strip().upper()
    if not from_pool and etf_code in EXCLUDED_POOL_CODES:
        raise ValueError(f"retired etf_code is blocked: {etf_code}")
    if not skip_index and index_code in RETIRED_INDEX_CODES:
        raise ValueError(f"retired index_code is blocked: {index_code}")
    settings = load_settings()
    explicit_end = end
    summary = SyncSummary(
        etf_code=etf_code,
        index_code="" if skip_index and from_pool else index_code,
        apply_official=apply_official,
        from_pool=from_pool,
        target_end=explicit_end.isoformat() if explicit_end is not None else None,
    )
    today_sh = shanghai_today()
    end = explicit_end or today_sh
    # full：SSE 拉足够深的 begin=-N；中证从 DEFAULT_HISTORY_START 到 end
    etf_bars = FULL_ETF_MAX_BARS if mode == "full" else lookback_bars
    if mode == "full":
        sse_fetch_bars = FULL_ETF_MAX_BARS
    else:
        extra_days = max((today_sh - end).days, 0) if explicit_end is not None else 0
        sse_fetch_bars = min(FULL_ETF_MAX_BARS, etf_bars + extra_days)

    conn = connect(settings.database_url)
    run_id: int | None = None
    try:
        if from_pool:
            pool_rows = fetch_etf_pool(conn, excluded_codes=sorted(EXCLUDED_POOL_CODES))
            all_codes = [r["etf_code"] for r in pool_rows]
            sse_codes = [c for c in all_codes if c.startswith("5")]
            szse_codes = [c for c in all_codes if not c.startswith("5")]
            summary.etf_codes_skipped_szse = szse_codes
            etf_codes = sse_codes
            summary.etf_code = ",".join(etf_codes) if etf_codes else ""
        else:
            etf_codes = [etf_code]

        summary.etf_codes_checked = list(etf_codes)
        tracked_codes = list(etf_codes)
        if not skip_index:
            tracked_codes.append(index_code)

        if not etf_codes and skip_index:
            raise RuntimeError("no symbols selected for official cross-check")

        run_id = create_sync_run(
            conn,
            JOB_NAME,
            tracked_codes,
            meta={
                "source": "official_cross_check",
                "mode": mode,
                "apply_official": apply_official,
                "from_pool": from_pool,
                "skip_index": skip_index,
                "epsilon": epsilon,
                "lookback_bars": None if mode == "full" else lookback_bars,
                "etf_bars": etf_bars,
                "index_start": (
                    DEFAULT_HISTORY_START.isoformat()
                    if mode == "full"
                    else None
                ),
                "end": end.isoformat(),
                "session_date": explicit_end.isoformat() if explicit_end is not None else None,
                "require_end_date": explicit_end is not None,
                "skipped_szse": summary.etf_codes_skipped_szse,
            },
        )

        failed_codes: set[str] = set()
        for idx, code in enumerate(etf_codes):
            try:
                raw_rows = fetch_etf_daily_bars(code, max_bars=sse_fetch_bars)
            except Exception as exc:  # noqa: BLE001 — 仅明确网络/HTTP 异常可归入 source_errors
                if _is_transient_network_error(exc):
                    summary.source_errors.append(f"sse:{code}:{exc}")
                else:
                    summary.processing_errors.append(f"sse_invalid:{code}:{exc}")
                summary.failure_count += 1
                failed_codes.add(code)
            else:
                if not raw_rows:
                    summary.coverage_errors.append(f"sse:{code}:sse returned empty kline")
                    summary.failure_count += 1
                    failed_codes.add(code)
                else:
                    etf_rows = raw_rows
                    if explicit_end is not None:
                        etf_rows = [r for r in etf_rows if r["trade_date"] <= explicit_end]
                        if mode != "full" and len(etf_rows) > etf_bars:
                            etf_rows = etf_rows[-etf_bars:]
                    if not etf_rows:
                        target_label = (
                            explicit_end.isoformat()
                            if explicit_end is not None
                            else end.isoformat()
                        )
                        summary.coverage_errors.append(
                            f"sse_missing_target_date:{code}:{target_label}"
                        )
                        summary.failure_count += 1
                        failed_codes.add(code)
                    else:
                        try:
                            validated_before = summary.etf_validated
                            cross_check_etf(
                                conn,
                                code,
                                etf_rows,
                                epsilon=epsilon,
                                apply_official=apply_official,
                                summary=summary,
                            )
                            conn.commit()
                        except Exception as exc:  # noqa: BLE001 — 数据库/比对异常必须非零退出
                            conn.rollback()
                            summary.processing_errors.append(f"db:{code}:{exc}")
                            summary.failure_count += 1
                            failed_codes.add(code)
                        else:
                            if summary.etf_validated == validated_before:
                                summary.coverage_errors.append(f"db_no_overlap:{code}")
                                summary.failure_count += 1
                                failed_codes.add(code)
                            elif explicit_end is not None and not any(
                                r["trade_date"] == explicit_end for r in etf_rows
                            ):
                                summary.coverage_errors.append(
                                    f"sse_missing_target_date:{code}:{explicit_end.isoformat()}"
                                )
                                summary.failure_count += 1
                                failed_codes.add(code)
                            elif code in summary.etf_missing_target_codes:
                                summary.coverage_errors.append(
                                    f"db_missing_target_date:{code}:{explicit_end.isoformat()}"
                                )
                                summary.failure_count += 1
                                failed_codes.add(code)
            if idx + 1 < len(etf_codes):
                time.sleep(INTER_SYMBOL_DELAY_SEC)

        if not skip_index:
            try:
                if mode == "full":
                    index_rows = fetch_index_daily_bars(
                        index_code,
                        start=DEFAULT_HISTORY_START,
                        end=end,
                    )
                else:
                    index_rows = fetch_index_window(
                        index_code,
                        lookback_days=index_lookback_days,
                        end=end,
                    )
            except Exception as exc:  # noqa: BLE001
                if _is_transient_network_error(exc):
                    summary.source_errors.append(f"csindex:{exc}")
                else:
                    summary.processing_errors.append(f"csindex_invalid:{exc}")
                summary.failure_count += 1
                failed_codes.add(index_code)
            else:
                if not index_rows:
                    summary.coverage_errors.append("csindex:csindex returned empty data")
                    summary.failure_count += 1
                    failed_codes.add(index_code)
                else:
                    try:
                        for row in index_rows:
                            row["index_code"] = index_code
                        cross_check_index(
                            conn,
                            index_code,
                            index_rows,
                            epsilon=epsilon,
                            pe_epsilon=pe_epsilon,
                            apply_official=apply_official,
                            summary=summary,
                        )
                        conn.commit()
                    except Exception as exc:  # noqa: BLE001
                        conn.rollback()
                        summary.processing_errors.append(f"db:{index_code}:{exc}")
                        summary.failure_count += 1
                        failed_codes.add(index_code)

        mismatch_total = (
            summary.etf_mismatch_count
            + summary.index_mismatch_count
            + summary.valuation_mismatch_count
        )
        validated_total = (
            summary.etf_validated
            + summary.index_validated
            + summary.valuation_validated
        )
        all_errors = [
            *summary.source_errors,
            *summary.coverage_errors,
            *summary.processing_errors,
        ]
        success_codes = [c for c in tracked_codes if c not in failed_codes]
        # 0 条校验或全部标的均失败时，不得记 partial/success
        if validated_total == 0 or not success_codes:
            summary.status = "failed"
            summary.success_count = 0
            summary.failure_count = max(summary.failure_count, 1)
            success_codes = []
            if not all_errors:
                msg = "no rows validated (empty official data or no db overlap)"
                summary.source_errors.append(msg)
                all_errors.append(msg)
        elif mismatch_total > 0 or all_errors:
            summary.status = "partial"
            summary.success_count = len(success_codes)
            summary.failure_count = max(summary.failure_count, 1)
        else:
            summary.status = "success"
            summary.success_count = len(success_codes)

        failures: list[dict[str, str]] = (
            [{"code": "source", "error": e} for e in summary.source_errors]
            + [{"code": "coverage", "error": e} for e in summary.coverage_errors]
            + [{"code": "processing", "error": e} for e in summary.processing_errors]
        )
        if mismatch_total > 0 and not failures:
            failures = [
                {
                    "code": "mismatch",
                    "error": (
                        f"etf={summary.etf_mismatch_count} "
                        f"index={summary.index_mismatch_count} "
                        f"valuation={summary.valuation_mismatch_count}"
                    ),
                }
            ]
        elif summary.status == "failed" and not failures:
            failures = [
                {
                    "code": "validated_zero",
                    "error": "no rows validated",
                }
            ]
        finish_sync_run(
            conn,
            run_id,
            success_codes=success_codes,
            failures=failures,
            meta={
                "status": summary.status,
                "apply_official": apply_official,
                "from_pool": from_pool,
                "session_date": explicit_end.isoformat() if explicit_end is not None else None,
                "require_end_date": explicit_end is not None,
                "etf_codes_checked": summary.etf_codes_checked,
                "etf_codes_skipped_szse": summary.etf_codes_skipped_szse,
                "etf_missing_target_codes": summary.etf_missing_target_codes,
                "etf_mismatch_count": summary.etf_mismatch_count,
                "index_mismatch_count": summary.index_mismatch_count,
                "valuation_mismatch_count": summary.valuation_mismatch_count,
                "etf_missing_in_db": summary.etf_missing_in_db,
                "index_missing_in_db": summary.index_missing_in_db,
                "etf_applied": summary.etf_applied,
                "index_applied": summary.index_applied,
                "valuation_applied": summary.valuation_applied,
                "coverage_errors": summary.coverage_errors[:20],
                "processing_errors": summary.processing_errors[:20],
                "mismatch_samples": summary.mismatches[:20],
            },
        )
        conn.commit()
    except Exception as exc:  # noqa: BLE001
        summary.status = "failed"
        summary.error = str(exc)
        summary.failure_count = 1
        conn.rollback()
        if run_id is not None:
            try:
                finish_sync_run(
                    conn,
                    run_id,
                    success_codes=[],
                    failures=[
                        {
                            "code": "job",
                            "error": str(exc),
                        }
                    ],
                    meta={
                        "status": "failed",
                        "error": str(exc),
                        "trace": traceback.format_exc()[-2000:],
                    },
                )
                conn.commit()
            except Exception:  # noqa: BLE001
                conn.rollback()
    finally:
        conn.close()

    write_summary(SUMMARY_PATH, summary)
    return summary


def _parse_end(value: str | None) -> date | None:
    """闹钟传入的截止日。空值表示用今天。"""
    if value is None or not value.strip():
        return None
    try:
        return datetime.strptime(value.strip(), "%Y-%m-%d").date()
    except ValueError:
        print(f"invalid --end {value!r}, expected YYYY-MM-DD")
        raise SystemExit(2) from None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Official cross-check: SSE ETF + CSI index vs DB."
    )
    parser.add_argument("--etf-code", default=DEFAULT_ETF_CODE)
    parser.add_argument("--index-code", default=DEFAULT_INDEX_CODE)
    parser.add_argument(
        "--from-pool",
        action="store_true",
        help="Validate all SSE (5xxxxx) ETFs in etf_pool; SZSE codes are skipped.",
    )
    parser.add_argument(
        "--skip-index",
        action="store_true",
        help="Skip CSI index/PE check (recommended with --from-pool).",
    )
    parser.add_argument(
        "--mode", choices=("incremental", "full"), default="incremental"
    )
    parser.add_argument("--lookback-bars", type=int, default=DEFAULT_LOOKBACK_BARS)
    parser.add_argument(
        "--end",
        default=None,
        help="比对截止日 YYYY-MM-DD。闹钟会传入 session_date，缺省为今天。",
    )
    parser.add_argument(
        "--index-lookback-days", type=int, default=DEFAULT_INDEX_LOOKBACK_DAYS
    )
    parser.add_argument("--epsilon", type=float, default=DEFAULT_EPSILON)
    parser.add_argument(
        "--pe-epsilon",
        type=float,
        default=DEFAULT_PE_EPSILON,
        help="PE TTM absolute tolerance (default 3.0; CSI vs hongsehuojian often ~2).",
    )
    parser.add_argument(
        "--apply-official",
        action="store_true",
        help="UPDATE mismatch rows from official sources (default: compare-only).",
    )
    parser.add_argument(
        "--yes",
        action="store_true",
        help="Required together with --apply-official to confirm writes.",
    )
    args = parser.parse_args(argv)

    if args.apply_official and not args.yes:
        print("refusing --apply-official without --yes")
        return 2

    skip_index = args.skip_index or args.from_pool
    summary = run(
        etf_code=args.etf_code,
        index_code=args.index_code,
        mode=args.mode,
        lookback_bars=args.lookback_bars,
        index_lookback_days=args.index_lookback_days,
        epsilon=args.epsilon,
        pe_epsilon=args.pe_epsilon,
        apply_official=args.apply_official,
        from_pool=args.from_pool,
        skip_index=skip_index,
        end=_parse_end(args.end),
    )
    print(
        f"{JOB_NAME} status={summary.status} "
        f"etf_checked={len(summary.etf_codes_checked)} "
        f"etf_mismatch={summary.etf_mismatch_count} "
        f"index_mismatch={summary.index_mismatch_count} "
        f"valuation_mismatch={summary.valuation_mismatch_count} "
        f"skipped_szse={len(summary.etf_codes_skipped_szse)} "
        f"applied={summary.apply_official}"
    )
    if summary.status == "failed":
        return 1
    # 价差、确定性覆盖缺失或数据库/解析异常必须返回非零；
    # 仅个别源瞬时网络断连且已有有效比对时才放行退出 0
    if (
        summary.etf_mismatch_count
        or summary.index_mismatch_count
        or summary.valuation_mismatch_count
        or summary.coverage_errors
        or summary.processing_errors
    ):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
