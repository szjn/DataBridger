from __future__ import annotations

import json
import os
import shutil
import stat
import tempfile
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from typing import Callable

from . import safe_guard
from .errors import CancelledError, ErrorInfo, ToolError, humanize
from .folder_scanner import FolderScanner, human_size
from .junction_service import (
    create_junction,
    is_inside,
    is_junction,
    iter_junctions,
    junction_state,
    remove_junction,
)
from .log_service import LogEntry, LogService
from .paths import tasks_dir
from .records_store import RecordsStore
from .winutil import ProcessUse, ext_path, free_space, is_ntfs

ProgressCb = Callable[["MigrationProgress"], None]


@dataclass
class MigrationItem:
    source: str
    target: str
    size_bytes: int = 0
    files: int = 0
    target_note: str = ""
    problem: str = ""


@dataclass
class MigrationPlan:
    items: list[MigrationItem]
    target_root: str = ""
    verify_after: bool = True
    open_target_after: bool = False
    preflight_at: float = 0.0


@dataclass
class PreflightReport:
    ok: bool
    items: list[MigrationItem] = field(default_factory=list)
    issues: list[str] = field(default_factory=list)
    notices: list[str] = field(default_factory=list)
    processes: list[ProcessUse] = field(default_factory=list)
    free_by_drive: dict[str, int] = field(default_factory=dict)


@dataclass
class MigrationProgress:
    phase: str = ""
    message: str = ""
    item_index: int = 0
    item_total: int = 1
    item_name: str = ""
    bytes_done: int = 0
    bytes_total: int = 0
    overall_done: int = 0
    overall_total: int = 0
    files_done: int = 0
    files_total: int = 0
    speed_bps: float = 0.0
    eta_sec: float | None = None


@dataclass
class ItemResult:
    source: str
    target: str
    ok: bool
    message: str = ""
    error_raw: str | None = None
    error_code: int | None = None
    size_bytes: int = 0
    files: int = 0
    duration_sec: float = 0.0
    phase: str = ""
    resumable: bool = False
    cancelled: bool = False
    task_id: str = ""


@dataclass
class RestoreProgress:
    phase: str
    message: str
    bytes_done: int = 0
    bytes_total: int = 0
    files_done: int = 0
    files_total: int = 0
    cancelable: bool = True


@dataclass
class RestoreResult:
    bytes: int
    files: int
    target_deleted: bool
    warning: str = ""


PHASE_LABELS = {
    "preparing": "准备中",
    "copying": "正在复制文件",
    "copied": "复制完成",
    "verified": "正在校验文件",
    "target_ready": "准备清理原文件夹",
    "deleting_source": "正在删除原文件夹",
    "source_deleted": "原文件夹已清理",
    "junction_created": "正在创建目录联结",
    "done": "完成",
}


def _now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _task_path(task_id: str) -> str:
    return str(tasks_dir() / f"{task_id}.json")


def _write_task(task: dict) -> None:
    path = _task_path(task["id"])
    tmp = path + ".tmp"
    task["updated_at"] = _now_iso()
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(task, fh, ensure_ascii=False, indent=2)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


def _read_task(task_id: str) -> dict | None:
    try:
        with open(_task_path(task_id), "r", encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, json.JSONDecodeError):
        return None


def _remove_task(task_id: str) -> None:
    try:
        os.unlink(_task_path(task_id))
    except OSError:
        pass


def _is_empty_dir(path: str) -> bool:
    try:
        with os.scandir(path) as it:
            return next(it, None) is None
    except OSError:
        return False


