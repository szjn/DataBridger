from __future__ import annotations

import html
import time

from PySide6.QtCore import QEvent, QObject, QPoint, QPointF, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen, QPolygonF, QRegion
from PySide6.QtWidgets import (
    QAbstractButton,
    QAbstractItemView,
    QAbstractSpinBox,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMenu,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QTableWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from core.folder_scanner import human_size

from .theme import (
    ACCENT,
    BAD,
    GOOD,
    WARN,
    button_icon_color,
    button_icon_kind,
    make_action_icon,
    make_nav_icon,
    make_spinner_icon,
)


def make_button(text: str, role: str = "", parent=None, icon: str | None = None) -> QPushButton:
    button = QPushButton(text, parent)
    if role:
        button.setProperty("role", role)
    kind = icon if icon is not None else button_icon_kind(text)
    if kind:
        button.setIcon(make_action_icon(kind, button_icon_color(role), 48))
        size = 15 if role in ("small", "smallprimary", "smalldanger") else 16
        button.setIconSize(QSize(size, size))
    button.setCursor(Qt.PointingHandCursor)
    return button


class HandCursorFilter(QObject):
    """可交互控件统一显示手形光标，禁用时保持箭头避免误导。"""

    def eventFilter(self, obj, event) -> bool:
        if event.type() in (QEvent.Enter, QEvent.Polish, QEvent.EnabledChange):
            self._sync(obj)
        return False

    @staticmethod
    def _sync(obj) -> None:
        target = None
        if isinstance(obj, (QAbstractButton, QComboBox, QAbstractSpinBox)):
            target = obj
        elif isinstance(obj, QWidget):
            parent = obj.parentWidget()
            if (
                isinstance(parent, QAbstractItemView)
                and not isinstance(parent, QHeaderView)
                and obj is parent.viewport()
            ):
                target = obj
        if target is None:
            return
        if target.isEnabled():
            target.setCursor(Qt.PointingHandCursor)
        else:
            target.setCursor(Qt.ArrowCursor)


def muted_label(text: str = "", object_name: str = "Muted") -> QLabel:
    label = QLabel(text)
    label.setObjectName(object_name)
    return label


class DropdownComboBox(QComboBox):
    """让下拉列表在输入框下方展开，并去掉弹层的直角外框。"""

    def showPopup(self) -> None:
        super().showPopup()
        popup = self.view().window()
        pos = self.mapToGlobal(QPoint(0, self.height() + 2))
        screen = self.screen()
        if screen is not None:
            area = screen.availableGeometry()
            if pos.y() + popup.height() > area.bottom():
                popup.resize(popup.width(), max(90, area.bottom() - pos.y() - 2))
        popup.setFrameShape(QFrame.NoFrame)
        popup.setAttribute(Qt.WA_StyledBackground, True)
        popup.setStyleSheet("background: #FFFFFF; border: none;")
        path = QPainterPath()
        path.addRoundedRect(QRectF(popup.rect()), 8, 8)
        popup.setMask(QRegion(path.toFillPolygon().toPolygon()))
        popup.move(pos)


class ButtonSpinner(QObject):
    def __init__(self, button, color: str = "#475569", parent=None):
        super().__init__(parent or button)
        self._button = button
        self._color = color
        self._base_icon = button.icon()
        self._step = 0
        self._timer = QTimer(self)
        self._timer.setInterval(70)
        self._timer.timeout.connect(self._tick)

    def start(self) -> None:
        if self._timer.isActive():
            return
        self._step = 0
        self._tick()
        self._timer.start()

    def stop(self) -> None:
        if not self._timer.isActive():
            return
        self._timer.stop()
        self._button.setIcon(self._base_icon)

    def _tick(self) -> None:
        self._button.setIcon(make_spinner_icon(self._step, self._color))
        self._step = (self._step + 1) % 8


class LoadingOverlay(QWidget):
    """覆盖整个页面的居中加载提示，用于刷新等耗时操作。"""

    MIN_VISIBLE_MS = 600

    def __init__(self, parent: QWidget, text: str = "正在刷新"):
        super().__init__(parent)
        self.setObjectName("LoadingOverlay")
        self.setAttribute(Qt.WA_StyledBackground, True)
        # 遮罩仅作提示用途：不拦截鼠标事件，避免“最短显示时间”窗口内吞掉用户点击
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self._parent = parent
        self._step = 0
        self._shown_at = 0.0

        card = QFrame(self)
        card.setObjectName("LoadingCard")
        card_layout = QHBoxLayout(card)
        card_layout.setContentsMargins(24, 16, 26, 16)
        card_layout.setSpacing(12)
        self._icon = QLabel(card)
        self._icon.setFixedSize(28, 28)
        self._icon.setScaledContents(True)
        card_layout.addWidget(self._icon)
        self._text = QLabel(text, card)
        self._text.setObjectName("LoadingText")
        card_layout.addWidget(self._text)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addStretch(1)
        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(card)
        row.addStretch(1)
        outer.addLayout(row)
        outer.addStretch(1)

        self._timer = QTimer(self)
        self._timer.setInterval(70)
        self._timer.timeout.connect(self._tick)
        self._hide_timer = QTimer(self)
        self._hide_timer.setSingleShot(True)
        self._hide_timer.timeout.connect(self._finish)
        parent.installEventFilter(self)
        self.hide()

    def eventFilter(self, obj, event):
        if obj is self._parent and event.type() == QEvent.Type.Resize:
            self.setGeometry(self._parent.rect())
        return super().eventFilter(obj, event)

    def start(self, text: str | None = None) -> None:
        self._hide_timer.stop()
        if text:
            self._text.setText(text)
        self._shown_at = time.monotonic()
        self.setGeometry(self._parent.rect())
        self.raise_()
        self.show()
        if not self._timer.isActive():
            self._step = 0
            self._tick()
            self._timer.start()

    def stop(self, immediate: bool = False) -> None:
        if immediate or not self.isVisible():
            self._finish()
            return
        remaining = self.MIN_VISIBLE_MS - int((time.monotonic() - self._shown_at) * 1000)
        if remaining > 0:
            self._hide_timer.start(remaining)
        else:
            self._finish()

    def _finish(self) -> None:
        self._hide_timer.stop()
        self._timer.stop()
        self.hide()

    def _tick(self) -> None:
        self._icon.setPixmap(make_spinner_icon(self._step, ACCENT, 40).pixmap(28, 28))
        self._step = (self._step + 1) % 8


SORT_DEFAULT = "default"
SORT_ASC = "asc"
SORT_DESC = "desc"


def cycle_sort_state(column: int, current_column: int, current_state: str) -> tuple[int, str]:
    """默认 → 升序 → 降序 → 默认，切换列时从升序开始。"""
    if column != current_column:
        return column, SORT_ASC
    if current_state == SORT_ASC:
        return column, SORT_DESC
    return -1, SORT_DEFAULT


class TableHeader(QHeaderView):
    """表头：清晰的分隔线、悬停伸缩提示和显眼的排序指示。"""

    sortStateChanged = Signal(int, str)

    def __init__(self, orientation, parent=None):
        super().__init__(orientation, parent)
        self._hover = -1
        self._edge = -1
        self._sortable: set[int] = set()
        self._sort_col = -1
        self._sort_order = Qt.SortOrder.AscendingOrder
        self._sort_state = SORT_DEFAULT
        self._mins: dict[int, int] = {}
        self._flex: list[int] = []
        self._adjusting = False
        self.setMinimumSectionSize(48)
        self.sectionResized.connect(self._on_section_resized)
        self.sectionClicked.connect(self._cycle_sort)
        self.setFixedHeight(42)
        self.setMouseTracking(True)
        self.viewport().setMouseTracking(True)
        self.setSectionsClickable(False)
        self.setHighlightSections(False)
        self.setSortIndicatorShown(False)

    def setSortableColumns(self, columns) -> None:
        self._sortable = set(columns)
        self.setSectionsClickable(bool(self._sortable))
        self.viewport().update()

    def setColumnMinWidths(self, widths: dict[int, int]) -> None:
        self._mins = {int(col): int(width) for col, width in widths.items()}
        self._adjusting = True
        try:
            for col, width in self._mins.items():
                if 0 <= col < self.count() and self.sectionSize(col) < width:
                    self.resizeSection(col, width)
        finally:
            self._adjusting = False
        self._fit_flex_columns()

    def setFlexColumns(self, columns) -> None:
        self._flex = [int(col) for col in columns]
        self._fit_flex_columns()

    def setSortState(self, column: int, state: str) -> None:
        if column < 0 or state == SORT_DEFAULT:
            self._sort_col = -1
            self._sort_state = SORT_DEFAULT
            self._sort_order = Qt.SortOrder.AscendingOrder
            super().setSortIndicator(-1, Qt.SortOrder.AscendingOrder)
        else:
            self._sort_col = column
            self._sort_state = SORT_DESC if state == SORT_DESC else SORT_ASC
            self._sort_order = (
                Qt.SortOrder.DescendingOrder
                if self._sort_state == SORT_DESC
                else Qt.SortOrder.AscendingOrder
            )
            super().setSortIndicator(column, self._sort_order)
        self.setSortIndicatorShown(False)
        self.viewport().update()

    def _cycle_sort(self, column: int) -> None:
        if column not in self._sortable:
            return
        self._sort_col, self._sort_state = cycle_sort_state(
            column, self._sort_col, self._sort_state
        )
        self.setSortState(self._sort_col, self._sort_state)
        self.sortStateChanged.emit(self._sort_col, self._sort_state)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._fit_flex_columns()

    def _min_width(self, column: int) -> int:
        return self._mins.get(column, self.minimumSectionSize())

    def _capacity(self, column: int) -> int:
        return max(0, self.sectionSize(column) - self._min_width(column))

    def _fit_flex_columns(self) -> None:
        if self._adjusting or not self._flex or self.count() == 0:
            return
        flex = [col for col in self._flex if 0 <= col < self.count() and not self.isSectionHidden(col)]
        if not flex:
            return
        for col in flex:
            floor = self._min_width(col)
            if self.sectionSize(col) < floor:
                self._apply_width(col, floor)
        fixed = sum(
            self.sectionSize(col)
            for col in range(self.count())
            if col not in flex and not self.isSectionHidden(col)
        )
        available = self.viewport().width() - fixed
        if available <= 0:
            for col in flex:
                self._apply_width(col, self._min_width(col))
            return
        current = {col: self.sectionSize(col) for col in flex}
        total = sum(current.values())
        if available > total:
            self._grow_columns(flex, available - total)
        elif available < total:
            self._shrink_columns(flex, total - available)

    def _on_section_resized(self, index: int, _old: int, new: int) -> None:
        if self._adjusting or self.isSectionHidden(index):
            return
        floor = self._min_width(index)
        if new < floor:
            self._apply_width(index, floor)
            self._fill_after_resize(index)
            return
        self._fill_after_resize(index)

    def _fill_after_resize(self, anchor: int) -> None:
        if not self._flex:
            return
        visible = [col for col in range(self.count()) if not self.isSectionHidden(col)]
        if len(visible) < 2:
            return
        widths = {col: self.sectionSize(col) for col in visible}
        diff = sum(widths.values()) - self.viewport().width()
        if diff == 0:
            return
        others = [col for col in visible if col != anchor]
        other_flex = [col for col in others if col in self._flex]
        if diff < 0:
            self._grow_columns(other_flex or others, -diff)
            return
        if other_flex:
            take = min(diff, sum(self._capacity(col) for col in other_flex))
            if take:
                self._shrink_columns(other_flex, take)
                diff -= take
        if diff > 0 and anchor in self._flex and not other_flex:
            # 只有一个弹性列时，允许固定列适度让位；仍不足则保留横向滚动条
            take = min(diff, sum(self._capacity(col) for col in others))
            if take:
                self._shrink_columns(others, take)
        # 不反向压缩正在拖动的列：空间不足时交给横向滚动条

    def _grow_columns(self, columns: list[int], amount: int) -> None:
        if amount <= 0 or not columns:
            return
        widths = {col: max(1, self.sectionSize(col)) for col in columns}
        total = sum(widths.values())
        raw = {col: amount * widths[col] / total for col in columns}
        alloc = {col: int(raw[col]) for col in columns}
        leftover = amount - sum(alloc.values())
        order = sorted(columns, key=lambda col: raw[col] - alloc[col], reverse=True)
        for offset in range(leftover):
            alloc[order[offset % len(order)]] += 1
        for col in columns:
            self._apply_width(col, self.sectionSize(col) + alloc[col])

    def _shrink_columns(self, columns: list[int], amount: int) -> None:
        capacities = {
            col: max(0, self.sectionSize(col) - self._mins.get(col, self.minimumSectionSize()))
            for col in columns
        }
        total = sum(capacities.values())
        if total <= 0:
            return
        need = min(amount, total)
        alloc = {col: min(capacities[col], int(need * capacities[col] / total)) for col in columns}
        leftover = need - sum(alloc.values())
        order = sorted(columns, key=lambda col: capacities[col] - alloc[col], reverse=True)
        while leftover > 0:
            progressed = False
            for col in order:
                if alloc[col] < capacities[col]:
                    alloc[col] += 1
                    leftover -= 1
                    progressed = True
                    if leftover == 0:
                        break
            if not progressed:
                break
        for col in columns:
            if alloc[col]:
                self._apply_width(col, self.sectionSize(col) - alloc[col])

    def _apply_width(self, col: int, width: int) -> None:
        if self.sectionSize(col) == width:
            return
        self._adjusting = True
        self.resizeSection(col, width)
        self._adjusting = False

    def _edge_at(self, x: int) -> int:
        last = self.count() - 1
        for index in range(self.count()):
            if self.isSectionHidden(index):
                continue
            if index == last and self.stretchLastSection():
                continue
            edge = self.sectionViewportPosition(index) + self.sectionSize(index)
            if abs(x - edge) <= 4:
                return index
        return -1

    def mouseMoveEvent(self, event):
        pos = event.position().toPoint()
        hover = self.logicalIndexAt(pos)
        edge = self._edge_at(pos.x())
        if hover != self._hover or edge != self._edge:
            self._hover = hover
            self._edge = edge
            self.viewport().update()
        super().mouseMoveEvent(event)
        if edge >= 0:
            self.setCursor(Qt.CursorShape.SplitHCursor)
        elif hover in self._sortable:
            self.setCursor(Qt.CursorShape.PointingHandCursor)
        else:
            self.unsetCursor()

    def leaveEvent(self, event):
        if self._hover != -1 or self._edge != -1:
            self._hover = -1
            self._edge = -1
            self.viewport().update()
        self.unsetCursor()
        super().leaveEvent(event)

    def paintSection(self, painter, rect, logicalIndex):
        super().paintSection(painter, rect, logicalIndex)
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        if self._hover == logicalIndex and logicalIndex in self._sortable:
            painter.fillRect(rect.adjusted(0, 0, 0, -1), QColor(47, 107, 255, 16))

        if logicalIndex < self.count() - 1 or not self.stretchLastSection():
            highlighted = self._edge == logicalIndex
            pen = QPen(QColor("#2F6BFF") if highlighted else QColor("#D7DEEA"))
            pen.setWidth(2 if highlighted else 1)
            painter.setPen(pen)
            x = rect.right() - 0.5
            painter.drawLine(QPointF(x, rect.top() + 9), QPointF(x, rect.bottom() - 9))

        if logicalIndex not in self._sortable:
            painter.restore()
            return

        if logicalIndex == self._sort_col:
            pill = QRectF(rect.right() - 27, rect.center().y() - 8.5, 17, 17)
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor("#E2EAFF"))
            painter.drawRoundedRect(pill, 5, 5)
            painter.setBrush(QColor("#1E4FD6"))
            cx, cy = pill.center().x(), pill.center().y()
            if self._sort_order == Qt.SortOrder.DescendingOrder:
                points = [QPointF(cx, cy + 4), QPointF(cx - 4.2, cy - 2.8), QPointF(cx + 4.2, cy - 2.8)]
            else:
                points = [QPointF(cx, cy - 4), QPointF(cx - 4.2, cy + 2.8), QPointF(cx + 4.2, cy + 2.8)]
            painter.drawPolygon(QPolygonF(points))
            painter.fillRect(
                QRectF(rect.left() + 10, rect.bottom() - 2, rect.width() - 20, 2),
                QColor("#2F6BFF"),
            )
        else:
            color = QColor("#7C8798") if self._hover == logicalIndex else QColor("#B4BCC9")
            painter.setPen(Qt.NoPen)
            painter.setBrush(color)
            cx = rect.right() - 18
            cy = rect.center().y()
            painter.drawPolygon(
                QPolygonF([QPointF(cx, cy - 7), QPointF(cx - 3.4, cy - 2.6), QPointF(cx + 3.4, cy - 2.6)])
            )
            painter.drawPolygon(
                QPolygonF([QPointF(cx, cy + 7), QPointF(cx - 3.4, cy + 2.6), QPointF(cx + 3.4, cy + 2.6)])
            )
        painter.restore()


