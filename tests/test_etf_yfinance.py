"""yfinance ETF merge unit tests（不连远端）。"""

from datetime import date, datetime
from types import SimpleNamespace
from unittest.mock import MagicMock
from zoneinfo import ZoneInfo

import pandas as pd
import pytest

from scheduled_tasks.etf.yfinance_client import (
    build_adj_only,
    build_daily_bars,
    is_flat_zero_volume_bar,
    to_yahoo_symbol,
)
from scheduled_tasks.jobs import sync_etf_kline_yfinance as etf_job
from scheduled_tasks.jobs.sync_etf_kline_yfinance import (
    SyncSummary,
    _needs_adj_refresh,
    _sync_adj_check_one,
    _sync_full_or_incremental_one,
    parse_codes_arg,
    resolve_effective_end,
    resolve_pool_codes,
)


def test_to_yahoo_symbol() -> None:
    assert to_yahoo_symbol("510300") == "510300.SS"
    assert to_yahoo_symbol("563360") == "563360.SS"
    assert to_yahoo_symbol("159915") == "159915.SZ"
    with pytest.raises(ValueError):
        to_yahoo_symbol("600000")


def test_build_daily_bars_raw_and_qfq() -> None:
    # 模拟分红：不复权 close 从 10→9，Adj Close 保持连续；仅产出不复权 + 前复权
    df = pd.DataFrame(
        [
            {
                "date": "2024-01-02",
                "open": 10.0,
                "high": 10.5,
                "low": 9.5,
                "close": 10.0,
                "adj_close": 9.0,
                "volume": 10000,
            },
            {
                "date": "2024-01-03",
                "open": 9.0,
                "high": 9.2,
                "low": 8.8,
                "close": 9.0,
                "adj_close": 9.0,
                "volume": 20000,
            },
        ]
    )
    rows = build_daily_bars(df, "510300")
    assert len(rows) == 2
    assert rows[0]["price_source"] == "yfinance"
    assert rows[0]["volume"] == 100.0  # 股→手
    assert rows[0]["open_qfq"] == pytest.approx(9.0)
    assert rows[0]["close_qfq"] == pytest.approx(9.0)
    assert rows[1]["close_qfq"] == pytest.approx(9.0)
    assert not any(k.endswith("_hfq") for k in rows[0])


def test_build_adj_only_shape() -> None:
    df = pd.DataFrame(
        [
            {
                "date": date(2024, 1, 2),
                "open": 1.0,
                "high": 1.1,
                "low": 0.9,
                "close": 1.0,
                "adj_close": 1.0,
                "volume": 100,
            }
        ]
    )
    rows = build_adj_only(df, "510300")
    assert set(rows[0]) == {
        "etf_code",
        "trade_date",
        "open_qfq",
        "high_qfq",
        "low_qfq",
        "close_qfq",
    }


def test_parse_codes_arg_rejects_excluded() -> None:
    with pytest.raises(ValueError, match="excluded"):
        parse_codes_arg("510300,512660")


def test_parse_codes_arg_ok() -> None:
    assert parse_codes_arg("510300, 159915") == ("510300", "159915")


def test_resolve_pool_codes_accepts_expected_20_rows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rows = [
        {"etf_code": f"51{i:04d}", "snapshot_date": date(2026, 7, 31)}
        for i in range(20)
    ]
    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_etf_kline_yfinance.fetch_etf_pool",
        lambda *_a, **_k: rows,
    )

    codes, meta = resolve_pool_codes(MagicMock(), None)

    assert len(codes) == 20
    assert meta["pool_size"] == 20
    assert meta["codes_source"] == "pool"


def test_resolve_pool_codes_rejects_unexpected_pool_size(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rows = [
        {"etf_code": f"51{i:04d}", "snapshot_date": date(2026, 7, 31)}
        for i in range(19)
    ]
    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_etf_kline_yfinance.fetch_etf_pool",
        lambda *_a, **_k: rows,
    )

    with pytest.raises(RuntimeError, match="expected 20 etf codes"):
        resolve_pool_codes(MagicMock(), None)


