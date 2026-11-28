from __future__ import annotations

import json
import os
import tempfile
import threading
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

_KNOWN = ("id", "link_path", "target_path", "size_bytes", "created_at", "status", "source")


@dataclass
class JunctionRecord:
    id: str
    link_path: str
    target_path: str
    size_bytes: int | None = None
    created_at: str | None = None
    status: str = "active"
    source: str = "app"
    extra: dict = field(default_factory=dict)

    @classmethod
    def from_dict(cls, data: dict) -> "JunctionRecord":
        extra = {k: v for k, v in data.items() if k not in _KNOWN}
        return cls(
            id=data.get("id") or uuid.uuid4().hex,
            link_path=data.get("link_path") or "",
            target_path=data.get("target_path") or "",
            size_bytes=data.get("size_bytes"),
            created_at=data.get("created_at"),
            status=data.get("status") or "active",
            source=data.get("source") or "app",
            extra=extra,
        )

    def to_dict(self) -> dict:
        data: dict[str, Any] = {
            "id": self.id,
            "link_path": self.link_path,
            "target_path": self.target_path,
            "size_bytes": self.size_bytes,
            "created_at": self.created_at,
            "status": self.status,
            "source": self.source,
        }
        data.update(self.extra)
        return data


class RecordsStore:
    """联结台账 records.json（可编辑）。"""

    def __init__(self, path):
        self.path = str(path)
        self._lock = threading.RLock()
        self.records: list[JunctionRecord] = []
        self.load()

    def load(self) -> None:
        with self._lock:
            self.records = []
            if not os.path.exists(self.path):
                return
            try:
                with open(self.path, "r", encoding="utf-8") as fh:
                    data = json.load(fh)
            except (OSError, json.JSONDecodeError):
                return
            self.records = [
                JunctionRecord.from_dict(item)
                for item in data.get("records", [])
                if isinstance(item, dict) and item.get("link_path")
            ]

    def save(self) -> None:
        with self._lock:
            data = {
                "records": [r.to_dict() for r in self.records],
            }
            os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
            fd, tmp = tempfile.mkstemp(prefix=".records-", suffix=".tmp", dir=os.path.dirname(self.path) or ".")
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    json.dump(data, fh, ensure_ascii=False, indent=2)
                    fh.flush()
                    os.fsync(fh.fileno())
                os.replace(tmp, self.path)
            except Exception:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
                raise

    @staticmethod
    def _norm(path: str) -> str:
        return os.path.normcase(os.path.abspath(path)).rstrip("\\")

    def active_records(self) -> list[JunctionRecord]:
        with self._lock:
            return [r for r in self.records if r.status == "active"]

    def find(self, link_path: str) -> JunctionRecord | None:
        key = self._norm(link_path)
        with self._lock:
            for record in self.records:
                if self._norm(record.link_path) == key:
                    return record
        return None

    def upsert(
        self,
        link_path: str,
        target_path: str,
        size_bytes: int | None = None,
        source: str = "app",
        created_at: str | None = None,
    ) -> JunctionRecord:
        with self._lock:
            record = self.find(link_path)
            if record is None:
                record = JunctionRecord(
                    id=uuid.uuid4().hex,
                    link_path=link_path,
                    target_path=target_path,
                    size_bytes=size_bytes,
                    created_at=created_at or datetime.now().isoformat(timespec="seconds"),
                    status="active",
                    source=source,
                )
                self.records.append(record)
            else:
                record.target_path = target_path
                record.status = "active"
                if size_bytes is not None:
                    record.size_bytes = size_bytes
                if created_at:
                    record.created_at = created_at
                if source:
                    record.source = source
            self.save()
            return record

    def mark_removed(self, link_path: str) -> bool:
        with self._lock:
            record = self.find(link_path)
            if record is None:
                return False
            record.status = "removed"
            self.save()
            return True

    def remove_forever(self, link_path: str) -> bool:
        with self._lock:
            key = self._norm(link_path)
            before = len(self.records)
            self.records = [r for r in self.records if self._norm(r.link_path) != key]
            if len(self.records) != before:
                self.save()
                return True
            return False

    def update_size(self, link_path: str, size_bytes: int) -> None:
        with self._lock:
            record = self.find(link_path)
            if record and record.size_bytes != size_bytes:
                record.size_bytes = size_bytes
                self.save()