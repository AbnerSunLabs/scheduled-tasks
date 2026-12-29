"""Bark 失败告警闸门：多档重试的定时任务仅在最后一档仍失败或异常崩溃时推送。"""

from __future__ import annotations

import argparse
import json
import os
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Any, Literal
from zoneinfo import ZoneInfo

from scheduled_tasks.market.ashare_trading_day import prev_weekday

SHANGHAI = ZoneInfo("Asia/Shanghai")
# 距离最后一档不足 5 分钟时即视为已进入最后一档，避免因秒级偏差或提前调度误静默
LAST_SLOT_GRACE_MINUTES = 5
WORKDAYS = frozenset({0, 1, 2, 3, 4})
SUNDAY = frozenset({6})

SessionDateMode = Literal["today", "prev_weekday", "none"]


@dataclass(frozen=True)
class AlarmSlotRule:
    """单个定时任务的末档告警判定规则。"""

    dispatch_function: str
    weekdays: frozenset[int]
    last_hour: int
    last_minute: int
    session_date_mode: SessionDateMode
    expected_mode: str | None = None

    @property
    def last_slot_time(self) -> time:
        return time(self.last_hour, self.last_minute)


# 与 tests/test_alarm_slots.py 的 DEPLOYED_ALARMS 严格对账（修改闹钟时点时测试会强制同步）
LAST_ALARM_SLOTS: dict[str, AlarmSlotRule] = {
    "sync_index_levels": AlarmSlotRule(
        dispatch_function="dispatch_index_level_sync",
        weekdays=WORKDAYS,
        last_hour=21,
        last_minute=30,
        session_date_mode="today",
    ),
    "sync_fund_nav": AlarmSlotRule(
        dispatch_function="dispatch_fund_nav_sync",
        weekdays=WORKDAYS,
        last_hour=23,
        last_minute=30,
        session_date_mode="today",
    ),
    "sync_index_valuation": AlarmSlotRule(
        dispatch_function="dispatch_index_valuation",
        weekdays=WORKDAYS,
        last_hour=21,
        last_minute=15,
        session_date_mode="today",
        expected_mode="valuation-only",
    ),
    "sync_etf_kline_evening": AlarmSlotRule(
        dispatch_function="dispatch_etf_kline_evening",
        weekdays=WORKDAYS,
        last_hour=20,
        last_minute=15,
        session_date_mode="today",
        expected_mode="incremental",
    ),
    "sync_etf_adj_check": AlarmSlotRule(
        dispatch_function="dispatch_etf_adj_check",
        weekdays=SUNDAY,
        last_hour=11,
        last_minute=0,
        session_date_mode="none",
        expected_mode="adj_check",
    ),
    "sync_index_top_holdings": AlarmSlotRule(
        dispatch_function="dispatch_index_top_holdings_morning",
        weekdays=WORKDAYS,
        last_hour=10,
        last_minute=40,
        session_date_mode="prev_weekday",
    ),
    "sync_xian_real_estate": AlarmSlotRule(
        dispatch_function="dispatch_xian_real_estate",
        weekdays=SUNDAY,
        last_hour=11,
        last_minute=0,
        session_date_mode="today",
        expected_mode="incremental",
    ),
}

_FATAL_ERROR_MARKERS = ("index_code", "fund_code", "code", "source")


@dataclass(frozen=True)
class AlertGateDecision:
    should_notify: bool
    reason: str
    job_key: str


def resolve_job_key(job: str, mode: str = "") -> str:
    """把复用同一工作流的任务映射到具体的闹钟规则键。"""
    key = job.strip()
    normalized_mode = mode.strip()
    if key == "sync_etf_kline":
        if normalized_mode == "adj_check":
            return "sync_etf_adj_check"
        if normalized_mode == "incremental":
            return "sync_etf_kline_evening"
    return key


def _has_fatal_job_error(summary: dict[str, Any]) -> bool:
    """摘要中含 '*' 标记表示任务级未捕获崩溃（如连库失败），中间档也必须立即告警。"""
    for list_key in ("errors", "error_summary"):
        items = summary.get(list_key)
        if not isinstance(items, list):
            continue
        for item in items:
            if not isinstance(item, dict):
                continue
            for field_name in _FATAL_ERROR_MARKERS:
                if str(item.get(field_name) or "").strip() == "*":
                    return True
    return False


