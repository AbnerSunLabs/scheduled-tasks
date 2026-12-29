"""Bark 末档告警闸门测试：中间重试档静默，末档/崩溃/手点立即推送。"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from scheduled_tasks.alert_gate import evaluate_alert_gate, main

SH = ZoneInfo("Asia/Shanghai")


def _write_summary(path: Path, payload: dict) -> Path:
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return path


def test_index_levels_suppresses_early_slots_and_notifies_on_last_slot(tmp_path: Path) -> None:
    summary = _write_summary(
        tmp_path / "summary.json",
        {
            "job": "sync_index_levels",
            "status": "partial",
            "failure_codes": ["000852.SH"],
            "errors": [{"index_code": "000852.SH", "error": "not published yet"}],
        },
    )
    # 19:31 与 20:31（均早于最后一档 21:30）静默
    for hour, minute in ((19, 31), (20, 31), (21, 24)):
        decision = evaluate_alert_gate(
            job="sync_index_levels",
            summary_path=summary,
            session_date="2026-12-28",
            now=datetime(2026, 12, 28, hour, minute, tzinfo=SH),
        )
        assert decision.should_notify is False
        assert "before_last_slot(21:30)" in decision.reason

    # 进入 21:30 前 5 分钟缓冲或 21:31 末档，必须告警
    for hour, minute in ((21, 25), (21, 31)):
        decision = evaluate_alert_gate(
            job="sync_index_levels",
            summary_path=summary,
            session_date="2026-12-28",
            now=datetime(2026, 12, 28, hour, minute, tzinfo=SH),
        )
        assert decision.should_notify is True
        assert decision.reason == "last_slot_reached"


def test_fund_nav_suppresses_2130_and_2230_and_notifies_at_2330(tmp_path: Path) -> None:
    summary = _write_summary(
        tmp_path / "summary.json",
        {
            "job": "sync_fund_nav",
            "status": "partial",
            "failure_codes": ["004752"],
            "errors": [{"fund_code": "004752", "error": "unit nav not published yet"}],
        },
    )
    for hour, minute in ((21, 31), (22, 30)):
        decision = evaluate_alert_gate(
            job="sync_fund_nav",
            summary_path=summary,
            session_date="2026-12-28",
            now=datetime(2026, 12, 28, hour, minute, tzinfo=SH),
        )
        assert decision.should_notify is False

    last_slot = evaluate_alert_gate(
        job="sync_fund_nav",
        summary_path=summary,
        session_date="2026-12-28",
        now=datetime(2026, 12, 28, 23, 30, tzinfo=SH),
    )
    assert last_slot.should_notify is True
    assert last_slot.reason == "last_slot_reached"


def test_fail_open_on_manual_crash_or_date_mismatch(tmp_path: Path) -> None:
    valid_summary = _write_summary(
        tmp_path / "valid.json",
        {"status": "partial", "errors": [{"index_code": "000852.SH", "error": "lag"}]},
    )
    fatal_summary = _write_summary(
        tmp_path / "fatal.json",
        {"status": "failed", "errors": [{"index_code": "*", "error": "db connection refused"}]},
    )
    early = datetime(2026, 12, 28, 19, 31, tzinfo=SH)

    # 手点不填日期
    d_manual = evaluate_alert_gate(
        job="sync_index_levels", summary_path=valid_summary, session_date="", now=early
    )
    assert d_manual.should_notify is True
    assert d_manual.reason == "manual_no_session_date"

    # 跨午夜或手填历史日期
    d_past = evaluate_alert_gate(
        job="sync_index_levels",
        summary_path=valid_summary,
        session_date="2026-12-27",
        now=early,
    )
    assert d_past.should_notify is True
    assert d_past.reason == "session_date_mismatch"

    # 摘要缺失
    d_missing = evaluate_alert_gate(
        job="sync_index_levels",
        summary_path=tmp_path / "missing.json",
        session_date="2026-12-28",
        now=early,
    )
    assert d_missing.should_notify is True
    assert d_missing.reason == "summary_missing"

    # 任务级崩溃（"*"）即使在第一档也要立刻告警
    d_fatal = evaluate_alert_gate(
        job="sync_index_levels",
        summary_path=fatal_summary,
        session_date="2026-12-28",
        now=early,
    )
    assert d_fatal.should_notify is True
    assert d_fatal.reason == "fatal_job_error"


def test_index_top_holdings_uses_previous_weekday_session_date(tmp_path: Path) -> None:
    summary = _write_summary(
        tmp_path / "holdings.json",
        {"status": "partial", "errors": [{"index_code": "000300.SH", "error": "stale"}]},
    )
    # 2026-12-28 是周一，前一工作日是上周五 2026-12-25
    monday_0941 = datetime(2026, 12, 28, 9, 41, tzinfo=SH)
    assert (
        evaluate_alert_gate(
            job="sync_index_top_holdings",
            summary_path=summary,
            session_date="2026-12-25",
            now=monday_0941,
        ).should_notify
        is False
    )
    # 传当天日期不符合早盘闹钟口径，直接告警
    assert (
        evaluate_alert_gate(
            job="sync_index_top_holdings",
            summary_path=summary,
            session_date="2026-12-28",
            now=monday_0941,
        ).should_notify
        is True
    )
    # 10:40 末档必须告警
    monday_1040 = datetime(2026, 12, 28, 10, 40, tzinfo=SH)
    assert (
        evaluate_alert_gate(
            job="sync_index_top_holdings",
            summary_path=summary,
            session_date="2026-12-25",
            now=monday_1040,
        ).should_notify
        is True
    )


def test_etf_kline_and_sunday_jobs(tmp_path: Path) -> None:
    summary = _write_summary(
        tmp_path / "etf.json",
        {"status": "partial", "error_summary": [{"code": "510300", "error": "timeout"}]},
    )
    # 工作日 16:01 incremental 静默；20:15 告警；带 codes 或 full 立即告警
    assert (
        evaluate_alert_gate(
            job="sync_etf_kline",
            summary_path=summary,
            session_date="2026-12-28",
            mode="incremental",
            now=datetime(2026, 12, 28, 16, 1, tzinfo=SH),
        ).should_notify
        is False
    )
    assert (
        evaluate_alert_gate(
            job="sync_etf_kline",
            summary_path=summary,
            session_date="2026-12-28",
            mode="incremental",
            codes="510300",
            now=datetime(2026, 12, 28, 16, 1, tzinfo=SH),
        ).should_notify
        is True
    )
    assert (
        evaluate_alert_gate(
            job="sync_etf_kline",
            summary_path=summary,
            session_date="2026-12-28",
            mode="incremental",
            now=datetime(2026, 12, 28, 20, 15, tzinfo=SH),
        ).should_notify
        is True
    )
    # 2026-12-27 是周日：adj_check 10:05 静默、11:00 告警；工作日手点 adj_check 立即告警
    assert (
        evaluate_alert_gate(
            job="sync_etf_kline",
            summary_path=summary,
            mode="adj_check",
            now=datetime(2026, 12, 27, 10, 5, tzinfo=SH),
        ).should_notify
        is False
    )
    assert (
        evaluate_alert_gate(
            job="sync_etf_kline",
            summary_path=summary,
            mode="adj_check",
            now=datetime(2026, 12, 27, 11, 0, tzinfo=SH),
        ).should_notify
        is True
    )
    assert (
        evaluate_alert_gate(
            job="sync_etf_kline",
            summary_path=summary,
            mode="adj_check",
            now=datetime(2026, 12, 28, 10, 5, tzinfo=SH),
        ).should_notify
        is True
    )
    # 西安楼市周日 10:05 incremental 静默、full 立即告警、11:00 告警
    assert (
        evaluate_alert_gate(
            job="sync_xian_real_estate",
            summary_path=summary,
            session_date="2026-12-27",
            mode="incremental",
            now=datetime(2026, 12, 27, 10, 5, tzinfo=SH),
        ).should_notify
        is False
    )
    assert (
        evaluate_alert_gate(
            job="sync_xian_real_estate",
            summary_path=summary,
            session_date="2026-12-27",
            mode="full",
            now=datetime(2026, 12, 27, 10, 5, tzinfo=SH),
        ).should_notify
        is True
    )


def test_cli_writes_github_output(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from scheduled_tasks import alert_gate

    fixed_early = datetime(2026, 12, 28, 19, 31, tzinfo=SH)
    monkeypatch.setattr(
        alert_gate,
        "evaluate_alert_gate",
        lambda **kwargs: evaluate_alert_gate(**kwargs, now=fixed_early),
    )
    gh_out = tmp_path / "github_output.txt"
    monkeypatch.setenv("GITHUB_OUTPUT", str(gh_out))
    rc = main(
        [
            "--job",
            "sync_index_levels",
            "--summary-path",
            str(tmp_path / "missing.json"),
            "--session-date",
            "2026-12-28",
            "--github-output",
        ]
    )
    assert rc == 0
    content = gh_out.read_text(encoding="utf-8")
    assert "should_notify=true\n" in content
    assert "reason=summary_missing\n" in content
    assert "job_key=sync_index_levels\n" in content

    gh_out_quiet = tmp_path / "github_output_quiet.txt"
    monkeypatch.setenv("GITHUB_OUTPUT", str(gh_out_quiet))
    valid = _write_summary(
        tmp_path / "valid.json",
        {"status": "partial", "errors": [{"index_code": "000852.SH", "error": "lag"}]},
    )
    rc2 = main(
        [
            "--job",
            "sync_index_levels",
            "--summary-path",
            str(valid),
            "--session-date",
            "2026-12-28",
            "--github-output",
        ]
    )
    assert rc2 == 0
    quiet_content = gh_out_quiet.read_text(encoding="utf-8")
    assert "should_notify=false\n" in quiet_content
    assert "reason=before_last_slot(21:30)\n" in quiet_content
