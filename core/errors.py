from __future__ import annotations

from dataclasses import dataclass

# 系统错误码 -> 大白话解释
_ERROR_TEXT = {
    2: "找不到文件或文件夹（可能已被移动或删除）",
    3: "找不到路径（文件夹可能不存在）",
    5: "没有权限访问，请关闭占用程序，或尝试以管理员身份运行本工具",
    19: "磁盘被写保护，无法写入",
    32: "文件夹正被其他程序占用，请先关闭相关程序（如微信、QQ、浏览器、游戏）后重试",
    39: "磁盘空间不足",
    112: "磁盘空间不足",
    145: "文件夹不为空，无法直接删除",
    183: "目标位置已经存在同名文件夹或文件",
    206: "路径太长，超出了系统限制",
    267: "目标路径无效（磁盘可能不存在或已拔出）",
    225: "文件被系统安全策略拦截",
    1231: "网络位置不可用",
    1314: "此操作需要管理员权限，请右键选择“以管理员身份运行”",
    1392: "文件或目录已损坏",
    5_005: "没有权限访问该目录",
}


@dataclass
class ErrorInfo:
    message: str
    code: int | None = None
    raw: str | None = None

    def details(self) -> str:
        parts = []
        if self.code is not None:
            parts.append(f"错误码：{self.code}")
        if self.raw:
            parts.append(f"原始信息：\n{self.raw}")
        return "\n".join(parts) if parts else "（无更多信息）"


class ToolError(RuntimeError):
    """带小白化文案的业务异常。"""

    def __init__(self, info: ErrorInfo):
        super().__init__(info.message)
        self.info = info


class CancelledError(RuntimeError):
    pass


def _extract_code(exc: BaseException) -> int | None:
    for attr in ("winerror", "errno"):
        code = getattr(exc, attr, None)
        if isinstance(code, int) and code:
            return code
    return None


def humanize(exc: BaseException | int | None, raw: str | None = None, context: str = "") -> ErrorInfo:
    code: int | None = None
    message = ""
    details = raw
    if isinstance(exc, int):
        code = exc
    elif isinstance(exc, BaseException):
        code = _extract_code(exc)
        message = str(exc) or exc.__class__.__name__
        if details is None and not isinstance(exc, (OSError,)):
            details = message
    elif raw:
        details = raw

    text = _ERROR_TEXT.get(code or 0)
    if not text:
        if isinstance(exc, OSError) and exc.strerror:
            text = exc.strerror
        elif isinstance(exc, PermissionError):
            text = _ERROR_TEXT[5]
        elif isinstance(exc, FileNotFoundError):
            text = _ERROR_TEXT[2]
        elif message:
            text = message
        else:
            text = "操作失败，原因未知"

    if context:
        text = f"{context}：{text}"
    return ErrorInfo(message=text, code=code, raw=details)


def humanize_processes(processes: list[tuple[int, str]]) -> str:
    names = []
    for pid, name in processes:
        label = f"{name} (PID {pid})"
        if label not in names:
            names.append(label)
    return "、".join(names)