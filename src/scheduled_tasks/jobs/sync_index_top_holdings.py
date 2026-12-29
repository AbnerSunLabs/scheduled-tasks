"""把跟踪指数的前十大权重写入 index_top_holdings。中证官网 14 只，国证官网 1 只。

网站（stock-charts）只读这张表画「前十大持仓」。官网只给最新一期，漏掉的那一天事后补不回来，
所以每个交易日晚上由数据库闹钟叫三遍，第二天早上再补两档。要哪一天的日期由闹钟
按时间戳算好、随 SESSION_DATE 传进来：当晚是当天，早上是前一个工作日。
"""

from __future__ import annotations

import json
import os
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

from scheduled_tasks.config import load_settings
from scheduled_tasks.db import connect, create_sync_run, finish_sync_run, replace_index_top_holdings
from scheduled_tasks.etf.cnindex_client import (
    PRICE_SOURCE as CNINDEX_PRICE_SOURCE,
)
from scheduled_tasks.etf.cnindex_client import (
    fetch_index_top10 as fetch_cnindex_top10,
)
from scheduled_tasks.etf.csindex_client import (
    PRICE_SOURCE as CSINDEX_PRICE_SOURCE,
)
from scheduled_tasks.etf.csindex_client import (
    fetch_index_top10 as fetch_csindex_top10,
)
from scheduled_tasks.jobs.sync_index_levels import resolve_session_date

JOB_NAME = "sync_index_top_holdings"
SUMMARY_PATH = Path("artifacts/sync_index_top_holdings_summary.json")
# 工作流硬超时 20 分钟；软截止设在 15 分钟，预留 5 分钟写摘要、收尾 sync_runs 与发告警
DEFAULT_MAX_RUNTIME_SEC = 15 * 60.0
HOLDING_COUNT = 10
# 整只指数是 100%。十条公布的权重各自保留两位小数，相加最多比真实值多出十个「半个末位」，也就是 0.05
TOTAL_SLACK_HUNDREDTHS = HOLDING_COUNT // 2
SHOWN_SUM_LIMIT = Decimal(10000 + TOTAL_SLACK_HUNDREDTHS) / 100
TOTAL_SLACK_PERCENT = TOTAL_SLACK_HUNDREDTHS / 100
# 小数相加的误差：合计正好卡在容差边界上的合法快照，不能被这点误差误拒
FLOAT_EPSILON = 1e-9

# (指数表里的代码, 来源)。和网站仓库的持仓名单 INDEX_HOLDINGS_CODES 保持一致，
# 也和闹钟迁移里判断「到齐了」用的名单一致（有测试守着）。
INDEX_HOLDING_SPECS: tuple[tuple[str, str], ...] = (
    ("000905.SH", CSINDEX_PRICE_SOURCE),
    ("000922.SH", CSINDEX_PRICE_SOURCE),
    ("399989.SZ", CSINDEX_PRICE_SOURCE),
    ("000991.SH", CSINDEX_PRICE_SOURCE),
    ("000990.SH", CSINDEX_PRICE_SOURCE),
    ("000942.SH", CSINDEX_PRICE_SOURCE),
    ("000815.SH", CSINDEX_PRICE_SOURCE),
    ("399971.SZ", CSINDEX_PRICE_SOURCE),
    ("000993.SH", CSINDEX_PRICE_SOURCE),
    ("399975.SZ", CSINDEX_PRICE_SOURCE),
    ("930955.CSI", CSINDEX_PRICE_SOURCE),
    # 创业板R 不在中证官网的样本里，走国证官网。创业板指和它成分相同、国证的回包又不回显是哪只，
    # 所以国证这边只留创业板R 这一只
    ("399606.SZ", CNINDEX_PRICE_SOURCE),
    ("000300.SH", CSINDEX_PRICE_SOURCE),
    ("000852.SH", CSINDEX_PRICE_SOURCE),
    ("000510.SH", CSINDEX_PRICE_SOURCE),
)

# 交易所简称里用来对齐的空格，如「五 粮 液」
_ALIGNMENT_SPACE_RE = re.compile(r"(?<=[㐀-鿿])\s+(?=[㐀-鿿])")


