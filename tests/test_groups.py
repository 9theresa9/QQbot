import asyncio
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, Mock, create_autospec, patch

from nonebot.adapters.qq import Bot, GroupAtMessageCreateEvent, GroupMessageCreateEvent
from nonebot.message import handle_event

from nonebot_plugin_codex.backend import Backend
from nonebot_plugin_codex.groups import GroupClient, Groups


class TestGroups(IsolatedAsyncioTestCase):
    def setUp(self):
        from nonebot import get_driver

        try:
            get_driver()
        except ValueError:
            from bot import setup

            setup(".env.example")
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.groups = Groups(self.root, "APP_ID", "owner")
        self.bot = Bot(Mock(), "123", Mock(id="APP_ID"))
        self.bot.adapter.get_name.return_value = "QQ"
        self.bot.post_group_messages = AsyncMock()
        self.bot.post_c2c_messages = AsyncMock()
        self.count = 0

    def event(self, text="/申请", user="member", group="g", bot=False, at=True):
        self.count += 1
        cls = GroupAtMessageCreateEvent if at else GroupMessageCreateEvent
        return cls(
            id=str(self.count),
            content=text,
            timestamp="2026-12-29T10:00:00+08:00",
            group_id=group,
            group_openid=group,
            author=dict(id=user, member_openid=user, bot=bot, member_role="member"),
        )

    async def approve(self, user="member"):
        result = await self.groups.handle(self.event(user=user), "/申请")
        code = result.split()[-1]
        self.assertIn("已授权", self.groups.manage("/授权 " + code))
        if user == "member":
            self.assertIn("已关联", self.groups.manage("/群本人 " + code))
        return code

    async def test_dispatch(self):
        from nonebot_plugin_codex import plugin

        send = self.bot.post_group_messages
        with (
            patch.object(plugin, "groups", self.groups),
            patch.object(GroupClient, "ask", return_value="收到") as ask,
            patch.object(plugin.client, "ask") as private,
        ):
            for event in (
                self.event(bot=True),
                self.event("路过", at=False),
                self.event("你好"),
                self.event("/授权 abc"),
            ):
                await handle_event(self.bot, event)
            self.bot.bot_info.id = "another"
            await handle_event(self.bot, self.event())
            self.bot.bot_info.id = "APP_ID"
            send.assert_not_awaited()
            event = self.event()
            await handle_event(self.bot, event)
            await handle_event(self.bot, event)
            send.assert_awaited_once()
            code = next(iter(self.groups.pending))
            self.assertIn(code, send.await_args.kwargs["content"])
            self.groups.manage("/授权 " + code)
            self.groups.manage("/群本人 " + code)
            for event in (
                self.event("hi", user="stranger"),
                self.event("hi", group="elsewhere"),
                self.event("hi", bot=True),
                self.event("hi", user="stranger", at=False),
                self.event("/记忆"),
                self.event("/项目 bot.py"),
                self.event("/额度"),
                self.event("/回到主会话"),
            ):
                await handle_event(self.bot, event)
            ask.assert_not_awaited()
            event = self.event("问题")
            await handle_event(self.bot, event)
            await handle_event(self.bot, event)
            ask.assert_awaited_once()
            self.assertRegex(ask.await_args.args[0], r"^【成员-[0-9a-f]{8} · 群成员】\n问题$")
            self.assertEqual(send.await_count, 2)
            self.assertEqual(send.await_args.kwargs["group_openid"], "g")
            self.assertEqual(send.await_args.kwargs["msg_id"], event.id)
            self.assertEqual(send.await_args.kwargs["content"], "收到")
            self.bot.post_c2c_messages.assert_not_awaited()
            private.assert_not_awaited()

    async def dispatch(self, kind, mid, text, user="member", **extra):
        from nonebot.adapters.qq import Adapter
        from nonebot.adapters.qq.models import Dispatch

        raw = self.event(text, user=user, at=False)
        data = raw.model_dump(include={
            "timestamp", "author", "group_id", "group_openid", "content",
        })
        event = Adapter.payload_to_event(Dispatch(t=kind, d=dict(data, id=mid, **extra)))
        await self.bot.handle_event(event)

    async def test_full_and_at_payloads_share_one_group_route(self):
        from nonebot_plugin_codex import plugin

        await self.approve()
        await self.approve("friend")
        self.bot.self_info = Mock(id="me", username="bot")
        send = self.bot.post_group_messages

        full, at = "GROUP_MESSAGE_CREATE", "GROUP_AT_MESSAGE_CREATE"
        with (
            patch.object(plugin, "groups", self.groups),
            patch.object(GroupClient, "ask", return_value="收到") as ask,
            patch.object(plugin.client, "ask") as private,
        ):
            await self.dispatch(full, "plain", "普通提问")
            ask.assert_awaited_once()
            self.assertIn("普通提问", ask.await_args.args[0])
            self.assertEqual(send.await_args.kwargs["msg_id"], "plain")
            await self.dispatch(at, "plain", "普通提问")
            await self.dispatch(at, "help", "/帮助")
            await self.dispatch(full, "help", "/帮助")
            self.assertEqual(send.await_count, 2)
            await self.dispatch(full, "command", "/任务列表", "friend")
            self.assertEqual(send.await_count, 3)
            await self.dispatch(full, "friend", "闲聊", "friend")
            await self.dispatch(full, "other", "别人", mentions=[dict(
                scope="single", id="peer", member_openid="peer", username="other",
                bot=True, is_you=False,
            )])
            await self.dispatch(full, "all", "公告", mentions=[dict(scope="all", is_you=True, username="全体")])
            await self.dispatch(full, "empty", "")
            await self.dispatch(full, "wrong", "其它群", group_openid="other")
            await handle_event(self.bot, self.event("消息", bot=True, at=False))
            self.assertEqual(send.await_count, 3)
            ask.assert_awaited_once()
            await self.dispatch(full, "mention", "有提及", mentions=[dict(
                scope="single", id="me", member_openid="me", username="bot",
                bot=True, is_you=True,
            )])
            self.assertEqual(ask.await_count, 2)
            await self.dispatch(full, "join", "/申请", "newbie")
            await self.dispatch(at, "join", "/申请", "newbie")
            self.assertEqual(send.await_count, 5)
            self.assertIn("申请编号", send.await_args.kwargs["content"])
            self.assertIn("received full text", (self.root / "group-delivery.log").read_text())
            private.assert_not_awaited()
            self.bot.post_c2c_messages.assert_not_awaited()

    async def test_require_at_filters_before_authorization_and_backend_dispatch(self):
        from nonebot_plugin_codex import plugin

        await self.approve()
        await self.approve("friend")
        self.bot.self_info = Mock(id="me", username="bot")
        send = self.bot.post_group_messages
        plain = self.event("本人普通消息", at=False)
        self.assertTrue(self.groups.accepts_plain(plain, plain.content))
        backend = create_autospec(Backend, instance=True)
        backend.send.return_value = "收到"
        factory = Mock(return_value=backend)
        groups = Groups(self.root, "APP_ID", "owner", require_at=True, backend_factory=factory)
        full, at = "GROUP_MESSAGE_CREATE", "GROUP_AT_MESSAGE_CREATE"
        with patch.object(plugin, "groups", groups):
            for text in ("本人普通消息", "/状态", "/帮助", "/申请"):
                self.assertFalse(groups.accepts_plain(plain, text))
            with patch.object(GroupMessageCreateEvent, "is_tome", return_value=True):
                self.assertFalse(await plugin.group_message(self.bot, plain))
            await self.dispatch(full, "plain", "本人普通消息")
            await self.dispatch(full, "command", "/帮助")
            await self.dispatch(full, "friend", "/任务列表", "friend")
            await self.dispatch(full, "apply", "/申请", "newbie")
            for kind in (full, at):
                await self.dispatch(kind, kind + "-other", "别人", mentions=[dict(
                    scope="single", id="peer", member_openid="peer", username="other",
                    bot=True, is_you=False,
                )])
                await self.dispatch(kind, kind + "-all", "公告", mentions=[dict(
                    scope="all", is_you=True, username="全体",
                )])
            factory.assert_not_called()
            send.assert_not_awaited()
            self.assertFalse(groups.pending)
            self.assertFalse(groups.seen)

            # Ignored full events must not consume IDs of later @ deliveries.
            await self.dispatch(at, "plain", "本人普通消息")
            await self.dispatch(at, "plain", "本人普通消息")
            await self.dispatch(full, "plain", "本人普通消息", mentions=[dict(
                scope="single", id="me", member_openid="me", username="bot",
                bot=True, is_you=True,
            )])
            backend.send.assert_awaited_once()
            factory.assert_called_once_with(groups.group_root())
            await self.dispatch(at, "command", "/帮助")
            await self.dispatch(at, "friend", "/任务列表", "friend")
            self.assertEqual(send.await_count, 3)
            await self.dispatch(full, "mention", "有提及", mentions=[dict(
                scope="single", id="me", member_openid="me", username="bot",
                bot=True, is_you=True,
            )])
            self.assertEqual(backend.send.await_count, 2)
            await self.dispatch(at, "mention", "有提及")
            self.assertEqual(backend.send.await_count, 2)
            await self.dispatch(at, "outsider", "未授权提问", "newbie")
            self.assertEqual(send.await_count, 4)
            await self.dispatch(at, "apply", "/申请", "newbie")
            self.assertIn("申请编号", send.await_args.kwargs["content"])
            self.assertEqual(backend.send.await_count, 2)
            self.bot.post_c2c_messages.assert_not_awaited()

    async def test_require_at_survives_first_private_binding(self):
        from nonebot.adapters.qq import C2CMessageCreateEvent
        from nonebot_plugin_codex import plugin

        event = C2CMessageCreateEvent(
            id="pair", timestamp="2026-12-29T10:00:00+08:00",
            author={"id": "owner", "user_openid": "owner"}, content="/绑定 example",
        )
        pair = Mock(directory=self.root)
        pair.accept.return_value = True
        owner_key = sha256(f"{plugin.app}:owner".encode()).hexdigest()
        (self.root / f"workbench-{owner_key}.json").write_text("{}")
        chat = Mock(owner=None, workbench=None)
        with (
            patch.object(plugin, "pair", pair),
            patch.object(plugin, "chat", chat),
            patch.object(plugin, "groups_enabled", True),
            patch.object(plugin, "group_require_at", True),
            patch.object(plugin, "groups", None),
            patch.object(plugin, "reply") as reply,
        ):
            self.assertIsNone(plugin.configure_owner())
            await plugin.receive(self.bot, event)
            reply.assert_awaited_once()
            self.assertTrue(plugin.groups.require_at)
            self.assertIs(plugin.groups.workbench, chat.workbench)
            self.assertIs(chat.workbench.backend, plugin.client)

            # 已绑定用户重启时也应使用同一项目清单和开关。
            chat.workbench = None
            startup = plugin.configure_owner()
            self.assertTrue(startup.require_at)
            self.assertIs(startup.workbench, chat.workbench)
            self.assertIs(startup.workbench.backend, plugin.client)
            self.assertEqual(startup.path, plugin.groups.path)

    async def test_group_delivery_diagnostics_exclude_content_and_identifiers(self):
        from nonebot.adapters.qq.exception import ActionFailed
        from nonebot.drivers import Response
        from nonebot_plugin_codex import plugin

        await self.approve()
        path = self.root / "group-delivery.log"
        with patch.object(plugin, "groups", self.groups):
            await plugin.receive_group(self.bot, self.event("/帮助"))
            await plugin.receive_group(self.bot, self.event("private-text", user="outsider"))
            self.bot.post_group_messages.side_effect = ActionFailed(
                Response(400, content=b'{"code":12345,"message":"private-error"}')
            )
            with self.assertRaises(ActionFailed):
                await plugin.receive_group(self.bot, self.event("/帮助"))
        records = [line.split(maxsplit=1)[1] for line in path.read_text().splitlines()]
        self.assertEqual(records, [
            "received at command", "accepted", "received at text", "ignored",
            "received at command", "failed ActionFailed 400 12345",
        ])

    async def test_approval_and_isolation(self):
        await self.groups.handle(self.event(group="elsewhere"), "/申请")
        other = next(iter(self.groups.pending))
        code = await self.approve()
        self.assertIn("另一个群", self.groups.manage("/授权 " + other))
        self.assertIn("已过期", self.groups.manage("/授权 " + code))
        self.assertFalse(Groups(self.root, "other", "owner").allowed)
        self.assertFalse(Groups(self.root, "APP_ID", "other").allowed)
        self.groups = Groups(self.root, "APP_ID", "owner")
        self.assertIn(code, self.groups.allowed)
        second = await self.approve("second")
        with patch.object(GroupClient, "ask", return_value="a" * 901) as ask:
            await self.groups.handle(self.event(), "测试")
            result = await self.groups.handle(self.event(user="second"), "测试")
            self.assertIn("仅限", result)
            self.assertNotIn(second, self.groups.chats)
            self.assertIn("已经关联", self.groups.manage("/群本人 " + second))
            ask.assert_awaited_once()
            self.assertEqual(await self.groups.handle(self.event(), "/继续"), "a")
            self.groups.manage("/撤销 " + code)
            self.assertNotIn(code, self.groups.chats)
            self.assertIsNone(await self.groups.handle(self.event(), "/继续"))
            self.assertIn("仅限", await self.groups.handle(self.event(user="second"), "/继续"))
            self.assertNotIn(code, Groups(self.root, "APP_ID", "owner").allowed)

    async def test_expired(self):
        with patch("nonebot_plugin_codex.groups.time.monotonic", return_value=1):
            await self.groups.handle(self.event(), "/申请")
        code = next(iter(self.groups.pending))
        with patch("nonebot_plugin_codex.groups.time.monotonic", return_value=602):
            self.assertIn("已过期", self.groups.manage("/授权 " + code))
        self.assertFalse(self.groups.allowed)

    async def test_revoke_running(self):
        code = await self.approve()
        started = asyncio.Event()

        async def wait(text):
            started.set()
            await asyncio.sleep(10)

        with patch.object(GroupClient, "ask", side_effect=wait):
            task = asyncio.create_task(self.groups.handle(self.event(), "试试"))
            await asyncio.wait_for(started.wait(), 1)
            self.groups.manage("/撤销 " + code)
            self.assertIsNone(await asyncio.wait_for(task, 1))

    async def test_agents_keeps_only_authorized_existing_group_loaded(self):
        from uuid import uuid4
        from nonebot_plugin_codex import plugin

        code = await self.approve()
        await self.approve("another")
        client = self.groups.group_client()
        tid = str(uuid4())
        incoming = asyncio.Queue()
        attached = asyncio.Event()
        released = asyncio.Event()
        resumes = []

        async def call(method, **params):
            if method == "mcpServerStatus/list":
                return {"data": []}
            if method == "thread/resume":
                resumes.append((params["threadId"], params["permissions"]))
            elif method != "thread/read":
                self.fail(f"Unexpected RPC {method}")
            return {
                "thread": {"id": tid, "cwd": str(client.cwd),
                           "ephemeral": False, "environments": []},
                "cwd": str(client.cwd), "instructionSources": [],
                "runtimeWorkspaceRoots": [], "approvalPolicy": "never",
                "sandbox": {"type": "readOnly", "networkAccess": False},
                "activePermissionProfile": {"id": "qq_group"},
            }

        async def receive():
            attached.set()
            if await incoming.get() == "disconnect":
                raise OSError("daemon restarted")

        with (
            patch.object(plugin, "groups", self.groups),
            patch("nonebot_plugin_codex.group_thread.connect") as connect,
        ):
            session = connect.return_value
            session.__aexit__.side_effect = lambda *_: released.set()
            rpc = session.__aenter__.return_value
            rpc.call.side_effect = call
            rpc.ws.recv.side_effect = receive
            task = asyncio.create_task(plugin.keep_group_loaded(interval=0.01))
            try:
                await asyncio.sleep(0.03)
                self.assertFalse(client.state.exists())
                self.assertEqual(resumes, [])
                client.state.parent.mkdir(parents=True, exist_ok=True)
                client.state.write_text(tid)
                await asyncio.wait_for(attached.wait(), 1)
                self.assertFalse(released.is_set())
                incoming.put_nowait("disconnect")
                await asyncio.wait_for(released.wait(), 1)
                released.clear()
                attached.clear()
                await asyncio.wait_for(attached.wait(), 1)
                self.assertEqual(resumes, [(tid, "qq_group")] * 2)
                client.reset()
                await asyncio.wait_for(released.wait(), 1)
                self.assertFalse(client.state.exists())
                released.clear()
                attached.clear()
                client.state.write_text(tid)
                await asyncio.wait_for(attached.wait(), 1)
                self.groups.manage("/撤销 " + code)
                await asyncio.wait_for(released.wait(), 1)
                await asyncio.sleep(0.03)
                self.assertEqual(len(resumes), 3)
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    async def test_group_thread(self):
        from uuid import uuid4

        client = GroupClient(self.root)
        tid = str(uuid4())
        thread = {
            "id": tid, "cwd": str(client.cwd), "ephemeral": False,
            "environments": [], "status": {"type": "idle"},
        }
        with patch("nonebot_plugin_codex.group_thread.connect") as connect:
            rpc = connect.return_value.__aenter__.return_value
            info = {
                "thread": thread, "cwd": str(client.cwd),
                "instructionSources": [],
                "runtimeWorkspaceRoots": [],
                "sandbox": {"type": "readOnly", "networkAccess": False},
                "approvalPolicy": "never",
            }
            rpc.call.return_value = info
            with self.assertRaises(RuntimeError):
                await client.ask("保密")
            rpc.call.assert_awaited_once()
            self.assertFalse(client.state.exists())
            info["activePermissionProfile"] = {"id": "qq_group"}
            rpc.call.side_effect = [
                info, {"data": []}, {}, {}, info, {"turn": {"id": "one"}},
            ]
            rpc.answer.return_value = "好"
            self.assertEqual(await client.ask("群聊"), "好")
            self.assertEqual(rpc.call.await_args.kwargs["environments"], [])
            self.assertEqual(client.state.read_text(), tid)
            client = GroupClient(self.root)
            rpc.call.side_effect = [info, info, {"data": []}]
            self.assertEqual(await client.attach(rpc), tid)
            self.assertEqual(rpc.call.await_args_list[-2].args, ("thread/resume",))
            rpc.call.side_effect = [info, info, {"data": ["connector"]}]
            with self.assertRaises(RuntimeError):
                await client.ask("不发送")
            rpc.call.side_effect = [{"thread": dict(thread, cwd="/private")}]
            with self.assertRaises(RuntimeError):
                await client.ask("不发送")
            self.assertEqual(rpc.call.await_args.args, ("thread/read",))
            rpc.answer.assert_awaited_once()
            client.reset()
            self.assertFalse(client.state.exists())

    async def test_service_status_and_scope(self):
        await self.approve()
        await self.approve("second")
        (self.root / "status").write_text("connected 123")
        with patch("nonebot_plugin_codex.group_thread.connect"):
            status = await self.groups.handle(self.event(), "/服务状态")
            self.assertIn("网关已连接", status)
            self.assertIn("可连接", status)
        for cmd in ["/修改 bot README.md abc", "/应用 12", "/测试 bot", "/项目"]:
            self.assertIsNone(await self.groups.handle(self.event(), cmd))
        other = Groups(self.root, "APP_ID", "owner")
        self.assertEqual(self.groups.group_client().state, other.group_client().state)
        self.assertNotEqual(self.groups.group_client().state, self.root / "primary")

    async def test_sender_labels(self):
        code = await self.approve()
        await self.approve("other_member")
        self.assertIn("小明", self.groups.manage(f"/群备注 {code} 小明"))
        self.assertIn("用法", self.groups.manage(f"/群备注 {code} A\nB"))
        self.groups = Groups(self.root, "APP_ID", "owner")
        self.assertIn("小明", self.groups.manage("/群权限"))
        first = self.event()
        first.author.member_role = "owner"
        with patch.object(GroupClient, "ask", return_value="好") as ask:
            await self.groups.handle(first, "问题一")
            await self.groups.handle(self.event(user="other_member"), "/记住 问题二")
            b = await self.groups.handle(self.event(), "/群笔记")
            ask.assert_awaited_once()
            a = ask.await_args.args[0]
            self.assertIn("小明） · 群主", a)
            self.assertNotIn("小明", b)
            self.assertNotIn("other_member", b)
            self.assertNotEqual(a[:12], b[:12])
        self.groups.manage(f"/撤销 {code}")
        self.assertNotIn("小明", self.groups.manage("/群权限"))

    async def test_private_session_index_and_owner_permissions(self):
        import json
        from nonebot.adapters.qq import C2CMessageCreateEvent
        from nonebot_plugin_codex import plugin

        await self.approve()
        await self.approve("second")
        self.groups.project_config.write_text(json.dumps({
            "sender": self.groups.personal, "projects": {"demo": str(self.root)},
            "share_sessions": True, "services": ["demo.service"],
        }))
        event = C2CMessageCreateEvent(
            id="index", timestamp="2026-12-29T10:00:00+08:00",
            author={"id": "other", "user_openid": "other"}, content="/会话列表",
        )
        with (patch.object(plugin, "groups", self.groups),
              patch.object(plugin, "list_sessions", return_value="index") as sessions):
            await handle_event(self.bot, event)
            await handle_event(self.bot, self.event("/会话列表"))
            sessions.assert_not_awaited()
            self.bot.post_group_messages.assert_not_awaited()
            event.author.user_openid = event.author.id = "OWNER_OPENID"
            await handle_event(self.bot, event)
            sessions.assert_awaited_once_with(1)
            self.bot.post_c2c_messages.assert_awaited_once()
        for text in ("/权限", "你现在有什么权限？"):
            result = await self.groups.handle(self.event(text), text)
            for command in ("/终端", "/写回", "/服务列表", "/查看会话"):
                self.assertIn(command, result)
        self.assertIsNone(await self.groups.handle(self.event("/权限", user="second"), "/权限"))
        text = "/查看会话 123456abcdef"
        with patch("nonebot_plugin_codex.owner_controls.view_session", return_value="selected") as view:
            self.assertIsNone(await self.groups.handle(self.event(text, user="second"), text))
            self.assertEqual(await self.groups.handle(self.event(text), text), "selected")
            view.assert_awaited_once_with("123456abcdef", 1, 1)

    async def test_authorize_only_from_owner(self):
        from nonebot.adapters.qq import C2CMessageCreateEvent
        from nonebot_plugin_codex import plugin

        await self.groups.handle(self.event(), "/申请")
        code = next(iter(self.groups.pending))
        event = C2CMessageCreateEvent(
            id="approval",
            timestamp="2026-12-29T10:00:00+08:00",
            author={"id": "other", "user_openid": "other"},
            content="/授权 " + code,
        )
        with patch.object(plugin, "groups", self.groups):
            await handle_event(self.bot, event)
            self.assertFalse(self.groups.allowed)
            event.author.user_openid = event.author.id = "OWNER_OPENID"
            await handle_event(self.bot, event)
            self.assertIn(code, self.groups.allowed)
            self.bot.post_c2c_messages.assert_awaited_once()
