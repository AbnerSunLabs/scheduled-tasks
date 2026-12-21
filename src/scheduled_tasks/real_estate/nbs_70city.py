"""国家统计局 70 个大中城市二手住宅销售价格指数抓取与解析。"""

from __future__ import annotations

import json
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date
from html.parser import HTMLParser
from urllib.parse import urljoin

from scheduled_tasks.real_estate.http_utils import fetch_text, validate_official_url

NBS_ZXFB_BASE = "https://www.stats.gov.cn/sj/zxfb/"
NBS_ALLOWED_HOSTS = ("www.stats.gov.cn",)
EASTMONEY_NBS_API = "https://datacenter-web.eastmoney.com/api/data/v1/get"
EASTMONEY_ALLOWED_HOSTS = ("datacenter-web.eastmoney.com",)
EASTMONEY_SOURCE_URL = "https://data.eastmoney.com/cjsj/newhouse.html"

# 国家统计局 70 个大中城市标准名单（用于识别有效数据行）
NBS_70_CITIES: frozenset[str] = frozenset(
    {
        "北京", "天津", "石家庄", "太原", "呼和浩特", "沈阳", "大连", "长春", "哈尔滨", "上海",
        "南京", "杭州", "宁波", "合肥", "福州", "厦门", "南昌", "济南", "青岛", "郑州",
        "武汉", "长沙", "广州", "深圳", "南宁", "海口", "重庆", "成都", "贵阳", "昆明",
        "西安", "兰州", "西宁", "银川", "乌鲁木齐", "唐山", "秦皇岛", "包头", "丹东", "锦州",
        "吉林", "牡丹江", "无锡", "徐州", "扬州", "温州", "金华", "蚌埠", "安庆", "泉州",
        "九江", "赣州", "烟台", "济宁", "洛阳", "平顶山", "宜昌", "襄阳", "岳阳", "常德",
        "韶关", "湛江", "惠州", "桂林", "北海", "三亚", "泸州", "南充", "遵义", "大理",
    }
)


@dataclass(frozen=True)
class Nbs70CityRow:
    """单月单城二手住宅价格指数（全部面积 + 90-144㎡）。"""

    ym: str
    city: str
    all_mom: float | None
    all_yoy: float | None
    mid_mom: float | None
    mid_yoy: float | None
    base_year: int
    published_date: date | None
    source_url: str


def infer_base_year(ym: str) -> int:
    """按统计局每 5 年换基规则返回当月对应的基期年份。"""
    year = int(ym[:4])
    if year >= 2026:
        return 2025
    if year >= 2021:
        return 2020
    if year >= 2016:
        return 2015
    return 2010


class _SimpleTableParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.tables: list[list[list[str]]] = []
        self._depth = 0
        self._cur_tbl: list[list[str]] | None = None
        self._cur_row: list[str] | None = None
        self._cur_cell: list[str] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "table":
            self._depth += 1
            if self._depth == 1:
                self._cur_tbl = []
        elif tag == "tr" and self._depth == 1:
            self._cur_row = []
        elif tag in ("td", "th") and self._depth == 1 and self._cur_row is not None:
            self._cur_cell = []

    def handle_data(self, data: str) -> None:
        if self._cur_cell is not None:
            self._cur_cell.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag in ("td", "th") and self._cur_cell is not None:
            text = re.sub(r"\s+", "", "".join(self._cur_cell))
            if self._cur_row is not None:
                self._cur_row.append(text)
            self._cur_cell = None
        elif tag == "tr" and self._depth == 1:
            self._cur_cell = None
            if self._cur_row is not None and any(self._cur_row) and self._cur_tbl is not None:
                self._cur_tbl.append(self._cur_row)
            self._cur_row = None
        elif tag == "table":
            if self._depth == 1:
                self._cur_cell = None
                self._cur_row = None
                if self._cur_tbl:
                    self.tables.append(self._cur_tbl)
                self._cur_tbl = None
            self._depth = max(0, self._depth - 1)


