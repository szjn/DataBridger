from __future__ import annotations

import html
import os
import time

from PySide6.QtCore import QEvent, QSize, Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QMessageBox,
    QProgressBar,
    QRadioButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QTextBrowser,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from core.errors import ErrorInfo
from core.folder_scanner import human_size
from core.junction_service import read_reparse
from core.paths import data_dir
from core.winutil import free_space, is_admin, relaunch_as_admin
from .theme import BAD, GOOD, WARN, make_action_icon
from .widgets import Card, configure_table, make_button, muted_label

_LEVEL_ICONS = {
    "error": ("❌", BAD),
    "warning": ("⚠", WARN),
    "info": ("ℹ", "#2F6BFF"),
    "success": ("✅", GOOD),
}


class MessageDialog(QDialog):
    def __init__(
        self,
        parent: QWidget | None,
        title: str,
        message: str,
        details: str = "",
        level: str = "info",
        offer_elevate: bool = False,
    ):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setMinimumWidth(520)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 20, 22, 18)
        layout.setSpacing(12)

        head = QHBoxLayout()
        icon, color = _LEVEL_ICONS.get(level, _LEVEL_ICONS["info"])
        icon_label = QLabel(icon)
        icon_label.setStyleSheet(f"font-size:22pt; color:{color};")
        head.addWidget(icon_label, 0, Qt.AlignTop)
        text_box = QVBoxLayout()
        text_box.setSpacing(6)
        title_label = QLabel(title)
        f = title_label.font()
        f.setPointSize(13)
        f.setBold(True)
        title_label.setFont(f)
        text_box.addWidget(title_label)
        msg = QLabel(message)
        msg.setWordWrap(True)
        msg.setAlignment(Qt.AlignLeft | Qt.AlignTop)
        msg.setTextInteractionFlags(Qt.TextSelectableByMouse)
        msg.setStyleSheet("font-size:10.5pt; line-height:150%;")
        text_box.addWidget(msg)
        head.addLayout(text_box, 1)
        layout.addLayout(head)

        self.details_edit = QTextEdit()
        self.details_edit.setReadOnly(True)
        self.details_edit.setPlainText(details)
        self.details_edit.setFixedHeight(150)
        self.details_edit.hide()
        toggle = make_button("显示原始错误/详细信息", "ghost")
        toggle.setProperty("role", "small")
        toggle.hide()
        if details:
            toggle.show()
            toggle.clicked.connect(lambda: self._toggle_details(toggle))
        layout.addWidget(toggle)
        layout.addWidget(self.details_edit)

        buttons = QHBoxLayout()
        if details:
            copy_btn = make_button("复制详情", "ghost")
            copy_btn.clicked.connect(lambda: self._copy(details))
            buttons.addWidget(copy_btn)
        buttons.addStretch(1)
        if offer_elevate and not is_admin():
            elevate = make_button("以管理员身份重启", "ghost")
            elevate.clicked.connect(self._elevate)
            buttons.addWidget(elevate)
        close = make_button("知道了", "primary")
        close.clicked.connect(self.accept)
        buttons.addWidget(close)
        layout.addLayout(buttons)

    def _toggle_details(self, toggle) -> None:
        show = not self.details_edit.isVisible()
        self.details_edit.setVisible(show)
        toggle.setText("隐藏原始错误/详细信息" if show else "显示原始错误/详细信息")
        layout = self.layout()
        if layout is not None:
            layout.activate()
        # 收起/展开后把窗口高度收回贴合内容，避免窗口不缩小导致下方控件被拉伸、文字跳动
        self.resize(self.width(), max(self.minimumSizeHint().height(), self.sizeHint().height()))

    def _copy(self, text: str) -> None:
        from PySide6.QtWidgets import QApplication

        QApplication.clipboard().setText(text)

    def _elevate(self) -> None:
        if relaunch_as_admin():
            QMessageBox.information(
                self,
                "已发起提权请求",
                "请在弹出的用户账户控制（UAC）窗口中点击“是”。\n新窗口打开后，可以关闭当前窗口。",
            )
            self.accept()
        else:
            QMessageBox.warning(self, "无法提权", "提权请求未成功，请手动右键程序选择“以管理员身份运行”。")


def show_error(parent, title: str, info: ErrorInfo | str, details: str = "", elevate: bool = False) -> None:
    if isinstance(info, ErrorInfo):
        message = info.message
        raw = info.details()
        extra = details
        if extra:
            raw += "\n\n" + extra
        code = info.code
    else:
        message = str(info)
        raw = details
        code = None
    dialog = MessageDialog(
        parent,
        title,
        message,
        raw,
        "error",
        offer_elevate=elevate or code in (5, 1314),
    )
    dialog.exec()


def show_info(parent, title: str, message: str, details: str = "", level: str = "info") -> None:
    MessageDialog(parent, title, message, details, level).exec()


def ask_confirm(
    parent,
    title: str,
    message: str,
    ok_text: str = "确定",
    cancel_text: str = "取消",
    danger: bool = False,
) -> bool:
    box = QMessageBox(parent)
    box.setWindowTitle(title)
    box.setIcon(QMessageBox.Warning if danger else QMessageBox.Question)
    box.setText(message)
    box.setStandardButtons(QMessageBox.Ok | QMessageBox.Cancel)
    ok = box.button(QMessageBox.Ok)
    cancel = box.button(QMessageBox.Cancel)
    ok.setText(ok_text)
    cancel.setText(cancel_text)
    ok.setIcon(
        make_action_icon(
            "trash" if danger else "check",
            "#B91C1C" if danger else "#475569",
            48,
        )
    )
    cancel.setIcon(make_action_icon("close", "#475569", 48))
    ok.setIconSize(QSize(14, 14))
    cancel.setIconSize(QSize(14, 14))
    if danger:
        ok.setProperty("role", "danger")
        box.setDefaultButton(cancel)
    box.setTextInteractionFlags(Qt.TextSelectableByMouse)
    return box.exec() == QMessageBox.Ok


