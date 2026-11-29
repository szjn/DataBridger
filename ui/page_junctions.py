from __future__ import annotations

import os
import threading
import time

from PySide6.QtCore import QEventLoop, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QCursor
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMenu,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from core.errors import ToolError
from core.folder_scanner import FolderScanner, human_size, list_disks
from core.junction_service import read_reparse, remove_junction
from core.log_service import LogEntry, LogService
from core.records_store import JunctionRecord, RecordsStore
from core.safe_guard import scan_blocked_reason, scan_root_blocked_reason
from .dialogs import (
    RemoveJunctionDialog,
    ScanConfirmDialog,
    ScanDisksDialog,
    ScanProgressDialog,
    ScanResultsDialog,
    WatchPathsDialog,
    ask_confirm,
    open_path,
    show_error,
    show_info,
)
from .theme import BAD, GOOD, MUTED, WARN, make_action_icon
from .widgets import (
    SORT_DEFAULT,
    SORT_DESC,
    Card,
    LoadingOverlay,
    configure_table,
    make_button,
    muted_label,
)
from .workers import (
    DeleteTargetWorker,
    JunctionSizesWorker,
    RestoreWorker,
    ScanJunctionsWorker,
    TargetSizeWorker,
    ValidateWorker,
)

STATUS_COL, LINK_COL, TARGET_COL, SIZE_COL, CREATED_COL, ACTION_COL = range(6)

_STATE_TEXT = {
    "ok": ("● 正常", "#15803D"),
    "missing": ("⚠ 已失效", BAD),
    "target_missing": ("⚠ 目标丢失", BAD),
    "changed": ("⚠ 目标已改变", WARN),
    "denied": ("⚠ 暂时无法访问", WARN),
}