def test_needs_adj_refresh_epsilon() -> None:
    assert _needs_adj_refresh(None, 1.0, 0.001) is True
    assert _needs_adj_refresh(100.0, 100.05, 0.001) is False
    assert _needs_adj_refresh(100.0, 100.2, 0.001) is True


def test_incremental_empty_kline_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    """有效区间内空 K 线必须失败，不能记 success。"""
    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_etf_kline_yfinance.get_etf_max_trade_date",
        lambda *_a, **_k: date(2024, 6, 1),
    )
    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_etf_kline_yfinance.fetch_kline_bundle",
        lambda *_a, **_k: pd.DataFrame(),
    )
    summary = SyncSummary(mode="incremental")
    with pytest.raises(RuntimeError, match="empty kline"):
        _sync_full_or_incremental_one(
            MagicMock(),
            "510300",
            mode="incremental",
            lookback_days=5,
            cli_start=None,
            cli_end=date(2024, 6, 10),
            summary=summary,
        )


def test_adj_check_refreshes_qfq_and_records_partial_gap(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """adj_check 仅刷新 qfq；缺口日期只记提示，已有行照常刷新。"""
    d1 = date(2024, 1, 2)
    d2 = date(2024, 1, 3)
    df = pd.DataFrame(
        [
            {
                "date": d1,
                "open": 10.0,
                "high": 10.5,
                "low": 9.5,
                "close": 10.0,
                "adj_close": 8.1,
                "volume": 1000,
            },
            {
                "date": d2,
                "open": 9.0,
                "high": 9.2,
                "low": 8.8,
                "close": 9.0,
                "adj_close": 8.1,
                "volume": 2000,
            },
        ]
    )
    updated: list[list[dict]] = []

    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_etf_kline_yfinance.count_etf_rows",
        lambda *_a, **_k: 1,
    )
    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_etf_kline_yfinance.get_etf_anchor_qfq",
        lambda *_a, **_k: (d1, 9.0),
    )
    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_etf_kline_yfinance.fetch_anchor_close_qfq",
        lambda *_a, **_k: 8.1,
    )
    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_etf_kline_yfinance.fetch_kline_bundle",
        lambda *_a, **_k: df,
    )
    # 库内只有 d1，d2 为缺口
    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_etf_kline_yfinance.existing_trade_dates",
        lambda *_a, **_k: {d1},
    )

    def _capture_update(_conn: object, rows: object) -> int:
        updated.append(list(rows))  # type: ignore[arg-type]
        return len(updated[-1])

    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_etf_kline_yfinance.update_etf_adj_columns",
        _capture_update,
    )

    conn = MagicMock()
    summary = SyncSummary(mode="adj_check")
    action = _sync_adj_check_one(
        conn,
        "510300",
        force=False,
        epsilon=0.001,
        cli_start=None,
        cli_end=date(2024, 1, 3),
        summary=summary,
    )
    assert action == "refreshed"
    assert summary.adj_gap_codes == ["510300"]
    assert summary.refreshed_codes == ["510300"]
    assert len(updated) == 1
    assert len(updated[0]) == 1
    assert updated[0][0]["trade_date"] == d1
    assert updated[0][0]["close_qfq"] == pytest.approx(8.1)
    assert not any(k.endswith("_hfq") for k in updated[0][0])


