from __future__ import annotations

import math
from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (
    QColor,
    QIcon,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
)

ACCENT = "#2F6BFF"
ACCENT_DARK = "#1E56E8"
GOOD = "#16A34A"
BAD = "#DC2626"
WARN = "#D97706"
MUTED = "#6B7280"
TEXT = "#1F2937"
BORDER = "#E8ECF3"

APP_QSS = """
* { outline: none; }
QWidget {
    font-family: "Microsoft YaHei UI", "Segoe UI", sans-serif;
    font-size: 10pt;
    color: #1F2937;
}
QMainWindow, QDialog { background: #F4F6FB; }
QToolTip {
    background: #FFFFFF; color: #1F2937; border: 1px solid #DDE3EE;
    padding: 6px 8px; border-radius: 6px;
}
#Header { background: #FFFFFF; border-bottom: 1px solid #E8ECF3; }
#AppTitle { font-size: 18pt; font-weight: 700; color: #111827; }
#AppSub { color: #6B7280; font-size: 9pt; }
#Sidebar { background: #FFFFFF; border-right: 1px solid #E8ECF3; }
#SidebarHint { color: #9CA3AF; font-size: 8pt; }
QToolButton[nav="true"] {
    background: transparent; border: none; border-radius: 10px;
    color: #4B5563; font-weight: 600; padding: 9px 4px;
}
QToolButton[nav="true"]:hover { background: #F1F6FF; color: #1E4FD6; }
QToolButton[nav="true"]:checked { background: #2F6BFF; color: #FFFFFF; }
QToolButton[nav="true"]:checked:hover { background: #1E56E8; }
#BadgeReadOnly {
    background: #FFF7ED; color: #B45309; border: 1px solid #FED7AA;
    border-radius: 11px; padding: 3px 12px; font-weight: 600; font-size: 9pt;
}
#SectionTitle { font-size: 11pt; font-weight: 700; color: #111827; }
#Muted { color: #6B7280; }
#Tiny { color: #9CA3AF; font-size: 9pt; }
#WarnText { color: #B45309; background: #FFF7ED; border: 1px solid #FDE6C7;
            border-radius: 8px; padding: 8px 12px; }
#ErrorText { color: #B91C1C; background: #FEF2F2; border: 1px solid #FECACA;
             border-radius: 8px; padding: 8px 12px; }
#GoodText { color: #15803D; background: #F0FDF4; border: 1px solid #BBF7D0;
            border-radius: 8px; padding: 8px 12px; }
QFrame#Card {
    background: #FFFFFF; border: 1px solid #E8ECF3; border-radius: 12px;
}
QFrame#DiskCard {
    background: #FBFCFE; border: 1px solid #E8ECF3; border-radius: 10px;
}
QFrame#HeaderDivider { background: #EDF0F6; max-height: 1px; border: none; }
QWidget#LoadingOverlay { background: rgba(247, 249, 252, 220); }
QFrame#LoadingCard {
    background: #FFFFFF; border: 1px solid #DCE5F2; border-radius: 12px;
}
QLabel#LoadingText { color: #334155; font-size: 13px; font-weight: 600; }

QPushButton {
    background: #FFFFFF; border: 1px solid #DDE3EE; border-radius: 8px;
    padding: 7px 14px; color: #374151;
}
QPushButton:hover { border-color: #AFC3F5; background: #F8FAFF; }
QPushButton:pressed { background: #EEF3FF; }
QPushButton:disabled { color: #AAB2C0; background: #F4F6FA; border-color: #E6EAF2; }
QPushButton[role="primary"] {
    background: #2F6BFF; color: #FFFFFF; border: none; font-weight: 600;
    padding: 8px 20px;
}
QPushButton[role="primary"]:hover { background: #1E56E8; }
QPushButton[role="primary"]:pressed { background: #1949C9; }
QPushButton[role="primary"]:disabled { background: #BCCDF9; color: #F8FAFF; }
QPushButton[role="danger"] {
    background: #FEF2F2; color: #B91C1C; border: 1px solid #FECACA;
}
QPushButton[role="danger"]:hover { background: #FEE2E2; }
QPushButton[role="danger"]:disabled { color: #D9A6A6; background: #FFF7F7; border-color: #F5DADA; }
QPushButton[role="ghost"] { background: transparent; border: 1px solid #DDE3EE; }
QPushButton[role="ghost"]:hover { background: #F5F8FF; border-color: #AFC3F5; }
QPushButton[role="soft"] {
    background: #F4F6FB; border: 1px solid #E1E6EF; color: #475569; font-weight: 600;
    padding: 7px 14px;
}
QPushButton[role="soft"]:hover { background: #EDF2FF; border-color: #BFD0F5; color: #1E4FD6; }
QPushButton[role="tonal"] {
    background: #EEF3FF; border: 1px solid #D6E2FF; color: #1E4FD6; font-weight: 600;
    padding: 7px 14px;
}
QPushButton[role="tonal"]:hover { background: #DCE8FF; border-color: #B9CFFB; }
QPushButton[role="warnsoft"] {
    background: #FFF7ED; border: 1px solid #FED7AA; color: #B45309; font-weight: 600;
    padding: 7px 14px;
}
QPushButton[role="warnsoft"]:hover { background: #FFEFD9; border-color: #FBC98B; }
QPushButton[role="chip"] {
    background: #F1F5FF; color: #2F5BD6; border: none; border-radius: 14px;
    padding: 5px 13px; font-size: 9pt;
}
QPushButton[role="chip"]:hover { background: #E3ECFF; }
QPushButton[role="chip"]::menu-indicator { image: none; width: 0; }
QPushButton[role="small"] {
    padding: 3px 9px; border-radius: 6px; font-size: 9pt;
}
QPushButton[role="smallprimary"] {
    background: #EEF3FF; color: #1E4FD6; border: 1px solid #D6E2FF;
    padding: 3px 9px; border-radius: 6px; font-size: 9pt;
}
QPushButton[role="smallprimary"]:hover { background: #DCE8FF; }
QPushButton[role="smalldanger"] {
    background: #FEF2F2; color: #B91C1C; border: 1px solid #FECACA;
    padding: 3px 9px; border-radius: 6px; font-size: 9pt;
}
QPushButton[role="smalldanger"]:hover { background: #FEE2E2; }

QLineEdit, QComboBox, QDateEdit, QSpinBox {
    background: #FFFFFF; border: 1px solid #DFE4EE; border-radius: 8px;
    padding: 6px 10px; selection-background-color: #2F6BFF;
}
QSpinBox { padding-right: 32px; }
QSpinBox::up-button, QSpinBox::down-button {
    subcontrol-origin: border;
    width: 28px;
    height: 17px;
    background: #F5F8FC;
    border-left: 1px solid #E3E8F1;
}
QSpinBox::up-button {
    subcontrol-position: top right;
    border-top-right-radius: 7px;
}
QSpinBox::down-button {
    subcontrol-position: bottom right;
    border-bottom-right-radius: 7px;
}
QSpinBox::up-button:hover, QSpinBox::down-button:hover { background: #EAF1FF; }
QSpinBox::up-button:pressed, QSpinBox::down-button:pressed { background: #DCE8FF; }
QSpinBox::up-arrow {
    image: url(__PLUS_ICON__);
    width: 12px; height: 12px;
}
QSpinBox::down-arrow {
    image: url(__MINUS_ICON__);
    width: 12px; height: 12px;
}
QLineEdit:focus, QComboBox:focus, QDateEdit:focus, QSpinBox:focus {
    border: 1px solid #2F6BFF;
}
QLineEdit:disabled, QComboBox:disabled, QDateEdit:disabled {
    background: #F5F7FB; color: #9AA3B2; border-color: #E6EAF2;
}
QLineEdit#SearchField {
    background: #F7F9FC; border: 1px solid #E3E8F1; border-radius: 9px;
    padding: 5px 10px;
}
QLineEdit#SearchField:focus { background: #FFFFFF; border: 1px solid #2F6BFF; }
QComboBox, QDateEdit { padding-right: 30px; }
QComboBox:hover, QDateEdit:hover { border-color: #B7C8EE; }
QComboBox:on, QDateEdit:on { border-color: #2F6BFF; }
QComboBox::drop-down, QDateEdit::drop-down {
    subcontrol-origin: padding; subcontrol-position: center right;
    width: 26px; border: none; background: transparent;
}
QComboBox::down-arrow { image: url(__CHEVRON_DOWN__); width: 12px; height: 12px; }
QComboBox::down-arrow:on { image: url(__CHEVRON_UP__); }
QComboBox QAbstractItemView {
    background: #FFFFFF; border: 1px solid #DDE3EE; border-radius: 8px;
    selection-background-color: #EAF1FF; selection-color: #1E4FD6;
    padding: 5px; outline: 0;
}
QComboBox QAbstractItemView::item {
    min-height: 28px; padding: 0 10px; border-radius: 6px;
}
QComboBox QAbstractItemView::item:hover { background: #F4F8FF; }
QComboBox QAbstractItemView::item:selected { background: #EAF1FF; color: #1E4FD6; }
QCheckBox { spacing: 7px; color: #374151; }
QCheckBox::indicator {
    width: 16px; height: 16px; border-radius: 4px;
    border: 1px solid #C9D1E0; background: #FFFFFF;
}
QCheckBox::indicator:checked {
    background: #2F6BFF; border-color: #2F6BFF;
    image: url(__CHECK_ICON__);
}
QCheckBox::indicator:disabled { background: #F1F3F8; border-color: #E1E5EE; }

QRadioButton { spacing: 8px; color: #374151; padding: 2px 0; }
QRadioButton::indicator {
    width: 18px; height: 18px; border: none; background: transparent;
    image: url(__RADIO_OFF_ICON__);
}
QRadioButton::indicator:checked { image: url(__RADIO_ON_ICON__); }
QRadioButton::indicator:disabled { image: url(__RADIO_OFF_ICON__); }

QTableWidget, QTreeWidget {
    background: #FFFFFF; border: none; gridline-color: #F1F3F8;
    selection-background-color: #EAF1FF; selection-color: #111827;
    alternate-background-color: #FCFDFF;
}
QHeaderView::section {
    background: #F4F7FC; border: none; border-bottom: 1px solid #DCE2EC;
    padding: 9px 12px; color: #4B5563; font-weight: 600;
}
QHeaderView::section:hover { background: #EDF3FF; color: #1E4FD6; }
QTableWidget::item { padding: 6px 8px; border-bottom: 1px solid #F5F7FB; }
QTreeWidget::item { padding: 5px 4px; }
QTreeWidget::item:selected { background: #EAF1FF; color: #111827; }
QTableCornerButton::section { background: #F7F9FC; border: none; }

QProgressBar {
    background: #EDF1F8; border: none; border-radius: 5px;
    height: 10px; text-align: center; color: transparent;
}
QProgressBar::chunk { background: #2F6BFF; border-radius: 5px; }

QScrollArea { border: none; background: transparent; }
QScrollBar:vertical { background: transparent; width: 10px; margin: 2px; }
QScrollBar::handle:vertical { background: #CBD5E1; border-radius: 5px; min-height: 26px; }
QScrollBar::handle:vertical:hover { background: #94A3B8; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
QScrollBar:horizontal { background: transparent; height: 10px; margin: 2px; }
QScrollBar::handle:horizontal { background: #CBD5E1; border-radius: 5px; min-width: 26px; }
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal { width: 0; }

QListWidget {
    background: #FFFFFF; border: 1px solid #E8ECF3; border-radius: 10px;
    padding: 4px;
}
QListWidget::item { padding: 8px 10px; border-radius: 8px; }
QListWidget::item:selected { background: #EAF1FF; color: #111827; }

QMenu { background: #FFFFFF; border: 1px solid #E3E8F1; border-radius: 8px; padding: 6px; }
QMenu::item { padding: 7px 22px; border-radius: 6px; }
QMenu::item:selected { background: #EAF1FF; color: #1E4FD6; }
QMenu::separator { height: 1px; background: #EEF1F6; margin: 4px 8px; }

QTextEdit, QPlainTextEdit {
    background: #FBFCFE; border: 1px solid #E8ECF3; border-radius: 8px;
    padding: 6px; selection-background-color: #2F6BFF;
}
QSplitter::handle { background: transparent; }
QStatusBar { background: #FFFFFF; border-top: 1px solid #E8ECF3; color: #6B7280; }
QMessageBox { background: #FFFFFF; }
QDateEdit::down-arrow { image: url(__CALENDAR_ICON__); width: 14px; height: 14px; }
QDateEdit::down-arrow:disabled { image: url(__CALENDAR_OFF_ICON__); }
QCalendarWidget QWidget { background: #FFFFFF; }
QCalendarWidget QToolButton { color: #1F2937; background: transparent; }
QCalendarWidget QAbstractItemView:enabled {
    selection-background-color: #2F6BFF; selection-color: #FFFFFF;
}
"""

