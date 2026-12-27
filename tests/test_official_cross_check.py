"""官网校验 client / job 单元测试（mock；不连库）。"""

from __future__ import annotations

from datetime import date
from unittest.mock import MagicMock, patch

import pytest

from scheduled_tasks.etf.csindex_client import fetch_index_daily_bars, to_csindex_code
from scheduled_tasks.etf.hongsehuojian_client import DEFAULT_HISTORY_START
from scheduled_tasks.etf.sse_client import fetch_etf_daily_bars
from scheduled_tasks.jobs.sync_official_cross_check import (
    FULL_ETF_MAX_BARS,
    SyncSummary,
    compare_fields,
    cross_check_etf,
    main,
    values_mismatch,
)


def test_to_csindex_code() -> None:
    assert to_csindex_code("399989.SZ") == "399989"
    assert to_csindex_code("399989") == "399989"


def test_sse_fetch_parses_kline() -> None:
    payload = {
        "code": "512170",
        "kline": [
            [20260716, 0.33, 0.338, 0.324, 0.333, 100],
            [20260717, 0.331, 0.333, 0.317, 0.318, 100],
        ],
    }
    rows = fetch_etf_daily_bars("512170", max_bars=2, http_get_json=lambda _u: payload)
    assert len(rows) == 2
    assert rows[-1]["trade_date"] == date(2026, 7, 17)
    assert rows[-1]["close"] == 0.318
    assert rows[-1]["price_source"] == "sse"


def test_csindex_fetch_maps_peg_to_pe() -> None:
    payload = {
        "code": "200",
        "success": True,
        "data": [
            {
                "tradeDate": "2026-07-17",
                "indexCode": "399989",
                "open": 1.0,
                "high": 2.0,
                "low": 0.5,
                "close": 6276.19,
                "peg": 26.49,
            }
        ],
    }
    captured: list[str] = []

    def _capture(url: str) -> dict:
        captured.append(url)
        return payload

    rows = fetch_index_daily_bars(
        "399989.SZ",
        start=date(2026, 7, 1),
        end=date(2026, 7, 17),
        http_get_json=_capture,
    )
    assert len(rows) == 1
    assert rows[0]["close"] == 6276.19
    assert rows[0]["current_pe_ttm"] == 26.49
    assert "startDate=20260701" in captured[0]
    assert "endDate=20260717" in captured[0]


def test_csindex_raises_on_bad_code_without_success_field() -> None:
    with pytest.raises(RuntimeError, match="csindex index-perf failed"):
        fetch_index_daily_bars(
            "399989.SZ",
            start=date(2026, 7, 1),
            end=date(2026, 7, 17),
            http_get_json=lambda _u: {"code": 500, "msg": "boom"},
        )


def test_csindex_raises_on_success_false() -> None:
    with pytest.raises(RuntimeError, match="csindex index-perf failed"):
        fetch_index_daily_bars(
            "399989.SZ",
            start=date(2026, 7, 1),
            end=date(2026, 7, 17),
            http_get_json=lambda _u: {
                "code": "200",
                "success": False,
                "msg": "denied",
                "data": [],
            },
        )


def test_values_mismatch_semantics() -> None:
    assert values_mismatch(None, None, epsilon=0.001) is False
    assert values_mismatch(1.0, None, epsilon=0.001) is True
    assert values_mismatch(1.0, 1.0005, epsilon=0.001) is False
    assert values_mismatch(1.0, 1.01, epsilon=0.001) is True


def test_cross_check_etf_compare_only_does_not_update() -> None:
    conn = MagicMock()
    summary = SyncSummary()
    official = [
        {
            "etf_code": "512170",
            "trade_date": date(2026, 7, 17),
            "open": 0.331,
            "high": 0.333,
            "low": 0.317,
            "close": 0.400,
            "price_source": "sse",
        }
    ]
    with (
        patch(
            "scheduled_tasks.jobs.sync_official_cross_check.fetch_etf_daily_rows",
            return_value={
                date(2026, 7, 17): {
                    "open": 0.331,
                    "high": 0.333,
                    "low": 0.317,
                    "close": 0.318,
                }
            },
        ),
        patch(
            "scheduled_tasks.jobs.sync_official_cross_check.update_etf_daily_ohlc_official"
        ) as upd,
    ):
        cross_check_etf(
            conn,
            "512170",
            official,
            epsilon=0.001,
            apply_official=False,
            summary=summary,
        )
    assert summary.etf_mismatch_count == 1
    assert summary.etf_applied == 0
    upd.assert_not_called()


