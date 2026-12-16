#!/usr/bin/env python3
"""记忆引擎:确定性部分(存储/索引/去重/图遍历/排序融合);判断留给 LLM。

分工借鉴 mnemon——宿主 LLM 是监督者,代码负责确定性计算。三个原语:
  recall(query)                     图遍历 + 词面匹配(IDF 加权),RRF 融合,带到达路径
  remember(text, title, folder, …)  写入前自动去重:已知的事实跳过,只写不同的事实
  link(src, dst, type, note)        写一条带类型的边(存进笔记 frontmatter 的 relations)

边的类型与图扩展权重:entity 实体相关 / causal 因果 / temporal 时间承接 /
semantic 语义相似 / supersedes 替代。正文里的普通 [[wikilink]] 一律视为 entity 边;
Sessions/ 笔记里的链接另派生为 temporal 边(带日期)。

只用标准库,兼容 Python 3.9(钩子用系统自带解释器)。
库根解析:MEMORY_VAULT_ROOT / MEMORY_STUDY_ROOT 显式指定 > MEMORY_DEFAULT_* 配置级默认 >
本地配置文件(脚本同目录 local_defaults.json,或用户级 ~/.config/obsidian-memory/local_defaults.json)
> 脚本所在库 > 报错留痕。仓库不内置任何机器专属路径:默认根只能由使用者配置。
根无效(不存在或缺少 vault 结构)一律报错并留痕(.memory-runtime/failures.log),
绝不悄悄改用别的目录;仓库自带的样例影子库只允许显式指定(SAMPLE_VAULT.md 标识)。
"""
from __future__ import annotations

import contextlib
import contextvars
import datetime
import functools
import hashlib
import inspect
import io
import json
import math
import os
import pathlib
import re
import subprocess
import sys
import tempfile
import time
import uuid
from collections import Counter

sys.path.insert(0, str(pathlib.Path(__file__).absolute().parent))
from rebuild_index import parse_kv, split_frontmatter  # noqa: E402  解析只留一份实现

REPO_ROOT = pathlib.Path(__file__).absolute().parent.parent
SCRIPT_ROOT = REPO_ROOT  # 脚本所在目录的上一级:库侧软链运行时即真实库根
LOCAL_DEFAULTS_FILENAME = "local_defaults.json"      # 本地默认配置(不进版本库)
LOCAL_DEFAULTS_TEMPLATE = "local_defaults.example.json"  # 本地默认配置模板(进版本库)
USER_DEFAULTS_RELATIVE = ("config", "obsidian-memory", LOCAL_DEFAULTS_FILENAME)  # 用户级默认配置
DEFAULT_ROOTS = {"vault": None, "study": None}  # 内置默认根为空:默认根只来自配置
VAULT_REQUIRED_FILES = ("Index.md", "AGENTS.md")
VAULT_REQUIRED_DIRS = ("meta",) + ("Entities", "Patterns", "Mistakes", "Decisions", "Sessions")
SAMPLE_MARKER = "SAMPLE_VAULT.md"  # 仓库自带样例影子库的标识文件:带它的根只能显式使用
FOLDERS = {  # 文件夹 → (中文类型, 用作 tag)
    "Entities": "语义记忆",
    "Patterns": "程序记忆",
    "Mistakes": "踩坑记录",
    "Decisions": "决策记录",
    "Sessions": "情景记忆",
}
ENTRY_FILES = {"Index.md", "CLAUDE.md", "AGENTS.md"}  # 链接全库的入口文件,不作图节点
EDGE_TYPES = {  # 类型 → 图扩展权重
    "causal": 1.0,
    "supersedes": 0.9,
    "temporal": 0.8,
    "entity": 0.6,
    "semantic": 0.5,
}
EXCLUDES = ["!.obsidian", "!.git", "!.trash", "!**/.workbuddy/**"]

WIKILINK = re.compile(r"\[\[([^\]\n]+?)\]\]")
MDLINK = re.compile(r"\[[^\]\n]+\]\(([^)\s]+?\.md)(?:#[^)]*)?\)")
_DATE = re.compile(r"(\d{4}-\d{2}-\d{2})")
_APPEND_HEADER = re.compile(r"^\*\*(\d{4}-\d{2}-\d{2}) 追加\*\*[（(]来源[:：](.*)[）)][:：]\s*$", re.M)
_ABS_DATE = re.compile(r"\d{4}[-/年]\d{1,2}[-/月]\d{1,2}日?")
_REL_TIME_DAY_OFFSET = {
    "前天": -2,
    "昨天": -1, "昨日": -1, "yesterday": -1,
    "今天": 0, "今日": 0, "today": 0,
    "明天": 1, "明日": 1, "tomorrow": 1,
    "后天": 2,
}
_REL_TIME_CJK = re.compile(r"(今天|今日|昨天|昨日|前天|明天|明日|后天|本周|这周|上周|下周|本月|上个月|下个月|今年|去年|明年|刚才|刚刚|前几天|最近几天)")
_REL_TIME_EN = re.compile(r"(?<![a-z0-9])(today|yesterday|tomorrow|this week|last week|next week|this month|last month|next month|just now)(?![a-z0-9])", re.I)


def truncate_output(text, max_chars=0):
    """统一输出字符预算护栏(借鉴 Scroll / Context Folding):避免单次工具返回灌爆上下文。
    max_chars <= 0 表示不截断;超限时按行边界截断并附截断提示。"""
    limit = int(max_chars or 0)
    if limit <= 0 or not isinstance(text, str) or len(text) <= limit:
        return text
    if limit < 80:
        return text[:limit]
    footer_tpl = "\n…（已按 max_chars=%d 预算截断，省略约 %d 字符；可调大 max_chars 或按行 read --level L2 查看）"
    reserve = len(footer_tpl % (limit, len(text))) + 8
    body_budget = max(20, limit - reserve)
    cut = text[:body_budget]
    nl = cut.rfind("\n")
    if nl >= body_budget // 2:
        cut = cut[:nl]
    omitted = max(1, len(text) - len(cut))
    footer = footer_tpl % (limit, omitted)
    out = cut + footer
    return out if len(out) <= limit else text[:limit]


def detect_relative_time(fact):
    """检测句子中未锚定绝对日期的相对时间词(借鉴 SimpleMem 时间绝对化)。"""
    if _ABS_DATE.search(fact or ""):
        return []
    hits = []
    for m in _REL_TIME_CJK.finditer(fact or ""):
        if m.group(1) not in hits:
            hits.append(m.group(1))
    for m in _REL_TIME_EN.finditer(fact or ""):
        term = m.group(1)
        if term.lower() not in [h.lower() for h in hits]:
            hits.append(term)
    return hits


def anchor_relative_time(fact, base_date=None):
    """把句子中未锚定日期的相对时间词补上绝对日期锚点。返回 (改写后的句子, 是否有改写)。"""
    terms = detect_relative_time(fact)
    if not terms:
        return fact, False
    ref = datetime.date.fromisoformat(base_date or _today())
    updated = fact
    anchored = False
    for term in terms:
        offset = _REL_TIME_DAY_OFFSET.get(term.lower())
        if offset is not None:
            resolved = (ref + datetime.timedelta(days=offset)).isoformat()
            pat = re.compile(re.escape(term), re.I if term.isascii() else 0)
            updated, n = pat.subn("%s（%s）" % (term, resolved), updated, count=1)
            if n:
                anchored = True
    if not anchored:
        updated = updated.rstrip() + "（记录于 %s）" % ref.isoformat()
    return updated, True

# 进程内纯内存缓存(不落盘,按文件 stat 指纹自动失效;常驻 MCP 会话收益显著)
_NOTE_CACHE = {}    # (store, path_str) -> (sig, Note)
_GRAPH_CACHE = {}   # corpus_sig -> (nodes, adj, und)
_DEDUPE_CACHE = {}  # corpus_sig -> (inv, owners)
_LEDGER_CACHE = {}  # path_str -> (sig, dict)

# 生命周期活力分参数(借鉴 AWS AgentCore Memory 2026-09 三因子打分 + 分目录半衰期)
# Patterns/Mistakes/Decisions 豁免衰减(半衰期 None),防止低频但救命的规则/踩坑被遗忘
VITALITY_HALF_LIFE = {
    "Sessions": 45.0,
    "Entities": 180.0,
    "Patterns": None,
    "Mistakes": None,
    "Decisions": None,
}
VITALITY_WEIGHTS = (0.40, 0.35, 0.25)  # (产生新鲜度, 最近访问新鲜度, 累计访问频次)
VITALITY_FREQ_BASELINE = 10.0
VITALITY_LOW_THRESHOLD = 0.30
VITALITY_BOOST_RANGE = 0.12  # recall RRF 温和调权幅度: 乘数严格落在 [0.94, 1.06]


def clear_cache():
    """清空进程内派生物缓存(不影响磁盘上的任何笔记)。"""
    _NOTE_CACHE.clear()
    _GRAPH_CACHE.clear()
    _DEDUPE_CACHE.clear()
    _LEDGER_CACHE.clear()


def _ledger_path():
    raw = os.environ.get("MEMORY_ACCESS_LEDGER")
    if raw is not None:
        s = raw.strip()
        if not s or s.lower() in ("off", "none", "0", "false"):
            return None
        return pathlib.Path(os.path.expanduser(s))
    try:
        vault = root("vault")
    except Exception:
        return None
    if not vault.is_dir():
        return None
    return vault / ".memory-runtime" / "access_ledger.json"


def load_access_ledger():
    """读取旁路访问台账({slug: {count, last}});文件不存在或异常时静默返回空表(fail-open)。"""
    p = _ledger_path()
    if p is None or not p.is_file():
        return {}
    try:
        st = p.stat()
        sig = (st.st_mtime_ns, st.st_size)
        ps = str(p)
        cached = _LEDGER_CACHE.get(ps)
        if cached is not None and cached[0] == sig:
            return cached[1]
        raw = json.loads(p.read_text(encoding="utf-8"))
        entries = raw.get("entries", raw) if isinstance(raw, dict) else {}
        if not isinstance(entries, dict):
            entries = {}
        _LEDGER_CACHE.clear()
        _LEDGER_CACHE[ps] = (sig, entries)
        return entries
    except Exception:
        return {}


def record_access(slugs, today=None):
    """把被访问的 slug 记入旁路台账(不改 Markdown 正本、不污染 git);fail-open。"""
    p = _ledger_path()
    if p is None:
        return
    uniq = []
    for s in slugs or ():
        if s and s not in uniq:
            uniq.append(s)
    if not uniq:
        return
    day = today or _today()
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        with _write_lock(lock_path=p.parent / ".access_ledger.lock"):
            entries = dict(load_access_ledger())
            for slug in uniq:
                cur = entries.get(slug)
                cnt = int(cur.get("count", 0)) if isinstance(cur, dict) else 0
                entries[slug] = {"count": cnt + 1, "last": day}
            payload = json.dumps({"version": 1, "entries": entries}, ensure_ascii=False)
            tmp_path = None
            try:
                with tempfile.NamedTemporaryFile(
                    mode="w", encoding="utf-8", dir=str(p.parent),
                    prefix=".%s." % p.name, suffix=".tmp", delete=False,
                ) as f:
                    tmp_path = f.name
                    f.write(payload)
                    f.flush()
                os.replace(tmp_path, p)
                tmp_path = None
            finally:
                if tmp_path:
                    try:
                        os.unlink(tmp_path)
                    except OSError:
                        pass
            _LEDGER_CACHE.clear()
    except OSError:
        pass


