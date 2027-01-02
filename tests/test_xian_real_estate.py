"""西安楼市解析器与种子数据单元测试。"""

from __future__ import annotations

from datetime import date

import pytest

from scheduled_tasks.real_estate.community_seed import (
    load_seed_community_deals,
    load_seed_community_rentals,
)
from scheduled_tasks.real_estate.http_utils import validate_official_url
from scheduled_tasks.real_estate.lpr_client import parse_lpr_records
from scheduled_tasks.real_estate.nbs_70city import infer_base_year, parse_nbs_70city_html
from scheduled_tasks.real_estate.xian_land import (
    classify_district,
    extract_parcel_codes,
    parse_announcement_html,
    parse_result_html,
)
from scheduled_tasks.real_estate.xian_zjj import parse_zjj_monthly_html


def test_parse_lpr_records_filters_invalid_and_parses_valid():
    payload = {
        "records": [
            {"showDateCN": "2026-12-21", "1Y": "3.00", "5Y": "3.50"},
            {"showDateCN": "2025-05-20", "1Y": "3.00", "5Y": "3.50"},
            {"showDateCN": "", "1Y": "3.00", "5Y": "3.50"},
            {"showDateCN": "2025-04-20", "1Y": "99.0", "5Y": "3.60"},
            {"showDateCN": "2019-07-20", "1Y": "4.31", "5Y": "---"},
        ]
    }
    rows = parse_lpr_records(payload)
    assert len(rows) == 2
    assert rows[0].ym == "2026-12"
    assert rows[0].published_date == date(2026, 12, 21)
    assert rows[0].lpr_5y == 3.5


def test_parse_zjj_monthly_html_strictly_separates_total_and_residential():
    html = """
    <html><body>
      <h1>2026年11月份二手房网签情况</h1>
      <p>发布时间：2026-12-07</p>
      <p>2026年11月，全市存量房（二手房）网签备案面积106.46万平方米，
      其中，二手住宅网签备案8694套，面积88.97万平方米。</p>
    </body></html>
    """
    row = parse_zjj_monthly_html(html, "https://zjj.xa.gov.cn/example.html")
    assert row is not None
    assert row.ym == "2026-11"
    assert row.total_area_wan_sqm == 106.46
    assert row.res_units == 8694
    assert row.res_area_wan_sqm == 88.97
    assert row.published_date == date(2026, 12, 7)

    # 兼容 2022–2023 年旧版括号写法：「住宅网签备案面积62.62万平方米（6472套）」
    legacy_html = """
    <html><body>
      <h1>2022年8月份二手房网签情况</h1>
      <p>发布时间：2022-09-02</p>
      <p>8月份，全市存量房（二手房）网签备案面积65.42万平方米；其中，住宅网签备案面积62.62万平方米（6472套）。</p>
    </body></html>
    """
    legacy = parse_zjj_monthly_html(legacy_html, "https://zjj.xa.gov.cn/legacy.html")
    assert legacy is not None
    assert legacy.ym == "2022-08"
    assert legacy.total_area_wan_sqm == 65.42
    assert legacy.res_units == 6472
    assert legacy.res_area_wan_sqm == 62.62


def test_infer_base_year_boundaries():
    assert infer_base_year("2015-12") == 2010
    assert infer_base_year("2016-01") == 2015
    assert infer_base_year("2020-12") == 2015
    assert infer_base_year("2021-01") == 2020
    assert infer_base_year("2025-12") == 2020
    assert infer_base_year("2026-01") == 2025