def test_cross_check_etf_apply_official_updates() -> None:
    conn = MagicMock()
    summary = SyncSummary()
    official = [
        {
            "etf_code": "512170",
            "trade_date": date(2026, 7, 17),
            "open": 0.331,
            "high": 0.333,
            "low": 0.317,
            "close": 0.400,
            "price_source": "sse",
        }
    ]
    with (
        patch(
            "scheduled_tasks.jobs.sync_official_cross_check.fetch_etf_daily_rows",
            return_value={
                date(2026, 7, 17): {
                    "open": 0.331,
                    "high": 0.333,
                    "low": 0.317,
                    "close": 0.318,
                }
            },
        ),
        patch(
            "scheduled_tasks.jobs.sync_official_cross_check.update_etf_daily_ohlc_official",
            return_value=1,
        ) as upd,
    ):
        cross_check_etf(
            conn,
            "512170",
            official,
            epsilon=0.001,
            apply_official=True,
            summary=summary,
        )
    assert summary.etf_applied == 1
    upd.assert_called_once()


def test_compare_fields_skips_absent_remote() -> None:
    diffs = compare_fields(
        {"close": 1.0, "open": 1.0},
        {"close": 1.0},
        ("open", "close"),
        epsilon=0.001,
    )
    assert diffs == []


def test_main_requires_yes_for_apply() -> None:
    assert main(["--apply-official"]) == 2


def test_main_passes_alarm_end_date() -> None:
    summary = SyncSummary(status="ok")
    with patch(
        "scheduled_tasks.jobs.sync_official_cross_check.run",
        return_value=summary,
    ) as run:
        assert main(["--from-pool", "--end=2026-11-16"]) == 0
    assert run.call_args.kwargs["end"] == date(2026, 11, 16)


def test_main_rejects_bad_end_date() -> None:
    with pytest.raises(SystemExit) as caught:
        main(["--end=2026/11/16"])
    assert caught.value.code == 2


def test_main_source_error_without_mismatch_exits_zero() -> None:
    summary = SyncSummary(
        status="partial",
        etf_validated=10,
        source_errors=["sse:510050:Remote end closed connection without response"],
    )
    with patch(
        "scheduled_tasks.jobs.sync_official_cross_check.run",
        return_value=summary,
    ):
        assert main(["--from-pool"]) == 0


def test_main_mismatch_exits_nonzero() -> None:
    summary = SyncSummary(status="partial", etf_validated=10, etf_mismatch_count=1)
    with patch(
        "scheduled_tasks.jobs.sync_official_cross_check.run",
        return_value=summary,
    ):
        assert main(["--from-pool"]) == 1


