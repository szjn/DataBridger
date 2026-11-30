from __future__ import annotations

import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import psutil

from . import safe_guard
from .junction_service import (
    FILE_ATTRIBUTE_DIRECTORY,
    FILE_ATTRIBUTE_REPARSE_POINT,
    IO_REPARSE_TAG_MOUNT_POINT,
    IO_REPARSE_TAG_SYMLINK,
    read_reparse,
)
from .winutil import is_ntfs, volume_info


@dataclass
class DiskInfo:
    device: str
    mountpoint: str
    fstype: str
    label: str
    total: int
    used: int
    free: int

    @property
    def is_ntfs(self) -> bool:
        return self.fstype.upper().startswith("NTFS")

    @property
    def percent(self) -> float:
        return (self.used / self.total * 100) if self.total else 0.0

    @property
    def letter(self) -> str:
        mp = self.mountpoint.rstrip("\\")
        return mp or self.device


@dataclass
class SizeResult:
    bytes: int
    files: int
    dirs: int
    skipped: int
    elapsed: float

    @property
    def gb(self) -> float:
        return self.bytes / 1024**3


@dataclass
class ChildInfo:
    name: str
    path: str
    mtime: float
    is_junction: bool
    junction_target: str | None
    blocked_reason: str | None
    is_hidden: bool
    has_system_attr: bool
    is_symlink: bool = False
    has_migratable_descendant: bool = False


def human_size(num: int | float | None) -> str:
    if num is None:
        return "—"
    num = float(num)
    if num < 1024:
        return f"{int(num)} B"
    for unit in ("KB", "MB", "GB", "TB", "PB"):
        num /= 1024.0
        if num < 1024 or unit == "PB":
            if num >= 100:
                return f"{num:.0f} {unit}"
            if num >= 10:
                return f"{num:.1f} {unit}"
            return f"{num:.2f} {unit}".rstrip("0").rstrip(".") if unit != "B" else f"{num:.0f} {unit}"
    return f"{num:.1f} PB"


def format_duration(seconds: float | None, precise: bool = False) -> str:
    if seconds is None:
        return "—"
    if precise:
        seconds = max(0.0, float(seconds))
        if seconds < 60:
            return f"{seconds:.2f} 秒"
        minutes, sec = divmod(seconds, 60)
        if minutes < 60:
            return f"{int(minutes)} 分 {sec:.2f} 秒"
        hours, minutes = divmod(int(minutes), 60)
        return f"{hours} 小时 {minutes} 分 {sec:.2f} 秒"
    seconds = int(round(seconds))
    if seconds < 60:
        return f"{seconds} 秒"
    minutes, sec = divmod(seconds, 60)
    if minutes < 60:
        return f"{minutes} 分 {sec} 秒"
    hours, minutes = divmod(minutes, 60)
    return f"{hours} 小时 {minutes} 分"


def list_disks() -> list[DiskInfo]:
    disks: list[DiskInfo] = []
    seen: set[str] = set()
    for part in psutil.disk_partitions(all=False):
        if "cdrom" in (part.opts or "").lower() or not part.mountpoint:
            continue
        mount = part.mountpoint
        if mount in seen:
            continue
        seen.add(mount)
        fstype = part.fstype or volume_info(mount)[1]
        if not fstype:
            continue
        try:
            usage = psutil.disk_usage(mount)
        except OSError:
            continue
        label = volume_info(mount)[0]
        disks.append(
            DiskInfo(
                device=part.device,
                mountpoint=mount,
                fstype=fstype,
                label=label,
                total=usage.total,
                used=usage.used,
                free=usage.free,
            )
        )
    disks.sort(key=lambda d: d.mountpoint)
    return disks


