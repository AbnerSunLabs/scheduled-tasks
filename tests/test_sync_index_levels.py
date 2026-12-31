"""跟踪指数收盘落库：中证走官网 perf，港股/创业板走红色火箭，离岸汇率走新浪。"""

from __future__ import annotations

import re
from datetime import date, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from scheduled_tasks.etf.sina_forex_client import parse_usdcnh_kline
from scheduled_tasks.jobs.sync_index_levels import (
    ASHARE_INDEX_CODES,
    _without_start_placeholder,
    drop_unclosed_session,
    fetch_hongsehuojian_index_closes,
    resolve_session_date,
    sync_all_index_levels,
)


def test_resolve_session_date_keeps_the_pinned_day() -> None:
    assert resolve_session_date("2026-11-06", today=date(2026, 11, 8)) == date(2026, 11, 6)


def test_resolve_session_date_uses_today_when_empty() -> None:
    assert resolve_session_date("  ", today=date(2026, 11, 8)) == date(2026, 11, 8)


def test_resolve_session_date_rejects_a_bad_day() -> None:
    with pytest.raises(RuntimeError, match="YYYY-MM-DD"):
        resolve_session_date("11-06")


def test_sina_kline_uses_the_close_after_low_and_high() -> None:
    payload = 'var x=("2026-10-26,6.6692,6.6660,6.6698,6.6676,|2026-10-23,6.6716,6.6677,6.6737,6.6690");'
    assert parse_usdcnh_kline(payload) == [
        {"trade_date": "2026-10-23", "close": 6.669},
        {"trade_date": "2026-10-26", "close": 6.6676},
    ]


def test_sina_kline_rejects_in_window_bad_or_empty_close_but_ignores_old_noise(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """新浪先按窗口裁剪再严格校验：窗外旧坏值不阻断当日；窗内空收盘/坏值须失败。"""
    from scheduled_tasks.etf.sina_forex_client import fetch_usdcnh_daily_closes

    mixed = (
        'var x=("2026-12-28,7.0,7.0,7.0,7.01,|'
        '2026-12-29,7.0,7.0,7.0,NaN,|'
        '2026-12-30,7.0,7.0,7.0,Infinity");'
    )
    with pytest.raises(RuntimeError, match="invalid close on 2026-12-29"):
        parse_usdcnh_kline(mixed)

    # 窗口外（2020-01-02）的历史坏值不得阻断当日窗口有效收盘
    old_bad_payload = (
        'var x=("2020-01-02,7.0,7.0,7.0,NaN,|'
        '2026-12-29,7.0,7.0,7.0,7.01,|'
        '2026-12-30,7.0,7.0,7.0,7.02,");'
    )
    assert fetch_usdcnh_daily_closes(
        start=date(2026, 12, 20),
        end=date(2026, 12, 30),
        http_get_text=lambda _url: old_bad_payload,
    ) == [
        {"trade_date": "2026-12-29", "close": 7.01},
        {"trade_date": "2026-12-30", "close": 7.02},
    ]

    # 当日少列截断行同样必须报错，不得静默跳过
    short_today = (
        'var x=("2026-12-29,7.0,7.0,7.0,7.01,|'
        '2026-12-30,7.0,7.0");'
    )
    with pytest.raises(RuntimeError, match="invalid close on 2026-12-30"):
        fetch_usdcnh_daily_closes(
            start=date(2026, 12, 20),
            end=date(2026, 12, 30),
            http_get_text=lambda _url: short_today,
        )

    # 当日收盘字段为空时不得静默跳过并在主流程误报成功
    empty_today_close = (
        'var x=("2026-12-29,7.0,7.0,7.0,7.01,|'
        '2026-12-30,7.0,7.0,7.0,,");'
    )
    monkeypatch.setattr(
        "scheduled_tasks.etf.sina_forex_client._http_get_text",
        lambda _url: empty_today_close,
    )
    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_index_levels.fetch_index_daily_bars",
        lambda *_a, **_k: [{"trade_date": "2026-12-30", "close": 3900.0}],
    )
    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_index_levels.fetch_hongsehuojian_index_closes",
        lambda *_a, **_k: [{"trade_date": date(2026, 12, 30), "close": 2300.0}],
    )
    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_index_levels.fetch_index_daily_price_sources_on_date",
        lambda *_a, **_k: {},
    )
    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_index_levels.fetch_sync_run_success_codes_for_session",
        lambda *_a, **_k: set(),
    )
    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_index_levels.ensure_index_row",
        lambda *_a, **_k: None,
    )
    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_index_levels.upsert_index_daily_metrics",
        lambda _conn, rows: len(rows),
    )

    class Conn:
        def commit(self) -> None:
            return None

        def rollback(self) -> None:
            return None

    summary = sync_all_index_levels(
        Conn(),
        today=date(2026, 12, 30),
        lookback_days=10,
        require_session_date=True,
    )
    assert summary.status == "partial"
    assert summary.failure_codes == ["USDCNH.OTH"]
    assert "USDCNH.OTH" not in summary.price_sources
    assert "invalid close on 2026-12-30" in summary.errors[0]["error"]


def test_drop_unclosed_session_respects_market_close_hour() -> None:
    rows = [
        {"trade_date": date(2026, 10, 27), "close": 23041.32},
        {"trade_date": date(2026, 10, 28), "close": 23066.52},
    ]
    hk = ZoneInfo("Asia/Hong_Kong")
    hk_morning = datetime(2026, 10, 28, 9, 45, tzinfo=hk)
    hk_closed = datetime(2026, 10, 28, 16, 0, tzinfo=hk)
    assert drop_unclosed_session(rows, now=hk_morning, zone=hk, close_hour=16) == rows[:1]
    assert drop_unclosed_session(rows, now=hk_closed, zone=hk, close_hour=16) == rows


