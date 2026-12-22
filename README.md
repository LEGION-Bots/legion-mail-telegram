# legion-mail-telegram

**Telegram Bot 作为 legion 的一条 MCP 投递通道。**

满足 legion 的「MCP 邮件通道」契约（`legion` 仓 `docs/plans/1229-mcp-mail-channel.md` / #1229）的
一个 MCP server（stdio）。装进 legion 的 MCP 面板 → 填 bot token → 它就成了 `telegram` 通道，
legion 侧 **0 行改动**。

## 四个工具

| 工具 | 入参 | 返回 |
|---|---|---|
| `mail_status` | `{}` | `{"ready", "channel", "detail", "need"?}` |
| `mail_identity` | `{}` | `{"identity"}`（`bot<id>`，从 `getMe` 现算） |
| `mail_poll` | `{"cursor"}` | `{"items": [InboundItem], "next_cursor"}` |
| `mail_send` | `{"message_id", "to", "subject", "text", "reply_to_ext"?, "attachments"?}` | `{"external_id", "sent_at"}` |

失败时 `isError: true`，`content[0].text` = `{"kind": "not_ready|retryable|fatal", "detail", "need"?}`。
成功时 `content[0].text` = 上表那段 JSON。

## 配置（MCP 面板里填）

| 环境变量 | 必填 | 说明 |
|---|---|---|
| `TELEGRAM_BOT_TOKEN` | ✅ | @BotFather 给的 token。**凭据不进工具参数** —— 走 MCP 配置的 env |
| `LEGION_MAIL_TELEGRAM_STATE` | | 状态文件（本地队 + 游标 + 幂等表）。默认 `~/.legion-mail-telegram/state.json` |
| `LEGION_MAIL_TELEGRAM_API_BASE` | | 只在测试里用（指到本地 stub）。默认 `https://api.telegram.org` |

本地跑：

```bash
uv sync
TELEGRAM_BOT_TOKEN=123:abc uv run legion-mail-telegram   # stdio MCP server
```

## 地址

- 入站：`<chat_id>@telegram.local`（群组 chat_id 是负数，`-100123@telegram.local` 合法）
- `external_id`：`tg:<chat_id>:<message_id>`（入站、出站回执同一个形状）

## 游标怎么设计（契约义务 4）

**cursor 是本地队列里的序号（`seq`，十进制字符串），不是 Telegram 的 `update_id`。**

```
getUpdates(offset = 上一个 update_id + 1)     ← 后台线程，25s 长轮询
   ↓ 收到 update → 转成 InboundItem → 落进 state.json 的队列（seq 递增）→ 才推进 offset
mail_poll(cursor) → 队里 seq > cursor 的一批（最多 50 条）→ next_cursor = 这批最后一条的 seq
```

- `mail_poll` 返回那一刻**不销毁任何东西** —— legion 拿同一个 cursor 重拉，得到同一批
  （重复靠 legion 那边的 `(channel, external_id)` 唯一索引吃掉）。
- legion 下一次传来的 `cursor` 是它**已落库**的位置 ⇒ 我们才把 `seq <= cursor` 的清掉。
- `mail_poll` **不阻塞**（不调网络）—— 队里没有就立刻回 `{"items": [], "next_cursor": 原样}`。

## 四条义务落在哪

| 义务 | 落点 |
|---|---|
| 1. `mail_send` 按 `message_id` 幂等 | `state.sent[message_id]` 回执表，重投回同一个 `external_id` / `sent_at`，不再发 |
| 2. 未就绪要报错 | `mail_status.ready=false` 时 `mail_poll` / `mail_send` 直接回 `not_ready` 的 `isError` |
| 3. `external_id` 非空 | `tg:<chat_id>:<message_id>`（入站 + 出站回执） |
| 4. 游标只在 legion 落库后算数 | 见上一节：本地队 + seq 游标，`poll` 不推进、不删除 |

## 已知限制 / 没做的

- **`subject` 被忽略** —— Telegram 没有主题这个概念。
- **出站附件走 `sendDocument`**（不区分图片/文件；图片也是文档）。
- **多段发送的幂等**：一条消息 = 一段文字 + 若干文档，逐条发。中途崩了最坏会重复
  已经发出去的那几条（至少一次）。只发文字（最常见）时是严格幂等的。
- **入站附件**在 poller 收到时就换字节（`getFile` → 下载 → base64），单条 item 的附件
  base64 总量上限 4 MiB，超了 / 下载失败 ⇒ 该附件走 `unavailable`（不整批失败）。
- 只认 `message` 类 update（`edited_message` 等忽略，但会推进 offset）。

## 测试

```bash
uv run pytest -q     # 50 条：store / telegram 错误映射 / poller / server 四工具
```

另有 stdio 冒烟（起真进程、MCP ClientSession 走 `initialize` + `list_tools` + `call_tool`）：
`uv run python tmp_stdio_probe.py`。

## 发布（PyPI）

版本号的**单一真源是 `pyproject.toml`**（手动改，不用自动）。

```bash
uv version 0.2.0            # 改 pyproject.toml + uv.lock（一条命令，别手改）
git commit -am "chore: 0.2.0" && git push
git tag v0.2.0 && git push origin v0.2.0
```

两条 workflow，各管一段：

| workflow | 触发 | 干什么 |
|---|---|---|
| `release.yaml` | push tag `v*`（+ 手工 `workflow_dispatch`） | test → build → `uv publish --dry-run`，**不发布** |
| `publish.yaml` | Gitea Release `published`（只有这一个触发） | 版本闸 → build → `uv publish` |

顺序：**推 tag（预演绿）→ 在 Gitea 建 Release 并发布 → 真发**。
`publish.yaml` 有一道**硬闸**：Release 的 tag（去掉 `v`）必须等于 `pyproject.toml` 的 version，
不等就红在 build 之前（PyPI 版本不可撤回，别让它悄悄发错号）。

凭据：组织级 secret `PIPY_TOKEN`（`tachikoma-big-family` 下共用）。
