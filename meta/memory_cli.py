#!/usr/bin/env python3
"""记忆库命令行:任何有 shell 的 agent 都能用,只用系统自带的 python3。

  recall   "<问题或关键词>"                      图遍历 + 词面匹配的召回(支持 --folder 与 --trace)
  overview [目录或slug]                          L1 目录/笔记结构概览(零 LLM 确定性生成)
  search   "<正则>"                              rg 全文检索(文件:行号 + 命中行)
  read     <路径或 slug>                         分层读取笔记(--level L0|L1|L2,默认 L2 按行读)
  remember --title <英文slug> --folder <文件夹> --desc "<一句话>" --text "<内容>"
                                                写一条记忆:已知的事实自动跳过,只写新的
  link     <源slug> <目标slug> <类型> "<说明>"     记一条带类型的边
  index                                        看总索引
  dashboard                                    生成 Obsidian 交互看板

公共参数:--store vault|study|all(默认 vault;recall、search 默认 all);--json 输出结构化结果。
remember 的 --text 不给时从标准输入读;--link 可重复,写法 "目标slug:类型:说明"。
"""
import argparse
import json
import os
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).absolute().parent))
import memory_engine as e  # noqa: E402


def _remember_text(r):
    if r["action"] == "skipped":
        return "[回执] skipped — %s" % r["reason"]
    lines = ["[回执] %s%s → %s" % (r["action"], "(dry-run,未落盘)" if r["dry_run"] else "", r["path"])]
    if r["written"]:
        lines.append("新写入 %d 条:" % len(r["written"]) + "".join("\n  - " + w for w in r["written"]))
    if r["already_known"]:
        lines.append("已存在、跳过 %d 条:" % len(r["already_known"]) + "".join(
            "\n  - %s  (见 [[%s]],重合 %d%%)" % (k["fact"], k["in"], round(k["overlap"] * 100)) for k in r["already_known"]))
    if r.get("possible_conflicts"):
        lines.append("疑似口径冲突/更新 %d 条(请判断追加修正或 link supersedes):" % len(r["possible_conflicts"]) + "".join(
            "\n  - %s  (与 [[%s]] 重合 %d%%: %s)" % (
                c["fact"], c["with"], round(c["overlap"] * 100), c.get("excerpt", ""))
            for c in r["possible_conflicts"]))
    if r.get("warnings"):
        lines.append("时间锚点提醒 %d 条:" % len(r["warnings"]) + "".join(
            "\n  - %s  (%s)" % (w["fact"], w["hint"]) for w in r["warnings"]))
    if r.get("time_anchored"):
        lines.append("已自动补日期锚点:%d 条" % r["time_anchored"])
    if r.get("expires"):
        lines.append("有效期至:%s" % r["expires"])
    if r.get("links_added"):
        lines.append("带类型的边:%d 条" % r["links_added"])
    if r.get("neighbors"):
        lines.append("近邻提醒(可能值得 link,人工判断):" + "".join(
            "\n  - [[%s]] — %s" % (x["slug"], x["description"]) for x in r["neighbors"]))
    if not r["dry_run"]:
        lines.append("索引:%s" % ("已重建" if r["index_rebuilt"] else "重建失败 " + r.get("index_error", "")))
    if r.get("hint"):
        lines.append("提示:" + r["hint"])
    return "\n".join(lines)