def test_build_adj_only_skips_flat_zero_volume_nav_rows() -> None:
    """Yahoo 用 4 位基金净值替换日 K（OHLC 全等且 volume=0）时，adj_check 必须跳过。"""
    df = pd.DataFrame(
        [
            {
                "date": date(2026, 12, 17),
                "open": 4.078,
                "high": 4.09,
                "low": 4.062,
                "close": 4.069,
                "adj_close": 4.069,
                "volume": 1642602258,
            },
            {
                "date": date(2026, 12, 18),
                "open": 4.0694,
                "high": 4.0694,
                "low": 4.0694,
                "close": 4.0694,
                "adj_close": 4.0694,
                "volume": 0,
            },
            {
                "date": date(2026, 12, 22),
                "open": 4.032,
                "high": 4.032,
                "low": 4.032,
                "close": 4.032,
                "adj_close": 4.032,
                "volume": 1000,  # 真实一字板（有成交量）不应跳过
            },
        ]
    )
    rows = build_adj_only(df, "510300")
    assert [r["trade_date"] for r in rows] == [date(2026, 12, 17), date(2026, 12, 22)]
    assert is_flat_zero_volume_bar(
        {"open": 4.0694, "high": 4.0694, "low": 4.0694, "close": 4.0694, "volume": 0}
    )
    assert not is_flat_zero_volume_bar(
        {"open": 4.032, "high": 4.032, "low": 4.032, "close": 4.032, "volume": 10.0}
    )


def test_upsert_etf_daily_bars_skips_official_locked_sources() -> None:
    from scheduled_tasks.db import upsert_etf_daily_bars

    conn = MagicMock()
    cur = MagicMock()
    conn.cursor.return_value.__enter__.return_value = cur
    n = upsert_etf_daily_bars(
        conn,
        [
            {
                "etf_code": "512170",
                "trade_date": date(2026, 7, 20),
                "open": 1.0,
                "high": 1.1,
                "low": 0.9,
                "close": 1.05,
                "volume": 100.0,
                "open_qfq": None,
                "high_qfq": None,
                "low_qfq": None,
                "close_qfq": None,
                "price_source": "yfinance",
            }
        ],
    )
    assert n == 1
    sql = cur.executemany.call_args.args[0]
    assert "on conflict (etf_code, trade_date) do update" in sql
    assert "not in ('sse', 'szse')" in sql
    assert "coalesce(excluded.volume, 0) = 0" in sql
    assert "excluded.open = excluded.high" in sql
    assert "coalesce(etf_daily.volume, 0) > 0" in sql
    assert "hfq" not in sql


def test_update_etf_adj_columns_allows_official_locked_sources() -> None:
    """官网锁定只护 OHLC；adj_check 仍可刷 *_qfq。"""
    from scheduled_tasks.db import update_etf_adj_columns

    conn = MagicMock()
    cur = MagicMock()
    conn.cursor.return_value.__enter__.return_value = cur
    n = update_etf_adj_columns(
        conn,
        [
            {
                "etf_code": "512170",
                "trade_date": date(2026, 7, 20),
                "open_qfq": 1.0,
                "high_qfq": 1.0,
                "low_qfq": 1.0,
                "close_qfq": 1.0,
            }
        ],
    )
    assert n == 1
    sql = cur.executemany.call_args.args[0]
    assert "not in ('sse', 'szse')" not in sql
    assert "price_source" not in sql
    assert "open_qfq" in sql
    assert "close_qfq" in sql
    assert "hfq" not in sql


def test_resolve_effective_end_blocks_intraday_before_close() -> None:
    sh = ZoneInfo("Asia/Shanghai")
    morning = datetime(2026, 12, 15, 9, 40, tzinfo=sh)
    afternoon = datetime(2026, 12, 15, 16, 0, tzinfo=sh)

    assert resolve_effective_end(date(2026, 12, 15), now=morning) == date(2026, 12, 14)
    assert resolve_effective_end(None, now=morning) == date(2026, 12, 14)
    assert resolve_effective_end(date(2026, 12, 11), now=morning) == date(2026, 12, 11)
    assert resolve_effective_end(date(2026, 12, 15), now=afternoon) == date(2026, 12, 15)


