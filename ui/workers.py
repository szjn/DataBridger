from __future__ import annotations

import threading

from PySide6.QtCore import QThread, Signal

from core.errors import CancelledError, ToolError, humanize
from core.junction_service import iter_junctions, junction_state
from core.safe_guard import scan_blocked_reason, scan_root_blocked_reason


class SizeScanWorker(QThread):
    one = Signal(int, str, object)
    done = Signal(int)

    def __init__(self, scanner, paths: list[str], generation: int, parent=None):
        super().__init__(parent)
        self.scanner = scanner
        self.paths = list(paths)
        self.generation = generation
        self.cancel_event = threading.Event()

    def cancel(self):
        self.cancel_event.set()

    def run(self):
        for path in self.paths:
            if self.cancel_event.is_set():
                break
            result = None
            try:
                result = self.scanner.folder_size(path, self.cancel_event)
            except CancelledError:
                break
            except OSError:
                result = None
            if self.cancel_event.is_set():
                break
            self.one.emit(self.generation, path, result)
            # 主动让出 GIL，给界面线程留出处理事件的时间，避免大目录下持续卡顿
            self.cancel_event.wait(0.002)
        self.done.emit(self.generation)


class ValidateWorker(QThread):
    done = Signal(object)

    def __init__(self, pairs: list[tuple[str, str]], parent=None):
        super().__init__(parent)
        self.pairs = list(pairs)

    def run(self):
        states = []
        for link, target in self.pairs:
            try:
                states.append((link, junction_state(link, target)))
            except OSError:
                states.append((link, "missing"))
        self.done.emit(states)


class TargetSizeWorker(QThread):
    done = Signal(str, object)

    def __init__(self, scanner, path: str, parent=None):
        super().__init__(parent)
        self.scanner = scanner
        self.path = path

    def run(self):
        result = None
        try:
            result = self.scanner.folder_size(self.path)
        except OSError:
            result = None
        self.done.emit(self.path, result)


class JunctionSizesWorker(QThread):
    """批量计算联结真实路径的大小，供联结列表自动展示。"""

    one = Signal(str, object)
    finished_all = Signal()

    def __init__(self, scanner, paths: list[str], parent=None):
        super().__init__(parent)
        self.scanner = scanner
        self.paths = list(paths)
        self.cancel_event = threading.Event()

    def cancel(self):
        self.cancel_event.set()

    def run(self):
        for path in self.paths:
            if self.cancel_event.is_set():
                break
            result = None
            try:
                result = self.scanner.folder_size(path, self.cancel_event)
            except CancelledError:
                break
            except OSError:
                result = None
            if self.cancel_event.is_set():
                break
            self.one.emit(path, result)
        self.finished_all.emit()


class ScanJunctionsWorker(QThread):
    progress = Signal(str)
    done = Signal(object)

    def __init__(self, roots: list[str], depth: int | None = None, cancel_event=None, parent=None):
        super().__init__(parent)
        self.roots = list(roots)
        self.depth = depth
        self.cancel_event = cancel_event or threading.Event()
        self._found: list[tuple[str, str | None]] = []

    def cancel(self):
        self.cancel_event.set()

    def _on_progress(self, scanned: int, current: str) -> None:
        self.progress.emit(f"已扫描 {scanned} 个文件夹，发现 {len(self._found)} 个联结：{current}")

    def run(self):
        seen: set[str] = set()
        for root in self.roots:
            if self.cancel_event.is_set():
                break
            if scan_root_blocked_reason(root):
                self.progress.emit(f"已跳过系统目录：{root}")
                continue
            self.progress.emit(f"正在扫描：{root}")
            try:
                for path, target in iter_junctions(
                    root,
                    self.depth,
                    self.cancel_event,
                    skip=scan_blocked_reason,
                    progress=self._on_progress,
                ):
                    key = path.lower()
                    if key in seen:
                        continue
                    seen.add(key)
                    self._found.append((path, target))
            except OSError:
                continue
        self.done.emit(self._found)


class PreflightWorker(QThread):
    done = Signal(object)
    failed = Signal(str)

    def __init__(self, service, plan, parent=None):
        super().__init__(parent)
        self.service = service
        self.plan = plan
        self.cancel_event = threading.Event()

    def cancel(self):
        self.cancel_event.set()

    def run(self):
        try:
            report = self.service.preflight(self.plan, self.cancel_event)
        except CancelledError:
            self.failed.emit("检查已取消")
            return
        except Exception as exc:  # noqa: BLE001
            self.failed.emit(str(exc))
            return
        self.done.emit(report)


class MigrationWorker(QThread):
    progress = Signal(object)
    item_done = Signal(object)
    done = Signal(object)
    fatal = Signal(str)

    def __init__(self, service, plan, parent=None):
        super().__init__(parent)
        self.service = service
        self.plan = plan
        self.cancel_event = threading.Event()

    def cancel(self):
        self.cancel_event.set()

    def run(self):
        try:
            results = self.service.run_batch(
                self.plan,
                progress_cb=self.progress.emit,
                item_result_cb=self.item_done.emit,
                cancel=self.cancel_event,
            )
        except Exception as exc:  # noqa: BLE001
            self.fatal.emit(str(exc))
            return
        self.done.emit(results)


class ResumeAllWorker(QThread):
    progress = Signal(object)
    task_done = Signal(object)
    done = Signal(object)

    def __init__(self, service, tasks: list[dict], parent=None):
        super().__init__(parent)
        self.service = service
        self.tasks = list(tasks)
        self.cancel_event = threading.Event()

    def cancel(self):
        self.cancel_event.set()

    def run(self):
        from core.migration_service import ItemResult

        results = []
        for task in self.tasks:
            if self.cancel_event.is_set():
                break
            try:
                result = self.service.resume_task(task["id"], self.progress.emit, self.cancel_event)
            except Exception as exc:  # noqa: BLE001
                result = ItemResult(
                    source=task.get("source", ""),
                    target=task.get("target", ""),
                    ok=False,
                    message=str(exc),
                    phase=task.get("phase", ""),
                    resumable=True,
                    task_id=task.get("id", ""),
                )
            results.append(result)
            self.task_done.emit(result)
        self.done.emit(results)


class DeleteTargetWorker(QThread):
    ok = Signal()
    failed = Signal(str)

    def __init__(self, service, path: str, parent=None):
        super().__init__(parent)
        self.service = service
        self.path = path
        self.failed_message = ""

    def run(self):
        try:
            self.service.delete_target_data(self.path)
        except Exception as exc:  # noqa: BLE001
            self.failed_message = str(exc)
            self.failed.emit(str(exc))
            return
        self.ok.emit()


class RestoreWorker(QThread):
    progress = Signal(object)
    done = Signal(object)
    failed = Signal(object)
    cancelled = Signal()

    def __init__(self, service, link_path: str, target_path: str, parent=None):
        super().__init__(parent)
        self.service = service
        self.link_path = link_path
        self.target_path = target_path
        self.cancel_event = threading.Event()
        self.result = None

    def cancel(self):
        self.cancel_event.set()

    def run(self):
        try:
            result = self.service.restore_to_source(
                self.link_path,
                self.target_path,
                self.progress.emit,
                self.cancel_event,
            )
        except CancelledError:
            self.cancelled.emit()
            return
        except ToolError as exc:
            self.failed.emit(exc.info)
            return
        except Exception as exc:  # noqa: BLE001
            self.failed.emit(humanize(exc))
            return
        self.result = result
        self.done.emit(result)