# legion-mail-telegram

**Connect a Telegram bot to legion as a mail channel — over MCP.**

English | [中文](README.zh-CN.md)

[![Install in legion](https://img.shields.io/badge/Install%20in%20legion-blue)](legion://mcp/install?json=%7B%22mcpServers%22%3A%7B%22telegram%22%3A%7B%22command%22%3A%22uvx%22%2C%22args%22%3A%5B%22legion-mail-telegram%22%5D%2C%22env%22%3A%7B%22TELEGRAM_BOT_TOKEN%22%3A%221234567890%3AAA-your-bot-token%22%7D%7D%7D%7D)

`legion-mail-telegram` is a small MCP server (stdio). Installed in legion's MCP settings with a
Telegram bot token, it shows up in legion as a `telegram` channel: messages people send to your bot
become incoming mail, and replies go back out through the same bot.

It needs **no changes to legion itself**: it implements the four fixed tools legion expects from any
mail-channel MCP server — `mail_status`, `mail_identity`, `mail_poll`, `mail_send`.

## What is legion?

legion is an agent platform. Its mail system exchanges messages with the outside world through
*channels*, and a channel can be an MCP server offering four tools with fixed names. This package is
such a server for Telegram. The contract itself — the four tool names and the guarantees listed
below — lives in the legion repository at `docs/plans/1229-mcp-mail-channel.md`.

## Install

You need [uv](https://docs.astral.sh/uv/) on the machine. The first start downloads the package.

Get a bot token from [@BotFather](https://t.me/BotFather) in Telegram: send `/newbot`, choose a
display name and a username (it must end in `bot`), then copy the token it replies with
(`1234567890:AA...`).

Add this server as an MCP server. Generic JSON form:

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

In legion's MCP panel, install with the same three fields: command `uvx`, argument
`legion-mail-telegram`, environment `TELEGRAM_BOT_TOKEN=<your token>`. To keep the token out of the
config file, put it in a secrets file (one line, the token only) and reference it as
`TELEGRAM_BOT_TOKEN=${secret:telegram_bot_token}` — the same way legion's other private MCP servers
are configured.

After the server starts, open your bot in Telegram (`@<the username you chose>`) and send it a
message. It should show up in legion as incoming mail from `<chat_id>@telegram.local`, and a reply
from legion should arrive in the same chat.

> The token is your bot's password: it belongs in the MCP server's environment, never in tool
> arguments. If it leaks, revoke it with `/revoke` in @BotFather and update the environment.

### Configuration

| Environment variable | Required | Meaning |
|---|---|---|
| `TELEGRAM_BOT_TOKEN` | yes | Token from @BotFather. |
| `LEGION_MAIL_TELEGRAM_STATE` | no | Path of the state file (local queue, cursor, send receipts). Default `~/.legion-mail-telegram/state.json`. |
| `LEGION_MAIL_TELEGRAM_API_BASE` | no | Override for `https://api.telegram.org`; only used by tests (points at a local stub). |

## The four tools

| Tool | Arguments | Returns |
|---|---|---|
| `mail_status` | none | `{"ready", "channel", "detail", "need"?}` — can we send and receive right now? `channel` is always `"telegram"`. |
| `mail_identity` | none | `{"identity"}` — the stable account id, `bot<id>` (bot id from Telegram's `getMe`). |
| `mail_poll` | `{"cursor"}` (`""` the first time) | `{"items": [InboundItem, ...], "next_cursor"}` |
| `mail_send` | `{"message_id", "to", "subject"?, "text"?, "reply_to_ext"?, "attachments"?}` | `{"external_id", "sent_at"}` — the delivery receipt |

On success, `content[0].text` is the JSON shown above. On failure, the tool returns
`isError: true` and `content[0].text` is `{"kind": "not_ready" | "retryable" | "fatal", "detail", "need"?}`.

### Inbound item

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
  "raw": {"...": "the original Telegram message object"}
}
```

An attachment whose bytes could not be fetched (too large, download failed) is still listed, as
`"bytes": {"kind": "unavailable", "reason": "...", "upstream": {"file_id": "...", "file_size": "..."}}` —
the whole message is never dropped because one file failed.

### Sending

- `to` must be `<chat_id>@telegram.local`. Group chat ids are negative (`-100123@telegram.local`).
- `reply_to_ext` is the Telegram `message_id` as a string (e.g. `"2"`), not a full `external_id`.
- `attachments` is a list of `{"path": "/abs/path", "name": "optional filename"}`. Each attachment is
  sent as a Telegram document (the file lands in the chat as a file, not as an inline photo).
  Files must exist on the machine running the server.
- If both `text` and `attachments` are given, the text goes first as one message, then one message
  per attachment. The receipt (`external_id`, `sent_at`) points at the first message sent.
- The result is **idempotent per `message_id`**: sending the same `message_id` again returns the
  stored receipt and does not call Telegram.

## Addresses and ids

| Thing | Shape |
|---|---|
| Inbound `from` | `<chat_id>@telegram.local` |
| `external_id` (inbound and outbound receipt) | `tg:<chat_id>:<message_id>` |
| `mail_identity` | `bot<bot id>` (e.g. `bot9137384654`) — the bot's Telegram id |

## How it works

```
Telegram Bot API
   │  getUpdates (long poll, 25 s) — a background thread inside the server
   ▼
background thread turns each message into an inbound item
   │  downloads attachments right away (Telegram file ids expire)
   ▼
state.json: local queue (items numbered with seq = 1, 2, 3 …) + upstream offset + send receipts
   │
   │  mail_poll(cursor)  — pure memory + file, never touches the network
   ▼
legion — stores items, deduplicating on (channel, external_id)
   │
   │  next call passes back the cursor it has stored
   ▼
queue prunes everything with seq <= cursor
```

### Why the cursor is a local number

The cursor is **not** Telegram's `update_id`. It is the `seq` of the last item you have stored
locally, as a decimal string.

- The background poller acknowledges Telegram updates immediately (`update_id + 1`), but keeps the
  content in its own queue first. That way, if legion crashes or restarts, calling `mail_poll` with
  the same cursor replays the same items.
- `mail_poll` never deletes anything. Only when legion passes back a cursor — meaning "I have this
  stored" — are items at or below that cursor pruned.
- `mail_poll` returns at most 50 items per call; `next_cursor` is the seq of the last item of that
  batch (so a truncated batch continues from where it stopped).
- If the queue is empty it answers immediately with `{"items": [], "next_cursor": <unchanged>}` —
  it never blocks waiting for new mail.

### State file

`~/.legion-mail-telegram/state.json` (override with `LEGION_MAIL_TELEGRAM_STATE`):

| Field | Meaning |
|---|---|
| `upstream_offset` | Next Telegram `update_id` to ask for |
| `next_seq` | Last seq handed to a queued item |
| `queue` | Items not yet confirmed stored by legion |
| `sent` | `message_id → {external_id, sent_at}` receipts (last 2000 kept) |
| `last_error` | Last polling error, `null` when healthy |

Written atomically (temp file + rename). A corrupt file is moved aside to `state.json.corrupt`
rather than being silently treated as empty.

### Error mapping

| Telegram reply | `kind` | `need` |
|---|---|---|
| 401 (token invalid or revoked) | `not_ready` | `reauth` |
| 409 (another poller is consuming this bot's updates) | `fatal` | — |
| 429 / 5xx / network error / timeout | `retryable` | — |
| Other 4xx (chat not found, bot blocked, …) | `fatal` | — |

Anything unrecognised becomes `fatal` (never silently `retryable`). If `TELEGRAM_BOT_TOKEN` is
missing, `mail_status` reports `ready: false` with `need: "config"`, and `mail_poll` / `mail_send`
answer `not_ready`.

## Known limitations

- **`subject` is ignored** — Telegram has no subject concept.
- **Outgoing attachments go through `sendDocument`** — every file, images included, arrives as a
  document rather than an inline photo.
- **Multi-part sends are at-least-once** — one logical message is a text message plus N document
  messages sent one after another. If the server dies midway, the already-sent parts may be sent
  again on retry. Plain text messages are strictly idempotent.
- **Incoming attachments are fetched at poll time** and capped at 4 MiB of base64 per inbound item.
  Over the cap, or a failed download, marks that attachment `unavailable` (never the whole message).
- **Only `message` updates are used** (`edited_message` and the like are ignored but do advance the
  offset).

## Development

```bash
uv sync --dev
uv run pytest -q            # 51 tests: store / Telegram error mapping / poller / server tools
TELEGRAM_BOT_TOKEN=123:abc uv run legion-mail-telegram   # run the stdio MCP server
uv run python tmp_stdio_probe.py   # smoke test: real process, MCP handshake, list_tools, call_tool
```

Source layout:

| File | Responsibility |
|---|---|
| `src/legion_mail_telegram/server.py` | The four tools, argument validation, MCP wiring |
| `src/legion_mail_telegram/poller.py` | Background `getUpdates` thread, Telegram message → inbound item, attachment download |
| `src/legion_mail_telegram/store.py` | `state.json`: queue, cursor, send receipt table |
| `src/legion_mail_telegram/telegram.py` | Minimal Telegram Bot API client and error classification |
| `src/legion_mail_telegram/__main__.py` | Entry point: start poller, run the stdio MCP server |
| `tests/` | Unit tests, plus `tests/test_e2e_stub.py` (real HTTP against a local fake Telegram API) |

## Publishing (PyPI)

The version number has **one source of truth: `pyproject.toml`**. Bump it with `uv version`
(which updates `uv.lock` too — do not edit by hand):

```bash
uv version 0.2.0
git commit -am "chore: 0.2.0" && git push
git tag v0.2.0 && git push origin v0.2.0
```

Two workflows handle the rest:

| Workflow | Trigger | What it does |
|---|---|---|
| `release.yaml` | push tag `v*` (and manual `workflow_dispatch`) | tests → build → `uv publish --dry-run`, **does not publish** |
| `publish.yaml` | Gitea release `published` (the only trigger) | version gate → build → `uv publish` |

Order: **push the tag (dry run goes green) → create and publish a Gitea release → the package is
published**. `publish.yaml` has a hard gate: the release tag (without the leading `v`) must equal
the version in `pyproject.toml`, or the job fails before building. Version numbers on PyPI cannot be
taken back, so a typo must never reach a publish.

Credential: organization secret `PIPY_TOKEN`.

## License

MIT — see [LICENSE](LICENSE).
