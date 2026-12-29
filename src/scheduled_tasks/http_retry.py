"""上游行情/净值接口的瞬时网络错误退避重试。"""

from __future__ import annotations

import http.client
import time
import urllib.error
from collections.abc import Callable
from typing import TypeVar

T = TypeVar("T")

RETRYABLE_HTTP_STATUS = frozenset({429, 500, 502, 503, 504})


def is_retryable_http_error(exc: BaseException) -> bool:
    """仅对瞬时断连、超时、429 与 5xx 重试；4xx 客户端错误立即失败。"""
    if isinstance(exc, urllib.error.HTTPError):
        return exc.code in RETRYABLE_HTTP_STATUS or exc.code >= 500
    return isinstance(
        exc,
        (
            urllib.error.URLError,
            TimeoutError,
            ConnectionError,
            http.client.HTTPException,
            OSError,
        ),
    )


def retry_transient_http(
    fn: Callable[[], T],
    *,
    attempts: int = 4,
    base_delay_sec: float = 1.5,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> T:
    """线性退避重试瞬时 HTTP/网络异常，最后一次失败原样抛出。"""
    if attempts < 1:
        raise ValueError("attempts must be >= 1")
    last_error: BaseException | None = None
    for attempt in range(attempts):
        try:
            return fn()
        except Exception as exc:  # noqa: BLE001
            if not is_retryable_http_error(exc) or attempt + 1 >= attempts:
                raise
            last_error = exc
            sleep_fn(base_delay_sec * (attempt + 1))
    assert last_error is not None
    raise last_error
