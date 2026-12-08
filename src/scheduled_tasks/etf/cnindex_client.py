"""国证指数官网 — 前十大权重（主写 ``index_top_holdings``）。

接口（非公开 SLA，可能改版）：
``GET https://www.cnindex.com.cn/sample-detail/detail?indexcode=399606&pageNum=1&rows=20&isFirstCall=1``
要带 ``X-Requested-With: XMLHttpRequest``。传 ``dateStr`` 月份参数不生效，只能拿到最新一期。

响应 ``data.rows`` 固定是最新一个数据日的 20 行：前 10 行的 ``weight`` 是数字字符串，之后是 ``--``。
每行有 ``dateStr``（数据日）、``seccode``、``secname``、``trade``（国证行业）。
回包不回显指数：每行的 ``indexcode``、``indexname`` 都是 ``null``（原样录下的回包见
``tests/fixtures/cnindex_sample_detail_399606.json``），所以是哪只指数以请求地址为准。
回包和上面说的不一样时报错，不悄悄跳过：跳过一行再顺位往前顶，写进库的名次就是错的。
不一样的情形有：日期不是 ISO 写法、有权重却没有代码或简称、权重是别的写法、
带的指数代码不是请求的那只。
"""

from __future__ import annotations

import json
import ssl
import urllib.parse
import urllib.request
from collections.abc import Callable
from datetime import date, datetime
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


def _weight(value: Any, position: int) -> float | None:
    """占位的 ``--``、空值不算权重；布尔值和别的写不成数字的值说明回包变了，报错。"""
    if isinstance(value, bool):
        raise ValueError(f"cnindex row {position}: bad weight {value!r}")
    if isinstance(value, str):
        value = value.strip()
    if value == "--" or value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError) as error:
        raise ValueError(f"cnindex row {position}: bad weight {value!r}") from error


def _date(value: Any, position: int) -> str:
    """数据日认 ISO 的写法，统一成 ``YYYY-MM-DD``。

    纯日期、紧凑的 ``YYYYMMDD``，以及带时间的 ``YYYY-MM-DD HH:MM:SS`` / ``...T...`` 都收，
    只留下日期。别的写法报错，不让它带着别的样子进库。
    """
    text = str(value or "").strip()
    parsed = _parse_iso_date(text)
    if parsed is None:
        raise ValueError(f"cnindex row {position}: bad dateStr {text!r}")
    return parsed.isoformat()


def _parse_iso_date(text: str) -> date | None:
    """能解析成日期就返回，否则 ``None``。带时间的只取日期部分。"""
    try:
        return date.fromisoformat(text)
    except ValueError:
        pass
    try:
        return datetime.fromisoformat(text).date()
    except ValueError:
        return None


def _status(payload: Any) -> str:
    """回包里的状态码和消息，报错时带上；不把整个回包写进错误信息。"""
    if not isinstance(payload, dict):
        return f"non-object response {type(payload).__name__}"
    return f"code={payload.get('code')!r} msg={str(payload.get('msg'))[:80]!r}"


def _cnindex_identity(item: dict[str, Any], position: int, expected: str) -> None:
    """回包带了指数代码，就必须是请求的那一只，是别的指数就报错。

    官网的成分明细不回显指数，真实回包里这一栏是 ``null``，所以为空时不拦：请求地址写的是哪只，
    就当是哪只。哪天官网开始回显指数代码，这道核对立刻生效。
    """
    raw = item.get("indexcode")
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return
    bare = str(raw).strip().upper().split(".", 1)[0]
    if bare != expected:
        raise ValueError(f"cnindex row {position}: indexcode {raw!r} does not match {expected}")


def _cnindex_text(value: Any, position: int, label: str) -> str:
    """文本字段。缺省是空字符串。对象、布尔值、数组报错，不转成字面量。"""
    if value is None or value == "":
        return ""
    if not isinstance(value, str):
        raise ValueError(f"cnindex row {position}: bad {label} {value!r}")
    return value.strip()


