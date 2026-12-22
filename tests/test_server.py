"""`server.py` —— 四个工具的契约形状（经 MCPServer 真走一遍 `call_tool`）。"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

from legion_mail_telegram.poller import Poller
from legion_mail_telegram.server import App, build_server
from legion_mail_telegram.store import State
from legion_mail_telegram.telegram import TelegramError

from tests.fake_telegram import FakeTelegram, make_update


def _call(mcp, name: str, args: dict | None = None) -> tuple[bool, dict[str, Any]]:
    res = asyncio.run(mcp.call_tool(name, args or {}))
    assert len(res.content) == 1
    block = res.content[0]
    assert block.type == "text"
    return bool(res.is_error), json.loads(block.text)


def _app(tmp_path: Path, *, token: str = "123:abc", fake: FakeTelegram | None = None) -> App:
    state = State(tmp_path / "state.json")
    if fake is None:
        fake = FakeTelegram()
    app = App(token=token, state=state, client=fake)
    return app


# ───────────────────────── 工具面 ─────────────────────────


def test_exactly_four_contract_tool_names(tmp_path):
    mcp = build_server(_app(tmp_path))
    tools = asyncio.run(mcp.list_tools())
    assert {t.name for t in tools} == {
        "mail_status",
        "mail_identity",
        "mail_poll",
        "mail_send",
    }


# ───────────────────────── mail_status ─────────────────────────


def test_status_without_token_is_not_ready_config(tmp_path):
    app = App(token="", state=State(tmp_path / "state.json"), client=None)
    is_err, payload = _call(build_server(app), "mail_status")
    assert is_err is False  # mail_status 本身成功 —— 它就是在报「没就绪」
    assert payload["ready"] is False
    assert payload["channel"] == "telegram"
    assert payload["need"] == "config"
    assert payload["detail"]


def test_status_ready(tmp_path):
    is_err, payload = _call(build_server(_app(tmp_path)), "mail_status")
    assert is_err is False
    assert payload["ready"] is True
    assert payload["channel"] == "telegram"
    assert "@test_bot" in payload["detail"]


def test_status_invalid_token_needs_reauth(tmp_path):
    fake = FakeTelegram()
    fake.fail_me = TelegramError("token 被拒", kind="not_ready", need="reauth")
    is_err, payload = _call(build_server(_app(tmp_path, fake=fake)), "mail_status")
    assert is_err is False
    assert payload["ready"] is False
    assert payload["need"] == "reauth"


# ───────────────────────── mail_identity ─────────────────────────


def test_identity_is_bot_id(tmp_path):
    is_err, payload = _call(build_server(_app(tmp_path)), "mail_identity")
    assert is_err is False
    assert payload == {"identity": "bot12345"}


def test_identity_without_token_is_null(tmp_path):
    app = App(token="", state=State(tmp_path / "state.json"), client=None)
    is_err, payload = _call(build_server(app), "mail_identity")
    assert is_err is False
    assert payload == {"identity": None}


# ───────────────────────── mail_poll ─────────────────────────


def test_poll_not_ready_is_error_not_empty_batch(tmp_path):
    """义务 2：未就绪时必须 isError（`not_ready`），不许回空 items。"""
    app = App(token="", state=State(tmp_path / "state.json"), client=None)
    is_err, payload = _call(build_server(app), "mail_poll", {"cursor": ""})
    assert is_err is True
    assert payload["kind"] == "not_ready"
    assert payload["need"] == "config"


def test_poll_returns_items_and_cursor(tmp_path):
    fake = FakeTelegram()
    app = _app(tmp_path, fake=fake)
    Poller(fake, app.state).ingest(make_update(update_id=1, message_id=10, text="hi"))
    is_err, payload = _call(build_server(app), "mail_poll", {"cursor": ""})
    assert is_err is False
    assert payload["next_cursor"] == "1"
    item = payload["items"][0]
    assert item["external_id"] == "tg:999:10"
    assert item["from"] == "999@telegram.local"
    assert item["attachments"] == []


def test_poll_same_cursor_twice_same_batch(tmp_path):
    fake = FakeTelegram()
    app = _app(tmp_path, fake=fake)
    Poller(fake, app.state).ingest(make_update(update_id=1, message_id=10))
    mcp = build_server(app)
    a = _call(mcp, "mail_poll", {"cursor": ""})
    b = _call(mcp, "mail_poll", {"cursor": ""})
    assert a == b


def test_poll_bad_cursor_is_fatal(tmp_path):
    is_err, payload = _call(build_server(_app(tmp_path)), "mail_poll", {"cursor": "abc"})
    assert is_err is True
    assert payload["kind"] == "fatal"


# ───────────────────────── mail_send ─────────────────────────


def _send_args(**over):
    args = {
        "message_id": "m_1",
        "to": "999@telegram.local",
        "subject": "",
        "text": "hello back",
    }
    args.update(over)
    return args


def test_send_success_shape(tmp_path):
    fake = FakeTelegram()
    is_err, payload = _call(build_server(_app(tmp_path, fake=fake)), "mail_send", _send_args())
    assert is_err is False
    assert payload["external_id"].startswith("tg:999:")
    assert payload["sent_at"].endswith("Z")
    assert fake.sent_messages[0]["chat_id"] == 999
    assert fake.sent_messages[0]["text"] == "hello back"


def test_send_idempotent_by_message_id(tmp_path):
    """义务 1：同一个 message_id 重投不发第二次，回同一个 external_id。"""
    fake = FakeTelegram()
    mcp = build_server(_app(tmp_path, fake=fake))
    a = _call(mcp, "mail_send", _send_args())
    b = _call(mcp, "mail_send", _send_args())
    assert a == b
    assert len(fake.sent_messages) == 1


def test_send_not_ready_is_error(tmp_path):
    app = App(token="", state=State(tmp_path / "state.json"), client=None)
    is_err, payload = _call(build_server(app), "mail_send", _send_args())
    assert is_err is True
    assert payload["kind"] == "not_ready"


def test_send_wrong_domain_is_fatal(tmp_path):
    is_err, payload = _call(
        build_server(_app(tmp_path)), "mail_send", _send_args(to="999@weixin.local")
    )
    assert is_err is True
    assert payload["kind"] == "fatal"


def test_send_non_integer_chat_id_is_fatal(tmp_path):
    is_err, payload = _call(
        build_server(_app(tmp_path)), "mail_send", _send_args(to="bob@telegram.local")
    )
    assert is_err is True
    assert payload["kind"] == "fatal"


def test_send_empty_message_id_is_fatal(tmp_path):
    is_err, payload = _call(
        build_server(_app(tmp_path)), "mail_send", _send_args(message_id="")
    )
    assert is_err is True
    assert payload["kind"] == "fatal"


def test_send_empty_text_and_no_attachments_is_fatal(tmp_path):
    is_err, payload = _call(
        build_server(_app(tmp_path)), "mail_send", _send_args(text="")
    )
    assert is_err is True
    assert payload["kind"] == "fatal"


def test_send_reply_to_and_attachment(tmp_path):
    fake = FakeTelegram()
    f = tmp_path / "a.txt"
    f.write_text("attachment body", encoding="utf-8")
    args = _send_args(
        text="see attached",
        reply_to_ext="77",
        attachments=[{"name": "a.txt", "path": str(f)}],
    )
    is_err, payload = _call(build_server(_app(tmp_path, fake=fake)), "mail_send", args)
    assert is_err is False
    assert fake.sent_messages[0]["reply_to"] == 77
    assert fake.sent_docs[0]["path"] == str(f)
    assert fake.sent_docs[0]["filename"] == "a.txt"


def test_send_missing_attachment_file_is_fatal(tmp_path):
    args = _send_args(
        text="",
        attachments=[{"name": "nope.txt", "path": str(tmp_path / "nope.txt")}],
    )
    is_err, payload = _call(build_server(_app(tmp_path)), "mail_send", args)
    assert is_err is True
    assert payload["kind"] == "fatal"


def test_send_telegram_error_passes_kind_through(tmp_path):
    fake = FakeTelegram()
    fake.fail_send = TelegramError("被拉黑了", kind="fatal")
    is_err, payload = _call(build_server(_app(tmp_path, fake=fake)), "mail_send", _send_args())
    assert is_err is True
    assert payload["kind"] == "fatal"
