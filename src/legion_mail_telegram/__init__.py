"""legion-mail-telegram —— Telegram Bot 作为 legion 的一条 MCP 投递通道。

契约：`legion` 仓 `docs/plans/1229-mcp-mail-channel.md`（#1229）。
启动：`legion-mail-telegram`（stdio MCP server）。
凭据：环境变量 `TELEGRAM_BOT_TOKEN`（MCP 配置里填，不进工具参数）。
状态：默认 `~/.legion-mail-telegram/state.json`，可用 `LEGION_MAIL_TELEGRAM_STATE` 改。
"""

from .server import CHANNEL, App, build_server, app_from_env

__all__ = ["CHANNEL", "App", "build_server", "app_from_env"]
