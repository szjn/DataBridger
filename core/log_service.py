from __future__ import annotations

import csv
import json
import os
import tempfile
import threading
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Callable

ACTION_LABELS = {
    "create_junction": "创建联结",
    "remove_junction": "断开联结",
    "migrate": "数据迁移",
    "verify": "校验",
    "resume": "恢复任务",
}

RESULT_LABELS = {
    "success": "成功",
    "failed": "失败",
    "pending": "进行中",
}

ACTIONS = list(ACTION_LABELS.keys())
RESULTS = ["success", "failed", "pending"]

_BASE_FIELDS = (
    "id",
    "timestamp",
    "action",
    "result",
    "link_path",
    "target_path",
    "size_bytes",
    "duration_sec",
    "files",
    "error_code",
    "error_raw",
    "error_message",
)


@dataclass
class LogEntry:
    id: str
    timestamp: str
    action: str
    result: str
    link_path: str = ""
    target_path: str = ""
    size_bytes: int | None = None
    duration_sec: float | None = None
    files: int | None = None
    error_code: int | None = None
    error_raw: str | None = None
    error_message: str | None = None
    extra: dict = field(default_factory=dict)

    @classmethod
    def new(cls, action: str, result: str, **kwargs) -> "LogEntry":
        return cls(
            id=uuid.uuid4().hex,
            timestamp=datetime.now().isoformat(timespec="seconds"),
            action=action,
            result=result,
            **kwargs,
        )

    @classmethod
    def from_dict(cls, data: dict) -> "LogEntry":
        known = {k: data.get(k) for k in _BASE_FIELDS}
        known["id"] = known.get("id") or uuid.uuid4().hex
        known["timestamp"] = known.get("timestamp") or datetime.now().isoformat(timespec="seconds")
        known["action"] = known.get("action") or "migrate"
        known["result"] = known.get("result") or "failed"
        known["extra"] = {k: v for k, v in data.items() if k not in _BASE_FIELDS}
        return cls(**known)

    def to_dict(self) -> dict:
        data = {k: getattr(self, k) for k in _BASE_FIELDS}
        data.update(self.extra or {})
        return data

    @property
    def action_label(self) -> str:
        return ACTION_LABELS.get(self.action, self.action)

    @property
    def result_label(self) -> str:
        return RESULT_LABELS.get(self.result, self.result)

    @property
    def object_name(self) -> str:
        return os.path.basename(self.link_path.rstrip("\\")) or self.link_path


