"""红色火箭 ETF 日 K 主同步单元测试（不连远端）。"""

from __future__ import annotations

import re
from datetime import date, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock
from zoneinfo import ZoneInfo

import pytest

from scheduled_tasks.etf.hongsehuojian_client import (
    ADJUST_NONE,
    ADJUST_QFQ,
    HongsehuojianTruncationError,
    build_adj_only,
    fetch_anchor_close_qfq,
    fetch_etf_daily_bundle,
    fetch_kline_history,
    is_flat_zero_volume_bar,
)
from scheduled_tasks.jobs import sync_etf_kline_hongsehuojian as etf_job
from scheduled_tasks.jobs.sync_etf_kline_hongsehuojian import (
    SyncSummary,
    _compute_max_bars,
    _needs_adj_refresh,
    _sync_adj_check_one,
    _sync_full_or_incremental_one,
    parse_codes_arg,
    resolve_effective_end,
    resolve_pool_codes,
)


def _bar(
    td: date,
    *,
    etf_code: str = "510300",
    open_: float = 4.0,
    high: float = 4.1,
    low: float = 3.9,
    close: float = 4.05,
    volume: float = 1000.0,
    open_qfq: float | None = None,
    high_qfq: float | None = None,
    low_qfq: float | None = None,
    close_qfq: float | None = None,
) -> dict:
    return {
        "etf_code": etf_code,
        "trade_date": td,
        "open": open_,
        "high": high,
        "low": low,
        "close": close,
        "volume": volume,
        "open_qfq": open_ if open_qfq is None else open_qfq,
        "high_qfq": high if high_qfq is None else high_qfq,
        "low_qfq": low if low_qfq is None else low_qfq,
        "close_qfq": close if close_qfq is None else close_qfq,
        "price_source": "hongsehuojian",
    }


def test_build_adj_only_shape_and_preserves_flat_zero_volume_rows() -> None:
    """build_adj_only 与主写口径一致，保留完整平盘零量行，避免与窗口覆盖校验冲突。"""
    rows = [
        _bar(
            date(2026, 12, 17),
            open_=4.078,
            high=4.09,
            low=4.062,
            close=4.069,
            volume=16426022.0,
        ),
        _bar(
            date(2026, 12, 18),
            open_=4.0694,
            high=4.0694,
            low=4.0694,
            close=4.0694,
            volume=0.0,
        ),
        _bar(
            date(2026, 12, 22),
            open_=4.032,
            high=4.032,
            low=4.032,
            close=4.032,
            volume=10.0,
        ),
    ]
    adj_rows = build_adj_only(rows)
    assert [r["trade_date"] for r in adj_rows] == [
        date(2026, 12, 17),
        date(2026, 12, 18),
        date(2026, 12, 22),
    ]
    assert set(adj_rows[0]) == {
        "etf_code",
        "trade_date",
        "open_qfq",
        "high_qfq",
        "low_qfq",
        "close_qfq",
    }
    assert is_flat_zero_volume_bar(rows[1])
    assert not is_flat_zero_volume_bar(rows[2])