def vitality(note, ledger=None, today=None):
    """计算单篇笔记的生命周期活力分(0~1),借鉴 AWS AgentCore Memory 三因子公式:
      Score = 0.40 * exp(-λ * t_create) + 0.35 * exp(-λ * t_access) + 0.25 * min(count/10, 1.0)
    其中 Patterns/Mistakes/Decisions 豁免时间衰减(λ=0),永不因久未触发而被遗忘。"""
    day_s = today or _today()
    ref_day = datetime.date.fromisoformat(day_s)
    created_s = note.date()
    if created_s:
        try:
            age_days = max(0, (ref_day - datetime.date.fromisoformat(created_s)).days)
        except ValueError:
            age_days = 30
    else:
        age_days = 30
    entries = ledger if ledger is not None else load_access_ledger()
    rec = entries.get(note.slug) if isinstance(entries, dict) else None
    count = int(rec.get("count", 0)) if isinstance(rec, dict) else 0
    last_s = rec.get("last", "") if isinstance(rec, dict) else ""
    if last_s:
        try:
            idle_days = max(0, (ref_day - datetime.date.fromisoformat(last_s)).days)
        except ValueError:
            idle_days = age_days
    else:
        idle_days = age_days
    half_life = VITALITY_HALF_LIFE.get(note.folder) if note.store == "vault" else None
    w_c, w_a, w_f = VITALITY_WEIGHTS
    freq_term = min(count / VITALITY_FREQ_BASELINE, 1.0)
    if half_life is None:
        score = w_c + w_a + w_f * freq_term
        exempt = True
    else:
        lam = math.log(2.0) / half_life
        score = w_c * math.exp(-lam * age_days) + w_a * math.exp(-lam * idle_days) + w_f * freq_term
        exempt = False
    return {
        "score": round(score, 3),
        "exempt": exempt,
        "half_life": half_life,
        "age_days": age_days,
        "idle_days": idle_days,
        "access_count": count,
    }


class VaultRootError(ValueError):
    """库根无效:路径不存在,或缺少 vault 结构(且不许悄悄改用别的目录)。"""


def vault_structure_missing(path):
    """返回 path 缺失的 vault 结构项(严格检查:Index.md / AGENTS.md / meta/ / 五层目录)。"""
    path = pathlib.Path(path)
    if not path.exists():
        return ["<路径不存在>"]
    if not path.is_dir():
        return ["<不是目录>"]
    missing = [name for name in VAULT_REQUIRED_FILES if not (path / name).is_file()]
    missing += [name + "/" for name in VAULT_REQUIRED_DIRS if not (path / name).is_dir()]
    return missing


def looks_like_vault(path):
    """宽松判断:目录存在且至少有一个 vault 特征(入口文件 / meta/ / 五层目录之一)。"""
    path = pathlib.Path(path)
    if not path.is_dir():
        return False
    if any((path / name).is_file() for name in ("Index.md", "AGENTS.md", "CLAUDE.md")):
        return True
    if (path / "meta").is_dir():
        return True
    return any((path / name).is_dir() for name in VAULT_REQUIRED_DIRS)


def is_sample_root(path):
    """上游仓库自带的样例影子库:仓库根带 SAMPLE_VAULT.md 标识,只允许显式使用。"""
    return (pathlib.Path(path) / SAMPLE_MARKER).is_file()


def local_defaults_candidates():
    """本地默认配置候选位置(按优先级):显式指定 > 脚本同目录 > 用户级配置目录。

    两者都是**本机专属**文件:不进版本库,只告诉引擎「这台机器上的默认库根在哪」。
    设置 MEMORY_LOCAL_DEFAULTS_FILE 时只认这一个文件(便于测试与多套配置切换)。
    """
    explicit = os.environ.get("MEMORY_LOCAL_DEFAULTS_FILE")
    if explicit:
        return [pathlib.Path(explicit).expanduser()]
    here = pathlib.Path(__file__).absolute().parent / LOCAL_DEFAULTS_FILENAME
    user = pathlib.Path(os.path.expanduser("~")).joinpath(*USER_DEFAULTS_RELATIVE)
    return [here, user]


def load_local_defaults():
    """读取本地默认配置:返回 (配置字典, 用到的文件路径);没有或读不了就返回 ({}, None)。"""
    for path in local_defaults_candidates():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(data, dict):
            return data, path
    return {}, None


def local_defaults_signature():
    """本地默认配置的指纹(路径 + 修改时间):配置变了,根解析缓存要失效。"""
    signature = []
    for path in local_defaults_candidates():
        try:
            stamp = path.stat().st_mtime_ns
        except OSError:
            stamp = 0
        signature.append((str(path), stamp))
    return tuple(signature)


def configured_default_root(store):
    """配置级默认根:MEMORY_DEFAULT_* 环境变量 > 本地配置文件。没有配置返回 None。"""
    env_name = "MEMORY_DEFAULT_VAULT_ROOT" if store == "vault" else "MEMORY_DEFAULT_STUDY_ROOT"
    value = os.environ.get(env_name)
    if value:
        return pathlib.Path(value).expanduser()
    data, _ = load_local_defaults()
    key = "vault_root" if store == "vault" else "study_root"
    value = data.get(key)
    if value:
        return pathlib.Path(str(value)).expanduser()
    return None


def _runtime_dir():
    """运行时日志目录:脚本所在库根下(仓库侧=仓库,.gitignore 已忽略;库侧=真实 vault)。"""
    return SCRIPT_ROOT / ".memory-runtime"


def _log_root_event(kind, store, path, reason, source=None, missing=None, sample=False):
    """把根解析异常写进既有的失败/事件日志:失败一次也要留下可查痕迹。"""
    entry = {
        "time": datetime.datetime.now().astimezone().isoformat(timespec="milliseconds"),
        "kind": kind, "store": store, "path": str(path), "reason": reason,
        "source": source, "missing": missing or [], "sample": bool(sample),
        "client": os.environ.get("MEMORY_CLIENT", "unknown")[:40],
    }
    runtime = _runtime_dir()
    try:
        runtime.mkdir(parents=True, exist_ok=True)
        with (runtime / "failures.log").open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(entry, ensure_ascii=False, separators=(",", ":")) + "\n")
        events = runtime / "events"
        events.mkdir(parents=True, exist_ok=True)
        with (events / (datetime.datetime.now().strftime("%Y-%m") + ".jsonl")).open("a", encoding="utf-8") as stream:
            stream.write(json.dumps({
                "v": 1, "id": uuid.uuid4().hex, "time": entry["time"],
                "operation": "root_resolution", "status": "error",
                "duration_ms": 0, "client": entry["client"], "notes": [],
                "request_id": _event_identifier("request_id") or uuid.uuid4().hex,
                "session_id": _event_identifier("session_id"),
                "root": str(path), "store": store, "reason": reason, "missing": missing or [],
            }, ensure_ascii=False, separators=(",", ":")) + "\n")
    except OSError:
        pass  # 留痕失败不能反过来炸掉调用方
    return entry


_ROOT_CACHE = {}
_ROOT_FAILURES = set()


def _fail_root(store, path, reason, source, missing=None, sample=False):
    key = (store, str(path), reason, source)
    message = ("无效记忆库根:%s(来源:%s)%s\n  缺少:%s\n"
               "  修复:设置 MEMORY_VAULT_ROOT=<库路径>(或 MEMORY_DEFAULT_VAULT_ROOT,"
               "或在本目录写 %s 的 vault_root 字段;也可用 memory_cli --vault <路径> 显式指定)。"
               "引擎不会自动改用其他目录。" % (
                   path, source, "  [样例影子库,非真实记忆库]" if sample else "",
                   ", ".join(missing) if missing else "未知",
                   LOCAL_DEFAULTS_FILENAME))
    if key not in _ROOT_FAILURES:
        _ROOT_FAILURES.add(key)
        _log_root_event("root_error", store, path, message, source=source, missing=missing, sample=sample)
    raise VaultRootError(message)


def _resolve_store_root(store):
    """解析库根。优先级:显式 env > 配置 env > 本地配置文件 > 脚本所在库 > 报错留痕。

    显式/配置指定的根无效 → 报错并留痕,绝不悄悄换到别的目录;隐式候选不成立 → 记一笔再往下找。
    """
    env_name = "MEMORY_VAULT_ROOT" if store == "vault" else "MEMORY_STUDY_ROOT"
    cfg_env_name = "MEMORY_DEFAULT_VAULT_ROOT" if store == "vault" else "MEMORY_DEFAULT_STUDY_ROOT"

    candidates = []  # (来源说明, 路径)
    explicit = os.environ.get(env_name)
    if explicit:
        candidates.append(("env:" + env_name, pathlib.Path(explicit).expanduser()))
    config_env = os.environ.get(cfg_env_name)
    if config_env:
        candidates.append(("env:" + cfg_env_name, pathlib.Path(config_env).expanduser()))
    else:
        data, source_path = load_local_defaults()
        key = "vault_root" if store == "vault" else "study_root"
        value = data.get(key)
        if value:
            candidates.append(("file:" + str(source_path), pathlib.Path(str(value)).expanduser()))

    for source, path in candidates:
        if store == "vault":
            # 指定了就是使用者自己的库:同样要求完整 vault 结构,否则报错留痕(不静默换目录)。
            missing = vault_structure_missing(path)
            if missing:
                _fail_root(store, path, "指定的库根缺少 vault 结构", source, missing=missing)
            if is_sample_root(path):
                _log_root_event("sample_root", store, path, "显式使用上游样例影子库", source=source, sample=True)
                try:
                    sys.stderr.write("[memory] 注意:当前库根是上游仓库自带的样例影子库(%s),不是真实记忆库。\n" % path)
                except Exception:
                    pass
        else:
            if not path.is_dir():
                # 学习库是辅助库:缺失只记一笔,按空库处理,不阻断主流程。
                _log_root_event("study_root_missing", store, path,
                                "指定的学习库路径不存在,按空库处理", source=source)
        return path

    # 隐式候选:脚本所在库(vault 侧是软链 → 真实库);样例影子库一律跳过
    if store == "vault":
        script_root = SCRIPT_ROOT
        if is_sample_root(script_root):
            _log_root_event("skip_candidate", store, script_root,
                            "跳过上游仓库样例影子库(仅显式传入时才可用)", source="script")
        elif looks_like_vault(script_root):
            return script_root
        else:
            _log_root_event("skip_candidate", store, script_root,
                            "脚本所在目录不具备 vault 结构,跳过", source="script")
        # 没有任何可用候选:报错留痕,绝不悄悄回落到样例影子库。
        _fail_root(store, "<未配置>", "未配置默认库根(既无环境变量也无本地配置文件)", "builtin",
                   missing=["MEMORY_VAULT_ROOT", "MEMORY_DEFAULT_VAULT_ROOT", LOCAL_DEFAULTS_FILENAME])

    # 学习库:没有配置就用脚本所在库的 study/ 子目录(不存在就按空库处理)。
    fallback = SCRIPT_ROOT / "study"
    if not fallback.is_dir():
        _log_root_event("skip_candidate", store, fallback, "默认学习库路径不存在,按空库处理", source="builtin")
    return fallback


def root(store):
    if store not in ("vault", "study"):
        raise ValueError("未知记忆库: %s(可选 vault / study)" % store)
    key = (store, os.environ.get("MEMORY_VAULT_ROOT"), os.environ.get("MEMORY_STUDY_ROOT"),
           os.environ.get("MEMORY_DEFAULT_VAULT_ROOT"), os.environ.get("MEMORY_DEFAULT_STUDY_ROOT"),
           local_defaults_signature())
    cached = _ROOT_CACHE.get(key)
    if cached is None:
        cached = _resolve_store_root(store)
        _ROOT_CACHE[key] = cached
    return cached


def stores_of(store):
    return [store] if store in DEFAULT_ROOTS else list(DEFAULT_ROOTS)


def _today():
    return datetime.date.today().isoformat()


_EVENT_DEPTH = contextvars.ContextVar("memory_event_depth", default=0)
_EVENT_CONTEXT = contextvars.ContextVar("memory_event_context", default={})


@contextlib.contextmanager
def observation_context(session_id=None, request_id=None):
    """Attach caller identifiers to events without changing operation results."""
    context = dict(_EVENT_CONTEXT.get())
    for key, value in (("session_id", session_id), ("request_id", request_id)):
        if value is not None:
            context[key] = value
    token = _EVENT_CONTEXT.set(context)
    try:
        yield
    finally:
        _EVENT_CONTEXT.reset(token)


def _event_identifier(key):
    value = _EVENT_CONTEXT.get().get(key, os.environ.get("MEMORY_" + key.upper()))
    # Persist opaque identifiers only, never caller-supplied session text.
    return hashlib.sha256(value.encode("utf-8")).hexdigest() if isinstance(value, str) and value else None


