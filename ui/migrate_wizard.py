from __future__ import annotations

import os

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from core import safe_guard
from core.errors import humanize
from core.folder_scanner import format_duration, human_size, list_disks
from core.migration_service import MigrationItem, MigrationPlan, MigrationProgress
from core.winutil import free_space, is_ntfs
from .dialogs import MessageDialog, ask_confirm, show_error, show_info
from .theme import ACCENT, BAD, GOOD, MUTED, WARN, make_action_icon
from .widgets import Card, SmoothProgressBar, configure_table, make_button, muted_label
from .workers import MigrationWorker, PreflightWorker, SizeScanWorker

STEPS = ["确认文件夹", "选择目标", "迁移选项", "最终确认", "执行迁移"]


class MigrateWizard(QDialog):
    data_changed = Signal()

    def __init__(self, config, records, logs, scanner, service, sources, known_sizes=None, parent=None):
        super().__init__(parent)
        self.config = config
        self.records = records
        self.logs = logs
        self.scanner = scanner
        self.service = service
        seen: set[str] = set()
        self.sources: list[str] = []
        for source in sources:
            key = os.path.normcase(os.path.abspath(source))
            if key not in seen:
                seen.add(key)
                self.sources.append(os.path.abspath(source))
        self.sizes: dict[str, object] = {}
        known_sizes = known_sizes or {}
        for source in self.sources:
            result = known_sizes.get(source) or self.scanner.cached(source)
            self.sizes[source] = result
        self.target_root: str = ""
        self.step = 0
        self._preview: list[MigrationItem] = []
        self._plan: MigrationPlan | None = None
        self._size_worker = None
        self._preflight_worker = None
        self._migration_worker = None
        self._running = False
        self._done = False
        self._countdown_left = 0
        self._countdown_timer = QTimer(self)
        self._countdown_timer.setInterval(1000)
        self._countdown_timer.timeout.connect(self._tick_countdown)
        self._progress_target = 0.0
        self._progress_shown = 0.0
        self._progress_timer = QTimer(self)
        self._progress_timer.setInterval(16)
        self._progress_timer.timeout.connect(self._tick_progress)
        self._item_rows: dict[str, int] = {}

        self.setWindowTitle("迁移向导 · Data Bridger")
        self.resize(920, 700)
        self.setModal(True)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(20, 16, 20, 14)
        outer.setSpacing(12)

        head_card = Card()
        head_row = QHBoxLayout()
        title_box = QVBoxLayout()
        title = QLabel("把文件夹安全迁移到其他磁盘")
        title.setStyleSheet("font-size:16pt; font-weight:700; color:#111827;")
        sub = muted_label("复制数据 → 校验 → 清理原文件夹 → 创建‘传送门’（目录联结）")
        title_box.addWidget(title)
        title_box.addWidget(sub)
        head_row.addLayout(title_box)
        head_row.addStretch(1)
        self.step_labels = []
        for index, name in enumerate(STEPS):
            label = QLabel(f"{index + 1}  {name}")
            label.setAlignment(Qt.AlignCenter)
            label.setMinimumWidth(92)
            head_row.addWidget(label)
            self.step_labels.append(label)
        head_card.body.addLayout(head_row)
        outer.addWidget(head_card)

        self.stack = QStackedWidget()
        self.stack.addWidget(self._build_step_confirm())
        self.stack.addWidget(self._build_step_target())
        self.stack.addWidget(self._build_step_options())
        self.stack.addWidget(self._build_step_final())
        self.stack.addWidget(self._build_step_execute())
        outer.addWidget(self.stack, 1)

        bottom = QHBoxLayout()
        self.busy_label = muted_label("")
        bottom.addWidget(self.busy_label)
        bottom.addStretch(1)
        self.back_btn = make_button("上一步", "ghost")
        self.back_btn.clicked.connect(self._back)
        bottom.addWidget(self.back_btn)
        self.next_btn = make_button("下一步", "primary")
        self.next_btn.setMinimumWidth(120)
        self.next_btn.clicked.connect(self._next)
        bottom.addWidget(self.next_btn)
        self.close_btn = make_button("取消", "ghost")
        self.close_btn.clicked.connect(self._close_clicked)
        bottom.addWidget(self.close_btn)
        outer.addLayout(bottom)

        self._update_step_ui()
        self._start_size_scan()

    # ---------- UI 构建 ----------
    def _build_step_confirm(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)

        card = Card()
        card.body.addWidget(self._section("将要迁移的文件夹"))
        self.summary_table = QTableWidget(0, 4)
        self.summary_table.setHorizontalHeaderLabels(["原文件夹", "原位置", "大小", "文件数"])
        configure_table(self.summary_table)
        self.summary_table.setTextElideMode(Qt.ElideMiddle)
        header = self.summary_table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.Stretch)
        header.setSectionResizeMode(2, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(3, QHeaderView.ResizeToContents)
        self.summary_table.setMinimumHeight(170)
        card.body.addWidget(self.summary_table)
        self.size_status = muted_label("正在计算文件夹大小…")
        card.body.addWidget(self.size_status)
        layout.addWidget(card)

        warn = QLabel(
            "请先关闭正在使用这些文件夹的程序，例如微信、QQ、浏览器、游戏、正在编辑文档的软件。\n"
            "如果有文件被占用，复制会中断，但不会丢失数据；关闭程序后可以恢复任务。"
        )
        warn.setObjectName("WarnText")
        warn.setWordWrap(True)
        layout.addWidget(warn)

        tip = QLabel(
            "迁移完成后，原位置的文件夹不会消失，而是变成“传送门”（目录联结）。"
            "程序仍然按原路径访问，真实文件则存放在你选择的新磁盘上。"
        )
        tip.setWordWrap(True)
        tip.setObjectName("Muted")
        layout.addWidget(tip)

        self.confirm_summary = muted_label("")
        layout.addWidget(self.confirm_summary)
        layout.addStretch(1)
        return page

    def _build_step_target(self) -> QWidget:
        page = QWidget()
        layout = QHBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)

        disk_card = Card()
        disk_card.body.addWidget(self._section("1. 选择目标磁盘"))
        disk_card.body.addWidget(muted_label("只有 NTFS 磁盘支持目录联结；空间不足的磁盘会被禁用。"))
        self.disk_list = QListWidget()
        self.disk_list.currentRowChanged.connect(self._disk_selected)
        disk_card.body.addWidget(self.disk_list, 1)
        layout.addWidget(disk_card, 3)

        target_card = Card()
        target_card.body.addWidget(self._section("2. 选择存放位置"))
        self.target_edit = QLineEdit()
        self.target_edit.setReadOnly(True)
        target_card.body.addWidget(self.target_edit)
        row = QHBoxLayout()
        browse = make_button("浏览…", "ghost")
        browse.clicked.connect(self._browse_root)
        row.addWidget(browse)
        new_folder = make_button("新建文件夹…", "ghost")
        new_folder.clicked.connect(self._new_folder)
        row.addWidget(new_folder)
        row.addStretch(1)
        target_card.body.addLayout(row)
        target_card.body.addWidget(
            muted_label("如果选择磁盘根目录，会自动使用其下的 DataBridger 文件夹；若不存在，开始迁移时自动创建。", "Tiny")
        )
        self.target_status = QLabel("")
        self.target_status.setWordWrap(True)
        target_card.body.addWidget(self.target_status)

        preview_head = QHBoxLayout()
        preview_head.addWidget(self._section("3. 迁移后位置预览"))
        preview_head.addStretch(1)
        target_card.body.addLayout(preview_head)
        self.preview_table = QTableWidget(0, 3)
        self.preview_table.setHorizontalHeaderLabels(["原文件夹", "新位置", "说明"])
        configure_table(self.preview_table)
        self.preview_table.setTextElideMode(Qt.ElideMiddle)
        ph = self.preview_table.horizontalHeader()
        ph.setSectionResizeMode(0, QHeaderView.ResizeToContents)
        ph.setSectionResizeMode(1, QHeaderView.Stretch)
        ph.setSectionResizeMode(2, QHeaderView.ResizeToContents)
        target_card.body.addWidget(self.preview_table, 1)
        layout.addWidget(target_card, 5)
        return page

    def _build_step_options(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)
        card = Card()
        card.body.addWidget(self._section("迁移选项"))
        self.verify_check = QCheckBox("迁移完成后自动校验（强烈建议开启）")
        self.verify_check.setChecked(True)
        card.body.addWidget(self.verify_check)
        card.body.addWidget(
            muted_label("校验会核对新位置的文件数量和大小，通过后才删除原文件夹。为安全起见，即使关闭此选项也会做基础核对。")
        )
        self.open_target_check = QCheckBox("迁移完成后自动打开目标文件夹")
        card.body.addWidget(self.open_target_check)
        layout.addWidget(card)
        layout.addStretch(1)
        return page

    def _build_step_final(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)
        card = Card()
        card.body.addWidget(self._section("最终确认"))
        self.final_summary = QLabel("")
        self.final_summary.setWordWrap(True)
        self.final_summary.setTextInteractionFlags(Qt.TextSelectableByMouse)
        card.body.addWidget(self.final_summary)
        layout.addWidget(card)

        warn = QLabel(
            "迁移后请勿手动删除原位置的文件夹！\n"
            "它现在是一个“传送门”。删除它不会删除真实数据，但程序会找不到文件；需要取消迁移时，请到“联结管理”页点击“断开”。"
        )
        warn.setObjectName("ErrorText")
        warn.setWordWrap(True)
        warn.setStyleSheet(
            warn.styleSheet() + "font-size:11pt; font-weight:600; padding:12px 14px;"
        )
        layout.addWidget(warn)

        self.understand_check = QCheckBox("我已了解：迁移后原位置的文件夹是‘传送门’，不能手动删除")
        layout.addWidget(self.understand_check)

        self.countdown_label = QLabel("")
        self.countdown_label.setStyleSheet(f"color:{WARN}; font-weight:600;")
        layout.addWidget(self.countdown_label)
        layout.addStretch(1)
        self.understand_check.toggled.connect(self._update_start_state)
        return page

    def _build_step_execute(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)
        card = Card()
        self.exec_title = self._section("正在迁移")
        card.body.addWidget(self.exec_title)
        self.phase_label = QLabel("准备中…")
        self.phase_label.setStyleSheet("font-size:11pt; font-weight:600;")
        card.body.addWidget(self.phase_label)
        self.progress = SmoothProgressBar()
        self.progress.setRange(0, 1000)
        self.progress.setValue(0)
        self.progress.setFixedHeight(14)
        card.body.addWidget(self.progress)
        info_row = QHBoxLayout()
        self.current_item_label = muted_label("")
        self.speed_label = muted_label("")
        info_row.addWidget(self.current_item_label, 1)
        info_row.addWidget(self.speed_label)
        card.body.addLayout(info_row)
        self.exec_summary = QLabel("")
        self.exec_summary.setWordWrap(True)
        card.body.addWidget(self.exec_summary)
        execute_buttons = QHBoxLayout()
        execute_buttons.addStretch(1)
        self.cancel_btn = make_button("取消迁移", "danger")
        self.cancel_btn.clicked.connect(self._cancel_migration)
        execute_buttons.addWidget(self.cancel_btn)
        card.body.addLayout(execute_buttons)
        layout.addWidget(card)

        items_card = Card()
        items_card.body.addWidget(self._section("任务明细"))
        self.items_table = QTableWidget(0, 4)
        self.items_table.setHorizontalHeaderLabels(["原文件夹", "新位置", "状态", "说明"])
        configure_table(self.items_table)
        self.items_table.setTextElideMode(Qt.ElideMiddle)
        ih = self.items_table.horizontalHeader()
        ih.setSectionResizeMode(0, QHeaderView.ResizeToContents)
        ih.setSectionResizeMode(1, QHeaderView.Stretch)
        ih.setSectionResizeMode(2, QHeaderView.ResizeToContents)
        ih.setSectionResizeMode(3, QHeaderView.Stretch)
        items_card.body.addWidget(self.items_table, 1)
        layout.addWidget(items_card, 1)
        return page

    @staticmethod
    def _section(text: str) -> QLabel:
        label = QLabel(text)
        label.setObjectName("SectionTitle")
        return label

    # ---------- 大小计算 ----------
    def _start_size_scan(self) -> None:
        missing = [s for s in self.sources if self.sizes.get(s) is None]
        self._fill_summary()
        self._update_total_label()
        if not missing:
            self.next_btn.setEnabled(True)
            return
        self.next_btn.setEnabled(False)
        worker = SizeScanWorker(self.scanner, missing, 0, self)
        worker.one.connect(self._on_size)
        worker.done.connect(self._on_sizes_done)
        worker.finished.connect(worker.deleteLater)
        self._size_worker = worker
        worker.start()

    def _on_size(self, generation: int, path: str, result) -> None:
        self.sizes[path] = result
        self._fill_summary()
        self._update_total_label()

    def _on_sizes_done(self, generation: int) -> None:
        self._size_worker = None
        ready = all(self.sizes.get(s) is not None for s in self.sources)
        self.next_btn.setEnabled(ready)
        if not ready:
            self.size_status.setText("部分文件夹无法读取大小（权限不足或已被移动），请检查后重试。")
            self.size_status.setStyleSheet(f"color:{BAD};")
        if self.step == 1:
            self._refresh_disk_list()

    def _fill_summary(self) -> None:
        self.summary_table.setRowCount(0)
        for source in self.sources:
            row = self.summary_table.rowCount()
            self.summary_table.insertRow(row)
            self.summary_table.setRowHeight(row, 38)
            self.summary_table.setItem(row, 0, QTableWidgetItem(os.path.basename(source.rstrip("\\"))))
            path_item = QTableWidgetItem(source)
            path_item.setToolTip(source)
            self.summary_table.setItem(row, 1, path_item)
            result = self.sizes.get(source)
            self.summary_table.setItem(row, 2, QTableWidgetItem(human_size(result.bytes) if result else "计算中…"))
            self.summary_table.setItem(row, 3, QTableWidgetItem(f"{result.files:,}" if result else "—"))

    def _update_total_label(self) -> None:
        total = self._total_bytes()
        ready = all(self.sizes.get(s) is not None for s in self.sources)
        if ready:
            text = f"共 {len(self.sources)} 项，合计 {human_size(total)}"
            self.size_status.setText(text)
            self.size_status.setStyleSheet(f"color:{MUTED};")
            self.confirm_summary.setText(text + "。下一步选择目标磁盘。")
        else:
            self.size_status.setText("正在计算文件夹大小…（大文件夹可能需要一些时间）")
            self.confirm_summary.setText("")

    def _total_bytes(self) -> int:
        return sum(int(getattr(self.sizes.get(s), "bytes", 0) or 0) for s in self.sources)

    # ---------- 步骤切换 ----------
    def _update_step_ui(self) -> None:
        for index, label in enumerate(self.step_labels):
            if index == self.step:
                style = f"background:{ACCENT}; color:white; border-radius:11px; padding:5px 10px; font-weight:600;"
            elif index < self.step:
                style = "background:#EAF7EF; color:#15803D; border-radius:11px; padding:5px 10px; font-weight:600;"
            else:
                style = "background:#F1F4FA; color:#8A94A6; border-radius:11px; padding:5px 10px;"
            label.setStyleSheet(style)
        self.back_btn.setVisible(self.step > 0 and self.step < 4)
        self.back_btn.setEnabled(not self._running)
        self.next_btn.setVisible(self.step < 5)
        self.close_btn.setText("关闭" if self.step == 4 else "取消")
        if self.step < 4:
            self.close_btn.setEnabled(not self._running)
            if self.step == 3:
                self.next_btn.setText("开始迁移")
                self.next_btn.setIcon(make_action_icon("play", "#FFFFFF", 48))
            else:
                self.next_btn.setText("下一步")
                self.next_btn.setIcon(make_action_icon("forward", "#FFFFFF", 48))
            self.next_btn.setEnabled(self.step != 3)
        self.stack.setCurrentIndex(self.step)
        if self.step == 1:
            self._prepare_target_step()
        elif self.step == 3:
            self._prepare_final_step()
        elif self.step == 4:
            self.next_btn.hide()
            self.cancel_btn.setVisible(self._running)
            self.close_btn.setEnabled(self._done)

    def _next(self) -> None:
        if self.step == 3:
            self._begin_migration()
            return
        if self.step == 0:
            if not all(self.sizes.get(s) is not None for s in self.sources):
                show_info(self, "请稍候", "还在计算文件夹大小，请稍等片刻。")
                return
            self.step = 1
            self._update_step_ui()
        elif self.step == 1:
            issues = self._validate_target()
            if issues:
                show_info(self, "请先处理目标位置", "\n".join(issues))
                return
            self.step = 2
            self._update_step_ui()
        elif self.step == 2:
            self.step = 3
            self._update_step_ui()
        elif self.step == 4 and self._done:
            self.accept()

    def _back(self) -> None:
        if self._running:
            return
        if self.step > 0:
            self.step -= 1
            self._update_step_ui()

    # ---------- 第二步：目标 ----------
    def _prepare_target_step(self) -> None:
        self._refresh_disk_list()
        if not self.target_root:
            self._select_default_disk()
        else:
            self.target_edit.setText(self.target_root)
        self._refresh_preview()

    def _refresh_disk_list(self) -> None:
        total = self._total_bytes()
        self.disk_list.blockSignals(True)
        self.disk_list.clear()
        self._disks = list_disks()
        best_row = -1
        best_free = -1
        for disk in self._disks:
            need = int(total * 1.1)
            space_ok = disk.free >= need if total else True
            supported = disk.is_ntfs
            label = f"{disk.letter}  {disk.label or '本地磁盘'}"
            detail = f"剩余 {human_size(disk.free)} / 共 {human_size(disk.total)}"
            if not supported:
                label += "   （不支持联结：非 NTFS）"
            elif not space_ok:
                label += "   （空间不足）"
            else:
                label += f"   ·  {detail}"
            item = QListWidgetItem(label)
            item.setData(Qt.UserRole, disk.mountpoint)
            if not supported or not space_ok:
                item.setFlags(Qt.ItemIsEnabled)
                item.setForeground(QColor(MUTED))
                reason = "目标必须是 NTFS 磁盘" if not supported else f"需要约 {human_size(need)}，剩余空间不足"
                item.setToolTip(reason)
            else:
                if disk.free > best_free and not disk.mountpoint.upper().startswith("C:"):
                    best_free = disk.free
                    best_row = self.disk_list.count()
                elif best_row < 0 and disk.free > best_free:
                    best_free = disk.free
                    best_row = self.disk_list.count()
            self.disk_list.addItem(item)
        self.disk_list.blockSignals(False)
        if self.disk_list.count() and best_row >= 0 and not self.target_root:
            self.disk_list.setCurrentRow(best_row)

    def _select_default_disk(self) -> None:
        for row in range(self.disk_list.count()):
            item = self.disk_list.item(row)
            if item.flags() & Qt.ItemIsSelectable:
                self.disk_list.setCurrentRow(row)
                return
        self._validate_target()

    def _disk_selected(self, row: int) -> None:
        if row < 0:
            return
        item = self.disk_list.item(row)
        if not item or not (item.flags() & Qt.ItemIsSelectable):
            return
        mount = item.data(Qt.UserRole)
        base = mount.rstrip("\\")
        self.target_root = os.path.join(base + "\\", "DataBridger")
        self.target_edit.setText(self.target_root)
        self._refresh_preview()

    def _browse_root(self) -> None:
        start = self.target_root if self.target_root and os.path.isdir(self.target_root) else os.environ.get("USERPROFILE", "")
        folder = QFileDialog.getExistingDirectory(self, "选择存放位置", start)
        if not folder:
            return
        drive = os.path.splitdrive(folder)[0]
        if drive and not is_ntfs(drive + "\\"):
            show_error(self, "磁盘不支持", "目录联结只能创建在 NTFS 磁盘上，请选择其他磁盘。")
            return
        reason = safe_guard.blocked_reason(folder)
        if reason:
            show_error(self, "目标位置不安全", reason)
            return
        self.target_root = folder
        self.target_edit.setText(folder)
        self._refresh_preview()

    def _new_folder(self) -> None:
        if not self.target_root:
            show_info(self, "先选择位置", "请先选择一个目标磁盘或文件夹。")
            return
        name, ok = QInputDialog.getText(self, "新建文件夹", "请输入新文件夹名称：")
        name = (name or "").strip()
        if not ok or not name:
            return
        if any(ch in name for ch in '\\/:*?"<>|'):
            show_error(self, "名称不合法", "文件夹名称不能包含 \\ / : * ? \" < > | 这些字符。")
            return
        path = os.path.join(self.target_root, name)
        try:
            os.makedirs(path, exist_ok=False)
        except FileExistsError:
            show_error(self, "已存在", "同名文件夹已存在，请换一个名称。")
            return
        except OSError as exc:
            show_error(self, "无法创建", humanize(exc, context="创建目标文件夹失败"))
            return
        self.target_root = path
        self.target_edit.setText(path)
        self._refresh_preview()

    def _refresh_preview(self) -> None:
        if not self.target_root:
            self.preview_table.setRowCount(0)
            return
        self._preview = self.service.preview_targets(self.sources, self.target_root)
        self.preview_table.setRowCount(0)
        for item in self._preview:
            row = self.preview_table.rowCount()
            self.preview_table.insertRow(row)
            self.preview_table.setRowHeight(row, 38)
            self.preview_table.setItem(row, 0, QTableWidgetItem(os.path.basename(item.source)))
            path_item = QTableWidgetItem(item.target)
            path_item.setToolTip(item.target)
            self.preview_table.setItem(row, 1, path_item)
            note_item = QTableWidgetItem(item.target_note or "新位置")
            if item.target_note:
                note_item.setForeground(QColor(WARN))
            self.preview_table.setItem(row, 2, note_item)
        self._validate_target_last = None
        self._show_target_issues(self._validate_target(update_ui=True))

    def _validate_target(self, update_ui: bool = False) -> list[str]:
        issues: list[str] = []
        if not self.target_root:
            issues.append("请选择目标位置。")
        else:
            drive = os.path.splitdrive(self.target_root)[0]
            if not drive:
                issues.append("目标路径无效。")
            elif not is_ntfs(drive + "\\"):
                issues.append("目标磁盘不是 NTFS 格式，不能创建目录联结。")
            else:
                total = self._total_bytes()
                free = free_space(drive + "\\")
                if total and free < total * 1.1:
                    issues.append(
                        f"目标磁盘剩余空间不足：需要约 {human_size(total * 1.1)}，当前仅剩 {human_size(free)}。"
                    )
            for item in self._preview:
                check = safe_guard.check_target(item.source, item.target)
                if not check.ok:
                    issues.append(f"{os.path.basename(item.source)}：{check.reason}")
                if safe_guard.blocked_reason(item.target):
                    issues.append(f"目标位置位于系统受保护目录：{item.target}")
            if any(safe_guard.is_inside(self.target_root, s) or safe_guard.normalize(self.target_root) == safe_guard.normalize(s) for s in self.sources):
                issues.append("目标文件夹不能放在原文件夹内部。")
        if update_ui:
            self._show_target_issues(issues)
        self.next_btn.setEnabled(not issues and self.step == 1)
        return issues

    def _show_target_issues(self, issues: list[str]) -> None:
        if issues:
            self.target_status.setText("⚠ " + "\n⚠ ".join(issues))
            self.target_status.setStyleSheet(f"color:{BAD};")
        elif self.target_root:
            total = self._total_bytes()
            free = free_space(os.path.splitdrive(self.target_root)[0] + "\\")
            self.target_status.setText(
                f"✓ 目标磁盘可用：{human_size(free)}（需要约 {human_size(total * 1.1)}，含 10% 余量）"
            )
            self.target_status.setStyleSheet(f"color:{GOOD};")

    # ---------- 最终确认 ----------
    def _prepare_final_step(self) -> None:
        total = self._total_bytes()
        self.final_summary.setText(
            f"<b>共 {len(self.sources)} 个文件夹，合计 {human_size(total)}</b><br><br>"
            f"目标根目录：{self.target_root}<br>"
            + "<br>".join(
                f"{os.path.basename(item.source)} → {item.target}" for item in self._preview
            )
            + "<br><br>迁移过程中请不要关闭本程序；如遇断电，可在下次启动时恢复任务。"
        )
        threshold_gb = float(self.config.get("confirm_large_gb", 20) or 20)
        large = total >= threshold_gb * 1024**3
        self.understand_check.setChecked(False)
        if large:
            self._countdown_left = 5
            self._countdown_timer.start()
        else:
            self._countdown_left = 0
            self._countdown_timer.stop()
        self._update_start_state()

    def _tick_countdown(self) -> None:
        self._countdown_left -= 1
        if self._countdown_left <= 0:
            self._countdown_timer.stop()
            self._countdown_left = 0
        self._update_start_state()

    def _update_start_state(self) -> None:
        if self.step != 3:
            return
        ok = self.understand_check.isChecked()
        if self._countdown_left > 0:
            ok = False
            self.countdown_label.setText(f"为防止误操作，请等待 {self._countdown_left} 秒…")
        else:
            self.countdown_label.setText("")
        self.next_btn.setEnabled(ok)

    # ---------- 执行 ----------
    def _begin_migration(self) -> None:
        if self._running:
            return
        issues = self._validate_target()
        if issues:
            show_info(self, "请先处理目标位置", "\n".join(issues))
            return
        total = self._total_bytes()
        threshold_gb = float(self.config.get("confirm_large_gb", 20) or 20)
        if total >= threshold_gb * 1024**3:
            if len(self.sources) == 1:
                first = os.path.basename(self.sources[0].rstrip("\\"))
                name = f"“{first}”"
            else:
                name = f"{len(self.sources)} 个文件夹"
            if not ask_confirm(
                self,
                "确认迁移大量数据",
                f"本次将迁移 {name}，合计 {human_size(total)}。\n"
                f"目标位置：{self.target_root}\n\n迁移过程中请不要关闭程序。确定开始吗？",
                ok_text="开始迁移",
                cancel_text="取消",
                danger=True,
            ):
                return
        items = []
        for item in self._preview:
            size = self.sizes.get(item.source)
            items.append(
                MigrationItem(
                    source=item.source,
                    target=item.target,
                    size_bytes=int(getattr(size, "bytes", 0) or 0),
                    files=int(getattr(size, "files", 0) or 0),
                    target_note=item.target_note,
                )
            )
        self._plan = MigrationPlan(
            items=items,
            target_root=self.target_root,
            verify_after=self.verify_check.isChecked(),
            open_target_after=self.open_target_check.isChecked(),
        )
        self.step = 4
        self._running = True
        self._done = False
        self._update_step_ui()
        self._fill_execution_table(items)
        self.phase_label.setText("正在做迁移前安全检查（文件夹占用、磁盘空间、路径规则）…")
        self._stop_progress_animation()
        self.progress.set_busy(True)
        self.exec_summary.setText("")
        self.current_item_label.setText("")
        self.speed_label.setText("")
        self.cancel_btn.setEnabled(True)
        self.cancel_btn.setVisible(False)
        self.close_btn.setEnabled(False)
        self.busy_label.setText("正在检查…")

        worker = PreflightWorker(self.service, self._plan, self)
        worker.done.connect(self._on_preflight_done)
        worker.failed.connect(self._on_preflight_failed)
        worker.finished.connect(worker.deleteLater)
        self._preflight_worker = worker
        worker.start()

    def _fill_execution_table(self, items: list[MigrationItem]) -> None:
        self.items_table.setRowCount(0)
        self._item_rows = {}
        for item in items:
            row = self.items_table.rowCount()
            self.items_table.insertRow(row)
            self.items_table.setRowHeight(row, 38)
            name_item = QTableWidgetItem(os.path.basename(item.source))
            name_item.setToolTip(item.source)
            self.items_table.setItem(row, 0, name_item)
            target_item = QTableWidgetItem(item.target)
            target_item.setToolTip(item.target)
            self.items_table.setItem(row, 1, target_item)
            self.items_table.setItem(row, 2, QTableWidgetItem("等待中"))
            self.items_table.setItem(row, 3, QTableWidgetItem(""))
            self._item_rows[item.source] = row

    def _on_preflight_failed(self, message: str) -> None:
        self._running = False
        self._stop_progress_animation()
        self.busy_label.setText("")
        self._update_step_ui()
        if message != "检查已取消":
            show_error(self, "迁移前检查失败", message)
        self.step = 3
        self._update_step_ui()
        self._update_start_state()

    def _on_preflight_done(self, report) -> None:
        if not report.ok:
            self._running = False
            self._stop_progress_animation()
            self.busy_label.setText("")
            self.cancel_btn.setVisible(False)
            self.step = 3
            self._update_step_ui()
            detail_lines = []
            for proc in getattr(report, "processes", []):
                detail_lines.append(
                    f"{proc.name} (PID {proc.pid}) 正在使用 {proc.path}" if proc.pid else f"{proc.name} 正在使用 {proc.path}"
                )
            dialog = MessageDialog(
                self,
                "迁移前检查未通过",
                "请先处理以下问题，然后再开始迁移：",
                "\n".join(report.issues)
                + ("\n\n占用详情：\n" + "\n".join(detail_lines) if detail_lines else "")
                + ("\n\n提示：\n" + "\n".join(getattr(report, "notices", [])) if getattr(report, "notices", []) else ""),
                "warning",
            )
            dialog.exec()
            if self.step == 3:
                self._update_start_state()
            return
        for item, report_item in zip(self._plan.items, report.items):
            item.size_bytes = report_item.size_bytes
            item.files = report_item.files
        notices = getattr(report, "notices", [])
        if notices:
            proceed = ask_confirm(
                self,
                "迁移前提示",
                "检查通过，但有以下建议：\n\n" + "\n\n".join(notices) + "\n\n是否仍然迁移？",
                ok_text="仍然迁移",
                cancel_text="取消迁移",
            )
            if not proceed:
                self._running = False
                self._stop_progress_animation()
                self.busy_label.setText("")
                self.cancel_btn.setVisible(False)
                self.step = 3
                self._update_step_ui()
                self._update_start_state()
                return
        self._running = True
        self.progress.setRange(0, 1000)
        self._stop_progress_animation(0)
        self.cancel_btn.setVisible(True)
        self.cancel_btn.setEnabled(True)
        self.phase_label.setText("开始迁移…")
        self.busy_label.setText("迁移中，请勿关闭程序…")
        worker = MigrationWorker(self.service, self._plan, self)
        worker.progress.connect(self._on_progress)
        worker.item_done.connect(self._on_item_done)
        worker.done.connect(self._on_migration_done)
        worker.fatal.connect(self._on_migration_fatal)
        worker.finished.connect(worker.deleteLater)
        self._migration_worker = worker
        worker.start()

    def _on_progress(self, progress: MigrationProgress) -> None:
        total = max(1, progress.overall_total)
        value = int(min(1.0, progress.overall_done / total) * 1000) if progress.overall_total else 0
        if progress.phase in ("done",):
            value = 1000
        self._progress_target = float(value)
        if self.progress.maximum() > 0 and not self._progress_timer.isActive():
            self._progress_shown = float(self.progress.value())
            self._progress_timer.start()
        self.phase_label.setText(progress.message or progress.phase)
        self.current_item_label.setText(
            f"[{progress.item_index}/{progress.item_total}] {progress.item_name}  "
            f"{human_size(progress.bytes_done)} / {human_size(progress.bytes_total)}"
        )
        if progress.speed_bps:
            speed = f"{human_size(progress.speed_bps)}/s"
            if progress.eta_sec:
                speed += f" · 预计剩余 {format_duration(progress.eta_sec)}"
            self.speed_label.setText(speed)
        else:
            self.speed_label.setText("")

    def _tick_progress(self) -> None:
        """把进度条以 ~60fps 平滑推向最新目标值，避免数据只在文件粒度跳变时显得卡顿。"""
        diff = self._progress_target - self._progress_shown
        if abs(diff) <= 0.6:
            self._progress_shown = self._progress_target
            self.progress.setValue(int(round(self._progress_shown)))
            self._progress_timer.stop()
            return
        self._progress_shown += diff * 0.3
        self.progress.setValue(int(round(self._progress_shown)))

    def _stop_progress_animation(self, value: int | None = None) -> None:
        self._progress_timer.stop()
        self.progress.set_busy(False)
        if value is not None:
            self._progress_shown = float(value)
            self._progress_target = float(value)
            self.progress.setValue(value)

    def _on_item_done(self, result) -> None:
        row = self._item_rows.get(result.source)
        if row is None:
            return
        status = self.items_table.item(row, 2)
        desc = self.items_table.item(row, 3)
        if result.ok:
            status.setText("✅ 完成")
            status.setForeground(QColor(GOOD))
            desc.setText(result.message)
        else:
            status.setText("❌ 失败")
            status.setForeground(QColor(BAD))
            desc.setText(result.message)
            desc.setToolTip((result.message or "") + ("\n\n" + result.error_raw if result.error_raw else ""))
        self.data_changed.emit()

    def _on_migration_done(self, results) -> None:
        cancelled = bool(self._migration_worker and self._migration_worker.cancel_event.is_set())
        self._running = False
        self._done = True
        self.progress.setRange(0, 1000)
        self._stop_progress_animation(1000)
        self.cancel_btn.setVisible(False)
        self.close_btn.setEnabled(True)
        self.busy_label.setText("")
        self.current_item_label.setText("")
        self.speed_label.setText("")
        success = [r for r in results if r.ok]
        failed = [r for r in results if not r.ok and not r.cancelled]
        cancelled_items = [r for r in results if r.cancelled]
        if cancelled:
            self.exec_title.setText("迁移已取消")
            self.phase_label.setText(f"已完成 {len(success)} 项，未完成 {len(cancelled_items) + len(failed)} 项")
            self.exec_summary.setText(
                "已复制的数据保留在目标位置；可在主界面点击“恢复任务”继续未完成的项目。"
            )
        else:
            self.exec_title.setText("迁移完成" if not failed else "迁移结束（有失败项）")
            self.phase_label.setText(f"成功 {len(success)} 项，失败 {len(failed)} 项")
            self.exec_summary.setText(
                "成功项的原位置已变为“传送门”，真实数据在新磁盘上。"
                if success
                else "没有成功完成的项目，请查看失败原因后重试。"
            )
        resumable = [r for r in results if not r.ok and r.resumable]
        if resumable and not cancelled and failed:
            self.exec_summary.setText(
                self.exec_summary.text()
                + "\n有失败项可以恢复：关闭本窗口后，在主界面点击“恢复任务”继续。"
            )
        self.data_changed.emit()
        if success and self._plan and self._plan.open_target_after:
            try:
                os.startfile(self._plan.target_root)
            except OSError:
                pass
        if failed and not cancelled:
            details = "\n".join(
                f"{os.path.basename(r.source)}：{r.message}" + (f"\n原始错误：{r.error_raw}" if r.error_raw else "")
                for r in failed
            )
            MessageDialog(self, "部分文件夹迁移失败", "下面这些文件夹没有迁移成功：", details, "warning").exec()

    def _on_migration_fatal(self, message: str) -> None:
        self._running = False
        self._done = True
        self.cancel_btn.setVisible(False)
        self.close_btn.setEnabled(True)
        self.busy_label.setText("")
        self.current_item_label.setText("")
        self.speed_label.setText("")
        self._stop_progress_animation()
        self.progress.setRange(0, 1000)
        show_error(self, "迁移中断", message)
        self.data_changed.emit()

    def _cancel_migration(self) -> None:
        if not self._running or not self._migration_worker:
            return
        if not ask_confirm(
            self,
            "取消迁移",
            "确定要取消吗？已复制的数据会保留在目标位置，之后可以通过“恢复任务”继续。",
            "取消迁移",
            "继续迁移",
            danger=True,
        ):
            return
        self.cancel_btn.setEnabled(False)
        self.phase_label.setText("正在取消，请稍候…")
        self._migration_worker.cancel()

    def _close_clicked(self) -> None:
        if self._running:
            show_info(self, "迁移正在进行", "请等待迁移完成，或点击“取消迁移”后再关闭窗口。")
            return
        if self.step == 4 and not self._done:
            return
        if self.step == 4:
            self.accept()
        else:
            self.reject()

    def closeEvent(self, event):
        if self._running:
            show_info(self, "迁移正在进行", "请等待迁移完成，或点击“取消迁移”后再关闭窗口。")
            event.ignore()
            return
        if self._size_worker and self._size_worker.isRunning():
            self._size_worker.cancel()
        event.accept()

    def reject(self) -> None:
        if self._running:
            show_info(self, "迁移正在进行", "请等待迁移完成，或点击“取消迁移”后再关闭窗口。")
            return
        if self._size_worker and self._size_worker.isRunning():
            self._size_worker.cancel()
        super().reject()