def test_from_pool_skips_szse_and_checks_sse() -> None:
    sample_row = {
        "etf_code": "512170",
        "trade_date": date(2026, 7, 17),
        "open": 0.3,
        "high": 0.3,
        "low": 0.3,
        "close": 0.3,
        "price_source": "sse",
    }

    def _cross(_conn, _code, _rows, *, epsilon, apply_official, summary):
        del epsilon, apply_official
        summary.etf_validated += 1

    with (
        patch(
            "scheduled_tasks.jobs.sync_official_cross_check.load_settings",
            return_value=MagicMock(database_url="postgresql://x"),
        ),
        patch("scheduled_tasks.jobs.sync_official_cross_check.connect") as connect_m,
        patch(
            "scheduled_tasks.jobs.sync_official_cross_check.fetch_etf_pool",
            return_value=[
                {"etf_code": "512170"},
                {"etf_code": "159915"},
                {"etf_code": "510300"},
            ],
        ),
        patch(
            "scheduled_tasks.jobs.sync_official_cross_check.create_sync_run",
            return_value=1,
        ),
        patch("scheduled_tasks.jobs.sync_official_cross_check.finish_sync_run"),
        patch(
            "scheduled_tasks.jobs.sync_official_cross_check.fetch_etf_daily_bars",
            return_value=[sample_row],
        ) as fetch_sse,
        patch(
            "scheduled_tasks.jobs.sync_official_cross_check.cross_check_etf",
            side_effect=_cross,
        ) as cross_etf,
        patch(
            "scheduled_tasks.jobs.sync_official_cross_check.write_summary"
        ),
    ):
        connect_m.return_value = MagicMock()
        from scheduled_tasks.jobs.sync_official_cross_check import run

        out = run(from_pool=True, skip_index=True, lookback_bars=5)
    assert out.etf_codes_checked == ["512170", "510300"]
    assert out.etf_codes_skipped_szse == ["159915"]
    assert fetch_sse.call_count == 2
    assert cross_etf.call_count == 2
    assert out.etf_validated == 2
    assert out.status == "success"
    assert out.index_validated == 0


def test_partial_excludes_failed_codes_from_success_codes() -> None:
    sample_row = {
        "etf_code": "512170",
        "trade_date": date(2026, 7, 17),
        "open": 0.3,
        "high": 0.3,
        "low": 0.3,
        "close": 0.3,
        "price_source": "sse",
    }

    def _fetch(code: str, *, max_bars: int):
        del max_bars
        if code == "510300":
            raise ConnectionResetError("connection reset")
        return [sample_row]

    def _cross(_conn, _code, _rows, *, epsilon, apply_official, summary):
        del epsilon, apply_official
        summary.etf_validated += 1

    finish = MagicMock()
    with (
        patch(
            "scheduled_tasks.jobs.sync_official_cross_check.load_settings",
            return_value=MagicMock(database_url="postgresql://x"),
        ),
        patch("scheduled_tasks.jobs.sync_official_cross_check.connect") as connect_m,
        patch(
            "scheduled_tasks.jobs.sync_official_cross_check.fetch_etf_pool",
            return_value=[
                {"etf_code": "512170"},
                {"etf_code": "510300"},
            ],
        ),
        patch(
            "scheduled_tasks.jobs.sync_official_cross_check.create_sync_run",
            return_value=1,
        ),
        patch(
            "scheduled_tasks.jobs.sync_official_cross_check.finish_sync_run",
            finish,
        ),
        patch(
            "scheduled_tasks.jobs.sync_official_cross_check.fetch_etf_daily_bars",
            side_effect=_fetch,
        ),
        patch(
            "scheduled_tasks.jobs.sync_official_cross_check.cross_check_etf",
            side_effect=_cross,
        ),
        patch("scheduled_tasks.jobs.sync_official_cross_check.write_summary"),
    ):
        connect_m.return_value = MagicMock()
        from scheduled_tasks.jobs.sync_official_cross_check import run

        out = run(from_pool=True, skip_index=True, lookback_bars=5)
    assert out.status == "partial"
    assert any("510300" in e for e in out.source_errors)
    finish.assert_called_once()
    assert finish.call_args.kwargs["success_codes"] == ["512170"]


def test_empty_official_data_marks_failed() -> None:
    with (
        patch(
            "scheduled_tasks.jobs.sync_official_cross_check.load_settings",
            return_value=MagicMock(database_url="postgresql://x"),
        ),
        patch("scheduled_tasks.jobs.sync_official_cross_check.connect") as connect_m,
        patch(
            "scheduled_tasks.jobs.sync_official_cross_check.create_sync_run",
            return_value=1,
        ),
        patch("scheduled_tasks.jobs.sync_official_cross_check.finish_sync_run"),
        patch(
            "scheduled_tasks.jobs.sync_official_cross_check.fetch_etf_daily_bars",
            return_value=[],
        ),
        patch(
            "scheduled_tasks.jobs.sync_official_cross_check.write_summary"
        ),
    ):
        connect_m.return_value = MagicMock()
        from scheduled_tasks.jobs.sync_official_cross_check import run

        out = run(etf_code="512170", skip_index=True, lookback_bars=5)
    assert out.status == "failed"
    assert out.etf_validated == 0
    assert any("empty kline" in e for e in out.coverage_errors)
    assert out.source_errors == []


