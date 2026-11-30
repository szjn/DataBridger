from __future__ import annotations

import ctypes
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from ctypes import wintypes
from dataclasses import dataclass

import psutil

from .junction_service import get_junction_target, is_inside, is_junction, is_reparse_point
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

# AppData 下强制不可迁移的固定容器（相对用户主目录的路径段，小写比较）
APPDATA_BLOCKED_CONTAINERS = (
    (
        ("local", "temp"),
        "AppData\\Local\\Temp 是系统临时目录，内容由系统清理机制管理，迁移没有收益，请改用 Windows 磁盘清理或存储感知处理",
    ),
    (
        ("local", "microsoft"),
        "AppData\\Local\\Microsoft 包含 Windows/Edge 等系统组件数据，对物理路径敏感，更新时可能整目录替换，不支持迁移",
    ),
    (
        ("local", "packages"),
        "AppData\\Local\\Packages 是 Microsoft Store（UWP）应用的沙箱容器，应用会拒绝重解析点，迁移会导致应用损坏，不支持迁移",
    ),
)

# 上述容器中被放行的用户数据子树（Chromium 对缓存/配置目录的联结兼容性良好）
APPDATA_ALLOWED_SUBTREES = (
    ("local", "microsoft", "edge", "user data"),
)

# exe 扫描的深度与数量上限（启发式检查，超限时按“未发现”处理）
_EXE_SCAN_MAX_DEPTH = 3
_EXE_SCAN_MAX_ENTRIES = 30000
_EXE_SHALLOW_DEPTH = 2  # 浅层（≤2）出现 .exe 视为应用主程序；更深的 exe 多为数据目录捆绑的工具
_UNINSTALLER_PREFIX = "unins"  # unins000.exe / Uninst.exe / uninstall.exe 等卸载器前缀
_FILE_ATTRIBUTE_DIRECTORY = 0x10

FILE_ATTRIBUTE_HIDDEN = 0x2
FILE_ATTRIBUTE_SYSTEM = 0x4

_BLOCKLIST_NORMALIZED: list[str] | None = None
_USERS_ROOT_CACHE: dict[str, str | None] = {}


def _normalized_blocklist() -> list[str]:
    global _BLOCKLIST_NORMALIZED
    if _BLOCKLIST_NORMALIZED is None:
        _BLOCKLIST_NORMALIZED = [normalize(b) for b in BLOCKLIST]
    return _BLOCKLIST_NORMALIZED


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
    if home_n in _USERS_ROOT_CACHE:
        return _USERS_ROOT_CACHE[home_n]
    parent = os.path.dirname(home_n)
    result: str | None = None
    if os.path.basename(parent).lower() == "users":
        result = parent
    else:
        drive = os.environ.get("SystemDrive", "C:")
        try:
            result = normalize(drive + r"\Users")
        except (ValueError, OSError):
            result = None
    _USERS_ROOT_CACHE[home_n] = result
    return result


def file_attributes(path: str) -> int:
    try:
        return getattr(os.stat(path, follow_symlinks=False), "st_file_attributes", 0)
    except OSError:
        return 0


def is_hidden(path: str) -> bool:
    return bool(file_attributes(path) & FILE_ATTRIBUTE_HIDDEN)


def blocked_reason(path: str, home: str | None = None, attrs: int | None = None) -> str | None:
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
    for blocked, b in zip(BLOCKLIST, _normalized_blocklist()):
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
    container_reason = _appdata_container_reason(p, home_n)
    if container_reason:
        return container_reason
    if attrs is None:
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
    if _covers_allowed_subtree(p, home_n):
        # 放行子树自身/祖先/内部：存在可迁移内容（如 Edge\User Data）
        return True
    if _inside_blocked_appdata_container(p, home_n):
        # 强制拦截容器（Temp / Local\Microsoft / Local\Packages）内部整棵都不可迁移
        return False
    for b in _normalized_blocklist():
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
    for b in _normalized_blocklist():
        if p == b or p.startswith(b + "\\"):
            return "路径位于系统目录"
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


def _appdata_container_reason(p: str, home_n: str) -> str | None:
    """判断是否命中 AppData 下强制不可迁移的固定容器。"""
    try:
        rel = os.path.relpath(p, home_n)
    except ValueError:
        return None
    if not rel or rel.startswith(".."):
        return None
    parts = [part.lower() for part in rel.split("\\")]
    if len(parts) < 2 or parts[0] != "appdata":
        return None
    for segments in APPDATA_ALLOWED_SUBTREES:
        if parts[1 : len(segments) + 1] == list(segments):
            return None  # 放行的用户数据子树
    for segments, reason in APPDATA_BLOCKED_CONTAINERS:
        if parts[1 : len(segments) + 1] == list(segments):
            return reason
    return None


