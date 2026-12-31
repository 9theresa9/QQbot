"""Open the authorized group's shared thread on this computer."""

import asyncio
import json
import os
from pathlib import Path

from dotenv import dotenv_values

from nonebot_plugin_codex.groups import Groups
from nonebot_plugin_codex.native import connect
from nonebot_plugin_codex.pair import Pair


def current_group():
    data = Path(__file__).resolve().parent / "data"
    config = dotenv_values(os.environ["QQ_SOURCE_ENV"], interpolate=False)
    if config.get("CODEX_GROUPS", "").lower() != "true":
        raise SystemExit("此实例未开启群聊。")
    app = str(json.loads(config["QQ_BOTS"])[0]["id"])
    owner = Pair(data, app).owner()
    groups = Groups(data, app, owner)
    if not owner or not groups.allowed:
        raise SystemExit("请先在 QQ 群申请并由主人私聊授权。")
    return groups.group_client()


async def main():
    os.umask(0o077)
    client = current_group()
    if not client.state.exists():
        raise SystemExit("请先在群里 @机器人 发送一条普通消息，再打开群会话。")
    # Keep the validated thread loaded while the TUI connects to the same daemon.
    async with connect(group=True) as rpc:
        tid = await client.attach(rpc)
        print("正在打开 QQ 群聊。电脑端内容会进入群聊上下文，请勿输入私密信息。", flush=True)
        proc = await asyncio.create_subprocess_exec(
            "codex", "resume", "--remote", "unix://", "--ask-for-approval", "never",
            tid, cwd=client.cwd,
        )
        return await proc.wait()


if __name__ == "__main__":
    try:
        raise SystemExit(asyncio.run(main()))
    except (RuntimeError, OSError, KeyError, ValueError, TimeoutError) as exc:
        raise SystemExit(f"未能打开 QQ 群聊，请检查本机 Codex 服务和配置。{exc}") from None
