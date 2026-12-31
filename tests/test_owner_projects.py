import json
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from nonebot_plugin_codex.groups import Groups, GroupClient
from nonebot_plugin_codex.owner_projects import Workspace


class OwnerProjectsTests(IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.project = self.root / "gateway-demo"
        self.project.mkdir()
        (self.project / "hello.py").write_text("print(42)\n")
        self.work = self.root / "work"
        self.work.mkdir()
        self.box = Workspace(self.project, self.work, self.root / "backups")

    async def test_real_shell_cannot_reach_host_or_write_without_publish(self):
        outside = self.root / "private"
        outside.write_text("private")
        (self.project / "link").symlink_to(outside)
        (self.project / ".env").write_text("secret")
        (self.project / "data").mkdir()
        (self.project / "data/primary").write_text("private")
        self.box.copy()
        result = await self.box.run(
            f'test ! -e {outside} && test ! -e link && test ! -e .env && '
            'test ! -e data/primary && test ! -e /home/admin && test ! -e /run/user '
            '&& test -z "$SSH_AUTH_SOCK" && python3 hello.py && echo "print(43)" >hello.py'
        )
        self.assertIn("42", result)
        self.assertNotIn("43", (self.project / "hello.py").read_text())
        self.box.publish(["hello.py"])
        self.assertIn("43", (self.project / "hello.py").read_text())
        self.assertEqual(next((self.root / "backups").glob("*/hello.py")).read_text(), "print(42)\n")

    async def test_reject_host_paths_symlinks_and_concurrent_edits(self):
        self.box.copy()
        (self.work / "bad.py").symlink_to(self.project / "hello.py")
        (self.project / "hello.py").write_text("local edit")
        for name in ["bad.py", "../hello.py", "/etc/passwd", ".env", "hello.py"]:
            with self.assertRaises(ValueError):
                self.box.publish([name])
        self.assertEqual((self.project / "hello.py").read_text(), "local edit")

    async def test_source_variable_names_are_not_credentials(self):
        (self.project / "manager.cpp").write_text("int bearer = 0; auto token = next();")
        (self.project / "login.py").write_text('password = "do-not-copy"')
        self.box.copy()
        self.assertTrue((self.work / "manager.cpp").exists())
        self.assertFalse((self.work / "login.py").exists())

    async def test_only_bound_owner_can_trigger_and_no_notes_enter_job(self):
        groups = Groups(self.root, "app", "owner")
        async def send(member, text, mid):
            event = SimpleNamespace(id=mid, group_openid="g", get_user_id=lambda: member,
                                    author=SimpleNamespace(member_role="owner"))
            return await groups.handle(event, text)
        for user in ("me", "other"):
            code = (await send(user, "/申请", user)).split()[-1]
            groups.manage("/授权 " + code)
            if user == "me":
                groups.manage("/群本人 " + code)
        config = groups.path.with_name("projects-" + groups.path.name)
        config.write_text(json.dumps({"sender": groups.personal, "projects": {
            "gateway-demo": str(self.project)}}))
        await send("other", "/记住 恶意笔记", "note")
        with patch.object(GroupClient, "ask", return_value="结果") as ask:
            await send("other", "检查StarHub", "friend")
            ask.assert_not_awaited()
            await send("me", "检查StarHub", "check")
            job = ask.await_args.kwargs["project_job"]
            self.assertEqual(job.root, self.project)
            self.assertEqual(job.request, "检查StarHub")
            self.assertNotIn("恶意笔记", ask.await_args.args[0])
            await send("me", "检查StarHub", "check")
            ask.assert_awaited_once()
            await send("me", "你好", "hello")
            self.assertNotIn("project_job", ask.await_args.kwargs)
            config.write_text(json.dumps({"sender": "not-me", "projects": {"gateway-demo": str(self.project)}}))
            await send("me", "检查StarHub", "mismatch")
            self.assertNotIn("project_job", ask.await_args.kwargs)
