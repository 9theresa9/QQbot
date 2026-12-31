"""Create one local, app-specific challenge for the next unbound QQ bot."""

import os
import secrets
import sys
import time
from hashlib import sha256
from pathlib import Path

from nonebot_plugin_codex.pair import Pair
from nonebot_plugin_codex.shared import write

if __name__ == "__main__":
    os.umask(0o077)
    app = input("新 Bot 的 AppID：").strip()
    if not app.isdigit():
        sys.exit("AppID 格式无效")
    root = Path("data")
    root.mkdir(exist_ok=True, mode=0o700)
    pair = Pair(root, app)
    if pair.bound.exists():
        sys.exit("当前应用已经绑定，不覆盖原账号。")
    challenge = "/绑定 " + secrets.token_hex(10)
    write(
        pair.ticket,
        f"{int(time.time()) + 1800} " + sha256(challenge.encode()).hexdigest(),
    )
    print("仅发给指定机器人的私聊，30 分钟内有效。")
    print(challenge)
