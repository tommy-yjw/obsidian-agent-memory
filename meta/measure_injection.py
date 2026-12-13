#!/usr/bin/env python3
"""注入量离线汇总:把运行时记录里的注入计量汇总成可比的报表。

  python3 meta/measure_injection.py                 # 文本报表
  python3 meta/measure_injection.py --json          # 结构化输出
  python3 meta/measure_injection.py --top 15        # Top N 条目条数
  python3 meta/measure_injection.py --vault <路径>  # 指定库根(默认按引擎的库根解析顺序)

数据来源(都是既有运行时记录,只读):
  <库根>/.memory-runtime/events/YYYY-MM.jsonl   引擎事件流(operation=inject)
  ~/.cache/memory_vault_hook/hints.log            hook 注入日志

口径:
  字符数 = 注入正文的 len();token 估算口径 cjk1+other4(CJK 1 字≈1 token,其余 4 字符≈1 token),
  是估算不是精确 tokenize;历史记录(加计量之前写的行)没有 chars/est_tokens 字段,
  一律计入「未计量」,不用今天的库内容反推。
  hints.log 只记「月-日」没有年份,按事件流里出现的年份补齐(默认取事件流里最新的年份)。
"""
import argparse
import collections
import json
import os
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).absolute().parent))
import injection_metrics as im  # noqa: E402

HINTS_LOG = os.path.expanduser("~/.cache/memory_vault_hook/hints.log")


def _vault_root(arg):
    """库根:命令行参数 > 环境变量 > 引擎的库根解析顺序(环境变量 > 本地配置文件 > 脚本所在库)。"""
    if arg:
        return pathlib.Path(arg)
    env = os.environ.get("MEMORY_VAULT_ROOT")
    if env:
        return pathlib.Path(env)
    try:
        import memory_engine as engine
        return engine.root("vault")
    except Exception:
        return None


def load_events(vault):
    """读引擎事件流里的 inject 记录。"""
    rows = []
    directory = vault / ".memory-runtime" / "events"
    if not directory.is_dir():
        return rows
    for path in sorted(directory.glob("*.jsonl")):
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if event.get("operation") == "inject":
                rows.append(event)
    return rows


def load_hints(path=pathlib.Path(HINTS_LOG)):
    """读 hook 注入日志(只取注入类记录)。"""
    rows = []
    if not path.is_file():
        return rows
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if row.get("kind") in ("prime", "remind"):
            rows.append(row)
    return rows


def _new_bucket():
    return {"prime": 0, "related": 0, "chars": 0, "est_tokens": 0, "items": 0,
            "measured": 0, "unmeasured": 0}


def _hit(bucket, kind, metrics):
    bucket[kind] += 1
    if metrics:
        bucket["chars"] += int(metrics.get("chars", 0) or 0)
        bucket["est_tokens"] += int(metrics.get("est_tokens", 0) or 0)
        bucket["items"] += int(metrics.get("items", 0) or 0)
        bucket["measured"] += 1
    else:
        bucket["unmeasured"] += 1
    return bucket


def _row(bucket):
    measured = bucket["measured"]
    chars = bucket["chars"]
    tokens = bucket["est_tokens"]
    return {
        "注入次数": bucket["prime"] + bucket["related"],
        "prime": bucket["prime"],
        "related": bucket["related"],
        "已计量次数": measured,
        "未计量次数": bucket["unmeasured"],
        "总字符": chars,
        "总token估算": tokens,
        "单次均值字符": round(chars / measured, 1) if measured else None,
        "单次均值token估算": round(tokens / measured, 1) if measured else None,
        "注入条目数": bucket["items"],
    }


def _slug_of(path):
    """从笔记路径取 slug(条目级统计统一用 slug)。"""
    name = (path or "").rsplit("/", 1)[-1]
    return name[:-3] if name.endswith(".md") else name