def _observe(operation):
    """Record outermost operations locally, without questions, bodies or exception text."""
    def decorate(fn):
        signature = inspect.signature(fn)

        @functools.wraps(fn)
        def wrapped(*args, **kwargs):
            if _EVENT_DEPTH.get() or os.environ.get("MEMORY_EVENTS_DISABLED") == "1":
                return fn(*args, **kwargs)
            token = _EVENT_DEPTH.set(1)
            started = time.perf_counter()
            result, status = None, "ok"
            try:
                result = fn(*args, **kwargs)
                return result
            except Exception:
                status = "error"
                raise
            finally:
                elapsed = round((time.perf_counter() - started) * 1000, 3)
                _EVENT_DEPTH.reset(token)
                try:
                    if root("vault").is_dir():
                        params = signature.bind(*args, **kwargs)
                        params.apply_defaults()
                        _record_event(operation, params.arguments, result, status, elapsed)
                except Exception:
                    pass  # Observability must never change operation results or errors.
        return wrapped
    return decorate


def _record_event(operation, params, result, status, elapsed):
    now = datetime.datetime.now().astimezone()
    event = {"v": 1, "id": uuid.uuid4().hex, "time": now.isoformat(timespec="milliseconds"),
             "operation": operation, "status": status, "duration_ms": elapsed,
             "client": os.environ.get("MEMORY_CLIENT", "unknown")[:40], "notes": [],
             "request_id": _event_identifier("request_id") or uuid.uuid4().hex,
             "session_id": _event_identifier("session_id")}
    seen = set()

    def add(path, store=None, **fields):
        resolved = pathlib.Path(path).resolve()
        store = store or _store_of_path(resolved)
        relative = resolved.relative_to(root(store).resolve()).as_posix()
        if (store, relative) not in seen:
            seen.add((store, relative))
            event["notes"].append(dict(store=store, path=relative, **fields))

    if status == "ok" and operation in ("recall", "inject"):
        for item in result["items"]:
            fields = {key: item[key] for key in ("kind", "score") if key in item}
            add(item["path"], item["store"], **fields)
        if operation == "recall":
            trace = result.get("trace", {})
            event["retrieval"] = {k: trace.get(k, 0) for k in ("scanned", "lexical_candidates", "seeds")}
        else:
            event["injection_kind"] = params["kind"]
            metrics = params.get("metrics") or {}
            if metrics:
                # 计量只进日志,不进注入正文:chars / est_tokens / items 由 hook 侧算好。
                event["injection_metrics"] = metrics
    elif status == "ok" and operation == "read":
        event["level"] = (params["level"] or "L2").strip().upper()
        event["output_chars"] = len(result)
        if result.startswith("not_found:"):
            event["status"] = "not_found"
        else:
            path = params["path"]
            if "/" not in path and not path.endswith(".md"):
                # read(slug) has already populated this cache; do not scan notes again.
                cached = [entry[1] for entry in _NOTE_CACHE.values()
                          if entry[1].slug == path and entry[1].store == params["store"]
                          and entry[1].path.parent.parent == root(params["store"])]
                if len(cached) == 1:
                    add(cached[0].path, params["store"])
            else:
                add(resolve_read(path, params["store"]))
    elif status == "ok":
        event["action"] = result.get("action")
        event["dry_run"] = result.get("dry_run", False)
        if result.get("path"):
            add(result["path"])
        if operation == "link" and result.get("superseded_marked"):
            add(resolve_read(params["dst"], params.get("store") or "vault"))
    runtime = root("vault") / ".memory-runtime"
    directory = runtime / "events"
    directory.mkdir(parents=True, exist_ok=True)
    with _write_lock(lock_path=runtime / ".events.lock"):
        with (directory / (now.strftime("%Y-%m") + ".jsonl")).open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(event, ensure_ascii=False, separators=(",", ":")) + "\n")


def record_injection(items, kind="resident", metrics=None):
    """Observe already-emitted summaries; never retrieve or read notes to count them.

    metrics 可选:hook 侧算好的注入计量(chars / est_tokens / items),原样带进事件,
    只影响日志内容,不影响注入行为与返回值。
    """
    if os.environ.get("MEMORY_EVENTS_DISABLED") == "1" or not items:
        return
    try:
        _record_event("inject", {"kind": kind, "metrics": metrics or {}}, {"items": items}, "ok", 0)
    except Exception:
        pass  # An emitted hook context must not fail because its event could not be saved.


def fm_scalar(fm, *keys):
    """取 frontmatter 里第一个出现的标量字段;容忍 >- 折叠块。"""
    for key in keys:
        for i, line in enumerate(fm):
            m = re.match(r"^%s:\s*(.*)$" % re.escape(key), line)
            if not m:
                continue
            val = m.group(1).strip()
            if val in (">-", ">", "|", "|-"):
                folded, j = [], i + 1
                while j < len(fm) and (fm[j].startswith((" ", "\t")) or not fm[j].strip()):
                    folded.append(fm[j].strip())
                    j += 1
                val = " ".join(x for x in folded if x)
            return val.strip("\"'")
    return None


def parse_tags(fm):
    """解析 frontmatter 的 tags 列表(支持块风格与行内 [a, b] 风格)。"""
    out, i = [], 0
    while i < len(fm):
        m = re.match(r"^tags:\s*(.*)$", fm[i])
        if not m:
            i += 1
            continue
        rest = m.group(1).strip()
        if rest.startswith("[") and rest.endswith("]"):
            for item in rest[1:-1].split(","):
                t = item.strip().strip("\"'")
                if t and t not in out:
                    out.append(t)
            break
        i += 1
        while i < len(fm) and fm[i].startswith((" ", "\t")):
            s = fm[i].strip()
            if s.startswith("- "):
                t = s[2:].strip().strip("\"'")
                if t and t not in out:
                    out.append(t)
            i += 1
        break
    return out


def _parse_iso_date(val, label):
    s = (val or "").strip()
    if not s:
        return ""
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
        raise ValueError("%s 需为 YYYY-MM-DD 日期格式,收到: %r" % (label, val))
    try:
        datetime.date.fromisoformat(s)
    except ValueError:
        raise ValueError("%s 不是合法日期: %r" % (label, val))
    return s


class Note:
    __slots__ = ("store", "path", "text", "fm", "body", "slug", "title", "description",
                 "_lower", "_date", "_tags", "_source", "_expires", "_stoks", "_meta_cjk", "_superseded", "_sig", "_entries", "_body_cjk")

    def __init__(self, store, path, text, sig=None):
        self.store = store
        self.path = path
        self.text = text
        self.fm, self.body = split_frontmatter(text)
        self.slug = path.stem
        title, description = parse_kv(self.fm)
        self.title = title or fm_scalar(self.fm, "name") or self.slug
        self.description = description or ""
        self._lower = None
        self._date = None
        self._tags = None
        self._source = None
        self._expires = None
        self._stoks = None
        self._meta_cjk = None
        self._superseded = None
        self._sig = sig
        self._entries = None
        self._body_cjk = None

    @property
    def folder(self):
        return self.path.parent.name

    @property
    def key(self):
        return (self.store, self.slug)

    def lower(self):
        if self._lower is None:
            self._lower = self.text.lower()
        return self._lower

    def date(self):
        """笔记所指的日期:文件名里的日期优先,其次 frontmatter 的日期字段。"""
        if self._date is None:
            m = _DATE.search(self.slug) or _DATE.search(fm_scalar(self.fm, "created", "migrated", "updated", "date") or "")
            self._date = m.group(1) if m else ""
        return self._date

    def source(self):
        if self._source is None:
            self._source = fm_scalar(self.fm, "source") or ""
        return self._source

    def entries(self):
        if self._entries is None:
            markers = list(_APPEND_HEADER.finditer(self.body))
            self._entries = [{"date": self.date(), "source": self.source(),
                              "text": self.body[:markers[0].start()] if markers else self.body}]
            for index, marker in enumerate(markers):
                end = markers[index + 1].start() if index + 1 < len(markers) else len(self.body)
                self._entries.append({"date": marker.group(1), "source": marker.group(2),
                                      "text": self.body[marker.end():end]})
        return self._entries

    def expires(self):
        """可选有效期(YYYY-MM-DD,借鉴 Mem0 expiration_date);空字符串表示永不过期。"""
        if self._expires is None:
            raw = fm_scalar(self.fm, "expires", "expiration_date") or ""
            m = re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw.strip())
            self._expires = m.group(0) if m else ""
        return self._expires

    def expired(self, today=None):
        exp = self.expires()
        return bool(exp and exp < (today or _today()))

    def superseded(self):
        """frontmatter 标了 status: superseded 即失效旧结论(Graphiti 式"失效而非删除")。"""
        if self._superseded is None:
            self._superseded = any(re.match(r"^status:\s*superseded\s*$", l) for l in self.fm)
        return self._superseded

    def tags(self):
        if self._tags is None:
            self._tags = parse_tags(self.fm)
        return self._tags

    def slug_tokens(self):
        if self._stoks is None:
            self._stoks = {_ascii_token(token) for token in re.split(r"[^a-z0-9]+", self.slug.lower())}
        return self._stoks

    def meta_cjk(self):
        if self._meta_cjk is None:
            self._meta_cjk = _cjk_of((self.slug + " " + self.description).lower())
        return self._meta_cjk

    def body_cjk(self):
        if self._body_cjk is None:
            self._body_cjk = "\n".join(_cjk_of(line) for line in self.body.splitlines())
        return self._body_cjk


def notes(store="all"):
    """加载笔记。vault = 五个记忆文件夹 + meta/;study = 根目录下的 md。
    按 (mtime_ns, ctime_ns, size, ino) 复用进程内 Note 缓存,文件变动自动重新解析。"""
    out = []
    for s in stores_of(store):
        r = root(s)
        files = []
        if s == "vault":
            for d in list(FOLDERS) + ["meta"]:
                if (r / d).is_dir():
                    files += sorted((r / d).glob("*.md"))
        elif r.is_dir():
            files = sorted(r.glob("*.md"))
        for f in files:
            if f.name.startswith(".") or f.name in ENTRY_FILES:
                continue
            try:
                st = f.stat()
                sig = (st.st_mtime_ns, st.st_ctime_ns, st.st_size, st.st_ino)
                ck = (s, str(f))
                cached = _NOTE_CACHE.get(ck)
                if cached is not None and cached[0] == sig:
                    out.append(cached[1])
                    continue
                note = Note(s, f, f.read_text(encoding="utf-8", errors="replace"), sig=sig)
                if len(_NOTE_CACHE) > 4096:
                    _NOTE_CACHE.clear()
                _NOTE_CACHE[ck] = (sig, note)
                out.append(note)
            except OSError:
                continue
    return out


def _corpus_sig(ns):
    if not ns:
        return None
    sigs = []
    for n in ns:
        if n._sig is None:
            return None
        sigs.append((n.store, str(n.path), n._sig))
    return tuple(sigs)


def _cached_graph(ns):
    """复用同一快照的 (nodes, adj, und),避免常驻会话每次调用重复建图。"""
    sig = _corpus_sig(ns)
    if sig is not None and sig in _GRAPH_CACHE:
        return _GRAPH_CACHE[sig]
    nodes, adj = build_graph(ns)
    und = _undirected(adj)
    if sig is not None:
        if len(_GRAPH_CACHE) >= 4:
            _GRAPH_CACHE.clear()
        _GRAPH_CACHE[sig] = (nodes, adj, und)
    return nodes, adj, und


# ---------- 图:节点与带类型的边 ----------

def parse_relations(fm):
    """解析 frontmatter 的 relations 列表(块风格);其它写法不认,原样跳过。"""
    out, i = [], 0
    while i < len(fm) and not re.match(r"^relations:\s*$", fm[i]):
        i += 1
    if i == len(fm):
        return out
    i += 1
    cur = None
    while i < len(fm) and fm[i].startswith((" ", "\t")) and fm[i].strip():
        line = fm[i].strip()
        if line.startswith("- "):
            cur = {}
            out.append(cur)
            line = line[2:].strip()
        if cur is None:
            break
        m = re.match(r"^(to|type|note|created):\s*(.*)$", line)
        if m:
            cur[m.group(1)] = m.group(2).strip().strip("\"'")
        i += 1
    return out