def list_children(path: str, home: str | None = None) -> list[ChildInfo]:
    result: list[ChildInfo] = []
    with os.scandir(path) as it:
        for entry in it:
            try:
                st = entry.stat(follow_symlinks=False)
            except OSError:
                continue
            attrs = getattr(st, "st_file_attributes", 0)
            if not attrs & FILE_ATTRIBUTE_DIRECTORY:
                continue
            tag = getattr(st, "st_reparse_tag", 0) if attrs & FILE_ATTRIBUTE_REPARSE_POINT else 0
            is_symlink = tag == IO_REPARSE_TAG_SYMLINK
            is_link = tag == IO_REPARSE_TAG_MOUNT_POINT or is_symlink
            blocked = safe_guard.blocked_reason(entry.path, home=home, attrs=attrs)
            if is_link and blocked:
                # 系统兼容联结/链接（如 Documents and Settings）不可访问，不展示
                continue
            target = None
            if is_link:
                info = read_reparse(entry.path)
                target = info.target if info else None
            result.append(
                ChildInfo(
                    name=entry.name,
                    path=entry.path,
                    mtime=st.st_mtime,
                    is_junction=is_link,
                    junction_target=target,
                    blocked_reason=None if is_link else blocked,
                    is_hidden=bool(attrs & 0x2),
                    has_system_attr=bool(attrs & 0x4),
                    is_symlink=is_symlink,
                    has_migratable_descendant=bool(blocked)
                    and not is_link
                    and safe_guard.has_migratable_descendant(entry.path, home=home),
                )
            )
    result.sort(key=lambda c: c.name.lower())
    return result


def recommended_folders() -> list[tuple[str, str]]:
    home = Path(os.environ.get("USERPROFILE") or Path.home())
    candidates: list[tuple[str, Path]] = [
        ("微信文件", home / "Documents" / "WeChat Files"),
        ("微信文件（新版）", home / "Documents" / "xwechat_files"),
        ("QQ 文件", home / "Documents" / "Tencent Files"),
        ("QQ 数据", home / "AppData" / "Roaming" / "Tencent"),
        ("Chrome 缓存", home / "AppData" / "Local" / "Google" / "Chrome" / "User Data" / "Default" / "Cache"),
        ("Edge 缓存", home / "AppData" / "Local" / "Microsoft" / "Edge" / "User Data" / "Default" / "Cache"),
        ("npm 缓存", home / "AppData" / "Roaming" / "npm-cache"),
        ("pip 缓存", home / "AppData" / "Local" / "pip" / "Cache"),
    ]
    found = []
    for label, path in candidates:
        try:
            if path.is_dir():
                found.append((label, str(path)))
        except OSError:
            continue
    return found


class FolderScanner:
    """目录大小统计（后台线程调用），带内存缓存。"""

    CACHE_TTL = 600

    def __init__(self) -> None:
        self._cache: dict[str, tuple[SizeResult, float]] = {}

    def cached(self, path: str) -> SizeResult | None:
        key = os.path.normcase(os.path.abspath(path))
        item = self._cache.get(key)
        if item and time.time() - item[1] < self.CACHE_TTL:
            return item[0]
        return None

    def invalidate(self, path: str | None = None) -> None:
        if path is None:
            self._cache.clear()
            return
        key = os.path.normcase(os.path.abspath(path))
        self._cache.pop(key, None)

    def folder_size(self, path: str, cancel=None, progress: Callable[[int, int], None] | None = None) -> SizeResult:
        start = time.perf_counter()
        total = 0
        files = 0
        dirs = 0
        skipped = 0
        stack = [os.path.abspath(path)]
        last_report = 0.0
        while stack:
            current = stack.pop()
            if cancel is not None and cancel.is_set():
                from .errors import CancelledError

                raise CancelledError()
            try:
                with os.scandir(current) as it:
                    for entry in it:
                        if cancel is not None and cancel.is_set():
                            from .errors import CancelledError

                            raise CancelledError()
                        try:
                            st = entry.stat(follow_symlinks=False)
                        except OSError:
                            skipped += 1
                            continue
                        attrs = getattr(st, "st_file_attributes", 0)
                        if attrs & FILE_ATTRIBUTE_DIRECTORY:
                            if attrs & FILE_ATTRIBUTE_REPARSE_POINT:
                                # 联结/符号链接不重复统计其目标内容
                                skipped += 1
                                continue
                            dirs += 1
                            stack.append(entry.path)
                        else:
                            files += 1
                            total += int(st.st_size)
                        now = time.perf_counter()
                        if progress and now - last_report > 0.2:
                            last_report = now
                            progress(total, files)
            except (PermissionError, OSError):
                skipped += 1
        result = SizeResult(
            bytes=total,
            files=files,
            dirs=dirs,
            skipped=skipped,
            elapsed=time.perf_counter() - start,
        )
        key = os.path.normcase(os.path.abspath(path))
        self._cache[key] = (result, time.time())
        return result


def drive_of(path: str) -> str:
    drive, _ = os.path.splitdrive(os.path.abspath(path))
    return (drive + "\\") if drive else ""


def disk_ntfs_for(path: str) -> bool:
    drive = drive_of(path)
    return bool(drive) and is_ntfs(drive)