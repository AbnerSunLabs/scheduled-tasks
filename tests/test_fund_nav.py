"""502010 单位净值：上海日期，当天没公布则记为未覆盖。"""

from __future__ import annotations

import re
from datetime import date
from pathlib import Path

import pytest

from scheduled_tasks.etf.eastmoney_fund_nav import fetch_fund_nav, parse_fund_nav_script
from scheduled_tasks.jobs.sync_fund_nav import FUND_CODES, covers_session


def test_parse_uses_shanghai_date_and_keeps_the_later_duplicate() -> None:
    script = (
        'var Data_netWorthTrend = ['
        '{"x":1514822400000,"y":1,"equityReturn":0},'
        '{"x":1514822400000,"y":1.1,"equityReturn":0},'
        '{"x":1793808000000,"y":1.3281,"equityReturn":1}];'
    )
    assert parse_fund_nav_script(script, "502010") == [
        {"fund_code": "502010", "nav_date": "2018-01-02", "unit_nav": 1.1, "source": "eastmoney"},
        {"fund_code": "502010", "nav_date": "2026-11-05", "unit_nav": 1.3281, "source": "eastmoney"},
    ]
    assert parse_fund_nav_script("var other = [];", "502010") == []


def test_fetch_rejects_a_bad_code_before_request() -> None:
    def fail(_url: str) -> str:
        raise AssertionError("should not request")

    with pytest.raises(RuntimeError, match="6 digits"):
        fetch_fund_nav("502010.SZ", http_get_text=fail)


def test_session_is_covered_only_when_that_day_is_present() -> None:
    rows = [{"nav_date": "2026-11-06", "unit_nav": 1.18}]
    assert covers_session(rows, date(2026, 11, 6)) is True
    assert covers_session(rows, date(2026, 11, 7)) is False
    assert FUND_CODES == ("004752", "502010", "022424", "162412")


def test_db_dispatch_alarm_checks_all_fund_codes() -> None:
    migrations_dir = (
        Path(__file__).resolve().parents[1] / "src/scheduled_tasks/models/migrations"
    )
    for filename in (
        "20261108_fund_nav_daily.sql",
        "20261214_dispatch_fund_nav_all_codes.sql",
    ):
        sql = (migrations_dir / filename).read_text(encoding="utf-8")
        match = re.search(r"expected_codes\s+constant\s+text\[\]\s*:=\s*array\[([^\]]+)\]", sql)
        assert match is not None, f"missing expected_codes array in {filename}"
        sql_codes = tuple(re.findall(r"'(\d{6})'", match.group(1)))
        assert sql_codes == FUND_CODES, f"{filename} fund codes drifted from FUND_CODES"
        assert "cardinality(expected_codes)" in sql


def test_run_marks_failed_and_finishes_sync_run_on_crash(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import json
    from unittest.mock import MagicMock

    from scheduled_tasks.jobs import sync_fund_nav as job

    summary_file = tmp_path / "sync_fund_nav_summary.json"
    monkeypatch.setattr(job, "SUMMARY_PATH", summary_file)
    monkeypatch.setattr(
        job, "load_settings", lambda: MagicMock(database_url="postgresql://x")
    )
    conn = MagicMock()
    monkeypatch.setattr(job, "connect", lambda _url: conn)
    monkeypatch.setattr(job, "create_sync_run", lambda *_a, **_k: 42)
    finish_m = MagicMock()
    monkeypatch.setattr(job, "finish_sync_run", finish_m)
    monkeypatch.setattr(
        job, "sync_fund_navs", MagicMock(side_effect=RuntimeError("unexpected crash"))
    )

    with pytest.raises(RuntimeError, match="unexpected crash"):
        job.run()

    finish_m.assert_called_once()
    assert finish_m.call_args.args[1] == 42
    written = json.loads(summary_file.read_text(encoding="utf-8"))
    assert written["status"] == "failed"
    assert written["run_id"] == 42
