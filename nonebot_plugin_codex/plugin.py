import asyncio
from functools import partial
from hashlib import sha256
from pathlib import Path

from nonebot import get_driver, logger, on_message
from nonebot.adapters.qq import (
    Bot,
    C2CMessageCreateEvent,
    GroupAtMessageCreateEvent,
    GroupMessageCreateEvent,
    MessageSegment,
)
from nonebot.adapters.qq.exception import (
    ActionFailed,
    RateLimitException,
    UnauthorizedException,
)

from .backend import Backend, Subscription
from .chat import Chat
from .client import Client
from .groups import Groups
from .owner_controls import list_sessions as session_index
from .pair import Pair
from .project import Project
from .workbench import Workbench

cfg = get_driver().config
app = str(getattr(cfg, "codex_app_id", "")).strip()
owner = str(getattr(cfg, "codex_owner", "")).strip()
owner_name = str(getattr(cfg, "codex_owner_name", "17")).strip()
if (
    not owner_name
    or len(owner_name) > 40
    or any(ord(c) < 32 or c in "【】" for c in owner_name)
):
    raise ValueError("CODEX_OWNER_NAME 必须是 1 到 40 字的单行显示名")
if not app or not owner or not cfg.qq_verify_webhook:
    raise ValueError("请设置 CODEX_APP_ID、CODEX_OWNER 并开启 QQ_VERIFY_WEBHOOK")
key = sha256(f"{app}:{owner}".encode()).hexdigest()
pair = None
if owner == "PAIR":
    data = Path("data").resolve()
    data.mkdir(exist_ok=True, mode=0o700)
    pair = Pair(data, app)
    owner = pair.owner()
    key = "personal-thread"
client: Backend = Client(
    Path(cfg.codex_cwd).resolve(strict=True),
    Path("data").resolve() / key,
    owner_name=owner_name,
)
list_sessions = partial(session_index, sessions=client)
chat = Chat(client, app, owner, owner_name)
if pair and (pair.directory / "project.json").is_file():
    chat.project = Project(pair.directory / "project.json")
groups_enabled = pair is not None and getattr(cfg, "codex_groups", False) is True
group_require_at = str(getattr(cfg, "codex_group_require_at", False)).strip().lower() == "true"


def configure_owner():
    """启动和首次绑定共用同一份本人工作台与群聊配置。"""
    if not pair or not chat.owner:
        return None
    if chat.workbench is None:
        owner_key = sha256(f"{app}:{chat.owner}".encode()).hexdigest()
        projects = pair.directory / f"workbench-{owner_key}.json"
        if projects.is_file():
            chat.workbench = Workbench(projects, backend=client)
    if groups_enabled:
        return Groups(pair.directory, app, chat.owner, chat.workbench, require_at=group_require_at)
    return None


groups = configure_owner()
group_task = None


def linked_group():
    if groups and groups.personal and any(
        sender == groups.personal for _, sender in groups.allowed.values()
    ):
        return groups.group_client()
    return None


async def keep_group_loaded(interval=5):
    while True:
        client = linked_group()
        if isinstance(client, Subscription):
            try:
                await client.hold(lambda: linked_group() is client, interval)
            except FileNotFoundError:
                pass  # /新对话 removes the pointer until the next QQ message.
            except (OSError, RuntimeError, ValueError, KeyError, TypeError) as exc:
                logger.warning("群聊会话连接中断，将重试 ({})", type(exc).__name__)
        await asyncio.sleep(interval)


@get_driver().on_startup
async def start_group_subscription():
    global group_task
    if groups_enabled:
        group_task = asyncio.create_task(keep_group_loaded())


@get_driver().on_shutdown
async def stop_group_subscription():
    global group_task
    if group_task:
        group_task.cancel()
        await asyncio.gather(group_task, return_exceptions=True)
        group_task = None


async def mine(bot: Bot, event: C2CMessageCreateEvent) -> bool:
    if not isinstance(event, C2CMessageCreateEvent):
        return False
    sender = event.get_user_id()
    if bot.bot_info.id != app or not sender:
        return False
    if pair and not chat.owner:
        return event.get_plaintext().strip().startswith("/绑定 ")
    return chat.allowed(bot.bot_info.id, sender)


matcher = on_message(rule=mine, priority=5, block=True)


async def reply(bot, event, text, markdown=True):
    if markdown:
        try:
            await bot.send(event, MessageSegment.markdown(text))
            return
        except (RateLimitException, UnauthorizedException):
            raise
        except ActionFailed as exc:
            if exc.status_code not in (400, 403, 422):
                raise
            logger.warning("QQ Markdown 被拒绝，改发文本，错误码 {}", exc.code)
    await bot.send(event, MessageSegment.text(text))