def test_incremental_with_prev_day_end_never_writes_today_bar(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """早盘传 --end=上一交易日（即使任务拖到下午才跑）也绝不写入今日 bar。"""
    df = pd.DataFrame(
        [
            {
                "date": date(2026, 12, 14),
                "open": 4.0,
                "high": 4.1,
                "low": 3.9,
                "close": 4.05,
                "adj_close": 4.05,
                "volume": 10000,
            },
            {
                "date": date(2026, 12, 15),
                "open": 4.06,
                "high": 4.08,
                "low": 4.04,
                "close": 4.07,
                "adj_close": 4.07,
                "volume": 500,
            },
        ]
    )
    written: list[dict] = []

    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_etf_kline_yfinance.get_etf_max_trade_date",
        lambda *_a, **_k: date(2026, 12, 11),
    )
    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_etf_kline_yfinance.fetch_kline_bundle",
        lambda *_a, **_k: df,
    )

    def _capture(_conn: object, rows: list[dict]) -> int:
        written.extend(rows)
        return len(rows)

    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_etf_kline_yfinance.upsert_etf_daily_bars",
        _capture,
    )

    summary = SyncSummary(mode="incremental")
    n = _sync_full_or_incremental_one(
        MagicMock(),
        "510300",
        mode="incremental",
        lookback_days=5,
        cli_start=None,
        cli_end=date(2026, 12, 14),
        summary=summary,
    )
    assert n == 1
    assert [r["trade_date"] for r in written] == [date(2026, 12, 14)]
    assert summary.max_trade_date == "2026-12-14"


def test_incremental_require_end_date_fails_when_target_missing_after_commit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    df = pd.DataFrame(
        [
            {
                "date": date(2026, 12, 11),
                "open": 4.0,
                "high": 4.1,
                "low": 3.9,
                "close": 4.05,
                "adj_close": 4.05,
                "volume": 10000,
            }
        ]
    )
    conn = MagicMock()
    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_etf_kline_yfinance.get_etf_max_trade_date",
        lambda *_a, **_k: date(2026, 12, 10),
    )
    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_etf_kline_yfinance.fetch_kline_bundle",
        lambda *_a, **_k: df,
    )
    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_etf_kline_yfinance.upsert_etf_daily_bars",
        lambda _c, rows: len(rows),
    )
    summary = SyncSummary(mode="incremental")
    with pytest.raises(RuntimeError, match="not published yet"):
        _sync_full_or_incremental_one(
            conn,
            "510300",
            mode="incremental",
            lookback_days=5,
            cli_start=None,
            cli_end=date(2026, 12, 14),
            summary=summary,
            require_end_date=True,
        )
    conn.commit.assert_called_once()


def test_incremental_backfill_earlier_end_recomputes_window_instead_of_skipping(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """库内已有 12-14 时严格回补 11-30，必须按 11-30 重算窗口拉取而非 0 拉取跳过。"""
    seen_ranges: list[tuple[date, date]] = []
    df = pd.DataFrame(
        [
            {
                "date": date(2026, 11, 30),
                "open": 3.9,
                "high": 4.0,
                "low": 3.8,
                "close": 3.95,
                "adj_close": 3.95,
                "volume": 10000,
            }
        ]
    )

    def _fake_fetch(_code: str, start: date, end: date) -> pd.DataFrame:
        seen_ranges.append((start, end))
        return df

    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_etf_kline_yfinance.get_etf_max_trade_date",
        lambda *_a, **_k: date(2026, 12, 14),
    )
    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_etf_kline_yfinance.fetch_kline_bundle",
        _fake_fetch,
    )
    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_etf_kline_yfinance.upsert_etf_daily_bars",
        lambda _c, rows: len(rows),
    )
    summary = SyncSummary(mode="incremental")
    n = _sync_full_or_incremental_one(
        MagicMock(),
        "510300",
        mode="incremental",
        lookback_days=5,
        cli_start=None,
        cli_end=date(2026, 11, 30),
        summary=summary,
        require_end_date=True,
    )
    assert n == 1
    assert seen_ranges == [(date(2026, 11, 25), date(2026, 11, 30))]


def test_incremental_strict_mode_rejects_unclosed_intraday_target(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """盘中 09:40 严格请求当天收盘时，不能被 15:05 封顶绕过并报成功。"""
    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_etf_kline_yfinance.get_etf_max_trade_date",
        lambda *_a, **_k: date(2026, 12, 14),
    )
    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_etf_kline_yfinance.resolve_effective_end",
        lambda _cli_end: date(2026, 12, 14),
    )
    summary = SyncSummary(mode="incremental")
    with pytest.raises(RuntimeError, match="not closed yet"):
        _sync_full_or_incremental_one(
            MagicMock(),
            "510300",
            mode="incremental",
            lookback_days=5,
            cli_start=None,
            cli_end=date(2026, 12, 15),
            summary=summary,
            require_end_date=True,
        )


