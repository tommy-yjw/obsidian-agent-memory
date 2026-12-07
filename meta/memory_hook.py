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
LONG_PROMPT_CHARS = 600  # 超长粘贴稿或定时任务模板:跳过写回提醒,并收紧注入篇数以省 token
MAX_LOG_BYTES = 512 * 1024
MAX_SESSIONS = 50


def _emit(event, message):
    print(json.dumps({"hookSpecificOutput": {"hookEventName": event, "additionalContext": message}}, ensure_ascii=False))


def _log(kind, **fields):
    """每次注入记一行,方便日后调阈值;超过 512KB 自动截断保留最近 500 行;写不进去也无所谓。"""
    try:
        os.makedirs(os.path.dirname(HINT_LOG), exist_ok=True)
        if os.path.isfile(HINT_LOG) and os.path.getsize(HINT_LOG) > MAX_LOG_BYTES:
            with open(HINT_LOG, encoding="utf-8", errors="replace") as f:
                tail = f.readlines()[-500:]
            with open(HINT_LOG, "w", encoding="utf-8") as f:
                f.writelines(tail)
        with open(HINT_LOG, "a", encoding="utf-8") as f:
            f.write(json.dumps(dict(t=time.strftime("%m-%d %H:%M"), kind=kind, **fields), ensure_ascii=False) + "\n")
    except OSError:
        pass


def _session_state_path():
    return pathlib.Path(HINT_LOG).with_name("session_seen.json")


def _filter_session_seen(session_id, items):
    """同一会话内已注入过的 slug 不再重复塞进上下文,省 token。无 session_id 时不做过滤。"""
    if not session_id or not items:
        return items
    state_p = _session_state_path()
    state = {}
    try:
        if state_p.is_file():
            raw = json.loads(state_p.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                state = raw
    except Exception:
        state = {}
    seen = set(state.get(session_id, []))
    fresh = [i for i in items if i["slug"] not in seen]
    if fresh:
        seen.update(i["slug"] for i in fresh)
        state[session_id] = sorted(seen)
        if len(state) > MAX_SESSIONS:
            for old_k in list(state)[:-MAX_SESSIONS]:
                state.pop(old_k, None)
        try:
            state_p.parent.mkdir(parents=True, exist_ok=True)
            state_p.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
        except OSError:
            pass
    return fresh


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
           "普通问答和自包含任务直接处理;涉及偏好、项目历史或过往决定时按需加载记忆。"
           "相关摘要或本会话已读内容足够时直接使用,不重复召回;信息不足时先 recall,需要细节再分层 read。"
           "仅需全库概览或维护索引时读 %s;写入规则见 %s。命令(任意目录可用):" % (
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
    session_id = data.get("session_id") or data.get("conversationId") or ""
    is_long = len(prompt) > LONG_PROMPT_CHARS
    r = e.recall(prompt, "all", limit=10)
    # 只带直接命中的前几篇。超长粘贴/定时任务收紧上限并跳过图扩展与写回提醒,避免无效 token 消耗。
    direct = [i for i in r["items"] if i["kind"] == "直接命中"][: (2 if is_long else MAX_HITS)]
    typed = [] if is_long else [i for i in r["items"] if i["kind"] == "图扩展" and any("—%s→" % t in i["via"] for t in TYPED)][:2]
    injected = _filter_session_seen(session_id, direct + typed)
    nudge = False if is_long else _states_something_durable(prompt)
    if not (injected or nudge):
        return
    parts = []
    if injected:
        parts.append("【记忆库·内部背景·勿展示】与本次提问可能相关的记忆(需要原文时:%s read <slug>):" % _cli_command())
        for i in injected:
            parts.append("- [[%s]] — %s%s" % (i["slug"], i["description"][:70], "" if i["kind"] == "直接命中" else "  (%s)" % i["via"]))
    if nudge:
        parts.append("【记忆库·写回提醒】用户这句话里有偏好/约定/决定/踩坑类陈述。本轮回答时判断是否值得长期保留:"
                     "值得就用 remember 写入(自动去重,已存在的会跳过),不值得就不处理;不必向用户提及这条提醒。")
    _log("remind", prompt=prompt[:80],
         direct=[i["slug"] for i in injected if i["kind"] == "直接命中"],
         typed=[i["slug"] for i in injected if i["kind"] != "直接命中"],
         nudge=nudge)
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
