#!/usr/bin/env python3
"""Local dashboard snapshot: Markdown metadata + committed Git history + operation events.

No model calls, network requests, or imports of third-party Python libraries.
"""
import argparse
import contextlib
from collections import Counter
import datetime as dt
import hashlib
import json
import math
import os
import pathlib
import plistlib
import re
import subprocess
import sys
import time

sys.path.insert(0, str(pathlib.Path(__file__).absolute().parent))
import memory_engine as e


def events():
    records, malformed = [], 0
    for path in sorted((e.root("vault") / ".memory-runtime/events").glob("*.jsonl")):
        with path.open(encoding="utf-8") as stream:
            for line in stream:
                try:
                    value = json.loads(line)
                    if value.get("v") != 1:
                        continue
                    if (value.get("operation") not in ("recall", "read", "remember", "link", "inject")
                            or value.get("status") not in ("ok", "error", "not_found") or not isinstance(value.get("notes"), list)
                            or not isinstance(value.get("client"), str)
                            or not isinstance(value.get("duration_ms"), (int, float))
                            or not math.isfinite(value["duration_ms"]) or value["duration_ms"] < 0):
                        raise ValueError("invalid event")
                    for ref in value["notes"]:
                        if not isinstance(ref, dict) or not isinstance(ref.get("path"), str) or ref.get("store") not in e.DEFAULT_ROOTS:
                            raise ValueError("invalid note reference")
                    for key in ("id", "request_id", "session_id"):
                        if value.get(key) is not None and not isinstance(value[key], str):
                            raise ValueError("invalid identifier")
                    dt.datetime.fromisoformat(value["time"])
                    records.append(value)
                except (ValueError, TypeError, KeyError, AttributeError):
                    malformed += 1
    unique, seen_requests, seen_ids = [], set(), set()
    for event in sorted(records, key=lambda event: event["time"]):
        request = (event["client"], event.get("session_id"), event.get("request_id"), event["operation"])
        if ((event.get("id") and event["id"] in seen_ids)
                or (event.get("request_id") and request in seen_requests)):
            continue
        if event.get("id"):
            seen_ids.add(event["id"])
        if event.get("request_id"):
            seen_requests.add(request)
        # Older producers may repeat the same note in one result.
        refs = {(ref["store"], ref["path"]): ref for ref in event["notes"]}
        event["notes"] = list(refs.values())
        unique.append(event)
    return unique, malformed


def git(*args):
    return subprocess.run(["git", "-C", str(e.root("vault")), "-c", "core.quotepath=false", *args],
                          capture_output=True, text=True, timeout=30, check=True,
                          env=dict(os.environ, GIT_OPTIONAL_LOCKS="0")).stdout


def git_history(paths):
    result = {"available": False, "commits": 0, "file_changes": 0, "history": [], "dirty": []}
    histories = {path: [] for path in paths}
    try:
        git("rev-parse", "--show-toplevel")
        result["available"] = True
        try:
            log = git("log", "--format=%x1e%H%x00%cI", "--name-only", "-z", "--no-renames", "--", *e.FOLDERS)
        except subprocess.CalledProcessError:
            git("rev-parse", "--verify", "HEAD")  # An actual log failure must not look like empty history.
            raise
        for record in log.split("\x1e"):
            if not record.strip():
                continue
            fields = record.split("\0")
            sha, date = fields[:2]
            changed = [path.lstrip("\n") for path in fields[2:] if path.lstrip("\n") in paths]
            if not changed:
                continue
            commit = {"sha": sha, "time": date.strip(), "paths": changed}
            result["history"].append(commit)
            for path in changed:
                histories[path].append({"sha": sha, "time": date.strip()})
        result["commits"] = len(result["history"])
        result["file_changes"] = sum(len(row["paths"]) for row in result["history"])
        status = git("status", "--porcelain=v1", "-z", "--untracked-files=all", "--", *e.FOLDERS)
        parts, index = status.split("\0"), 0
        while index < len(parts):
            entry = parts[index]
            index += 1
            if not entry:
                continue
            if entry[3:] in paths:
                result["dirty"].append(entry[3:])
            if "R" in entry[:2] or "C" in entry[:2]:
                index += 1
    except (OSError, subprocess.SubprocessError):
        result["available"] = False
    return result, histories


def collect():
    notes = [n for n in e.notes("vault") if n.folder in e.FOLDERS]
    rows = []
    for note in notes:
        rows.append({"path": note.path.relative_to(e.root("vault")).as_posix(),
                     "title": note.title, "slug": note.slug, "description": note.description,
                     "folder": note.folder, "tags": note.tags(), "source": note.source(),
                     "updated": e.fm_scalar(note.fm, "updated", "created", "date") or "",
                     "mtime": dt.datetime.fromtimestamp(note.path.stat().st_mtime).astimezone().isoformat(timespec="seconds"),
                     "state": "superseded" if note.superseded() else "expired" if note.expired() else "active",
                     "recalls": 0, "reads": 0, "writes": 0, "last_recall": None,
                     "read_levels": {"L0": 0, "L1": 0, "L2": 0, "unknown": 0},
                     "sessions": 0, "unattributed_accesses": 0, "injections": 0})
    by_path = {row["path"]: row for row in rows}
    history, histories = git_history(set(by_path))
    records, malformed = events()
    usage = {"since": records[0]["time"] if records else None, "recalls": 0, "empty_recalls": 0,
             "reads": 0, "read_requests": 0, "read_misses": 0, "recall_errors": 0,
             "returned_notes": 0, "sessions": 0, "unattributed_accesses": 0,
             "injections": 0, "injected_notes": 0,
             "read_levels": {"L0": 0, "L1": 0, "L2": 0, "unknown": 0},
             "writes": 0, "errors": 0, "p95_ms": None, "clients": {}}
    clients, daily, latencies = Counter(), {}, []
    sessions, note_sessions = set(), {path: set() for path in by_path}
    for event in records:
        day = event["time"][:10]
        bucket = daily.setdefault(day, {"recalls": 0, "changes": 0, "reads": 0})
        op, ok = event["operation"], event["status"] == "ok"
        clients[event["client"]] += 1
        if event["status"] == "error":
            usage["errors"] += 1
        if op == "recall":
            usage["recalls"] += 1
            bucket["recalls"] += 1
            usage["recall_errors"] += event["status"] == "error"
            if ok:
                latencies.append(event["duration_ms"])
                usage["empty_recalls"] += not event["notes"]
                usage["returned_notes"] += len(event["notes"])
        level = event.get("level")
        level = level if level in ("L0", "L1", "L2") else "unknown"
        if op == "read":
            usage["read_requests"] += 1
            if ok and event["notes"]:
                usage["reads"] += 1
                usage["read_levels"][level] += 1
                bucket["reads"] += 1
            elif event["status"] == "not_found" or (ok and not event["notes"]):
                usage["read_misses"] += 1
        if op == "inject" and ok:
            usage["injections"] += 1
            usage["injected_notes"] += len(event["notes"])
        session = (event["client"], event["session_id"]) if event.get("session_id") else None
        accessed = ok and op in ("read", "recall") and bool(event["notes"])
        if accessed:
            if session:
                sessions.add(session)
            else:
                usage["unattributed_accesses"] += 1
        written = ok and not event.get("dry_run") and event.get("action") in ("created", "appended", "linked")
        usage["writes"] += bool(written)
        for ref in event["notes"]:
            row = by_path.get(ref["path"]) if ref["store"] == "vault" else None
            if row is None or not ok:
                continue
            if op == "recall":
                row["recalls"] += 1
                row["last_recall"] = event["time"]
            elif op == "read":
                row["reads"] += 1
                row["read_levels"][level] += 1
            elif op == "inject":
                row["injections"] += 1
            elif written:
                row["writes"] += 1
            if accessed:
                if session:
                    note_sessions[row["path"]].add(session)
                else:
                    row["unattributed_accesses"] += 1
    for commit in history["history"]:
        day = commit["time"][:10]
        daily.setdefault(day, {"recalls": 0, "changes": 0, "reads": 0})["changes"] += len(commit["paths"])
    for row in rows:
        row["sessions"] = len(note_sessions[row["path"]])
        row["history"] = histories[row["path"]][:30]
        row["changes"] = len(histories[row["path"]]) if history["available"] else None
        row["uncommitted"] = row["path"] in history["dirty"]
    usage["clients"] = dict(clients)
    usage["sessions"] = len(sessions)
    if latencies:
        usage["p95_ms"] = sorted(latencies)[math.ceil(len(latencies) * .95) - 1]
    health = e.doctor("vault")
    return {"v": 1, "generated_at": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
            "vault": e.root("vault").name, "total": len(rows), "notes": rows,
            "folders": dict(Counter(row["folder"] for row in rows)),
            "usage": usage, "daily": daily, "git": history, "malformed_events": malformed,
            "events": list(reversed(records[-100:])),
            "health": {key: len(health[key]) for key in ("broken_links", "expired", "superseded", "missing_frontmatter", "orphans", "low_vitality")},
            "low_vitality_notes": [
                {"slug": x["slug"], "folder": x["folder"], "score": x["score"], "idle_days": x["idle_days"], "access_count": x["access_count"]}
                for x in health["low_vitality"][:15]
            ]}


