# Codex 接入

本项目支持 Codex 本地 CLI 和桌面端本地会话:在库内通过 `AGENTS.md` 使用 CLI,在任意项目通过 MCP 按需读写记忆,通过启动钩子注入常驻偏好。MCP 和钩子可以分别启用。

以下命令钩子示例适用于 macOS/Linux 的本地执行环境。Codex Cloud 不会读取这套本地配置或挂载个人磁盘;本页不覆盖云端接入。协议核对日期:2026-11-27。

## 1. 准备路径

需要 Python 3.9+、[ripgrep](https://github.com/BurntSushi/ripgrep) 和 [uv](https://docs.astral.sh/uv/)(仅 MCP 需要 uv)。默认主库为本仓库,学习库为 `study/`;也可用 `MEMORY_VAULT_ROOT` 和 `MEMORY_STUDY_ROOT` 指向已有库。

后面的示例中,替换所有 `/absolute/path/obsidian-agent-memory` 为真实绝对路径。脚本路径指向本仓库的 `meta/`,两个库根变量指向你要使用的数据目录;MCP 与钩子应保持一致。路径包含空格时保留引号。自有库应带上本项目的 `AGENTS.md` 和 `Index.md`。

在本仓库运行基础检查:

```bash
python3 meta/tests/test_memory_engine.py
python3 meta/memory_cli.py index
```

## 2. 注册 MCP

把 [config.toml.example](codex/config.toml.example) 的配置合并进 `~/.codex/config.toml`,替换路径。Codex 使用 `[mcp_servers.memory-vault]` TOML 配置,不能直接粘贴其他客户端的 `mcpServers` JSON。若桌面端找不到 `uv`,把 `command` 改为 `command -v uv` 查到的绝对路径。

先在终端运行一次示例中的 `uv run --python 3.12 --with mcp python .../meta/memory_mcp.py`,等待 Python/MCP 依赖就绪后按 Ctrl-C 退出,再重启 Codex。通过 CLI 的 `/mcp` 检查 `memory-vault` 是否连接。服务提供 7 个工具:

`memory_search`、`memory_read`、`memory_recall`、`memory_remember`、`memory_link`、`memory_distill`、`memory_index`。

可要求 Codex「调用 memory_index 查看记忆库,再用 memory_recall 查询文件搜索偏好」验证读取。要在其他项目持续使用记忆,可在那个项目的 `AGENTS.md` 或用户级 `~/.codex/AGENTS.md` 加入:

```markdown
优先复用本会话上下文和已有摘要;涉及用户偏好、项目事实、过往决定或踩坑经验且信息不足时,
才按缺口调用 memory_recall。需要原文时调用 memory_read。新增长期有效的事实时,先读记忆库的 AGENTS.md,
再用 memory_remember 写入;纠正旧事实保留更新依据,不要覆盖历史。
```

## 3. 启用启动提示(可选)

将 [hooks.json.example](codex/hooks.json.example) 合并进 `~/.codex/hooks.json`,替换所有路径。已有其他钩子时合并事件数组,不要覆盖现有配置。这里用 Codex 的 `type: "command"`、完整 shell `command` 和以**秒**计的 `timeout`;README 中的 ZCode `type: "process"` / `args` / `timeoutMs` 配置不能直接用于 Codex。

- `SessionStart` 执行 `memory_hook.py prime`:注入库路径、读写规则入口和常驻偏好;也覆盖恢复、压缩后的会话启动。
- 默认不注册 `UserPromptSubmit` 的 `remind`:连续对话优先复用当前上下文,信息不足时由 agent 主动调用 MCP `memory_recall`。`remind` 命令仍可手动运行，用于协议测试或明确需要自动注入的接入。

已有接入只需移除调用 `memory_hook.py remind` 的钩子,保留 `SessionStart` 与同事件的其他钩子。

脚本输出 Codex 支持的 `hookSpecificOutput.hookEventName` 和 `additionalContext`。写回提醒由 agent 判断是否执行,不会自动把每轮对话存成记忆。

重启后在 Codex CLI 的 `/hooks` 中检查并信任新钩子;未信任的钩子会被跳过。若显式设置过 `[features] hooks = false`,需要在现有配置中启用。也可以将钩子放进项目 `.codex/hooks.json`,但只在受信任的项目配置层加载。一个配置层选用 JSON 或内联 TOML 其中一种,避免重复执行。

桌面端不一定继承终端里的 `export`,所以示例命令显式传入两个库根。脚本不依赖会话的工作目录;注入的 CLI 命令也保留库根并转义路径,可在其他项目继续读写同一个库。

## 4. 验证与排查

记忆操作的本地观测与 Obsidian 运行看板见 [看板接入](dashboard.md)。更新共享引擎后重连 MCP 进程，才能启用新增的事件记录；在 MCP 的环境变量中设 `MEMORY_CLIENT=Codex` 可标记来源。手动运行 `python3 meta/memory_cli.py dashboard` 刷新页面，保持按需召回策略。

读取按 L0/L1/L2 分层统计，常驻摘要注入单列。调用方可向 MCP 的 recall/read 传 `session_id`、`request_id`，或在 CLI 使用 `--session-id` / `--request-id`。未提供会话 ID 的访问标为未归属；长期运行的 MCP 进程不能代替聊天会话。相同请求 ID 只用于日志去重，新调用或重试应换 ID；不要在 MCP 启动环境设置固定请求 ID。

把下列路径替换为真实值后,可以先绕过宿主直接验证协议:

```bash
printf '%s' '{"hook_event_name":"SessionStart","source":"startup"}' |
  python3 '/absolute/path/obsidian-agent-memory/meta/memory_hook.py' prime
```

使用外部库时,在 `python3` 前加上与钩子示例一致的 `env MEMORY_VAULT_ROOT='...' MEMORY_STUDY_ROOT='...'`。预期 stdout 是一条带 `additionalContext` 的 JSON。钩子异常会静默放行,不阻塞会话;先检查路径、解释器和库所在磁盘是否可用。召回日志位于 `~/.cache/memory_vault_hook/hints.log`,包含提示片段与命中 slug,留在本机排查即可。

回归测试中,固定样例覆盖召回、英文单复数、五类关系和 Codex 钩子协议;依赖真实语料的效果校准由本地文件 `meta/tests/real_corpus_cases.json` 提供(已 gitignore,不入库),开源检出里自动跳过。MCP 可通过实际 stdio 客户端调用 `memory_index` 验证,不必创建测试记忆。

官方参考:[Codex hooks](https://learn.chatgpt.com/docs/hooks)、[MCP](https://learn.chatgpt.com/docs/extend/mcp)、[配置文件](https://learn.chatgpt.com/docs/config-file/config-advanced)。
