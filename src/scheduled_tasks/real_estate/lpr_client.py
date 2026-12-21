"""中国货币网 LPR（贷款市场报价利率）历史数据抓取。"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date

from scheduled_tasks.real_estate.http_utils import fetch_text

LPR_API_URL = "https://www.chinamoney.com.cn/ags/ms/cm-u-bk-currency/LprHis"
LPR_SOURCE_URL = "https://www.chinamoney.com.cn/chinese/bklpr/"
LPR_ALLOWED_HOSTS = ("www.chinamoney.com.cn",)


@dataclass(frozen=True)
class LprMonthlyRow:
    """单月 LPR 报价记录。"""

    ym: str
    published_date: date
    lpr_1y: float
    lpr_5y: float
    source_url: str = LPR_SOURCE_URL


def parse_lpr_records(payload: dict) -> list[LprMonthlyRow]:
    """解析中国货币网 LprHis 接口返回的 records 列表。"""
    rows: list[LprMonthlyRow] = []
    for item in payload.get("records") or []:
        date_str = str(item.get("showDateCN") or "").strip()
        raw_1y = item.get("1Y")
        raw_5y = item.get("5Y")
        if not date_str or raw_1y in (None, "") or raw_5y in (None, ""):
            continue
        try:
            pub_date = date.fromisoformat(date_str[:10])
            lpr_1y = float(raw_1y)
            lpr_5y = float(raw_5y)
        except (TypeError, ValueError):
            continue
        if not (0 < lpr_1y < 20 and 0 < lpr_5y < 20):
            continue
        rows.append(
            LprMonthlyRow(
                ym=date_str[:7],
                published_date=pub_date,
                lpr_1y=round(lpr_1y, 2),
                lpr_5y=round(lpr_5y, 2),
            )
        )
    return rows


def fetch_lpr_history(*, start_year: int = 2019, end_year: int | None = None) -> list[LprMonthlyRow]:
    """按年分片拉取中国货币网 LPR 历史数据（接口单次最多跨 1 年）。"""
    last_year = end_year or date.today().year
    by_ym: dict[str, LprMonthlyRow] = {}
    for year in range(start_year, last_year + 1):
        url = f"{LPR_API_URL}?lang=CN&strStartDate={year}-01-01&strEndDate={year}-12-31"
        raw = fetch_text(
            url,
            allowed_hosts=LPR_ALLOWED_HOSTS,
            headers={"Referer": LPR_SOURCE_URL},
        )
        if not raw.strip():
            raise RuntimeError(f"empty LPR response for year {year}")
        payload = json.loads(raw)
        for row in parse_lpr_records(payload):
            existing = by_ym.get(row.ym)
            if existing is None or row.published_date >= existing.published_date:
                by_ym[row.ym] = row
    if not by_ym:
        raise RuntimeError("no valid LPR records fetched")
    return sorted(by_ym.values(), key=lambda r: r.ym)
