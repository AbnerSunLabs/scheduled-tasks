"""hongsehuojian client / fill-validate 单元测试（默认不连远端）。"""

from __future__ import annotations

from datetime import date, datetime
from unittest.mock import MagicMock, patch
from zoneinfo import ZoneInfo

import pytest

from scheduled_tasks.jobs.sync_hongsehuojian_fill_validate import (
    compare_etf_row,
    fill_and_validate_etf,
    filter_unfinalized_closes,
    is_final_ashare_close_date,
    valuation_time_interval_for_mode,
    values_mismatch,
)
from scheduled_tasks.etf.hongsehuojian_client import (
    VALUATION_INTERVAL_MAX,
    VALUATION_INTERVAL_RECENT,
    _mean_positive_valuations,
    build_etf_daily_rows,
    merge_index_metric_rows,
    parse_kline_items,
    parse_trade_date,
    to_security_code,
)


def test_to_security_code_etf_and_index() -> None:
    assert to_security_code("512170", kind="etf") == "512170.SH"
    assert to_security_code("159828", kind="etf") == "159828.SZ"
    assert to_security_code("399989.SZ", kind="index") == "399989.SZ"
    assert to_security_code("HSI.HI", kind="index") == "HSI.HI"
    assert to_security_code("HSTECH.HI", kind="index") == "HSTECH.HI"
    assert to_security_code("H30184.CSI", kind="index") == "H30184.CSI"
    assert to_security_code("NDX.NASDAQ", kind="index") == "NDX.NASDAQ"
    assert to_security_code("SPX.OTH", kind="index") == "SPX.OTH"
    with pytest.raises(ValueError):
        to_security_code("600000", kind="etf")
    with pytest.raises(ValueError):
        to_security_code("399989", kind="index")
    with pytest.raises(ValueError):
        to_security_code("HSI.HK", kind="index")


def test_parse_trade_date_formats() -> None:
    assert parse_trade_date("20260717") == date(2026, 7, 17)
    assert parse_trade_date("2026-07-17") == date(2026, 7, 17)
    assert parse_trade_date(date(2026, 7, 17)) == date(2026, 7, 17)


def test_parse_kline_items_semicolon_string() -> None:
    data = {
        "columns": "week,tradeDate,open,high,low,close,volume,amount,change,changePercent",
        "items": (
            "星期五,2026-07-17,0.331,0.333,0.317,0.318,31620931,1021250220,-0.015,-4.50;"
            "星期四,2026-07-16,0.33,0.338,0.324,0.333,33090632,1097178237,0.001,0.30"
        ),
    }
    rows = parse_kline_items(data)
    assert len(rows) == 2
    assert rows[0]["tradeDate"] == "2026-07-17"
    assert rows[0]["close"] == "0.318"
    assert rows[1]["tradeDate"] == "2026-07-16"


def test_build_etf_daily_rows_merges_adjustments() -> None:
    raw = [
        {
            "tradeDate": "2026-07-17",
            "open": "0.331",
            "high": "0.333",
            "low": "0.317",
            "close": "0.318",
            "volume": "100",
            "amount": "1000",
        }
    ]
    qfq = [
        {
            "tradeDate": "2026-07-17",
            "open": "0.331",
            "high": "0.333",
            "low": "0.317",
            "close": "0.318",
        }
    ]
    rows = build_etf_daily_rows("512170", raw, qfq)
    assert len(rows) == 1
    assert rows[0]["etf_code"] == "512170"
    assert rows[0]["close"] == pytest.approx(0.318)
    assert rows[0]["close_qfq"] == pytest.approx(0.318)
    assert not any(k.endswith("_hfq") for k in rows[0])
    assert rows[0]["price_source"] == "hongsehuojian"


def test_values_mismatch_semantics() -> None:
    assert values_mismatch(1.0, 1.0, epsilon=0.001) is False
    assert values_mismatch(1.0, 1.01, epsilon=0.001) is True
    assert values_mismatch(None, 1.0, epsilon=0.001) is False
    assert values_mismatch(None, None, epsilon=0.001) is False