def configure_table(table: QTableWidget) -> None:
    previous = table.horizontalHeader()
    stretch_last = previous.stretchLastSection()
    header = TableHeader(Qt.Horizontal, table)
    header.setStretchLastSection(stretch_last)
    table.setHorizontalHeader(header)
    table.setEditTriggers(QAbstractItemView.NoEditTriggers)
    table.setSelectionBehavior(QAbstractItemView.SelectRows)
    table.setSelectionMode(QAbstractItemView.SingleSelection)
    table.verticalHeader().setVisible(False)
    table.verticalHeader().setDefaultSectionSize(38)
    table.setShowGrid(False)
    table.setAlternatingRowColors(True)
    table.setWordWrap(False)
    table.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
    table.setHorizontalScrollMode(QAbstractItemView.ScrollPerPixel)
    header.setHighlightSections(False)
    table.setFocusPolicy(Qt.NoFocus)


class NavButton(QToolButton):
    def __init__(self, kind: str, text: str, parent=None):
        super().__init__(parent)
        self._kind = kind
        self.setProperty("nav", True)
        self.setText(text)
        self.setCheckable(True)
        self.setToolButtonStyle(Qt.ToolButtonTextUnderIcon)
        self.setIconSize(QSize(26, 26))
        self.setCursor(Qt.PointingHandCursor)
        self.setFixedHeight(74)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.toggled.connect(self._sync_icon)
        self._sync_icon(False)

    def _sync_icon(self, checked: bool) -> None:
        self.setIcon(make_nav_icon(self._kind, "#FFFFFF" if checked else "#5B6472"))