@matcher.handle()
async def receive(bot: Bot, event: C2CMessageCreateEvent):
    global groups
    if not isinstance(event, C2CMessageCreateEvent):
        return
    text = event.get_plaintext().strip()
    if pair and text.startswith("/绑定 "):
        if pair.accept(event.get_user_id(), text):
            chat.owner = event.get_user_id()
            groups = configure_owner()
            await reply(
                bot,
                event,
                f"{owner_name}，绑定成功。发 /测试MD 试试原生 Markdown。",
                False,
            )
        return
    if not chat.allowed(bot.bot_info.id, event.get_user_id()):
        return
    if groups and text.split(maxsplit=1)[:1] == ["/会话列表"]:
        page = text.partition(" ")[-1].strip() or "1"
        if groups.owner_config(groups.personal).get("share_sessions") is not True:
            answer = "尚未启用指定会话分享。"
        elif not page.isascii() or not page.isdigit() or not 1 <= len(page) <= 2 or int(page) < 1:
            answer = "请发送 /会话列表 或 /会话列表 页码。"
        else:
            try:
                async with asyncio.timeout(18):
                    answer = await list_sessions(int(page))
            except (RuntimeError, OSError, KeyError, TypeError, ValueError):
                answer = "当前无法获取本机 Codex 会话。"
        await reply(bot, event, answer, False)
        return
    if groups and text.startswith(("/群权限", "/授权", "/撤销", "/群备注", "/群本人")):
        result = groups.manage(text)
        if result:
            await reply(bot, event, result, False)
        return
    shared = getattr(client, "shared", None)
    if shared and text.startswith("/记住 "):
        await reply(bot, event, shared.remember(text[4:].strip()), False)
        return
    if shared and text == "/记忆":
        notes = shared.memory.read_text()[-850:]
        await reply(bot, event, notes or "暂无笔记，发送 /记住 内容 添加。", False)
        return
    if (
        pair
        and text.startswith("/")
        and not (chat.workbench and chat.workbench.accepts(text))
        and not (chat.project and (text == "/项目" or text.startswith("/项目 ")))
        and text
        not in {
            "/回到主会话",
            "/帮助",
            "/测试MD",
            "/额度",
            "/状态",
            "/停止",
            "/继续",
            "/新对话",
        }
    ):
        return
    # Keep one of the four passive replies for the result, even after a timeout.
    remaining = 4

    async def notify(message):
        nonlocal remaining
        if remaining > 1:
            remaining -= 1
            await reply(bot, event, message, False)

    answer = await chat.handle(event.id, text, notify)
    if groups and text == "/帮助" and answer:
        answer += "\n发送 /群权限 管理群聊成员。"
    if chat.project and text == "/帮助" and answer:
        answer += "\n发送 /项目 查看可分析的源码文件。"
    if chat.workbench and text == "/帮助" and answer:
        answer += "\n发送 /项目列表 查看可修改、测试的项目，/修改申请 审核群内请求。"
    if answer:
        await reply(
            bot,
            event,
            answer,
            remaining >= 2
            and not (chat.workbench and (chat.workbench.accepts(text) or text == "/继续"))
            and text != "/额度"
            and str(getattr(cfg, "codex_markdown", "true")).lower() == "true",
        )


async def group_message(bot: Bot, event: GroupMessageCreateEvent) -> bool:
    # GroupAtMessageCreateEvent is a subclass of GroupMessageCreateEvent.
    if not (
        groups
        and isinstance(event, GroupMessageCreateEvent)
        and bot.bot_info.id == app
        and event.group_openid
        and event.id
        and event.get_user_id()
        and event.author.bot is False
    ):
        return False
    if not groups.require_at and event.is_tome():
        return True
    # 严格模式优先核对提及对象，只有专用 @ 事件可省略提及列表。
    if event.mentions:
        return any(m.scope == "single" and m.is_you for m in event.mentions)
    if groups.require_at and isinstance(event, GroupAtMessageCreateEvent):
        return True
    if any(seg.type.startswith("mention_") for seg in event.get_message()):
        return False
    return groups.accepts_plain(event, event.get_plaintext().strip())


group_matcher = on_message(rule=group_message, priority=5, block=True)


@group_matcher.handle()
async def receive_group(bot: Bot, event: GroupMessageCreateEvent):
    if not await group_message(bot, event):
        return
    text = event.get_plaintext().strip()
    kind = "at" if isinstance(event, GroupAtMessageCreateEvent) else "full"
    content = "command" if text.startswith("/") else "text" if text else "empty"
    groups.delivery(f"received {kind} {content}")
    try:
        answer = await groups.handle(event, text)
        if not answer:
            groups.delivery("ignored")
            return
        await reply(bot, event, answer, False)
    except Exception as exc:
        status = f"failed {type(exc).__name__}"
        if isinstance(exc, ActionFailed):
            code = exc.body.get("code") if isinstance(exc.body, dict) else None
            status += f" {exc.status_code} {code if isinstance(code, int) else '-'}"
        groups.delivery(status)
        raise
    groups.delivery("accepted")
