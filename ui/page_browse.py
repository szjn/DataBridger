from __future__ import annotations

import os
from datetime import datetime

from PySide6.QtCore import QEvent, QPoint, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QCursor
from PySide6.QtWidgets import (
    QCheckBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMenu,
    QStyledItemDelegate,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
    QPushButton,
)

from core.errors import humanize
from core.folder_scanner import (
    ChildInfo,
    FolderScanner,
    human_size,
    list_children,
    list_disks,
    recommended_folders,
    SizeResult,
)
from core.junction_service import read_reparse
from core.records_store import RecordsStore
from .dialogs import open_path, show_error, show_info
from .theme import BAD, GOOD, MUTED, make_action_icon, make_lock_icon
from .widgets import (
    SORT_DEFAULT,
    SORT_DESC,
    ButtonSpinner,
    Card,
    DiskOverview,
    LoadingOverlay,
    PathBar,
    QuickChips,
    configure_table,
    make_button,
    muted_label,
)
from .workers import SizeScanWorker, TargetSizeWorker

CHECK_COL, NAME_COL, SIZE_COL, TYPE_COL, TIME_COL, ACTION_COL = range(6)


class _CheckCellDelegate(QStyledItemDelegate):
    """勾选列整格可点：默认只有小方格本身响应，这里让整格点击都切换勾选。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._press_cell: tuple[int, int] | None = None

    def editorEvent(self, event, model, option, index):
        if event.type() == QEvent.Type.MouseButtonPress and event.button() == Qt.LeftButton:
            self._press_cell = (index.row(), index.column())
            return False
        if event.type() == QEvent.Type.MouseButtonRelease and event.button() == Qt.LeftButton:
            pressed_here = self._press_cell == (index.row(), index.column())
            self._press_cell = None
            if pressed_here and model.flags(index) & Qt.ItemIsUserCheckable:
                # CheckStateRole 在不同 PySide6 版本可能返回枚举或 int，
                # 直接与 Qt.Checked 比较会恒为 False，导致勾选后永远无法取消
                state = index.data(Qt.CheckStateRole)
                checked_now = state is not None and int(getattr(state, "value", state)) == 2
                new_state = Qt.Unchecked if checked_now else Qt.Checked
                return bool(model.setData(index, new_state, Qt.CheckStateRole))
            return False
        return super().editorEvent(event, model, option, index)


class BrowsePage(QWidget):
    migrate_requested = Signal(object, object)
    manage_requested = Signal(str)

    def __init__(self, config, records: RecordsStore, scanner: FolderScanner, parent=None):
        super().__init__(parent)
        self.config = config
        self.records = records
        self.scanner = scanner
        self.current_path = ""
        self._rows: list[ChildInfo] = []
        self._base_rows: list[ChildInfo] = []
        self._sort_col = -1
        self._sort_state = SORT_DEFAULT
        self._generation = 0
        self._size_worker: SizeScanWorker | None = None
        self._extra_workers: list = []
        self._read_only = config.read_only
        self._filling = False
        self._bulk = False
        self._loaded_once = False
        self._action_buttons: list[tuple[QPushButton, ChildInfo]] = []

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 10, 16, 10)
        root.setSpacing(8)

        disk_card = Card()
        disk_card.body.setContentsMargins(14, 8, 14, 8)
        disk_card.body.setSpacing(4)
        self.disk_overview = DiskOverview()
        self.disk_overview.refresh_requested.connect(lambda: self.refresh_disks(animate=True))
        disk_card.body.addWidget(self.disk_overview)
        root.addWidget(disk_card)

        path_card = Card()
        path_card.body.setContentsMargins(14, 8, 14, 8)
        path_card.body.setSpacing(6)
        self.path_bar = PathBar()
        self.path_bar.navigate.connect(self.go)
        self.path_bar.up_requested.connect(self.go_up)
        self.path_bar.refresh_requested.connect(self.refresh)
        self.path_bar.calculate_requested.connect(self.calculate_all)
        self._size_spinner = ButtonSpinner(self.path_bar.size_btn, "#475569", self)
        path_card.body.addWidget(self.path_bar)
        quick_row = QHBoxLayout()
        quick_row.setSpacing(8)
        quick_row.addWidget(muted_label("快速前往："))
        self.chips = QuickChips()
        self.chips.path_clicked.connect(self.go)
        quick_row.addWidget(self.chips, 1)
        path_card.body.addLayout(quick_row)
        root.addWidget(path_card)

        table_card = Card()
        table_card.body.setContentsMargins(14, 8, 14, 8)
        table_card.body.setSpacing(8)
        head = QHBoxLayout()
        title = QLabel("选择要迁移的文件夹")
        title.setObjectName("SectionTitle")
        head.addWidget(title)
        self.select_all = QCheckBox("全选可迁移项")
        self.select_all.toggled.connect(self._toggle_all)
        head.addWidget(self.select_all)
        head.addStretch(1)
        hint = QWidget()
        hint_layout = QHBoxLayout(hint)
        hint_layout.setContentsMargins(0, 0, 0, 0)
        hint_layout.setSpacing(14)
        for icon, text in (
            (make_action_icon("link", "#1E4FD6", 48), "已是联结/链接"),
            (make_lock_icon("#D97706"), "系统目录"),
            (make_lock_icon("#15803D"), "内部有可迁移的子文件夹"),
        ):
            pair = QHBoxLayout()
            pair.setSpacing(5)
            icon_label = QLabel()
            icon_label.setPixmap(icon.pixmap(QSize(16, 16)))
            pair.addWidget(icon_label)
            pair.addWidget(muted_label(text))
            hint_layout.addLayout(pair)
        head.addWidget(hint)
        table_card.body.addLayout(head)

        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(["选择", "名称", "大小", "类型", "修改时间", "操作"])
        self.table.setIconSize(QSize(17, 17))
        self.table.setToolTip("双击文件夹进入；需要在资源管理器中打开时，点击操作列的“打开”按钮")
        configure_table(self.table)
        self.table.verticalHeader().setDefaultSectionSize(44)
        self.table.verticalHeader().setMinimumSectionSize(44)
        self.table.setItemDelegateForColumn(CHECK_COL, _CheckCellDelegate(self.table))
        header = self.table.horizontalHeader()
        header.setStretchLastSection(False)
        header.setSectionResizeMode(QHeaderView.Interactive)
        self.table.setColumnWidth(CHECK_COL, 64)
        self.table.setColumnWidth(NAME_COL, 360)
        self.table.setColumnWidth(SIZE_COL, 110)
        self.table.setColumnWidth(TYPE_COL, 172)
        self.table.setColumnWidth(TIME_COL, 155)
        self.table.setColumnWidth(ACTION_COL, 152)
        header.setColumnMinWidths(
            {
                CHECK_COL: 62,
                NAME_COL: 200,
                SIZE_COL: 90,
                TYPE_COL: 160,
                TIME_COL: 140,
                ACTION_COL: 132,
            }
        )
        header.setFlexColumns([NAME_COL])
        header.setSortableColumns([NAME_COL, SIZE_COL, TYPE_COL, TIME_COL])
        header.setSectionsClickable(True)
        header.setSortState(-1, SORT_DEFAULT)
        header.sortStateChanged.connect(self._on_sort_changed)
        for column, tip in (
            (NAME_COL, "点击循环排序：默认 → 升序 → 降序"),
            (SIZE_COL, "点击循环排序：默认 → 升序 → 降序"),
            (TYPE_COL, "点击循环排序：默认 → 升序 → 降序"),
            (TIME_COL, "点击循环排序：默认 → 升序 → 降序"),
        ):
            item = self.table.horizontalHeaderItem(column)
            if item:
                item.setToolTip(tip)
        self.table.setContextMenuPolicy(Qt.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._context_menu)
        self.table.doubleClicked.connect(self._enter_row)
        self.table.itemChanged.connect(self._item_changed)
        table_card.body.addWidget(self.table, 1)

        footer = QHBoxLayout()
        self.sel_label = muted_label("已选 0 项")
        footer.addWidget(self.sel_label)
        footer.addStretch(1)
        self.migrate_btn = make_button("为所选建立联结", "primary")
        self.migrate_btn.setMinimumHeight(38)
        self.migrate_btn.clicked.connect(self._request_migration)
        self.migrate_btn.setEnabled(False)
        footer.addWidget(self.migrate_btn)
        table_card.body.addLayout(footer)
        root.addWidget(table_card, 1)
        self._loading = LoadingOverlay(self)

        self._build_chips()
        self.refresh_disks()
        self.apply_read_only(self._read_only)
        home = os.environ.get("USERPROFILE") or os.path.expanduser("~")
        QTimer.singleShot(0, lambda: self.go(home, initial=True))

    # ---------- 导航 ----------
    def _build_chips(self) -> None:
        home = os.environ.get("USERPROFILE") or os.path.expanduser("~")
        standard = [
            ("主目录", home),
            ("桌面", os.path.join(home, "Desktop")),
            ("下载", os.path.join(home, "Downloads")),
            ("文档", os.path.join(home, "Documents")),
        ]
        items: list[tuple[str, str]] = []
        seen: set[str] = set()
        for label, path in standard:
            if not os.path.isdir(path):
                continue
            key = os.path.normcase(os.path.abspath(path))
            if key in seen:
                continue
            seen.add(key)
            items.append((label, path))
        recommended: list[tuple[str, str]] = []
        for label, path in recommended_folders():
            key = os.path.normcase(os.path.abspath(path))
            if key in seen:
                continue
            seen.add(key)
            recommended.append((label, path))
        self.chips.set_items(items, recommended)

    def go(self, path: str, initial: bool = False, keep_checked: set[str] | None = None) -> None:
        if getattr(self, "_filling", False):
            return  # 表格正在分批填充，忽略填充期间的进入请求
        path = os.path.abspath(os.path.normpath(path.strip().strip('"')))
        if not os.path.isdir(path):
            if not initial:
                show_error(self, "无法打开文件夹", f"文件夹不存在或无法访问：\n{path}")
            else:
                path = os.environ.get("USERPROFILE") or os.path.expanduser("~")
        self._cancel_size_worker()
        self._generation += 1
        self._loading.start("正在加载")

        def load() -> None:
            try:
                rows = list_children(path)
                self.current_path = path
                self._base_rows = list(rows)
                self._rows = self._sorted_rows(self._base_rows)
                self._fill_table(self._rows, keep_checked)
                self.path_bar.set_path(path, can_up=os.path.dirname(path) != path)
                self.select_all.setChecked(False)
                self._start_auto_sizes()
            except Exception as exc:  # noqa: BLE001  遮罩必须收起，异常交给全局钩子
                show_error(self, "无法打开文件夹", f"{exc}")
            finally:
                self._loading.stop()

        # 先让遮罩显示出来，再执行目录枚举与表格填充
        QTimer.singleShot(10, load)

    def refresh(self, quiet: bool = False) -> None:
        if not self.current_path:
            return
        checked = set(self.selected_paths())
        # 遮罩的生命周期由 go() 内部管理，这里不再重复 start/stop
        self.go(self.current_path, keep_checked=checked)

    def go_up(self) -> None:
        if not self.current_path:
            return
        parent = os.path.dirname(self.current_path)
        if parent and parent != self.current_path:
            self.go(parent)

    def refresh_disks(self, animate: bool = False) -> None:
        if animate and self.isVisible():
            self._loading.start("正在刷新")
        try:
            self.disk_overview.set_disks(list_disks())
        except OSError:
            pass
        finally:
            if animate:
                self._loading.stop()

    def showEvent(self, event):
        super().showEvent(event)
        if not self._loaded_once:
            self._loaded_once = True
        else:
            self.refresh_disks()
        if self._size_worker and self._size_worker.isRunning():
            self._size_spinner.start()

    def hideEvent(self, event):
        self._size_spinner.stop()
        self._loading.stop(immediate=True)
        super().hideEvent(event)

    # ---------- 表格 ----------
    def _fill_table(self, rows: list[ChildInfo], checked_paths: set[str] | None = None) -> None:
        checked = checked_paths or set()
        self._filling = True
        self.table.setUpdatesEnabled(False)
        try:
            self._fill_table_inner(rows, checked)
        finally:
            # 任何异常都不能让 _filling 卡在 True，否则勾选/排序/导航全部失灵
            self._filling = False
            self.table.setUpdatesEnabled(True)

    def _fill_table_inner(self, rows: list[ChildInfo], checked: set[str]) -> None:
        self.table.setRowCount(0)
        self._action_buttons = []
        self._row_by_path = {}
        lazy_actions = len(rows) > self.LAZY_ACTION_THRESHOLD
        from PySide6.QtWidgets import QApplication

        total = len(rows)
        for index, child in enumerate(rows):
            row = self.table.rowCount()
            self.table.insertRow(row)
            self._row_by_path[child.path] = row

            check = QTableWidgetItem()
            check.setData(Qt.UserRole, child.path)
            can_select = not child.is_junction and not child.blocked_reason and not self._read_only
            if can_select:
                check.setFlags(Qt.ItemIsEnabled | Qt.ItemIsUserCheckable)
                check.setCheckState(Qt.Checked if child.path in checked else Qt.Unchecked)
            else:
                check.setFlags(Qt.ItemIsEnabled)
            self.table.setItem(row, CHECK_COL, check)

            if child.is_junction:
                name_item = QTableWidgetItem(child.name)
                name_item.setIcon(make_action_icon("link", "#1E4FD6", 48))
            elif child.blocked_reason:
                name_item = QTableWidgetItem(child.name)
                name_item.setIcon(
                    make_lock_icon(
                        "#15803D" if child.has_migratable_descendant else "#D97706"
                    )
                )
            else:
                name_item = QTableWidgetItem("📁 " + child.name)
            tip = child.path
            if child.is_junction:
                tip += f"\n→ 真实位置：{child.junction_target or '（读取失败）'}"
            if child.blocked_reason:
                tip += f"\n{child.blocked_reason}"
                if child.has_migratable_descendant:
                    tip += "\n这个目录本身不能迁移，但内部有可迁移的子文件夹，双击进入继续选择。"
            if child.is_hidden:
                tip += "\n隐藏文件夹"
            name_item.setToolTip(tip)
            if child.is_junction:
                name_item.setForeground(QColor("#1E4FD6"))
            self.table.setItem(row, NAME_COL, name_item)

            cached = self.scanner.cached(child.path) if not child.is_junction else None
            size_item = QTableWidgetItem()
            if child.is_junction:
                size_item.setText("—")
                size_item.setToolTip("联结指向的目标大小可在“联结管理”页计算")
            elif cached:
                self._apply_size_result(size_item, cached)
            else:
                size_item.setText("计算中…")
                size_item.setForeground(QColor(MUTED))
                if child.blocked_reason:
                    size_item.setToolTip("受限目录，正在后台统计大小")
            self.table.setItem(row, SIZE_COL, size_item)

            type_text = self._type_text(child)
            type_item = QTableWidgetItem(type_text)
            type_item.setToolTip(type_text)
            if child.blocked_reason:
                type_item.setForeground(
                    QColor(GOOD if child.has_migratable_descendant else BAD)
                )
                type_item.setToolTip(child.blocked_reason)
            self.table.setItem(row, TYPE_COL, type_item)

            time_item = QTableWidgetItem(datetime.fromtimestamp(child.mtime).strftime("%Y-%m-%d %H:%M"))
            time_item.setForeground(QColor(MUTED))
            self.table.setItem(row, TIME_COL, time_item)

            if lazy_actions:
                # 超大目录不逐行创建按钮控件（这是卡顿的主因），操作走右键菜单
                hint = QTableWidgetItem()
                hint.setToolTip("子文件夹较多，已简化操作列；右键本行可打开、计算大小或迁移")
                self.table.setItem(row, ACTION_COL, hint)
                self._row_by_path[child.path] = row
                continue

            action_wrap = QWidget()
            action_layout = QHBoxLayout(action_wrap)
            action_layout.setContentsMargins(0, 0, 6, 0)
            action_layout.setSpacing(6)
            action_layout.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
            open_button = make_button("打开", "small")
            open_button.setFixedHeight(27)
            open_button.setToolTip("在资源管理器中打开此文件夹")
            open_button.clicked.connect(
                lambda _=False, p=child.path: open_path(self, p)
            )
            action_layout.addWidget(open_button)
            if child.is_junction:
                button = make_button("管理", "smallprimary")
                button.setFixedHeight(27)
                button.clicked.connect(lambda _=False, p=child.path: self.manage_requested.emit(p))
            elif child.blocked_reason:
                button = make_button("迁移", "small")
                button.setFixedHeight(27)
                button.setEnabled(False)
                tip = child.blocked_reason
                if child.has_migratable_descendant:
                    tip += "\n该目录本身不能迁移，双击进入可选择内部可迁移的子文件夹。"
                button.setToolTip(tip)
            else:
                button = make_button("迁移", "smallprimary")
                button.setFixedHeight(27)
                button.clicked.connect(lambda _=False, c=child: self._migrate_single(c))
                if self._read_only:
                    button.setEnabled(False)
                    button.setText("只读")
                    button.setIcon(make_action_icon("lock", "#8A94A6", 48))
                    button.setIconSize(QSize(15, 15))
                    button.setToolTip("当前处于只读模式，可在设置中关闭")
            action_layout.addWidget(button)
            self.table.setCellWidget(row, ACTION_COL, action_wrap)
            self._action_buttons.append((button, child))

            if child.is_junction:
                bg = QColor("#F4F8FF")
                for col in range(6):
                    item = self.table.item(row, col)
                    if item:
                        item.setBackground(bg)
            elif child.blocked_reason:
                bg = QColor("#FAFAFB")
                for col in range(6):
                    item = self.table.item(row, col)
                    if item:
                        item.setBackground(bg)

            # 大目录（如 Temp 下成千上万项）分批填充：每个分块边界重绘一次，其余时间关闭重绘
            if (index + 1) % 200 == 0 and index + 1 < total:
                self.table.setUpdatesEnabled(True)
                QApplication.processEvents()
                self.table.setUpdatesEnabled(False)
        self._update_footer()
        if not rows:
            self.sel_label.setText("这个文件夹下没有子文件夹")

    def _type_text(self, child: ChildInfo) -> str:
        if child.is_junction:
            return "目录符号链接" if child.is_symlink else "目录联结（传送门）"
        if child.blocked_reason:
            if child.has_migratable_descendant:
                return "受限目录（内部可迁移）"
            return "系统目录（禁止迁移）"
        if child.is_hidden:
            return "普通文件夹（隐藏）"
        return "普通文件夹"

    def _on_sort_changed(self, column: int, state: str) -> None:
        if self._filling:
            return
        self._sort_col = column
        self._sort_state = state
        checked = set(self.selected_paths())
        self._rows = self._sorted_rows(self._base_rows)
        self._fill_table(self._rows, checked)

    def _sorted_rows(self, rows: list[ChildInfo]) -> list[ChildInfo]:
        rows = list(rows)
        if self._sort_state == SORT_DEFAULT or self._sort_col < 0:
            return rows
        descending = self._sort_state == SORT_DESC
        if self._sort_col == NAME_COL:
            rows.sort(key=lambda c: (c.name.lower(), c.path.lower()), reverse=descending)
        elif self._sort_col == TIME_COL:
            rows.sort(key=lambda c: (c.mtime, c.name.lower()), reverse=descending)
        elif self._sort_col == TYPE_COL:
            rows.sort(key=lambda c: (self._type_text(c), c.name.lower()), reverse=descending)
        else:
            known: list[tuple[int, ChildInfo]] = []
            unknown: list[ChildInfo] = []
            for child in rows:
                cached = None if child.is_junction else self.scanner.cached(child.path)
                if cached is not None and cached.files == 0 and cached.dirs == 0 and cached.skipped:
                    cached = None
                if cached is None:
                    unknown.append(child)
                else:
                    known.append((cached.bytes, child))
            known.sort(key=lambda pair: (pair[0], pair[1].name.lower()), reverse=descending)
            rows = [child for _, child in known] + sorted(unknown, key=lambda c: c.name.lower())
        return rows

    def _item_changed(self, item: QTableWidgetItem) -> None:
        if self._filling or item.column() != CHECK_COL:
            return
        self._update_footer()

    def selected_paths(self) -> list[str]:
        paths = []
        for row in range(self.table.rowCount()):
            item = self.table.item(row, CHECK_COL)
            if item and item.flags() & Qt.ItemIsUserCheckable and item.checkState() == Qt.Checked:
                paths.append(item.data(Qt.UserRole))
        return paths

    def selected_sizes(self) -> dict[str, SizeResult]:
        out = {}
        for path in self.selected_paths():
            cached = self.scanner.cached(path)
            if cached:
                out[path] = cached
        return out

    def _update_footer(self) -> None:
        paths = self.selected_paths()
        total = 0
        unknown = 0
        for path in paths:
            cached = self.scanner.cached(path)
            if cached:
                total += cached.bytes
            else:
                unknown += 1
        if not paths:
            text = "已选 0 项"
        else:
            text = f"已选 {len(paths)} 项，共 {human_size(total)}"
            if unknown:
                text += f"（{unknown} 项大小计算中）"
        self.sel_label.setText(text)
        self.sel_label.setStyleSheet(f"color:{'#1E4FD6' if paths else MUTED};")
        self.migrate_btn.setEnabled(bool(paths) and not self._read_only)
        if self._read_only:
            self.migrate_btn.setText("只读模式：迁移已禁用")
            self.migrate_btn.setIcon(make_action_icon("lock", "#8A94A6", 48))
            self.migrate_btn.setToolTip("可在“设置”中关闭只读模式")
        else:
            self.migrate_btn.setText("为所选建立联结")
            self.migrate_btn.setIcon(make_action_icon("link", "#FFFFFF", 48))
            self.migrate_btn.setToolTip("")

    def _toggle_all(self, checked: bool) -> None:
        if self._filling:
            return
        self._bulk = True
        for row in range(self.table.rowCount()):
            item = self.table.item(row, CHECK_COL)
            if item and item.flags() & Qt.ItemIsUserCheckable:
                item.setCheckState(Qt.Checked if checked else Qt.Unchecked)
        self._bulk = False
        self._update_footer()

    def _migrate_single(self, child: ChildInfo) -> None:
        if self._read_only:
            show_info(self, "只读模式", "当前处于只读模式，迁移入口已禁用。请在“设置”中关闭只读模式。")
            return
        sizes = {}
        cached = self.scanner.cached(child.path)
        if cached:
            sizes[child.path] = cached
        self.migrate_requested.emit([child.path], sizes)

    def _request_migration(self) -> None:
        if self._read_only:
            return
        paths = self.selected_paths()
        if not paths:
            return
        self.migrate_requested.emit(paths, self.selected_sizes())

    def _enter_row(self, index) -> None:
        if index.column() in (CHECK_COL, ACTION_COL):
            return
        row = index.row()
        if 0 <= row < self.table.rowCount():
            item = self.table.item(row, CHECK_COL)
            if item:
                self.go(item.data(Qt.UserRole))

    def _context_menu(self, pos: QPoint) -> None:
        row = self.table.rowAt(pos.y())
        if row < 0:
            return
        item = self.table.item(row, CHECK_COL)
        if not item:
            return
        path = item.data(Qt.UserRole)
        child = next((c for c in self._rows if c.path == path), None)
        if not child:
            return
        menu = QMenu(self)
        menu.addAction("进入此文件夹", lambda: self.go(path))
        menu.addAction("在资源管理器中打开", lambda: open_path(self, path))
        menu.addAction("复制路径", lambda: self._copy(path))
        if child.is_junction:
            menu.addAction("查看真实位置", lambda: self._show_junction_target(child))
            menu.addAction("在联结管理中查看", lambda: self.manage_requested.emit(child.path))
        else:
            menu.addAction("计算大小", lambda: self._calculate_row(child))
            if not child.blocked_reason and not self._read_only:
                menu.addAction("迁移此文件夹", lambda: self._migrate_single(child))
        menu.exec(QCursor.pos())

    def _copy(self, text: str) -> None:
        from PySide6.QtWidgets import QApplication

        QApplication.clipboard().setText(text)

    def _show_junction_target(self, child: ChildInfo) -> None:
        info = read_reparse(child.path)
        target = info.target if info else None
        show_info(self, "链接信息", f"链接位置：\n{child.path}\n\n真实位置：\n{target or '（读取失败）'}")

    # ---------- 大小计算 ----------
    AUTO_SIZE_CAP = 150  # 子文件夹过多时只自动统计前 N 项，其余可右键“计算大小”
    LAZY_ACTION_THRESHOLD = 500  # 超过此行数时不再逐行创建操作按钮（右键菜单仍可用）

    def _start_auto_sizes(self) -> None:
        normal = [
            c.path
            for c in self._rows
            if not c.is_junction and not c.blocked_reason and self.scanner.cached(c.path) is None
        ]
        blocked = [
            c.path
            for c in self._rows
            if not c.is_junction and c.blocked_reason and self.scanner.cached(c.path) is None
        ]
        paths = (normal + blocked)[: self.AUTO_SIZE_CAP]
        if not paths:
            return
        generation = self._generation
        worker = SizeScanWorker(self.scanner, paths, generation, self)
        worker.one.connect(self._on_size)
        worker.done.connect(self._on_size_done)
        worker.finished.connect(worker.deleteLater)
        self._size_worker = worker
        self._size_spinner.start()
        worker.start()

    def _cancel_size_worker(self) -> None:
        self._size_spinner.stop()
        if self._size_worker and self._size_worker.isRunning():
            self._size_worker.cancel()
        self._size_worker = None
        for worker in self._extra_workers:
            if worker.isRunning():
                worker.cancel()
        self._extra_workers = []

    def _apply_size_result(self, item: QTableWidgetItem, result) -> None:
        if result is None or (result.files == 0 and result.dirs == 0 and result.skipped):
            item.setText("—")
            item.setForeground(QColor(MUTED))
            if result is None:
                item.setToolTip("无法读取大小（权限不足或文件夹已被移动）")
            else:
                item.setToolTip("无法读取大小（受限目录，权限不足）")
            return
        item.setText(human_size(result.bytes))
        item.setForeground(QColor("#1F2937"))
        tip = f"{result.files} 个文件、{result.dirs} 个文件夹"
        if result.skipped:
            tip += f"\n跳过 {result.skipped} 项（无权限或为链接），大小为可访问部分"
        item.setToolTip(tip)

    def _on_size(self, generation: int, path: str, result) -> None:
        if generation != self._generation:
            return
        row = self._row_by_path.get(path)
        if row is None:
            return
        size_item = self.table.item(row, SIZE_COL)
        if size_item:
            self._apply_size_result(size_item, result)
        # 大目录下统计结果很多，页脚按批次刷新，避免频繁全表扫描
        self._size_results_since_footer = getattr(self, "_size_results_since_footer", 0) + 1
        if self._size_results_since_footer >= 25:
            self._size_results_since_footer = 0
            self._update_footer()

    def _on_size_done(self, generation: int) -> None:
        if generation == self._generation:
            self._update_footer()
            self._size_worker = None
            self._size_spinner.stop()
            if self._sort_col == SIZE_COL and self._sort_state != SORT_DEFAULT:
                checked = set(self.selected_paths())
                self._rows = self._sorted_rows(self._base_rows)
                self._fill_table(self._rows, checked)

    def calculate_all(self) -> None:
        paths = [c.path for c in self._rows if not c.is_junction]
        if not paths:
            return
        path_set = set(paths)
        self._size_spinner.start()
        for path in paths:
            self.scanner.invalidate(path)
        for row in range(self.table.rowCount()):
            check_item = self.table.item(row, CHECK_COL)
            size_item = self.table.item(row, SIZE_COL)
            if check_item and size_item and check_item.data(Qt.UserRole) in path_set:
                size_item.setText("计算中…")
                size_item.setForeground(QColor(MUTED))
                size_item.setToolTip("正在后台统计大小")
        self._generation += 1
        self._cancel_size_worker()
        generation = self._generation
        worker = SizeScanWorker(self.scanner, paths, generation, self)
        worker.one.connect(self._on_size)
        worker.done.connect(self._on_size_done)
        worker.finished.connect(worker.deleteLater)
        self._size_worker = worker
        self._size_spinner.start()
        worker.start()

    def _calculate_row(self, child: ChildInfo) -> None:
        if child.is_junction:
            target = child.junction_target
            if not target:
                show_error(self, "无法计算", "读取联结目标失败。")
                return
            worker = TargetSizeWorker(self.scanner, target, self)
            worker.done.connect(lambda path, result: self._on_target_size(child, result))
            worker.finished.connect(worker.deleteLater)
            self._extra_workers.append(worker)
            worker.start()
            for row in range(self.table.rowCount()):
                item = self.table.item(row, CHECK_COL)
                if item and item.data(Qt.UserRole) == child.path:
                    size_item = self.table.item(row, SIZE_COL)
                    if size_item:
                        size_item.setText("计算中…")
                        size_item.setForeground(QColor(MUTED))
            return
        self.scanner.invalidate(child.path)
        self._generation += 1
        self._cancel_size_worker()
        generation = self._generation
        worker = SizeScanWorker(self.scanner, [child.path], generation, self)
        worker.one.connect(self._on_size)
        worker.done.connect(self._on_size_done)
        worker.finished.connect(worker.deleteLater)
        self._size_worker = worker
        worker.start()
        for row in range(self.table.rowCount()):
            item = self.table.item(row, CHECK_COL)
            if item and item.data(Qt.UserRole) == child.path:
                size_item = self.table.item(row, SIZE_COL)
                if size_item:
                    size_item.setText("计算中…")
                    size_item.setForeground(QColor(MUTED))

    def _on_target_size(self, child: ChildInfo, result) -> None:
        for row in range(self.table.rowCount()):
            item = self.table.item(row, CHECK_COL)
            if item and item.data(Qt.UserRole) == child.path:
                size_item = self.table.item(row, SIZE_COL)
                if size_item:
                    if result is None:
                        size_item.setText("—")
                        size_item.setToolTip("无法读取目标文件夹大小")
                    else:
                        size_item.setText(human_size(result.bytes))
                        size_item.setToolTip(f"真实位置：{child.junction_target}\n{result.files} 个文件")
                break
        if self._sort_col == SIZE_COL and self._sort_state != SORT_DEFAULT:
            checked = set(self.selected_paths())
            self._rows = self._sorted_rows(self._base_rows)
            self._fill_table(self._rows, checked)

    # ---------- 外部调用 ----------
    def apply_read_only(self, read_only: bool) -> None:
        self._read_only = read_only
        self.apply_config()

    def apply_config(self) -> None:
        self._read_only = self.config.read_only
        for button, child in self._action_buttons:
            if child.is_junction:
                button.setEnabled(True)
            elif child.blocked_reason:
                button.setEnabled(False)
            else:
                button.setEnabled(not self._read_only)
                button.setText("只读" if self._read_only else "迁移")
                button.setToolTip("当前处于只读模式，可在设置中关闭" if self._read_only else "")
        self.select_all.setEnabled(not self._read_only)
        if self._read_only:
            self.select_all.setChecked(False)
        self._update_footer()

    def on_migration_finished(self, sources: list[str]) -> None:
        for source in sources:
            self.scanner.invalidate(source)
            self.scanner.invalidate(os.path.dirname(source))
        self.refresh_disks()
        if self.current_path and any(os.path.dirname(os.path.abspath(s)) == os.path.abspath(self.current_path) for s in sources):
            self.refresh()

    def shutdown(self) -> None:
        self._loading.stop(immediate=True)
        workers = ([self._size_worker] if self._size_worker else []) + list(self._extra_workers)
        self._cancel_size_worker()
        for worker in workers:
            if worker and worker.isRunning():
                worker.wait(8000)