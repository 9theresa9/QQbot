import json
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from nonebot_plugin_codex.groups import Groups, GroupClient
from nonebot_plugin_codex.workbench import Workbench


class CollaborationTests(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        manifest = self.root / "manifest.json"
        self.file = self.root / "example.py"
        self.file.write_text("x = 1\n")
        manifest.write_text(json.dumps({"bot": {
            "root": tmp.name, "files": ["example.py", "src/code.py"], "group": True,
        }}))
        self.work = Workbench(manifest)
        self.groups = Groups(self.root, "app", "owner", self.work)
        self.seq = 0
        for name in ("me", "friend"):
            code = (await self.send("/申请", name)).split()[-1]
            self.groups.manage("/授权 " + code)
            if name == "me":
                self.groups.manage("/群本人 " + code)
            else:
                self.friend = code

    async def send(self, text, who="me", mid=None):
        self.seq += 1
        event = SimpleNamespace(
            id=mid or str(self.seq), group_openid="group",
            get_user_id=lambda: who,
            author=SimpleNamespace(member_role="owner" if who == "me" else "member"),
        )
        return await self.groups.handle(event, text)

    async def test_shared_tasks(self):
        self.assertIsNone(await self.send("/新建任务 不可见", "stranger"))
        self.assertIn("001", await self.send("/新建任务 检查电源", mid="same"))
        self.groups = Groups(self.root, "app", "owner", self.work)
        self.assertIsNone(await self.send("/新建任务 检查电源", mid="same"))
        self.assertIn("进行中", await self.send("/认领 001", "friend"))
        self.assertIn("已经被认领", await self.send("/认领 001"))
        self.assertIn("一半", await self.send("/进度 001 一半", "friend"))
        self.assertIn("一半", await self.send("/任务列表"))
        self.assertIn("已完成", await self.send("/完成 001", "friend"))
        self.assertIn("已结束", await self.send("/认领 001"))
        await self.send("/新建任务 第二项")
        self.assertIn("无权", await self.send("/取消任务 002", "friend"))
        self.assertIn("已取消", await self.send("/取消任务 002"))

    async def test_notes_and_summary(self):
        self.assertIn("敏感", await self.send("/记住 password=private"))
        await self.send("/记住 C++20", "friend")
        self.assertIn("C++20", await self.send("/群笔记"))
        with patch.object(GroupClient, "ask", return_value="结论") as ask:
            await self.send("讨论需求")
            self.assertIn("C++20", ask.await_args.args[0])
            answer = await self.send("/总结", "friend")
            self.assertIn("讨论需求", answer)
            self.assertIn("结论", answer)
            ask.assert_awaited_once()
        await self.send("/删除笔记 001")
        self.assertNotIn("C++20", await self.send("/群笔记"))

    async def test_project_metadata(self):
        self.work.projects["private"] = {"root": str(self.root), "files": ["example.py"]}
        self.assertNotIn("private", await self.send("/项目状态"))
        self.assertNotIn("example.py", await self.send("/目录 private"))
        self.assertIn("机器人运行中", await self.send("/项目状态 bot", "friend"))
        self.assertIn("src/", await self.send("/目录 bot"))
        self.assertIn("code.py", await self.send("/目录 bot src"))
        self.assertNotIn("x = 1", await self.send("/目录 bot example.py"))
        self.assertIn("暂无", await self.send("/测试结果 bot"))
        with patch("nonebot_plugin_codex.workbench.run_checks", return_value="检查通过") as checks:
            self.assertIsNone(await self.send("/测试 bot", "friend"))
            await self.work.handle("/测试 bot")
            self.assertIn("检查通过", await self.send("/测试结果 bot"))
            checks.assert_awaited_once()
        self.assertIn("内存", await self.send("/服务器状态"))
        (self.root / ".git").mkdir()
        with patch("nonebot_plugin_codex.collab.subprocess.run") as run:
            self.assertIn("可用项目", await self.send("/提交记录 ../bot"))
            run.assert_not_called()
            run.return_value = SimpleNamespace(returncode=0, stdout="123 fix\n234 token=secret")
            log = await self.send("/提交记录 bot")
            self.assertNotIn("secret", log)
            self.assertIn("123 fix", log)

    async def test_review_private_only(self):
        cmd = "/申请修改 bot example.py 把值改为2"
        with patch("nonebot_plugin_codex.workbench.propose", return_value={
            "old": "x = 1", "new": "x = 2",
        }) as propose:
            self.assertIn("001", await self.send(cmd, "friend"))
            self.assertIsNone(await self.send("/预览申请 001", "friend"))
            propose.assert_not_awaited()
            self.assertIn("待审核", await self.work.handle("/修改申请"))
            self.assertIn("把值改为2", await self.work.handle("/查看申请 001"))
            self.assertIn("预览", await self.work.handle("/预览申请 001"))
            apply = "/应用 " + self.work.pending.code
            self.assertIsNone(await self.send(apply, "me"))
            self.assertEqual(self.file.read_text(), "x = 1\n")
            self.assertIn("已更新", await self.work.handle(apply))
            self.assertEqual(self.file.read_text(), "x = 2\n")
            self.assertIn("已应用", await self.send("/申请列表", "friend"))

    async def test_revocation(self):
        self.assertIn("用法", await self.send("/申请修改 bot ../example.py 覆盖", "friend"))
        await self.send("/申请修改 bot example.py 拒绝", "friend")
        await self.work.handle("/拒绝申请 001")
        self.assertIn("没有对应", await self.work.handle("/预览申请 001"))
        await self.send("/申请修改 bot example.py 提议", "friend")
        with patch("nonebot_plugin_codex.workbench.propose", return_value={
            "old": "x = 1", "new": "x = 2",
        }):
            await self.work.handle("/预览申请 002")
        code = self.work.pending.code
        self.groups.manage("/撤销 " + self.friend)
        self.assertIn("失效", await self.work.handle("/应用 " + code))
        self.assertEqual(self.file.read_text(), "x = 1\n")
