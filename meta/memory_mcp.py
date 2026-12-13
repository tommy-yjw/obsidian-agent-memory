#!/usr/bin/env python3
"""记忆库 MCP server —— 把持久记忆库暴露为 MCP 工具。

启动(stdio):
    uv run --with mcp python meta/memory_mcp.py

工具:
    memory_search(query, store, limit)                     rg 检索:文件:行号 + 命中行
    memory_read(path, start_line, end_line, store, level)  分层读取(L0 摘要 / L1 概览 / L2 正文按行)
    memory_overview(target, store)                         L1 目录/笔记结构概览(零 LLM 确定性生成)
    memory_recall(query, store, limit, folder, trace)      图遍历 + 词面匹配召回(支持目录限定与检索轨迹)
    memory_remember(title, folder, description, text, …)   写一条记忆:已知的事实自动跳过,只写新的
    memory_link(src, dst, edge_type, note)                 记一条带类型的边
    memory_distill(store)                                  待提炼清单(Sessions 原始证据)
    memory_doctor(store)                                   健康巡检(断链/过期/缺字段/孤岛)
    memory_index(store)                                    总索引 / 学习库清单

安全:读取仅限记忆库目录之下。写入只有 memory_remember / memory_link 两个入口,它们把
vault 的治理规则做进了代码(frontmatter 必填字段、追加不覆盖、只能写进五个记忆文件夹、
写完重建索引),所以经 MCP 写入不会绕过规则。逻辑都在 memory_engine.py,这里只做封装。
"""
import json
import pathlib
import sys
from typing import List, Optional

try:  # mcp 2.x:FastMCP 改名 MCPServer
    from mcp.server.mcpserver import MCPServer as _Server
except ModuleNotFoundError:  # mcp 1.x
    from mcp.server.fastmcp import FastMCP as _Server

sys.path.insert(0, str(pathlib.Path(__file__).absolute().parent))
import memory_engine as e  # noqa: E402

mcp = _Server("memory-vault")


def _json(obj):
    return json.dumps(obj, ensure_ascii=False, indent=1)


@mcp.tool()
def memory_search(query: str, store: str = "all", limit: int = 10, max_chars: int = 12000) -> str:
    """全文关键词检索(rg)。store: vault=主记忆库 / study=学习笔记库 / all。max_chars 控制输出字符预算(默认 12000,0=不限)。返回 文件:行号 + 命中行;拿到路径后用 memory_read 按行号展开。"""
    try:
        return e.search(query, store, limit, max_chars=max_chars)
    except ValueError as ex:
        return "error: %s" % ex


@mcp.tool()
def memory_read(path: str, start_line: int = 1, end_line: int = 200, store: str = "vault",
                level: str = "L2", max_chars: int = 0,
                session_id: Optional[str] = None, request_id: Optional[str] = None) -> str:
    """分层读取一篇笔记。level: L0(一句话摘要)/L1(结构目录+要点+关联关系)/L2(按行读正文,默认 1-200 行,上限 400 行)。max_chars 可选字符预算(0=不限)。path 可为绝对路径、库内相对路径或 slug。"""
    try:
        with e.observation_context(session_id=session_id, request_id=request_id):
            return e.read(path, start_line, end_line, store, level=level, max_chars=max_chars)
    except ValueError as ex:
        return "error: %s" % ex


@mcp.tool()
def memory_overview(target: str = "", store: str = "vault", max_chars: int = 12000) -> str:
    """按需生成的 L1 目录或笔记结构概览(零 LLM 确定性计算)。target 留空看全库五目录概览;填目录名(Entities/Patterns/Mistakes/Decisions/Sessions/study)看单目录概览;填 slug 看单篇 L1 概览。max_chars 默认 12000 防上下文膨胀。"""
    try:
        return e.format_overview(e.overview(target, store=store), max_chars=max_chars)
    except ValueError as ex:
        return "error: %s" % ex


