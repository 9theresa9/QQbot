import os

import nonebot
from nonebot.adapters.qq import Adapter


def setup(env_file=".env.prod"):
    os.umask(0o077)
    nonebot.init(_env_file=(env_file,))
    driver = nonebot.get_driver()
    cfg = driver.config
    bots = getattr(cfg, "qq_bots", [])
    if (
        len(bots) != 1
        or not bots[0].get("secret")
        or str(bots[0]["id"]) != str(getattr(cfg, "codex_app_id", ""))
    ):
        raise SystemExit("请配置单个 QQ_BOTS，应用 ID 应与 CODEX_APP_ID 一致")
    driver.register_adapter(Adapter)
    if not nonebot.load_plugin("nonebot_plugin_codex.plugin"):
        raise SystemExit("私聊插件加载失败")


if __name__ == "__main__":
    setup(os.environ.get("QQ_CODEX_ENV", ".env.prod"))
    nonebot.run()
