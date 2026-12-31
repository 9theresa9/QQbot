import asyncio
import time
from collections import deque

from nonebot import logger

from .native import rate_limits

PROGRESS_AT = (3, 60, 180)
TASK_TIMEOUT = 55 * 60


class Chat:
    def __init__(self, client, app, owner, owner_name="17", *, project=None):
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

    async def report(self, job, notify):
        last = None
        for index, deadline in enumerate(PROGRESS_AT):
            delay = max(0, self.started + deadline - time.monotonic())
            await asyncio.wait({job}, timeout=delay)
            if job.done() or job.cancelling():
                break
            message = f"收到，{self.owner_name}，我在处理了。"
            if index:
                update = getattr(self.client.native, "progress", None)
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
            return await rate_limits()
        if text == "/状态":
            if self.job:
                label = f"{self.active_project} · " if self.active_project else ""
                return f"{label}正在处理，已用 {int(time.monotonic() - self.started)} 秒。"
            if self.client.native:
                return (
                    await self.client.native.status() + f" 剩余 {len(self.pages)} 页。"
                )
            return f"空闲，剩余 {len(self.pages)} 页。"
        if text == "/停止":
            if not self.job or self.job.done():
                return "当前没有任务。"
            self.job.cancel()
            return "已请求停止。"
        if self.job:
            return "上一条还在处理，可以发送 /状态 或 /停止。"
        if text == "/继续":
            return self.page()
        if text == "/回到主会话" and self.client.native:
            self.client.native.home()
            self.pages.clear()
            return f"已切回 {self.owner_name} 的主会话。"
        if text == "/新对话":
            self.client.reset()
            self.pages.clear()
            return "下一条消息将开始新对话。"
        if len(text) > 8000:
            return "消息过长，请分段发送。"
        if self.project and (text == "/项目" or text.startswith("/项目 ")):
            text, message = self.project.question(text)
            if message:
                return message
        self.pages.clear()
        self.page_authorized = getattr(project_job or owner_query, "authorized", None)
        self.started = time.monotonic()
        if source:
            text = f"【{source}】\n{text}"
        work = self.workbench and self.workbench.accepts(text)
        if project_job is not None:
            action = self.client.ask(text, project_job=project_job)
        elif owner_query is not None:
            action = self.client.ask(text, owner_query=owner_query)
        else:
            action = self.workbench.handle(text, self.client) if work else self.client.ask(text)
        self.active_project = getattr(project_job, "name", None)
        if owner_query and len(owner_query.mentioned) == 1:
            self.active_project = owner_query.current
        self.job = asyncio.create_task(asyncio.wait_for(action, TASK_TIMEOUT))
        try:
            if notify:
                await self.report(self.job, notify)
            answer = await self.job
        except asyncio.CancelledError:
            if asyncio.current_task().cancelling():
                self.job.cancel()
                await asyncio.gather(self.job, return_exceptions=True)
                raise
            return None
        except TimeoutError:
            return "等待超时，请先检查原会话状态再重试。"
        except (OSError, RuntimeError, ValueError, KeyError, TypeError) as exc:
            logger.warning("Codex 请求失败 {}", type(exc).__name__)
            return "未能获取回复。已保留会话，请先查看原会话状态，避免重复提交。"
        finally:
            self.job = None
            self.active_project = None
        while len(answer) > 900:
            end = answer.rfind("\n", 300, 901)
            if end < 0:
                end = 900
            self.pages.append(answer[:end])
            answer = answer[end:].lstrip("\n")
        if answer:
            self.pages.append(answer)
        return self.page()
