from __future__ import annotations

import math
from datetime import datetime, time
from time import monotonic

from PySide6.QtCore import QDate, QTimer, Qt, Signal
from PySide6.QtGui import QColor, QTextCharFormat, QCursor
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QDateEdit,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMenu,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from core.errors import humanize
from core.folder_scanner import format_duration, human_size
from core.log_service import ACTION_LABELS, ACTIONS, LogEntry, LogService, RESULT_LABELS, RESULTS
from .dialogs import MessageDialog, ask_confirm, show_error, show_info
from .theme import BAD, GOOD, MUTED, WARN
from .widgets import (
    SORT_DEFAULT,
    SORT_DESC,
    ButtonSpinner,
    Card,
    DropdownComboBox,
    LoadingOverlay,
    TableHeader,
    make_button,
    muted_label,
)

PAGE_SIZE = 50
_ACTION_ICONS = {
    "create_junction": "🔗",
    "remove_junction": "✂",
    "migrate": "📦",
    "verify": "🔍",
    "resume": "♻",
}
_RESULT_ICONS = {"success": "✅", "failed": "❌", "pending": "⏳"}


class LogsPage(QWidget):
    manage_requested = Signal(str)

    def __init__(self, logs: LogService, parent=None):
        super().__init__(parent)
        self.logs = logs
        self._filtered: list[LogEntry] = []
        self._base_entries: list[LogEntry] = []
        self._page = 1
        self._sort_col = -1
        self._sort_state = SORT_DEFAULT
        self._last_toggle_item: QTreeWidgetItem | None = None
        self._last_toggle_at = 0.0
        self._last_click_item: QTreeWidgetItem | None = None
        self._last_click_at = 0.0
        self._double_item: QTreeWidgetItem | None = None
        self._double_until = 0.0
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(250)
        self._search_timer.timeout.connect(self._reset_and_reload)
        self._date_timer = QTimer(self)
        self._date_timer.setSingleShot(True)
        self._date_timer.setInterval(200)
        self._date_timer.timeout.connect(self._reset_and_reload)
        self._refresh_spin_timer = QTimer(self)
        self._refresh_spin_timer.setSingleShot(True)
        self._refresh_spin_timer.setInterval(450)
        self._refresh_spin_timer.timeout.connect(self._stop_refresh_spin)

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 10, 16, 10)
        root.setSpacing(8)

        filter_card = Card()
        row1 = QHBoxLayout()
        title = QLabel("操作日志")
        title.setObjectName("SectionTitle")
        row1.addWidget(title)
        row1.addSpacing(12)
        self.action_combo = DropdownComboBox()
        self.action_combo.addItem("全部类型", "")
        for action in ACTIONS:
            self.action_combo.addItem(
                f"{_ACTION_ICONS.get(action, '•')} {ACTION_LABELS[action]}", action
            )
        self.action_combo.setMinimumWidth(126)
        self.action_combo.setToolTip("按操作类型筛选日志")
        self.action_combo.currentIndexChanged.connect(self._reset_and_reload)
        row1.addWidget(self.action_combo)
        self.result_combo = DropdownComboBox()
        self.result_combo.addItem("全部结果", "")
        for result in RESULTS:
            self.result_combo.addItem(
                f"{_RESULT_ICONS.get(result, '')} {RESULT_LABELS[result]}", result
            )
        self.result_combo.setMinimumWidth(120)
        self.result_combo.setToolTip("按执行结果筛选日志")
        self.result_combo.currentIndexChanged.connect(self._reset_and_reload)
        row1.addWidget(self.result_combo)
        self.search = QLineEdit()
        self.search.setPlaceholderText("搜索路径 / 名称 / 失败原因…")
        self.search.setClearButtonEnabled(True)
        self.search.setToolTip("输入关键词后自动筛选；按回车立即筛选")
        self.search.textChanged.connect(lambda _: self._search_timer.start())
        self.search.returnPressed.connect(self._apply_filters_now)
        row1.addWidget(self.search, 1)
        self.refresh_btn = make_button("刷新", "ghost")
        self.refresh_btn.clicked.connect(self._manual_refresh)
        row1.addWidget(self.refresh_btn)
        self._refresh_spinner = ButtonSpinner(self.refresh_btn, "#475569", self)
        export = make_button("导出", "ghost")
        export.clicked.connect(self._export)
        row1.addWidget(export)
        clear = make_button("清空日志", "danger")
        clear.clicked.connect(self._clear)
        row1.addWidget(clear)
        filter_card.body.addLayout(row1)

        row2 = QHBoxLayout()
        self.date_check = QCheckBox("按日期筛选")
        self.date_check.toggled.connect(self._toggle_dates)
        row2.addWidget(self.date_check)
        today = QDate.currentDate()
        self._syncing_dates = False
        self._calendar_gray_dates: dict[QDateEdit, list[QDate]] = {}
        self.date_start = QDateEdit(today.addDays(-30))
        self.date_end = QDateEdit(today)
        for edit, tip in (
            (self.date_start, "开始日期：不能晚于结束日期，且不能选择未来日期"),
            (self.date_end, "结束日期：不能早于开始日期，且不能选择未来日期"),
        ):
            edit.setCalendarPopup(True)
            edit.setDisplayFormat("yyyy-MM-dd")
            edit.setMaximumDate(today)
            edit.setEnabled(False)
            edit.setToolTip(tip)
        for edit in (self.date_start, self.date_end):
            calendar = edit.calendarWidget()
            if calendar is not None:
                calendar.currentPageChanged.connect(
                    lambda _y, _m: self._refresh_calendar_gray()
                )
        self.date_start.dateChanged.connect(self._on_date_changed)
        self.date_end.dateChanged.connect(self._on_date_changed)
        self._sync_date_ranges()
        row2.addWidget(self.date_start)
        to_label = QLabel("至")
        to_label.setStyleSheet(f"color:{MUTED};")
        row2.addWidget(to_label)
        row2.addWidget(self.date_end)
        self.reset_btn = make_button("重置筛选", "ghost")
        self.reset_btn.setToolTip("清除类型、结果、日期和搜索条件")
        self.reset_btn.setEnabled(False)
        self.reset_btn.clicked.connect(self._reset_filters)
        row2.addWidget(self.reset_btn)
        row2.addStretch(1)
        self.summary = muted_label("")
        row2.addWidget(self.summary)
        expand = make_button("展开全部", "ghost")
        expand.clicked.connect(lambda: self.tree.expandAll())
        row2.addWidget(expand)
        collapse = make_button("收起全部", "ghost")
        collapse.clicked.connect(lambda: self.tree.collapseAll())
        row2.addWidget(collapse)
        filter_card.body.addLayout(row2)
        self.filter_hint = muted_label("")
        self.filter_hint.setVisible(False)
        filter_card.body.addWidget(self.filter_hint)
        root.addWidget(filter_card)

        tree_card = Card()
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["时间", "类型", "操作对象", "结果"])
        self.tree.setRootIsDecorated(True)
        self.tree.setAlternatingRowColors(True)
        self.tree.setUniformRowHeights(True)
        self.tree.setWordWrap(False)
        self.tree.setExpandsOnDoubleClick(False)
        header = TableHeader(Qt.Horizontal, self.tree)
        self.tree.setHeader(header)
        header.setStretchLastSection(False)
        header.setSectionResizeMode(QHeaderView.Interactive)
        header.setColumnMinWidths({0: 200, 1: 110, 2: 180, 3: 80})
        self.tree.setColumnWidth(0, 205)
        self.tree.setColumnWidth(1, 140)
        self.tree.setColumnWidth(2, 300)
        self.tree.setColumnWidth(3, 110)
        header.setFlexColumns([2])
        header.setSortableColumns([0, 1, 2, 3])
        header.setSectionsClickable(True)
        header.setSortState(-1, SORT_DEFAULT)
        header.sortStateChanged.connect(self._on_sort_changed)
        for column in range(4):
            item = self.tree.headerItem()
            if item:
                item.setToolTip(column, "点击循环排序：默认 → 升序 → 降序")
        self.tree.setContextMenuPolicy(Qt.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self._context_menu)
        self.tree.itemClicked.connect(self._queue_toggle)
        self.tree.itemDoubleClicked.connect(self._cancel_toggle)
        self.tree.itemExpanded.connect(self._ensure_details)
        tree_card.body.addWidget(self.tree, 1)

        pagination = QHBoxLayout()
        self.page_label = muted_label("")
        pagination.addWidget(self.page_label)
        pagination.addStretch(1)
        self.page_buttons = QHBoxLayout()
        self.page_buttons.setSpacing(5)
        pagination.addLayout(self.page_buttons)
        tree_card.body.addLayout(pagination)
        root.addWidget(tree_card, 1)
        self._loading = LoadingOverlay(self, "正在刷新")

        QTimer.singleShot(0, self.reload)

    # ---------- 过滤 ----------
    def _toggle_dates(self, checked: bool) -> None:
        self.date_start.setEnabled(checked)
        self.date_end.setEnabled(checked)
        self._reset_and_reload()

    def _apply_filters_now(self) -> None:
        self._search_timer.stop()
        self._reset_and_reload()

    def _on_date_changed(self, _date: QDate) -> None:
        self._sync_date_ranges()
        self._date_timer.start()

    def _sync_date_ranges(self) -> None:
        if self._syncing_dates:
            return
        self._syncing_dates = True
        try:
            today = QDate.currentDate()
            start = self.date_start.date()
            end = self.date_end.date()
            if start > end:
                self.date_end.setDate(start)
                end = start
            self.date_start.setMaximumDate(end)
            self.date_end.setMinimumDate(start)
            self.date_end.setMaximumDate(today)
            for edit in (self.date_start, self.date_end):
                calendar = edit.calendarWidget()
                if calendar is not None:
                    calendar.setMinimumDate(edit.minimumDate())
                    calendar.setMaximumDate(edit.maximumDate())
            self._refresh_calendar_gray()
        finally:
            self._syncing_dates = False

    def _refresh_calendar_gray(self) -> None:
        fmt = QTextCharFormat()
        fmt.setForeground(QColor("#C7CDD8"))
        for edit in (self.date_start, self.date_end):
            calendar = edit.calendarWidget()
            if calendar is None:
                continue
            for old in self._calendar_gray_dates.get(edit, []):
                calendar.setDateTextFormat(old, QTextCharFormat())
            grayed: list[QDate] = []
            first = QDate(calendar.yearShown(), calendar.monthShown(), 1).addDays(-7)
            for offset in range(49):
                date = first.addDays(offset)
                if date < calendar.minimumDate() or date > calendar.maximumDate():
                    calendar.setDateTextFormat(date, fmt)
                    grayed.append(date)
            self._calendar_gray_dates[edit] = grayed

    def _reset_filters(self) -> None:
        for widget in (self.action_combo, self.result_combo):
            widget.blockSignals(True)
        self.action_combo.setCurrentIndex(0)
        self.result_combo.setCurrentIndex(0)
        for widget in (self.action_combo, self.result_combo):
            widget.blockSignals(False)
        self.search.blockSignals(True)
        self.search.clear()
        self.search.blockSignals(False)
        self.date_check.blockSignals(True)
        self.date_check.setChecked(False)
        self.date_check.blockSignals(False)
        self.date_start.setEnabled(False)
        self.date_end.setEnabled(False)
        today = QDate.currentDate()
        for edit in (self.date_start, self.date_end):
            edit.blockSignals(True)
        self.date_start.setDate(today.addDays(-30))
        self.date_end.setDate(today)
        for edit in (self.date_start, self.date_end):
            edit.blockSignals(False)
        self._sync_date_ranges()
        self._search_timer.stop()
        self._date_timer.stop()
        self._reset_and_reload()

    def _filter_description(self) -> str:
        parts = []
        action = self.action_combo.currentData()
        if action:
            parts.append(f"类型 {ACTION_LABELS.get(action, action)}")
        result = self.result_combo.currentData()
        if result:
            parts.append(f"结果 {RESULT_LABELS.get(result, result)}")
        if self.date_check.isChecked():
            parts.append(
                f"{self.date_start.date().toString('yyyy-MM-dd')} 至 "
                f"{self.date_end.date().toString('yyyy-MM-dd')}"
            )
        needle = self.search.text().strip()
        if needle:
            parts.append(f"关键词“{needle}”")
        return " · ".join(parts)

    def _manual_refresh(self) -> None:
        self._loading.start("正在刷新")
        self._refresh_spinner.start()
        QTimer.singleShot(60, self._finish_manual_refresh)

    def _finish_manual_refresh(self) -> None:
        self._reset_and_reload()
        self._loading.stop()
        self._refresh_spin_timer.start()

    def _stop_refresh_spin(self) -> None:
        self._refresh_spinner.stop()

    def _reset_and_reload(self) -> None:
        self._page = 1
        self.reload()

    def reload(self) -> None:
        action = self.action_combo.currentData() or None
        result = self.result_combo.currentData() or None
        start = end = None
        if self.date_check.isChecked():
            qs = self.date_start.date()
            qe = self.date_end.date()
            start = datetime.combine(qs.toPython(), time.min)
            end = datetime.combine(qe.toPython(), time.min)
        self._base_entries = self.logs.query(
            action=action,
            result=result,
            start=start,
            end=end,
            text=self.search.text(),
        )
        self._apply_log_sort()
        self._render()

    def _on_sort_changed(self, column: int, state: str) -> None:
        self._sort_col = column
        self._sort_state = state
        self._apply_log_sort()
        self._page = 1
        self._render()
        self.tree.scrollToTop()

    def _apply_log_sort(self) -> None:
        entries = list(self._base_entries)
        if self._sort_state == SORT_DEFAULT or self._sort_col < 0:
            self._filtered = entries
            return
        descending = self._sort_state == SORT_DESC
        if self._sort_col == 0:
            key = lambda e: (e.timestamp, e.id)
        elif self._sort_col == 1:
            key = lambda e: (e.action_label, e.timestamp, e.id)
        elif self._sort_col == 2:
            key = lambda e: ((e.object_name or e.link_path).lower(), e.timestamp, e.id)
        else:
            key = lambda e: (e.result_label, e.timestamp, e.id)
        entries.sort(key=key, reverse=descending)
        self._filtered = entries

    # ---------- 渲染 ----------
    def _render(self) -> None:
        self._last_toggle_item = None
        self._last_click_item = None
        self._double_item = None
        self.tree.clear()
        total = len(self._filtered)
        pages = max(1, math.ceil(total / PAGE_SIZE))
        self._page = min(max(1, self._page), pages)
        begin = (self._page - 1) * PAGE_SIZE
        page_entries = self._filtered[begin : begin + PAGE_SIZE]
        for entry in page_entries:
            item = QTreeWidgetItem(self.tree)
            item.setText(0, entry.timestamp.replace("T", " ").replace("-", "-"))
            item.setToolTip(0, entry.timestamp.replace("T", " "))
            item.setText(1, f"{_ACTION_ICONS.get(entry.action, '•')} {entry.action_label}")
            item.setText(2, entry.object_name or entry.link_path or "—")
            item.setToolTip(2, entry.link_path)
            item.setText(3, f"{_RESULT_ICONS.get(entry.result, '')} {entry.result_label}")
            color = {"success": GOOD, "failed": BAD, "pending": WARN}.get(entry.result, MUTED)
            item.setForeground(3, QColor(color))
            if entry.result == "failed":
                item.setForeground(2, QColor(BAD))
            item.setData(0, Qt.UserRole, entry.id)
            placeholder = QTreeWidgetItem(item)
            placeholder.setData(0, Qt.UserRole, "__placeholder__")
        if not page_entries:
            placeholder = QTreeWidgetItem(self.tree)
            placeholder.setText(0, "没有符合条件的日志")
            placeholder.setForeground(0, QColor(MUTED))
            placeholder.setFirstColumnSpanned(True)
        self.summary.setText(f"本页 {len(page_entries)} 条 / 共 {total} 条")
        detail = self._filter_description()
        self.filter_hint.setText(f"当前筛选：{detail}" if detail else "")
        self.filter_hint.setVisible(bool(detail))
        self.reset_btn.setEnabled(bool(detail))
        self.page_label.setText(f"第 {self._page} / {pages} 页" if total else "")
        self._build_page_buttons(pages)

    def _ensure_details(self, item: QTreeWidgetItem) -> None:
        if (
            item.parent()
            or item.childCount() != 1
            or item.child(0).data(0, Qt.UserRole) != "__placeholder__"
        ):
            return
        entry = next((e for e in self._filtered if e.id == item.data(0, Qt.UserRole)), None)
        placeholder = item.takeChild(0)
        del placeholder
        if entry:
            self._add_details(item, entry)

    def _add_details(self, item: QTreeWidgetItem, entry: LogEntry) -> None:
        def add(label: str, value: str, color: str | None = None, tooltip: str | None = None):
            child = QTreeWidgetItem(item)
            child.setText(0, f"{label}：{value}")
            child.setFirstColumnSpanned(True)
            child.setToolTip(0, tooltip or value)
            if color:
                child.setForeground(0, QColor(color))
            return child

        if entry.link_path:
            add("位置", entry.link_path)
        if entry.target_path:
            add("目标", entry.target_path)
        size_text = []
        if entry.size_bytes is not None:
            size_text.append(human_size(entry.size_bytes))
        if entry.files is not None:
            size_text.append(f"{entry.files} 个文件")
        if size_text:
            add("数据量", "，".join(size_text))
        if entry.duration_sec is not None:
            add("耗时", format_duration(entry.duration_sec, precise=True))
        if entry.error_message:
            add("原因", entry.error_message, BAD if entry.result == "failed" else None)
        if entry.error_raw:
            short = entry.error_raw.replace("\r", " ").replace("\n", " ")
            if len(short) > 220:
                short = short[:220] + "…"
            node = add("原始错误", short, MUTED, entry.error_raw)
            node.setData(0, Qt.UserRole + 1, entry.error_raw)
        extra = entry.extra or {}
        if extra.get("restored"):
            add("断开方式", "已还原数据到源路径")
        elif extra.get("mode") == "disconnect":
            add("断开方式", "仅断开，未还原数据")
        if "target_deleted" in extra:
            add("目标数据", "已一并删除" if extra["target_deleted"] else "未删除（保留真实数据）")

    def _build_page_buttons(self, pages: int) -> None:
        while self.page_buttons.count():
            item = self.page_buttons.takeAt(0)
            widget = item.widget()
            if widget:
                widget.deleteLater()
        if pages <= 1:
            return
        prev = make_button("", "ghost", icon="back")
        prev.setToolTip("上一页")
        prev.setFixedWidth(34)
        prev.setEnabled(self._page > 1)
        prev.clicked.connect(lambda: self._goto(self._page - 1))
        self.page_buttons.addWidget(prev)
        for number in self._page_numbers(pages):
            if number is None:
                label = QLabel("…")
                label.setStyleSheet(f"color:{MUTED}; padding:0 4px;")
                self.page_buttons.addWidget(label)
                continue
            btn = make_button(str(number), "primary" if number == self._page else "ghost")
            btn.setFixedWidth(34)
            btn.setEnabled(number != self._page)
            btn.clicked.connect(lambda _=False, n=number: self._goto(n))
            self.page_buttons.addWidget(btn)
        nxt = make_button("", "ghost", icon="forward")
        nxt.setToolTip("下一页")
        nxt.setFixedWidth(34)
        nxt.setEnabled(self._page < pages)
        nxt.clicked.connect(lambda: self._goto(self._page + 1))
        self.page_buttons.addWidget(nxt)

    def _page_numbers(self, pages: int) -> list[int | None]:
        if pages <= 8:
            return list(range(1, pages + 1))
        current = self._page
        numbers: list[int | None] = [1]
        if current > 3:
            numbers.append(None)
        start = max(2, current - 1)
        end = min(pages - 1, current + 1)
        for n in range(start, end + 1):
            numbers.append(n)
        if current < pages - 2:
            numbers.append(None)
        numbers.append(pages)
        return numbers

    def _goto(self, page: int) -> None:
        self._page = page
        self._render()
        self.tree.scrollToTop()

    # ---------- 交互 ----------
    def _queue_toggle(self, item: QTreeWidgetItem, _column: int) -> None:
        """单击立即切换展开状态；双击在第二次点击时撤销，净状态不变。"""
        if item.parent() or not item.childCount():
            return
        now = monotonic()
        interval = QApplication.doubleClickInterval() / 1000
        if item is self._double_item and now <= self._double_until:
            return
        if item is self._last_click_item and now - self._last_click_at <= interval:
            self._last_click_item = None
            self._undo_toggle(item, now, interval)
            self._double_item = item
            self._double_until = now + 0.25
            return
        self._toggle_item(item)
        self._last_click_item = item
        self._last_click_at = now
        self._last_toggle_item = item
        self._last_toggle_at = now

    def _toggle_item(self, item: QTreeWidgetItem) -> None:
        try:
            if item.treeWidget() is self.tree and item.childCount():
                item.setExpanded(not item.isExpanded())
        except RuntimeError:
            pass

    def _undo_toggle(self, item: QTreeWidgetItem, now: float, interval: float) -> None:
        if self._last_toggle_item is item and now - self._last_toggle_at <= interval:
            self._last_toggle_item = None
            self._toggle_item(item)

    def _cancel_toggle(self, item: QTreeWidgetItem, _column: int) -> None:
        """双击不改变展开状态；若第一次单击已执行，则撤销这次切换。"""
        if item.parent():
            return
        now = monotonic()
        if item is self._double_item and now <= self._double_until:
            return
        self._undo_toggle(item, now, QApplication.doubleClickInterval() / 1000)
        self._last_click_item = None
        self._last_toggle_item = None
        self._double_item = item
        self._double_until = now + 0.25

    def _entry_for_item(self, item: QTreeWidgetItem) -> LogEntry | None:
        if not item:
            return None
        if item.parent():
            item = item.parent()
        entry_id = item.data(0, Qt.UserRole)
        if not entry_id:
            return None
        return next((e for e in self._filtered if e.id == entry_id), None)

    def _context_menu(self, pos) -> None:
        item = self.tree.itemAt(pos)
        entry = self._entry_for_item(item)
        if not entry:
            return
        menu = QMenu(self)
        if entry.action == "create_junction" and entry.result == "success":
            menu.addAction("在联结管理中查看", lambda: self.manage_requested.emit(entry.link_path))
        if entry.link_path:
            menu.addAction("复制联结位置", lambda: QApplication.clipboard().setText(entry.link_path))
        if entry.target_path:
            menu.addAction("复制目标位置", lambda: QApplication.clipboard().setText(entry.target_path))
        if entry.error_message:
            menu.addAction("复制失败原因", lambda: QApplication.clipboard().setText(entry.error_message or ""))
        if entry.error_raw:
            menu.addAction("查看原始错误", lambda: self._show_raw(entry))
        menu.addSeparator()
        menu.addAction(
            "复制整条记录",
            lambda: QApplication.clipboard().setText(
                f"{entry.timestamp} | {entry.action_label} | {entry.result_label} | "
                f"{entry.link_path} → {entry.target_path} | {entry.error_message or ''}"
            ),
        )
        menu.exec(QCursor.pos())

    def _show_raw(self, entry: LogEntry) -> None:
        MessageDialog(self, "原始错误", entry.error_message or "原始错误信息", entry.error_raw or "", "error").exec()

    # ---------- 导出 / 清空 ----------
    def _export(self) -> None:
        if not self._filtered:
            show_info(self, "没有可导出的日志", "当前筛选条件下没有日志。")
            return
        default = f"DataBridger日志_{datetime.now().strftime('%Y%m%d_%H%M')}.csv"
        path, selected = QFileDialog.getSaveFileName(
            self,
            "导出日志",
            default,
            "CSV 文件 (*.csv);;文本文件 (*.txt)",
        )
        if not path:
            return
        try:
            if path.lower().endswith(".txt") or "文本" in selected:
                if not path.lower().endswith(".txt"):
                    path += ".txt"
                self.logs.export_text(path, self._filtered)
            else:
                if not path.lower().endswith(".csv"):
                    path += ".csv"
                self.logs.export_csv(path, self._filtered)
        except OSError as exc:
            show_error(self, "导出失败", humanize(exc, context="导出日志失败"))
            return
        show_info(
            self,
            "导出成功",
            f"已导出 {len(self._filtered)} 条日志到：\n{path}",
            details=path,
            level="success",
        )

    def _clear(self) -> None:
        if not self._filtered and not self.logs.all():
            show_info(self, "没有日志", "当前没有日志可清空。")
            return
        if not ask_confirm(
            self,
            "清空全部日志",
            "清空后无法恢复（建议先导出备份）。此操作只删除日志文件内容，不会影响任何联结或数据。",
            ok_text="清空日志",
            cancel_text="取消",
            danger=True,
        ):
            return
        try:
            self.logs.clear()
        except OSError as exc:
            show_error(self, "清空失败", humanize(exc, context="清空日志失败"))
            return
        self._reset_and_reload()
        show_info(self, "已清空", "操作日志已清空。", level="success")

    def set_filter_action(self, action: str) -> None:
        index = self.action_combo.findData(action)
        if index >= 0:
            self.action_combo.setCurrentIndex(index)