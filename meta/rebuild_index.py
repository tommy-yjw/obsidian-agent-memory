#!/usr/bin/env python3
"""重建 Index.md —— 索引是派生物,可随时重建(ReMe metadata/ 哲学)。

用法:在 vault 根目录运行  python3 meta/rebuild_index.py
- 保留首个 `## ` 标题之前的全部头部内容(含引言),仅刷新 frontmatter 的 updated
- 五个分区按文件夹重生成,每行 `- [[文件名slug]] — description(frontmatter,截160字)`
- 无 frontmatter 的文件回退:slug + 正文首个非标题行
- 排序:CJK 开头在前,其余按 casefold
"""
import datetime
import os
import pathlib
import re
import sys
import tempfile

VAULT = pathlib.Path(__file__).absolute().parent.parent
SECTIONS = [
    ("Entities", "语义记忆"),
    ("Patterns", "程序记忆"),
    ("Mistakes", "踩坑记录"),
    ("Decisions", "决策记录"),
    ("Sessions", "情景记忆"),
]
CJK = re.compile(r"[\u4e00-\u9fff]")

def split_frontmatter(text):
    """返回 (frontmatter 行列表, 正文)。"""
    lines = text.split("\n")
    if lines and lines[0].strip() == "---":
        for i in range(1, len(lines)):
            if lines[i].strip() == "---":
                return lines[1:i], "\n".join(lines[i + 1:])
    return [], text

def parse_kv(fm_lines):
    """从 frontmatter 行解析 title/description;容错 >- 折叠块。"""
    title = desc = None
    i = 0
    while i < len(fm_lines):
        m = re.match(r"^(title|description):\s*(.*)$", fm_lines[i])
        if not m:
            i += 1
            continue
        key, val = m.group(1), m.group(2).strip()
        if val in (">-", ">", "|", "|-"):
            folded = []
            i += 1
            while i < len(fm_lines) and (fm_lines[i].startswith((" ", "\t")) or fm_lines[i].strip() == ""):
                folded.append(fm_lines[i].strip())
                i += 1
            val = " ".join(x for x in folded if x)
        else:
            i += 1
        val = val.strip("\"'")
        if key == "title":
            title = val
        else:
            desc = val
    return title, desc

def first_body_line(body):
    for ln in body.split("\n"):
        s = ln.strip()
        if not s or s.startswith("#"):
            continue
        return s
    return ""

def collect(folder):
    items = []
    d = VAULT / folder
    if not d.is_dir():
        return items
    for f in sorted(d.glob("*.md")):
        if f.name.startswith("."):
            continue
        slug = f.stem
        text = f.read_text(encoding="utf-8")
        fm_lines, body = split_frontmatter(text)
        title, desc = parse_kv(fm_lines)
        if not desc:
            desc = first_body_line(body) or "(无摘要)"
        desc = re.sub(r"\s+", " ", desc)
        if len(desc) > 160:
            desc = desc[:160].rstrip() + "…"
        items.append((slug, desc))
    return items

def sort_key(item):
    slug = item[0]
    return (0 if CJK.match(slug) else 1, slug.casefold())

def main():
    idx = VAULT / "Index.md"
    old = idx.read_text(encoding="utf-8")
    # 头部 = 首个 ## 之前的内容,刷 updated 日期
    m = re.search(r"^## ", old, flags=re.M)
    if not m:
        sys.exit("Index.md 结构异常:未找到分区标题")
    header = old[:m.start()]
    today = datetime.date.today().isoformat()
    header = re.sub(r"(^updated:\s*)\S+", r"\g<1>" + today, header, flags=re.M)
    out = [header.rstrip("\n"), ""]
    total = 0
    counts = {}
    for folder, label in SECTIONS:
        items = sorted(collect(folder), key=sort_key)
        counts[folder] = len(items)
        total += len(items)
        out.append(f"## {folder}（{label}，{len(items)} 条）")
        out.append("")
        for slug, desc in items:
            out.append(f"- [[{slug}]] — {desc}")
        out.append("")
    content = "\n".join(out).rstrip("\n") + "\n"
    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=str(idx.parent),
            prefix=".Index.md.", suffix=".tmp", delete=False,
        ) as f:
            tmp_path = f.name
            f.write(content)
            f.flush()
        os.replace(tmp_path, idx)
        tmp_path = None
    finally:
        if tmp_path:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
    print(f"Index.md rebuilt: {total} 条 |", ", ".join(f"{k}={v}" for k, v in counts.items()))

if __name__ == "__main__":
    # 独立运行(不经 memory_engine)也走同一套根解析:显式 env > 脚本所在库 > 内置真实库。
    try:
        import memory_engine
        VAULT = memory_engine.root("vault")
    except Exception as ex:
        sys.exit("error: %s" % ex)
    if not (VAULT / "Index.md").is_file():
        sys.exit("error: %s 下没有 Index.md,先建索引再重建。" % VAULT)
    main()