def _link_text(r):
    if r["action"] == "exists":
        return "[回执] exists — [[%s]] → %s → [[%s]] 这条边已经有了" % (r["from"], r["type"], r["to"])
    out = "[回执] linked%s — [[%s]] —%s→ [[%s]]  写入 %s" % (
        "(dry-run,未落盘)" if r["dry_run"] else "", r["from"], r["type"], r["to"], r["path"])
    if r.get("superseded_marked"):
        out += "\n已联动:旧笔记打 status: superseded 并加替代指针(Graphiti 式失效而非删除)"
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description="记忆库命令行", formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--vault", default=None,
                    help="覆盖库根(等同 MEMORY_VAULT_ROOT);不设时按库根解析顺序(环境变量 > 本地配置文件 > 脚本所在库)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("recall", help="图遍历 + 词面匹配召回")
    p.add_argument("query")
    p.add_argument("--limit", type=int, default=6)
    p.add_argument("--store", default="all")
    p.add_argument("--folder", default="", help="限定目录(如 Mistakes 或 Patterns,Mistakes)")
    p.add_argument("--tag", default="", help="按标签过滤(可逗号分隔多标签 OR 匹配)")
    p.add_argument("--since", default="", help="起始日期 YYYY-MM-DD(含)")
    p.add_argument("--until", default="", help="截止日期 YYYY-MM-DD(含)")
    p.add_argument("--source", default="", help="按来源子串过滤(如 Antigravity / Codex)")
    p.add_argument("--include-expired", dest="include_expired", action="store_true", help="包含已过期笔记(默认自动隐藏)")
    p.add_argument("--max-chars", dest="max_chars", type=int, default=0, help="输出字符预算上限(0=不限制)")
    p.add_argument("--trace", action="store_true", help="输出可观测检索轨迹")
    p.add_argument("--json", action="store_true")

    p = sub.add_parser("overview", help="L1 目录或单篇笔记结构概览")
    p.add_argument("target", nargs="?", default="", help="留空看全库目录概览;可填目录名(如 Mistakes/study)或笔记 slug")
    p.add_argument("--store", default="vault")
    p.add_argument("--max-chars", dest="max_chars", type=int, default=0, help="输出字符预算上限(0=不限制)")
    p.add_argument("--json", action="store_true")

    p = sub.add_parser("search", help="rg 全文检索")
    p.add_argument("query")
    p.add_argument("--limit", type=int, default=10)
    p.add_argument("--store", default="all")
    p.add_argument("--max-chars", dest="max_chars", type=int, default=0, help="输出字符预算上限(0=不限制)")

    p = sub.add_parser("read", help="分层读取笔记(L0 摘要 / L1 结构概览 / L2 正文按行)")
    p.add_argument("path")
    p.add_argument("--start", type=int, default=1)
    p.add_argument("--end", type=int, default=200)
    p.add_argument("--level", default="L2", help="L0(摘要) / L1(结构概览) / L2(正文,默认)")
    p.add_argument("--store", default="vault")
    p.add_argument("--max-chars", dest="max_chars", type=int, default=0, help="输出字符预算上限(0=不限制)")

    p = sub.add_parser("remember", help="写一条记忆(自动去重)")
    p.add_argument("--title", required=True, help="英文短横线 slug,如 sample-tool-preference")
    p.add_argument("--folder", required=True, help="Entities/Patterns/Mistakes/Decisions/Sessions 之一")
    p.add_argument("--desc", required=True, help="一句话:这条记忆是什么")
    p.add_argument("--text", help="记忆内容,一句一条;不给则读标准输入")
    p.add_argument("--source", default="memory-cli", help="来源,如 zcode 会话")
    p.add_argument("--heading", help="新建笔记的一级标题,默认同 slug")
    p.add_argument("--append-to", dest="append_to", help="指定追加到哪篇笔记")
    p.add_argument("--expires", default="", help="可选有效期 YYYY-MM-DD(到期后 recall 默认软隐藏)")
    p.add_argument("--anchor-time", dest="anchor_time", action="store_true", help="自动为未锚定日期的相对时间词(今天/昨天/本周等)补绝对日期")
    p.add_argument("--link", action="append", help='带类型的边 "目标slug:类型:说明",可重复')
    p.add_argument("--dry-run", dest="dry_run", action="store_true", help="只给方案不落盘")
    p.add_argument("--json", action="store_true")

    p = sub.add_parser("link", help="记一条带类型的边")
    p.add_argument("src")
    p.add_argument("dst")
    p.add_argument("type", help="entity/causal/temporal/semantic/supersedes")
    p.add_argument("note", nargs="?", default="", help="为什么;除 entity 外必填")
    p.add_argument("--store", default="all")
    p.add_argument("--dry-run", dest="dry_run", action="store_true")
    p.add_argument("--json", action="store_true")

    p = sub.add_parser("index", help="总索引")
    p.add_argument("--store", default="vault")

    p = sub.add_parser("distill", help="待提炼清单:还没被上层记忆引用过的 Sessions 笔记")
    p.add_argument("--store", default="vault")
    p.add_argument("--json", action="store_true")

    p = sub.add_parser("doctor", help="记忆库健康巡检:断链、已过期、缺 frontmatter、孤岛笔记与待提炼统计")
    p.add_argument("--store", default="all")
    p.add_argument("--json", action="store_true")

    p = sub.add_parser("dashboard", help="生成 Obsidian 交互看板")
    p.add_argument("--vault", dest="dashboard_vault", help="覆盖 MEMORY_VAULT_ROOT")
    p.add_argument("--json", action="store_true")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--watch", action="store_true", help="监听文件变化并自动刷新（macOS）")
    mode.add_argument("--install-auto-refresh", action="store_true", help="安装每日 08:00 刷新（macOS 本地时间）")
    mode.add_argument("--remove-auto-refresh", action="store_true", help="停止并移除后台刷新（macOS）")

    for command in sub.choices.values():
        command.add_argument("--session-id", default=None, help="调用方会话 ID(仅哈希写入事件)")
        command.add_argument("--request-id", default=None, help="单次逻辑请求 ID;新请求/重试使用新 ID")

    args = ap.parse_args(argv)
    if getattr(args, "vault", None):
        os.environ["MEMORY_VAULT_ROOT"] = str(pathlib.Path(args.vault).expanduser().absolute())
    with e.observation_context(session_id=args.session_id, request_id=args.request_id):
        return _execute(args)


