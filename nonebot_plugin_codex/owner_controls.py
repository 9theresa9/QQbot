"""Explicit owner actions outside the group model's conversation."""

import asyncio
import re

from .native import connect, session_code, session_pages
from .owner_projects import sensitive


async def list_sessions(page):
    """Only the paired private chat receives this index."""
    async with connect(group=True) as rpc:
        async for rows in session_pages(rpc):
            page -= 1
            if page:
                continue
            lines = ["本人 Codex 会话，最近更新在前"]
            for row in rows:
                name = row.get("name") or row.get("preview") or "未命名"
                label = "已隐藏" if sensitive(name) else " ".join(name.split())[:35]
                lines.append(f"{session_code(row['id'])} {label}")
            lines.append("私聊 /会话列表 页码 翻页。在群里发 /查看会话 编号 可公开该会话最近一轮问答。")
            return "\n".join(lines)
    return "没有这一页会话。"


def visible_turn(turn):
    question, answer = "", ""
    for item in turn.get("items", []):
        if item["type"] == "userMessage":
            question = "\n".join(part["text"] for part in item.get("content", [])
                                 if part.get("type") == "text")
            if "的 QQ 私聊】\n" in question:
                question = question.split("的 QQ 私聊】\n", 1)[-1]
            question = question.split("【本轮独立项目执行器", 1)[0]
        elif item["type"] == "agentMessage" and item.get("phase") in (None, "final_answer"):
            answer = item.get("text", "")
    if sensitive(question) or sensitive(answer):
        return "该轮可能含敏感内容，已停止群内展示。"
    return f"提问：{question or '无文字'}\n回复：{answer or '暂无最终文字回复'}"


async def view_session(code, turn_no, page):
    async with connect(group=True) as rpc:
        async for rows in session_pages(rpc):
            tid = next((r["id"] for r in rows if session_code(r["id"]) == code), None)
            if tid:
                break
        else:
            return "找不到该会话，请私聊发送 /会话列表 核对编号。"
        result = await rpc.call("thread/turns/list", threadId=tid, limit=turn_no,
                                sortDirection="desc", deferImages=True)
        if len(result["data"]) < turn_no:
            return "没有这一轮问答。"
        text = visible_turn(result["data"][turn_no - 1])
        part = text[(page - 1) * 740:page * 740]
        if not part:
            return "没有这一页。"
        more = f"\n下一页 /查看会话 {code} {turn_no} {page+1}" if len(text) > page*740 else ""
        return f"会话 {code} · 倒数第 {turn_no} 轮\n{part}{more}"


async def systemctl(unit, restart):
    # Defer restarts so the QQ gateway can acknowledge its own restart first.
    if restart:
        command = ["/usr/bin/systemd-run", "--user", "--quiet", "--collect",
                   "--on-active=5s", "/usr/bin/systemctl", "--user", "restart", "--", unit]
    else:
        command = ["/usr/bin/systemctl", "--user", "show", "-p", "ActiveState",
                   "--value", "--", unit]
    proc = await asyncio.create_subprocess_exec(
        *command, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        output, _ = await asyncio.wait_for(proc.communicate(), timeout=8)
    except BaseException:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()
        raise
    if proc.returncode:
        raise RuntimeError("service request failed")
    return output.decode().strip()


async def control(text, config, authorized):
    """Return None when this isn't a configured owner control."""
    if config.get("share_sessions") is True:
        match = re.fullmatch(r"(?:/查看会话|(?:请|帮我)?查看会话)\s*([a-fA-F0-9]{12})(?:\s+([1-9]\d?))?(?:\s+([1-9]\d?))?", text)
        if match:
            code, turn, page = match.groups()
            async with asyncio.timeout(18):
                answer = await view_session(code.lower(), int(turn or 1), int(page or 1))
            return answer if authorized() else None
        if text.startswith("/查看会话"):
            return "先私聊 /会话列表，再在群里发 /查看会话 编号 [倒数第几轮] [页码]。群内所有人可见。"
    units = {u for u in config.get("services", []) if re.fullmatch(r"[a-zA-Z0-9][\w@.-]*\.service", u)}
    if not units:
        return None
    if text in ("/服务列表", "列出服务", "查看服务列表"):
        return "可管理的用户服务：" + "、".join(sorted(units))
    match = re.fullmatch(r"(?:/|请|帮我)?(查看|重启)服务\s*([a-zA-Z0-9_@.-]+)", text)
    if not match:
        return None
    verb, unit = match.groups()
    unit = unit.removesuffix(".service") + ".service"
    if unit not in units:
        return "未开放该服务，请发 /服务列表 查看。"
    if not authorized():
        return None
    state = await systemctl(unit, verb == "重启")
    if verb == "重启":
        return f"已安排 5 秒后重启 {unit}。稍后发 /查看服务 {unit} 核对结果。"
    return f"{unit} · " + {"active": "运行中", "failed": "失败", "inactive": "未运行",
                           "activating": "启动中", "deactivating": "停止中"}.get(state, "状态未知")
