"""指数前十大持仓：两家官网的解析、写入前的复核、逐只同步、写库，以及闹钟、工作流和任务名单的对账。"""

from __future__ import annotations

import json
import re
import subprocess
from contextlib import ExitStack, contextmanager
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from scheduled_tasks.db import finish_sync_run, replace_index_top_holdings
from scheduled_tasks.etf.cnindex_client import (
    REFERER as CNINDEX_REFERER,
)
from scheduled_tasks.etf.cnindex_client import (
    fetch_index_top10 as fetch_cnindex_top10,
)
from scheduled_tasks.etf.cnindex_client import (
    parse_cnindex_detail,
)
from scheduled_tasks.etf.csindex_client import fetch_index_top10 as fetch_csindex_top10
from scheduled_tasks.etf.csindex_client import parse_csindex_top10
from scheduled_tasks.jobs.sync_index_levels import INDEX_LEVEL_SPECS
from scheduled_tasks.jobs.sync_index_top_holdings import (
    HOLDING_COUNT,
    INDEX_HOLDING_SPECS,
    JOB_NAME,
    build_rows,
    covers_session,
    fetch_snapshot,
    main,
    run,
    sync_index_top_holdings,
    tidy_security_name,
)

FIXTURES = Path(__file__).parent / "fixtures"
REPO_ROOT = Path(__file__).parent.parent
MIGRATIONS = REPO_ROOT / "src/scheduled_tasks/models/migrations"
ALARM_MIGRATION = MIGRATIONS / "20261207_dispatch_index_top_holdings_from_db.sql"
WORKFLOW = REPO_ROOT / ".github/workflows/sync-index-top-holdings.yml"
MODULE = "scheduled_tasks.jobs.sync_index_top_holdings"