def test_hongsehuojian_index_closes_drop_unclosed_session_by_market(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[str, date | None, int | None]] = []

    def fake_history(
        security_code: str,
        *,
        adjust: str = "0",
        end: date | None = None,
        max_bars: int | None = None,
    ) -> list[dict[str, Any]]:
        assert adjust == "0"
        calls.append((security_code, end, max_bars))
        return [
            {"tradeDate": "2026-12-29", "close": "3510.63"},
            {"tradeDate": "2026-12-30", "close": "3525.60"},
        ]

    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_index_levels.fetch_kline_history",
        fake_history,
    )
    # 港股 15:30 尚未收盘，必须丢弃 12-30 盘中价；16:00 收盘后保留
    hk_intraday = datetime(2026, 12, 30, 15, 30, tzinfo=ZoneInfo("Asia/Hong_Kong"))
    hk_closed = datetime(2026, 12, 30, 16, 0, tzinfo=ZoneInfo("Asia/Hong_Kong"))
    assert fetch_hongsehuojian_index_closes(
        "HSHCI.HI", start=date(2026, 12, 20), end=date(2026, 12, 30), now=hk_intraday
    ) == [{"trade_date": date(2026, 12, 29), "close": 3510.63}]
    assert len(
        fetch_hongsehuojian_index_closes(
            "HSHCI.HI", start=date(2026, 12, 20), end=date(2026, 12, 30), now=hk_closed
        )
    ) == 2

    # A 股 14:59 未收盘丢弃当天，15:00 收盘后保留
    sh_intraday = datetime(2026, 12, 30, 14, 59, tzinfo=ZoneInfo("Asia/Shanghai"))
    sh_closed = datetime(2026, 12, 30, 15, 0, tzinfo=ZoneInfo("Asia/Shanghai"))
    assert fetch_hongsehuojian_index_closes(
        "399006.SZ", start=date(2026, 12, 20), end=date(2026, 12, 30), now=sh_intraday
    ) == [{"trade_date": date(2026, 12, 29), "close": 3510.63}]
    assert len(
        fetch_hongsehuojian_index_closes(
            "399606.SZ", start=date(2026, 12, 20), end=date(2026, 12, 30), now=sh_closed
        )
    ) == 2
    assert calls[0] == ("HSHCI.HI", date(2026, 12, 30), 15)


def test_hongsehuojian_locks_clock_before_http_across_close_boundary(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """14:59:59 发起请求、15:00:01 才返回时，必须按请求开始时刻丢弃当天盘中快照。"""
    sh = ZoneInfo("Asia/Shanghai")
    current_time = [datetime(2026, 12, 30, 14, 59, 59, tzinfo=sh)]

    def slow_history(*_args: Any, **_kwargs: Any) -> list[dict[str, Any]]:
        # 模拟 HTTP 返回期间跨过 15:00 收盘边界
        current_time[0] = datetime(2026, 12, 30, 15, 0, 1, tzinfo=sh)
        return [
            {"tradeDate": "2026-12-29", "close": "2199.484"},
            {"tradeDate": "2026-12-30", "close": "2195.00"},
        ]

    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_index_levels.fetch_kline_history",
        slow_history,
    )
    rows = fetch_hongsehuojian_index_closes(
        "399006.SZ",
        start=date(2026, 12, 20),
        end=date(2026, 12, 30),
        clock_fn=lambda _zone: current_time[0],
    )
    assert rows == [{"trade_date": date(2026, 12, 29), "close": 2199.484}]


def test_hongsehuojian_index_closes_fail_when_closed_bar_is_non_finite_or_bad(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """穿透真实解析链：已收盘行若出现 NaN/Infinity/占位串，直接报错保留晚间重试机会。"""
    payload = {
        "code": "200",
        "data": {
            "columns": "tradeDate,open,high,low,close,volume",
            "items": ";".join(
                [
                    "20261228,3470,3480,3460,3474.43,100",
                    "20261230,3500,3520,3490,NaN,100",
                ]
            ),
        },
    }
    monkeypatch.setattr(
        "scheduled_tasks.etf.hongsehuojian_client._http_get_json",
        lambda _url: payload,
    )
    hk_closed = datetime(2026, 12, 30, 18, 0, tzinfo=ZoneInfo("Asia/Hong_Kong"))
    with pytest.raises(RuntimeError, match="invalid close for HSHCI.HI on 2026-12-30"):
        fetch_hongsehuojian_index_closes(
            "HSHCI.HI", start=date(2026, 12, 20), end=date(2026, 12, 30), now=hk_closed
        )

    # 盘中未收盘的当天即使出现占位串，也按未收盘丢弃、保留历史已收盘行
    hk_intraday = datetime(2026, 12, 30, 15, 30, tzinfo=ZoneInfo("Asia/Hong_Kong"))
    assert fetch_hongsehuojian_index_closes(
        "HSHCI.HI", start=date(2026, 12, 20), end=date(2026, 12, 30), now=hk_intraday
    ) == [{"trade_date": date(2026, 12, 28), "close": 3474.43}]

    all_bad = {
        "code": "200",
        "data": {
            "columns": "tradeDate,close",
            "items": "20261229,Infinity;20261230,--",
        },
    }
    monkeypatch.setattr(
        "scheduled_tasks.etf.hongsehuojian_client._http_get_json",
        lambda _url: all_bad,
    )
    with pytest.raises(RuntimeError, match="invalid close for HSHCI.HI on 2026-12-29"):
        fetch_hongsehuojian_index_closes(
            "HSHCI.HI", start=date(2026, 12, 20), end=date(2026, 12, 30), now=hk_closed
        )

    # 短行/截断行带有 tradeDate 时不得被静默丢弃：已收盘报错、盘中丢弃（含收盘已在但后续列缺失）
    for items_str in (
        "20261229,3470,3480,3460,3474.43,100;20261230,3500,3520",
        "20261229,3470,3480,3460,3474.43,100;20261230,3500,3520,3490,3515.5",
    ):
        truncated = {
            "code": "200",
            "data": {
                "columns": "tradeDate,open,high,low,close,volume",
                "items": items_str,
            },
        }
        monkeypatch.setattr(
            "scheduled_tasks.etf.hongsehuojian_client._http_get_json",
            lambda _url, _payload=truncated: _payload,
        )
        with pytest.raises(RuntimeError, match="truncated kline row for HSHCI.HI on 2026-12-30"):
            fetch_hongsehuojian_index_closes(
                "HSHCI.HI", start=date(2026, 12, 20), end=date(2026, 12, 30), now=hk_closed
            )
        assert fetch_hongsehuojian_index_closes(
            "HSHCI.HI", start=date(2026, 12, 20), end=date(2026, 12, 30), now=hk_intraday
        ) == [{"trade_date": date(2026, 12, 29), "close": 3474.43}]


def test_csindex_raw_boolean_and_non_finite_close_never_written_in_sync(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """穿透真实中证解析与同步主流程：原始回包中的 bool/Inf/NaN 收盘不得写成 1.0 或入库。"""
    written: list[dict[str, Any]] = []

    def fake_csindex_http(url: str, **_kwargs: Any) -> dict[str, Any]:
        if "indexCode=000300" in url:
            return {
                "code": "200",
                "success": True,
                "data": [
                    {"tradeDate": "20261229", "close": 3912.01},
                    {"tradeDate": "20261230", "close": True},
                    {"tradeDate": "20261230", "close": "Infinity"},
                    {"tradeDate": "20261230", "close": "NaN"},
                ],
            }
        return {
            "code": "200",
            "success": True,
            "data": [{"tradeDate": "20261230", "close": 6800.0}],
        }

    monkeypatch.setattr("scheduled_tasks.etf.csindex_client._http_get_json", fake_csindex_http)
    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_index_levels.fetch_hongsehuojian_index_closes",
        lambda _code, **_k: [{"trade_date": date(2026, 12, 30), "close": 2300.0}],
    )
    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_index_levels.fetch_usdcnh_daily_closes",
        lambda **_k: [{"trade_date": "2026-12-29", "close": 7.0}],
    )
    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_index_levels.fetch_index_daily_price_sources_on_date",
        lambda *_a, **_k: {},
    )
    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_index_levels.fetch_sync_run_success_codes_for_session",
        lambda *_a, **_k: set(),
    )
    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_index_levels.ensure_index_row",
        lambda *_a, **_k: None,
    )

    def capture(_conn: Any, rows: list[dict[str, Any]]) -> int:
        written.extend(rows)
        return len(rows)

    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_index_levels.upsert_index_daily_metrics",
        capture,
    )

    class Conn:
        def commit(self) -> None:
            return None

        def rollback(self) -> None:
            return None

    summary = sync_all_index_levels(
        Conn(),
        today=date(2026, 12, 30),
        lookback_days=10,
        require_session_date=True,
        sleep_fn=lambda _s: None,
    )
    assert summary.status == "partial"
    assert summary.failure_codes == ["000300.SH"]
    hs300_rows = [row for row in written if row["index_code"] == "000300.SH"]
    assert hs300_rows == [
        {
            "index_code": "000300.SH",
            "trade_date": "2026-12-29",
            "close": 3912.01,
            "pe_ttm": None,
            "pb": None,
            "price_source": "csindex",
            "valuation_source": None,
        }
    ]