def test_fetch_kline_history_short_page_probes_earlier_bars(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """翻页遇短页时须向 earliest-1d 探针确认：无更早则结束，有更早则报截断。"""
    monkeypatch.setattr("scheduled_tasks.etf.hongsehuojian_client.DEFAULT_PAGE_DELAY_SEC", 0)

    # Case 1: 短页后探针为空 → 正常结束
    calls_ok: list[tuple[date, int]] = []

    def _fake_ok(_sec: str, *, begin: date, count: int, **_k: object) -> list[dict]:
        calls_ok.append((begin, count))
        if begin == date(2026, 12, 25):
            return [{"tradeDate": "2026-12-25", "close": "1.0"}]
        return []

    monkeypatch.setattr("scheduled_tasks.etf.hongsehuojian_client.fetch_kline_page", _fake_ok)
    res = fetch_kline_history("563360.SH", end=date(2026, 12, 25), page_count=2000)
    assert len(res) == 1
    assert calls_ok == [(date(2026, 12, 25), -2000), (date(2026, 12, 24), -5)]

    # Case 2: 短页后探针仍有更早历史 → 报截断异常
    def _fake_truncated(_sec: str, *, begin: date, count: int, **_k: object) -> list[dict]:
        if begin == date(2026, 12, 25):
            return [{"tradeDate": "2026-12-25", "close": "1.0"}]
        return [{"tradeDate": "2026-12-24", "close": "1.0"}]

    monkeypatch.setattr(
        "scheduled_tasks.etf.hongsehuojian_client.fetch_kline_page",
        _fake_truncated,
    )
    with pytest.raises(HongsehuojianTruncationError, match="earlier bars exist"):
        fetch_kline_history("563360.SH", end=date(2026, 12, 25), page_count=2000)


def test_fetch_kline_history_empty_continuation_page_raises(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """首屏为空正常返回空；但满页后的续页为空必为异常截断。"""
    monkeypatch.setattr("scheduled_tasks.etf.hongsehuojian_client.DEFAULT_PAGE_DELAY_SEC", 0)

    monkeypatch.setattr(
        "scheduled_tasks.etf.hongsehuojian_client.fetch_kline_page",
        lambda *_a, **_k: [],
    )
    assert fetch_kline_history("563360.SH", end=date(2026, 12, 25), page_count=2) == []

    def _full_then_empty(_sec: str, *, begin: date, **_k: object) -> list[dict]:
        if begin == date(2026, 12, 25):
            return [
                {"tradeDate": "2026-12-25", "close": "1.0"},
                {"tradeDate": "2026-12-24", "close": "1.0"},
            ]
        return []

    monkeypatch.setattr(
        "scheduled_tasks.etf.hongsehuojian_client.fetch_kline_page",
        _full_then_empty,
    )
    with pytest.raises(HongsehuojianTruncationError, match="empty continuation page"):
        fetch_kline_history("563360.SH", end=date(2026, 12, 25), page_count=2)


def test_fetch_etf_daily_bundle_accepts_zero_or_negative_qfq(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """长期分红后前复权价为 0 或负时不应误判为缺日。"""
    monkeypatch.setattr("scheduled_tasks.etf.hongsehuojian_client.DEFAULT_PAGE_DELAY_SEC", 0)

    def _fake_history(_sec: str, *, adjust: str, **_k: object) -> list[dict]:
        if adjust == ADJUST_NONE:
            return [
                {
                    "tradeDate": "2015-01-05",
                    "open": "1.0",
                    "high": "1.1",
                    "low": "0.9",
                    "close": "1.0",
                },
                {
                    "tradeDate": "2015-01-06",
                    "open": "1.0",
                    "high": "1.1",
                    "low": "0.9",
                    "close": "1.0",
                },
            ]
        return [
            {
                "tradeDate": "2015-01-05",
                "open": "-0.1",
                "high": "0.0",
                "low": "-0.2",
                "close": "-0.05",
            },
            {
                "tradeDate": "2015-01-06",
                "open": "0.0",
                "high": "0.05",
                "low": "-0.05",
                "close": "0.0",
            },
        ]

    monkeypatch.setattr(
        "scheduled_tasks.etf.hongsehuojian_client.fetch_kline_history",
        _fake_history,
    )
    rows = fetch_etf_daily_bundle("510300", end=date(2015, 1, 6), require_qfq_complete=True)
    assert len(rows) == 2
    assert rows[0]["close_qfq"] == pytest.approx(-0.05)
    assert rows[1]["close_qfq"] == pytest.approx(0.0)


def test_build_adj_only_rejects_partial_missing_qfq() -> None:
    """任一 qfq OHLC 缺失必须报错，避免 COALESCE 静默保留旧值。"""
    bad = _bar(date(2026, 12, 25))
    bad["open_qfq"] = None
    with pytest.raises(HongsehuojianTruncationError, match="missing open_qfq"):
        build_adj_only([bad])


def test_fetch_etf_daily_bundle_serial_and_guards_truncation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """require_qfq_complete=True 时，raw 与 qfq 日期集合不一致必须报错。"""
    calls: list[str] = []

    def _fake_history(
        _sec: str,
        *,
        adjust: str,
        **_kwargs: object,
    ) -> list[dict]:
        calls.append(adjust)
        if adjust == ADJUST_NONE:
            return [
                {"tradeDate": "2026-12-24", "open": "1", "high": "1", "low": "1", "close": "1"},
                {"tradeDate": "2026-12-25", "open": "1", "high": "1", "low": "1", "close": "1"},
            ]
        return [{"tradeDate": "2026-12-25", "open": "1", "high": "1", "low": "1", "close": "1"}]

    monkeypatch.setattr(
        "scheduled_tasks.etf.hongsehuojian_client.fetch_kline_history",
        _fake_history,
    )
    monkeypatch.setattr("scheduled_tasks.etf.hongsehuojian_client.DEFAULT_PAGE_DELAY_SEC", 0)
    monkeypatch.setattr("scheduled_tasks.etf.hongsehuojian_client.time.sleep", lambda _s: None)

    with pytest.raises(HongsehuojianTruncationError, match="raw/qfq dates mismatch"):
        fetch_etf_daily_bundle("513100", end=date(2026, 12, 25), require_qfq_complete=True)
    # 串行调用，仅整组重试 2 次（共 4 次 history 调用）
    assert calls == [ADJUST_NONE, ADJUST_QFQ, ADJUST_NONE, ADJUST_QFQ]


def test_fetch_etf_daily_bundle_does_not_amplify_network_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """底层网络错误不走外层截断重试，避免超时预算放大。"""
    attempts = 0

    def _fail_net(*_a: object, **_k: object) -> list[dict]:
        nonlocal attempts
        attempts += 1
        raise RuntimeError("hongsehuojian network error: timed out")

    monkeypatch.setattr(
        "scheduled_tasks.etf.hongsehuojian_client.fetch_kline_history",
        _fail_net,
    )
    with pytest.raises(RuntimeError, match="network error"):
        fetch_etf_daily_bundle("513100", end=date(2026, 12, 25), require_qfq_complete=True)
    assert attempts == 1


def test_fetch_anchor_close_qfq_hits_exact_date(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "scheduled_tasks.etf.hongsehuojian_client.fetch_kline_page",
        lambda *_a, **_k: [
            {"tradeDate": "2024-10-15", "close": "0.996"},
            {"tradeDate": "2024-10-16", "close": "0.984"},
        ],
    )
    assert fetch_anchor_close_qfq("563360", date(2024, 10, 15)) == pytest.approx(0.996)
    assert fetch_anchor_close_qfq("563360", date(2024, 10, 14)) is None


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
        "scheduled_tasks.jobs.sync_etf_kline_hongsehuojian.fetch_etf_pool",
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
        "scheduled_tasks.jobs.sync_etf_kline_hongsehuojian.fetch_etf_pool",
        lambda *_a, **_k: rows,
    )

    with pytest.raises(RuntimeError, match="expected 20 etf codes"):
        resolve_pool_codes(MagicMock(), None)


def test_needs_adj_refresh_epsilon() -> None:
    assert _needs_adj_refresh(None, 1.0, 0.001) is True
    assert _needs_adj_refresh(100.0, 100.05, 0.001) is False
    assert _needs_adj_refresh(100.0, 100.2, 0.001) is True


def test_compute_max_bars() -> None:
    assert _compute_max_bars(
        mode="full", last_date=date(2026, 12, 25), start=date(2004, 1, 1), end=date(2026, 12, 25)
    ) is None
    assert _compute_max_bars(
        mode="incremental", last_date=None, start=date(2004, 1, 1), end=date(2026, 12, 25)
    ) is None
    assert _compute_max_bars(
        mode="incremental",
        last_date=date(2026, 12, 24),
        start=date(2026, 12, 19),
        end=date(2026, 12, 25),
    ) == 17
    assert _compute_max_bars(
        mode="incremental",
        last_date=date(2025, 1, 1),
        start=date(2024, 12, 27),
        end=date(2026, 12, 25),
    ) is None


def test_incremental_empty_kline_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    """有效区间内空 K 线必须失败，不能记 success。"""
    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_etf_kline_hongsehuojian.get_etf_max_trade_date",
        lambda *_a, **_k: date(2024, 6, 1),
    )
    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_etf_kline_hongsehuojian.fetch_etf_trade_dates_in_range",
        lambda *_a, **_k: set(),
    )
    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_etf_kline_hongsehuojian.fetch_etf_daily_bundle",
        lambda *_a, **_k: [],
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


