"""上游行情/净值接口的瞬时网络错误退避重试。"""

from __future__ import annotations

import http.client
import ssl
import time
import urllib.error
from collections.abc import Callable
from typing import TypeVar

T = TypeVar("T")

RETRYABLE_HTTP_STATUS = frozenset({429, 500, 502, 503, 504})
DEFAULT_RETRY_ATTEMPTS = 3
DEFAULT_RETRY_BASE_DELAY_SEC = 1.0


def is_retryable_http_error(exc: BaseException) -> bool:
    """仅对瞬时断连、超时、429 与 5xx 重试；4xx 客户端错误与证书校验错误立即失败。"""
    if isinstance(exc, urllib.error.HTTPError):
        return exc.code in RETRYABLE_HTTP_STATUS or exc.code >= 500
    if isinstance(exc, ssl.SSLCertVerificationError):
        return False
    if isinstance(exc, urllib.error.URLError):
        if isinstance(exc.reason, ssl.SSLCertVerificationError):
            return False
        return True
    return isinstance(
        exc,
        (
            TimeoutError,
            ConnectionError,
            http.client.HTTPException,
        ),
    )


def retry_transient_http(
    fn: Callable[[], T],
    *,
    attempts: int = DEFAULT_RETRY_ATTEMPTS,
    base_delay_sec: float = DEFAULT_RETRY_BASE_DELAY_SEC,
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
