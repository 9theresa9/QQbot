"""Exercise two clients against one disposable daemon thread."""

import asyncio
from pathlib import Path
from tempfile import TemporaryDirectory

from nonebot_plugin_codex.native import Native, connect


async def main():
    with TemporaryDirectory() as tmp:
        root = Path(tmp)
        async with connect() as first:
            info = await first.call(
                "thread/start",
                cwd=tmp,
                ephemeral=False,
                sandbox="read-only",
                approvalPolicy="never",
            )
            tid = info["thread"]["id"]
            (root / "primary").write_text(tid)
            native = Native(root, root)
            turn = (
                await first.call(
                    "turn/start",
                    threadId=tid,
                    input=[
                        {
                            "type": "text",
                            "text": "记住暗号 FJORD481。只回答 OK，不要调用工具。",
                        }
                    ],
                )
            )["turn"]["id"]
            busy = await native.ask("此消息不应进入忙碌会话")
            print("busy guard", "未提交" in busy, flush=True)
            assert "未提交" in busy
            await first.answer(tid, turn)
            await asyncio.sleep(0.5)

            async def observe():
                import json

                while True:
                    msg = json.loads(await first.ws.recv())
                    if (
                        msg.get("method") == "turn/started"
                        and msg["params"]["threadId"] == tid
                    ):
                        return await first.answer(tid, msg["params"]["turn"]["id"])

            result, observed = await asyncio.gather(
                native.ask("只说刚才约定的暗号，不要调用工具。"), observe()
            )
            print("context", "FJORD481" in result, "both clients", result == observed)
            assert "FJORD481" in result and result == observed
            await first.call("thread/archive", threadId=tid)


if __name__ == "__main__":
    asyncio.run(asyncio.wait_for(main(), 60))