@mcp.tool()
def memory_recall(query: str, store: str = "all", limit: int = 6, folder: str = "",
                  tag: str = "", since: str = "", until: str = "", source: str = "",
                  include_expired: bool = False, trace: bool = False, max_chars: int = 12000,
                  session_id: Optional[str] = None, request_id: Optional[str] = None) -> str:
    """按问题召回相关记忆:词面匹配打分,再沿笔记间的链接扩散;支持 folder/tag/since/until/source 元数据过滤与软过期隐藏,trace=True 输出白盒检索轨迹,max_chars 默认 12000 防止上下文溢出。涉及用户偏好、项目历史、过往决定或踩坑经验且已有上下文不足时调用;自动摘要或本会话已读内容足够时不重复召回,普通问答和自包含任务无需调用。"""
    try:
        with e.observation_context(session_id=session_id, request_id=request_id):
            return e.format_recall(
                e.recall(query, store, limit, folder=folder or None, tag=tag or None,
                         since=since or None, until=until or None, source=source or None,
                         include_expired=include_expired),
                show_trace=trace,
                max_chars=max_chars,
            )
    except ValueError as ex:
        return "error: %s" % ex


@mcp.tool()
def memory_remember(title: str, folder: str, description: str, text: str, source: str = "mcp",
                    append_to: str = "", links: Optional[List[str]] = None,
                    expires: str = "", anchor_time: bool = False, dry_run: bool = False) -> str:
    """写一条记忆。仅相同句子去重,不同句子重合≥30%提示疑似冲突,保留细微更正;检测未锚定绝对日期的相对时间词(warnings);支持 expires=YYYY-MM-DD 软过期与 anchor_time=True 自动补日期锚点;追加会刷新摘要与更新时间,写完重建索引。
    title=英文短横线 slug;folder=Entities/Patterns/Mistakes/Decisions/Sessions 之一;description=一句话说明;
    text=记忆内容,一句一条;append_to=指定追加到哪篇笔记;links=带类型的边,写法 "目标slug:类型:说明";
    expires=可选有效期 YYYY-MM-DD;anchor_time=True 自动补绝对日期;dry_run=True 只给方案不落盘。返回回执。"""
    try:
        r = e.remember(text, title=title, description=description, folder=folder, source=source,
                       append_to=append_to or None, links=links, expires=expires or None,
                       anchor_time=anchor_time, dry_run=dry_run)
    except ValueError as ex:
        return "error: %s" % ex
    return _json(r)


@mcp.tool()
def memory_link(src: str, dst: str, edge_type: str, note: str = "", dry_run: bool = False) -> str:
    """给 src 笔记记一条指向 dst 的带类型的边。edge_type: entity(相关)/causal(因果)/temporal(时间承接)/
    semantic(语义相似)/supersedes(替代,会联动给旧笔记打失效标注)。除 entity 外 note 必填,写明为什么。同一对边已存在则不重复加。"""
    try:
        return _json(e.link(src, dst, edge_type, note=note, dry_run=dry_run))
    except ValueError as ex:
        return "error: %s" % ex


@mcp.tool()
def memory_distill(store: str = "vault") -> str:
    """待提炼清单(分层记忆):还没被上层记忆(Entities/Patterns/Mistakes/Decisions)引用过的 Sessions 原始记录。
    对仍有长期价值的,提炼成稳定结论并用 memory_remember 写入(带 links=[\"<session-slug>:entity:提炼自该记录\"] 保留溯源);
    已过时失去提炼价值的跳过,不强行提炼。"""
    try:
        return _json(e.distill(store))
    except ValueError as ex:
        return "error: %s" % ex


@mcp.tool()
def memory_doctor(store: str = "all") -> str:
    """记忆库健康巡检:确定性扫描断链 wikilink、已过期笔记、已失效笔记、缺必填 frontmatter、孤岛笔记与待提炼 Sessions。"""
    try:
        return e.format_doctor(e.doctor(store))
    except ValueError as ex:
        return "error: %s" % ex


@mcp.tool()
def memory_index(store: str = "vault") -> str:
    """读取记忆库总索引。vault=Index.md 全文(每条一行摘要);study=学习库文件清单。"""
    try:
        return e.index(store)
    except ValueError as ex:
        return "error: %s" % ex


if __name__ == "__main__":
    mcp.run()
