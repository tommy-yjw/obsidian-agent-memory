---
title: Index
description: 记忆库总索引——每条记忆一行摘要,agent 开工时先读这里(派生物,可随时重建)
tags:
  - meta
  - 索引
updated: 2026-11-23
---

# 记忆库总索引

> 分类体系见 [[vault-organization]](meta/ 下)。本索引是派生物:`python3 meta/rebuild_index.py` 随时重建;每行摘要来自笔记 frontmatter 的 description。

## Entities（语义记忆，1 条）

- [[sample-user-profile]] — (样例)用户的长期画像——中文交流、偏好直接给结论再给依据、授权自主决策但重大取舍要问人

## Patterns（程序记忆，1 条）

- [[sample-rg-preference]] — (样例)程序记忆——文件检索一律优先用 rg(ripgrep),注意 --hidden 搜隐藏目录

## Mistakes（踩坑记录，1 条）

- [[sample-deploy-pitfall]] — (样例)踩坑记录——静态站点部署后必须强刷 CDN 缓存,否则用户看到的还是旧版本

## Decisions（决策记录，1 条）

- [[ADR-20260101-sample-keep-markdown]] — (样例 ADR)记忆存储选型——留在 Markdown/Obsidian,不迁移到记忆数据库

## Sessions（情景记忆，1 条）

- [[2026-01-01-sample-kickoff]] — (样例)情景记忆——某项目启动会的事件记录,演示 Sessions 与溯源链接的写法
