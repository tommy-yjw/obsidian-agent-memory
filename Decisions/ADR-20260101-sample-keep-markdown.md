---
title: ADR-20260101-sample-keep-markdown
description: (样例 ADR)记忆存储选型——留在 Markdown/Obsidian,不迁移到记忆数据库
tags:
  - 决策记录
  - 样例
folder: Decisions
source: 虚构样例,演示 ADR 的四节结构
created: 2026-11-23
---

# ADR-20260101-sample-keep-markdown:记忆留在 Markdown,不迁数据库

- **日期**:2026-01-01(虚构)
- **状态**:accepted

## 背景(问题)

记忆量增长后,词面检索偶尔漏召;市面方案(Mem0/Letta/mnemon)都用数据库存储,查询能力强。

## 选项

| 选项 | 优点 | 缺点 / 风险 |
|------|------|-------------|
| A. 迁移 mnemon(SQLite) | 检索强、生命周期管理全 | 人不能直接读改;多一层基础设施;记忆退出权受限 |
| B. 保持 Markdown + 按需加向量 | 文件仍是事实源;Obsidian 工作流不变 | 检索精度上限低一些 |

## 决定

选 B:先加本地语义检索(Obsidian Smart Connections),文件层不动。

## 理由与代价

记忆的退出权(能随时搬走)比检索上限更重要;代价是接受词面+图的召回精度上限。触发重评的条件:笔记超过约 500 篇且明显漏召。

## 后续

- [ ] 每季度看一次漏召案例(hints.log)
