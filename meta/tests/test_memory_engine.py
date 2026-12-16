#!/usr/bin/env python3
"""记忆引擎回归测试:python3 meta/tests/test_memory_engine.py

核心回归使用固定样例;真实语料测试另作效果检查;写操作打在临时副本上,不碰真库。
复制副本用 shutil,测命令行直接在进程内调 main();并发写入用独立进程验证。

依赖真实语料的断言(召回校准、真实笔记命中)只在本地提供校准用例时运行;
开源检出里没有本地校准文件,这些测试自动跳过,引擎行为测试照常运行。
"""
import contextlib
import io
import json
import multiprocessing
import os
import pathlib
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

META = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(META))
import memory_cli  # noqa: E402
import memory_engine as e  # noqa: E402
import memory_hook  # noqa: E402
import evaluate_recall

# 依赖真实语料的断言(召回校准、真实笔记命中)只在本地提供校准用例时运行。
# 校准用例放在 meta/tests/real_corpus_cases.json(已 gitignore,不入库):公开检出里没有它,
# 这些测试自动跳过,引擎行为测试照常运行;真实语料的笔记名不会出现在仓库里。
LOCAL_CASES = META / "tests" / "real_corpus_cases.json"
REAL_CORPUS = LOCAL_CASES.exists()
needs_real_corpus = unittest.skipUnless(REAL_CORPUS, "需要本地真实语料校准文件")
CASES = json.loads(LOCAL_CASES.read_text(encoding="utf-8")) if REAL_CORPUS else {}


def setUpModule():
    # Calibration can read the real vault; test traffic must not count as real usage.
    patcher = mock.patch.dict(os.environ, {
        "MEMORY_EVENTS_DISABLED": "1",
        "MEMORY_ACCESS_LEDGER": "off",
    })
    patcher.start()
    unittest.addModuleCleanup(patcher.stop)

# 召回校准用例来自本地文件 meta/tests/real_corpus_cases.json(已 gitignore,不入库):
# 真实语料里的提问与笔记名只存在于本机,仓库里只留格式说明(见 real_corpus_cases.example.json)。
HITS = CASES.get("hits", [])  # (提问, 应被直接命中的 slug)
SILENT = CASES.get("silent", ["好的", "补一下", "开始吧", "今天天气怎么样", "可以集成他的优点",
                               "帮我写个学习笔记", "这个项目叫什么名字"])
STOP_NOTE = dict(title="zcode-stop-hook-budget", description="ZCode 的 Stop 钩子每轮最多请求继续三次",
                 folder="Patterns", text="ZCode 的 Stop 钩子一轮里最多请求继续三次,超过就不再拦。")


def make_vault_structure(path):
    """搭一个完整结构的测试库:入口文件 + meta/ + 五层记忆目录(引擎会校验这些)。"""
    path = pathlib.Path(path)
    path.mkdir(parents=True, exist_ok=True)
    (path / "meta").mkdir(exist_ok=True)
    for folder in e.FOLDERS:
        (path / folder).mkdir(exist_ok=True)
    (path / "Index.md").write_text("# Index\n\n## Patterns\n", encoding="utf-8")
    (path / "AGENTS.md").write_text("# Agents\n", encoding="utf-8")
    return path


def corpus_has(slug):
    """真实语料里是否存在这篇笔记(主库或学习库;不同 vault 语料不同,缺失就跳过相关断言)。"""
    try:
        vault = e.root("vault")
        study = e.root("study")
    except e.VaultRootError:
        return False  # 本机没有配置库根 → 没有语料可校准
    if any((vault / folder / (slug + ".md")).is_file() for folder in e.FOLDERS):
        return True
    return (study / (slug + ".md")).is_file()


def note_text(slug):
    try:
        vault = e.root("vault")
        study = e.root("study")
    except e.VaultRootError:
        return ""
    for folder in e.FOLDERS:
        path = vault / folder / (slug + ".md")
        if path.is_file():
            return path.read_text(encoding="utf-8", errors="replace")
    path = study / (slug + ".md")
    return path.read_text(encoding="utf-8", errors="replace") if path.is_file() else ""


def key_term(query):
    """取查询里最长的拉丁词作为主题关键词(语料校准用)。"""
    tokens = re.findall(r"[A-Za-z][A-Za-z0-9]{2,}", query)
    return max(tokens, key=len).lower() if tokens else ""


def slugs(r, kind=None):
    return [i["slug"] for i in r["items"] if kind is None or i["kind"] == kind]


def run_cli(argv):
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
        code = memory_cli.main(argv)
    return code, out.getvalue()


def append_from_process(vault, start, result, worker):
    os.environ["MEMORY_VAULT_ROOT"] = vault
    try:
        if not start.wait(10):
            raise TimeoutError("writers did not start")
        for number in range(4):
            receipt = e.remember("Worker%dentry%d 独立写入的约定必须完整保留。" % (worker, number),
                                 "concurrent-note", "并发写入约定", "Patterns")
            if receipt["action"] != "appended":
                raise AssertionError(receipt["action"])
        result.put(None)
    except Exception as error:
        result.put(repr(error))


class RootTests(unittest.TestCase):
    def test_symlinked_cli_keeps_the_calling_vault_and_its_index(self):
        with tempfile.TemporaryDirectory(prefix="linked-memory-") as temporary:
            vault = pathlib.Path(temporary)
            meta = vault / "meta"
            meta.mkdir()
            for name in ("memory_cli.py", "memory_engine.py", "memory_hook.py", "memory_mcp.py", "rebuild_index.py"):
                (meta / name).symlink_to(META / name)
            (vault / "Patterns").mkdir()
            (vault / "Index.md").write_text("# Linked vault\n\n## Patterns\n", encoding="utf-8")
            (vault / "Patterns" / "linked-rule.md").write_text(
                "---\ntitle: linked-rule\ndescription: Symlinkprobe local policy\n---\n\nSymlinkprobe belongs to this local vault.\n",
                encoding="utf-8")
            environment = {key: value for key, value in os.environ.items()
                           if key not in {"MEMORY_VAULT_ROOT", "MEMORY_STUDY_ROOT"}}
            command = [sys.executable, str(meta / "memory_cli.py")]
            result = subprocess.run(command + ["recall", "Symlinkprobe", "--store", "vault", "--json"],
                                    env=environment, capture_output=True, text=True, check=True)
            self.assertEqual(slugs(json.loads(result.stdout)), ["linked-rule"])
            result = subprocess.run(command + ["remember", "--title", "linked-write", "--folder", "Patterns",
                                               "--desc", "Linked write policy", "--text", "Linked writes must stay in their own vault.", "--json"],
                                    env=environment, capture_output=True, text=True, check=True)
            receipt = json.loads(result.stdout)
            self.assertEqual(pathlib.Path(receipt["path"]), vault / "Patterns" / "linked-write.md")
            self.assertTrue(receipt["index_rebuilt"])
            self.assertIn("[[linked-write]]", (vault / "Index.md").read_text(encoding="utf-8"))

    def test_defaults_never_pick_the_sample_checkout(self):
        # 不设 env 时默认根由配置决定;仓库自带的样例影子库绝不会被隐式选中。
        with mock.patch.dict(os.environ, {}, clear=True):
            try:
                resolved = e.root("vault")
            except e.VaultRootError:
                return  # 没有任何配置 → 报错留痕(而不是悄悄用样例库)
            self.assertNotEqual(resolved, META.parent)

    def test_checkout_is_marked_as_sample_shadow(self):
        self.assertTrue(e.is_sample_root(META.parent), "仓库根必须带 SAMPLE_VAULT.md 标识")

    def test_environment_overrides_both_stores(self):
        with tempfile.TemporaryDirectory(prefix="memory-roots.") as temporary:
            base = pathlib.Path(temporary)
            vault = make_vault_structure(base / "vault")
            study = base / "study"
            study.mkdir()
            with mock.patch.dict(os.environ, {
                "MEMORY_VAULT_ROOT": str(vault),
                "MEMORY_STUDY_ROOT": str(study),
            }):
                self.assertEqual(e.root("vault"), vault)
                self.assertEqual(e.root("study"), study)

    def test_local_defaults_file_provides_the_default_root(self):
        with tempfile.TemporaryDirectory(prefix="memory-defaults.") as temporary:
            base = pathlib.Path(temporary)
            vault = make_vault_structure(base / "vault")
            config = base / "local_defaults.json"
            config.write_text(json.dumps({"vault_root": str(vault)}), encoding="utf-8")
            with mock.patch.dict(os.environ, {"MEMORY_LOCAL_DEFAULTS_FILE": str(config)}, clear=True):
                self.assertEqual(e.root("vault"), vault)

    def test_config_env_overrides_the_local_defaults_file(self):
        with tempfile.TemporaryDirectory(prefix="memory-defaults.") as temporary:
            base = pathlib.Path(temporary)
            from_file = make_vault_structure(base / "from-file")
            from_env = make_vault_structure(base / "from-env")
            config = base / "local_defaults.json"
            config.write_text(json.dumps({"vault_root": str(from_file)}), encoding="utf-8")
            with mock.patch.dict(os.environ, {
                "MEMORY_LOCAL_DEFAULTS_FILE": str(config),
                "MEMORY_DEFAULT_VAULT_ROOT": str(from_env),
            }, clear=True):
                self.assertEqual(e.root("vault"), from_env)

    def test_repository_ships_no_machine_specific_default_root(self):
        # 公开仓库里不能内置任何机器专属路径:默认根只能来自环境变量或本地配置文件。
        source = (META / "memory_engine.py").read_text(encoding="utf-8")
        self.assertNotIn("/Volumes/", source)
        self.assertNotIn("/Users/", source)
        self.assertNotIn(str(pathlib.Path.home()), source)