_ICON_DIR = Path(__file__).resolve().parent / "assets"
_CHECK_ICON = (_ICON_DIR / "check.png").as_posix()
_PLUS_ICON = (_ICON_DIR / "plus.png").as_posix()
_MINUS_ICON = (_ICON_DIR / "minus.png").as_posix()
_RADIO_OFF_ICON = (_ICON_DIR / "radio_off.png").as_posix()
_RADIO_ON_ICON = (_ICON_DIR / "radio_on.png").as_posix()
_CHEVRON_DOWN_ICON = (_ICON_DIR / "chevron_down.png").as_posix()
_CHEVRON_UP_ICON = (_ICON_DIR / "chevron_up.png").as_posix()
_CALENDAR_ICON = (_ICON_DIR / "calendar.png").as_posix()
_CALENDAR_OFF_ICON = (_ICON_DIR / "calendar_off.png").as_posix()
APP_QSS = (
    APP_QSS.replace("__CHECK_ICON__", _CHECK_ICON)
    .replace("__PLUS_ICON__", _PLUS_ICON)
    .replace("__MINUS_ICON__", _MINUS_ICON)
    .replace("__RADIO_OFF_ICON__", _RADIO_OFF_ICON)
    .replace("__RADIO_ON_ICON__", _RADIO_ON_ICON)
    .replace("__CHEVRON_DOWN__", _CHEVRON_DOWN_ICON)
    .replace("__CHEVRON_UP__", _CHEVRON_UP_ICON)
    .replace("__CALENDAR_ICON__", _CALENDAR_ICON)
    .replace("__CALENDAR_OFF_ICON__", _CALENDAR_OFF_ICON)
)


