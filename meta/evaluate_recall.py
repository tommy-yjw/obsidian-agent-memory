#!/usr/bin/env python3
"""可重复的召回效果评测;默认在临时样例库运行,不改正式记忆。"""
import argparse
import contextlib
import json
import os
import pathlib
import tempfile

import memory_engine as engine


def evaluate(cases, limit=3):
    details = []
    recall_scores, reciprocal_ranks = [], []
    negatives, false_positives, forbidden_hits = 0, 0, 0
    for case in cases:
        result = engine.recall(case["query"], store=case.get("store", "all"),
                               limit=limit, **case.get("filters", {}))
        actual = [item["slug"] for item in result["items"]]
        expected = set(case.get("expected", []))
        missing = expected - set(actual)
        forbidden = set(case.get("forbidden", [])) & set(actual)
        if expected:
            recall_scores.append(len(expected & set(actual)) / len(expected))
            reciprocal_ranks.append(next((1 / rank for rank, slug in enumerate(actual, 1) if slug in expected), 0))
        else:
            negatives += 1
            false_positives += bool(actual)
        forbidden_hits += bool(forbidden)
        passed = not missing and not forbidden and (bool(expected) or not actual)
        details.append({"query": case["query"], "actual": actual, "missing": sorted(missing),
                        "forbidden": sorted(forbidden), "passed": passed})
    return {
        "k": limit, "total": len(details), "passed": sum(item["passed"] for item in details),
        "positive_cases": len(recall_scores), "negative_cases": negatives,
        "recall_at_k": sum(recall_scores) / len(recall_scores) if recall_scores else 0,
        "mrr_at_k": sum(reciprocal_ranks) / len(reciprocal_ranks) if reciprocal_ranks else 0,
        "negative_false_positive_rate": false_positives / negatives if negatives else 0,
        "forbidden_hit_cases": forbidden_hits, "details": details,
    }


@contextlib.contextmanager
def corpus(notes):
    if notes is None:
        yield
        return
    with tempfile.TemporaryDirectory(prefix="recall-evaluation-") as temporary:
        vault = pathlib.Path(temporary)
        # 引擎会校验库根结构:入口文件 + meta/ + 五层目录都要在。
        (vault / "meta").mkdir(parents=True, exist_ok=True)
        for folder in engine.FOLDERS:
            (vault / folder).mkdir(exist_ok=True)
        (vault / "Index.md").write_text("# Index\n", encoding="utf-8")
        (vault / "AGENTS.md").write_text("# Agents\n", encoding="utf-8")
        for note in notes:
            path = vault / note.get("folder", "Entities") / (note["slug"] + ".md")
            path.parent.mkdir(parents=True, exist_ok=True)
            metadata = {"title": note["slug"], "description": note.get("description", ""),
                        "folder": note.get("folder", "Entities"), "created": note.get("created", "2026-01-01"),
                        "source": note.get("source", "evaluation")}
            metadata.update({key: note[key] for key in ("status", "expires") if key in note})
            lines = ["---"]
            for key, value in metadata.items():
                lines.append("%s: %s" % (key, value if key in ("status", "expires") else json.dumps(value, ensure_ascii=False)))
            if note.get("relations"):
                lines.append("relations:")
                for relation in note["relations"]:
                    lines.extend(['  - to: "[[%s]]"' % relation["to"], "    type: " + relation["type"],
                                  "    note: " + json.dumps(relation.get("note", ""), ensure_ascii=False)])
            path.write_text("\n".join(lines + ["---", "", note.get("body", "")]), encoding="utf-8")
        overrides = {"MEMORY_VAULT_ROOT": str(vault), "MEMORY_STUDY_ROOT": str(vault / "study")}
        previous = {key: os.environ.get(key) for key in overrides}
        os.environ.update(overrides)
        engine.clear_cache()
        try:
            yield
        finally:
            for key, value in previous.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value
            engine.clear_cache()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cases", type=pathlib.Path, default=pathlib.Path(__file__).parent / "tests" / "recall_cases.json")
    parser.add_argument("--limit", type=int, default=3)
    args = parser.parse_args(argv)
    if args.limit < 1:
        parser.error("--limit 必须大于 0")
    dataset = json.loads(args.cases.read_text(encoding="utf-8"))
    with corpus(dataset.get("notes")):
        report = evaluate(dataset["cases"], args.limit)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["passed"] == report["total"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