def _inside_blocked_appdata_container(p: str, home_n: str) -> bool:
    """路径是否位于强制拦截容器内部（比容器本身更深）。"""
    try:
        rel = os.path.relpath(p, home_n)
    except ValueError:
        return False
    if not rel or rel.startswith(".."):
        return False
    parts = [part.lower() for part in rel.split("\\")]
    if len(parts) < 2 or parts[0] != "appdata":
        return False
    for segments, _reason in APPDATA_BLOCKED_CONTAINERS:
        if len(parts) >= len(segments) + 2 and parts[1 : len(segments) + 1] == list(segments):
            # 位于拦截容器内部，但若覆盖了放行子树则不算“整棵不可迁移”
            return not _covers_allowed_subtree(p, home_n)
    return False


def _covers_allowed_subtree(p: str, home_n: str) -> bool:
    """路径与某个放行子树相交：是放行子树自身、其祖先，或位于其内部。"""
    try:
        rel = os.path.relpath(p, home_n)
    except ValueError:
        return False
    if not rel or rel.startswith(".."):
        return False
    parts = [part.lower() for part in rel.split("\\")]
    for segments in APPDATA_ALLOWED_SUBTREES:
        allowed_abs = ["appdata"] + list(segments)
        n = min(len(parts), len(allowed_abs))
        if parts[:n] == allowed_abs[:n]:
            return True
    return False


def _detect_installed_app(path: str) -> tuple[str, str] | None:
    """分层启发式：判断目录是否为安装的应用目录。

    命中规则（按优先级）：
    1. 任意深度（≤3）发现卸载器（unins*.exe 等）→ 安装目录铁证
    2. 浅层（≤2）发现任意 .exe → 应用主程序（含 Squirrel 版本化子目录布局）
    3. 仅深层 exe（如 extensions、node_modules 捆绑的工具）→ 数据目录，放行

    返回 ("uninstaller"|"exe", 命中路径)；未命中或超限时返回 None。
    """
    base_depth = path.rstrip("\\").count("\\")
    stack = [path]
    seen = 0
    while stack:
        try:
            with os.scandir(stack.pop()) as it:
                for entry in it:
                    seen += 1
                    if seen > _EXE_SCAN_MAX_ENTRIES:
                        return None
                    try:
                        st = entry.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    attrs = getattr(st, "st_file_attributes", 0)
                    if attrs & _FILE_ATTRIBUTE_REPARSE_POINT:
                        continue
                    if attrs & _FILE_ATTRIBUTE_DIRECTORY:
                        if entry.path.rstrip("\\").count("\\") - base_depth < _EXE_SCAN_MAX_DEPTH:
                            stack.append(entry.path)
                        continue
                    name = entry.name.lower()
                    if not name.endswith(".exe"):
                        continue
                    if name.startswith(_UNINSTALLER_PREFIX):
                        return ("uninstaller", entry.path)
                    depth = entry.path.rstrip("\\").count("\\") - base_depth
                    if depth <= _EXE_SHALLOW_DEPTH:
                        return ("exe", entry.path)
        except OSError:
            continue
    return None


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
    # 祖先目录是联结：源位于其他联结内部，会形成嵌套联结（还原时顺序依赖）
    ancestor = os.path.dirname(os.path.abspath(path))
    drive = os.path.splitdrive(ancestor)[0] + "\\"
    while ancestor and ancestor != drive and os.path.dirname(ancestor) != ancestor:
        if is_junction(ancestor):
            target = get_junction_target(ancestor)
            return CheckResult(
                False,
                f"父目录“{ancestor}”已是目录联结（→ {target or '未知'}），在内部再建联结会形成嵌套、"
                "还原时必须从最内层开始且可能卡住。请先还原父联结，或直接迁移父目录的整体内容",
                is_hidden=is_hidden(path),
            )
        ancestor = os.path.dirname(ancestor)
    app_hit = _detect_installed_app(path)
    if app_hit:
        kind, exe_path = app_hit
        if kind == "uninstaller":
            message = (
                f"该文件夹内包含卸载程序（{os.path.basename(exe_path)}），是安装的应用目录；"
                "卸载应用后原路径会变成无法断开的失效联结。请改为迁移其数据目录（如 AppData 下的用户数据）"
            )
        else:
            message = (
                f"该文件夹内包含可执行程序（{os.path.basename(exe_path)}），通常是安装的应用目录；"
                "应用的更新器和卸载器依赖物理位置，迁移后可能失效。请改为迁移其数据目录（如 AppData 下的用户数据）"
            )
        return CheckResult(False, message, is_hidden=is_hidden(path))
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