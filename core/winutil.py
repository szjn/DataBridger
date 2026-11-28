from __future__ import annotations

import ctypes
import os
import shutil
import sys
from ctypes import wintypes
from dataclasses import dataclass

_k32 = ctypes.WinDLL("kernel32", use_last_error=True)

_GetVolumeInformationW = _k32.GetVolumeInformationW
_GetVolumeInformationW.restype = wintypes.BOOL
_GetVolumeInformationW.argtypes = (
    wintypes.LPCWSTR,
    wintypes.LPWSTR,
    wintypes.DWORD,
    ctypes.POINTER(wintypes.DWORD),
    ctypes.POINTER(wintypes.DWORD),
    ctypes.POINTER(wintypes.DWORD),
    wintypes.LPWSTR,
    wintypes.DWORD,
)

_GetDiskFreeSpaceExW = _k32.GetDiskFreeSpaceExW
_GetDiskFreeSpaceExW.restype = wintypes.BOOL
_GetDiskFreeSpaceExW.argtypes = (
    wintypes.LPCWSTR,
    ctypes.POINTER(ctypes.c_ulonglong),
    ctypes.POINTER(ctypes.c_ulonglong),
    ctypes.POINTER(ctypes.c_ulonglong),
)


def volume_info(root: str) -> tuple[str, str]:
    """返回 (卷标, 文件系统名)，例如 ("系统", "NTFS")。失败返回 ("", "")。"""
    root = os.path.abspath(root)
    if not root.endswith("\\"):
        root += "\\"
    label_buf = ctypes.create_unicode_buffer(261)
    fs_buf = ctypes.create_unicode_buffer(261)
    serial = wintypes.DWORD()
    max_len = wintypes.DWORD()
    flags = wintypes.DWORD()
    ok = _GetVolumeInformationW(
        root,
        label_buf,
        len(label_buf),
        ctypes.byref(serial),
        ctypes.byref(max_len),
        ctypes.byref(flags),
        fs_buf,
        len(fs_buf),
    )
    if not ok:
        return "", ""
    return label_buf.value, fs_buf.value


def is_ntfs(root: str) -> bool:
    return volume_info(root)[1].upper().startswith("NTFS")


def free_space(path: str) -> int:
    try:
        return shutil.disk_usage(path).free
    except OSError:
        total_free = ctypes.c_ulonglong()
        if _GetDiskFreeSpaceExW(path, ctypes.byref(total_free), None, None):
            return int(total_free.value)
    return 0


def is_admin() -> bool:
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def relaunch_as_admin() -> bool:
    """以管理员身份重新启动本程序，返回是否成功发起 UAC 请求。"""
    try:
        if getattr(sys, "frozen", False):
            exe = sys.executable
            params = ""
            workdir = os.path.dirname(exe)
        else:
            python = sys.executable
            pythonw = os.path.join(os.path.dirname(python), "pythonw.exe")
            exe = pythonw if os.path.exists(pythonw) else python
            script = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "app.py")
            params = f'"{script}"'
            workdir = os.path.dirname(script)
        rc = ctypes.windll.shell32.ShellExecuteW(None, "runas", exe, params, workdir, 1)
        return int(rc) > 32
    except Exception:
        return False


def ext_path(path: str) -> str:
    """给超长绝对路径加 \\\\?\\ 前缀，避免 260 字符限制。"""
    p = os.path.abspath(path)
    if len(p) < 240:
        return p
    if p.startswith("\\\\?\\"):
        return p
    if p.startswith("\\\\"):
        return "\\\\?\\UNC\\" + p[2:]
    return "\\\\?\\" + p


def strip_ext_path(path: str) -> str:
    if path.startswith("\\\\?\\UNC\\"):
        return "\\\\" + path[8:]
    if path.startswith("\\\\?\\"):
        return path[4:]
    return path


@dataclass(frozen=True)
class ProcessUse:
    pid: int
    name: str
    path: str