#!/usr/bin/env python3
"""记忆引擎:确定性部分(存储/索引/去重/图遍历/排序融合);判断留给 LLM。

分工借鉴 mnemon——宿主 LLM 是监督者,代码负责确定性计算。三个原语:
  recall(query)                     图遍历 + 词面匹配(IDF 加权),RRF 融合,带到达路径
  remember(text, title, folder, …)  写入前自动去重:已知的事实跳过,只写不同的事实
  link(src, dst, type, note)        写一条带类型的边(存进笔记 frontmatter 的 relations)

边的类型与图扩展权重:entity 实体相关 / causal 因果 / temporal 时间承接 /
semantic 语义相似 / supersedes 替代。正文里的普通 [[wikilink]] 一律视为 entity 边;
Sessions/ 笔记里的链接另派生为 temporal 边(带日期)。

只用标准库,兼容 Python 3.9(ZCode 钩子用系统自带解释器)。
库根目录可用环境变量 MEMORY_VAULT_ROOT / MEMORY_STUDY_ROOT 覆盖。
"""
from __future__ import annotations

import contextlib
import datetime
import io
import math
import os
import pathlib
import re
import subprocess
import sys
from collections import Counter

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from rebuild_index import parse_kv, split_frontmatter  # noqa: E402  解析只留一份实现

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
DEFAULT_ROOTS = {"vault": REPO_ROOT, "study": REPO_ROOT / "study"}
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


def root(store):
    if store not in DEFAULT_ROOTS:
        raise ValueError("未知记忆库: %s(可选 vault / study)" % store)
    env = "MEMORY_VAULT_ROOT" if store == "vault" else "MEMORY_STUDY_ROOT"
    return pathlib.Path(os.environ.get(env) or DEFAULT_ROOTS[store])


def stores_of(store):
    return [store] if store in DEFAULT_ROOTS else list(DEFAULT_ROOTS)


def _today():
    return datetime.date.today().isoformat()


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


class Note:
    __slots__ = ("store", "path", "text", "fm", "body", "slug", "title", "description", "_lower", "_date")

    def __init__(self, store, path, text):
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

    def superseded(self):
        """frontmatter 标了 status: superseded 即失效旧结论(Graphiti 式"失效而非删除")。"""
        return any(re.match(r"^status:\s*superseded\s*$", l) for l in self.fm)


def notes(store="all"):
    """加载笔记。vault = 五个记忆文件夹 + meta/;study = 根目录下的 md。"""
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
                out.append(Note(s, f, f.read_text(encoding="utf-8", errors="replace")))
            except OSError:
                continue
    return out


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
    "不要再", "一律用", "一律", "每次都", "必须", "优先", "要求", "记住",
]


def _cjk_of(s):
    return "".join(re.findall(r"[\u4e00-\u9fff]+", s)).replace("的", "")  # "的"是纯功能字,带着它匹配会把"的优点"当成短语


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

    stoks = [{_ascii_token(token) for token in re.split(r"[^a-z0-9]+", n.slug.lower())} for n in ns]
    metas = [(n.slug + " " + n.description).lower() for n in ns]
    lows = [n.lower() for n in ns]
    w_slug, w_body, df_body, pat = {}, {}, {}, {}
    for t in list(words):
        plural = "s?" if _ascii_token(t + "s") == t else ""
        pat[t] = re.compile(r"(?<![a-z0-9])" + re.escape(t) + plural + r"(?![a-z0-9])")
        df_body[t] = sum(1 for l in lows if pat[t].search(l))
        if len(t) == 2 and df_body[t] > 8:
            words.remove(t)  # 两个字母的词(pr、ok、rg)常见的话没有区分度;留下也只能靠标题命中
            continue
        w_slug[t] = idf(3 * sum(1 for s in stoks if t in s))
        # 全库只有四五篇提到的词够具体:正文命中一次就足以说明相关。更多篇都有的词,
        # 正文里提到过要比标题/摘要里出现弱一档。两个字母的词太短,不给这个待遇。
        w_body[t] = 3.6 if df_body[t] <= 4 else idf(df_body[t]) * 0.75
        if len(t) == 2:
            w_body[t] = min(w_body[t], 2.4)
    res = {}
    for n, s, meta, low in zip(ns, stoks, metas, lows):
        slug, desc = n.slug.lower(), n.description.lower()
        ev, terms = [], []  # ev = (权重, 说明);terms = 这篇笔记命中的查询词
        for t in words:
            body_hit = pat[t].search(low)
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
        for p in _phrases(q_cjk, _cjk_of(meta)):
            df = sum(1 for m in metas if p in m)
            rare = max(0.0, min(1.0, math.log10(n_notes / max(1, 3 * df))))
            ev.append((min(4.5, 0.9 * len(p) * rare), "摘要含「%s」" % p))
        bt = sum(1 for x in tri if x in low)
        if bt:
            ev.append((min(1.5, bt * 0.15), "正文命中 %d 个三字片段" % bt))
        if ev:
            ev.sort(key=lambda e: -e[0])
            res[n.key] = (sum(e[0] for e in ev), ev, terms)
    return res


