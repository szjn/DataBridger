from __future__ import annotations

import ctypes
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from ctypes import wintypes
from dataclasses import dataclass

import psutil

from .junction_service import is_inside, is_junction, is_reparse_point
from .winutil import ProcessUse, ext_path, is_ntfs

_k32 = ctypes.WinDLL("kernel32", use_last_error=True)
_CreateFileW = _k32.CreateFileW
_CreateFileW.restype = wintypes.HANDLE
_CreateFileW.argtypes = (
    wintypes.LPCWSTR,
    wintypes.DWORD,
    wintypes.DWORD,
    ctypes.c_void_p,
    wintypes.DWORD,
    wintypes.DWORD,
    wintypes.HANDLE,
)
_CloseHandle = _k32.CloseHandle
_CloseHandle.argtypes = (wintypes.HANDLE,)

_GENERIC_READ = 0x80000000
_OPEN_EXISTING = 3
_FILE_ATTRIBUTE_REPARSE_POINT = 0x400
_INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
_ERROR_SHARING_VIOLATION = 32
_ERROR_LOCK_VIOLATION = 33

BLOCKLIST = [
    r"C:\Windows",
    r"C:\Program Files",
    r"C:\Program Files (x86)",
    r"C:\ProgramData",
    r"C:\Users\Public",
    r"C:\Users\Default",
    r"C:\Documents and Settings",
    r"C:\Recovery",
    r"C:\PerfLogs",
    r"C:\$Recycle.Bin",
    r"C:\System Volume Information",
    r"C:\Boot",
    r"C:\EFI",
    r"C:\Config.Msi",
    r"C:\MSOCache",
]

BLOCKED_KEYWORDS = (
    "windowsapps",
    "winsxs",
    "driverstore",
    "system32",
    "syswow64",
    "system volume information",
    "$recycle.bin",
    "config.msi",
    "msocache",
    "documents and settings",
    "all users",
    "default user",
)

FILE_ATTRIBUTE_HIDDEN = 0x2
FILE_ATTRIBUTE_SYSTEM = 0x4


@dataclass
class CheckResult:
    ok: bool
    reason: str = ""
    is_hidden: bool = False


def normalize(path: str) -> str:
    p = os.path.normcase(os.path.abspath(os.path.normpath(path)))
    return p.rstrip("\\") or p


def is_drive_root(path: str) -> bool:
    path = os.path.abspath(path)
    drive, rest = os.path.splitdrive(path)
    return bool(drive) and rest.strip("\\") == ""


def _home() -> str:
    return os.environ.get("USERPROFILE") or os.path.expanduser("~")


def _users_root(home_n: str) -> str | None:
    parent = os.path.dirname(home_n)
    if os.path.basename(parent).lower() == "users":
        return parent
    drive = os.environ.get("SystemDrive", "C:")
    try:
        candidate = normalize(drive + r"\Users")
    except (ValueError, OSError):
        return None
    return candidate


def file_attributes(path: str) -> int:
    try:
        return getattr(os.stat(path, follow_symlinks=False), "st_file_attributes", 0)
    except OSError:
        return 0


def is_hidden(path: str) -> bool:
    return bool(file_attributes(path) & FILE_ATTRIBUTE_HIDDEN)


