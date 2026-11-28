from __future__ import annotations

import json
import os
import threading
from typing import Any

DEFAULTS: dict[str, Any] = {
    "read_only": False,
    "log_retention_days": 90,
    "log_max_entries": 2000,
    "window_geometry": "",
    "window_state": "",
    "first_run_done": False,
    "confirm_large_gb": 20,
}


class ConfigStore:
    def __init__(self, path):
        self.path = str(path)
        self._lock = threading.RLock()
        self.data: dict[str, Any] = dict(DEFAULTS)
        self.load()

    def load(self) -> None:
        with self._lock:
            if os.path.exists(self.path):
                try:
                    with open(self.path, "r", encoding="utf-8") as fh:
                        loaded = json.load(fh)
                    if isinstance(loaded, dict):
                        for key, value in loaded.items():
                            self.data[key] = value
                except (OSError, json.JSONDecodeError):
                    pass
            for key, value in DEFAULTS.items():
                self.data.setdefault(key, value)

    def save(self) -> None:
        with self._lock:
            os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(self.data, fh, ensure_ascii=False, indent=2)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, self.path)

    def get(self, key: str, default=None):
        with self._lock:
            return self.data.get(key, default)

    def set(self, key: str, value: Any, save: bool = True) -> None:
        with self._lock:
            self.data[key] = value
            if save:
                self.save()

    def update(self, values: dict[str, Any], save: bool = True) -> None:
        with self._lock:
            self.data.update(values)
            if save:
                self.save()

    @property
    def read_only(self) -> bool:
        return bool(self.get("read_only", False))

    @property
    def log_retention_days(self) -> int:
        try:
            return max(1, int(self.get("log_retention_days", 90)))
        except (TypeError, ValueError):
            return 90

    @property
    def log_max_entries(self) -> int:
        try:
            return max(1, int(self.get("log_max_entries", 2000)))
        except (TypeError, ValueError):
            return 2000