def test_full_and_incremental_reject_missing_existing_db_dates(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """窗口内漏掉哪怕少数库内已有交易日（如 950/1000 或只返单日），必须报截断错。"""
    d1 = date(2026, 12, 23)
    d2 = date(2026, 12, 24)
    d3 = date(2026, 12, 25)
    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_etf_kline_hongsehuojian.get_etf_max_trade_date",
        lambda *_a, **_k: d2,
    )
    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_etf_kline_hongsehuojian.fetch_etf_trade_dates_in_range",
        lambda *_a, **_k: {d1, d2},
    )
    # 远端只返回 d3，漏掉窗口内已有 d1/d2
    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_etf_kline_hongsehuojian.fetch_etf_daily_bundle",
        lambda *_a, **_k: [_bar(d3)],
    )
    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_etf_kline_hongsehuojian.expected_ashare_trading_days",
        lambda *_a, **_k: {d3},
    )
    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_etf_kline_hongsehuojian.time.sleep",
        lambda _s: None,
    )
    for mode in ("full", "incremental"):
        summary = SyncSummary(mode=mode)
        with pytest.raises(HongsehuojianTruncationError, match="possible hongsehuojian truncation"):
            _sync_full_or_incremental_one(
                MagicMock(),
                "513100",
                mode=mode,
                lookback_days=5,
                cli_start=None,
                cli_end=d3,
                summary=summary,
                require_end_date=(mode == "incremental"),
            )