def recall(query, store="all", limit=6, min_score=3.5, hops=2, decay=0.6, expand_seeds=4):
    """图遍历 + 词面匹配,两份排名用 RRF 融合。过不了门槛的不算种子。
    通过条件:总分 ≥ min_score,且有一条强证据(权重 ≥ 2.5),或命中多个查询词并有
    一条中等证据(权重 ≥ 2)。多个话题可以共同支持相关性,单个泛词仍不能靠堆分过关。"""
    ns = notes(store)
    empty = {"query": query, "items": [], "seeds": 0, "weak": []}
    if not ns or not query.strip():
        return empty
    lex = _lexical(ns, tokenize(query))

    def passes(score, ev, terms):
        supported = ev[0][0] >= 2.5 or (len(terms) >= 2 and ev[0][0] >= 2.0)
        return score >= min_score and supported

    seeds = {k: v for k, v in lex.items() if passes(*v)}
    out = dict(empty)
    if not seeds:
        out["weak"] = [
            {"slug": n.slug, "store": n.store, "score": round(v[0], 2), "why": [e[1] for e in v[1]][:3]}
            for k, v in sorted(lex.items(), key=lambda kv: -kv[1][0])[:3]
            for n in (next(x for x in ns if x.key == k),)
        ]
        return out
    nodes, adj = build_graph(ns)
    und = _undirected(adj)
    superseded_by = {}  # 被谁替代:dst <- [src...](边类型 supersedes)
    for src_, dst_edges in adj.items():
        for dst_, (t_, _w, _c) in dst_edges.items():
            if t_ == "supersedes":
                superseded_by.setdefault(dst_, []).append(src_)
    ranked = sorted(seeds.items(), key=lambda kv: -kv[1][0])
    top = ranked[0][1][0]
    score, parent = {k: v[0] / top for k, v in ranked}, {}  # 所有种子都有图分
    frontier = [k for k, _ in ranked[:expand_seeds]]  # 只有最强的几个向外扩散
    for depth in range(1, hops + 1):  # 逐层扩散,每层乘 边权重 × 衰减
        nxt = {}
        for cur in frontier:
            for dst, (etype, w, ctx) in und.get(cur, {}).items():
                cand = score[cur] * w * decay
                if dst not in seeds and cand > score.get(dst, 0.0) + 1e-9:
                    nxt[dst] = (cand, cur)
        for dst, (cand, cur) in nxt.items():
            score[dst] = cand
            parent[dst] = cur
        frontier = list(nxt)
        if not frontier:
            break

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
    by_graph = sorted(score, key=lambda k: -score[k])
    fused = {}
    for ranking, weight in ((by_lex, 0.6), (by_graph, 0.4)):
        for rank, k in enumerate(ranking, 1):
            fused[k] = fused.get(k, 0.0) + weight / (60 + rank)
    fused = {k: (v * 0.35 if nodes[k].superseded() else v) for k, v in fused.items()}  # 失效旧结论降权到替代者之后
    items = []
    for k in sorted(fused, key=lambda k: -fused[k])[:limit]:
        n = nodes[k]
        items.append({
            "slug": n.slug,
            "store": n.store,
            "folder": n.folder,
            "path": str(n.path),
            "kind": "直接命中" if k in seeds else "图扩展",
            "via": chain(k) if k not in seeds else "",
            "score": round(fused[k], 5),
            "lexical": round(seeds[k][0], 2) if k in seeds else 0.0,
            "graph": round(score[k], 3),
            "why": [e[1] for e in seeds[k][1]][:3] if k in seeds else [],
            "terms": seeds[k][2] if k in seeds else [],
            "superseded": [nodes[x].slug for x in superseded_by.get(k, [])],
            "description": re.sub(r"\s+", " ", n.description)[:110],
        })
    out.update(items=items, seeds=len(seeds))
    return out


