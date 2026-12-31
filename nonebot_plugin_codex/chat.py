import asyncio
import time
from collections import deque
from inspect import isawaitable

from nonebot import logger

from .backend import Backend, PrimarySession, RateLimits, send_text
from .shared import SENSITIVE

PROGRESS_AT = (3, 60, 180)
TASK_TIMEOUT = 55 * 60
CONTROL_TIMEOUT = 20


class Chat:
    def __init__(self, client: Backend, app, owner, owner_name="17", *, project=None):
        self.owner_name = owner_name
        self.client = client
        self.app = app
        self.owner = owner
        self.job = None
        self.active_project = None
        self.pages = deque()
        self.page_authorized = None
        self.ids = deque(maxlen=1024)
        self.started = 0
        self.progress = None
        self.project = project
        self.workbench = None

    def allowed(self, app, owner):
        return bool(self.app and self.owner and self.app == app and self.owner == owner)

    def page(self):
        if self.pages and self.page_authorized and not self.page_authorized():
            self.pages.clear()
            return "权限已变更，已清除剩余内容。"
        if not self.pages:
            return "没有更多内容。"
        page = self.pages.popleft()
        return page + ("\n\n发送 /继续 查看下一页。" if self.pages else "")

    def record_progress(self, text):
        if isinstance(text, str) and 0 < len(text) <= 500 and not SENSITIVE.search(text):
            self.progress = text

    async def _stop(self, job):
        if not job.done() and not job.cancelling():
            try:
                if isinstance(self.client, Backend):
                    async with asyncio.timeout(3):
                        await self.client.interrupt()
            except (OSError, RuntimeError, KeyError, TypeError, ValueError):
                logger.warning("后端中断失败，取消本轮任务")
            finally:
                if not job.done() and not job.cancelling():
                    job.cancel()
        await asyncio.gather(job, return_exceptions=True)

    async def report(self, job, notify):
        last = None
        for index, deadline in enumerate(PROGRESS_AT):
            delay = max(0, self.started + deadline - time.monotonic())
            await asyncio.wait({job}, timeout=delay)
            if job.done() or job.cancelling():
                break
            message = f"收到，{self.owner_name}，我在处理了。"
            if index:
                update = self.progress
                if isinstance(update, str) and update and update != last:
                    last = message = update
                else:
                    elapsed = int(time.monotonic() - self.started)
                    message = f"任务仍在运行，已用 {elapsed} 秒。完成后我会直接回复。"
            try:
                async with asyncio.timeout(8):
                    await notify(message)
            except Exception as exc:  # noqa: BLE001 - optional transport must never discard the result
                logger.warning("QQ 进度发送失败 {}", type(exc).__name__)
                break

    async def handle(self, mid, text, notify=None, *, source=None, project_job=None, owner_query=None):
        if not mid or mid in self.ids:
            return None
        self.ids.append(mid)
        text = text.strip()
        if not text or text == "/帮助":
            return "直接发文字聊天。支持 /额度、/状态、/停止、/继续、/新对话、/测试MD。个人模式支持 /记住 内容、/记忆、/回到主会话。"
        if text == "/测试MD":
            return "## 鹊桥\n\n**原生 Markdown**\n\n- 单聊测试\n- 行内代码 `QueQiao`"
        if text == "/额度":
            if isinstance(self.client, RateLimits):
                try:
                    async with asyncio.timeout(CONTROL_TIMEOUT):
                        return await self.client.rate_limits()
                except (OSError, RuntimeError, ValueError, KeyError, TypeError):
                    return "暂时无法查询额度，请稍后重试。"
            if not isinstance(self.client, Backend):
                # Older ask-only clients used the default provider's account.
                from .client import Client
                return await Client.rate_limits()
            return "当前后端不支持额度查询。"
        if text == "/状态":
            if self.job:
                label = f"{self.active_project} · " if self.active_project else ""
                return f"{label}正在处理，已用 {int(time.monotonic() - self.started)} 秒。"
            try:
                async with asyncio.timeout(CONTROL_TIMEOUT):
                    state = await self.client.status() if isinstance(self.client, Backend) else "空闲"
                    if not isinstance(state, str) or (source and SENSITIVE.search(state)):
                        raise TypeError("expected a text status")
            except (OSError, RuntimeError, ValueError, KeyError, TypeError):
                state = "暂时无法查询状态"
            separator = " " if state.endswith("。") else "，"
            return f"{state}{separator}剩余 {len(self.pages)} 页。"
        if text == "/停止":
            if not self.job or self.job.done():
                return "当前没有任务。"
            await self._stop(self.job)
            return "已请求停止。"
        if self.job:
            return "上一条还在处理，可以发送 /状态 或 /停止。"
        if text == "/继续":
            return self.page()
        if text in ("/回到主会话", "/新对话"):
            return await self._run(self._switch_session(text), switching=True)
        if len(text) > 8000:
            return "消息过长，请分段发送。"
        if self.project and (text == "/项目" or text.startswith("/项目 ")):
            text, message = self.project.question(text)
            if message:
                return message
        self.pages.clear()
        self.page_authorized = getattr(project_job or owner_query, "authorized", None)
        if source:
            text = f"【{source}】\n{text}"
        work = self.workbench and self.workbench.accepts(text)
        self.progress = None
        if work and not (project_job or owner_query):
            action = self.workbench.handle(text, self.client, on_progress=self.record_progress)
        else:
            action = send_text(
                self.client, text, on_progress=self.record_progress,
                project_job=project_job, owner_query=owner_query,
            )
        self.active_project = getattr(project_job, "name", None)
        if owner_query and len(owner_query.mentioned) == 1:
            self.active_project = owner_query.current
        return await self._run(action, notify, group=bool(source))

    async def _switch_session(self, command):
        if command == "/回到主会话":
            if not isinstance(self.client, PrimarySession) or not await self.client.return_to_primary():
                return "当前后端未配置主会话。"
            result = f"已切回 {self.owner_name} 的主会话。"
        else:
            reset = self.client.reset()
            if isawaitable(reset):
                await reset
            result = "下一条消息将开始新对话。"
        self.pages.clear()
        self.page_authorized = None
        return result

    async def _run(self, action, notify=None, *, group=False, switching=False):
        # Session switches and submissions must not race on the same pointer.
        self.started = time.monotonic()
        self.job = job = asyncio.create_task(action)
        try:
            async with asyncio.timeout(CONTROL_TIMEOUT if switching else TASK_TIMEOUT):
                if notify:
                    await self.report(job, notify)
                answer = await asyncio.shield(job)
                if not isinstance(answer, str):
                    raise TypeError("expected a text reply")
                if switching:
                    return answer
        except asyncio.CancelledError:
            if asyncio.current_task().cancelling():
                await self._stop(job)
                raise
            return None
        except TimeoutError:
            await self._stop(job)
            return "等待超时，请先检查原会话状态再重试。"
        except (OSError, RuntimeError, ValueError, KeyError, TypeError) as exc:
            logger.warning("后端请求失败 {}", type(exc).__name__)
            if switching:
                return "未能切换会话，请先检查当前状态。"
            return "未能获取回复。已保留会话，请先查看原会话状态，避免重复提交。"
        finally:
            self.job = None
            self.active_project = None
        # Check the entire group reply before any part enters the page queue.
        if group and SENSITIVE.search(answer):
            return "回复可能包含敏感信息，已拦截。"
        while len(answer) > 900:
            end = answer.rfind("\n", 300, 901)
            if end < 0:
                end = 900
            self.pages.append(answer[:end])
            answer = answer[end:].lstrip("\n")
        if answer:
            self.pages.append(answer)
        return self.page()
