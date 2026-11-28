from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import threading
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

TEST_ROOT = ROOT / ".tmp_tests"
TEST_ROOT.mkdir(exist_ok=True)

from core import safe_guard  # noqa: E402
from core.config_store import ConfigStore  # noqa: E402
from core.errors import CancelledError  # noqa: E402
from core.folder_scanner import FolderScanner, human_size  # noqa: E402
from core.junction_service import (  # noqa: E402
    create_junction,
    is_junction,
    junction_state,
    read_reparse,
    remove_junction,
)
from core.log_service import LogService  # noqa: E402
from core.migration_service import MigrationPlan, MigrationService  # noqa: E402
from core.paths import config_file, logs_file, records_file, tasks_dir  # noqa: E402
from core.records_store import RecordsStore  # noqa: E402


def make_services(test_dir: str):
    os.environ["DATABRIDGER_HOME"] = os.path.join(test_dir, "appdata")
    os.makedirs(os.environ["DATABRIDGER_HOME"], exist_ok=True)
    config = ConfigStore(config_file())
    logs = LogService(logs_file(), config.log_retention_days, config.log_max_entries)
    records = RecordsStore(records_file())
    scanner = FolderScanner()
    service = MigrationService(logs, records, scanner)
    return config, logs, records, scanner, service


def write_file(path: str, content: bytes) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(content)


class CoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = tempfile.mkdtemp(prefix="db-", dir=str(TEST_ROOT))
        self.config, self.logs, self.records, self.scanner, self.service = make_services(self.dir)

    def tearDown(self) -> None:
        for task in self.service.interrupted_tasks():
            try:
                os.remove(os.path.join(str(tasks_dir()), task["id"] + ".json"))
            except OSError:
                pass
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_blocklist(self):
        self.assertFalse(safe_guard.check_source(os.environ.get("SystemRoot", r"C:\Windows")).ok)
        self.assertFalse(safe_guard.check_source("C:\\Program Files").ok)
        self.assertFalse(safe_guard.check_source("C:\\Program Files\\SomeApp").ok)
        self.assertFalse(safe_guard.check_source("C:\\").ok)
        self.assertFalse(safe_guard.check_source(os.environ["USERPROFILE"]).ok)
        home = os.environ["USERPROFILE"]
        users_root = os.path.dirname(os.path.normpath(home))
        if os.path.basename(users_root).lower() == "users":
            self.assertIsNotNone(safe_guard.blocked_reason(users_root))
            self.assertIsNotNone(safe_guard.blocked_reason(os.path.join(users_root, "OtherProfile")))
            appdata = os.path.join(home, "AppData")
            self.assertIsNotNone(safe_guard.blocked_reason(appdata))
            self.assertIsNotNone(safe_guard.blocked_reason(os.path.join(appdata, "Local")))
            self.assertIsNotNone(safe_guard.blocked_reason(os.path.join(appdata, "Roaming")))
            self.assertIsNone(
                safe_guard.blocked_reason(os.path.join(appdata, "Local", "SomeApp", "Cache"))
            )
        self.assertTrue(safe_guard.check_source(self.dir).ok)
        self.assertFalse(safe_guard.check_target(self.dir, os.path.join(self.dir, "sub")).ok)
        self.assertFalse(safe_guard.check_target(os.path.join(self.dir, "sub"), self.dir).ok)

    def test_has_migratable_descendant(self):
        home = r"C:\Users\Alice"
        self.assertTrue(safe_guard.has_migratable_descendant("C:\\", home=home))
        self.assertTrue(safe_guard.has_migratable_descendant(home, home=home))
        self.assertTrue(safe_guard.has_migratable_descendant(r"C:\Users", home=home))
        self.assertTrue(safe_guard.has_migratable_descendant(r"C:\Users\Bob", home=home))
        self.assertTrue(safe_guard.has_migratable_descendant(home + r"\AppData", home=home))
        self.assertTrue(safe_guard.has_migratable_descendant(home + r"\AppData\Local", home=home))
        self.assertTrue(safe_guard.has_migratable_descendant(home + r"\AppData\Roaming", home=home))
        self.assertFalse(safe_guard.has_migratable_descendant(home + r"\AppData\Local\SomeApp", home=home))
        self.assertFalse(safe_guard.has_migratable_descendant(r"C:\Windows", home=home))
        self.assertFalse(safe_guard.has_migratable_descendant(r"C:\ProgramData", home=home))
        self.assertFalse(safe_guard.has_migratable_descendant(r"D:\Projects", home=home))

    def test_junction_roundtrip(self):
        source = os.path.join(self.dir, "src")
        target = os.path.join(self.dir, "target")
        os.makedirs(source)
        os.makedirs(target)
        write_file(os.path.join(target, "hello.txt"), b"hello-junction")
        link = os.path.join(self.dir, "link")
        created = create_junction(link, target)
        self.assertTrue(is_junction(link))
        self.assertEqual(os.path.normcase(os.path.abspath(created)), os.path.normcase(os.path.abspath(target)))
        info = read_reparse(link)
        self.assertIsNotNone(info)
        self.assertEqual(junction_state(link, target), "ok")
        with open(os.path.join(link, "hello.txt"), "rb") as fh:
            self.assertEqual(fh.read(), b"hello-junction")
        remove_junction(link)
        self.assertFalse(os.path.lexists(link))
        self.assertTrue(os.path.isfile(os.path.join(target, "hello.txt")))

    def test_size_scan(self):
        folder = os.path.join(self.dir, "data")
        write_file(os.path.join(folder, "a.bin"), b"x" * 1024)
        write_file(os.path.join(folder, "sub", "b.bin"), b"y" * 2048)
        os.makedirs(os.path.join(folder, "empty"))
        result = self.scanner.folder_size(folder)
        self.assertEqual(result.files, 2)
        self.assertEqual(result.bytes, 3072)
        self.assertIn("KB", human_size(result.bytes))

    def test_full_migration_and_disconnect(self):
        source = os.path.join(self.dir, "src", "WeChat Files")
        write_file(os.path.join(source, "msg", "a.dat"), os.urandom(4096))
        write_file(os.path.join(source, "config.ini"), b"[x]\ny=1\n")
        os.makedirs(os.path.join(source, "empty sub"))
        size = self.scanner.folder_size(source)
        target_root = os.path.join(self.dir, "backup")
        items = self.service.preview_targets([source], target_root)
        self.assertEqual(len(items), 1)
        plan = MigrationPlan(items=items, target_root=target_root, verify_after=True)
        report = self.service.preflight(plan)
        self.assertTrue(report.ok, "\n".join(report.issues))
        results = self.service.run_batch(plan)
        self.assertEqual(len(results), 1)
        self.assertTrue(results[0].ok, results[0].message)
        self.assertTrue(is_junction(source))
        target = items[0].target
        self.assertEqual(junction_state(source, target), "ok")
        with open(os.path.join(source, "config.ini"), "rb") as fh:
            self.assertIn(b"y=1", fh.read())
        record = self.records.find(source)
        self.assertIsNotNone(record)
        self.assertEqual(record.status, "active")
        entries = self.logs.all()
        actions = [e.action for e in entries]
        self.assertIn("migrate", actions)
        self.assertIn("create_junction", actions)
        migrate = [e for e in entries if e.action == "migrate"][0]
        self.assertEqual(migrate.result, "success")
        self.assertEqual(migrate.size_bytes, size.bytes)

        remove_junction(source)
        self.assertFalse(os.path.lexists(source))
        self.assertTrue(os.path.isfile(os.path.join(target, "config.ini")))
        self.records.mark_removed(source)
        self.assertEqual(self.records.active_records(), [])
        remove_entry = self.logs.append(
            __import__("core.log_service", fromlist=["LogEntry"]).LogEntry.new(
                "remove_junction", "success", link_path=source, target_path=target
            )
        )
        self.assertTrue(remove_entry.id)
        remove_junction_logged = [e for e in self.logs.all() if e.action == "remove_junction"]
        self.assertEqual(len(remove_junction_logged), 1)

    def test_restore_after_migration(self):
        source = os.path.join(self.dir, "src", "EditorData")
        write_file(os.path.join(source, "cache", "a.bin"), os.urandom(6000))
        write_file(os.path.join(source, "settings.json"), b'{"theme":"light"}')
        os.makedirs(os.path.join(source, "empty"))
        target_root = os.path.join(self.dir, "backup")
        items = self.service.preview_targets([source], target_root)
        plan = MigrationPlan(items=items, target_root=target_root, verify_after=True)
        result = self.service.run_batch(plan)[0]
        self.assertTrue(result.ok, result.message)
        target = items[0].target
        self.assertTrue(is_junction(source))

        progress = []
        restored = self.service.restore_to_source(source, target, progress.append)
        self.assertFalse(is_junction(source))
        self.assertTrue(os.path.isdir(source))
        self.assertTrue(os.path.isfile(os.path.join(source, "settings.json")))
        self.assertTrue(os.path.isfile(os.path.join(source, "cache", "a.bin")))
        self.assertTrue(os.path.isdir(os.path.join(source, "empty")))
        self.assertEqual(restored.files, 2)
        self.assertGreaterEqual(restored.bytes, 6000)
        self.assertTrue(restored.target_deleted)
        self.assertFalse(restored.warning)
        self.assertFalse(os.path.lexists(target))
        self.assertTrue(progress)
        self.assertTrue(any(p.phase == "done" for p in progress))

    def test_restore_cancelled_before_changes(self):
        source = os.path.join(self.dir, "src", "AppDataFolder")
        write_file(os.path.join(source, "a.bin"), os.urandom(4096))
        target_root = os.path.join(self.dir, "backup")
        items = self.service.preview_targets([source], target_root)
        plan = MigrationPlan(items=items, target_root=target_root, verify_after=True)
        self.assertTrue(self.service.run_batch(plan)[0].ok)
        target = items[0].target
        cancel = threading.Event()
        cancel.set()
        with self.assertRaises(CancelledError):
            self.service.restore_to_source(source, target, cancel=cancel)
        self.assertTrue(is_junction(source))
        self.assertTrue(os.path.isfile(os.path.join(target, "a.bin")))
        leftovers = [
            name
            for name in os.listdir(os.path.dirname(source))
            if ".db_restore-" in name
        ]
        self.assertEqual(leftovers, [])

    def test_resume_from_copied_tmp(self):
        source = os.path.join(self.dir, "src", "GameFolder")
        write_file(os.path.join(source, "data.bin"), os.urandom(8192))
        target_root = os.path.join(self.dir, "backup")
        items = self.service.preview_targets([source], target_root)
        target = items[0].target
        tmp = target + ".jm_tmp"
        shutil.copytree(source, tmp)
        size = self.scanner.folder_size(source)
        task = {
            "id": "resume-test-task",
            "log_id": None,
            "source": source,
            "target": target,
            "tmp": tmp,
            "size_bytes": size.bytes,
            "files_total": size.files,
            "phase": "copied",
            "verify_after": True,
            "created_at": "2026-01-01T00:00:00",
        }
        with open(os.path.join(str(tasks_dir()), task["id"] + ".json"), "w", encoding="utf-8") as fh:
            json.dump(task, fh)
        result = self.service.resume_task(task["id"])
        self.assertTrue(result.ok, result.message)
        self.assertTrue(is_junction(source))
        self.assertTrue(os.path.isfile(os.path.join(target, "data.bin")))
        self.assertFalse(os.path.isdir(tmp))
        self.assertFalse(os.path.exists(os.path.join(str(tasks_dir()), task["id"] + ".json")))
        self.assertTrue(any(e.action == "resume" and e.result == "success" for e in self.logs.all()))

    def test_pending_correction(self):
        pending = self.logs.append(
            __import__("core.log_service", fromlist=["LogEntry"]).LogEntry.new(
                "migrate", "pending", link_path=os.path.join(self.dir, "nope"), target_path=os.path.join(self.dir, "nope2")
            )
        )
        count = self.service.correct_pending_logs()
        self.assertGreaterEqual(count, 1)
        entry = [e for e in self.logs.all() if e.id == pending.id][0]
        self.assertEqual(entry.result, "failed")
        self.assertIn("自动核对", entry.error_message)

    def test_discard_task(self):
        task_id = "discard-test"
        task = {
            "id": task_id,
            "log_id": None,
            "source": os.path.join(self.dir, "a"),
            "target": os.path.join(self.dir, "b"),
            "tmp": os.path.join(self.dir, "b.jm_tmp"),
            "size_bytes": 0,
            "files_total": 0,
            "phase": "copying",
            "created_at": "2026-01-01T00:00:00",
        }
        os.makedirs(os.path.join(str(tasks_dir())), exist_ok=True)
        with open(os.path.join(str(tasks_dir()), task_id + ".json"), "w", encoding="utf-8") as fh:
            json.dump(task, fh)
        self.service.discard_task(task_id)
        self.assertFalse(os.path.exists(os.path.join(str(tasks_dir()), task_id + ".json")))


if __name__ == "__main__":
    unittest.main(verbosity=2)