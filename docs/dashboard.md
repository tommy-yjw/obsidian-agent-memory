# Obsidian 记忆运行看板

借鉴 OpenViking 的总览、资源与检索观测结构，在本地 Markdown vault 内提供记忆使用与 Git 历史快照。

参考：[OpenViking 可观测性指南](https://github.com/volcengine/OpenViking/blob/main/docs/en/guides/05-observability.md)。这里只借鉴信息组织，不包含 OpenViking 的服务监控或检索算法实现。

## 生成与打开

```bash
env MEMORY_VAULT_ROOT='/path/to/vault' python3 meta/memory_cli.py dashboard
```

命令生成 `meta/memory-dashboard.html` 和根目录的 `记忆交互看板.md`。在 Obsidian 的「设置 → 第三方插件 → 浏览」安装并启用 **Embed HTML**（Michael Naumov，插件 ID `embed-html`），然后打开 `记忆交互看板`。推荐阅读视图；Live Preview 也能显示。

页面显示最近一次采集的快照：可手动生成，也可启用本地自动刷新，不需要 Dataview、数据库或模型调用。生成看板本身不产生召回或读取事件。

## 自动刷新（macOS）

在 vault 根目录运行一次：

```bash
python3 meta/memory_cli.py dashboard --install-auto-refresh
```

也可指定库：`python3 meta/memory_cli.py dashboard --vault '/path/to/vault' --install-auto-refresh`。命令注册该 vault 独立的 macOS LaunchAgent，每天 **08:00（系统本地时间）**执行一次，完成后退出。例如系统时区为 Asia/Shanghai 时，对应北京时间 08:00。再次运行会替换同一计划，并停止此前的常驻监听。Python 文件可通过软链接共享，无需修改 MCP 或各 harness 的配置。

每日计划只在约定时间启动 Python；平时没有常驻进程、文件监听或每分钟检查，也不会因登录而额外运行。召回、读取和写入事件仍即时记录到日志，看板在下次刷新时展示累计结果，正常记忆读写不受影响。需要即时查看时可手动运行 `python3 meta/memory_cli.py dashboard`。

只含看板的 Git 备份不会产生下一轮看板修改。生成器有独立文件锁，手动与后台刷新不会交叉覆盖；相同内容不改时间戳，HTML/JSON 原子写入。刷新输出不作为输入，避免循环；统计仍只计真实引擎调用。全程不调用模型或网络。Obsidian 需保持 Embed HTML 启用，文件更新后由插件重绘。

停止并移除每日计划：

```bash
python3 meta/memory_cli.py dashboard --remove-auto-refresh
```

服务配置位于 `~/Library/LaunchAgents/com.obsidian-agent-memory.dashboard.<库路径哈希>.plist`，错误日志在 `~/Library/Logs/obsidian-agent-memory/`。日志留在用户目录，避免 launchd 在启动解释器前因外置磁盘权限失败。计划每次运行均加载当前引擎代码；修改了调度配置时，重新执行安装命令。

若仓库或 vault 在外置磁盘，后台解释器需要 macOS 的“可移动宗卷”访问权限，终端/Codex 的权限不一定适用于后台进程。安装命令检查计划是否已加载；文件访问错误会在实际执行时记入日志。出现 `Operation not permitted` 时，先在“系统设置 → 隐私与安全性 → 文件与文件夹”检查 Python 的权限，按系统要求由用户授权，再重新运行安装命令；不要用修改 TCC 数据库等方式绕过权限。

启动服务使用执行安装命令的同一个 Python 解释器。若已有获用户授权的 Python，可用它安装，例如 `python3.12 meta/memory_cli.py dashboard --install-auto-refresh`，无需再给系统 Python 新增权限。

## 页面内容

HTML 内联样式、脚本与快照数据，不依赖 CDN、服务端或第三方图表库。包含关键指标、分类导航（点击跳 Obsidian 搜索）、近一年活动热力图（全部 / Git 修改 / 召回 / 读取）、分类与来源分布、运行与健康、单篇表格（搜索、分类 / 来源 / 标签筛选、点列头排序、已生效筛选条件条、`/` 聚焦搜索与 Esc 清除）、最近调用和 Git 提交。点击记忆标题通过 `obsidian://open` 在当前 vault 打开笔记；右上角可切换深浅主题，URL 加 `?static` 关闭动画便于截图。

笔记使用插件支持的嵌入写法：

```markdown
![[meta/memory-dashboard.html|width: 100%; height: max-content; min-height: 1000px]]
```

自动刷新未启用时，运行 `python3 meta/memory_cli.py dashboard` 手动更新；插件会在 HTML 文件变更后重绘。页面内搜索与图表交互不调用模型，也不会重新采集统计。

HTML 内含笔记标题、简介、路径和使用统计，保管范围应与 vault 一致。它不包含原始问题或笔记正文；数据经过 JSON 转义，动态文字以 `textContent` 渲染。插件说明与嵌入语法见 [Embed HTML 官方仓库](https://github.com/mnaoumov/obsidian-embed-html)。

软链接入的 vault 需要在原有五个 Python 文件之外，将本仓库 `meta/memory_dashboard.py` 也软链到自己的 `meta/`。如果目标文件已存在，先检查内容，不要直接覆盖。该 vault 的 `.gitignore` 加上：

```gitignore
.memory-runtime/
/meta/memory-dashboard.html
/记忆交互看板.md
```

公开引擎仓库只提交生成器、测试与通用文档。生成后的 HTML 含个人记忆元数据，事件和 JSON 快照含使用记录，均保留在本地；LaunchAgent 配置与错误日志也不应复制进仓库。忽略规则不会移除已跟踪文件，发布前须另查 Git 索引。上述规则用于公开发布的脱敏边界；私人 vault 是否备份这些产物，由库所有者决定。

## 事件与来源

共享引擎为最外层的 `recall`、`read`、`remember`、`link` 调用记录本地 JSONL，路径为 `.memory-runtime/events/YYYY-MM.jsonl`。会话钩子已输出的摘要另记为 `inject`，不算召回或读取。内部邻居查找、dry-run 与去重跳过不会虚增真实写入计数。已运行的 MCP 进程要重连后才能使用新代码；新 CLI 进程立即生效。

在各 harness 的 MCP/CLI 环境中设置 `MEMORY_CLIENT=Codex`、`ClaudeCode` 等短标签。不设置时显示 `unknown`，不会根据写入 source 猜测当前调用者。标签只用于来源名，不应填写用户问题或凭据。

事件不保存原始问题、笔记正文、异常文本或完整对话。保留时间、操作状态、耗时、相对路径、命中评分等字段；这些本地路径仍属于个人使用记录，默认不进入 Git。设置 `MEMORY_EVENTS_DISABLED=1` 可关闭记录。事件写入失败不会改变原操作返回值或异常。

### 会话与请求标识

CLI 可传 `--session-id`、`--request-id`；MCP 的 `memory_recall` 和 `memory_read` 可传可选参数 `session_id`、`request_id`。Python 接入可用 `with memory_engine.observation_context(session_id=..., request_id=...):` 包住调用。也可通过 `MEMORY_SESSION_ID` / `MEMORY_REQUEST_ID` 传入，显式参数优先，标识只以 SHA-256 哈希写入事件。

```bash
python3 meta/memory_cli.py read Patterns/example.md --level L1 \
  --session-id example-chat --request-id unique-call-001
```

`session_id` 应由 harness 提供：同一会话保持不变，另一个会话更换。未提供时记为未归属，不用 MCP 服务进程、当前日期或客户端名称冒充会话。会话钩子可以直接使用输入中的 `session_id` / `conversationId`；启动钩子的这个值不会自动传给独立的 MCP 进程。

`request_id` 表示一次逻辑调用。相同客户端、会话、操作与请求 ID 的多层日志只统计一次；完全相同的事件 ID 也会去重。未提供请求 ID 时，引擎每次调用自动生成新 ID。调用方再次发起操作（包括重试）须使用新 ID；**不要在常驻 MCP 的启动环境里设置固定 `MEMORY_REQUEST_ID`**。此去重只影响看板统计，不跳过真正的操作，也不提供写操作幂等。

旧版事件仍可读取。缺少读取层级计为 `unknown`，缺少会话 ID 的成功召回/读取计为未归属访问，不推算过去的会话数。读取请求、成功读取、未找到和失败分别统计；未找到文件不再算成功读取。

## 统计口径

| 指标 | 含义 |
| --- | --- |
| 召回请求 | 去重后的最外层 recall 请求数，含失败；空召回和召回失败分别计数 |
| 返回笔记 | 每次成功召回返回的笔记数量之和；同一结果内按库和路径去重 |
| 单篇被召回 | 该笔记被 recall 成功返回的次数；不等于模型采用次数 |
| 引擎读取 | read 实际找到文件并成功返回的次数；原生编辑器、shell 和摘要注入不计入 |
| 读取层级 | L0 一句话摘要、L1 结构概览、L2 正文分别计数；分段或重复读取分别计数，旧日志层级缺失记 unknown |
| 会话使用 | 成功召回/读取涉及的已标识会话数，按客户端和会话去重；单篇同一会话访问多次只计一个会话，缺 ID 的访问单列未归属 |
| 摘要注入 | 钩子实际输出摘要的次数及笔记条目数；同一批次同篇去重，不计入召回、读取或会话使用 |
| 写入 | remember 创建/追加或 link 新增关系的成功操作数；单次操作可能影响多篇笔记 |
| Git 提交 | 触及当前存在的五类记忆文件的提交数；同一提交只计一次 |
| Git 文件修改 | 当前记忆文件在提交中出现的累计次数，包含首次创建；不能当作编辑器操作次数 |
| 未提交 | 当前记忆文件的工作区或暂存状态，也包括未跟踪文件 |
| 召回 P95 | 已记录成功召回的引擎耗时第 95 百分位；不包含 LLM 与网络往返 |
| 健康检查 | 复用 doctor 的断链、过期、失效、缺字段和孤岛口径，不等于语义正确性评测 |

活动热力图展示近 365 个自然日，颜色深浅表示当天活动次数（Git 修改 + 召回 + 读取），可切换只看其中一种口径。事件时间使用执行环境时区，Git 使用提交时间字段。Git 历史只回填仍存在的记忆文件，不追踪重命名前的旧路径。观测日志缺失时显示“尚无事件”，不能据此判断过去从未使用过记忆。

例：一次召回返回 5 篇，再读取其中 2 篇 L2，计为召回请求 1 次、返回笔记 5 篇次、正文读取 2 次。若提供相同会话 ID，这 5 篇各增加一个会话使用；后续在该会话重复读取只增加读取次数。

删除 `.memory-runtime/` 会丢失使用事件统计，但不会删除 Markdown 或 Git 历史。JSON 快照与 HTML 页面可以重新生成，无法凭空恢复已经删除的事件。

## 单篇历史差异

`.memory-runtime/dashboard.json` 保存每篇记忆最近 30 条提交的完整 SHA。查看指定提交的差异：

```bash
python3 meta/memory_dashboard.py --vault '/path/to/vault' \
  --diff-path Patterns/example.md --revision <完整提交SHA>
```

命令只接受五类记忆目录内的 Markdown 路径与完整十六进制 SHA，不调用外部 diff 程序。

## 验证

```bash
python3 meta/tests/test_memory_dashboard.py
python3 meta/tests/test_memory_engine.py
```

看板测试使用临时 vault 和真实本地 Git 提交。引擎回归测试禁用事件记录，避免个人语料的校准流量进入真实使用统计。