def make_app_icon(size: int = 64) -> QIcon:
    pm = QPixmap(size, size)
    pm.fill(Qt.transparent)
    painter = QPainter(pm)
    painter.setRenderHint(QPainter.Antialiasing)
    k = size / 64.0
    gradient = QLinearGradient(0, 0, size, size)
    gradient.setColorAt(0.0, QColor("#5B95FF"))
    gradient.setColorAt(1.0, QColor("#1E4FD6"))
    painter.setBrush(gradient)
    painter.setPen(Qt.NoPen)
    painter.drawRoundedRect(QRectF(2 * k, 2 * k, size - 4 * k, size - 4 * k), 15 * k, 15 * k)

    folder = QPainterPath()
    folder.moveTo(13 * k, 24 * k)
    folder.lineTo(13 * k, 19 * k)
    folder.quadTo(13 * k, 16 * k, 16 * k, 16 * k)
    folder.lineTo(26 * k, 16 * k)
    folder.quadTo(28.5 * k, 16 * k, 30 * k, 18.5 * k)
    folder.lineTo(31.5 * k, 21 * k)
    folder.lineTo(48 * k, 21 * k)
    folder.quadTo(51 * k, 21 * k, 51 * k, 24 * k)
    folder.lineTo(51 * k, 46 * k)
    folder.quadTo(51 * k, 49 * k, 48 * k, 49 * k)
    folder.lineTo(16 * k, 49 * k)
    folder.quadTo(13 * k, 49 * k, 13 * k, 46 * k)
    folder.closeSubpath()
    painter.setBrush(QColor("#FFFFFF"))
    painter.drawPath(folder)

    # 文件夹里放一个与“联结管理”一致的链条图标，表示目录联结
    painter.save()
    painter.translate(32 * k, 35 * k)
    painter.rotate(-45)
    painter.scale(0.5 * k, 0.5 * k)
    link_pen = QPen(QColor("#1E4FD6"), 6.6)
    link_pen.setCapStyle(Qt.RoundCap)
    painter.setPen(link_pen)
    painter.setBrush(Qt.NoBrush)
    painter.drawRoundedRect(QRectF(-20, -10, 24, 20), 10, 10)
    painter.drawRoundedRect(QRectF(-4, -10, 24, 20), 10, 10)
    painter.restore()
    painter.end()
    return QIcon(pm)


