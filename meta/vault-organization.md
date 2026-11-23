---
title: vault-organization
description: 记忆库的分类体系(CoALA)、维护规则与记忆引擎使用说明
tags:
  - meta
  - 记忆体系
created: 2026-11-23
---

# 记忆库组织说明

## 分类体系(folder 字段)

| 文件夹 | 记忆类型 | 放什么 |
|--------|---------|--------|
| `Entities/` | 语义记忆 | 人、项目、工具、环境、资料——「是什么」的稳定事实 |
| `Sessions/` | 情景记忆 | 带日期的事件记录、状态快照(≈L0 原始证据) |
| `Patterns/` | 程序记忆 | 可复用做法、协作偏好、流程规则 |
| `Mistakes/` | 踩坑记录 | 已知坑、工具限制、错误与修复 |
| `Decisions/` | 决策记录 | 问题→选项→决定→理由(ADR 风格) |

设计来源:CoALA 框架的记忆三分法(episodic / semantic / procedural)+ 社区实践(Obsidian 作为 agent 记忆载体)。

## 维护规则

1. **索引同步**:新增/修改笔记后运行 `python3 meta/rebuild_index.py`(Index.md 是派生物)
2. **巩固(consolidation)**:`Sessions/` 里的原始记录,提炼出的稳定结论应写成 `Entities/`/`Patterns/`/`Decisions/` 笔记并回链原文;`python3 meta/memory_cli.py distill` 列出还没提炼过的 Sessions
3. **遗忘管理**:纠正旧事实用「追加更新 + 日期」,不静默改写;新口径替代旧口径时记 `supersedes` 边(引擎会联动打 `status: superseded`)
4. **溯源**:每条记忆带 `source` 字段;提炼类记忆用 `--link "<session-slug>:entity:提炼自该记录"` 保留证据链
5. **版本化**:整个库是一个 git 仓库,建议配自动提交 + 定期 `git push` 到裸仓镜像

## 检索方式

- 人类:Obsidian 全文搜索(⌘⇧F)、`Index.md`、图谱视图;可选 Smart Connections 做本地语义检索
- Agent:读 `Index.md` 定位 → 精读;或 `python3 meta/memory_cli.py recall "<问题>"`(带依据与到达路径)
- MCP:7 个 `memory_*` 工具(见 memory_mcp.py)

## 记忆引擎四个原语

| 原语 | 做什么 |
|------|--------|
| `recall` | 词面匹配(罕见度加权)+ 图遍历(带类型边)RRF 融合召回;失效笔记降权并标注替代者 |
| `remember` | 写入前 4-gram 去重(已知跳过报出处);新事实追加/新建 + 补 frontmatter + 重建索引;回执附近邻提醒 |
| `link` | 带类型的边(entity/causal/temporal/semantic/supersedes);supersedes 联动旧笔记失效标注 |
| `distill` | 待提炼清单:还没被上层记忆引用过的 Sessions 原始记录 |

边的类型与扩散权重:`causal` 因果(1.0)、`supersedes` 替代(0.9)、`temporal` 时间承接(0.8)、`entity` 相关(0.6)、`semantic` 相似(0.5)。正文里的普通 `[[wikilink]]` 一律算 entity 边;带日期的 Sessions 笔记里的链接自动派生为 temporal 边。除 entity 外,`link` 必须写明"为什么"。