def _load_valid_summary(summary_path: Path | None) -> tuple[dict[str, Any] | None, str]:
    if summary_path is None or not summary_path.is_file():
        return None, "summary_missing"
    try:
        data = json.loads(summary_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None, "summary_unreadable"
    if not isinstance(data, dict):
        return None, "summary_invalid"
    if str(data.get("status") or "") not in {"partial", "failed"}:
        return None, "summary_unexpected_status"
    if _has_fatal_job_error(data):
        return None, "fatal_job_error"
    return data, ""


def evaluate_alert_gate(
    *,
    job: str,
    summary_path: Path | None,
    session_date: str = "",
    mode: str = "",
    codes: str = "",
    manual: bool = False,
    now: datetime | None = None,
) -> AlertGateDecision:
    """判断是否应发送 Bark 失败告警。不确定或异常崩溃时一律返回 should_notify=True。"""
    job_key = resolve_job_key(job, mode)
    rule = LAST_ALARM_SLOTS.get(job_key)
    if rule is None:
        return AlertGateDecision(True, "unknown_job", job_key)

    if manual or codes.strip():
        return AlertGateDecision(True, "manual_run", job_key)

    if rule.expected_mode is not None and mode.strip() != rule.expected_mode:
        return AlertGateDecision(True, "non_scheduled_mode", job_key)

    now_sh = (now or datetime.now(SHANGHAI)).astimezone(SHANGHAI)
    today_sh = now_sh.date()
    if today_sh.weekday() not in rule.weekdays:
        return AlertGateDecision(True, "non_scheduled_weekday", job_key)

    raw_session = session_date.strip()
    if rule.session_date_mode == "none":
        if raw_session:
            return AlertGateDecision(True, "unexpected_session_date", job_key)
    else:
        if not raw_session:
            return AlertGateDecision(True, "manual_no_session_date", job_key)
        try:
            parsed_session = date.fromisoformat(raw_session)
        except ValueError:
            return AlertGateDecision(True, "invalid_session_date", job_key)
        expected_day = (
            today_sh if rule.session_date_mode == "today" else prev_weekday(today_sh)
        )
        if parsed_session != expected_day:
            return AlertGateDecision(True, "session_date_mismatch", job_key)

    _summary, summary_err = _load_valid_summary(summary_path)
    if summary_err:
        return AlertGateDecision(True, summary_err, job_key)

    last_slot_dt = datetime.combine(today_sh, rule.last_slot_time, tzinfo=SHANGHAI)
    cutoff = last_slot_dt - timedelta(minutes=LAST_SLOT_GRACE_MINUTES)
    if now_sh >= cutoff:
        return AlertGateDecision(True, "last_slot_reached", job_key)

    return AlertGateDecision(
        False,
        f"before_last_slot({rule.last_hour:02d}:{rule.last_minute:02d})",
        job_key,
    )


def _write_github_output(decision: AlertGateDecision, output_path: Path) -> None:
    with output_path.open("a", encoding="utf-8") as fh:
        fh.write(f"should_notify={'true' if decision.should_notify else 'false'}\n")
        fh.write(f"reason={decision.reason}\n")
        fh.write(f"job_key={decision.job_key}\n")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Evaluate Bark failure alert gate.")
    parser.add_argument("--job", required=True)
    parser.add_argument("--summary-path", default="")
    parser.add_argument("--session-date", default="")
    parser.add_argument("--mode", default="")
    parser.add_argument("--codes", default="")
    parser.add_argument("--manual", action="store_true")
    parser.add_argument("--github-output", action="store_true")
    args = parser.parse_args(argv)

    summary_path = Path(args.summary_path) if args.summary_path.strip() else None
    decision = evaluate_alert_gate(
        job=args.job,
        summary_path=summary_path,
        session_date=args.session_date,
        mode=args.mode,
        codes=args.codes,
        manual=args.manual,
    )
    print(
        json.dumps(
            {
                "job_key": decision.job_key,
                "should_notify": decision.should_notify,
                "reason": decision.reason,
            },
            ensure_ascii=False,
        )
    )
    if args.github_output:
        gh_out = os.environ.get("GITHUB_OUTPUT", "").strip()
        if gh_out:
            _write_github_output(decision, Path(gh_out))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
