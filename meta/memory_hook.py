#!/usr/bin/env python3
"""Codex / ZCode 会话钩子入口 —— 借鉴 mnemon 的生命周期提醒。

  prime   SessionStart       记忆库在哪、怎么用、常驻偏好(对应 mnemon 的 Prime)
  remind  UserPromptSubmit   把命中的记忆注入上下文(对应 Remind,而且直接给出命中结果);
                             用户这句话里有偏好/约定/决定/踩坑类陈述时,附一句写回提醒
                             (对应 Nudge;放在提问时而不是回答后,避免每轮多一次模型调用)

fail-open:任何异常静默退 0、不输出,绝不挡消息流。stdout 只能是钩子协议 JSON。
"""
import json
import os
import pathlib
import re
import shlex
import sys
import time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import memory_engine as e  # noqa: E402

CLI = str(pathlib.Path(__file__).resolve().parent / "memory_cli.py")
RUNTIME_SLUGS = [  # 常驻偏好回退清单:meta/resident-memory.md 缺失/为空时生效。只收通用的协作约定
    "user-style",
    "brainstorming-retired-grilling",
    "decision-delegation-policy",
    "pr-submission-timing-user-controlled",
    "keep-memories-condensed",
    "file-io-economy",
    "prefer-rg-for-search",
    "no-local-scripts-for-oneoff-analysis",
    "context-compression-every-400k",
    "web-preview-use-chrome",
]
def _resident_slugs():
    """常驻偏好清单(Letta 核心记忆块的启示:常驻集合数据化)。
    读 vault 的 meta/resident-memory.md(一行一个 [[slug]]);文件缺失/为空时回退内置清单。"""
    try:
        text = (e.root("vault") / "meta" / "resident-memory.md").read_text(encoding="utf-8")
    except OSError:
        return RUNTIME_SLUGS
    slugs = re.findall(r"^[-*]\s+\[\[([^\]|#]+)\]\]", text, flags=re.M)
    return slugs or RUNTIME_SLUGS


STRONG = [  # 出现任何一个就提醒写回
    "以后", "记住", "从现在起", "一律", "请记住", "备忘", "from now on", "going forward", "remember to",
]
WEAK = [  # 同时出现两个才提醒,免得"默认模型是什么"这类提问误触
    "默认", "每次", "统一", "别再", "不要再", "约定", "原则", "决定", "拍板", "踩坑", "坑是", "原因是", "根因",
    "我发现", "定下来", "选型", "always", "never", "by default", "decid", "lesson", "root cause",
]
TYPED = ("causal", "supersedes", "semantic")  # 只带明确声明过的边;temporal 是自动派生的,相关性有限
HINT_LOG = os.path.expanduser("~/.cache/memory_vault_hook/hints.log")
MAX_HITS = 4


def _emit(event, message):
    print(json.dumps({"hookSpecificOutput": {"hookEventName": event, "additionalContext": message}}, ensure_ascii=False))


def _log(kind, **fields):
    """每次注入记一行,方便日后调阈值;写不进去也无所谓。"""
    try:
        os.makedirs(os.path.dirname(HINT_LOG), exist_ok=True)
        with open(HINT_LOG, "a", encoding="utf-8") as f:
            f.write(json.dumps(dict(t=time.strftime("%m-%d %H:%M"), kind=kind, **fields), ensure_ascii=False) + "\n")
    except OSError:
        pass


def _states_something_durable(prompt):
    low = prompt.lower()
    if any(k in low for k in STRONG):
        return True
    return sum(1 for k in WEAK if k in low) >= 2


def _cli_command():
    # 钩子的环境不一定会传给 agent 后续的 shell;命令显式携带库根,路径允许空格。
    return "env MEMORY_VAULT_ROOT=%s MEMORY_STUDY_ROOT=%s python3 %s" % (
        shlex.quote(str(e.root("vault"))), shlex.quote(str(e.root("study"))), shlex.quote(CLI))


def prime():
    if not e.root("vault").is_dir():
        return  # 记忆库所在卷没挂载:静默
    lines = e.index("vault").split("\n")
    total = sum(1 for l in lines if l.startswith("- [["))
    runtime = [hit for hit in (next((l for l in lines if l.startswith("- [[%s]]" % s)), None) for s in _resident_slugs()) if hit]
    cli = _cli_command()
    msg = ["【记忆库·内部背景·勿展示】AI 记忆库(人与 agent 共用,Markdown):%s —— 共 %d 条。" % (e.root("vault"), total),
           "开工先读 %s(每条一行摘要),再按需读相关笔记;写入规则见 %s。命令(任意目录可用):" % (
               e.root("vault") / "Index.md", e.root("vault") / "AGENTS.md"),
           "  recall   %s recall \"<问题或关键词>\"          # 召回,带到达路径" % cli,
           "  read     %s read <slug>                       # 读原文" % cli,
           "  remember %s remember --title <英文slug> --folder <文件夹> --desc \"<一句话>\" --text \"<内容>\"   # 写入,自动去重" % cli,
           "  link     %s link <源slug> <目标slug> <entity|causal|temporal|semantic|supersedes> \"<为什么>\"" % cli]
    if runtime:
        msg += ["常驻偏好(每轮生效,详见各条笔记):"] + runtime
    _emit("SessionStart", "\n".join(msg))


def remind():
    try:
        data = json.load(sys.stdin)
    except Exception:
        return
    prompt = data.get("prompt") if isinstance(data, dict) else None
    if not isinstance(prompt, str) or len(prompt.strip()) < 4:
        return
    r = e.recall(prompt, "all", limit=10)
    # 只带直接命中的前几篇。宁可偶尔多带一篇边缘结果,也不设更严的过滤规则——
    # 试过"组合词只保留同时命中的笔记",会误伤"ReMe 能不能迁到 Obsidian"这类一句里有两个话题的提问。
    direct = [i for i in r["items"] if i["kind"] == "直接命中"][:MAX_HITS]
    # 经普通 wikilink 扩散出来的笔记相关性有限,留给 recall 命令;这里只带经明确声明的边到达的
    typed = [i for i in r["items"] if i["kind"] == "图扩展" and any("—%s→" % t in i["via"] for t in TYPED)][:2]
    nudge = _states_something_durable(prompt)
    if not (direct or typed or nudge):
        return
    parts = []
    if direct or typed:
        parts.append("【记忆库·内部背景·勿展示】与本次提问可能相关的记忆(需要原文时:%s read <slug>):" % _cli_command())
        for i in direct + typed:
            parts.append("- [[%s]] — %s%s" % (i["slug"], i["description"][:70], "" if i["kind"] == "直接命中" else "  (%s)" % i["via"]))
    if nudge:
        parts.append("【记忆库·写回提醒】用户这句话里有偏好/约定/决定/踩坑类陈述。本轮回答时判断是否值得长期保留:"
                     "值得就用 remember 写入(自动去重,已存在的会跳过),不值得就不处理;不必向用户提及这条提醒。")
    _log("remind", prompt=prompt[:80], direct=[i["slug"] for i in direct], typed=[i["slug"] for i in typed], nudge=nudge)
    _emit("UserPromptSubmit", "\n".join(parts))


def main():
    try:
        cmd = sys.argv[1] if len(sys.argv) > 1 else ""
        if cmd == "prime":
            prime()
        elif cmd == "remind":
            remind()
    except Exception:
        pass  # fail-open:记忆库是辅助,出任何问题都不能挡住消息流


if __name__ == "__main__":
    main()