def blocked_reason(path: str, home: str | None = None) -> str | None:
    """如果是系统受保护目录，返回拒绝原因；否则返回 None。"""
    if not path:
        return "路径为空"
    try:
        p = normalize(path)
    except (ValueError, OSError):
        return "路径格式不正确"
    home_n = normalize(home or _home())
    if is_drive_root(p):
        return "不允许迁移整个磁盘根目录，请选择具体的文件夹"
    if p == home_n:
        return "不允许迁移用户主目录本身，请选择它下面的子文件夹"
    for blocked in BLOCKLIST:
        b = normalize(blocked)
        if p == b or p.startswith(b + "\\"):
            return f"“{blocked}”是系统受保护目录，为保护系统安全，不支持迁移"
    parts = p.split("\\")
    for part in parts:
        if part.lower() in BLOCKED_KEYWORDS:
            return "该路径包含系统关键目录（如 WindowsApps / WinSxS / driverstore），不支持迁移"
    users_root = _users_root(home_n)
    if users_root:
        if p == users_root:
            return "不允许迁移整个用户目录，请进入某个用户目录，选择桌面、文档、下载等具体文件夹"
        if os.path.dirname(p) == users_root:
            return "不允许迁移用户配置文件目录本身，请进入其中选择具体的数据文件夹"
        try:
            rel = os.path.relpath(p, users_root)
        except ValueError:
            rel = ""
        if rel and not rel.startswith(".."):
            parts = rel.split("\\")
            if len(parts) >= 2 and parts[1].lower() == "appdata":
                if len(parts) == 2 or (
                    len(parts) == 3 and parts[2].lower() in ("local", "roaming", "locallow")
                ):
                    return "不允许迁移整个 AppData 或 Local/Roaming 数据容器，请进入其中选择具体的应用文件夹或缓存目录"
    attrs = file_attributes(path)
    if attrs & FILE_ATTRIBUTE_SYSTEM:
        return "该文件夹带有“系统”属性，为保护系统安全，不支持迁移"
    return None


def has_migratable_descendant(path: str, home: str | None = None) -> bool:
    """按路径规则判断受限目录内部是否可能存在可迁移的子文件夹（不扫描磁盘）。"""
    if not path:
        return False
    try:
        p = normalize(path)
    except (ValueError, OSError):
        return False
    home_n = normalize(home or _home())
    if is_drive_root(p) or p == home_n:
        return True
    for blocked in BLOCKLIST:
        b = normalize(blocked)
        if p == b or p.startswith(b + "\\"):
            return False
    for part in p.split("\\"):
        if part.lower() in BLOCKED_KEYWORDS:
            return False
    users_root = _users_root(home_n)
    if users_root:
        if p == users_root:
            return True
        if os.path.dirname(p) == users_root:
            return True
        try:
            rel = os.path.relpath(p, users_root)
        except ValueError:
            rel = ""
        if rel and not rel.startswith(".."):
            parts = rel.split("\\")
            if len(parts) >= 2 and parts[1].lower() == "appdata":
                if len(parts) == 2 or (
                    len(parts) == 3 and parts[2].lower() in ("local", "roaming", "locallow")
                ):
                    return True
    return False


def scan_blocked_reason(path: str, attrs: int | None = None) -> str | None:
    """扫描联结时的系统目录过滤：不涉及磁盘根和用户主目录本身。"""
    if not path:
        return "路径为空"
    try:
        p = normalize(path)
    except (ValueError, OSError):
        return "路径格式不正确"
    for blocked in BLOCKLIST:
        b = normalize(blocked)
        if p == b or p.startswith(b + "\\"):
            return f"“{blocked}”属于系统目录"
    for part in p.split("\\"):
        if part.lower() in BLOCKED_KEYWORDS:
            return "路径包含系统关键目录"
    if attrs is None:
        attrs = file_attributes(path)
    if attrs & FILE_ATTRIBUTE_SYSTEM:
        return "该文件夹带有“系统”属性"
    return None


def scan_root_blocked_reason(path: str) -> str | None:
    """扫描根目录过滤：整盘根目录允许作为扫描起点（其系统属性不代表系统目录）。"""
    if not path:
        return "路径为空"
    try:
        if is_drive_root(path):
            return None
    except (ValueError, OSError):
        pass
    return scan_blocked_reason(path)


def check_source(path: str, home: str | None = None, require_size: bool = False) -> CheckResult:
    if not path:
        return CheckResult(False, "没有选择文件夹")
    path = os.path.abspath(path)
    if not os.path.exists(path):
        return CheckResult(False, "文件夹不存在，可能已被移动或删除")
    if not os.path.isdir(path):
        return CheckResult(False, "所选位置不是文件夹")
    if is_junction(path):
        return CheckResult(False, "该文件夹已经是目录联结，不能对联结再次建立联结")
    if is_reparse_point(path):
        return CheckResult(False, "该位置是符号链接或其他重解析点，不支持作为迁移源")
    reason = blocked_reason(path, home)
    if reason:
        return CheckResult(False, reason, is_hidden=is_hidden(path))
    return CheckResult(True, "", is_hidden=is_hidden(path))