def test_strict_incremental_rejects_missing_middle_trading_days(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """严格增量库截至 12-21、目标 12-25，只返 12-21 和 12-25 漏掉中间交易日必须报错。"""
    d21 = date(2026, 12, 21)
    d22 = date(2026, 12, 22)
    d23 = date(2026, 12, 23)
    d24 = date(2026, 12, 24)
    d25 = date(2026, 12, 25)
    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_etf_kline_hongsehuojian.get_etf_max_trade_date",
        lambda *_a, **_k: d21,
    )
    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_etf_kline_hongsehuojian.fetch_etf_trade_dates_in_range",
        lambda *_a, **_k: {d21},
    )
    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_etf_kline_hongsehuojian.expected_ashare_trading_days",
        lambda *_a, **_k: {d22, d23, d24, d25},
    )
    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_etf_kline_hongsehuojian.fetch_etf_daily_bundle",
        lambda *_a, **_k: [_bar(d21), _bar(d25)],
    )
    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_etf_kline_hongsehuojian.time.sleep",
        lambda _s: None,
    )
    summary = SyncSummary(mode="incremental")
    with pytest.raises(HongsehuojianTruncationError, match="missing 3 existing db dates"):
        _sync_full_or_incremental_one(
            MagicMock(),
            "513100",
            mode="incremental",
            lookback_days=5,
            cli_start=None,
            cli_end=d25,
            summary=summary,
            require_end_date=True,
        )


def test_expected_ashare_trading_days_trusts_holiday_cn_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """严格增量仅信任 holiday-cn 完备日历；不可用时直接失败，不回退不完备的行情序列。"""
    from scheduled_tasks.market.ashare_trading_day import expected_ashare_trading_days

    # 1. holiday-cn 正常：准确排除周末与法定节假日，并按年缓存
    calls: list[int] = []

    def _ok_off_days(year: int) -> set[date]:
        calls.append(year)
        return {date(2026, 12, 23)}  # 模拟 12-23 放假

    monkeypatch.setattr(
        "scheduled_tasks.market.ashare_trading_day.fetch_holiday_cn_off_days",
        _ok_off_days,
    )
    cache: dict[int, set[date]] = {}
    got = expected_ashare_trading_days(
        date(2026, 12, 21), date(2026, 12, 27), off_days_by_year=cache
    )
    assert got == {
        date(2026, 12, 21),
        date(2026, 12, 22),
        date(2026, 12, 24),
        date(2026, 12, 25),
    }
    assert calls == [2026]

    # 2. holiday-cn 不可用：直接抛错，不调用腾讯备源
    tencent_called = False

    def _should_not_call(*_a: object, **_k: object) -> set[date]:
        nonlocal tencent_called
        tencent_called = True
        return {date(2026, 12, 21), date(2026, 12, 25)}

    monkeypatch.setattr(
        "scheduled_tasks.market.ashare_trading_day.fetch_holiday_cn_off_days",
        lambda _y: (_ for _ in ()).throw(TimeoutError("holiday-cn down")),
    )
    monkeypatch.setattr(
        "scheduled_tasks.market.ashare_trading_day.fetch_tencent_index_trade_dates",
        _should_not_call,
    )
    with pytest.raises(RuntimeError, match="via holiday-cn"):
        expected_ashare_trading_days(date(2026, 12, 21), date(2026, 12, 25))
    assert tencent_called is False


