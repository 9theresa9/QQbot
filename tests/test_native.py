from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from nonebot_plugin_codex.client import Client
from nonebot_plugin_codex.native import Rpc


class TestNative(IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.d = d = Path(tmp.name)
        self.primary = str(uuid4())
        (d / "primary").write_text(self.primary)
        self.state = d / "personal-thread"
        self.state.write_text("old")
        self.client = Client(d, self.state)
        self.native = self.client.native

    async def test_pin(self):
        self.assertEqual(self.native.selected(), self.primary)
        self.client.reset()
        self.assertEqual(Client(self.d, self.state).native.selected(), "new")
        self.assertEqual(self.state.read_text(), "old")
        self.native.home()
        self.assertEqual(self.native.selected(), self.primary)
        self.assertIsNone(Client(self.d, self.d / "other").native)

    async def test_policy(self):
        rpc = AsyncMock()
        rpc.call.return_value = {
            "cwd": str(self.d),
            "thread": {"id": self.primary, "status": {"type": "idle"}},
            "approvalPolicy": "on-request",
            "sandbox": {"type": "workspaceWrite"},
        }
        self.assertEqual((await self.native.attach(rpc))[1], "restricted")
        rpc.call.assert_awaited_once_with(
            "thread/resume", threadId=self.primary, excludeTurns=True
        )

    async def test_only_target_turn(self):
        rpc = Rpc(None)
        for tid, turn, phase, text in [
            ("1", "2", "final_answer", "ok"),
            ("1", "3", "final_answer", "wrong"),
            ("2", "2", "final_answer", "wrong"),
            ("1", "2", "commentary", "进度"),
            ("1", "3", "commentary", "wrong"),
            ("1", "2", "commentary", "token=example"),
        ]:
            rpc.events.append(
                {
                    "method": "item/completed",
                    "params": {
                        "threadId": tid,
                        "turnId": turn,
                        "item": {"type": "agentMessage", "phase": phase, "text": text},
                    },
                }
            )
        rpc.events.append(
            {
                "method": "turn/completed",
                "params": {"threadId": "1", "turn": {"id": "2", "status": "completed"}},
            }
        )
        updates = []
        self.assertEqual(await rpc.answer("1", "2", updates.append), "ok")
        self.assertEqual(updates, ["进度"])

    async def test_source_only(self):
        rpc = AsyncMock()
        rpc.call.side_effect = [
            {"thread": {"status": {"type": "idle"}}},
            {"turn": {"id": "test"}},
        ]
        text = "第一行\n第二行"
        with (
            patch("nonebot_plugin_codex.native.connect") as connect,
            patch.object(self.native, "attach", return_value=(self.primary, "idle")),
        ):
            connect.return_value.__aenter__.return_value = rpc
            await self.native.ask(text)
        self.assertEqual(
            rpc.call.await_args.kwargs["input"],
            [{"type": "text", "text": "【17 的 QQ 私聊】\n" + text}],
        )

    async def test_configured_owner_source(self):
        native = Client(self.d, self.state, owner_name="协作者").native
        rpc = AsyncMock()
        rpc.call.side_effect = [
            {"thread": {"status": {"type": "idle"}}},
            {"turn": {"id": "named"}},
        ]
        with (
            patch("nonebot_plugin_codex.native.connect") as connect,
            patch.object(native, "attach", return_value=(self.primary, "idle")),
        ):
            connect.return_value.__aenter__.return_value = rpc
            await native.ask("你好")
        self.assertEqual(
            rpc.call.await_args.kwargs["input"],
            [{"type": "text", "text": "【协作者 的 QQ 私聊】\n你好"}],
        )

    async def test_native_notes(self):
        (self.d / "sharing").write_text("notes")
        (self.d / "memory.md").write_text("偏好中文")
        client = Client(self.d, self.state)
        with (
            patch("nonebot_plugin_codex.native.connect"),
            patch.object(client.native, "attach", return_value=(self.primary, "idle")),
            patch("nonebot_plugin_codex.native.run_turn") as turn,
        ):
            from nonebot_plugin_codex import native

            rpc = native.connect.return_value.__aenter__.return_value
            rpc.call.return_value = {"thread": {"status": {"type": "idle"}}}
            await client.ask("问题")
            prompt = turn.await_args.args[2]
            self.assertIn("偏好中文", prompt)
            self.assertTrue(prompt.endswith("问题"))