def test_compare_etf_row_reports_close_diff() -> None:
    db = {"close": 0.318, "open": 0.331, "high": 0.333, "low": 0.317}
    remote = {"close": 0.320, "open": 0.331, "high": 0.333, "low": 0.317}
    diffs = compare_etf_row(db, remote, epsilon=0.001)
    assert any(d["field"] == "close" for d in diffs)


def test_fill_and_validate_etf_inserts_missing_only() -> None:
    remote = [
        {
            "etf_code": "512170",
            "trade_date": date(2026, 7, 16),
            "open": 0.33,
            "high": 0.338,
            "low": 0.324,
            "close": 0.333,
            "volume": 1.0,
            "open_qfq": 0.33,
            "high_qfq": 0.338,
            "low_qfq": 0.324,
            "close_qfq": 0.333,
            "price_source": "hongsehuojian",
        },
        {
            "etf_code": "512170",
            "trade_date": date(2026, 7, 17),
            "open": 0.331,
            "high": 0.333,
            "low": 0.317,
            "close": 0.318,
            "volume": 1.0,
            "open_qfq": 0.331,
            "high_qfq": 0.333,
            "low_qfq": 0.317,
            "close_qfq": 0.318,
            "price_source": "hongsehuojian",
        },
    ]
    conn = MagicMock()
    summary = MagicMock()
    summary.mismatches = []
    summary.etf_mismatch_count = 0

    with (
        pytest.MonkeyPatch.context() as mp,
    ):
        mp.setattr(
            "scheduled_tasks.jobs.sync_hongsehuojian_fill_validate.existing_trade_dates",
            lambda *_a, **_k: {date(2026, 7, 17)},
        )
        inserted: list[list] = []

        def _insert(_conn: object, rows: list) -> int:
            inserted.append(list(rows))
            return len(rows)

        mp.setattr(
            "scheduled_tasks.jobs.sync_hongsehuojian_fill_validate.insert_etf_daily_bars_ignore_conflict",
            _insert,
        )
        mp.setattr(
            "scheduled_tasks.jobs.sync_hongsehuojian_fill_validate.fetch_etf_daily_rows",
            lambda *_a, **_k: {
                date(2026, 7, 17): {
                    "close": 0.318,
                    "open": 0.331,
                    "high": 0.333,
                    "low": 0.317,
                    "volume": 1.0,
                    "open_qfq": 0.331,
                    "high_qfq": 0.333,
                    "low_qfq": 0.317,
                    "close_qfq": 0.318,
                }
            },
        )
        fill_and_validate_etf(conn, "512170", remote, epsilon=0.001, summary=summary)

    assert summary.etf_fetched == 2
    assert summary.etf_filled == 1
    assert summary.etf_validated == 1
    assert len(inserted) == 1
    assert inserted[0][0]["trade_date"] == date(2026, 7, 16)
    assert summary.etf_mismatch_count == 0


def test_mean_positive_valuations() -> None:
    items = [
        {"valuationValue": "10"},
        {"valuationValue": "20"},
        {"valuationValue": "0"},
        {"valuationValue": None},
    ]
    assert _mean_positive_valuations(items) == pytest.approx(15.0)


