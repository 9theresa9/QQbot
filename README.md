# QQbot

通过 QQ 私聊和群聊使用本机 Codex。私聊和群聊各自保留上下文。群聊可接收 @ 消息和全量消息，支持按成员授权、项目检查、测试和修改。

从[独立账号部署指南](deploy/README-standalone.md)开始。推荐在 Linux 上使用 `trial.py` 和 WebSocket。已有 HTTPS 反向代理时也可以使用 `bot.py` 的 Webhook 入口。同一应用只运行一个网关实例。

每个实例使用独立的 QQ 应用、Codex 登录和本地状态。请在仓库外保存凭据，勿复制他人的绑定、会话编号或聊天记录。群内项目操作需单独授权，操作结果对全群可见。

## 通用后端接口

[backend.py](nonebot_plugin_codex/backend.py) 定义了异步 `Backend` 协议。每个实例管理自己的会话，`send` 支持进度回调，`resume` 恢复已绑定会话，`status` 查询状态，`interrupt` 中断当前轮次。`reset` 兼容同步和异步实现。`list_sessions` 和 `read_session` 负责分页和读取指定轮次，默认不取正文。

默认后端通过 [client.py](nonebot_plugin_codex/client.py) 和 [native.py](nonebot_plugin_codex/native.py) 接入 Codex。接入其他实现时，将独立实例传给私聊 `Chat`，通过 `Groups(..., backend_factory=...)` 为群聊创建独立实例。额度、主会话、常驻订阅、隔离项目执行和编辑按需实现。QQ 层负责身份核验、授权与消息去重。可参考[内存后端契约测试](tests/test_backend.py)。

## 本地运行 Webhook 入口

使用 Python 3.12 或更高版本、uv 和已登录的 Codex CLI。在项目根目录执行以下命令。配置文件放在项目外，首次创建后填写真实值。

```bash
uv sync --locked --no-install-project
export QQ_CODEX_ENV="$HOME/.config/qq-codex.env"
mkdir -p "$HOME/.config"
test -e "$QQ_CODEX_ENV" || install -m 600 .env.example "$QQ_CODEX_ENV"
chmod 600 "$QQ_CODEX_ENV"
nano "$QQ_CODEX_ENV"
.venv/bin/python bot.py
```

- QQ_BOTS 填一个应用的 id 和 secret，保留 use_websocket=false。CODEX_APP_ID 与 id 保持一致。CODEX_OWNER 填该应用单聊事件 author.user_openid，不能填 QQ 号。保留签名验证。
- 将公网 HTTPS 的 /qq/webhook 反代至 http://127.0.0.1:18177/qq/webhook，保持签名头和原始请求体。在 QQ 开放平台订阅单聊消息。只运行一个 worker。
- CODEX_CWD 指向可读取的工作目录。Codex 使用只读沙箱、禁止提权。只读仍能查看文件，建议使用隔离账号和专用工作目录，并检查该账号启用的工具与连接器。不要授予生产密钥访问权。
- CODEX_MARKDOWN=true 时先尝试原生 markdown.content。部分 4xx 拒绝时退回文本，超时不重发。发送 /测试MD 验证实际权限。长消息按字符分页，可能切断 Markdown 格式。
- 插件入口为 nonebot_plugin_codex.plugin。独立启动器会注册 QQ 适配器。

## 使用

单聊直接发文字。/额度 通过本机 Codex 守护进程查询剩余比例及重置时间（北京时间），任务运行时也能查，不启动模型对话。/帮助、/状态、/停止、/继续、/新对话、/测试MD。每次只处理一个任务，最多 55 分钟。3 秒未完成时发回执，满 1 分钟和 3 分钟时各发一次最近的公开进度或耗时。每条私聊最多尝试 4 次被动回复，只剩一次时直接用纯文本发结果。停止会结束对应本地进程，已执行的操作无法撤销。分页和最近 1024 条消息 ID 在内存中保存，进程重启会清空。data/ 保存本地状态，具体内容取决于下方的会话模式。/新对话 切换会话，保留账号绑定和历史。

## 验证

在 Linux 上安装 `bubblewrap`、`util-linux` 并允许当前用户使用所需的用户命名空间。单元测试使用示例配置、模拟 QQ 和 Codex，在临时目录中实际验证隔离终端与写回边界，无需真实凭据。

```bash
uv sync --locked
.venv/bin/python -B -m unittest discover -s tests -v
```

[CI](.github/workflows/ci.yml) 在推送到 `main` 或向它提交 PR 时，分别用 Python 3.12 和 3.13 从 `pyproject.toml` 构建安装包并运行单元测试。复现步骤见[贡献指南](CONTRIBUTING.md)。真实会话冒烟脚本会消耗模型额度，CI 不运行它们。

## 个人模式与更换 Bot

