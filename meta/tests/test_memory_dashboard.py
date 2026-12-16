"""Dashboard contracts: real temporary vaults, operations and Git history."""
import json
import contextlib
import io
import os
import pathlib
import plistlib
import re
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import memory_engine as e
import memory_dashboard as dashboard
import memory_cli
import memory_hook


class DashboardTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.vault = pathlib.Path(self.temp.name)
        (self.vault / "Index.md").write_text("# Index\n", encoding="utf-8")
        (self.vault / "AGENTS.md").write_text("# Agents\n", encoding="utf-8")
        (self.vault / "meta").mkdir(exist_ok=True)
        for folder in e.FOLDERS:
            (self.vault / folder).mkdir()
        patch = mock.patch.dict(os.environ, {
            "MEMORY_VAULT_ROOT": str(self.vault),
            "MEMORY_STUDY_ROOT": str(self.vault / "study"),
            "MEMORY_ACCESS_LEDGER": str(self.vault / ".memory-runtime/access_ledger.json"),
            "MEMORY_EVENTS_DISABLED": "0", "MEMORY_CLIENT": "test-client",
            "MEMORY_SESSION_ID": "", "MEMORY_REQUEST_ID": "",
        })
        patch.start()
        self.addCleanup(patch.stop)
        e.clear_cache()

    def remember(self, text="Zephyrlens 服务使用独立容器进行部署。", **kwargs):
        return e.remember(text, "zephyr-rule", "Zephyrlens 部署约定", "Patterns", **kwargs)

    def test_operations_count_returned_notes_without_logging_query_or_body(self):
        self.remember()
        e.recall("Zephyrlens", "vault")
        e.recall("unfindable-private-question", "vault")
        e.read("zephyr-rule", level="L1")
        result = dashboard.collect()
        self.assertEqual(result["usage"]["recalls"], 2)
        self.assertEqual(result["usage"]["empty_recalls"], 1)
        self.assertEqual(result["usage"]["reads"], 1)
        note = result["notes"][0]
        self.assertEqual((note["recalls"], note["reads"], note["writes"]), (1, 1, 1))
        events = "".join(p.read_text() for p in (self.vault / ".memory-runtime/events").glob("*.jsonl"))
        self.assertNotIn("unfindable-private-question", events)
        self.assertNotIn("独立容器", events)
        self.assertEqual(len(events.splitlines()), 4, "internal neighbor lookup must not count as a recall")
        self.assertTrue(all(event["client"] == "test-client" for event in result["events"]))

    def git(self, *args):
        return subprocess.check_output(["git", "-C", str(self.vault), *args], text=True).strip()

    def test_read_levels_misses_and_sessions_are_distinct(self):
        self.remember()
        with e.observation_context(session_id="private-session-a"):
            e.recall("Zephyrlens", "vault")
            e.read("zephyr-rule", level="L0")
            e.read("zephyr-rule", level=" l1 ")
            e.read("zephyr-rule", start_line=1, end_line=4)
            e.read("zephyr-rule", start_line=5, end_line=8)
            e.read("Patterns/missing.md")
        with e.observation_context(session_id="private-session-b"):
            e.read("zephyr-rule", level="L1")
        e.read("zephyr-rule", level="L1")
        result = dashboard.collect()
        usage, note = result["usage"], result["notes"][0]
        self.assertEqual(usage["reads"], 6)
        self.assertEqual(usage["read_requests"], 7)
        self.assertEqual(usage["read_misses"], 1)
        self.assertEqual(usage["read_levels"], {"L0": 1, "L1": 3, "L2": 2, "unknown": 0})
        self.assertEqual(note["read_levels"], usage["read_levels"])
        self.assertEqual((usage["sessions"], note["sessions"]), (2, 2))
        self.assertEqual(note["unattributed_accesses"], 1)
        self.assertEqual(usage["errors"], 0)
        records = dashboard.events()[0]
        self.assertTrue(all(record.get("request_id") for record in records))
        self.assertNotIn("private-session", json.dumps(records))
        self.assertIsNone(records[-1]["session_id"], "context must not leak into later calls")

    def test_duplicate_requests_and_results_count_once_but_new_requests_count_again(self):
        self.remember()
        with e.observation_context(session_id="session-a", request_id="request-a"):
            e.recall("Zephyrlens", "vault")
        log = next((self.vault / ".memory-runtime/events").glob("*.jsonl"))
        record = dashboard.events()[0][-1]
        record["id"] = "second-layer-event"
        record["notes"] *= 2
        with log.open("a") as stream:
            stream.write(json.dumps(record) + "\n")
        with e.observation_context(session_id="session-a", request_id="request-b"):
            e.recall("Zephyrlens", "vault")
        with e.observation_context(session_id="session-b", request_id="request-a"):
            e.recall("Zephyrlens", "vault")
        result = dashboard.collect()
        self.assertEqual((result["usage"]["recalls"], result["usage"]["returned_notes"]), (3, 3))
        self.assertEqual((result["notes"][0]["recalls"], result["notes"][0]["sessions"]), (3, 2))

    def test_legacy_events_keep_counts_without_inventing_levels_or_sessions(self):
        self.remember()
        e.read("zephyr-rule")
        log = next((self.vault / ".memory-runtime/events").glob("*.jsonl"))
        record = dashboard.events()[0][-1]
        for field in ("level", "session_id", "request_id", "id"):
            record.pop(field, None)
        log.write_text(json.dumps(record) + "\n", encoding="utf-8")
        result = dashboard.collect()
        self.assertEqual(result["usage"]["reads"], 1)
        self.assertEqual(result["usage"]["read_levels"]["unknown"], 1)
        self.assertEqual(result["notes"][0]["sessions"], 0)
        self.assertEqual(result["notes"][0]["unattributed_accesses"], 1)

    def test_cli_passes_session_and_request_context_without_leaking_it(self):
        self.remember()
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(memory_cli.main(["read", "zephyr-rule", "--level", "L1",
                                             "--session-id", "cli-session", "--request-id", "cli-request"]), 0)
            self.assertEqual(memory_cli.main(["read", "zephyr-rule", "--level", "L2"]), 0)
        records = dashboard.events()[0][-2:]
        self.assertTrue(records[0]["session_id"])
        self.assertIsNone(records[1]["session_id"])
        self.assertEqual(dashboard.collect()["notes"][0]["sessions"], 1)

    def test_resident_injection_is_separate_from_recall_and_read(self):
        self.remember()
        (self.vault / "meta").mkdir(exist_ok=True)
        (self.vault / "meta/resident-memory.md").write_text("- [[zephyr-rule]]\n")
        (self.vault / "Index.md").write_text("# Index\n- [[zephyr-rule]] — Zephyrlens 部署约定\n")
        payload = json.dumps({"session_id": "hook-session"})
        with mock.patch.object(sys, "argv", ["memory_hook.py", "prime"]), \
                mock.patch.object(sys, "stdin", io.StringIO(payload)), \
                mock.patch.object(memory_hook, "HINT_LOG", str(self.vault / "hook/hints.log")), \
                contextlib.redirect_stdout(io.StringIO()):
            memory_hook.main()
        result = dashboard.collect()
        self.assertEqual(result["usage"]["injections"], 1)
        self.assertEqual(result["usage"]["injected_notes"], 1)
        self.assertEqual(result["notes"][0]["injections"], 1)
        self.assertEqual((result["usage"]["recalls"], result["usage"]["reads"], result["notes"][0]["sessions"]), (0, 0, 0))

    def test_git_counts_commits_touching_notes_and_includes_uncommitted_state(self):
        self.remember()
        self.git("init", "-q")
        self.git("config", "user.name", "Dashboard Test")
        self.git("config", "user.email", "test@example.invalid")
        self.git("add", "Patterns")
        self.git("commit", "-qm", "initial note")
        self.remember("Zephyrlens 新版采用健康探针校验发布结果。")
        self.git("add", "Patterns")
        self.git("commit", "-qm", "update note")
        (self.vault / "README.md").write_text("not a memory")
        self.git("add", "README.md")
        self.git("commit", "-qm", "unrelated commit")
        self.remember("Zephyrlens 故障处理必须先检查滚动发布日志。")
        result = dashboard.collect()
        self.assertEqual(result["git"]["commits"], 2)
        self.assertEqual(result["notes"][0]["changes"], 2)
        self.assertTrue(result["notes"][0]["uncommitted"])
        revision = result["notes"][0]["history"][0]["sha"]
        patch = dashboard.diff("Patterns/zephyr-rule.md", revision)
        self.assertIn("健康探针", patch)
        with self.assertRaises(ValueError):
            dashboard.diff("../outside.md", revision)

    def test_no_events_is_unknown_and_missing_git_is_not_a_failure(self):
        with mock.patch.dict(os.environ, {"MEMORY_EVENTS_DISABLED": "1"}):
            self.remember()
        result = dashboard.collect()
        self.assertIsNone(result["usage"]["since"])
        self.assertFalse(result["git"]["available"])
        self.assertIsNone(result["notes"][0]["changes"])
        self.assertEqual(result["total"], 1)

    def test_cli_exports_obsidian_page_and_activity_without_refresh_counting_as_usage(self):
        self.remember()
        e.recall("Zephyrlens", "vault")
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(memory_cli.main(["dashboard", "--vault", str(self.vault)]), 0)
        snapshot = json.loads((self.vault / ".memory-runtime/dashboard.json").read_text(encoding="utf-8"))
        self.assertFalse((self.vault / "记忆运行看板.md").exists())
        self.assertFalse((self.vault / "meta/dashboard-activity.svg").exists())
        html_page = (self.vault / "meta/memory-dashboard.html").read_text(encoding="utf-8")
        self.assertIn('type="application/json"', html_page)
        self.assertIn('id="note-search"', html_page)
        self.assertIn("zephyr-rule", html_page)
        self.assertIn("meta/memory-dashboard.html|", (self.vault / "记忆交互看板.md").read_text())
        self.assertEqual(snapshot["usage"]["recalls"], 1)
        self.assertEqual(len(dashboard.events()[0]), 2)

    def test_dashboard_without_retrievals_renders_zero_activity_and_keeps_recording(self):
        self.remember()
        dashboard.generate()
        e.recall("Zephyrlens", "vault")
        result = dashboard.collect()
        self.assertEqual(result["usage"]["recalls"], 1)
        self.assertIn("尚无使用事件", (self.vault / "meta/memory-dashboard.html").read_text(encoding="utf-8"))

    def test_unchanged_snapshot_preserves_files_even_after_dashboard_only_commit(self):
        self.remember()
        self.git("init", "-q")
        self.git("config", "user.name", "Dashboard Test")
        self.git("config", "user.email", "test@example.invalid")
        self.git("add", "Patterns")
        self.git("commit", "-qm", "initial note")
        first = dashboard.generate()
        paths = [self.vault / ".memory-runtime/dashboard.json",
                 self.vault / "meta/memory-dashboard.html", self.vault / "记忆交互看板.md"]
        before = [path.stat().st_mtime_ns for path in paths]
        self.git("add", "meta/memory-dashboard.html", "记忆交互看板.md")
        self.git("commit", "-qm", "backup dashboard")
        self.assertEqual(dashboard.generate(), first)
        self.assertEqual([path.stat().st_mtime_ns for path in paths], before)
        e.read("zephyr-rule", level="L1")
        self.assertEqual(dashboard.generate()["usage"]["reads"], 1)
        self.assertNotEqual(paths[1].stat().st_mtime_ns, before[1])
        self.assertEqual(paths[2].stat().st_mtime_ns, before[2])

    @unittest.skipUnless(sys.platform == "darwin", "macOS login agent")
    def test_auto_refresh_installs_daily_calendar_without_starting_a_watcher(self):
        home = self.vault / "user-home"
        loaded = True  # An existing persistent watcher must be replaced.
        stopped_old = False
        def launchctl(command, **kwargs):
            nonlocal loaded, stopped_old
            action = command[1]
            if action == "bootout":
                loaded, stopped_old = False, True
            elif action == "bootstrap":
                self.assertTrue(stopped_old)
                loaded = True
            elif action not in ("enable", "print", "disable"):
                self.fail("unexpected immediate service launch: " + action)
            return subprocess.CompletedProcess(command, 0 if loaded or action != "print" else 113,
                                               stdout="state = waiting\n", stderr="")
        with mock.patch.object(pathlib.Path, "home", return_value=home), \
                mock.patch.object(subprocess, "run", side_effect=launchctl):
            result = dashboard.configure_auto_refresh()
        config = plistlib.loads(pathlib.Path(result["plist"]).read_bytes())
        self.assertEqual(config["StartCalendarInterval"], {"Hour": 8, "Minute": 0})
        self.assertFalse(config.get("KeepAlive", False))
        self.assertFalse(config.get("RunAtLoad", False))
        self.assertNotIn("--watch", config["ProgramArguments"])
        self.assertNotIn("StartInterval", config)
        self.assertNotIn("WatchPaths", config)

    @unittest.skipUnless(sys.platform == "darwin", "native macOS file watcher")
    def test_background_watch_refreshes_notes_and_usage_without_idle_writes(self):
        self.remember()
        self.git("init", "-q")
        self.git("config", "user.name", "Dashboard Test")
        self.git("config", "user.email", "test@example.invalid")
        process = subprocess.Popen([sys.executable, "-B", str(pathlib.Path(dashboard.__file__)),
                                    "--vault", str(self.vault), "--watch"],
                                   stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
        def stop():
            process.terminate()
            process.communicate(timeout=5)
        self.addCleanup(stop)
        page = self.vault / "meta/memory-dashboard.html"
        target = self.vault / ".memory-runtime/dashboard.json"
        def wait_for(predicate):
            deadline = time.monotonic() + 12
            while time.monotonic() < deadline:
                if process.poll() is not None:
                    self.fail("watcher exited: " + process.stderr.read())
                if target.exists():
                    snapshot = json.loads(target.read_text(encoding="utf-8"))
                    if predicate(snapshot):
                        return snapshot
                time.sleep(.1)
            self.fail("background snapshot did not update")
        wait_for(lambda data: data["total"] == 1)
        initial = page.stat().st_mtime_ns
        time.sleep(3)
        self.assertEqual(page.stat().st_mtime_ns, initial)
        self.assertEqual(len(dashboard.events()[0]), 1, "refresh never records usage")
        self.git("add", "Patterns")
        self.git("commit", "-qm", "initial note")
        wait_for(lambda data: data["git"]["commits"] == 1)
        e.read("zephyr-rule", level="L1")
        wait_for(lambda data: data["usage"]["reads"] == 1)
        note = self.vault / "Patterns/zephyr-rule.md"
        replacement = note.with_suffix(".tmp")
        replacement.write_text(note.read_text().replace("Zephyrlens 部署约定", "Zephyrlens 新部署约定"))
        replacement.replace(note)
        wait_for(lambda data: data["notes"][0]["description"] == "Zephyrlens 新部署约定")
        note.unlink()
        wait_for(lambda data: data["total"] == 0)
        self.remember()
        wait_for(lambda data: data["total"] == 1)

    def test_html_export_keeps_note_metadata_as_inert_data(self):
        attack = '</script><img src=x onerror=alert(1)> & <script>bad()</script>'
        e.remember("Zephyrlens 部署约定。", "zephyr-rule", attack, "Patterns")
        dashboard.generate()
        page = (self.vault / "meta/memory-dashboard.html").read_text(encoding="utf-8")
        payload = re.search(r'<script id="dashboard-data" type="application/json">(.*?)</script>', page, re.S).group(1)
        self.assertNotIn("<", payload)
        self.assertEqual(json.loads(payload)["notes"][0]["description"], attack)
        self.assertNotIn(attack, page)

    def test_corrupt_event_lines_are_reported_without_breaking_dashboard(self):
        self.remember()
        log = next((self.vault / ".memory-runtime/events").glob("*.jsonl"))
        with log.open("a") as stream:
            stream.write('{"v":1,"operation":"recall","time":"2026-12-11"}\n{partial\n')
        result = dashboard.collect()
        self.assertEqual(result["malformed_events"], 2)
        self.assertEqual(result["usage"]["writes"], 1)

    def test_logging_failure_does_not_change_memory_operation(self):
        (self.vault / ".memory-runtime").write_text("blocked")
        result = self.remember()
        self.assertEqual(result["action"], "created")
        self.assertIn("独立容器", e.read("zephyr-rule"))

    def test_failed_operations_keep_errors_without_logging_arguments(self):
        with self.assertRaises(ValueError):
            e.read("../../private-argument-marker.md")
        result = dashboard.collect()
        self.assertEqual(result["usage"]["errors"], 1)
        self.assertNotIn("private-argument-marker", json.dumps(result["events"]))

    def test_health_surfaces_low_vitality_sessions_and_exempts_patterns(self):
        (self.vault / "Sessions/stale-snap.md").write_text(
            "---\ntitle: stale-snap\ndescription: 旧会话快照\nfolder: Sessions\ncreated: 2025-01-01\n---\n\n旧记录。\n",
            encoding="utf-8",
        )
        (self.vault / "Patterns/old-rule.md").write_text(
            "---\ntitle: old-rule\ndescription: 长期规范\nfolder: Patterns\ncreated: 2024-01-01\n---\n\n长期规范。\n",
            encoding="utf-8",
        )
        snapshot = dashboard.generate()
        self.assertEqual(snapshot["health"]["low_vitality"], 1)
        self.assertEqual([x["slug"] for x in snapshot["low_vitality_notes"]], ["stale-snap"])
        html_page = (self.vault / "meta/memory-dashboard.html").read_text(encoding="utf-8")
        self.assertIn("low-vitality-note", html_page)
        self.assertIn("stale-snap", html_page)


if __name__ == "__main__":
    unittest.main(verbosity=1)
