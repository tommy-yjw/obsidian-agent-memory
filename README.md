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
6. **token 经济**——优先复用已有摘要,信息不足再召回和分层读取;自动注入最多 4 条直接命中 + 2 条带类型关联摘要;提醒放在提问时而非回答后(不多花一轮模型调用)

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
| `recall "问题"` | 词面匹配(罕见度加权)打分,沿带类型的边扩散两跳,RRF 融合;每篇带依据、命中词、到达路径;支持 `--folder / --tag / --since / --until / --source` 过滤、`--include-expired`、`--max-chars` 输出预算与 `--trace` 白盒检索轨迹;失效/过期笔记降权或默认隐藏 | 代码算分,agent 决定用不用 |
| `overview [目录或slug]` | 确定性按需生成 L1 目录语义容器概览(各目录篇数/失效数/高频标签/枢纽节点/最近更新)或单篇 L1 结构目录;配合 `read --level L0\|L1\|L2` 与 `--max-chars` 实现渐进加载与预算控制,零 LLM 成本且永不漂移 | 代码汇总结构,agent 按需下钻 L2 |
| `remember --title --folder --desc --text` | 逐句 4-gram 去重(≥85% 已知跳过,30%–84% 提示疑似口径冲突);支持 `--expires YYYY-MM-DD` 软过期、相对时间词守门提醒与 `--anchor-time` 自动补绝对日期;新事实追加到所属笔记或新建;补 frontmatter;重建索引;回执附"近邻提醒" | LLM 写内容,代码去重落盘 |
| `link A B <类型> "为什么"` | 记带类型的边(entity / causal / temporal / semantic / supersedes);supersedes 联动旧笔记失效标注 | LLM 判断关系,代码写入 |
| `distill` | 列出待提炼的 Sessions 原始证据 | 代码检测,LLM 或人提炼 |
| `doctor` | 确定性健康巡检:扫描断链 `[[wikilink]]`、已过期笔记、已失效笔记、缺必填 frontmatter、孤岛笔记与待提炼数 | 代码巡检,人或 agent 清理 |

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
| **Remind** | `UserPromptSubmit` | 注入最多 4 条直接命中 + 2 条带类型关联摘要,不自动展开笔记正文 |
| **Nudge** | `UserPromptSubmit`(合并进 Remind) | 用户这句话里有偏好 / 约定 / 决定类陈述时,提醒 agent 本轮写回——**放在提问时而不是回答后**,不多花一轮模型调用 |

任何异常静默放行;同会话内已注入的 slug 不重复塞入上下文,超长粘贴/定时任务(>600字)自动关闭写回提醒并收紧注入以省 token;每次注入记一行到 `~/.cache/memory_vault_hook/hints.log`(超 512 KB 自动轮转)。

### 按需加载与 token 开销

普通问答和自包含任务直接处理;涉及用户偏好、项目历史、过往决定或踩坑经验时,按下面的顺序使用记忆:

1. 自动注入的相关摘要或本会话已读内容足够时直接使用,不重复调用 `recall`。
2. 信息不足时才召回,优先限定 `folder`、返回少量结果,并用 `max_chars` 控制输出字符数。
3. 需要细节时先读 `L1` 要点与目录,再按行读取相关 `L2` 正文。
4. 只有需要全库概览或维护索引时才读完整 `Index.md`,不作为每次开工的必读项。