class RemoveJunctionDialog(QDialog):
    MODE_RESTORE = "restore"
    MODE_DISCONNECT = "disconnect"
    MODE_DELETE = "delete"

    def __init__(
        self,
        parent,
        link_path: str,
        target_path: str,
        size_bytes: int | None = None,
    ):
        super().__init__(parent)
        self.link_path = link_path
        self.target_path = target_path
        self._size_bytes = size_bytes
        self._restore_blocked = False
        self.setWindowTitle("断开联结")
        self.setMinimumWidth(680)
        self.setWindowFlag(Qt.WindowContextHelpButtonHint, False)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 16)
        layout.setSpacing(12)

        card = Card()
        card.body.setContentsMargins(20, 18, 20, 16)
        card.body.setSpacing(10)
        head = QHBoxLayout()
        head.setSpacing(14)
        head.addWidget(_dialog_badge("refresh", GOOD, "#F0FDF4"), 0, Qt.AlignTop)
        title_box = QVBoxLayout()
        title_box.setSpacing(4)
        title = QLabel("断开这个‘传送门’？")
        title.setObjectName("SectionTitle")
        title_box.addWidget(title)
        title_box.addWidget(muted_label("默认会把真实数据安全还原到原路径，应用可以继续正常使用。"))
        head.addLayout(title_box, 1)
        card.body.addLayout(head)

        info = QLabel(
            "推荐“还原数据”：程序会先复制到临时目录并校验完整性，确认无误后才移除联结、恢复原路径。"
        )
        info.setWordWrap(True)
        info.setStyleSheet(
            f"color:{GOOD}; background:#F0FDF4; border:1px solid #BBF7D0;"
            "border-radius:8px; padding:8px 12px;"
        )
        card.body.addWidget(info)

        paths = Card()
        link_label = QLabel(f"<b>源路径（应用使用）：</b>{html.escape(link_path)}")
        link_label.setWordWrap(True)
        link_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        target_label = QLabel(f"<b>真实路径（当前数据）：</b>{html.escape(target_path)}")
        target_label.setWordWrap(True)
        target_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        paths.body.addWidget(link_label)
        paths.body.addWidget(target_label)
        parent_dir = os.path.dirname(os.path.abspath(link_path))
        free = free_space(parent_dir) if os.path.isdir(parent_dir) else 0
        size_text = "将在还原时自动统计" if size_bytes is None else human_size(size_bytes)
        free_text = human_size(free) if free else "未知"
        self.space_label = muted_label(f"数据大小：{size_text}    源磁盘可用空间：{free_text}")
        if size_bytes is not None and free and size_bytes > free:
            self._restore_blocked = True
            self.space_label.setStyleSheet(f"color:{BAD}; font-weight:600;")
            self.space_label.setText(
                f"数据大小：{size_text}    源磁盘可用空间：{free_text}（空间不足，无法还原）"
            )
        paths.body.addWidget(self.space_label)
        card.body.addWidget(paths)

        mode_card = Card()
        mode_title = QLabel("断开后如何处理原路径和数据")
        mode_title.setObjectName("SectionTitle")
        mode_card.body.addWidget(mode_title)

        self.restore_radio = QRadioButton("还原数据到原位置（推荐）")
        self.disconnect_radio = QRadioButton("仅断开联结，不还原数据")
        self.delete_radio = QRadioButton("断开并删除真实数据（危险）")
        self.restore_radio.setChecked(True)
        self.group = QButtonGroup(self)
        self.group.setExclusive(True)
        for radio in (self.restore_radio, self.disconnect_radio, self.delete_radio):
            self.group.addButton(radio)
            mode_card.body.addWidget(radio)
        self.restore_radio.setToolTip("数据会先复制并校验，再放回原路径；应用继续正常使用")
        self.disconnect_radio.setToolTip("原路径会消失，真实数据仍保留在真实路径")
        self.delete_radio.setToolTip("永久删除真实数据，无法恢复")

        self.mode_hint = QLabel("")
        self.mode_hint.setWordWrap(True)
        self.mode_hint.setTextInteractionFlags(Qt.TextSelectableByMouse)
        mode_card.body.addWidget(self.mode_hint)

        self.delete_box = QWidget()
        delete_layout = QVBoxLayout(self.delete_box)
        delete_layout.setContentsMargins(0, 0, 0, 0)
        delete_layout.setSpacing(8)
        warning = QLabel(
            "真实路径中的文件夹和所有文件都会被永久删除，无法通过回收站恢复。"
        )
        warning.setWordWrap(True)
        warning.setObjectName("ErrorText")
        delete_layout.addWidget(warning)
        delete_layout.addWidget(muted_label("点击“断开并删除真实数据”后还会弹出确认框，请再确认一次。"))
        self.delete_box.hide()
        mode_card.body.addWidget(self.delete_box)
        card.body.addWidget(mode_card)
        layout.addWidget(card)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        cancel = make_button("取消")
        cancel.clicked.connect(self.reject)
        buttons.addWidget(cancel)
        self.ok = make_button("还原并断开", "primary", icon="restore")
        self.ok.setIconSize(QSize(15, 15))
        self.ok.clicked.connect(self._on_ok)
        buttons.addWidget(self.ok)
        layout.addLayout(buttons)

        for radio in (self.restore_radio, self.disconnect_radio, self.delete_radio):
            radio.toggled.connect(lambda checked: checked and self._update_mode())
        self._update_mode()

    @property
    def mode(self) -> str:
        if self.disconnect_radio.isChecked():
            return self.MODE_DISCONNECT
        if self.delete_radio.isChecked():
            return self.MODE_DELETE
        return self.MODE_RESTORE

    @property
    def delete_target(self) -> bool:
        return self.mode == self.MODE_DELETE

    def _set_ok_role(self, role: str) -> None:
        self.ok.setProperty("role", role)
        self.ok.style().unpolish(self.ok)
        self.ok.style().polish(self.ok)

    def _update_mode(self) -> None:
        mode = self.mode
        self.delete_box.setVisible(mode == self.MODE_DELETE)
        if mode == self.MODE_RESTORE:
            self._set_ok_role("primary")
            self.ok.setText("还原并断开")
            self.ok.setIcon(make_action_icon("restore", "#FFFFFF", 48))
            self.ok.setIconSize(QSize(15, 15))
            if self._restore_blocked:
                color, bg, border = BAD, "#FEF2F2", "#FECACA"
                text = (
                    "源磁盘可用空间不足，暂时不能还原。请取消后释放空间再重试；"
                    "也可以选择“仅断开联结”，但依赖原路径的应用可能无法使用。"
                )
            else:
                color, bg, border = GOOD, "#F0FDF4", "#BBF7D0"
                text = (
                    "断开后应用仍会在原路径找到数据。程序会先复制并校验，"
                    "再把数据放回原路径，最后清理真实路径上的副本。"
                )
        elif mode == self.MODE_DISCONNECT:
            self._set_ok_role("warnsoft")
            self.ok.setText("仅断开联结")
            self.ok.setIcon(make_action_icon("unlink", "#B45309", 48))
            self.ok.setIconSize(QSize(15, 15))
            color, bg, border = WARN, "#FFF7ED", "#FED7AA"
            text = (
                "注意：原路径会消失，真实数据只留在真实路径。"
                "依赖原路径的应用会找不到数据。仅适合你确定要手动搬走数据的情况。"
            )
        else:
            self._set_ok_role("danger")
            self.ok.setText("断开并删除真实数据")
            self.ok.setIcon(make_action_icon("trash", "#B91C1C", 48))
            self.ok.setIconSize(QSize(15, 15))
            color, bg, border = BAD, "#FEF2F2", "#FECACA"
            text = "危险：真实数据和联结都会被永久删除，无法恢复。"
        self.mode_hint.setText(text)
        self.mode_hint.setStyleSheet(
            f"color:{color}; background:{bg}; border:1px solid {border};"
            "border-radius:8px; padding:9px 12px;"
        )
        self._validate()

    def _validate(self) -> None:
        if self.mode == self.MODE_RESTORE:
            self.ok.setEnabled(not self._restore_blocked)
        else:
            self.ok.setEnabled(True)

    def _on_ok(self) -> None:
        if self.mode == self.MODE_DELETE:
            confirmed = ask_confirm(
                self,
                "再次确认删除",
                f"确定永久删除“{self.link_path}”对应的真实数据吗？\n\n"
                f"真实路径：{self.target_path}\n\n此操作无法恢复。",
                ok_text="永久删除",
                cancel_text="取消",
                danger=True,
            )
            if not confirmed:
                return
        self.accept()


