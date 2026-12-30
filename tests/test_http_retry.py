"""上游行情/净值接口的瞬时网络重试与超时预算测试。"""

from __future__ import annotations

import http.client
import io
import ssl
import urllib.error
from typing import Any

import pytest

from scheduled_tasks.etf import (
    cnindex_client,
    csindex_client,
    eastmoney_fund_nav,
    tencent_index_client,
)
from scheduled_tasks.http_retry import is_retryable_http_error, retry_transient_http
from scheduled_tasks.jobs.sync_index_top_holdings import INDEX_HOLDING_SPECS


def test_retry_transient_http_recovers_from_remote_disconnected() -> None:
    calls = 0
    delays: list[float] = []

    def flaky() -> str:
        nonlocal calls
        calls += 1
        if calls < 3:
            raise http.client.RemoteDisconnected("Remote end closed connection without response")
        return "ok"

    result = retry_transient_http(
        flaky, attempts=4, base_delay_sec=1.5, sleep_fn=delays.append
    )
    assert result == "ok"
    assert calls == 3
    assert delays == [1.5, 3.0]


def test_retry_transient_http_retries_5xx_and_429_but_not_404_or_ssl_cert() -> None:
    calls = 0

    def rate_limited() -> str:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise urllib.error.HTTPError("https://example.com", 429, "Too Many", {}, None)
        return "ok"

    assert retry_transient_http(rate_limited, attempts=3, sleep_fn=lambda _: None) == "ok"
    assert calls == 2

    not_found_calls = 0

    def not_found() -> str:
        nonlocal not_found_calls
        not_found_calls += 1
        raise urllib.error.HTTPError("https://example.com", 404, "Not Found", {}, None)

    with pytest.raises(urllib.error.HTTPError):
        retry_transient_http(not_found, attempts=3, sleep_fn=lambda _: None)
    assert not_found_calls == 1

    # 证书校验失败与普通本地 OSError 不可重试
    cert_err = ssl.SSLCertVerificationError("certificate verify failed")
    assert is_retryable_http_error(cert_err) is False
    assert is_retryable_http_error(urllib.error.URLError(cert_err)) is False
    assert is_retryable_http_error(FileNotFoundError("no such file")) is False


def test_clients_retry_on_remote_disconnect_and_send_connection_close(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("scheduled_tasks.http_retry.time.sleep", lambda _sec: None)

    class FakeResp:
        def __init__(self, body: bytes) -> None:
            self._buf = io.BytesIO(body)

        def read(self) -> bytes:
            return self._buf.read()

        def __enter__(self) -> FakeResp:
            return self

        def __exit__(self, *_args: Any) -> None:
            return None

    seen_headers: list[dict[str, str]] = []
    attempts_left = {"qq": 2, "nav": 1, "csi": 1}
    disconnect_msg = "Remote end closed connection without response"

    def fake_urlopen(req: Any, **_kwargs: Any) -> FakeResp:
        headers = {k.lower(): v for k, v in req.header_items()}
        seen_headers.append(headers)
        url = req.full_url
        if "web.ifzq.gtimg.cn" in url:
            if attempts_left["qq"] > 0:
                attempts_left["qq"] -= 1
                raise http.client.RemoteDisconnected(disconnect_msg)
            return FakeResp(
                b'{"code":0,"msg":"","data":{"us.INX":{"day":[["2026-12-28","7395","7418.97"]]}}}'
            )
        if "fund.eastmoney.com" in url:
            if attempts_left["nav"] > 0:
                attempts_left["nav"] -= 1
                raise http.client.RemoteDisconnected(disconnect_msg)
            return FakeResp(b'var Data_netWorthTrend = [{"x":1798387200000,"y":1.23}];')
        if "csindex.com.cn" in url:
            if attempts_left["csi"] > 0:
                attempts_left["csi"] -= 1
                raise http.client.RemoteDisconnected(disconnect_msg)
            return FakeResp(b'{"code":"200","success":true,"data":[]}')
        raise AssertionError(f"unexpected url: {url}")

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)

    qq_payload = tencent_index_client._http_get_json("https://web.ifzq.gtimg.cn/test")
    assert qq_payload["code"] == 0

    nav_text = eastmoney_fund_nav._http_get_text("https://fund.eastmoney.com/pingzhongdata/004752.js")
    assert "Data_netWorthTrend" in nav_text

    csi_payload = csindex_client._http_get_json("https://www.csindex.com.cn/test")
    assert csi_payload["code"] == "200"

    assert all(h.get("connection") == "close" for h in seen_headers)
    assert any(h.get("referer") == "https://gu.qq.com/" for h in seen_headers)


def test_retry_closes_discarded_http_error_and_stops_on_total_budget() -> None:
    """退避前必须关闭将被丢弃的 HTTPError 响应，且慢响应耗尽总墙钟预算时停止重试。"""
    closed_flags: list[bool] = []

    class TrackedFP(io.BytesIO):
        def close(self) -> None:
            closed_flags.append(True)
            super().close()

    attempts = 0

    def fail_503_then_ok() -> str:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise urllib.error.HTTPError(
                "https://example.com", 503, "Unavailable", {}, TrackedFP(b"busy")
            )
        return "ok"

    assert retry_transient_http(fail_503_then_ok, attempts=3, sleep_fn=lambda _: None) == "ok"
    assert closed_flags == [True]

    # 模拟慢响应：单次耗时 0.4s，总预算 0.5s，退避 1.0s 会超预算，必须立刻停止不再重发
    clock_val = [0.0]
    slow_calls = 0

    def slow_fail() -> str:
        nonlocal slow_calls
        slow_calls += 1
        clock_val[0] += 0.4
        raise TimeoutError("slow read")

    with pytest.raises(TimeoutError):
        retry_transient_http(
            slow_fail,
            attempts=3,
            base_delay_sec=1.0,
            max_total_sec=0.5,
            sleep_fn=lambda d: clock_val.__setitem__(0, clock_val[0] + d),
            monotonic_fn=lambda: clock_val[0],
        )
    assert slow_calls == 1


def test_top_holdings_worst_case_retry_budget_fits_within_20_minute_timeout() -> None:
    """单只预算与整项任务软截止均必须留足余量，远低于工作流 20 分钟硬上限。"""
    from scheduled_tasks.jobs.sync_index_top_holdings import DEFAULT_MAX_RUNTIME_SEC

    csindex_count = sum(1 for _code, source in INDEX_HOLDING_SPECS if source == "csindex")
    cnindex_count = sum(1 for _code, source in INDEX_HOLDING_SPECS if source == "cnindex")
    # 任务软截止 + 单只最坏上限 + 准备/收尾余量 均不得逼近 20 分钟硬上限
    assert DEFAULT_MAX_RUNTIME_SEC <= 15 * 60
    assert (
        DEFAULT_MAX_RUNTIME_SEC
        + max(csindex_client.REQUEST_TOTAL_BUDGET_SEC, cnindex_client.REQUEST_TIMEOUT_SEC)
        + 120
        <= 20 * 60
    )
    # 即使仅按正常单只总预算累加，也远低于 20 分钟
    total_budget_sec = (
        csindex_count * csindex_client.REQUEST_TOTAL_BUDGET_SEC
        + cnindex_count * cnindex_client.REQUEST_TIMEOUT_SEC
        + 120
    )
    assert total_budget_sec <= 20 * 60, (
        f"前十大持仓累计预算 {total_budget_sec:.0f}s 超过 20 分钟工作流时限"
    )