def test_drops_close_stamped_on_the_request_start() -> None:
    rows = [
        {"trade_date": "1996-09-14", "close": 1000.0},
        {"trade_date": "2004-12-31", "close": 1000.0},
    ]
    kept = _without_start_placeholder(rows, date(1996, 9, 14))
    assert [row["trade_date"] for row in kept] == ["2004-12-31"]


def test_keeps_the_real_bar_when_the_window_starts_on_a_trading_day() -> None:
    rows = [
        {"trade_date": "2026-10-19", "close": 6800.0},
        {"trade_date": "2026-10-20", "close": 6814.0},
    ]
    kept = _without_start_placeholder(rows, date(2026, 10, 19))
    assert len(kept) == 2


def test_sync_writes_close_only_and_keeps_valuation_null(monkeypatch: pytest.MonkeyPatch) -> None:
    written: list[dict] = []

    def fake_csi(index_code: str, *, start: date, end: date, **_kwargs: Any) -> list[dict]:
        assert end >= start
        return [
            {
                "trade_date": "2026-10-20",
                "close": 6800.66 if index_code == "000905.SH" else 11630.21,
            }
        ]

    def fake_usdcnh(*, start: date, end: date) -> list[dict]:
        assert end >= start
        return [{"trade_date": "2026-10-20", "close": 6.6676}]

    def fake_hongsehuojian(index_code: str, *, start: date, end: date) -> list[dict]:
        assert end >= start
        assert index_code in {"HSI.HI", "HSHCI.HI", "399006.SZ", "399606.SZ"}
        return [{"trade_date": date(2026, 10, 20), "close": 23041.32}]

    monkeypatch.setattr("scheduled_tasks.jobs.sync_index_levels.fetch_index_daily_bars", fake_csi)
    monkeypatch.setattr("scheduled_tasks.jobs.sync_index_levels.fetch_usdcnh_daily_closes", fake_usdcnh)
    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_index_levels.fetch_hongsehuojian_index_closes",
        fake_hongsehuojian,
    )
    monkeypatch.setattr("scheduled_tasks.jobs.sync_index_levels.ensure_index_row", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_index_levels.fetch_index_daily_price_sources_on_date",
        lambda *_a, **_k: {},
    )
    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_index_levels.fetch_sync_run_success_codes_for_session",
        lambda *_a, **_k: set(),
    )

    class Conn:
        def commit(self) -> None:
            return None

        def rollback(self) -> None:
            return None

    def capture(_conn: Conn, rows: list[dict]) -> int:
        written.extend(rows)
        return len(rows)

    monkeypatch.setattr("scheduled_tasks.jobs.sync_index_levels.upsert_index_daily_metrics", capture)
    summary = sync_all_index_levels(
        Conn(),
        today=date(2026, 10, 20),
        lookback_days=10,
    )
    assert summary.status == "success"
    assert summary.success_codes == [
        "000905.SH",
        "000510.SH",
        "000922.SH",
        "399989.SZ",
        "000991.SH",
        "000990.SH",
        "000942.SH",
        "000815.SH",
        "399971.SZ",
        "000993.SH",
        "399975.SZ",
        "930955.CSI",
        "HSI.HI",
        "399006.SZ",
        "399606.SZ",
        "HSHCI.HI",
        "000300.SH",
        "000852.SH",
        "USDCNH.OTH",
    ]
    assert summary.price_sources["HSHCI.HI"] == "hongsehuojian"
    assert summary.price_sources["000300.SH"] == "csindex"
    assert summary.price_sources["USDCNH.OTH"] == "sina"
    assert {row["price_source"] for row in written} == {
        "csindex",
        "hongsehuojian",
        "sina",
    }
    outside_csindex = {"USDCNH.OTH", "HSI.HI", "HSHCI.HI", "399006.SZ", "399606.SZ"}
    assert sum(row["index_code"] not in outside_csindex for row in written) == 14
    assert all(row["pe_ttm"] is None and row["valuation_source"] is None for row in written)