def check_target(source: str, target: str) -> CheckResult:
    if not target:
        return CheckResult(False, "没有选择目标位置")
    source = os.path.abspath(source)
    target = os.path.abspath(target)
    if normalize(source) == normalize(target):
        return CheckResult(False, "目标位置不能与原位置相同")
    if is_inside(target, source):
        return CheckResult(False, "目标位置不能放在原文件夹内部（否则会形成循环）")
    if is_inside(source, target):
        return CheckResult(False, "目标位置不能是原文件夹的上级目录")
    if is_drive_root(target):
        return CheckResult(False, "目标位置不能是磁盘根目录")
    if os.path.lexists(target):
        if is_reparse_point(target):
            return CheckResult(False, "目标位置已存在一个联结/链接，请换一个位置")
        if not os.path.isdir(target):
            return CheckResult(False, "目标位置已存在同名文件，请换一个位置")
    drive = os.path.splitdrive(target)[0]
    if not drive:
        return CheckResult(False, "目标路径无效")
    if not os.path.isdir(drive + "\\"):
        return CheckResult(False, "目标磁盘不存在或未连接")
    if not is_ntfs(drive + "\\"):
        return CheckResult(False, "目标磁盘不是 NTFS 格式，目录联结只能创建在 NTFS 磁盘上")

    # 防循环链：目标祖先中若存在指回源目录的联结，则拒绝
    ancestor = os.path.dirname(target)
    while ancestor and ancestor != os.path.dirname(ancestor):
        if is_junction(ancestor):
            from .junction_service import read_reparse

            info = read_reparse(ancestor)
            if info and info.target and (
                normalize(info.target) == normalize(source) or is_inside(info.target, source)
            ):
                return CheckResult(False, "目标位置的上级目录中存在指回原文件夹的联结，可能形成循环，已拒绝")
        ancestor = os.path.dirname(ancestor)
    return CheckResult(True)


def _is_file_locked(path: str) -> bool:
    handle = _CreateFileW(ext_path(path), _GENERIC_READ, 0, None, _OPEN_EXISTING, 0, None)
    if handle == _INVALID_HANDLE_VALUE or handle == -1:
        err = ctypes.get_last_error()
        return err in (_ERROR_SHARING_VIOLATION, _ERROR_LOCK_VIOLATION)
    _CloseHandle(handle)
    return False


def _probe_folder_locks(folder: str, limit: int = 6000, budget_sec: float = 2.0) -> tuple[str | None, bool]:
    """逐文件以独占方式打开，探测是否有程序占用。

    返回 (被占用的文件, 是否扫描完整)。完整且无锁时可确定目录未被占用；
    否则（文件太多或超时）由调用方决定是否再做全进程扫描。
    """
    started = time.perf_counter()
    checked = 0
    stack = [folder]
    while stack:
        if checked >= limit or time.perf_counter() - started > budget_sec:
            return None, False
        current = stack.pop()
        try:
            with os.scandir(current) as iterator:
                for entry in iterator:
                    if checked >= limit or time.perf_counter() - started > budget_sec:
                        return None, False
                    try:
                        stat_info = entry.stat(follow_symlinks=False)
                        if getattr(stat_info, "st_file_attributes", 0) & _FILE_ATTRIBUTE_REPARSE_POINT:
                            continue
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(entry.path)
                            continue
                        if not entry.is_file(follow_symlinks=False):
                            continue
                        if _is_file_locked(entry.path):
                            return entry.path, True
                        checked += 1
                    except OSError:
                        continue
        except OSError:
            continue
    return None, True


