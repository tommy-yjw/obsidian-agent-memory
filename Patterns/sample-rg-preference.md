---
title: sample-rg-preference
description: (样例)程序记忆——文件检索一律优先用 rg(ripgrep),注意 --hidden 搜隐藏目录
tags:
  - 程序记忆
  - 样例
folder: Patterns
source: 虚构样例,演示 Patterns 的写法
created: 2026-11-23
---

文件检索一律优先用 rg(ripgrep),不要用 grep/find 组合。

- rg 默认遵守 .gitignore,搜隐藏目录(如 `.zcode`)要加 `--hidden`
- 输出给人看用 `rg -n`,给程序解析加 `--json`
- 中文内容检索时大小写不敏感(`-i`)通常无害
