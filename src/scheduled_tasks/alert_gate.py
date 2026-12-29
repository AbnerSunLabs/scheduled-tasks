"""Bark 失败告警闸门：按派发时写定的 is_last_slot 与摘要异常类型决定是否推送。

设计原则（fail-open）：
- 手动触发（工作流默认 is_last_slot=true）与最后一档定时运行（数据库闹钟显式传 is_last_slot=true）
  一律推送；前档即使排队延迟，仍沿用派发时写定的 is_last_slot=false。
- 即使处于前档（is_last_slot=false），只要摘要缺失/损坏、状态异常、错误列表为空或出现任务级致命崩溃
  （显式 fatal=true、含 traceback、缺少有效标的代码、空代码或 '*'），仍立即推送。
"""

from __future__ import annotations

import argparse
import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

_TARGET_ID_FIELDS = ("index_code", "fund_code", "code", "source")


@dataclass(frozen=True)
class AlertGateDecision:
    should_notify: bool
    reason: str
    job_key: str


def _parse_bool_flag(raw: str | bool | None, *, default: bool = True) -> bool:
    """解析 GitHub Actions 布尔输入；空值或无法识别时按 default（默认 True，fail-open）。"""
    if isinstance(raw, bool):
        return raw
    if raw is None:
        return default
    text = str(raw).strip().lower()
    if not text:
        return default
    if text == "false":
        return False
    if text == "true":
        return True
    return default


def _is_fatal_error_entry(item: Any) -> bool:
    """判定单条错误记录是否为任务级致命异常，而非单只标的/数据源的常规失败。"""
    if not isinstance(item, dict):
        return True
    # fail-open：fatal 字段只要存在，仅允许明确的布尔 False 放行，其余（True 或损坏值）均告警
    if "fatal" in item and item["fatal"] is not False:
        return True
    if item.get("traceback"):
        return True
    # 标的代码仅接受非空字符串；非字符串（如 []）、空白或 '*' 均视作损坏/任务级崩溃
    has_valid_target = False
    for field_name in _TARGET_ID_FIELDS:
        if field_name not in item:
            continue
        raw_val = item.get(field_name)
        if not isinstance(raw_val, str):
            return True
        val = raw_val.strip()
        if not val or val == "*":
            return True
        has_valid_target = True
    return not has_valid_target


def _inspect_summary(summary_path: Path | None) -> str:
    """校验摘要文件并返回告警原因；返回空字符串表示属于可静默的常规标的/数据源失败。"""
    if summary_path is None or not summary_path.is_file():
        return "summary_missing"
    try:
        data = json.loads(summary_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return "summary_unreadable"
    if not isinstance(data, dict):
        return "summary_invalid"
    if str(data.get("status") or "") not in {"partial", "failed"}:
        return "summary_unexpected_status"

    entries: list[Any] = []
    for list_key in ("errors", "error_summary"):
        items = data.get(list_key)
        if isinstance(items, list):
            entries.extend(items)
    if not entries:
        return "summary_empty_errors"

    for item in entries:
        if _is_fatal_error_entry(item):
            return "fatal_job_error"
    return ""


def evaluate_alert_gate(
    *,
    job: str,
    summary_path: Path | None,
    is_last_slot: str | bool | None = True,
) -> AlertGateDecision:
    """判断是否应发送 Bark 失败告警。不确定或异常崩溃时一律返回 should_notify=True。"""
    job_key = job.strip()
    if _parse_bool_flag(is_last_slot, default=True):
        return AlertGateDecision(True, "last_slot_or_manual", job_key)

    summary_err = _inspect_summary(summary_path)
    if summary_err:
        return AlertGateDecision(True, summary_err, job_key)

    return AlertGateDecision(False, "non_last_alarm_slot", job_key)


def _write_github_output(decision: AlertGateDecision, output_path: Path) -> None:
    with output_path.open("a", encoding="utf-8") as fh:
        fh.write(f"should_notify={'true' if decision.should_notify else 'false'}\n")
        fh.write(f"reason={decision.reason}\n")
        fh.write(f"job_key={decision.job_key}\n")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Evaluate Bark failure alert gate.")
    parser.add_argument("--job", required=True)
    parser.add_argument("--summary-path", default="")
    parser.add_argument("--is-last-slot", default="true")
    parser.add_argument("--github-output", action="store_true")
    args = parser.parse_args(argv)

    summary_path = Path(args.summary_path) if args.summary_path.strip() else None
    decision = evaluate_alert_gate(
        job=args.job,
        summary_path=summary_path,
        is_last_slot=args.is_last_slot,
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