def test_parse_nbs_70city_html_extracts_table2_and_table4():
    cities = [
        "北京", "天津", "石家庄", "太原", "呼和浩特", "沈阳", "大连", "长春", "哈尔滨", "上海",
        "南京", "杭州", "宁波", "合肥", "福州", "厦门", "南昌", "济南", "青岛", "郑州",
        "武汉", "长沙", "广州", "深圳", "南宁", "海口", "重庆", "成都", "贵阳", "昆明",
        "西安", "兰州", "西宁", "银川", "乌鲁木齐", "唐山", "秦皇岛", "包头", "丹东", "锦州",
        "吉林", "牡丹江", "无锡", "徐州", "扬州", "温州", "金华", "蚌埠", "安庆", "泉州",
        "九江", "赣州", "烟台", "济宁", "洛阳", "平顶山", "宜昌", "襄阳", "岳阳", "常德",
        "韶关", "湛江", "惠州", "桂林", "北海", "三亚", "泸州", "南充", "遵义", "大理",
    ]
    t1_rows = "".join(
        f"<tr><td>{c}</td><td>100.0</td><td>98.0</td><td>98.0</td></tr>" for c in cities
    )
    t2_rows = "".join(
        f"<tr><td>{c}</td><td>{'99.6' if c == '西安' else '99.7'}</td><td>{'96.3' if c == '西安' else '95.0'}</td><td>93.0</td></tr>"
        for c in cities
    )
    t4_rows = "".join(
        f"<tr><td>{c}</td><td>99.4</td><td>96.0</td><td>{'99.5' if c == '西安' else '99.6'}</td><td>{'96.1' if c == '西安' else '95.2'}</td><td>99.8</td><td>96.5</td></tr>"
        for c in cities
    )
    html = f"""
    <html><body>
      <h1>2026年11月份70个大中城市商品住宅销售价格变动情况</h1>
      <table>{t1_rows}</table>
      <table>{t2_rows}</table>
      <table>{t1_rows}</table>
      <table>{t4_rows}</table>
    </body></html>
    """
    rows = parse_nbs_70city_html(html, "https://www.stats.gov.cn/sj/zxfb/202612/t20261215_1966077.html")
    assert len(rows) == 70
    xa = next(r for r in rows if r.city == "西安")
    assert xa.ym == "2026-11"
    assert xa.base_year == 2025
    assert xa.all_mom == 99.6
    assert xa.all_yoy == 96.3
    assert xa.mid_mom == 99.5
    assert xa.mid_yoy == 96.1
    assert xa.published_date == date(2026, 12, 15)


def test_xian_land_parsers_and_district_classification():
    assert extract_parcel_codes("GX3-18-4、 GX3-18-5") == ["GX3-18-4", "GX3-18-5"]
    assert classify_district("GX3-18-4", "高新区星虹路以东") == "高新区"
    assert classify_district("YL2-7-308", "阎良区") == "阎良区"

    ann_html = """
    <table>
      <tr><th>宗地序号</th><th>地籍编号</th><th>宗地位置</th><th>出让面积</th><th>用途</th><th>地上建筑面积</th><th>容积率</th></tr>
      <tr><td>1</td><td>GX3-18-4</td><td>高新区星虹路以东</td><td>53960平方米（80.94亩）</td><td>住宅</td><td>64752-134900</td><td>1.2≤R≤2.5</td></tr>
    </table>
    """
    parcels = parse_announcement_html(ann_html, "2026-05-01")
    assert len(parcels) == 1
    assert parcels[0]["code"] == "GX3-18-4"
    assert parcels[0]["mu"] == 80.94
    assert parcels[0]["gfa"] == 134900.0

    res_html = """
    <table>
      <tr><th>序号</th><th>地籍编号</th><th>竞得人</th><th>成交价（万元）</th></tr>
      <tr><td>1</td><td>GX3-18-4</td><td>西安中海兴东置业有限公司</td><td>172150</td></tr>
    </table>
    """
    deals = parse_result_html(res_html, "2026-05-29", "http://sxggzyjy.xa.gov.cn/example.html")
    assert len(deals) == 1
    assert deals[0]["price"] == 172150.0


def test_community_seed_count_and_integrity():
    rows = load_seed_community_deals()
    assert len(rows) == 341
    names = {r.community_name for r in rows}
    assert names == {
        "中海学仕里",
        "保利天汇",
        "保利云谷天汇",
        "天谷时代",
        "中国铁建西派樘樾",
        "苏宁云著",
        "云水天境",
        "山海境",
    }
    assert all(r.area_sqm > 0 and r.total_price_wan > 0 and r.unit_price_yuan > 0 for r in rows)

    by_name: dict[str, int] = {}
    for row in rows:
        by_name[row.community_name] = by_name.get(row.community_name, 0) + 1
    assert by_name == {
        "天谷时代": 30,
        "中海学仕里": 66,
        "保利天汇": 27,
        "保利云谷天汇": 13,
        "中国铁建西派樘樾": 4,
        "苏宁云著": 133,
        "云水天境": 66,
        "山海境": 2,
    }

    dec_rows = [r for r in rows if r.ym == "2026-12"]
    assert len(dec_rows) == 13
    assert all(r.deal_date == date(2026, 12, 31) and not r.unit_price_approx for r in dec_rows)

    unique_keys = {
        (r.source, r.community_name, r.deal_date, r.area_sqm, r.total_price_wan, r.layout)
        for r in rows
    }
    assert len(unique_keys) == len(rows)

    tiangu_quarters = {
        f"{r.deal_date.year}-Q{(r.deal_date.month - 1) // 3 + 1}"
        for r in rows
        if r.community_name == "天谷时代"
    }
    assert tiangu_quarters == {
        "2025-Q1", "2025-Q2", "2025-Q3", "2025-Q4",
        "2026-Q1", "2026-Q2", "2026-Q3", "2026-Q4",
    }


