"""西安市住建局月度二手房网签数据抓取与解析。"""

from __future__ import annotations

import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date

from scheduled_tasks.real_estate.http_utils import fetch_text

ZJJ_BASE = "https://zjj.xa.gov.cn"
ZJJ_ALLOWED_HOSTS = ("zjj.xa.gov.cn",)
ZJJ_LIST_URL_TEMPLATE = "https://zjj.xa.gov.cn/zw/zfxxgkml/zwxx/gsgg/fcscjy/{page}.html"


@dataclass(frozen=True)
class XianZjjMonthlyRow:
    """西安市住建局月度存量房 / 二手住宅网签记录。"""

    ym: str
    total_area_wan_sqm: float | None
    res_units: int
    res_area_wan_sqm: float
    published_date: date | None
    source_url: str


def _clean_text(html: str) -> str:
    text = re.sub(r"<script[\s\S]*?</script>|<style[\s\S]*?</style>", " ", html, flags=re.I)
    text = re.sub(r"<[^>]+>", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def parse_zjj_monthly_html(html: str, source_url: str) -> XianZjjMonthlyRow | None:
    """从单篇西安住建局二手房网签月报 HTML 中严格提取住宅套数与面积。"""
    text = _clean_text(html)
    m_ym = re.search(r"(20\d{2})\s*年\s*(\d{1,2})\s*月(?:份)?(?:全市)?(?:二手房|存量房)", text)
    if not m_ym:
        return None
    ym = f"{int(m_ym.group(1)):04d}-{int(m_ym.group(2)):02d}"

    # 全部存量房面积（含非住宅）
    m_total = re.search(
        r"(?:全市)?存量房(?:（二手房）)?网签备案面积\s*(\d+(?:\.\d+)?)\s*万(?:平方米|㎡)",
        text,
    )
    total_area = float(m_total.group(1)) if m_total else None

    # 限制在存量房/二手房段落之后匹配，避免误把前文「新建商品住宅」当作二手住宅
    search_scope = text[m_total.start() :] if m_total else text
    m_res = re.search(
        r"(?:其中[，,]?)?(?:二手)?住宅网签备案\s*(\d[\d,]*)\s*套[，,、]?\s*(?:面积\s*)?(\d+(?:\.\d+)?)\s*万(?:平方米|㎡)",
        search_scope,
    )
    if not m_res:
        m_res_alt = re.search(
            r"(?:其中[，,]?)?(?:二手)?住宅网签备案面积\s*(\d+(?:\.\d+)?)\s*万(?:平方米|㎡)[，,、\s（(]*(?:共\s*)?(\d[\d,]*)\s*套",
            search_scope,
        )
        if not m_res_alt:
            return None
        res_area = float(m_res_alt.group(1))
        res_units = int(m_res_alt.group(2).replace(",", ""))
    else:
        res_units = int(m_res.group(1).replace(",", ""))
        res_area = float(m_res.group(2))

    if res_units <= 0 or res_area <= 0:
        return None
    if total_area is not None and res_area > total_area:
        return None
    # 合理性校验：住宅套均面积应在 40~250㎡ 之间，防止误匹配非住宅面积
    avg_sqm = res_area * 10000 / res_units
    if not (40 <= avg_sqm <= 250):
        return None

    m_pub = re.search(r"(?:发布时间|发布日期|时间)\s*[:：]\s*(20\d{2}-\d{2}-\d{2})", text)
    pub_date: date | None = None
    if m_pub:
        try:
            pub_date = date.fromisoformat(m_pub.group(1))
        except ValueError:
            pub_date = None

    return XianZjjMonthlyRow(
        ym=ym,
        total_area_wan_sqm=round(total_area, 2) if total_area is not None else None,
        res_units=res_units,
        res_area_wan_sqm=round(res_area, 2),
        published_date=pub_date,
        source_url=source_url,
    )


def fetch_xian_zjj_history(*, max_pages: int = 8) -> list[XianZjjMonthlyRow]:
    """遍历西安住建局房产市场交易月报栏目并解析全部二手房网签月报。"""
    urls: dict[str, str] = {}
    for page in range(1, max_pages + 1):
        try:
            html = fetch_text(
                ZJJ_LIST_URL_TEMPLATE.format(page=page),
                allowed_hosts=ZJJ_ALLOWED_HOSTS,
            )
        except Exception:
            if page == 1:
                raise
            break
        found = re.findall(
            r'<a[^>]+href="(/zw/zfxxgkml/zwxx/gsgg/fcscjy/[a-zA-Z0-9]+\.html)"[^>]*title="([^"]+)"',
            html,
        )
        if not found:
            break
        added = 0
        for href, title in found:
            if "二手房" in title or "存量房" in title:
                full_url = ZJJ_BASE + href
                if full_url not in urls:
                    urls[full_url] = title
                    added += 1
        if added == 0 and page >= 2:
            break

    def _load(url: str) -> XianZjjMonthlyRow | None:
        try:
            return parse_zjj_monthly_html(fetch_text(url, allowed_hosts=ZJJ_ALLOWED_HOSTS), url)
        except Exception:
            return None

    with ThreadPoolExecutor(max_workers=6) as ex:
        parsed = [r for r in ex.map(_load, urls.keys()) if r is not None]

    by_ym: dict[str, XianZjjMonthlyRow] = {}
    for row in parsed:
        existing = by_ym.get(row.ym)
        if existing is None or (row.published_date or date.min) >= (existing.published_date or date.min):
            by_ym[row.ym] = row
    if not by_ym:
        raise RuntimeError("no valid Xi'an ZJJ monthly records fetched")
    return sorted(by_ym.values(), key=lambda r: r.ym)
