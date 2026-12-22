"""Telegram Bot API 的最小客户端（只碰协议层，不碰编排）。

凭据：token 从环境变量 `TELEGRAM_BOT_TOKEN` 来（MCP 配置里 `${secret:...}` 展开的），
**不进任何工具参数** —— 契约里「凭据不进契约」那条。

错误分三档，跟契约的错误形状对齐（`kind ∈ {not_ready, retryable, fatal}`）：

| 上游 | kind | need |
|---|---|---|
| 401（token 被撤 / 无效） | not_ready | reauth |
| 409（另一个 poller 在吃这个 bot 的 updates） | fatal | — |
| 429 / 5xx / 网络错 / 超时 | retryable | — |
| 其它 4xx（chat 不存在、被拉黑…） | fatal | — |
"""

from __future__ import annotations

import os
from typing import Any

import httpx

API_BASE = "https://api.telegram.org"


class TelegramError(Exception):
    """一次 Telegram API 调用的失败。`kind` 直接对应契约里的三档。"""

    def __init__(
        self,
        detail: str,
        *,
        kind: str = "retryable",
        need: str = "reauth",
        code: int | None = None,
        retry_after: int | None = None,
    ) -> None:
        super().__init__(detail)
        self.detail = detail
        self.kind = kind
        self.need = need
        self.code = code
        self.retry_after = retry_after

    def contract_payload(self) -> dict[str, Any]:
        """契约里 `isError` 的那段 JSON。"""
        out: dict[str, Any] = {"kind": self.kind, "detail": self.detail}
        if self.kind == "not_ready":
            out["need"] = self.need
        return out


class TelegramClient:
    """`https://api.telegram.org/bot<token>/<method>` 的同步薄封装。"""

    def __init__(
        self,
        token: str,
        *,
        base_url: str | None = None,
        timeout: float = 30.0,
        http: httpx.Client | None = None,
    ) -> None:
        self.token = token
        self.base = (
            base_url
            or os.environ.get("LEGION_MAIL_TELEGRAM_API_BASE")
            or API_BASE
        ).rstrip("/")
        self._timeout = timeout
        self._http = http or httpx.Client(timeout=timeout)

    # ───────────────────────── 底层 ─────────────────────────

    def _url(self, method: str) -> str:
        return f"{self.base}/bot{self.token}/{method}"

    def _json(self, method: str, payload: dict[str, Any], *, timeout: float) -> Any:
        try:
            resp = self._http.post(self._url(method), json=payload, timeout=timeout)
        except httpx.HTTPError as e:
            raise TelegramError(f"{method} 网络错误：{e}", kind="retryable") from e
        try:
            data = resp.json()
        except ValueError as e:
            raise TelegramError(
                f"{method} 回了非 JSON（HTTP {resp.status_code}）", kind="retryable"
            ) from e
        return self._unwrap(method, data, resp.status_code)

    def _multipart(
        self,
        method: str,
        fields: dict[str, Any],
        files: dict[str, Any],
        *,
        timeout: float,
    ) -> Any:
        try:
            resp = self._http.post(
                self._url(method), data=fields, files=files, timeout=timeout
            )
        except httpx.HTTPError as e:
            raise TelegramError(f"{method} 网络错误：{e}", kind="retryable") from e
        try:
            data = resp.json()
        except ValueError as e:
            raise TelegramError(
                f"{method} 回了非 JSON（HTTP {resp.status_code}）", kind="retryable"
            ) from e
        return self._unwrap(method, data, resp.status_code)

    @staticmethod
    def _unwrap(method: str, data: Any, status_code: int) -> Any:
        if isinstance(data, dict) and data.get("ok"):
            return data.get("result")
        code: int | None = None
        desc = ""
        retry_after: int | None = None
        if isinstance(data, dict):
            code = data.get("error_code")
            desc = str(data.get("description") or "")
            params = data.get("parameters") or {}
            if isinstance(params, dict) and params.get("retry_after") is not None:
                try:
                    retry_after = int(params["retry_after"])
                except (TypeError, ValueError):
                    retry_after = None
        if code is None:
            code = status_code
        if code == 401:
            raise TelegramError(
                f"token 被 Telegram 拒了（401）：{desc} —— 去 @BotFather 重新拿一个填进 MCP 配置",
                kind="not_ready",
                need="reauth",
                code=code,
            )
        if code == 409:
            raise TelegramError(
                f"409 Conflict：{desc} —— 同一个 bot token 被另一个进程在 getUpdates（只允许一个 poller）",
                kind="fatal",
                code=code,
            )
        if code == 429:
            raise TelegramError(
                f"429 限流：{desc}", kind="retryable", code=code, retry_after=retry_after
            )
        if code and code >= 500:
            raise TelegramError(f"Telegram {code}：{desc}", kind="retryable", code=code)
        raise TelegramError(f"{method} 被拒（{code}）：{desc}", kind="fatal", code=code)

    # ───────────────────────── 读 ─────────────────────────

    def get_me(self) -> dict[str, Any]:
        """`getMe` —— identity 从这儿现算（换 token 之后会变）。"""
        return self._json("getMe", {}, timeout=self._timeout)

    def get_updates(self, offset: int, *, timeout_secs: int = 25) -> list[dict[str, Any]]:
        """长轮询 `getUpdates`。`offset = 0` 是「从头」，我们一般传 `update_id + 1`。"""
        payload: dict[str, Any] = {
            "offset": offset,
            "timeout": timeout_secs,
            "allowed_updates": ["message"],
        }
        # httpx 的 timeout 要比长轮询本身长，不然每 25 秒自己断一次
        res = self._json("getUpdates", payload, timeout=timeout_secs + 15)
        if not isinstance(res, list):
            return []
        return res

    def get_file(self, file_id: str) -> dict[str, Any]:
        return self._json("getFile", {"file_id": file_id}, timeout=self._timeout)

    def download_file(self, file_path: str) -> bytes:
        """`https://api.telegram.org/file/bot<token>/<file_path>` —— GET。"""
        url = f"{self.base}/file/bot{self.token}/{file_path}"
        try:
            resp = self._http.get(url, timeout=self._timeout)
        except httpx.HTTPError as e:
            raise TelegramError(f"下载 {file_path} 网络错误：{e}", kind="retryable") from e
        if resp.status_code != 200:
            raise TelegramError(
                f"下载 {file_path} 失败（HTTP {resp.status_code}）", kind="retryable"
            )
        return resp.content

    # ───────────────────────── 写 ─────────────────────────

    def send_message(
        self,
        chat_id: int | str,
        text: str,
        *,
        reply_to_message_id: int | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {"chat_id": chat_id, "text": text}
        if reply_to_message_id is not None:
            payload["reply_to_message_id"] = reply_to_message_id
        return self._json("sendMessage", payload, timeout=self._timeout)

    def send_document(
        self,
        chat_id: int | str,
        path: str,
        *,
        filename: str | None = None,
        reply_to_message_id: int | None = None,
    ) -> dict[str, Any]:
        fields: dict[str, Any] = {"chat_id": str(chat_id)}
        if reply_to_message_id is not None:
            fields["reply_to_message_id"] = str(reply_to_message_id)
        name = filename or os.path.basename(path)
        with open(path, "rb") as fh:
            files = {"document": (name, fh)}
            return self._multipart("sendDocument", fields, files, timeout=120.0)