def test_full_mode_uses_deep_history_windows() -> None:
    sample_etf = [
        {
            "etf_code": "510300",
            "trade_date": date(2026, 7, 17),
            "open": 1.0,
            "high": 1.0,
            "low": 1.0,
            "close": 1.0,
            "price_source": "sse",
        }
    ]
    sample_idx = [
        {
            "index_code": "399989.SZ",
            "trade_date": date(2026, 7, 17),
            "close": 100.0,
            "current_pe_ttm": 20.0,
            "price_source": "csindex",
        }
    ]

    def _cross_etf(_conn, _code, _rows, *, epsilon, apply_official, summary):
        del epsilon, apply_official
        summary.etf_validated += 1

    def _cross_idx(_conn, _code, _rows, *, epsilon, pe_epsilon, apply_official, summary):
        del epsilon, pe_epsilon, apply_official
        summary.index_validated += 1
        summary.valuation_validated += 1

    with (
        patch(
            "scheduled_tasks.jobs.sync_official_cross_check.load_settings",
            return_value=MagicMock(database_url="postgresql://x"),
        ),
        patch("scheduled_tasks.jobs.sync_official_cross_check.connect") as connect_m,
        patch(
            "scheduled_tasks.jobs.sync_official_cross_check.create_sync_run",
            return_value=1,
        ),
        patch("scheduled_tasks.jobs.sync_official_cross_check.finish_sync_run"),
        patch(
            "scheduled_tasks.jobs.sync_official_cross_check.fetch_etf_daily_bars",
            return_value=sample_etf,
        ) as fetch_sse,
        patch(
            "scheduled_tasks.jobs.sync_official_cross_check.fetch_index_daily_bars",
            return_value=sample_idx,
        ) as fetch_idx,
        patch(
            "scheduled_tasks.jobs.sync_official_cross_check.cross_check_etf",
            side_effect=_cross_etf,
        ),
        patch(
            "scheduled_tasks.jobs.sync_official_cross_check.cross_check_index",
            side_effect=_cross_idx,
        ),
        patch("scheduled_tasks.jobs.sync_official_cross_check.write_summary"),
    ):
        connect_m.return_value = MagicMock()
        from scheduled_tasks.jobs.sync_official_cross_check import run

        out = run(etf_code="510300", mode="full", end=date(2026, 7, 17))
    assert out.status == "success"
    assert fetch_sse.call_args.kwargs["max_bars"] == FULL_ETF_MAX_BARS
    assert fetch_idx.call_args.kwargs["start"] == DEFAULT_HISTORY_START
    assert fetch_idx.call_args.kwargs["end"] == date(2026, 7, 17)


def test_cross_check_etf_accumulates_counts_across_pool() -> None:
    conn = MagicMock()
    summary = SyncSummary()
    row_a = {
        "etf_code": "512170",
        "trade_date": date(2026, 7, 17),
        "open": 0.3,
        "high": 0.3,
        "low": 0.3,
        "close": 0.4,
        "price_source": "sse",
    }
    row_b = {
        "etf_code": "510300",
        "trade_date": date(2026, 7, 17),
        "open": 4.0,
        "high": 4.0,
        "low": 4.0,
        "close": 4.2,
        "price_source": "sse",
    }
    with (
        patch(
            "scheduled_tasks.jobs.sync_official_cross_check.fetch_etf_daily_rows",
            side_effect=[
                {date(2026, 7, 17): {"open": 0.3, "high": 0.3, "low": 0.3, "close": 0.31}},
                {date(2026, 7, 17): {"open": 4.0, "high": 4.0, "low": 4.0, "close": 4.01}},
            ],
        ),
        patch(
            "scheduled_tasks.jobs.sync_official_cross_check.update_etf_daily_ohlc_official",
            return_value=1,
        ),
    ):
        cross_check_etf(
            conn, "512170", [row_a], epsilon=0.001, apply_official=True, summary=summary
        )
        cross_check_etf(
            conn, "510300", [row_b], epsilon=0.001, apply_official=True, summary=summary
        )
    assert summary.etf_official_fetched == 2
    assert summary.etf_applied == 2