def build_graph(ns):
    """返回 (节点表, 邻接表)。邻接表有向:{源: {目标: (类型, 权重, 上下文)}},同对边取权重高的。"""
    nodes = {}
    for n in ns:
        nodes.setdefault(n.key, n)
    by_slug = {}
    for n in nodes.values():
        by_slug.setdefault(n.slug, []).append(n)

    def find(ref, ctx):
        ref = ref.split("|")[0].split("#")[0].strip()
        if not ref:
            return None
        cands = by_slug.get(pathlib.PurePosixPath(ref).stem, [])
        for c in cands:  # 同库优先
            if c.store == ctx.store:
                return c
        return cands[0] if len(cands) == 1 else None

    adj = {}

    def add(a, b, etype, ctx=""):
        if a == b:
            return
        w = EDGE_TYPES[etype]
        d = adj.setdefault(a, {})
        if b not in d or d[b][1] < w:
            d[b] = (etype, w, ctx)

    for n in nodes.values():
        date = n.date()
        for rel in parse_relations(n.fm):
            etype = rel.get("type", "entity")
            if etype not in EDGE_TYPES:
                continue
            t = find(rel.get("to", "").strip("[]"), n)
            if t:
                add(n.key, t.key, etype, rel.get("note", ""))
        for rx in (WIKILINK, MDLINK):
            for m in rx.finditer(n.body):
                t = find(m.group(1), n)
                if t:
                    if n.folder == "Sessions" and date:
                        add(n.key, t.key, "temporal", "%s 的记录提及" % date)
                    else:
                        add(n.key, t.key, "entity")
    return nodes, adj


def _undirected(adj):
    """图扩展时入边出边都走(被谁引用同样有信息量)。"""
    und = {}
    for a, d in adj.items():
        for b, (etype, w, ctx) in d.items():
            for x, y in ((a, b), (b, a)):
                dd = und.setdefault(x, {})
                if y not in dd or dd[y][1] < w:
                    dd[y] = (etype, w, ctx)
    return und


# ---------- 召回:词面匹配 + 图遍历,RRF 融合 ----------

STOP_ASCII = {
    "the", "and", "for", "are", "not", "you", "all", "can", "was", "one", "our", "out", "get", "has",
    "how", "new", "now", "see", "two", "who", "its", "did", "that", "this", "with", "have", "from",
    "what", "when", "just", "like", "make", "over", "such", "than", "them", "well", "were", "which",
    "about", "there", "where", "would", "could", "should",
}


CJK_STOP = [  # 提问模板和陈述偏好时的套话:匹配中文前先去掉,免得把废话算成证据
    "是不是", "什么样", "怎么样", "要不要", "能不能", "可不可以", "还需要", "需不需要", "有什么",
    "是否", "如何", "怎么", "什么", "哪些", "哪个", "差不多", "区别", "差距",
    "现在", "之前", "之后", "以后", "当前", "这个", "那个", "这些", "那些", "的话",
    "帮我", "给我", "看看", "看一下", "说一下", "讲讲", "聊聊", "吗", "呢", "啊", "吧",
    "可以集成",
    "不要再", "一律用", "一律", "每次都", "必须", "优先", "要求", "记住",
]


def _cjk_of(s):
    text = "".join(re.findall(r"[\u4e00-\u9fff]+", s)).replace("的", "")
    return text.replace("搜索", "检索").replace("查找", "检索")


def _ascii_token(word):
    """合并普通英文词尾的复数 s;保留短词及 analysis/status/class 等词尾。"""
    word = word.lower()
    return word[:-1] if len(word) > 4 and word.endswith("s") and not word.endswith(("ss", "us", "is")) else word


def tokenize(q):
    """拉丁词(≥2 字符)+ 去掉功能词后的中文 + 其 3-gram。中文不分词,用短语匹配和 n-gram 兜住。"""
    words = []
    for t in re.findall(r"[A-Za-z][A-Za-z0-9]+", q):
        t = _ascii_token(t)
        if len(t) >= 2 and t not in STOP_ASCII and t not in words:
            words.append(t)
    cjk = _cjk_of(q)
    for p in CJK_STOP:
        cjk = cjk.replace(p, "")
    tri = {cjk[i:i + 3] for i in range(len(cjk) - 2)}
    return words, cjk, tri


def _phrases(q, d, max_phrases=3):
    """查询中文与说明文字的公共短语:先取最长的,从查询里摘掉,再取次长的。"""
    out = []
    for _ in range(max_phrases):
        hit = ""
        for k in range(min(len(q), 12), 1, -1):
            hit = next((q[i:i + k] for i in range(len(q) - k + 1) if q[i:i + k] in d), "")
            if hit:
                break
        if not hit:
            break
        out.append(hit)
        q = q.replace(hit, "")
    return out


def _lexical(ns, tok):
    """每篇笔记的词面分。返回 {key: (分, 证据列表, 命中的查询词)};证据 = (权重, 说明)。
    拉丁词和中文短语都按罕见度加权:只出现在少数笔记里的词,命中一次就很有信息量;
    到处都有的词("项目""agent")命中了也说明不了什么。"""
    words, q_cjk, tri = tok
    n_notes = len(ns) or 1

    def idf(df):
        return min(4.0, 0.8 + 1.6 * math.log10(n_notes / max(1, df)))

    stoks = [n.slug_tokens() for n in ns]
    metas = [(n.slug + " " + n.description).lower() for n in ns]
    lows = [n.lower() for n in ns]
    cjk_metas = [n.meta_cjk() for n in ns]
    cjk_bodies = [n.body_cjk() for n in ns] if q_cjk else []
    phrase_df = {}
    w_slug, w_body, df_body, body_hits = {}, {}, {}, {}
    for t in list(words):
        plural = "s?" if _ascii_token(t + "s") == t else ""
        pat = re.compile(r"(?<![a-z0-9])" + re.escape(t) + plural + r"(?![a-z0-9])")
        hits = {i for i, l in enumerate(lows) if t in l and pat.search(l)}
        df_body[t] = len(hits)
        if len(t) == 2 and df_body[t] > 8:
            words.remove(t)  # 两个字母的词(pr、ok、rg)常见的话没有区分度;留下也只能靠标题命中
            continue
        body_hits[t] = hits
        w_slug[t] = idf(3 * sum(1 for s in stoks if t in s))
        # 全库只有四五篇提到的词够具体:正文命中一次就足以说明相关。更多篇都有的词,
        # 正文里提到过要比标题/摘要里出现弱一档。两个字母的词太短,不给这个待遇。
        w_body[t] = 3.6 if df_body[t] <= 4 else idf(df_body[t]) * 0.75
        if len(t) == 2:
            w_body[t] = min(w_body[t], 2.4)
    res = {}
    for idx, (n, s, meta, low) in enumerate(zip(ns, stoks, metas, lows)):
        slug, desc = n.slug.lower(), n.description.lower()
        ev, terms = [], []  # ev = (权重, 说明);terms = 这篇笔记命中的查询词
        for t in words:
            body_hit = idx in body_hits[t]
            if t in s or t in slug or t in desc or body_hit:
                terms.append(t)
            if t in s:
                ev.append((w_slug[t], "标题含 %s" % t))
            elif t in slug:
                ev.append((w_slug[t] * 0.75, "标题含 %s" % t))
            elif t in desc:
                ev.append((2.0, "摘要含 %s" % t))
            if body_hit:
                ev.append((w_body[t], "正文含 %s(仅 %d 篇提到)" % (t, df_body[t])))
        meta_phrases = _phrases(q_cjk, n.meta_cjk())
        for p in meta_phrases:
            df = phrase_df.get(p)
            if df is None:
                df = sum(1 for metadata in cjk_metas if p in metadata)
                phrase_df[p] = df
            rare = max(0.0, min(1.0, math.log10(n_notes / max(1, 3 * df))))
            ev.append((min(4.5, 0.9 * len(p) * rare), "摘要含「%s」" % p))
        phrase_chars = sum(map(len, meta_phrases))
        positions = [n.meta_cjk().find(phrase) for phrase in meta_phrases]
        nearby_phrases = len(positions) >= 2 and max(position + len(phrase) for position, phrase in zip(positions, meta_phrases)) - min(positions) <= phrase_chars + 2
        if nearby_phrases and phrase_chars >= 4:
            combined_df = sum(1 for metadata in cjk_metas if all(phrase in metadata for phrase in meta_phrases))
            if combined_df <= 4:
                ev.append((3.6, "摘要同时含「%s」" % "」「".join(meta_phrases)))
        if q_cjk:
            body_phrases = [phrase for phrase in _phrases(q_cjk, cjk_bodies[idx], 1)
                            if len(phrase) >= 4 and phrase not in n.meta_cjk()]
            for phrase in body_phrases:
                cache_key = ("body", phrase)
                if cache_key not in phrase_df:
                    phrase_df[cache_key] = sum(1 for body in cjk_bodies if phrase in body)
                body_df = phrase_df[cache_key]
                weight = 3.6 if body_df <= 4 else idf(body_df) * 0.75
                ev.append((weight, "正文含「%s」(%d篇提到)" % (phrase, body_df)))
        bt = sum(1 for x in tri if x in low)
        if bt:
            ev.append((min(1.5, bt * 0.15), "正文命中 %d 个三字片段" % bt))
        if ev:
            ev.sort(key=lambda e: -e[0])
            res[n.key] = (sum(e[0] for e in ev), ev, terms)
    return res


def _parse_folders(folder):
    """把目录过滤参数规范化为 FOLDERS 里的标准目录集合;空值返回 None。"""
    if not folder:
        return None
    raw = [folder] if isinstance(folder, str) else list(folder)
    canon = {k.lower(): k for k in FOLDERS}
    out = set()
    for part in raw:
        for item in str(part).split(","):
            name = item.strip()
            if not name:
                continue
            key = canon.get(name.lower())
            if not key:
                raise ValueError("folder 需为以下之一: %s" % ", ".join(FOLDERS))
            out.add(key)
    return out or None


def _parse_tags_filter(tag):
    if not tag:
        return None
    raw = [tag] if isinstance(tag, str) else list(tag)
    out = {item.strip().lower() for part in raw for item in str(part).split(",") if item.strip()}
    return out or None


