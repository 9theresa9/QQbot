"""Join a pinned local Codex thread over the daemon's Unix WebSocket."""

import asyncio
import json
from hashlib import sha256
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import websockets
from websockets.exceptions import WebSocketException

from .shared import SENSITIVE, qq_message, write

SOCKET = Path.home() / ".codex/app-server-control/app-server-control.sock"


class Rpc:
    def __init__(self, ws):
        self.ws = ws
        self.seq = 0
        self.events = []

    async def call(self, method, **params):
        self.seq += 1
        await self.ws.send(
            json.dumps({"id": self.seq, "method": method, "params": params})
        )
        async with asyncio.timeout(20):
            while True:
                msg = json.loads(await self.ws.recv())
                if "method" in msg:
                    if "id" not in msg and msg["method"] in (
                        "item/completed",
                        "turn/completed",
                    ):
                        self.events.append(msg)
                    continue
                if msg.get("id") == self.seq:
                    if "error" in msg:
                        raise RuntimeError(method)
                    return msg["result"]

    async def answer(self, tid, turn, on_progress=None):
        answer = ""
        while True:
            msg = (
                self.events.pop(0) if self.events else json.loads(await self.ws.recv())
            )
            p = msg.get("params") or {}
            if p.get("threadId") != tid or "id" in msg:
                continue
            if msg.get("method") == "item/completed" and p.get("turnId") == turn:
                item = p["item"]
                if item["type"] == "agentMessage":
                    text = item["text"].strip()
                    if item.get("phase") == "commentary":
                        if (
                            on_progress
                            and text
                            and len(text) <= 500
                            and not SENSITIVE.search(text)
                        ):
                            on_progress(text)
                    else:
                        answer = text
            if msg.get("method") == "turn/completed" and p["turn"]["id"] == turn:
                if p["turn"]["status"] != "completed" or not answer:
                    raise RuntimeError("turn incomplete")
                return answer


@asynccontextmanager
async def connect(*, group=False, experimental=False):
    try:
        async with websockets.unix_connect(
            str(SOCKET),
            uri="ws://localhost/",
            proxy=None,
            max_size=32 * 1024 * 1024,
            open_timeout=5,
            close_timeout=2,
        ) as ws:
            rpc = Rpc(ws)
            await rpc.call(
                "initialize",
                clientInfo={
                    "name": "qq_group" if group else "qq_private",
                    "version": "0.2.0",
                },
                capabilities={"experimentalApi": group or experimental},
            )
            await ws.send('{"method":"initialized"}')
            yield rpc
    except WebSocketException as exc:
        raise RuntimeError("daemon connection") from exc


def session_code(tid):
    return sha256(tid.encode()).hexdigest()[:12]


async def session_pages(rpc):
    cursor = None
    while True:
        result = await rpc.call("thread/list", currentAccountOnly=True, archived=False,
                                cursor=cursor, limit=10, sortDirection="desc")
        yield result["data"]
        cursor = result.get("nextCursor")
        if not cursor:
            break


async def rate_limits():
    try:
        async with asyncio.timeout(10), connect() as rpc:
            limits = (await rpc.call("account/rateLimits/read"))["rateLimits"]
    except (OSError, TimeoutError, RuntimeError, ValueError, KeyError, TypeError):
        return "暂时查不到 Codex 额度，请稍后重试。"

    lines = []
    for key in ("primary", "secondary"):
        window = limits.get(key) if isinstance(limits, dict) else None
        if not isinstance(window, dict):
            continue
        used = window.get("usedPercent")
        if not isinstance(used, (int, float)) or not 0 <= used <= 100:
            continue
        minutes = window.get("windowDurationMins")
        label = "主额度" if key == "primary" else "次额度"
        if isinstance(minutes, int) and minutes > 0:
            label = {300: "5 小时", 10080: "每周"}.get(minutes, f"{minutes} 分钟")
        line = f"{label}剩余 {100 - used:g}%"
        reset = window.get("resetsAt")
        if reset is not None:
            try:
                when = datetime.fromtimestamp(reset, ZoneInfo("Asia/Shanghai"))
                line += f"，{when:%m月%d日 %H:%M} 重置"
            except (ValueError, OverflowError, TypeError, OSError):
                pass
        lines.append(line)
    if not lines:
        return "当前账号暂无可用的额度信息。"
    return "Codex 额度（北京时间）\n" + "\n".join(lines)


class Native:
    def __init__(self, cwd, root, owner_name="17"):
        self.owner_name = owner_name
        self.progress = None
        self.cwd = cwd
        self.root = root
        self.primary = str(UUID((root / "primary").read_text().strip()))
        self.current = root / "active-thread"

    def selected(self):
        if not self.current.exists():
            return self.primary
        value = self.current.read_text().strip()
        return value if value == "new" else str(UUID(value))

    def reset(self):
        write(self.current, "new")

    def home(self):
        write(self.current, self.primary)

    async def attach(self, rpc):
        tid = self.selected()
        if tid == "new":
            result = await rpc.call(
                "thread/start",
                cwd=str(self.cwd),
                sandbox="read-only",
                approvalPolicy="never",
            )
            tid = str(UUID(result["thread"]["id"]))
            write(self.current, tid)
        else:
            result = await rpc.call("thread/resume", threadId=tid, excludeTurns=True)
        if result["thread"]["id"] != tid or Path(result["cwd"]).resolve() != self.cwd:
            raise RuntimeError("wrong thread or cwd")
        if result["sandbox"]["type"] != "readOnly" or result["approvalPolicy"] not in (
            "on-request",
            "never",
        ):
            return tid, "restricted"
        return tid, result["thread"]["status"]["type"]

    def record_progress(self, text):
        self.progress = text

    async def ask(self, text, *, shared=None):
        self.progress = None
        async with connect() as rpc:
            tid, state = await self.attach(rpc)
            if state == "idle":
                await asyncio.sleep(0.4)
                state = (await rpc.call("thread/read", threadId=tid))["thread"][
                    "status"
                ]["type"]
            if state == "active":
                return "这条会话正在处理另一端的任务。消息未提交，请稍后重发。"
            if state != "idle":
                return "会话暂不可用或权限超出只读范围，消息未提交。"
            prompt = shared.prompt(text) if shared else qq_message(text, self.owner_name)
            return await run_turn(rpc, tid, prompt, self.record_progress)

    async def status(self):
        if self.selected() == "new":
            return "等待新对话的第一条消息。"
        try:
            async with connect() as rpc:
                tid, state = await self.attach(rpc)
                label = "主会话" if tid == self.primary else "独立会话"
                return (
                    label
                    + " · "
                    + {
                        "idle": "空闲",
                        "active": "正在处理",
                        "restricted": "权限不匹配",
                    }.get(state, "暂不可用")
                )
        except (OSError, TimeoutError, RuntimeError, ValueError, KeyError):
            return "暂时无法连接原会话，未切换。"


async def run_turn(rpc, tid, prompt, on_progress=None, **options):
    result = await rpc.call(
        "turn/start",
        threadId=tid,
        clientUserMessageId=str(uuid4()),
        input=[{"type": "text", "text": prompt}],
        **options,
    )
    turn = result["turn"]["id"]
    try:
        return await rpc.answer(tid, turn, on_progress)
    except asyncio.CancelledError:
        try:
            async with asyncio.timeout(3):
                await rpc.call("turn/interrupt", threadId=tid, turnId=turn)
        except (OSError, TimeoutError, WebSocketException, RuntimeError):
            pass
        raise
