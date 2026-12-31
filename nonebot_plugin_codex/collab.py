"""Per-group task board, notes, discussion digest and owner-reviewed requests."""

import json
import os
import re
import shutil
import subprocess
from datetime import datetime, timezone, timedelta
from pathlib import Path

from .shared import SENSITIVE, write
from .history import safe

HELP = """群协作（请 @机器人）
/项目状态 [项目]、/服务状态、/服务器状态
/提交记录 项目、/测试结果 项目、/目录 项目 [子目录] [页码]
/新建任务 内容、/任务列表、/认领 001、/进度 001 内容、/完成 001
/记住 内容、/群笔记、/删除笔记 001、/总结
/申请修改 项目 文件名 修改要求、/申请列表
/状态、/停止、/继续、/新对话
群内请求、笔记与讨论会保存，请勿发送密钥。成员提交的修改申请由机器人主人私聊审核。"""


def now():
    return datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M")


def page(rows, number="1", size=6):
    if not rows:
        return "暂无记录。"
    if not re.fullmatch(r"[1-9]\d{0,5}", number):
        return "页码请用正整数。"
    start = (int(number) - 1) * size
    pages = (len(rows) + size - 1) // size
    if start >= len(rows):
        return f"一共 {pages} 页。"
    return "\n".join(rows[start:start + size]) + (f"\n第 {number}/{pages} 页" if pages > 1 else "")


def short(text, limit=80):
    text = " ".join(text.split())
    return text[:limit] + ("…" if len(text) > limit else "")


def resources():
    mem = {}
    for line in Path("/proc/meminfo").read_text().splitlines():
        key, value = line.split(":", 1)
        if key in ("MemTotal", "MemAvailable"):
            mem[key] = int(value.split()[0])
    disk = shutil.disk_usage("/")
    used = 1 - mem["MemAvailable"] / mem["MemTotal"]
    return (
        f"CPU {os.cpu_count()} 核，1 分钟平均负载 {os.getloadavg()[0]:.2f}\n"
        f"内存使用 {used:.0%}，根分区使用 {disk.used / disk.total:.0%}"
    )


def git_log(root):
    if not (root / ".git").exists() or root.resolve() != root:
        return "项目未配置本地 Git 仓库。"
    result = subprocess.run(
        ["git", "--no-pager", "-c", "log.showSignature=false", "log", "-5",
         "--no-decorate", "--no-notes", "--format=%h %cs %s", "HEAD", "--"],
        cwd=root, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL, timeout=4, text=True, errors="replace",
    )
    if result.returncode:
        return "暂时无法获取提交记录。"
    return "\n".join(
        short(line, 100) if safe(line) else "已隐藏敏感提交说明"
        for line in result.stdout.splitlines()[:5]
    )


def directory(files, path):
    parts = path.split()
    number = parts.pop() if parts and parts[-1].isdigit() else "1"
    prefix = " ".join(parts).strip("/")
    if prefix:
        prefix += "/"
    children = set()
    for name in files:
        if name.startswith(prefix):
            child, sep, _ = name[len(prefix):].partition("/")
            children.add(child + sep)
    if not children:
        return "该目录不在开放清单中。"
    return page(sorted(children), number, 12)