def make_nav_icon(kind: str, color: str = "#5B6472", size: int = 64) -> QIcon:
    pm = QPixmap(size, size)
    pm.fill(Qt.transparent)
    painter = QPainter(pm)
    painter.setRenderHint(QPainter.Antialiasing)
    painter.scale(size / 64.0, size / 64.0)
    pen = QPen(QColor(color), 4.6)
    pen.setCapStyle(Qt.RoundCap)
    pen.setJoinStyle(Qt.RoundJoin)
    painter.setPen(pen)
    painter.setBrush(Qt.NoBrush)

    if kind == "browse":
        path = QPainterPath()
        path.moveTo(9, 25)
        path.lineTo(9, 17)
        path.quadTo(9, 13, 13, 13)
        path.lineTo(25, 13)
        path.quadTo(28, 13, 30, 16)
        path.lineTo(33, 20)
        path.lineTo(49, 20)
        path.quadTo(55, 20, 55, 26)
        path.lineTo(55, 48)
        path.quadTo(55, 53, 50, 53)
        path.lineTo(14, 53)
        path.quadTo(9, 53, 9, 48)
        path.closeSubpath()
        painter.drawPath(path)
    elif kind == "junction":
        # 与“为所选建立联结”按钮一致的双环链条图标
        painter.save()
        painter.translate(32, 32)
        painter.rotate(-45)
        painter.drawRoundedRect(QRectF(-25.1, -9.3, 28.7, 18.6), 9.3, 9.3)
        painter.drawRoundedRect(QRectF(-3.6, -9.3, 28.7, 18.6), 9.3, 9.3)
        painter.restore()
    else:
        path = QPainterPath()
        path.addRoundedRect(QRectF(16, 9, 32, 46), 5, 5)
        painter.drawPath(path)
        painter.drawLine(24, 22, 40, 22)
        painter.drawLine(24, 31, 40, 31)
        painter.drawLine(24, 40, 34, 40)

    painter.end()
    return QIcon(pm)


def make_spinner_icon(step: int, color: str = "#475569", size: int = 48) -> QIcon:
    pm = QPixmap(size, size)
    pm.fill(Qt.transparent)
    painter = QPainter(pm)
    painter.setRenderHint(QPainter.Antialiasing)
    painter.scale(size / 24.0, size / 24.0)
    for index in range(8):
        distance = (index - step) % 8
        alpha = 40 + int(215 * (1 - distance / 7))
        spoke = QColor(color)
        spoke.setAlpha(alpha)
        pen = QPen(spoke, 2.4)
        pen.setCapStyle(Qt.RoundCap)
        painter.setPen(pen)
        angle = math.radians(index * 45 - 90)
        inner, outer = 4.8, 8.6
        painter.drawLine(
            QPointF(12 + math.cos(angle) * inner, 12 + math.sin(angle) * inner),
            QPointF(12 + math.cos(angle) * outer, 12 + math.sin(angle) * outer),
        )
    painter.end()
    return QIcon(pm)


_ICON_CACHE: dict[tuple[str, str, int], QIcon] = {}


def _cached_icon(key: tuple[str, str, int], builder) -> QIcon:
    icon = _ICON_CACHE.get(key)
    if icon is None:
        icon = builder()
        _ICON_CACHE[key] = icon
    return icon


def make_lock_icon(color: str = "#D97706", size: int = 48) -> QIcon:
    def build() -> QIcon:
        return _draw_lock_icon(color, size)

    return _cached_icon(("lock", color, size), build)


