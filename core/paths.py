from __future__ import annotations

import os
from pathlib import Path

APP_NAME = "DataBridger"


def data_dir() -> Path:
    """应用数据目录：%APPDATA%\\DataBridger（可用 DATABRIDGER_HOME 覆盖，便于测试）。"""
    override = os.environ.get("DATABRIDGER_HOME")
    if override:
        base = Path(override)
    else:
        base = Path(os.environ.get("APPDATA") or Path.home()) / APP_NAME
    base.mkdir(parents=True, exist_ok=True)
    return base


def records_file() -> Path:
    return data_dir() / "records.json"


def logs_file() -> Path:
    return data_dir() / "logs.jsonl"


def config_file() -> Path:
    return data_dir() / "config.json"


def tasks_dir() -> Path:
    d = data_dir() / "tasks"
    d.mkdir(parents=True, exist_ok=True)
    return d