def _to_float(val: str) -> float | None:
    try:
        num = float(val)
    except ValueError:
        return None
    return num if 50.0 <= num <= 200.0 else None


def _norm_city(raw: str) -> str:
    return re.sub(r"[\s\u3000*]+", "", raw)


def parse_nbs_70city_html(html: str, source_url: str) -> list[Nbs70CityRow]:
    """解析单期国家统计局 70 城商品住宅销售价格变动情况 HTML（提取表2与表4二手住宅）。"""
    clean = re.sub(r"<script[\s\S]*?</script>|<style[\s\S]*?</style>", " ", html, flags=re.I)
    plain = re.sub(r"<[^>]+>", " ", clean)
    m_ym = re.search(r"(20\d{2})\s*年\s*(\d{1,2})\s*月(?:份)?70个大中城市", plain)
    if not m_ym:
        return []
    ym = f"{int(m_ym.group(1)):04d}-{int(m_ym.group(2)):02d}"
    base_year = infer_base_year(ym)

    m_pub = re.search(r"(?:发布时间|时间)\s*[:：]\s*(20\d{2}-\d{2}-\d{2})", plain)
    pub_date: date | None = None
    if m_pub:
        try:
            pub_date = date.fromisoformat(m_pub.group(1))
        except ValueError:
            pub_date = None
    else:
        m_url_dt = re.search(r"/t(\d{4})(\d{2})(\d{2})_", source_url)
        if m_url_dt:
            try:
                pub_date = date(int(m_url_dt.group(1)), int(m_url_dt.group(2)), int(m_url_dt.group(3)))
            except ValueError:
                pub_date = None

    tp = _SimpleTableParser()
    tp.feed(clean)

    # 识别包含 70 城数据的表格：标准布局中 4 张主表依次为
    # [0] 表1 新建商品住宅总指数, [1] 表2 二手住宅总指数,
    # [2] 表3 新建商品住宅分类指数, [3] 表4 二手住宅分类指数
    city_tables: list[list[list[str]]] = []
    for tbl in tp.tables:
        city_hits = sum(
            1
            for row in tbl
            for cell in row
            if _norm_city(cell) in NBS_70_CITIES
        )
        if city_hits >= 60:
            city_tables.append(tbl)

    if len(city_tables) < 2:
        return []

    all_map: dict[str, tuple[float | None, float | None]] = {}
    # 表2：每行通常为 [城市A, 环比, 同比, (定基/累计), 城市B, 环比, 同比, (定基/累计)]
    for row in city_tables[1]:
        i = 0
        while i < len(row):
            city = _norm_city(row[i])
            if city in NBS_70_CITIES and i + 2 < len(row):
                all_map[city] = (_to_float(row[i + 1]), _to_float(row[i + 2]))
                i += 3
            else:
                i += 1

    mid_map: dict[str, tuple[float | None, float | None]] = {}
    # 表4（90-144㎡）：每行通常为 [城市, 90以下环比, 90以下同比, 90-144环比, 90-144同比, 144以上环比, 144以上同比]
    if len(city_tables) >= 4:
        for row in city_tables[3]:
            i = 0
            while i < len(row):
                city = _norm_city(row[i])
                if city in NBS_70_CITIES and i + 4 < len(row):
                    mid_map[city] = (_to_float(row[i + 3]), _to_float(row[i + 4]))
                    i += 7
                else:
                    i += 1

    rows: list[Nbs70CityRow] = []
    for city in sorted(all_map):
        all_mom, all_yoy = all_map[city]
        mid_mom, mid_yoy = mid_map.get(city, (None, None))
        if all_mom is None and all_yoy is None:
            continue
        rows.append(
            Nbs70CityRow(
                ym=ym,
                city=city,
                all_mom=all_mom,
                all_yoy=all_yoy,
                mid_mom=mid_mom,
                mid_yoy=mid_yoy,
                base_year=base_year,
                published_date=pub_date,
                source_url=source_url,
            )
        )
    return rows


