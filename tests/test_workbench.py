import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

from nonebot_plugin_codex.chat import Chat
from nonebot_plugin_codex.workbench import Workbench


class TestWorkbench(IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.file = self.root / "demo.py"
        self.file.write_bytes(b"print(1)\r\n")
        (self.root / "link.py").symlink_to(self.file)
        manifest = self.root / "projects.json"
        manifest.write_text(json.dumps({
            "bot": {"root": tmp.name, "files": ["demo.py", "link.py", "../other.py"]}
        }))
        self.work = Workbench(manifest)
        self.chat = Chat(AsyncMock(), "app", "owner")
        self.chat.workbench = self.work

    async def preview(self):
        with patch("nonebot_plugin_codex.workbench.propose", return_value={
            "old": "print(1)", "new": "print(2)",
        }):
            reply = await self.work.handle("/修改 bot demo.py 修改为2")
        self.assertIn("+print(2)", reply)
        self.assertEqual(self.file.read_bytes(), b"print(1)\r\n")
        return self.work.pending.code

    async def test_owner_workflow(self):
        code = await self.preview()
        self.assertIn("未写入", await self.chat.handle("1", "/应用 wrong"))
        self.assertIn("已更新", await self.chat.handle("2", "/应用 " + code))
        self.assertEqual(self.file.read_bytes(), b"print(2)\r\n")
        self.assertEqual((self.root / "backups" / code).read_bytes(), b"print(1)\r\n")
        self.assertIn("未写入", await self.chat.handle("3", "/应用 " + code))
        self.chat.client.ask.assert_not_awaited()
        self.chat.client.ask.return_value = "2"
        self.assertEqual(await self.chat.handle("4", "/分析 bot demo.py 输出什么"), "2")
        self.assertIn("print(2)", self.chat.client.ask.await_args.args[0])

    async def test_conflict_cancel_and_expiry(self):
        code = await self.preview()
        await self.work.handle("/取消修改")
        self.assertIn("未写入", self.work.apply(code))
        code = await self.preview()
        self.work.pending.deadline = 0
        self.assertIn("未写入", self.work.apply(code))
        code = await self.preview()
        self.file.write_text("print(3)")
        self.assertIn("未覆盖", self.work.apply(code))
        self.assertEqual(self.file.read_text(), "print(3)")

    async def test_no_arbitrary_files_or_commands(self):
        with patch("nonebot_plugin_codex.workbench.propose") as ask:
            for f in ["link.py", "../other.py", ".env", "/etc/passwd", "new.py"]:
                await self.work.handle("/修改 bot " + f + " question")
            ask.assert_not_awaited()
        with patch("nonebot_plugin_codex.workbench.run_checks", return_value="OK") as run:
            for cmd in ["/测试 bot;ls", "/测试 bot pwd", "/测试 other"]:
                await self.work.handle(cmd)
            run.assert_not_awaited()
            self.assertEqual(await self.chat.handle("test", "/测试 bot"), "OK")
            run.assert_awaited_once_with("bot", self.root)

    async def test_invalid_code(self):
        with patch("nonebot_plugin_codex.workbench.propose", return_value={
            "old": "print(1)", "new": "print(",
        }):
            self.assertIn("语法", await self.work.handle("/修改 bot demo.py 修改"))
        self.assertIsNone(self.work.pending)
