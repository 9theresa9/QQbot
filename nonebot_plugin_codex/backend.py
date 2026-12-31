"""QQ 与对话后端共享的契约。实例只恢复自己的会话，不接受来自消息的任意会话 ID。"""

from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from hashlib import sha256
from typing import Protocol, runtime_checkable

type Progress = Callable[[str], None]


@dataclass(frozen=True, slots=True)
class Session:
    """state 为 active、approval、input、idle、unloaded、error 或 unknown。"""

    id: str
    state: str
    title: str | None = None
    cwd: str | None = None
    preview: str | None = None


@dataclass(frozen=True, slots=True)
class Turn:
    """正文默认留空。ended_at 使用 Unix 秒，轮次从最近一轮向前计数。"""

    state: str
    ended_at: int | None = None
    question: str = ""
    answer: str = ""


def session_code(session_id: str) -> str:
    """保持 QQ 私聊和群聊使用的公开短编号一致。"""
    return sha256(session_id.encode()).hexdigest()[:12]


class Sessions(Protocol):
    """只列出当前账号可见的未归档会话。轮次从最近一轮 1 开始。"""

    async def list_sessions(self, cursor: str | None = None) -> tuple[list[Session], str | None]: ...

    async def read_session(
        self, session_id: str, *, turn: int = 1, include_text: bool = False
    ) -> Turn | None: ...


async def session_pages(store: Sessions) -> AsyncIterator[list[Session]]:
    cursor = None
    seen = set()
    while True:
        rows, cursor = await store.list_sessions(cursor)
        if cursor and cursor in seen:
            raise RuntimeError("repeated session cursor")
        yield rows
        if not cursor:
            return
        seen.add(cursor)


@runtime_checkable
class Backend(Sessions, Protocol):
    """send 自动恢复绑定会话，interrupt 只中断本实例发起的轮次。"""

    async def send(self, text: str, *, on_progress: Progress | None = None) -> str: ...
    async def resume(self) -> str | None: ...
    async def status(self) -> str: ...
    async def interrupt(self) -> bool: ...

    # 允许远端异步重置，也保留原有本地同步清除指针的调用方式。
    def reset(self) -> Awaitable[None] | None: ...


@runtime_checkable
class RateLimits(Protocol):
    async def rate_limits(self) -> str: ...


@runtime_checkable
class PrimarySession(Protocol):
    async def return_to_primary(self) -> bool: ...


@runtime_checkable
class Subscription(Protocol):
    async def hold(self, authorized: Callable[[], bool], interval: float) -> None: ...


class Worker(Protocol):
    """同一临时上下文内连续生成，隔离策略由后端验证。"""

    async def generate(self, prompt: str, *, schema: dict) -> str: ...


@runtime_checkable
class IsolatedWork(Protocol):
    """项目参数仅供支持隔离执行的群聊后端使用。"""

    async def send(self, text: str, *, on_progress: Progress | None = None,
                   project_job=None, owner_query=None) -> str: ...
    async def worker(self, sessions: Sessions, base: str, instructions: str) -> Worker: ...


@runtime_checkable
class IsolatedEdit(Protocol):
    async def propose(self, source: str, request: str) -> dict: ...


async def send_text(backend: Backend, text: str, *, on_progress: Progress | None = None,
                    project_job=None, owner_query=None) -> str:
    """普通轮次兼容旧 ask 客户端，带项目授权的轮次必须有隔离能力。"""
    if project_job is not None or owner_query is not None:
        if not isinstance(backend, IsolatedWork):
            raise RuntimeError("project execution unavailable")
        if project_job is not None:
            return await backend.send(text, on_progress=on_progress, project_job=project_job)
        return await backend.send(text, on_progress=on_progress, owner_query=owner_query)
    if isinstance(backend, Backend):
        return await backend.send(text, on_progress=on_progress)
    return await backend.ask(text)