def test_run_filters_etf_by_end_and_flags_no_overlap() -> None:
    rows_512170 = [
        {
            "etf_code": "512170",
            "trade_date": date(2026, 7, 17),
            "open": 0.3,
            "high": 0.3,
            "low": 0.3,
            "close": 0.3,
            "price_source": "sse",
        },
        {
            "etf_code": "512170",
            "trade_date": date(2026, 7, 20),
            "open": 0.4,
            "high": 0.4,
            "low": 0.4,
            "close": 0.4,
            "price_source": "sse",
        },
    ]
    rows_510300 = [
        {
            "etf_code": "510300",
            "trade_date": date(2026, 7, 17),
            "open": 4.0,
            "high": 4.0,
            "low": 4.0,
            "close": 4.0,
            "price_source": "sse",
        }
    ]
    finish = MagicMock()
    with (
        patch(
            "scheduled_tasks.jobs.sync_official_cross_check.load_settings",
            return_value=MagicMock(database_url="postgresql://x"),
        ),
        patch("scheduled_tasks.jobs.sync_official_cross_check.connect") as connect_m,
        patch(
            "scheduled_tasks.jobs.sync_official_cross_check.fetch_etf_pool",
            return_value=[{"etf_code": "512170"}, {"etf_code": "510300"}],
        ),
        patch(
            "scheduled_tasks.jobs.sync_official_cross_check.create_sync_run",
            return_value=1,
        ),
        patch("scheduled_tasks.jobs.sync_official_cross_check.finish_sync_run", finish),
        patch(
            "scheduled_tasks.jobs.sync_official_cross_check.fetch_etf_daily_bars",
            side_effect=[rows_512170, rows_510300],
        ),
        patch(
            "scheduled_tasks.jobs.sync_official_cross_check.fetch_etf_daily_rows",
            side_effect=[
                # 512170 仅查 2026-07-17（2026-07-20 已被 --end 截掉）
                {date(2026, 7, 17): {"open": 0.3, "high": 0.3, "low": 0.3, "close": 0.3}},
                # 510300 库内无重叠
                {},
            ],
        ),
        patch("scheduled_tasks.jobs.sync_official_cross_check.write_summary"),
    ):
        connect_m.return_value = MagicMock()
        from scheduled_tasks.jobs.sync_official_cross_check import run

        out = run(from_pool=True, skip_index=True, lookback_bars=5, end=date(2026, 7, 17))
    assert out.etf_official_fetched == 2
    assert out.status == "partial"
    assert any("db_no_overlap:510300" in e for e in out.coverage_errors)
    assert finish.call_args.kwargs["success_codes"] == ["512170"]


def test_run_marks_failed_when_sse_and_db_both_stop_before_target_end() -> None:
    stale_row = {
        "etf_code": "512170",
        "trade_date": date(2026, 12, 11),
        "open": 0.3,
        "high": 0.3,
        "low": 0.3,
        "close": 0.3,
        "price_source": "sse",
    }
    finish = MagicMock()
    with (
        patch(
            "scheduled_tasks.jobs.sync_official_cross_check.load_settings",
            return_value=MagicMock(database_url="postgresql://x"),
        ),
        patch("scheduled_tasks.jobs.sync_official_cross_check.connect") as connect_m,
        patch(
            "scheduled_tasks.jobs.sync_official_cross_check.create_sync_run",
            return_value=1,
        ),
        patch("scheduled_tasks.jobs.sync_official_cross_check.finish_sync_run", finish),
        patch(
            "scheduled_tasks.jobs.sync_official_cross_check.fetch_etf_daily_bars",
            return_value=[stale_row],
        ),
        patch(
            "scheduled_tasks.jobs.sync_official_cross_check.fetch_etf_daily_rows",
            return_value={
                date(2026, 12, 11): {"open": 0.3, "high": 0.3, "low": 0.3, "close": 0.3}
            },
        ),
        patch("scheduled_tasks.jobs.sync_official_cross_check.write_summary"),
    ):
        connect_m.return_value = MagicMock()
        from scheduled_tasks.jobs.sync_official_cross_check import run

        out = run(etf_code="512170", skip_index=True, lookback_bars=5, end=date(2026, 12, 14))
    assert out.status == "failed"
    assert out.success_count == 0
    assert any("sse_missing_target_date:512170:2026-12-14" in e for e in out.coverage_errors)
    assert finish.call_args.kwargs["success_codes"] == []


