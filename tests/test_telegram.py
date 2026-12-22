"""`telegram.py` —— 上游错误 → 契约三档（not_ready / retryable / fatal）的映射。"""

from __future__ import annotations

import httpx
import pytest

from legion_mail_telegram.telegram import TelegramClient, TelegramError


def _client(handler) -> TelegramClient:
    return TelegramClient("123:abc", http=httpx.Client(transport=httpx.MockTransport(handler)))


def test_get_me_ok():
    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        return httpx.Response(200, json={"ok": True, "result": {"id": 7, "username": "b"}})

    me = _client(handler).get_me()
    assert me == {"id": 7, "username": "b"}
    assert seen["url"].endswith("/bot123:abc/getMe")


def test_401_is_not_ready_reauth():
    def handler(request):
        return httpx.Response(401, json={"ok": False, "error_code": 401, "description": "Unauthorized"})

    with pytest.raises(TelegramError) as ei:
        _client(handler).get_me()
    assert ei.value.kind == "not_ready"
    assert ei.value.need == "reauth"
    assert ei.value.contract_payload()["kind"] == "not_ready"
    assert ei.value.contract_payload()["need"] == "reauth"


def test_409_is_fatal():
    def handler(request):
        return httpx.Response(409, json={"ok": False, "error_code": 409, "description": "Conflict"})

    with pytest.raises(TelegramError) as ei:
        _client(handler).get_updates(0)
    assert ei.value.kind == "fatal"


def test_429_is_retryable_with_retry_after():
    def handler(request):
        return httpx.Response(
            429,
            json={
                "ok": False,
                "error_code": 429,
                "description": "Too Many Requests",
                "parameters": {"retry_after": 7},
            },
        )

    with pytest.raises(TelegramError) as ei:
        _client(handler).get_me()
    assert ei.value.kind == "retryable"
    assert ei.value.retry_after == 7


def test_5xx_is_retryable():
    def handler(request):
        return httpx.Response(502, json={"ok": False, "error_code": 502, "description": "Bad Gateway"})

    with pytest.raises(TelegramError) as ei:
        _client(handler).get_me()
    assert ei.value.kind == "retryable"


def test_400_is_fatal():
    def handler(request):
        return httpx.Response(
            400,
            json={"ok": False, "error_code": 400, "description": "Bad Request: chat not found"},
        )

    with pytest.raises(TelegramError) as ei:
        _client(handler).send_message(1, "hi")
    assert ei.value.kind == "fatal"


def test_network_error_is_retryable():
    def handler(request):
        raise httpx.ConnectError("boom")

    with pytest.raises(TelegramError) as ei:
        _client(handler).get_me()
    assert ei.value.kind == "retryable"


def test_get_updates_sends_offset_and_allowed_updates():
    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        import json as _json

        seen["body"] = _json.loads(request.content)
        return httpx.Response(200, json={"ok": True, "result": []})

    assert _client(handler).get_updates(11, timeout_secs=1) == []
    assert seen["body"]["offset"] == 11
    assert seen["body"]["allowed_updates"] == ["message"]