def _cnindex_holding(
    item: dict[str, Any], position: int, expected: str
) -> tuple[str, dict[str, Any]] | None:
    """有权重的一行。占位行返回 ``None``。前十缺位时不把后面的行补进来，名次保持官网的位置。"""
    # 指数代码先核对，再判断是不是占位行：占位行也带这一栏，带的是别的指数同样要拒
    _cnindex_identity(item, position, expected)
    weight = _weight(item.get("weight"), position)
    if weight is None:
        return None
    security_code = _cnindex_text(item.get("seccode"), position, "seccode")
    security_name = _cnindex_text(item.get("secname"), position, "secname")
    if not security_code or not security_name:
        raise ValueError(f"cnindex row {position}: empty seccode or secname")
    if security_code == "--" or security_name == "--":
        raise ValueError(f"cnindex row {position}: placeholder seccode or secname")
    return _date(item.get("dateStr"), position), {
        "security_code": security_code,
        "security_name": security_name,
        "weight_pct": weight,
        "precise_weight": None,
        "industry_name": _cnindex_text(item.get("trade"), position, "trade"),
    }


def parse_cnindex_detail(payload: dict[str, Any], index_code: str) -> dict[str, Any] | None:
    """从成分明细的回包里取出 ``{"as_of_date", "rows"}``。

    ``rows`` 每项是 ``holding_rank``（官网给出的位置，从 1 起）、``security_code``、
    ``security_name``、``weight_pct``（公布的权重，两位小数）、``precise_weight``（国证不给，恒为空）、
    ``industry_name``。
    一条权重都没有时返回 ``None``（官网没有这只指数的数据）。回包里没有 ``rows`` 是接口出错了，抛
    ``RuntimeError``。前十里缺一行、或有权重的行不是同一天，就报错，不把后面的行顺位补上。
    这里不限制行数，是不是正好十条由写入前的复核来卡。
    """
    data = payload.get("data")
    items = data.get("rows") if isinstance(data, dict) else None
    if not isinstance(items, list):
        raise RuntimeError(f"cnindex sample-detail returned no rows ({_status(payload)})")

    expected = to_cnindex_code(index_code)
    parsed: list[tuple[int, str, dict[str, Any]]] = []
    for position, item in enumerate(items, start=1):
        if not isinstance(item, dict):
            continue
        holding = _cnindex_holding(item, position, expected)
        if holding is None:
            continue
        day, row = holding
        parsed.append((position, day, row))
    if not parsed:
        return None
    positions = [position for position, _, _ in parsed]
    if positions != list(range(1, len(parsed) + 1)):
        raise ValueError("cnindex top holdings have a gap; refusing to renumber")
    days = {day for _, day, _ in parsed}
    if len(days) != 1:
        raise ValueError("cnindex top holdings span more than one date")
    rows = [{"holding_rank": position, **row} for position, _, row in parsed]
    return {
        "index_code": index_code.strip().upper(),
        "as_of_date": days.pop(),
        "rows": rows,
    }


def fetch_index_top10(
    index_code: str,
    *,
    http_get_json: Callable[[str], dict[str, Any]] | None = None,
    base_url: str = DEFAULT_BASE,
) -> dict[str, Any] | None:
    """拉取一只国证指数的前十大权重（官网只给最新一期）。

    ``index_code`` 用带后缀的写法，如 ``399606.SZ``。
    """
    code = to_cnindex_code(index_code)
    query = urllib.parse.urlencode({"pageNum": "1", "rows": "20", "isFirstCall": "1"})
    getter = http_get_json or _http_get_json
    payload = getter(f"{base_url.rstrip('/')}{DETAIL_PATH}?indexcode={code}&{query}")
    if not isinstance(payload, dict):
        raise RuntimeError(f"cnindex sample-detail returned {_status(payload)}")
    return parse_cnindex_detail(payload, index_code)