def test_coverage_truncation_retries_once_and_recovers(monkeypatch: pytest.MonkeyPatch) -> None:
    """瞬时双路截断在有界重试后拿到完整窗口，应正常恢复成功。"""
    d1 = date(2026, 12, 24)
    d2 = date(2026, 12, 25)
    calls = 0

    def _flaky_bundle(*_a: object, **_k: object) -> list[dict]:
        nonlocal calls
        calls += 1
        if calls == 1:
            return [_bar(d2)]  # 首次缺 d1
        return [_bar(d1), _bar(d2)]

    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_etf_kline_hongsehuojian.get_etf_max_trade_date",
        lambda *_a, **_k: d1,
    )
    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_etf_kline_hongsehuojian.fetch_etf_trade_dates_in_range",
        lambda *_a, **_k: {d1},
    )
    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_etf_kline_hongsehuojian.expected_ashare_trading_days",
        lambda *_a, **_k: {d2},
    )
    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_etf_kline_hongsehuojian.fetch_etf_daily_bundle",
        _flaky_bundle,
    )
    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_etf_kline_hongsehuojian.upsert_etf_daily_bars",
        lambda _c, batch: len(batch),
    )
    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_etf_kline_hongsehuojian.time.sleep",
        lambda _s: None,
    )

    summary = SyncSummary(mode="incremental")
    written = _sync_full_or_incremental_one(
        MagicMock(),
        "513100",
        mode="incremental",
        lookback_days=5,
        cli_start=None,
        cli_end=d2,
        summary=summary,
        require_end_date=True,
    )
    assert written == 2
    assert calls == 2


def test_full_allows_new_etf_with_fewer_than_200_bars(monkeypatch: pytest.MonkeyPatch) -> None:
    """新上市不足 200 天的合法 ETF（库内为空）在 full 模式下不应被误杀。"""
    bars = [_bar(date(2026, 12, 24)), _bar(date(2026, 12, 25))]
    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_etf_kline_hongsehuojian.get_etf_max_trade_date",
        lambda *_a, **_k: None,
    )
    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_etf_kline_hongsehuojian.fetch_etf_trade_dates_in_range",
        lambda *_a, **_k: set(),
    )
    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_etf_kline_hongsehuojian.fetch_etf_daily_bundle",
        lambda *_a, **_k: bars,
    )
    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_etf_kline_hongsehuojian.upsert_etf_daily_bars",
        lambda _c, batch: len(batch),
    )
    summary = SyncSummary(mode="full")
    written = _sync_full_or_incremental_one(
        MagicMock(),
        "563360",
        mode="full",
        lookback_days=5,
        cli_start=None,
        cli_end=date(2026, 12, 25),
        summary=summary,
    )
    assert written == 2


def test_adj_check_refreshes_qfq_and_records_partial_gap(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """adj_check 仅刷新 qfq；缺口日期只记提示，已有行照常刷新。"""
    d1 = date(2024, 1, 2)
    d2 = date(2024, 1, 3)
    rows = [
        _bar(d1, open_=10.0, high=10.5, low=9.5, close=10.0, close_qfq=8.1),
        _bar(d2, open_=9.0, high=9.2, low=8.8, close=9.0, close_qfq=8.1),
    ]
    updated: list[list[dict]] = []

    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_etf_kline_hongsehuojian.count_etf_rows",
        lambda *_a, **_k: 1,
    )
    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_etf_kline_hongsehuojian.get_etf_anchor_qfq",
        lambda *_a, **_k: (d1, 9.0),
    )
    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_etf_kline_hongsehuojian.fetch_anchor_close_qfq",
        lambda *_a, **_k: 8.1,
    )
    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_etf_kline_hongsehuojian.fetch_etf_trade_dates_in_range",
        lambda *_a, **_k: {d1},
    )
    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_etf_kline_hongsehuojian.expected_ashare_trading_days",
        lambda *_a, **_k: {d2},
    )
    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_etf_kline_hongsehuojian.fetch_etf_daily_bundle",
        lambda *_a, **_k: rows,
    )
    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_etf_kline_hongsehuojian.existing_trade_dates",
        lambda *_a, **_k: {d1},
    )

    def _capture_update(_conn: object, batch: object) -> int:
        updated.append(list(batch))  # type: ignore[arg-type]
        return len(updated[-1])

    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_etf_kline_hongsehuojian.update_etf_adj_columns",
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