@_observe("recall")
def recall(query, store="all", limit=6, min_score=3.5, hops=2, decay=0.6, expand_seeds=4,
           folder=None, tag=None, since=None, until=None, source=None, include_expired=False,
           track_access=True):
    """图遍历 + 词面匹配,两份排名用 RRF 融合。过不了门槛的不算种子。
    通过条件:总分 ≥ min_score,且有一条强证据(权重 ≥ 2.5),或命中多个查询词并有
    一条中等证据(权重 ≥ 2)。多个话题可以共同支持相关性,单个泛词仍不能靠堆分过关。
    支持 folder/tag/since/until/source 元数据过滤与软过期隐藏(借鉴 OpenViking + Mem0),并返回白盒检索轨迹 trace。"""
    allowed_folders = _parse_folders(folder)
    wanted_tags = _parse_tags_filter(tag)
    since_d = _parse_iso_date(since, "since")
    until_d = _parse_iso_date(until, "until")
    if since_d and until_d and since_d > until_d:
        raise ValueError("since (%s) 不能晚于 until (%s)" % (since_d, until_d))
    source_q = (source or "").strip().lower()
    today = _today()
    ns = notes(store)
    words, q_cjk, tri = tokenize(query or "")
    filters = {}
    if wanted_tags:
        filters["tag"] = sorted(wanted_tags)
    if since_d:
        filters["since"] = since_d
    if until_d:
        filters["until"] = until_d
    if source_q:
        filters["source"] = source_q
    if include_expired:
        filters["include_expired"] = True
    trace = {
        "scanned": len(ns),
        "scope": sorted(allowed_folders) if allowed_folders else [],
        "filters": filters,
        "tokens": {"words": words, "cjk": q_cjk, "tri_count": len(tri)},
        "lexical_candidates": 0,
        "expired_hidden": 0,
        "seeds": 0,
        "folders": [],
        "hops": [],
        "converged_at": 0,
        "superseded_demoted": 0,
        "vitality_adjusted": 0,
        "low_vitality_in_candidates": 0,
    }
    empty = {"query": query, "items": [], "seeds": 0, "weak": [], "trace": trace}
    if not ns or not (query or "").strip():
        return empty
    by_key = {n.key: n for n in ns}
    entry_scope = bool(since_d or until_d or source_q)
    matched_entries = {}
    if entry_scope:
        for n in ns:
            matched_entries[n.key] = [
                entry for entry in n.entries()
                if (not since_d or entry["date"] and entry["date"] >= since_d)
                and (not until_d or entry["date"] and entry["date"] <= until_d)
                and (not source_q or source_q in entry["source"].lower())
            ]

    def matches_meta(n):
        if allowed_folders and not (n.store == "vault" and n.folder in allowed_folders):
            return False
        if wanted_tags and not ({t.lower() for t in n.tags()} & wanted_tags):
            return False
        if entry_scope and not matched_entries[n.key]:
            return False
        return True

    lexical_notes = ns
    if entry_scope:
        lexical_notes = [Note(n.store, n.path, "\n".join(entry["text"] for entry in matched_entries[n.key])) for n in ns]
    lex_raw = _lexical(lexical_notes, (words, q_cjk, tri))
    lex = {}
    for k, v in lex_raw.items():
        n = by_key[k]
        if not matches_meta(n):
            continue
        if not include_expired and n.expired(today):
            trace["expired_hidden"] += 1
            continue
        lex[k] = v
    trace["lexical_candidates"] = len(lex)

    def passes(score, ev, terms):
        supported = ev[0][0] >= 2.5 or (len(terms) >= 2 and ev[0][0] >= 2.0)
        return score >= min_score and supported

    seeds = {k: v for k, v in lex.items() if passes(*v)}
    trace["seeds"] = len(seeds)
    out = dict(empty)
    if not seeds:
        out["weak"] = [
            {"slug": by_key[k].slug, "store": by_key[k].store, "score": round(v[0], 2), "why": [e[1] for e in v[1]][:3]}
            for k, v in sorted(lex.items(), key=lambda kv: -kv[1][0])[:3]
        ]
        return out
    folder_stats = {}
    for k, v in seeds.items():
        fname = by_key[k].folder if by_key[k].store == "vault" else "study"
        st = folder_stats.setdefault(fname, [0, 0.0])
        st[0] += 1
        st[1] = max(st[1], v[0])
    trace["folders"] = [
        {"folder": f, "seeds": c, "top_score": round(s, 2)}
        for f, (c, s) in sorted(folder_stats.items(), key=lambda kv: (-kv[1][1], -kv[1][0], kv[0]))
    ]
    nodes, adj, und = _cached_graph(ns)
    superseded_by = {}  # 被谁替代:dst <- [src...](边类型 supersedes)
    for src_, dst_edges in adj.items():
        for dst_, (t_, _w, _c) in dst_edges.items():
            if t_ == "supersedes":
                superseded_by.setdefault(dst_, []).append(src_)
    ranked = sorted(seeds.items(), key=lambda kv: -kv[1][0])
    top = ranked[0][1][0]
    score, parent = {k: v[0] / top for k, v in ranked}, {}  # 所有种子都有图分
    frontier = [k for k, _ in ranked[:expand_seeds]]  # 只有最强的几个向外扩散
    converged_at = 0
    for depth in range(1, hops + 1):  # 逐层扩散,每层乘 边权重 × 衰减
        nxt = {}
        for cur in frontier:
            for dst, (etype, w, ctx) in und.get(cur, {}).items():
                cand = score[cur] * w * decay
                if dst not in seeds and cand > score.get(dst, 0.0) + 1e-9:
                    nxt[dst] = (cand, cur)
        trace["hops"].append({"depth": depth, "frontier": len(frontier), "expanded": len(nxt)})
        for dst, (cand, cur) in nxt.items():
            score[dst] = cand
            parent[dst] = cur
        frontier = list(nxt)
        if not frontier:
            converged_at = depth - 1
            break
        converged_at = depth
    trace["converged_at"] = converged_at

    def chain(key):
        steps, cur = [], key
        while cur in parent and cur not in steps:
            steps.append(cur)
            cur = parent[cur]
        steps.append(cur)
        steps.reverse()
        text = "[[%s]]" % nodes[steps[0]].slug
        for a, b in zip(steps, steps[1:]):
            text += " —%s→ [[%s]]" % (und[a][b][0], nodes[b].slug)
        return text

    by_lex = sorted(seeds, key=lambda k: (-seeds[k][0], k))
    by_graph = [
        k for k in sorted(score, key=lambda k: -score[k])
        if matches_meta(nodes[k]) and (include_expired or not nodes[k].expired(today))
    ]
    fused = {}
    for ranking, weight in ((by_lex, 0.6), (by_graph, 0.4)):
        for rank, k in enumerate(ranking, 1):
            fused[k] = fused.get(k, 0.0) + weight / (60 + rank)
    ledger = load_access_ledger()
    vit_map = {k: vitality(nodes[k], ledger=ledger, today=today) for k in fused}
    trace["vitality_adjusted"] = len(vit_map)
    trace["low_vitality_in_candidates"] = sum(
        1 for v in vit_map.values() if not v["exempt"] and v["score"] < VITALITY_LOW_THRESHOLD
    )
    # 生命周期活力温和调权(借鉴 AWS AgentCore Memory 三因子打分):
    # 乘数落在 [0.94, 1.06],仅作同档候选的决胜因子,不压倒强词面/图证据;
    # Patterns/Mistakes/Decisions 豁免时间衰减(score >= 0.75)。
    fused = {
        k: v * (1.0 + VITALITY_BOOST_RANGE * (vit_map[k]["score"] - 0.5))
        for k, v in fused.items()
    }
    trace["superseded_demoted"] = sum(1 for k in fused if nodes[k].superseded())
    fused = {
        k: (v * 0.35 if (nodes[k].superseded() or nodes[k].expired(today)) else v)
        for k, v in fused.items()
    }  # 失效/过期旧结论降权到有效笔记之后
    items = []
    for k in sorted(fused, key=lambda k: -fused[k])[:limit]:
        n = nodes[k]
        vit = vit_map[k]
        items.append({
            "slug": n.slug,
            "store": n.store,
            "folder": n.folder,
            "path": str(n.path),
            "revision": hashlib.sha256(n.text.encode("utf-8")).hexdigest()[:16],
            "kind": "直接命中" if k in seeds else "图扩展",
            "via": chain(k) if k not in seeds else "",
            "score": round(fused[k], 5),
            "lexical": round(seeds[k][0], 2) if k in seeds else 0.0,
            "graph": round(score[k], 3),
            "vitality": vit["score"],
            "access_count": vit["access_count"],
            "why": [e[1] for e in seeds[k][1]][:3] if k in seeds else [],
            "terms": seeds[k][2] if k in seeds else [],
            "superseded": [nodes[x].slug for x in superseded_by.get(k, [])],
            "expired": n.expires() if n.expired(today) else "",
            "description": re.sub(r"\s+", " ", n.description)[:110],
        })
        if entry_scope:
            items[-1]["description"] = re.sub(r"\s+", " ", matched_entries[k][-1]["text"]).strip()[:110]
            items[-1]["matches"] = [
                {"date": entry["date"], "source": entry["source"], "excerpt": re.sub(r"\s+", " ", entry["text"]).strip()[:180]}
                for entry in matched_entries[k][-3:]
            ]
    if track_access and items:
        record_access([it["slug"] for it in items], today=today)
    out.update(items=items, seeds=len(seeds))
    return out


def _format_trace(tr):
    tok = tr.get("tokens") or {}
    parts = []
    if tok.get("words"):
        parts.append("词=" + ",".join(tok["words"]))
    if tok.get("cjk"):
        parts.append("中文=%s(%d个3-gram)" % (tok["cjk"], tok.get("tri_count", 0)))
    scope = "/".join(tr["scope"]) if tr.get("scope") else "全目录"
    lines = [
        "检索轨迹:",
        "  范围: %s | 扫描 %d 篇 → 词面候选 %d → 过阈值种子 %d" % (
            scope, tr.get("scanned", 0), tr.get("lexical_candidates", 0), tr.get("seeds", 0)),
    ]
    if tr.get("filters"):
        flt = ", ".join("%s=%s" % (k, ",".join(v) if isinstance(v, list) else v) for k, v in tr["filters"].items())
        lines.append("  过滤: " + flt)
    if parts:
        lines.append("  分词: " + " ; ".join(parts))
    if tr.get("folders"):
        lines.append("  目录分布: " + " | ".join(
            "%s:%d篇(最高%.2f)" % (f["folder"], f["seeds"], f["top_score"]) for f in tr["folders"]))
    if tr.get("hops"):
        hops_s = " → ".join("第%d跳(前沿%d/扩出%d)" % (h["depth"], h["frontier"], h["expanded"]) for h in tr["hops"])
        lines.append("  图扩展: %s (收敛于第%d跳)" % (hops_s, tr.get("converged_at", 0)))
    if tr.get("expired_hidden"):
        lines.append("  过期隐藏: %d 篇 (用 --include-expired 可查看)" % tr["expired_hidden"])
    if tr.get("superseded_demoted"):
        lines.append("  失效降权: %d 篇" % tr["superseded_demoted"])
    if tr.get("vitality_adjusted"):
        lo_s = "（含 %d 篇低活力）" % tr["low_vitality_in_candidates"] if tr.get("low_vitality_in_candidates") else ""
        lines.append("  活力调权: %d 篇候选已按三因子活力分微调 [0.94, 1.06]%s" % (tr["vitality_adjusted"], lo_s))
    return "\n".join(lines)


def format_recall(r, brief=False, show_trace=False, max_chars=0):
    if not r["items"]:
        if r["weak"]:
            text = "没有足够强的命中。较弱的候选(供参考):\n" + "\n".join(
                "- [[%s]] %.2f %s" % (w["slug"], w["score"], " / ".join(w["why"])) for w in r["weak"])
        else:
            text = "no_results"
        if show_trace and r.get("trace"):
            text += "\n\n" + _format_trace(r["trace"])
        return truncate_output(text, max_chars)
    lines = ["记忆召回:「%s」(直接命中 %d 篇)" % (r["query"], r["seeds"])]
    for i, it in enumerate(r["items"], 1):
        if brief:
            lines.append("- [[%s]] — %s" % (it["slug"], it["description"][:70]))
            continue
        lines.append("%d. [[%s]]  [%s]  %s" % (i, it["slug"], it["kind"], it["folder"]))
        lines.append("   路径: %s" % it["path"])
        if it["why"]:
            lines.append("   依据: %s" % " / ".join(it["why"]))
        if it["terms"]:
            lines.append("   命中词: %s" % ", ".join(it["terms"]))
        if it["via"]:
            lines.append("   到达: %s" % it["via"])
        if it["description"]:
            lines.append("   摘要: %s" % it["description"])
        for entry in it.get("matches", []):
            lines.append("   匹配记录: %s | %s — %s" % (entry["date"], entry["source"], entry["excerpt"]))
        if it.get("superseded"):
            lines.append("   ⚠ 已被 %s 替代(status: superseded,仅作历史参考)" % ", ".join("[[%s]]" % s for s in it["superseded"]))
        if it.get("expired"):
            lines.append("   ⚠ 已于 %s 过期(expires,仅作历史参考)" % it["expired"])
    if show_trace and r.get("trace"):
        lines.append("")
        lines.append(_format_trace(r["trace"]))
    return truncate_output("\n".join(lines), max_chars)


# ---------- 写入前去重 ----------

def _norm(s):
    return re.sub(r"[^0-9a-z\u4e00-\u9fff]+", "", s.lower())


def _grams(s, n=4):
    return {s[i:i + n] for i in range(len(s) - n + 1)}


def split_facts(text):
    """按句号/分号/换行切成一句一条的事实;去掉行首项目符号。"""
    facts = []
    for raw in re.split(r"(?<=[。！？!?；;])\s*|\n+", text or ""):
        s = raw.strip().lstrip("-*•· ").strip()
        if len(_norm(s)) >= 8:
            facts.append(s)
    return facts[:40]


def _fact_key(fact):
    return fact.strip().rstrip("。！？!?；;")


