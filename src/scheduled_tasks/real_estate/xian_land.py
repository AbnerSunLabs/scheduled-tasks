"""西安市公共资源交易中心住宅及商住用地成交数据抓取与关联解析。"""

from __future__ import annotations

import json
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date
from html.parser import HTMLParser

from scheduled_tasks.real_estate.http_utils import fetch_text

SEARCH_API_URL = "https://www.sxggzyjy.cn/inteligentsearch_new/rest/esinteligentsearch/getFullTextDataNew"
XA_PORTAL_BASE = "http://sxggzyjy.xa.gov.cn"
CAT_ANNOUNCEMENT = "001001002001"
CAT_RESULT = "001001002002"


@dataclass(frozen=True)
class XianLandDealRow:
    """西安市已成交住宅及商住用地明细记录。"""

    deal_date: date
    ym: str
    parcel_code: str
    district: str
    location: str
    land_use: str
    area_mu: float
    max_gfa_sqm: float | None
    deal_price_wan: float
    floor_price_yuan: int | None
    buyer: str
    source_url: str


class _SpanTableParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.tables: list[list[list[tuple[str, int, int]]]] = []
        self._depth = 0
        self._cur_tbl: list[list[tuple[str, int, int]]] | None = None
        self._cur_row: list[tuple[str, int, int]] | None = None
        self._cur_cell: list[str] | None = None
        self._attrs: dict[str, str | None] = {}

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "table":
            self._depth += 1
            if self._depth == 1:
                self._cur_tbl = []
        elif tag == "tr" and self._depth == 1:
            self._cur_row = []
        elif tag in ("td", "th") and self._depth == 1 and self._cur_row is not None:
            self._cur_cell = []
            self._attrs = dict(attrs)

    def handle_data(self, data: str) -> None:
        if self._cur_cell is not None:
            self._cur_cell.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag in ("td", "th") and self._cur_cell is not None:
            text = re.sub(r"\s+", " ", "".join(self._cur_cell)).strip()
            rs = int(re.sub(r"\D", "", str(self._attrs.get("rowspan") or "1")) or "1")
            cs = int(re.sub(r"\D", "", str(self._attrs.get("colspan") or "1")) or "1")
            assert self._cur_row is not None
            self._cur_row.append((text, rs, cs))
            self._cur_cell = None
        elif tag == "tr" and self._depth == 1 and self._cur_row is not None:
            if self._cur_row:
                assert self._cur_tbl is not None
                self._cur_tbl.append(self._cur_row)
            self._cur_row = None
        elif tag == "table":
            if self._depth == 1 and self._cur_tbl:
                self.tables.append(self._cur_tbl)
                self._cur_tbl = None
            self._depth = max(0, self._depth - 1)


def _expand_table(raw_rows: list[list[tuple[str, int, int]]]) -> list[list[str]]:
    grid: list[list[str]] = []
    spans: dict[tuple[int, int], str] = {}
    for r_idx, row in enumerate(raw_rows):
        out_row: list[str] = []
        c_idx = 0
        for text, rs, cs in row:
            while (r_idx, c_idx) in spans:
                out_row.append(spans.pop((r_idx, c_idx)))
                c_idx += 1
            for dr in range(rs):
                for dc in range(cs):
                    if dr == 0:
                        out_row.append(text)
                    else:
                        spans[(r_idx + dr, c_idx + dc)] = text
            c_idx += cs
        while (r_idx, c_idx) in spans:
            out_row.append(spans.pop((r_idx, c_idx)))
            c_idx += 1
        grid.append(out_row)
    return grid


def extract_parcel_codes(raw: str) -> list[str]:
    """标准化并提取宗地地籍编号列表。"""
    norm = re.sub(r"\s+", "", raw).upper().replace("—", "-").replace("－", "-").replace("–", "-")
    codes = re.findall(r"[A-Z]{1,4}\d{1,3}-\d{1,3}-\d{1,4}(?:-\d+)?", norm)
    if not codes and re.match(r"^[A-Z0-9-]{4,}$", norm):
        codes = [norm]
    return codes


def classify_district(code: str, location: str) -> str:
    """按宗地编号前缀与位置文本归类西安市行政区/开发区。"""
    rules = [
        ("GX", "高新", "高新区"),
        ("QJ", "曲江", "曲江新区"),
        ("YT", "雁塔", "雁塔区"),
        ("CA", "长安", "长安区"),
        ("WY", "未央", "未央区"),
        ("GW", "港务", "浐灞国际港"),
        ("CB", "浐灞", "浐灞国际港"),
        ("BQ", "灞桥", "灞桥区"),
        ("LH", "莲湖", "莲湖区"),
        ("XC", "新城", "新城区"),
        ("BL", "碑林", "碑林区"),
        ("HT", "航天", "航天基地"),
        ("JK", "经开", "经开区"),
        ("YL", "阎良", "阎良区"),
    ]
    for prefix, kw, label in rules:
        if code.startswith(prefix) or kw in location:
            return label
    return "其他"