class SettingsDialog(QDialog):
    def __init__(self, parent, config):
        super().__init__(parent)
        self.config = config
        self.setWindowTitle("设置")
        self.setMinimumWidth(560)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 20, 22, 18)
        layout.setSpacing(14)
        title = QLabel("设置")
        f = title.font()
        f.setPointSize(13)
        f.setBold(True)
        title.setFont(f)
        layout.addWidget(title)

        card = Card()
        self.read_only = QCheckBox("只读模式（禁止迁移与断开联结，只能查看）")
        self.read_only.setChecked(config.read_only)
        card.body.addWidget(self.read_only)
        card.body.addWidget(muted_label("适合给家人或同事演示时开启，防止误操作。"))
        layout.addWidget(card)

        log_card = Card()
        head = QLabel("操作日志保留策略")
        head.setObjectName("SectionTitle")
        log_card.body.addWidget(head)
        row1 = QHBoxLayout()
        row1.addWidget(QLabel("保留天数"))
        self.days = QSpinBox()
        self.days.setRange(1, 3650)
        self.days.setValue(config.log_retention_days)
        row1.addWidget(self.days)
        row1.addSpacing(20)
        row1.addWidget(QLabel("最多保留条数"))
        self.max_entries = QSpinBox()
        self.max_entries.setRange(50, 100000)
        self.max_entries.setSingleStep(100)
        self.max_entries.setValue(config.log_max_entries)
        row1.addWidget(self.max_entries)
        row1.addStretch(1)
        log_card.body.addLayout(row1)
        log_card.body.addWidget(muted_label("超出限制时自动清理最旧的记录；日志页面也提供整体清空按钮。"))
        layout.addWidget(log_card)

        data_card = Card()
        data_card.body.addWidget(QLabel("数据目录"))
        path_row = QHBoxLayout()
        path_edit = QLineEdit(str(data_dir()))
        path_edit.setReadOnly(True)
        path_row.addWidget(path_edit, 1)
        open_btn = make_button("打开", "ghost", icon="folder-open")
        open_btn.clicked.connect(lambda: os.startfile(str(data_dir())))
        path_row.addWidget(open_btn)
        data_card.body.addLayout(path_row)
        data_card.body.addWidget(muted_label("联结台账、操作日志与设置都保存在这里。"))
        layout.addWidget(data_card)

        layout.addStretch(1)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        cancel = make_button("取消")
        cancel.clicked.connect(self.reject)
        buttons.addWidget(cancel)
        save = make_button("保存设置", "primary")
        save.clicked.connect(self.accept)
        buttons.addWidget(save)
        layout.addLayout(buttons)

    def values(self) -> dict:
        return {
            "read_only": self.read_only.isChecked(),
            "log_retention_days": self.days.value(),
            "log_max_entries": self.max_entries.value(),
        }


class AboutDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("使用说明")
        self.resize(700, 600)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 16)
        layout.setSpacing(10)
        browser = QTextBrowser()
        browser.setOpenExternalLinks(False)
        browser.setHtml(
            """
            <div style="font-family:'Microsoft YaHei UI'; font-size:10.5pt; color:#1F2937; line-height:160%;">
            <h2 style="color:#1E4FD6;">Data Bridger · 目录联结管理器</h2>
            <p><b>目录联结（Junction）是什么？</b><br>
            可以把它理解成给文件夹装了一个“传送门”：原位置的文件夹看起来还在，
            但程序实际读取和写入的，是另一个磁盘上的真实文件夹。程序毫无察觉，C 盘空间却被释放了。</p>
            <h3>迁移是怎么做的？</h3>
            <p>先把文件完整复制到新磁盘 → 校验文件数量和大小 → 删除原文件夹 → 在原位置创建“传送门”。
            整个过程采用临时文件夹和任务记录，断电或崩溃后可以恢复，不会出现“文件搬了一半”的状态。</p>
            <h3>三个页面</h3>
            <ul>
              <li><b>文件夹浏览：</b>查看磁盘空间和文件夹大小，勾选后点“为所选建立联结”进入迁移向导。</li>
              <li><b>联结管理：</b>查看已建立的传送门，打开真实位置，或一键断开（不会删真实数据）。</li>
              <li><b>操作日志：</b>查看每次迁移/创建/断开的成功或失败原因，可筛选和导出。</li>
            </ul>
            <h3>安全规则（重要）</h3>
            <ul>
              <li>迁移后<b>不要手动删除原位置的文件夹</b>，它现在是传送门；删除它只是断开联结，不会删真实数据，但程序会找不到文件。</li>
              <li>系统目录（如 C:\\Windows、C:\\Program Files）、磁盘根目录、用户主目录本身禁止迁移。</li>
              <li>迁移前请关闭正在使用该文件夹的程序（微信、QQ、浏览器、游戏等）。</li>
              <li>目标磁盘必须是 NTFS 格式；空间需大于文件夹大小的 1.1 倍。</li>
              <li>已有联结的文件夹不能再次建立联结；目标不能放在原文件夹内部。</li>
            </ul>
            <h3>数据保存在哪里？</h3>
            <p>%APPDATA%\\DataBridger（台账 records.json、日志 logs.jsonl、设置 config.json）。
            日志只可由程序收尾或按保留策略清理，不能单条篡改。</p>
            <p style="color:#6B7280;">如需管理员权限（例如目标位置特殊），错误弹窗中可一键“以管理员身份重启”。</p>
            </div>
            """
        )
        layout.addWidget(browser)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        close = make_button("关闭", "primary")
        close.clicked.connect(self.accept)
        buttons.addWidget(close)
        layout.addLayout(buttons)


def _dialog_badge(kind: str, color: str, tint: str) -> QLabel:
    badge = QLabel()
    badge.setFixedSize(44, 44)
    badge.setAlignment(Qt.AlignCenter)
    badge.setStyleSheet(f"background:{tint}; border-radius:12px;")
    badge.setPixmap(make_action_icon(kind, color, 48).pixmap(24, 24))
    return badge