def test_sync_marks_stale_ashare_index_failed_but_allows_overseas_lag(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fake_csi(index_code: str, *, start: date, end: date, **_kwargs: Any) -> list[dict]:
        del start, end
        # 000905.SH 停在前一天，其余 A 股中证指数有当天收盘
        td = "2026-10-19" if index_code == "000905.SH" else "2026-10-20"
        return [{"trade_date": td, "close": 6800.0}]

    def fake_usdcnh(*, start: date, end: date) -> list[dict]:
        del start, end
        return [{"trade_date": "2026-10-19", "close": 6.6676}]

    def fake_hongsehuojian(index_code: str, *, start: date, end: date) -> list[dict]:
        del start, end
        # 港股滞后一天属正常，A 股创业板指/创业板R 有当天收盘
        td = date(2026, 10, 20) if index_code in {"399006.SZ", "399606.SZ"} else date(2026, 10, 19)
        return [{"trade_date": td, "close": 23000.0}]

    monkeypatch.setattr("scheduled_tasks.jobs.sync_index_levels.fetch_index_daily_bars", fake_csi)
    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_index_levels.fetch_usdcnh_daily_closes",
        fake_usdcnh,
    )
    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_index_levels.fetch_hongsehuojian_index_closes",
        fake_hongsehuojian,
    )
    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_index_levels.ensure_index_row",
        lambda *_a, **_k: None,
    )
    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_index_levels.fetch_index_daily_price_sources_on_date",
        lambda *_a, **_k: {},
    )
    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_index_levels.fetch_sync_run_success_codes_for_session",
        lambda *_a, **_k: set(),
    )
    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_index_levels.upsert_index_daily_metrics",
        lambda _conn, rows: len(rows),
    )

    class Conn:
        def commit(self) -> None:
            return None

        def rollback(self) -> None:
            return None

    summary = sync_all_index_levels(
        Conn(),
        today=date(2026, 10, 20),
        lookback_days=10,
        require_session_date=True,
        sleep_fn=lambda _sec: None,
    )
    assert summary.status == "partial"
    assert summary.failure_codes == ["000905.SH"]
    assert "HSI.HI" in summary.success_codes
    assert "USDCNH.OTH" in summary.success_codes
    assert summary.latest_trade_dates["000905.SH"] == "2026-10-19"


def test_db_index_dispatch_alarm_checks_all_ashare_indices() -> None:
    migrations_dir = (
        Path(__file__).resolve().parents[1] / "src/scheduled_tasks/models/migrations"
    )
    for filename in (
        "20261108_dispatch_remaining_jobs_from_db.sql",
        "20261214_harden_db_dispatch_alarms.sql",
    ):
        sql = (migrations_dir / filename).read_text(encoding="utf-8")
        match = re.search(
            r"dispatch_index_level_sync\(\).*?expected_codes\s+constant\s+text\[\]\s*:=\s*array\[([^\]]+)\]",
            sql,
            re.S,
        )
        assert match is not None, f"missing expected_codes in {filename}"
        sql_codes = tuple(re.findall(r"'([^']+)'", match.group(1)))
        assert sql_codes == ASHARE_INDEX_CODES, f"{filename} drifted from ASHARE_INDEX_CODES"


def test_retry_run_skips_already_synced_indices_and_refreshes_hongsehuojian_close(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """定时重跑跳过当天已有同源收盘的指数与同日已成功非 A 股指数，但不能跳过估值写的 000300.SH。"""
    fetched: list[str] = []

    def fake_csi(index_code: str, *, start: date, end: date, **_kwargs: Any) -> list[dict]:
        del start, end
        fetched.append(index_code)
        return [{"trade_date": "2026-12-28", "close": 5897.71}]

    def fake_hongsehuojian(index_code: str, *, start: date, end: date) -> list[dict]:
        del start, end
        fetched.append(index_code)
        raise AssertionError(
            f"already synced hongsehuojian index should be skipped: {index_code}"
        )

    def fake_usdcnh(*, start: date, end: date) -> list[dict]:
        del start, end
        fetched.append("USDCNH.OTH")
        raise AssertionError("already synced USDCNH.OTH should be skipped")

    # 模拟 19:30 首轮已同步 18 只（只缺 000852.SH），且 000300.SH 库里仍是估值任务的 hongsehuojian
    existing = {
        "000905.SH": "csindex",
        "000510.SH": "csindex",
        "000922.SH": "csindex",
        "399989.SZ": "csindex",
        "000991.SH": "csindex",
        "000990.SH": "csindex",
        "000942.SH": "csindex",
        "000815.SH": "csindex",
        "399971.SZ": "csindex",
        "000993.SH": "csindex",
        "399975.SZ": "csindex",
        "930955.CSI": "csindex",
        "399006.SZ": "hongsehuojian",
        "399606.SZ": "hongsehuojian",
        "HSI.HI": "hongsehuojian",
        "HSHCI.HI": "hongsehuojian",
        "000300.SH": "hongsehuojian",
    }
    prior_success = {"USDCNH.OTH", "HSI.HI", "HSHCI.HI"}

    monkeypatch.setattr("scheduled_tasks.jobs.sync_index_levels.fetch_index_daily_bars", fake_csi)
    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_index_levels.fetch_hongsehuojian_index_closes",
        fake_hongsehuojian,
    )
    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_index_levels.fetch_usdcnh_daily_closes",
        fake_usdcnh,
    )
    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_index_levels.fetch_index_daily_price_sources_on_date",
        lambda *_a, **_k: existing,
    )
    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_index_levels.fetch_sync_run_success_codes_for_session",
        lambda *_a, **_k: prior_success,
    )
    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_index_levels.ensure_index_row",
        lambda *_a, **_k: None,
    )
    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_index_levels.upsert_index_daily_metrics",
        lambda _conn, rows: len(rows),
    )

    class Conn:
        def commit(self) -> None:
            return None

        def rollback(self) -> None:
            return None

    summary = sync_all_index_levels(
        Conn(),
        today=date(2026, 12, 28),
        lookback_days=10,
        require_session_date=True,
    )
    assert summary.status == "success"
    assert fetched == ["000300.SH", "000852.SH"]
    assert len(summary.success_codes) == 19
    assert len(summary.skipped_codes) == 17
    assert "000852.SH" not in summary.skipped_codes
    assert "000300.SH" not in summary.skipped_codes