@dataclass
class SyncSummary:
    status: str = "success"
    run_id: int | None = None
    success_codes: list[str] = field(default_factory=list)
    failure_codes: list[str] = field(default_factory=list)
    errors: list[dict[str, Any]] = field(default_factory=list)
    row_counts: dict[str, int] = field(default_factory=dict)
    as_of_dates: dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "job": JOB_NAME,
            "status": self.status,
            "run_id": self.run_id,
            "success_codes": self.success_codes,
            "failure_codes": self.failure_codes,
            "errors": self.errors,
            "row_counts": self.row_counts,
            "as_of_dates": self.as_of_dates,
        }


def tidy_security_name(name: str) -> str:
    """去掉交易所简称里用来对齐的空格；除此之外原样保留。"""
    return _ALIGNMENT_SPACE_RE.sub("", name.strip())


def covers_session(snapshot: dict[str, Any] | None, session_day: date) -> bool:
    """官网这一期的数据日是不是闹钟要的那一天。"""
    return snapshot is not None and snapshot["as_of_date"] == session_day.isoformat()


def fetch_snapshot(index_code: str, source: str) -> dict[str, Any] | None:
    """去对应的官网拿这一期十大权重。"""
    if source == CSINDEX_PRICE_SOURCE:
        return fetch_csindex_top10(index_code)
    if source == CNINDEX_PRICE_SOURCE:
        return fetch_cnindex_top10(index_code)
    raise RuntimeError(f"unknown source {source} for {index_code}")


def _parse_holding(
    row: dict[str, Any],
) -> tuple[int, str, str, Decimal, float | None, str]:
    """复核官网给的一条：名次 1 到 10、代码和简称不为空。

    公布的权重按两位小数记下来之后要大于 0 且不超过 100。
    """
    rank = row["holding_rank"]
    if not isinstance(rank, int) or isinstance(rank, bool) or not 1 <= rank <= HOLDING_COUNT:
        raise ValueError(f"bad holding_rank {rank!r}")
    code = _plain_text(row.get("security_code"), rank, "security_code")
    name = tidy_security_name(_plain_text(row.get("security_name"), rank, "security_name"))
    if not code or not name:
        raise ValueError(f"rank {rank}: empty security code or name")
    # 先按两位小数记成要入库的样子再查：0.004 这样的值查原数能过，到了库里却变成 0.00
    weight = Decimal(f"{float(row['weight_pct']):.2f}")
    if not 0 < weight <= 100:
        raise ValueError(f"rank {rank}: weight_pct {row['weight_pct']} out of (0, 100]")
    precise = row.get("precise_weight")
    if precise is not None:
        precise = float(precise)
        if not 0 < precise <= 100:
            raise ValueError(f"rank {rank}: precise_weight {precise} out of (0, 100]")
        # 未取整的权重就是公布值去掉四舍五入。差出半个末位以上，两个口径就不是同一个数
        if abs(precise - float(weight)) > 0.005 + FLOAT_EPSILON:
            raise ValueError(
                f"rank {rank}: precise_weight {precise} does not match published weight {weight}"
            )
    return rank, code, name, weight, precise, _optional_text(row.get("industry_name"), rank)


