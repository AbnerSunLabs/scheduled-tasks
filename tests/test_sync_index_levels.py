"""跟踪指数收盘落库：中证走官网 perf，港股/创业板走红色火箭，标普走腾讯，离岸汇率走新浪。"""

from __future__ import annotations

import re
from datetime import date, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from scheduled_tasks.etf.sina_forex_client import parse_usdcnh_kline
from scheduled_tasks.etf.tencent_index_client import (
    drop_unclosed_session,
    fetch_tencent_index_closes,
    parse_tencent_klines,
)
from scheduled_tasks.jobs.sync_index_levels import (
    ASHARE_INDEX_CODES,
    _without_start_placeholder,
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


def test_tencent_kline_parses_close_and_drops_unclosed_session() -> None:
    rows = parse_tencent_klines(
        {
            "code": 0,
            "msg": "",
            "data": {
                "us.INX": {
                    "day": [
                        ["2026-10-27", "7313.680", "7318.070", "7322.540", "7277.360", "100"],
                        ["2026-10-28", "7316.930", "7378.440", "7380.310", "7301.820", "120"],
                    ]
                }
            },
        },
        "us.INX",
    )
    assert rows == [
        {"trade_date": date(2026, 10, 27), "close": 7318.07},
        {"trade_date": date(2026, 10, 28), "close": 7378.44},
    ]
    # 同日尾随布尔值 true 不得被转成 1.0 覆盖正常收盘
    rows_with_bool = parse_tencent_klines(
        {
            "code": 0,
            "msg": "",
            "data": {
                "us.INX": {
                    "day": [
                        ["2026-10-27", "7313.680", "7318.070", "7322.540", "7277.360", "100"],
                        ["2026-10-27", "7313.680", True, "7322.540", "7277.360", "100"],
                    ]
                }
            },
        },
        "us.INX",
    )
    assert rows_with_bool == [{"trade_date": date(2026, 10, 27), "close": 7318.07}]
    us_morning = datetime(2026, 10, 28, 10, 0, tzinfo=ZoneInfo("America/New_York"))
    ny = ZoneInfo("America/New_York")
    assert drop_unclosed_session(rows, now=us_morning, zone=ny) == rows[:1]
    us_closed = datetime(2026, 10, 28, 16, 0, tzinfo=ny)
    assert drop_unclosed_session(rows, now=us_closed, zone=ny) == rows


def test_tencent_spx_url_and_error_handling() -> None:
    seen: list[str] = []

    def fake_get(url: str) -> dict[str, Any]:
        seen.append(url)
        return {
            "code": 0,
            "msg": "",
            "data": {
                "us.INX": {
                    "day": [
                        ["2026-10-27", "7313.680", "7318.070", "7322.540", "7277.360", "100"],
                    ]
                }
            },
        }

    closed = datetime(2026, 10, 28, 18, tzinfo=ZoneInfo("America/New_York"))
    rows = fetch_tencent_index_closes(
        "SPX.OTH",
        start=date(2026, 10, 20),
        end=date(2026, 10, 27),
        now=closed,
        http_get_json=fake_get,
    )
    assert rows == [{"trade_date": date(2026, 10, 27), "close": 7318.07}]
    assert "us.INX%2Cday%2C2026-10-20%2C2026-10-27%2C12%2Cqfq" in seen[0]

    with pytest.raises(RuntimeError, match="tencent kline error"):
        parse_tencent_klines({"code": 1, "msg": "bad params"}, "us.INX")


def test_hongsehuojian_index_closes_drop_unclosed_session_by_market(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[str, date | None, int | None]] = []

    def fake_prices(
        index_code: str, *, end: date | None = None, max_bars: int | None = None
    ) -> list[dict[str, Any]]:
        calls.append((index_code, end, max_bars))
        return [
            {"trade_date": date(2026, 12, 29), "close": 3510.63},
            {"trade_date": date(2026, 12, 30), "close": 3525.60},
        ]

    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_index_levels.fetch_index_daily_prices",
        fake_prices,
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


def test_hongsehuojian_index_closes_reject_non_finite_values_end_to_end(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """穿透真实解析链：红色火箭回包里的 NaN / Infinity 必须被过滤，不能落库。"""
    payload = {
        "code": "200",
        "data": {
            "columns": "tradeDate,open,high,low,close,volume",
            "items": ";".join(
                [
                    "20261228,3470,3480,3460,3474.43,100",
                    "20261229,3500,3520,3490,Infinity,100",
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
    rows = fetch_hongsehuojian_index_closes(
        "HSHCI.HI", start=date(2026, 12, 20), end=date(2026, 12, 30), now=hk_closed
    )
    assert rows == [{"trade_date": date(2026, 12, 28), "close": 3474.43}]

    all_bad = {
        "code": "200",
        "data": {
            "columns": "tradeDate,close",
            "items": "20261229,Infinity;20261230,NaN",
        },
    }
    monkeypatch.setattr(
        "scheduled_tasks.etf.hongsehuojian_client._http_get_json",
        lambda _url: all_bad,
    )
    with pytest.raises(RuntimeError, match="hongsehuojian returned no close"):
        fetch_hongsehuojian_index_closes(
            "HSHCI.HI", start=date(2026, 12, 20), end=date(2026, 12, 30), now=hk_closed
        )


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
        "scheduled_tasks.jobs.sync_index_levels.fetch_tencent_index_closes",
        lambda _code, **_k: [{"trade_date": date(2026, 12, 29), "close": 7393.4}],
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

    def fake_tencent(index_code: str, *, start: date, end: date) -> list[dict]:
        assert end >= start
        assert index_code == "SPX.OTH"
        return [{"trade_date": date(2026, 10, 20), "close": 7418.97}]

    monkeypatch.setattr("scheduled_tasks.jobs.sync_index_levels.fetch_index_daily_bars", fake_csi)
    monkeypatch.setattr("scheduled_tasks.jobs.sync_index_levels.fetch_usdcnh_daily_closes", fake_usdcnh)
    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_index_levels.fetch_hongsehuojian_index_closes",
        fake_hongsehuojian,
    )
    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_index_levels.fetch_tencent_index_closes",
        fake_tencent,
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
        "SPX.OTH",
        "USDCNH.OTH",
    ]
    assert summary.price_sources["SPX.OTH"] == "tencent"
    assert summary.price_sources["HSHCI.HI"] == "hongsehuojian"
    assert summary.price_sources["000300.SH"] == "csindex"
    assert summary.price_sources["USDCNH.OTH"] == "sina"
    assert {row["price_source"] for row in written} == {
        "csindex",
        "hongsehuojian",
        "tencent",
        "sina",
    }
    outside_csindex = {"USDCNH.OTH", "HSI.HI", "HSHCI.HI", "SPX.OTH", "399006.SZ", "399606.SZ"}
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

    def fake_tencent(index_code: str, *, start: date, end: date) -> list[dict]:
        del index_code, start, end
        # 美股 SPX 滞后一天属正常
        return [{"trade_date": date(2026, 10, 19), "close": 7400.0}]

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
        "scheduled_tasks.jobs.sync_index_levels.fetch_tencent_index_closes",
        fake_tencent,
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
    assert "SPX.OTH" in summary.success_codes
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

    def fake_tencent(index_code: str, *, start: date, end: date) -> list[dict]:
        del start, end
        fetched.append(index_code)
        raise AssertionError(f"already synced tencent index should be skipped: {index_code}")

    def fake_usdcnh(*, start: date, end: date) -> list[dict]:
        del start, end
        fetched.append("USDCNH.OTH")
        raise AssertionError("already synced USDCNH.OTH should be skipped")

    # 模拟 19:30 首轮已同步 19 只（只缺 000852.SH），且 000300.SH 库里仍是估值任务的 hongsehuojian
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
    prior_success = {"SPX.OTH", "USDCNH.OTH", "HSI.HI", "HSHCI.HI"}

    monkeypatch.setattr("scheduled_tasks.jobs.sync_index_levels.fetch_index_daily_bars", fake_csi)
    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_index_levels.fetch_hongsehuojian_index_closes",
        fake_hongsehuojian,
    )
    monkeypatch.setattr(
        "scheduled_tasks.jobs.sync_index_levels.fetch_tencent_index_closes",
        fake_tencent,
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
    assert len(summary.success_codes) == 20
    assert len(summary.skipped_codes) == 18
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
        "scheduled_tasks.jobs.sync_index_levels.fetch_tencent_index_closes",
        lambda _code, **_k: [{"trade_date": date(2026, 12, 28), "close": 7400.0}],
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
        "scheduled_tasks.jobs.sync_index_levels.fetch_tencent_index_closes",
        lambda _code, **_k: [{"trade_date": date(2026, 12, 28), "close": 7400.0}],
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
                # 旧数据源运行（eastmoney）
                {
                    "success_codes": ["SPX.OTH", "HSHCI.HI", "USDCNH.OTH"],
                    "price_sources": {
                        "SPX.OTH": "eastmoney",
                        "HSHCI.HI": "eastmoney",
                        "USDCNH.OTH": "sina",
                    },
                },
                # 新数据源运行（tencent）
                {
                    "success_codes": ["SPX.OTH"],
                    "price_sources": {"SPX.OTH": "tencent"},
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
            "SPX.OTH": "tencent",
            "USDCNH.OTH": "sina",
        },
    )
    assert codes == {"SPX.OTH", "USDCNH.OTH"}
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
        "scheduled_tasks.jobs.sync_index_levels.fetch_tencent_index_closes",
        lambda _code, **_k: [{"trade_date": date(2026, 12, 28), "close": 7400.0}],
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


def test_latest_index_dispatch_migration_matches_all_index_level_specs() -> None:
    """最新 dispatch_index_level_sync 迁移须与 INDEX_LEVEL_SPECS 20 只标的及源一致。"""
    from scheduled_tasks.jobs.sync_index_levels import INDEX_LEVEL_SPECS, is_ashare_index

    migrations_dir = (
        Path(__file__).resolve().parents[1] / "src/scheduled_tasks/models/migrations"
    )
    fn_pattern = re.compile(
        r"create\s+or\s+replace\s+function\s+private\.dispatch_index_level_sync\(\)(.*?)\$\$;",
        re.S | re.I,
    )
    latest_body: str | None = None
    for path in sorted(migrations_dir.glob("*.sql")):
        match = fn_pattern.search(path.read_text(encoding="utf-8"))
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