def test_stale_csindex_retries_and_recovers_within_same_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """中证官网首次命旧缓存（停在 12-24）时，短退避重拉命中新节点应直接成功。"""
    calls = {"000852.SH": 0}
    sleeps: list[float] = []

    def fake_csi(index_code: str, *, start: date, end: date, **_kwargs: Any) -> list[dict]:
        del start, end
        if index_code == "000852.SH":
            calls["000852.SH"] += 1
            if calls["000852.SH"] == 1:
                return [{"trade_date": "2026-12-24", "close": 6064.37}]
            return [
                {"trade_date": "2026-12-24", "close": 6064.37},
                {"trade_date": "2026-12-28", "close": 5897.71},
            ]
        return [{"trade_date": "2026-12-28", "close": 3899.96}]

    monkeypatch.setattr("scheduled_tasks.jobs.sync_index_levels.fetch_index_daily_bars", fake_csi)
    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_index_levels.fetch_hongsehuojian_index_closes",
        lambda _code, **_k: [{"trade_date": date(2026, 12, 28), "close": 2300.0}],
    )
    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_index_levels.fetch_usdcnh_daily_closes",
        lambda **_k: [{"trade_date": "2026-12-25", "close": 7.0}],
    )
    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_index_levels.fetch_index_daily_price_sources_on_date",
        lambda *_a, **_k: {},
    )
    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_index_levels.fetch_sync_run_success_codes_for_session",
        lambda *_a, **_k: set(),
    )
    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_index_levels.ensure_index_row",
        lambda *_a, **_k: None,
    )
    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_index_levels.upsert_index_daily_metrics",
        lambda _conn, rows: len(rows),
    )

    class Conn:
        def commit(self) -> None:
            return None

        def rollback(self) -> None:
            return None

    summary = sync_all_index_levels(
        Conn(),
        today=date(2026, 12, 28),
        lookback_days=10,
        require_session_date=True,
        sleep_fn=sleeps.append,
    )
    assert summary.status == "success"
    assert calls["000852.SH"] == 2
    assert sleeps == [2.0]
    assert summary.latest_trade_dates["000852.SH"] == "2026-12-28"


def test_stale_csindex_retries_across_empty_response_and_transient_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """中证首次返回空列表，或首轮旧缓存后第一次重拉断连、第二次恢复，均必须用完重拉次数。"""
    import http.client

    calls = {"000852.SH": 0, "000300.SH": 0}
    sleeps: list[float] = []

    def fake_csi(index_code: str, *, start: date, end: date, **_kwargs: Any) -> list[dict]:
        del start, end
        if index_code == "000852.SH":
            calls["000852.SH"] += 1
            if calls["000852.SH"] == 1:
                return []  # HTTP 200 但 data 为空
            return [{"trade_date": "2026-12-28", "close": 5897.71}]
        if index_code == "000300.SH":
            calls["000300.SH"] += 1
            if calls["000300.SH"] == 1:
                return [{"trade_date": "2026-12-24", "close": 3929.50}]
            if calls["000300.SH"] == 2:
                raise http.client.RemoteDisconnected("transient drop")
            return [{"trade_date": "2026-12-28", "close": 3899.96}]
        return [{"trade_date": "2026-12-28", "close": 6800.0}]

    monkeypatch.setattr("scheduled_tasks.jobs.sync_index_levels.fetch_index_daily_bars", fake_csi)
    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_index_levels.fetch_hongsehuojian_index_closes",
        lambda _code, **_k: [{"trade_date": date(2026, 12, 28), "close": 2300.0}],
    )
    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_index_levels.fetch_usdcnh_daily_closes",
        lambda **_k: [{"trade_date": "2026-12-25", "close": 7.0}],
    )
    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_index_levels.fetch_index_daily_price_sources_on_date",
        lambda *_a, **_k: {},
    )
    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_index_levels.fetch_sync_run_success_codes_for_session",
        lambda *_a, **_k: set(),
    )
    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_index_levels.ensure_index_row",
        lambda *_a, **_k: None,
    )
    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_index_levels.upsert_index_daily_metrics",
        lambda _conn, rows: len(rows),
    )

    class Conn:
        def commit(self) -> None:
            return None

        def rollback(self) -> None:
            return None

    summary = sync_all_index_levels(
        Conn(),
        today=date(2026, 12, 28),
        lookback_days=10,
        require_session_date=True,
        sleep_fn=sleeps.append,
    )
    assert summary.status == "success"
    assert calls["000852.SH"] == 2
    assert calls["000300.SH"] == 3
    assert sleeps == [2.0, 4.0, 2.0]


def test_fetch_sync_run_success_codes_filters_require_session_date_only() -> None:
    """盘中运行不计入跳过；传入 expected_sources 时旧数据源或缺失来源的成功记录不得跳过新源。"""
    from scheduled_tasks.db import fetch_sync_run_success_codes_for_session

    executed_sql: list[str] = []

    class FakeCur:
        def execute(self, sql: str, _params: Any) -> None:
            executed_sql.append(sql)

        def fetchall(self) -> list[dict]:
            return [
                # 旧版本运行（无 price_sources 字段）
                {"success_codes": ["HSI.HI"], "price_sources": None},
                # 旧数据源运行（eastmoney）及已下线旧代码（SPX.OTH）
                {
                    "success_codes": ["SPX.OTH", "HSHCI.HI", "USDCNH.OTH"],
                    "price_sources": {
                        "SPX.OTH": "eastmoney",
                        "HSHCI.HI": "eastmoney",
                        "USDCNH.OTH": "sina",
                    },
                },
                # 新数据源运行（hongsehuojian）
                {
                    "success_codes": ["HSHCI.HI"],
                    "price_sources": {"HSHCI.HI": "hongsehuojian"},
                },
            ]

        def __enter__(self) -> FakeCur:
            return self

        def __exit__(self, *_a: Any) -> None:
            return None

    class FakeConn:
        def cursor(self) -> FakeCur:
            return FakeCur()

    codes = fetch_sync_run_success_codes_for_session(
        FakeConn(),
        "sync_index_levels",
        date(2026, 12, 30),
        expected_sources={
            "HSI.HI": "hongsehuojian",
            "HSHCI.HI": "hongsehuojian",
            "USDCNH.OTH": "sina",
        },
    )
    assert codes == {"HSHCI.HI", "USDCNH.OTH"}
    assert "require_session_date" in executed_sql[0]
    assert "post_close_session" in executed_sql[0]
    assert "price_sources" in executed_sql[0]


def test_is_post_close_session_blocks_intraday_manual_run_with_today_date() -> None:
    """15:30 盘中手填当天日期运行不得标为 post_close_session，16:05 后及次日补跑才为 True。"""
    from scheduled_tasks.jobs.sync_index_levels import is_post_close_session

    sh = ZoneInfo("Asia/Shanghai")
    day = date(2026, 12, 29)
    assert is_post_close_session(day, now=datetime(2026, 12, 29, 15, 30, tzinfo=sh)) is False
    assert is_post_close_session(day, now=datetime(2026, 12, 29, 16, 4, tzinfo=sh)) is False
    assert is_post_close_session(day, now=datetime(2026, 12, 29, 16, 5, tzinfo=sh)) is True
    assert is_post_close_session(day, now=datetime(2026, 12, 29, 19, 30, tzinfo=sh)) is True
    assert is_post_close_session(day, now=datetime(2026, 12, 30, 9, 0, tzinfo=sh)) is True