def _draw_lock_icon(color: str, size: int) -> QIcon:
    pm = QPixmap(size, size)
    pm.fill(Qt.transparent)
    painter = QPainter(pm)
    painter.setRenderHint(QPainter.Antialiasing)
    painter.scale(size / 24.0, size / 24.0)
    pen = QPen(QColor(color), 2.2)
    pen.setCapStyle(Qt.RoundCap)
    painter.setPen(pen)
    painter.setBrush(Qt.NoBrush)
    painter.drawArc(QRectF(7.1, 4.4, 9.8, 10.5), 0, 180 * 16)
    painter.drawLine(7.1, 9.3, 7.1, 11.4)
    painter.drawLine(16.9, 9.3, 16.9, 11.4)
    painter.setPen(Qt.NoPen)
    painter.setBrush(QColor(color))
    painter.drawRoundedRect(QRectF(4.6, 10.2, 14.8, 9.8), 2.2, 2.2)
    painter.setBrush(QColor("#FFFFFF"))
    painter.drawEllipse(QRectF(10.5, 12.7, 3.0, 3.0))
    painter.drawRoundedRect(QRectF(11.2, 14.3, 1.6, 3.4), 0.8, 0.8)
    painter.end()
    return QIcon(pm)


def make_action_icon(kind: str, color: str = "#4B5563", size: int = 48) -> QIcon:
    def build() -> QIcon:
        return _draw_action_icon(kind, color, size)

    return _cached_icon(("action", kind, color, size), build)