def _execute(args):
    try:
        if args.cmd == "recall":
            r = e.recall(args.query, store=args.store, limit=args.limit,
                         folder=args.folder or None, tag=args.tag or None,
                         since=args.since or None, until=args.until or None,
                         source=args.source or None, include_expired=args.include_expired)
            print(json.dumps(r, ensure_ascii=False, indent=1) if args.json else e.format_recall(r, show_trace=args.trace, max_chars=args.max_chars))
        elif args.cmd == "overview":
            r = e.overview(args.target, store=args.store)
            print(json.dumps(r, ensure_ascii=False, indent=1) if args.json else e.format_overview(r, max_chars=args.max_chars))
        elif args.cmd == "search":
            print(e.search(args.query, store=args.store, limit=args.limit, max_chars=args.max_chars))
        elif args.cmd == "read":
            print(e.read(args.path, start_line=args.start, end_line=args.end, store=args.store, level=args.level, max_chars=args.max_chars))
        elif args.cmd == "remember":
            text = args.text if args.text is not None else sys.stdin.read()
            r = e.remember(text, title=args.title, description=args.desc, folder=args.folder, source=args.source,
                           heading=args.heading, append_to=args.append_to, links=args.link,
                           expires=args.expires or None, anchor_time=args.anchor_time, dry_run=args.dry_run)
            print(json.dumps(r, ensure_ascii=False, indent=1) if args.json else _remember_text(r))
        elif args.cmd == "link":
            r = e.link(args.src, args.dst, args.type, note=args.note, store=args.store, dry_run=args.dry_run)
            print(json.dumps(r, ensure_ascii=False, indent=1) if args.json else _link_text(r))
        elif args.cmd == "index":
            print(e.index(store=args.store))
        elif args.cmd == "distill":
            r = e.distill(args.store)
            if args.json:
                print(json.dumps(r, ensure_ascii=False, indent=1))
                return 0
            print("Sessions(原始证据)%d 篇:已沉淀 %d,待提炼 %d" % (r["total"], r["consolidated"], len(r["pending"])))
            if r["pending"]:
                print("待提炼(旧→新;提炼=用 remember 写成上层记忆并 --link \"<本slug>:entity:提炼自该记录\"):")
                for p_ in r["pending"]:
                    print("  %s  [[%s]]  %s" % (p_["date"] or "无日期", p_["slug"], p_["description"]))
        elif args.cmd == "doctor":
            r = e.doctor(args.store)
            print(json.dumps(r, ensure_ascii=False, indent=1) if args.json else e.format_doctor(r))
        elif args.cmd == "dashboard":
            import memory_dashboard
            if getattr(args, "dashboard_vault", None):
                os.environ["MEMORY_VAULT_ROOT"] = str(pathlib.Path(args.dashboard_vault).expanduser().absolute())
            if args.watch:
                memory_dashboard.watch()
                return 0
            if args.install_auto_refresh or args.remove_auto_refresh:
                result = memory_dashboard.configure_auto_refresh(args.install_auto_refresh)
                print(json.dumps(result, ensure_ascii=False, indent=1))
                return 0
            snapshot = memory_dashboard.generate(getattr(args, "dashboard_vault", None))
            result = {"path": str(e.root("vault") / "meta" / "memory-dashboard.html"), "total": snapshot["total"], "recalls": snapshot["usage"]["recalls"]}
            print(json.dumps(result, ensure_ascii=False, indent=1) if args.json else "看板已生成: %s（%d 篇记忆，%d 次召回）" % (result["path"], result["total"], result["recalls"]))
    except ValueError as ex:
        print("error: %s" % ex, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