def load_fixture(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def alarm_sql() -> str:
    return ALARM_MIGRATION.read_text(encoding="utf-8")


def csindex_snapshot(**overrides) -> dict:
    """中证 2026-12-04 中证500 的真实回包，解析后的样子。"""
    snapshot = parse_csindex_top10(load_fixture("csindex_top10_000905.json"), "000905.SH")
    assert snapshot is not None
    snapshot.update(overrides)
    return snapshot


def cnindex_snapshot() -> dict:
    """国证 2026-12-07 创业板R 的真实回包（原样录下），解析后的样子。"""
    snapshot = parse_cnindex_detail(load_fixture("cnindex_sample_detail_399606.json"), "399606.SZ")
    assert snapshot is not None
    return snapshot


def holdings(weight: float = 1.0, **overrides) -> dict:
    """一条能通过复核的权重行。名次不同就用不同的证券代码，避免被「同一只证券占两个名次」拦住。"""
    rank = overrides.get("holding_rank", 1)
    code = str(600000 + rank) if isinstance(rank, int) else "600000"
    row = {
        "holding_rank": 1,
        "security_code": code,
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


def descending_rows() -> list[dict]:
    """十条权重从大到小、合计 72.5% 的行。"""
    return [
        holdings(10 - rank / 2, holding_rank=rank, security_code=str(600000 + rank))
        for rank in range(1, 11)
    ]


def cnindex_row(
    code: str,
    name: str,
    weight: str,
    trade: str,
    day: str = "2026-12-03",
    *,
    indexcode: str | None = None,
    indexname: str | None = None,
) -> dict:
    """官网回包里的一行。

    它不回显指数，所以 ``indexcode``、``indexname`` 默认像真实回包一样是空的。
    """
    return {
        "dateStr": day,
        "indexcode": indexcode,
        "indexname": indexname,
        "seccode": code,
        "secname": name,
        "trade": trade,
        "weight": weight,
    }


def ten_placeholder_rows() -> list[dict]:
    """第 11 名以后官网给的占位行。"""
    return [cnindex_row("--", "--", "--", "--") for _ in range(10)]


class FakeConn:
    """假连接：记下提交、回滚的先后次序。"""

    def __init__(self) -> None:
        self.events: list[str] = []
        self.closed = False

    @property
    def commits(self) -> int:
        return self.events.count("commit")

    @property
    def rollbacks(self) -> int:
        return self.events.count("rollback")

    def commit(self) -> None:
        self.events.append("commit")

    def rollback(self) -> None:
        self.events.append("rollback")

    def close(self) -> None:
        self.closed = True


class FakeWriter:
    """替下写库的那一步，记下每次写了什么；可以指定哪几只写的时候出错。"""

    def __init__(self, fail_on: set[str] | None = None) -> None:
        self.batches: list[tuple[str, str, list[dict]]] = []
        self.fail_on = fail_on or set()

    def __call__(self, conn: Any, index_code: str, as_of_date: str, rows: list[dict]) -> int:
        if index_code in self.fail_on:
            raise RuntimeError("db down")
        self.batches.append((index_code, as_of_date, list(rows)))
        return len(rows)


def published_snapshots(as_of_date: str = "2026-12-07") -> dict[str, dict]:
    """名单里的指数都换到了同一天的快照。"""
    return {
        code: {"as_of_date": as_of_date, "rows": descending_rows()}
        for code, _ in INDEX_HOLDING_SPECS
    }


@contextmanager
def patched_job(
    snapshots: dict[str, dict],
    tmp_path: Path,
    writer: FakeWriter | None = None,
):
    """把任务对外的接触面都换成假的：连接、运行记录、两家官网、写库、摘要文件。"""
    conn = FakeConn()
    created: dict[str, Any] = {}
    finished: dict[str, Any] = {}

    def fake_create(
        _conn: Any, job_name: str, codes: tuple[str, ...], meta: dict | None = None
    ) -> int:
        created.update(job_name=job_name, codes=codes, meta=meta)
        return 7

    def fake_finish(
        _conn: Any,
        run_id: int,
        success_codes: list[str],
        failures: list[dict],
        meta: dict | None = None,
    ) -> None:
        finished.update(run_id=run_id, success_codes=success_codes, failures=failures, meta=meta)

    def fake_fetch(code: str, *_args: object) -> dict | None:
        return snapshots.get(code)

    with ExitStack() as stack:
        stack.enter_context(
            patch(
                f"{MODULE}.load_settings",
                return_value=SimpleNamespace(database_url="postgresql://unused"),
            )
        )
        stack.enter_context(patch(f"{MODULE}.connect", return_value=conn))
        stack.enter_context(patch(f"{MODULE}.create_sync_run", side_effect=fake_create))
        stack.enter_context(patch(f"{MODULE}.finish_sync_run", side_effect=fake_finish))
        stack.enter_context(patch(f"{MODULE}.replace_index_top_holdings", writer or FakeWriter()))
        stack.enter_context(patch(f"{MODULE}.fetch_csindex_top10", side_effect=fake_fetch))
        stack.enter_context(patch(f"{MODULE}.fetch_cnindex_top10", side_effect=fake_fetch))
        stack.enter_context(patch(f"{MODULE}.SUMMARY_PATH", tmp_path / "summary.json"))
        yield conn, created, finished, tmp_path / "summary.json"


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

    # 样例是 000905 的回包。地址按请求的 930955 拼，内容对不上就拒，不用请求代码盖过去
    with pytest.raises(ValueError, match="indexCode"):
        fetch_csindex_top10(
            " 930955.CSI ", http_get_json=getter, base_url="https://example.test/"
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
        parse_csindex_top10({"code": 200, "data": {"weightList": "not a list"}}, "399006.SZ")
        is None
    )
    assert (
        parse_csindex_top10({"code": 200, "data": {"weightList": [{"rowNum": "1"}]}}, "399006.SZ")
        is None
    )


def test_csindex_top10_refuses_a_date_that_is_not_an_iso_date() -> None:
    # 数据日带着别的写法进库，Postgres 认，任务却会把它判成「还没发布」。所以在这里就拒掉
    with pytest.raises(ValueError, match="bad updateDate '2026/12/04'"):
        parse_csindex_top10(
            {"code": 200, "data": {"updateDate": "2026/12/04", "weightList": [{"rowNum": "1"}]}},
            "000905.SH",
        )

    # 紧凑写法是合法的 ISO，统一成带横线的
    payload = load_fixture("csindex_top10_000905.json")
    payload["data"]["updateDate"] = "20261204"
    assert parse_csindex_top10(payload, "000905.SH")["as_of_date"] == "2026-12-04"


def test_csindex_top10_rejects_a_rank_that_is_not_a_whole_number() -> None:
    payload = load_fixture("csindex_top10_000905.json")
    payload["data"]["weightList"][2]["rowNum"] = "2.5"

    with pytest.raises(ValueError, match="rowNum"):
        parse_csindex_top10(payload, "000905.SH")


def test_csindex_top10_rejects_a_date_with_trailing_garbage() -> None:
    payload = load_fixture("csindex_top10_000905.json")
    payload["data"]["updateDate"] = "2026-12-04garbage"

    with pytest.raises(ValueError, match="updateDate"):
        parse_csindex_top10(payload, "000905.SH")


def test_csindex_top10_rejects_a_row_dated_on_another_day() -> None:
    payload = load_fixture("csindex_top10_000905.json")
    payload["data"]["weightList"][0]["tradeDate"] = "20261203"

    with pytest.raises(ValueError, match="tradeDate"):
        parse_csindex_top10(payload, "000905.SH")


def test_csindex_top10_rejects_a_non_text_security_field() -> None:
    payload = load_fixture("csindex_top10_000905.json")
    row = payload["data"]["weightList"][0]
    row["securityCode"] = {"wrong": 1}
    row["securityName"] = True
    row["cics2ndName"] = ["wrong"]

    with pytest.raises(ValueError, match="securityCode"):
        parse_csindex_top10(payload, "000905.SH")

    industry = load_fixture("csindex_top10_000905.json")
    industry["data"]["weightList"][0]["cics2ndName"] = ["wrong"]
    with pytest.raises(ValueError, match="cics2ndName"):
        parse_csindex_top10(industry, "000905.SH")


def test_csindex_top10_rejects_a_boolean_or_unparsed_precise_weight() -> None:
    payload = load_fixture("csindex_top10_000905.json")
    payload["data"]["weightList"][0]["weight"] = True
    with pytest.raises(ValueError, match="bad weight"):
        parse_csindex_top10(payload, "000905.SH")

    payload = load_fixture("csindex_top10_000905.json")
    payload["data"]["weightList"][0]["preciseWeight"] = "1.24%"
    with pytest.raises(ValueError, match="preciseWeight"):
        parse_csindex_top10(payload, "000905.SH")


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


def test_csindex_top10_keeps_the_error_message_short_and_handles_a_non_object() -> None:
    def huge(_url: str) -> dict:
        return {"code": 500, "data": {"padding": "x" * 5000}}

    with pytest.raises(RuntimeError) as caught:
        fetch_csindex_top10("000905.SH", http_get_json=huge)
    # 报错会写进 sync_runs，不能把整个回包带进去
    assert len(str(caught.value)) < 300

    with pytest.raises(RuntimeError, match="non-object"):
        fetch_csindex_top10("000905.SH", http_get_json=lambda _url: [1, 2])  # type: ignore[return-value]


# ---------- 国证官网 ----------


def test_cnindex_detail_takes_the_ten_weights_and_skips_the_placeholders() -> None:
    # 国证 2026-12-07 创业板R 的真实回包：前 10 行有权重，后 10 行是 "--"。
    # 每行的指数代码、名称都是 null
    snapshot = cnindex_snapshot()

    assert snapshot["index_code"] == "399606.SZ"
    assert snapshot["as_of_date"] == "2026-12-07"
    assert len(snapshot["rows"]) == 10
    assert snapshot["rows"][0] == {
        "holding_rank": 1,
        "security_code": "300750",
        "security_name": "宁德时代",
        "weight_pct": 13.4,
        "precise_weight": None,
        "industry_name": "工业",
    }
    # 名次按官网给出的顺序
    assert [row["holding_rank"] for row in snapshot["rows"]] == list(range(1, 11))


@pytest.mark.parametrize("indexcode", [None, "", "  "])
def test_cnindex_takes_the_index_from_the_request_when_the_row_does_not_name_one(
    indexcode: str | None,
) -> None:
    # 官网的成分明细不回显指数，真实回包里这一栏是空的：是哪只以请求地址为准。
    # 2026-12-08 第一次真跑时这一栏为空就被拒了，两只国证指数都没写进去
    row = cnindex_row("300750", "宁德时代", "12.87", "工业", indexcode=indexcode)

    snapshot = parse_cnindex_detail({"data": {"rows": [row]}}, "399606.SZ")

    assert snapshot is not None
    assert snapshot["index_code"] == "399606.SZ"


def test_cnindex_accepts_a_payload_that_names_the_requested_index() -> None:
    row = cnindex_row("300750", "宁德时代", "12.87", "工业", indexcode="399606.SZ")

    snapshot = parse_cnindex_detail({"data": {"rows": [row]}}, "399606.SZ")

    assert snapshot is not None
    assert snapshot["index_code"] == "399606.SZ"


def test_cnindex_refuses_a_payload_for_another_index() -> None:
    # 哪天官网开始回显指数，回的是别的指数就拒，不用请求代码盖过去
    row = cnindex_row("300750", "宁德时代", "12.87", "工业", indexcode="399006")

    with pytest.raises(ValueError, match="indexcode"):
        parse_cnindex_detail({"data": {"rows": [row]}}, "399606.SZ")


def test_cnindex_refuses_a_placeholder_row_that_names_another_index() -> None:
    # 占位行（权重是 "--"）也带指数代码这一栏：带的是别的指数同样要拒，不能因为它是占位行就先跳过
    placeholders = [cnindex_row("--", "--", "--", "--", indexcode="399006") for _ in range(10)]

    with pytest.raises(ValueError, match="indexcode"):
        parse_cnindex_detail(
            {"data": {"rows": [cnindex_row("300750", "宁德时代", "12.87", "工业")] + placeholders}},
            "399606.SZ",
        )


def test_cnindex_skips_a_placeholder_row_that_names_no_index() -> None:
    rows = [cnindex_row("300750", "宁德时代", "12.87", "工业")] + ten_placeholder_rows()

    snapshot = parse_cnindex_detail({"data": {"rows": rows}}, "399606.SZ")

    assert snapshot is not None
    assert len(snapshot["rows"]) == 1


def test_cnindex_does_not_promote_a_later_row_into_a_gap() -> None:
    payload = load_fixture("cnindex_sample_detail_399606.json")
    rows = payload["data"]["rows"]
    rows[2]["weight"] = "--"
    rows[10]["weight"] = "1.00"
    rows[10]["seccode"] = "300999"
    rows[10]["secname"] = "补位"

    with pytest.raises(ValueError, match="gap"):
        parse_cnindex_detail(payload, "399606.SZ")


def test_cnindex_rejects_a_non_text_security_field() -> None:
    row = cnindex_row("300750", "宁德时代", "12.87", "工业")
    row["seccode"] = {"wrong": 1}
    row["secname"] = True
    row["trade"] = ["wrong"]

    with pytest.raises(ValueError, match="seccode"):
        parse_cnindex_detail({"data": {"rows": [row]}}, "399606.SZ")

    industry = cnindex_row("300750", "宁德时代", "12.87", "工业")
    industry["trade"] = ["wrong"]
    with pytest.raises(ValueError, match="trade"):
        parse_cnindex_detail({"data": {"rows": [industry]}}, "399606.SZ")


def test_cnindex_rejects_a_placeholder_code_that_still_has_a_weight() -> None:
    row = cnindex_row("--", "宁德时代", "12.87", "工业")

    with pytest.raises(ValueError, match="placeholder"):
        parse_cnindex_detail({"data": {"rows": [row]}}, "399606.SZ")


def test_cnindex_detail_refuses_rows_from_more_than_one_date() -> None:
    stale = cnindex_row("000001", "平安银行", "9.9", "金融", day="2026-12-02")
    latest = cnindex_row("300750", "宁德时代", "12.87", "工业")

    with pytest.raises(ValueError, match="more than one date"):
        parse_cnindex_detail({"data": {"rows": [stale, latest]}}, "399606.SZ")


def test_cnindex_detail_strips_placeholder_weight_and_keeps_a_padded_number() -> None:
    padded_placeholder = cnindex_row("300750", "宁德时代", " -- ", "工业")
    assert parse_cnindex_detail({"data": {"rows": [padded_placeholder]}}, "399606.SZ") is None

    padded_number = cnindex_row("300750", "宁德时代", " 12.87 ", "工业")
    snapshot = parse_cnindex_detail({"data": {"rows": [padded_number]}}, "399606.SZ")
    assert snapshot is not None
    assert snapshot["rows"][0]["weight_pct"] == 12.87


def test_cnindex_detail_accepts_a_datetime_and_keeps_only_the_date() -> None:
    # 带时间的 ISO 写法收下来，进库和「到齐」判断都只用日期
    for raw in ("2026-12-03 00:00:00", "2026-12-03T00:00:00"):
        row = cnindex_row("300750", "宁德时代", "12.87", "工业", day=raw)
        snapshot = parse_cnindex_detail({"data": {"rows": [row]}}, "399606.SZ")
        assert snapshot is not None
        assert snapshot["as_of_date"] == "2026-12-03"


def test_cnindex_detail_returns_none_when_no_row_has_a_weight() -> None:
    placeholders = [cnindex_row("--", "--", "--", "--") for _ in range(20)]

    assert parse_cnindex_detail({"data": {"rows": placeholders}}, "399606.SZ") is None


def test_cnindex_detail_raises_when_the_response_has_no_rows() -> None:
    # 接口出错时不会带 rows：这是出错，不是「没有这只指数的数据」
    with pytest.raises(RuntimeError, match=r"no rows \(code=500 msg='busy'\)"):
        parse_cnindex_detail({"code": 500, "msg": "busy"}, "399606.SZ")
    with pytest.raises(RuntimeError, match="non-object"):
        fetch_cnindex_top10("399606.SZ", http_get_json=lambda _url: [1])  # type: ignore[return-value]


@pytest.mark.parametrize(
    ("row", "message"),
    [
        (cnindex_row("300750", "宁德时代", "12.87%", "工业"), "bad weight"),
        (cnindex_row("300750", "宁德时代", "abc", "工业"), "bad weight"),
        (cnindex_row("", "宁德时代", "12.87", "工业"), "empty seccode"),
        (cnindex_row("300750", "  ", "12.87", "工业"), "empty seccode or secname"),
        (cnindex_row("300750", "宁德时代", "12.87", "工业", day="2026/12/03"), "bad dateStr"),
        (cnindex_row("300750", "宁德时代", "12.87", "工业", day=""), "bad dateStr"),
    ],
)
def test_cnindex_detail_refuses_a_broken_row_instead_of_skipping_it(
    row: dict, message: str
) -> None:
    # 悄悄跳过一行、后面的顺位顶上，写进库的名次就是错的
    with pytest.raises(ValueError, match=message):
        parse_cnindex_detail({"data": {"rows": [row] + ten_placeholder_rows()}}, "399606.SZ")


def test_cnindex_detail_does_not_truncate_to_ten_rows() -> None:
    # 官网哪天多给了几行有权重的：这里不截，交给写入前的复核报错，免得把错的名次写进去
    rows = [
        cnindex_row(str(300000 + rank), f"股票{rank}", str(30 - rank), "工业")
        for rank in range(1, 13)
    ]
    snapshot = parse_cnindex_detail({"data": {"rows": rows}}, "399606.SZ")

    assert snapshot is not None
    assert len(snapshot["rows"]) == 12
    with pytest.raises(ValueError, match="expected 10 holdings, got 12"):
        build_rows("399606.SZ", "cnindex", snapshot)


def test_cnindex_rejects_a_bad_code_before_the_request() -> None:
    def fail(_url: str) -> dict:
        raise AssertionError("should not request")

    with pytest.raises(ValueError, match="invalid index_code"):
        fetch_cnindex_top10("39A006", http_get_json=fail)


def test_cnindex_requests_the_six_digit_code() -> None:
    seen: list[str] = []

    def getter(url: str) -> dict:
        seen.append(url)
        return load_fixture("cnindex_sample_detail_399606.json")

    snapshot = fetch_cnindex_top10(
        "399606.SZ", http_get_json=getter, base_url="https://example.test/"
    )

    assert snapshot is not None
    # 地址里用不带后缀的六位代码；回包不回显指数，是哪只以这个地址为准
    assert seen == [
        "https://example.test/sample-detail/detail?indexcode=399606&pageNum=1&rows=20&isFirstCall=1"
    ]
    assert snapshot["index_code"] == "399606.SZ"


def test_cnindex_sends_the_site_headers(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}

    class FakeResponse:
        def __enter__(self) -> FakeResponse:
            return self

        def __exit__(self, *_exc: object) -> bool:
            return False

        def read(self) -> bytes:
            return json.dumps(load_fixture("cnindex_sample_detail_399606.json")).encode()

    def fake_urlopen(
        request: Any, timeout: float | None = None, context: Any = None
    ) -> FakeResponse:
        seen["url"] = request.full_url
        seen["headers"] = {name.lower(): value for name, value in request.header_items()}
        seen["timeout"] = timeout
        return FakeResponse()

    monkeypatch.setattr("scheduled_tasks.etf.cnindex_client.urllib.request.urlopen", fake_urlopen)

    assert fetch_cnindex_top10("399606.SZ") is not None
    assert seen["headers"]["x-requested-with"] == "XMLHttpRequest"
    assert seen["headers"]["referer"] == CNINDEX_REFERER
    assert "Mozilla/5.0" in seen["headers"]["user-agent"]
    # 这个接口慢，超时放得比较宽
    assert seen["timeout"] >= 30


# ---------- 写入前的复核 ----------


def test_alignment_spaces_in_names_are_removed() -> None:
    assert tidy_security_name("五 粮 液") == "五粮液"
    assert tidy_security_name("  中国平安 ") == "中国平安"
    assert tidy_security_name("TCL 科技") == "TCL 科技"


def test_real_snapshots_pass_and_become_ten_ordered_rows() -> None:
    for source, snapshot in (("csindex", csindex_snapshot()), ("cnindex", cnindex_snapshot())):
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
        "399606.SZ",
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
                holdings(10 - rank / 2, holding_rank=rank, security_name="五 粮 液")
                for rank in range(1, 11)
            ],
        },
    )

    assert all(row["security_name"] == "五粮液" for row in rows)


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
        # 原数大于 0，按两位小数记却是 0.00：复核就得拦住，不能等到数据库报错
        (
            [
                holdings(holding_rank=rank, weight_pct=1 if rank < 10 else 0.004)
                for rank in range(1, 11)
            ],
            "out of",
        ),
        (
            [
                holdings(holding_rank=rank, weight_pct=101 if rank == 1 else 1)
                for rank in range(1, 11)
            ],
            "out of",
        ),
        (
            [
                holdings(holding_rank=rank, precise_weight=126.39 if rank == 1 else 1)
                for rank in range(1, 11)
            ],
            "precise_weight",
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
        ([holdings(11, holding_rank=rank) for rank in range(1, 11)], "top holdings sum up to 110"),
            # 未取整的权重和公布值对不上，不能当成同一个数入库
            (
                [holdings(9, holding_rank=rank, precise_weight=10.5) for rank in range(1, 11)],
                "does not match published",
            ),
        # 名次是按权重从大到小排的
        (
            [holdings(5 if rank == 2 else 1, holding_rank=rank) for rank in range(1, 11)],
            "rank 2 outweighs rank 1",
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
        patch(f"{MODULE}.fetch_csindex_top10", return_value={"a": 1}) as csi,
        patch(f"{MODULE}.fetch_cnindex_top10", return_value={"b": 2}) as cni,
    ):
        assert fetch_snapshot("000905.SH", "csindex") == {"a": 1}
        assert fetch_snapshot("399606.SZ", "cnindex") == {"b": 2}
    csi.assert_called_once_with("000905.SH")
    cni.assert_called_once_with("399606.SZ")
    with pytest.raises(RuntimeError, match="unknown source"):
        fetch_snapshot("000905.SH", "wind")


# ---------- 逐只同步 ----------


def test_all_published_sync_commits_each_index_once() -> None:
    conn, writer = FakeConn(), FakeWriter()

    with patch(f"{MODULE}.replace_index_top_holdings", writer):
        summary = sync_index_top_holdings(
            conn,
            session_day=date(2026, 12, 7),
            require_session=True,
            fetch=lambda code, _source: published_snapshots()[code],
        )

    assert summary.status == "success"
    assert summary.success_codes == [code for code, _ in INDEX_HOLDING_SPECS]
    assert summary.failure_codes == []
    # 每只都是「写、提交」，没有回滚
    assert conn.events == ["commit"] * len(INDEX_HOLDING_SPECS)
    # 每只都是整批十行，数据日用官网给的那一天
    assert all(len(rows) == HOLDING_COUNT for _, _, rows in writer.batches)
    assert {as_of for _, as_of, _ in writer.batches} == {"2026-12-07"}
    assert summary.as_of_dates["399606.SZ"] == "2026-12-07"
    assert summary.row_counts["000905.SH"] == HOLDING_COUNT


def test_an_unchanged_snapshot_counts_as_done_without_new_rows() -> None:
    # 闹钟重试时库里这一期已经在了：写库那一步不动它、返回 0，这一只照样算完成
    conn, writer = FakeConn(), FakeWriter()

    def unchanged(_conn: Any, index_code: str, as_of: str, rows: list[dict]) -> int:
        writer.batches.append((index_code, as_of, list(rows)))
        return 0

    with patch(f"{MODULE}.replace_index_top_holdings", unchanged):
        summary = sync_index_top_holdings(
            conn,
            session_day=date(2026, 12, 7),
            require_session=True,
            fetch=lambda code, _source: published_snapshots()[code],
        )

    assert summary.status == "success"
    assert summary.row_counts == {code: 0 for code, _ in INDEX_HOLDING_SPECS}


def test_site_not_updated_yet_counts_as_missing_and_will_be_retried_next_slot() -> None:
    conn, writer = FakeConn(), FakeWriter()
    snapshots = published_snapshots()
    # 国证还没换到当天
    snapshots["399606.SZ"] = {"as_of_date": "2026-12-04", "rows": descending_rows()}

    with patch(f"{MODULE}.replace_index_top_holdings", writer):
        summary = sync_index_top_holdings(
            conn,
            session_day=date(2026, 12, 7),
            require_session=True,
            fetch=lambda code, _source: snapshots[code],
        )

    assert summary.status == "partial"
    assert summary.failure_codes == ["399606.SZ"]
    assert "not published yet" in summary.errors[0]["error"]
    assert "latest is 2026-12-04" in summary.errors[0]["error"]
    # 官网手上这一期照样存下来（保留历史），只是不算完成
    assert len(writer.batches) == len(INDEX_HOLDING_SPECS)
    assert conn.rollbacks == 0


def test_manual_run_without_a_date_takes_whatever_the_site_has() -> None:
    conn, writer = FakeConn(), FakeWriter()
    snapshots = published_snapshots("2026-12-04")

    with patch(f"{MODULE}.replace_index_top_holdings", writer):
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
        if code == "399606.SZ":
            raise RuntimeError("HTTP 503")
        if code == "399989.SZ":
            return None  # 官网没有这只指数的数据
        if code == "000300.SH":
            return {"as_of_date": "2026-12-07", "rows": descending_rows()[:9]}  # 只有九条
        return published_snapshots()[code]

    with patch(f"{MODULE}.replace_index_top_holdings", writer):
        summary = sync_index_top_holdings(
            conn,
            session_day=date(2026, 12, 7),
            require_session=True,
            fetch=fetch,
        )

    assert summary.status == "partial"
    assert summary.failure_codes == ["399989.SZ", "399606.SZ", "000300.SH"]
    assert {error["index_code"]: error["error"] for error in summary.errors} == {
        "399989.SZ": "csindex returned no top holdings for 399989.SZ",
        "399606.SZ": "HTTP 503",
        "000300.SH": "expected 10 holdings, got 9",
    }
    assert conn.rollbacks == 3
    assert conn.commits == len(INDEX_HOLDING_SPECS) - 3
    # 没通过复核的那几只一行都没写
    assert {code for code, _, _ in writer.batches} == {code for code, _ in INDEX_HOLDING_SPECS} - {
        "399989.SZ",
        "399606.SZ",
        "000300.SH",
    }


def test_a_failure_while_writing_rolls_back_that_index_and_the_others_still_commit() -> None:
    # 写库那一步出错（比如连接断了）：这一只回滚，前后的照常提交，次序是「写、提交或回滚」交替
    conn = FakeConn()
    failing = "399971.SZ"
    writer = FakeWriter(fail_on={failing})

    with patch(f"{MODULE}.replace_index_top_holdings", writer):
        summary = sync_index_top_holdings(
            conn,
            session_day=date(2026, 12, 7),
            require_session=True,
            fetch=lambda code, _source: published_snapshots()[code],
        )

    expected = ["rollback" if code == failing else "commit" for code, _ in INDEX_HOLDING_SPECS]
    assert conn.events == expected
    assert summary.failure_codes == [failing]
    assert summary.errors == [{"index_code": failing, "error": "db down"}]
    assert failing not in {code for code, _, _ in writer.batches}


class DeadConn(FakeConn):
    """回滚也失败：连接已经断了。"""

    def rollback(self) -> None:
        self.events.append("rollback")
        raise RuntimeError("connection is closed")


def test_a_lost_connection_stops_the_run_and_marks_it_failed() -> None:
    conn = DeadConn()
    failing = "399971.SZ"
    codes = [code for code, _ in INDEX_HOLDING_SPECS]
    index = codes.index(failing)

    with patch(f"{MODULE}.replace_index_top_holdings", FakeWriter(fail_on={failing})):
        summary = sync_index_top_holdings(
            conn,
            session_day=date(2026, 12, 7),
            require_session=True,
            fetch=lambda code, _source: published_snapshots()[code],
        )

    # 前面已经提交的保留。有成功也有错误时，摘要和运行记录都是 partial，不再单独写成 failed
    assert summary.status == "partial"
    assert summary.success_codes == codes[:index]
    assert summary.failure_codes == [failing]
    assert any("connection lost" in error["error"] for error in summary.errors)
    assert codes[index + 1] not in summary.success_codes
    recorded = MagicMock()
    finish_sync_run(
        recorded,
        7,
        success_codes=summary.success_codes,
        failures=summary.errors,
        meta=summary.to_dict(),
    )
    bound = recorded.cursor.return_value.__enter__.return_value.execute.call_args.args[1]
    assert bound[0] == summary.status == "partial"
    assert bound[6].obj["status"] == "partial"


def test_run_closes_the_sync_record_on_a_fresh_connection(tmp_path: Path) -> None:
    dead = DeadConn()
    fresh = FakeConn()
    finished: list[int] = []
    calls = {"n": 0}

    def connect(_url: str) -> FakeConn:
        calls["n"] += 1
        return dead if calls["n"] == 1 else fresh

    def finish(conn: FakeConn, run_id: int, *_args: object, **_kwargs: object) -> None:
        if conn is dead:
            raise RuntimeError("connection is closed")
        finished.append(run_id)

    with patch.dict("os.environ", {"SESSION_DATE": "2026-12-07"}):
        with ExitStack() as stack:
            stack.enter_context(
                patch(
                    f"{MODULE}.load_settings",
                    return_value=SimpleNamespace(database_url="postgresql://unused"),
                )
            )
            stack.enter_context(patch(f"{MODULE}.connect", side_effect=connect))
            stack.enter_context(patch(f"{MODULE}.create_sync_run", return_value=7))
            stack.enter_context(patch(f"{MODULE}.finish_sync_run", side_effect=finish))
            stack.enter_context(
                patch(
                    f"{MODULE}.replace_index_top_holdings",
                    FakeWriter(fail_on={"399971.SZ"}),
                )
            )
            stack.enter_context(
                patch(
                    f"{MODULE}.fetch_csindex_top10",
                    side_effect=lambda code, *_args: published_snapshots()[code],
                )
            )
            stack.enter_context(
                patch(
                    f"{MODULE}.fetch_cnindex_top10",
                    side_effect=lambda code, *_args: published_snapshots()[code],
                )
            )
            stack.enter_context(patch(f"{MODULE}.SUMMARY_PATH", tmp_path / "summary.json"))
            summary = run()

    assert summary.status == "partial"
    assert summary.run_id == 7
    assert summary.success_codes
    assert finished == [7]
    assert calls["n"] == 2
    written = json.loads((tmp_path / "summary.json").read_text(encoding="utf-8"))
    assert written["status"] == "partial"


def test_failing_to_close_the_sync_record_is_not_a_success(tmp_path: Path) -> None:
    # 名单里的指数都写完了，原连接和新连接都收不了尾：摘要不能仍是成功，进程也不能以 0 退出
    calls = {"n": 0}

    def connect(_url: str) -> FakeConn:
        calls["n"] += 1
        if calls["n"] == 1:
            return FakeConn()
        raise RuntimeError("cannot connect")

    def finish(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("connection is closed")

    with patch.dict("os.environ", {"SESSION_DATE": "2026-12-07"}):
        with ExitStack() as stack:
            stack.enter_context(
                patch(
                    f"{MODULE}.load_settings",
                    return_value=SimpleNamespace(database_url="postgresql://unused"),
                )
            )
            stack.enter_context(patch(f"{MODULE}.connect", side_effect=connect))
            stack.enter_context(patch(f"{MODULE}.create_sync_run", return_value=7))
            stack.enter_context(patch(f"{MODULE}.finish_sync_run", side_effect=finish))
            stack.enter_context(patch(f"{MODULE}.replace_index_top_holdings", FakeWriter()))
            stack.enter_context(
                patch(
                    f"{MODULE}.fetch_csindex_top10",
                    side_effect=lambda code, *_args: published_snapshots()[code],
                )
            )
            stack.enter_context(
                patch(
                    f"{MODULE}.fetch_cnindex_top10",
                    side_effect=lambda code, *_args: published_snapshots()[code],
                )
            )
            stack.enter_context(patch(f"{MODULE}.SUMMARY_PATH", tmp_path / "summary.json"))
            assert main([]) == 1

    written = json.loads((tmp_path / "summary.json").read_text(encoding="utf-8"))
    assert written["status"] == "partial"
    assert written["success_codes"] == [code for code, _ in INDEX_HOLDING_SPECS]
    assert any("could not close sync run" in error["error"] for error in written["errors"])


def test_build_rows_rejects_a_non_text_security_field() -> None:
    snapshot = csindex_snapshot()
    snapshot["rows"][0]["security_code"] = {"wrong": 1}
    snapshot["rows"][0]["security_name"] = True
    snapshot["rows"][0]["industry_name"] = ["wrong"]

    with pytest.raises(ValueError, match="security_code"):
        build_rows("000905.SH", "csindex", snapshot)

    industry = csindex_snapshot()
    industry["rows"][0]["industry_name"] = ["wrong"]
    with pytest.raises(ValueError, match="industry_name"):
        build_rows("000905.SH", "csindex", industry)


def test_sync_index_top_holdings_aborts_cleanly_when_runtime_budget_exceeded(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """超过任务软截止时有序中止剩余指数，写 fatal=True 并由 alert_gate 立即放行告警。"""
    import json

    from scheduled_tasks.alert_gate import evaluate_alert_gate

    monkeypatch.setattr(f"{MODULE}.replace_index_top_holdings", lambda *_a, **_k: 10)
    now_sec = [0.0]
    fetched: list[str] = []

    def slow_fetch(index_code: str, _source: str) -> dict:
        fetched.append(index_code)
        now_sec[0] += 100.0
        return csindex_snapshot(index_code=index_code, as_of_date="2026-12-28")

    class FakeConn:
        def commit(self) -> None:
            return None

        def rollback(self) -> None:
            return None

    summary = sync_index_top_holdings(
        FakeConn(),
        session_day=date(2026, 12, 28),
        require_session=True,
        fetch=slow_fetch,
        max_runtime_sec=250.0,
        monotonic_fn=lambda: now_sec[0],
    )
    assert len(fetched) == 3
    assert summary.status == "partial"
    assert len(summary.success_codes) == 3
    assert len(summary.failure_codes) == len(INDEX_HOLDING_SPECS) - 3
    assert summary.errors[-1]["fatal"] is True
    assert summary.errors[-1]["index_code"] == "*"

    summary_file = tmp_path / "holdings_timeout.json"
    summary_file.write_text(json.dumps(summary.to_dict(), ensure_ascii=False), encoding="utf-8")
    decision = evaluate_alert_gate(
        job="sync_index_top_holdings",
        summary_path=summary_file,
        is_last_slot=False,
    )
    assert decision.should_notify is True
    assert decision.reason == "fatal_job_error"


def test_duplicate_security_and_mismatched_precise_weight_are_refused() -> None:
    duplicated = csindex_snapshot()
    duplicated["rows"][1]["security_code"] = duplicated["rows"][0]["security_code"]
    with pytest.raises(ValueError, match="duplicate security_code"):
        build_rows("000905.SH", "csindex", duplicated)

    mismatched = csindex_snapshot()
    mismatched["rows"][0]["precise_weight"] = 10.0
    with pytest.raises(ValueError, match="does not match published"):
        build_rows("000905.SH", "csindex", mismatched)


# ---------- 任务入口 ----------


def test_run_takes_the_date_from_the_alarm_and_records_the_run(tmp_path: Path) -> None:
    monkeypatch_env: dict[str, str] = {"SESSION_DATE": "2026-12-07"}
    with patch.dict("os.environ", monkeypatch_env):
        with patched_job(published_snapshots(), tmp_path) as (
            conn,
            created,
            finished,
            summary_file,
        ):
            summary = run()

    assert created["job_name"] == JOB_NAME
    assert created["codes"] == tuple(code for code, _ in INDEX_HOLDING_SPECS)
    assert created["meta"] == {
        "session_date": "2026-12-07",
        "require_session": True,
        "index_count": len(INDEX_HOLDING_SPECS),
    }
    assert summary.run_id == 7
    assert summary.status == "success"
    assert finished["run_id"] == 7
    assert finished["failures"] == []
    assert finished["meta"]["job"] == JOB_NAME
    assert finished["meta"]["as_of_dates"]["000905.SH"] == "2026-12-07"
    assert conn.closed
    assert json.loads(summary_file.read_text(encoding="utf-8"))["status"] == "success"


def test_run_without_a_date_is_a_backfill(tmp_path: Path) -> None:
    monkeypatch_env = {"SESSION_DATE": ""}
    with patch.dict("os.environ", monkeypatch_env):
        with patched_job(published_snapshots("2026-12-04"), tmp_path) as (
            _conn,
            created,
            _finished,
            _file,
        ):
            summary = run()

    assert created["meta"]["require_session"] is False
    # 官网手上是哪一期就写哪一期，不要求是运行当天
    assert summary.status == "success"
    assert set(summary.as_of_dates.values()) == {"2026-12-04"}


def test_main_exits_zero_on_success_and_one_when_something_is_not_done(tmp_path: Path) -> None:
    monkeypatch_env = {"SESSION_DATE": "2026-12-07"}
    with patch.dict("os.environ", monkeypatch_env):
        with patched_job(published_snapshots(), tmp_path):
            assert main([]) == 0
        stale = published_snapshots()
        stale["000300.SH"] = {"as_of_date": "2026-12-04", "rows": descending_rows()}
        with patched_job(stale, tmp_path):
            assert main([]) == 1


# ---------- 写库的那一步 ----------


def stored_rows(rows: list[dict], change: dict | None = None) -> list[dict]:
    """库里的行读出来的样子：数值列已经变成库里的类型。"""
    return [
        {
            "holding_rank": row["holding_rank"],
            "security_code": row["security_code"],
            "security_name": row["security_name"],
            "weight_pct": Decimal(row["weight_pct"]),
            "precise_weight": row["precise_weight"],
            "industry_name": row["industry_name"],
            "source": row["source"],
        }
        for row in rows
    ]


def fake_connection(stored: list[dict]) -> MagicMock:
    """假连接：查库时返回 ``stored`` 这些已有的行。"""
    conn = MagicMock()
    conn.cursor.return_value.__enter__.return_value.fetchall.return_value = stored
    return conn


def statements(conn: MagicMock) -> list[str]:
    """写库函数在游标上调用的语句类型，按先后次序。"""
    cur = conn.cursor.return_value.__enter__.return_value
    return [call[0] for call in cur.mock_calls if call[0] in {"execute", "executemany"}]


def cursor_of(conn: MagicMock) -> MagicMock:
    return conn.cursor.return_value.__enter__.return_value


def test_replace_selects_then_deletes_then_inserts_and_leaves_the_commit_to_the_caller() -> None:
    rows = build_rows("000905.SH", "csindex", csindex_snapshot())
    conn = fake_connection([])

    written = replace_index_top_holdings(conn, "000905.SH", "2026-12-04", rows)

    assert written == HOLDING_COUNT
    assert statements(conn) == ["execute", "execute", "execute", "executemany"]
    cur = cursor_of(conn)
    executed = [call.args[0] for call in cur.execute.call_args_list]
    assert "pg_advisory_xact_lock" in executed[0]
    assert "select holding_rank" in executed[1]
    assert executed[2].startswith("delete from public.index_top_holdings")
    assert cur.execute.call_args_list[2].args[1] == ("000905.SH", "2026-12-04")
    assert "insert into public.index_top_holdings" in cur.executemany.call_args.args[0]
    assert cur.executemany.call_args.args[1] == [dict(row, created_at=None) for row in rows]
    # 提交、回滚留给调用方
    conn.commit.assert_not_called()


def test_replace_leaves_an_identical_snapshot_alone() -> None:
    # 闹钟重试时官网手上这一期没变：不删了重写，「首次写入时间」也就不会刷新
    rows = build_rows("000905.SH", "csindex", csindex_snapshot())
    conn = fake_connection(stored_rows(rows))

    written = replace_index_top_holdings(conn, "000905.SH", "2026-12-04", rows)

    assert written == 0
    assert statements(conn) == ["execute", "execute"]
    cursor_of(conn).executemany.assert_not_called()


def test_replace_treats_a_float_that_lost_digits_on_the_way_out_as_unchanged() -> None:
    # 经 Supabase 的连接池读回来时，浮点数只保留 15 位有效数字：同一个数入库前和读回来差在第 16 位上
    # （对着线上库预演时看到的）。这不算变了
    rows = build_rows("000905.SH", "csindex", csindex_snapshot())
    assert rows[0]["precise_weight"] == 1.242296676189807
    lossy = [dict(row, precise_weight=float(f"{row['precise_weight']:.15g}")) for row in rows]
    assert lossy[0]["precise_weight"] == 1.24229667618981
    conn = fake_connection(stored_rows(lossy))

    assert replace_index_top_holdings(conn, "000905.SH", "2026-12-04", rows) == 0

    assert statements(conn) == ["execute", "execute"]


def test_replace_rewrites_when_the_unrounded_weight_really_changed() -> None:
    rows = build_rows("000905.SH", "csindex", csindex_snapshot())
    changed = [dict(row, precise_weight=row["precise_weight"] + 0.001) for row in rows]
    conn = fake_connection(stored_rows(rows))

    assert replace_index_top_holdings(conn, "000905.SH", "2026-12-04", changed) == HOLDING_COUNT

    assert statements(conn) == ["execute", "execute", "execute", "executemany"]


def test_replace_rewrites_when_the_stored_rows_are_fewer() -> None:
    # 库里只有九行（写了一半的旧状态）：和十行不一样，要重写
    rows = build_rows("000905.SH", "csindex", csindex_snapshot())
    conn = fake_connection(stored_rows(rows[:9]))

    assert replace_index_top_holdings(conn, "000905.SH", "2026-12-04", rows) == HOLDING_COUNT


def test_replace_rewrites_when_a_value_differs() -> None:
    stored = build_rows("000905.SH", "csindex", csindex_snapshot())
    incoming = build_rows("000905.SH", "csindex", csindex_snapshot(as_of_date="2026-12-04"))
    # 官网把第 1 名的权重改了
    incoming[0] = dict(incoming[0], weight_pct=Decimal("1.25"))
    conn = fake_connection(stored_rows(stored))

    written = replace_index_top_holdings(conn, "000905.SH", "2026-12-04", incoming)

    assert written == HOLDING_COUNT
    assert statements(conn) == ["execute", "execute", "execute", "executemany"]
    first_written = datetime(2026, 12, 4, 8, 30, tzinfo=UTC)
    stamped = stored_rows(stored)
    for row in stamped:
        row["created_at"] = first_written
    stamped_conn = fake_connection(stamped)
    replace_index_top_holdings(stamped_conn, "000905.SH", "2026-12-04", incoming)
    inserted = cursor_of(stamped_conn).executemany.call_args.args[1]
    assert all(row["created_at"] == first_written for row in inserted)


def test_replace_with_no_rows_only_deletes() -> None:
    # 库里有、这次要写的没有：只删不写。库里本来就没有就什么都不做
    rows = build_rows("000905.SH", "csindex", csindex_snapshot())
    conn = fake_connection(stored_rows(rows))

    assert replace_index_top_holdings(conn, "000905.SH", "2026-12-04", []) == 0

    assert statements(conn) == ["execute", "execute", "execute"]
    cursor_of(conn).executemany.assert_not_called()
    empty = fake_connection([])
    assert replace_index_top_holdings(empty, "000905.SH", "2026-12-04", []) == 0
    assert statements(empty) == ["execute", "execute"]


# ---------- 名单、闹钟、工作流之间的对账 ----------


def test_holding_specs_match_the_close_sync_list_and_the_known_sources() -> None:
    codes = [code for code, _ in INDEX_HOLDING_SPECS]

    assert len(codes) == len(set(codes)) == 15
    # 持仓表的外键指向 indices，名单里的每只都在收盘同步的名单里（收盘同步会保证那一行存在）
    assert set(codes) <= {spec[0] for spec in INDEX_LEVEL_SPECS}
    assert {code for code, source in INDEX_HOLDING_SPECS if source == "cnindex"} == {"399606.SZ"}


def alarm_function_body(name: str) -> str:
    return (
        alarm_sql().split(f"create or replace function private.{name}", 1)[1].split("\n$$;", 1)[0]
    )


def test_alarm_migration_judges_completeness_against_the_same_list() -> None:
    body = alarm_function_body("index_top_holdings_complete(")
    listed = re.findall(r"'([0-9]{6}\.[A-Z]{2,3})'", body)

    assert len(listed) == len(set(listed))
    assert sorted(listed) == sorted(code for code, _ in INDEX_HOLDING_SPECS)
    assert "having count(*) = 10" in body
    assert "count(distinct security_code) = 10" in body
    assert f"select count(*) = {len(INDEX_HOLDING_SPECS)}" in body


def test_alarm_binds_each_slot_to_the_right_function_at_shanghai_times() -> None:
    slots = re.findall(
        r"cron\.schedule\(\s*'([^']+)',\s*'([^']+)',\s*\$\$select private\.(\w+)\(\)\$\$",
        alarm_sql(),
    )

    # 库时钟是 UTC，北京时间比它早 8 小时；都只在工作日叫，和其他定时任务同一组时点。
    # 早上两档补前一工作日的，晚上三档拿当天的
    assert slots == [
        (
            "dispatch-index-top-holdings-0940",
            "40 1 * * 1-5",
            "dispatch_index_top_holdings_morning",
        ),
        (
            "dispatch-index-top-holdings-1040",
            "40 2 * * 1-5",
            "dispatch_index_top_holdings_morning",
        ),
        (
            "dispatch-index-top-holdings-1930",
            "30 11 * * 1-5",
            "dispatch_index_top_holdings_evening",
        ),
        (
            "dispatch-index-top-holdings-2030",
            "30 12 * * 1-5",
            "dispatch_index_top_holdings_evening",
        ),
        (
            "dispatch-index-top-holdings-2130",
            "30 13 * * 1-5",
            "dispatch_index_top_holdings_evening",
        ),
    ]


@pytest.mark.parametrize(
    "name",
    ["dispatch_index_top_holdings_evening", "dispatch_index_top_holdings_morning"],
)
def test_alarm_functions_take_the_date_from_the_clock_and_call_the_workflow(name: str) -> None:
    definition = alarm_function_body(f"{name}()")
    header, body = definition.split("as $$", 1)

    assert "security definer" in header
    # 和现有任务一个做法：库里的时间戳换成上海日期
    assert "session_day := (timezone('Asia/Shanghai', clock_timestamp()))::date" in body
    # 叫的就是仓库里这个工作流文件，带着日期
    assert f"'{WORKFLOW.name}'" in body
    assert re.search(r"jsonb_build_object\('session_date', to_char\(\w+, 'YYYY-MM-DD'\)\)", body)
    # 名单里的指数这一天的十行到齐了就不再叫
    assert "if private.index_top_holdings_complete(" in body


def test_morning_alarm_asks_for_the_previous_weekday() -> None:
    body = alarm_function_body("dispatch_index_top_holdings_morning(")

    # 周一往前是上周五，其余往前一天；那一天不交易日时由工作流里的闸门跳过
    assert (
        "target_day := session_day - case when extract(isodow from session_day) = 1 "
        "then 3 else 1 end" in body
    )
    assert "index_top_holdings_complete(target_day)" in body
    assert "to_char(target_day, 'YYYY-MM-DD')" in body


def test_alarm_replaces_all_slots_in_one_transaction() -> None:
    body = alarm_sql()
    unschedule = body.find("cron.unschedule")
    last_schedule = body.rfind("cron.schedule")

    assert body.find("begin;") < unschedule < last_schedule < body.rfind("commit;")
    # 先取消的就是待登记的这几档：重跑不会留下旧的，也不会多出一份
    cancelled_block = body.split("foreach job_name in array array[", 1)[1].split("]", 1)[0]
    assert sorted(re.findall(r"'([^']+)'", cancelled_block)) == sorted(
        re.findall(r"cron\.schedule\('([^']+)'", body)
    )


def holdings_setup_script(text: str) -> str:
    """取出同时包含回填和闹钟迁移的那一块 bash。"""
    for fence in re.findall(r"```bash\n(.*?)```", text, re.S):
        if (
            "jobs.sync_index_top_holdings" in fence
            and "20261207_dispatch_index_top_holdings_from_db.sql" in fence
        ):
            return fence
    raise AssertionError("holdings setup block missing")


def run_setup_with_backfill_status(script: str, status: int) -> str:
    """用假的 psql 和 python3 跑文档命令。回填的退出码由参数决定。"""
    prelude = (
        "psql() { printf 'psql %s\\n' \"$*\"; return 0; }\n"
        f"python3() {{ printf 'backfill %s\\n' \"$*\"; return {status}; }}\n"
    )
    completed = subprocess.run(
        ["bash", "-c", prelude + script],
        check=False,
        capture_output=True,
        text=True,
        env={"DATABASE_URL": "postgresql://example.test/unused", "PATH": "/usr/bin:/bin"},
    )
    return completed.stdout


def test_schema_doc_backfills_before_enabling_the_alarm() -> None:
    doc = (REPO_ROOT / "doc/supabase-schema.md").read_text(encoding="utf-8")
    setup = doc.split("## 初始化与维护", 1)[1]
    table = setup.find("20261207_index_top_holdings.sql")
    backfill = setup.find("python3 -m scheduled_tasks.jobs.sync_index_top_holdings")
    alarm = setup.find("20261207_dispatch_index_top_holdings_from_db.sql")

    assert 0 < table < backfill < alarm
    assert "不含 RLS" not in doc


def test_a_failed_backfill_does_not_register_the_alarm() -> None:
    alarm = "20261207_dispatch_index_top_holdings_from_db.sql"
    texts = [
        (REPO_ROOT / "README.md").read_text(encoding="utf-8"),
        (REPO_ROOT / "doc/supabase-schema.md").read_text(encoding="utf-8"),
    ]

    for text in texts:
        script = holdings_setup_script(text)
        failed = run_setup_with_backfill_status(script, 1)
        assert "backfill" in failed
        assert alarm not in failed
        assert alarm in run_setup_with_backfill_status(script, 0)


def test_workflow_runs_the_job_with_the_date_behind_the_trading_day_gate() -> None:
    workflow = WORKFLOW.read_text(encoding="utf-8")

    assert f"python -m scheduled_tasks.jobs.{MODULE.rsplit('.', 1)[-1]}" in workflow
    assert "SESSION_DATE: ${{ inputs.session_date }}" in workflow
    assert "enabled: ${{ inputs.session_date != '' }}" in workflow
    assert "permissions:\n  contents: read" in workflow
    # 工作流只靠人点或闹钟叫，不接收外部触发
    assert "pull_request_target" not in workflow
    assert "issue_comment" not in workflow