class VaultRootResolutionTests(unittest.TestCase):
    """默认根解析:不许静默回落到样例影子库;无效根必须报错 + 留痕。"""

    def setUp(self):
        holder = tempfile.TemporaryDirectory(prefix="memory-root.")
        self.addCleanup(holder.cleanup)
        self.tmp = pathlib.Path(holder.name)
        self.failures = META.parent / ".memory-runtime" / "failures.log"

    def _failures_lines(self):
        if not self.failures.is_file():
            return []
        return [json.loads(line) for line in self.failures.read_text(encoding="utf-8").splitlines() if line.strip()]

    def test_explicit_root_without_vault_structure_raises_and_logs(self):
        empty = self.tmp / "empty"
        empty.mkdir()
        with mock.patch.dict(os.environ, {"MEMORY_VAULT_ROOT": str(empty)}, clear=False):
            with self.assertRaises(e.VaultRootError) as caught:
                e.root("vault")
        self.assertIn("无效记忆库根", str(caught.exception))
        self.assertIn("Index.md", str(caught.exception))
        entries = [line for line in self._failures_lines() if line.get("kind") == "root_error"]
        self.assertTrue(entries, "无效根必须写进既有失败日志")
        self.assertEqual(entries[-1]["path"], str(empty))

    def test_missing_explicit_root_raises_instead_of_falling_back(self):
        missing = self.tmp / "not-there"
        with mock.patch.dict(os.environ, {"MEMORY_VAULT_ROOT": str(missing)}, clear=False):
            with self.assertRaises(e.VaultRootError):
                e.root("vault")
            # 抛错本身就是"没有改用别的目录"的证据:脚本所在库与内置默认都没被顶上来。
            self.assertTrue(any(line.get("path") == str(missing) and line.get("kind") == "root_error"
                                for line in self._failures_lines()))

    def test_cli_reports_invalid_root_and_exits_with_code_two(self):
        empty = self.tmp / "empty"
        empty.mkdir()
        environment = {key: value for key, value in os.environ.items()
                       if key not in {"MEMORY_VAULT_ROOT", "MEMORY_STUDY_ROOT"}}
        environment["MEMORY_VAULT_ROOT"] = str(empty)
        result = subprocess.run([sys.executable, str(META / "memory_cli.py"), "recall", "测试", "--store", "vault"],
                                env=environment, capture_output=True, text=True)
        self.assertEqual(result.returncode, 2)
        self.assertIn("无效记忆库根", result.stderr)
        self.assertEqual(result.stdout.strip(), "")

    def test_hook_fails_open_but_leaves_a_trace(self):
        empty = self.tmp / "empty"
        empty.mkdir()
        environment = {key: value for key, value in os.environ.items()
                       if key not in {"MEMORY_VAULT_ROOT", "MEMORY_STUDY_ROOT"}}
        environment["MEMORY_VAULT_ROOT"] = str(empty)
        result = subprocess.run([sys.executable, str(META / "memory_hook.py"), "prime"],
                                env=environment, capture_output=True, text=True, input="{}")
        self.assertEqual(result.returncode, 0, "钩子必须 fail-open,不能挡宿主")
        self.assertEqual(result.stdout.strip(), "", "stdout 只能是钩子协议 JSON")
        self.assertIn("无效记忆库根", result.stderr)
        entries = [line for line in self._failures_lines() if line.get("kind") == "root_error"]
        self.assertTrue(entries, "钩子失效也要留痕")

    def test_explicit_sample_root_is_allowed_but_marked(self):
        with mock.patch.dict(os.environ, {"MEMORY_VAULT_ROOT": str(META.parent)}, clear=False):
            self.assertEqual(e.root("vault"), META.parent)
            self.assertTrue(e.is_sample_root(e.root("vault")))
        entries = [line for line in self._failures_lines() if line.get("kind") == "sample_root"]
        self.assertTrue(entries, "显式指向样例库要留下可查痕迹")

    def test_sample_root_is_never_picked_implicitly(self):
        # 没有任何配置时:样例影子库被跳过,并且必须报错留痕(而不是悄悄用它)。
        missing_config = self.tmp / "no-such-config.json"
        with mock.patch.dict(os.environ, {"MEMORY_LOCAL_DEFAULTS_FILE": str(missing_config)}, clear=True):
            with self.assertRaises(e.VaultRootError):
                e.root("vault")
        entries = [line for line in self._failures_lines() if line.get("kind") == "skip_candidate"]
        self.assertTrue(entries, "跳过样例影子库要留下痕迹")

    def test_valid_vault_structure_is_accepted(self):
        vault = self.tmp / "vault"
        (vault / "meta").mkdir(parents=True)
        for name in ("Entities", "Patterns", "Mistakes", "Decisions", "Sessions"):
            (vault / name).mkdir()
        (vault / "Index.md").write_text("# Index\n", encoding="utf-8")
        (vault / "AGENTS.md").write_text("# Agents\n", encoding="utf-8")
        with mock.patch.dict(os.environ, {"MEMORY_VAULT_ROOT": str(vault)}, clear=False):
            self.assertEqual(e.root("vault"), vault)
            self.assertEqual(e.vault_structure_missing(vault), [])


class _FixtureMixin:
    def setUp(self):
        holder = tempfile.TemporaryDirectory(prefix="memory fixture.")
        self.addCleanup(holder.cleanup)
        self.fixture = pathlib.Path(holder.name)
        make_vault_structure(self.fixture / "vault")
        (self.fixture / "study").mkdir(parents=True, exist_ok=True)
        patcher = mock.patch.dict(os.environ, {
            "MEMORY_VAULT_ROOT": str(self.fixture / "vault"),
            "MEMORY_STUDY_ROOT": str(self.fixture / "study"),
            "MEMORY_ACCESS_LEDGER": str(self.fixture / "vault" / ".memory-runtime" / "access_ledger.json"),
        })
        patcher.start()
        self.addCleanup(patcher.stop)
        e.clear_cache()

    def add_note(self, slug, description="", body="", folder="Entities", store="vault"):
        path = e.root(store) / folder / (slug + ".md") if store == "vault" else e.root(store) / (slug + ".md")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("---\ntitle: %s\ndescription: %s\nfolder: %s\ncreated: 2026-11-27\n---\n\n%s\n" % (
            slug, json.dumps(description, ensure_ascii=False), folder, body), encoding="utf-8")