def test_upsert_etf_daily_bars_skips_official_locked_sources() -> None:
    from scheduled_tasks.db import upsert_etf_daily_bars

    conn = MagicMock()
    cur = MagicMock()
    conn.cursor.return_value.__enter__.return_value = cur
    n = upsert_etf_daily_bars(
        conn,
        [_bar(date(2026, 7, 20), etf_code="512170")],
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
    rows = [
        _bar(date(2026, 12, 14)),
        _bar(date(2026, 12, 15), close=4.07),
    ]
    written: list[dict] = []

    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_etf_kline_hongsehuojian.get_etf_max_trade_date",
        lambda *_a, **_k: date(2026, 12, 11),
    )
    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_etf_kline_hongsehuojian.fetch_etf_trade_dates_in_range",
        lambda *_a, **_k: set(),
    )
    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_etf_kline_hongsehuojian.fetch_etf_daily_bundle",
        lambda *_a, **_k: rows,
    )

    def _capture(_conn: object, batch: list[dict]) -> int:
        written.extend(batch)
        return len(batch)

    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_etf_kline_hongsehuojian.upsert_etf_daily_bars",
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
    rows = [_bar(date(2026, 12, 11))]
    conn = MagicMock()
    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_etf_kline_hongsehuojian.get_etf_max_trade_date",
        lambda *_a, **_k: date(2026, 12, 10),
    )
    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_etf_kline_hongsehuojian.fetch_etf_trade_dates_in_range",
        lambda *_a, **_k: set(),
    )
    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_etf_kline_hongsehuojian.expected_ashare_trading_days",
        lambda *_a, **_k: set(),
    )
    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_etf_kline_hongsehuojian.fetch_etf_daily_bundle",
        lambda *_a, **_k: rows,
    )
    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_etf_kline_hongsehuojian.upsert_etf_daily_bars",
        lambda _c, batch: len(batch),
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
    assert conn.commit.call_count == 2


def test_incremental_backfill_earlier_end_recomputes_window_instead_of_skipping(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """库内已有 12-14 时严格回补 11-30，必须按 11-30 重算窗口拉取而非 0 拉取跳过。"""
    seen_calls: list[tuple[date | None, int | None]] = []
    rows = [_bar(date(2026, 11, 30), close=3.95)]

    def _fake_fetch(_code: str, *, end: date | None = None, max_bars: int | None = None, **_k):
        seen_calls.append((end, max_bars))
        return rows

    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_etf_kline_hongsehuojian.get_etf_max_trade_date",
        lambda *_a, **_k: date(2026, 12, 14),
    )
    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_etf_kline_hongsehuojian.fetch_etf_trade_dates_in_range",
        lambda *_a, **_k: {date(2026, 11, 30)},
    )
    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_etf_kline_hongsehuojian.fetch_etf_daily_bundle",
        _fake_fetch,
    )
    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_etf_kline_hongsehuojian.upsert_etf_daily_bars",
        lambda _c, batch: len(batch),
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
    assert seen_calls == [(date(2026, 11, 30), 16)]


def test_incremental_strict_mode_rejects_unclosed_intraday_target(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """盘中 09:40 严格请求当天收盘时，不能被 15:05 封顶绕过并报成功。"""
    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_etf_kline_hongsehuojian.get_etf_max_trade_date",
        lambda *_a, **_k: date(2026, 12, 14),
    )
    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_etf_kline_hongsehuojian.fetch_etf_trade_dates_in_range",
        lambda *_a, **_k: {date(2026, 11, 30)},
    )
    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_etf_kline_hongsehuojian.resolve_effective_end",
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


def test_morning_and_adj_alarm_sql_match_hongsehuojian_job_name() -> None:
    """最新闹钟迁移必须指向 sync_etf_kline_hongsehuojian 且保留严格判停条件。"""
    migrations_dir = (
        Path(__file__).resolve().parents[1] / "src/scheduled_tasks/models/migrations"
    )
    latest = (
        migrations_dir / "20261227_switch_etf_kline_job_to_hongsehuojian.sql"
    ).read_text(encoding="utf-8")

    morning = re.search(
        r"create or replace function private\.dispatch_etf_kline_morning\(\).*?\$\$;",
        latest,
        re.S,
    )
    assert morning is not None
    morning_body = morning.group(0)
    assert "job_name = 'sync_etf_kline_hongsehuojian'" in morning_body
    assert "meta->>'session_date' = to_char(session_day, 'YYYY-MM-DD')" in morning_body
    assert "meta->>'backfill_prev_day'" in morning_body
    assert "meta->>'require_end_date'" in morning_body
    assert "meta->>'codes_source'" in morning_body

    adj = re.search(
        r"create or replace function private\.dispatch_etf_adj_check\(\).*?\$\$;",
        latest,
        re.S,
    )
    assert adj is not None
    assert "job_name = 'sync_etf_kline_hongsehuojian'" in adj.group(0)