class LogService:
    """logs.jsonl 只追加写入；仅 pending 收尾和保留策略需要重写文件。"""

    def __init__(self, path, retention_days: int = 90, max_entries: int = 2000):
        self.path = str(path)
        self.retention_days = int(retention_days)
        self.max_entries = int(max_entries)
        self._lock = threading.RLock()
        self._appended = 0
        os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)

    def append(self, entry: LogEntry | None = None, **kwargs) -> LogEntry:
        if entry is None:
            entry = LogEntry.new(**kwargs)
        line = json.dumps(entry.to_dict(), ensure_ascii=False)
        with self._lock:
            with open(self.path, "a", encoding="utf-8", newline="\n") as fh:
                fh.write(line + "\n")
                fh.flush()
                try:
                    os.fsync(fh.fileno())
                except OSError:
                    pass
            self._appended += 1
            if self._appended >= 20:
                self._appended = 0
                self._cleanup_locked()
        return entry

    def new_entry(self, action: str, result: str = "pending", **kwargs) -> LogEntry:
        return self.append(LogEntry.new(action, result, **kwargs))

    def update(self, entry_id: str, **changes) -> bool:
        with self._lock:
            changed = self._update_many_locked({entry_id: changes})
        return changed > 0

    def update_many(self, changes: dict[str, dict]) -> int:
        if not changes:
            return 0
        with self._lock:
            return self._update_many_locked(changes)

    def _update_many_locked(self, changes: dict[str, dict]) -> int:
        if not os.path.exists(self.path):
            return 0
        entries = self._read_entries()
        count = 0
        for entry in entries:
            change = changes.get(entry.id)
            if not change:
                continue
            for key, value in change.items():
                if key in _BASE_FIELDS and key not in ("id", "timestamp"):
                    setattr(entry, key, value)
                else:
                    entry.extra[key] = value
            count += 1
        if count:
            self._rewrite(entries)
        return count

    def _read_entries(self) -> list[LogEntry]:
        entries: list[LogEntry] = []
        if not os.path.exists(self.path):
            return entries
        try:
            with open(self.path, "r", encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        entries.append(LogEntry.from_dict(json.loads(line)))
                    except (json.JSONDecodeError, TypeError, ValueError):
                        continue
        except OSError:
            return []
        return entries

    def all(self) -> list[LogEntry]:
        with self._lock:
            entries = self._read_entries()
        entries.sort(key=lambda e: (e.timestamp, e.id), reverse=True)
        return entries

    def query(
        self,
        action: str | None = None,
        result: str | None = None,
        start: datetime | None = None,
        end: datetime | None = None,
        text: str = "",
    ) -> list[LogEntry]:
        needle = (text or "").strip().lower()
        start_s = start.isoformat(timespec="seconds") if start else None
        end_s = (end + timedelta(days=1)).isoformat(timespec="seconds") if end else None
        out = []
        for entry in self.all():
            if action and entry.action != action:
                continue
            if result and entry.result != result:
                continue
            if start_s and entry.timestamp < start_s:
                continue
            if end_s and entry.timestamp >= end_s:
                continue
            if needle:
                haystack = " ".join(
                    str(x)
                    for x in (
                        entry.link_path,
                        entry.target_path,
                        entry.error_message,
                        entry.object_name,
                    )
                ).lower()
                if needle not in haystack:
                    continue
            out.append(entry)
        return out

    def cleanup(self) -> int:
        with self._lock:
            return self._cleanup_locked()

    def _cleanup_locked(self) -> int:
        if not os.path.exists(self.path):
            return 0
        entries = self._read_entries()
        if not entries:
            return 0
        entries.sort(key=lambda e: (e.timestamp, e.id), reverse=True)
        cutoff = datetime.now() - timedelta(days=max(1, self.retention_days))
        cutoff_s = cutoff.isoformat(timespec="seconds")
        kept = [e for e in entries if e.timestamp >= cutoff_s][: max(1, self.max_entries)]
        if len(kept) == len(entries):
            return 0
        self._rewrite(kept)
        return len(entries) - len(kept)

    def correct_pending(
        self,
        resolver: Callable[[LogEntry], tuple[str, str | None, str | None] | None],
    ) -> int:
        """对 pending 日志做收尾修正。resolver 返回 (result, error_message, error_raw)。"""
        with self._lock:
            entries = self._read_entries()
            changes: dict[str, dict] = {}
            for entry in entries:
                if entry.result != "pending":
                    continue
                resolved = resolver(entry)
                if not resolved:
                    continue
                result, message, raw = resolved
                changes[entry.id] = {
                    "result": result,
                    "error_message": message,
                    "error_raw": raw,
                }
            count = self._update_many_locked(changes)
        return count

    def clear(self) -> None:
        with self._lock:
            with open(self.path, "w", encoding="utf-8"):
                pass

    def _rewrite(self, entries: list[LogEntry]) -> None:
        os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".logs-", suffix=".tmp", dir=os.path.dirname(self.path) or ".")
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
                for entry in entries:
                    fh.write(json.dumps(entry.to_dict(), ensure_ascii=False) + "\n")
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, self.path)
        except Exception:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    def export_csv(self, path: str, entries: list[LogEntry]) -> None:
        with open(path, "w", encoding="utf-8-sig", newline="") as fh:
            writer = csv.writer(fh)
            writer.writerow(
                [
                    "时间",
                    "类型",
                    "结果",
                    "操作对象",
                    "联结位置",
                    "目标位置",
                    "大小(字节)",
                    "耗时(秒)",
                    "文件数",
                    "错误码",
                    "失败原因",
                    "原始错误",
                ]
            )
            for e in entries:
                writer.writerow(
                    [
                        e.timestamp.replace("T", " "),
                        e.action_label,
                        e.result_label,
                        e.object_name,
                        e.link_path,
                        e.target_path,
                        "" if e.size_bytes is None else e.size_bytes,
                        "" if e.duration_sec is None else round(e.duration_sec, 2),
                        "" if e.files is None else e.files,
                        "" if e.error_code is None else e.error_code,
                        e.error_message or "",
                        (e.error_raw or "").replace("\r", " ").replace("\n", " "),
                    ]
                )

    def export_text(self, path: str, entries: list[LogEntry]) -> None:
        with open(path, "w", encoding="utf-8-sig", newline="\n") as fh:
            for e in entries:
                fh.write(f"[{e.timestamp.replace('T', ' ')}] {e.action_label} | {e.result_label} | {e.object_name}\n")
                if e.link_path:
                    fh.write(f"  位置: {e.link_path}\n")
                if e.target_path:
                    fh.write(f"  目标: {e.target_path}\n")
                if e.size_bytes is not None:
                    fh.write(f"  大小: {e.size_bytes} 字节\n")
                if e.duration_sec is not None:
                    fh.write(f"  耗时: {e.duration_sec:.2f} 秒\n")
                if e.files is not None:
                    fh.write(f"  文件数: {e.files}\n")
                if e.error_message:
                    fh.write(f"  原因: {e.error_message}\n")
                if e.error_raw:
                    fh.write(f"  原始错误: {e.error_raw}\n")
                fh.write("\n")