class ScanDisksDialog(QDialog):
    """全盘扫描前选择要扫描的磁盘。"""

    def __init__(self, parent, disks):
        super().__init__(parent)
        self.setWindowTitle("全盘扫描")
        self.setWindowFlag(Qt.WindowContextHelpButtonHint, False)
        self.setFixedWidth(580)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 16)
        layout.setSpacing(12)

        card = Card()
        card.body.setContentsMargins(20, 18, 20, 16)
        card.body.setSpacing(10)
        head = QHBoxLayout()
        head.setSpacing(14)
        head.addWidget(_dialog_badge("disk", WARN, "#FFF7ED"), 0, Qt.AlignTop)
        text_box = QVBoxLayout()
        text_box.setSpacing(5)
        heading = QLabel("全盘扫描")
        heading.setObjectName("SectionTitle")
        text_box.addWidget(heading)
        body = QLabel(
            "选择要扫描的磁盘。将查找磁盘上的全部目录联结和符号链接；"
            "系统保护目录、联结内部会自动跳过，扫描不会修改任何文件，期间可随时取消。"
        )
        body.setWordWrap(True)
        body.setStyleSheet("color:#4B5563;")
        text_box.addWidget(body)
        head.addLayout(text_box, 1)
        card.body.addLayout(head)
        layout.addWidget(card)

        list_card = Card()
        top = QHBoxLayout()
        self.select_all = QCheckBox("全选")
        self.select_all.setChecked(True)
        self.select_all.toggled.connect(self._toggle_all)
        top.addWidget(self.select_all)
        top.addStretch(1)
        top.addWidget(muted_label("单块磁盘扫描可能需数分钟到数十分钟"))
        list_card.body.addLayout(top)

        self._checks: list[tuple[QCheckBox, str]] = []
        for disk in disks:
            name = disk.label or "本地磁盘"
            cb = QCheckBox(
                f"{disk.letter}　{name}　已用 {disk.percent:.0f}%　"
                f"可用 {human_size(disk.free)} / 共 {human_size(disk.total)}"
            )
            cb.setChecked(True)
            cb.toggled.connect(lambda _checked=False: self._sync())
            self._checks.append((cb, disk.mountpoint))
            list_card.body.addWidget(cb)
        layout.addWidget(list_card)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        cancel = make_button("取消", "soft")
        cancel.setIcon(make_action_icon("close", "#475569", 32))
        cancel.setIconSize(QSize(14, 14))
        cancel.setMinimumHeight(36)
        cancel.clicked.connect(self.reject)
        buttons.addWidget(cancel)
        self.start = make_button("开始扫描", "primary")
        self.start.setIcon(make_action_icon("disk", "#FFFFFF", 32))
        self.start.setIconSize(QSize(16, 16))
        self.start.setMinimumHeight(36)
        self.start.setDefault(True)
        self.start.clicked.connect(self.accept)
        buttons.addWidget(self.start)
        layout.addLayout(buttons)
        self._sync()

    def _toggle_all(self, checked: bool) -> None:
        for cb, _ in self._checks:
            cb.blockSignals(True)
            cb.setChecked(checked)
            cb.blockSignals(False)
        self._sync()

    def _sync(self) -> None:
        self.start.setEnabled(any(cb.isChecked() for cb, _ in self._checks))
        all_checked = all(cb.isChecked() for cb, _ in self._checks)
        self.select_all.blockSignals(True)
        self.select_all.setChecked(all_checked)
        self.select_all.blockSignals(False)

    def selected_mounts(self) -> list[str]:
        return [mount for cb, mount in self._checks if cb.isChecked()]


class ScanConfirmDialog(QDialog):
    def __init__(
        self,
        parent,
        title: str,
        message: str,
        icon_kind: str = "folder-scan",
        accent: str = "#2F6BFF",
        tint: str = "#EEF3FF",
        ok_text: str = "开始扫描",
    ):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setWindowFlag(Qt.WindowContextHelpButtonHint, False)
        self.setFixedWidth(560)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 16)
        layout.setSpacing(12)

        card = Card()
        card.body.setContentsMargins(20, 18, 20, 16)
        card.body.setSpacing(10)
        head = QHBoxLayout()
        head.setSpacing(14)
        head.addWidget(_dialog_badge(icon_kind, accent, tint), 0, Qt.AlignTop)
        text_box = QVBoxLayout()
        text_box.setSpacing(5)
        heading = QLabel(title)
        heading.setObjectName("SectionTitle")
        text_box.addWidget(heading)
        body = QLabel(message)
        body.setWordWrap(True)
        body.setStyleSheet("color:#4B5563;")
        body.setTextInteractionFlags(Qt.TextSelectableByMouse)
        text_box.addWidget(body)
        head.addLayout(text_box, 1)
        card.body.addLayout(head)
        layout.addWidget(card)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        cancel = make_button("取消", "soft")
        cancel.setIcon(make_action_icon("close", "#475569", 32))
        cancel.setIconSize(QSize(14, 14))
        cancel.setMinimumHeight(36)
        cancel.clicked.connect(self.reject)
        buttons.addWidget(cancel)
        start = make_button(ok_text, "primary")
        start.setIcon(make_action_icon(icon_kind, "#FFFFFF", 32))
        start.setIconSize(QSize(16, 16))
        start.setMinimumHeight(36)
        start.setDefault(True)
        start.clicked.connect(self.accept)
        buttons.addWidget(start)
        layout.addLayout(buttons)


