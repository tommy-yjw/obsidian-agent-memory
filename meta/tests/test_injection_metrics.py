#!/usr/bin/env python3
"""注入计量与工具面计量的自测(纯标准库,不碰真实库)。

  python3 meta/tests/test_injection_metrics.py
"""
import json
import pathlib
import sys
import tempfile
import unittest

HERE = pathlib.Path(__file__).absolute().parent
sys.path.insert(0, str(HERE.parent))

import injection_metrics as im  # noqa: E402
import measure_injection as mi  # noqa: E402


class TestEstimate(unittest.TestCase):
    def test_empty(self):
        self.assertEqual(im.estimate_tokens(""), 0)

    def test_cjk_denser_than_ascii(self):
        # 同样 10 个字符:中文应比英文贵(中文 1 字≈1 token,英文 4 字符≈1 token)
        self.assertGreater(im.estimate_tokens("中" * 10), im.estimate_tokens("a" * 10))

    def test_ascii_roughly_four_per_token(self):
        self.assertEqual(im.estimate_tokens("a" * 40), 10)

    def test_method_is_declared(self):
        self.assertEqual(im.measure("x", 1)["token_estimate_method"], im.TOKEN_ESTIMATE_METHOD)

    def test_measure_fields(self):
        m = im.measure("中文abc", item_count=3, kind="prime")
        self.assertEqual(m["chars"], 5)
        self.assertEqual(m["cjk_chars"], 2)
        self.assertEqual(m["items"], 3)
        self.assertEqual(m["kind"], "prime")
        self.assertGreater(m["est_tokens"], 0)

    def test_merge(self):
        merged = im.merge([im.measure("中文", 1, "prime"), im.measure("abc", 2, "related")])
        self.assertEqual(merged["chars"], 5)
        self.assertEqual(merged["items"], 3)


class TestAggregation(unittest.TestCase):
    def _write(self, base, events, hints):
        (base / ".memory-runtime" / "events").mkdir(parents=True, exist_ok=True)
        (base / ".memory-runtime" / "events" / "2026-12.jsonl").write_text(
            "\n".join(json.dumps(e, ensure_ascii=False) for e in events), encoding="utf-8")
        hints_path = base / "hints.log"
        hints_path.write_text("\n".join(json.dumps(h, ensure_ascii=False) for h in hints), encoding="utf-8")
        return hints_path

    def test_collect_splits_resident_and_related(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = pathlib.Path(tmp)
            events = [
                {"operation": "inject", "client": "client-a", "time": "2026-12-13T10:00:00+08:00",
                 "injection_kind": "resident",
                 "injection_metrics": {"chars": 100, "est_tokens": 50, "items": 2},
                 "notes": [{"store": "vault", "path": "Entities/note-a.md"}]},
                {"operation": "inject", "client": "client-a", "time": "2026-12-13T11:00:00+08:00",
                 "injection_kind": "related",
                 "injection_metrics": {"chars": 40, "est_tokens": 20, "items": 1},
                 "notes": [{"store": "vault", "path": "Patterns/note-b.md"}]},
                {"operation": "recall", "client": "client-a", "time": "2026-12-13T11:00:00+08:00"},
            ]
            hints = [{"t": "12-13 12:00", "kind": "prime", "client": "client-b",
                      "chars": 200, "est_tokens": 90, "items": 10}]
            hints_path = self._write(base, events, hints)
            data = mi.collect(base, hints_path)
            self.assertEqual(data["overall"]["注入次数"], 3)
            self.assertEqual(data["overall"]["prime"], 2)
            self.assertEqual(data["overall"]["related"], 1)
            self.assertEqual(data["overall"]["总字符"], 340)
            self.assertEqual(data["overall"]["总token估算"], 160)
            self.assertEqual(data["by_client"]["client-a"]["注入次数"], 2)
            self.assertEqual(data["by_client"]["client-b"]["注入次数"], 1)
            self.assertEqual(data["resident_top"]["note-a"], 1)
            self.assertEqual(data["related_top"]["note-b"], 1)
            # 同一天的还有 1 条 hook 日志记录(MM-DD 按事件流年份补齐)
            self.assertEqual(data["by_day"]["2026-12-13"]["注入次数"], 3)

    def test_unmeasured_records_are_not_invented(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = pathlib.Path(tmp)
            events = [{"operation": "inject", "client": "unknown", "time": "2026-12-11T09:00:00+08:00",
                       "injection_kind": "resident", "notes": []}]
            hints_path = self._write(base, events, [])
            data = mi.collect(base, hints_path)
            self.assertEqual(data["overall"]["已计量次数"], 0)
            self.assertEqual(data["overall"]["未计量次数"], 1)
            self.assertEqual(data["overall"]["总字符"], 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