def build_rows(index_code: str, source: str, snapshot: dict[str, Any]) -> list[dict[str, Any]]:
    """把官网的一期十大权重复核成要写入的十行。不是完整、自洽的十条就抛 ValueError。

    十条、名次各在 1 到 10 之内、不重复，三条合起来名次必然正好是 1 到 10 各一条。
    """
    rows = list(snapshot["rows"])
    if len(rows) != HOLDING_COUNT:
        raise ValueError(f"expected {HOLDING_COUNT} holdings, got {len(rows)}")

    by_rank: dict[int, dict[str, Any]] = {}
    for row in rows:
        rank, code, name, weight, precise, industry = _parse_holding(row)
        if rank in by_rank:
            raise ValueError(f"duplicate holding_rank {rank}")
        by_rank[rank] = {
            "index_code": index_code,
            "as_of_date": snapshot["as_of_date"],
            "holding_rank": rank,
            "security_code": code,
            "security_name": name,
            "weight_pct": weight,
            "precise_weight": precise,
            "industry_name": industry or None,
            "source": source,
        }
    ordered = [by_rank[rank] for rank in range(1, HOLDING_COUNT + 1)]
    seen_codes: set[str] = set()
    for row in ordered:
        if row["security_code"] in seen_codes:
            raise ValueError(f"duplicate security_code {row['security_code']}")
        seen_codes.add(row["security_code"])

    # 名次是按权重从大到小排的：后一名的权重不该比前一名大
    for earlier, later in zip(ordered, ordered[1:], strict=False):
        if later["weight_pct"] > earlier["weight_pct"]:
            raise ValueError(
                f"rank {later['holding_rank']} outweighs rank {earlier['holding_rank']}"
            )
    # 前十合计不可能超过整只指数；超过就是数据写坏了，这一期不写。
    # 公布的权重按入库的两位小数相加
    shown = sum(row["weight_pct"] for row in ordered)
    if shown > SHOWN_SUM_LIMIT:
        raise ValueError(f"top holdings sum up to {shown}%")
    # 网站算「前十合计」用的是另一个口径：未取整的权重，没有就用公布的。同样不能超过整只指数
    site_total = sum(
        row["precise_weight"] if row["precise_weight"] is not None else float(row["weight_pct"])
        for row in ordered
    )
    if site_total > 100 + TOTAL_SLACK_PERCENT + FLOAT_EPSILON:
        raise ValueError(f"unrounded top holdings sum up to {site_total:.2f}%")
    return ordered


def sync_index_top_holdings(
    conn: Any,
    *,
    session_day: date,
    require_session: bool,
    fetch: Callable[[str, str], dict[str, Any] | None] = fetch_snapshot,
    max_runtime_sec: float = DEFAULT_MAX_RUNTIME_SEC,
    monotonic_fn: Callable[[], float] = time.monotonic,
) -> SyncSummary:
    """逐只取、逐只写。单只失败只回滚这一只。

    ``require_session`` 为真（闹钟带着日期叫的）：官网这一期的数据日不是那一天就算没完成，
    留给下一档再试。为假（手点运行、回填）：官网最新的一期写进去就算完成。
    达到 ``max_runtime_sec`` 软截止时有序中止剩余指数，确保摘要、收尾与告警按时落地。
    """
    summary = SyncSummary()
    deadline = monotonic_fn() + max_runtime_sec
    for idx, (index_code, source) in enumerate(INDEX_HOLDING_SPECS):
        if monotonic_fn() >= deadline:
            remaining = [code for code, _ in INDEX_HOLDING_SPECS[idx:]]
            summary.failure_codes.extend(remaining)
            summary.errors.append(
                {
                    "index_code": "*",
                    "error": (
                        f"job runtime budget ({int(max_runtime_sec)}s) exceeded; "
                        f"skipped remaining {len(remaining)} indices: {','.join(remaining)}"
                    ),
                    "fatal": True,
                }
            )
            _apply_status(summary)
            return summary
        try:
            snapshot = fetch(index_code, source)
            if snapshot is None:
                raise RuntimeError(f"{source} returned no top holdings for {index_code}")
            rows = build_rows(index_code, source, snapshot)
            written = replace_index_top_holdings(conn, index_code, snapshot["as_of_date"], rows)
            conn.commit()
            summary.row_counts[index_code] = written
            summary.as_of_dates[index_code] = snapshot["as_of_date"]
            if require_session and not covers_session(snapshot, session_day):
                _mark_missing(summary, index_code, session_day, snapshot["as_of_date"])
            else:
                summary.success_codes.append(index_code)
        except Exception as exc:  # noqa: BLE001 — 单只失败只回滚这一只；连接也回不去就停
            summary.failure_codes.append(index_code)
            summary.errors.append({"index_code": index_code, "error": str(exc)})
            if _rollback(conn):
                continue
            summary.errors.append(
                {
                    "index_code": index_code,
                    "error": "database connection lost; remaining indices were not synced",
                    "fatal": True,
                }
            )
            # 已经提交的保留。状态和 finish_sync_run 用同一套，避免文件写 failed、库里却是 partial
            _apply_status(summary)
            return summary
    _apply_status(summary)
    return summary


def _rollback(conn: Any) -> bool:
    """回滚这一只。连接已经断了就返回假，调用方停止后面的指数。"""
    try:
        conn.rollback()
    except Exception:
        return False
    return True