def collect(vault, hints_path=pathlib.Path(HINTS_LOG)):
    events = load_events(vault)
    hints = load_hints(hints_path)
    by_client = collections.defaultdict(_new_bucket)
    by_day = collections.defaultdict(_new_bucket)
    by_month = collections.defaultdict(_new_bucket)
    overall = _new_bucket()
    resident_top = collections.Counter()
    related_top = collections.Counter()

    year = ""
    for event in events:
        stamp = event.get("time", "")
        if len(stamp) >= 4 and stamp[:4].isdigit():
            year = stamp[:4]
    year = year or "2026"

    for event in events:
        client = event.get("client") or "unknown"
        resident = event.get("injection_kind") != "related"
        kind = "prime" if resident else "related"
        metrics = event.get("injection_metrics") or None
        day = (event.get("time") or "")[:10]
        for bucket in (by_client[client], by_day[day], by_month[day[:7]], overall):
            _hit(bucket, kind, metrics)
        for note in event.get("notes") or []:
            slug = _slug_of(note.get("path"))
            if resident:
                resident_top[slug] += 1
            else:
                related_top[slug] += 1

    for row in hints:
        client = row.get("client") or "unknown"
        kind = "prime" if row.get("kind") == "prime" else "related"
        metrics = None
        if row.get("chars") is not None:
            metrics = {"chars": row.get("chars"), "est_tokens": row.get("est_tokens"),
                       "items": row.get("items", 0)}
        stamp = (row.get("t") or "").split()[0]
        day = "%s-%s" % (year, stamp) if "-" in stamp else stamp
        for bucket in (by_client[client], by_day[day], by_month[day[:7]], overall):
            _hit(bucket, kind, metrics)
        if kind == "related":
            for slug in (row.get("direct") or []) + (row.get("typed") or []):
                related_top[slug] += 1

    return {
        "事件条数": len(events), "日志条数": len(hints),
        "by_client": {k: _row(v) for k, v in by_client.items()},
        "by_day": {k: _row(v) for k, v in sorted(by_day.items())},
        "by_month": {k: _row(v) for k, v in sorted(by_month.items())},
        "overall": _row(overall),
        "resident_top": resident_top, "related_top": related_top,
    }


def _table(title, mapping):
    keys = sorted(mapping, key=lambda k: (-mapping[k]["注入次数"], k))
    lines = ["", title]
    lines.append("  %-14s %5s %5s %7s %9s %10s %9s %11s" % (
        "分组", "注入", "prime", "related", "字符", "token估算", "均值字符", "均值token"))
    for key in keys:
        row = mapping[key]
        lines.append("  %-14s %5d %5d %7d %9d %10d %9s %11s" % (
            key[:14], row["注入次数"], row["prime"], row["related"],
            row["总字符"], row["总token估算"],
            row["单次均值字符"] if row["单次均值字符"] is not None else "-",
            row["单次均值token估算"] if row["单次均值token估算"] is not None else "-"))
    return lines


def main():
    parser = argparse.ArgumentParser(description="注入量离线汇总")
    parser.add_argument("--vault", default="", help="库根路径(默认 MEMORY_VAULT_ROOT 或真实库)")
    parser.add_argument("--hints", default=HINTS_LOG, help="hook 注入日志路径")
    parser.add_argument("--top", type=int, default=10, help="Top N 条目条数(默认 10)")
    parser.add_argument("--json", action="store_true", help="输出 JSON")
    args = parser.parse_args()

    vault = _vault_root(args.vault)
    if vault is None:
        print("error: 无法确定库根:请用 --vault <路径> 指定,或设置 MEMORY_VAULT_ROOT。", file=sys.stderr)
        return 2
    data = collect(vault, pathlib.Path(args.hints))

    if args.json:
        payload = dict(data)
        payload["resident_top"] = dict(data["resident_top"].most_common(args.top))
        payload["related_top"] = dict(data["related_top"].most_common(args.top))
        print(json.dumps(payload, ensure_ascii=False, indent=1))
        return

    overall = data["overall"]
    print("注入量基线(来源:%s + %s)" % (vault / ".memory-runtime" / "events", args.hints))
    print("token 估算口径:%s(CJK 1 字≈1 token,其余 4 字符≈1 token;估算,非精确 tokenize)" % im.TOKEN_ESTIMATE_METHOD)
    print("记录来源:事件流 %d 条注入 + hook 日志 %d 条注入记录" % (data["事件条数"], data["日志条数"]))
    print("总览:注入 %d 次(prime %d / related %d);已计量 %d 次、未计量 %d 次;合计 %d 字符 ≈ %d token" % (
        overall["注入次数"], overall["prime"], overall["related"], overall["已计量次数"],
        overall["未计量次数"], overall["总字符"], overall["总token估算"]))

    for line in _table("按 client(= harness 来源,MEMORY_CLIENT):", data["by_client"]):
        print(line)
    for line in _table("按天:", data["by_day"]):
        print(line)
    for line in _table("按月:", data["by_month"]):
        print(line)

    print("\nTop %d 被注入条目 —— 常驻偏好条(开工注入):" % args.top)
    for slug, count in data["resident_top"].most_common(args.top):
        print("  %4d 次  %s" % (count, slug))
    print("\nTop %d 被注入条目 —— 召回命中笔记(按需注入):" % args.top)
    for slug, count in data["related_top"].most_common(args.top):
        print("  %4d 次  %s" % (count, slug))

    unknown = sum(1 for k, v in data["by_client"].items() if k == "unknown")
    print("\n归因缺口:client=unknown 的注入 %d 次(共 %d 次),无法按 harness 拆分——"
          "各 harness 的 hook 命令大多没带 MEMORY_CLIENT。" % (unknown, overall["注入次数"]))
    print("未计量历史记录不带 chars/est_tokens 字段,本报表不为其反推数值。")


if __name__ == "__main__":
    sys.exit(main() or 0)