def format_recall(r, brief=False):
    if not r["items"]:
        if r["weak"]:
            return "没有足够强的命中。较弱的候选(供参考):\n" + "\n".join(
                "- [[%s]] %.2f %s" % (w["slug"], w["score"], " / ".join(w["why"])) for w in r["weak"])
        return "no_results"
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
        if it.get("superseded"):
            lines.append("   ⚠ 已被 %s 替代(status: superseded,仅作历史参考)" % ", ".join("[[%s]]" % s for s in it["superseded"]))
    return "\n".join(lines)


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


def dedupe(facts, ns):
    """逐句判断已知/新。字面级的重复检测:一句事实的 4-gram 有 85% 以上出现在
    某段已有文字里,就算已知并记下出处。换了个说法的同一件事检不出来,那要靠语义向量。"""
    inv, owners = {}, []
    for n in ns:
        if n.store != "vault" or n.folder not in FOLDERS:
            continue  # 只对正式记忆去重;meta/ 和学习库不算
        for para in n.body.split("\n"):
            p = _norm(para)
            if len(p) < 12:
                continue
            idx = len(owners)
            owners.append(n)
            for g in _grams(p):
                inv.setdefault(g, set()).add(idx)
    judged = []
    for f in facts:
        gs = _grams(_norm(f))
        best, hit = 0.0, None
        if gs:
            cand = {}
            for g in gs:
                for idx in inv.get(g, ()):
                    cand[idx] = cand.get(idx, 0) + 1
            for idx, c in cand.items():
                if c / len(gs) > best:
                    best, hit = c / len(gs), idx
        item = {"fact": f, "state": "known" if best >= 0.85 else "new", "overlap": round(best, 2)}
        if hit is not None:
            item["in"] = owners[hit].slug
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
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def remember(text, title, description, folder, source="memory-engine", heading=None,
             append_to=None, links=None, dry_run=False):
    """写一条记忆。已知的事实跳过;新事实追加到它们所属的笔记,没有归属就新建。
    返回回执:写到了哪、哪些被跳过及出处。dry_run=True 只给方案不落盘。"""
    if folder not in FOLDERS:
        raise ValueError("folder 需为以下之一: %s" % ", ".join(FOLDERS))
    slug = _slugify(title)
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
    by_slug = {n.slug: n for n in ns if n.folder in FOLDERS}
    receipt = {"action": None, "dry_run": bool(dry_run), "folder": folder, "slug": slug, "path": None,
               "written": [], "already_known": known, "links_added": 0, "index_rebuilt": False}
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
        target = by_slug.get(Counter(k["in"] for k in known if k["in"]).most_common(1)[0][0])
    date = _today()
    block = "\n".join("- " + f for f in new)
    if target is not None:
        content = target.text.rstrip("\n") + "\n\n**%s 追加**(来源:%s):\n%s\n" % (date, source, block)
        added = 0
        if links:
            content, added = _add_relations(content, links, date)
    else:
        head = ["---", "title: %s" % slug, "description: %s" % _yaml_str(description),
                "tags:", "  - 记忆引擎", "  - %s" % FOLDERS[folder], "folder: %s" % folder,
                "source: %s" % _yaml_str(source), "created: %s" % date]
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
    near = [it for it in recall(" ".join(new), store="vault", limit=4)["items"]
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
    _, adj = build_graph(ns)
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


def link(src, dst, etype, note="", store=None, dry_run=False):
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

def search(query, store="all", limit=10):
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
    return "\n".join(lines[: max(1, limit) * 3])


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


def read(path, start_line=1, end_line=200, store="vault"):
    rp = resolve_read(path, store)
    if not rp.is_file():
        return "not_found: %s" % path
    lines = rp.read_text(encoding="utf-8", errors="replace").split("\n")
    start = max(1, int(start_line))
    end = min(len(lines), max(int(end_line), start), start + 399)
    return "# %s (lines %d-%d of %d)\n%s" % (rp, start, end, len(lines), "\n".join(lines[start - 1:end]))


def index(store="vault"):
    if store == "study":
        names = sorted(p.name for p in root("study").glob("*.md")) if root("study").is_dir() else []
        return "学习库(Agent 深读笔记)文件:\n" + "\n".join(names) + \
            "\n\n格式与纪律约定: Agent研读工作流-笔记格式与工具方法.md"
    idx = root("vault") / "Index.md"
    if not idx.is_file():
        return "not_found: Index.md(可先运行 meta/rebuild_index.py 重建)"
    return idx.read_text(encoding="utf-8", errors="replace")
