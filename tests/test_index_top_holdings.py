"""指数前十大持仓：两家官网的解析、写入前的复核、逐只同步，以及闹钟名单和任务名单的对账。"""

from __future__ import annotations

import json
import re
from datetime import date
from decimal import Decimal
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from scheduled_tasks.db import replace_index_top_holdings
from scheduled_tasks.etf.cnindex_client import fetch_index_top10 as fetch_cnindex_top10
from scheduled_tasks.etf.cnindex_client import parse_cnindex_detail
from scheduled_tasks.etf.csindex_client import fetch_index_top10 as fetch_csindex_top10
from scheduled_tasks.etf.csindex_client import parse_csindex_top10
from scheduled_tasks.jobs.sync_index_levels import INDEX_LEVEL_SPECS
from scheduled_tasks.jobs.sync_index_top_holdings import (
    HOLDING_COUNT,
    INDEX_HOLDING_SPECS,
    build_rows,
    covers_session,
    fetch_snapshot,
    sync_index_top_holdings,
    tidy_security_name,
)

FIXTURES = Path(__file__).parent / "fixtures"
REPO_ROOT = Path(__file__).parent.parent
MIGRATIONS = REPO_ROOT / "src/scheduled_tasks/models/migrations"
WORKFLOW = REPO_ROOT / ".github/workflows/sync-index-top-holdings.yml"


