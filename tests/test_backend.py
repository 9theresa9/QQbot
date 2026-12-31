"""Contract tests use no Codex process, account or daemon."""

import asyncio
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

from nonebot_plugin_codex.backend import Backend, Session, Turn, session_code
from nonebot_plugin_codex.chat import Chat
from nonebot_plugin_codex.group_thread import GroupClient
from nonebot_plugin_codex.groups import Groups
from nonebot_plugin_codex.native import CodexSessions
from nonebot_plugin_codex.owner_controls import control, list_sessions


class MemoryBackend:
    def __init__(self, scope):
        self.scope = scope
        self.current = None
        self.history = {}
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.release.set()
        self.active = None
        self.interrupts = 0
        self.error = None

    async def send(self, text, *, on_progress=None):
        if self.active:
            raise RuntimeError("already running")
        if self.current is None:
            self.current = f"{self.scope}/{len(self.history)}"
            self.history[self.current] = []
        self.active = asyncio.current_task()
        try:
            if on_progress:
                on_progress("正在核对")
            self.started.set()
            await self.release.wait()
            if self.error:
                raise self.error
            answer = f"{self.scope} 回复 {text}"
            self.history[self.current].append(Turn("completed", question=text, answer=answer))
            return answer
        finally:
            self.active = None

    async def resume(self):
        return self.current

    async def reset(self):
        self.current = None

    async def status(self):
        return "正在处理" if self.active else "空闲"

    async def interrupt(self):
        if not self.active:
            return False
        self.interrupts += 1
        return self.active.cancel()

    async def list_sessions(self, cursor=None):
        ids = list(reversed(self.history))
        index = int(cursor or 0)
        rows = [Session(i, "idle", self.scope) for i in ids[index:index + 1]]
        return rows, str(index + 1) if index + 1 < len(ids) else None

    async def read_session(self, session_id, *, turn=1, include_text=False):
        rows = self.history.get(session_id, [])
        if not 1 <= turn <= len(rows):
            return None
        return rows[-turn] if include_text else Turn(rows[-turn].state)


class BackendTests(IsolatedAsyncioTestCase):
    def setUp(self):
        self.backend = MemoryBackend("私聊")
        self.chat = Chat(self.backend, "app", "owner")

    async def test_resume_reset_and_selected_turn(self):
        backend = self.backend
        self.assertIsInstance(backend, Backend)
        self.assertIsNone(await backend.resume())
        self.assertEqual(await self.chat.handle("1", "第一轮"), "私聊 回复 第一轮")
        first = await backend.resume()
        self.assertEqual(await self.chat.handle("2", "第二轮"), "私聊 回复 第二轮")
        self.assertEqual(await backend.resume(), first)
        self.assertEqual(await backend.read_session(first), Turn("completed"))
        await self.chat.handle("3", "/新对话")
        self.assertIsNone(await backend.resume())
        await self.chat.handle("4", "新话题")
        self.assertNotEqual(await backend.resume(), first)
        code = session_code(first)
        self.assertIn(code, await list_sessions(2, sessions=backend))
        command = f"/查看会话 {code} 2"
        config = {"share_sessions": True}
        answer = await control(command, config, lambda: True, sessions=backend)
        self.assertIn("第一轮", answer)
        self.assertNotIn("第二轮", answer)
        self.assertIsNone(await control(command, config, lambda: False, sessions=backend))

    async def test_progress_and_stop_are_scoped_to_the_current_turn(self):
        self.backend.release.clear()
        reported = asyncio.Event()

        async def notify(message):
            if message == "正在核对":
                reported.set()

        with patch("nonebot_plugin_codex.chat.PROGRESS_AT", (0, 0)):
            task = asyncio.create_task(self.chat.handle("1", "等待", notify))
            try:
                await asyncio.wait_for(reported.wait(), 1)
                self.assertIn("正在处理", await self.chat.handle("2", "/状态"))
                self.assertIn("停止", await self.chat.handle("3", "/停止"))
                self.assertIsNone(await task)
            finally:
                self.backend.release.set()
                await task
        self.assertEqual(self.backend.interrupts, 1)
        self.assertIsNone(self.chat.job)
        self.assertFalse(await self.backend.interrupt())
        self.assertIn("空闲", await self.chat.handle("4", "/状态"))

    async def test_timeout_cleans_up_and_errors_do_not_replay(self):
        self.backend.release.clear()
        with patch("nonebot_plugin_codex.chat.TASK_TIMEOUT", 0.05):
            reply = await asyncio.wait_for(self.chat.handle("1", "等待"), 1)
        self.assertIn("超时", reply)
        self.assertEqual(self.backend.interrupts, 1)
        self.assertIsNone(self.backend.active)
        self.assertIsNone(self.chat.job)
        self.backend.release.set()
        self.backend.error = RuntimeError("internal detail")
        reply = await self.chat.handle("2", "失败")
        self.assertIn("已保留会话", reply)
        self.assertNotIn("internal detail", reply)
        self.backend.error = None
        self.assertIsNone(await self.chat.handle("2", "失败"))
        self.assertIn("恢复", await self.chat.handle("3", "恢复"))
        self.assertEqual(len(self.backend.history[await self.backend.resume()]), 1)

    async def test_private_and_authorized_group_use_separate_backends(self):
        group = MemoryBackend("群聊")
        with TemporaryDirectory() as tmp:
            groups = Groups(Path(tmp), "app", "owner", backend_factory=lambda root: group)

            async def send(mid, text, sender="me"):
                event = SimpleNamespace(id=mid, group_openid="group", get_user_id=lambda: sender,
                                        author=SimpleNamespace(member_role="owner"))
                return await groups.handle(event, text)

            code = (await send("join", "/申请")).split()[-1]
            groups.manage("/授权 " + code)
            groups.manage("/群本人 " + code)
            self.assertIsNone(await send("other", "越权", "other"))
            self.assertIsNone(await group.resume())
            self.backend.release.clear()
            private = asyncio.create_task(self.chat.handle("1", "私人内容"))
            try:
                await asyncio.wait_for(self.backend.started.wait(), 1)
                self.assertIn("群聊 回复", await send("1", "群问题"))
                self.assertIsNone(await group.read_session(await self.backend.resume(), include_text=True))
                self.assertIn("没有任务", await send("2", "/停止"))
                self.assertFalse(private.done())
                await send("3", "/新对话")
                self.assertIsNone(await group.resume())
            finally:
                self.backend.release.set()
                await private
            self.assertEqual(private.result(), "私聊 回复 私人内容")
            self.assertEqual(self.backend.interrupts, 0)
            self.assertNotIn("私人内容", str(groups.board.data["turns"]))

    async def test_core_only_backend_does_not_use_codex_extensions(self):
        self.assertIn("不支持", await self.chat.handle("1", "/额度"))
        self.assertIn("未配置", await self.chat.handle("2", "/回到主会话"))
        self.assertIsNone(await self.backend.resume())
        job = SimpleNamespace(name="example", authorized=lambda: True)
        self.assertIn("未能获取回复", await self.chat.handle("3", "检查", project_job=job))
        self.assertIsNone(await self.backend.resume())

    async def test_group_checks_sensitive_content_before_paging(self):
        with patch.object(self.backend, "send", return_value="字" * 920 + "token=example"):
            reply = await self.chat.handle("1", "问题", source="成员")
        self.assertIn("拦截", reply)
        self.assertIn("没有更多", await self.chat.handle("2", "/继续"))


