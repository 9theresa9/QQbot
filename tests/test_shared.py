import json
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from nonebot_plugin_codex.chat import Chat
from nonebot_plugin_codex.client import Client
from nonebot_plugin_codex.pair import Pair
from nonebot_plugin_codex.shared import Shared


class SharedTest(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = d = Path(tmp.name)
        (d / "memory.md").write_text("虚构偏好")
        (d / "source").write_text(str(d / "fake"))
        rows = []
        for role, phase, text in [
            ("user", None, "虚构问题"),
            ("assistant", "commentary", "中间步骤"),
            ("assistant", "final_answer", "虚构回答"),
            ("user", None, "/绑定 hidden"),
            ("assistant", "final_answer", "不要复制"),
        ]:
            rows.append(
                json.dumps(
                    {
                        "type": "response_item",
                        "payload": {
                            "type": "message",
                            "role": role,
                            "phase": phase,
                            "content": [{"type": "input_text", "text": text}],
                        },
                    }
                )
            )
        (d / "fake").write_text("\n".join(rows) + "\n")

    def test_off_and_notes(self):
        self.assertIsNone(Client(self.root, self.root / "personal-thread").shared)
        (self.root / "sharing").write_text("notes")
        s = Shared(self.root)
        s.remember("要点")
        prompt = s.prompt("消息")
        self.assertIn("要点", prompt)
        self.assertNotIn("虚构问题", prompt)
        self.assertIn(
            "【协作者 的 QQ 私聊】", Shared(self.root, "协作者").prompt("新消息")
        )

    def test_no_history(self):
        (self.root / "sharing").write_text("recent")
        self.assertIsNone(Client(self.root, self.root / "personal-thread").shared)
        (self.root / "sharing").write_text("notes")
        c = Client(self.root, self.root / "personal-thread")
        c.reset()
        prompt = c.shared.prompt("新消息")
        self.assertNotIn("虚构回答", prompt)
        self.assertNotIn("hidden", prompt)
        self.assertIn("新消息", prompt)
        self.assertIn("虚构偏好", prompt)

    def test_switch(self):
        old = Pair(self.root, "bot1")
        new = Pair(self.root, "bot2")
        old.bound.write_text("old-id")
        old.ticket.write_text("9999999999 " + sha256(b"abc").hexdigest())
        self.assertFalse(new.accept("old-id", "abc"))
        self.assertFalse(Chat(None, "bot2", new.owner()).allowed("bot2", "old-id"))
        new.ticket.write_text("9999999999 " + sha256(b"new").hexdigest())
        self.assertTrue(new.accept("different-id", "new"))
        c = Chat(None, "bot2", new.owner())
        self.assertFalse(c.allowed("bot2", "old-id"))
        self.assertTrue(c.allowed("bot2", "different-id"))

    def test_paired(self):
        (self.root / "sharing").write_text("paired")
        h = Client(self.root, self.root / "personal-thread").history
        self.assertIn("虚构回答", h.context())
        self.assertNotIn("hidden", h.cli.read_text())
        self.assertNotIn("中间步骤", h.cli.read_text())
        self.assertNotIn("不要复制", h.cli.read_text())
        h.record("QQ提问", "QQ回复")
        h.record("secret: hidden", "不保存")
        self.assertEqual(json.loads(h.qq.read_text())["assistant"], "QQ回复")
        self.assertNotIn("虚构回答", h.qq.read_text())

    def test_older_records(self):
        from nonebot_plugin_codex.history import History

        fake = self.root / "fake"
        template = fake.read_text()
        fake.write_text(
            "".join(
                template.replace(json.dumps("虚构回答")[1:-1], f"第{i}轮")
                for i in range(9)
            )
            + '{"unfinished":'
        )
        h = History(self.root)
        recent = h.context()
        self.assertNotIn("第0轮", recent)
        self.assertIn("第0轮", h.cli.read_text())
        self.assertEqual(len(h.cli.read_text().splitlines()), 9)
        self.assertIn("第8轮", recent)