def _cached_dedupe_index(ns):
    """复用同一 vault 快照的 4-gram 倒排索引,常驻会话连续写入无需全库重建。"""
    sig = _corpus_sig(ns)
    if sig is not None and sig in _DEDUPE_CACHE:
        return _DEDUPE_CACHE[sig]
    inv, owners = {}, []
    for n in ns:
        if n.store != "vault" or n.folder not in FOLDERS:
            continue  # 只对正式记忆去重;meta/ 和学习库不算
        for para in n.body.split("\n"):
            p = _norm(para)
            if len(p) < 8:
                continue
            idx = len(owners)
            owners.append((n, para.strip().lstrip("-*•· ").strip()[:100],
                           {_fact_key(fact) for fact in split_facts(para)}))
            for g in _grams(p):
                s = inv.get(g)
                if s is None:
                    inv[g] = {idx}
                else:
                    s.add(idx)
    if sig is not None:
        if len(_DEDUPE_CACHE) >= 2:
            _DEDUPE_CACHE.clear()
        _DEDUPE_CACHE[sig] = (inv, owners)
    return inv, owners


def dedupe(facts, ns):
    """仅跳过相同句子;4-gram 重合只用于发现疑似冲突,保留否定、数字与标识符更正。"""
    inv, owners = _cached_dedupe_index(ns)
    judged = []
    for f in facts:
        gs = _grams(_norm(f))
        best, hit = 0.0, None
        known = False
        if gs:
            cand = {}
            for g in gs:
                for idx in inv.get(g, ()):
                    cand[idx] = cand.get(idx, 0) + 1
            for idx, c in cand.items():
                if _fact_key(f) in owners[idx][2]:
                    best, hit, known = 1.0, idx, True
                    break
                if c / len(gs) > best:
                    best, hit = c / len(gs), idx
        item = {"fact": f, "state": "known" if known else "new", "overlap": round(best, 2)}
        if hit is not None:
            owner_note, excerpt, _ = owners[hit]
            item["in"] = owner_note.slug
            if best >= 0.30:
                item["excerpt"] = excerpt
        judged.append(item)
    return judged


# ---------- 三个原语里会写文件的两个 ----------

def _slugify(title):
    s = re.sub(r"[^a-z0-9]+", "-", (title or "").lower()).strip("-")
    if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", s) or len(s) > 80:
        raise ValueError("title 需为英文短横线 slug(如 sample-tool-preference),收到: %r" % title)
    return s


def _yaml_str(s):
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _find_unique(ns, ref):
    hits = [n for n in ns if n.slug == ref or n.path.name == ref]
    if not hits:
        raise ValueError("找不到笔记: %s" % ref)
    if len(hits) > 1:
        raise ValueError("slug 不唯一(%s),请用 文件夹/slug 指定" % ", ".join(str(h.path) for h in hits))
    return hits[0]


def _check_links(links, ns):
    out = []
    for l in links or []:
        if isinstance(l, str):  # CLI 写法 "slug:type:说明"
            parts = l.split(":", 2)
            if len(parts) < 2:
                raise ValueError('link 写法应为 "slug:type:说明": %r' % l)
            l = {"to": parts[0].strip(), "type": parts[1].strip(), "note": parts[2].strip() if len(parts) > 2 else ""}
        l = {"to": l.get("to", "").strip(), "type": l.get("type", "entity").strip(), "note": str(l.get("note", "")).strip()}
        if l["type"] not in EDGE_TYPES:
            raise ValueError("边的类型需为以下之一: %s" % ", ".join(EDGE_TYPES))
        if l["type"] != "entity" and not l["note"]:
            raise ValueError("%s 类型的边需要一句说明(为什么)" % l["type"])
        _find_unique(ns, l["to"])
        l["note"] = l["note"].replace('"', "'")
        out.append(l)
    return out


def _add_relations(text, links, date):
    """把若干条带类型的边写进 frontmatter 的 relations 列表,其余内容原样不动。"""
    lines = text.split("\n")
    if not lines or lines[0].strip() != "---":
        return text, 0
    end = next((i for i in range(1, len(lines)) if lines[i].strip() == "---"), None)
    if end is None:
        return text, 0
    block = []
    for l in links:
        block += ['  - to: "[[%s]]"' % l["to"], "    type: %s" % l["type"],
                  "    note: %s" % _yaml_str(l["note"]), "    created: %s" % date]
    at = next((i for i in range(1, end) if re.match(r"^relations:\s*$", lines[i])), None)
    if at is None:
        lines[end:end] = ["relations:"] + block
    else:
        j = at + 1
        while j < end and lines[j].startswith(" "):
            j += 1
        lines[j:j] = block
    return "\n".join(lines), len(links)


def _mark_superseded(text, by_slug, date):
    """supersedes 边的联动(Graphiti 的"失效而非删除"):旧笔记打 status: superseded,
    并在正文顶部加一行指向替代笔记的指针;已是失效状态的不重复处理。"""
    lines = text.split("\n")
    if not lines or lines[0].strip() != "---":
        return text, False
    end = next((i for i in range(1, len(lines)) if lines[i].strip() == "---"), None)
    if end is None:
        return text, False
    changed = False
    at = next((i for i in range(1, end) if re.match(r"^status:\s*", lines[i])), None)
    if at is None:
        lines[end:end] = ["status: superseded"]
        changed = True
    elif lines[at].strip() != "status: superseded":
        lines[at] = "status: superseded"  # vault 约定"废弃内容标注 status: superseded",替换状态字段即是执行该约定
        changed = True
    if "已被 [[%s]] 替代" % by_slug not in text:
        lines[end + 1:end + 1] = ["**%s 已被 [[%s]] 替代**(status: superseded,以替代笔记为准)。" % (date, by_slug), ""]
        changed = True
    return "\n".join(lines), changed


def rebuild_index():
    """重建 Index.md。返回 (是否成功, 输出)。屏幕输出一律吞掉——钩子和 MCP 的 stdout 是协议通道。"""
    import rebuild_index
    rebuild_index.VAULT = root("vault")
    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf):
            rebuild_index.main()
    except SystemExit as e:
        return False, (buf.getvalue() or str(e)).strip()
    return True, buf.getvalue().strip()


