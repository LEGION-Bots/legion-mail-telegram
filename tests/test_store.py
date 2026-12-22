"""`store.py` —— 游标（本地 seq）与队列语义。

契约义务 4 的几条：重拉同一批、next_cursor 是这批的末尾、传来的 cursor 是「已落库」。
"""

from __future__ import annotations

import pytest

from legion_mail_telegram.store import CursorError, State


def _item(i: int) -> dict:
    return {
        "external_id": f"tg:1:{i}",
        "from": "1@telegram.local",
        "from_name": None,
        "subject": "",
        "text": f"m{i}",
        "timestamp": "2026-12-22T00:00:00Z",
        "reply_to": None,
        "attachments": [],
        "raw": None,
    }


def test_empty_poll_keeps_cursor(tmp_path):
    s = State(tmp_path / "state.json")
    out = s.poll("")
    assert out == {"items": [], "next_cursor": ""}


def test_poll_returns_seq_as_cursor(tmp_path):
    s = State(tmp_path / "state.json")
    for i in range(3):
        s.append_item(_item(i))
    out = s.poll("")
    assert [it["text"] for it in out["items"]] == ["m0", "m1", "m2"]
    assert out["next_cursor"] == "3"
    # 内部 seq 不外泄
    assert all("seq" not in it for it in out["items"])


def test_same_cursor_returns_same_batch(tmp_path):
    """义务 4：legion 崩了拿同一个 cursor 重拉 ⇒ 同一批（幂等靠 external_id 去重）。"""
    s = State(tmp_path / "state.json")
    for i in range(2):
        s.append_item(_item(i))
    first = s.poll("")
    again = s.poll("")
    assert first == again


def test_cursor_past_batch_returns_empty_and_same_cursor(tmp_path):
    s = State(tmp_path / "state.json")
    s.append_item(_item(0))
    first = s.poll("")
    nxt = s.poll(first["next_cursor"])
    assert nxt["items"] == []
    assert nxt["next_cursor"] == first["next_cursor"]


def test_truncated_poll_next_cursor_is_batch_end_not_latest(tmp_path):
    s = State(tmp_path / "state.json")
    for i in range(5):
        s.append_item(_item(i))
    out = s.poll("", limit=2)
    assert [it["text"] for it in out["items"]] == ["m0", "m1"]
    assert out["next_cursor"] == "2"
    nxt = s.poll(out["next_cursor"], limit=2)
    assert [it["text"] for it in nxt["items"]] == ["m2", "m3"]
    assert nxt["next_cursor"] == "4"


def test_confirmed_cursor_trims_delivered(tmp_path):
    s = State(tmp_path / "state.json")
    for i in range(3):
        s.append_item(_item(i))
    s.poll("2")  # legion 说 1、2 已落库
    assert [int(it["seq"]) for it in s.queue] == [3]


def test_persisted_across_restart(tmp_path):
    path = tmp_path / "state.json"
    s = State(path)
    s.append_item(_item(0))
    s.advance_offset(11)
    s2 = State(path)
    assert len(s2.queue) == 1
    assert s2.upstream_offset == 11
    assert s2.next_seq == 1


def test_corrupt_state_is_quarantined(tmp_path):
    path = tmp_path / "state.json"
    path.write_text("{not json", encoding="utf-8")
    s = State(path)
    assert s.queue == []
    assert path.with_suffix(".json.corrupt").exists()


def test_bad_cursor_raises(tmp_path):
    s = State(tmp_path / "state.json")
    with pytest.raises(CursorError):
        s.poll("abc")
    with pytest.raises(CursorError):
        s.poll("-1")


def test_sent_map_idempotent(tmp_path):
    s = State(tmp_path / "state.json")
    assert s.get_sent("m1") is None
    s.remember_sent("m1", {"external_id": "tg:1:5", "sent_at": "x"})
    assert s.get_sent("m1") == {"external_id": "tg:1:5", "sent_at": "x"}
