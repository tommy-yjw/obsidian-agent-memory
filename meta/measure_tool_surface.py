#!/usr/bin/env python3
"""memory-vault MCP 工具面计量:声明体积与逐工具可用性。

  python3 meta/measure_tool_surface.py             # 声明体积(逐工具拆解 + 总量 + 3 工具对照)
  python3 meta/measure_tool_surface.py --call      # 再逐个真调一次 9 个工具(读写真实库)
  python3 meta/measure_tool_surface.py --json      # 结构化输出

口径:
  用 mcp 客户端经 stdio 真连一次服务器,取宿主真正拿到的 tools/list 结果;
  每个工具的声明体积 = len(name) + len(description) + len(该工具 inputSchema 的 JSON 序列化)。
  token 估算沿用 injection_metrics 的 cjk1+other4(估算,非精确 tokenize)。
  「只暴露 3 个高频工具」的对照 = recall / read / remember 三个工具的声明之和。
"""
import argparse
import asyncio
import json
import pathlib
import sys

HERE = pathlib.Path(__file__).absolute().parent
sys.path.insert(0, str(HERE))
import injection_metrics as im  # noqa: E402

SERVER = HERE / "memory_mcp.py"
HIGH_FREQ = ("memory_recall", "memory_read", "memory_remember")


def _schema_of(tool):
    """兼容 mcp 1.x(inputSchema)与 2.x(input_schema)两种字段名。"""
    return tool.get("inputSchema") or tool.get("input_schema") or {}


def _tool_chars(tool):
    schema = _schema_of(tool)
    return len(tool.get("name", "")) + len(tool.get("description", "")) + len(json.dumps(schema, ensure_ascii=False))


async def _list_tools():
    from mcp import ClientSession
    from mcp.client.stdio import StdioServerParameters, stdio_client
    params = StdioServerParameters(command=sys.executable, args=[str(SERVER)], env=None)
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            result = await session.list_tools()
            return [t.model_dump() for t in result.tools]


async def _call_all():
    """逐个真调一次全部工具:读类用只读参数,写类一律 dry_run。"""
    from mcp import ClientSession
    from mcp.client.stdio import StdioServerParameters, stdio_client
    calls = {
        "memory_search": {"query": "harness", "limit": 3},
        "memory_read": {"path": "note-a", "level": "L1"},
        "memory_overview": {"target": "Patterns"},
        "memory_recall": {"query": "注入量 计量", "limit": 3},
        "memory_remember": {"title": "measure-tool-surface-probe", "folder": "Entities",
                            "description": "工具面计量探针(dry_run,不落盘)",
                            "text": "工具面计量探针,用于验证 MCP 仍可调用。", "dry_run": True},
        "memory_link": {"src": "note-a", "dst": "note-b",
                        "edge_type": "entity", "note": "工具面计量探针", "dry_run": True},
        "memory_distill": {},
        "memory_doctor": {},
        "memory_index": {},
    }
    params = StdioServerParameters(command=sys.executable, args=[str(SERVER)], env=None)
    results = []
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            for name, args in calls.items():
                try:
                    out = await session.call_tool(name, args)
                    text = "".join(getattr(c, "text", "") for c in (out.content or []))
                    is_error = bool(getattr(out, "is_error", getattr(out, "isError", False)))
                    results.append({"tool": name, "ok": not is_error,
                                    "is_error": is_error,
                                    "chars": len(text), "head": text[:120].replace("\n", " ")})
                except Exception as ex:
                    results.append({"tool": name, "ok": False, "error": "%s: %s" % (type(ex).__name__, ex)})
    return results


def main():
    parser = argparse.ArgumentParser(description="memory-vault 工具面计量")
    parser.add_argument("--call", action="store_true", help="逐个真调一次全部工具")
    parser.add_argument("--json", action="store_true", help="输出 JSON")
    args = parser.parse_args()

    tools = asyncio.run(_list_tools())
    rows = []
    for tool in tools:
        chars = _tool_chars(tool)
        rows.append({
            "name": tool.get("name"),
            "description_chars": len(tool.get("description", "")),
            "schema_chars": len(json.dumps(_schema_of(tool), ensure_ascii=False)),
            "name_chars": len(tool.get("name", "")),
            "total_chars": chars,
            "est_tokens": im.estimate_tokens(tool.get("description", "")) +
                          im.estimate_tokens(json.dumps(_schema_of(tool), ensure_ascii=False)) +
                          im.estimate_tokens(tool.get("name", "")),
            "params": sorted((_schema_of(tool)).get("properties", {}).keys()),
        })
    total_chars = sum(r["total_chars"] for r in rows)
    total_tokens = sum(r["est_tokens"] for r in rows)
    high = [r for r in rows if r["name"] in HIGH_FREQ]
    high_chars = sum(r["total_chars"] for r in high)
    high_tokens = sum(r["est_tokens"] for r in high)
    payload = {
        "工具数": len(rows),
        "总字符": total_chars,
        "总token估算": total_tokens,
        "高频3工具字符": high_chars,
        "高频3工具token估算": high_tokens,
        "若只暴露3个可省字符": total_chars - high_chars,
        "若只暴露3个可省token估算": total_tokens - high_tokens,
        "逐工具": rows,
    }
    if args.call:
        payload["逐个调用"] = asyncio.run(_call_all())

    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=1))
        return

    print("memory-vault 工具面(经 stdio 实连 tools/list;token 为 cjk1+other4 估算)")
    print("工具数 %d;声明合计 %d 字符 ≈ %d token" % (payload["工具数"], total_chars, total_tokens))
    print("")
    print("  %-18s %8s %8s %8s %10s  %s" % ("工具", "描述字符", "schema字符", "合计", "token估算", "参数"))
    for row in sorted(rows, key=lambda r: -r["total_chars"]):
        print("  %-18s %8d %8d %8d %10d  %s" % (
            row["name"], row["description_chars"], row["schema_chars"],
            row["total_chars"], row["est_tokens"], ",".join(row["params"])))
    print("")
    print("只保留高频 3 个(recall/read/remember):%d 字符 ≈ %d token;可省 %d 字符 ≈ %d token" % (
        high_chars, high_tokens, total_chars - high_chars, total_tokens - high_tokens))
    if args.call:
        print("")
        print("逐个调用实测:")
        for row in payload["逐个调用"]:
            if row.get("ok"):
                print("  OK   %-16s 返回 %d 字符 | %s" % (row["tool"], row["chars"], row["head"]))
            else:
                print("  FAIL %-16s %s" % (row["tool"], row.get("error") or row.get("head")))


if __name__ == "__main__":
    main()