class Board:
    commands = {
        "/项目状态", "/提交记录", "/测试结果", "/目录", "/服务器状态",
        "/新建任务", "/任务列表", "/认领", "/进度", "/完成", "/取消任务",
        "/记住", "/群笔记", "/删除笔记", "/总结", "/申请修改", "/申请列表",
    }

    def __init__(self, root, label, workbench):
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.path = root / "board.json"
        self.label = label
        self.workbench = workbench
        self.data = json.loads(self.path.read_text()) if self.path.exists() else {
            "tasks": {}, "notes": {}, "requests": {}, "turns": [], "seen": [],
        }

    def save(self):
        write(self.path, json.dumps(self.data, ensure_ascii=False))

    def record(self, sender, text, answer):
        if text.startswith("/") or SENSITIVE.search(text + "\n" + answer):
            return
        turns = self.data["turns"]
        turns.append([sender, short(text, 55), short(answer, 85)])
        del turns[:-6]
        self.save()

    def digest(self):
        tasks = list(self.data["tasks"].values())
        active = [t["title"] for t in tasks if t["state"] in ("待认领", "进行中")]
        lines = [f"任务 {len(tasks)} 项，未完成 {len(active)} 项。"]
        if active:
            lines.append("待跟进：" + "、".join(short(s, 35) for s in active[-3:]))
        for sender, question, answer in self.data["turns"][-3:]:
            lines.append(f"{self.label(sender)} · {question}\n答复摘录：{answer}")
        if self.data["notes"]:
            lines.append("最新笔记：" + short(list(self.data["notes"].values())[-1]["text"]))
        return "\n".join(lines)

    def requests(self, number="1"):
        return page([
            f"{i} {r['state']} {self.label(r['sender'])}\n"
            + short(f"{r['project']}/{r['file']} {r['request']}", 125)
            for i, r in reversed(self.data["requests"].items())
        ], number, 4)

    def review(self, ticket, state):
        row = self.data["requests"][ticket]
        row["state"] = state
        self.save()

    def project(self, cmd, args, sender):
        work = self.workbench
        projects = {
            k: v for k, v in work.projects.items() if v.get("group") is True
        } if work else {}
        if not projects:
            return "机器人主人尚未配置开放项目。"
        name, _, rest = args.partition(" ")
        if cmd == "/项目状态" and not name:
            return "\n".join(work.status(p) for p in projects)
        if name not in projects:
            return "可用项目：" + "、".join(projects)
        entry = projects[name]
        if cmd == "/项目状态":
            return work.status(name)
        if cmd == "/测试结果":
            return work.last_check(name)
        if cmd == "/提交记录":
            return git_log(Path(entry["root"]))
        if cmd == "/目录":
            return directory(entry["files"], rest)
        filename, _, request = rest.partition(" ")
        if filename not in entry["files"] or not request.strip() or len(request) > 300:
            return "用法：/申请修改 项目 清单中的文件名 修改要求（最多 300 字）"
        requests = self.data["requests"]
        ticket = f"{len(requests) + 1:03}"
        requests[ticket] = dict(
            project=name, file=filename, request=request, sender=sender,
            state="待审核", created=now(),
        )
        return f"申请 {ticket} 已登记，尚未修改文件。机器人主人可在私聊发送 /修改申请 查看。"

    def handle(self, mid, sender, is_owner, text):
        if mid in self.data["seen"]:
            return None
        cmd, _, args = " ".join(text.split()).partition(" ")
        if len(args) > 550 or SENSITIVE.search(args):
            return "内容过长或可能包含敏感信息，未保存。"
        answer = self.command(cmd, args, sender, is_owner)
        self.data["seen"] = (self.data["seen"] + [mid])[-256:]
        self.save()
        return answer

    def command(self, cmd, args, sender, is_owner):
        tasks = self.data["tasks"]
        notes = self.data["notes"]
        number, _, content = args.partition(" ")
        if cmd == "/服务器状态":
            return resources()
        if cmd in ("/项目状态", "/目录", "/测试结果", "/提交记录", "/申请修改"):
            return self.project(cmd, args, sender)
        if cmd == "/申请列表":
            return self.requests(args or "1")
        if cmd == "/总结":
            return self.digest()
        if cmd == "/记住":
            if not 1 <= len(args) <= 240:
                return "请提供 1 到 240 字的群共享笔记。"
            key = f"{max(map(int, notes), default=0) + 1:03}"
            notes[key] = dict(sender=sender, text=args, created=now())
            return f"已保存群笔记 {key}，发送 /群笔记 查看。"
        if cmd == "/群笔记":
            return page([
                f"{i} {self.label(n['sender'])} · {n['text']}"
                for i, n in reversed(notes.items())
            ], args or "1", 3)
        if cmd == "/删除笔记":
            if number not in notes or not (is_owner or notes[number]["sender"] == sender):
                return "笔记不存在或无权删除。"
            del notes[number]
            return "已删除群笔记。"
        if cmd == "/新建任务":
            if not 1 <= len(args) <= 100:
                return "请写 1 到 100 字的任务内容。"
            key = f"{len(tasks) + 1:03}"
            tasks[key] = dict(title=args, author=sender, assignee=None,
                              state="待认领", progress="", created=now())
            return f"任务 {key} 已创建。发送 /认领 {key} 接手。"
        if cmd == "/任务列表":
            rows = []
            for i, task in reversed(tasks.items()):
                who = self.label(task["assignee"]) if task["assignee"] else ""
                rows.append(f"{i} {task['state']} {who} {task['title']}"
                            + ("\n" + task["progress"] if task["progress"] else ""))
            return page(rows, args or "1", 3)
        task = tasks.get(number)
        if not task or task["state"] in ("已完成", "已取消"):
            return "任务不存在或已结束。"
        if cmd == "/认领":
            if task["assignee"]:
                return "任务已经被认领。"
            task.update(assignee=sender, state="进行中")
        elif cmd == "/取消任务" and (is_owner or sender == task["author"]):
            task["state"] = "已取消"
        elif cmd in ("/进度", "/完成") and (is_owner or sender == task["assignee"]):
            if (cmd == "/进度" and not content) or len(content) > 100:
                return "进度说明请写 1 到 100 字。"
            if content:
                task["progress"] = content
            if cmd == "/完成":
                task["state"] = "已完成"
        else:
            return "无权更新此任务。"
        return f"任务 {number} · {task['state']} {task['progress']}"