def _query_search_index(category: str, *, start_date: str, end_date: str) -> list[dict]:
    records: list[dict] = []
    pn = 0
    while True:
        payload = {
            "esdsid": "1",
            "token": "",
            "pn": pn,
            "rn": 50,
            "sdt": f"{start_date} 00:00:00",
            "edt": f"{end_date} 23:59:59",
            "wd": "西土出告字",
            "inc_wd": "",
            "exc_wd": "",
            "fields": "title",
            "cnum": "004",
            "sort": '{"webdate":"0"}',
            "ssort": "title",
            "cl": 1000,
            "cutIngore": "title;linkurl",
            "terminal": "",
            "condition": [
                {
                    "fieldName": "categorynum",
                    "equal": category,
                    "notEqual": None,
                    "equalList": None,
                    "notEqualList": None,
                    "isLike": True,
                    "likeType": 2,
                }
            ],
            "time": [],
            "highlights": "title",
            "statistics": None,
            "unionCondition": None,
            "accuracy": "",
            "noParticiple": "1",
            "searchRange": [],
            "isBusiness": "1",
        }
        raw = fetch_text(
            SEARCH_API_URL,
            method="POST",
            headers={"Content-Type": "application/json"},
            body=json.dumps(payload),
            timeout=15,
            insecure=True,
        )
        res = json.loads(raw)
        if "content" in res and isinstance(res["content"], str):
            res = json.loads(res["content"])
        result = res.get("result") or {}
        batch = result.get("records") or []
        if not batch:
            break
        records.extend(batch)
        pn += len(batch)
        if pn >= (result.get("totalcount") or 0) or len(batch) < 50:
            break

    seen: set[str] = set()
    uniq: list[dict] = []
    for rec in records:
        u = rec.get("linkurl") or ""
        t = re.sub(r"<[^>]+>", "", rec.get("title") or "")
        if u and u not in seen and "西土出告字" in t and "西安市" in t:
            seen.add(u)
            uniq.append(rec)
    return uniq


def parse_announcement_html(html: str, ann_date: str) -> list[dict]:
    """解析单篇西安市土地出让公告表格，提取各宗地规划指标。"""
    tp = _SpanTableParser()
    tp.feed(html)
    parcels: list[dict] = []
    for tbl in tp.tables:
        grid = _expand_table(tbl)
        if len(grid) < 2:
            continue
        h_idx = next(
            (
                i
                for i, row in enumerate(grid[:4])
                if ("地籍" in "".join(row) or "宗地编号" in "".join(row))
                and ("用途" in "".join(row) or "出让面积" in "".join(row))
            ),
            None,
        )
        if h_idx is None:
            continue
        headers = list(grid[h_idx])
        data_start = h_idx + 1
        if data_start < len(grid) and any("建筑面积" in c or "容积率" in c for c in grid[data_start]):
            for j, cell in enumerate(grid[data_start]):
                if j < len(headers) and cell and cell != headers[j]:
                    headers[j] = headers[j] + "|" + cell
            data_start += 1

        def _col(*keys: str) -> int:
            for idx, h in enumerate(headers):
                if any(k in h.replace(" ", "") for k in keys):
                    return idx
            return -1

        c_code, c_loc, c_area, c_use = (
            _col("地籍编号", "宗地编号", "地籍"),
            _col("宗地位置", "位置", "坐落"),
            _col("出让面积", "净用地面积", "面积"),
            _col("用途"),
        )
        c_gfa, c_far = _col("地上建筑面积", "建筑面积"), _col("容积率")
        if c_code < 0 or c_use < 0:
            continue
        for row in grid[data_start:]:
            if len(row) <= max(c_code, c_use):
                continue
            codes = extract_parcel_codes(row[c_code])
            if not codes:
                continue
            area_txt = row[c_area] if 0 <= c_area < len(row) else ""
            m_sqm = re.search(r"([\d,.]+)\s*(?:平方米|㎡)", area_txt)
            m_mu = re.search(r"([\d,.]+)\s*亩", area_txt)
            sqm = float(m_sqm.group(1).replace(",", "")) if m_sqm else None
            mu = float(m_mu.group(1).replace(",", "")) if m_mu else (round(sqm / 666.667, 3) if sqm else None)
            if sqm is None and mu is not None:
                sqm = round(mu * 666.667, 2)

            gfa_txt = row[c_gfa] if 0 <= c_gfa < len(row) else ""
            gfa_nums = [float(x.replace(",", "")) for x in re.findall(r"[\d,]+(?:\.\d+)?", gfa_txt) if float(x.replace(",", "")) > 500]
            gfa = max(gfa_nums) if gfa_nums else None
            far_txt = row[c_far] if 0 <= c_far < len(row) else ""
            far_nums = [float(x) for x in re.findall(r"\d+(?:\.\d+)?", far_txt) if 0.5 <= float(x) <= 10.0]
            far = max(far_nums) if far_nums else None
            if gfa is None and sqm and far:
                gfa = round(sqm * far, 1)

            for code in codes:
                parcels.append(
                    {
                        "code": code,
                        "use": row[c_use].strip(),
                        "loc": row[c_loc].strip() if 0 <= c_loc < len(row) else "",
                        "mu": mu,
                        "gfa": gfa,
                        "ann_date": ann_date,
                    }
                )
    return parcels