def render_html(snapshot):
    data = json.dumps(snapshot, ensure_ascii=False, separators=(",", ":"))
    # JSON is data, never HTML: metadata must not be able to close the script tag.
    data = data.replace("&", "\\u0026").replace("<", "\\u003c").replace(">", "\\u003e")
    return _HTML.replace("__DASHBOARD_DATA__", data)


_HTML = r'''<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>记忆交互看板</title>
<style>
:root{
  color-scheme:light dark;
  --bg:#fafafa; --surface:#ffffff; --surface-2:#f6f7f9; --hover:#f3f5f9;
  --line:#e4e6ea; --line-2:#eef0f3;
  --ink:#0c0e12; --ink-2:#262a31; --muted:#6a7280; --faint:#9aa1ab;
  --accent:#2b5fd9; --accent-soft:#eef3fd;
  --warn:#b45309; --ok:#15803d; --bad:#b91c1c;
  --heat0:#e9edf4; --heat1:#c5d3ee; --heat2:#93aee6; --heat3:#5b83d6; --heat4:#2b5fd9;
  --radius:10px;
  --mono:ui-monospace,SFMono-Regular,"SF Mono",Menlo,Consolas,monospace;
}
@media (prefers-color-scheme:dark){
  :root:not([data-theme="light"]){
    --bg:#0b0c0f; --surface:#111317; --surface-2:#16181d; --hover:#151921;
    --line:#23262d; --line-2:#1b1e24;
    --ink:#eceef2; --ink-2:#c9ced6; --muted:#8a919c; --faint:#5f6671;
    --accent:#7da2f7; --accent-soft:#162033;
    --warn:#e0a06a; --ok:#6fbf8f; --bad:#f08c8c;
    --heat0:#1a1f2b; --heat1:#24304d; --heat2:#33508c; --heat3:#4c74c9; --heat4:#7da2f7;
  }
}
:root[data-theme="dark"]{
  --bg:#0b0c0f; --surface:#111317; --surface-2:#16181d; --hover:#151921;
  --line:#23262d; --line-2:#1b1e24;
  --ink:#eceef2; --ink-2:#c9ced6; --muted:#8a919c; --faint:#5f6671;
  --accent:#7da2f7; --accent-soft:#162033;
  --warn:#e0a06a; --ok:#6fbf8f; --bad:#f08c8c;
  --heat0:#1a1f2b; --heat1:#24304d; --heat2:#33508c; --heat3:#4c74c9; --heat4:#7da2f7;
}
*{box-sizing:border-box}
html{-webkit-text-size-adjust:100%}
body{margin:0;background:var(--bg);color:var(--ink);
  font:14px/1.6 -apple-system,BlinkMacSystemFont,"PingFang SC","Hiragino Sans GB","Microsoft YaHei",sans-serif;
  -webkit-font-smoothing:antialiased}
main{max-width:1160px;margin:auto;padding:34px 24px 44px}
h1,h2,h3,p{margin:0}
h1{font-size:26px;line-height:1.3;font-weight:600;letter-spacing:-.01em}
h2{font-size:14px;font-weight:600;letter-spacing:.01em}
h3{font-size:11.5px;font-weight:500;letter-spacing:.08em;color:var(--faint);margin-bottom:10px}
small,.muted{color:var(--muted)}
small{font-size:12px}
a{color:inherit;text-decoration:none}
a:hover{color:var(--accent);text-decoration:underline;text-underline-offset:3px}
button,input,select{font:inherit;color:inherit}
button,select{cursor:pointer}
:focus-visible{outline:1.5px solid var(--accent);outline-offset:2px}

/* 报头 */
.masthead{display:flex;justify-content:space-between;align-items:flex-end;gap:20px;flex-wrap:wrap;margin-bottom:24px}
.kicker{font-size:11.5px;letter-spacing:.16em;color:var(--accent);margin-bottom:8px}
.mast-meta{margin-top:6px;font-size:12.5px;color:var(--muted);font-variant-numeric:tabular-nums}
.mast-links{display:flex;gap:20px;align-items:center;font-size:13px;color:var(--muted)}
.mast-links .primary{color:var(--ink);font-weight:500}
.linkbtn{background:none;border:0;padding:0;font-size:13px;color:var(--muted)}
.linkbtn:hover{color:var(--accent)}

/* 视图切换 */
.tabs{display:flex;gap:24px;border-bottom:1px solid var(--line);margin-bottom:22px;overflow-x:auto}
.tab{background:none;border:0;border-bottom:2px solid transparent;margin-bottom:-1px;padding:0 0 11px;
  font-size:13px;color:var(--muted);white-space:nowrap;transition:color .15s,border-color .15s}
.tab:hover{color:var(--ink)}
.tab[aria-pressed="true"]{color:var(--accent);border-bottom-color:var(--accent);font-weight:500}
main[data-view="overview"] [data-tab]:not([data-tab~="overview"]),
main[data-view="activity"] [data-tab]:not([data-tab~="activity"]),
main[data-view="notes"] [data-tab]:not([data-tab~="notes"]),
main[data-view="feed"] [data-tab]:not([data-tab~="feed"]){display:none}

/* 面板 */
.panel{background:var(--surface);border:1px solid var(--line);border-radius:var(--radius);padding:20px 22px}
.panel + .panel,.split,.metrics,.tiles{margin-bottom:18px}
.panel-head{display:flex;align-items:baseline;justify-content:space-between;gap:12px;flex-wrap:wrap;margin-bottom:16px}
.panel-head .sub{font-size:12px;color:var(--faint)}
.split{display:grid;grid-template-columns:1fr 1fr;gap:18px}
.split.top{align-items:start}
.split > .panel{margin-bottom:0}
.cols{display:grid;grid-template-columns:1fr 1fr;gap:28px}

/* 指标 */
.metrics{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));background:var(--surface);
  border:1px solid var(--line);border-radius:var(--radius);overflow:hidden}
.metric{padding:18px 20px 17px;border-left:1px solid var(--line-2);min-width:0}
.metric:first-child{border-left:0}
.metric .label{display:block;font-size:12px;color:var(--muted);letter-spacing:.02em}
.metric strong{display:block;font-size:33px;line-height:1.3;font-weight:600;letter-spacing:-.025em;
  font-variant-numeric:tabular-nums;margin-top:2px}
.metric small{display:block;margin-top:3px;font-size:12px;color:var(--faint)}

/* 分类导航 */
.tiles{display:grid;grid-template-columns:repeat(5,minmax(0,1fr));background:var(--surface);
  border:1px solid var(--line);border-radius:var(--radius);overflow:hidden}
.tile{display:flex;flex-direction:column;gap:1px;padding:15px 18px 16px;border-left:1px solid var(--line-2);
  color:var(--ink);min-width:0;transition:background .15s}
.tile:first-child{border-left:0}
.tile:hover{background:var(--hover);text-decoration:none;color:var(--ink)}
.tile .idx{font:11px/1.4 var(--mono);color:var(--faint)}
.tile .name{font-size:13px;color:var(--muted);margin-top:6px}
.tile strong{font-size:25px;line-height:1.3;font-weight:600;letter-spacing:-.02em;font-variant-numeric:tabular-nums}
.tile .foot{display:flex;justify-content:space-between;align-items:baseline;gap:8px;font-size:12px;color:var(--faint)}
.tile .go{color:var(--muted);transition:color .15s,transform .15s}
.tile:hover .go{color:var(--accent);transform:translateX(2px)}

/* 热力图 */
.seg{display:flex;gap:18px}
.seg button{background:none;border:0;border-bottom:1.5px solid transparent;padding:0 0 3px;font-size:12.5px;color:var(--muted)}
.seg button:hover{color:var(--ink)}
.seg button[aria-pressed="true"]{color:var(--accent);border-bottom-color:var(--accent)}
.heat-scroll{overflow-x:auto;padding-bottom:4px}
.heat-wrap{display:flex;gap:8px;align-items:flex-start;min-width:700px}
.heat-days{display:flex;flex-direction:column;gap:2px;margin-top:21px;font-size:10px;line-height:12px;color:var(--faint)}
.heat-days span{height:12px}
.heat-body{flex:1;min-width:0}
.heat,.heat-months{display:flex;gap:2px}
.heat-months{margin-bottom:6px}
.week{display:flex;flex-direction:column;gap:2px;flex:1;min-width:0}
.month{flex:1;min-width:0;height:15px;position:relative;font:11px/1.4 var(--mono);color:var(--faint)}
.month > span{position:absolute;left:0;top:0;white-space:nowrap}
.month.tail > span{left:auto;right:0}
.day{padding:0;border:0;border-radius:2px;width:100%;height:12px;background:var(--heat0);transition:transform .12s}
.day[data-level="1"]{background:var(--heat1)}
.day[data-level="2"]{background:var(--heat2)}
.day[data-level="3"]{background:var(--heat3)}
.day[data-level="4"]{background:var(--heat4)}
.day:hover{transform:scale(1.3)}
.day[aria-pressed="true"]{outline:1.5px solid var(--ink);outline-offset:1px}
.activity-foot{display:flex;justify-content:space-between;align-items:center;gap:12px;flex-wrap:wrap;
  margin-top:14px;font-size:12px;color:var(--muted);font-variant-numeric:tabular-nums}
.legend{display:inline-flex;align-items:center;gap:3px;color:var(--faint)}
.legend i{width:10px;height:10px;border-radius:2px;display:inline-block}
.notice{margin-top:12px;font-size:12.5px;color:var(--muted);border-top:1px solid var(--line-2);padding-top:12px}

/* 分布条 */
.bars{display:flex;flex-direction:column;gap:2px}
.bar-row{display:grid;grid-template-columns:92px 1fr 84px;align-items:center;gap:14px;width:100%;
  text-align:left;background:none;border:0;border-radius:6px;padding:6px 8px;margin:0 -8px;transition:background .15s}
.bar-row:hover{background:var(--hover)}
.bar-row[aria-pressed="true"]{background:var(--accent-soft)}
.bar-row[aria-pressed="true"] .name{color:var(--accent);font-weight:600}
.bar-row .name{font-size:13px;color:var(--ink-2);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.bar-row .track{height:3px;background:var(--line-2)}
.bar-row .fill{height:100%;background:var(--accent);width:0;transition:width .7s cubic-bezier(.2,.7,.2,1)}
.bar-row .num{text-align:right;font-size:12px;color:var(--faint);font-variant-numeric:tabular-nums;white-space:nowrap}
.bar-row .num b{color:var(--ink);font-weight:600;font-size:13px}

/* 键值 */
.kv{display:flex;flex-wrap:wrap;gap:10px 26px}
.kv span{font-size:12.5px;color:var(--muted);display:inline-flex;align-items:center;gap:7px}
.kv b{color:var(--ink);font-weight:600;font-variant-numeric:tabular-nums}
.dot{width:6px;height:6px;border-radius:50%;background:var(--faint);display:inline-block;flex:none}
.dot.ok{background:var(--ok)} .dot.warn{background:var(--warn)} .dot.bad{background:var(--bad)}

/* 工具栏 */
.toolbar{display:flex;gap:10px;flex-wrap:wrap;align-items:center;margin-bottom:12px}
.toolbar input,.toolbar select{border:1px solid var(--line);border-radius:8px;background:var(--surface);padding:7px 11px;font-size:13px}
.toolbar input{flex:1 1 220px;min-width:160px}
.toolbar input:focus,.toolbar select:focus{border-color:var(--accent);outline:none}
.toolbar kbd{font:11px var(--mono);color:var(--faint);border:1px solid var(--line);border-radius:4px;padding:0 4px;margin-left:6px}
#clear-filters[hidden],#active-filters[hidden]{display:none}
.active-filters{display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin-bottom:12px;font-size:12px;color:var(--faint)}
.fchip{background:none;border:1px solid var(--line);border-radius:6px;padding:2px 9px;font-size:12px;color:var(--accent)}
.fchip:hover{border-color:var(--accent)}
.fchip span{color:var(--faint);margin-left:4px}
.tagbar{display:flex;gap:6px 16px;flex-wrap:wrap;align-items:baseline;margin-bottom:16px;font-size:12.5px}
.tagbar .hint{color:var(--faint);font-size:12px}
.tagchip{background:none;border:0;border-bottom:1px solid transparent;padding:0 0 1px;font-size:12.5px;color:var(--muted)}
.tagchip:hover{color:var(--ink)}
.tagchip[aria-pressed="true"]{color:var(--accent);border-bottom-color:var(--accent)}
.tagchip b{font-weight:400;color:var(--faint);margin-left:4px;font-variant-numeric:tabular-nums}

/* 表格 */
.table-scroll{max-height:640px;overflow:auto}
table{width:100%;border-collapse:collapse;min-width:920px}
thead th{position:sticky;top:0;z-index:1;background:var(--surface);border-bottom:1px solid var(--line);
  font-size:11.5px;font-weight:500;letter-spacing:.06em;color:var(--faint);text-align:left;padding:0 12px 9px;white-space:nowrap}
thead th:first-child{padding-left:0}
thead th[data-sort]{cursor:pointer;user-select:none}
thead th[data-sort]:hover{color:var(--ink)}
thead th[data-sort][data-dir]{color:var(--accent)}
thead th[data-sort]::after{content:"";margin-left:4px}
thead th[data-sort][data-dir="desc"]::after{content:"↓"}
thead th[data-sort][data-dir="asc"]::after{content:"↑"}
tbody td{padding:13px 12px;border-bottom:1px solid var(--line-2);vertical-align:top;font-size:13px}
tbody td:first-child{padding-left:0}
tbody tr:last-child td{border-bottom:0}
tbody tr:hover{background:var(--hover)}
td.num,th.num{text-align:right;font-variant-numeric:tabular-nums;white-space:nowrap}
td .title{font-weight:500}
td .desc{display:-webkit-box;-webkit-box-orient:vertical;-webkit-line-clamp:2;overflow:hidden;
  color:var(--muted);font-size:12.5px;margin-top:2px;max-width:58ch;line-height:1.55}
td .mini{display:flex;gap:10px;flex-wrap:wrap;margin-top:6px;font-size:11.5px;color:var(--faint)}
td .plain{color:var(--muted);white-space:nowrap}
td .state{display:inline-flex;align-items:center;gap:7px;white-space:nowrap;color:var(--muted)}
.empty{padding:30px 0;text-align:center;color:var(--faint);font-size:13px}
.empty .linkbtn{margin-top:8px;color:var(--accent)}
.table-foot{margin-top:12px;font-size:12px;color:var(--faint)}

/* 动态列表 */
.feed{display:flex;flex-direction:column}
.feed-item{display:flex;justify-content:space-between;align-items:flex-start;gap:16px;padding:11px 0;border-bottom:1px solid var(--line-2)}
.feed-item:first-child{padding-top:0}
.feed-item:last-child{border-bottom:0;padding-bottom:0}
.feed-item .line{font-size:13px}
.feed-item .line code{font:12px var(--mono);color:var(--ink-2);background:none;border:0;padding:0}
.feed-item .meta{font:12px/1.7 var(--mono);color:var(--faint);white-space:nowrap;font-variant-numeric:tabular-nums}
.feed-item .refs{margin-top:3px;display:flex;flex-direction:column;gap:1px;font-size:12.5px;color:var(--muted)}
.feed > .empty{margin:auto 0;border:0}

details{margin-top:22px;border-top:1px solid var(--line);padding-top:14px}
summary{cursor:pointer;font-size:13px;color:var(--muted)}
summary:hover{color:var(--ink)}
details p{margin-top:10px;color:var(--muted);font-size:12.5px;max-width:76ch}
code{font:12px var(--mono);background:var(--surface-2);border:1px solid var(--line-2);border-radius:5px;padding:1px 5px}
noscript{display:block;margin-top:16px;color:var(--bad)}

.static *{animation:none !important;transition:none !important}
@media (prefers-reduced-motion:reduce){*{animation:none !important;transition:none !important}}

@media (max-width:900px){
  .tiles{grid-template-columns:repeat(3,minmax(0,1fr))}
  .tile:nth-child(4){border-left:0}
  .tile:nth-child(n+4){border-top:1px solid var(--line-2)}
  .metrics{grid-template-columns:repeat(2,minmax(0,1fr))}
  .metric:nth-child(3){border-left:0}
  .metric:nth-child(n+3){border-top:1px solid var(--line-2)}
  .split,.cols{grid-template-columns:1fr}
}
@media (max-width:560px){
  main{padding:22px 14px 30px}
  h1{font-size:22px}
  .tiles{grid-template-columns:repeat(2,minmax(0,1fr))}
  .panel{padding:16px}
  .metric{padding:14px 16px}
  .metric strong{font-size:27px}
}
</style>
</head>
<body>
<main id="app" data-view="all">
  <header class="masthead">
    <div>
      <p class="kicker">记忆库 · 运行观测</p>
      <h1>记忆交互看板</h1>
      <p class="mast-meta" id="snapshot-time"></p>
    </div>
    <nav class="mast-links" aria-label="入口">
      <a class="primary" id="index-link">Index</a>
      <a id="org-link">组织规则</a>
      <button class="linkbtn" id="theme-toggle" type="button" aria-label="切换深浅主题"></button>
    </nav>
  </header>

  <nav class="tabs" id="tabs" aria-label="看板视图"></nav>

  <section class="metrics" id="metrics" data-tab="overview" aria-label="关键指标"></section>
  <nav class="tiles" id="tiles" data-tab="overview" aria-label="分类导航"></nav>

  <section class="panel" data-tab="activity overview" aria-labelledby="activity-heading">
    <div class="panel-head">
      <h2 id="activity-heading">记忆活动</h2>
      <div class="seg" id="activity-controls" aria-label="活动类型"></div>
    </div>
    <div class="heat-scroll">
      <div class="heat-wrap">
        <div class="heat-days" aria-hidden="true"><span></span><span>一</span><span></span><span>三</span><span></span><span>五</span><span></span></div>
        <div class="heat-body">
          <div class="heat-months" id="heat-months"></div>
          <div class="heat" id="heatmap" aria-label="近一年每日活动"></div>
        </div>
      </div>
    </div>
    <div class="activity-foot">
      <span id="activity-info" role="status"></span>
      <span class="legend">少<i style="background:var(--heat0)"></i><i style="background:var(--heat1)"></i><i style="background:var(--heat2)"></i><i style="background:var(--heat3)"></i><i style="background:var(--heat4)"></i>多</span>
    </div>
    <p id="observation-note" class="notice"></p>
  </section>

  <div class="split" data-tab="overview">
    <section class="panel" aria-labelledby="folders-heading">
      <div class="panel-head"><h2 id="folders-heading">记忆分类</h2><span class="sub">点击筛选单篇</span></div>
      <div class="bars" id="folders"></div>
    </section>
    <section class="panel" aria-labelledby="origins-heading">
      <div class="panel-head"><h2 id="origins-heading">按来源</h2><span class="sub">按笔记 source 归一</span></div>
      <div class="bars" id="origins"></div>
    </section>
  </div>

  <section class="panel" data-tab="overview" aria-labelledby="health-heading">
    <div class="panel-head"><h2 id="health-heading">运行与健康</h2><span class="sub">健康检查不代表内容语义正确</span></div>
    <div class="cols">
      <div><h3>运行</h3><div class="kv" id="usage-health"></div></div>
      <div><h3>健康</h3><div class="kv" id="health"></div></div>
    </div>
    <p class="notice" id="low-vitality-note" hidden></p>
    <p class="notice" id="clients"></p>
  </section>

  <section class="panel" data-tab="notes" aria-labelledby="notes-heading">
    <div class="panel-head">
      <h2 id="notes-heading">单篇记忆</h2>
      <span id="note-count" class="muted" role="status"></span>
    </div>
    <div class="toolbar">
      <input id="note-search" type="search" placeholder="搜索标题、简介或标签" aria-label="搜索记忆">
      <select id="folder-filter" aria-label="分类"><option value="">全部分类</option></select>
      <select id="origin-filter" aria-label="来源"><option value="">全部来源</option></select>
      <select id="note-sort" aria-label="排序">
        <option value="recalls">按召回次数</option>
        <option value="reads">按读取次数</option>
        <option value="sessions">按会话使用数</option>
        <option value="injections">按注入次数</option>
        <option value="writes">按写入次数</option>
        <option value="changes">按 Git 修改</option>
        <option value="mtime">按最近修改</option>
        <option value="updated">按更新时间</option>
        <option value="title">按名称</option>
      </select>
      <button class="linkbtn" id="clear-filters" type="button" hidden>清除筛选</button>
    </div>
    <div class="active-filters" id="active-filters" hidden></div>
    <div class="tagbar" id="tagbar"></div>
    <div class="table-scroll">
      <table>
        <thead><tr>
          <th data-sort="title">记忆 / 简介</th><th>分类</th><th>来源</th>
          <th class="num" data-sort="recalls">被召回</th><th class="num" data-sort="reads">引擎读取</th>
          <th class="num" data-sort="sessions">会话使用</th><th class="num" data-sort="injections">注入</th>
          <th class="num" data-sort="writes">写入</th><th class="num" data-sort="changes">Git 修改</th>
          <th data-sort="mtime">最近修改</th><th>状态</th>
        </tr></thead>
        <tbody id="note-rows"></tbody>
      </table>
    </div>
    <div class="table-foot">读取细分为 L0 摘要 / L1 概览 / L2 正文。会话使用按单篇、客户端和会话去重，缺少会话 ID 的访问单列未归属。注入不计入召回或读取；被召回不代表采用。</div>
  </section>

  <div class="split top" data-tab="feed" style="margin-top:18px">
    <section class="panel"><div class="panel-head"><h2>最近调用</h2><span class="sub">最多 12 条</span></div><div class="feed" id="events"></div></section>
    <section class="panel"><div class="panel-head"><h2>Git 最近提交</h2><span class="sub">最多 10 条</span></div><div class="feed" id="commits"></div></section>
  </div>

  <details>
    <summary>统计口径与数据刷新</summary>
    <p>页面显示最近一次采集的快照。安装每日 08:00 自动刷新（系统本地时间）：<code>python3 meta/memory_cli.py dashboard --install-auto-refresh</code>；也可运行 <code>python3 meta/memory_cli.py dashboard</code> 手动更新。Obsidian 中的嵌入会随文件更新。搜索、筛选、排序、视图切换和图表交互只在本地运行，不调用模型。</p>
    <p>召回请求含失败，空召回和失败单列；单篇被召回按每次请求的返回笔记去重。读取只统计引擎实际找到文件的成功操作，L2 分段读取分别计数；未找到文件单列。旧事件缺少读取层级或会话 ID 时标为未知或未归属，不推测补齐。</p>
    <p>会话使用只统计成功召回或读取，常驻摘要注入单列。调用方应传入 session_id，或设置 MEMORY_SESSION_ID；不以 MCP 进程代表会话。同一请求的多层记录按 request_id 去重，新请求与重试必须使用新 ID。直接在编辑器或 shell 中读取不计入。</p>
    <p>写入跳过与 dry-run 不计入。使用事件从启用观测后累计，无法回填过去的调用。这里只计引擎访问，不能推断模型实际采用。</p>
    <p>Git 仅统计当前存在的记忆路径，不追踪重命名之前的路径。未提交表示当前工作区状态。健康检查不代表内容语义正确。「按来源」把笔记 frontmatter 的 source 归一为 Agent 名称，与旧版 Bases 看板口径一致。</p>
    <p>本页包含笔记标题、简介、路径和使用统计，请按 vault 内容的同等范围保管。</p>
  </details>
  <noscript>请启用 Embed HTML 插件的脚本支持。</noscript>
</main>
<script id="dashboard-data" type="application/json">__DASHBOARD_DATA__</script>
<script>
(() => {
'use strict';
const d = JSON.parse(document.getElementById('dashboard-data').textContent);
const $ = id => document.getElementById(id);
const root = document.documentElement;
if (/[?&#]static\b/.test(location.href)) root.classList.add('static');

const names = {Entities:'语义', Patterns:'程序', Mistakes:'踩坑', Decisions:'决策', Sessions:'情景'};
const folderOrder = ['Entities','Patterns','Mistakes','Decisions','Sessions'];
const el = (tag, text, cls) => { const n = document.createElement(tag); if (text != null) n.textContent = text; if (cls) n.className = cls; return n; };
const uri = path => 'obsidian://open?vault=' + encodeURIComponent(d.vault) + '&file=' + encodeURIComponent(path);
const searchUri = folder => 'obsidian://search?query=' + encodeURIComponent('path:"' + folder + '"');
const link = (path, title, cls) => { const a = el('a', title, cls); a.href = uri(path); return a; };
const value = x => x == null ? '未知' : String(x);
const today = new Date(d.generated_at.slice(0, 10) + 'T12:00:00Z');
const dayDiff = iso => iso ? Math.round((today - new Date(iso.slice(0, 10) + 'T12:00:00Z')) / 86400000) : null;
const relative = iso => {
  const n = dayDiff(iso);
  if (n == null) return '未知';
  if (n <= 0) return '今天';
  if (n === 1) return '昨天';
  if (n < 30) return n + ' 天前';
  return Math.round(n / 30) + ' 个月前';
};
const originOf = source => {
  const s = (source || '').toLowerCase();
  if (s.includes('antigravity')) return 'Antigravity';
  if (s.includes('codex')) return 'Codex';
  if (s.includes('codebuddy')) return 'CodeBuddy';
  if (s.includes('workbuddy')) return 'WorkBuddy';
  if (s.includes('mcode') || s.includes('.minimax/')) return 'MCode';
  if (s.includes('zcode') || s.includes('.zcode/')) return 'ZCode';
  return '其他';
};
for (const note of d.notes) note.origin = originOf(note.source);

/* 报头 */
$('snapshot-time').textContent = d.vault + ' · 快照 ' + d.generated_at.replace('T', ' ').slice(0, 16);
$('index-link').href = uri('Index.md');
$('org-link').href = uri('meta/vault-organization.md');

/* 主题：跟随系统，可手动覆盖 */
const toggle = $('theme-toggle');
const isDark = () => root.dataset.theme ? root.dataset.theme === 'dark' : matchMedia('(prefers-color-scheme: dark)').matches;
const syncTheme = () => { toggle.textContent = isDark() ? '浅色' : '深色'; };
toggle.addEventListener('click', () => { root.dataset.theme = isDark() ? 'light' : 'dark'; syncTheme(); });
syncTheme();

/* 视图切换 */
const views = [['all','全部'],['overview','总览'],['activity','活动'],['notes','单篇'],['feed','动态']];
for (const [key, label] of views) {
  const b = el('button', label, 'tab');
  b.type = 'button';
  b.dataset.key = key;
  b.setAttribute('aria-pressed', String(key === 'all'));
  b.addEventListener('click', () => {
    $('app').dataset.view = key;
    for (const other of $('tabs').children) other.setAttribute('aria-pressed', String(other === b));
  });
  $('tabs').append(b);
}

/* 指标 */
const metricData = [
  ['记忆总数', d.total, '五类记忆文件'],
  ['召回请求', d.usage.recalls, d.usage.since ? '含空结果与失败' : '尚无使用事件'],
  ['Git 文件修改', d.git.available ? d.git.file_changes : null, d.git.available ? d.git.commits + ' 次相关提交' : 'Git 历史不可用'],
  ['未提交记忆', d.git.available ? d.git.dirty.length : null, '当前工作区状态']
];
for (const [label, n, hint] of metricData) {
  const box = el('div', null, 'metric');
  box.append(el('span', label, 'label'), el('strong', value(n)), el('small', hint));
  $('metrics').append(box);
}

/* 分类导航 */
const total = Math.max(1, d.total);
folderOrder.forEach((folder, index) => {
  const n = d.folders[folder] || 0;
  const tile = el('a', null, 'tile');
  tile.href = searchUri(folder);
  tile.title = '在 Obsidian 搜索 ' + folder;
  const foot = el('div', null, 'foot');
  foot.append(el('span', Math.round(n / total * 100) + '% · ' + folder), el('span', '查看 →', 'go'));
  tile.append(el('span', String(index + 1).padStart(2, '0'), 'idx'), el('span', names[folder], 'name'), el('strong', String(n)), foot);
  $('tiles').append(tile);
});

/* 活动热力图 */
let activity = 'all';
const activityNames = {all:'全部', changes:'Git 修改', recalls:'召回', reads:'读取'};
const count = v => activity === 'all' ? v.changes + v.recalls + v.reads : v[activity];
function heatmap() {
  const host = $('heatmap'), months = $('heat-months');
  host.replaceChildren(); months.replaceChildren();
  for (const b of $('activity-controls').children) b.setAttribute('aria-pressed', String(b.dataset.key === activity));
  const end = new Date(d.generated_at.slice(0, 10) + 'T12:00:00Z');
  const start = new Date(end);
  start.setUTCDate(start.getUTCDate() - 364);
  start.setUTCDate(start.getUTCDate() - start.getUTCDay());
  const days = [];
  for (let date = new Date(start); date <= end; date.setUTCDate(date.getUTCDate() + 1)) {
    const day = date.toISOString().slice(0, 10);
    const v = d.daily[day] || {changes:0, recalls:0, reads:0};
    days.push([day, v, count(v)]);
  }
  const weeks = [];
  for (let i = 0; i < days.length; i += 7) weeks.push(days.slice(i, i + 7));
  const max = Math.max(1, ...days.map(x => x[2]));
  const sum = days.reduce((n, x) => n + x[2], 0);
  const label = ([day, v]) => day + '：Git 修改 ' + v.changes + '，召回 ' + v.recalls + '，读取 ' + v.reads;
  let lastMonth = '';
  weeks.forEach((week, index) => {
    const col = el('div', null, 'week');
    for (const item of week) {
      const b = el('button', null, 'day');
      b.type = 'button';
      b.dataset.level = item[2] === 0 ? '0' : String(Math.min(4, Math.ceil(item[2] / max * 4)));
      b.title = label(item);
      b.setAttribute('aria-label', label(item));
      b.setAttribute('aria-pressed', 'false');
      b.addEventListener('click', () => {
        for (const other of host.querySelectorAll('.day')) other.setAttribute('aria-pressed', 'false');
        b.setAttribute('aria-pressed', 'true');
        $('activity-info').textContent = label(item);
      });
      col.append(b);
    }
    host.append(col);
    const month = week[0][0].slice(0, 7);
    const monthLabel = el('span', null, index >= weeks.length - 2 ? 'month tail' : 'month');
    monthLabel.append(el('span', month !== lastMonth ? Number(month.slice(5)) + ' 月' : ''));
    months.append(monthLabel);
    lastMonth = month;
  });
  $('activity-info').textContent = days[0][0] + ' 至 ' + d.generated_at.slice(0, 10) + ' · ' + activityNames[activity] + ' ' + sum + ' 次';
}
for (const [key, label] of Object.entries(activityNames)) {
  const b = el('button', label);
  b.type = 'button';
  b.dataset.key = key;
  b.addEventListener('click', () => { activity = key; heatmap(); });
  $('activity-controls').append(b);
}
heatmap();
$('observation-note').textContent = d.usage.since
  ? '使用事件起于 ' + d.usage.since.replace('T', ' ') + '。'
  : '尚无使用事件。图中 Git 历史已回填，召回与读取将在引擎产生调用后累计。';
if (d.malformed_events) $('observation-note').append(' 已跳过 ' + d.malformed_events + ' 条损坏事件。');

/* 分布条：分类与来源 */
const state = {q:'', folder:'', origin:'', tag:'', sort:'recalls', asc:false};
const notesPanel = document.querySelector('[data-tab="notes"]');
function bar(host, name, n, onPick, key) {
  const row = el('button', null, 'bar-row');
  row.type = 'button';
  row.dataset.key = key;
  row.setAttribute('aria-pressed', 'false');
  const track = el('div', null, 'track'), fill = el('div', null, 'fill');
  const width = (n / total * 100) + '%';
  fill.style.width = '0';
  requestAnimationFrame(() => requestAnimationFrame(() => { fill.style.width = width; }));
  track.append(fill);
  const num = el('span', null, 'num');
  num.append(el('b', String(n)), document.createTextNode(' · ' + Math.round(n / total * 100) + '%'));
  row.append(el('span', name, 'name'), track, num);
  row.addEventListener('click', () => onPick(key));
  host.append(row);
}
const originCounts = {};
for (const note of d.notes) originCounts[note.origin] = (originCounts[note.origin] || 0) + 1;
const originOrder = ['Antigravity','Codex','CodeBuddy','ZCode','WorkBuddy','MCode','其他'].filter(k => originCounts[k]);
for (const key of Object.keys(originCounts).sort((a, b) => originCounts[b] - originCounts[a])) if (!originOrder.includes(key)) originOrder.push(key);

function syncBars() {
  for (const row of $('folders').children) row.setAttribute('aria-pressed', String(row.dataset.key === state.folder));
  for (const row of $('origins').children) row.setAttribute('aria-pressed', String(row.dataset.key === state.origin));
}
function pickFolder(key) { state.folder = state.folder === key ? '' : key; $('folder-filter').value = state.folder; notes(); notesPanel.scrollIntoView({block:'nearest'}); }
function pickOrigin(key) { state.origin = state.origin === key ? '' : key; $('origin-filter').value = state.origin; notes(); notesPanel.scrollIntoView({block:'nearest'}); }

for (const folder of folderOrder) {
  const n = d.folders[folder] || 0;
  bar($('folders'), names[folder], n, pickFolder, folder);
  const option = el('option', names[folder] + ' (' + n + ')');
  option.value = folder;
  $('folder-filter').append(option);
}
for (const key of originOrder) {
  bar($('origins'), key, originCounts[key], pickOrigin, key);
  const option = el('option', key + ' (' + originCounts[key] + ')');
  option.value = key;
  $('origin-filter').append(option);
}

/* 运行与健康 */
function kv(host, name, text, dotClass) {
  const item = el('span');
  if (dotClass) item.append(el('i', null, 'dot ' + dotClass));
  item.append(document.createTextNode(name), el('b', text));
  host.append(item);
}
for (const [name, n] of [
  ['返回笔记', d.usage.returned_notes], ['读取请求', d.usage.read_requests], ['引擎读取', d.usage.reads],
  ['L0 摘要', d.usage.read_levels.L0], ['L1 概览', d.usage.read_levels.L1], ['L2 正文', d.usage.read_levels.L2],
  ['层级未知', d.usage.read_levels.unknown], ['读取未找到', d.usage.read_misses],
  ['已标识会话', d.usage.sessions], ['未归属访问', d.usage.unattributed_accesses],
  ['摘要注入', d.usage.injections], ['注入笔记', d.usage.injected_notes],
  ['写入', d.usage.writes], ['空召回', d.usage.empty_recalls], ['召回失败', d.usage.recall_errors],
  ['失败', d.usage.errors], ['召回 P95', d.usage.p95_ms == null ? '未知' : d.usage.p95_ms + ' ms']]) {
  kv($('usage-health'), name, String(n), d.usage.errors && name === '失败' ? 'bad' : '');
}
for (const [name, n] of [['断链', d.health.broken_links], ['过期', d.health.expired], ['失效', d.health.superseded], ['缺字段', d.health.missing_frontmatter], ['孤岛', d.health.orphans], ['低活力', d.health.low_vitality || 0]]) {
  kv($('health'), name, String(n), n ? 'warn' : 'ok');
}
if (Array.isArray(d.low_vitality_notes) && d.low_vitality_notes.length) {
  const lvEl = $('low-vitality-note');
  lvEl.hidden = false;
  lvEl.textContent = '低活力候选（仅 Sessions/Entities，<0.30）：' + d.low_vitality_notes.map(x => x.slug + ' (' + x.score.toFixed(2) + ' / ' + x.idle_days + '天)').join('，');
}
$('clients').textContent = '调用来源：' + (Object.entries(d.usage.clients).map(([k, v]) => k + ' ' + v).join('，') || '尚无事件');

/* 标签筛选 */
const tagCounts = {};
for (const note of d.notes) for (const tag of note.tags) tagCounts[tag] = (tagCounts[tag] || 0) + 1;
const topTags = Object.entries(tagCounts).sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0])).slice(0, 16);
if (topTags.length) $('tagbar').append(el('span', '标签', 'hint'));
for (const [tag, n] of topTags) {
  const b = el('button', null, 'tagchip');
  b.type = 'button';
  b.dataset.key = tag;
  b.setAttribute('aria-pressed', 'false');
  b.append(document.createTextNode('#' + tag), el('b', String(n)));
  b.addEventListener('click', () => { state.tag = state.tag === tag ? '' : tag; notes(); });
  $('tagbar').append(b);
}

/* 排序 */
const sortDefaults = {title:true, recalls:false, reads:false, sessions:false, injections:false, writes:false, changes:false, mtime:false, updated:false};
function setSort(key, toggle) {
  if (toggle && state.sort === key) state.asc = !state.asc;
  else { state.sort = key; state.asc = !!sortDefaults[key]; }
  $('note-sort').value = key;
  notes();
}
function compare(a, b) {
  const key = state.sort, dir = state.asc ? 1 : -1;
  if (key === 'title') return dir * a.title.localeCompare(b.title);
  if (key === 'updated') return dir * (a.updated || '').localeCompare(b.updated || '') || a.title.localeCompare(b.title);
  if (key === 'mtime') return dir * (a.mtime || '').localeCompare(b.mtime || '') || a.title.localeCompare(b.title);
  return dir * ((a[key] || 0) - (b[key] || 0)) || a.title.localeCompare(b.title);
}
for (const th of document.querySelectorAll('thead th[data-sort]')) {
  th.addEventListener('click', () => setSort(th.dataset.sort, true));
}

/* 已生效的筛选条件 */
function renderActiveFilters() {
  const host = $('active-filters');
  host.replaceChildren();
  const items = [];
  if (state.folder) items.push(['分类：' + (names[state.folder] || state.folder), () => { state.folder = ''; $('folder-filter').value = ''; }]);
  if (state.origin) items.push(['来源：' + state.origin, () => { state.origin = ''; $('origin-filter').value = ''; }]);
  if (state.tag) items.push(['标签：#' + state.tag, () => { state.tag = ''; }]);
  if (state.q) items.push(['搜索：' + state.q, () => { state.q = ''; $('note-search').value = ''; }]);
  host.hidden = !items.length;
  if (items.length) host.append(el('span', '已筛选'));
  for (const [text, remove] of items) {
    const b = el('button', null, 'fchip');
    b.type = 'button';
    b.append(document.createTextNode(text), el('span', '×'));
    b.title = '移除这个条件';
    b.addEventListener('click', () => { remove(); notes(); });
    host.append(b);
  }
}
function resetFilters() {
  state.q = state.folder = state.origin = state.tag = '';
  $('note-search').value = ''; $('folder-filter').value = ''; $('origin-filter').value = '';
  notes();
}

/* 单篇表格 */
function notes() {
  const q = state.q.toLocaleLowerCase();
  const rows = d.notes.filter(n =>
    (!state.folder || n.folder === state.folder) &&
    (!state.origin || n.origin === state.origin) &&
    (!state.tag || n.tags.includes(state.tag)) &&
    [n.title, n.slug, n.description, n.source, ...n.tags].join(' ').toLocaleLowerCase().includes(q));
  rows.sort(compare);
  $('note-rows').replaceChildren();
  $('note-count').textContent = rows.length + ' / ' + d.total + ' 篇';
  for (const n of rows) {
    const tr = el('tr');
    const first = el('td');
    first.append(link(n.path, n.title, 'title'));
    if (n.description) first.append(el('span', n.description, 'desc'));
    if (n.tags.length) {
      const mini = el('div', null, 'mini');
      for (const tag of n.tags.slice(0, 3)) mini.append(el('span', '#' + tag));
      first.append(mini);
    }
    const stateCell = el('td');
    const stateWrap = el('span', null, 'state');
    stateWrap.append(el('i', null, 'dot ' + (n.uncommitted ? 'warn' : n.state === 'active' ? 'ok' : 'bad')),
      document.createTextNode(n.uncommitted ? '未提交' : n.state === 'active' ? '正常' : n.state === 'expired' ? '过期' : '失效'));
    stateCell.append(stateWrap);
    const mtimeCell = el('td', relative(n.mtime || n.updated), 'plain');
    mtimeCell.title = (n.mtime || n.updated || '').replace('T', ' ').slice(0, 16);
    tr.append(first, el('td', names[n.folder] || n.folder, 'plain'), el('td', n.origin, 'plain'));
    tr.append(el('td', value(n.recalls), 'num'));
    const readCell = el('td', value(n.reads), 'num');
    if (n.reads) readCell.append(el('small', 'L0 ' + n.read_levels.L0 + ' / L1 ' + n.read_levels.L1 + ' / L2 ' + n.read_levels.L2 + (n.read_levels.unknown ? ' / 未知 ' + n.read_levels.unknown : ''), 'desc'));
    const sessionCell = el('td', n.sessions ? String(n.sessions) : n.unattributed_accesses ? '未知' : '0', 'num');
    if (n.unattributed_accesses) sessionCell.append(el('small', n.unattributed_accesses + ' 次未归属', 'desc'));
    tr.append(readCell, sessionCell);
    for (const key of ['injections', 'writes', 'changes']) tr.append(el('td', value(n[key]), 'num'));
    tr.append(mtimeCell, stateCell);
    $('note-rows').append(tr);
  }
  if (!rows.length) {
    const tr = el('tr'), td = el('td', null, 'empty');
    td.colSpan = 11;
    td.append(el('div', '没有匹配的记忆。'));
    const reset = el('button', '清除全部筛选', 'linkbtn');
    reset.type = 'button';
    reset.addEventListener('click', resetFilters);
    td.append(reset);
    tr.append(td);
    $('note-rows').append(tr);
  }
  syncBars();
  for (const b of $('tagbar').querySelectorAll('.tagchip')) b.setAttribute('aria-pressed', String(b.dataset.key === state.tag));
  for (const th of document.querySelectorAll('thead th[data-sort]')) {
    const on = th.dataset.sort === state.sort;
    if (on) th.dataset.dir = state.asc ? 'asc' : 'desc'; else delete th.dataset.dir;
    th.setAttribute('aria-sort', on ? (state.asc ? 'ascending' : 'descending') : 'none');
  }
  renderActiveFilters();
  $('clear-filters').hidden = !(state.q || state.folder || state.origin || state.tag);
}
$('note-search').addEventListener('input', event => { state.q = event.target.value.trim(); notes(); });
$('folder-filter').addEventListener('change', event => { state.folder = event.target.value; notes(); });
$('origin-filter').addEventListener('change', event => { state.origin = event.target.value; notes(); });
$('note-sort').addEventListener('change', event => setSort(event.target.value, false));
$('clear-filters').addEventListener('click', resetFilters);
document.addEventListener('keydown', event => {
  const typing = event.target instanceof HTMLInputElement || event.target instanceof HTMLSelectElement;
  if (event.key === '/' && !typing) { event.preventDefault(); $('note-search').focus(); }
  if (event.key === 'Escape') { if (typing) event.target.blur(); else resetFilters(); }
});
notes();

/* 最近调用与提交 */
const operations = {recall:'召回请求', read:'引擎读取', inject:'摘要注入', remember:'记忆写入', link:'建立关联'};
for (const ev of d.events.slice(0, 12)) {
  const row = el('div', null, 'feed-item');
  const left = el('div');
  const detail = ev.operation === 'read' ? ' ' + (ev.level || '层级未知') : ev.operation === 'inject' ? ' (' + (ev.injection_kind === 'resident' ? '常驻' : '相关') + ')' : '';
  left.append(el('div', (operations[ev.operation] || ev.operation) + detail + ' · ' + ev.client + (ev.operation === 'inject' ? '' : ' · ' + ev.duration_ms + ' ms') + (ev.status === 'error' ? ' · 失败' : ev.status === 'not_found' ? ' · 未找到' : ''), 'line'));
  const refs = el('div', null, 'refs');
  for (const ref of ev.notes.slice(0, 3)) {
    refs.append(ref.store === 'vault' ? link(ref.path, ref.path) : el('span', '学习库：' + ref.path));
  }
  if (refs.childElementCount) left.append(refs);
  row.append(left, el('span', ev.time.replace('T', ' ').slice(5, 16), 'meta'));
  $('events').append(row);
}
if (!d.events.length) $('events').append(el('p', '尚无调用记录。正常使用记忆引擎后，再生成看板即可查看。', 'empty'));
for (const commit of d.git.history.slice(0, 10)) {
  const row = el('div', null, 'feed-item');
  const line = el('div', null, 'line');
  line.append(el('code', commit.sha.slice(0, 8)), document.createTextNode(' · ' + commit.paths.length + ' 篇记忆'));
  row.append(line, el('span', commit.time.replace('T', ' ').slice(5, 16), 'meta'));
  $('commits').append(row);
}
if (!d.git.history.length) $('commits').append(el('p', d.git.available ? '暂无相关提交。' : 'Git 历史不可用。', 'empty'));
})();
</script>
</body>
</html>
'''