class CodexContractTests(IsolatedAsyncioTestCase):
    async def test_headers_do_not_disclose_content_or_temporary_sessions(self):
        rpc = AsyncMock()
        store = CodexSessions(rpc)
        rpc.call.return_value = {"data": [
            {"id": "temporary", "ephemeral": True},
            {"id": "visible", "status": {"type": "active", "activeFlags": ["waitingOnApproval"]}},
        ], "nextCursor": "next"}
        rows, cursor = await store.list_sessions()
        self.assertEqual((rows, cursor), ([Session("visible", "approval")], "next"))
        rpc.call.return_value = {"data": [{"status": "inProgress", "items": [
            {"type": "userMessage", "content": [{"type": "text", "text": "问题"}]},
            {"type": "agentMessage", "phase": "commentary", "text": "中间消息"},
        ]}]}
        self.assertEqual(await store.read_session("visible"), Turn("running"))
        self.assertEqual(rpc.call.await_args.kwargs["itemsView"], "notLoaded")
        self.assertEqual(await store.read_session("visible", include_text=True),
                         Turn("running", question="问题"))
        with self.assertRaises(ValueError):
            await store.read_session("visible", turn=0)

    async def test_group_interrupt_targets_only_its_own_turn(self):
        entered = asyncio.Event()

        async def waiting(tid, turn, progress):
            progress("处理中")
            entered.set()
            await asyncio.Event().wait()

        with (TemporaryDirectory() as tmp,
              patch("nonebot_plugin_codex.group_thread.connect") as connect,
              patch.object(GroupClient, "attach", return_value="group")):
            client = GroupClient(Path(tmp))
            self.assertIsInstance(client, Backend)
            rpc = connect.return_value.__aenter__.return_value
            rpc.call.side_effect = [
                {"thread": {"status": {"type": "idle"}}}, {"turn": {"id": "mine"}}, {},
            ]
            rpc.answer.side_effect = waiting
            updates = []
            task = asyncio.create_task(client.send("问题", on_progress=updates.append))
            try:
                await asyncio.wait_for(entered.wait(), 1)
                self.assertTrue(await client.interrupt())
                with self.assertRaises(asyncio.CancelledError):
                    await task
            finally:
                if not task.done():
                    task.cancel()
                await asyncio.gather(task, return_exceptions=True)
            self.assertEqual(updates, ["处理中"])
            rpc.call.assert_awaited_with("turn/interrupt", threadId="group", turnId="mine")
            self.assertFalse(client.busy)
            self.assertFalse(await client.interrupt())
