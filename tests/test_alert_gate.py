"""Bark 末档告警闸门测试：手点/末档/各生产者任务级崩溃必推，前档常规缺数静默。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from scheduled_tasks.alert_gate import evaluate_alert_gate, main


def _write_summary(path: Path, payload: dict) -> Path:
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return path


def test_last_slot_and_manual_default_always_notify(tmp_path: Path) -> None:
    summary = _write_summary(
        tmp_path / "partial.json",
        {
            "job": "sync_index_levels",
            "status": "partial",
            "failure_codes": ["000852.SH"],
            "errors": [{"index_code": "000852.SH", "error": "not published yet"}],
        },
    )
    for flag in (True, "true", "TRUE", "", None, "unexpected"):
        decision = evaluate_alert_gate(
            job="sync_index_levels",
            summary_path=summary,
            is_last_slot=flag,
        )
        assert decision.should_notify is True
        assert decision.reason == "last_slot_or_manual"


def test_non_last_alarm_slot_suppresses_regular_per_target_failures(tmp_path: Path) -> None:
    samples = [
        (
            "sync_index_levels",
            {
                "status": "partial",
                "errors": [{"index_code": "000852.SH", "error": "not published yet"}],
            },
        ),
        (
            "sync_fund_nav",
            {
                "status": "partial",
                "errors": [{"fund_code": "004752", "error": "unit nav not published yet"}],
            },
        ),
        (
            "sync_index_valuation",
            {
                "status": "failed",
                "error_summary": [{"code": "000300.SH", "error": "valuation not published yet"}],
            },
        ),
        (
            "sync_etf_kline",
            {
                "status": "partial",
                "error_summary": [{"code": "510300", "error": "timeout"}],
            },
        ),
        (
            "sync_index_top_holdings",
            {
                "status": "partial",
                "errors": [{"index_code": "000300.SH", "error": "top holdings not published yet"}],
            },
        ),
        (
            "sync_xian_real_estate",
            {
                "status": "partial",
                "errors": [{"code": "nbs_70city", "error": "timeout"}],
            },
        ),
    ]
    for idx, (job, payload) in enumerate(samples):
        summary = _write_summary(tmp_path / f"ok_{idx}.json", payload)
        decision = evaluate_alert_gate(
            job=job,
            summary_path=summary,
            is_last_slot="false",
        )
        assert decision.should_notify is False, f"{job} 常规标的失败应在前档静默"
        assert decision.reason == "non_last_alarm_slot"


def test_non_last_slot_notifies_on_all_producer_fatal_summary_formats(tmp_path: Path) -> None:
    """用全部 6 个生产者的真实任务级崩溃摘要回放，前档必须全部告警。"""
    fatal_cases = [
        # 1. 估值任务顶层异常（无标的代码 + traceback，带或不带 fatal 字段）
        (
            "sync_index_valuation",
            {
                "status": "failed",
                "error_summary": [{"error": "db down", "traceback": "Traceback ..."}],
            },
        ),
        (
            "sync_index_valuation",
            {
                "status": "failed",
                "error_summary": [
                    {"error": "db down", "traceback": "Traceback ...", "fatal": True}
                ],
            },
        ),
        # 2. 前十大持仓：运行记录收尾失败（index_code=""）
        (
            "sync_index_top_holdings",
            {
                "status": "partial",
                "errors": [{"index_code": "", "error": "could not close sync run: timeout"}],
            },
        ),
        # 3. 前十大持仓：入口顶层异常（index_code=""）
        (
            "sync_index_top_holdings",
            {
                "status": "failed",
                "errors": [{"index_code": "", "error": "connection lost"}],
            },
        ),
        # 4. 前十大持仓：回滚失败并中止剩余指数（标的代码非空但 fatal=True）
        (
            "sync_index_top_holdings",
            {
                "status": "partial",
                "errors": [
                    {"index_code": "000905.SH", "error": "db error"},
                    {
                        "index_code": "000905.SH",
                        "error": "database connection lost; remaining indices were not synced",
                        "fatal": True,
                    },
                ],
            },
        ),
        # 5. 指数收盘 / 基金净值 / ETF 日 K / 西安楼市顶层异常（"*"）
        (
            "sync_index_levels",
            {"status": "failed", "errors": [{"index_code": "*", "error": "db refused"}]},
        ),
        (
            "sync_fund_nav",
            {"status": "failed", "errors": [{"fund_code": "*", "error": "db refused"}]},
        ),
        (
            "sync_etf_kline",
            {"status": "failed", "error_summary": [{"code": "*", "error": "pool error"}]},
        ),
        (
            "sync_xian_real_estate",
            {"status": "failed", "errors": [{"code": "*", "error": "db refused"}]},
        ),
    ]
    for idx, (job, payload) in enumerate(fatal_cases):
        summary = _write_summary(tmp_path / f"fatal_{idx}.json", payload)
        decision = evaluate_alert_gate(
            job=job,
            summary_path=summary,
            is_last_slot=False,
        )
        assert decision.should_notify is True, f"case {idx} ({job}) 崩溃被误静默"
        assert decision.reason == "fatal_job_error"


def test_non_last_slot_notifies_on_missing_broken_or_empty_summary(tmp_path: Path) -> None:
    d_missing = evaluate_alert_gate(
        job="sync_index_levels",
        summary_path=tmp_path / "missing.json",
        is_last_slot=False,
    )
    assert d_missing.should_notify is True
    assert d_missing.reason == "summary_missing"

    broken = tmp_path / "broken.json"
    broken.write_text("{bad json", encoding="utf-8")
    d_broken = evaluate_alert_gate(
        job="sync_index_levels",
        summary_path=broken,
        is_last_slot=False,
    )
    assert d_broken.should_notify is True
    assert d_broken.reason == "summary_unreadable"

    empty_errors = _write_summary(
        tmp_path / "empty_errors.json",
        {"status": "failed", "errors": []},
    )
    d_empty = evaluate_alert_gate(
        job="sync_index_levels",
        summary_path=empty_errors,
        is_last_slot=False,
    )
    assert d_empty.should_notify is True
    assert d_empty.reason == "summary_empty_errors"


def test_corrupted_target_and_fatal_fields_fail_open(tmp_path: Path) -> None:
    """非字符串标的代码、空代码混杂 source、非布尔 fatal 均必须按 fail-open 立即告警。"""
    corrupted_payloads = [
        {"status": "failed", "errors": [{"index_code": [], "error": "bad"}]},
        {"status": "failed", "errors": [{"index_code": "", "source": "csindex", "error": "bad"}]},
        {"status": "failed", "errors": [{"index_code": "000300.SH", "fatal": "true"}]},
        {"status": "failed", "errors": [{"index_code": "000300.SH", "fatal": None}]},
    ]
    for idx, payload in enumerate(corrupted_payloads):
        path = _write_summary(tmp_path / f"corrupt_{idx}.json", payload)
        decision = evaluate_alert_gate(
            job="sync_index_levels",
            summary_path=path,
            is_last_slot=False,
        )
        assert decision.should_notify is True, f"corrupted case {idx} 应按 fail-open 告警"
        assert decision.reason == "fatal_job_error"

    explicit_false = _write_summary(
        tmp_path / "explicit_false.json",
        {"status": "partial", "errors": [{"index_code": "000300.SH", "fatal": False}]},
    )
    decision_ok = evaluate_alert_gate(
        job="sync_index_levels",
        summary_path=explicit_false,
        is_last_slot=False,
    )
    assert decision_ok.should_notify is False


def test_cli_writes_github_output(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    valid = _write_summary(
        tmp_path / "valid.json",
        {"status": "partial", "errors": [{"index_code": "000852.SH", "error": "lag"}]},
    )

    gh_out_quiet = tmp_path / "quiet.txt"
    monkeypatch.setenv("GITHUB_OUTPUT", str(gh_out_quiet))
    assert (
        main(
            [
                "--job",
                "sync_index_levels",
                "--summary-path",
                str(valid),
                "--is-last-slot",
                "false",
                "--github-output",
            ]
        )
        == 0
    )
    quiet_content = gh_out_quiet.read_text(encoding="utf-8")
    assert "should_notify=false\n" in quiet_content
    assert "reason=non_last_alarm_slot\n" in quiet_content
    assert "job_key=sync_index_levels\n" in quiet_content

    gh_out_notify = tmp_path / "notify.txt"
    monkeypatch.setenv("GITHUB_OUTPUT", str(gh_out_notify))
    assert (
        main(
            [
                "--job",
                "sync_index_levels",
                "--summary-path",
                str(valid),
                "--is-last-slot",
                "true",
                "--github-output",
            ]
        )
        == 0
    )
    notify_content = gh_out_notify.read_text(encoding="utf-8")
    assert "should_notify=true\n" in notify_content
    assert "reason=last_slot_or_manual\n" in notify_content