def generate(vault=None):
    if vault:
        os.environ["MEMORY_VAULT_ROOT"] = str(pathlib.Path(vault).absolute())
    runtime = e.root("vault") / ".memory-runtime"
    with e._write_lock(lock_path=runtime / "dashboard.lock"):
        return _generate(runtime)


def _write_changed(path, text):
    if not path.exists() or path.read_text(encoding="utf-8") != text:
        e._write(path, text)


def _generate(runtime):
    snapshot = collect()
    try:
        previous = json.loads((runtime / "dashboard.json").read_text(encoding="utf-8"))
        # A dashboard-only Git backup must not cause another dashboard backup.
        if (isinstance(previous, dict)
                and str(previous.get("generated_at", ""))[:10] == snapshot["generated_at"][:10]
                and {k: v for k, v in previous.items() if k != "generated_at"}
                == {k: v for k, v in snapshot.items() if k != "generated_at"}):
            snapshot["generated_at"] = previous["generated_at"]
    except (OSError, ValueError):
        pass
    _write_changed(runtime / "dashboard.json", json.dumps(snapshot, ensure_ascii=False, separators=(",", ":")))
    _write_changed(e.root("vault") / "meta" / "memory-dashboard.html", render_html(snapshot))
    _write_changed(e.root("vault") / "记忆交互看板.md", "---\ntitle: 记忆交互看板\ncssclasses:\n  - nb-dashboard\n---\n\n"
             "![[meta/memory-dashboard.html|width: 100%; height: max-content; min-height: 1000px]]\n\n"
             "> 需要启用社区插件 Embed HTML。更新数据：`python3 meta/memory_cli.py dashboard`\n")
    return snapshot