def _matches_folder(proc, folder_n: str) -> list[ProcessUse]:
    try:
        pid = int(proc.info.get("pid") or 0)
        if not pid or pid in (0, 4):
            return []
        name = proc.info.get("name") or "未知程序"
        for handle in proc.open_files():
            # open_files 返回绝对路径，这里只需轻量比较，避免全进程扫描时 GIL 争抢拖慢界面
            fp = os.path.normcase(handle.path).rstrip("\\")
            if fp == folder_n or fp.startswith(folder_n + "\\"):
                return [ProcessUse(pid=pid, name=name, path=handle.path)]
    except (psutil.AccessDenied, psutil.NoSuchProcess, psutil.ZombieProcess, OSError, ValueError):
        return []
    return []


def find_processes_using(folder: str, exclude_pids: set[int] | None = None) -> list[ProcessUse]:
    """找出打开了 folder 内文件的进程（先快速探测，必要时再全进程扫描）。"""
    locked_file, conclusive = _probe_folder_locks(folder)
    if conclusive and not locked_file:
        return []
    if locked_file:
        # 杀毒/索引服务可能短暂持有句柄，稍等后复核，避免误报和高开销扫描
        time.sleep(0.15)
        if not _is_file_locked(locked_file):
            return []
    folder_n = normalize(folder)
    exclude = set(exclude_pids or ())
    exclude.add(os.getpid())
    matches = None
    if sys.platform == "win32":
        matches = _scan_process_matches_isolated(folder_n, exclude)
    if matches is None:
        # 子进程不可用时退回本进程扫描（会短暂占用界面线程）
        matches = _scan_process_matches(folder_n, exclude)
    found = [ProcessUse(pid=pid, name=name, path=path) for pid, name, path in matches]
    if not found and locked_file and _is_file_locked(locked_file):
        found.append(ProcessUse(pid=0, name="其他程序", path=locked_file))
    return found


def _scan_process_matches(folder_n: str, exclude: set[int]) -> list[tuple[int, str, str]]:
    try:
        processes = [
            proc
            for proc in psutil.process_iter(["pid", "name"])
            if proc.info.get("pid") not in exclude
        ]
    except (psutil.Error, OSError):
        processes = []
    if not processes:
        return []
    workers = min(6, max(3, len(processes)))
    found: list[tuple[int, str, str]] = []
    seen: set[tuple[int, str]] = set()
    with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="db-proc") as pool:
        for matches in pool.map(lambda proc: _matches_folder(proc, folder_n), processes):
            for item in matches:
                key = (item.pid, item.name)
                if key not in seen:
                    seen.add(key)
                    found.append((item.pid, item.name, item.path))
    return found


def _scan_entry(folder_n: str, exclude: set[int], conn) -> None:
    try:
        result = _scan_process_matches(folder_n, exclude)
    except Exception:  # noqa: BLE001
        result = None
    try:
        conn.send(result)
    except (BrokenPipeError, OSError):
        pass
    finally:
        conn.close()


def _scan_process_matches_isolated(
    folder_n: str, exclude: set[int], timeout: float = 60.0
) -> list[tuple[int, str, str]] | None:
    """在子进程里做全进程句柄扫描。

    psutil 枚举句柄时会在本进程长时间持有 GIL，扫描期间界面动画会掉到个位数帧率；
    放到独立进程后界面不受影响。子进程不可用时返回 None，由调用方退回本进程扫描。
    """
    import multiprocessing

    try:
        ctx = multiprocessing.get_context("spawn")
        parent_conn, child_conn = ctx.Pipe(duplex=False)
        proc = ctx.Process(target=_scan_entry, args=(folder_n, set(exclude), child_conn), daemon=True)
    except (ValueError, OSError, RuntimeError):
        return None
    try:
        proc.start()
    except (OSError, RuntimeError):
        child_conn.close()
        parent_conn.close()
        return None
    child_conn.close()
    try:
        if not parent_conn.poll(timeout):
            return None
        result = parent_conn.recv()
    except (EOFError, OSError):
        return None
    finally:
        parent_conn.close()
        proc.join(0.5)
        if proc.is_alive():
            proc.terminate()
            proc.join(1.0)
    return result if isinstance(result, list) else None


def blocked_by_attributes_only(path: str) -> str | None:
    attrs = file_attributes(path)
    if attrs & FILE_ATTRIBUTE_SYSTEM:
        return "系统属性目录"
    return None