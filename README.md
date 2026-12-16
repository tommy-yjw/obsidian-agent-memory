# Obsidian Agent Memory

[![License: MIT](https://img.shields.io/badge/License-MIT-5D5FD6?style=flat-square)](LICENSE)
[![Python 3.9+](https://img.shields.io/badge/python-3.9%2B-3776AB?style=flat-square)](https://www.python.org/)
[![Zero dependencies](https://img.shields.io/badge/dependencies-zero-success?style=flat-square)](#六条设计原则)
[![Obsidian](https://img.shields.io/badge/Obsidian-vault-7C3AED?style=flat-square)](https://obsidian.md/)
[![MCP](https://img.shields.io/badge/MCP-ready-0E7A6B?style=flat-square)](#快速开始)

**[中文](README.md) · [English](README.en.md)**

> 把一个普通的 Obsidian vault 变成**人与 AI agent 共用的长期记忆**。

Markdown 文件是唯一事实源;一个只用标准库的 Python 引擎提供 `recall / overview / remember / link / distill` 五个原语,经 **CLI、MCP、会话钩子**三个入口供人和 agent 使用。

**零常驻服务、零 API key、零第三方依赖**——记忆始终是你可以直接读、改、备份、迁移的普通笔记。

设计取舍的完整记录见 [DESIGN.md](DESIGN.md)。方法论综合了 ReMe、TencentDB Agent Memory、mnemon、Graphiti、Letta、A-MEM、OpenViking、Mem0 八家经验(见[站在巨人的肩膀上](#站在巨人的肩膀上)),实现是独立的,约 1900 行 Python。

## 为什么

Agent 跨会话失忆;市面方案大致分四种模式(逐项对比见 [DESIGN.md](DESIGN.md#9-与七家的完整对照)):

| 模式 | 代表 | 记忆存在哪 | 谁来整理 |
|---|---|---|---|
| LLM 内嵌 | Mem0 / Letta | 数据库 | LLM |
| 文件注入 | Claude Code 式 | prompt 片段 | 没有人 |
| MCP 工具 | claude-mem | 工具内部存储 | 工具自己 |
| LLM 监督的独立引擎 | mnemon | SQLite | LLM + 代码 |

本项目的立场:

> **文件注入的纪律 + 引擎的自动化,但文件永远在 Obsidian 里。**
> 记忆不是"数据库里的一条隐藏记录",也不是"只给 LLM 看的 prompt 片段"——首先是用户拥有的笔记。

## 六条设计原则

1. **文件是事实源,软件是派生物**——索引(`Index.md`)、图谱、去重倒排全部可随时重建;删掉 `meta/` 里的任何缓存,记忆无损
2. **模型提议、程序裁决、人守边界**——LLM 决定"记什么、怎么关联";去重、图遍历、失效标注、索引由确定性代码完成;人在 Obsidian 里可修正一切
3. **追加而非覆盖,失效而非删除**——纠正旧记忆 = 追加更新 + 日期;新口径使旧口径失效时打 `status: superseded` 并保留原文(Graphiti 式)
4. **零基础设施**——只用 Python 标准库(≥3.9)+ ripgrep;不用数据库、不用向量库、不需要 API key
5. **fail-open**——钩子出任何问题都静默放行,记忆是辅助,绝不挡消息流
6. **token 经济**——优先复用已有摘要,信息不足再召回和分层读取;默认只在 SessionStart 注入常驻偏好,连续对话由 agent 按信息缺口主动调用 MCP,避免每轮自动检索

## 架构

<img src="docs/architecture.svg" alt="架构总览:人(Obsidian 读写 + git 自动备份)→ Markdown 记忆库(Entities / Patterns / Mistakes / Decisions / Sessions + Index.md)→ 确定性引擎 meta/memory_engine.py(recall / remember / link / distill)→ CLI / MCP / 会话钩子三入口" width="100%">

> 英文版架构图见 [docs/architecture.en.svg](docs/architecture.en.svg)。

## 记忆分层(CoALA 分类 × TAM 提炼管线)

| 文件夹 | 记忆类型 | 放什么 | 对应 TAM 分层 |
|---|---|---|---|
| `Sessions/` | 情景记忆 | 带日期的事件、快照、原始证据 | L0 原始对话 |
| `Entities/` | 语义记忆 | 人 / 项目 / 工具 / 资料"是什么"的稳定事实 | L1 原子事实 + L2 场景 |
| `Patterns/` `Mistakes/` | 程序记忆 | 可复用做法、协作偏好、踩坑 | L2 过程知识 |
| `Decisions/` | 决策记录 | 问题 → 选项 → 决定 → 理由(ADR) | L2 固化 |
| 常驻清单 / user-profile | 画像 | 跨项目通用偏好,开工自动注入 | L3 人格画像 |

`distill` 命令确定性地找出"还没被上层记忆引用过的 Sessions"(= 未提炼的 L0);提炼时用 `remember` 写入上层并带 `--link "<session-slug>:entity:提炼自该记录"`——**溯源边即提炼完成的标记**,与 TAM 的白盒溯源同理,但做进了数据结构而非旁路日志。

## 五个原语

| 原语 | 做什么 | 判断谁做 |
|---|---|---|
| `recall "问题"` | 词面匹配(罕见度加权)打分,沿带类型的边扩散两跳,RRF 融合并按三因子生命周期活力分做 `[0.94, 1.06]` 温和决胜;每篇带依据、命中词、到达路径与活力分;支持 `--folder / --tag / --since / --until / --source` 过滤、`--include-expired`、`--max-chars` 输出预算与 `--trace` 白盒检索轨迹;失效/过期笔记降权或默认隐藏 | 代码算分,agent 决定用不用 |
| `overview [目录或slug]` | 确定性按需生成 L1 目录语义容器概览(各目录篇数/失效数/高频标签/枢纽节点/最近更新)或单篇 L1 结构目录;配合 `read --level L0\|L1\|L2` 与 `--max-chars` 实现渐进加载与预算控制,零 LLM 成本且永不漂移 | 代码汇总结构,agent 按需下钻 L2 |
| `remember --title --folder --desc --text` | 仅相同句子跳过;4-gram 重合 ≥30% 的不同句子提示疑似冲突,保留否定词、数字、版本与命令参数更正;支持 `--expires YYYY-MM-DD` 软过期、相对时间词提醒与 `--anchor-time`;新事实追加或新建,刷新摘要与更新时间并重建索引;回执附"近邻提醒" | LLM 写内容,代码去重落盘 |
| `link A B <类型> "为什么"` | 记带类型的边(entity / causal / temporal / semantic / supersedes);supersedes 联动旧笔记失效标注 | LLM 判断关系,代码写入 |
| `distill` | 列出待提炼的 Sessions 原始证据 | 代码检测,LLM 或人提炼 |
| `doctor` | 确定性健康巡检:扫描断链 `[[wikilink]]`、已过期笔记、已失效笔记、缺必填 frontmatter、孤岛笔记、低活力候选(`Sessions/Entities` 活力分 `< 0.30`)与待提炼数 | 代码巡检,人或 agent 清理 |

```bash
$ python3 meta/memory_cli.py remember --title sample-tool-preference --folder Patterns \
    --desc "rg 的常用调用方式备忘"--text "rg 默认遵守 .gitignore 规则,需要时再加 --hidden 之类的显式开关。"
[回执] created → …/Patterns/sample-tool-preference.md
新写入 1 条:…
近邻提醒(可能值得 link,人工判断):
  - [[sample-cli-toolkit]] — …
索引:已重建
```

## 会话钩子(借鉴 mnemon 的生命周期,时机按 token 成本重排)

| 阶段 | 事件 | 做什么 |
|---|---|---|
| **Prime** | `SessionStart` | 注入记忆库位置、按需加载规则、命令用法和常驻偏好清单(`meta/resident-memory.md`——文件是事实源,增删条目即改常驻集合) |
| **Remind（可选）** | `UserPromptSubmit` | 旧版 `remind` 可注入最多 4 条直接命中 + 2 条带类型关联摘要;默认不注册,改由 agent 按需调用 MCP |
| **Nudge（可选）** | 合并进旧版 Remind | 可附偏好 / 约定 / 决定类陈述的写回提醒;默认由 agent 判断是否写回 |

任何异常静默放行。可选的旧版 `remind` 保留会话内内容版本去重、更新后重新注入、超长输入收紧注入及本地日志功能;这些能力不要求默认逐轮运行。

### 按需加载与 token 开销

普通问答和自包含任务直接处理;涉及用户偏好、项目历史、过往决定或踩坑经验时,按下面的顺序使用记忆:

1. 自动注入的相关摘要或本会话已读内容足够时直接使用,不重复调用 `recall`。
2. 信息不足时才召回,优先限定 `folder`、返回少量结果,并用 `max_chars` 控制输出字符数。
3. 需要细节时先读 `L1` 要点与目录,再按行读取相关 `L2` 正文。
4. 只有需要全库概览或维护索引时才读完整 `Index.md`,不作为每次开工的必读项。

这套规则减少 agent 的额外工具调用和上下文读取。默认不注册逐轮 `remind` 钩子;连续对话优先复用当前上下文,只有信息不足时才调用 `memory_recall`。手动运行 `memory_hook.py remind` 仍可用于协议测试或明确需要的接入。检索、去重和图遍历本身不调用大模型;摘要、正文及工具描述进入模型上下文后仍占输入 token,工具往返也有耗时。`max_chars` 是字符预算,不是 token 计数;引擎耗时与完整任务的 token 节省需要分别测量。

启动提示优先指向 MCP,只保留一条完整 CLI 回退命令,其他子命令按需查 `--help`;每轮召回复用该入口,不重复注入完整命令。回归测试默认输出进度与汇总,失败仍显示完整错误;需要逐项名称时加 `-v`。

## 站在巨人的肩膀上

| 来源 | 吸取了什么 | 本地化改造 |
|---|---|---|
| [ReMe](https://github.com/agentscope-ai/ReMe) | "文件即记忆"、索引是派生物、无 SKIP 回顾纪律 | ReMe 要自己的服务与 workspace 布局;这里 vault 就是 Obsidian 库本身 |
| [mnemon](https://github.com/mnemon-dev/mnemon) | LLM 监督 / 代码裁决的分工、三原语、Prime/Remind/Nudge 生命周期 | 记忆留在 Markdown 不进 SQLite;Nudge 从回答后挪到提问时 |
| [TencentDB Agent Memory](https://github.com/TencentCloud/TencentDB-Agent-Memory) | L0→L3 分层提炼、白盒溯源 | 常驻 LLM 管线 → `distill` 确定性检测 + 回顾批次提炼;溯源 = 溯源边 |
| [Graphiti](https://github.com/getzep/graphiti) | "失效而非删除"的双时态思想 | 只取最小集:supersedes 联动 + 召回降权标注;不做任意时点查询 |
| [Letta](https://github.com/letta-ai/letta) | 核心记忆块(常驻集合数据化)、后台整理 | 常驻清单 = 一篇 Markdown;后台整理 = 定时回顾任务 |
| [A-MEM](https://arxiv.org/abs/2502.12102) | 新记忆触发邻居重组 | remember 回执附近邻提醒;建不建边仍由 LLM 或人决定 |
| [OpenViking](https://github.com/volcengine/OpenViking) | L0/L1/L2 渐进上下文加载、目录语义容器、路径限定检索与可观测检索轨迹 | 不用常驻服务和异步 LLM 边车队列(避开去重碎片与滞后);用纯确定性 `read --level L0\|L1\|L2`、`overview` 与 `recall --folder/--trace` 实时计算、零漂移 |
| [Mem0](https://github.com/mem0ai/mem0) | `expiration_date` 软过期、写时冲突裁决(`ADD/UPDATE/NOOP`)与元数据/时间窗过滤 | 不用向量+图数据库和后台全量 LLM 抽取(避开垃圾碎片);落为 `expires` frontmatter 软隐藏、`remember` 不同句子重合≥30%的冲突候选提示与 `recall --tag/--since/--until/--source` |
| AWS AgentCore Memory (2026-09) | 三因子记忆生命周期活力打分(产生时间 + 上次使用时间 + 访问频次) | 访问计数记入 `.memory-runtime/access_ledger.json` 旁路台账(不碰 Markdown 正本与 git);`Sessions` 45 天 / `Entities` 180 天半衰期,`Patterns/Mistakes/Decisions` 豁免衰减;`recall` 做 `[0.94, 1.06]` 温和决胜,`doctor` 输出低活力候选而不自动删除 |

## 快速开始

零配置:clone 下来就能跑。默认库根由配置决定(见下面「库根解析」):设好 `MEMORY_VAULT_ROOT` 或写一份本地配置文件即指向你自己的库;仓库自带的样例影子库只在**显式指定**时才可访问。将五个 Python 入口文件软链到另一库的 `meta/` 时,默认根目录保留为软链所在库;显式环境变量仍优先。

```bash
git clone https://github.com/<you>/obsidian-agent-memory.git
cd obsidian-agent-memory
python3 meta/memory_cli.py recall "测试查询" --trace
python3 meta/memory_cli.py overview                    # L1 目录概览
python3 meta/memory_cli.py read <slug> --level L1      # L1 单篇结构目录(带行号)
python3 meta/memory_cli.py remember --title my-first-memory --folder Patterns \
    --desc "第一条记忆" --text "这是一条足够长的测试记忆内容。"
python3 meta/rebuild_index.py            # 重建 Index.md
python3 meta/tests/test_memory_engine.py # 回归测试
python3 meta/evaluate_recall.py
python3 meta/memory_cli.py dashboard       # 生成 Obsidian 运行观测看板
```

### Obsidian 运行观测看板

统计区分召回请求、单篇被返回、L0/L1/L2 引擎读取和摘要注入。CLI/MCP 可传会话与请求 ID：单篇会话使用去重，同一请求的重复日志只计一次；缺少会话 ID 的访问单列未归属，旧日志缺失的层级保持未知。未找到文件不计为成功读取，实际采用情况仍未知。

`python3 meta/memory_cli.py dashboard` 生成 `记忆交互看板.md` 和自包含的 `meta/memory-dashboard.html`。看板汇总记忆分类、召回/空召回、读取、写入、单篇使用次数、Git 提交与未提交状态、操作耗时和健康检查；`.memory-runtime/` 保存本地事件与快照，已加入 Git 忽略规则。

事件从观测启用后开始累计，Git 历史可回填；“被召回”表示引擎返回了笔记，不等于模型实际采用。连续对话仍按信息缺口按需召回，刷新看板不会产生新的召回事件。

macOS 可执行 `python3 meta/memory_cli.py dashboard --install-auto-refresh` 注册每日 08:00（系统本地时间）刷新：运行一次后退出，平时没有常驻进程或轮询；全程不调用模型。`--remove-auto-refresh` 停止并移除计划。事件仍即时累计，看板每天展示一次最新结果；相同内容不重写，纯看板 Git 备份不会形成刷新循环。事件只保留时间、操作、耗时、客户端短标签与笔记相对路径等统计，不存问题、正文、异常文本。可设 `MEMORY_CLIENT=Codex` 区分来源，`MEMORY_EVENTS_DISABLED=1` 关闭记录。已经运行的 MCP 进程需要重连才能加载新增的记录逻辑。直接在 Obsidian/shell 编辑不会计为引擎写入；提交后的变动可由 Git 回填。详见 [看板接入与统计口径](docs/dashboard.md)。

已有 vault 使用软链时，另加 `meta/memory_dashboard.py` 软链，并在该 vault 的 `.gitignore` 中加入 `.memory-runtime/`。

在 Obsidian 官方社区市场启用 **Embed HTML** 后，可直接在笔记中使用活动热力图、搜索、分类筛选与排序；无需服务器或 CDN，HTML 更新后插件会重新加载。详见 [HTML 看板接入](docs/dashboard.md)。

**接入你自己的库**:用 Obsidian 打开本目录(或把 `meta/` 拷进现有 vault);让引擎指向它:

```bash
export MEMORY_VAULT_ROOT=/path/to/your/vault
```

### 库根解析(默认根与失效处理)

库根按下面的优先级解析,**显式指定永远优先**:

1. `MEMORY_VAULT_ROOT` / `MEMORY_STUDY_ROOT`(环境变量)——显式指定;
2. `MEMORY_DEFAULT_VAULT_ROOT` / `MEMORY_DEFAULT_STUDY_ROOT`——配置级默认;
3. 本地配置文件:`meta/local_defaults.json`(脚本同目录)或 `~/.config/obsidian-memory/local_defaults.json`;
4. 脚本所在库(`meta/` 的上一级:vault 侧软链运行时即真实库);带 `SAMPLE_VAULT.md` 标识的样例影子库在这一档被跳过;
5. 都没有 → **报错并留痕**,绝不静默回落到样例影子库。

仓库**不内置任何机器专属路径**:默认根只能由使用者配置(环境变量或本地配置文件)。

**配置本机默认根**(推荐做法,不用改任何 hook / MCP 配置):

```bash
cp meta/local_defaults.example.json meta/local_defaults.json   # 模板在仓库里,实际文件已被 .gitignore 忽略
# 然后把 meta/local_defaults.json 改成你自己的路径:
#   { "vault_root": "/path/to/your/vault", "study_root": "/path/to/your/study-notes" }
```

也可以用 `MEMORY_LOCAL_DEFAULTS_FILE=/path/to/your.json` 指向别的配置文件(此时只认这一个文件);
`MEMORY_DEFAULT_VAULT_ROOT` 的优先级高于本地配置文件。

**根无效(路径不存在,或缺少 vault 结构:`Index.md` / `AGENTS.md` / `meta/` 与五层目录)时**:
CLI 以退出码 2 并在 stderr 报错;MCP 返回 `error: …`;会话钩子保持 fail-open(不挡宿主),但会在 stderr 与
`<库根>/.memory-runtime/failures.log`、`events/*.jsonl` 留下可查痕迹。**任何情况下都不会悄悄改用另一个目录**,
也不会回落到仓库自带的样例影子库。学习库(`MEMORY_STUDY_ROOT`)是辅助库:路径缺失只记一笔日志,按空库处理,不阻断主流程。

> 仓库自带的样例影子库(`SAMPLE_VAULT.md`)现在只是「显式指定才可访问」的演示数据,定位与操作见 [SAMPLE_VAULT.md](SAMPLE_VAULT.md)。

**Codex 接入**:已支持本地 CLI / 桌面端的 AGENTS、MCP 和会话钩子。按 [Codex 接入指南](docs/codex.md)配置,内附可复制的 TOML / hooks.json 示例。

**Antigravity 接入**:可打包为全局插件 `~/.gemini/config/plugins/obsidian-memory/`（内置 `mcp_config.json`、`rules/AGENTS.md` 与适配 `injectSteps` 协议的钩子脚本），在 Customizations 页面一键启停。默认只注册 `SessionStart` 的 `prime`,不注册 `PreInvocation` 的 `remind`。

**多 harness 共用与软链**:各端的 MCP 和通用钩子统一引用同一仓库的 `meta/`。如需在个人 vault 的 `meta/` 保留入口,可将 `memory_engine.py`、`memory_cli.py`、`memory_mcp.py`、`memory_hook.py`、`rebuild_index.py` 五个文件软链到该仓库;替换已有文件前先备份。各端保留自己的协议适配和写入 `source`,规则文件与适配脚本也可软链到集中维护的位置。引擎更新后各端共用新代码;修改 MCP 工具描述后需重连 MCP,启动规则在新会话中加载。

**注册会话钩子**(以下为 ZCode 的 `~/.zcode/cli/config.json` 格式;Codex 使用上面的专用示例):

```json
{ "hooks": { "enabled": true, "events": {
  "SessionStart": [{ "hooks": [{ "type": "process", "command": "/usr/bin/env",
    "args": ["python3", "<仓库路径>/meta/memory_hook.py", "prime"], "timeoutMs": 4000 }] }]
} } }
```

默认只注册 `SessionStart`。已有接入只移除调用 `memory_hook.py remind` 的钩子,保留同事件的其他钩子。连续对话复用上下文;信息不足时由 agent 主动调用 MCP `memory_recall`。

**注册 MCP**(任意 MCP 客户端,暴露 9 个工具):

```json
{ "mcpServers": { "memory-vault": { "command": "uv",
  "args": ["run", "--with", "mcp", "python", "<仓库路径>/meta/memory_mcp.py"] } } }
```

> 提示:如果客户端常驻 MCP 导致 `uv` 缓存锁争用或希望跳过每次环境解析,可用 `uv venv ~/.cache/obsidian-memory-venv && uv pip install --python ~/.cache/obsidian-memory-venv/bin/python mcp` 建一个固定 venv,再把 `command` 直接指向该 venv 的 `python`。

## 注入量计量与工具面瘦身

- **注入计量(只加不改)**:`meta/injection_metrics.py` 把每次注入折成可记录的数字(`chars` / `cjk_chars` / `est_tokens` / `items`);token 估算口径名 `cjk1+other4`(CJK 1 字≈1 token,其余 4 字符≈1 token,向上取整),是**量级估算而非精确 tokenize**,只用于同一口径下的前后对比。计量只写进运行时记录(事件流 `injection_metrics` 字段与 hook 注入日志),**注入给模型看的正文一个字都不改**。
- **离线汇总**:`python3 meta/measure_injection.py`(加 `--json` / `--top N` / `--vault <路径>`)按 client、按天、按月汇总注入次数、prime/related 拆分、单次均值与 Top N 被注入条目。加计量之前写的历史记录不带计量字段,一律计入「未计量」,不用今天的库内容反推。
- **工具面瘦身(零兼容风险)**:`meta/memory_mcp.py` 只做两件事——压缩工具描述文本、去掉 schema 里自动生成的展示性 `title` 键;**工具名、参数、类型、默认值、required 与返回结构一律不动**,校验与调用行为完全不变。`python3 meta/measure_tool_surface.py` 用 MCP 客户端经 stdio 真连一次服务器取宿主真正拿到的 `tools/list`,逐工具拆解声明体积(name + description + inputSchema);`--call` 会逐个真调一次全部工具(写操作一律 dry_run)。删工具、合并工具会改变对外接口,属于需要使用者拍板的方案,本仓库不做。

## 性能与测试

- **纯 Python 性能**:无外部依赖,派生内容使用进程内 stat 缓存。2026-12-06 在约 150 篇真实记忆上用六种查询交替执行 60 次,预热后 `recall` 中位数 **5.55 ms**,P95 **9.13 ms**。结果受语料、查询和运行环境影响。
- **92 项回归测试**(`meta/tests/test_memory_engine.py`,另有看板与注入计量各一套):覆盖原有检索、图关系、渐进读取与治理行为,新增事实更正、数字与参数区别、六进程 24 条并发追加、追加段日期/来源隔离、中文正文和换说法召回、笔记更新与压缩后重新注入、效果评测指标、软链入口的库路径及索引隔离、库根解析(显式指定 > 配置 > 本地配置文件 > 脚本所在库 > 报错留痕)、无效根报错留痕与生命周期活力分/旁路访问台账。写操作只在临时库运行;依赖真实语料的断言由本地校准文件 `meta/tests/real_corpus_cases.json` 提供(已 gitignore,不入库),公开检出里自动跳过。
- **效果评测**:`python3 meta/evaluate_recall.py` 在独立临时样例库运行 16 个固定问题,报告 Recall@k、MRR@k、无关问题误触率及禁止结果命中数。`--cases <JSON路径>` 可换评测集;包含 `notes` 时临时建库,不含时只读环境变量指定的现有库。每个 case 包含 `query`、`expected` slug 列表,可附 `filters`、`store` 和 `forbidden` slug 列表。当前样例 Recall@3 与 MRR@3 均为 1,误触率为 0;这是小样例回归结果,不代表通用语义理解能力。

### 写入与更新语义

- `remember` 与 `link` 通过主库根目录的 `.memory-engine.lock` 串行化整个读改写过程,锁由操作系统在进程退出时释放;不要在运行中删除锁文件。已有库也应把它加入 `.gitignore`。保护范围是同一主库、遵守这把锁的本机引擎进程,不覆盖 Obsidian 手工编辑或跨机器文件同步。
- 追加后保留原 `created` 与 `source`,刷新 `updated` 和 `description`。日期与来源过滤按原始段及 `**日期 追加**(来源:…):` 分段共同匹配,词面评分只读取符合条件的段,回执带对应记录片段;旧格式追加记录也直接兼容。
- 中文正文中的罕见长短语可以独立成为召回依据;搜索/查找/检索做有限归一,支持短语顺序变化,同时保留闲聊静默回归。
- 同会话注入按库、路径及内容版本去重;笔记变化会重新注入,`SessionStart` 会清除该会话的旧注入状态,覆盖恢复和压缩后的启动。

## 已知边界(何时该换更强的方案)

- 去重仅跳过相同句子;换一种说法可能重复入库,相似度只提供冲突候选,最终口径仍由 agent 判断
- 召回是词面 + 图:信息只在正文深处且用词与提问完全不同时会漏
- 单人库:没有多用户隔离、ACL、团队配装(那是 [TAM](https://github.com/TencentCloud/TencentDB-Agent-Memory) 的战场)

**重新评估触发条件**:笔记超过约 500 篇、或词面召回明显不够用 → 引入向量检索(Smart Connections / ReMe)或迁移到 mnemon/ReMe。文件永远是事实源,迁移即搬目录。

## License

[MIT](LICENSE)