class Card(QFrame):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("Card")
        self.body = QVBoxLayout(self)
        self.body.setContentsMargins(16, 14, 16, 14)
        self.body.setSpacing(10)


class DiskOverview(QWidget):
    refresh_requested = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(10)
        title = QLabel("磁盘概览")
        title.setObjectName("SectionTitle")
        root.addWidget(title)
        self.summary = QLabel("正在读取…")
        self.summary.setObjectName("Muted")
        root.addWidget(self.summary, 1)
        refresh = make_button("刷新", "ghost")
        refresh.setFixedHeight(32)
        refresh.clicked.connect(self.refresh_requested.emit)
        root.addWidget(refresh)

    def set_disks(self, disks) -> None:
        parts = []
        for disk in disks:
            color = BAD if disk.percent >= 90 else (WARN if disk.percent >= 75 else ACCENT)
            label = html.escape(disk.label or "本地磁盘")
            parts.append(
                f"<span style='color:{color};font-weight:700;'>●</span> "
                f"<b>{html.escape(disk.letter)}</b> {label} "
                f"<span style='color:#6B7280;'>{disk.percent:.0f}% · 剩 {human_size(disk.free)}</span>"
            )
        self.summary.setText("&nbsp;&nbsp;&nbsp;&nbsp;".join(parts) if parts else "未检测到磁盘")
        self.summary.setToolTip(
            "\n".join(
                f"{d.letter} {d.label or '本地磁盘'}（{d.fstype}）"
                f"已用 {human_size(d.used)} / {human_size(d.total)}，剩余 {human_size(d.free)}"
                for d in disks
            )
        )


