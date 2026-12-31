"""Manual check with the local Codex login. Sends two short prompts."""

import asyncio
from pathlib import Path
from tempfile import TemporaryDirectory

from nonebot_plugin_codex.client import Client


async def main():
    with TemporaryDirectory() as tmp:
        client = Client(Path(tmp), Path(tmp) / "thread")
        async with asyncio.timeout(120):
            a = await client.ask("请记住暗号 QUARTZ17，只回答 OK，不要调用工具。")
            b = await client.ask("上一条消息里的暗号是什么？仅回复暗号，不要调用工具。")
            if "OK" not in a or "QUARTZ17" not in b:
                raise RuntimeError("Unexpected response")
            print("Codex start + resume OK")


if __name__ == "__main__":
    asyncio.run(main())
