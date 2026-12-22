"""测试用的假 Telegram 客户端 —— 跟 `TelegramClient` 同一个接口，不打网络。"""

from __future__ import annotations

from typing import Any

from legion_mail_telegram.telegram import TelegramError


class FakeTelegram:
    def __init__(self, bot_id: int = 12345, username: str = "test_bot") -> None:
        self.me = {"id": bot_id, "username": username}
        self.sent_messages: list[dict[str, Any]] = []
        self.sent_docs: list[dict[str, Any]] = []
        self.files: dict[str, bytes] = {}
        self.file_paths: dict[str, str] = {}
        self.updates: list[dict[str, Any]] = []
        self.fail_me: TelegramError | None = None
        self.fail_send: TelegramError | None = None
        self.fail_get_file: TelegramError | None = None
        self._next_id = 1000

    # ───── 读 ─────

    def get_me(self) -> dict[str, Any]:
        if self.fail_me is not None:
            raise self.fail_me
        return dict(self.me)

    def get_updates(self, offset: int, *, timeout_secs: int = 25) -> list[dict[str, Any]]:
        return [u for u in self.updates if int(u["update_id"]) >= offset]

    def get_file(self, file_id: str) -> dict[str, Any]:
        if self.fail_get_file is not None:
            raise self.fail_get_file
        return {"file_id": file_id, "file_path": self.file_paths.get(file_id, f"files/{file_id}")}

    def download_file(self, file_path: str) -> bytes:
        for fid, fp in self.file_paths.items():
            if fp == file_path:
                return self.files[fid]
        return self.files.get(file_path, b"")

    # ───── 写 ─────

    def _next_message(self) -> dict[str, Any]:
        self._next_id += 1
        return {"message_id": self._next_id, "date": 1734955200}

    def send_message(self, chat_id, text, *, reply_to_message_id=None) -> dict[str, Any]:
        if self.fail_send is not None:
            raise self.fail_send
        m = self._next_message()
        m.update({"chat_id": chat_id, "text": text, "reply_to": reply_to_message_id})
        self.sent_messages.append(m)
        return m

    def send_document(self, chat_id, path, *, filename=None, reply_to_message_id=None) -> dict[str, Any]:
        if self.fail_send is not None:
            raise self.fail_send
        m = self._next_message()
        m.update(
            {
                "chat_id": chat_id,
                "path": path,
                "filename": filename,
                "reply_to": reply_to_message_id,
            }
        )
        self.sent_docs.append(m)
        return m


def make_update(
    update_id: int = 1,
    message_id: int = 42,
    chat_id: int = 999,
    text: str = "hello",
    chat_type: str = "private",
    date: int = 1734955200,
    **extra: Any,
) -> dict[str, Any]:
    msg: dict[str, Any] = {
        "message_id": message_id,
        "date": date,
        "chat": {"id": chat_id, "type": chat_type},
        "from": {"id": chat_id, "username": "alice", "first_name": "Alice"},
        "text": text,
    }
    msg.update(extra)
    return {"update_id": update_id, "message": msg}