class PathBar(QWidget):
    navigate = Signal(str)
    up_requested = Signal()
    refresh_requested = Signal()
    calculate_requested = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        self.up_btn = make_button("返回上级", "ghost")
        self.up_btn.setFixedHeight(30)
        self.up_btn.clicked.connect(self.up_requested.emit)
        layout.addWidget(self.up_btn)
        self.edit = QLineEdit()
        self.edit.setFixedHeight(30)
        self.edit.setPlaceholderText("输入或粘贴文件夹路径，按回车跳转")
        self.edit.returnPressed.connect(self._go)
        layout.addWidget(self.edit, 1)
        self.refresh_btn = make_button("刷新", "ghost")
        self.refresh_btn.setFixedHeight(30)
        self.refresh_btn.clicked.connect(self.refresh_requested.emit)
        layout.addWidget(self.refresh_btn)
        self.size_btn = make_button("计算大小", "ghost")
        self.size_btn.setFixedHeight(30)
        self.size_btn.clicked.connect(self.calculate_requested.emit)
        layout.addWidget(self.size_btn)

    def _go(self):
        text = self.edit.text().strip().strip('"')
        if text:
            self.navigate.emit(text)

    def set_path(self, path: str, can_up: bool) -> None:
        self.edit.setText(path)
        self.up_btn.setEnabled(can_up)