def load_fixture(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def csindex_snapshot(**overrides) -> dict:
    """中证 2026-12-04 中证500 的真实回包，解析后的样子。"""
    snapshot = parse_csindex_top10(load_fixture("csindex_top10_000905.json"), "000905.SH")
    assert snapshot is not None
    snapshot.update(overrides)
    return snapshot


def holdings(weight: float = 1.0, **overrides) -> dict:
    """一条能通过复核的权重行。"""
    row = {
        "holding_rank": 1,
        "security_code": "600000",
        "security_name": "浦发银行",
        "weight_pct": weight,
        "precise_weight": weight,
        "industry_name": "银行",
    }
    row.update(overrides)
    return row


def ten_rows(weight: float = 1.0) -> list[dict]:
    return [
        holdings(weight, holding_rank=rank, security_code=str(600000 + rank))
        for rank in range(1, 11)
    ]


class FakeConn:
    """只记提交、回滚次数的假连接。"""

    def __init__(self) -> None:
        self.commits = 0
        self.rollbacks = 0

    def commit(self) -> None:
        self.commits += 1

    def rollback(self) -> None:
        self.rollbacks += 1


class FakeWriter:
    """替下写库的那一步，记下每次写了什么。"""

    def __init__(self) -> None:
        self.batches: list[tuple[str, str, list[dict]]] = []

    def __call__(self, conn, index_code: str, as_of_date: str, rows: list[dict]) -> int:
        self.batches.append((index_code, as_of_date, list(rows)))
        return len(rows)


# ---------- 中证官网 ----------


def test_csindex_top10_parses_the_real_response() -> None:
    snapshot = csindex_snapshot()

    assert snapshot["index_code"] == "000905.SH"
    assert snapshot["as_of_date"] == "2026-12-04"
    assert len(snapshot["rows"]) == HOLDING_COUNT
    assert snapshot["rows"][0] == {
        "holding_rank": 1,
        "security_code": "300604",
        "security_name": "长川科技",
        "weight_pct": 1.24,
        "precise_weight": 1.242296676189807,
        "industry_name": "半导体",
    }
    # 名次是 1 到 10 各一条
    assert sorted(row["holding_rank"] for row in snapshot["rows"]) == list(range(1, 11))


def test_csindex_top10_requests_the_six_digit_code() -> None:
    seen: list[str] = []

    def getter(url: str) -> dict:
        seen.append(url)
        return load_fixture("csindex_top10_000905.json")

    assert (
        fetch_csindex_top10(" 930955.CSI ", http_get_json=getter, base_url="https://example.test/")
        is not None
    )
    assert seen == ["https://example.test/csindex-home/index/weight/top10new/930955"]


def test_csindex_top10_returns_none_when_the_site_has_no_data() -> None:
    # 官网没有这只指数的数据时 data 是空的，或者一条权重都没有
    assert parse_csindex_top10({"code": 200, "data": None}, "399006.SZ") is None
    assert (
        parse_csindex_top10(
            {"code": 200, "data": {"updateDate": "2026-12-04", "weightList": []}}, "399006.SZ"
        )
        is None
    )
    assert (
        parse_csindex_top10({"code": 200, "data": {"weightList": [{"rowNum": "1"}]}}, "399006.SZ")
        is None
    )


@pytest.mark.parametrize(
    "payload",
    [
        {"code": 500, "msg": "server error", "data": None},
        {"code": 200, "success": False, "msg": "boom", "data": None},
    ],
)
def test_csindex_top10_raises_on_an_error_response(payload: dict) -> None:
    def getter(_url: str) -> dict:
        return payload

    with pytest.raises(RuntimeError, match="csindex top10 failed"):
        fetch_csindex_top10("000905.SH", http_get_json=getter)


# ---------- 国证官网 ----------


def test_cnindex_detail_takes_the_ten_weights_and_skips_the_placeholders() -> None:
    # 国证 2026-12-03 创业板指的回包：前 10 行有权重，后 10 行是 "--"
    snapshot = parse_cnindex_detail(load_fixture("cnindex_sample_detail_399006.json"), "399006.SZ")

    assert snapshot is not None
    assert snapshot["index_code"] == "399006.SZ"
    assert snapshot["as_of_date"] == "2026-12-03"
    assert len(snapshot["rows"]) == 10
    assert snapshot["rows"][0] == {
        "holding_rank": 1,
        "security_code": "300750",
        "security_name": "宁德时代",
        "weight_pct": 12.87,
        "precise_weight": None,
        "industry_name": "工业",
    }
    # 名次按官网给出的顺序
    assert [row["holding_rank"] for row in snapshot["rows"]] == list(range(1, 11))


def test_cnindex_detail_keeps_only_the_latest_date() -> None:
    stale = {
        "dateStr": "2026-12-02",
        "seccode": "000001",
        "secname": "平安银行",
        "trade": "金融",
        "weight": "9.9",
    }
    latest = {
        "dateStr": "2026-12-03",
        "seccode": "300750",
        "secname": "宁德时代",
        "trade": "工业",
        "weight": "12.87",
    }
    snapshot = parse_cnindex_detail({"data": {"rows": [stale, latest]}}, "399006.SZ")

    assert snapshot is not None
    assert snapshot["as_of_date"] == "2026-12-03"
    assert [row["security_code"] for row in snapshot["rows"]] == ["300750"]
    assert snapshot["rows"][0]["holding_rank"] == 1


def test_cnindex_detail_returns_none_without_rows() -> None:
    assert parse_cnindex_detail({"data": None}, "399006.SZ") is None
    assert parse_cnindex_detail({"data": {"rows": []}}, "399006.SZ") is None
    assert parse_cnindex_detail({"data": {"rows": [{"weight": "--"}]}}, "399006.SZ") is None


def test_cnindex_rejects_a_bad_code_before_the_request() -> None:
    def fail(_url: str) -> dict:
        raise AssertionError("should not request")

    with pytest.raises(ValueError, match="invalid index_code"):
        fetch_cnindex_top10("39A006", http_get_json=fail)


def test_cnindex_requests_with_the_site_headers_and_six_digit_code() -> None:
    seen: list[str] = []

    def getter(url: str) -> dict:
        seen.append(url)
        return load_fixture("cnindex_sample_detail_399006.json")

    assert (
        fetch_cnindex_top10("399606.SZ", http_get_json=getter, base_url="https://example.test/")
        is not None
    )
    assert seen == [
        "https://example.test/sample-detail/detail?indexcode=399606&pageNum=1&rows=20&isFirstCall=1"
    ]


# ---------- 写入前的复核 ----------


def test_alignment_spaces_in_names_are_removed() -> None:
    assert tidy_security_name("五 粮 液") == "五粮液"
    assert tidy_security_name("  中国平安 ") == "中国平安"
    assert tidy_security_name("TCL 科技") == "TCL 科技"


def test_real_snapshots_pass_and_become_ten_ordered_rows() -> None:
    cnindex = parse_cnindex_detail(load_fixture("cnindex_sample_detail_399006.json"), "399006.SZ")
    assert cnindex is not None
    for source, snapshot in (("csindex", csindex_snapshot()), ("cnindex", cnindex)):
        rows = build_rows(snapshot["index_code"], source, snapshot)

        assert len(rows) == HOLDING_COUNT
        assert [row["holding_rank"] for row in rows] == list(range(1, 11))
        assert all(row["index_code"] == snapshot["index_code"] for row in rows)
        assert all(row["as_of_date"] == snapshot["as_of_date"] for row in rows)
        assert all(row["source"] == source for row in rows)
        # 公布的权重按两位小数写
        assert all(row["weight_pct"].as_tuple().exponent == -2 for row in rows)


def test_rows_keep_the_unrounded_weight_when_the_site_gives_one() -> None:
    rows = build_rows("000905.SH", "csindex", csindex_snapshot())

    assert rows[0]["weight_pct"] == Decimal("1.24")
    assert rows[0]["precise_weight"] == 1.242296676189807
    assert rows[0]["industry_name"] == "半导体"


def test_cnindex_rows_have_no_unrounded_weight_and_a_blank_industry_becomes_null() -> None:
    rows = build_rows(
        "399006.SZ",
        "cnindex",
        {
            "as_of_date": "2026-12-03",
            "rows": [
                holdings(precise_weight=None, industry_name="  ", holding_rank=rank)
                for rank in range(1, 11)
            ],
        },
    )

    assert all(row["precise_weight"] is None for row in rows)
    assert all(row["industry_name"] is None for row in rows)


def test_name_is_tidied_before_writing() -> None:
    rows = build_rows(
        "000300.SH",
        "csindex",
        {
            "as_of_date": "2026-12-04",
            "rows": [
                holdings(security_name="五 粮 液", holding_rank=rank) for rank in range(1, 11)
            ],
        },
    )

    assert rows[0]["security_name"] == "五粮液"


@pytest.mark.parametrize(
    ("bad_rows", "message"),
    [
        ([holdings(holding_rank=rank) for rank in range(1, 10)], "expected 10 holdings"),
        ([holdings(holding_rank=rank) for rank in range(2, 12)], "bad holding_rank 11"),
        (
            [holdings(holding_rank=1 if rank < 10 else 2) for rank in range(1, 11)],
            "duplicate holding_rank",
        ),
        (
            [holdings(holding_rank="1" if rank == 1 else rank) for rank in range(1, 11)],
            "bad holding_rank",
        ),
        (
            [
                holdings(holding_rank=rank, weight_pct=0 if rank == 1 else 1)
                for rank in range(1, 11)
            ],
            "out of",
        ),
        (
            [
                holdings(holding_rank=rank, security_code="  " if rank == 1 else "600000")
                for rank in range(1, 11)
            ],
            "empty",
        ),
        (
            [
                holdings(holding_rank=rank, security_name=" " if rank == 1 else "x")
                for rank in range(1, 11)
            ],
            "empty",
        ),
        ([holdings(11, holding_rank=rank) for rank in range(1, 11)], "sum up to 110"),
        (
            [
                holdings(holding_rank=rank, precise_weight=126.39 if rank == 1 else 1)
                for rank in range(1, 11)
            ],
            "precise_weight",
        ),
    ],
)
def test_incomplete_or_broken_snapshots_are_rejected(bad_rows: list[dict], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        build_rows("000905.SH", "csindex", {"as_of_date": "2026-12-04", "rows": bad_rows})


def test_a_sum_on_the_rounding_tolerance_is_still_accepted() -> None:
    # 十条两位小数相加正好 100.05：按整数加，不受小数运算误差影响
    weights = [25.43, 14.53, 13.29, 12.42, 11.15, 8.19, 7.32, 4.35, 2.25, 1.12]
    rows = build_rows(
        "000300.SH",
        "csindex",
        {
            "as_of_date": "2026-12-04",
            "rows": [holdings(w, holding_rank=i + 1) for i, w in enumerate(weights)],
        },
    )

    assert len(rows) == HOLDING_COUNT
    assert [float(row["weight_pct"]) for row in rows] == weights


def test_session_is_covered_only_when_the_site_date_matches() -> None:
    snapshot = csindex_snapshot(as_of_date="2026-12-04")

    assert covers_session(snapshot, date(2026, 12, 4)) is True
    assert covers_session(snapshot, date(2026, 12, 7)) is False
    assert covers_session(None, date(2026, 12, 4)) is False


def test_fetch_snapshot_routes_each_index_to_its_site() -> None:
    with (
        patch(
            "scheduled_tasks.jobs.sync_index_top_holdings.fetch_csindex_top10",
            return_value={"a": 1},
        ) as csi,
        patch(
            "scheduled_tasks.jobs.sync_index_top_holdings.fetch_cnindex_top10",
            return_value={"b": 2},
        ) as cni,
    ):
        assert fetch_snapshot("000905.SH", "csindex") == {"a": 1}
        assert fetch_snapshot("399006.SZ", "cnindex") == {"b": 2}
    csi.assert_called_once_with("000905.SH")
    cni.assert_called_once_with("399006.SZ")
    with pytest.raises(RuntimeError, match="unknown source"):
        fetch_snapshot("000905.SH", "wind")


# ---------- 逐只同步 ----------


def test_all_published_sync_commits_each_index_once() -> None:
    conn, writer = FakeConn(), FakeWriter()
    snapshots = {
        code: {"as_of_date": "2026-12-07", "rows": ten_rows()} for code, _ in INDEX_HOLDING_SPECS
    }

    with patch("scheduled_tasks.jobs.sync_index_top_holdings.replace_index_top_holdings", writer):
        summary = sync_index_top_holdings(
            conn,
            session_day=date(2026, 12, 7),
            require_session=True,
            fetch=lambda code, _source: snapshots[code],
        )

    assert summary.status == "success"
    assert summary.success_codes == [code for code, _ in INDEX_HOLDING_SPECS]
    assert summary.failure_codes == []
    assert conn.commits == len(INDEX_HOLDING_SPECS)
    assert conn.rollbacks == 0
    # 每只都是整批十行，数据日用官网给的那一天
    assert all(len(rows) == HOLDING_COUNT for _, _, rows in writer.batches)
    assert {as_of for _, as_of, _ in writer.batches} == {"2026-12-07"}
    assert summary.as_of_dates["399006.SZ"] == "2026-12-07"


def test_site_not_updated_yet_counts_as_missing_and_will_be_retried_next_slot() -> None:
    conn, writer = FakeConn(), FakeWriter()
    snapshots = {
        code: {"as_of_date": "2026-12-07", "rows": ten_rows()} for code, _ in INDEX_HOLDING_SPECS
    }
    # 国证两只还没换到当天
    snapshots["399006.SZ"] = {"as_of_date": "2026-12-04", "rows": ten_rows()}
    snapshots["399606.SZ"] = {"as_of_date": "2026-12-04", "rows": ten_rows()}

    with patch("scheduled_tasks.jobs.sync_index_top_holdings.replace_index_top_holdings", writer):
        summary = sync_index_top_holdings(
            conn,
            session_day=date(2026, 12, 7),
            require_session=True,
            fetch=lambda code, _source: snapshots[code],
        )

    assert summary.status == "partial"
    assert summary.failure_codes == ["399006.SZ", "399606.SZ"]
    assert "not published yet" in summary.errors[0]["error"]
    assert "latest is 2026-12-04" in summary.errors[0]["error"]
    # 官网手上这一期照样存下来（保留历史），只是不算完成
    assert len(writer.batches) == len(INDEX_HOLDING_SPECS)
    assert conn.rollbacks == 0


def test_manual_run_without_a_date_takes_whatever_the_site_has() -> None:
    conn, writer = FakeConn(), FakeWriter()
    snapshots = {
        code: {"as_of_date": "2026-12-04", "rows": ten_rows()} for code, _ in INDEX_HOLDING_SPECS
    }

    with patch("scheduled_tasks.jobs.sync_index_top_holdings.replace_index_top_holdings", writer):
        summary = sync_index_top_holdings(
            conn,
            session_day=date(2026, 12, 7),
            require_session=False,
            fetch=lambda code, _source: snapshots[code],
        )

    assert summary.status == "success"
    assert {as_of for _, as_of, _ in writer.batches} == {"2026-12-04"}


def test_one_failure_rolls_back_only_that_index() -> None:
    conn, writer = FakeConn(), FakeWriter()

    def fetch(code: str, _source: str) -> dict | None:
        if code == "399006.SZ":
            raise RuntimeError("HTTP 503")
        if code == "399989.SZ":
            return None  # 官网没有这只指数的数据
        if code == "000300.SH":
            return {"as_of_date": "2026-12-07", "rows": ten_rows()[:9]}  # 只有九条
        return {"as_of_date": "2026-12-07", "rows": ten_rows()}

    with patch("scheduled_tasks.jobs.sync_index_top_holdings.replace_index_top_holdings", writer):
        summary = sync_index_top_holdings(
            conn,
            session_day=date(2026, 12, 7),
            require_session=True,
            fetch=fetch,
        )

    assert summary.status == "partial"
    assert summary.failure_codes == ["399989.SZ", "399006.SZ", "000300.SH"]
    assert {error["index_code"]: error["error"] for error in summary.errors} == {
        "399989.SZ": "csindex returned no top holdings for 399989.SZ",
        "399006.SZ": "HTTP 503",
        "000300.SH": "expected 10 holdings, got 9",
    }
    assert conn.rollbacks == 3
    assert conn.commits == len(INDEX_HOLDING_SPECS) - 3
    # 没通过复核的那几只一行都没写
    assert {code for code, _, _ in writer.batches} == {code for code, _ in INDEX_HOLDING_SPECS} - {
        "399989.SZ",
        "399006.SZ",
        "000300.SH",
    }


# ---------- 写库的那一步 ----------


def test_replace_deletes_the_day_before_inserting_and_leaves_the_commit_to_the_caller() -> None:
    conn = MagicMock()
    cur = conn.cursor.return_value.__enter__.return_value
    rows = build_rows("000905.SH", "csindex", csindex_snapshot())

    written = replace_index_top_holdings(conn, "000905.SH", "2026-12-04", rows)

    assert written == HOLDING_COUNT
    executed = cur.execute.call_args_list
    assert executed[0].args[0].startswith("delete from public.index_top_holdings")
    assert executed[0].args[1] == ("000905.SH", "2026-12-04")
    assert "insert into public.index_top_holdings" in cur.executemany.call_args.args[0]
    assert cur.executemany.call_args.args[1] == rows
    conn.commit.assert_not_called()


def test_replace_with_no_rows_only_deletes() -> None:
    conn = MagicMock()
    cur = conn.cursor.return_value.__enter__.return_value

    assert replace_index_top_holdings(conn, "000905.SH", "2026-12-04", []) == 0

    cur.executemany.assert_not_called()


# ---------- 名单、闹钟、工作流之间的对账 ----------


def test_holding_specs_match_the_close_sync_list_and_the_known_sources() -> None:
    codes = [code for code, _ in INDEX_HOLDING_SPECS]

    assert len(codes) == len(set(codes)) == 16
    # 持仓表的外键指向 indices，名单里的每只都在收盘同步的名单里（收盘同步会保证那一行存在）
    assert set(codes) <= {spec[0] for spec in INDEX_LEVEL_SPECS}
    assert {code for code, source in INDEX_HOLDING_SPECS if source == "cnindex"} == {
        "399006.SZ",
        "399606.SZ",
    }


def test_alarm_migration_judges_completeness_against_the_same_list() -> None:
    sql = (MIGRATIONS / "20261207_dispatch_index_top_holdings_from_db.sql").read_text(
        encoding="utf-8"
    )
    listed = re.findall(r"'([0-9]{6}\.[A-Z]{2,3})'", sql)

    assert sorted(set(listed)) == sorted(code for code, _ in INDEX_HOLDING_SPECS)
    assert "having count(*) = 10" in sql
    assert f"select count(*) = {len(INDEX_HOLDING_SPECS)}" in sql


def test_alarm_calls_the_workflow_that_exists_with_shanghai_times() -> None:
    sql = (MIGRATIONS / "20261207_dispatch_index_top_holdings_from_db.sql").read_text(
        encoding="utf-8"
    )
    schedules = dict(re.findall(r"cron\.schedule\('([^']+)', '([^']+)'", sql))

    # 库时钟是 UTC，北京时间比它早 8 小时；都只在工作日叫
    assert schedules == {
        "dispatch-index-top-holdings-0830": "30 0 * * 1-5",
        "dispatch-index-top-holdings-2030": "30 12 * * 1-5",
        "dispatch-index-top-holdings-2130": "30 13 * * 1-5",
        "dispatch-index-top-holdings-2230": "30 14 * * 1-5",
    }
    assert "session_day := (timezone('Asia/Shanghai', clock_timestamp()))::date" in sql
    assert WORKFLOW.name in sql
    workflow = WORKFLOW.read_text(encoding="utf-8")
    assert "python -m scheduled_tasks.jobs.sync_index_top_holdings" in workflow
    assert "SESSION_DATE: ${{ inputs.session_date }}" in workflow
