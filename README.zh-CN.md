# legion-mail-telegram

**把 Telegram Bot 接进 legion，作为一条邮件通道 —— 通过 MCP。**

[English](README.md) | 中文

[![在 legion 中安装](https://img.shields.io/badge/%E5%9C%A8%20legion%20%E4%B8%AD%E5%AE%89%E8%A3%85-blue)](legion://mcp/install?json=%7B%22mcpServers%22%3A%7B%22telegram%22%3A%7B%22command%22%3A%22uvx%22%2C%22args%22%3A%5B%22legion-mail-telegram%22%5D%2C%22env%22%3A%7B%22TELEGRAM_BOT_TOKEN%22%3A%221234567890%3AAA-your-bot-token%22%7D%7D%7D%7D)

`legion-mail-telegram` 是一个很小的 MCP server（stdio）。在 legion 的 MCP 设置里装上它、填一个
Telegram bot token，legion 里就多了一条 `telegram` 通道：别人发给这个 bot 的消息会变成进来的信，
回信则通过同一个 bot 发回去。

**legion 本身不需要改任何代码**：它实现了 legion 对「邮件通道类 MCP server」约定的四个固定工具 ——
`mail_status`、`mail_identity`、`mail_poll`、`mail_send`。

## legion 是什么

legion 是一个 agent 平台。它的邮件系统通过*通道*和外部世界交换消息，而一条通道可以是一个提供
四个固定名字工具的 MCP server。本包就是 Telegram 的这样一个 server。约定本身（四个工具名和下面列的
几条保证）在 legion 仓库的 `docs/plans/1229-mcp-mail-channel.md`。

## 安装

机器上需要装好 [uv](https://docs.astral.sh/uv/)。第一次启动时会自动下载本包。

在 Telegram 里找 [@BotFather](https://t.me/BotFather) 拿 bot token：发 `/newbot`，取一个显示名和一个
以 `bot` 结尾的用户名，然后把它回的 token（`1234567890:AA...` 这种）记下来。

把这个 server 加成 MCP server。通用 JSON 写法：

```json
{
  "mcpServers": {
    "telegram": {
      "command": "uvx",
      "args": ["legion-mail-telegram"],
      "env": {
        "TELEGRAM_BOT_TOKEN": "1234567890:AA-your-bot-token"
      }
    }
  }
}
```

在 legion 的 MCP 面板里装，就填同样三样：command `uvx`、参数 `legion-mail-telegram`、环境变量
`TELEGRAM_BOT_TOKEN=<你的 token>`。不想让 token 落在配置文件里，就把它单写成一个只含一行 token 的
secrets 文件，环境变量写 `TELEGRAM_BOT_TOKEN=${secret:telegram_bot_token}` —— 跟 legion 其他私人
MCP server 的配法一样。

server 起来之后，在 Telegram 里打开你的 bot（`@<你起的用户名>`）给它发一句话。它应当以
`<chat_id>@telegram.local` 的来信出现在 legion 里，而 legion 的回信要落回同一个聊天。

> token 就是这个 bot 的密码：放在 MCP server 的环境变量里，**不要**放进工具参数。万一漏了，去
> @BotFather 用 `/revoke` 撤销并换一个新的。

### 配置项

| 环境变量 | 必填 | 含义 |
|---|---|---|
| `TELEGRAM_BOT_TOKEN` | 是 | @BotFather 给的 token。 |
| `LEGION_MAIL_TELEGRAM_STATE` | 否 | 状态文件的路径（本地队列、游标、发送回执）。默认 `~/.legion-mail-telegram/state.json`。 |
| `LEGION_MAIL_TELEGRAM_API_BASE` | 否 | 覆盖 `https://api.telegram.org`；只在测试里用（指向本地假服务）。 |

## 四个工具

| 工具 | 入参 | 返回 |
|---|---|---|
| `mail_status` | 无 | `{"ready", "channel", "detail", "need"?}` —— 此刻能不能收发；`channel` 恒为 `"telegram"`。 |
| `mail_identity` | 无 | `{"identity"}` —— 账号的稳定标识 `bot<id>`（bot id 来自 Telegram 的 `getMe`）。 |
| `mail_poll` | `{"cursor"}`（第一次传 `""`） | `{"items": [InboundItem, ...], "next_cursor"}` |
| `mail_send` | `{"message_id", "to", "subject"?, "text"?, "reply_to_ext"?, "attachments"?}` | `{"external_id", "sent_at"}` —— 投递回执 |

成功时 `content[0].text` 就是上表那段 JSON；失败时 `isError: true`，`content[0].text` 是
`{"kind": "not_ready" | "retryable" | "fatal", "detail", "need"?}`。

### 入站条目（InboundItem）

```json
{
  "external_id": "tg:9100560193:2",
  "from": "9100560193@telegram.local",
  "from_name": "@someone",
  "subject": "",
  "text": "hello",
  "timestamp": "2026-12-22T05:46:05Z",
  "reply_to": "1",
  "attachments": [
    {
      "external_ref": "AgACAgEAAxkBAA...",
      "bytes": {"kind": "base64", "data": "..."},
      "filename": "photo.jpg",
      "mime": "image/jpeg",
      "transcript": null
    }
  ],
  "raw": {"...": "原始 Telegram message 对象"}
}
```

附件字节拿不到（太大、下载失败）时，附件仍然列出来，只是变成
`"bytes": {"kind": "unavailable", "reason": "...", "upstream": {"file_id": "...", "file_size": "..."}}` ——
不会因为一个文件失败就把整条消息丢掉。

### 发信

- `to` 必须是 `<chat_id>@telegram.local`；群组的 chat id 是负数（`-100123@telegram.local`）。
- `reply_to_ext` 是 Telegram 的 `message_id` 字符串（比如 `"2"`），不是完整的 `external_id`。
- `attachments` 是 `[{"path": "/绝对路径", "name": "可选的显示文件名"}]`。每个附件都作为 Telegram
  文档发出（对方收到的是文件，不是内嵌照片）。文件必须在跑 server 的那台机器上存在。
- `text` 和 `attachments` 同时给：文字先作为一条发出，然后每个附件各一条。回执（`external_id`、
  `sent_at`）指向第一条发出去的消息。
- 按 `message_id` **幂等**：同一个 `message_id` 再发一次，直接返回存着的回执，不再调 Telegram。

## 地址与 id

| 项 | 形状 |
|---|---|
| 入站 `from` | `<chat_id>@telegram.local` |
| `external_id`（入站与出站回执） | `tg:<chat_id>:<message_id>` |
| `mail_identity` | `bot<bot id>`（如 `bot9137384654`）—— bot 的 Telegram id |

## 怎么工作的

```
Telegram Bot API
   │  getUpdates（长轮询 25s）—— server 进程里的一个后台线程
   ▼
后台线程把每条消息转成入站条目
   │  附件在那一刻就下载好（Telegram 的 file id 会过期）
   ▼
state.json：本地队列（条目按 seq 编号 1, 2, 3 …）+ 上游 offset + 发送回执表
   │
   │  mail_poll(cursor) —— 只读内存 + 文件，不碰网络
   ▼
legion —— 把条目落库，按 (channel, external_id) 去重
   │
   │  下一次调用带回它已落库的 cursor
   ▼
队列清掉 seq <= cursor 的条目
```

### 游标为什么是本地序号

游标**不是** Telegram 的 `update_id`，而是「你已经落库的最后一条」的 `seq`（十进制字符串）。

- 后台线程立刻确认 Telegram 的 update（`update_id + 1`），但先把内容存进自己的队列。这样 legion
  崩了或重启，拿同一个 cursor 再调 `mail_poll`，还能拿到同一批条目。
- `mail_poll` 不删除任何东西。只有 legion 把 cursor 传回来（意思是「这些我已落库」），才清掉
  小于等于该 cursor 的条目。
- 单次 `mail_poll` 最多回 50 条，`next_cursor` 是这一批最后一条的 seq（被截断就从断点接着来）。
- 队列空时立刻返回 `{"items": [], "next_cursor": <原样>}` —— 绝不阻塞等新信。

### 状态文件

`~/.legion-mail-telegram/state.json`（可用 `LEGION_MAIL_TELEGRAM_STATE` 改路径）：

| 字段 | 含义 |
|---|---|
| `upstream_offset` | 下次向 Telegram 要的 `update_id` |
| `next_seq` | 已经发给队列条目的最大 seq |
| `queue` | 还没被 legion 确认落库的条目 |
| `sent` | `message_id → {external_id, sent_at}` 回执表（保留最近 2000 条） |
| `last_error` | 最近一次轮询错误，正常时为 `null` |

原子落盘（临时文件 + 改名）。文件坏了会被挪成 `state.json.corrupt`，而不是悄悄当空状态处理。

### 错误映射

| Telegram 的回应 | `kind` | `need` |
|---|---|---|
| 401（token 无效 / 已撤销） | `not_ready` | `reauth` |
| 409（另一个 poller 在吃这个 bot 的 updates） | `fatal` | — |
| 429 / 5xx / 网络错 / 超时 | `retryable` | — |
| 其它 4xx（chat 不存在、被拉黑…） | `fatal` | — |

认不出来的错一律算 `fatal`（绝不悄悄变成 `retryable`）。没配 `TELEGRAM_BOT_TOKEN` 时，
`mail_status` 返回 `ready: false` 加 `need: "config"`，`mail_poll` / `mail_send` 回 `not_ready`。

## 已知限制

- **`subject` 被忽略** —— Telegram 没有主题这个概念。
- **出站附件走 `sendDocument`** —— 所有文件（包括图片）到对方那里都是文档，不是内嵌照片。
- **多段发送是「至少一次」** —— 一条逻辑消息 = 一段文字 + N 条文档，逐条发。server 中途挂了，
  重试时已经发出去的那几条可能再发一遍。只发文字（最常见）时是严格幂等的。
- **入站附件在轮询那一刻就取字节**，单条入站消息的附件 base64 总量上限 4 MiB。超限或下载失败，
  只有那个附件标成 `unavailable`（整条消息不丢）。
- **只处理 `message` 类 update**（`edited_message` 等被忽略，但会推进 offset）。

## 开发

```bash
uv sync --dev
uv run pytest -q            # 51 条：store / Telegram 错误映射 / poller / server 四个工具
TELEGRAM_BOT_TOKEN=123:abc uv run legion-mail-telegram   # 跑 stdio MCP server
uv run python tmp_stdio_probe.py   # 冒烟：起真进程、MCP 握手、list_tools、call_tool
```

源码结构：

| 文件 | 职责 |
|---|---|
| `src/legion_mail_telegram/server.py` | 四个工具、参数校验、MCP 接线 |
| `src/legion_mail_telegram/poller.py` | 后台 `getUpdates` 线程、Telegram 消息 → 入站条目、附件下载 |
| `src/legion_mail_telegram/store.py` | `state.json`：队列、游标、发送回执表 |
| `src/legion_mail_telegram/telegram.py` | Telegram Bot API 的最小客户端与错误分类 |
| `src/legion_mail_telegram/__main__.py` | 入口：拉起 poller，运行 stdio MCP server |
| `tests/` | 单测，外加 `tests/test_e2e_stub.py`（真 HTTP 打本地假 Telegram API） |

## 发布（PyPI）

版本号**只有一个真源：`pyproject.toml`**。用 `uv version` 改（它会一起改 `uv.lock`，别手改）：

```bash
uv version 0.2.0
git commit -am "chore: 0.2.0" && git push
git tag v0.2.0 && git push origin v0.2.0
```

两条 workflow 各管一段：

| workflow | 触发 | 干什么 |
|---|---|---|
| `release.yaml` | 推 tag `v*`（+ 手工 `workflow_dispatch`） | 测试 → 构建 → `uv publish --dry-run`，**不发布** |
| `publish.yaml` | Gitea Release `published`（只有这一个触发） | 版本闸 → 构建 → `uv publish` |

顺序：**推 tag（预演绿）→ 在 Gitea 建 Release 并发布 → 包真的上了 PyPI**。`publish.yaml` 有一道硬闸：
Release 的 tag（去掉开头的 `v`）必须等于 `pyproject.toml` 里的 version，不等就在构建之前失败。
PyPI 的版本号收不回来，所以打错号绝不能走到发布。

凭据：组织级 secret `PIPY_TOKEN`。

## 许可证

MIT，见 [LICENSE](LICENSE)。