class QuickChips(QWidget):
    path_clicked = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._layout = QHBoxLayout(self)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._layout.setSpacing(7)

    def _clear(self) -> None:
        while self._layout.count():
            item = self._layout.takeAt(0)
            widget = item.widget()
            if widget:
                widget.deleteLater()

    def set_items(self, items: list[tuple[str, str]], recommended: list[tuple[str, str]] | None = None) -> None:
        self._clear()
        if not items and not recommended:
            self._layout.addWidget(muted_label("没有找到常用的推荐目录"))
            self._layout.addStretch(1)
            return
        for label, path in items:
            button = make_button(label, "chip")
            button.setFixedHeight(28)
            button.setToolTip(path)
            button.clicked.connect(lambda _=False, p=path: self.path_clicked.emit(p))
            self._layout.addWidget(button)
        if recommended:
            button = make_button("推荐目录 ▾", "chip")
            button.setFixedHeight(28)
            button.setToolTip("微信、QQ、浏览器缓存等大体积目录，迁移更安全")
            menu = QMenu(button)
            menu.setToolTipsVisible(True)
            hint = menu.addAction("推荐迁移目录（迁移更安全）")
            hint.setEnabled(False)
            menu.addSeparator()
            for label, path in recommended:
                action = menu.addAction(label)
                action.setToolTip(path)
                action.triggered.connect(lambda _=False, p=path: self.path_clicked.emit(p))
            button.setMenu(menu)
            self._layout.addWidget(button)
        self._layout.addStretch(1)