def _write(path, text):
    """原子写入:先写同目录临时文件再 os.replace,避免多 Agent 并发写残。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=str(path.parent),
            prefix=".%s." % path.name, suffix=".tmp", delete=False,
        ) as f:
            tmp_path = f.name
            f.write(text)
            f.flush()
        os.replace(tmp_path, path)
        tmp_path = None
    finally:
        if tmp_path:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
    p_str = str(path)
    for k in [k for k in _NOTE_CACHE if k[1] == p_str]:
        _NOTE_CACHE.pop(k, None)
    if path.suffix == ".md":
        _GRAPH_CACHE.clear()
        _DEDUPE_CACHE.clear()


def _set_fm_scalar(text, key, value):
    """设置或更新 frontmatter 里的单个标量字段(如 expires)。"""
    lines = text.split("\n")
    if not lines or lines[0].strip() != "---":
        return text
    end = next((i for i in range(1, len(lines)) if lines[i].strip() == "---"), None)
    if end is None:
        return text
    at = next((i for i in range(1, end) if re.match(r"^%s:\s*" % re.escape(key), lines[i])), None)
    line = "%s: %s" % (key, value)
    if at is None:
        lines[end:end] = [line]
    else:
        lines[at] = line
    return "\n".join(lines)


@contextlib.contextmanager
def _write_lock(dry_run=False, lock_path=None):
    if dry_run:
        yield
        return
    lock_path = lock_path or root("vault") / ".memory-engine.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open("a+b") as lock_file:
        if os.name == "nt":
            import msvcrt
            if lock_file.tell() == 0:
                lock_file.write(b"\0")
                lock_file.flush()
            lock_file.seek(0)
            msvcrt.locking(lock_file.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            if os.name == "nt":
                lock_file.seek(0)
                msvcrt.locking(lock_file.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)


@_observe("remember")
def remember(text, title, description, folder, source="memory-engine", heading=None,
             append_to=None, links=None, expires=None, anchor_time=False, dry_run=False):
    """写入事务覆盖去重、读取、追加及索引重建;dry_run 不创建锁文件。"""
    with _write_lock(dry_run):
        return _remember(text, title, description, folder, source, heading,
                         append_to, links, expires, anchor_time, dry_run)


def _remember(text, title, description, folder, source="memory-engine", heading=None,
             append_to=None, links=None, expires=None, anchor_time=False, dry_run=False):
    """写一条记忆。已知的事实跳过;新事实追加到它们所属的笔记,没有归属就新建。
    返回回执:写到了哪、哪些被跳过及出处、疑似口径冲突候选(≥30% 重合)与相对时间警告。
    anchor_time=True 时自动为未锚定日期的相对时间词补上绝对日期。dry_run=True 只给方案不落盘。"""
    if folder not in FOLDERS:
        raise ValueError("folder 需为以下之一: %s" % ", ".join(FOLDERS))
    slug = _slugify(title)
    expires_d = _parse_iso_date(expires, "expires")
    description = re.sub(r"\s+", " ", description or "").strip()
    if not description:
        raise ValueError("desc 必填:一句话说明这条记忆是什么")
    facts = split_facts(text)
    if not facts:
        raise ValueError("text 里没有可记录的句子(每句至少 8 个有效字符)")
    ns = notes("vault")
    judged = dedupe(facts, ns)
    new = [j["fact"] for j in judged if j["state"] == "new"]
    known = [{"fact": j["fact"], "in": j.get("in"), "overlap": j["overlap"]} for j in judged if j["state"] == "known"]
    conflicts = [
        {"fact": j["fact"], "with": j["in"], "overlap": j["overlap"], "excerpt": j.get("excerpt", "")}
        for j in judged
        if j["state"] == "new" and j.get("in") and j["overlap"] >= 0.30
    ][:5]
    date = _today()
    warnings = []
    time_anchored = 0
    if new:
        processed = []
        for f in new:
            rel_terms = detect_relative_time(f)
            if rel_terms:
                if anchor_time:
                    f, changed = anchor_relative_time(f, base_date=date)
                    if changed:
                        time_anchored += 1
                else:
                    warnings.append({
                        "type": "relative_time",
                        "fact": f,
                        "terms": rel_terms,
                        "hint": "含未锚定日期的相对时间词(%s),建议写明绝对日期(如 %s)或传 --anchor-time 自动锚定" % (
                            "/".join(rel_terms), date),
                    })
            processed.append(f)
        new = processed
    by_slug = {n.slug: n for n in ns if n.folder in FOLDERS}
    receipt = {"action": None, "dry_run": bool(dry_run), "folder": folder, "slug": slug, "path": None,
               "written": [], "already_known": known, "possible_conflicts": conflicts,
               "warnings": warnings, "time_anchored": time_anchored,
               "links_added": 0, "index_rebuilt": False}
    if expires_d:
        receipt["expires"] = expires_d
    if not new:
        where = sorted({k["in"] for k in known if k["in"]})
        receipt["action"] = "skipped"
        receipt["reason"] = "全部事实已存在于: " + ", ".join("[[%s]]" % w for w in where)
        return receipt
    links = _check_links(links, ns)
    target = None
    if append_to:
        target = _find_unique(ns, append_to)
    elif slug in by_slug:
        target = by_slug[slug]  # 同名笔记已存在 → 追加,不覆盖
    elif known:
        cand = by_slug.get(Counter(k["in"] for k in known if k["in"]).most_common(1)[0][0])
        if cand is not None and cand.folder == folder:
            target = cand  # 仅在同目录时自动归并追加;跨目录新建不静默串台
    block = "\n".join("- " + f for f in new)
    if target is not None:
        content = target.text.rstrip("\n") + "\n\n**%s 追加**(来源:%s):\n%s\n" % (date, source, block)
        content = _set_fm_scalar(content, "updated", date)
        content = _set_fm_scalar(content, "description", _yaml_str(description))
        added = 0
        if links:
            content, added = _add_relations(content, links, date)
        if expires_d:
            content = _set_fm_scalar(content, "expires", expires_d)
    else:
        head = ["---", "title: %s" % slug, "description: %s" % _yaml_str(description),
                "tags:", "  - 记忆引擎", "  - %s" % FOLDERS[folder], "folder: %s" % folder,
                "source: %s" % _yaml_str(source), "created: %s" % date]
        if expires_d:
            head.append("expires: %s" % expires_d)
        content = "\n".join(head + ["---", "", "# %s" % (heading or slug), "", block, ""])
        added = 0
        if links:
            content, added = _add_relations(content, links, date)
        receipt["path"] = str(root("vault") / folder / (slug + ".md"))
    receipt.update(action="appended" if target is not None else "created", written=new, links_added=added)
    if target is not None:
        receipt["path"] = str(target.path)
    # 近邻提醒(A-MEM 式):新记忆入库时列出最相关的既有笔记,提示"可能值得 link";
    # 确定性代码负责发现,建不建边由人/LLM 判断。已 link 过的目标和本篇自己不列。
    linked_slugs = {l["to"] for l in links}
    near = [it for it in recall(" ".join(new), store="vault", limit=4, track_access=False)["items"]
            if it["slug"] != slug and (target is None or it["slug"] != target.slug) and it["slug"] not in linked_slugs]
    receipt["neighbors"] = [{"slug": x["slug"], "description": x["description"][:80]} for x in near[:3]]
    if folder == "Decisions":
        receipt["hint"] = "决策记录请按 Decisions/决策记录模板.md 补齐 问题→选项→决定→理由"
    if dry_run:
        receipt["preview"] = content if target is None else "(追加到文末)\n" + block
        return receipt
    _write(pathlib.Path(receipt["path"]), content)
    ok, msg = rebuild_index()
    receipt["index_rebuilt"] = ok
    if not ok:
        receipt["index_error"] = msg
    return receipt


def distill(store="vault"):
    """L0 沉淀检查(借鉴 TencentDB Agent Memory 的分层提炼):列出还没有被上层记忆
    (Entities/Patterns/Mistakes/Decisions)引用过的 Sessions 笔记——它们是还没提炼过
    一次的原始证据。同层 Sessions 之间的引用不算;meta/ 的引用不算。
    提炼办法:用 remember 把稳定结论写成 Entities/Patterns,带 --link "<session-slug>:entity:提炼自该记录",
    溯源边一旦建立,这篇 Sessions 就从待提炼清单消失。"""
    ns = notes(store)
    sess = [n for n in ns if n.store == "vault" and n.folder == "Sessions"]
    upper = {n.key for n in ns if n.store == "vault" and n.folder in FOLDERS and n.folder != "Sessions"}
    _, adj, _ = _cached_graph(ns)
    promoted = set()
    for src, dst_edges in adj.items():
        if src in upper:
            promoted.update(dst_edges.keys())
    pending = [
        {"slug": n.slug, "path": str(n.path), "date": n.date(),
         "description": re.sub(r"\s+", " ", n.description)[:100]}
        for n in sorted(sess, key=lambda x: (x.date() or "9999-99-99", x.slug))
        if n.key not in promoted
    ]
    return {"total": len(sess), "consolidated": len(sess) - len(pending), "pending": pending}


@_observe("link")
def link(src, dst, etype, note="", store=None, dry_run=False):
    """在同一写入事务内更新关系与替代状态。"""
    with _write_lock(dry_run):
        return _link(src, dst, etype, note, store, dry_run)


def _link(src, dst, etype, note="", store=None, dry_run=False):
    """给 src 笔记加一条指向 dst 的带类型的边。同一对 (目标, 类型) 已存在则不重复加。"""
    ns = notes(store or "all")
    s, d = _find_unique(ns, src), _find_unique(ns, dst)
    if etype not in EDGE_TYPES:
        raise ValueError("边的类型需为以下之一: %s" % ", ".join(EDGE_TYPES))
    note = note.strip().replace('"', "'")
    if etype != "entity" and not note:
        raise ValueError("%s 类型的边需要一句说明(为什么)" % etype)
    receipt = {"action": None, "from": s.slug, "to": d.slug, "type": etype, "path": str(s.path), "dry_run": bool(dry_run)}
    if any(r.get("to", "").strip("[]") == d.slug and r.get("type", "entity") == etype for r in parse_relations(s.fm)):
        receipt["action"] = "exists"
        return receipt
    content, _ = _add_relations(s.text, [{"to": d.slug, "type": etype, "note": note}], _today())
    receipt["action"] = "linked"
    if etype == "supersedes":
        new_dst, changed = _mark_superseded(d.text, s.slug, _today())
        receipt["superseded_marked"] = changed
        if changed and not dry_run:
            _write(d.path, new_dst)
    if dry_run:
        return receipt
    _write(s.path, content)
    return receipt


# ---------- 读:关键词检索 / 按行读 / 索引 ----------

def search(query, store="all", limit=10, max_chars=0):
    cmd = ["rg", "-i", "-n", "--no-heading", "--glob", "*.md"]
    cmd += ["--glob=%s" % e for e in EXCLUDES]
    cmd += ["--", query] + [str(root(s)) for s in stores_of(store)]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=15)
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return "error: rg(ripgrep) 不可用或超时"
    lines = [l for l in proc.stdout.splitlines() if l.strip()]
    if not lines:
        return "no_results"
    return truncate_output("\n".join(lines[: max(1, limit) * 3]), max_chars)


def resolve_read(path, store="vault"):
    """把路径或 slug 解析成库内的文件;只允许两个记忆库目录之下。"""
    p = pathlib.Path(path).expanduser()
    if not p.is_absolute():
        if store not in DEFAULT_ROOTS:
            raise ValueError("按相对路径或 slug 读取时需指定 store(vault / study)")
        if "/" not in path and not path.endswith(".md"):
            return _find_unique(notes(store), path).path
        p = root(store) / p
    rp = p.resolve()
    for s in DEFAULT_ROOTS:
        try:
            rp.relative_to(root(s).resolve())
            return rp
        except ValueError:
            continue
    raise ValueError("path 越界:仅允许记忆库目录之下")


_GENERIC_TAGS = {"记忆引擎", "zcode记忆", "meta"} | set(FOLDERS.values())


def _store_of_path(rp):
    for s in DEFAULT_ROOTS:
        try:
            rp.relative_to(root(s).resolve())
            return s
        except ValueError:
            continue
    return "vault"


def _note_outline(lines):
    """提取笔记的 Markdown 标题目录(带 1-based 行号)与前若干要点行,跳过 frontmatter 与围栏代码块。"""
    body_start = 0
    if lines and lines[0].strip() == "---":
        end = next((i for i in range(1, len(lines)) if lines[i].strip() == "---"), None)
        if end is not None:
            body_start = end + 1
    headings, preview, in_fence = [], [], False
    preview_chars = 0
    for idx in range(body_start, len(lines)):
        raw = lines[idx]
        s = raw.strip()
        if s.startswith(("```", "~~~")):
            in_fence = not in_fence
            continue
        if in_fence or not s:
            continue
        if re.match(r"^#{1,4}\s+\S", s):
            headings.append((idx + 1, s))
            continue
        if re.fullmatch(r"[-*_]{3,}", s):
            continue
        if len(preview) < 8 and preview_chars < 1200:
            clip = s[:180] + ("…" if len(s) > 180 else "")
            preview.append((idx + 1, clip))
            preview_chars += len(clip)
    return headings, preview


def _format_note_l0_l1(rp, text, store_name, level, ns=None, note=None):
    """按 OpenViking L0/L1 渐进加载口径,确定性生成单篇笔记的抽象(L0)或概览(L1)。"""
    lines = text.split("\n")
    if note is None:
        note = Note(store_name, rp, text)
    nodes, adj = {}, {}
    if level == "L1" or note.superseded():
        if ns is None:
            ns = notes(store_name)
        nodes, adj, _ = _cached_graph(ns)
    superseded_by = [
        nodes[src].slug
        for src, edges in adj.items()
        if note.key in edges and edges[note.key][0] == "supersedes"
    ]
    desc = re.sub(r"\s+", " ", note.description).strip()
    if not desc:
        _, preview = _note_outline(lines)
        desc = preview[0][1] if preview else "(无摘要)"
    folder_label = note.folder if store_name == "vault" else "study"
    out = ["# [%s] %s (%s | %s)" % (level, note.slug, folder_label, store_name), "路径: %s" % rp]
    if note.date():
        out.append("日期: %s" % note.date())
    tags = note.tags()
    if tags:
        out.append("标签: %s" % ", ".join(tags))
    if note.superseded():
        by = ", ".join("[[%s]]" % s for s in superseded_by) if superseded_by else "新笔记"
        out.append("状态: ⚠ superseded (已被 %s 替代)" % by)
    if note.expires():
        out.append("有效期: %s%s" % (note.expires(), " (⚠ 已过期)" if note.expired() else ""))
    out.append("摘要: %s" % desc)
    out.append("规模: %d 行" % len(lines))
    if level == "L0":
        return "\n".join(out)

    headings, preview = _note_outline(lines)
    if headings:
        out.append("")
        out.append("## 结构目录")
        for lineno, h in headings[:24]:
            out.append("- [L%d] %s" % (lineno, h))
        if len(headings) > 24:
            out.append("- … 其余 %d 个标题略" % (len(headings) - 24))
    if preview:
        out.append("")
        out.append("## 要点预览")
        for lineno, line in preview:
            out.append("- [L%d] %s" % (lineno, line))
    outgoing = [
        (nodes[dst].slug, etype, ctx)
        for dst, (etype, _w, ctx) in sorted(adj.get(note.key, {}).items(), key=lambda kv: (-kv[1][1], kv[0]))
        if dst in nodes
    ]
    incoming = [
        (nodes[src].slug, edges[note.key][0], edges[note.key][2])
        for src, edges in adj.items()
        if note.key in edges and src in nodes
    ]
    incoming.sort(key=lambda x: (-EDGE_TYPES.get(x[1], 0), x[0]))
    if outgoing or incoming:
        out.append("")
        out.append("## 关联关系")
        for slug, etype, ctx in outgoing[:8]:
            out.append("- 出边 —%s→ [[%s]]%s" % (etype, slug, (" (%s)" % ctx) if ctx else ""))
        for slug, etype, ctx in incoming[:8]:
            out.append("- 入边 ←%s— [[%s]]%s" % (etype, slug, (" (%s)" % ctx) if ctx else ""))
    out.append("")
    out.append("提示: 如需正文细节,调用 read --level L2 --start <行号> 按需下钻。")
    return "\n".join(out)


@_observe("read")
def read(path, start_line=1, end_line=200, store="vault", level="L2", max_chars=0, track_access=True):
    """分层读取笔记(借鉴 OpenViking L0/L1/L2 渐进加载):
    L0 = 元数据 + 一句话摘要; L1 = L0 + 带行号标题目录 + 要点预览 + 图邻域; L2 = 正文按行读取。"""
    lvl = (level or "L2").strip().upper()
    if lvl not in ("L0", "L1", "L2"):
        raise ValueError("level 需为 L0 / L1 / L2 之一,收到: %r" % level)
    ns = None
    note = None
    p = pathlib.Path(path).expanduser()
    if not p.is_absolute() and "/" not in path and not path.endswith(".md"):
        if store not in DEFAULT_ROOTS:
            raise ValueError("按相对路径或 slug 读取时需指定 store(vault / study)")
        ns = notes(store)
        note = _find_unique(ns, path)
        rp = note.path.resolve()
        # 仍走路径白名单校验
        resolve_read(str(rp), store)
    else:
        rp = resolve_read(path, store)
    if not rp.is_file():
        return "not_found: %s" % path
    if track_access:
        hit_slug = note.slug if note is not None else (rp.stem if rp.suffix == ".md" else "")
        if hit_slug and hit_slug not in ("Index", "AGENTS", "CLAUDE", "README", "SAMPLE_VAULT"):
            record_access([hit_slug])
    text = note.text if note is not None else rp.read_text(encoding="utf-8", errors="replace")
    if lvl in ("L0", "L1"):
        store_name = note.store if note is not None else _store_of_path(rp)
        return truncate_output(
            _format_note_l0_l1(rp, text, store_name, lvl, ns=ns if (ns and store_name == store) else None, note=note),
            max_chars,
        )
    lines = text.split("\n")
    start = max(1, int(start_line))
    end = min(len(lines), max(int(end_line), start), start + 399)
    return truncate_output("# %s (lines %d-%d of %d)\n%s" % (rp, start, end, len(lines), "\n".join(lines[start - 1:end])), max_chars)


def _folder_summary(folder, folder_notes, und):
    today = _today()
    superseded = sum(1 for n in folder_notes if n.superseded())
    expired = sum(1 for n in folder_notes if not n.superseded() and n.expired(today))
    tag_counts = Counter(t for n in folder_notes for t in n.tags() if t not in _GENERIC_TAGS)
    by_deg = sorted(folder_notes, key=lambda n: (-len(und.get(n.key, {})), n.slug))
    hubs = [
        {"slug": n.slug, "degree": len(und.get(n.key, {})), "description": re.sub(r"\s+", " ", n.description)[:80]}
        for n in by_deg[:3] if len(und.get(n.key, {})) > 0
    ]
    by_date = sorted(folder_notes, key=lambda n: (n.date() or "", n.slug), reverse=True)
    recent = [
        {"slug": n.slug, "date": n.date(), "description": re.sub(r"\s+", " ", n.description)[:80]}
        for n in by_date[:3]
    ]
    return {
        "folder": folder,
        "label": FOLDERS.get(folder, folder),
        "total": len(folder_notes),
        "active": len(folder_notes) - superseded - expired,
        "superseded": superseded,
        "expired": expired,
        "top_tags": [t for t, _ in tag_counts.most_common(5)],
        "hubs": hubs,
        "recent": recent,
    }


def overview(target="", store="vault"):
    """按需生成的 L1 目录/笔记结构概览(借鉴 OpenViking 语义容器,纯确定性计算、零 LLM 成本、永不漂移)。
    target 为空 = 全库五目录语义容器概览; target 为目录名 = 单目录 L1 概览; target 为 slug/路径 = 单篇 L1 概览。"""
    t = (target or "").strip()
    if t:
        canon = {k.lower(): k for k in FOLDERS}
        if t.lower() == "study":
            st_notes = notes("study")
            items = [
                {"slug": n.slug, "lines": len(n.text.split("\n")),
                 "description": re.sub(r"\s+", " ", n.description)[:100]}
                for n in st_notes
            ]
            return {"kind": "study", "root": str(root("study")), "total": len(items), "notes": items}
        if t.lower() in canon:
            fname = canon[t.lower()]
            ns = notes("vault")
            _, _, und = _cached_graph(ns)
            fnotes = [n for n in ns if n.folder == fname]
            summary = _folder_summary(fname, fnotes, und)
            summary["kind"] = "folder"
            today = _today()
            summary["notes"] = [
                {
                    "slug": n.slug,
                    "date": n.date(),
                    "superseded": n.superseded(),
                    "expired": n.expired(today),
                    "degree": len(und.get(n.key, {})),
                    "description": re.sub(r"\s+", " ", n.description)[:100],
                }
                for n in sorted(fnotes, key=lambda x: (x.superseded() or x.expired(today), -len(und.get(x.key, {})), x.slug))
            ]
            return summary
        return {"kind": "note", "target": t, "store": store, "text": read(t, store=store, level="L1")}

    if store == "study":
        return overview("study", store="study")
    ns = notes("vault")
    _, _, und = _cached_graph(ns)
    containers = []
    for fname in FOLDERS:
        fnotes = [n for n in ns if n.folder == fname]
        containers.append(_folder_summary(fname, fnotes, und))
    res = {
        "kind": "vault",
        "root": str(root("vault")),
        "total": sum(c["total"] for c in containers),
        "folders": containers,
    }
    if store == "all" and root("study").is_dir():
        st_notes = notes("study")
        res["study"] = {"root": str(root("study")), "total": len(st_notes)}
    return res


def format_overview(r, max_chars=0):
    if r["kind"] == "note":
        return truncate_output(r["text"], max_chars)
    if r["kind"] == "study":
        lines = ["# [L1] study 学习库概览 (%d 篇)" % r["total"], "路径: %s" % r["root"], ""]
        for it in r["notes"]:
            lines.append("- [[%s]] (%d行) — %s" % (it["slug"], it["lines"], it["description"] or "(无摘要)"))
        return truncate_output("\n".join(lines), max_chars)
    if r["kind"] == "folder":
        lines = [
            "# [L1] %s（%s）概览 — 共 %d 篇（有效 %d，已失效 %d）" % (
                r["folder"], r["label"], r["total"], r["active"], r["superseded"]),
        ]
        if r["top_tags"]:
            lines.append("高频标签: %s" % ", ".join(r["top_tags"]))
        if r["hubs"]:
            lines.append("枢纽节点: " + " ; ".join("[[%s]](度%d)" % (h["slug"], h["degree"]) for h in r["hubs"]))
        lines.append("")
        for it in r["notes"]:
            badges = []
            if it["superseded"]:
                badges.append("[superseded]")
            if it.get("expired"):
                badges.append("[expired]")
            badge = (" " + " ".join(badges)) if badges else ""
            lines.append("- [[%s]]%s — %s" % (it["slug"], badge, it["description"] or "(无摘要)"))
        return truncate_output("\n".join(lines), max_chars)
    lines = ["# [L1] 记忆库目录概览 — 共 %d 篇" % r["total"], "路径: %s" % r["root"]]
    for c in r["folders"]:
        lines.append("")
        lines.append("## %s（%s，%d 篇；有效 %d / 失效 %d）" % (
            c["folder"], c["label"], c["total"], c["active"], c["superseded"]))
        if c["top_tags"]:
            lines.append("- 标签: %s" % ", ".join(c["top_tags"]))
        if c["hubs"]:
            lines.append("- 枢纽: " + " ; ".join("[[%s]](度%d)" % (h["slug"], h["degree"]) for h in c["hubs"]))
        if c["recent"]:
            lines.append("- 最近: " + " ; ".join(
                "[[%s]]%s" % (x["slug"], ("(%s)" % x["date"]) if x["date"] else "") for x in c["recent"]))
    if r.get("study"):
        lines.append("")
        lines.append("## study（学习笔记库，%d 篇）" % r["study"]["total"])
        lines.append("- 路径: %s（用 overview study 查看明细）" % r["study"]["root"])
    return truncate_output("\n".join(lines), max_chars)


def doctor(store="vault"):
    """记忆库确定性健康巡检:查断链、已过期、已失效、缺必填 frontmatter、孤岛笔记与待提炼 Sessions。"""
    ns_v = notes("vault")
    ns_all = ns_v + (notes("study") if store == "all" and root("study").is_dir() else [])
    formal = [n for n in ns_v if n.folder in FOLDERS]
    valid_slugs = {n.slug for n in ns_all}
    _, adj, und = _cached_graph(ns_all)
    today = _today()
    broken_links = []
    seen_broken = set()
    ignore_stems = {"看板", "记忆看板", "Index", "index", "CLAUDE", "AGENTS"}
    for n in formal:
        refs = []
        for rel in parse_relations(n.fm):
            refs.append(rel.get("to", "").strip("[]"))
        for m in WIKILINK.finditer(n.body):
            refs.append(m.group(1))
        for raw in refs:
            ref = raw.split("|")[0].split("#")[0].strip()
            if not ref or ref.startswith(("http://", "https://", "<")) or ">" in ref:
                continue
            stem = pathlib.PurePosixPath(ref).stem
            if stem and stem not in valid_slugs and stem not in ignore_stems:
                pair = (n.slug, stem)
                if pair not in seen_broken:
                    seen_broken.add(pair)
                    broken_links.append({"from": n.slug, "folder": n.folder, "missing": stem})
    expired = [
        {"slug": n.slug, "folder": n.folder, "expires": n.expires()}
        for n in formal if n.expired(today)
    ]
    superseded = [
        {"slug": n.slug, "folder": n.folder}
        for n in formal if n.superseded()
    ]
    missing_fm = []
    for n in formal:
        miss = []
        if not n.description.strip():
            miss.append("description")
        if not fm_scalar(n.fm, "folder"):
            miss.append("folder")
        if not n.date():
            miss.append("date")
        if miss:
            missing_fm.append({"slug": n.slug, "folder": n.folder, "missing": miss})
    orphans = [
        {"slug": n.slug, "folder": n.folder}
        for n in formal if len(und.get(n.key, {})) == 0 and not n.superseded() and not n.expired(today)
    ]
    ledger = load_access_ledger()
    low_vitality = []
    for n in formal:
        if n.superseded() or n.expired(today):
            continue
        v = vitality(n, ledger=ledger, today=today)
        if not v["exempt"] and v["score"] < VITALITY_LOW_THRESHOLD:
            low_vitality.append({
                "slug": n.slug,
                "folder": n.folder,
                "score": v["score"],
                "age_days": v["age_days"],
                "idle_days": v["idle_days"],
                "access_count": v["access_count"],
                "description": re.sub(r"\s+", " ", n.description)[:80],
            })
    low_vitality.sort(key=lambda x: (x["score"], -x["idle_days"], x["slug"]))
    pending_distill = distill("vault")["pending"]
    return {
        "root": str(root("vault")),
        "total": len(formal),
        "broken_links": broken_links,
        "expired": expired,
        "superseded": superseded,
        "missing_frontmatter": missing_fm,
        "orphans": orphans,
        "low_vitality": low_vitality,
        "pending_distill": pending_distill,
    }


def format_doctor(r):
    low_v = r.get("low_vitality", [])
    lines = [
        "# 记忆库健康巡检 (%s) — 共 %d 篇正式记忆" % (r["root"], r["total"]),
        "- 断链: %d | 已过期: %d | 已失效(superseded): %d | 缺必填 frontmatter: %d | 孤岛笔记: %d | 低活力(<%.2f): %d | 待提炼 Sessions: %d" % (
            len(r["broken_links"]), len(r["expired"]), len(r["superseded"]),
            len(r["missing_frontmatter"]), len(r["orphans"]),
            VITALITY_LOW_THRESHOLD, len(low_v), len(r["pending_distill"])),
    ]
    if r["broken_links"]:
        lines.append("")
        lines.append("## 断链（前 15 条）")
        for b in r["broken_links"][:15]:
            lines.append("- [[%s]] (%s) → 缺失 [[%s]]" % (b["from"], b["folder"], b["missing"]))
    if r["expired"]:
        lines.append("")
        lines.append("## 已过期笔记")
        for x in r["expired"][:15]:
            lines.append("- [[%s]] (%s) — expires: %s" % (x["slug"], x["folder"], x["expires"]))
    if r["missing_frontmatter"]:
        lines.append("")
        lines.append("## 缺必填 frontmatter（前 15 条）")
        for m in r["missing_frontmatter"][:15]:
            lines.append("- [[%s]] (%s) — 缺 %s" % (m["slug"], m["folder"], ", ".join(m["missing"])))
    if r["orphans"]:
        lines.append("")
        lines.append("## 孤岛笔记（零入出边，前 15 条）")
        for o in r["orphans"][:15]:
            lines.append("- [[%s]] (%s)" % (o["slug"], o["folder"]))
    if low_v:
        lines.append("")
        lines.append("## 低活力记忆（衰减分 < %.2f，仅统计 Sessions/Entities，供评估归档或提炼，前 15 条）" % VITALITY_LOW_THRESHOLD)
        for lv in low_v[:15]:
            desc = (" — " + lv["description"]) if lv.get("description") else ""
            lines.append("- [[%s]] (%s) — 活力 %.2f（产生 %d 天 / 闲置 %d 天 / 访问 %d 次）%s" % (
                lv["slug"], lv["folder"], lv["score"], lv["age_days"], lv["idle_days"], lv["access_count"], desc))
    if r["pending_distill"]:
        lines.append("")
        lines.append("## 待提炼 Sessions")
        for p in r["pending_distill"][:10]:
            lines.append("- %s [[%s]] — %s" % (p["date"] or "无日期", p["slug"], p["description"]))
    return "\n".join(lines)


def index(store="vault"):
    if store == "study":
        names = sorted(p.name for p in root("study").glob("*.md")) if root("study").is_dir() else []
        return "学习库(Agent 深读笔记)文件:\n" + "\n".join(names) + \
            "\n\n格式与纪律约定: Agent研读工作流-笔记格式与工具方法.md"
    idx = root("vault") / "Index.md"
    if not idx.is_file():
        return "not_found: Index.md(可先运行 meta/rebuild_index.py 重建)"
    return idx.read_text(encoding="utf-8", errors="replace")