def _mark_missing(
    summary: SyncSummary,
    index_code: str,
    session_day: date,
    as_of_date: str,
) -> None:
    summary.failure_codes.append(index_code)
    summary.errors.append(
        {
            "index_code": index_code,
            "error": (
                f"top holdings for {session_day.isoformat()} are not published yet "
                f"(latest is {as_of_date})"
            ),
        }
    )


def _plain_text(value: Any, rank: int, label: str) -> str:
    """代码和简称只收文本。对象、布尔值、数组不转成字面量。"""
    if not isinstance(value, str):
        raise ValueError(f"rank {rank}: bad {label} {value!r}")
    return value.strip()


def _optional_text(value: Any, rank: int) -> str:
    """行业可以缺。给了就得是文本，不能是数组或布尔值。"""
    if value is None or value == "":
        return ""
    if not isinstance(value, str):
        raise ValueError(f"rank {rank}: bad industry_name {value!r}")
    return value.strip()


def _apply_status(summary: SyncSummary) -> None:
    """和 ``finish_sync_run`` 同一套：有成功也有错误是 partial，只有错误是 failed。"""
    if summary.errors and summary.success_codes:
        summary.status = "partial"
    elif summary.errors:
        summary.status = "failed"
    else:
        summary.status = "success"


def _write_summary(summary: SyncSummary) -> None:
    SUMMARY_PATH.parent.mkdir(parents=True, exist_ok=True)
    SUMMARY_PATH.write_text(
        json.dumps(summary.to_dict(), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def _finish_run(settings: Any, conn: Any, run_id: int, summary: SyncSummary) -> None:
    """收尾运行记录。原连接已经断了就另开一条，避免记录停在 running、摘要却写成成功。"""
    try:
        finish_sync_run(
            conn,
            run_id,
            success_codes=summary.success_codes,
            failures=summary.errors,
            meta=summary.to_dict(),
        )
        return
    except Exception:
        pass
    try:
        fresh = connect(settings.database_url)
    except Exception as exc:  # noqa: BLE001 — 连不上就在摘要里留下收不了尾
        _note_close_failure(summary, exc)
        return
    try:
        finish_sync_run(
            fresh,
            run_id,
            success_codes=summary.success_codes,
            failures=summary.errors,
            meta=summary.to_dict(),
        )
    except Exception as exc:  # noqa: BLE001
        _note_close_failure(summary, exc)
    finally:
        fresh.close()


def _note_close_failure(summary: SyncSummary, exc: BaseException) -> None:
    """两次收尾都失败时，摘要不能仍是成功，退出码也不能是 0。"""
    summary.errors.append({"index_code": "", "error": f"could not close sync run: {exc}"})
    _apply_status(summary)


def run() -> SyncSummary:
    settings = load_settings()
    raw_session_date = (os.environ.get("SESSION_DATE") or "").strip()
    session_day = resolve_session_date(raw_session_date)
    conn = connect(settings.database_url)
    summary = SyncSummary()
    run_id: int | None = None
    try:
        run_id = create_sync_run(
            conn,
            JOB_NAME,
            tuple(code for code, _ in INDEX_HOLDING_SPECS),
            meta={
                "session_date": session_day.isoformat(),
                "require_session": bool(raw_session_date),
                "index_count": len(INDEX_HOLDING_SPECS),
            },
        )
        summary = sync_index_top_holdings(
            conn,
            session_day=session_day,
            require_session=bool(raw_session_date),
        )
        summary.run_id = run_id
        _finish_run(settings, conn, run_id, summary)
    except Exception as exc:  # noqa: BLE001 — 入口自己挂了也要留下失败摘要
        summary.status = "failed"
        summary.run_id = run_id
        summary.errors.append({"index_code": "", "error": str(exc)})
        if run_id is not None:
            _finish_run(settings, conn, run_id, summary)
    finally:
        try:
            conn.close()
        except Exception:
            pass
        _write_summary(summary)
    return summary


def main(_argv: list[str] | None = None) -> int:
    summary = run()
    print(
        f"{JOB_NAME} status={summary.status} "
        f"success={len(summary.success_codes)} failed={len(summary.failure_codes)}"
    )
    return 0 if summary.status == "success" else 1


if __name__ == "__main__":
    raise SystemExit(main())