class StatPill(QLabel):
    def __init__(self, text: str = "", parent=None):
        super().__init__(text, parent)
        self.set_pill("muted")

    def set_pill(self, kind: str, text: str | None = None) -> None:
        if text is not None:
            self.setText(text)
        styles = {
            "muted": "color:#6B7280;",
            "good": f"color:{GOOD};font-weight:600;",
            "bad": f"color:{BAD};font-weight:600;",
            "warn": f"color:{WARN};font-weight:600;",
            "accent": f"color:{ACCENT};font-weight:600;",
        }
        self.setStyleSheet(styles.get(kind, styles["muted"]))


class SmoothProgressBar(QProgressBar):
    """忙碌模式自绘滑动色块：平台样式的忙碌动画帧率低（约 30fps），高刷屏上显得卡顿。"""

    # 位置按“帧”推进而不是按真实时间采样：定时器偶尔被后台任务拖慢时，
    # 表现为动画变慢而不是色块瞬移。
    _TICK_MS = 8
    _SWEEP_TICKS = 130  # 约 1 秒从左扫到右

    def __init__(self, parent=None):
        super().__init__(parent)
        self._busy = False
        self._tick = 0
        self._timer = QTimer(self)
        self._timer.setTimerType(Qt.PreciseTimer)
        self._timer.setInterval(self._TICK_MS)
        self._timer.timeout.connect(self._advance)

    def _advance(self) -> None:
        self._tick = (self._tick + 1) % self._SWEEP_TICKS
        self.update()

    def is_busy(self) -> bool:
        return self._busy

    def set_busy(self, busy: bool) -> None:
        if busy == self._busy:
            return
        self._busy = busy
        if busy:
            self._tick = 0
            self._timer.start()
        else:
            self._timer.stop()
        self.update()

    def hideEvent(self, event) -> None:
        self._timer.stop()
        super().hideEvent(event)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if self._busy:
            self._timer.start()

    def paintEvent(self, event) -> None:
        if not self._busy:
            super().paintEvent(event)
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(Qt.NoPen)
        rect = QRectF(self.rect())
        radius = min(5.0, rect.height() / 2)
        painter.setBrush(QColor("#EDF1F8"))
        painter.drawRoundedRect(rect, radius, radius)
        width = rect.width()
        if width <= 0:
            return
        chunk = max(rect.height(), width * 0.32)
        # 从左边缘外滑入、滑出右边缘后循环：视觉上始终是从左向右的扫动
        t = self._tick / self._SWEEP_TICKS
        x = -chunk + t * (width + chunk)
        painter.setBrush(QColor("#2F6BFF"))
        painter.drawRoundedRect(QRectF(x, 0, chunk, rect.height()), radius, radius)