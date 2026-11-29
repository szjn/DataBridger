from __future__ import annotations

import ctypes
import locale
import os
import struct
import subprocess
from ctypes import wintypes
from dataclasses import dataclass
from typing import Callable, Iterator

from .errors import ErrorInfo, ToolError

FILE_ATTRIBUTE_REPARSE_POINT = 0x00000400
FILE_ATTRIBUTE_DIRECTORY = 0x00000010
IO_REPARSE_TAG_MOUNT_POINT = 0xA0000003
IO_REPARSE_TAG_SYMLINK = 0xA000000C
FSCTL_GET_REPARSE_POINT = 0x000900A8
MAXIMUM_REPARSE_DATA_BUFFER_SIZE = 16 * 1024
INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
CREATE_NO_WINDOW = 0x08000000

_k32 = ctypes.WinDLL("kernel32", use_last_error=True)
_CreateFileW = _k32.CreateFileW
_CreateFileW.restype = ctypes.c_void_p
_CreateFileW.argtypes = (
    wintypes.LPCWSTR,
    wintypes.DWORD,
    wintypes.DWORD,
    wintypes.LPVOID,
    wintypes.DWORD,
    wintypes.DWORD,
    wintypes.HANDLE,
)
_DeviceIoControl = _k32.DeviceIoControl
_DeviceIoControl.restype = wintypes.BOOL
_DeviceIoControl.argtypes = (
    ctypes.c_void_p,
    wintypes.DWORD,
    wintypes.LPVOID,
    wintypes.DWORD,
    wintypes.LPVOID,
    wintypes.DWORD,
    ctypes.POINTER(wintypes.DWORD),
    wintypes.LPVOID,
)
_CloseHandle = _k32.CloseHandle
_CloseHandle.restype = wintypes.BOOL
_CloseHandle.argtypes = (ctypes.c_void_p,)
_GetFileAttributesW = _k32.GetFileAttributesW
_GetFileAttributesW.restype = wintypes.DWORD
_GetFileAttributesW.argtypes = (wintypes.LPCWSTR,)
INVALID_FILE_ATTRIBUTES = 0xFFFFFFFF
ERROR_FILE_NOT_FOUND = 2
ERROR_PATH_NOT_FOUND = 3


@dataclass(frozen=True)
class ReparseInfo:
    tag: int
    target: str | None
    is_junction: bool
    is_symlink: bool


def _strip_nt_prefix(value: str) -> str:
    value = value.strip().strip('"')
    if value.startswith("\\??\\UNC\\"):
        return "\\\\" + value[8:]
    if value.startswith("\\??\\"):
        return value[4:]
    if value.startswith("\\\\?\\UNC\\"):
        return "\\\\" + value[8:]
    if value.startswith("\\\\?\\"):
        return value[4:]
    return value


def _read_with_ctypes(path: str) -> tuple[int, str | None]:
    handle = _CreateFileW(
        path,
        0,
        0x1 | 0x2 | 0x4,  # share read/write/delete
        None,
        3,  # OPEN_EXISTING
        0x02000000 | 0x00200000,  # BACKUP_SEMANTICS | OPEN_REPARSE_POINT
        None,
    )
    if not handle or handle == INVALID_HANDLE_VALUE:
        raise OSError(ctypes.get_last_error(), "无法打开重解析点")
    try:
        buf = ctypes.create_string_buffer(MAXIMUM_REPARSE_DATA_BUFFER_SIZE)
        returned = wintypes.DWORD(0)
        ok = _DeviceIoControl(
            handle,
            FSCTL_GET_REPARSE_POINT,
            None,
            0,
            buf,
            MAXIMUM_REPARSE_DATA_BUFFER_SIZE,
            ctypes.byref(returned),
            None,
        )
        if not ok:
            raise OSError(ctypes.get_last_error(), "读取重解析点失败")
        raw = buf.raw[: returned.value]
        if len(raw) < 16:
            return 0, None
        tag = struct.unpack_from("<I", raw, 0)[0]
        if tag == IO_REPARSE_TAG_MOUNT_POINT:
            sub_off, sub_len = struct.unpack_from("<HH", raw, 8)
            data = raw[16:]
            name = data[sub_off : sub_off + sub_len].decode("utf-16-le", "replace")
            return tag, _strip_nt_prefix(name)
        if tag == IO_REPARSE_TAG_SYMLINK:
            sub_off, sub_len = struct.unpack_from("<HH", raw, 8)
            data = raw[20:]
            name = _strip_nt_prefix(data[sub_off : sub_off + sub_len].decode("utf-16-le", "replace"))
            if name and not os.path.isabs(name):
                name = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(path)), name))
            return tag, name
        return tag, None
    finally:
        _CloseHandle(handle)


