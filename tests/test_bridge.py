import asyncio
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, Mock, patch

from nonebot.adapters.qq import Bot, C2CMessageCreateEvent
from nonebot.adapters.qq.exception import ActionFailed
from nonebot.drivers import Response

from bot import setup

setup(".env.example")
from nonebot_plugin_codex.plugin import Chat, mine, reply


class TestBridge(IsolatedAsyncioTestCase):
    def setUp(self):
        self.event = C2CMessageCreateEvent(
            id="42",
            content="你好",
            timestamp="2026-12-29T10:00:00+08:00",
            author={"id": "OWNER_OPENID", "user_openid": "OWNER_OPENID"},
        )
        self.bot = Bot(Mock(), "123", Mock(id="APP_ID"))
        self.bot.post_c2c_messages = AsyncMock()
        self.client = Mock(ask=AsyncMock(return_value="好"))
        self.chat = Chat(self.client, "1", "2")

    async def test_identity(self):
        self.assertTrue(await mine(self.bot, self.event))
        self.event.author.user_openid = "stranger"
        self.assertFalse(await mine(self.bot, self.event))
        self.event.author.user_openid = "OWNER_OPENID"
        self.bot.bot_info.id = "other"
        self.assertFalse(await mine(self.bot, self.event))

    async def test_markdown(self):
        await reply(self.bot, self.event, "**你好**")
        data = self.bot.post_c2c_messages.await_args.kwargs
        self.assertEqual(data["msg_type"], 2)
        self.assertEqual(data["markdown"].content, "**你好**")
        self.assertEqual(data["msg_id"], "42")

    async def test_fallback(self):
        send = self.bot.post_c2c_messages
        send.side_effect = [ActionFailed(Response(403)), None]
        await reply(self.bot, self.event, "你好")
        self.assertEqual(send.await_args.kwargs["msg_type"], 0)
        self.assertEqual(send.await_args.kwargs["msg_seq"], 2)

    async def test_no_retry_on_timeout(self):
        self.bot.post_c2c_messages.side_effect = TimeoutError
        with self.assertRaises(TimeoutError):
            await reply(self.bot, self.event, "hello")
        self.bot.post_c2c_messages.assert_awaited_once()

    async def test_paging_reset_duplicate(self):
        self.client.ask.return_value = "a" * 900 + "b"
        handle = self.chat.handle
        self.assertIn("/继续", await handle("1", "你好"))
        self.assertIsNone(await handle("1", "你好"))
        self.assertEqual(await handle("2", "/继续"), "b")
        await handle("3", "/新对话")
        self.client.reset.assert_called_once()
        self.client.ask.assert_awaited_once()

    async def test_stop(self):
        self.client.ask.side_effect = lambda _: None
        entered = asyncio.Event()

        async def wait(text):
            entered.set()
            await asyncio.sleep(20)

        self.client.ask.side_effect = wait
        h = self.chat.handle
        notify = AsyncMock()
        task = asyncio.create_task(h("1", "hi", notify))
        await entered.wait()
        self.assertIn("正在处理", await h("2", "/状态"))
        self.assertIn("上一条", await h("3", "hi"))
        await h("4", "/停止")
        self.assertIsNone(await task)
        self.assertIsNone(self.chat.job)
        notify.assert_not_awaited()

    async def test_progress_budget(self):
        from nonebot_plugin_codex.plugin import chat, receive

        send = self.bot.post_c2c_messages

        async def ask(text):
            while send.await_count < 3:
                await asyncio.sleep(0)
            return "完成"

        with (
            patch.object(chat.client, "ask", ask),
            patch("nonebot_plugin_codex.chat.PROGRESS_AT", (0, 0, 0)),
        ):
            await asyncio.wait_for(receive(self.bot, self.event), 2)
        calls = [c.kwargs for c in send.await_args_list]
        self.assertEqual([c["msg_seq"] for c in calls], [1, 2, 3, 4])
        self.assertTrue(all(c["msg_id"] == "42" and c["msg_type"] == 0 for c in calls))
        self.assertEqual(calls[-1]["content"], "完成")

    async def test_failed_receipt(self):
        notify = AsyncMock(side_effect=TimeoutError)

        async def ask(text):
            while not notify.await_count:
                await asyncio.sleep(0)
            return "完成"

        self.client.ask.side_effect = ask
        with patch("nonebot_plugin_codex.chat.PROGRESS_AT", (0, 0, 0)):
            self.assertEqual(
                await asyncio.wait_for(self.chat.handle("1", "hi", notify), 2), "完成"
            )
        notify.assert_awaited_once()

    async def test_dispatch(self):

        from nonebot.message import handle_event

        from nonebot_plugin_codex.plugin import chat

        self.event.id = "dispatch"
        self.bot.adapter.get_name.return_value = "QQ"
        with patch.object(
            chat.client, "ask", new=AsyncMock(return_value="收到")
        ) as ask:
            self.event.author.user_openid = "unknown"
            await handle_event(self.bot, self.event)
            ask.assert_not_awaited()
            self.event.author.user_openid = "OWNER_OPENID"
            await handle_event(self.bot, self.event)
            ask.assert_awaited_once_with("你好")
            self.bot.post_c2c_messages.assert_awaited_once()

    async def test_pair(self):
        from hashlib import sha256
        from pathlib import Path
        from tempfile import TemporaryDirectory

        from nonebot_plugin_codex.pair import Pair

        with TemporaryDirectory() as d:
            p = Pair(Path(d), "app")
            digest = sha256(b"pin").hexdigest()
            p.ticket.write_text("0 " + digest)
            self.assertFalse(p.accept("other", "pin"))
            p.ticket.write_text("9999999999 " + digest)
            self.assertFalse(p.accept("other", "bad"))
            self.assertTrue(p.accept("17", "pin"))
            self.assertFalse(p.accept("other", "pin"))
            self.assertEqual(Pair(Path(d), "app").owner(), "17")
            self.assertFalse(Pair(Path(d), "new").owner())

    async def test_quota_during_task(self):
        from nonebot_plugin_codex.plugin import chat, receive

        self.event.id = "quota"
        self.event.content = "/额度"
        with (
            patch("nonebot_plugin_codex.plugin.pair", Mock()),
            patch.object(chat, "job", Mock()),
            patch.object(chat.client, "ask") as ask,
            patch("nonebot_plugin_codex.native.connect") as connect,
        ):
            rpc = connect.return_value.__aenter__.return_value
            rpc.call.return_value = {
                "rateLimits": {
                    "primary": {
                        "windowDurationMins": 300,
                        "usedPercent": 100,
                        "resetsAt": 3600,
                    },
                    "secondary": {"windowDurationMins": 10080, "usedPercent": 39},
                }
            }
            await receive(self.bot, self.event)
            await receive(self.bot, self.event)
            rpc.call.assert_awaited_once_with("account/rateLimits/read")
            ask.assert_not_awaited()
            self.bot.post_c2c_messages.assert_awaited_once()
            content = self.bot.post_c2c_messages.await_args.kwargs["content"]
            self.assertIn("5 小时剩余 0%，01月01日 09:00 重置", content)
            self.assertIn("每周剩余 61%", content)

    async def test_quota_unavailable(self):
        with patch("nonebot_plugin_codex.native.connect") as connect:
            rpc = connect.return_value.__aenter__.return_value
            rpc.call.return_value = {"rateLimits": None}
            self.assertIn("暂无", await self.chat.handle("1", "/额度"))
            rpc.call.side_effect = TimeoutError
            self.assertIn("重试", await self.chat.handle("2", "/额度"))
            self.client.ask.assert_not_awaited()