def fetch_nbs_70city_history(*, max_index_pages: int = 30) -> list[Nbs70CityRow]:
    """遍历国家统计局最新发布目录，拉取 70 城二手住宅历期月报。"""
    report_urls: list[str] = []
    seen: set[str] = set()
    for page in range(max_index_pages):
        page_url = NBS_ZXFB_BASE + ("index.html" if page == 0 else f"index_{page}.html")
        try:
            html = fetch_text(page_url, allowed_hosts=NBS_ALLOWED_HOSTS)
        except Exception:
            if page == 0:
                raise
            break
        if not html:
            break
        matches = re.findall(
            r'href="([^"]*t\d{8}_\d+\.html)"[^>]*>([^<]*70个大中城市商品住宅销售价格变动情况[^<]*)<',
            html,
        )
        for href, _ in matches:
            full = urljoin(page_url, href)
            try:
                validate_official_url(full, NBS_ALLOWED_HOSTS)
            except ValueError:
                continue
            if full not in seen:
                seen.add(full)
                report_urls.append(full)

    def _load(url: str) -> list[Nbs70CityRow]:
        try:
            return parse_nbs_70city_html(fetch_text(url, allowed_hosts=NBS_ALLOWED_HOSTS), url)
        except Exception:
            return []

    # 从旧到新写入，确保同月修订稿覆盖旧稿
    ordered_urls = list(reversed(report_urls))
    with ThreadPoolExecutor(max_workers=6) as ex:
        nested = list(ex.map(_load, ordered_urls))

    by_key: dict[tuple[str, str], Nbs70CityRow] = {}
    for batch in nested:
        for row in batch:
            by_key[(row.ym, row.city)] = row
    if not by_key:
        raise RuntimeError("no valid NBS 70-city records fetched")
    return sorted(by_key.values(), key=lambda r: (r.ym, r.city))


def fetch_nbs_70city_archive_eastmoney(*, end_ym: str = "2021-11") -> list[Nbs70CityRow]:
    """从东方财富宏观数据中心（转引国家统计局 70 城月报）补齐 2011-01 至 end_ym 的历史二手总指数。"""
    by_key: dict[tuple[str, str], Nbs70CityRow] = {}
    page = 1
    max_pages = 30
    while page <= max_pages:
        url = (
            f"{EASTMONEY_NBS_API}"
            "?reportName=RPT_ECONOMY_HOUSE_PRICE"
            "&columns=REPORT_DATE,CITY,SECOND_HOUSE_SAME,SECOND_HOUSE_SEQUENTIAL"
            f"&filter=(REPORT_DATE%3C=%27{end_ym}-01%27)"
            f"&pageNumber={page}&pageSize=500&sortColumns=REPORT_DATE,CITY&sortTypes=1,1"
        )
        raw = fetch_text(url, allowed_hosts=EASTMONEY_ALLOWED_HOSTS, timeout=15)
        payload = json.loads(raw)
        result = payload.get("result") or {}
        batch = result.get("data") or []
        if not batch:
            break
        for item in batch:
            dt_str = str(item.get("REPORT_DATE") or "")
            city = _norm_city(str(item.get("CITY") or ""))
            if len(dt_str) < 7 or city not in NBS_70_CITIES:
                continue
            ym = dt_str[:7]
            if ym > end_ym:
                continue
            all_yoy = _to_float(str(item.get("SECOND_HOUSE_SAME") or ""))
            all_mom = _to_float(str(item.get("SECOND_HOUSE_SEQUENTIAL") or ""))
            if all_yoy is None and all_mom is None:
                continue
            by_key[(ym, city)] = Nbs70CityRow(
                ym=ym,
                city=city,
                all_mom=all_mom,
                all_yoy=all_yoy,
                mid_mom=None,
                mid_yoy=None,
                base_year=infer_base_year(ym),
                published_date=None,
                source_url=EASTMONEY_SOURCE_URL,
            )
        total_pages = int(result.get("pages") or 0)
        if page >= total_pages:
            break
        page += 1
    if not by_key:
        raise RuntimeError("no historical NBS 70-city archive rows fetched")
    return sorted(by_key.values(), key=lambda r: (r.ym, r.city))
