"""A 股交易日探针单测（mock HTTP，不连远端）。"""

from datetime import date
from pathlib import Path
from unittest.mock import patch

from scheduled_tasks.market.ashare_trading_day import (
    TradingDayCheck,
    check_ashare_trading_day,
    is_trading_day_holiday_cn,
    write_github_output,
)


def test_weekend_not_trading_even_if_tiaoxiu() -> None:
    # 2026-10-10 调休上班（周六）仍非 A 股交易日
    off: set[date] = set()
    assert is_trading_day_holiday_cn(date(2026, 10, 10), off_days=off) is False


def test_weekday_holiday_closed() -> None:
    off = {date(2026, 10, 1)}
    assert is_trading_day_holiday_cn(date(2026, 10, 1), off_days=off) is False


def test_normal_weekday_open() -> None:
    assert is_trading_day_holiday_cn(date(2026, 7, 22), off_days=set()) is True


def test_primary_holiday_cn_open() -> None:
    with patch(
        "scheduled_tasks.market.ashare_trading_day.fetch_holiday_cn_off_days",
        return_value=set(),
    ):
        result = check_ashare_trading_day(date(2026, 7, 22))
    assert result == TradingDayCheck(
        cal_date="2026-07-22",
        should_run=True,
        is_trading_day="true",
        source="holiday-cn",
        error="",
        prev_trading_day="2026-07-21",
    )


def test_primary_holiday_cn_closed() -> None:
    with patch(
        "scheduled_tasks.market.ashare_trading_day.fetch_holiday_cn_off_days",
        return_value={date(2026, 10, 1)},
    ):
        result = check_ashare_trading_day(date(2026, 10, 1))
    assert result.should_run is False
    assert result.is_trading_day == "false"
    assert result.source == "holiday-cn"


def test_fallback_tencent_when_primary_fails() -> None:
    with (
        patch(
            "scheduled_tasks.market.ashare_trading_day.fetch_holiday_cn_off_days",
            side_effect=RuntimeError("boom"),
        ),
        patch(
            "scheduled_tasks.market.ashare_trading_day.check_via_tencent",
            return_value=False,
        ),
    ):
        result = check_ashare_trading_day(date(2026, 10, 1))
    assert result.should_run is False
    assert result.is_trading_day == "false"
    assert result.source == "tencent"
    assert "holiday-cn" in result.error


def test_fail_open_when_all_sources_fail() -> None:
    with (
        patch(
            "scheduled_tasks.market.ashare_trading_day.fetch_holiday_cn_off_days",
            side_effect=RuntimeError("primary down"),
        ),
        patch(
            "scheduled_tasks.market.ashare_trading_day.check_via_tencent",
            side_effect=RuntimeError("backup down"),
        ),
    ):
        result = check_ashare_trading_day(date(2026, 7, 22))
    assert result.should_run is True
    assert result.is_trading_day == "unknown"
    assert result.source == "none"
    assert result.prev_trading_day == "2026-07-21"
    assert "primary down" in result.error
    assert "backup down" in result.error


def test_fallback_tencent_open() -> None:
    with (
        patch(
            "scheduled_tasks.market.ashare_trading_day.fetch_holiday_cn_off_days",
            side_effect=RuntimeError("boom"),
        ),
        patch(
            "scheduled_tasks.market.ashare_trading_day.check_via_tencent",
            return_value=True,
        ),
    ):
        result = check_ashare_trading_day(date(2026, 7, 22))
    assert result.should_run is True
    assert result.is_trading_day == "true"
    assert result.source == "tencent"


def test_fallback_tencent_inconclusive_fail_open() -> None:
    with (
        patch(
            "scheduled_tasks.market.ashare_trading_day.fetch_holiday_cn_off_days",
            side_effect=RuntimeError("boom"),
        ),
        patch(
            "scheduled_tasks.market.ashare_trading_day.check_via_tencent",
            return_value=None,
        ),
    ):
        result = check_ashare_trading_day(date(2026, 10, 1))
    assert result.should_run is True
    assert result.is_trading_day == "unknown"
    assert result.source == "none"
    assert "inconclusive" in result.error


def test_write_github_output_lowercase_should_run(tmp_path: Path, monkeypatch) -> None:
    out = tmp_path / "github_output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))
    write_github_output(
        TradingDayCheck(
            cal_date="2026-07-22",
            should_run=True,
            is_trading_day="true",
            source="holiday-cn",
            error="",
            prev_trading_day="2026-07-21",
        )
    )
    write_github_output(
        TradingDayCheck(
            cal_date="2026-10-01",
            should_run=False,
            is_trading_day="false",
            source="holiday-cn",
            error="",
            prev_trading_day="2026-09-30",
        )
    )
    text = out.read_text(encoding="utf-8")
    assert "should_run=true\n" in text
    assert "should_run=false\n" in text
    assert "should_run=True" not in text
    assert "should_run=False" not in text
    assert "prev_trading_day=2026-07-21\n" in text
    assert "prev_trading_day=2026-09-30\n" in text


def test_prev_trading_day_skips_weekend_and_long_holiday() -> None:
    # 周一 2026-07-20 → 上周五 2026-07-17
    with patch(
        "scheduled_tasks.market.ashare_trading_day.fetch_holiday_cn_off_days",
        return_value=set(),
    ):
        mon = check_ashare_trading_day(date(2026, 7, 20))
    assert mon.should_run is True
    assert mon.prev_trading_day == "2026-07-17"

    # 国庆 10-01..10-07 休市，10-08（周四）→ 上一交易日 09-30（周三）
    oct_off = {date(2026, 10, d) for d in range(1, 8)}
    with patch(
        "scheduled_tasks.market.ashare_trading_day.fetch_holiday_cn_off_days",
        return_value=oct_off,
    ):
        after_holiday = check_ashare_trading_day(date(2026, 10, 8))
    assert after_holiday.should_run is True
    assert after_holiday.prev_trading_day == "2026-09-30"


def test_prev_trading_day_crosses_year_boundary() -> None:
    def fake_off_days(year: int) -> set[date]:
        if year == 2026:
            return {date(2026, 1, 1), date(2026, 1, 2)}
        if year == 2025:
            return set()
        raise AssertionError(f"unexpected year: {year}")

    with patch(
        "scheduled_tasks.market.ashare_trading_day.fetch_holiday_cn_off_days",
        side_effect=fake_off_days,
    ):
        # 2026-01-05 周一（1-1、1-2 放假，1-3、1-4 周末）→ 2025-12-31 周三
        result = check_ashare_trading_day(date(2026, 1, 5))
    assert result.should_run is True
    assert result.prev_trading_day == "2025-12-31"