这套规则减少 agent 的额外工具调用和上下文读取。启用 `remind` 时,钩子仍会做本地检索并可能注入命中摘要。检索、去重和图遍历本身不调用大模型;摘要、正文及工具描述进入模型上下文后仍占输入 token,额外工具往返也有耗时。`max_chars` 是字符预算,不是 token 计数;引擎耗时与完整任务的 token 节省需要分别测量。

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
| [Mem0](https://github.com/mem0ai/mem0) | `expiration_date` 软过期、写时冲突裁决(`ADD/UPDATE/NOOP`)与元数据/时间窗过滤 | 不用向量+图数据库和后台全量 LLM 抽取(避开垃圾碎片);落为 `expires` frontmatter 软隐藏、`remember` 中度重合冲突候选提示与 `recall --tag/--since/--until/--source` |

## 快速开始

零配置:clone 下来就能用(库根 = 仓库自身,内置虚构样例)。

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
```

**接入你自己的库**:用 Obsidian 打开本目录(或把 `meta/` 拷进现有 vault);让引擎指向它:

```bash
export MEMORY_VAULT_ROOT=/path/to/your/vault
```

**Codex 接入**:已支持本地 CLI / 桌面端的 AGENTS、MCP 和会话钩子。按 [Codex 接入指南](docs/codex.md)配置,内附可复制的 TOML / hooks.json 示例。

**Antigravity 接入**:可打包为全局插件 `~/.gemini/config/plugins/obsidian-memory/`（内置 `mcp_config.json`、`rules/AGENTS.md` 与适配 `SessionStart` / `PreInvocation` `injectSteps` 协议的钩子脚本），在 Customizations 页面一键启停。

**多 harness 共用与软链**:各端的 MCP 和通用钩子统一引用同一仓库的 `meta/`。如需在个人 vault 的 `meta/` 保留入口,可将 `memory_engine.py`、`memory_cli.py`、`memory_mcp.py`、`memory_hook.py`、`rebuild_index.py` 五个文件软链到该仓库;替换已有文件前先备份。各端保留自己的协议适配和写入 `source`,规则文件与适配脚本也可软链到集中维护的位置。引擎更新后各端共用新代码;修改 MCP 工具描述后需重连 MCP,启动规则在新会话中加载。

**注册会话钩子**(以下为 ZCode 的 `~/.zcode/cli/config.json` 格式;Codex 使用上面的专用示例):

```json
{ "hooks": { "enabled": true, "events": {
  "SessionStart": [{ "hooks": [{ "type": "process", "command": "/usr/bin/env",
    "args": ["python3", "<仓库路径>/meta/memory_hook.py", "prime"], "timeoutMs": 4000 }] }],
  "UserPromptSubmit": [{ "hooks": [{ "type": "process", "command": "/usr/bin/env",
    "args": ["python3", "<仓库路径>/meta/memory_hook.py", "remind"], "timeoutMs": 4000 }] }]
} } }
```

**注册 MCP**(任意 MCP 客户端,暴露 9 个工具):

```json
{ "mcpServers": { "memory-vault": { "command": "uv",
  "args": ["run", "--with", "mcp", "python", "<仓库路径>/meta/memory_mcp.py"] } } }
```

> 提示:如果客户端常驻 MCP 导致 `uv` 缓存锁争用或希望跳过每次环境解析,可用 `uv venv ~/.cache/obsidian-memory-venv && uv pip install --python ~/.cache/obsidian-memory-venv/bin/python mcp` 建一个固定 venv,再把 `command` 直接指向该 venv 的 `python`。

## 性能与测试

- **纯 Python 性能**(无外部依赖、不落盘缓存):引擎内置按文件 `(mtime_ns, ctime_ns, size, ino)` 失效的进程内内存缓存(覆盖 `Note`、图谱与去重 4-gram 倒排)和 `_lexical` 子串预过滤。在约 150 篇 / 1 MB 的真实个人库上实测,常驻 MCP 会话单次 `recall` 约 **3–6 ms**、`overview` 约 **1.4 ms**、`read --level L1` 约 **0.9 ms**、`dedupe` 约 **0.7 ms**(短命 CLI 端到端约 40–70 ms)。
- **68 项回归测试**:固定样例覆盖多词召回、英文单复数、五类关系、Codex 钩子协议,以及 L0/L1/L2 分层读取、目录概览、目录/元数据过滤、白盒检索轨迹、软过期、冲突候选提示、相对时间守门/自动锚定、`max_chars` 输出预算、跨目录防串台、原子写、`doctor` 健康巡检、同会话钩子去重与进程内 stat 缓存失效;写操作打在临时样例或副本上,不碰真库。依赖真实语料的效果校准在开源检出里**自动跳过**(样例库中 45 项通过、23 项跳过)。

## 已知边界(何时该换更强的方案)

- 去重是字面级(4-gram):同一件事换个说法检不出来——那需要语义向量
- 召回是词面 + 图:信息只在正文深处且用词与提问完全不同时会漏
- 单人库:没有多用户隔离、ACL、团队配装(那是 [TAM](https://github.com/TencentCloud/TencentDB-Agent-Memory) 的战场)

**重新评估触发条件**:笔记超过约 500 篇、或词面召回明显不够用 → 引入向量检索(Smart Connections / ReMe)或迁移到 mnemon/ReMe。文件永远是事实源,迁移即搬目录。

## License

[MIT](LICENSE)