class ScanProgressDialog(QDialog):
    canceled = Signal()

    def __init__(
        self,
        parent,
        title: str,
        icon_kind: str = "disk",
        accent: str = WARN,
        tint: str = "#FFF7ED",
        subtitle: str = "正在查找已存在的目录联结和符号链接",
        hint: str = "扫描只读取目录结构，不会修改任何文件。",
        cancel_text: str = "取消扫描",
        determinate: bool = False,
    ):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setWindowFlag(Qt.WindowContextHelpButtonHint, False)
        self.setFixedWidth(540)
        self._cancelled = False
        self._finished = False
        self._cancel_locked = False
        self._cancel_text = cancel_text
        self._status_text = ""
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 16)
        layout.setSpacing(12)

        card = Card()
        card.body.setContentsMargins(20, 18, 20, 16)
        card.body.setSpacing(10)
        head = QHBoxLayout()
        head.setSpacing(14)
        head.addWidget(_dialog_badge(icon_kind, accent, tint), 0, Qt.AlignTop)
        title_box = QVBoxLayout()
        title_box.setSpacing(4)
        heading = QLabel(title)
        heading.setObjectName("SectionTitle")
        title_box.addWidget(heading)
        self.subtitle_label = muted_label(subtitle)
        title_box.addWidget(self.subtitle_label)
        head.addLayout(title_box, 1)
        card.body.addLayout(head)

        self.status_label = QLabel("正在准备…")
        self.status_label.setWordWrap(True)
        self.status_label.setMinimumHeight(78)
        self.status_label.setStyleSheet(
            "color:#475569; background:#F8FAFF; border:1px solid #E6EEFF;"
            "border-radius:8px; padding:8px 10px;"
        )
        card.body.addWidget(self.status_label)
        self.bar = QProgressBar()
        self.bar.setRange(0, 1000 if determinate else 0)
        self.bar.setValue(0)
        self.bar.setTextVisible(False)
        self.bar.setFixedHeight(8)
        card.body.addWidget(self.bar)
        card.body.addWidget(muted_label(hint))
        layout.addWidget(card)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        self.cancel_btn = make_button(cancel_text, "danger")
        self.cancel_btn.setIcon(make_action_icon("close", "#B91C1C", 32))
        self.cancel_btn.setIconSize(QSize(14, 14))
        self.cancel_btn.setMinimumHeight(36)
        self.cancel_btn.clicked.connect(self._request_cancel)
        buttons.addWidget(self.cancel_btn)
        if not cancel_text:
            self.cancel_btn.hide()
        layout.addLayout(buttons)

    def set_status(self, text: str) -> None:
        self._status_text = text
        self.status_label.setText(text)
        self.status_label.setToolTip(text)
        self._fit_status_height()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        QTimer.singleShot(0, self._fit_status_height)

    def _fit_status_height(self) -> None:
        """按当前文字自动增高状态框（只增不减，避免扫描时高度来回跳动）。"""
        if self._finished or not self.isVisible():
            return
        width = self.status_label.width()
        if width <= 40:
            return
        need = self.status_label.heightForWidth(width - 24)
        if need <= 0:
            return
        target = max(78, min(170, need + 20))
        if target > self.status_label.minimumHeight():
            self.status_label.setMinimumHeight(target)
            self.adjustSize()

    def set_progress(self, done: int, total: int) -> None:
        if total > 0:
            self.bar.setRange(0, 1000)
            self.bar.setValue(max(0, min(1000, int(done * 1000 / total))))
        else:
            self.bar.setRange(0, 0)

    def set_cancel_enabled(self, enabled: bool) -> None:
        self._cancel_locked = not enabled
        if self._finished or self._cancelled:
            return
        if enabled:
            self.cancel_btn.setEnabled(True)
            self.cancel_btn.setText(self._cancel_text)
        else:
            self.cancel_btn.setEnabled(False)
            self.cancel_btn.setText("正在完成…")

    def _request_cancel(self) -> None:
        if self._finished or self._cancelled or self._cancel_locked:
            return
        self._cancelled = True
        self.cancel_btn.setEnabled(False)
        self.cancel_btn.setText("正在取消…")
        self.status_label.setText("正在取消，请稍候…")
        self.canceled.emit()

    def reject(self) -> None:
        if not self._finished:
            if self._cancel_locked:
                return
            self._request_cancel()
        super().reject()

    def closeEvent(self, event) -> None:
        if not self._finished:
            if self._cancel_locked:
                event.ignore()
                return
            self._request_cancel()
        super().closeEvent(event)

    def finish(self) -> None:
        self._finished = True
        self.close()

    @property
    def was_cancelled(self) -> bool:
        return self._cancelled


class ScanResultsDialog(QDialog):
    def __init__(self, parent, items: list[tuple[str, str | None]], existing: set[str]):
        super().__init__(parent)
        self.items = items
        self.existing = {os.path.normcase(p) for p in existing}
        self.setWindowTitle("扫描到的目录链接")
        self.resize(880, 520)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 16)
        layout.setSpacing(10)
        title = QLabel(f"共发现 {len(items)} 个目录链接（联结 / 符号链接）")
        title.setObjectName("SectionTitle")
        layout.addWidget(title)
        layout.addWidget(muted_label("选择要加入台账的链接。加入台账只会记录信息，不会修改任何文件。"))
        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(["选择", "类型", "源路径", "真实路径", "状态"])
        configure_table(self.table)
        header = self.table.horizontalHeader()
        header.setStretchLastSection(False)
        header.setSectionResizeMode(QHeaderView.Interactive)
        self.table.setColumnWidth(0, 60)
        self.table.setColumnWidth(1, 96)
        self.table.setColumnWidth(2, 320)
        self.table.setColumnWidth(3, 320)
        self.table.setColumnWidth(4, 76)
        header.setColumnMinWidths({0: 56, 1: 88, 2: 150, 3: 150, 4: 72})
        # 两个路径列自适应剩余宽度：表格总宽大于列宽之和时自动伸展，避免右侧留白
        header.setFlexColumns([2, 3])
        self._checks: list[QTableWidgetItem] = []
        for path, target in items:
            row = self.table.rowCount()
            self.table.insertRow(row)
            check = QTableWidgetItem()
            in_ledger = os.path.normcase(path) in self.existing
            if in_ledger:
                check.setFlags(Qt.ItemIsEnabled)
                check.setText("已在")
            else:
                check.setFlags(Qt.ItemIsEnabled | Qt.ItemIsUserCheckable)
                check.setCheckState(Qt.Checked)
                self._checks.append(check)
            self.table.setItem(row, 0, check)
            info = read_reparse(path)
            kind = "目录联结" if info and info.is_junction else "符号链接"
            self.table.setItem(row, 1, QTableWidgetItem(kind))
            self.table.setItem(row, 2, QTableWidgetItem(path))
            self.table.setItem(row, 3, QTableWidgetItem(target or "（读取失败）"))
            self.table.setItem(row, 4, QTableWidgetItem("已记录" if in_ledger else "新发现"))
        layout.addWidget(self.table, 1)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        cancel = make_button("取消")
        cancel.clicked.connect(self.reject)
        buttons.addWidget(cancel)
        selected = make_button("仅加入选中的", "ghost")
        selected.clicked.connect(lambda: self._accept(False))
        buttons.addWidget(selected)
        all_btn = make_button("全部加入台账", "primary")
        all_btn.clicked.connect(lambda: self._accept(True))
        buttons.addWidget(all_btn)
        layout.addLayout(buttons)
        self.accepted: list[tuple[str, str | None]] = []

    def _accept(self, all_items: bool) -> None:
        if all_items:
            chosen = [(p, t) for p, t in self.items if os.path.normcase(p) not in self.existing]
        else:
            checked_paths = set()
            for row in range(self.table.rowCount()):
                item = self.table.item(row, 0)
                if item and item.flags() & Qt.ItemIsUserCheckable and item.checkState() == Qt.Checked:
                    checked_paths.add(self.table.item(row, 2).text())
            chosen = [
                (p, t)
                for p, t in self.items
                if p in checked_paths and os.path.normcase(p) not in self.existing
            ]
        self.accepted = chosen
        self.accept()


