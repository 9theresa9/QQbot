"""Use a pinned daemon thread when configured, otherwise use a dedicated app server."""

import asyncio
import json
import os
import signal
from pathlib import Path

from .history import History
from .native import Native
from .shared import Shared, qq_message


class Client:
    def __init__(
        self,
        cwd: Path,
        state: Path,
        command=("codex", "app-server"),
        *,
        owner_name="17",
    ):
        self.cwd, self.state, self.command = cwd, state, command
        self.owner_name = owner_name
        self.native = (
            Native(cwd, state.parent, owner_name)
            if state.name == "personal-thread" and (state.parent / "primary").exists()
            else None
        )
        self.shared = (
            Shared(state.parent, owner_name)
            if state.name == "personal-thread"
            and (state.parent / "sharing").exists()
            and (state.parent / "sharing").read_text().strip() in {"notes", "paired"}
            and (state.parent / "memory.md").is_file()
            else None
        )

        self.history = (
            History(state.parent)
            if not self.native
            and self.shared
            and (state.parent / "sharing").read_text().strip() == "paired"
            else None
        )

    def reset(self):
        if self.native:
            self.native.reset()
        else:
            self.state.unlink(missing_ok=True)

    async def ask(self, text: str) -> str:
        if self.native:
            return await self.native.ask(text, shared=self.shared)
        env = {
            k: os.environ[k]
            for k in ("PATH", "HOME", "LANG", "CODEX_HOME", "USER", "TMPDIR")
            if k in os.environ
        }
        proc = await asyncio.create_subprocess_exec(
            *self.command,
            cwd=self.cwd,
            env=env,
            start_new_session=True,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            limit=16 * 1024 * 1024,
        )
        try:
            if not self.shared:
                return await self._turn(proc, qq_message(text, self.owner_name))
            history = self.history.context() if self.history else ""
            answer = await self._turn(proc, history + self.shared.prompt(text))
            if self.history:
                self.history.record(text, answer)
            return answer
        finally:
            if proc.returncode is None:
                try:
                    os.killpg(proc.pid, signal.SIGTERM)
                    await asyncio.wait_for(proc.communicate(), 3)
                except TimeoutError:
                    os.killpg(proc.pid, signal.SIGKILL)
                    await proc.wait()
                except ProcessLookupError:
                    await proc.wait()

    async def _turn(self, proc, text):
        async def send(data):
            proc.stdin.write(json.dumps(data).encode() + b"\n")
            await proc.stdin.drain()

        async def read():
            while line := await proc.stdout.readline():
                msg = json.loads(line)
                if "method" in msg and "id" in msg:
                    # Never auto-authorize commands, tools or requests for credentials.
                    await send(
                        {
                            "id": msg["id"],
                            "error": {"code": -32601, "message": "Unsupported request"},
                        }
                    )
                    continue
                return msg
            raise RuntimeError("app-server closed")

        async def call(i, method, params):
            await send({"id": i, "method": method, "params": params})
            while True:
                msg = await read()
                if msg.get("id") == i:
                    if "error" in msg:
                        raise RuntimeError(method)
                    return msg["result"]
                pending.append(msg)

        pending = []
        await call(
            1, "initialize", {"clientInfo": {"name": "qq_private", "version": "0.1.0"}}
        )
        await send({"method": "initialized"})
        options = {
            "cwd": str(self.cwd),
            "approvalPolicy": "never",
            "sandbox": "read-only",
        }
        if self.state.exists():
            result = await call(
                2,
                "thread/resume",
                dict(
                    options, threadId=self.state.read_text().strip(), excludeTurns=True
                ),
            )
        else:
            result = await call(2, "thread/start", options)
        tid = result["thread"]["id"]
        pending.clear()
        turn = (
            await call(
                3,
                "turn/start",
                {"threadId": tid, "input": [{"type": "text", "text": text}]},
            )
        )["turn"]["id"]
        self.state.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        tmp = self.state.with_suffix(".tmp")
        tmp.write_text(tid)
        tmp.replace(self.state)
        answer = ""
        while True:
            msg = pending.pop(0) if pending else await read()
            p = msg.get("params", {})
            if p.get("threadId") != tid:
                continue
            if msg.get("method") == "item/completed" and p.get("turnId") == turn:
                item = p["item"]
                if item["type"] == "agentMessage" and item.get("phase") != "commentary":
                    answer = item["text"].strip()
            if msg.get("method") == "turn/completed" and p["turn"]["id"] == turn:
                if p["turn"]["status"] != "completed" or not answer:
                    raise RuntimeError("turn failed")
                return answer