class MigrationService:
    def __init__(self, logs: LogService, records: RecordsStore, scanner: FolderScanner):
        self.logs = logs
        self.records = records
        self.scanner = scanner
        os.makedirs(tasks_dir(), exist_ok=True)

    # ---------- 目标路径规划 ----------
    @staticmethod
    def _target_for(root: str, name: str, used: set[str]) -> tuple[str, str]:
        candidate = os.path.join(root, name)
        note = ""
        if os.path.lexists(candidate):
            if os.path.isdir(candidate) and not is_junction(candidate) and _is_empty_dir(candidate):
                note = "使用已存在的空文件夹"
            else:
                n = 2
                base = candidate
                while os.path.lexists(f"{base} ({n})") or os.path.normcase(f"{base} ({n})") in used:
                    n += 1
                candidate = f"{base} ({n})"
                note = "同名文件夹已存在，自动改名"
        norm = os.path.normcase(candidate)
        used.add(norm)
        return candidate, note

    def preview_targets(self, sources: list[str], target_root: str) -> list[MigrationItem]:
        used: set[str] = set()
        items: list[MigrationItem] = []
        root = os.path.abspath(target_root)
        for source in sources:
            source = os.path.abspath(source)
            name = os.path.basename(os.path.normpath(source)) or "迁移文件夹"
            target, note = self._target_for(root, name, used)
            items.append(MigrationItem(source=source, target=target, target_note=note))
        return items

    # ---------- 迁移前检查 ----------
    def preflight(self, plan: MigrationPlan, cancel=None) -> PreflightReport:
        plan.preflight_at = time.time()
        report = PreflightReport(ok=True, items=plan.items)
        root = os.path.abspath(plan.target_root or os.path.dirname(plan.items[0].target if plan.items else ""))
        if plan.items:
            try:
                os.makedirs(root, exist_ok=True)
                probe = os.path.join(root, f".db_write_test_{uuid.uuid4().hex[:6]}")
                with open(probe, "w", encoding="utf-8") as fh:
                    fh.write("ok")
                os.unlink(probe)
            except OSError as exc:
                report.issues.append(f"目标文件夹不可写：{root}（{humanize(exc).message}）")
                report.ok = False

        sources_norm = {os.path.normcase(os.path.abspath(i.source)): i.source for i in plan.items}
        all_sources = list(sources_norm.values())
        for item in plan.items:
            if cancel is not None and cancel.is_set():
                raise CancelledError()
            source = os.path.abspath(item.source)
            target = os.path.abspath(item.target)

            notice = browser_cache_notice(source)
            if notice:
                report.notices.append(f"{os.path.basename(source)}：{notice}")

            # 源位于其他联结的真实数据内部（如沿联结路径迁移到真身所在盘）
            for record in self.records.active_records():
                tgt = record.target_path
                if not tgt or safe_guard.is_drive_root(tgt):
                    continue
                # 系统兼容联结（如 C:\Documents and Settings → C:\Users）不作为嵌套依据：
                # 其本身属于受保护系统路径，且“真实数据”覆盖整个用户目录，会造成全量误报
                if safe_guard.blocked_reason(record.link_path) or safe_guard.scan_blocked_reason(
                    record.link_path
                ):
                    continue
                if is_inside(source, tgt):
                    report.issues.append(
                        f"{os.path.basename(source)}：位于联结“{record.link_path}”的真实数据内部（{tgt}），"
                        "迁移会形成嵌套联结、还原父目录时会被卡住。请先还原该联结，或直接迁移联结本身"
                    )
                    report.ok = False
                    break

            # 源目录内部包含联结/链接：复制阶段无法安全处理，提前拦截
            try:
                inner_link = next(
                    iter_junctions(source, skip=safe_guard.scan_blocked_reason), None
                )
            except OSError:
                inner_link = None
            if inner_link:
                report.issues.append(
                    f"{os.path.basename(source)}：文件夹内包含目录联结（{inner_link[0]}），无法安全迁移。"
                    "请先断开内部联结，或迁移不含联结的子目录"
                )
                report.ok = False

            chk = safe_guard.check_source(source)
            if not chk.ok:
                report.issues.append(f"{os.path.basename(source)}：{chk.reason}")
                report.ok = False
                continue
            if cancel is not None and cancel.is_set():
                raise CancelledError()
            chk = safe_guard.check_target(source, target)
            if not chk.ok:
                report.issues.append(f"{os.path.basename(source)} → 目标：{chk.reason}")
                report.ok = False
            blocked_target = safe_guard.blocked_reason(target)
            if blocked_target:
                report.issues.append(f"{os.path.basename(source)} → 目标位于受保护目录：{blocked_target}")
                report.ok = False

            # 批内嵌套检查
            for other in all_sources:
                if os.path.normcase(other) == os.path.normcase(source):
                    continue
                try:
                    if is_inside(source, other) or is_inside(other, source):
                        report.issues.append(
                            f"所选文件夹存在包含关系（{os.path.basename(other)} 与 {os.path.basename(source)}），请分开迁移。"
                        )
                        report.ok = False
                        break
                    if os.path.normcase(os.path.abspath(target)) == os.path.normcase(other) or is_inside(target, other):
                        report.issues.append(f"{os.path.basename(source)} 的目标位置与另一个迁移源重叠，请更换目标。")
                        report.ok = False
                        break
                except (OSError, ValueError):
                    continue

            if item.size_bytes <= 0:
                try:
                    size_res = self.scanner.folder_size(source, cancel)
                    item.size_bytes = size_res.bytes
                    item.files = size_res.files
                except CancelledError:
                    raise
                except OSError as exc:
                    report.issues.append(f"{os.path.basename(source)}：无法计算大小（{humanize(exc).message}）")
                    report.ok = False
            if item.size_bytes == 0 and item.files == 0:
                report.issues.append(f"{os.path.basename(source)}：文件夹是空的，无需迁移。")
                report.ok = False

            if cancel is not None and cancel.is_set():
                raise CancelledError()
            procs = safe_guard.find_processes_using(source)
            if procs:
                report.processes.extend(procs)
                names = "、".join(sorted({f"{p.name}(PID {p.pid})" if p.pid else p.name for p in procs}))
                report.issues.append(f"{os.path.basename(source)}：正被程序占用，请先关闭 {names}")
                report.ok = False

        # 目标磁盘空间（按盘汇总）
        need_by_drive: dict[str, int] = {}
        for item in plan.items:
            drive = os.path.splitdrive(os.path.abspath(item.target))[0].upper()
            if not drive:
                continue
            need_by_drive[drive] = need_by_drive.get(drive, 0) + int(item.size_bytes * 1.1) + 1024
            if not is_ntfs(drive + "\\"):
                report.issues.append(f"目标磁盘 {drive} 不是 NTFS，无法创建目录联结。")
                report.ok = False
        for drive, need in need_by_drive.items():
            free = free_space(drive + "\\")
            report.free_by_drive[drive] = free
            if free and need > free:
                report.issues.append(
                    f"目标磁盘 {drive} 剩余空间不足：需要约 {need / 1024**3:.1f} GB，当前仅剩 {free / 1024**3:.1f} GB。"
                )
                report.ok = False
        return report

    # ---------- 批量迁移 ----------
    def run_batch(
        self,
        plan: MigrationPlan,
        progress_cb: ProgressCb | None = None,
        item_result_cb: Callable[[ItemResult], None] | None = None,
        cancel=None,
    ) -> list[ItemResult]:
        results: list[ItemResult] = []
        total_items = len(plan.items)
        overall_total = sum(max(0, item.size_bytes) for item in plan.items)
        overall_base = 0
        for index, item in enumerate(plan.items, start=1):
            if cancel is not None and cancel.is_set():
                break
            result = self._run_new_item(
                plan, item, index, total_items, overall_base, overall_total, progress_cb, cancel
            )
            results.append(result)
            if item_result_cb:
                item_result_cb(result)
            overall_base += max(0, item.size_bytes)
        return results

    def _run_new_item(
        self,
        plan: MigrationPlan,
        item: MigrationItem,
        index: int,
        total: int,
        overall_base: int,
        overall_total: int,
        progress_cb: ProgressCb | None,
        cancel,
    ) -> ItemResult:
        start = time.perf_counter()
        source = os.path.abspath(item.source)
        target = os.path.abspath(item.target)
        task_id = uuid.uuid4().hex
        task = {
            "id": task_id,
            "log_id": None,
            "source": source,
            "target": target,
            "tmp": target + ".jm_tmp",
            "size_bytes": int(item.size_bytes),
            "files_total": int(item.files),
            "phase": "preparing",
            "verify_after": bool(plan.verify_after),
            "created_at": _now_iso(),
            "fresh": True,
        }

        if cancel is not None and cancel.is_set():
            return ItemResult(source, target, False, "迁移已取消", cancelled=True, task_id=task_id)

        # 执行前再次落实安全校验（防止预览后状态变化）
        chk = safe_guard.check_source(source)
        if not chk.ok:
            info = ErrorInfo(chk.reason, raw=source)
            return self._fail_without_task("migrate", source, target, info, start, item)
        chk = safe_guard.check_target(source, target)
        if not chk.ok:
            info = ErrorInfo(chk.reason, raw=f"{source} → {target}")
            return self._fail_without_task("migrate", source, target, info, start, item)

        if not is_ntfs(os.path.splitdrive(target)[0] + "\\"):
            info = ErrorInfo("目标磁盘不是 NTFS，无法创建目录联结。", raw=target)
            return self._fail_without_task("migrate", source, target, info, start, item)
        free = free_space(os.path.splitdrive(target)[0] + "\\")
        if free and free < item.size_bytes * 1.1:
            info = ErrorInfo(
                f"目标磁盘剩余空间不足：需要约 {item.size_bytes * 1.1 / 1024**3:.1f} GB，当前仅剩 {free / 1024**3:.1f} GB。"
            )
            return self._fail_without_task("migrate", source, target, info, start, item)

        # 预检已在几分钟内做过占用检测时不再重复全量扫描（句柄枚举开销很大）；
        # 复制/删除阶段遇到占用仍会安全失败并保留任务。
        fresh_preflight = bool(plan.preflight_at) and time.time() - plan.preflight_at < 300
        procs = [] if fresh_preflight else safe_guard.find_processes_using(source)
        if procs:
            names = "、".join(sorted({f"{p.name}(PID {p.pid})" if p.pid else p.name for p in procs}))
            info = ErrorInfo(f"文件夹正被程序占用，请先关闭 {names} 后重试。", raw=", ".join(p.path for p in procs))
            return self._fail_without_task("migrate", source, target, info, start, item)

        log = self.logs.append(
            LogEntry.new(
                "migrate",
                "pending",
                link_path=source,
                target_path=target,
                size_bytes=item.size_bytes,
                files=item.files,
            )
        )
        task["log_id"] = log.id
        _write_task(task)

        try:
            result = self._execute_task(
                task,
                progress_cb,
                cancel,
                index,
                total,
                overall_base,
                overall_total,
            )
        except Exception as exc:  # 兜底，不让任务文件保持半截未知状态
            info = humanize(exc, context="迁移失败")
            self.logs.update(
                log.id,
                result="failed",
                duration_sec=time.perf_counter() - start,
                error_code=info.code,
                error_raw=info.raw,
                error_message=info.message,
            )
            result = ItemResult(
                source,
                target,
                False,
                info.message,
                info.raw,
                info.code,
                item.size_bytes,
                item.files,
                time.perf_counter() - start,
                task.get("phase", "failed"),
                resumable=True,
                task_id=task_id,
            )
        return result

    def _fail_without_task(
        self,
        action: str,
        source: str,
        target: str,
        info: ErrorInfo,
        start: float,
        item: MigrationItem,
    ) -> ItemResult:
        self.logs.append(
            LogEntry.new(
                action,
                "failed",
                link_path=source,
                target_path=target,
                size_bytes=item.size_bytes,
                duration_sec=time.perf_counter() - start,
                files=item.files,
                error_code=info.code,
                error_raw=info.raw,
                error_message=info.message,
            )
        )
        return ItemResult(
            source=source,
            target=target,
            ok=False,
            message=info.message,
            error_raw=info.raw,
            error_code=info.code,
            size_bytes=item.size_bytes,
            files=item.files,
            duration_sec=time.perf_counter() - start,
            phase="failed",
        )

    # ---------- 单个任务执行（可断点续跑） ----------
    def _execute_task(
        self,
        task: dict,
        progress_cb: ProgressCb | None,
        cancel,
        index: int,
        total: int,
        overall_base: int,
        overall_total: int,
    ) -> ItemResult:
        source = task["source"]
        target = task["target"]
        tmp = task["tmp"]
        start = time.perf_counter()
        is_resume = bool(task.get("is_resume"))
        item_name = os.path.basename(source.rstrip("\\"))
        bytes_total = int(task.get("size_bytes") or 0)
        files_total = int(task.get("files_total") or 0)
        copied_this_run = 0

        def emit(phase: str, message: str = "", bytes_done: int | None = None, files_done: int | None = None, force: bool = False):
            if not progress_cb:
                return
            now = time.perf_counter()
            if not force and now - emit.last < 0.1:
                return
            emit.last = now
            done = max(0, bytes_done if bytes_done is not None else 0)
            speed = (copied_this_run / (now - start)) if now > start and copied_this_run else 0.0
            remaining = max(0, overview_remaining(done, overall_base, overall_total))
            eta = (remaining / speed) if speed > 0 else None
            progress_cb(
                MigrationProgress(
                    phase=phase,
                    message=message or PHASE_LABELS.get(phase, phase),
                    item_index=index,
                    item_total=total,
                    item_name=item_name,
                    bytes_done=done,
                    bytes_total=bytes_total,
                    overall_done=min(overall_total, overall_base + done),
                    overall_total=overall_total,
                    files_done=files_done or 0,
                    files_total=files_total,
                    speed_bps=speed,
                    eta_sec=eta,
                )
            )

        emit.last = 0.0

        def set_phase(phase: str) -> None:
            task["phase"] = phase
            _write_task(task)
            emit(phase, force=True)

        try:
            phase = task.get("phase", "copying")
            if is_resume:
                phase = task.get("phase") or "copying"
            emit(phase, force=True)

            if phase == "preparing":
                set_phase("copying")
                phase = "copying"

            if phase in ("copying",):
                if is_resume and os.path.isdir(target) and not os.path.isdir(tmp):
                    # 断点发生在“临时目录已改名”之后
                    task["phase"] = "target_ready"
                    _write_task(task)
                    emit("target_ready", force=True)
                    phase = "target_ready"
                else:
                    if not os.path.isdir(tmp):
                        os.makedirs(ext_path(tmp), exist_ok=True)
                    copied_this_run = 0

                    def on_bytes(done: int, files: int) -> None:
                        nonlocal copied_this_run
                        copied_this_run = done
                        emit("copying", f"正在复制：{item_name}", done, files)

                    self._copy_tree(source, tmp, cancel, on_bytes)
                    task["phase"] = "copied"
                    _write_task(task)
                    emit("copied", force=True)
                    phase = "copied"

            if phase == "copied":
                emit("verified", "正在校验复制的文件…", bytes_total, files_total, force=True)
                ok, summary, files, size = self._verify_tree(source, tmp, cancel)
                if not ok:
                    task["phase"] = "copying"
                    _write_task(task)
                    raise ToolError(ErrorInfo("复制的文件与原文件夹不一致，已暂停。请关闭占用程序后重试。", raw=summary))
                task["files_total"] = files
                task["size_bytes"] = size
                files_total = files
                bytes_total = size
                task["phase"] = "verified"
                _write_task(task)
                emit("verified", "校验通过", bytes_total, files_total, force=True)
                phase = "verified"

            if phase == "verified":
                if os.path.isdir(target) and os.path.isdir(tmp):
                    if _is_empty_dir(target):
                        try:
                            os.rmdir(ext_path(target))
                        except OSError as exc:
                            raise ToolError(humanize(exc, context="无法使用目标位置")) from exc
                    else:
                        raise ToolError(ErrorInfo("目标位置同时存在正式文件夹和临时文件夹，请检查目标磁盘。", raw=target))
                if os.path.isdir(tmp):
                    if os.path.lexists(target):
                        if os.path.isdir(target) and _is_empty_dir(target):
                            try:
                                os.rmdir(ext_path(target))
                            except OSError as exc:
                                raise ToolError(humanize(exc, context="无法使用目标位置")) from exc
                        else:
                            raise ToolError(ErrorInfo("目标位置已存在同名文件或非空文件夹。", raw=target))
                    try:
                        os.rename(ext_path(tmp), ext_path(target))
                    except OSError as exc:
                        raise ToolError(humanize(exc, context="无法把临时数据改名为目标文件夹")) from exc
                if not os.path.isdir(target):
                    raise ToolError(ErrorInfo("临时复制的数据不见了，可能被其他程序删除，请重试。", raw=tmp))
                task["phase"] = "target_ready"
                _write_task(task)
                emit("target_ready", "数据已就位，准备清理原文件夹", bytes_total, files_total, force=True)
                phase = "target_ready"

            if phase == "target_ready":
                set_phase("deleting_source")
                emit("deleting_source", "正在删除原文件夹（此时不要关闭程序）", bytes_total, files_total, force=True)
                errors = self._delete_tree(source)
                if errors:
                    detail = "\n".join(errors[:20])
                    raise ToolError(
                        ErrorInfo(
                            f"有 {len(errors)} 个文件/文件夹未能删除（可能被程序占用）。请关闭占用程序后点击“恢复任务”继续。",
                            raw=detail,
                        )
                    )
                if os.path.lexists(source):
                    raise ToolError(ErrorInfo("原文件夹仍然存在，未能完全删除。", raw=source))
                task["phase"] = "source_deleted"
                _write_task(task)
                emit("source_deleted", force=True)
                phase = "source_deleted"

            if phase == "deleting_source":
                errors = self._delete_tree(source)
                if errors:
                    detail = "\n".join(errors[:20])
                    raise ToolError(
                        ErrorInfo(
                            f"有 {len(errors)} 个文件/文件夹未能删除（可能被程序占用）。请关闭占用程序后重试。",
                            raw=detail,
                        )
                    )
                task["phase"] = "source_deleted"
                _write_task(task)
                emit("source_deleted", force=True)
                phase = "source_deleted"

            if phase == "source_deleted":
                set_phase("junction_created")
                emit("junction_created", "正在创建目录联结（传送门）…", bytes_total, files_total, force=True)
                create_junction(source, target)
                task["phase"] = "junction_created"
                _write_task(task)
                phase = "junction_created"

            if phase == "junction_created":
                duration = time.perf_counter() - start
                self.records.upsert(
                    link_path=source,
                    target_path=target,
                    size_bytes=int(task.get("size_bytes") or 0),
                    source="app",
                    created_at=task.get("created_at"),
                )
                log_id = task.get("log_id")
                if log_id:
                    self.logs.update(
                        log_id,
                        result="success",
                        duration_sec=duration,
                        files=int(task.get("files_total") or 0),
                        size_bytes=int(task.get("size_bytes") or 0),
                        error_message=None,
                        error_raw=None,
                        error_code=None,
                    )
                self.logs.append(
                    LogEntry.new(
                        "create_junction",
                        "success",
                        link_path=source,
                        target_path=target,
                        size_bytes=int(task.get("size_bytes") or 0),
                        duration_sec=duration,
                        files=int(task.get("files_total") or 0),
                    )
                )
                if task.get("verify_after"):
                    self.logs.append(
                        LogEntry.new(
                            "verify",
                            "success",
                            link_path=source,
                            target_path=target,
                            size_bytes=int(task.get("size_bytes") or 0),
                            duration_sec=duration,
                            error_message="迁移完成后自动校验通过",
                        )
                    )
                _remove_task(task["id"])
                emit("done", "迁移完成", bytes_total, files_total, force=True)
                return ItemResult(
                    source=source,
                    target=target,
                    ok=True,
                    message="迁移完成，原位置已变为目录联结（传送门）。",
                    size_bytes=int(task.get("size_bytes") or 0),
                    files=int(task.get("files_total") or 0),
                    duration_sec=duration,
                    phase="done",
                    task_id=task["id"],
                )

            raise ToolError(ErrorInfo(f"未知的迁移阶段：{phase}", raw=phase))
        except CancelledError:
            duration = time.perf_counter() - start
            message = "迁移已取消。已复制的数据保留在目标位置，可稍后通过“恢复任务”继续。"
            log_id = task.get("log_id")
            if log_id:
                self.logs.update(
                    log_id,
                    result="failed",
                    duration_sec=duration,
                    error_message=message,
                    error_raw="用户取消",
                )
            _write_task(task)
            return ItemResult(
                source=source,
                target=target,
                ok=False,
                message=message,
                duration_sec=duration,
                size_bytes=int(task.get("size_bytes") or 0),
                files=int(task.get("files_total") or 0),
                phase=task.get("phase", ""),
                resumable=True,
                cancelled=True,
                task_id=task["id"],
            )
        except ToolError as exc:
            info = exc.info
            return self._fail_task(task, info, start)
        except OSError as exc:
            info = humanize(exc, context="迁移失败")
            return self._fail_task(task, info, start)

    def _fail_task(self, task: dict, info: ErrorInfo, start: float) -> ItemResult:
        duration = time.perf_counter() - start
        log_id = task.get("log_id")
        if log_id:
            self.logs.update(
                log_id,
                result="failed",
                duration_sec=duration,
                error_code=info.code,
                error_raw=info.raw,
                error_message=info.message,
            )
        try:
            _write_task(task)
        except OSError:
            pass
        return ItemResult(
            source=task["source"],
            target=task["target"],
            ok=False,
            message=info.message,
            error_raw=info.raw,
            error_code=info.code,
            size_bytes=int(task.get("size_bytes") or 0),
            files=int(task.get("files_total") or 0),
            duration_sec=duration,
            phase=task.get("phase", ""),
            resumable=True,
            task_id=task["id"],
        )

    # ---------- 复制 / 校验 / 删除 ----------
    _COPY_CHUNK = 4 * 1024 * 1024

    def _copy_tree(self, source: str, dest: str, cancel, on_bytes) -> tuple[int, list[tuple[str, str]]]:
        os.makedirs(ext_path(dest), exist_ok=True)
        done_bytes = 0
        done_files = 0
        errors: list[tuple[str, str]] = []
        stack: list[tuple[str, str]] = [(source, dest)]
        last_emit = 0.0
        while stack:
            sdir, ddir = stack.pop()
            try:
                entries = list(os.scandir(sdir))
            except OSError as exc:
                errors.append((sdir, humanize(exc).message))
                continue
            for entry in entries:
                if cancel is not None and cancel.is_set():
                    raise CancelledError()
                try:
                    st = entry.stat(follow_symlinks=False)
                except OSError as exc:
                    errors.append((entry.path, humanize(exc).message))
                    continue
                attrs = getattr(st, "st_file_attributes", 0)
                if attrs & 0x400:  # 重解析点：禁止带入目标，避免复制出循环
                    errors.append((entry.path, "文件夹内包含目录联结或符号链接，无法安全迁移"))
                    continue
                target_path = os.path.join(ddir, entry.name)
                if attrs & 0x10:
                    try:
                        os.makedirs(ext_path(target_path), exist_ok=True)
                    except OSError as exc:
                        errors.append((entry.path, humanize(exc).message))
                        continue
                    stack.append((entry.path, target_path))
                else:
                    src_path = ext_path(entry.path)
                    dst_path = ext_path(target_path)
                    try:
                        if os.path.isfile(dst_path):
                            existing = os.stat(dst_path).st_size
                            if existing == st.st_size:
                                done_bytes += st.st_size
                                done_files += 1
                                now = time.perf_counter()
                                if now - last_emit > 0.1:
                                    last_emit = now
                                    on_bytes(done_bytes, done_files)
                                continue
                        # 分块复制：大文件复制过程中也持续上报进度，取消更及时
                        current = done_bytes
                        with open(src_path, "rb") as fin, open(dst_path, "wb") as fout:
                            while True:
                                if cancel is not None and cancel.is_set():
                                    raise CancelledError()
                                chunk = fin.read(self._COPY_CHUNK)
                                if not chunk:
                                    break
                                fout.write(chunk)
                                current += len(chunk)
                                now = time.perf_counter()
                                if now - last_emit > 0.1:
                                    last_emit = now
                                    on_bytes(current, done_files)
                        shutil.copystat(src_path, dst_path)
                    except OSError as exc:
                        errors.append((entry.path, humanize(exc).message))
                        continue
                    done_bytes += st.st_size
                    done_files += 1
                    now = time.perf_counter()
                    if now - last_emit > 0.1:
                        last_emit = now
                        on_bytes(done_bytes, done_files)
        on_bytes(done_bytes, done_files)
        if errors:
            detail = "\n".join(f"{p}：{m}" for p, m in errors[:20])
            if len(errors) > 20:
                detail += f"\n……共 {len(errors)} 项"
            has_link_errors = any(
                ("联结" in msg) or ("符号链接" in msg) or ("重解析" in msg) for _, msg in errors
            )
            if has_link_errors:
                raise ToolError(
                    ErrorInfo(
                        "文件夹内包含目录联结或符号链接，无法安全迁移。"
                        "请先断开内部联结，或迁移不含联结的子目录。",
                        raw=detail,
                    )
                )
            raise ToolError(
                ErrorInfo(
                    f"复制过程中有 {len(errors)} 个文件未能复制（可能被占用或无权限）。请关闭相关程序后重试。",
                    raw=detail,
                )
            )
        return done_bytes, errors

    def _verify_tree(self, source: str, dest: str, cancel) -> tuple[bool, str, int, int]:
        errors: list[str] = []
        files = 0
        total = 0
        stack: list[tuple[str, str]] = [(source, dest)]
        while stack:
            sdir, ddir = stack.pop()
            if cancel is not None and cancel.is_set():
                raise CancelledError()
            try:
                entries = list(os.scandir(sdir))
            except OSError as exc:
                errors.append(f"{sdir}：{humanize(exc).message}")
                continue
            for entry in entries:
                if cancel is not None and cancel.is_set():
                    raise CancelledError()
                try:
                    st = entry.stat(follow_symlinks=False)
                except OSError as exc:
                    errors.append(f"{entry.path}：{humanize(exc).message}")
                    continue
                attrs = getattr(st, "st_file_attributes", 0)
                if attrs & 0x400:
                    errors.append(f"{entry.path}：包含重解析点")
                    continue
                dpath = os.path.join(ddir, entry.name)
                if attrs & 0x10:
                    if not os.path.isdir(dpath):
                        errors.append(f"缺少文件夹：{entry.path}")
                    else:
                        stack.append((entry.path, dpath))
                else:
                    files += 1
                    total += st.st_size
                    try:
                        dst = os.stat(ext_path(dpath))
                    except OSError:
                        errors.append(f"缺少文件：{entry.path}")
                        continue
                    if dst.st_size != st.st_size:
                        errors.append(f"文件大小不一致：{entry.path}")
                if len(errors) > 50:
                    return False, "\n".join(errors[:50]) + "\n……", files, total
        return not errors, "\n".join(errors[:50]), files, total

    def _delete_tree(self, path: str) -> list[str]:
        errors: list[str] = []
        dirs: list[str] = []
        stack = [os.path.abspath(path)]
        while stack:
            current = stack.pop()
            if not os.path.lexists(current):
                continue
            dirs.append(current)
            try:
                with os.scandir(current) as it:
                    for entry in it:
                        try:
                            st = entry.stat(follow_symlinks=False)
                        except OSError:
                            st = None
                        attrs = getattr(st, "st_file_attributes", 0) if st is not None else 0
                        if st is not None and attrs & 0x400:
                            # 绝不跟随联结/符号链接，只删除链接本身
                            try:
                                os.rmdir(ext_path(entry.path))
                            except OSError:
                                try:
                                    os.unlink(ext_path(entry.path))
                                except OSError as exc:
                                    errors.append(f"{entry.path}：{humanize(exc).message}")
                        elif attrs & 0x10:
                            stack.append(entry.path)
                        else:
                            try:
                                os.unlink(ext_path(entry.path))
                            except OSError:
                                try:
                                    os.chmod(ext_path(entry.path), stat.S_IWRITE)
                                    os.unlink(ext_path(entry.path))
                                except OSError as exc:
                                    errors.append(f"{entry.path}：{humanize(exc).message}")
            except OSError as exc:
                errors.append(f"{current}：{humanize(exc).message}")
        for directory in reversed(dirs):
            try:
                os.rmdir(ext_path(directory))
            except OSError as exc:
                if os.path.lexists(directory):
                    errors.append(f"{directory}：{humanize(exc).message}")
        return errors

    # ---------- 中断任务 ----------
    def interrupted_tasks(self) -> list[dict]:
        tasks = []
        for name in os.listdir(tasks_dir()):
            if not name.endswith(".json"):
                continue
            task = _read_task(name[:-5])
            if task:
                tasks.append(task)
        tasks.sort(key=lambda t: t.get("created_at", ""))
        return tasks

    def resume_task(
        self,
        task_id: str,
        progress_cb: ProgressCb | None = None,
        cancel=None,
    ) -> ItemResult:
        task = _read_task(task_id)
        if not task:
            raise ToolError(ErrorInfo("恢复任务失败：找不到任务记录。", raw=task_id))
        source = task["source"]
        target = task["target"]
        tmp = task.get("tmp") or target + ".jm_tmp"
        task["tmp"] = tmp
        task["phase"] = task.get("phase") or "copying"
        # 根据实际文件系统状态修正阶段
        if is_junction(source):
            if os.path.isdir(target):
                task["phase"] = "junction_created"
            else:
                info = ErrorInfo(
                    "联结已经存在，但目标文件夹不存在（联结已失效）。请先在“联结管理”中断开该联结。",
                    raw=f"{source} → {target}",
                )
                self._fail_task(task, info, time.perf_counter())
                return ItemResult(source, target, False, info.message, info.raw, resumable=False, task_id=task_id)
        elif not os.path.lexists(source):
            if os.path.isdir(target):
                task["phase"] = "source_deleted"
            else:
                info = ErrorInfo("原文件夹和目标数据都不存在，无法恢复。", raw=f"{source} → {target}")
                self._fail_task(task, info, time.perf_counter())
                return ItemResult(source, target, False, info.message, info.raw, resumable=False, task_id=task_id)
        elif task["phase"] in ("source_deleted", "junction_created"):
            # 源仍存在说明阶段记录超前了（极少见），回到清理阶段
            task["phase"] = "deleting_source"
        elif task["phase"] in ("verified",) and "is_resume" not in task:
            task["phase"] = "target_ready"

        task["is_resume"] = True
        if task.get("log_id") is None and not task.get("resume_logged"):
            log = self.logs.append(
                LogEntry.new(
                    "migrate",
                    "pending",
                    link_path=source,
                    target_path=target,
                    size_bytes=int(task.get("size_bytes") or 0),
                    files=int(task.get("files_total") or 0),
                )
            )
            task["log_id"] = log.id
        _write_task(task)
        started = time.perf_counter()
        try:
            result = self._execute_task(
                task,
                progress_cb,
                cancel,
                1,
                1,
                0,
                int(task.get("size_bytes") or 0),
            )
        except CancelledError:
            result = ItemResult(source, target, False, "恢复已取消", resumable=True, cancelled=True, task_id=task_id)
        except Exception as exc:
            info = humanize(exc, context="恢复任务失败")
            self._fail_task(task, info, started)
            result = ItemResult(
                source,
                target,
                False,
                info.message,
                info.raw,
                info.code,
                resumable=True,
                task_id=task_id,
            )
        self.logs.append(
            LogEntry.new(
                "resume",
                "success" if result.ok else "failed",
                link_path=source,
                target_path=target,
                size_bytes=int(task.get("size_bytes") or 0),
                duration_sec=result.duration_sec,
                files=int(task.get("files_total") or 0),
                error_message=None if result.ok else result.message,
                error_raw=result.error_raw,
            )
        )
        return result

    def discard_task(self, task_id: str, reason: str = "用户放弃恢复该任务") -> None:
        task = _read_task(task_id)
        if not task:
            return
        log_id = task.get("log_id")
        if log_id:
            self.logs.update(
                log_id,
                result="failed",
                error_message=reason,
                error_raw=f"任务保留的目标数据：{task.get('target')}",
            )
        self.logs.append(
            LogEntry.new(
                "resume",
                "failed",
                link_path=task.get("source", ""),
                target_path=task.get("target", ""),
                error_message=reason,
                error_raw="如目标位置已有数据，请自行确认后再清理。",
            )
        )
        _remove_task(task_id)

    def restore_to_source(
        self,
        link_path: str,
        target_path: str,
        progress: Callable[[RestoreProgress], None] | None = None,
        cancel=None,
    ) -> RestoreResult:
        """把联结目标的数据复制回原路径，校验后替换联结，恢复应用的原路径访问。"""
        link = os.path.abspath(link_path)
        target = os.path.abspath(target_path)

        def emit(
            phase: str,
            message: str,
            *,
            done: int = 0,
            total: int = 0,
            files: int = 0,
            files_total: int = 0,
            cancelable: bool = True,
        ) -> None:
            if progress is not None:
                progress(
                    RestoreProgress(
                        phase=phase,
                        message=message,
                        bytes_done=done,
                        bytes_total=total,
                        files_done=files,
                        files_total=files_total,
                        cancelable=cancelable,
                    )
                )

        def check_cancel() -> None:
            if cancel is not None and cancel.is_set():
                raise CancelledError()

        if not os.path.isdir(ext_path(target)):
            raise ToolError(
                ErrorInfo("真实路径不存在或无法访问，无法还原数据。请先检查目标磁盘是否已连接。", raw=target)
            )
        if is_junction(target) or os.path.islink(target):
            raise ToolError(ErrorInfo("真实路径本身是链接或联结，拒绝还原。", raw=target))

        try:
            state = junction_state(link, target)
        except OSError as exc:
            raise ToolError(humanize(exc, context="无法检查源路径状态")) from exc
        if state == "target_missing":
            raise ToolError(
                ErrorInfo("真实路径当前无法访问，不能还原。请确认目标磁盘已连接、数据未丢失。", raw=target)
            )
        if state == "changed":
            raise ToolError(
                ErrorInfo("源路径的联结指向了其他位置，与台账记录不一致，已停止还原。", raw=link)
            )
        if state == "missing" and os.path.lexists(link):
            raise ToolError(
                ErrorInfo("源路径已被其他文件夹占用，无法安全还原。请先移动或备份该文件夹。", raw=link)
            )

        reason = safe_guard.blocked_reason(link)
        if reason:
            raise ToolError(ErrorInfo(f"无法还原到该位置：{reason}", raw=link))
        parent = os.path.dirname(link)
        if not os.path.isdir(ext_path(parent)):
            raise ToolError(
                ErrorInfo("源路径的上一级文件夹不存在，无法还原。请先恢复父文件夹后再试。", raw=parent)
            )

        def on_scan(_total: int, files: int) -> None:
            emit(
                "scanning",
                f"正在统计真实数据：{files} 个文件，共 {human_size(_total)}",
                done=_total,
                files=files,
            )

        emit("scanning", "正在统计真实数据大小…", cancelable=True)
        size = self.scanner.folder_size(target, cancel, progress=on_scan)
        check_cancel()
        free = free_space(parent)
        if free and size.bytes > free:
            raise ToolError(
                ErrorInfo(
                    f"源磁盘可用空间不足：还原大约需要 {human_size(size.bytes)}，"
                    f"当前只有 {human_size(free)}。请先释放空间，或选择“仅断开联结”。",
                    raw=f"{parent}：可用 {free} 字节，需要 {size.bytes} 字节",
                )
            )

        safe_name = "".join(
            ch for ch in os.path.basename(link.rstrip("\\")) if ch.isalnum() or ch in "._-"
        )[:40] or "restore"
        temp = os.path.abspath(
            tempfile.mkdtemp(prefix=f".{safe_name}.db_restore-", dir=ext_path(parent))
        )
        moved = False
        preserve_temp = False
        try:
            def on_bytes(done: int, files: int) -> None:
                emit(
                    "copying",
                    f"正在复制回原位置：{human_size(done)} / {human_size(size.bytes)}"
                    f"（{files} 个文件）",
                    done=done,
                    total=size.bytes,
                    files=files,
                    files_total=size.files,
                    cancelable=True,
                )

            emit(
                "copying",
                f"正在把真实数据复制回原位置，共 {human_size(size.bytes)}…",
                total=size.bytes,
                files_total=size.files,
                cancelable=True,
            )
            self._copy_tree(target, temp, cancel, on_bytes)
            check_cancel()

            emit(
                "verifying",
                "正在校验还原后的文件数量和大小…",
                done=size.bytes,
                total=size.bytes,
                files=size.files,
                files_total=size.files,
                cancelable=True,
            )
            ok, detail, verify_files, verify_bytes = self._verify_tree(target, temp, cancel)
            if not ok:
                raise ToolError(
                    ErrorInfo(
                        "还原数据校验失败，原联结仍保留，应用可以继续使用。",
                        raw=detail,
                    )
                )
            check_cancel()

            emit(
                "swapping",
                "数据校验通过，正在用还原的数据替换原路径…",
                done=size.bytes,
                total=size.bytes,
                files=size.files,
                files_total=size.files,
                cancelable=False,
            )
            had_junction = state == "ok"
            if had_junction:
                remove_junction(link)
            try:
                os.rename(ext_path(temp), ext_path(link))
                moved = True
            except OSError as exc:
                rollback_error = ""
                if had_junction:
                    try:
                        create_junction(link, target)
                    except Exception as rollback_exc:  # noqa: BLE001
                        rollback_error = str(rollback_exc)
                info = humanize(exc, context="数据已复制但无法恢复源路径")
                if had_junction and not rollback_error:
                    info = ErrorInfo(
                        info.message + " 已自动恢复原联结，应用仍可继续使用。",
                        raw=info.raw,
                    )
                elif rollback_error:
                    preserve_temp = True
                    info = ErrorInfo(
                        info.message
                        + " 原联结恢复失败。数据仍完整保存在真实路径和还原临时目录中，请勿删除，并尽快联系技术支持。",
                        raw=f"{info.raw}\n临时目录：{temp}\n恢复联结失败：{rollback_error}",
                    )
                raise ToolError(info) from exc

            warning = ""
            emit(
                "cleaning",
                "原路径已恢复，正在清理真实路径上的副本…",
                done=size.bytes,
                total=size.bytes,
                files=size.files,
                files_total=size.files,
                cancelable=False,
            )
            try:
                self.delete_target_data(target)
            except ToolError as exc:
                warning = exc.info.message
            emit(
                "done",
                "还原完成，原路径已经恢复。",
                done=size.bytes,
                total=size.bytes,
                files=size.files,
                files_total=size.files,
                cancelable=False,
            )
            return RestoreResult(
                bytes=verify_bytes or size.bytes,
                files=verify_files or size.files,
                target_deleted=not warning,
                warning=warning,
            )
        finally:
            if not moved and not preserve_temp and os.path.lexists(temp):
                self._delete_tree(temp)

    def delete_target_data(self, path: str) -> None:
        """断开联结后可选的高危操作：删除目标磁盘上的真实数据。"""
        path = os.path.abspath(path)
        if not os.path.lexists(path):
            return
        if is_junction(path) or os.path.islink(path):
            raise ToolError(ErrorInfo("目标位置是链接/联结，拒绝删除。", raw=path))
        if safe_guard.is_drive_root(path):
            raise ToolError(ErrorInfo("拒绝删除磁盘根目录。", raw=path))
        if safe_guard.blocked_reason(path):
            raise ToolError(ErrorInfo("目标位置位于系统受保护目录，拒绝删除。", raw=path))
        errors = self._delete_tree(path)
        if errors:
            raise ToolError(
                ErrorInfo(
                    f"目标数据删除未完成，有 {len(errors)} 项未能删除。",
                    raw="\n".join(errors[:30]),
                )
            )
        if os.path.lexists(path):
            raise ToolError(ErrorInfo("目标数据仍存在，未能完全删除。", raw=path))

    def correct_pending_logs(self) -> int:
        def resolver(entry: LogEntry) -> tuple[str, str | None, str | None] | None:
            if entry.result != "pending":
                return None
            if entry.action != "migrate":
                return ("failed", "程序异常退出，操作未完成", entry.error_raw)
            link = entry.link_path
            target = entry.target_path
            if link and target and is_junction(link) and os.path.isdir(target):
                return ("success", None, entry.error_raw)
            if link and target and junction_state(link, target) == "target_missing":
                return ("failed", "程序异常退出，已自动核对：联结存在但目标数据丢失", entry.error_raw)
            return (
                "failed",
                "程序异常退出，已自动核对：迁移未完成（如目标位置有数据，可在“联结管理”页恢复任务）",
                entry.error_raw,
            )

        return self.logs.correct_pending(resolver)


