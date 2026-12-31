import asyncio
import json
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from nonebot_plugin_codex.groups import GroupClient, Groups


class OwnerControlsTests(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.repo = self.root / "gateway-demo"
        self.repo.mkdir()
        self.groups = Groups(self.root, "app", "owner")
        self.seq = 0
        for who in ("me", "other"):
            code = (await self.send("/申请", who)).split()[-1]
            self.groups.manage("/授权 " + code)
            if who == "me":
                self.groups.manage("/群本人 " + code)
        self.groups.project_config.write_text(json.dumps({
            "sender": self.groups.personal, "projects": {"gateway-demo": str(self.repo)},
            "services": ["qq-codex.service"], "share_sessions": True,
        }))

    async def send(self, text, who="me"):
        self.seq += 1
        e = SimpleNamespace(id=str(self.seq), group_openid="group", get_user_id=lambda: who,
                            author=SimpleNamespace(member_role="owner"))
        return await self.groups.handle(e, text)

    async def test_read_questions_never_enable_writeback(self):
        with patch.object(GroupClient, "ask", return_value="ok") as ask:
            for q in ("StarHub 修改完成了吗？", "StarHub 的 README.md 要怎么修改？",
                      "StarHub 更新了吗", "StarHub 有没有修改", "StarHub 先别动，只看修改记录",
                      "检查 StarHub 并运行分层测试", "StarHub 需要修改哪些文件",
                      "帮我分析一下 StarHub 的修改方案", "不要修改 StarHub，检查问题"):
                await self.send(q)
                query = ask.await_args.kwargs["owner_query"]
                self.assertTrue(query.project_action("current").read_only, q)
                self.assertIsNone(query.project_action("edit"), q)
            for q in ("把 StarHub 的 README.md 修改成新标题并保存", "请修复 StarHub 的单元测试"):
                await self.send(q)
                self.assertFalse(ask.await_args.kwargs["owner_query"].project_action("edit").read_only, q)

    async def test_owner_dialogue_task_scope_and_direct_final_answer(self):
        config = json.loads(self.groups.project_config.read_text())
        config["projects"]["tbox"] = str(self.root / "tbox")
        self.groups.project_config.write_text(json.dumps(config))
        self.groups.board.data["owner_project"] = {"sender":self.groups.personal,"name":"gateway-demo"}
        listing = {"data": [
            {"cwd":str(self.repo), "id":"first", "status":{"type":"idle"}},
            {"cwd":str(self.root/"tbox"), "id":"second", "status":{"type":"active"}},
            {"cwd":str(self.root/"private"), "id":"third", "status":{"type":"active"}},
        ]}
        with (patch("nonebot_plugin_codex.group_thread.connect") as conn,
              patch.object(GroupClient, "attach", return_value="group"),
              patch.object(GroupClient, "worker", return_value="selector"),
              patch("nonebot_plugin_codex.owner_projects.run_turn", side_effect=[
                  '{"route":"all_tasks"}', '{"route":"other_tasks"}', '{"route":"current"}']) as choose,
              patch("nonebot_plugin_codex.owner_projects.ProjectJob.execute",return_value="项目实际检查结果") as check,
              patch("nonebot_plugin_codex.group_thread.run_turn",
                    side_effect=["两个项目", "另外还有 tbox", "Codex 的最终检查回答"]) as turn):
            rpc = conn.return_value.__aenter__.return_value
            idle = {"thread":{"status":{"type":"idle"}}}
            rpc.call.side_effect = [idle,listing,idle,listing,idle]
            self.assertIn("仅限", await self.send("检索一下本机任务","other"))
            choose.assert_not_awaited()
            self.assertEqual(await self.send("检索一下本机任务"), "两个项目")
            first = turn.await_args.kwargs["additionalContext"]["qq_project"]["value"]
            self.assertIn("gateway-demo",first)
            self.assertIn("tbox",first)
            self.assertEqual(await self.send("除了这个项目呢"),"另外还有 tbox")
            self.assertIn("检索一下本机任务",choose.await_args.args[2])
            self.assertIn("除了这个项目呢",turn.await_args.args[2])
            second = turn.await_args.kwargs["additionalContext"]["qq_project"]["value"]
            self.assertIn("tbox",second)
            self.assertIn("1 个正在执行",second)
            self.assertNotIn("gateway-demo ·",second)
            self.assertNotIn("private",second)
            check.assert_not_awaited()
            self.assertEqual(await self.send("帮我检查 StarHub 的源码"),"Codex 的最终检查回答")
            check.assert_awaited_once()
            self.assertIn("项目实际检查结果",turn.await_args.kwargs["additionalContext"]["qq_project"]["value"])
            self.assertEqual(choose.await_count,3)
            self.assertIn("codex current final", (self.root / "group-delivery.log").read_text())

    async def test_legacy_context_and_unknown_action_cannot_publish(self):
        g = self.groups
        g.board.data["owner_project"] = {"sender": g.personal, "name": "gateway-demo"}
        g.board.record(g.personal, "检索一下本机任务", "历史回答")
        g.board.record(g.personal, "除了这个项目呢", "旧版错误的文件报告")
        with (patch("nonebot_plugin_codex.group_thread.connect") as conn,
              patch.object(GroupClient, "attach", return_value="group"),
              patch.object(GroupClient, "worker", return_value="selector"),
              patch("nonebot_plugin_codex.owner_projects.run_turn", side_effect=[
                  '{"route":"other_tasks"}', '{"route":"edit"}', '{"route":"shell"}']) as choose,
              patch("nonebot_plugin_codex.owner_projects.ProjectJob.execute") as check,
              patch("nonebot_plugin_codex.group_thread.run_turn", return_value="回答") as final):
            rpc = conn.return_value.__aenter__.return_value
            rpc.call.return_value = {"thread": {"status": {"type": "idle"}}}
            await self.send("除了这个项目呢")
            prompt = json.loads(choose.await_args.args[2])
            self.assertIsNone(prompt["上次查询Codex任务"])
            self.assertIsNone(prompt["上次范围"])
            self.assertIn("检索一下本机任务", prompt["本人最近提问"])
            self.assertNotIn("旧版错误", choose.await_args.args[2])
            await self.send("检查 StarHub 的源码")
            self.assertIn("未执行", final.await_args.kwargs["additionalContext"]["qq_project"]["value"])
            self.assertIn("未完成", await self.send("查看文件"))
            check.assert_not_awaited()

    async def test_write_confirmation_not_duplicated(self):
        async def write(job, client, rpc):
            job.write_result = "已写入 1 个文件，备份编号 tmp123。"
            return job.write_result
        with (patch("nonebot_plugin_codex.group_thread.connect") as conn,
              patch.object(GroupClient, "attach", return_value="group"),
              patch.object(GroupClient, "worker", return_value="selector"),
              patch("nonebot_plugin_codex.owner_projects.run_turn", return_value='{"route":"edit"}'),
              patch("nonebot_plugin_codex.owner_projects.ProjectJob.execute", new=write),
              patch("nonebot_plugin_codex.group_thread.run_turn", side_effect=["保存成功，备份为 tmp123。", "保存成功。"])):
            conn.return_value.__aenter__.return_value.call.return_value = {"thread": {"status":{"type":"idle"}}}
            for _ in range(2):
                answer = await self.send("请修改 StarHub 的 README.md 并保存")
                self.assertEqual(answer.count("tmp123"), 1)

    async def test_followup_refreshes_tasks_not_tests_or_notes(self):
        self.groups.board.data["notes"]["x"] = {"text": "群成员笔记"}
        with patch("nonebot_plugin_codex.groups.connect") as conn:
            conn.return_value.__aenter__.return_value.call.return_value = {"data":[]}
            await self.send("/任务明细 StarHub")
        async def report(text, **kwargs):
            if query := kwargs.get("owner_query"):
                query.selected = "task_details" if "测试" not in query.request else "test"
                query.checked_tasks = query.checked_details = query.selected == "task_details"
            return "ok"
        with patch.object(GroupClient, "ask", side_effect=report) as ask:
            for text in ("你再看一下", "重新试试", "再查一下呢"):
                self.groups = Groups(self.root, "app", "owner")
                await self.send(text)
                self.assertNotIn("群成员笔记", ask.await_args.args[0])
                query = ask.await_args.kwargs["owner_query"]
                self.assertTrue(query.previous_tasks and query.previous_details, text)
            await self.send("再跑一下 StarHub 的测试")
            self.assertTrue(ask.await_args.kwargs["owner_query"].project_action("current").read_only)
            await self.send("重新试试")
            self.assertFalse(ask.await_args.kwargs["owner_query"].previous_tasks)

    async def test_status_during_project_work_does_not_change_target(self):
        config = json.loads(self.groups.project_config.read_text())
        config["projects"]["tbox"] = str(self.root / "tbox")
        self.groups.project_config.write_text(json.dumps(config))
        self.groups.board.data["owner_project"] = {"name": "tbox", "sender": self.groups.personal}
        started, finish = asyncio.Event(), asyncio.Event()

        async def busy(*args, **kwargs):
            kwargs["owner_query"].selected = "current"
            started.set()
            await finish.wait()
            return "已检查"

        with (patch.object(GroupClient, "ask", side_effect=busy),
              patch("nonebot_plugin_codex.groups.connect") as conn):
            rpc = conn.return_value.__aenter__.return_value
            rpc.call.return_value = {"data": []}
            task = asyncio.create_task(self.send("检查 StarHub"))
            try:
                await asyncio.wait_for(started.wait(), 2)
                self.assertIn("gateway-demo", await self.send("/状态"))
                answer = await self.send("/任务状态")
                self.assertIn("gateway-demo", answer)
                self.assertIn("群聊项目操作", answer)
                self.assertIn("tbox", await self.send("/任务状态 tbox"))
                self.assertIn("上一条", await self.send("帮我检查 tbox"))
                self.assertFalse(self.groups.board.data["turns"])
            finally:
                finish.set()
                await task
            self.assertEqual(self.groups.board.data["owner_project"]["name"], "gateway-demo")

    async def test_conversation_topics_and_project_names_do_not_overlap(self):
        self.assertEqual(Groups.project_names("outbox 队列", {"tbox": "/tmp"}), [])
        self.assertEqual(Groups.project_names("查看TBox的文件", {"tbox": "/tmp"}), ["tbox"])

    async def test_replay_does_not_restart_twice(self):
        with patch("nonebot_plugin_codex.owner_controls.systemctl", new_callable=AsyncMock) as run:
            await self.send("/重启服务 qq-codex")
            self.groups = Groups(self.root,"app","owner")
            self.seq -= 1
            self.assertIsNone(await self.send("/重启服务 qq-codex"))
            run.assert_awaited_once()
            await self.send("/重启服务 qq-codex")
            self.assertEqual(run.await_count, 2)

    async def test_disable_permissions_during_reply_and_pagination(self):
        config = self.groups.project_config
        settings = config.read_text()
        async def revoke(*args, **kwargs):
            config.unlink()
            return "不再可见"
        with patch.object(GroupClient, "ask", side_effect=revoke):
            self.assertNotIn("不再可见", await self.send("检查 StarHub") or "")
        config.write_text(settings)
        with patch.object(GroupClient, "ask", return_value="字"*920):
            self.assertIn("/继续", await self.send("检查 StarHub"))
            config.unlink()
            self.assertNotIn("字", await self.send("/继续"))

    async def test_codex_tasks_in_context_and_busy_group(self):
        groups = self.groups
        groups.board.record(groups.personal, "gateway-demo 现在是否还在运行", "程序状态未知")
        groups.board.record("other", "不可信历史", "其他成员答复")
        groups.board.data["notes"]["x"] = {"text": "不可信笔记"}
        listing = {"data": [
            {"id": "secret-id", "name": "私密标题", "cwd": str(self.repo / "src"),
             "status": {"type": "active", "activeFlags": []}},
            {"id": "unrelated", "cwd": str(self.repo) + "-old", "status": {"type": "active"}},
        ], "nextCursor": "more"}
        second = {"data": [{"id": "old", "cwd": str(self.repo), "status": {"type": "notLoaded"}}]}
        with (patch("nonebot_plugin_codex.group_thread.connect") as conn,
              patch.object(GroupClient, "attach", return_value="group"),
              patch.object(GroupClient, "worker", return_value="selector"),
              patch("nonebot_plugin_codex.group_thread.run_turn",
                    side_effect=["gateway-demo 有 1 个正在执行。", "未发现正在执行的会话。"]) as turn,
              patch("nonebot_plugin_codex.owner_projects.run_turn", return_value='{"route":"tasks"}') as choose):
            rpc = conn.return_value.__aenter__.return_value
            idle = {"thread": {"status": {"type": "idle"}}}
            rpc.call.side_effect = [idle, listing, second, idle, second]
            result = await self.send("我的意思是codex任务有没有在跑")
            self.assertEqual("gateway-demo 有 1 个正在执行。", result)
            report = turn.await_args.kwargs["additionalContext"]["qq_project"]["value"]
            self.assertIn("1 个正在执行", report)
            for private in ("secret-id", "私密标题", str(self.repo)):
                self.assertNotIn(private, report)
            self.assertEqual(rpc.call.await_args_list[1].args[0], "thread/list")
            self.assertTrue(rpc.call.await_args_list[1].kwargs["currentAccountOnly"])
            self.assertEqual(rpc.call.await_args.kwargs["cursor"], "more")
            self.groups = Groups(self.root, "app", "owner")
            self.assertIn("未发现正在执行", await self.send("那它这会儿忙不忙呀"))
            prompt = choose.await_args.args[2]
            self.assertIn("我的意思是codex任务有没有在跑", prompt)
            self.assertNotIn("不可信", prompt)
            self.assertNotIn("程序状态未知", prompt)
            self.assertEqual(rpc.call.await_count, 5)
        self.groups.group_client().busy = True
        with (patch("nonebot_plugin_codex.groups.connect") as conn,
              patch("nonebot_plugin_codex.owner_projects.OwnerQuery.route", return_value="tasks")):
            rpc = conn.return_value.__aenter__.return_value
            self.assertIsNone(await self.send("/任务状态 StarHub", "other"))
            self.assertIn("项目", await self.send("/任务状态 未登记"))
            rpc.call.assert_not_awaited()
            rpc.call.side_effect = [listing, second, second, TimeoutError()]
            self.assertIn("1 个正在执行", await self.send("/任务状态 StarHub"))
            self.assertIn("未发现正在执行", await self.send("那现在呢？"))
            self.assertIn("无法确认", await self.send("gateway-demo 的 Codex 任务还在跑吗"))

    async def test_task_followups_use_only_turn_headers(self):
        from nonebot_plugin_codex.owner_controls import session_code
        code = session_code("thread-a")
        self.groups.board.data["owner_project"] = {
            "sender": self.groups.personal, "name": "gateway-demo", "tasks": True}
        listing = {"data": [
            {"id": "thread-a", "name": "私密项目名", "preview": "隐私预览",
             "cwd": str(self.repo), "status": {"type":"notLoaded"}},
            {"id": "thread-b", "name": "别的项目", "cwd": str(self.root), "status": {"type":"active"}},
        ]}
        with (patch("nonebot_plugin_codex.group_thread.connect") as conn,
              patch.object(GroupClient, "attach", return_value="group"),
              patch.object(GroupClient, "worker", return_value="selector"),
              patch("nonebot_plugin_codex.owner_projects.run_turn", return_value='{"route":"task_details"}'),
              patch("nonebot_plugin_codex.group_thread.run_turn",
                    return_value=f"{code} 上一轮正常结束，不能据此判断项目完成。") as turn):
            rpc = conn.return_value.__aenter__.return_value
            for q in ("检查任务有没有完成", "你看看是什么任务", "你重新去检索一下本机任务",
                      "目前codex任务做的怎么样了 有哪些任务没有做完"):
                rpc.call.side_effect = [{"thread": {"status":{"type":"idle"}}}, listing, {"data":[
                    {"itemsView":"notLoaded", "status":"completed", "completedAt":1798710055}]}]
                answer = await self.send(q)
                self.assertIn("不能据此判断项目完成", answer)
                report = turn.await_args.kwargs["additionalContext"]["qq_project"]["value"]
                for expected in (code, "正常结束", "17:40:55"):
                    self.assertIn(expected, report)
                for hidden in ("私密项目名", "隐私预览", "别的项目", "thread-a"):
                    self.assertNotIn(hidden, report)
                rpc.call.assert_awaited_with("thread/turns/list", threadId="thread-a", limit=1,
                                            sortDirection="desc", itemsView="notLoaded")

    async def test_task_details_only_share_enabled_titles_and_no_previews(self):
        config = json.loads(self.groups.project_config.read_text())
        config["share_task_titles"] = True
        self.groups.project_config.write_text(json.dumps(config))
        command = "/任务明细 StarHub"
        with patch("nonebot_plugin_codex.groups.connect") as conn:
            rpc = conn.return_value.__aenter__.return_value
            self.assertIsNone(await self.send(command, "other"))
            rpc.call.assert_not_awaited()
            rpc.call.side_effect = [{"data": [
                {"id":str(i), "cwd":str(self.repo), "status":{"type":"notLoaded"},
                 "name":name, "preview":"不应显示的正文"}
                for i, name in enumerate(("架构评审", "密码:secret", None))]},
                {"data":[{"status":"interrupted"}]}, {"data":[{"status":"failed"}]}, RuntimeError()]
            reply = await self.send(command)
            for value in ("架构评审", "被中断", "失败", "状态不可用"):
                self.assertIn(value, reply)
            for value in ("secret", "不应显示的正文"):
                self.assertNotIn(value, reply)
            config["share_sessions"] = False
            self.groups.project_config.write_text(json.dumps(config))
            self.assertIn("尚未启用", await self.send(command))
            self.assertEqual(rpc.call.await_count, 4)

    async def test_no_project_no_inference_or_private_turn_reads(self):
        with patch("nonebot_plugin_codex.groups.connect") as conn:
            self.assertIn("项目名", await self.send("/任务状态"))
            conn.assert_not_called()
            rpc = conn.return_value.__aenter__.return_value
            rpc.call.return_value = {"data": [
                {"id":"1", "cwd":str(self.repo), "status":{"type":"active", "activeFlags":["waitingOnApproval"]}},
                {"id":"2", "cwd":str(self.repo), "status":{"type":"active", "activeFlags":["waitingOnUserInput"]}},
                {"id":"3", "cwd":str(self.repo), "status":{"type":"systemError"}},
            ]}
            status = await self.send("/任务状态 gateway-demo")
            for state in ("等待审批", "等待输入", "异常"):
                self.assertIn(state, status)
            rpc.call.assert_awaited_once()
            self.assertEqual(rpc.call.await_args.args[0], "thread/list")

    async def test_terminal_writes_only_requested_files_after_success(self):
        with patch.object(GroupClient, "ask", return_value="ok") as ask:
            command = "/写回 StarHub main.py echo 'print(7)' >main.py; echo stray >side.py; python3 main.py"
            self.assertIsNone(await self.send(command, "other"))
            ask.assert_not_awaited()
            await self.send(command)
            result = await ask.await_args.kwargs["project_job"].execute(None, None)
            self.assertIn("已写入", result)
            self.assertEqual((self.repo / "main.py").read_text(), "print(7)\n")
            self.assertFalse((self.repo / "side.py").exists())
            await self.send("/写回 StarHub main.py echo broken >main.py; exit 1")
            result = await ask.await_args.kwargs["project_job"].execute(None, None)
            self.assertIn("未写回", result)
            self.assertEqual((self.repo / "main.py").read_text(), "print(7)\n")
            await self.send("/终端 StarHub python3 main.py")
            self.assertIn("exit=0\n7", await ask.await_args.kwargs["project_job"].execute(None, None))
            await self.send("请把当前项目的 main.py 修改成打印 8 并保存")
            self.assertFalse(ask.await_args.kwargs["owner_query"].project_action("edit").read_only)
            await self.send("重新试试")
            self.assertTrue(ask.await_args.kwargs["owner_query"].project_action("current").read_only)

    async def test_services_require_bound_owner_exact_name_and_fresh_authorization(self):
        with patch("nonebot_plugin_codex.owner_controls.systemctl", new_callable=AsyncMock,
                   return_value="active") as run:
            self.assertIsNone(await self.send("/重启服务 qq-codex", "other"))
            await self.send("/重启服务 qq-codex;whoami")
            await self.send("/重启服务 ssh")
            run.assert_not_awaited()
            self.assertIn("运行中", await self.send("/查看服务 qq-codex"))
            run.assert_awaited_once_with("qq-codex.service", False)
            await self.send("请重启服务 qq-codex")
            run.assert_awaited_with("qq-codex.service", True)
            self.groups.project_config.unlink()
            self.assertIsNone(await self.send("/重启服务 qq-codex"))
            self.assertEqual(run.await_count, 2)

    async def test_only_selected_session_answer_is_visible(self):
        from nonebot_plugin_codex.owner_controls import list_sessions
        tid = str(uuid4())
        listing = {"data": [{"id": tid, "name": "Example project"}], "nextCursor": None}
        with patch("nonebot_plugin_codex.owner_controls.connect") as conn:
            rpc = conn.return_value.__aenter__.return_value
            rpc.call.return_value = listing
            code = (await list_sessions(1)).splitlines()[1].split()[0]
            self.assertTrue(rpc.call.await_args.kwargs["currentAccountOnly"])
            rpc.call.reset_mock()
            self.assertIsNone(await self.send("/查看会话 " + code, "other"))
            self.assertIsNone(await self.send("/会话列表"))
            rpc.call.assert_not_called()
            rpc.call.side_effect = [listing, {"data": [{"items": [
                {"type": "userMessage", "content": [{"type": "text", "text": "你好"}]},
                {"type": "commandExecution", "command": "private command"},
                {"type": "reasoning", "text": "internal"},
                {"type": "agentMessage", "phase": "commentary", "text": "not final"},
                {"type": "agentMessage", "phase": "final_answer", "text": "答复"},
            ]}]}]
            result = await self.send("/查看会话 " + code)
            self.assertIn("你好", result)
            self.assertIn("答复", result)
            for private in ("private command", "internal", "not final", tid):
                self.assertNotIn(private, result)
            self.assertEqual(rpc.call.await_args.kwargs["threadId"], tid)
            self.assertFalse(self.groups.board.data["turns"])
