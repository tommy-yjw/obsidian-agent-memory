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


def _strip_schema_titles(schema):
    """去掉 schema 里自动生成的 title(纯展示性重复:属性名已经说清了)。

    只删 title 这一个键:参数名、类型、默认值、required 一个都不动,
    校验行为与调用方式完全不变;工具声明体积因此少掉几十个重复词。
    """
    if not isinstance(schema, dict):
        return schema
    schema.pop("title", None)
    for prop in (schema.get("properties") or {}).values():
        if isinstance(prop, dict):
            prop.pop("title", None)
    return schema


class _LeanServer(_Server):
    """工具面瘦身版服务器:声明里去掉重复的 schema title。

    工具名、参数、返回结构、行为与 _Server 完全一致,只影响 tools/list 的体积
    (对应论文 §3.2 Tool Search 的「工具声明瘦身」,此处只做零行为风险的版本)。
    """

    async def list_tools(self):
        tools = await super().list_tools()
        for tool in tools:
            for attr in ("input_schema", "inputSchema"):
                schema = getattr(tool, attr, None)
                if isinstance(schema, dict):
                    _strip_schema_titles(schema)
                    break
        return tools


mcp = _LeanServer("memory-vault")


def _json(obj):
    return json.dumps(obj, ensure_ascii=False, indent=1)


@mcp.tool()
def memory_search(query: str, store: str = "all", limit: int = 10, max_chars: int = 12000) -> str:
    """全文关键词检索(rg)。store=vault主库/study学习库/all;max_chars=输出字符预算(默认12000,0=不限)。返回 文件:行号+命中行,再用 memory_read 展开。"""
    try:
        return e.search(query, store, limit, max_chars=max_chars)
    except ValueError as ex:
        return "error: %s" % ex


@mcp.tool()
def memory_read(path: str, start_line: int = 1, end_line: int = 200, store: str = "vault",
                level: str = "L2", max_chars: int = 0,
                session_id: Optional[str] = None, request_id: Optional[str] = None) -> str:
    """分层读一篇笔记。level=L0一句话摘要/L1结构目录+要点+关联/L2正文(默认1-200行,上限400行);max_chars=字符预算(0=不限);path 可为绝对路径、库内相对路径或 slug。"""
    try:
        with e.observation_context(session_id=session_id, request_id=request_id):
            return e.read(path, start_line, end_line, store, level=level, max_chars=max_chars)
    except ValueError as ex:
        return "error: %s" % ex


@mcp.tool()
def memory_overview(target: str = "", store: str = "vault", max_chars: int = 12000) -> str:
    """确定性生成 L1 概览(零 LLM)。target 留空=全库五目录;填目录名=单目录概览;填 slug=单篇 L1。max_chars 默认 12000 防上下文膨胀。"""
    try:
        return e.format_overview(e.overview(target, store=store), max_chars=max_chars)
    except ValueError as ex:
        return "error: %s" % ex


@mcp.tool()
def memory_recall(query: str, store: str = "all", limit: int = 6, folder: str = "",
                  tag: str = "", since: str = "", until: str = "", source: str = "",
                  include_expired: bool = False, trace: bool = False, max_chars: int = 12000,
                  session_id: Optional[str] = None, request_id: Optional[str] = None) -> str:
    """按问题召回记忆:词面匹配打分后沿笔记链接扩散;支持 folder/tag/since/until/source 过滤与软过期隐藏;trace=True 输出白盒检索轨迹;max_chars 默认 12000 防上下文溢出。仅在涉及用户偏好、项目历史、过往决定或踩坑经验且当前上下文不足时调用。"""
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
    """写一条记忆。相同句子自动去重,不同句子重合≥30%提示疑似冲突;检测未锚定绝对日期的相对时间词;expires=YYYY-MM-DD 软过期;anchor_time=True 自动补日期锚点;追加会刷新摘要,写完重建索引。title=英文短横线 slug;folder=Entities/Patterns/Mistakes/Decisions/Sessions 之一;description=一句话说明;text=一句一条;append_to=追加到哪篇笔记;links=带类型的边,写法 "目标slug:类型:说明";dry_run=True 只给方案不落盘。返回回执。"""
    try:
        r = e.remember(text, title=title, description=description, folder=folder, source=source,
                       append_to=append_to or None, links=links, expires=expires or None,
                       anchor_time=anchor_time, dry_run=dry_run)
    except ValueError as ex:
        return "error: %s" % ex
    return _json(r)


@mcp.tool()
def memory_link(src: str, dst: str, edge_type: str, note: str = "", dry_run: bool = False) -> str:
    """记一条带类型的边(src→dst)。edge_type=entity相关/causal因果/temporal时间承接/semantic语义相似/supersedes替代(联动给旧笔记打失效标注);除 entity 外 note 必填,写明为什么;同一对边已存在不重复加。"""
    try:
        return _json(e.link(src, dst, edge_type, note=note, dry_run=dry_run))
    except ValueError as ex:
        return "error: %s" % ex


@mcp.tool()
def memory_distill(store: str = "vault") -> str:
    """待提炼清单:还没被上层记忆(Entities/Patterns/Mistakes/Decisions)引用过的 Sessions 原始记录。仍有长期价值的用 memory_remember 提炼写入(links=["<session-slug>:entity:提炼自该记录"] 保留溯源),已过时失去提炼价值的跳过。"""
    try:
        return _json(e.distill(store))
    except ValueError as ex:
        return "error: %s" % ex


@mcp.tool()
def memory_doctor(store: str = "all") -> str:
    """健康巡检:确定性扫描断链 wikilink、已过期/已失效笔记、缺必填 frontmatter、孤岛笔记与待提炼 Sessions。"""
    try:
        return e.format_doctor(e.doctor(store))
    except ValueError as ex:
        return "error: %s" % ex


@mcp.tool()
def memory_index(store: str = "vault") -> str:
    """读总索引。vault=Index.md 全文(每条一行摘要);study=学习库文件清单。"""
    try:
        return e.index(store)
    except ValueError as ex:
        return "error: %s" % ex


if __name__ == "__main__":
    mcp.run()