class WatchPathsDialog(QDialog):
    def __init__(self, parent, paths: list[str]):
        super().__init__(parent)
        self.setWindowTitle("自定义路径扫描")
        self.resize(620, 420)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 16)
        layout.setSpacing(10)
        title = QLabel("要在哪些目录中查找联结？")
        title.setObjectName("SectionTitle")
        layout.addWidget(title)
        layout.addWidget(
            muted_label("点击“保存并扫描”后，会在这些目录下查找已存在的目录联结和符号链接（含全部子目录），不会修改任何文件。")
        )
        self.list = QListWidget()
        for path in paths:
            self.list.addItem(path)
        layout.addWidget(self.list, 1)
        row = QHBoxLayout()
        add = make_button("添加文件夹…", "ghost")
        add.clicked.connect(self._add)
        row.addWidget(add)
        remove = make_button("移除所选", "ghost")
        remove.clicked.connect(self._remove)
        row.addWidget(remove)
        row.addStretch(1)
        layout.addLayout(row)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        cancel = make_button("取消")
        cancel.clicked.connect(self.reject)
        buttons.addWidget(cancel)
        ok = make_button("保存并扫描", "primary")
        ok.clicked.connect(self.accept)
        buttons.addWidget(ok)
        layout.addLayout(buttons)

    def _add(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "选择要扫描的目录")
        if not folder:
            return
        folder = os.path.abspath(folder)
        for i in range(self.list.count()):
            if os.path.normcase(self.list.item(i).text()) == os.path.normcase(folder):
                return
        self.list.addItem(folder)

    def _remove(self) -> None:
        for item in self.list.selectedItems():
            self.list.takeItem(self.list.row(item))

    def paths(self) -> list[str]:
        return [self.list.item(i).text() for i in range(self.list.count())]