def test_community_rental_seed_integrity():
    rows = load_seed_community_rentals()
    assert len(rows) == 4
    assert all(r.community_name == "中海天谷时代" for r in rows)
    assert all(r.deal_date == date(2026, 12, 31) and r.ym == "2026-12" for r in rows)
    assert all(r.area_sqm > 0 and r.deal_rent_yuan > 0 for r in rows)
    assert all(r.list_rent_yuan is None or r.list_rent_yuan >= r.deal_rent_yuan for r in rows)

    unique_keys = {
        (r.source, r.community_name, r.deal_date, r.listing_id, r.area_sqm, r.deal_rent_yuan, r.floor_info)
        for r in rows
    }
    assert len(unique_keys) == len(rows)


def test_validate_official_url_blocks_ssrf_and_userinfo():
    assert validate_official_url("https://www.stats.gov.cn/a.html", ("www.stats.gov.cn",))
    with pytest.raises(ValueError):
        validate_official_url("http://sxggzyjy.xa.gov.cn@evil.example/a", ("sxggzyjy.xa.gov.cn",))
    with pytest.raises(ValueError):
        validate_official_url("file:///etc/passwd", ("www.stats.gov.cn",))
    with pytest.raises(ValueError):
        validate_official_url("https://169.254.169.254/latest", ("www.stats.gov.cn",))


def test_parsers_survive_malformed_html_and_huge_rowspan():
    malformed = "<table><tr><td>a</tr><td>b</td></table>"
    assert parse_announcement_html(malformed, "2026-01-01") == []
    assert parse_result_html(malformed, "2026-01-01", "https://sxggzyjy.xa.gov.cn/x.html") == []
    huge_span = '<table><tr><td rowspan="999999" colspan="999999">x</td></tr></table>'
    assert parse_announcement_html(huge_span, "2026-01-01") == []


def test_run_sync_writes_summary_json_on_partial_failure(tmp_path, monkeypatch):
    import json
    from unittest.mock import MagicMock

    from scheduled_tasks.jobs import sync_xian_real_estate as job

    summary_file = tmp_path / "sync_xian_real_estate_summary.json"
    monkeypatch.setattr(job, "SUMMARY_PATH", summary_file)
    conn = MagicMock()
    cm = MagicMock()
    cm.__enter__.return_value = conn
    cm.__exit__.return_value = False
    monkeypatch.setattr(job.db, "connect", lambda _url: cm)
    monkeypatch.setattr(job.db, "create_sync_run", lambda *_a, **_k: 99)
    monkeypatch.setattr(job.db, "finish_sync_run", lambda *_a, **_k: None)
    monkeypatch.setattr(job, "fetch_nbs_70city_history", lambda **_k: [])
    monkeypatch.setattr(job, "upsert_nbs_70city", lambda *_a: 3)
    monkeypatch.setattr(
        job, "fetch_xian_zjj_history", lambda **_k: (_ for _ in ()).throw(RuntimeError("zjj down"))
    )
    monkeypatch.setattr(job, "fetch_lpr_history", lambda **_k: [])
    monkeypatch.setattr(job, "upsert_lpr_monthly", lambda *_a: 2)
    monkeypatch.setattr(job, "fetch_xian_land_deals", lambda **_k: [])
    monkeypatch.setattr(job, "upsert_xian_land_deals", lambda *_a: 1)

    rc = job.run_sync(database_url="postgresql://x", mode="incremental", session_date="2026-12-27")
    assert rc == 1
    data = json.loads(summary_file.read_text(encoding="utf-8"))
    assert data["status"] == "partial"
    assert data["run_id"] == 99
    assert data["success_sources"] == ["nbs_70city", "lpr", "xian_land"]
    assert data["failure_sources"] == ["xian_zjj"]

