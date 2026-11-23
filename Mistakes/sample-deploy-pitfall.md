---
title: sample-deploy-pitfall
description: (样例)踩坑记录——静态站点部署后必须强刷 CDN 缓存,否则用户看到的还是旧版本
tags:
  - 踩坑记录
  - 样例
folder: Mistakes
source: 虚构样例,演示 Mistakes 的写法(现象→根因→修复)
created: 2026-11-23
---

**现象**:部署流水线全绿,用户反馈页面还是旧版。

**根因**:CDN 边缘节点缓存了旧的 index.html,TTL 未到不回源。

**修复/预防**:部署脚本末尾追加缓存刷新调用;验证方式为请求带随机 query 参数比对内容 hash。

教训:**"部署成功"不等于"用户可见已更新"**,验收要以最终用户路径为准。