def test_run_single_etf_missing_target_in_db_marks_failed_and_main_exits_one() -> None:
    sse_rows = [
        {
            "etf_code": "512170",
            "trade_date": date(2026, 12, 11),
            "open": 0.3,
            "high": 0.3,
            "low": 0.3,
            "close": 0.3,
            "price_source": "sse",
        },
        {
            "etf_code": "512170",
            "trade_date": date(2026, 12, 14),
            "open": 0.31,
            "high": 0.31,
            "low": 0.31,
            "close": 0.31,
            "price_source": "sse",
        },
    ]
    finish = MagicMock()
    with (
        patch(
            "scheduled_tasks.jobs.sync_official_cross_check.load_settings",
            return_value=MagicMock(database_url="postgresql://x"),
        ),
        patch("scheduled_tasks.jobs.sync_official_cross_check.connect") as connect_m,
        patch(
            "scheduled_tasks.jobs.sync_official_cross_check.create_sync_run",
            return_value=1,
        ),
        patch("scheduled_tasks.jobs.sync_official_cross_check.finish_sync_run", finish),
        patch(
            "scheduled_tasks.jobs.sync_official_cross_check.fetch_etf_daily_bars",
            return_value=sse_rows,
        ),
        patch(
            "scheduled_tasks.jobs.sync_official_cross_check.fetch_etf_daily_rows",
            return_value={
                date(2026, 12, 11): {"open": 0.3, "high": 0.3, "low": 0.3, "close": 0.3}
            },
        ),
        patch("scheduled_tasks.jobs.sync_official_cross_check.write_summary"),
    ):
        connect_m.return_value = MagicMock()
        from scheduled_tasks.jobs.sync_official_cross_check import run

        out = run(etf_code="512170", skip_index=True, lookback_bars=5, end=date(2026, 12, 14))
    assert out.status == "failed"
    assert finish.call_args.kwargs["success_codes"] == []
    assert any("db_missing_target_date:512170:2026-12-14" in e for e in out.coverage_errors)

    partial_cov = SyncSummary(
        status="partial",
        etf_validated=10,
        coverage_errors=["db_missing_target_date:510300:2026-12-14"],
    )
    with patch(
        "scheduled_tasks.jobs.sync_official_cross_check.run",
        return_value=partial_cov,
    ):
        assert main(["--from-pool"]) == 1