def _watch_sources(git_dirs):
    vault = e.root("vault")
    directories = [vault, vault / ".memory-runtime", vault / ".memory-runtime/events"]
    files = []
    for folder in (*e.FOLDERS, "meta"):
        directory = vault / folder
        directories.append(directory)
        files.extend(directory.glob("*.md"))
    files.extend((vault / ".memory-runtime/events").glob("*.jsonl"))
    for directory in git_dirs:
        directories.extend([directory, directory / "refs"])
        files.extend(directory / name for name in ("HEAD", "index", "packed-refs", "shallow"))
        for path in (directory / "refs").rglob("*"):
            (directories if path.is_dir() else files).append(path)
    paths, signatures = {}, []
    for path in set(directories + files):
        try:
            stat = path.stat()
        except FileNotFoundError:
            continue
        paths[path] = stat.st_ino
        # Directory mtimes include our own generated outputs; ignore those changes.
        signature = (stat.st_ino,) if path.is_dir() else (stat.st_ino, stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size)
        signatures.append((str(path), signature))
    return (dt.date.today().isoformat(), tuple(sorted(signatures))), paths


def watch():
    """macOS vnode notifications, two-second debounce, 60-second reconciliation."""
    import fcntl
    import select
    if not hasattr(select, "kqueue"):
        raise ValueError("原生文件监听需要 macOS/BSD")
    runtime = e.root("vault") / ".memory-runtime"
    runtime.mkdir(parents=True, exist_ok=True)
    with (runtime / "dashboard-watch.lock").open("a+b") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("此 vault 的看板监听已在运行") from None
        git_dirs = []
        try:
            for option in ("--absolute-git-dir", "--git-common-dir"):
                path = pathlib.Path(git("rev-parse", option).strip())
                git_dirs.append(path if path.is_absolute() else e.root("vault") / path)
        except (OSError, subprocess.SubprocessError):
            pass
        descriptors = {}
        with contextlib.closing(select.kqueue()) as queue:
            fingerprint, pending, first_change = None, None, None
            deadline = time.monotonic()
            try:
                while True:
                    now = time.monotonic()
                    if now >= deadline or (pending is not None and now >= pending):
                        try:
                            current, paths = _watch_sources(git_dirs)
                            for path, (fd, inode) in list(descriptors.items()):
                                if paths.get(path) != inode:
                                    os.close(fd)
                                    del descriptors[path]
                            for path, inode in paths.items():
                                if path in descriptors:
                                    continue
                                try:
                                    fd = os.open(path, getattr(os, "O_EVTONLY", os.O_RDONLY))
                                except FileNotFoundError:
                                    continue
                                try:
                                    event = select.kevent(fd, filter=select.KQ_FILTER_VNODE,
                                        flags=select.KQ_EV_ADD | select.KQ_EV_CLEAR,
                                        fflags=select.KQ_NOTE_WRITE | select.KQ_NOTE_DELETE |
                                               select.KQ_NOTE_RENAME | select.KQ_NOTE_ATTRIB |
                                               select.KQ_NOTE_EXTEND | select.KQ_NOTE_REVOKE)
                                    queue.control([event], 0, 0)
                                except BaseException:
                                    os.close(fd)
                                    raise
                                descriptors[path] = (fd, inode)
                            outputs = [runtime / "dashboard.json", e.root("vault") / "meta/memory-dashboard.html",
                                       e.root("vault") / "记忆交互看板.md"]
                            if current != fingerprint or not all(path.exists() for path in outputs):
                                generate()
                                fingerprint = current
                            deadline = time.monotonic() + 60
                        except (OSError, ValueError, subprocess.SubprocessError) as error:
                            print("dashboard watch: " + type(error).__name__, file=sys.stderr, flush=True)
                            deadline = time.monotonic() + 10
                        pending, first_change = None, None
                    timeout = max(0, min(deadline, pending if pending is not None else deadline) - time.monotonic())
                    if queue.control(None, max(1, len(descriptors)), timeout):
                        now = time.monotonic()
                        if first_change is None:
                            first_change = now
                        pending = min(now + 2, first_change + 5)
            finally:
                for fd, _ in descriptors.values():
                    os.close(fd)


