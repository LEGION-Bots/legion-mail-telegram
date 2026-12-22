"""真 HTTP 的冒烟：本地起一个假 Telegram Bot API（http.server），走 TelegramClient 全链路。

不是替代 MockTransport 单测 —— 是证明「真 httpx → 真 JSON → 真解析」的那一段没写歪。
"""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from legion_mail_telegram.poller import Poller
from legion_mail_telegram.server import App, build_server
from legion_mail_telegram.store import State
from legion_mail_telegram.telegram import TelegramClient

from tests.test_server import _call


class StubTelegram(BaseHTTPRequestHandler):
    # 用类属性共享状态
    updates: list = []
    sent: list = []
    next_msg_id = 500
    get_updates_calls: list = []

    def log_message(self, *args):  # 静音
        pass

    def _json(self, code: int, payload: dict) -> None:
        body = json.dumps(payload).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n) if n else b"{}"
        try:
            data = json.loads(raw or b"{}")
        except ValueError:
            data = {}
        method = self.path.rsplit("/", 1)[-1]
        if method == "getMe":
            return self._json(200, {"ok": True, "result": {"id": 12345, "username": "stub_bot"}})
        if method == "getUpdates":
            StubTelegram.get_updates_calls.append(data.get("offset"))
            off = int(data.get("offset") or 0)
            out = [u for u in StubTelegram.updates if u["update_id"] >= off]
            return self._json(200, {"ok": True, "result": out})
        if method == "sendMessage":
            StubTelegram.next_msg_id += 1
            StubTelegram.sent.append(data)
            return self._json(
                200,
                {"ok": True, "result": {"message_id": StubTelegram.next_msg_id, "date": 1734955200}},
            )
        return self._json(404, {"ok": False, "error_code": 404, "description": "not found"})

    def do_GET(self):
        return self._json(404, {"ok": False, "error_code": 404, "description": "nope"})


@pytest.fixture()
def stub_server():
    StubTelegram.updates = []
    StubTelegram.sent = []
    StubTelegram.get_updates_calls = []
    srv = ThreadingHTTPServer(("127.0.0.1", 0), StubTelegram)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    yield base
    srv.shutdown()
    srv.server_close()


def test_full_path_over_real_http(tmp_path, stub_server):
    client = TelegramClient("999:tok", base_url=stub_server)
    app = App(token="999:tok", state=State(tmp_path / "state.json"), client=client)
    mcp = build_server(app)

    err, st = _call(mcp, "mail_status")
    assert err is False and st["ready"] is True and "@stub_bot" in st["detail"]

    err, ident = _call(mcp, "mail_identity")
    assert err is False and ident == {"identity": "bot12345"}

    # 「上游」来了一条 update → poller 落进本地队
    StubTelegram.updates = [
        {
            "update_id": 1,
            "message": {
                "message_id": 42,
                "date": 1734955200,
                "chat": {"id": 777, "type": "private"},
                "from": {"id": 777, "username": "bob"},
                "text": "ping",
            },
        }
    ]
    p = Poller(client, app.state, long_poll_secs=0)
    for u in client.get_updates(0, timeout_secs=0):
        p.ingest(u)
    assert app.state.upstream_offset == 2

    err, batch = _call(mcp, "mail_poll", {"cursor": ""})
    assert err is False
    assert batch["items"][0]["text"] == "ping"
    assert batch["items"][0]["from"] == "777@telegram.local"
    assert batch["next_cursor"] == "1"

    err, receipt = _call(
        mcp,
        "mail_send",
        {"message_id": "m_7", "to": "777@telegram.local", "subject": "", "text": "pong"},
    )
    assert err is False
    assert receipt["external_id"].startswith("tg:777:")
    assert StubTelegram.sent[0]["chat_id"] == 777
    assert StubTelegram.sent[0]["text"] == "pong"
