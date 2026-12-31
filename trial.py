"""Single-user QQ gateway. No credentials copied to disk."""

import asyncio
import json
import os
import signal
import time
from pathlib import Path

import nonebot
from dotenv import dotenv_values
from nonebot.adapters.qq import Adapter
from nonebot.adapters.qq.config import Intents


def main():
    os.umask(0o077)
    path = Path("data")
    path.mkdir(mode=0o700, exist_ok=True)
    status = path / "status"
    status.write_text("starting")
    config = dotenv_values(os.environ["QQ_SOURCE_ENV"], interpolate=False)
    bot = json.loads(config["QQ_BOTS"])[0]
    cwd = (
        os.environ.get("CODEX_CWD")
        or config.get("CODEX_CWD")
        or str(Path.home() / "workspace")
    )
    owner_name = (
        os.environ.get("CODEX_OWNER_NAME") or config.get("CODEX_OWNER_NAME") or "17"
    )
    intents = dict.fromkeys(Intents.model_fields, False)
    intents["c2c_group_at_messages"] = True
    nonebot.init(
        driver="~none+~httpx+~websockets",
        log_level="WARNING",
        qq_bots=[
            {
                "id": bot["id"],
                "secret": bot["secret"],
                "intent": intents,
                "use_websocket": True,
            }
        ],
        qq_verify_webhook=True,
        codex_app_id=bot["id"],
        codex_owner="PAIR",
        codex_cwd=str(Path(cwd).expanduser().resolve(strict=True)),
        codex_owner_name=owner_name,
        codex_groups=config.get("CODEX_GROUPS", "").lower() == "true",
        codex_group_require_at=(config.get("CODEX_GROUP_REQUIRE_AT") or "").strip().lower() == "true",
        codex_markdown=True,
    )
    driver = nonebot.get_driver()
    driver.register_adapter(Adapter)
    if not nonebot.load_plugin("nonebot_plugin_codex.plugin"):
        raise SystemExit(1)

    # The adapter can return from gateway discovery without exiting the process.
    # Let systemd retry if neither startup nor a reconnect succeeds.
    lost_since = time.monotonic()
    watchdog = None

    async def monitor():
        while True:
            await asyncio.sleep(15)
            if lost_since is not None and time.monotonic() - lost_since >= 120:
                status.write_text("offline-timeout")
                os.kill(os.getpid(), signal.SIGTERM)
                return

    @driver.on_startup
    async def startup():
        nonlocal watchdog
        watchdog = asyncio.create_task(monitor())

    @driver.on_shutdown
    async def shutdown():
        if watchdog:
            watchdog.cancel()

    @driver.on_bot_connect
    async def connected():
        nonlocal lost_since
        lost_since = None
        status.write_text("connected " + str(int(time.time())))

    @driver.on_bot_disconnect
    async def disconnected():
        nonlocal lost_since
        lost_since = time.monotonic()
        status.write_text("disconnected")

    nonebot.run()


if __name__ == "__main__":
    main()