@pytest.mark.parametrize(
    ("backfill", "strict", "complete_count", "query_expected", "skip_expected"),
    [
        (True, True, 2, True, True),
        (True, True, 1, True, False),
        (True, False, 2, False, False),
        (False, True, 2, False, False),
    ],
    ids=["complete-pool", "missing-bar", "unconfirmed-trading-date", "daily-sync"],
)
def test_morning_backfill_checks_target_date_before_fetching(
    monkeypatch: pytest.MonkeyPatch,
    backfill: bool,
    strict: bool,
    complete_count: int,
    query_expected: bool,
    skip_expected: bool,
) -> None:
    target = date(2026, 12, 21)
    codes = ("510300", "513050")
    conn = MagicMock()
    connection = MagicMock()
    connection.__enter__.return_value = conn
    cursor = conn.cursor.return_value.__enter__.return_value
    cursor.fetchone.return_value = {"count": complete_count}
    finish = MagicMock()
    sync = MagicMock(return_value=1)
    write_summary = MagicMock()
    monkeypatch.setattr(etf_job, "load_settings", lambda: SimpleNamespace(database_url="test"))
    monkeypatch.setattr(etf_job, "connect", lambda _url: connection)
    monkeypatch.setattr(etf_job, "resolve_pool_codes", lambda *_args: (codes, {}))
    monkeypatch.setattr(etf_job, "create_sync_run", lambda *_args, **_kwargs: 1)
    monkeypatch.setattr(etf_job, "finish_sync_run", finish)
    monkeypatch.setattr(etf_job, "_sync_full_or_incremental_one", sync)
    monkeypatch.setattr(etf_job, "resolve_effective_end", lambda _end: target)
    monkeypatch.setattr(etf_job, "write_summary", write_summary)
    monkeypatch.setattr(etf_job, "INTER_SYMBOL_DELAY_SEC", 0)
    args = etf_job.build_parser().parse_args(["--mode", "incremental"])
    args.session_date = date(2026, 12, 22)
    args.end = target
    args.backfill_prev_day = backfill
    args.require_end_date = strict

    assert etf_job.run_sync(args) == 0
    if query_expected:
        assert cursor.execute.call_args.args[1] == (list(codes), target)
    else:
        cursor.execute.assert_not_called()
    assert [call.args[1] for call in sync.call_args_list] == ([] if skip_expected else list(codes))
    summary = write_summary.call_args.args[0]
    assert summary.status == "success"
    assert summary.failure_count == 0
    assert summary.skipped_codes == (list(codes) if skip_expected else [])
    assert finish.call_args.args[2:4] == (list(codes), [])


def test_morning_alarm_sql_requires_strict_end_date_and_backfill_flag() -> None:
    """日历降级（require_end_date=false）时的早盘补数不能屏蔽下一档重试。"""
    import re
    from pathlib import Path

    migrations_dir = (
        Path(__file__).resolve().parents[1] / "src/scheduled_tasks/models/migrations"
    )
    for filename in (
        "20261108_dispatch_remaining_jobs_from_db.sql",
        "20261214_harden_db_dispatch_alarms.sql",
    ):
        sql = (migrations_dir / filename).read_text(encoding="utf-8")
        match = re.search(
            r"create or replace function private\.dispatch_etf_kline_morning\(\).*?\$\$;",
            sql,
            re.S,
        )
        assert match is not None, f"missing dispatch_etf_kline_morning in {filename}"
        body = match.group(0)
        assert "meta->>'session_date' = to_char(session_day, 'YYYY-MM-DD')" in body
        assert "meta->>'backfill_prev_day'" in body
        assert "meta->>'require_end_date'" in body
        assert "meta->>'codes_source'" in body