def test_fetch_index_industry_weights_maps_levels(monkeypatch: pytest.MonkeyPatch) -> None:
    from scheduled_tasks.etf import hongsehuojian_client as client

    payloads = {
        2: {
            "latestDate": "20260331",
            "resultMap": {
                "最新": [
                    {
                        "industryName": "医药生物",
                        "weight": 91.5,
                        "report": "20260331",
                    }
                ]
            },
        },
        3: {
            "latestDate": "20260331",
            "resultMap": {
                "最新": [
                    {
                        "industryName": "医疗器械",
                        "weight": 50.0,
                        "report": "20260331",
                    }
                ]
            },
        },
        4: {
            "latestDate": "20260331",
            "resultMap": {
                "最新": [
                    {
                        "industryName": "医疗设备",
                        "weight": 25.0,
                        "report": "20260331",
                    }
                ]
            },
        },
    }

    def fake_api(path: str, params: dict, *, base_url: str = "") -> dict:
        assert "industryDistribution" in path
        return payloads[int(params["industryLevel"])]

    monkeypatch.setattr(client, "_api_get", fake_api)
    rows = client.fetch_index_industry_weights("399989.SZ")
    by_level = {(r["sw_level"], r["industry_name"]): r["weight_pct"] for r in rows}
    assert by_level[("sw1", "医药生物")] == pytest.approx(91.5)
    assert by_level[("sw2", "医疗器械")] == pytest.approx(50.0)
    assert by_level[("sw3", "医疗设备")] == pytest.approx(25.0)
    assert rows[0]["as_of_date"] == date(2026, 3, 31)