def _draw_action_icon(kind: str, color: str, size: int) -> QIcon:
    pm = QPixmap(size, size)
    pm.fill(Qt.transparent)
    painter = QPainter(pm)
    painter.setRenderHint(QPainter.Antialiasing)
    painter.scale(size / 24.0, size / 24.0)
    pen = QPen(QColor(color), 1.9)
    pen.setCapStyle(Qt.RoundCap)
    pen.setJoinStyle(Qt.RoundJoin)
    painter.setPen(pen)
    painter.setBrush(Qt.NoBrush)

    if kind == "refresh":
        painter.drawArc(QRectF(4.5, 4.5, 15, 15), 40 * 16, 285 * 16)
        head = QPainterPath()
        head.moveTo(16.6, 3.2)
        head.lineTo(20.4, 7.1)
        head.lineTo(14.7, 8.2)
        head.closeSubpath()
        painter.setBrush(QColor(color))
        painter.setPen(Qt.NoPen)
        painter.drawPath(head)
    elif kind == "search":
        painter.drawEllipse(QRectF(3.8, 3.8, 12, 12))
        painter.drawLine(14.6, 14.6, 20.4, 20.4)
    elif kind == "close":
        painter.drawLine(5.5, 5.5, 18.5, 18.5)
        painter.drawLine(18.5, 5.5, 5.5, 18.5)
    elif kind == "folder-scan":
        folder = QPainterPath()
        folder.moveTo(3.5, 13.5)
        folder.lineTo(3.5, 6.5)
        folder.quadTo(3.5, 5, 5, 5)
        folder.lineTo(8.5, 5)
        folder.quadTo(9.4, 5, 10, 5.8)
        folder.lineTo(11, 7.5)
        folder.lineTo(14, 7.5)
        folder.quadTo(15.2, 7.5, 15.2, 8.7)
        folder.lineTo(15.2, 17)
        folder.quadTo(15.2, 18.5, 13.7, 18.5)
        folder.lineTo(5, 18.5)
        folder.quadTo(3.5, 18.5, 3.5, 17)
        folder.closeSubpath()
        painter.drawPath(folder)
        painter.drawEllipse(QRectF(14, 12.2, 5.6, 5.6))
        painter.drawLine(18.3, 16.5, 21, 19.2)
    elif kind == "check":
        painter.drawLine(4.5, 12.6, 9.6, 17.7)
        painter.drawLine(9.6, 17.7, 19.5, 6.5)
    elif kind == "info":
        painter.drawEllipse(QRectF(3.5, 3.5, 17, 17))
        painter.setBrush(QColor(color))
        painter.setPen(Qt.NoPen)
        painter.drawEllipse(QRectF(10.9, 6.8, 2.2, 2.2))
        painter.setPen(pen)
        painter.setBrush(Qt.NoBrush)
        painter.drawLine(12, 10.6, 12, 17.2)
    elif kind == "copy":
        back = QPainterPath()
        back.moveTo(5, 7.4)
        back.lineTo(5, 5.4)
        back.quadTo(5, 3.7, 6.7, 3.7)
        back.lineTo(15.7, 3.7)
        back.quadTo(17.4, 3.7, 17.4, 5.4)
        back.lineTo(17.4, 15.2)
        back.quadTo(17.4, 16.9, 15.7, 16.9)
        back.lineTo(15.1, 16.9)
        painter.drawPath(back)
        painter.drawRoundedRect(QRectF(7.1, 7.1, 11.4, 13.2), 1.8, 1.8)
    elif kind == "admin":
        shield = QPainterPath()
        shield.moveTo(12, 3.3)
        shield.lineTo(19, 5.9)
        shield.lineTo(19, 11)
        shield.quadTo(19, 16.4, 12, 20.7)
        shield.quadTo(5, 16.4, 5, 11)
        shield.lineTo(5, 5.9)
        shield.closeSubpath()
        painter.drawPath(shield)
        painter.drawLine(8.8, 11.6, 11.2, 14.1)
        painter.drawLine(11.2, 14.1, 15.5, 9.2)
    elif kind in ("restore", "undo"):
        painter.drawArc(QRectF(4.5, 4.5, 15, 15), 55 * 16, 285 * 16)
        head = QPainterPath()
        head.moveTo(4.1, 5.0)
        head.lineTo(5.9, 11.4)
        head.lineTo(10.5, 7.2)
        head.closeSubpath()
        painter.setBrush(QColor(color))
        painter.setPen(Qt.NoPen)
        painter.drawPath(head)
    elif kind == "resume":
        painter.drawEllipse(QRectF(3.5, 3.5, 17, 17))
        painter.setBrush(QColor(color))
        painter.setPen(Qt.NoPen)
        play = QPainterPath()
        play.moveTo(9.6, 7.8)
        play.lineTo(9.6, 16.2)
        play.lineTo(16.3, 12)
        play.closeSubpath()
        painter.drawPath(play)
    elif kind == "play":
        painter.setBrush(QColor(color))
        painter.setPen(Qt.NoPen)
        play = QPainterPath()
        play.moveTo(7.5, 5.2)
        play.lineTo(7.5, 18.8)
        play.lineTo(19, 12)
        play.closeSubpath()
        painter.drawPath(play)
    elif kind in ("link", "unlink"):
        painter.save()
        painter.translate(12, 12)
        painter.rotate(-45)
        painter.drawRoundedRect(QRectF(-8.4, -3.1, 9.6, 6.2), 3.1, 3.1)
        painter.drawRoundedRect(QRectF(-1.2, -3.1, 9.6, 6.2), 3.1, 3.1)
        painter.restore()
        if kind == "unlink":
            painter.drawLine(4.8, 19.2, 19.2, 4.8)
    elif kind in ("folder-open", "folder"):
        folder = QPainterPath()
        folder.moveTo(3.5, 18.5)
        folder.lineTo(3.5, 6.5)
        folder.quadTo(3.5, 5, 5, 5)
        folder.lineTo(8.6, 5)
        folder.quadTo(9.5, 5, 10.1, 5.8)
        folder.lineTo(11.2, 7.6)
        folder.lineTo(17.4, 7.6)
        folder.quadTo(18.7, 7.6, 18.7, 8.9)
        folder.lineTo(18.7, 18.5)
        folder.quadTo(18.7, 20, 17.2, 20)
        folder.lineTo(5, 20)
        folder.quadTo(3.5, 20, 3.5, 18.5)
        folder.closeSubpath()
        painter.drawPath(folder)
        if kind == "folder-open":
            painter.drawLine(7.4, 13.6, 15.4, 13.6)
            painter.drawLine(12.8, 10.9, 15.6, 13.6)
            painter.drawLine(12.8, 16.3, 15.6, 13.6)
    elif kind == "external":
        painter.drawRoundedRect(QRectF(4, 6.5, 13.5, 13.5), 2.2, 2.2)
        painter.drawLine(11.2, 12.8, 19.4, 4.6)
        painter.drawLine(13.6, 4.6, 19.4, 4.6)
        painter.drawLine(19.4, 4.6, 19.4, 10.4)
    elif kind == "target":
        painter.drawEllipse(QRectF(5.5, 5.5, 13, 13))
        painter.drawEllipse(QRectF(10.4, 10.4, 3.2, 3.2))
        painter.drawLine(12, 2.4, 12, 5.2)
        painter.drawLine(12, 18.8, 12, 21.6)
        painter.drawLine(2.4, 12, 5.2, 12)
        painter.drawLine(18.8, 12, 21.6, 12)
    elif kind == "folder-plus":
        folder = QPainterPath()
        folder.moveTo(3.5, 18.2)
        folder.lineTo(3.5, 6.5)
        folder.quadTo(3.5, 5, 5, 5)
        folder.lineTo(8.5, 5)
        folder.quadTo(9.4, 5, 10, 5.8)
        folder.lineTo(11, 7.5)
        folder.lineTo(14.5, 7.5)
        folder.quadTo(15.7, 7.5, 15.7, 8.7)
        folder.lineTo(15.7, 17.2)
        folder.quadTo(15.7, 18.7, 14.2, 18.7)
        folder.lineTo(5, 18.7)
        folder.quadTo(3.5, 18.7, 3.5, 18.2)
        folder.closeSubpath()
        painter.drawPath(folder)
        painter.drawLine(18.4, 12.6, 18.4, 19)
        painter.drawLine(15.2, 15.8, 21.6, 15.8)
    elif kind == "save":
        painter.drawRoundedRect(QRectF(4, 4, 16, 16), 2.2, 2.2)
        painter.drawRect(QRectF(8.2, 4, 7.6, 5.4))
        painter.drawRoundedRect(QRectF(7.2, 13, 9.6, 7), 1.2, 1.2)
        painter.drawLine(15.2, 5.8, 17.2, 5.8)
    elif kind in ("add", "plus"):
        painter.drawLine(12, 4.8, 12, 19.2)
        painter.drawLine(4.8, 12, 19.2, 12)
    elif kind in ("remove", "minus"):
        painter.drawLine(4.8, 12, 19.2, 12)
    elif kind == "add-all":
        for y in (6.5, 12, 17.5):
            painter.drawLine(3.8, y, 11.2, y)
        painter.drawLine(17.4, 12.4, 17.4, 19.6)
        painter.drawLine(13.8, 16, 21, 16)
    elif kind in ("clock", "later"):
        painter.drawEllipse(QRectF(3.5, 3.5, 17, 17))
        painter.drawLine(12, 7.2, 12, 12.4)
        painter.drawLine(12, 12.4, 15.8, 14.6)
    elif kind in ("trash", "delete"):
        painter.drawLine(4.6, 6.9, 19.4, 6.9)
        painter.drawRoundedRect(QRectF(9.2, 3.6, 5.6, 3.3), 1.2, 1.2)
        body = QPainterPath()
        body.moveTo(6.4, 6.9)
        body.lineTo(7.4, 20.2)
        body.quadTo(7.5, 20.6, 7.9, 20.6)
        body.lineTo(16.1, 20.6)
        body.quadTo(16.5, 20.6, 16.6, 20.2)
        body.lineTo(17.6, 6.9)
        painter.drawPath(body)
        painter.drawLine(10.2, 10.4, 10.5, 17.2)
        painter.drawLine(13.8, 10.4, 13.5, 17.2)
    elif kind == "back":
        painter.drawLine(14.6, 5.4, 7.6, 12)
        painter.drawLine(7.6, 12, 14.6, 18.6)
    elif kind == "forward":
        painter.drawLine(9.4, 5.4, 16.4, 12)
        painter.drawLine(16.4, 12, 9.4, 18.6)
    elif kind == "up":
        painter.drawLine(12, 19, 12, 5.6)
        painter.drawLine(6.4, 11.2, 12, 5.6)
        painter.drawLine(17.6, 11.2, 12, 5.6)
    elif kind == "settings":
        for y, knob_x in ((7.2, 15.4), (12, 8.6), (16.8, 14)):
            painter.drawLine(4.2, y, 19.8, y)
            painter.setBrush(QColor(color))
            painter.setPen(Qt.NoPen)
            painter.drawEllipse(QRectF(knob_x - 2.3, y - 2.3, 4.6, 4.6))
            painter.setPen(pen)
            painter.setBrush(Qt.NoBrush)
    elif kind == "help":
        painter.drawEllipse(QRectF(3.5, 3.5, 17, 17))
        painter.drawArc(QRectF(8.3, 6.6, 7.4, 6.4), 200 * 16, -235 * 16)
        painter.drawLine(12, 13.1, 12, 14.7)
        painter.setBrush(QColor(color))
        painter.setPen(Qt.NoPen)
        painter.drawEllipse(QRectF(10.9, 16.6, 2.2, 2.2))
    elif kind in ("export", "upload"):
        painter.drawLine(4.4, 14.6, 4.4, 19.4)
        painter.drawLine(4.4, 19.4, 19.6, 19.4)
        painter.drawLine(19.6, 19.4, 19.6, 14.6)
        painter.drawLine(12, 16.2, 12, 4.8)
        painter.drawLine(7.8, 9, 12, 4.8)
        painter.drawLine(16.2, 9, 12, 4.8)
    elif kind in ("filter", "filter-reset"):
        funnel = QPainterPath()
        funnel.moveTo(3.8, 5.2)
        funnel.lineTo(20.2, 5.2)
        funnel.lineTo(13.7, 12.6)
        funnel.lineTo(13.7, 18.4)
        funnel.lineTo(10.3, 20.4)
        funnel.lineTo(10.3, 12.6)
        funnel.closeSubpath()
        painter.drawPath(funnel)
        if kind == "filter-reset":
            painter.drawLine(16.2, 15.4, 21.2, 20.4)
            painter.drawLine(21.2, 15.4, 16.2, 20.4)
    elif kind == "expand":
        painter.drawLine(5.8, 8.6, 12, 14.4)
        painter.drawLine(18.2, 8.6, 12, 14.4)
        painter.drawLine(5.8, 13.8, 12, 19.6)
        painter.drawLine(18.2, 13.8, 12, 19.6)
    elif kind == "collapse":
        painter.drawLine(5.8, 10.4, 12, 4.6)
        painter.drawLine(18.2, 10.4, 12, 4.6)
        painter.drawLine(5.8, 15.6, 12, 9.8)
        painter.drawLine(18.2, 15.6, 12, 9.8)
    elif kind == "calculate":
        painter.drawRoundedRect(QRectF(5, 3.2, 14, 17.6), 2.2, 2.2)
        painter.drawRoundedRect(QRectF(7.4, 5.8, 9.2, 4.2), 1.0, 1.0)
        painter.setBrush(QColor(color))
        painter.setPen(Qt.NoPen)
        for y in (12.8, 15.6, 18.3):
            for x in (8.7, 12.0, 15.3):
                painter.drawEllipse(QRectF(x - 0.9, y - 0.9, 1.8, 1.8))
    elif kind == "home":
        painter.drawLine(3.6, 11.4, 12, 4)
        painter.drawLine(12, 4, 20.4, 11.4)
        painter.drawLine(5.6, 10.2, 5.6, 20)
        painter.drawLine(5.6, 20, 18.4, 20)
        painter.drawLine(18.4, 20, 18.4, 10.2)
        painter.drawRoundedRect(QRectF(10, 14.2, 4, 5.8), 0.8, 0.8)
    elif kind == "desktop":
        painter.drawRoundedRect(QRectF(3.2, 4.5, 17.6, 12), 1.6, 1.6)
        painter.drawLine(12, 16.5, 12, 20)
        painter.drawLine(8, 20, 16, 20)
    elif kind == "download":
        painter.drawLine(12, 4.2, 12, 15)
        painter.drawLine(7.7, 10.9, 12, 15.2)
        painter.drawLine(16.3, 10.9, 12, 15.2)
        painter.drawLine(4.8, 17.6, 4.8, 20.4)
        painter.drawLine(4.8, 20.4, 19.2, 20.4)
        painter.drawLine(19.2, 20.4, 19.2, 17.6)
    elif kind == "doc":
        page = QPainterPath()
        page.moveTo(6, 3.4)
        page.lineTo(13.8, 3.4)
        page.lineTo(19, 8.6)
        page.lineTo(19, 20.6)
        page.lineTo(6, 20.6)
        page.closeSubpath()
        painter.drawPath(page)
        painter.drawLine(13.8, 3.4, 13.8, 8.6)
        painter.drawLine(13.8, 8.6, 19, 8.6)
        painter.drawLine(9, 12.4, 16, 12.4)
        painter.drawLine(9, 15.6, 16, 15.6)
    elif kind == "folder-star":
        star = QPainterPath()
        for index in range(10):
            radius = 8.6 if index % 2 == 0 else 3.9
            angle = math.radians(-90 + index * 36)
            point = QPointF(12 + math.cos(angle) * radius, 12 + math.sin(angle) * radius)
            if index == 0:
                star.moveTo(point)
            else:
                star.lineTo(point)
        star.closeSubpath()
        painter.drawPath(star)
    elif kind == "lock":
        painter.drawArc(QRectF(7.6, 3.6, 8.8, 9), 0, 180 * 16)
        painter.drawLine(7.6, 8.1, 7.6, 10.4)
        painter.drawLine(16.4, 8.1, 16.4, 10.4)
        painter.drawRoundedRect(QRectF(4.8, 10.2, 14.4, 9.8), 2.2, 2.2)
        painter.setBrush(QColor(color))
        painter.setPen(Qt.NoPen)
        painter.drawEllipse(QRectF(10.9, 12.7, 2.2, 2.2))
        painter.drawRoundedRect(QRectF(11.4, 14.1, 1.2, 3.2), 0.6, 0.6)
    elif kind == "move":
        painter.drawLine(3.8, 12, 18.6, 12)
        painter.drawLine(14.2, 7.4, 18.8, 12)
        painter.drawLine(14.2, 16.6, 18.8, 12)
    else:
        painter.drawEllipse(QRectF(4, 3.8, 16, 4.6))
        painter.drawLine(4, 6.1, 4, 17.9)
        painter.drawLine(20, 6.1, 20, 17.9)
        painter.drawArc(QRectF(4, 15.5, 16, 4.6), 180 * 16, 180 * 16)
        painter.drawLine(8, 10.5, 16, 10.5)
        painter.drawLine(8, 13.3, 16, 13.3)

    painter.end()
    return QIcon(pm)


