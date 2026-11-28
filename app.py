from __future__ import annotations

import ctypes
import sys
import traceback
from datetime import datetime

from PySide6.QtCore import Qt
from PySide6.QtGui import QFont
from PySide6.QtWidgets import QApplication, QMessageBox

from core.config_store import ConfigStore
from core.folder_scanner import FolderScanner
from core.log_service import LogService
from core.migration_service import MigrationService
from core.paths import config_file, data_dir, logs_file, records_file
from core.records_store import RecordsStore
from ui.main_window import MainWindow
from ui.theme import APP_QSS, make_app_icon
from ui.widgets import HandCursorFilter


def _write_crash_log(text: str) -> str:
    path = data_dir() / "error.log"
    try:
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(f"\n===== {datetime.now().isoformat(timespec='seconds')} =====\n")
            fh.write(text)
            fh.write("\n")
        return str(path)
    except OSError:
        return ""


def _install_exception_hook() -> None:
    def hook(exc_type, exc_value, tb):
        text = "".join(traceback.format_exception(exc_type, exc_value, tb))
        log_path = _write_crash_log(text)
        try:
            QMessageBox.critical(
                None,
                "Data Bridger 遇到未处理的错误",
                "程序遇到一个意外错误。\n\n"
                f"{exc_type.__name__}: {exc_value}\n\n"
                + (f"详细信息已写入：\n{log_path}" if log_path else "详细信息输出到控制台。"),
            )
        except Exception:  # noqa: BLE001
            pass
        print(text, file=sys.stderr)

    sys.excepthook = hook


def main() -> int:
    import multiprocessing

    multiprocessing.freeze_support()  # 句柄扫描跑在子进程，打包后需要它避免重复启动主程序
    if sys.platform == "win32":
        try:
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("DataBridger.Desktop.2")
        except (AttributeError, OSError):
            pass
    QApplication.setHighDpiScaleFactorRoundingPolicy(Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
    app = QApplication(sys.argv)
    app.setApplicationName("DataBridger")
    app.setApplicationDisplayName("Data Bridger")
    app.setOrganizationName("DataBridger")
    app.setStyle("Fusion")
    app.setFont(QFont("Microsoft YaHei UI", 10))
    app.setStyleSheet(APP_QSS)
    icon = make_app_icon(64)
    app.setWindowIcon(icon)
    app.installEventFilter(HandCursorFilter(app))
    _install_exception_hook()

    config = ConfigStore(config_file())
    records = RecordsStore(records_file())
    logs = LogService(logs_file(), config.log_retention_days, config.log_max_entries)
    scanner = FolderScanner()
    service = MigrationService(logs, records, scanner)
    try:
        logs.cleanup()
    except OSError:
        pass

    window = MainWindow(config, records, logs, scanner, service)
    window.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())