def test_valuation_only_skips_industry_weights(
    tmp_path: pytest.TempPathFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scheduled_tasks.jobs import sync_hongsehuojian_fill_validate as job

    monkeypatch.setattr(job, "SUMMARY_PATH", tmp_path / "summary.json")
    pe = {
        "tracking_index_code": "399989.SZ",
        "trade_date": date(2026, 7, 17),
        "current_pe_ttm": 26.0,
        "pe_ttm_avg_5y": 20.0,
        "pe_ttm_avg_10y": 18.0,
    }

    with (
        patch(
            "scheduled_tasks.jobs.sync_hongsehuojian_fill_validate.load_settings",
            return_value=MagicMock(database_url="postgresql://x"),
        ),
        patch(
            "scheduled_tasks.jobs.sync_hongsehuojian_fill_validate.connect"
        ) as connect_m,
        patch(
            "scheduled_tasks.jobs.sync_hongsehuojian_fill_validate.create_sync_run",
            return_value=1,
        ),
        patch("scheduled_tasks.jobs.sync_hongsehuojian_fill_validate.finish_sync_run") as finish_m,
        patch("scheduled_tasks.jobs.sync_hongsehuojian_fill_validate.ensure_index_row"),
        patch(
            "scheduled_tasks.jobs.sync_hongsehuojian_fill_validate.fetch_index_pe_snapshot",
            return_value=pe,
        ),
        patch(
            "scheduled_tasks.jobs.sync_hongsehuojian_fill_validate.refresh_index_valuation_snapshot"
        ) as upsert_pe,
        patch(
            "scheduled_tasks.jobs.sync_hongsehuojian_fill_validate.refresh_index_daily_metrics"
        ) as refresh_metrics,
        patch(
            "scheduled_tasks.jobs.sync_hongsehuojian_fill_validate.fetch_index_industry_weights"
        ) as fetch_w,
        patch(
            "scheduled_tasks.jobs.sync_hongsehuojian_fill_validate.refresh_index_industry_weights"
        ) as refresh_w,
        patch(
            "scheduled_tasks.jobs.sync_hongsehuojian_fill_validate.fetch_etf_daily_bundle"
        ) as fetch_etf,
    ):
        connect_m.return_value = MagicMock()
        out = job.run(mode="valuation-only")
    assert out.status == "success"
    upsert_pe.assert_called_once()
    refresh_metrics.assert_called_once()
    assert refresh_metrics.call_args.kwargs["time_interval"] == VALUATION_INTERVAL_RECENT
    assert refresh_metrics.call_args.kwargs["include_prices"] is False
    assert finish_m.call_args.kwargs["success_codes"] == ["399989.SZ"]
    fetch_w.assert_not_called()
    refresh_w.assert_not_called()
    fetch_etf.assert_not_called()


def test_fetch_index_pe_snapshot_rejects_empty_items_without_date(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scheduled_tasks.etf import hongsehuojian_client as client

    monkeypatch.setattr(
        client,
        "_fetch_pe_window",
        lambda *_a, **_k: {"valuation": 13.5, "items": []},
    )
    with pytest.raises(RuntimeError, match="missing valid dated PE record"):
        client.fetch_index_pe_snapshot("000300.SH")


def test_fetch_index_pe_snapshot_binds_date_and_pe_to_same_valid_record(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scheduled_tasks.etf import hongsehuojian_client as client

    def fake_fetch(_sec: str, interval: str, *, base_url: str = "") -> dict:
        del base_url
        if interval == client.VALUATION_INTERVAL_5Y:
            return {
                "valuation": 13.5,
                "items": [{"tradeDate": "2026-12-14", "valuationValue": None}],
            }
        return {
            "valuation": 13.5,
            "items": [{"tradeDate": "2026-12-11", "valuationValue": 13.5}],
        }

    monkeypatch.setattr(client, "_fetch_pe_window", fake_fetch)
    snap = client.fetch_index_pe_snapshot("000300.SH")
    assert snap["trade_date"] == date(2026, 12, 11)
    assert snap["current_pe_ttm"] == pytest.approx(13.5)


def test_refresh_index_valuation_snapshot_rejects_stale_rollback() -> None:
    from scheduled_tasks.jobs.sync_hongsehuojian_fill_validate import (
        SyncSummary,
        refresh_index_valuation_snapshot,
    )

    conn = MagicMock()
    summary = SyncSummary(index_code="000300.SH")
    with (
        patch(
            "scheduled_tasks.jobs.sync_hongsehuojian_fill_validate.fetch_index_valuation",
            return_value={"trade_date": date(2026, 7, 20), "current_pe_ttm": 14.0},
        ),
        patch(
            "scheduled_tasks.jobs.sync_hongsehuojian_fill_validate.upsert_index_valuation"
        ) as upsert_m,
    ):
        with pytest.raises(RuntimeError, match="stale valuation snapshot"):
            refresh_index_valuation_snapshot(
                conn,
                "000300.SH",
                {
                    "tracking_index_code": "000300.SH",
                    "trade_date": date(2026, 7, 17),
                    "current_pe_ttm": 13.8,
                    "pe_ttm_avg_5y": 12.5,
                    "pe_ttm_avg_10y": 12.8,
                },
                epsilon=0.001,
                summary=summary,
            )
    upsert_m.assert_not_called()


def test_valuation_only_marks_failed_when_target_end_not_published(
    tmp_path: pytest.TempPathFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scheduled_tasks.jobs import sync_hongsehuojian_fill_validate as job

    monkeypatch.setattr(job, "SUMMARY_PATH", tmp_path / "summary.json")
    pe = {
        "tracking_index_code": "000300.SH",
        "trade_date": date(2026, 7, 17),
        "current_pe_ttm": 14.0,
        "pe_ttm_avg_5y": 12.5,
        "pe_ttm_avg_10y": 12.8,
    }
    with (
        patch(
            "scheduled_tasks.jobs.sync_hongsehuojian_fill_validate.load_settings",
            return_value=MagicMock(database_url="postgresql://x"),
        ),
        patch("scheduled_tasks.jobs.sync_hongsehuojian_fill_validate.connect") as connect_m,
        patch(
            "scheduled_tasks.jobs.sync_hongsehuojian_fill_validate.create_sync_run",
            return_value=1,
        ),
        patch("scheduled_tasks.jobs.sync_hongsehuojian_fill_validate.finish_sync_run") as finish_m,
        patch("scheduled_tasks.jobs.sync_hongsehuojian_fill_validate.ensure_index_row"),
        patch(
            "scheduled_tasks.jobs.sync_hongsehuojian_fill_validate.fetch_index_pe_snapshot",
            return_value=pe,
        ),
        patch(
            "scheduled_tasks.jobs.sync_hongsehuojian_fill_validate.refresh_index_valuation_snapshot"
        ),
        patch(
            "scheduled_tasks.jobs.sync_hongsehuojian_fill_validate.refresh_index_daily_metrics"
        ),
    ):
        connect_m.return_value = MagicMock()
        out = job.run(
            mode="valuation-only",
            etf_code="510300",
            index_code="000300.SH",
            end=date(2026, 7, 20),
        )
    assert out.status == "failed"
    assert out.failure_count == 1
    assert finish_m.call_args.kwargs["success_codes"] == []
    assert "not published yet" in finish_m.call_args.kwargs["failures"][0]["error"]


def test_valuation_time_interval_for_mode() -> None:
    assert valuation_time_interval_for_mode("full") == VALUATION_INTERVAL_MAX
    assert valuation_time_interval_for_mode("valuation-only") == VALUATION_INTERVAL_RECENT
    assert valuation_time_interval_for_mode("incremental") == VALUATION_INTERVAL_RECENT
    with pytest.raises(ValueError):
        valuation_time_interval_for_mode("unknown")


def test_merge_index_metric_rows_combines_pe_and_pb() -> None:
    rows = merge_index_metric_rows(
        [
            {
                "index_code": "000300.SH",
                "trade_date": date(2026, 7, 20),
                "close": None,
                "pe_ttm": 14.3,
                "pb": None,
                "price_source": None,
                "valuation_source": "hongsehuojian",
            },
            {
                "index_code": "000300.SH",
                "trade_date": date(2026, 7, 20),
                "close": None,
                "pe_ttm": None,
                "pb": 1.45,
                "price_source": None,
                "valuation_source": "hongsehuojian",
            },
            {
                "index_code": "000300.SH",
                "trade_date": date(2026, 7, 20),
                "close": 4600.0,
                "pe_ttm": None,
                "pb": None,
                "price_source": "hongsehuojian",
                "valuation_source": None,
            },
        ]
    )
    assert len(rows) == 1
    assert rows[0]["pe_ttm"] == 14.3
    assert rows[0]["pb"] == 1.45
    assert rows[0]["close"] == 4600.0
    assert rows[0]["valuation_source"] == "hongsehuojian"
    assert rows[0]["price_source"] == "hongsehuojian"


def test_filter_unfinalized_closes_drops_intraday_today() -> None:
    now = datetime(2026, 7, 21, 11, 30, tzinfo=ZoneInfo("Asia/Shanghai"))
    assert is_final_ashare_close_date(date(2026, 7, 20), now=now) is True
    assert is_final_ashare_close_date(date(2026, 7, 21), now=now) is False
    rows = filter_unfinalized_closes(
        [
            {
                "index_code": "000300.SH",
                "trade_date": date(2026, 7, 21),
                "close": 4679.0,
                "pe_ttm": None,
                "pb": None,
                "price_source": "hongsehuojian",
                "valuation_source": None,
            },
            {
                "index_code": "000300.SH",
                "trade_date": date(2026, 7, 20),
                "close": 4598.0,
                "pe_ttm": 14.3,
                "pb": 1.45,
                "price_source": "hongsehuojian",
                "valuation_source": "hongsehuojian",
            },
        ],
        now=now,
    )
    assert len(rows) == 1
    assert rows[0]["trade_date"] == date(2026, 7, 20)


def test_upsert_index_daily_metrics_sql_shape() -> None:
    from scheduled_tasks.db import upsert_index_daily_metrics

    conn = MagicMock()
    cur = MagicMock()
    conn.cursor.return_value.__enter__.return_value = cur
    n = upsert_index_daily_metrics(
        conn,
        [
            {
                "index_code": "000300.SH",
                "trade_date": date(2026, 7, 20),
                "close": None,
                "pe_ttm": 14.3,
                "pb": 1.45,
                "price_source": None,
                "valuation_source": "hongsehuojian",
            }
        ],
    )
    assert n == 1
    sql = cur.executemany.call_args.args[0]
    assert "index_daily_metrics" in sql
    assert "coalesce(excluded.pe_ttm" in sql


def test_valuation_only_upstream_network_error_suppresses_early_slot_alert(
    tmp_path: pytest.TempPathFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """穿透真实红色火箭 HTTP 异常：网络抖动在前档静默，末档或手点正常告警。"""
    import urllib.error

    from scheduled_tasks.alert_gate import evaluate_alert_gate
    from scheduled_tasks.jobs import sync_hongsehuojian_fill_validate as job

    summary_path = tmp_path / "summary.json"
    monkeypatch.setattr(job, "SUMMARY_PATH", summary_path)
    monkeypatch.setattr("scheduled_tasks.etf.hongsehuojian_client.time.sleep", lambda _s: None)
    monkeypatch.setattr(
        "urllib.request.urlopen",
        lambda *_a, **_k: (_ for _ in ()).throw(
            urllib.error.URLError(OSError(101, "Network is unreachable"))
        ),
    )

    with (
        patch(
            "scheduled_tasks.jobs.sync_hongsehuojian_fill_validate.load_settings",
            return_value=MagicMock(database_url="postgresql://x"),
        ),
        patch("scheduled_tasks.jobs.sync_hongsehuojian_fill_validate.connect") as connect_m,
        patch(
            "scheduled_tasks.jobs.sync_hongsehuojian_fill_validate.create_sync_run",
            return_value=42,
        ),
        patch("scheduled_tasks.jobs.sync_hongsehuojian_fill_validate.finish_sync_run") as finish_m,
        patch("scheduled_tasks.jobs.sync_hongsehuojian_fill_validate.ensure_index_row"),
    ):
        connect_m.return_value = MagicMock()
        exit_code = job.main(
            [
                "--mode=valuation-only",
                "--etf-code=510300",
                "--index-code=000300.SH",
                "--end=2026-12-30",
            ]
        )

    assert exit_code == 1
    assert finish_m.call_args.kwargs["success_codes"] == []
    assert finish_m.call_args.kwargs["failures"][0]["code"] == "000300.SH"
    assert "Network is unreachable" in finish_m.call_args.kwargs["failures"][0]["error"]

    early = evaluate_alert_gate(
        job="sync_index_valuation",
        summary_path=summary_path,
        is_last_slot=False,
    )
    assert early.should_notify is False
    assert early.reason == "non_last_alarm_slot"

    last = evaluate_alert_gate(
        job="sync_index_valuation",
        summary_path=summary_path,
        is_last_slot=True,
    )
    assert last.should_notify is True
    assert last.reason == "last_slot_or_manual"


def test_valuation_only_db_or_ssl_error_remains_fatal_on_early_slot(
    tmp_path: pytest.TempPathFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """数据库异常、证书校验失败或收尾写库失败仍标 fatal，前档立即告警。"""
    import ssl
    import urllib.error

    from scheduled_tasks.alert_gate import evaluate_alert_gate
    from scheduled_tasks.etf.hongsehuojian_client import HongsehuojianUpstreamError
    from scheduled_tasks.jobs import sync_hongsehuojian_fill_validate as job

    monkeypatch.setattr("scheduled_tasks.etf.hongsehuojian_client.time.sleep", lambda _s: None)

    # 1. 非上游 DB 异常
    summary_db = tmp_path / "summary_db.json"
    monkeypatch.setattr(job, "SUMMARY_PATH", summary_db)
    with (
        patch(
            "scheduled_tasks.jobs.sync_hongsehuojian_fill_validate.load_settings",
            return_value=MagicMock(database_url="postgresql://x"),
        ),
        patch("scheduled_tasks.jobs.sync_hongsehuojian_fill_validate.connect") as connect_m,
        patch(
            "scheduled_tasks.jobs.sync_hongsehuojian_fill_validate.create_sync_run",
            return_value=1,
        ),
        patch("scheduled_tasks.jobs.sync_hongsehuojian_fill_validate.finish_sync_run"),
        patch("scheduled_tasks.jobs.sync_hongsehuojian_fill_validate.ensure_index_row"),
        patch(
            "scheduled_tasks.jobs.sync_hongsehuojian_fill_validate.refresh_index_daily_metrics",
            side_effect=RuntimeError("db connection lost"),
        ),
    ):
        connect_m.return_value = MagicMock()
        with pytest.raises(RuntimeError, match="db connection lost"):
            job.run(mode="valuation-only", etf_code="510300", index_code="000300.SH")
    d_db = evaluate_alert_gate(
        job="sync_index_valuation", summary_path=summary_db, is_last_slot=False
    )
    assert d_db.should_notify is True
    assert d_db.reason == "fatal_job_error"

    # 2. SSL 证书校验失败不按瞬时上游静默
    summary_ssl = tmp_path / "summary_ssl.json"
    monkeypatch.setattr(job, "SUMMARY_PATH", summary_ssl)
    monkeypatch.setattr(
        "urllib.request.urlopen",
        lambda *_a, **_k: (_ for _ in ()).throw(
            urllib.error.URLError(ssl.SSLCertVerificationError(1, "cert expired"))
        ),
    )
    with (
        patch(
            "scheduled_tasks.jobs.sync_hongsehuojian_fill_validate.load_settings",
            return_value=MagicMock(database_url="postgresql://x"),
        ),
        patch("scheduled_tasks.jobs.sync_hongsehuojian_fill_validate.connect") as connect_m,
        patch(
            "scheduled_tasks.jobs.sync_hongsehuojian_fill_validate.create_sync_run",
            return_value=2,
        ),
        patch("scheduled_tasks.jobs.sync_hongsehuojian_fill_validate.finish_sync_run"),
        patch("scheduled_tasks.jobs.sync_hongsehuojian_fill_validate.ensure_index_row"),
    ):
        connect_m.return_value = MagicMock()
        with pytest.raises(RuntimeError, match="hongsehuojian SSL error"):
            job.run(mode="valuation-only", etf_code="510300", index_code="000300.SH")
    d_ssl = evaluate_alert_gate(
        job="sync_index_valuation", summary_path=summary_ssl, is_last_slot=False
    )
    assert d_ssl.should_notify is True
    assert d_ssl.reason == "fatal_job_error"

    # 3. 上游失败但收尾写 sync_runs 时数据库断连 → 升级为 fatal 立即告警
    summary_finish = tmp_path / "summary_finish.json"
    monkeypatch.setattr(job, "SUMMARY_PATH", summary_finish)
    with (
        patch(
            "scheduled_tasks.jobs.sync_hongsehuojian_fill_validate.load_settings",
            return_value=MagicMock(database_url="postgresql://x"),
        ),
        patch("scheduled_tasks.jobs.sync_hongsehuojian_fill_validate.connect") as connect_m,
        patch(
            "scheduled_tasks.jobs.sync_hongsehuojian_fill_validate.create_sync_run",
            return_value=3,
        ),
        patch(
            "scheduled_tasks.jobs.sync_hongsehuojian_fill_validate.finish_sync_run",
            side_effect=RuntimeError("db write failed"),
        ),
        patch("scheduled_tasks.jobs.sync_hongsehuojian_fill_validate.ensure_index_row"),
        patch(
            "scheduled_tasks.jobs.sync_hongsehuojian_fill_validate.refresh_index_daily_metrics",
            side_effect=HongsehuojianUpstreamError("hongsehuojian network error: dns fail"),
        ),
    ):
        connect_m.return_value = MagicMock()
        with pytest.raises(RuntimeError, match="db write failed"):
            job.run(mode="valuation-only", etf_code="510300", index_code="000300.SH")
    d_finish = evaluate_alert_gate(
        job="sync_index_valuation", summary_path=summary_finish, is_last_slot=False
    )
    assert d_finish.should_notify is True
    assert d_finish.reason == "fatal_job_error"
