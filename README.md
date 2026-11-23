# Obsidian Agent Memory

把一个普通的 Obsidian vault 变成**人与 AI agent 共用的长期记忆**:Markdown 文件是唯一事实源,一个只用标准库的 Python 引擎提供 `recall / remember / link / distill` 四个原语,经 **CLI、MCP、会话钩子**三个入口供人和 agent 使用。零常驻服务、零 API key,记忆始终是你可以直接读、改、备份、迁移的笔记。

> 设计细节与全部取舍记录见 [DESIGN.md](DESIGN.md)。本项目的方法论综合了 ReMe、TencentDB Agent Memory、mnemon、Graphiti、Letta、A-MEM 六家经验(见[致谢](#站在巨人的肩膀上)),但实现是独立的,约 1200 行 Python。

## 为什么

Agent 跨会话失忆;市面方案分四种模式(对比见 [DESIGN.md](DESIGN.md#四种模式)):**LLM 内嵌**(Mem0/Letta,记忆进数据库)、**文件注入**(Claude Code 式,只读不整理)、**MCP 工具**(claude-mem)、**LLM 监督的独立引擎**(mnemon,SQLite 存储)。本项目的立场:

> **文件注入的纪律 + 引擎的自动化,但文件永远在 Obsidian 里。**
> 记忆不是"数据库里的一条隐藏记录",也不是"只给 LLM 看的 prompt 片段"——首先是用户拥有的笔记。

## 六条设计原则

1. **文件是事实源,软件是派生物**——索引(Index.md)、图谱、去重倒排全部可随时重建;删掉 `meta/` 里的任何缓存,记忆无损
2. **模型提议、程序裁决、人守边界**——LLM 决定"记什么、怎么关联";去重、图遍历、失效标注、索引由确定性代码完成;人在 Obsidian 里可修正一切
3. **追加而非覆盖,失效而非删除**——纠正旧记忆 = 追加更新+日期;新口径使旧口径失效时打 `status: superseded` 并保留原文(Graphiti 式)
4. **零基础设施**——只用 Python 标准库(≥3.9)+ ripgrep;不用数据库、不用向量库、不需要 API key
5. **fail-open**——钩子出任何问题都静默放行,记忆是辅助,绝不挡消息流
6. **token 经济**——注入有预算(每次提问 ≤4 篇命中);提醒放在提问时而非回答后(不多花一轮模型调用)

## 架构

<img src="docs/architecture.svg" alt="架构总览:人(Obsidian 读写 + git 自动备份)→ Markdown 记忆库(Entities / Patterns / Mistakes / Decisions / Sessions + Index.md)→ 确定性引擎 meta/memory_engine.py(recall / remember / link / distill)→ CLI / MCP / 会话钩子三入口" width="100%">

<details>
<summary>文本版架构图(便于复制、检索与纯文本环境)</summary>

```
             人(Obsidian:读/改/搜/图谱)          git 自动备份 + 裸仓镜像
                    │                                     ▲
                    ▼                                     │
┌─ 记忆库(Markdown vault)──────────────────────────────┴──┐
│ Entities/(语义) Patterns/(程序) Mistakes/(踩坑)          │
│ Decisions/(决策 ADR) Sessions/(情景,≈L0 原始证据)        │
│ meta/(引擎 + 常驻清单 + 组织规则)  Index.md(派生物)      │
└──────────────┬───────────────────────────────────────────┘
               │
┌─ 引擎 meta/memory_engine.py(确定性计算)─────────────────┐
│ recall:词面匹配(罕见度加权) + 图遍历(带类型边) → RRF 融合 │
│ remember:写入前 4-gram 去重 → 追加/新建 → 补 frontmatter  │
│ link:带类型的边 → supersedes 联动失效标注                 │
│ distill:无上层入边的 Sessions = 待提炼的 L0 证据          │
└──────┬──────────────┬──────────────┬─────────────────────┘
       ▼              ▼              ▼
    CLI(任何 agent)  MCP(7 工具)   会话钩子(Prime/Remind/Nudge)
```

</details>

## 记忆分层(CoALA 分类 × TAM 提炼管线)

| 文件夹 | 记忆类型 | 放什么 | 对应 TAM 分层 |
|---|---|---|---|
| `Sessions/` | 情景记忆 | 带日期的事件、快照、原始证据 | L0 原始对话 |
| `Entities/` | 语义记忆 | 人/项目/工具/资料"是什么"的稳定事实 | L1 原子事实 + L2 场景 |
| `Patterns/` `Mistakes/` | 程序记忆 | 可复用做法、协作偏好、踩坑 | L2 过程知识 |
| `Decisions/` | 决策记录 | 问题→选项→决定→理由(ADR) | L2 固化 |
| user-profile / 常驻清单 | 画像 | 跨项目通用偏好,开工自动注入 | L3 人格画像 |

`distill` 命令确定性地找出"还没被上层记忆引用过的 Sessions"(= 未提炼的 L0);提炼时用 `remember` 写入上层并带 `--link "<session-slug>:entity:提炼自该记录"`——**溯源边即提炼完成的标记**,与 TAM 的白盒溯源同理,但做进了数据结构而非旁路日志。

## 四个原语

| 原语 | 做什么 | 判断谁做 |
|---|---|---|
| `recall "问题"` | 词面匹配(罕见度加权)打分,沿带类型的边扩散两跳,RRF 融合;每篇带依据、命中词、到达路径;失效笔记降权并标注替代者 | 代码算分,agent 决定用不用 |
| `remember --title --folder --desc --text` | 逐句 4-gram 去重(已知跳过并报出处);新事实追加到所属笔记或新建;补 frontmatter;重建索引;回执附"近邻提醒"(可能值得 link 的既有笔记) | LLM 写内容,代码去重落盘 |
| `link A B <类型> "为什么"` | 记带类型的边(entity/causal/temporal/semantic/supersedes);supersedes 联动旧笔记失效标注 | LLM 判断关系,代码写入 |
| `distill` | 列出待提炼的 Sessions 原始证据 | 代码检测,LLM/人提炼 |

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
| **Prime** | SessionStart | 注入记忆库位置、命令用法、常驻偏好清单(`meta/resident-memory.md`,文件是事实源,增删条目即改常驻集合) |
| **Remind** | UserPromptSubmit | 把命中的记忆(≤4 篇)注入上下文 |
| **Nudge** | UserPromptSubmit(合并进 Remind) | 用户这句话里有偏好/约定/决定类陈述时,提醒 agent 本轮写回——**放在提问时而不是回答后**,不多花一轮模型调用 |

任何异常静默放行;每次注入记一行到 `~/.cache/memory_vault_hook/hints.log` 供调阈值。

## 站在巨人的肩膀上

| 来源 | 吸取了什么 | 本地化改造 |
|---|---|---|
| [ReMe](https://github.com/agentscope-ai/ReMe) | "文件即记忆"、索引是派生物、无 SKIP 回顾纪律 | ReMe 要自己的服务与 workspace 布局;这里 vault 就是 Obsidian 库本身 |
| [mnemon](https://github.com/mnemon-dev/mnemon) | LLM 监督/代码裁决的分工、三原语、Prime/Remind/Nudge 生命周期 | 记忆留在 Markdown 不进 SQLite;Nudge 从回答后挪到提问时 |
| [TencentDB Agent Memory](https://github.com/TencentCloud/TencentDB-Agent-Memory) | L0→L3 分层提炼、白盒溯源 | 常驻 LLM 管线 → `distill` 确定性检测 + 回顾批次提炼;溯源 = 溯源边 |
| [Graphiti](https://github.com/getzep/graphiti) | "失效而非删除"的双时态思想 | 只取最小集:supersedes 联动 + 召回降权标注;不做任意时点查询 |
| [Letta](https://github.com/letta-ai/letta) | 核心记忆块(常驻集合数据化)、后台整理 | 常驻清单 = 一篇 Markdown;后台整理 = 定时回顾任务 |
| [A-MEM](https://arxiv.org/abs/2502.12102) | 新记忆触发邻居重组 | remember 回执附近邻提醒;建不建边仍由 LLM/人决定 |

## 快速开始

零配置:clone 下来就能用(库根 = 仓库自身,内置虚构样例)。

```bash
git clone https://github.com/<you>/obsidian-agent-memory.git
cd obsidian-agent-memory
python3 meta/memory_cli.py recall "测试查询"
python3 meta/memory_cli.py remember --title my-first-memory --folder Patterns \
    --desc "第一条记忆" --text "这是一条足够长的测试记忆内容。"
python3 meta/rebuild_index.py            # 重建 Index.md
python3 meta/tests/test_memory_engine.py # 回归测试
```

**接入你自己的库**:用 Obsidian 打开本目录(或把 `meta/` 拷进现有 vault);让引擎指向它:

```bash
export MEMORY_VAULT_ROOT=/path/to/your/vault        # 或直接改 meta/memory_engine.py 的 DEFAULT_ROOTS
```

**注册会话钩子**(以 ZCode 为例,`~/.zcode/cli/config.json`;Claude Code 同理):

```json
{ "hooks": { "enabled": true, "events": {
  "SessionStart": [{ "hooks": [{ "type": "process", "command": "/usr/bin/env",
    "args": ["python3", "<仓库路径>/meta/memory_hook.py", "prime"], "timeoutMs": 4000 }] }],
  "UserPromptSubmit": [{ "hooks": [{ "type": "process", "command": "/usr/bin/env",
    "args": ["python3", "<仓库路径>/meta/memory_hook.py", "remind"], "timeoutMs": 4000 }] }]
} } }
```

**注册 MCP**(任意 MCP 客户端):

```json
{ "mcpServers": { "memory-vault": { "command": "uv",
  "args": ["run", "--with", "mcp", "python", "<仓库路径>/meta/memory_mcp.py"] } } }
```

## 测试

29 项回归:写操作全部打在临时副本上,不碰真库。依赖真实语料的断言(召回校准等)在只有样例的开源检出里**自动跳过**;引擎行为测试(去重、建边、失效联动、分层提炼、路径越界防护)永远运行。

## 已知边界(何时该换更强的方案)

- 去重是字面级(4-gram):同一件事换个说法检不出来——那需要语义向量
- 召回是词面+图:信息只在正文深处且用词与提问完全不同时会漏
- 单人库:没有多用户隔离、ACL、团队配装(那是 [TAM](https://github.com/TencentCloud/TencentDB-Agent-Memory) 的战场)

**重新评估触发条件**:笔记超过约 500 篇、或词面召回明显不够用 → 引入向量检索(Smart Connections / ReMe)或迁移到 mnemon/ReMe。文件永远是事实源,迁移即搬目录。

## License

MIT