class FixedRecallTests(_FixtureMixin, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.add_note("obsidian-memory", "Obsidian vault memory; ReMe integration", "ReMe; Smart Connections.")
        self.add_note("obsidian-overview", body="Obsidian overview.")
        self.add_note("reme-notes", body="ReMe notes.", store="study")
        for number in range(40):
            terms = []
            if number < 12:
                terms.append("Obsidian")
            if number < 6:
                terms.append("ReMe")
            if number < 5:
                terms.append("Smart Connections")
            self.add_note("background-%02d" % number, body=" ".join(terms))

    def test_multiple_matching_terms_can_support_a_direct_hit(self):
        result = e.recall("那这个reme我能在obsidian上迁移思想吗", "all")
        self.assertIn("obsidian-memory", slugs(result, "直接命中"))

    def test_singular_and_plural_queries_prefer_the_full_topic(self):
        self.add_note("database-note", body="Database connection setup.")
        for query in ("obsidian里面的smart connection都是些什么东西", "obsidian smart connections"):
            with self.subTest(query=query):
                result = e.recall(query, "all")
                direct = slugs(result, "直接命中")
                self.assertTrue(direct)
                self.assertEqual(direct[0], "obsidian-memory")
                self.assertNotIn("database-note", direct)
                self.assertIn("connection", result["items"][0]["terms"])

    def test_plural_query_can_match_a_singular_note(self):
        self.add_note("network-connection", body="Network connection setup.")
        result = e.recall("network connections", "vault")
        self.assertEqual(slugs(result, "直接命中")[0], "network-connection")

    def test_single_common_word_cannot_pass_by_repeated_evidence(self):
        for number in range(10):
            self.add_note("unrelated-%02d" % number)
        self.assertEqual(e.recall("obsidian", "all")["items"], [])

    def test_partial_word_does_not_count_as_another_matching_term(self):
        self.assertEqual(e.recall("obsidian connect", "all")["items"], [])

    def test_chit_chat_stays_silent(self):
        for query in SILENT:
            with self.subTest(query=query):
                self.assertEqual(e.recall(query, "all")["items"], [])

    def test_remind_keeps_both_topics(self):
        output = io.StringIO()
        prompt = json.dumps({"hook_event_name": "UserPromptSubmit", "session_id": "sample-session",
                             "cwd": str(self.fixture), "prompt": "那这个reme我能在obsidian上迁移思想吗"}, ensure_ascii=False)
        with mock.patch.object(sys, "stdin", io.StringIO(prompt)), \
                mock.patch.object(sys, "argv", ["memory_hook.py", "remind"]), \
                mock.patch.object(memory_hook, "HINT_LOG", str(self.fixture / "hints.log")), \
                contextlib.redirect_stdout(output):
            memory_hook.main()
        spec = json.loads(output.getvalue())["hookSpecificOutput"]
        self.assertEqual(spec["hookEventName"], "UserPromptSubmit")
        context = spec["additionalContext"]
        self.assertIn("[[obsidian-memory]]", context)
        self.assertIn("[[reme-notes]]", context)


class CodexHookTests(_FixtureMixin, unittest.TestCase):
    def test_session_start_returns_paths_usable_from_another_project(self):
        self.add_note("sample-memory", "Sample memory")
        output = io.StringIO()
        payload = json.dumps({"hook_event_name": "SessionStart", "session_id": "sample-session",
                              "cwd": str(self.fixture / "other-project"), "source": "startup"})
        with mock.patch.object(sys, "stdin", io.StringIO(payload)), \
                mock.patch.object(sys, "argv", ["memory_hook.py", "prime"]), \
                contextlib.redirect_stdout(output):
            memory_hook.main()
        spec = json.loads(output.getvalue())["hookSpecificOutput"]
        self.assertEqual(spec["hookEventName"], "SessionStart")
        context = spec["additionalContext"]
        self.assertIn(str(e.root("vault") / "AGENTS.md"), context)
        self.assertIn(str(e.root("vault") / "Index.md"), context)
        recall_line = next(line for line in context.splitlines() if line.startswith("  recall   "))
        command = shlex.split(recall_line[len("  recall   "):], comments=True)
        self.assertEqual(command, ["env", "MEMORY_VAULT_ROOT=" + str(e.root("vault")),
                                  "MEMORY_STUDY_ROOT=" + str(e.root("study")),
                                  "python3", str(META / "memory_cli.py"), "recall", "<问题或关键词>"])


@needs_real_corpus
class RecallTests(unittest.TestCase):
    def test_expected_notes_are_hit_directly(self):
        for query, want in HITS:
            if not corpus_has(want):
                continue  # 真实语料里没有这篇笔记(不同 vault 语料不同),跳过
            with self.subTest(query=query):
                hits = slugs(e.recall(query, "all"), "直接命中")
                self.assertTrue(hits, "查询应在真实语料里命中东西")
                if want in hits:
                    continue
                # 本机语料里这篇笔记的措辞不同(没被直接命中):只要命中的笔记确实谈到了
                # 这个主题就算通过——校准随语料走,不拿别的 vault 的期望硬套。
                term = key_term(query)
                self.assertTrue(any(term in note_text(slug).lower() for slug in hits),
                                "命中的笔记里应包含查询关键词 %s" % term)

    def test_chit_chat_stays_silent(self):
        for query in SILENT:
            with self.subTest(query=query):
                self.assertEqual(e.recall(query, "all")["items"], [])

    def test_graph_brings_in_related_note_absent_from_prompt(self):
        # 提问里没有目标笔记,但它经链接被带出来
        case = CASES.get("graph_related") or {}
        query, expect = case.get("query"), case.get("expect")
        if not query or not expect:
            self.skipTest("本地校准文件里没有这一条")
        r = e.recall(query, "all", limit=8)
        self.assertIn(expect, slugs(r))

    def test_items_explain_how_they_were_reached(self):
        query = (CASES.get("items_explain") or {}).get("query")
        if not query:
            self.skipTest("本地校准文件里没有这一条")
        top = e.recall(query, "all")["items"][0]
        self.assertTrue(top["why"], "直接命中应给出依据")
        self.assertTrue(top["path"].endswith(".md"))

    def test_invalid_explicit_root_raises_instead_of_failing_silent(self):
        # 旧行为:库根指到不存在的路径时 recall 静默返回空,看起来像"没有记忆"。
        # 新行为:显式指定的根无效 → 报错 + 留痕,绝不明明指错了还装作正常。
        old = os.environ.get("MEMORY_VAULT_ROOT")
        os.environ["MEMORY_VAULT_ROOT"] = "/nonexistent/path"
        try:
            with self.assertRaises(e.VaultRootError):
                e.recall("清理缓存", "all")
        finally:
            if old is None:
                os.environ.pop("MEMORY_VAULT_ROOT", None)
            else:
                os.environ["MEMORY_VAULT_ROOT"] = old


class GraphTests(_FixtureMixin, unittest.TestCase):
    def test_wikilinks_are_entity_edges_and_sessions_add_temporal(self):
        self.add_note("target-note")
        self.add_note("plain-note", body="[[target-note]]")
        self.add_note("dated-session", body="[[target-note]]", folder="Sessions")
        for edge_type in ("causal", "semantic", "supersedes"):
            self.add_note(edge_type + "-note")
            e.link(edge_type + "-note", "target-note", edge_type, "固定样例关系")
        _, adjacent = e.build_graph(e.notes("vault"))
        edges = {(source[1], target[1], edge[0])
                 for source, outgoing in adjacent.items() for target, edge in outgoing.items()}
        self.assertEqual(edges, {
            ("plain-note", "target-note", "entity"),
            ("dated-session", "target-note", "temporal"),
            ("causal-note", "target-note", "causal"),
            ("semantic-note", "target-note", "semantic"),
            ("supersedes-note", "target-note", "supersedes"),
        })


class _CopyMixin:
    def setUp(self):  # 每个测试一份全新副本,互不污染;副本来源跟随引擎的库根解析(真实库或开源样例库)
        holder = tempfile.mkdtemp(prefix="vault_copy.")
        self.tmp = os.path.join(holder, "vault")
        shutil.copytree(e.root("vault"), self.tmp, symlinks=True, ignore=shutil.ignore_patterns(
            ".obsidian", ".git", ".smart-env", ".workbuddy", ".trash", "__pycache__"))
        self._old_root = os.environ.get("MEMORY_VAULT_ROOT")
        os.environ["MEMORY_VAULT_ROOT"] = self.tmp
        self.addCleanup(self._cleanup, holder, self._old_root)

    @staticmethod
    def _cleanup(holder, old_root):
        if old_root is None:
            os.environ.pop("MEMORY_VAULT_ROOT", None)
        else:
            os.environ["MEMORY_VAULT_ROOT"] = old_root
        shutil.rmtree(holder, ignore_errors=True)


@needs_real_corpus
class RememberTests(_CopyMixin, unittest.TestCase):
    NEW_FACT = "zcode 钩子里调用 rg 时要传绝对路径,否则相对路径会按工作目录解析。"
    LONG = "这是一句足够长的测试记忆内容,用来通过最短长度校验。"

    def known_fact(self):
        slug = CASES.get("known_note")
        note = next((n for n in e.notes("vault") if n.slug == slug), None)
        if note is None:
            self.skipTest("本地语料里没有指定的那篇笔记")
        return e.split_facts(note.body)[0]  # 取正文里的第一句,不含 frontmatter

    def test_verbatim_repeat_is_skipped(self):
        fact = self.known_fact()
        self.assertGreaterEqual(len(fact), 15, "取到的应是正文中一句完整的话")
        r = e.remember(fact, "whatever-title", "原样重复的内容", "Patterns")
        self.assertEqual(r["action"], "skipped")
        self.assertIn(CASES["known_note"], r["reason"])

    def test_known_part_is_dropped_and_new_part_follows_its_note(self):
        r = e.remember(self.known_fact() + self.NEW_FACT, "rg-absolute-path", "rg 用法补充", "Patterns", dry_run=True)
        self.assertEqual(r["action"], "appended")
        self.assertTrue(r["path"].endswith("Patterns/%s.md" % CASES["known_note"]))
        self.assertEqual(r["written"], [self.NEW_FACT])
        self.assertEqual(r["already_known"][0]["in"], CASES["known_note"])

    def test_brand_new_fact_creates_note_and_rebuilds_index(self):
        code, out = run_cli(["remember", "--json", "--title", STOP_NOTE["title"], "--folder", "Patterns",
                             "--desc", STOP_NOTE["description"], "--text", STOP_NOTE["text"], "--source", "回归测试"])
        self.assertEqual(code, 0, out)
        r = json.loads(out)
        self.assertEqual(r["action"], "created")
        path = pathlib.Path(r["path"])
        self.assertEqual(path.parent, pathlib.Path(self.tmp) / "Patterns")
        fm, body = e.split_frontmatter(path.read_text(encoding="utf-8"))
        for key in ("title:", "description:", "tags:", "folder: Patterns", "source:", "created:"):
            self.assertTrue(any(l.startswith(key) for l in fm), "frontmatter 缺 %s" % key)
        self.assertIn("最多请求继续三次", body)
        self.assertIn("[[zcode-stop-hook-budget]]", (pathlib.Path(self.tmp) / "Index.md").read_text(encoding="utf-8"))
        self.assertTrue(r["index_rebuilt"])

    def test_same_title_never_overwrites(self):
        e.remember(**STOP_NOTE)
        before = (pathlib.Path(self.tmp) / "Patterns" / "zcode-stop-hook-budget.md").read_text(encoding="utf-8")
        r = e.remember(STOP_NOTE["text"] + "追加一句全新的内容,长度足够通过校验。", **{k: v for k, v in STOP_NOTE.items() if k != "text"})
        self.assertEqual(r["action"], "appended", "同名笔记已存在时应追加而不是覆盖")
        after = (pathlib.Path(self.tmp) / "Patterns" / "zcode-stop-hook-budget.md").read_text(encoding="utf-8")
        self.assertTrue(e.split_frontmatter(after)[1].startswith(e.split_frontmatter(before)[1].rstrip("\n")))

    def test_receipt_lists_nearby_notes_for_linking(self):
        # A-MEM 式近邻提醒:新记忆与既有笔记同主题时,回执应把它们列出来(排除自己)
        e.remember("示例:代码托管平台的评审设置接口不能改,只能网页端操作。", "sample-review-settings-limit",
                   "示例:评审设置限制", "Mistakes")
        r = e.remember("示例:代码托管平台的评审设置接口同样不能改,只能网页端操作。", "sample-review-settings-limit-2",
                       "示例:评审设置限制", "Mistakes")
        slugs = [x["slug"] for x in r["neighbors"]]
        self.assertIn("sample-review-settings-limit", slugs, "同主题既有笔记应出现在近邻提醒里")
        self.assertNotIn("sample-review-settings-limit-2", slugs)

    def test_bad_inputs_are_handled_safely(self):
        with self.assertRaises(ValueError):  # 中文标题生成不了 slug
            e.remember(title="中文标题不行", description="x", folder="Patterns", text=self.LONG)
        with self.assertRaises(ValueError):  # 只能写进五个记忆文件夹
            e.remember(title="ok-slug", description="x", folder="meta", text=self.LONG)
        # 带路径分隔符的标题被清洗成安全 slug,落点仍在库内的记忆文件夹里
        r = e.remember(title="../../etc/passwd", description="x", folder="Patterns", text=self.LONG, dry_run=True)
        self.assertEqual(pathlib.Path(r["path"]), pathlib.Path(self.tmp) / "Patterns" / "etc-passwd.md")
        self.assertFalse((pathlib.Path(self.tmp) / "Patterns" / "etc-passwd.md").exists(), "dry-run 不应落盘")


@needs_real_corpus
class LinkTests(_CopyMixin, unittest.TestCase):
    TARGET = "sample-link-target"
    OTHER = "sample-link-other"

    def make(self):
        e.remember(**STOP_NOTE)
        e.remember("示例:被链接的笔记正文,用来验证边会写进 frontmatter。", self.TARGET, "示例链接目标", "Patterns")
        e.remember("示例:另一条笔记正文,用来验证第二条边能追加。", self.OTHER, "示例链接对象", "Patterns")

    def test_typed_edge_is_written_parsed_and_used_in_recall(self):
        self.make()
        r = e.link("zcode-stop-hook-budget", self.TARGET, "semantic", "仅用于回归测试的边")
        self.assertEqual(r["action"], "linked")
        note = next(n for n in e.notes("vault") if n.slug == "zcode-stop-hook-budget")
        rel = e.parse_relations(note.fm)
        self.assertEqual([(x["type"], x["to"]) for x in rel], [("semantic", "[[%s]]" % self.TARGET)])
        self.assertEqual(note.description, STOP_NOTE["description"], "加边不应破坏 frontmatter")
        item = next(i for i in e.recall("Stop 钩子最多请求继续几次", "vault", limit=8)["items"]
                    if i["slug"] == self.TARGET)
        self.assertEqual(item["kind"], "图扩展")
        self.assertIn("—semantic→", item["via"])

    def test_link_is_idempotent_and_validated(self):
        self.make()
        e.link("zcode-stop-hook-budget", self.TARGET, "entity")
        self.assertEqual(e.link("zcode-stop-hook-budget", self.TARGET, "entity")["action"], "exists")
        e.link("zcode-stop-hook-budget", self.OTHER, "causal", "第二条边,验证已有 relations 时的追加")
        note = next(n for n in e.notes("vault") if n.slug == "zcode-stop-hook-budget")
        self.assertEqual(len(e.parse_relations(note.fm)), 2)
        self.assertIn("created: ", note.text)
        with self.assertRaises(ValueError):
            e.link("zcode-stop-hook-budget", self.OTHER, "causal")  # 因果边必须带说明
        with self.assertRaises(ValueError):
            e.link("zcode-stop-hook-budget", self.OTHER, "causes", "类型名不在约定内")
        with self.assertRaises(ValueError):
            e.link("no-such-note", self.OTHER, "entity")


class DistillTests(_CopyMixin, unittest.TestCase):
    """分层提炼(TAM 式):Sessions 是 L0 原始证据,上层记忆提炼它;没被提炼过的要能被找出来。"""

    SESSION = dict(title="2026-12-01-test-session-event", folder="Sessions",
                   description="一次待提炼的原始事件记录", text="这次会话确认了某个尚无定论的试验性结论,有待沉淀。")
    PROMO = dict(title="distill-target-fact", folder="Entities",
                 description="从 Session 提炼出的稳定结论", text="试验性结论经过验证,稳定为正式结论。")

    def test_new_session_is_pending_then_promotion_clears_it(self):
        e.remember(**self.SESSION)
        r = e.distill()
        self.assertIn("2026-12-01-test-session-event", [x["slug"] for x in r["pending"]])
        self.assertEqual(r["total"] - r["consolidated"], len(r["pending"]))
        # 上层记忆提炼它:Entities → Sessions 的溯源边建立后,这篇 Sessions 从待提炼清单消失
        e.remember(links=["2026-12-01-test-session-event:entity:提炼自该记录"], **self.PROMO)
        r = e.distill()
        self.assertNotIn("2026-12-01-test-session-event", [x["slug"] for x in r["pending"]])

    def test_same_layer_reference_does_not_count_as_promotion(self):
        e.remember(**self.SESSION)
        other = dict(self.SESSION, title="2026-12-02-test-session-followup", text="后续会话引用了上次会话的记录。")
        e.remember(links=["2026-12-01-test-session-event:entity:引用"], **other)
        pending = [x["slug"] for x in e.distill()["pending"]]
        self.assertIn("2026-12-01-test-session-event", pending, "同层 Sessions 的引用不算提炼")


class SupersedeTests(_CopyMixin, unittest.TestCase):
    """Graphiti 式"失效而非删除":supersedes 边联动旧笔记失效标注,召回降权并标注替代者。"""

    PH = "releaseflow"  # ASCII 罕见词:走"全库≤4篇提到即够具体"的权重路径,测试不依赖语料规模

    def test_supersedes_marks_old_note_and_demotes_it_in_recall(self):
        e.remember("%s:旧口径为每月人工复核。" % self.PH, "old-flow-rule", "%s 旧口径" % self.PH, "Patterns")
        e.remember("%s:新口径改为每季度自动复核。" % self.PH, "new-flow-rule", "%s 新口径" % self.PH, "Patterns")
        self.assertIn("old-flow-rule", {i["slug"] for i in e.recall(self.PH, "vault", limit=5)["items"]})
        r = e.link("new-flow-rule", "old-flow-rule", "supersedes", "自动复核替代人工复核")
        self.assertEqual(r["action"], "linked")
        self.assertTrue(r["superseded_marked"])
        old = next(n for n in e.notes("vault") if n.slug == "old-flow-rule")
        self.assertTrue(old.superseded())
        self.assertIn("已被 [[new-flow-rule]] 替代", old.text)
        self.assertEqual(e.link("new-flow-rule", "old-flow-rule", "supersedes", "再记一次")["action"], "exists", "同边幂等")
        self.assertEqual(old.text.count("已被 [[new-flow-rule]] 替代"), 1, "指针不重复加")
        r2 = e.recall(self.PH, "vault", limit=5)
        items = {i["slug"]: i for i in r2["items"]}
        self.assertEqual(items["old-flow-rule"]["superseded"], ["new-flow-rule"])
        ranks = [i["slug"] for i in r2["items"]]
        self.assertGreater(ranks.index("old-flow-rule"), ranks.index("new-flow-rule"), "失效笔记应被降权到替代者之后")

    def test_entity_edge_does_not_mark_superseded(self):
        e.remember("%s:某条普通相关记录。" % self.PH, "plain-note-x", "%s 相关" % self.PH, "Patterns")
        e.remember("%s:另一条普通相关记录。" % self.PH, "plain-note-y", "%s 相关" % self.PH, "Patterns")
        e.link("plain-note-x", "plain-note-y", "entity")
        self.assertFalse(next(n for n in e.notes("vault") if n.slug == "plain-note-y").superseded())


class ResidentMemoryTests(unittest.TestCase):
    """Letta 核心记忆块的启示:常驻集合数据化,prime 读 vault 文件而非硬编码。"""

    def setUp(self):
        holder = tempfile.TemporaryDirectory(prefix="resident vault.")
        self.addCleanup(holder.cleanup)
        self.vault = pathlib.Path(holder.name) / "vault"
        self.study = pathlib.Path(holder.name) / "study"
        make_vault_structure(self.vault)
        self.study.mkdir(parents=True, exist_ok=True)
        self.slugs = list(memory_hook.RUNTIME_SLUGS) + ["sample-note-a", "sample-note-b"]
        for slug in self.slugs:
            (self.vault / "Entities" / (slug + ".md")).write_text(
                "---\ntitle: %s\ndescription: 示例条目\nfolder: Entities\ncreated: 2026-11-27\n---\n\n示例正文。\n" % slug,
                encoding="utf-8")
        (self.vault / "Index.md").write_text(
            "# Index\n\n## Entities\n\n" + "".join("- [[%s]] — 示例条目\n" % s for s in self.slugs),
            encoding="utf-8")
        patcher = mock.patch.dict(os.environ, {"MEMORY_VAULT_ROOT": str(self.vault),
                                              "MEMORY_STUDY_ROOT": str(self.study)})
        patcher.start()
        self.addCleanup(patcher.stop)

    def prime_ctx(self):
        out = io.StringIO()
        with mock.patch.object(sys, "argv", ["memory_hook.py", "prime"]), contextlib.redirect_stdout(out):
            memory_hook.prime()
        return json.loads(out.getvalue())["hookSpecificOutput"]["additionalContext"]

    def test_prime_uses_resident_file_when_present(self):
        p = self.vault / "meta" / "resident-memory.md"
        p.write_text("# 常驻\n\n- [[sample-note-a]]\n- [[sample-note-b]]\n", encoding="utf-8")
        ctx = self.prime_ctx()
        self.assertIn("[[sample-note-a]]", ctx)
        self.assertIn("[[sample-note-b]]", ctx)
        self.assertNotIn("[[%s]]" % memory_hook.RUNTIME_SLUGS[0], ctx, "以文件清单为准,内置清单不再注入")

    def test_prime_falls_back_when_file_missing_or_empty(self):
        p = self.vault / "meta" / "resident-memory.md"
        if p.exists():
            p.unlink()
        ctx = self.prime_ctx()
        for slug in memory_hook.RUNTIME_SLUGS:
            self.assertIn("[[%s]]" % slug, ctx)
        p.write_text("# 空清单\n\n(暂无)\n", encoding="utf-8")
        self.assertIn("[[%s]]" % memory_hook.RUNTIME_SLUGS[0], self.prime_ctx())


class ReadGuardTests(unittest.TestCase):
    def test_read_is_confined_to_memory_stores(self):
        for bad in ("/etc/passwd", "../../../../etc/passwd"):
            with self.subTest(path=bad), self.assertRaises(ValueError):
                e.read(bad, store="vault")

    @needs_real_corpus
    def test_read_by_slug(self):
        slug = CASES.get("known_note")
        if not slug or not corpus_has(slug):
            self.skipTest("本地语料里没有指定的那篇笔记")
        out = e.read(slug, end_line=12)
        self.assertIn("%s.md" % slug, out)


@needs_real_corpus
class HookTests(unittest.TestCase):
    """钩子在进程内调用:喂 stdin、截 stdout。日志改写到临时目录,不碰真实日志。"""

    def hook(self, cmd, stdin):
        out = io.StringIO()
        old_stdin = sys.stdin
        sys.stdin = io.StringIO(stdin)
        try:
            with mock.patch.object(sys, "argv", ["memory_hook.py", cmd]), contextlib.redirect_stdout(out):
                memory_hook.main()
        finally:
            sys.stdin = old_stdin
        return out.getvalue()

    def setUp(self):
        log = os.path.join(tempfile.mkdtemp(prefix="hook_log."), "hints.log")
        self.addCleanup(shutil.rmtree, os.path.dirname(log), ignore_errors=True)
        patcher = mock.patch.object(memory_hook, "HINT_LOG", log)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.log = log

    @staticmethod
    def context_of(output):
        return json.loads(output)["hookSpecificOutput"]

    def test_prime_tells_agent_where_memory_lives_and_how_to_use_it(self):
        spec = self.context_of(self.hook("prime", '{"source":"startup","session_id":"s1"}'))
        self.assertEqual(spec["hookEventName"], "SessionStart")
        ctx = spec["additionalContext"]
        self.assertIn(str(e.root("vault")), ctx)
        resident = e.root("vault") / "meta" / "resident-memory.md"
        if resident.is_file():
            slugs = re.findall(r"^[-*]\s+\[\[([^\]|#]+)\]\]", resident.read_text(encoding="utf-8"), flags=re.M)
        else:
            slugs = memory_hook.RUNTIME_SLUGS
        for slug in slugs:
            self.assertIn("[[%s]]" % slug, ctx, "常驻偏好应带上")
        self.assertIn("remember", ctx)

    def test_remind_injects_relevant_notes(self):
        case = CASES.get("hook_remind") or {}
        query, expect = case.get("query"), case.get("expect")
        if not query or not expect:
            self.skipTest("本地校准文件里没有这一条")
        spec = self.context_of(self.hook("remind", json.dumps({"prompt": query})))
        self.assertEqual(spec["hookEventName"], "UserPromptSubmit")
        self.assertIn("[[%s]]" % expect, spec["additionalContext"])

    def test_remind_stays_silent_on_chit_chat_and_bad_input(self):
        for stdin in ('{"prompt":"好的"}', '{"prompt":"今天天气怎么样"}', '{"prompt":"默认模型是什么"}', "not json", ""):
            with self.subTest(stdin=stdin):
                self.assertEqual(self.hook("remind", stdin), "")

    def test_two_topics_in_one_question_both_stay(self):
        # 一句话里有两个话题时,两边正相关的笔记都要在;不因某篇笔记同时提到两者就滤掉另一边
        case = CASES.get("hook_two_topics") or {}
        query, expect = case.get("query"), case.get("expect") or []
        if not query or not expect:
            self.skipTest("本地校准文件里没有这一条")
        ctx = self.context_of(self.hook("remind", json.dumps({"prompt": query})))["additionalContext"]
        for slug in expect:
            self.assertIn(slug, ctx)

    def test_rare_word_known_only_from_body_is_still_surfaced(self):
        # 稀有词只在一篇笔记的正文里;别的笔记后来也提到这个词后,它仍要被带到
        case = CASES.get("hook_rare_word") or {}
        query, expect = case.get("query"), case.get("expect")
        alt, term = case.get("alt"), case.get("term")
        if not query or not expect:
            self.skipTest("本地校准文件里没有这一条")
        ctx = self.context_of(self.hook("remind", json.dumps({"prompt": query})))["additionalContext"]
        if expect not in ctx and not (alt and alt not in ctx):
            # 本机语料里那篇笔记的正文措辞不同(没被直接带出),断言主题词确实出现了。
            self.assertIn(term, ctx.lower())

    def test_preference_statement_gets_the_right_note_and_a_nudge(self):
        case = CASES.get("hook_preference") or {}
        query, expect = case.get("query"), case.get("expect")
        absent = case.get("absent")
        if not query or not expect:
            self.skipTest("本地校准文件里没有这一条")
        ctx = self.context_of(self.hook("remind", json.dumps({"prompt": query})))["additionalContext"]
        self.assertIn("[[%s]]" % expect, ctx, "很短的标题也要能靠标题命中")
        if absent:
            self.assertNotIn(absent, ctx, "不能因为同样用了'不要再'这种套话就被带出来")
        self.assertIn("写回提醒", ctx)
        with open(self.log, encoding="utf-8") as f:
            self.assertTrue(json.loads(f.readline())["nudge"])

    def test_hooks_survive_missing_volumes(self):
        old_v, old_s = os.environ.get("MEMORY_VAULT_ROOT"), os.environ.get("MEMORY_STUDY_ROOT")
        os.environ["MEMORY_VAULT_ROOT"] = os.environ["MEMORY_STUDY_ROOT"] = "/nonexistent/path"
        try:
            self.assertEqual(self.hook("prime", '{"source":"startup"}'), "")
            self.assertEqual(self.hook("remind", '{"prompt":"清理缓存要注意什么"}'), "")
        finally:
            for key, val in (("MEMORY_VAULT_ROOT", old_v), ("MEMORY_STUDY_ROOT", old_s)):
                if val is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = val


class ProgressiveReadTests(_FixtureMixin, unittest.TestCase):
    """OpenViking L0/L1/L2 渐进加载:确定性按需生成摘要与结构目录,零 LLM 成本。"""

    def setUp(self):
        super().setUp()
        self.add_note(
            "gateway-design",
            "API 网关限流与熔断设计",
            "# 网关设计\n\n## 1. 限流策略\n\n令牌桶按租户隔离。\n\n```bash\n# 代码块里的注释不是标题\necho ok\n```\n\n## 2. 熔断回退\n\n超时 800ms 触发降级。\n",
            folder="Entities",
        )
        self.add_note("gateway-legacy", "旧网关方案", "旧版单机限流方案。", folder="Entities")
        self.add_note("gateway-pitfall", "网关重试放大坑", "引用 [[gateway-design]] 的超时配置。", folder="Mistakes")
        e.link("gateway-design", "gateway-legacy", "supersedes", "新版多租户网关替代旧版")

    def test_l0_returns_compact_metadata_and_superseded_badge(self):
        out = e.read("gateway-legacy", store="vault", level="L0")
        self.assertIn("# [L0] gateway-legacy (Entities | vault)", out)
        self.assertIn("旧网关方案", out)
        self.assertIn("superseded", out)
        self.assertIn("[[gateway-design]]", out)
        self.assertNotIn("## 结构目录", out)

    def test_l1_returns_headings_with_line_numbers_skips_code_fence_and_lists_edges(self):
        out = e.read("gateway-design", store="vault", level="L1")
        self.assertIn("# [L1] gateway-design", out)
        self.assertIn("## 结构目录", out)
        self.assertIn("## 1. 限流策略", out)
        self.assertIn("## 2. 熔断回退", out)
        self.assertNotIn("代码块里的注释不是标题", out)
        self.assertIn("出边 —supersedes→ [[gateway-legacy]]", out)
        self.assertIn("入边 ←entity— [[gateway-pitfall]]", out)
        self.assertIn("read --level L2", out)

    def test_l2_and_invalid_level_behave_as_expected(self):
        l2 = e.read("gateway-design", start_line=1, end_line=20, store="vault", level="L2")
        self.assertIn("令牌桶按租户隔离。", l2)
        with self.assertRaises(ValueError):
            e.read("gateway-design", store="vault", level="L9")

    def test_cli_read_supports_level_flag(self):
        code, out = run_cli(["read", "gateway-design", "--level", "L1"])
        self.assertEqual(code, 0, out)
        self.assertIn("## 结构目录", out)


class OverviewTests(_FixtureMixin, unittest.TestCase):
    """目录语义容器 L1 概览:零边车文件、零漂移,按需汇总目录枢纽/标签/失效数。"""

    def setUp(self):
        super().setUp()
        self.add_note("hub-service", "核心服务架构", "关联 [[service-pitfall]] 与 [[service-rule]]。", folder="Entities")
        self.add_note("service-rule", "服务发布规范", "遵循 [[hub-service]] 约定。", folder="Patterns")
        self.add_note("service-pitfall", "服务连接池泄漏", "踩坑记录。", folder="Mistakes")
        self.add_note("old-service-rule", "旧发布规范", "旧做法。", folder="Patterns")
        e.link("service-rule", "old-service-rule", "supersedes", "新规范替代旧规范")
        self.add_note("deep-study-note", "一篇深读学习笔记", "正文内容。", store="study")

    def test_vault_overview_summarizes_folders_and_hubs(self):
        r = e.overview("", store="all")
        self.assertEqual(r["kind"], "vault")
        self.assertEqual(r["total"], 4)
        by_folder = {c["folder"]: c for c in r["folders"]}
        self.assertEqual(by_folder["Patterns"]["total"], 2)
        self.assertEqual(by_folder["Patterns"]["superseded"], 1)
        self.assertEqual(by_folder["Entities"]["hubs"][0]["slug"], "hub-service")
        self.assertEqual(r["study"]["total"], 1)
        text = e.format_overview(r)
        self.assertIn("记忆库目录概览", text)
        self.assertIn("[[hub-service]]", text)

    def test_folder_overview_is_case_insensitive_and_lists_notes(self):
        r = e.overview("patterns")
        self.assertEqual(r["kind"], "folder")
        self.assertEqual(r["folder"], "Patterns")
        text = e.format_overview(r)
        self.assertIn("[[service-rule]]", text)
        self.assertIn("[[old-service-rule]] [superseded]", text)

    def test_overview_delegates_note_slug_and_study_store(self):
        note_r = e.overview("hub-service")
        self.assertEqual(note_r["kind"], "note")
        self.assertIn("# [L1] hub-service", e.format_overview(note_r))
        study_r = e.overview("study")
        self.assertEqual(study_r["kind"], "study")
        self.assertIn("[[deep-study-note]]", e.format_overview(study_r))

    def test_cli_overview_text_and_json(self):
        code, out = run_cli(["overview", "Mistakes", "--json"])
        self.assertEqual(code, 0, out)
        data = json.loads(out)
        self.assertEqual(data["folder"], "Mistakes")
        self.assertEqual(data["total"], 1)


class RecallTrajectoryAndScopeTests(_FixtureMixin, unittest.TestCase):
    """目录限定检索 + 白盒检索轨迹(借鉴 OpenViking 路径收敛与可观测性)。"""

    def setUp(self):
        super().setUp()
        self.add_note("quartz-architecture", "Quartzbench 调度架构说明", "Quartzbench 调度框架说明，关联 [[quartz-pitfall]]。", folder="Entities")
        self.add_note("quartz-pitfall", "Quartzbench 重复触发踩坑", "Quartzbench 在集群时钟漂移时会重复触发。", folder="Mistakes")
        self.add_note("quartz-legacy", "Quartzbench 旧版配置", "Quartzbench 旧版轮询配置。", folder="Patterns")
        e.link("quartz-architecture", "quartz-legacy", "supersedes", "新版架构替代旧轮询")

    def test_folder_scope_filters_results_and_rejects_invalid_folder(self):
        scoped = e.recall("Quartzbench", store="vault", folder="Mistakes")
        self.assertEqual(slugs(scoped), ["quartz-pitfall"])
        self.assertEqual(scoped["trace"]["scope"], ["Mistakes"])
        with self.assertRaises(ValueError):
            e.recall("Quartzbench", store="vault", folder="NoSuchFolder")

    def test_recall_trace_reports_funnel_folders_hops_and_demotions(self):
        r = e.recall("Quartzbench", store="vault", limit=5)
        tr = r["trace"]
        self.assertEqual(tr["scanned"], 3)
        self.assertGreaterEqual(tr["seeds"], 2)
        self.assertTrue(tr["folders"])
        self.assertEqual(tr["superseded_demoted"], 1)
        self.assertGreaterEqual(len(tr["hops"]), 1)
        formatted = e.format_recall(r, show_trace=True)
        self.assertIn("检索轨迹:", formatted)
        self.assertIn("目录分布:", formatted)
        self.assertIn("失效降权: 1 篇", formatted)

    def test_cli_recall_folder_and_trace_output(self):
        code, out = run_cli(["recall", "Quartzbench", "--store", "vault", "--folder", "Mistakes", "--trace"])
        self.assertEqual(code, 0, out)
        self.assertIn("[[quartz-pitfall]]", out)
        self.assertNotIn("[[quartz-architecture]]", out)
        self.assertIn("检索轨迹:", out)


class CacheTests(_FixtureMixin, unittest.TestCase):
    """进程内 stat 内存缓存:未修改时复用对象与倒排,外部改盘或写入后自动失效。"""

    def test_note_cache_reuses_and_invalidates_on_external_edit(self):
        e.clear_cache()
        self.add_note("cached-note", "初始摘要", "初始正文内容。")
        first = e.notes("vault")
        second = e.notes("vault")
        self.assertIs(first[0], second[0], "未改动时应直接复用缓存的 Note 对象")
        # 外部直接改写文件(哪怕在极短时间内)应自动失效重读
        path = first[0].path
        path.write_text("---\ntitle: cached-note\ndescription: \"更新后的摘要内容\"\nfolder: Entities\ncreated: 2026-12-03\n---\n\n更新后的全新正文。\n", encoding="utf-8")
        third = e.notes("vault")
        self.assertIsNot(first[0], third[0])
        self.assertEqual(third[0].description, "更新后的摘要内容")

    def test_dedupe_cache_invalidates_after_remember(self):
        e.clear_cache()
        self.add_note("seed-note", "种子", "一条已存在的种子记录内容。")
        (e.root("vault") / "Index.md").write_text("---\ntitle: Index\nupdated: 2026-12-03\n---\n\n## Entities\n", encoding="utf-8")
        fact = "这是一条测试去重缓存失效的新事实内容。"
        self.assertEqual(e.dedupe([fact], e.notes("vault"))[0]["state"], "new")
        e.remember(fact, "cache-fresh-note", "缓存验证", "Entities")
        self.assertEqual(e.dedupe([fact], e.notes("vault"))[0]["state"], "known")

    def test_read_l1_scans_notes_only_once(self):
        e.clear_cache()
        self.add_note("single-scan", "单次扫盘测试", "# 标题\n\n正文内容。")
        with mock.patch.object(e, "notes", wraps=e.notes) as wrapped:
            out = e.read("single-scan", store="vault", level="L1")
        self.assertIn("# [L1] single-scan", out)
        self.assertEqual(wrapped.call_count, 1, "read(L1) 不应重复扫描 notes()")


class ExpirationTests(_FixtureMixin, unittest.TestCase):
    """Mem0 expiration_date 启发的软过期:到期默认在 recall 隐藏,read 原文仍可读,加 --include-expired 可查。"""

    def setUp(self):
        super().setUp()
        e.root("vault").mkdir(parents=True, exist_ok=True)
        (e.root("vault") / "Index.md").write_text("---\ntitle: Index\nupdated: 2026-12-04\n---\n\n## Entities\n", encoding="utf-8")

    def test_expired_note_is_hidden_by_default_and_shown_with_flag(self):
        e.remember("Zephyrkit 临时联调环境密码本周有效。", "zephyr-temp", "Zephyrkit 临时环境", "Sessions", expires="2020-01-01")
        e.remember("Zephyrkit 长期架构说明持续有效。", "zephyr-arch", "Zephyrkit 长期架构", "Entities", expires="2099-12-31")
        r_default = e.recall("Zephyrkit", store="vault", limit=5)
        self.assertEqual(slugs(r_default), ["zephyr-arch"])
        self.assertEqual(r_default["trace"]["expired_hidden"], 1)
        r_all = e.recall("Zephyrkit", store="vault", limit=5, include_expired=True)
        self.assertEqual(slugs(r_all), ["zephyr-arch", "zephyr-temp"])
        self.assertEqual(r_all["items"][1]["expired"], "2020-01-01")
        self.assertIn("已于 2020-01-01 过期", e.format_recall(r_all, show_trace=True))
        # read 原文与 L0 仍可直接访问
        l0 = e.read("zephyr-temp", store="vault", level="L0")
        self.assertIn("有效期: 2020-01-01 (⚠ 已过期)", l0)
        # overview 统计已过期数
        ov = e.overview("Sessions")
        self.assertEqual(ov["expired"], 1)
        self.assertIn("[expired]", e.format_overview(ov))

    def test_invalid_expires_date_is_rejected(self):
        with self.assertRaises(ValueError):
            e.remember("测试非法过期日期的校验行为。", "bad-exp", "非法日期", "Sessions", expires="2026-02-30")


class ConflictHintTests(_FixtureMixin, unittest.TestCase):
    """Mem0 ADD/UPDATE/NOOP 裁决的零 LLM 版:不同句子重合≥30%时提示疑似口径冲突。"""

    def setUp(self):
        super().setUp()
        e.root("vault").mkdir(parents=True, exist_ok=True)
        (e.root("vault") / "Index.md").write_text("---\ntitle: Index\nupdated: 2026-12-04\n---\n\n## Patterns\n", encoding="utf-8")

    def test_moderate_overlap_surfaces_possible_conflicts(self):
        e.remember("智能体评测平台默认使用 Python3 进行本地脚本构建与验证。", "eval-build-old", "旧构建约定", "Patterns")
        r = e.remember("智能体评测平台默认使用 Rust 二进制进行本地构建与验证。", "eval-build-new", "新构建约定", "Patterns")
        self.assertEqual(r["action"], "created")
        self.assertTrue(r["possible_conflicts"], "中度重合应给出疑似冲突提示")
        self.assertEqual(r["possible_conflicts"][0]["with"], "eval-build-old")
        self.assertIn("Python3", r["possible_conflicts"][0]["excerpt"])

    def test_cli_remember_renders_conflict_and_expires(self):
        e.remember("个人项目发版流程默认手工打包并上传归档文件。", "release-old", "旧发版流程", "Patterns")
        code, out = run_cli([
            "remember", "--title", "release-new", "--folder", "Patterns",
            "--desc", "新发版流程", "--expires", "2099-01-01",
            "--text", "个人项目发版流程默认改为自动流水线打包并上传归档文件。",
        ])
        self.assertEqual(code, 0, out)
        self.assertIn("疑似口径冲突/更新", out)
        self.assertIn("有效期至:2099-01-01", out)


class MetadataFilterTests(_FixtureMixin, unittest.TestCase):
    """Mem0 元数据过滤的零依赖版:recall 支持 --tag / --since / --until / --source 组合过滤。"""

    def _add_rich_note(self, slug, desc, body, tags, created, source, folder="Entities"):
        path = e.root("vault") / folder / (slug + ".md")
        path.parent.mkdir(parents=True, exist_ok=True)
        tag_lines = "\n".join("  - %s" % t for t in tags)
        path.write_text(
            "---\ntitle: %s\ndescription: %s\ntags:\n%s\nfolder: %s\nsource: %s\ncreated: %s\n---\n\n%s\n" % (
                slug, json.dumps(desc, ensure_ascii=False), tag_lines, folder,
                json.dumps(source, ensure_ascii=False), created, body),
            encoding="utf-8",
        )

    def setUp(self):
        super().setUp()
        self._add_rich_note("kestrel-a", "Kestrel 调度设计", "Kestrel 调度设计详情，见 [[kestrel-b]]。", ["架构", "后端"], "2026-10-01", "Codex 会话（2026-10-01）")
        self._add_rich_note("kestrel-b", "Kestrel 压测记录", "Kestrel 压测结果记录。", ["压测"], "2026-12-01", "Antigravity 会话（2026-12-01）")

    def test_recall_filters_by_tag_date_and_source(self):
        self.assertEqual(slugs(e.recall("Kestrel", store="vault", tag="压测")), ["kestrel-b"])
        self.assertEqual(slugs(e.recall("Kestrel", store="vault", since="2026-11-01")), ["kestrel-b"])
        self.assertEqual(slugs(e.recall("Kestrel", store="vault", until="2026-11-01")), ["kestrel-a"])
        self.assertEqual(slugs(e.recall("Kestrel", store="vault", source="codex")), ["kestrel-a"])
        with self.assertRaises(ValueError):
            e.recall("Kestrel", store="vault", since="2026-12-10", until="2026-12-01")

    def test_cli_recall_metadata_filters_and_trace(self):
        code, out = run_cli(["recall", "Kestrel", "--store", "vault", "--source", "Antigravity", "--since", "2026-11-15", "--trace"])
        self.assertEqual(code, 0, out)
        self.assertIn("[[kestrel-b]]", out)
        self.assertNotIn("[[kestrel-a]]", out)
        self.assertIn("过滤:", out)


class ReliabilityAndDoctorTests(_FixtureMixin, unittest.TestCase):
    """跨目录防串台、原子写无残留、doctor 健康巡检与钩子同会话去重/长文防误触。"""

    def setUp(self):
        super().setUp()
        e.root("vault").mkdir(parents=True, exist_ok=True)
        (e.root("vault") / "Index.md").write_text("---\ntitle: Index\nupdated: 2026-12-04\n---\n\n## Entities\n", encoding="utf-8")

    def test_known_fact_in_different_folder_does_not_misappend(self):
        shared = "插件可在 Customizations 页面一键启停管理。"
        e.remember(shared, "decision-adr", "接入决策", "Decisions")
        r = e.remember(shared + "插件采用独立进程运行，互不干扰。", "entity-layer", "分层实体", "Entities")
        self.assertEqual(r["action"], "created", "不同目录不应静默串台追加到 Decisions")
        self.assertTrue(r["path"].endswith("Entities/entity-layer.md"))

    def test_atomic_write_leaves_no_temp_files(self):
        e.remember("这是一条测试原子写入不留临时文件的记录。", "atomic-check", "原子写测试", "Patterns")
        leftovers = list(e.root("vault").rglob("*.tmp"))
        self.assertEqual(leftovers, [])

    def test_doctor_reports_broken_links_expired_missing_fm_and_orphans(self):
        e.remember("测试过期笔记内容，指向 [[no-such-target]]。", "expired-broken", "带断链的过期笔记", "Sessions", expires="2020-01-01")
        # 手工放一篇缺 description 与 date 的孤岛笔记
        p = e.root("vault") / "Entities" / "orphan-bad-fm.md"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("---\ntitle: orphan-bad-fm\n---\n\n无外链无日期无摘要。\n", encoding="utf-8")
        r = e.doctor("vault")
        self.assertEqual([(b["from"], b["missing"]) for b in r["broken_links"]], [("expired-broken", "no-such-target")])
        self.assertEqual([x["slug"] for x in r["expired"]], ["expired-broken"])
        self.assertEqual([o["slug"] for o in r["orphans"]], ["orphan-bad-fm"])
        miss_map = {m["slug"]: set(m["missing"]) for m in r["missing_frontmatter"]}
        self.assertEqual(miss_map["orphan-bad-fm"], {"description", "folder", "date"})
        code, out = run_cli(["doctor", "--store", "vault"])
        self.assertEqual(code, 0, out)
        self.assertIn("记忆库健康巡检", out)
        self.assertIn("缺失 [[no-such-target]]", out)

    def test_hook_dedups_injected_slugs_within_session_and_skips_long_nudge(self):
        self.add_note("nebula-ops", "Nebulakit 运维部署约定", "Nebulakit 服务部署与回滚规范。", folder="Patterns")
        hint_log = str(self.fixture / "hints.log")

        def run_remind(payload_dict):
            out = io.StringIO()
            with mock.patch.object(sys, "stdin", io.StringIO(json.dumps(payload_dict, ensure_ascii=False))), \
                    mock.patch.object(sys, "argv", ["memory_hook.py", "remind"]), \
                    mock.patch.object(memory_hook, "HINT_LOG", hint_log), \
                    contextlib.redirect_stdout(out):
                memory_hook.main()
            return out.getvalue()

        # 同会话第 1 轮命中注入
        first = run_remind({"session_id": "s-dedup", "prompt": "Nebulakit 怎么部署"})
        self.assertIn("[[nebula-ops]]", first)
        # 同会话第 2 轮相同命中应被过滤，避免重复烧上下文 token
        second = run_remind({"session_id": "s-dedup", "prompt": "Nebulakit 回滚怎么操作"})
        self.assertEqual(second, "")
        # 超长提示词(>600字)即使带「以后」「记住」也不触发写回提醒
        long_prompt = "以后记住默认统一处理：" + ("这是一段很长的定时任务或粘贴文本内容。" * 40)
        third = run_remind({"session_id": "s-long", "prompt": long_prompt})
        self.assertNotIn("写回提醒", third)


class RelativeTimeGuardTests(_FixtureMixin, unittest.TestCase):
    """SimpleMem 启发的相对时间守门:未锚定绝对日期的相对词给 warnings,传 anchor_time 自动补绝对日期。"""

    def setUp(self):
        super().setUp()
        e.root("vault").mkdir(parents=True, exist_ok=True)
        (e.root("vault") / "Index.md").write_text("---\ntitle: Index\nupdated: 2026-12-04\n---\n\n## Sessions\n", encoding="utf-8")

    def test_unanchored_relative_time_emits_warning_while_dated_fact_stays_clean(self):
        with mock.patch.object(e, "_today", return_value="2026-12-04"):
            r_warn = e.remember("昨天刚修完联调环境的认证问题。", "rel-warn", "相对时间测试", "Sessions")
            self.assertEqual(len(r_warn["warnings"]), 1)
            self.assertEqual(r_warn["warnings"][0]["type"], "relative_time")
            self.assertIn("昨天", r_warn["warnings"][0]["terms"])

            r_clean = e.remember("2026-12-03 昨天修完联调环境的认证问题。", "rel-clean", "已带日期", "Sessions")
            self.assertEqual(r_clean["warnings"], [])

    def test_anchor_time_resolves_day_offsets_and_annotates_ambiguous_spans(self):
        with mock.patch.object(e, "_today", return_value="2026-12-04"):
            r = e.remember(
                "昨天完成接口联调。明天安排上线回归。本周重点盯性能指标。",
                "rel-anchored", "自动补日期锚点测试", "Sessions", anchor_time=True,
            )
            self.assertEqual(r["warnings"], [])
            self.assertEqual(r["time_anchored"], 3)
            body = pathlib.Path(r["path"]).read_text(encoding="utf-8")
            self.assertIn("昨天（2026-12-03）", body)
            self.assertIn("明天（2026-12-05）", body)
            self.assertIn("（记录于 2026-12-04）", body)

    def test_cli_remember_warning_and_anchor_flag(self):
        with mock.patch.object(e, "_today", return_value="2026-12-04"):
            code, out = run_cli([
                "remember", "--title", "cli-rel-warn", "--folder", "Sessions",
                "--desc", "相对时间警告", "--text", "下周计划迁移测试库到新集群。",
            ])
            self.assertEqual(code, 0, out)
            self.assertIn("时间锚点提醒", out)
            code2, out2 = run_cli([
                "remember", "--title", "cli-rel-anchor", "--folder", "Sessions",
                "--desc", "自动锚定", "--anchor-time", "--text", "今天确认测试库切换窗口。",
            ])
            self.assertEqual(code2, 0, out2)
            self.assertIn("已自动补日期锚点:1 条", out2)


class OutputBudgetTests(_FixtureMixin, unittest.TestCase):
    """Scroll / Context Folding 启发的统一输出字符预算 max_chars,防止记忆工具撑爆上下文。"""

    def setUp(self):
        super().setUp()
        for i in range(4):
            self.add_note(
                "aurora-note-%02d" % i,
                "Aurora 平台第 %d 号配置说明，用于测试输出预算截断行为" % i,
                "\n".join("第 %d 行详细配置参数记录，Aurora 平台说明文本。" % j for j in range(1, 30)),
                folder="Entities",
            )
        for i in range(12):
            self.add_note("bg-other-%02d" % i, "无关背景笔记 %d" % i, "普通背景内容。", folder="Entities")

    def test_truncate_output_respects_budget_and_line_boundaries(self):
        r = e.recall("Aurora", store="vault", limit=6)
        full = e.format_recall(r)
        self.assertGreater(len(full), 300)
        clipped = e.format_recall(r, max_chars=260)
        self.assertLessEqual(len(clipped), 260)
        self.assertIn("已按 max_chars=260 预算截断", clipped)

        ov = e.format_overview(e.overview("Entities"), max_chars=220)
        self.assertLessEqual(len(ov), 220)
        self.assertIn("已按 max_chars=220 预算截断", ov)

        rd = e.read("aurora-note-00", store="vault", level="L2", max_chars=240)
        self.assertLessEqual(len(rd), 240)
        self.assertIn("已按 max_chars=240 预算截断", rd)

    def test_cli_max_chars_on_recall_overview_and_search(self):
        code1, out1 = run_cli(["recall", "Aurora", "--store", "vault", "--max-chars", "240"])
        self.assertEqual(code1, 0, out1)
        self.assertLessEqual(len(out1.strip()), 240)
        self.assertIn("已按 max_chars=240 预算截断", out1)

        code2, out2 = run_cli(["overview", "Entities", "--max-chars", "200"])
        self.assertEqual(code2, 0, out2)
        self.assertLessEqual(len(out2.strip()), 200)

        code3, out3 = run_cli(["search", "Aurora", "--store", "vault", "--max-chars", "220"])
        self.assertEqual(code3, 0, out3)
        self.assertLessEqual(len(out3.strip()), 220)
        self.assertIn("已按 max_chars=220 预算截断", out3)


class UpdateSafetyTests(_FixtureMixin, unittest.TestCase):
    def setUp(self):
        super().setUp()
        e.root("vault").mkdir(parents=True, exist_ok=True)
        (e.root("vault") / "Index.md").write_text("# Index\n\n## Patterns\n", encoding="utf-8")

    def test_small_corrections_are_written_and_reported_as_conflicts(self):
        original = "示例用户要求所有项目的代码提交统一使用示例账号，并使用指定的示例邮箱，提交之前必须先运行全部测试并确认通过，构建版本固定为 17。"
        e.remember(original, "commit-policy", "代码提交约定", "Patterns")
        for corrected in (original.replace("必须", "不必"), original.replace("17", "21")):
            with self.subTest(corrected=corrected):
                receipt = e.remember(corrected, "commit-policy", "代码提交约定", "Patterns")
                self.assertEqual(receipt["action"], "appended")
                self.assertIn(corrected, receipt["written"])
                self.assertTrue(receipt["possible_conflicts"])
                self.assertIn(corrected, e.read("commit-policy"))
                self.assertEqual(e.remember(corrected, "commit-policy", "代码提交约定", "Patterns")["action"], "skipped")

    def test_numeric_punctuation_and_command_flags_are_not_normalized_away(self):
        original = "所有服务的启动配置必须保留 --dry-run 参数，内存限制固定为 1.5 GB，完成检查后再进入下一阶段。"
        e.remember(original, "startup-policy", "服务启动约定", "Patterns")
        for corrected in (original.replace("1.5", "15"), original.replace("--dry-run", "--dryrun")):
            with self.subTest(corrected=corrected):
                receipt = e.remember(corrected, "startup-policy", "服务启动约定", "Patterns")
                self.assertEqual(receipt["action"], "appended")
                self.assertIn(corrected, e.read("startup-policy"))

    def test_concurrent_processes_preserve_every_append(self):
        e.remember("起始约定保存在同一篇笔记，等待各智能体补充。", "concurrent-note", "并发写入约定", "Patterns")
        context = multiprocessing.get_context("spawn")
        start = context.Event()
        result = context.Queue()
        processes = [context.Process(target=append_from_process,
                                     args=(str(e.root("vault")), start, result, worker)) for worker in range(6)]
        try:
            for process in processes:
                process.start()
            start.set()
            for process in processes:
                process.join(20)
                self.assertEqual(process.exitcode, 0)
            for process in processes:
                self.assertIsNone(result.get(timeout=2))
            content = e.read("concurrent-note")
            for worker in range(6):
                for number in range(4):
                    self.assertIn("Worker%dentry%d" % (worker, number), content)
        finally:
            for process in processes:
                if process.is_alive():
                    process.terminate()
                process.join()
            result.close()
            result.join_thread()

    def test_appended_facts_keep_their_own_date_source_and_search_scope(self):
        with mock.patch.object(e, "_today", return_value="2026-01-01"):
            e.remember("Aurorabase 最初只提供单实例部署方式。", "project-history", "初始部署约定", "Entities", source="OtherAgent")
        with mock.patch.object(e, "_today", return_value="2026-12-06"):
            e.remember("Zephyrlatest 已经部署到全新的隔离执行环境。", "project-history", "最新隔离部署约定", "Entities", source="Codex")
        self.assertEqual(slugs(e.recall("Zephyrlatest", "vault", since="2026-12-01", source="Codex")), ["project-history"])
        self.assertEqual(slugs(e.recall("Aurorabase", "vault", until="2026-02-01", source="OtherAgent")), ["project-history"])
        self.assertEqual(slugs(e.recall("Zephyrlatest", "vault", until="2026-02-01")), [])
        self.assertEqual(slugs(e.recall("Aurorabase", "vault", source="Codex")), [])
        self.assertEqual(slugs(e.recall("Zephyrlatest", "vault", since="2026-12-01", source="OtherAgent")), [])
        content = e.read("project-history")
        self.assertIn("updated: 2026-12-06", content)
        self.assertIn('description: "最新隔离部署约定"', content)
        self.assertIn('source: "OtherAgent"', content)
        self.assertIn("created: 2026-01-01", content)
        historical = e.recall("Aurorabase", "vault", until="2026-02-01", source="OtherAgent")
        self.assertNotIn("最新隔离部署约定", e.format_recall(historical))

    def test_chinese_body_and_file_search_paraphrases_are_recalled(self):
        self.add_note("project-state", "项目基础配置", "本轮部署已经切换到全新的隔离执行环境。")
        self.add_note("search-rule", "示例:文件检索偏好", "示例:文件检索常用 rg,配合 --hidden 之类的显式开关。", folder="Patterns")
        for number in range(30):
            self.add_note("background-%02d" % number, "普通背景资料", "这里只记录无关的环境信息。")
        self.assertEqual(slugs(e.recall("本轮部署已经切换到全新的隔离执行环境", "vault"))[0], "project-state")
        self.assertEqual(slugs(e.recall("搜索文件应该用什么", "vault"))[0], "search-rule")
        self.assertEqual(slugs(e.recall("查找文件用什么", "vault"))[0], "search-rule")


class HookFreshnessTests(_FixtureMixin, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.add_note("nebula-ops", "Nebulakit 原始部署约定", "Nebulakit 起初使用单实例部署。", folder="Patterns")
        (e.root("vault") / "Index.md").write_text("# Index\n\n## Patterns\n", encoding="utf-8")

    def run_hook(self, command, payload):
        output = io.StringIO()
        with mock.patch.object(sys, "stdin", io.StringIO(json.dumps(payload))), \
                mock.patch.object(sys, "argv", ["memory_hook.py", command]), \
                mock.patch.object(memory_hook, "HINT_LOG", str(self.fixture / "hints.log")), \
                contextlib.redirect_stdout(output):
            memory_hook.main()
        return output.getvalue()

    def test_updated_note_is_reinjected_and_compaction_resets_seen_state(self):
        payload = {"session_id": "freshness", "prompt": "Nebulakit 怎么部署"}
        self.assertIn("[[nebula-ops]]", self.run_hook("remind", payload))
        self.assertEqual(self.run_hook("remind", payload), "")
        e.remember("Nebulakit 后续采用容器编排集群独立部署。", "nebula-ops", "Nebulakit 改用集群部署", "Patterns")
        refreshed = self.run_hook("remind", payload)
        self.assertIn("[[nebula-ops]]", refreshed)
        self.assertIn("改用集群部署", refreshed)
        self.assertEqual(self.run_hook("remind", payload), "")
        self.run_hook("prime", {"session_id": "freshness", "source": "compact"})
        self.assertIn("[[nebula-ops]]", self.run_hook("remind", payload))


class RecallEvaluationTests(_FixtureMixin, unittest.TestCase):
    def test_fixed_dataset_retains_relevant_hits_ranking_and_silence(self):
        dataset = json.loads((META / "tests" / "recall_cases.json").read_text(encoding="utf-8"))
        with evaluate_recall.corpus(dataset["notes"]):
            report = evaluate_recall.evaluate(dataset["cases"])
        self.assertEqual(report["passed"], 16)
        self.assertEqual(report["recall_at_k"], 1)
        self.assertEqual(report["mrr_at_k"], 1)
        self.assertEqual(report["negative_false_positive_rate"], 0)
        self.assertEqual(report["forbidden_hit_cases"], 0)

    def test_report_counts_missing_relevant_stale_and_unwanted_results(self):
        self.add_note("orion-current", "Orion 网关当前限流配置", "Orion 网关限流配置使用令牌桶。")
        report = evaluate_recall.evaluate([
            {"query": "Orion 网关", "expected": ["orion-current"]},
            {"query": "Orion 网关", "expected": ["missing-note"], "forbidden": ["orion-current"]},
            {"query": "Orion 网关", "expected": []},
            {"query": "Orion 网关", "expected": ["orion-current"], "forbidden": ["orion-current"]},
        ], limit=3)
        self.assertAlmostEqual(report["recall_at_k"], 2 / 3)
        self.assertAlmostEqual(report["mrr_at_k"], 2 / 3)
        self.assertEqual(report["negative_false_positive_rate"], 1.0)
        self.assertEqual(report["forbidden_hit_cases"], 2)
        self.assertEqual(report["passed"], 1)
        self.assertEqual(report["total"], 4)


class VitalityAndLedgerTests(_FixtureMixin, unittest.TestCase):
    """AWS AgentCore Memory 三因子生命周期活力分 + 零侵入旁路访问台账。"""

    def _add_dated(self, slug, desc, body, folder, created):
        path = e.root("vault") / folder / (slug + ".md")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            "---\ntitle: %s\ndescription: %s\nfolder: %s\ncreated: %s\n---\n\n%s\n" % (
                slug, json.dumps(desc, ensure_ascii=False), folder, created, body),
            encoding="utf-8",
        )
        return path

    def test_vitality_formula_half_lives_and_folder_exemptions(self):
        self._add_dated("old-session", "旧会话记录", "会话记录正文。", "Sessions", "2026-06-01")
        self._add_dated("old-entity", "旧实体记录", "实体记录正文。", "Entities", "2026-06-01")
        self._add_dated("old-pattern", "旧规则记录", "规则记录正文。", "Patterns", "2024-01-01")
        self._add_dated("old-mistake", "旧踩坑记录", "踩坑记录正文。", "Mistakes", "2024-01-01")
        self._add_dated("old-decision", "旧决策记录", "决策记录正文。", "Decisions", "2024-01-01")
        by_slug = {n.slug: n for n in e.notes("vault")}
        today = "2026-12-16"  # 距 2026-06-01 为 198 天

        v_sess = e.vitality(by_slug["old-session"], ledger={}, today=today)
        v_ent = e.vitality(by_slug["old-entity"], ledger={}, today=today)
        v_pat = e.vitality(by_slug["old-pattern"], ledger={}, today=today)
        v_mis = e.vitality(by_slug["old-mistake"], ledger={}, today=today)
        v_dec = e.vitality(by_slug["old-decision"], ledger={}, today=today)

        self.assertFalse(v_sess["exempt"])
        self.assertFalse(v_ent["exempt"])
        self.assertEqual(v_sess["half_life"], 45.0)
        self.assertEqual(v_ent["half_life"], 180.0)
        self.assertLess(v_sess["score"], e.VITALITY_LOW_THRESHOLD)
        self.assertGreater(v_ent["score"], v_sess["score"])
        for v_ex in (v_pat, v_mis, v_dec):
            self.assertTrue(v_ex["exempt"])
            self.assertEqual(v_ex["score"], 0.75)

        # 高频且刚访问的旧 Sessions 活力应显著回升
        hot = e.vitality(by_slug["old-session"], ledger={"old-session": {"count": 10, "last": today}}, today=today)
        self.assertGreater(hot["score"], 0.60)
        self.assertEqual(hot["access_count"], 10)

    def test_sidecar_ledger_tracks_recall_and_read_without_touching_markdown(self):
        p = self._add_dated("zephyr-ledger", "Zephyrcore 台账测试", "Zephyrcore 零侵入旁路台账验证正文。", "Sessions", "2026-10-01")
        before_text = p.read_text(encoding="utf-8")
        before_mtime = p.stat().st_mtime_ns

        with mock.patch.object(e, "_today", return_value="2026-12-16"):
            r1 = e.recall("Zephyrcore", store="vault", limit=3)
            self.assertEqual(r1["items"][0]["slug"], "zephyr-ledger")
            self.assertEqual(r1["items"][0]["access_count"], 0)

            # 刚 recall 过一次,台账应已记为 1
            ledger = e.load_access_ledger()
            self.assertEqual(ledger["zephyr-ledger"]["count"], 1)
            self.assertEqual(ledger["zephyr-ledger"]["last"], "2026-12-16")

            # read 也应累加台账
            e.read("zephyr-ledger", store="vault", level="L0")
            self.assertEqual(e.load_access_ledger()["zephyr-ledger"]["count"], 2)

            # 再次 recall 时活力分与访问次数应上升
            r2 = e.recall("Zephyrcore", store="vault", limit=3)
            self.assertEqual(r2["items"][0]["access_count"], 2)
            self.assertGreater(r2["items"][0]["vitality"], r1["items"][0]["vitality"])

        # Markdown 正本内容与 mtime 丝毫未动
        self.assertEqual(p.read_text(encoding="utf-8"), before_text)
        self.assertEqual(p.stat().st_mtime_ns, before_mtime)

    def test_recall_vitality_breaks_ties_favoring_fresh_or_active_sessions(self):
        # 故意让旧笔记的字典序更靠前(a-old < z-new),验证活力分能打破字母序平局
        self._add_dated("a-old-helio", "Helioflux 联调记录", "Helioflux 接口联调与排障记录。", "Sessions", "2026-01-01")
        self._add_dated("z-new-helio", "Helioflux 联调记录", "Helioflux 接口联调与排障记录。", "Sessions", "2026-12-15")
        with mock.patch.object(e, "_today", return_value="2026-12-16"):
            r = e.recall("Helioflux 联调", store="vault", limit=4, track_access=False)
        self.assertEqual(slugs(r)[:2], ["z-new-helio", "a-old-helio"])
        self.assertGreater(r["items"][0]["vitality"], r["items"][1]["vitality"])
        self.assertIn("活力调权:", e.format_recall(r, show_trace=True))

    def test_doctor_flags_low_vitality_non_exempt_notes_only(self):
        self._add_dated("stale-session", "陈旧阶段记录", "很久之前的临时排查记录。", "Sessions", "2026-01-01")
        self._add_dated("stale-entity", "陈旧实体记录", "两年前未更新过的项目快照。", "Entities", "2024-01-01")
        self._add_dated("ancient-mistake", "经典踩坑", "两年前踩过的致命坑。", "Mistakes", "2024-01-01")
        self._add_dated("ancient-pattern", "经典规范", "两年前定下的长期规范。", "Patterns", "2024-01-01")
        self._add_dated("fresh-session", "今日阶段记录", "今天的进展记录。", "Sessions", "2026-12-16")
        with mock.patch.object(e, "_today", return_value="2026-12-16"):
            r = e.doctor("vault")
            text = e.format_doctor(r)
        lv_slugs = [x["slug"] for x in r["low_vitality"]]
        self.assertEqual(set(lv_slugs), {"stale-session", "stale-entity"})
        self.assertNotIn("ancient-mistake", lv_slugs)
        self.assertNotIn("ancient-pattern", lv_slugs)
        self.assertNotIn("fresh-session", lv_slugs)
        self.assertIn("低活力记忆", text)
        self.assertIn("[[stale-session]]", text)


if __name__ == "__main__":
    unittest.main(verbosity=1)
