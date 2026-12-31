# 参与贡献

## 本地验证

使用 Linux、Python 3.12 或 3.13 和 uv。在 Ubuntu 上可用 `sudo apt-get install bubblewrap util-linux` 安装隔离测试所需工具。请在干净的开发副本中运行，保留仓库的 `.env.example` 占位值。无需真实 QQ 应用或 Codex 登录。

```bash
uv sync --locked
source .venv/bin/activate
python -B -m unittest discover -s tests -v
git diff --check
```

只检查后端契约时可以用 `python -B -m unittest discover -s tests -p 'test_backend.py' -v`。修改依赖后运行 `uv lock` 和 `uv lock --check`，一并提交 `pyproject.toml` 和 `uv.lock`。

CI 在 Python 3.12 和 3.13 上分别用 `python -m pip install .` 构建安装包，再用 `python -m pip check` 检查依赖。复现 CI 时请使用干净的 Python 环境。pip 按公开版本范围解析依赖，版本可能与本地 uv 锁定环境不同。

部分测试会通过 `/usr/bin/prlimit` 和 `/usr/bin/bwrap` 运行真实的离线命令。若创建命名空间失败，请检查系统策略和 [CI 中的环境预检](.github/workflows/ci.yml)。保留隔离断言，不要在宿主目录直接运行测试中的项目命令。`smoke.py` 和 `native_smoke.py` 会使用真实账号，不属于单元测试。

## 提交改动

- 从 `main` 建立分支，保持一次 PR 只解决一个问题。说明复现步骤、行为变化、已运行的测试和未验证的环境。
- 修改群消息路由时，覆盖全量和 @ 事件、重复投递、未授权成员及撤权。新增后端请参考 [Backend](nonebot_plugin_codex/backend.py) 和[内存测试](tests/test_backend.py)，覆盖中断、超时清理和私聊群聊隔离。
- 仅提交虚构样例。不上传实例配置、绑定状态、会话记录、备份或未脱敏日志。疑似漏洞请走[安全报告流程](SECURITY.md)。