def test_csindex_persistent_timeout_calls_urlopen_at_most_3_times(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """穿透到底层 urlopen：中证持续超时时两层共用 3 次预算，绝不放大成 9 次。"""
    from scheduled_tasks.jobs.sync_index_levels import _fetch_closes_with_stale_retry

    urlopen_calls = 0

    def always_timeout(*_args: Any, **_kwargs: Any) -> Any:
        nonlocal urlopen_calls
        urlopen_calls += 1
        raise TimeoutError("timed out")

    monkeypatch.setattr("urllib.request.urlopen", always_timeout)
    monkeypatch.setattr("scheduled_tasks.http_retry.time.sleep", lambda _s: None)

    with pytest.raises(TimeoutError):
        _fetch_closes_with_stale_retry(
            "000852.SH",
            "csindex",
            start=date(2026, 12, 20),
            end=date(2026, 12, 28),
            session_day=date(2026, 12, 28),
            require_session_date=True,
            stale_retries=2,
            retry_base_sec=0.0,
            sleep_fn=lambda _s: None,
        )
    assert urlopen_calls == 3


def test_stale_csindex_preserves_trailing_network_error_in_message(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """首次拿到旧数据后两次重拉超时，既保留历史行写库又在报错中保留尾部网络异常。"""
    calls = {"000852.SH": 0}

    def fake_csi(index_code: str, *, start: date, end: date, **_kwargs: Any) -> list[dict]:
        del start, end
        if index_code == "000852.SH":
            calls["000852.SH"] += 1
            if calls["000852.SH"] == 1:
                return [{"trade_date": "2026-12-24", "close": 6064.37}]
            raise TimeoutError("csindex read timed out")
        return [{"trade_date": "2026-12-28", "close": 3899.96}]

    monkeypatch.setattr("scheduled_tasks.jobs.sync_index_levels.fetch_index_daily_bars", fake_csi)
    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_index_levels.fetch_hongsehuojian_index_closes",
        lambda _code, **_k: [{"trade_date": date(2026, 12, 28), "close": 2300.0}],
    )
    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_index_levels.fetch_usdcnh_daily_closes",
        lambda **_k: [{"trade_date": "2026-12-25", "close": 7.0}],
    )
    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_index_levels.fetch_index_daily_price_sources_on_date",
        lambda *_a, **_k: {},
    )
    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_index_levels.fetch_sync_run_success_codes_for_session",
        lambda *_a, **_k: set(),
    )
    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_index_levels.ensure_index_row",
        lambda *_a, **_k: None,
    )
    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_index_levels.upsert_index_daily_metrics",
        lambda _conn, rows: len(rows),
    )

    class Conn:
        def commit(self) -> None:
            return None

        def rollback(self) -> None:
            return None

    summary = sync_all_index_levels(
        Conn(),
        today=date(2026, 12, 28),
        lookback_days=10,
        require_session_date=True,
        sleep_fn=lambda _s: None,
    )
    assert summary.status == "partial"
    assert summary.failure_codes == ["000852.SH"]
    assert summary.row_counts["000852.SH"] == 1
    assert "last_retry_error=csindex read timed out" in summary.errors[0]["error"]


def _load_strip_sql_comments() -> Any:
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "_alarm_slots_helper", Path(__file__).with_name("test_alarm_slots.py")
    )
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.strip_sql_comments


def test_latest_index_dispatch_migration_matches_all_index_level_specs() -> None:
    """最新 dispatch_index_level_sync 迁移须与 INDEX_LEVEL_SPECS 19 只标的及源一致。"""
    from scheduled_tasks.jobs.sync_index_levels import INDEX_LEVEL_SPECS, is_ashare_index

    strip_sql_comments = _load_strip_sql_comments()

    migrations_dir = (
        Path(__file__).resolve().parents[1] / "src/scheduled_tasks/models/migrations"
    )
    fn_pattern = re.compile(
        r"create\s+or\s+replace\s+function\s+private\.dispatch_index_level_sync\(\)(.*?)\$\$;",
        re.S | re.I,
    )
    latest_body: str | None = None
    for path in sorted(migrations_dir.glob("*.sql")):
        cleaned = strip_sql_comments(path.read_text(encoding="utf-8"))
        match = fn_pattern.search(cleaned)
        if match is not None:
            latest_body = match.group(1)
    assert latest_body is not None
    body = latest_body

    csi_match = re.search(r"csindex_ashare_codes.*?array\[([^\]]+)\]", body, re.S)
    hs_match = re.search(r"hongsehuojian_ashare_codes.*?array\[([^\]]+)\]", body, re.S)
    non_match = re.search(r"non_ashare_specs.*?array\[(.*?)\];", body, re.S)
    assert csi_match and hs_match and non_match

    sql_csi = tuple(re.findall(r"'([^']+)'", csi_match.group(1)))
    sql_hs = tuple(re.findall(r"'([^']+)'", hs_match.group(1)))
    sql_non = tuple(re.findall(r"array\['([^']+)',\s*'([^']+)'\]", non_match.group(1)))

    expected_csi = tuple(
        code for code, _, _, src in INDEX_LEVEL_SPECS if is_ashare_index(code) and src == "csindex"
    )
    expected_hs = tuple(
        code
        for code, _, _, src in INDEX_LEVEL_SPECS
        if is_ashare_index(code) and src == "hongsehuojian"
    )
    expected_non = tuple(
        (code, src) for code, _, _, src in INDEX_LEVEL_SPECS if not is_ashare_index(code)
    )
    assert sql_csi == expected_csi
    assert sql_hs == expected_hs
    assert sql_non == expected_non
    assert "price_source = 'csindex'" in body
    assert "price_source = 'hongsehuojian'" in body
    assert "require_session_date" in body
    assert "post_close_session" in body
    assert "r.meta->'price_sources'->>spec.code = spec.expected_source" in body
    assert "m_conflict.price_source is distinct from spec.expected_source" in body


