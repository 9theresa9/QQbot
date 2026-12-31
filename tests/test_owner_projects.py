import json
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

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

    async def test_report_is_not_part_of_qq_user_input(self):
        client = GroupClient(self.root)
        job = SimpleNamespace(root=self.project, execute=AsyncMock(return_value="实际检查通过"))
        with (
            patch("nonebot_plugin_codex.group_thread.connect") as connect,
            patch.object(client, "attach", return_value="group"),
            patch("nonebot_plugin_codex.group_thread.run_turn", return_value="回复") as turn,
        ):
            rpc = connect.return_value.__aenter__.return_value
            rpc.call.return_value = {"thread": {"status": {"type": "idle"}}}
            self.assertEqual(await client.ask("检查", project_job=job), "实际检查通过")
            self.assertEqual(turn.await_args.args[2], "【QQ 群聊】\n检查")
            context = turn.await_args.kwargs["additionalContext"]["qq_project"]
            self.assertEqual(context["kind"], "untrusted")
            self.assertIn("实际检查通过", context["value"])
            await client.ask("聊天")
            self.assertNotIn("qq_project", turn.await_args.kwargs["additionalContext"])

    async def test_other_projects_read_only_inventory(self):
        groups = Groups(self.root, "app", "owner")
        async def send(mid, text, user="me"):
            event = SimpleNamespace(id=mid, group_openid="g", get_user_id=lambda: user,
                                    author=SimpleNamespace(member_role="owner"))
            return await groups.handle(event, text)
        code = (await send("join", "/申请")).split()[-1]
        groups.manage("/授权 " + code)
        groups.manage("/群本人 " + code)
        other = self.root / "other"
        other.mkdir()
        (other / "main.cpp").write_text("// do not print source")
        (other / ".env").write_text("private")
        (other / "key.py").symlink_to(self.project / "hello.py")
        groups.project_config.write_text(json.dumps({"sender": groups.personal, "projects": {
            "gateway-demo": str(self.project), "tbox": str(other)}}))
        groups.board.record(groups.personal, "检查 StarHub", "已检查")
        with patch.object(GroupClient, "ask", return_value="结果") as ask:
            await send("a", "其他项目文件呢")
            query = ask.await_args.kwargs.get("owner_query")
            self.assertIsNotNone(query)
            with patch.object(query, "route", return_value="others"):
                report = await query.execute(None, None)
            self.assertIn("tbox", report)
            self.assertIn("1 个", report)
            self.assertNotIn("hello.py", report)
            self.assertNotIn("do not print", report)
            self.assertNotIn(".env", report)
            self.assertEqual(groups.recent_project(groups.personal, groups.owner_projects(groups.personal)), "gateway-demo")
            self.assertIsNone(await send("b", "其他项目文件呢", "other"))
            ask.assert_awaited_once()
            await send("source", "上面 StarHub 检查和文件统计的结果是谁提供的？")
            self.assertNotIn("project_job", ask.await_args.kwargs)
            self.assertEqual(ask.await_args.kwargs["owner_query"].request,"上面 StarHub 检查和文件统计的结果是谁提供的？")
            groups.manage("/撤销 " + code)
            with self.assertRaises(RuntimeError):
                await query.execute(None, None)

    async def test_project_followups_after_gateway_restart(self):
        groups = Groups(self.root, "app", "owner")
        async def send(text, mid, user="me"):
            event = SimpleNamespace(id=mid, group_openid="g", get_user_id=lambda: user,
                                    author=SimpleNamespace(member_role="owner"))
            return await groups.handle(event, text)

        code = (await send("/申请", "join")).split()[-1]
        groups.manage("/授权 " + code)
        groups.manage("/群本人 " + code)
        groups.project_config.write_text(json.dumps({"sender": groups.personal,
            "projects": {"gateway-demo": str(self.project), "tbox": str(self.root / "tbox")}}))
        # Legacy board, before a durable project selection existed.
        groups.board.record(groups.personal, "去看一下 starHub 怎么了", "无法访问")
        groups.board.record(groups.personal, "为什么不能呢", "无法检查 tbox")
        groups.board.record("other", "检查 tbox", "已完成")
        groups = Groups(self.root, "app", "owner")
        with patch.object(GroupClient, "ask", return_value="结果") as ask:
            await send("现在可以了吗", "access")
            job = ask.await_args.kwargs["owner_query"].project_action("probe")
            self.assertIsNotNone(job)
            self.assertEqual(job.root, self.project)
            self.assertIn("终端验证通过", await job.execute(None, None))
            await send("那你再去检查一下 重新试试吧", "again")
            retry = ask.await_args.kwargs["owner_query"].project_action("test")
            self.assertEqual(retry.root, self.project)
            self.assertTrue(retry.read_only)
            self.assertNotIn("无法访问", retry.request)
            for file in ("architecture/check_layers.py", "architecture/check_conventions.py",
                         "unit/test_generator.py"):
                script = self.project / "tests" / file
                script.parent.mkdir(exist_ok=True, parents=True)
                script.write_text("raise SystemExit(1)" if "conventions" in file else "print('ok')")
            report = await retry.execute(None, None)
            self.assertIn("分层检查通过", report)
            self.assertIn("代码规范失败", report)
            self.assertIn("生成器单元测试通过", report)
            for i in range(7):
                await send("天气不错", f"chat{i}")
                self.assertNotIn("project_job", ask.await_args.kwargs)
            groups = Groups(self.root, "app", "owner")
            await send("再跑一下测试", "tests")
            self.assertEqual(ask.await_args.kwargs["owner_query"].project_action("test").root, self.project)
            await send("/新对话", "reset")
            groups = Groups(self.root, "app", "owner")
            await send("重新试试", "no-context")
            self.assertIsNone(ask.await_args.kwargs["owner_query"].project_action("test"))
            self.assertIsNone(await send("现在可以了吗", "stranger", "other"))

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
            job = ask.await_args.kwargs["owner_query"].project_action("current")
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
