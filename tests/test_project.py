import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock

from nonebot_plugin_codex.chat import Chat
from nonebot_plugin_codex.project import Project


class TestProject(IsolatedAsyncioTestCase):
    async def test_allowlist(self):
        with TemporaryDirectory() as d:
            root = Path(d)
            manifest = root / "project.json"
            manifest.write_text(json.dumps({
                "root": d, "files": ["demo.py", "linked.py", "large.md", "../outside.py"]
            }))
            (root / "demo.py").write_text("print(42)")
            (root / "linked.py").symlink_to(manifest)
            (root / "large.md").write_text("a" * 16001)
            client = AsyncMock()
            client.ask.return_value = "42"
            chat = Chat(client, "app", "user", project=Project(manifest))
            self.assertIn("demo.py", await chat.handle("list", "/项目"))
            for name in (".env", "linked.py", "../outside.py", "large.md", "/etc/passwd"):
                await chat.handle(name, "/项目 " + name)
            client.ask.assert_not_awaited()
            answer = await chat.handle("demo", "/项目 demo.py 输出了什么？")
            self.assertEqual(answer, "42")
            prompt = client.ask.await_args.args[0]
            self.assertIn("print(42)", prompt)
            self.assertIn("输出了什么？", prompt)