def configure_auto_refresh(enabled=True):
    """Install/remove a daily 08:00 local-time job; no persistent watcher."""
    if sys.platform != "darwin":
        raise ValueError("后台自动刷新安装目前支持 macOS")
    vault = e.root("vault").resolve()
    suffix = hashlib.sha256(str(vault).encode()).hexdigest()[:12]
    label = "com.obsidian-agent-memory.dashboard." + suffix
    target = "gui/%d/%s" % (os.getuid(), label)
    path = pathlib.Path.home() / "Library/LaunchAgents" / (label + ".plist")
    runtime = vault / ".memory-runtime"
    runtime.mkdir(parents=True, exist_ok=True)
    log = pathlib.Path.home() / "Library/Logs/obsidian-agent-memory" / (label + ".log")
    loaded = subprocess.run(["launchctl", "print", target], capture_output=True).returncode == 0
    if loaded:
        subprocess.run(["launchctl", "bootout", target], check=True, capture_output=True)
    if enabled:
        log.parent.mkdir(parents=True, exist_ok=True)
        config = {"Label": label, "StartCalendarInterval": {"Hour": 8, "Minute": 0},
                  "ProcessType": "Background",
                  "ProgramArguments": [sys.executable, "-B", str(pathlib.Path(__file__).resolve()),
                                       "--vault", str(vault)],
                  "EnvironmentVariables": {"MEMORY_VAULT_ROOT": str(vault),
                                           "MEMORY_STUDY_ROOT": str(e.root("study")),
                                           "MEMORY_EVENTS_DISABLED": "1", "PYTHONDONTWRITEBYTECODE": "1"},
                  "StandardOutPath": "/dev/null",
                  "StandardErrorPath": str(log)}
        e._write(path, plistlib.dumps(config).decode("utf-8"))
        subprocess.run(["launchctl", "enable", target], check=True, capture_output=True)
        try:
            subprocess.run(["launchctl", "bootstrap", "gui/%d" % os.getuid(), str(path)],
                           check=True, capture_output=True)
            # A calendar job normally waits without a Python process.
            subprocess.run(["launchctl", "print", target], check=True, capture_output=True)
        except subprocess.SubprocessError:
            subprocess.run(["launchctl", "bootout", target], capture_output=True)
            subprocess.run(["launchctl", "disable", target], capture_output=True)
            raise ValueError("每日刷新计划未能加载；错误日志：" + str(log)) from None
    else:
        path.unlink(missing_ok=True)
    return {"service": label, "plist": str(path), "enabled": enabled, "log": str(log),
            "schedule": "每天 08:00（系统本地时间）" if enabled else None}


