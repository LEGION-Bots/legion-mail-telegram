import asyncio
import os
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


async def main():
    env = dict(os.environ)
    env.pop("TELEGRAM_BOT_TOKEN", None)
    env["LEGION_MAIL_TELEGRAM_STATE"] = os.path.abspath("tmp_state_probe.json")
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "legion_mail_telegram"],
        env=env,
    )
    async with stdio_client(params) as (r, w):
        async with ClientSession(r, w) as s:
            await s.initialize()
            tools = await s.list_tools()
            print("TOOLS:", [t.name for t in tools.tools])
            res = await s.call_tool("mail_status", {})
            print("isError:", res.is_error, "text:", res.content[0].text)
            try:
                res = await s.call_tool("mail_poll", {"cursor": ""})
                print("poll isError:", res.is_error, "text:", res.content[0].text)
            except Exception as e:
                print("poll raised:", type(e).__name__, e)


asyncio.run(main())