class JunctionsPage(QWidget):
    data_changed = Signal()

    def __init__(
        self,
        config,
        records: RecordsStore,
        logs: LogService,
        scanner: FolderScanner,
        service,
        parent=None,
    ):
        super().__init__(parent)
        self.config = config
        self.records = records
        self.logs = logs
        self.scanner = scanner
        self.service = service
        self._read_only = config.read_only
        self._states: dict[str, str] = {}
        self._validate_gen = 0
        self._validate_worker = None
        self._workers: list = []
        self._size_worker = None
        self._size_gen = 0
        self._size_pending: list[str] = []
        self._size_links: dict[str, list[str]] = {}
        self._busy_step = 0
        self._busy_timer = QTimer(self)
        # 自定义扫描路径只在本次运行内有效，应用重启后从空列表开始
        self._watch_paths: list[str] = []
        self._busy_timer.setInterval(320)
        self._busy_timer.timeout.connect(self._tick_busy_sizes)
        self._scan_dialog = None
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(220)
        self._search_timer.timeout.connect(self._apply_filter)
        self._rows: list[tuple[JunctionRecord, int]] = []
        self._records: list[JunctionRecord] = []
        self._disconnect_buttons: list[QPushButton] = []
        self._sort_col = -1
        self._sort_state = SORT_DEFAULT

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 10, 16, 10)
        root.setSpacing(8)

        toolbar_card = Card()
        toolbar_card.body.setContentsMargins(14, 10, 14, 10)
        toolbar_card.body.setSpacing(8)

        def tool_button(text: str, role: str, kind: str, color: str, tip: str):
            button = make_button(text, role)
            button.setIcon(make_action_icon(kind, color))
            button.setIconSize(QSize(16, 16))
            button.setFixedHeight(32)
            button.setToolTip(tip)
            return button

        toolbar = QHBoxLayout()
        toolbar.setSpacing(8)
        title = QLabel("已建立的目录联结")
        title.setObjectName("SectionTitle")
        toolbar.addWidget(title)
        self.count_label = muted_label("")
        toolbar.addWidget(self.count_label)
        toolbar.addSpacing(8)
        self.search = QLineEdit()
        self.search.setObjectName("SearchField")
        self.search.setPlaceholderText("输入联结名称或路径搜索…")
        self.search.setToolTip("支持模糊搜索：联结名称、源路径或真实路径")
        self.search.setClearButtonEnabled(True)
        self.search.setMinimumWidth(220)
        self.search.setFixedHeight(32)
        self.search.addAction(
            make_action_icon("search", "#8A94A6", 32),
            QLineEdit.ActionPosition.LeadingPosition,
        )
        self.search.textChanged.connect(lambda _: self._search_timer.start())
        toolbar.addWidget(self.search, 1)
        custom_scan = tool_button(
            "自定义路径扫描",
            "tonal",
            "folder-scan",
            "#1E4FD6",
            "选择自定义文件夹，并在其中查找全部目录联结和符号链接（含所有子目录，不会修改文件）",
        )
        custom_scan.clicked.connect(self._custom_scan)
        toolbar.addWidget(custom_scan)
        scan_all = tool_button(
            "全盘扫描",
            "warnsoft",
            "disk",
            "#B45309",
            "扫描所有 NTFS 磁盘的全部目录来查找已有联结，耗时较长，可随时取消",
        )
        scan_all.clicked.connect(self._scan_all_disks)
        toolbar.addWidget(scan_all)
        refresh = tool_button("刷新", "soft", "refresh", "#475569", "重新加载台账并检查联结状态")
        refresh.clicked.connect(self.refresh)
        toolbar.addWidget(refresh)
        toolbar_card.body.addLayout(toolbar)
        self.readonly_hint = muted_label("只读模式已开启：可以查看和扫描，但不能断开联结。", "WarnText")
        self.readonly_hint.hide()
        toolbar_card.body.addWidget(self.readonly_hint)
        root.addWidget(toolbar_card)

        table_card = Card()
        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(["状态", "源路径", "真实路径", "大小", "创建时间", "操作"])
        configure_table(self.table)
        self.table.setTextElideMode(Qt.ElideMiddle)
        header = self.table.horizontalHeader()
        header.setStretchLastSection(False)
        header.setSectionResizeMode(QHeaderView.Interactive)
        self.table.setColumnWidth(STATUS_COL, 115)
        self.table.setColumnWidth(LINK_COL, 260)
        self.table.setColumnWidth(TARGET_COL, 260)
        self.table.setColumnWidth(SIZE_COL, 95)
        self.table.setColumnWidth(CREATED_COL, 150)
        self.table.setColumnWidth(ACTION_COL, 230)
        header.setColumnMinWidths(
            {
                STATUS_COL: 110,
                LINK_COL: 135,
                TARGET_COL: 135,
                SIZE_COL: 90,
                CREATED_COL: 140,
                ACTION_COL: 225,
            }
        )
        header.setFlexColumns([LINK_COL, TARGET_COL])
        header.setSortableColumns([STATUS_COL, LINK_COL, TARGET_COL, SIZE_COL, CREATED_COL])
        header.setSectionsClickable(True)
        header.setSortState(-1, SORT_DEFAULT)
        header.sortStateChanged.connect(self._on_sort_changed)
        for column in (STATUS_COL, LINK_COL, TARGET_COL, SIZE_COL, CREATED_COL):
            item = self.table.horizontalHeaderItem(column)
            if item:
                item.setToolTip("点击循环排序：默认 → 升序 → 降序")
        self.table.setContextMenuPolicy(Qt.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._context_menu)
        self.table.doubleClicked.connect(self._open_row)
        self.table.setSelectionMode(QTableWidget.SingleSelection)
        table_card.body.addWidget(self.table, 1)

        footer = QHBoxLayout()
        self.status_label = muted_label("")
        footer.addWidget(self.status_label, 1)
        self.hint = muted_label("提示：断开时默认把数据还原到源路径，确保应用继续正常使用。", "Tiny")
        footer.addWidget(self.hint)
        table_card.body.addLayout(footer)
        root.addWidget(table_card, 1)

        self._readonly_hint_update()
        self._loading = LoadingOverlay(self, "正在刷新")
        QTimer.singleShot(0, self.refresh)

    # ---------- 数据加载 ----------
    def refresh(self, quiet: bool = False) -> None:
        if self.isVisible() and not quiet:
            self._loading.start("正在刷新")
        all_records = self.records.active_records()
        records = [r for r in all_records if not scan_blocked_reason(r.link_path)]
        records.sort(key=lambda r: r.link_path.lower())
        self._states = {}
        self._fill_table(records)
        if not records:
            self._loading.stop()
            if all_records:
                self.status_label.setText("台账中的联结都位于系统目录，已按安全策略隐藏。")
            else:
                self.status_label.setText("还没有已建立的联结。去“文件夹浏览”页选择文件夹开始迁移吧。")
            return
        pairs = [(r.link_path, r.target_path) for r in records]
        self._validate_gen += 1
        generation = self._validate_gen
        self.status_label.setText("正在刷新")
        worker = ValidateWorker(pairs, self)
        worker.done.connect(lambda states, g=generation: self._on_validated(g, states))
        worker.finished.connect(worker.deleteLater)
        self._validate_worker = worker
        worker.start()

    def _fill_table(self, records: list[JunctionRecord]) -> None:
        self._cancel_size_scan()
        self._records = list(records)
        records = self._sorted_records(records)
        self.table.setRowCount(0)
        self._rows = []
        self._disconnect_buttons = []
        self._size_pending = []
        self._size_links = {}
        pending_seen: set[str] = set()
        busy_any = False
        for record in records:
            row = self.table.rowCount()
            self.table.insertRow(row)
            self.table.setRowHeight(row, 48)
            state = self._states.get(os.path.normcase(record.link_path))
            if state:
                text, color = _STATE_TEXT.get(state, _STATE_TEXT["missing"])
                status_item = QTableWidgetItem(text)
                status_item.setForeground(QColor(color))
            else:
                status_item = QTableWidgetItem("检查中…")
                status_item.setForeground(QColor(MUTED))
            status_item.setData(Qt.UserRole, record.link_path)
            self.table.setItem(row, STATUS_COL, status_item)

            link_item = QTableWidgetItem(record.link_path)
            info = read_reparse(record.link_path) if record.target_path else None
            if info and info.is_symlink:
                link_item.setToolTip(f"{record.link_path}\n类型：目录符号链接")
            elif info and info.is_junction:
                link_item.setToolTip(f"{record.link_path}\n类型：目录联结")
            else:
                link_item.setToolTip(record.link_path)
            self.table.setItem(row, LINK_COL, link_item)

            target_item = QTableWidgetItem(record.target_path or "（未记录真实位置）")
            target_item.setToolTip(record.target_path)
            self.table.setItem(row, TARGET_COL, target_item)

            if record.size_bytes is not None:
                size_item = QTableWidgetItem(human_size(record.size_bytes))
                size_item.setToolTip("已记录的真实路径大小")
            elif not record.target_path or not os.path.isdir(record.target_path):
                size_item = QTableWidgetItem("—")
                size_item.setForeground(QColor(MUTED))
                size_item.setToolTip("真实路径不存在，无法计算大小")
            elif scan_blocked_reason(record.target_path):
                size_item = QTableWidgetItem("—")
                size_item.setForeground(QColor(MUTED))
                size_item.setToolTip("真实路径位于系统保护区域，不扫描其大小")
            else:
                cached = self.scanner.cached(record.target_path)
                if cached is not None:
                    size_item = QTableWidgetItem(human_size(cached.bytes))
                    size_item.setToolTip(f"{cached.files} 个文件")
                else:
                    size_item = QTableWidgetItem("计算中…")
                    size_item.setForeground(QColor(MUTED))
                    size_item.setToolTip("正在自动计算真实路径大小")
                    busy_any = True
                    key = os.path.normcase(os.path.abspath(record.target_path))
                    self._size_links.setdefault(key, []).append(record.link_path)
                    if key not in pending_seen:
                        pending_seen.add(key)
                        self._size_pending.append(record.target_path)
            self.table.setItem(row, SIZE_COL, size_item)

            created = record.created_at.replace("T", " ")[:16] if record.created_at else "未记录"
            time_item = QTableWidgetItem(created)
            time_item.setForeground(QColor(MUTED))
            self.table.setItem(row, CREATED_COL, time_item)

            action_wrap = QWidget()
            action_layout = QHBoxLayout(action_wrap)
            action_layout.setContentsMargins(0, 0, 6, 0)
            action_layout.setSpacing(6)
            action_layout.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
            open_link = make_button("打开", "smallprimary")
            open_link.setFixedHeight(27)
            open_link.setToolTip("打开原位置的联结（会进入真实数据）")
            open_link.clicked.connect(
                lambda _=False, r=record: self._open_record(r)
            )
            action_layout.addWidget(open_link)
            open_target = make_button("目标", "small")
            open_target.setFixedHeight(27)
            open_target.setToolTip("打开真实数据所在位置")
            open_target.clicked.connect(
                lambda _=False, r=record: self._open_checked(r.target_path, "真实路径")
            )
            action_layout.addWidget(open_target)
            disconnect = make_button("断开", "smalldanger")
            disconnect.setFixedHeight(27)
            disconnect.setEnabled(not self._read_only)
            if self._read_only:
                disconnect.setToolTip("只读模式下不能断开联结")
            disconnect.clicked.connect(lambda _=False, r=record: self._disconnect(r))
            action_layout.addWidget(disconnect)
            self._disconnect_buttons.append(disconnect)
            self.table.setCellWidget(row, ACTION_COL, action_wrap)
            self._rows.append((record, row))
        self.count_label.setText(f"共 {len(records)} 个")
        self._apply_filter()
        if busy_any:
            self._start_busy_animation()
        self._start_size_scan()

    def _on_validated(self, generation: int, states: list[tuple[str, str]]) -> None:
        if generation != self._validate_gen:
            return
        self._validate_worker = None
        self._loading.stop()
        self._states = {os.path.normcase(link): state for link, state in states}
        for record, row in self._rows:
            state = self._states.get(os.path.normcase(record.link_path), "missing")
            item = self.table.item(row, STATUS_COL)
            if not item:
                continue
            text, color = _STATE_TEXT.get(state, _STATE_TEXT["missing"])
            item.setText(text)
            item.setForeground(QColor(color))
            tips = {
                "ok": "联结正常，真实数据可访问。",
                "missing": "联结不存在（可能被手动删除，或记录已过期）。",
                "target_missing": "目标位置不存在（磁盘可能被拔出，或数据被移动/删除）。",
                "changed": "联结指向的目标位置与台账记录不一致。",
                "denied": "联结存在，但当前暂时无法访问目标（可能被安全软件占用或权限受限）。稍后点“刷新”可重试。",
            }
            item.setToolTip(tips.get(state, ""))
        if self._sort_col == STATUS_COL and self._sort_state != SORT_DEFAULT:
            self._fill_table(self._records)
            self._update_counts()
            return
        self._update_counts()
        self._apply_filter()

    def _update_counts(self) -> None:
        total = len(self._rows)
        ok = sum(1 for r, _ in self._rows if self._states.get(os.path.normcase(r.link_path)) == "ok")
        bad = total - ok
        if total:
            self.count_label.setText(f"共 {total} 个")
            self.status_label.setText(f"● 正常 {ok} 个    ⚠ 异常 {bad} 个")
            self.status_label.setStyleSheet(
                f"color:{'#15803D' if bad == 0 else BAD}; font-weight:600;"
            )
        else:
            self.count_label.setText("")
            self.status_label.setText("还没有已建立的联结。")

    # ---------- 排序 ----------
    def _on_sort_changed(self, column: int, state: str) -> None:
        self._sort_col = column
        self._sort_state = state
        self._fill_table(self._records)

    def _record_size(self, record: JunctionRecord) -> int | None:
        if record.size_bytes is not None:
            return record.size_bytes
        if not record.target_path or not os.path.isdir(record.target_path):
            return None
        cached = self.scanner.cached(record.target_path)
        return cached.bytes if cached is not None else None

    def _sorted_records(self, records: list[JunctionRecord]) -> list[JunctionRecord]:
        records = list(records)
        if self._sort_state == SORT_DEFAULT or self._sort_col < 0:
            return records
        descending = self._sort_state == SORT_DESC
        if self._sort_col == STATUS_COL:
            ranks = {"ok": 0, "changed": 1, "denied": 2, "target_missing": 3, "missing": 4}
            records.sort(
                key=lambda r: (
                    ranks.get(self._states.get(os.path.normcase(r.link_path)), 4),
                    r.link_path.lower(),
                ),
                reverse=descending,
            )
        elif self._sort_col == LINK_COL:
            records.sort(key=lambda r: r.link_path.lower(), reverse=descending)
        elif self._sort_col == TARGET_COL:
            records.sort(
                key=lambda r: ((r.target_path or "").lower(), r.link_path.lower()),
                reverse=descending,
            )
        elif self._sort_col == SIZE_COL:
            known = [r for r in records if self._record_size(r) is not None]
            unknown = [r for r in records if self._record_size(r) is None]
            known.sort(
                key=lambda r: (self._record_size(r), r.link_path.lower()),
                reverse=descending,
            )
            records = known + sorted(unknown, key=lambda r: r.link_path.lower())
        elif self._sort_col == CREATED_COL:
            records.sort(
                key=lambda r: (r.created_at or "", r.link_path.lower()),
                reverse=descending,
            )
        return records

    # ---------- 搜索过滤 ----------
    def _apply_filter(self) -> None:
        needle = self.search.text().strip().lower()
        visible = 0
        for record, row in self._rows:
            match = (
                not needle
                or needle in record.link_path.lower()
                or needle in (record.target_path or "").lower()
                or needle in os.path.basename(record.link_path).lower()
            )
            self.table.setRowHidden(row, not match)
            if match:
                visible += 1
        if self._rows and needle:
            self.count_label.setText(f"显示 {visible} / 共 {len(self._rows)} 个")
        elif self._rows:
            self.count_label.setText(f"共 {len(self._rows)} 个")

    # ---------- 行操作 ----------
    def _record_for_row(self, row: int) -> JunctionRecord | None:
        for record, r in self._rows:
            if r == row:
                return record
        return None

    def _open_checked(self, path: str, label: str) -> None:
        if not path:
            show_error(self, "无法打开", f"没有记录{label}。")
            return
        reason = scan_blocked_reason(path)
        if reason:
            show_error(
                self,
                "已阻止打开系统路径",
                f"“{path}”\n\n{reason}。为避免误操作系统文件，程序不会打开该位置。",
            )
            return
        if not open_path(self, path):
            self.refresh(quiet=True)

    def _open_record(self, record: JunctionRecord) -> None:
        for path in (record.link_path, record.target_path):
            if path and scan_blocked_reason(path):
                show_error(
                    self,
                    "已阻止打开系统路径",
                    f"该联结涉及系统保护目录：\n“{path}”\n\n"
                    "为避免误操作系统文件，程序不会打开该位置。",
                )
                return
        if not open_path(self, record.link_path):
            self.refresh(quiet=True)

    def _open_row(self, index) -> None:
        record = self._record_for_row(index.row())
        if record:
            self._open_record(record)

    # ---------- 自动大小 ----------
    def _start_busy_animation(self) -> None:
        if not self.isVisible() or self._busy_timer.isActive():
            return
        self._busy_step = 0
        self._busy_timer.start()

    def _tick_busy_sizes(self) -> None:
        busy = False
        self._busy_step = (self._busy_step + 1) % 4
        dots = "." * self._busy_step
        for _record, row in self._rows:
            item = self.table.item(row, SIZE_COL)
            if item is not None and item.text().startswith("计算中"):
                item.setText("计算中" + (dots or "…"))
                busy = True
        if not busy:
            self._busy_timer.stop()

    def _cancel_size_scan(self) -> None:
        worker = self._size_worker
        self._size_worker = None
        self._size_gen += 1
        if worker is not None:
            worker.cancel()
            self._workers.append(worker)

    def _start_size_scan(self) -> None:
        if self._size_worker is not None or not self.isVisible():
            return
        targets = self._size_pending
        if not targets:
            return
        self._size_pending = []
        self._size_gen += 1
        generation = self._size_gen
        worker = JunctionSizesWorker(self.scanner, targets, self)
        worker.one.connect(
            lambda target, result, g=generation: self._on_size_auto(g, target, result)
        )
        worker.finished_all.connect(lambda g=generation: self._on_sizes_finished(g))
        worker.finished.connect(worker.deleteLater)
        self._size_worker = worker
        worker.start()

    def _on_sizes_finished(self, generation: int) -> None:
        if generation != self._size_gen:
            return
        self._size_worker = None
        if self._sort_col == SIZE_COL and self._sort_state != SORT_DEFAULT:
            self._fill_table(self._records)
            return
        self._start_size_scan()

    def _on_size_auto(self, generation: int, target: str, result) -> None:
        if generation != self._size_gen:
            return
        key = os.path.normcase(os.path.abspath(target))
        for link in self._size_links.get(key, []):
            row = next((r for rec, r in self._rows if rec.link_path == link), None)
            if row is None:
                continue
            item = self.table.item(row, SIZE_COL)
            if item is None:
                continue
            if result is None:
                item.setText("—")
                item.setForeground(QColor(MUTED))
                item.setToolTip("无法读取真实路径的大小，可右键重新计算")
            else:
                item.setText(human_size(result.bytes))
                item.setForeground(QColor("#1F2937"))
                item.setToolTip(f"{result.files} 个文件")
                for record, r in self._rows:
                    if r == row:
                        record.size_bytes = result.bytes
                        break
                self.records.update_size(link, result.bytes)

    def _calculate_target_size(self, record: JunctionRecord) -> None:
        if not record.target_path or not os.path.isdir(record.target_path):
            show_error(self, "无法计算大小", "目标位置不存在，可能已经失效。")
            return
        if scan_blocked_reason(record.target_path):
            show_error(self, "无法计算大小", "真实路径位于系统保护区域，为避免误操作系统文件，不扫描其大小。")
            return
        row = next((r for rec, r in self._rows if rec is record), None)
        if row is not None:
            item = self.table.item(row, SIZE_COL)
            if item:
                item.setText("计算中…")
                item.setForeground(QColor(MUTED))
                self._start_busy_animation()
        worker = TargetSizeWorker(self.scanner, record.target_path, self)
        worker.done.connect(lambda path, result, rec=record: self._on_target_size(rec, result))
        worker.finished.connect(worker.deleteLater)
        self._workers.append(worker)
        worker.start()

    def _on_target_size(self, record: JunctionRecord, result) -> None:
        row = next((r for rec, r in self._rows if rec.link_path == record.link_path), None)
        if result is not None:
            self.records.update_size(record.link_path, result.bytes)
            record.size_bytes = result.bytes
        if row is not None:
            item = self.table.item(row, SIZE_COL)
            if item:
                if result is None:
                    item.setText("计算失败")
                    item.setForeground(QColor(BAD))
                else:
                    item.setText(human_size(result.bytes))
                    item.setForeground(QColor("#1F2937"))
                    item.setToolTip(f"{result.files} 个文件")
        if self._sort_col == SIZE_COL and self._sort_state != SORT_DEFAULT:
            self._fill_table(self._records)

    # ---------- 断开 ----------
    def _disconnect(self, record: JunctionRecord) -> None:
        if self._read_only:
            show_info(self, "只读模式", "当前处于只读模式，不能断开联结。请在“设置”中关闭只读模式。")
            return
        self._cancel_size_scan()
        dialog = RemoveJunctionDialog(
            self, record.link_path, record.target_path, record.size_bytes
        )
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        mode = dialog.mode
        started = time.perf_counter()
        if mode == RemoveJunctionDialog.MODE_RESTORE:
            self._restore_and_disconnect(record, started)
            return

        try:
            remove_junction(record.link_path)
        except ToolError as exc:
            self.logs.append(
                LogEntry.new(
                    "remove_junction",
                    "failed",
                    link_path=record.link_path,
                    target_path=record.target_path,
                    size_bytes=record.size_bytes,
                    duration_sec=time.perf_counter() - started,
                    error_code=exc.info.code,
                    error_raw=exc.info.raw,
                    error_message=exc.info.message,
                )
            )
            show_error(self, "断开联结失败", exc.info)
            self.data_changed.emit()
            return

        target_error = ""
        target_deleted = False
        if mode == RemoveJunctionDialog.MODE_DELETE:
            target_error, target_deleted = self._delete_target_with_progress(record)

        self.records.mark_removed(record.link_path)
        message = None
        if target_error:
            message = f"联结已断开，但目标数据删除失败：{target_error}"
        self.logs.append(
            LogEntry.new(
                "remove_junction",
                "success",
                link_path=record.link_path,
                target_path=record.target_path,
                size_bytes=record.size_bytes,
                duration_sec=time.perf_counter() - started,
                error_message=message,
                extra={
                    "target_deleted": target_deleted,
                    "restored": False,
                    "mode": mode,
                },
            )
        )
        if target_error:
            show_error(self, "目标数据删除失败", target_error)
        elif mode == RemoveJunctionDialog.MODE_DELETE:
            show_info(
                self,
                "已断开并删除真实数据",
                "联结和真实路径中的数据都已删除。",
                details=record.target_path,
                level="info",
            )
        else:
            show_info(
                self,
                "已断开联结（未还原数据）",
                "原路径已经消失，真实数据仍完整保存在真实路径。\n"
                "依赖原路径的应用可能暂时无法使用，请把数据手动放回原位置后再打开应用。",
                details=record.target_path,
                level="warning",
            )
        self.data_changed.emit()
        self.refresh()

    def _restore_and_disconnect(self, record: JunctionRecord, started: float) -> None:
        dialog = ScanProgressDialog(
            self,
            "还原并断开联结",
            icon_kind="refresh",
            accent=GOOD,
            tint="#F0FDF4",
            subtitle="正在把真实数据安全地放回源路径",
            hint="先复制并逐项校验，确认无误后才会移除联结；期间可以取消。",
            cancel_text="取消还原",
            determinate=True,
        )
        dialog.setWindowModality(Qt.WindowModal)
        dialog.set_status("正在检查源路径和可用空间…")
        worker = RestoreWorker(self.service, record.link_path, record.target_path, self)
        outcome: dict = {}

        def on_progress(progress) -> None:
            dialog.set_status(progress.message)
            dialog.set_progress(progress.bytes_done, progress.bytes_total)
            dialog.set_cancel_enabled(progress.cancelable)

        def on_done(result) -> None:
            outcome["result"] = result
            loop.quit()

        def on_failed(info) -> None:
            outcome["error"] = info
            loop.quit()

        def on_cancelled() -> None:
            outcome["cancelled"] = True
            loop.quit()

        loop = QEventLoop(self)
        worker.progress.connect(on_progress)
        worker.done.connect(on_done)
        worker.failed.connect(on_failed)
        worker.cancelled.connect(on_cancelled)
        worker.finished.connect(loop.quit)
        worker.finished.connect(worker.deleteLater)
        dialog.canceled.connect(worker.cancel)
        dialog.show()
        worker.start()
        loop.exec()
        dialog.finish()

        if "error" in outcome:
            info = outcome["error"]
            self.logs.append(
                LogEntry.new(
                    "remove_junction",
                    "failed",
                    link_path=record.link_path,
                    target_path=record.target_path,
                    size_bytes=record.size_bytes,
                    duration_sec=time.perf_counter() - started,
                    error_code=info.code,
                    error_raw=info.raw,
                    error_message=info.message,
                    extra={"restored": False, "mode": "restore"},
                )
            )
            show_error(self, "还原并断开失败", info)
            self.data_changed.emit()
            self.refresh()
            return

        if outcome.get("cancelled"):
            show_info(
                self,
                "已取消还原",
                "联结和真实数据都没有改变，应用仍可继续使用原路径。",
                level="info",
            )
            return

        result = outcome.get("result")
        if result is None:
            show_error(
                self,
                "还原并断开失败",
                "还原操作意外结束，请检查源路径和真实路径后再试。",
            )
            self.data_changed.emit()
            self.refresh()
            return

        self.records.mark_removed(record.link_path)
        warning = result.warning
        message = f"数据已还原，但真实路径副本清理失败：{warning}" if warning else None
        self.logs.append(
            LogEntry.new(
                "remove_junction",
                "success",
                link_path=record.link_path,
                target_path=record.target_path,
                size_bytes=result.bytes,
                files=result.files,
                duration_sec=time.perf_counter() - started,
                error_message=message,
                extra={
                    "target_deleted": result.target_deleted,
                    "restored": True,
                    "mode": "restore",
                },
            )
        )
        if warning:
            show_info(
                self,
                "数据已还原，但副本未清理",
                "原路径已经恢复，应用可以继续正常使用。\n"
                "真实路径上的副本未能完全删除，可能仍有残留，请稍后手动检查。",
                details=warning,
                level="warning",
            )
        else:
            show_info(
                self,
                "还原完成",
                "真实数据已安全放回原路径，应用可以继续正常使用。\n"
                "真实路径上的副本已经清理。",
                level="success",
            )
        self.data_changed.emit()
        self.refresh()

    def _delete_target_with_progress(self, record: JunctionRecord) -> tuple[str, bool]:
        dialog = ScanProgressDialog(
            self,
            "删除真实数据",
            icon_kind="close",
            accent=BAD,
            tint="#FEF2F2",
            subtitle="正在永久删除真实路径中的数据",
            hint="删除后无法通过回收站恢复，请勿关闭程序。",
            cancel_text="",
        )
        dialog.setWindowModality(Qt.WindowModal)
        dialog.set_cancel_enabled(False)
        dialog.set_status("正在删除真实路径中的数据，请稍候…")
        worker = DeleteTargetWorker(self.service, record.target_path, self)
        loop = QEventLoop(self)
        worker.finished.connect(loop.quit)
        worker.finished.connect(worker.deleteLater)
        dialog.show()
        worker.start()
        loop.exec()
        dialog.finish()
        if worker.failed_message:
            return worker.failed_message, False
        return "", True

    # ---------- 扫描 ----------
    def _custom_scan(self) -> None:
        dialog = WatchPathsDialog(self, self._watch_paths)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        self._watch_paths = dialog.paths()
        roots = [p for p in self._watch_paths if os.path.isdir(p)]
        if not roots:
            show_info(self, "没有可扫描的路径", "请至少添加一个存在且可访问的文件夹，然后再扫描。")
            return
        blocked = [p for p in roots if scan_root_blocked_reason(p)]
        if blocked:
            roots = [p for p in roots if p not in blocked]
        if not roots:
            show_info(
                self,
                "没有可扫描的路径",
                "所选目录都属于系统保护区域，已按安全策略跳过。请选择用户文件夹再扫描。",
            )
            return
        missing = sum(1 for p in self._watch_paths if not os.path.isdir(p))
        notes = []
        if missing:
            notes.append(f"其中 {missing} 个路径当前不存在，将自动跳过。")
        if blocked:
            notes.append(f"其中 {len(blocked)} 个系统目录已自动跳过。")
        note = ("\n" + "\n".join(notes)) if notes else ""
        confirm = ScanConfirmDialog(
            self,
            "自定义路径扫描",
            f"将在 {len(roots)} 个自定义目录下查找目录联结和符号链接（含全部子目录）。"
            f"\n扫描不会修改任何文件，期间可以随时取消。{note}",
            icon_kind="folder-scan",
            accent="#2F6BFF",
            tint="#EEF3FF",
        )
        if confirm.exec() != QDialog.DialogCode.Accepted:
            return
        self._run_scan(roots, depth=None, title="自定义路径扫描")

    def _scan_all_disks(self) -> None:
        disks = [d for d in list_disks() if d.is_ntfs]
        if not disks:
            show_info(self, "没有可用磁盘", "没有找到 NTFS 磁盘，无法扫描。")
            return
        dialog = ScanDisksDialog(self, disks)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        chosen = set(dialog.selected_mounts())
        roots = [d.mountpoint for d in disks if d.mountpoint in chosen]
        if not roots:
            show_info(self, "没有选择磁盘", "请至少勾选一个要扫描的磁盘。")
            return
        self._run_scan(roots, depth=None, title="全盘扫描", icon_kind="disk", accent=WARN, tint="#FFF7ED")

    def _run_scan(
        self,
        roots: list[str],
        depth: int | None,
        title: str,
        icon_kind: str = "folder-scan",
        accent: str = "#2F6BFF",
        tint: str = "#EEF3FF",
    ) -> None:
        if self._scan_dialog is not None:
            return
        dialog = ScanProgressDialog(self, title, icon_kind=icon_kind, accent=accent, tint=tint)
        dialog.setWindowModality(Qt.WindowModal)
        worker = ScanJunctionsWorker(roots, depth, threading.Event(), self)
        dialog.canceled.connect(worker.cancel)
        worker.progress.connect(dialog.set_status)
        worker.done.connect(lambda items, w=worker, d=dialog: self._scan_done(w, d, items))
        worker.finished.connect(worker.deleteLater)
        self._scan_dialog = dialog
        self._scan_worker = worker
        dialog.show()
        worker.start()

    def _scan_done(self, worker, dialog, items: list[tuple[str, str | None]]) -> None:
        cancelled = dialog.was_cancelled
        dialog.finish()
        self._scan_dialog = None
        if cancelled:
            return
        items = [(path, target) for path, target in items if not scan_blocked_reason(path)]
        if not items:
            show_info(self, "扫描完成", "没有发现可加入台账的目录联结或符号链接（系统目录已自动跳过）。")
            return
        existing = {os.path.normcase(r.link_path) for r in self.records.active_records()}
        result_dialog = ScanResultsDialog(self, items, existing)
        if result_dialog.exec() != QDialog.DialogCode.Accepted:
            return
        added = 0
        for path, target in result_dialog.accepted:
            self.records.upsert(
                link_path=path,
                target_path=target or "",
                size_bytes=None,
                source="scan",
                created_at=None,
            )
            added += 1
        if added:
            show_info(self, "已加入台账", f"已把 {added} 个联结加入台账。", level="success")
            self.refresh()

    # ---------- 右键菜单 ----------
    def _context_menu(self, pos) -> None:
        row = self.table.rowAt(pos.y())
        record = self._record_for_row(row) if row >= 0 else None
        if not record:
            return
        menu = QMenu(self)
        menu.addAction("打开源路径", lambda: self._open_record(record))
        menu.addAction("打开真实路径", lambda: self._open_checked(record.target_path, "真实路径"))
        menu.addAction("复制源路径", lambda: self._copy(record.link_path))
        menu.addAction("复制真实路径", lambda: self._copy(record.target_path))
        menu.addAction("重新计算大小", lambda: self._calculate_target_size(record))
        menu.addSeparator()
        if not self._read_only:
            menu.addAction("断开联结…", lambda: self._disconnect(record))
        else:
            action = menu.addAction("断开联结（只读模式已禁用）")
            action.setEnabled(False)
        menu.addAction("从台账移除记录…", lambda: self._remove_record(record))
        menu.exec(QCursor.pos())

    def _copy(self, text: str) -> None:
        QApplication.clipboard().setText(text or "")

    def _remove_record(self, record: JunctionRecord) -> None:
        if os.path.lexists(record.link_path):
            message = "该联结仍然存在。这里只删除台账记录，不会断开联结或删除任何数据。确定继续吗？"
        else:
            message = "该联结已不存在。确定从台账中移除这条记录吗？"
        if not ask_confirm(self, "从台账移除", message, "移除记录", "取消", danger=True):
            return
        self.records.remove_forever(record.link_path)
        self.refresh()

    # ---------- 状态 ----------
    def apply_config(self) -> None:
        self._read_only = self.config.read_only
        self._readonly_hint_update()
        for button in self._disconnect_buttons:
            button.setEnabled(not self._read_only)
            if self._read_only:
                button.setToolTip("只读模式下不能断开联结")
            else:
                button.setToolTip("")
        self.refresh()

    def _readonly_hint_update(self) -> None:
        if self._read_only:
            self.readonly_hint.show()
        else:
            self.readonly_hint.hide()

    def set_search(self, text: str) -> None:
        self.search.setText(text)

    def shutdown(self) -> None:
        self._loading.stop(immediate=True)
        self._busy_timer.stop()
        scan_worker = getattr(self, "_scan_worker", None)
        if scan_worker and scan_worker.isRunning():
            scan_worker.cancel()
        size_worker = self._size_worker
        if size_worker is not None:
            size_worker.cancel()
        workers = [self._validate_worker, size_worker] + list(self._workers)
        if scan_worker:
            workers.append(scan_worker)
        for worker in workers:
            try:
                if worker and worker.isRunning():
                    worker.wait(8000)
            except RuntimeError:
                continue

    def showEvent(self, event):
        super().showEvent(event)
        if hasattr(self, "table") and self._rows:
            self._update_counts()
            if self._validate_worker and self._validate_worker.isRunning():
                self._loading.start("正在刷新")
            self._start_busy_animation()
            self._start_size_scan()

    def hideEvent(self, event):
        self._busy_timer.stop()
        self._loading.stop(immediate=True)
        super().hideEvent(event)