ROLE_ICON_COLORS = {
    "primary": "#FFFFFF",
    "danger": "#B91C1C",
    "smalldanger": "#B91C1C",
    "smallprimary": "#1E4FD6",
    "tonal": "#1E4FD6",
    "warnsoft": "#B45309",
    "soft": "#475569",
    "chip": "#2F5BD6",
}

BUTTON_ICON_KINDS = {
    "刷新": "refresh",
    "重试": "refresh",
    "返回上级": "up",
    "计算大小": "calculate",
    "打开": "external",
    "目标": "target",
    "管理": "settings",
    "迁移": "move",
    "断开": "unlink",
    "断开联结": "unlink",
    "仅断开联结": "unlink",
    "还原": "restore",
    "还原并断开": "restore",
    "取消": "close",
    "关闭": "close",
    "取消迁移": "close",
    "取消扫描": "close",
    "知道了": "check",
    "确定": "check",
    "保存": "save",
    "保存设置": "save",
    "保存并扫描": "folder-scan",
    "上一步": "back",
    "下一步": "forward",
    "浏览": "folder-open",
    "新建文件夹": "folder-plus",
    "添加文件夹": "folder-plus",
    "移除所选": "remove",
    "仅加入选中的": "add-all",
    "全部加入台账": "add-all",
    "稍后处理": "clock",
    "放弃所选任务": "trash",
    "放弃任务": "trash",
    "永久删除": "trash",
    "恢复": "resume",
    "恢复任务": "resume",
    "恢复所选": "resume",
    "恢复全部": "resume",
    "使用说明": "help",
    "设置": "settings",
    "导出": "export",
    "清空日志": "trash",
    "重置筛选": "filter-reset",
    "展开全部": "expand",
    "收起全部": "collapse",
    "复制详情": "copy",
    "显示原始错误/详细信息": "info",
    "隐藏原始错误/详细信息": "info",
    "以管理员身份重启": "admin",
    "为所选建立联结": "link",
    "建立联结": "link",
    "开始迁移": "play",
    "开始扫描": "folder-scan",
    "开始": "play",
    "只读": "lock",
    "主目录": "home",
    "桌面": "desktop",
    "下载": "download",
    "文档": "doc",
    "推荐目录": "folder-star",
}


def button_icon_kind(text: str) -> str | None:
    label = text.strip().lstrip("←→↩↪ ").rstrip("…▾ ")
    return BUTTON_ICON_KINDS.get(label)


def button_icon_color(role: str) -> str:
    return ROLE_ICON_COLORS.get(role, "#4B5563")