@pytest.mark.parametrize("failure_mode", ["empty_list", "only_after_end", "db_error"])
def test_mixed_pool_deterministic_failures_exit_nonzero(failure_mode: str) -> None:
    """双标的：一只通过，另一只空列表/仅晚于 --end/DB 报错，均须非零退出。"""
    ok_row = {
        "etf_code": "512170",
        "trade_date": date(2026, 12, 14),
        "open": 0.3,
        "high": 0.3,
        "low": 0.3,
        "close": 0.3,
        "price_source": "sse",
    }
    after_end_row = {
        "etf_code": "510300",
        "trade_date": date(2026, 12, 15),
        "open": 4.0,
        "high": 4.0,
        "low": 4.0,
        "close": 4.0,
        "price_source": "sse",
    }
    second_ok_row = {
        "etf_code": "510300",
        "trade_date": date(2026, 12, 14),
        "open": 4.0,
        "high": 4.0,
        "low": 4.0,
        "close": 4.0,
        "price_source": "sse",
    }

    def _fetch(code: str, *, max_bars: int) -> list[dict]:
        del max_bars
        if code == "512170":
            return [ok_row]
        if failure_mode == "empty_list":
            return []
        if failure_mode == "only_after_end":
            return [after_end_row]
        return [second_ok_row]

    def _db_rows(_conn: object, code: str, _dates: object) -> dict:
        if code == "512170":
            return {
                date(2026, 12, 14): {"open": 0.3, "high": 0.3, "low": 0.3, "close": 0.3}
            }
        if failure_mode == "db_error":
            raise RuntimeError("pg connection lost")
        return {}

    conn = MagicMock()
    with (
        patch(
            "scheduled_tasks.jobs.sync_official_cross_check.load_settings",
            return_value=MagicMock(database_url="postgresql://x"),
        ),
        patch("scheduled_tasks.jobs.sync_official_cross_check.connect", return_value=conn),
        patch(
            "scheduled_tasks.jobs.sync_official_cross_check.fetch_etf_pool",
            return_value=[{"etf_code": "512170"}, {"etf_code": "510300"}],
        ),
        patch(
            "scheduled_tasks.jobs.sync_official_cross_check.create_sync_run",
            return_value=1,
        ),
        patch("scheduled_tasks.jobs.sync_official_cross_check.finish_sync_run"),
        patch(
            "scheduled_tasks.jobs.sync_official_cross_check.fetch_etf_daily_bars",
            side_effect=_fetch,
        ),
        patch(
            "scheduled_tasks.jobs.sync_official_cross_check.fetch_etf_daily_rows",
            side_effect=_db_rows,
        ),
        patch("scheduled_tasks.jobs.sync_official_cross_check.write_summary"),
    ):
        rc = main(["--from-pool", "--end=2026-12-14"])
    assert rc == 1
    if failure_mode == "db_error":
        conn.rollback.assert_called_once()


def test_real_sse_parser_top_level_list_exits_nonzero() -> None:
    """SSE 顶层 JSON 改版返回 [] 触发 AttributeError，必须归入 processing_errors 并退出 1。"""
    ok_payload = {"kline": [[20261214, 0.3, 0.3, 0.3, 0.3, 100]]}

    def _fake_http(url: str) -> object:
        if "/512170" in url:
            return ok_payload
        return []

    conn = MagicMock()
    finish = MagicMock()
    with (
        patch(
            "scheduled_tasks.jobs.sync_official_cross_check.load_settings",
            return_value=MagicMock(database_url="postgresql://x"),
        ),
        patch("scheduled_tasks.jobs.sync_official_cross_check.connect", return_value=conn),
        patch(
            "scheduled_tasks.jobs.sync_official_cross_check.fetch_etf_pool",
            return_value=[{"etf_code": "512170"}, {"etf_code": "510300"}],
        ),
        patch(
            "scheduled_tasks.jobs.sync_official_cross_check.create_sync_run",
            return_value=1,
        ),
        patch("scheduled_tasks.jobs.sync_official_cross_check.finish_sync_run", finish),
        patch("scheduled_tasks.etf.sse_client._http_get_json", side_effect=_fake_http),
        patch(
            "scheduled_tasks.jobs.sync_official_cross_check.fetch_etf_daily_rows",
            return_value={
                date(2026, 12, 14): {"open": 0.3, "high": 0.3, "low": 0.3, "close": 0.3}
            },
        ),
        patch("scheduled_tasks.jobs.sync_official_cross_check.write_summary"),
    ):
        rc = main(["--from-pool", "--end=2026-12-14"])
    assert rc == 1
    assert len(finish.call_args.kwargs["failures"]) == 1
    assert finish.call_args.kwargs["failures"][0]["code"] == "processing"