def parse_result_html(html: str, deal_date: str, source_url: str) -> list[dict]:
    """解析单篇西安市土地成交结果公告表格。"""
    tp = _SpanTableParser()
    tp.feed(html)
    deals: list[dict] = []
    for tbl in tp.tables:
        grid = _expand_table(tbl)
        if len(grid) < 2:
            continue
        h_idx = next(
            (
                i
                for i, row in enumerate(grid[:3])
                if ("地籍" in "".join(row) or "宗地编号" in "".join(row))
                and ("成交" in "".join(row) or "竞得" in "".join(row))
            ),
            None,
        )
        if h_idx is None:
            continue
        headers = grid[h_idx]

        def _col(*keys: str) -> int:
            for idx, h in enumerate(headers):
                if any(k in h.replace(" ", "") for k in keys):
                    return idx
            return -1

        c_code, c_buyer, c_price = _col("地籍编号", "宗地编号", "地籍"), _col("竞得人", "受让人"), _col("成交价", "成交金额")
        if c_code < 0 or c_price < 0:
            continue
        for row in grid[h_idx + 1 :]:
            if len(row) <= max(c_code, c_price):
                continue
            codes = extract_parcel_codes(row[c_code])
            nums = [float(x.replace(",", "")) for x in re.findall(r"[\d,]+(?:\.\d+)?", row[c_price])]
            if not codes or not nums or nums[0] <= 0:
                continue
            deals.append(
                {
                    "codes": codes,
                    "buyer": row[c_buyer].strip() if 0 <= c_buyer < len(row) else "",
                    "price": round(nums[0], 1),
                    "date": deal_date,
                    "url": source_url,
                }
            )
    return deals


def fetch_xian_land_deals(*, start_date: str = "2020-01-01", end_date: str | None = None) -> list[XianLandDealRow]:
    """抓取西安市公共资源交易中心住宅及商住用地成交明细（公告与结果按宗地编号关联）。"""
    last_date = end_date or date.today().isoformat()
    ann_idx = _query_search_index(CAT_ANNOUNCEMENT, start_date=start_date, end_date=last_date)
    res_idx = _query_search_index(CAT_RESULT, start_date=start_date, end_date=last_date)

    def _load_ann(rec: dict) -> list[dict]:
        url = XA_PORTAL_BASE + rec["linkurl"]
        try:
            return parse_announcement_html(fetch_text(url, timeout=12, insecure=True), rec["webdate"][:10])
        except Exception:
            return []

    def _load_res(rec: dict) -> list[dict]:
        url = XA_PORTAL_BASE + rec["linkurl"]
        try:
            return parse_result_html(fetch_text(url, timeout=12, insecure=True), rec["webdate"][:10], url)
        except Exception:
            return []

    with ThreadPoolExecutor(max_workers=10) as ex:
        ann_nested = list(ex.map(_load_ann, ann_idx))
        res_nested = list(ex.map(_load_res, res_idx))

    ann_map: dict[str, dict] = {}
    for batch in ann_nested:
        for p in batch:
            if p["code"] not in ann_map or p["ann_date"] > ann_map[p["code"]]["ann_date"]:
                ann_map[p["code"]] = p

    rows: dict[tuple[date, str], XianLandDealRow] = {}
    for batch in res_nested:
        for d in batch:
            sub = [ann_map[c] for c in d["codes"] if c in ann_map]
            if not sub or not any("住宅" in p["use"] or "居住" in p["use"] for p in sub):
                continue
            total_mu = round(sum(p["mu"] or 0.0 for p in sub), 2)
            if total_mu <= 0:
                continue
            total_gfa: float | None = round(sum(p["gfa"] or 0.0 for p in sub), 1) or None
            # 合理性检查：剔除建面与用地面积比值（隐含容积率）超出 0.8~6.5 的异常解析项
            sqm = total_mu * 666.667
            if total_gfa is not None and not (0.8 <= total_gfa / sqm <= 6.5):
                total_gfa = None
            floor_price = round(d["price"] * 10000 / total_gfa) if total_gfa else None
            deal_dt = date.fromisoformat(d["date"])
            parcel_code = "、".join(d["codes"])
            rows[(deal_dt, parcel_code)] = XianLandDealRow(
                deal_date=deal_dt,
                ym=d["date"][:7],
                parcel_code=parcel_code,
                district=classify_district(d["codes"][0], sub[0]["loc"]),
                location=sub[0]["loc"],
                land_use=sub[0]["use"],
                area_mu=total_mu,
                max_gfa_sqm=total_gfa,
                deal_price_wan=d["price"],
                floor_price_yuan=floor_price,
                buyer=d["buyer"],
                source_url=d["url"],
            )
    return sorted(rows.values(), key=lambda r: (r.deal_date, r.parcel_code), reverse=True)