class ResumeTasksDialog(QDialog):
    CHECK_COL = 0
    SOURCE_COL = 1
    TARGET_COL = 2
    PHASE_COL = 3
    CREATED_COL = 4
    UPDATED_COL = 5

    def __init__(self, parent, tasks: list[dict]):
        super().__init__(parent)
        self.setWindowTitle("未完成的迁移任务")
        self.resize(880, 480)
        self.tasks = tasks
        self.action_mode = "later"
        self.chosen: list[dict] = []
        self._filling = False
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 16)
        layout.setSpacing(10)
        title = QLabel(f"检测到 {len(tasks)} 个未完成的迁移任务")
        title.setObjectName("SectionTitle")
        layout.addWidget(title)
        layout.addWidget(
            muted_label("这些任务可能是被强制结束、断电或出错中断的。恢复会从断点继续，不会重复复制已完成的数据。")
        )

        self.select_all = QCheckBox("全选")
        self.select_all.setChecked(True)
        self.select_all.toggled.connect(self._toggle_all)
        layout.addWidget(self.select_all)

        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(["选择", "原位置", "目标位置", "阶段", "创建时间", "最后更新"])
        configure_table(self.table)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(38)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.Interactive)
        header.setStretchLastSection(False)
        self.table.setColumnWidth(self.CHECK_COL, 46)
        # Interactive 模式允许手动拖动；窗口尺寸变化时按权重比例重新分配，避免空白
        initial_widths = {
            self.SOURCE_COL: 260,
            self.TARGET_COL: 260,
            self.PHASE_COL: 110,
            self.CREATED_COL: 145,
            self.UPDATED_COL: 145,
        }
        for col, width in initial_widths.items():
            self.table.setColumnWidth(col, width)
        self._col_weights = {col: float(width) for col, width in initial_widths.items()}
        self._syncing_cols = False
        header.sectionResized.connect(self._on_section_resized)
        self.table.viewport().installEventFilter(self)
        from core.migration_service import PHASE_LABELS

        for task in tasks:
            row = self.table.rowCount()
            self.table.insertRow(row)

            check = QTableWidgetItem()
            check.setFlags(Qt.ItemIsEnabled | Qt.ItemIsUserCheckable)
            check.setCheckState(Qt.Checked)
            self.table.setItem(row, self.CHECK_COL, check)

            values = [
                task.get("source", ""),
                task.get("target", ""),
                PHASE_LABELS.get(task.get("phase", ""), task.get("phase", "")),
                task.get("created_at", "").replace("T", " "),
                task.get("updated_at", "").replace("T", " "),
            ]
            for col_offset, value in enumerate(values):
                item = QTableWidgetItem(str(value))
                item.setFlags(Qt.ItemIsEnabled)
                if col_offset == 0:
                    item.setToolTip(task.get("source", ""))
                elif col_offset == 1:
                    item.setToolTip(task.get("target", ""))
                self.table.setItem(row, self.CHECK_COL + 1 + col_offset, item)
        self.table.itemChanged.connect(self._on_item_changed)
        layout.addWidget(self.table, 1)
        self.summary = QLabel("")
        self.summary.setObjectName("Muted")
        layout.addWidget(self.summary)
        self._update_summary()

        buttons = QHBoxLayout()
        later = make_button("稍后处理")
        later.clicked.connect(self.reject)
        buttons.addWidget(later)
        discard = make_button("放弃所选任务", "danger")
        discard.clicked.connect(self._discard)
        buttons.addWidget(discard)
        buttons.addStretch(1)
        resume_sel = make_button("恢复所选", "ghost")
        resume_sel.clicked.connect(self._resume_selected)
        buttons.addWidget(resume_sel)
        resume_all = make_button("恢复全部", "primary")
        resume_all.clicked.connect(self._resume_all)
        buttons.addWidget(resume_all)
        layout.addLayout(buttons)

    def eventFilter(self, obj, event):
        # 表格视口尺寸变化（含对话框拉伸）时按权重重新分配列宽
        if obj is self.table.viewport() and event.type() == QEvent.Type.Resize:
            self._apply_col_widths()
        return super().eventFilter(obj, event)

    def _on_section_resized(self, col: int, _old: int, new: int) -> None:
        # 用户手动拖动：把该列新宽度记为权重，其余列按权重补足剩余空间，避免右侧空白
        if self._syncing_cols or col == self.CHECK_COL:
            return
        self._col_weights[col] = float(new)
        self._syncing_cols = True
        try:
            available = self.table.viewport().width() - self.table.columnWidth(self.CHECK_COL)
            remaining = available - new
            others = {c: w for c, w in self._col_weights.items() if c != col}
            total_weight = sum(others.values())
            if total_weight > 0 and remaining > 0:
                for c, weight in others.items():
                    self.table.setColumnWidth(c, max(60, int(remaining * weight / total_weight)))
        finally:
            self._syncing_cols = False

    def _apply_col_widths(self) -> None:
        if self._syncing_cols:
            return
        self._syncing_cols = True
        try:
            total_weight = sum(self._col_weights.values())
            if total_weight <= 0:
                return
            available = self.table.viewport().width() - self.table.columnWidth(self.CHECK_COL)
            for col, weight in self._col_weights.items():
                self.table.setColumnWidth(col, max(60, int(available * weight / total_weight)))
        finally:
            self._syncing_cols = False

    def _toggle_all(self, checked: bool) -> None:
        if self._filling:
            return
        self._filling = True
        for row in range(self.table.rowCount()):
            item = self.table.item(row, self.CHECK_COL)
            if item:
                item.setCheckState(Qt.Checked if checked else Qt.Unchecked)
        self._filling = False
        self._update_summary()

    def _on_item_changed(self, item: QTableWidgetItem) -> None:
        if self._filling or item.column() != self.CHECK_COL:
            return
        states = [
            self.table.item(row, self.CHECK_COL).checkState() == Qt.Checked
            for row in range(self.table.rowCount())
        ]
        self.select_all.blockSignals(True)
        self.select_all.setChecked(all(states))
        self.select_all.blockSignals(False)
        self._update_summary()

    def _update_summary(self) -> None:
        self.summary.setText(f"已选 {len(self._selected())} / 共 {len(self.tasks)} 个任务")

    def _selected(self) -> list[dict]:
        out = []
        for row in range(self.table.rowCount()):
            item = self.table.item(row, self.CHECK_COL)
            if item and item.flags() & Qt.ItemIsUserCheckable and item.checkState() == Qt.Checked:
                if 0 <= row < len(self.tasks):
                    out.append(self.tasks[row])
        return out

    def _resume_selected(self) -> None:
        chosen = self._selected()
        if not chosen:
            QMessageBox.information(self, "请选择任务", "请先勾选要恢复的任务。")
            return
        self.action_mode = "resume"
        self.chosen = chosen
        self.accept()

    def _resume_all(self) -> None:
        self.action_mode = "resume"
        self.chosen = list(self.tasks)
        self.accept()

    def _discard(self) -> None:
        chosen = self._selected()
        if not chosen:
            QMessageBox.information(self, "请选择任务", "请先勾选要放弃的任务。")
            return
        if not ask_confirm(
            self,
            "放弃恢复任务",
            "仅删除任务记录，不会删除目标位置已有的数据。确定放弃所选任务吗？",
            "放弃任务",
            "取消",
            danger=True,
        ):
            return
        self.action_mode = "discard"
        self.chosen = chosen
        self.accept()


def _log_open_failure(path: str, exc: OSError | None) -> None:
    from core.paths import data_dir

    winerror = 0
    if exc is not None:
        winerror = getattr(exc, "winerror", None) or getattr(exc, "errno", None) or 0
    try:
        with open(data_dir() / "error.log", "a", encoding="utf-8") as fh:
            fh.write(f"\n===== {time.strftime('%Y-%m-%dT%H:%M:%S')} =====\n")
            fh.write(f"open_path_failed pid={os.getpid()} path={path} winerror={winerror}\n")
    except OSError:
        pass


def open_path(parent, path: str) -> bool:
    if not path:
        show_error(parent, "无法打开", "没有可打开的路径。")
        return False
    try:
        os.startfile(path)
        return True
    except OSError as exc:
        _log_open_failure(path, exc)
        if not os.path.lexists(path):
            show_error(parent, "无法打开", f"位置不存在或已失效：\n{path}")
        else:
            from core.errors import humanize

            detail = humanize(exc, context="打开文件夹失败")
            show_error(
                parent,
                "无法打开",
                f"系统无法打开该位置：\n{path}\n\n{detail}",
            )
        return False