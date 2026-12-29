"""上游行情/净值接口的瞬时网络重试测试。"""

from __future__ import annotations

import http.client
import io
import urllib.error
from typing import Any

import pytest

from scheduled_tasks.etf import csindex_client, eastmoney_fund_nav, eastmoney_hsi_client
from scheduled_tasks.http_retry import retry_transient_http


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


def test_retry_transient_http_retries_5xx_and_429_but_not_404() -> None:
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
    attempts_left = {"em": 2, "nav": 1, "csi": 1}
    disconnect_msg = "Remote end closed connection without response"

    def fake_urlopen(req: Any, **_kwargs: Any) -> FakeResp:
        headers = {k.lower(): v for k, v in req.header_items()}
        seen_headers.append(headers)
        url = req.full_url
        if "push2his.eastmoney.com" in url:
            if attempts_left["em"] > 0:
                attempts_left["em"] -= 1
                raise http.client.RemoteDisconnected(disconnect_msg)
            return FakeResp(b'{"data":{"klines":["2026-12-28,25000.0"]}}')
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

    em_payload = eastmoney_hsi_client._http_get_json("https://push2his.eastmoney.com/test")
    assert em_payload["data"]["klines"] == ["2026-12-28,25000.0"]

    nav_text = eastmoney_fund_nav._http_get_text("https://fund.eastmoney.com/pingzhongdata/004752.js")
    assert "Data_netWorthTrend" in nav_text

    csi_payload = csindex_client._http_get_json("https://www.csindex.com.cn/test")
    assert csi_payload["code"] == "200"

    assert all(h.get("connection") == "close" for h in seen_headers)
    assert any(h.get("referer") == "https://quote.eastmoney.com/" for h in seen_headers)
