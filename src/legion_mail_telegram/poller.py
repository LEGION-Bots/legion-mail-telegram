"""收进站：后台轮询 getUpdates → 转成 InboundItem → 落本地队。

为什么是「后台线程 + 本地队」而不是在 `mail_poll` 里现拉：

- 契约的时延约束：`mail_poll` **不许长轮询阻塞**（`tools/call` 上限 120s，而 legion 那边
  的 ingress 线程只有一条 —— 卡住就整条通道停摆）。所以 `mail_poll` 只从队里拿。
- 推送型通道的「推」由 server 进程自己收：Telegram 是长轮询（getUpdates）。
- 落盘队列 + legion 的游标（本地 seq）解出契约义务 4：legion 崩溃后拿同一个 cursor
  重拉，我们还能给同一批。
"""

from __future__ import annotations

import base64
import threading
from datetime import UTC, datetime
from typing import Any

from .store import State
from .telegram import TelegramClient, TelegramError

#: 契约：单条 item 的附件总字节 ≤ 4 MiB（**base64 之后**）—— 超了走 unavailable。
MAX_ATTACHMENT_B64_TOTAL = 4 * 1024 * 1024


def _b64_len(n: int) -> int:
    return ((n + 2) // 3) * 4


def _rfc3339(ts: int) -> str:
    return datetime.fromtimestamp(int(ts), tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _media_sources(msg: dict[str, Any]) -> list[dict[str, Any]]:
    """一条 message 里带的所有媒体（document / photo / audio / voice / video / sticker …）。"""
    out: list[dict[str, Any]] = []

    photos = msg.get("photo")
    if isinstance(photos, list) and photos:
        # Telegram 给的是从小到大的一列 —— 拿最大的那张
        biggest = photos[-1]
        if isinstance(biggest, dict) and biggest.get("file_id"):
            out.append(
                {
                    "file_id": biggest["file_id"],
                    "file_size": biggest.get("file_size"),
                    "filename": "photo.jpg",
                    "mime": "image/jpeg",
                }
            )

    for key in ("document", "audio", "voice", "video", "video_note", "sticker", "animation"):
        m = msg.get(key)
        if isinstance(m, dict) and m.get("file_id"):
            out.append(
                {
                    "file_id": m["file_id"],
                    "file_size": m.get("file_size"),
                    "filename": m.get("file_name") or key,
                    "mime": m.get("mime_type"),
                }
            )
    return out


def _unavailable(
    file_id: str,
    reason: str,
    *,
    filename: str | None,
    mime: str | None,
    file_size: Any = None,
) -> dict[str, Any]:
    upstream = {"file_id": file_id}
    if file_size is not None:
        upstream["file_size"] = str(file_size)
    return {
        "external_ref": file_id,
        "bytes": {"kind": "unavailable", "reason": reason, "upstream": upstream},
        "filename": filename,
        "mime": mime,
        "transcript": None,
    }


def _collect_attachments(msg: dict[str, Any], client: TelegramClient | None) -> list[dict[str, Any]]:
    """把消息里的媒体逐个换出字节（poll 那一刻换 —— 上游的 file_id 会过期）。

    失败 / 超限 ⇒ `unavailable`，**不整批失败、不静默丢**。
    """
    sources = _media_sources(msg)
    out: list[dict[str, Any]] = []
    budget = MAX_ATTACHMENT_B64_TOTAL

    for src in sources:
        file_id = src["file_id"]
        filename = src.get("filename")
        mime = src.get("mime")
        file_size = src.get("file_size")

        if client is None:
            out.append(
                _unavailable(
                    file_id,
                    "没装 Telegram 客户端（离线建 item）",
                    filename=filename,
                    mime=mime,
                    file_size=file_size,
                )
            )
            continue

        if isinstance(file_size, int) and _b64_len(file_size) > budget:
            out.append(
                _unavailable(
                    file_id,
                    f"附件太大：file_size={file_size}（base64 后超过 4 MiB 上限）",
                    filename=filename,
                    mime=mime,
                    file_size=file_size,
                )
            )
            continue

        try:
            info = client.get_file(file_id)
            file_path = info.get("file_path")
            if not file_path:
                raise TelegramError("getFile 没给 file_path", kind="retryable")
            data = client.download_file(file_path)
        except TelegramError as e:
            out.append(
                _unavailable(
                    file_id,
                    f"拿不到文件：{e.detail}",
                    filename=filename,
                    mime=mime,
                    file_size=file_size,
                )
            )
            continue

        b64 = base64.b64encode(data).decode("ascii")
        if len(b64) > budget:
            out.append(
                _unavailable(
                    file_id,
                    f"附件太大：{len(data)} 字节（base64 后 {len(b64)} > 4 MiB 上限）",
                    filename=filename,
                    mime=mime,
                    file_size=file_size,
                )
            )
            continue
        budget -= len(b64)
        out.append(
            {
                "external_ref": file_id,
                "bytes": {"kind": "base64", "data": b64},
                "filename": filename,
                "mime": mime,
                "transcript": None,
            }
        )
    return out


def build_item(update: dict[str, Any], client: TelegramClient | None) -> dict[str, Any] | None:
    """一个 Telegram update → 契约里的 `InboundItem`；不是 message 的 update ⇒ `None`。"""
    msg = update.get("message")
    if not isinstance(msg, dict):
        return None
    chat = msg.get("chat") or {}
    chat_id = chat.get("id")
    if chat_id is None:
        return None

    sender = msg.get("from") or {}
    from_name = None
    if sender.get("username"):
        from_name = "@" + str(sender["username"])
    elif sender.get("first_name"):
        from_name = str(sender["first_name"])
    if from_name is None and chat.get("title"):
        from_name = str(chat["title"])

    text = msg.get("text")
    if text is None:
        text = msg.get("caption") or ""

    reply = msg.get("reply_to_message")
    reply_to = str(reply["message_id"]) if isinstance(reply, dict) and "message_id" in reply else None

    ts = _rfc3339(msg.get("date") or 0)

    return {
        # 上游稳定 id：同一条消息重投时不变（Telegram 的 chat_id + message_id 就是它）
        "external_id": f"tg:{chat_id}:{msg.get('message_id')}",
        "from": f"{chat_id}@telegram.local",
        "from_name": from_name,
        "subject": "",
        "text": text,
        "timestamp": ts,
        "reply_to": reply_to,
        "attachments": _collect_attachments(msg, client),
        "raw": msg,
    }


class Poller(threading.Thread):
    """后台 `getUpdates` 循环。只负责收进本地队 —— 不碰 `mail_poll` 那条路。"""

    def __init__(
        self,
        client: TelegramClient,
        state: State,
        *,
        long_poll_secs: int = 25,
        logger: Any = None,
    ) -> None:
        super().__init__(name="legion-mail-telegram-poller", daemon=True)
        self.client = client
        self.state = state
        self.long_poll_secs = long_poll_secs
        self._logger = logger
        self._stop = threading.Event()

    def stop(self) -> None:
        self._stop.set()

    def _log(self, msg: str) -> None:
        if self._logger is not None:
            self._logger(msg)

    def quiet(self, wait: float) -> None:
        """可被 stop() 打断的 sleep。"""
        self._stop.wait(wait)

    def run(self) -> None:  # pragma: no cover - 线程，靠测试里的 fake 覆盖
        backoff = 1.0
        while not self._stop.is_set():
            try:
                updates = self.client.get_updates(
                    self.state.upstream_offset, timeout_secs=self.long_poll_secs
                )
                backoff = 1.0
            except TelegramError as e:
                self.state.set_last_error(f"getUpdates：{e.detail}")
                wait = e.retry_after if e.retry_after else backoff
                self.quiet(wait)
                backoff = min(backoff * 2, 60.0)
                continue
            except Exception as e:  # noqa: BLE001 - 线程不能死
                self.state.set_last_error(f"getUpdates 崩了：{e!r}")
                self.quiet(backoff)
                backoff = min(backoff * 2, 60.0)
                continue

            if updates:
                self.state.set_last_error(None)
            for update in updates:
                if self._stop.is_set():
                    break
                try:
                    self.ingest(update)
                except Exception as e:  # noqa: BLE001 - 一条坏 update 不能卡死后面
                    self.state.set_last_error(f"ingest update 失败：{e!r}")

    def ingest(self, update: dict[str, Any]) -> None:
        """把一个 update 落进队并推进 upstream_offset（供 run 与测试用）。"""
        update_id = update.get("update_id")
        if isinstance(update_id, int) and self.state.seen_update(update_id):
            return
        item = build_item(update, self.client)
        if item is not None:
            self.state.append_item(item)
        if isinstance(update_id, int):
            self.state.advance_offset(update_id + 1)