def diff(path, revision):
    relative = pathlib.PurePosixPath(path)
    if relative.is_absolute() or ".." in relative.parts or len(relative.parts) != 2 or relative.parts[0] not in e.FOLDERS or relative.suffix != ".md":
        raise ValueError("只允许查看五类记忆目录内的 Markdown 历史")
    if not re.fullmatch(r"[0-9a-f]{40,64}", revision):
        raise ValueError("revision 必须为完整 Git 提交 SHA")
    return git("show", "--format=", "--no-ext-diff", "--no-textconv", "--no-renames", revision, "--", path)


def main(argv=None):
    parser = argparse.ArgumentParser(description="生成 Obsidian 记忆运行看板快照")
    parser.add_argument("--vault", type=pathlib.Path)
    parser.add_argument("--diff-path")
    parser.add_argument("--revision")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--watch", action="store_true", help="监听变化，合并刷新；每分钟检查兜底")
    mode.add_argument("--install-auto-refresh", action="store_true", help="安装 macOS 每日 08:00 刷新（本地时间）")
    mode.add_argument("--remove-auto-refresh", action="store_true", help="停止并移除 macOS 后台刷新")
    args = parser.parse_args(argv)
    if args.vault:
        os.environ["MEMORY_VAULT_ROOT"] = str(args.vault.absolute())
    os.environ["MEMORY_EVENTS_DISABLED"] = "1"
    try:
        if args.watch:
            watch()
        elif args.install_auto_refresh or args.remove_auto_refresh:
            print(json.dumps(configure_auto_refresh(args.install_auto_refresh), ensure_ascii=False))
        elif args.diff_path:
            print(json.dumps({"diff": diff(args.diff_path, args.revision or "")}, ensure_ascii=False))
        else:
            snapshot = generate()
            target = e.root("vault") / ".memory-runtime/dashboard.json"
            print(json.dumps({"path": str(target), "total": snapshot["total"]}, ensure_ascii=False))
    except (ValueError, OSError, subprocess.SubprocessError) as error:
        print("dashboard: " + (str(error) if isinstance(error, ValueError) else type(error).__name__), file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