def test_non_ashare_conflicting_today_source_is_not_skipped_by_prior_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """当日已有错源非空收盘（如东财）时，即使同日有新源成功记录也必须重新同步覆盖。"""
    fetched: list[str] = []

    def fake_hongsehuojian(index_code: str, *, start: date, end: date) -> list[dict[str, Any]]:
        del start, end
        fetched.append(index_code)
        return [{"trade_date": date(2026, 12, 30), "close": 22723.81}]

    existing = {
        "000905.SH": "csindex",
        "000510.SH": "csindex",
        "000922.SH": "csindex",
        "399989.SZ": "csindex",
        "000991.SH": "csindex",
        "000990.SH": "csindex",
        "000942.SH": "csindex",
        "000815.SH": "csindex",
        "399971.SZ": "csindex",
        "000993.SH": "csindex",
        "399975.SZ": "csindex",
        "930955.CSI": "csindex",
        "000300.SH": "csindex",
        "000852.SH": "csindex",
        "399006.SZ": "hongsehuojian",
        "399606.SZ": "hongsehuojian",
        # HSI.HI 当日收盘被旧任务写成 eastmoney，存在来源冲突
        "HSI.HI": "eastmoney",
        "HSHCI.HI": "hongsehuojian",
    }
    prior_success = {"HSI.HI", "HSHCI.HI", "USDCNH.OTH"}

    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_index_levels.fetch_index_daily_bars",
        lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("csindex should be skipped")),
    )
    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_index_levels.fetch_hongsehuojian_index_closes",
        fake_hongsehuojian,
    )
    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_index_levels.fetch_usdcnh_daily_closes",
        lambda **_k: (_ for _ in ()).throw(AssertionError("usdcnh should be skipped")),
    )
    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_index_levels.fetch_index_daily_price_sources_on_date",
        lambda *_a, **_k: existing,
    )
    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_index_levels.fetch_sync_run_success_codes_for_session",
        lambda *_a, **_k: prior_success,
    )
    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_index_levels.ensure_index_row",
        lambda *_a, **_k: None,
    )
    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_index_levels.upsert_index_daily_metrics",
        lambda _conn, rows: len(rows),
    )

    class Conn:
        def commit(self) -> None:
            return None

        def rollback(self) -> None:
            return None

    summary = sync_all_index_levels(
        Conn(),
        today=date(2026, 12, 30),
        lookback_days=10,
        require_session_date=True,
    )
    assert summary.status == "success"
    assert fetched == ["HSI.HI"]
    assert "HSI.HI" not in summary.skipped_codes


def test_non_ashare_conflict_with_null_source_or_stale_refetch_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """非 A 股当日存在 NULL 或错源收盘时必须重拉；重拉仅返前一日历史行时不得误报成功。"""
    from scheduled_tasks.db import fetch_index_daily_price_sources_on_date

    # 1. 验证 DB 查询包含 price_source IS NULL 的非空收盘行
    executed_sql: list[str] = []

    class FakeCur:
        def execute(self, sql: str, _params: Any) -> None:
            executed_sql.append(sql)

        def fetchall(self) -> list[dict[str, Any]]:
            return [{"index_code": "HSI.HI", "price_source": None}]

        def __enter__(self) -> FakeCur:
            return self

        def __exit__(self, *_a: Any) -> None:
            return None

    class FakeDbConn:
        def cursor(self) -> FakeCur:
            return FakeCur()

    sources = fetch_index_daily_price_sources_on_date(
        FakeDbConn(), ["HSI.HI"], date(2026, 12, 30)
    )
    assert sources == {"HSI.HI": None}
    assert "price_source is not null" not in executed_sql[0].lower()

    # 2. 当日 HSI.HI 来源为 None 且重拉仅返回前一日（12-29）时，必须标为失败而非 success
    existing: dict[str, str | None] = {
        "000905.SH": "csindex",
        "000510.SH": "csindex",
        "000922.SH": "csindex",
        "399989.SZ": "csindex",
        "000991.SH": "csindex",
        "000990.SH": "csindex",
        "000942.SH": "csindex",
        "000815.SH": "csindex",
        "399971.SZ": "csindex",
        "000993.SH": "csindex",
        "399975.SZ": "csindex",
        "930955.CSI": "csindex",
        "000300.SH": "csindex",
        "000852.SH": "csindex",
        "399006.SZ": "hongsehuojian",
        "399606.SZ": "hongsehuojian",
        "HSI.HI": None,
        "HSHCI.HI": "hongsehuojian",
    }
    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_index_levels.fetch_index_daily_price_sources_on_date",
        lambda *_a, **_k: existing,
    )
    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_index_levels.fetch_sync_run_success_codes_for_session",
        lambda *_a, **_k: {"HSI.HI", "HSHCI.HI", "USDCNH.OTH"},
    )
    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_index_levels.fetch_hongsehuojian_index_closes",
        lambda _code, **_k: [{"trade_date": date(2026, 12, 29), "close": 22496.09}],
    )
    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_index_levels.ensure_index_row",
        lambda *_a, **_k: None,
    )
    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_index_levels.upsert_index_daily_metrics",
        lambda _conn, rows: len(rows),
    )

    class Conn:
        def commit(self) -> None:
            return None

        def rollback(self) -> None:
            return None

    summary = sync_all_index_levels(
        Conn(),
        today=date(2026, 12, 30),
        lookback_days=10,
        require_session_date=True,
    )
    assert summary.status == "partial"
    assert summary.failure_codes == ["HSI.HI"]
    assert "HSI.HI" not in summary.price_sources
    assert "conflicting price_source=None" in summary.errors[0]["error"]

    # 显式关闭跳过（skip_existing=False）时仍须识别当日来源冲突并在未覆盖时报错
    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_index_levels.fetch_index_daily_bars",
        lambda *_a, **_k: [{"trade_date": "2026-12-30", "close": 3900.0}],
    )
    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_index_levels.fetch_hongsehuojian_index_closes",
        lambda code, **_k: (
            [{"trade_date": date(2026, 12, 29), "close": 22496.09}]
            if code == "HSI.HI"
            else [{"trade_date": date(2026, 12, 30), "close": 3500.0}]
        ),
    )
    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_index_levels.fetch_usdcnh_daily_closes",
        lambda **_k: [{"trade_date": "2026-12-30", "close": 7.0}],
    )
    summary_no_skip = sync_all_index_levels(
        Conn(),
        today=date(2026, 12, 30),
        lookback_days=10,
        require_session_date=True,
        skip_existing=False,
    )
    assert summary_no_skip.status == "partial"
    assert summary_no_skip.failure_codes == ["HSI.HI"]
    assert "conflicting price_source=None" in summary_no_skip.errors[0]["error"]