def test_real_csindex_business_error_exits_nonzero() -> None:
    """ETF 通过但中证返回 success=false（含网络词）时，须归入 processing_errors 并退出 1。"""
    ok_sse = {"kline": [[20261214, 0.3, 0.3, 0.3, 0.3, 100]]}
    denied_csi = {
        "code": "200",
        "success": False,
        "msg": "service temporarily unavailable",
        "data": [],
    }
    conn = MagicMock()
    finish = MagicMock()
    with (
        patch(
            "scheduled_tasks.jobs.sync_official_cross_check.load_settings",
            return_value=MagicMock(database_url="postgresql://x"),
        ),
        patch("scheduled_tasks.jobs.sync_official_cross_check.connect", return_value=conn),
        patch(
            "scheduled_tasks.jobs.sync_official_cross_check.create_sync_run",
            return_value=1,
        ),
        patch("scheduled_tasks.jobs.sync_official_cross_check.finish_sync_run", finish),
        patch("scheduled_tasks.etf.sse_client._http_get_json", return_value=ok_sse),
        patch("scheduled_tasks.etf.csindex_client._http_get_json", return_value=denied_csi),
        patch(
            "scheduled_tasks.jobs.sync_official_cross_check.fetch_etf_daily_rows",
            return_value={
                date(2026, 12, 14): {"open": 0.3, "high": 0.3, "low": 0.3, "close": 0.3}
            },
        ),
        patch("scheduled_tasks.jobs.sync_official_cross_check.write_summary"),
    ):
        rc = main(["--etf-code=512170", "--index-code=399989.SZ", "--end=2026-12-14"])
    assert rc == 1
    assert len(finish.call_args.kwargs["failures"]) == 1
    assert finish.call_args.kwargs["failures"][0]["code"] == "processing"


def test_local_ca_file_not_found_exits_nonzero() -> None:
    """本地 CA 证书缺失触发 FileNotFoundError（非网络异常），须归入 processing_errors 并退出 1。"""
    ok_sse = {"kline": [[20261214, 0.3, 0.3, 0.3, 0.3, 100]]}
    conn = MagicMock()
    finish = MagicMock()
    with (
        patch(
            "scheduled_tasks.jobs.sync_official_cross_check.load_settings",
            return_value=MagicMock(database_url="postgresql://x"),
        ),
        patch("scheduled_tasks.jobs.sync_official_cross_check.connect", return_value=conn),
        patch(
            "scheduled_tasks.jobs.sync_official_cross_check.create_sync_run",
            return_value=1,
        ),
        patch("scheduled_tasks.jobs.sync_official_cross_check.finish_sync_run", finish),
        patch("scheduled_tasks.etf.sse_client._http_get_json", return_value=ok_sse),
        patch(
            "scheduled_tasks.etf.csindex_client._ssl_context",
            side_effect=FileNotFoundError("cacert.pem missing"),
        ),
        patch(
            "scheduled_tasks.jobs.sync_official_cross_check.fetch_etf_daily_rows",
            return_value={
                date(2026, 12, 14): {"open": 0.3, "high": 0.3, "low": 0.3, "close": 0.3}
            },
        ),
        patch("scheduled_tasks.jobs.sync_official_cross_check.write_summary"),
    ):
        rc = main(["--etf-code=512170", "--index-code=399989.SZ", "--end=2026-12-14"])
    assert rc == 1
    assert len(finish.call_args.kwargs["failures"]) == 1
    assert finish.call_args.kwargs["failures"][0]["code"] == "processing"


def test_cross_check_index_skips_cross_date_pe_overwrite() -> None:
    from scheduled_tasks.jobs.sync_official_cross_check import cross_check_index

    conn = MagicMock()
    summary = SyncSummary()
    official = [
        {"index_code": "000300.SH", "trade_date": date(2026, 7, 17), "current_pe_ttm": 20.0}
    ]
    with (
        patch(
            "scheduled_tasks.jobs.sync_official_cross_check.fetch_index_valuation",
            return_value={"trade_date": date(2026, 7, 20), "current_pe_ttm": 14.0},
        ),
        patch(
            "scheduled_tasks.jobs.sync_official_cross_check.update_index_valuation_pe_official"
        ) as upd,
    ):
        cross_check_index(
            conn,
            "000300.SH",
            official,
            epsilon=0.001,
            pe_epsilon=3.0,
            apply_official=True,
            summary=summary,
        )
    assert summary.valuation_validated == 0
    assert summary.valuation_mismatch_count == 0
    upd.assert_not_called()