def _read_with_fsutil(path: str) -> tuple[int | None, str | None]:
    try:
        proc = subprocess.run(
            ["fsutil", "reparsepoint", "query", path],
            capture_output=True,
            text=True,
            errors="replace",
            creationflags=CREATE_NO_WINDOW,
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return None, None
    text = (proc.stdout or "") + "\n" + (proc.stderr or "")
    for line in text.splitlines():
        low = line.lower()
        if "替代名称" in line or "substitute name" in low:
            return None, _strip_nt_prefix(line.split(":", 1)[-1])
    for line in text.splitlines():
        low = line.lower()
        if "打印名称" in line or "print name" in low:
            return None, _strip_nt_prefix(line.split(":", 1)[-1])
    return None, None


def read_reparse(path: str) -> ReparseInfo | None:
    """读取重解析点信息；不是重解析点 / 不存在时返回 None。"""
    try:
        st = os.lstat(path)
    except OSError:
        return None
    attrs = getattr(st, "st_file_attributes", 0)
    if not attrs & FILE_ATTRIBUTE_REPARSE_POINT:
        return None
    tag = getattr(st, "st_reparse_tag", 0) or 0
    target: str | None = None
    try:
        ctypes_tag, target = _read_with_ctypes(os.path.abspath(path))
        tag = tag or ctypes_tag
    except OSError:
        fs_tag, target = _read_with_fsutil(path)
        tag = tag or (fs_tag or 0)
    if not tag:
        tag = IO_REPARSE_TAG_MOUNT_POINT  # 已知是重解析点但无法取 tag 时按联结处理更安全
    return ReparseInfo(
        tag=tag,
        target=target,
        is_junction=tag == IO_REPARSE_TAG_MOUNT_POINT,
        is_symlink=tag == IO_REPARSE_TAG_SYMLINK,
    )


def reparse_tag(path: str) -> int | None:
    try:
        st = os.lstat(path)
    except OSError:
        return None
    if not getattr(st, "st_file_attributes", 0) & FILE_ATTRIBUTE_REPARSE_POINT:
        return None
    tag = getattr(st, "st_reparse_tag", 0)
    if tag:
        return tag
    info = read_reparse(path)
    return info.tag if info else IO_REPARSE_TAG_MOUNT_POINT


def is_junction(path: str) -> bool:
    return reparse_tag(path) == IO_REPARSE_TAG_MOUNT_POINT


def is_reparse_point(path: str) -> bool:
    return reparse_tag(path) is not None


def entry_reparse_tag(entry: os.DirEntry) -> int | None:
    try:
        st = entry.stat(follow_symlinks=False)
    except OSError:
        return None
    if not getattr(st, "st_file_attributes", 0) & FILE_ATTRIBUTE_REPARSE_POINT:
        return None
    tag = getattr(st, "st_reparse_tag", 0)
    return tag or IO_REPARSE_TAG_MOUNT_POINT


def get_junction_target(path: str) -> str | None:
    info = read_reparse(path)
    if info and info.is_junction:
        return info.target
    return None


def _norm(path: str) -> str:
    p = os.path.normcase(os.path.normpath(os.path.abspath(path)))
    return p.rstrip("\\") or p


def same_path(a: str, b: str) -> bool:
    return _norm(a) == _norm(b)


def is_inside(child: str, parent: str) -> bool:
    c, p = _norm(child), _norm(parent)
    return c.startswith(p + "\\")


def create_junction(link_path: str, target_path: str) -> str:
    """创建目录联结并校验结果，返回规范化后的目标路径。"""
    link_path = os.path.abspath(link_path)
    target_path = os.path.abspath(target_path)
    if os.path.lexists(link_path):
        raise ToolError(ErrorInfo(f"无法创建联结：原位置已存在“{os.path.basename(link_path)}”。", raw=link_path))
    if not os.path.isdir(target_path):
        raise ToolError(ErrorInfo(f"无法创建联结：目标文件夹不存在（{target_path}）。", raw=target_path))
    parent = os.path.dirname(link_path)
    if not os.path.isdir(parent):
        raise ToolError(ErrorInfo(f"无法创建联结：上一级文件夹不存在（{parent}）。", raw=parent))

    cmdline = f'cmd /c mklink /J "{link_path}" "{target_path}"'
    proc = subprocess.run(
        cmdline,
        capture_output=True,
        text=False,
        creationflags=CREATE_NO_WINDOW,
    )
    out = _decode_console(proc.stdout) + _decode_console(proc.stderr)
    if proc.returncode != 0:
        raise ToolError(
            ErrorInfo(
                "创建目录联结失败。请确认目标磁盘为 NTFS、路径正确，并且没有被安全软件拦截。",
                code=proc.returncode,
                raw=out.strip() or f"mklink 退出码 {proc.returncode}",
            )
        )
    info = read_reparse(link_path)
    if not info or not info.is_junction:
        raise ToolError(
            ErrorInfo(
                "创建命令已执行，但系统没有识别到目录联结。可能被安全软件拦截。",
                raw=out.strip() or link_path,
            )
        )
    if info.target and _norm(info.target) != _norm(target_path):
        raise ToolError(
            ErrorInfo(
                "联结创建后目标位置不一致，请检查是否有安全软件改写了操作。",
                raw=f"期望：{target_path}\n实际：{info.target}",
            )
        )
    return info.target or target_path


def _decode_console(data: bytes | None) -> str:
    if not data:
        return ""
    for enc in (locale.getpreferredencoding(False), "mbcs", "utf-8", "gbk"):
        try:
            return data.decode(enc)
        except (UnicodeDecodeError, LookupError):
            continue
    return data.decode("utf-8", "replace")


def remove_junction(link_path: str) -> None:
    """仅删除联结/符号链接本身，绝不删除目标数据。"""
    link_path = os.path.abspath(link_path)
    if not os.path.lexists(link_path):
        raise ToolError(ErrorInfo("该链接已经不存在，可能已被删除。", raw=link_path))
    info = read_reparse(link_path)
    if not info or not (info.is_junction or info.is_symlink):
        raise ToolError(
            ErrorInfo(
                "安全校验未通过：该位置不是目录联结或符号链接，为避免误删真实数据，操作已拒绝。",
                raw=link_path,
            )
        )
    from .errors import humanize

    try:
        if info.is_junction:
            os.rmdir(link_path)
        else:
            try:
                os.rmdir(link_path)
            except OSError:
                os.unlink(link_path)
    except OSError as exc:
        raise ToolError(humanize(exc, context="断开联结失败")) from exc


def _probe_dir(path: str) -> str:
    """轻量检查目录是否存在，避免严格 stat 对可打开目录的误判。"""
    if _GetFileAttributesW(path) != INVALID_FILE_ATTRIBUTES:
        return "ok"
    err = ctypes.get_last_error()
    return "missing" if err in (ERROR_FILE_NOT_FOUND, ERROR_PATH_NOT_FOUND) else "denied"


def junction_state(link_path: str, target_path: str) -> str:
    """返回 ok / missing / target_missing / changed / denied。"""
    if not os.path.lexists(link_path):
        if _probe_dir(link_path) == "denied":
            return "denied"
        return "missing"
    info = read_reparse(link_path)
    if not info or not (info.is_junction or info.is_symlink):
        return "missing"
    link_state = _probe_dir(link_path)
    if link_state == "denied":
        return "denied"
    if link_state == "missing":
        return "target_missing"
    target_state = _probe_dir(target_path)
    if target_state == "denied":
        return "denied"
    if target_state == "missing":
        return "target_missing"
    if info.target and _norm(info.target) != _norm(target_path):
        return "changed"
    return "ok"


def iter_junctions(
    root: str,
    max_depth: int | None = None,
    cancel=None,
    skip: Callable[[str, int], str | None] | None = None,
    progress: Callable[[int, str], None] | None = None,
) -> Iterator[tuple[str, str | None]]:
    """遍历目录，产出 (联结路径, 目标路径)。max_depth 为 None 时遍历全部层级。

    不进入联结内部，也不跟随符号链接等其他重解析点，避免循环与云文件脱水。
    """
    root = os.path.abspath(root)
    if not os.path.isdir(root):
        return
    stack: list[tuple[str, int]] = [(root, 0)]
    scanned = 0
    while stack:
        current, depth = stack.pop()
        if cancel is not None and cancel.is_set():
            return
        scanned += 1
        if progress is not None and scanned % 200 == 0:
            progress(scanned, current)
        try:
            entries = list(os.scandir(current))
        except OSError:
            continue
        for entry in entries:
            if cancel is not None and cancel.is_set():
                return
            try:
                st = entry.stat(follow_symlinks=False)
            except OSError:
                continue
            attrs = getattr(st, "st_file_attributes", 0)
            if skip is not None and skip(entry.path, attrs):
                continue
            if attrs & FILE_ATTRIBUTE_REPARSE_POINT:
                tag = getattr(st, "st_reparse_tag", 0)
                is_link = tag == IO_REPARSE_TAG_MOUNT_POINT or (
                    tag == IO_REPARSE_TAG_SYMLINK and attrs & FILE_ATTRIBUTE_DIRECTORY
                )
                if is_link:
                    info = read_reparse(entry.path)
                    yield entry.path, (info.target if info else None)
                continue
            if attrs & FILE_ATTRIBUTE_DIRECTORY and (max_depth is None or depth < max_depth):
                stack.append((entry.path, depth + 1))