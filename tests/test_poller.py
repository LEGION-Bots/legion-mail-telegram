"""`poller.py` —— Telegram update → 契约 InboundItem，以及「落进本地队」的那一步。"""

from __future__ import annotations

import base64
import json

from legion_mail_telegram.poller import Poller, build_item
from legion_mail_telegram.store import State
from legion_mail_telegram.telegram import TelegramError
from tests.fake_telegram import FakeTelegram, make_update


def test_build_item_basic_shape():
    item = build_item(make_update(), None)
    assert item is not None
    assert item["external_id"] == "tg:999:42"
    assert item["from"] == "999@telegram.local"
    assert item["from_name"] == "@alice"
    assert item["subject"] == ""
    assert item["text"] == "hello"
    assert item["timestamp"] == "2024-12-23T12:00:00Z"
    assert item["reply_to"] is None
    assert item["attachments"] == []


def test_build_item_group_chat_negative_id():
    item = build_item(make_update(chat_id=-100123, chat_type="supergroup"), None)
    assert item["from"] == "-100123@telegram.local"
    assert item["external_id"] == "tg:-100123:42"


def test_build_item_reply_to():
    upd = make_update(reply_to_message={"message_id": 7, "text": "orig"})
    item = build_item(upd, None)
    assert item["reply_to"] == "7"


def test_build_item_non_message_update_is_none():
    assert build_item({"update_id": 1, "edited_message": {"message_id": 2}}, None) is None


def test_attachment_document_base64():
    fake = FakeTelegram()
    fake.files["FILE1"] = b"hello bytes"
    fake.file_paths["FILE1"] = "documents/FILE1.txt"
    upd = make_update(
        document={"file_id": "FILE1", "file_name": "a.txt", "mime_type": "text/plain", "file_size": 11}
    )
    item = build_item(upd, fake)
    assert len(item["attachments"]) == 1
    a = item["attachments"][0]
    assert a["external_ref"] == "FILE1"
    assert a["filename"] == "a.txt"
    assert a["mime"] == "text/plain"
    assert a["bytes"]["kind"] == "base64"
    assert base64.b64decode(a["bytes"]["data"]) == b"hello bytes"


def test_photo_takes_largest():
    fake = FakeTelegram()
    fake.files["SMALL"] = b"s"
    fake.files["BIG"] = b"BIGGER"
    fake.file_paths["BIG"] = "photos/BIG.jpg"
    upd = make_update(
        photo=[
            {"file_id": "SMALL", "file_size": 1},
            {"file_id": "BIG", "file_size": 6},
        ]
    )
    item = build_item(upd, fake)
    assert item["attachments"][0]["external_ref"] == "BIG"


def test_attachment_too_big_is_unavailable():
    fake = FakeTelegram()
    upd = make_update(
        document={
            "file_id": "BIGFILE",
            "file_name": "huge.bin",
            "mime_type": "x/y",
            "file_size": 5 * 1024 * 1024,
        }
    )
    item = build_item(upd, fake)
    a = item["attachments"][0]
    assert a["bytes"]["kind"] == "unavailable"
    assert "太大" in a["bytes"]["reason"]
    assert a["bytes"]["upstream"]["file_id"] == "BIGFILE"
    # 没去下载
    assert fake.files == {}


def test_attachment_download_error_is_unavailable_not_batch_fail():
    fake = FakeTelegram()
    fake.fail_get_file = TelegramError("getFile 挂", kind="retryable")
    upd = make_update(document={"file_id": "F", "file_name": "x", "file_size": 3})
    item = build_item(upd, fake)
    assert item is not None
    assert item["attachments"][0]["bytes"]["kind"] == "unavailable"


def test_ingest_appends_and_advances_offset(tmp_path):
    state = State(tmp_path / "state.json")
    fake = FakeTelegram()
    p = Poller(fake, state)
    p.ingest(make_update(update_id=5, message_id=1, text="a"))
    p.ingest(make_update(update_id=6, message_id=2, text="b"))
    assert [it["text"] for it in state.queue] == ["a", "b"]
    assert state.upstream_offset == 7


def test_ingest_skips_already_seen_update(tmp_path):
    state = State(tmp_path / "state.json")
    fake = FakeTelegram()
    p = Poller(fake, state)
    p.ingest(make_update(update_id=5, message_id=1, text="a"))
    p.ingest(make_update(update_id=5, message_id=1, text="a"))  # 同一 update 再来
    assert len(state.queue) == 1


def test_poller_run_pulls_updates(tmp_path):
    state = State(tmp_path / "state.json")
    fake = FakeTelegram()
    fake.updates = [make_update(update_id=1, message_id=1, text="from thread")]

    p = Poller(fake, state, long_poll_secs=0)
    p.start()
    for _ in range(100):
        if state.queue:
            break
        p.quiet(0.02)
    p.stop()
    p.join(timeout=2)
    assert len(state.queue) == 1
    assert state.queue[0]["text"] == "from thread"
    assert state.upstream_offset == 2


def test_state_file_is_valid_json_after_ingest(tmp_path):
    path = tmp_path / "state.json"
    state = State(path)
    Poller(FakeTelegram(), state).ingest(make_update(update_id=1, message_id=1))
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["queue"][0]["seq"] == 1
    assert data["upstream_offset"] == 2