def test_hongsehuojian_num_rejects_malformed_and_whitespace_values(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """共享 _num 对非空坏值及纯空白报错，行业权重缺值时拒绝残缺替换整份快照。"""
    from scheduled_tasks.etf import hongsehuojian_client as client
    from scheduled_tasks.etf.hongsehuojian_client import _num, build_etf_daily_rows

    assert _num(None) is None
    assert _num("") is None
    assert _num("12.34") == 12.34

    for bad in ("  ", "--", "NaN", "Infinity", True):
        with pytest.raises(ValueError):
            _num(bad)

    for bad_volume in ("--", "   "):
        with pytest.raises(ValueError):
            build_etf_daily_rows(
                "510300",
                raw_rows=[
                    {
                        "tradeDate": "2026-12-30",
                        "open": "4.0",
                        "high": "4.1",
                        "low": "3.9",
                        "close": "4.05",
                        "volume": bad_volume,
                    }
                ],
                qfq_rows=[],
            )

    # 行业权重任一条出现纯空白/空串/None 权重或非字典项时必须报错，不得残缺替换原完整快照
    for bad_item in (
        {"industryName": "电子", "weight": "   ", "report": "20260331"},
        {"industryName": "电子", "weight": "", "report": "20260331"},
        {"industryName": "电子", "weight": None, "report": "20260331"},
        "malformed-item",
    ):
        payloads = {
            level: {
                "latestDate": "20260331",
                "resultMap": {
                    "最新": [
                        {"industryName": "医药生物", "weight": 60.0, "report": "20260331"},
                        bad_item,
                    ]
                },
            }
            for level in (2, 3, 4)
        }
        monkeypatch.setattr(
            client,
            "_api_get",
            lambda _path, params, *, base_url="", _p=payloads: _p[int(params["industryLevel"])],
        )
        with pytest.raises((ValueError, RuntimeError)):
            client.fetch_index_industry_weights("399989.SZ")


def test_etf_strict_incremental_rejects_truncated_volume_row_without_writing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """穿透真实解析与 ETF 严格增量入口：不复权在 volume 前截断时报错且不得调用写库。"""
    from scheduled_tasks.etf.hongsehuojian_client import HongsehuojianTruncationError
    from scheduled_tasks.jobs import sync_etf_kline_hongsehuojian as etf_job

    def fake_http(url: str) -> dict[str, Any]:
        if "adjust=1" in url:
            # 前复权完整
            return {
                "code": "200",
                "data": {
                    "columns": "tradeDate,open,high,low,close,volume",
                    "items": "20261230,4.0,4.1,3.9,4.05,123456",
                },
            }
        # 不复权含完整 OHLC，但恰在 volume 列前截断
        return {
            "code": "200",
            "data": {
                "columns": "tradeDate,open,high,low,close,volume",
                "items": "20261230,4.0,4.1,3.9,4.05",
            },
        }

    upsert_calls: list[Any] = []
    monkeypatch.setattr("scheduled_tasks.etf.hongsehuojian_client._http_get_json", fake_http)
    monkeypatch.setattr("scheduled_tasks.etf.hongsehuojian_client.time.sleep", lambda _s: None)
    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_etf_kline_hongsehuojian.time.sleep",
        lambda _s: None,
    )
    monkeypatch.setattr(etf_job, "resolve_effective_end", lambda cli_end: cli_end)
    monkeypatch.setattr(etf_job, "get_etf_max_trade_date", lambda _c, _code: date(2026, 12, 30))
    monkeypatch.setattr(
        etf_job,
        "fetch_etf_trade_dates_in_range",
        lambda _c, _code, _s, _e: {date(2026, 12, 30)},
    )
    monkeypatch.setattr(
        etf_job,
        "upsert_etf_daily_bars",
        lambda _c, rows: upsert_calls.append(rows) or len(rows),
    )

    class Conn:
        def commit(self) -> None:
            return None

        def rollback(self) -> None:
            return None

    summary = etf_job.SyncSummary(mode="incremental")
    with pytest.raises(HongsehuojianTruncationError, match="truncated raw kline row"):
        etf_job._sync_full_or_incremental_one(
            Conn(),
            "510300",
            mode="incremental",
            lookback_days=5,
            cli_start=None,
            cli_end=date(2026, 12, 30),
            summary=summary,
            require_end_date=True,
        )
    assert upsert_calls == []


def test_drop_spx_513500_migration_is_transactional_and_guards_remaining_refs() -> None:
    """出池清理 513500 与 SPX.OTH 的迁移须单事务执行、严格限定代码并在残留引用时报错回滚。"""
    sql = (
        Path(__file__).resolve().parents[1]
        / "src/scheduled_tasks/models/migrations/20261230_drop_spx_513500.sql"
    ).read_text(encoding="utf-8")
    low = sql.lower()
    assert "begin;" in low and "commit;" in low
    assert "delete from public.etf_pool\nwhere etf_code = '513500';" in low
    assert "delete from public.etf_daily\nwhere etf_code = '513500';" in low
    assert "raise exception 'cannot drop spx.oth" in low
    assert "delete from public.index_valuation\nwhere tracking_index_code = 'spx.oth';" in low
    assert "delete from public.indices\nwhere code = 'spx.oth';" in low


def test_write_entrypoints_block_retired_513500_and_spx() -> None:
    """已下线的 513500 与 SPX.OTH 在全部显式写入入口均须被直接拒绝，防止清库后回写。"""
    from scheduled_tasks.jobs import (
        sync_etf_kline_hongsehuojian,
        sync_hongsehuojian_fill_validate,
        sync_official_cross_check,
    )

    with pytest.raises(ValueError, match="excluded"):
        sync_etf_kline_hongsehuojian.parse_codes_arg("513500")
    with pytest.raises(ValueError, match="retired etf_code"):
        sync_hongsehuojian_fill_validate.run(etf_code="513500", index_code="000300.SH")
    with pytest.raises(ValueError, match="retired index_code"):
        sync_hongsehuojian_fill_validate.run(
            etf_code="510300", index_code="SPX.OTH", mode="valuation-only"
        )
    with pytest.raises(ValueError, match="retired etf_code"):
        sync_official_cross_check.run(etf_code="513500", skip_index=True)
    with pytest.raises(ValueError, match="retired index_code"):
        sync_official_cross_check.run(etf_code="510300", index_code="SPX.OTH")