个人模式入口为 `trial.py`，`QQ_SOURCE_ENV` 指向包含单个 `QQ_BOTS` 的私有配置文件。WebSocket 默认只处理已绑定用户的单聊。`CODEX_OWNER_NAME` 指定显示名，`CODEX_CWD` 指定工作目录，环境变量中的这两项优先于配置文件。在文件中设置 `CODEX_GROUPS=true` 开启群内逐人授权。Webhook 入口在自己的配置文件中设置相同的群聊选项，并设置 `CODEX_OWNER=PAIR`。

- `CODEX_GROUP_REQUIRE_AT=false`（默认）保留原有规则。收到群全量消息时，本人的提问、已授权成员的命令和新成员的 `/申请` 可以不带 @。
- `CODEX_GROUP_REQUIRE_AT=true` 时，所有群提问和命令都须明确 @本机器人，包括本人的消息及新成员的 `@机器人 /申请`。@其他成员或 @全体不会触发。私聊和原有授权规则不变。

协作成员可查询已开放项目、认领任务、共享笔记和提交修改申请。只有已通过私聊关联的本人群身份能使用个人订阅提问，电脑端用 `group_chat.py` 打开独立的群会话。部署、授权和私聊审核方法参见[独立账号部署](deploy/README-standalone.md)。只运行一个实例。

更换应用时先停旧实例，保留 data/ 和原 Codex 登录环境。用 .venv/bin/python pair_ticket.py 为新 AppID 创建一次性绑定口令，切换 QQ 应用配置并启动。私聊新 Bot 完成验证。每个应用独立保存 owner 和口令摘要，验证后沿用 data/personal-thread。固定 CODEX_OWNER 模式仍按应用和用户分别保存会话。

## 共享笔记

个人模式下 data/sharing 内容为 notes 时，每轮随当前 QQ 消息附带 data/memory.md 末尾 3000 字，仅存昵称、项目概况和用户明确要求的笔记。不读取其他会话，两个客户端各自保留历史。发送 /记忆 查看最近笔记，/记住 内容 追加非敏感笔记。/新对话 保留笔记。关闭附加笔记时清空 sharing 并重启，已发出的内容仍会留在原线程中。

## 双端共享

个人模式下 data/sharing 为 paired 时，data/source 指向本人授权的单条 CLI 记录。每次 QQ 提问前实时更新私有 cli.jsonl，只取已完成的用户文字和最终答复，最多自动附带最近六轮（每轮问答各限 1200 和 2000 字）。更早的问答按需检索。QQ 从启用后在 qq.jsonl 保存原始提问与最终答复，不复制附带的 CLI 背景。CLI 依据工作区交接说明读取 QQ 记录，不向已运行的聊天窗口推送。两个客户端独立管理线程。

常见凭据和绑定口令会跳过整轮，但过滤不保证识别所有秘密。索引仅在本地 data/ 中保留，无自动过期。/新对话 只更换 QQ 线程，不删除共享记录。改回 notes 并重启可停止附加 CLI 问答。若需清理已保留的上下文，另行处理历史文件及原线程。

## 原生主会话（优先于问答索引）

个人模式存在 data/primary 时，用 Codex App Server 本地 Unix WebSocket 加入指定线程。该文件只保存主会话 UUID，不要提交。data/active-thread 记录显式切换，旧 personal-thread 保留。原生模式不会重复拼接历史，不向 QQ 转发手机端独立发起的回复和中间工具输出。/记住 和 /记忆 仍管理本地笔记。

- /状态 查询当前线程忙闲。忙碌时普通消息不排队。检查与提交之间存在短暂竞态，请避免两个客户端同时发消息。
- /新对话 让下一条 QQ 消息创建独立线程，手机窗口不自动切换。/回到主会话 恢复指定主线程。断线或失败不会自动新建。
- /停止 只尝试中断 QQ 发起且已拿到 turn ID 的任务。断连后请核对主窗口再重试。
- 仅接受匹配工作目录、只读沙箱且审批为 on-request 或 never 的会话。插件不处理授权请求。会话沿用宿主的审批及工具策略。消息附加当前主人显示名和 QQ 私聊来源，开启共享笔记后也附带最近 3000 字笔记。
- 运行 .venv/bin/python native_smoke.py 会使用本机登录创建真实测试线程，核对两端上下文与回复后归档。不要与生产线程混用。测试需要运行中的本机 Codex 守护进程。

## 本机长期运行

[用户级 systemd 部署](deploy/README-standalone.md#用户级-systemd-服务)提供网关和本机 Codex 后端两个模板。默认仓库目录为 `$HOME/QQbot`，配置文件为 `$HOME/.config/qq-codex.env`。安装后使用 `systemctl --user status qq-codex.service qq-codex-backend.service` 检查服务，用 `data/status` 核对 QQ 连接状态。失联持续两分钟时网关会退出，由 systemd 在 15 秒后重试。

## 参与项目

提交改动请参阅[贡献指南](CONTRIBUTING.md)。涉及凭据、权限或隔离漏洞的问题请按[安全报告流程](SECURITY.md)私下反馈。项目采用 [MIT 许可证](LICENSE)。