def overview_remaining(item_done: int, overall_base: int, overall_total: int) -> int:
    return max(0, overall_total - overall_base - item_done)


_BROWSER_CACHE_MARKERS = ("microsoft\\edge\\user data\\", "google\\chrome\\user data\\")
_BROWSER_CACHE_DIRS = (
    "\\cache\\", "\\code cache\\", "\\gpu cache\\", "\\shadercache\\",
    "\\grshadercache\\", "\\service worker\\", "\\file system\\",
)


def browser_cache_notice(source: str) -> str | None:
    """浏览器数据目录（User Data 子树）的非阻断提示，按内容性质给出准确建议。"""
    norm = os.path.normcase(os.path.abspath(source)).lower() + os.sep
    if not any(marker in norm for marker in _BROWSER_CACHE_MARKERS):
        return None
    if any(d in norm for d in _BROWSER_CACHE_DIRS):
        # 纯缓存目录：内容可再生，清理浏览数据即可释放
        return (
            "这是浏览器缓存目录（内容可再生）：可直接在浏览器设置 → 隐私 →“清除浏览数据”中清理"
            "“缓存的图像和文件”并立即释放空间；缓存清理后会重新生长。"
            "如确认需要迁移（未来的缓存将写入目标磁盘），可以继续"
        )
    # User Data 其他部分：混合内容，清理浏览数据只影响缓存部分
    return (
        "该目录属于浏览器数据目录（User Data）：其中的 Cache 等缓存子目录可通过浏览器"
        "“清除浏览数据”清理释放部分空间；但书签、密码、扩展、网站数据（IndexedDB 等）"
        "不会被清理删除。如确认需要整体迁移到目标磁盘，可以继续"
    )