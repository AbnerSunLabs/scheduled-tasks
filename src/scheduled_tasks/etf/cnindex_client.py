"""国证指数官网 — 前十大权重（主写 ``index_top_holdings``）。

接口（非公开 SLA，可能改版）：
``GET https://www.cnindex.com.cn/sample-detail/detail?indexcode=399006&pageNum=1&rows=20&isFirstCall=1``
要带 ``X-Requested-With: XMLHttpRequest``。传 ``dateStr`` 月份参数不生效，只能拿到最新一期。

响应 ``data.rows`` 固定是最新一个数据日的 20 行：前 10 行的 ``weight`` 是数字字符串，之后是 ``--``。
每行有 ``dateStr``（数据日）、``seccode``、``secname``、``trade``（国证行业）。
"""

from __future__ import annotations

import json
import ssl
import urllib.parse
import urllib.request
from collections.abc import Callable
from typing import Any

import certifi

PRICE_SOURCE = "cnindex"
DEFAULT_BASE = "https://www.cnindex.com.cn"
# 这个接口用浏览器样的请求头才稳定返回；直连经常超时，超时时间放宽
USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0 Safari/537.36"
)
REFERER = "https://www.cnindex.com.cn/module/index-detail.html"
DETAIL_PATH = "/sample-detail/detail"
HOLDING_COUNT = 10
REQUEST_TIMEOUT_SEC = 30.0


def to_cnindex_code(index_code: str) -> str:
    """``399006.SZ`` / ``399006`` → ``399006``。"""
    raw = index_code.strip().upper()
    if "." in raw:
        raw = raw.split(".", 1)[0]
    if len(raw) != 6 or not raw.isdigit():
        raise ValueError(f"invalid index_code for cnindex: {index_code}")
    return raw


def _ssl_context() -> ssl.SSLContext:
    return ssl.create_default_context(cafile=certifi.where())


def _http_get_json(url: str, *, timeout: float = REQUEST_TIMEOUT_SEC) -> dict[str, Any]:
    req = urllib.request.Request(
        url,
        headers={
            "Accept": "application/json, text/plain, text/javascript, */*",
            "User-Agent": USER_AGENT,
            "Referer": REFERER,
            "X-Requested-With": "XMLHttpRequest",
        },
        method="GET",
    )
    with urllib.request.urlopen(req, timeout=timeout, context=_ssl_context()) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _weight(value: Any) -> float | None:
    # 第 11 名以后官网给的是 "--"，不算一条权重
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def parse_cnindex_detail(payload: dict[str, Any], index_code: str) -> dict[str, Any] | None:
    """从成分明细的回包里取出 ``{"as_of_date", "rows"}``。

    ``rows`` 每项是 ``holding_rank``（按官网给出的顺序，从 1 起）、``security_code``、
    ``security_name``、``weight_pct``（公布的权重，两位小数）、``precise_weight``（国证不给，恒为空）、
    ``industry_name``。
    一条权重都没有时返回 ``None``（官网没有这只指数的数据）。
    """
    data = payload.get("data")
    items = data.get("rows") if isinstance(data, dict) else None
    if not isinstance(items, list):
        return None

    dated: list[tuple[str, dict[str, Any]]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        weight = _weight(item.get("weight"))
        security_code = str(item.get("seccode") or "").strip()
        security_name = str(item.get("secname") or "").strip()
        if weight is None or not security_code or not security_name:
            continue
        dated.append(
            (
                str(item.get("dateStr") or "").strip()[:10],
                {
                    "security_code": security_code,
                    "security_name": security_name,
                    "weight_pct": weight,
                    "precise_weight": None,
                    "industry_name": str(item.get("trade") or "").strip(),
                },
            )
        )
    if not dated:
        return None
    # 只认最新一个数据日，名次按官网给出的顺序
    as_of_date = max(day for day, _ in dated)
    latest = [row for day, row in dated if day == as_of_date]
    rows = [{"holding_rank": rank, **row} for rank, row in enumerate(latest, start=1)]
    return {
        "index_code": index_code.strip().upper(),
        "as_of_date": as_of_date,
        "rows": rows[:HOLDING_COUNT],
    }


def fetch_index_top10(
    index_code: str,
    *,
    http_get_json: Callable[[str], dict[str, Any]] | None = None,
    base_url: str = DEFAULT_BASE,
) -> dict[str, Any] | None:
    """拉取一只国证指数的前十大权重（官网只给最新一期）。

    ``index_code`` 用带后缀的写法，如 ``399006.SZ``。
    """
    code = to_cnindex_code(index_code)
    query = urllib.parse.urlencode({"pageNum": "1", "rows": "20", "isFirstCall": "1"})
    getter = http_get_json or _http_get_json
    payload = getter(f"{base_url.rstrip('/')}{DETAIL_PATH}?indexcode={code}&{query}")
    if not isinstance(payload, dict):
        raise RuntimeError("cnindex sample-detail returned a non-object response")
    return parse_cnindex_detail(payload, index_code)
