"""`legion-mail-telegram` —— Telegram Bot 作为 legion 的一条 MCP 投递通道。

契约：`legion` 仓 `docs/plans/1229-mcp-mail-channel.md`。
同一个 MCP server 上四个固定名字的工具：

| 工具 | 干什么 |
|---|---|
| `mail_status` | 此刻能不能收发（`ready` / `channel` / `detail` / `need`） |
| `mail_identity` | 上游账号的稳定标识（`bot<id>`，从 getMe 现算） |
| `mail_poll` | 从本地队里拉一批（`cursor` → `items` + `next_cursor`） |
| `mail_send` | 发一条（按 `message_id` 幂等） |

⚠️ 返回必须**原样**是契约里那段 JSON：成功时 `content[0].text` = JSON；
失败时 `isError: true` 且 `content[0].text` = `{"kind","detail","need"?}`。
所以这里直接返回 `CallToolResult`，**不走** SDK 的异常包装
（SDK 会给 ToolError 的文本加 `Error executing tool <name>: ` 前缀 —— 那样就不是 JSON 了）。
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any, Callable

from mcp.server.mcpserver import MCPServer
from mcp.types import CallToolResult, TextContent

from .poller import Poller, _rfc3339
from .store import CursorError, State
from .telegram import TelegramClient, TelegramError

CHANNEL = "telegram"
CHANNEL_DOMAIN = "telegram.local"
BOT_TOKEN_ENV = "TELEGRAM_BOT_TOKEN"


# ───────────────────────── 契约里的两种返回 ─────────────────────────


def _ok(payload: dict[str, Any]) -> CallToolResult:
    text = json.dumps(payload, ensure_ascii=False)
    return CallToolResult(content=[TextContent(type="text", text=text)], is_error=False)


def _err(kind: str, detail: str, *, need: str | None = None) -> CallToolResult:
    payload: dict[str, Any] = {"kind": kind, "detail": detail}
    if kind == "not_ready":
        payload["need"] = need or "reauth"
    text = json.dumps(payload, ensure_ascii=False)
    return CallToolResult(content=[TextContent(type="text", text=text)], is_error=True)


# ───────────────────────── 编排 ─────────────────────────


class App:
    """四个工具的全部逻辑。测试注入 `client`（假的 TelegramClient）就能跑。"""

    def __init__(
        self,
        *,
        token: str,
        state: State,
        client: TelegramClient | None = None,
        me_ttl: float = 60.0,
    ) -> None:
        self.token = (token or "").strip()
        self.state = state
        self.client = client if client is not None else (
            TelegramClient(self.token) if self.token else None
        )
        self._me_ttl = me_ttl
        self._me_cache: tuple[float, dict[str, Any]] | None = None
        self.poller: Poller | None = None

    # ───── 就绪 ─────

    def get_me(self) -> dict[str, Any]:
        """缓存 60 秒的 `getMe`（每次 `mail_status` 都打网络没必要）。"""
        now = time.monotonic()
        if self._me_cache is not None and now - self._me_cache[0] < self._me_ttl:
            return self._me_cache[1]
        assert self.client is not None
        me = self.client.get_me()
        self._me_cache = (now, me)
        return me

    def status_payload(self) -> dict[str, Any]:
        """`mail_status` 的返回（契约表）。**不抛异常** —— 失败也要有那一格。"""
        if not self.token or self.client is None:
            return {
                "ready": False,
                "channel": CHANNEL,
                "detail": f"没有 {BOT_TOKEN_ENV} —— 在 MCP 面板装这个 server 时填 bot token",
                "need": "config",
            }
        try:
            me = self.get_me()
        except TelegramError as e:
            if e.kind == "not_ready":
                return {
                    "ready": False,
                    "channel": CHANNEL,
                    "detail": e.detail,
                    "need": e.need,
                }
            return {
                "ready": False,
                "channel": CHANNEL,
                "detail": f"连不上 Telegram：{e.detail}",
                "need": "config",
            }
        username = me.get("username") or ""
        return {
            "ready": True,
            "channel": CHANNEL,
            "detail": f"已连上 @{username}（bot {me.get('id')}）",
        }

    def _require_ready(self) -> None:
        status = self.status_payload()
        if not status["ready"]:
            raise TelegramError(
                status["detail"],
                kind="not_ready",
                need=status.get("need") or "reauth",
            )

    # ───── 身份 ─────

    def identity_payload(self) -> dict[str, Any]:
        if not self.token or self.client is None:
            return {"identity": None}
        try:
            me = self.get_me()
        except TelegramError:
            return {"identity": None}
        bot_id = me.get("id")
        return {"identity": f"bot{bot_id}" if bot_id is not None else None}

    # ───── 入站 ─────

    def poll_payload(self, cursor: str) -> dict[str, Any]:
        self._require_ready()
        try:
            return self.state.poll(cursor)
        except CursorError as e:
            raise TelegramError(str(e), kind="fatal") from e

    # ───── 出站 ─────

    def send_payload(
        self,
        *,
        message_id: str,
        to: str,
        subject: str = "",
        text: str = "",
        reply_to_ext: str | None = None,
        attachments: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        # 契约义务 1：按 message_id 幂等 —— 发了的再投，回同一个回执
        if not message_id:
            raise TelegramError("message_id 是空的 —— 没有幂等键就不许发", kind="fatal")

        cached = self.state.get_sent(message_id)
        if cached is not None:
            return cached

        self._require_ready()
        assert self.client is not None

        chat_id = parse_to(to)
        reply_to = _parse_reply_to(reply_to_ext)
        atts = list(attachments or [])
        body = text or ""
        if not body.strip() and not atts:
            raise TelegramError(
                "text 和 attachments 都是空的 —— 没什么可发的", kind="fatal"
            )

        first_msg: dict[str, Any] | None = None

        if body.strip():
            first_msg = self.client.send_message(
                chat_id, body, reply_to_message_id=reply_to
            )

        for a in atts:
            path = a.get("path")
            name = a.get("name") or (os.path.basename(path) if path else "")
            if not path:
                raise TelegramError("附件缺 path", kind="fatal")
            if not Path(path).is_file():
                raise TelegramError(f"附件不存在：{path}", kind="fatal")
            msg = self.client.send_document(
                chat_id, path, filename=name or None, reply_to_message_id=reply_to
            )
            if first_msg is None:
                first_msg = msg

        assert first_msg is not None
        msg_id = first_msg.get("message_id")
        if msg_id is None:
            raise TelegramError("Telegram 回了消息但没有 message_id", kind="fatal")
        sent_at = _rfc3339(first_msg.get("date") or time.time())
        receipt = {
            "external_id": f"tg:{chat_id}:{msg_id}",
            "sent_at": sent_at,
        }
        self.state.remember_sent(message_id, receipt)
        return receipt

    # ───── 后台轮询 ─────

    def start_poller(self, *, long_poll_secs: int = 25) -> None:
        if self.client is None or self.poller is not None:
            return
        self.poller = Poller(
            self.client, self.state, long_poll_secs=long_poll_secs
        )
        self.poller.start()

    def stop_poller(self) -> None:
        if self.poller is not None:
            self.poller.stop()
            self.poller = None


# ───────────────────────── 地址 ─────────────────────────


def parse_to(to: str) -> int:
    """`<chat_id>@telegram.local` → chat_id。不是这个形状 ⇒ fatal。"""
    local, sep, domain = (to or "").partition("@")
    if not sep or not local:
        raise TelegramError(f"to {to!r} 不是合法地址（要 <chat_id>@telegram.local）", kind="fatal")
    if domain.lower() != CHANNEL_DOMAIN:
        raise TelegramError(
            f"to {to!r} 的域是 {domain!r}，不是 {CHANNEL_DOMAIN} —— 这封信不该这条通道发",
            kind="fatal",
        )
    try:
        return int(local)
    except ValueError:
        raise TelegramError(f"to {to!r} 的 chat_id 不是整数", kind="fatal")


def _parse_reply_to(reply_to_ext: str | None) -> int | None:
    if reply_to_ext is None or str(reply_to_ext).strip() == "":
        return None
    try:
        return int(str(reply_to_ext).strip())
    except ValueError:
        raise TelegramError(
            f"reply_to_ext {reply_to_ext!r} 不是 Telegram 的 message_id（整数）", kind="fatal"
        )


# ───────────────────────── MCP 接线 ─────────────────────────



def _call(fn: Callable[[], CallToolResult]) -> CallToolResult:
    """把 `TelegramError` 翻成契约的错误 JSON；别的异常不许变成 `retryable`。"""
    try:
        return fn()
    except TelegramError as e:
        return _err(e.kind, e.detail, need=e.need)
    except Exception as e:  # noqa: BLE001
        # 认不出来的错 ⇒ fatal（跟 McpAdapter 对「认不出来」的处理一致）
        return _err("fatal", f"legion-mail-telegram 内部错误：{type(e).__name__}: {e}")


def build_server(app: App) -> MCPServer:
    mcp = MCPServer(
        name="legion-mail-telegram",
        instructions=(
            "Telegram Bot 作为 legion 的一条 MCP 投递通道。"
            "四个工具：mail_status / mail_identity / mail_poll / mail_send。"
        ),
    )

    @mcp.tool(structured_output=False)
    def mail_status() -> CallToolResult:
        """此刻能不能收发：{ready, channel, detail, need?}"""
        return _call(lambda: _ok(app.status_payload()))

    @mcp.tool(structured_output=False)
    def mail_identity() -> CallToolResult:
        """上游账号的稳定标识：{identity}（Telegram bot id，换 token 会变）"""
        return _call(lambda: _ok(app.identity_payload()))

    @mcp.tool(structured_output=False)
    def mail_poll(cursor: str = "") -> CallToolResult:
        """从本地队里拉一批：入参 {cursor}（第一次是空串），返回 {items, next_cursor}"""
        return _call(lambda: _ok(app.poll_payload(cursor)))

    @mcp.tool(structured_output=False)
    def mail_send(
        message_id: str,
        to: str,
        subject: str = "",
        text: str = "",
        reply_to_ext: str | None = None,
        attachments: list[dict[str, Any]] | None = None,
    ) -> CallToolResult:
        """发一条（按 message_id 幂等）：返回 {external_id, sent_at}"""
        return _call(
            lambda: _ok(
                app.send_payload(
                    message_id=message_id,
                    to=to,
                    subject=subject,
                    text=text,
                    reply_to_ext=reply_to_ext,
                    attachments=attachments,
                )
            )
        )

    return mcp


def app_from_env() -> App:
    token = os.environ.get(BOT_TOKEN_ENV, "")
    return App(token=token, state=State())
