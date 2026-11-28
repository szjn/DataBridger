from __future__ import annotations

import os

from PySide6.QtCore import QByteArray, Qt, QTimer
from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QProgressDialog,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from core.paths import data_dir
from .dialogs import (
    AboutDialog,
    MessageDialog,
    ResumeTasksDialog,
    SettingsDialog,
    show_info,
)
from .migrate_wizard import MigrateWizard
from .page_browse import BrowsePage
from .page_junctions import JunctionsPage
from .page_logs import LogsPage
from .theme import BAD, GOOD, MUTED, WARN, make_app_icon
from .widgets import NavButton, make_button
from .workers import ResumeAllWorker

def _object_name(path: str) -> str:
    return os.path.basename(path.rstrip("\\")) or path


class MainWindow(QMainWindow):
    def __init__(self, config, records, logs, scanner, service, parent=None):
        super().__init__(parent)
        self.config = config
        self.records = records
        self.logs = logs
        self.scanner = scanner
        self.service = service
        self._resume_worker = None
        self._resume_progress = None
        self._pending_tasks: list[dict] = []

        self.setWindowTitle("Data Bridger · 目录联结管理器")
        self.setWindowIcon(make_app_icon(64))
        self.setMinimumSize(1040, 660)

        screen = QApplication.primaryScreen()
        if screen:
            available = screen.availableGeometry()
            self.resize(min(1280, available.width() - 80), min(840, available.height() - 80))
        else:
            self.resize(1240, 800)

        central = QWidget()
        root = QVBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        header = QFrame()
        header.setObjectName("Header")
        header_layout = QHBoxLayout(header)
        header_layout.setContentsMargins(20, 8, 20, 8)
        header_layout.setSpacing(10)

        icon = QLabel()
        icon.setPixmap(make_app_icon(40).pixmap(40, 40))
        icon.setFixedSize(40, 40)
        header_layout.addWidget(icon)

        title_box = QVBoxLayout()
        title_box.setSpacing(1)
        title = QLabel("Data Bridger")
        title.setObjectName("AppTitle")
        subtitle = QLabel("Make Junction To Move Data")
        subtitle.setObjectName("AppSub")
        title_box.addWidget(title)
        title_box.addWidget(subtitle)
        header_layout.addLayout(title_box)
        header_layout.addStretch(1)

        self.readonly_badge = QLabel("● 只读模式")
        self.readonly_badge.setObjectName("BadgeReadOnly")
        self.readonly_badge.setToolTip("只读模式已开启：迁移与断开联结被禁用，可在设置中关闭")
        header_layout.addWidget(self.readonly_badge)

        self.resume_btn = make_button("恢复任务", "ghost")
        self.resume_btn.clicked.connect(self._open_resume_dialog)
        header_layout.addWidget(self.resume_btn)
        self.resume_btn.hide()

        help_btn = make_button("使用说明", "ghost")
        help_btn.clicked.connect(lambda: AboutDialog(self).exec())
        header_layout.addWidget(help_btn)

        settings_btn = make_button("设置", "ghost")
        settings_btn.clicked.connect(self._open_settings)
        header_layout.addWidget(settings_btn)
        root.addWidget(header)

        self.browse_page = BrowsePage(config, records, scanner)
        self.junctions_page = JunctionsPage(config, records, logs, scanner, service)
        self.logs_page = LogsPage(logs)

        body = QWidget()
        body_layout = QHBoxLayout(body)
        body_layout.setContentsMargins(0, 0, 0, 0)
        body_layout.setSpacing(0)

        sidebar = QFrame()
        sidebar.setObjectName("Sidebar")
        sidebar.setFixedWidth(150)
        side_layout = QVBoxLayout(sidebar)
        side_layout.setContentsMargins(10, 14, 10, 14)
        side_layout.setSpacing(6)

        self.nav_group = QButtonGroup(self)
        self.nav_group.setExclusive(True)
        self.pages = QStackedWidget()
        entries = [
            ("browse", "文件夹浏览", self.browse_page),
            ("junction", "联结管理", self.junctions_page),
            ("logs", "操作日志", self.logs_page),
        ]
        for index, (kind, label, page) in enumerate(entries):
            button = NavButton(kind, label)
            self.nav_group.addButton(button, index)
            button.clicked.connect(lambda _=False, i=index: self._switch_page(i))
            side_layout.addWidget(button)
            self.pages.addWidget(page)
        side_layout.addStretch(1)
        side_hint = QLabel("本地运行\n数据不出本机")
        side_hint.setObjectName("SidebarHint")
        side_hint.setAlignment(Qt.AlignCenter)
        side_layout.addWidget(side_hint)

        body_layout.addWidget(sidebar)
        body_layout.addWidget(self.pages, 1)
        root.addWidget(body, 1)
        self.setCentralWidget(central)
        self.nav_group.button(0).setChecked(True)

        status = self.statusBar()
        status.setSizeGripEnabled(False)
        status.setStyleSheet("QStatusBar { background:#FFFFFF; border-top:1px solid #E8ECF3; color:#6B7280; }")
        self.status_text = QLabel("就绪")
        self.status_text.setStyleSheet(f"color:{MUTED};")
        status.addWidget(self.status_text)
        data_label = QLabel(f"数据目录：{data_dir()}")
        data_label.setStyleSheet(f"color:{MUTED};")
        data_label.setToolTip(str(data_dir()))
        status.addPermanentWidget(data_label)

        self.browse_page.migrate_requested.connect(self._on_migrate_requested)
        self.browse_page.manage_requested.connect(self._on_manage_requested)
        self.junctions_page.data_changed.connect(self._schedule_refresh)
        self.logs_page.manage_requested.connect(self._on_manage_requested)
        self.pages.currentChanged.connect(self._page_changed)

        self._refresh_timer = QTimer(self)
        self._refresh_timer.setSingleShot(True)
        self._refresh_timer.setInterval(450)
        self._refresh_timer.timeout.connect(self._refresh_after_change)

        self._apply_readonly()
        self._restore_geometry()
        QTimer.singleShot(180, self._post_start)

    # ---------- 启动 ----------
    def _post_start(self) -> None:
        fixed = 0
        try:
            fixed = self.service.correct_pending_logs()
        except Exception as exc:  # noqa: BLE001
            self._set_status(f"自动核对中断日志失败：{exc}", BAD)
        if fixed:
            self.logs_page.reload()
            self._set_status(f"已自动核对并修正 {fixed} 条中断的日志记录", WARN)

        tasks = self._load_pending_tasks()
        started_resume = False
        if tasks:
            dialog = ResumeTasksDialog(self, tasks)
            if dialog.exec() == QDialog.DialogCode.Accepted:
                if dialog.action_mode == "resume":
                    self._run_resume(dialog.chosen)
                    started_resume = True
                elif dialog.action_mode == "discard":
                    for task in dialog.chosen:
                        try:
                            self.service.discard_task(task["id"], "用户选择放弃恢复")
                        except OSError:
                            continue
                    self.junctions_page.refresh()
                    self.logs_page.reload()
                    self._refresh_after_change()
                    self._set_status("已放弃所选恢复任务（未删除任何数据）", MUTED)

        if not self.config.get("first_run_done", False) and not started_resume:
            AboutDialog(self).exec()
            self.config.set("first_run_done", True)

    def _load_pending_tasks(self) -> list[dict]:
        try:
            self._pending_tasks = self.service.interrupted_tasks()
        except Exception:  # noqa: BLE001
            self._pending_tasks = []
        if self._pending_tasks:
            self.resume_btn.setText(f"恢复任务 ({len(self._pending_tasks)})")
            self.resume_btn.show()
        else:
            self.resume_btn.hide()
        return self._pending_tasks

    # ---------- 页面跳转 ----------
    def _switch_page(self, index: int) -> None:
        if not 0 <= index < self.pages.count():
            return
        self.pages.setCurrentIndex(index)
        button = self.nav_group.button(index)
        if button and not button.isChecked():
            button.setChecked(True)

    def _page_changed(self, index: int) -> None:
        page = self.pages.widget(index)
        if page is self.browse_page:
            self.browse_page.refresh(quiet=True)
        elif page is self.junctions_page:
            self.junctions_page.refresh(quiet=True)
        elif page is self.logs_page:
            self.logs_page.reload()

    def _on_manage_requested(self, link_path: str) -> None:
        self._switch_page(1)
        needle = os.path.basename(link_path.rstrip("\\")) or link_path
        self.junctions_page.set_search(needle)
        self._set_status(f"正在查看联结：{link_path}", MUTED)

    # ---------- 迁移 ----------
    def _on_migrate_requested(self, sources, sizes) -> None:
        if self.config.read_only:
            show_info(self, "只读模式", "当前处于只读模式，迁移入口已禁用。请在“设置”中关闭只读模式。")
            return
        sources = [str(s) for s in (sources or [])]
        if not sources:
            return
        wizard = MigrateWizard(
            self.config,
            self.records,
            self.logs,
            self.scanner,
            self.service,
            sources,
            sizes or {},
            self,
        )
        wizard.data_changed.connect(self._schedule_refresh)
        wizard.exec()
        wizard.deleteLater()
        self._refresh_after_change()
        self.browse_page.on_migration_finished(sources)
        self._load_pending_tasks()

    # ---------- 刷新 ----------
    def _schedule_refresh(self) -> None:
        self._refresh_timer.start()

    def _refresh_after_change(self) -> None:
        self.logs_page.reload()
        self.junctions_page.refresh()
        self.browse_page.refresh_disks()
        self._load_pending_tasks()

    # ---------- 恢复任务 ----------
    def _open_resume_dialog(self) -> None:
        if self._resume_worker and self._resume_worker.isRunning():
            show_info(self, "正在恢复", "恢复任务正在进行，请等待完成或取消后再试。")
            return
        tasks = self._load_pending_tasks()
        if not tasks:
            show_info(self, "没有待恢复任务", "当前没有检测到中断的迁移任务。", level="success")
            return
        dialog = ResumeTasksDialog(self, tasks)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        if dialog.action_mode == "resume":
            self._run_resume(dialog.chosen)
        elif dialog.action_mode == "discard":
            for task in dialog.chosen:
                try:
                    self.service.discard_task(task["id"], "用户选择放弃恢复")
                except OSError:
                    continue
            self._refresh_after_change()
            self._set_status("已放弃所选恢复任务（未删除任何数据）", MUTED)

    def _run_resume(self, tasks: list[dict]) -> None:
        if not tasks:
            return
        progress = QProgressDialog("正在恢复迁移任务…", "取消", 0, len(tasks), self)
        progress.setWindowTitle("恢复迁移任务")
        progress.setWindowModality(Qt.WindowModal)
        progress.setMinimumDuration(0)
        progress.setAutoClose(False)
        progress.setAutoReset(False)
        worker = ResumeAllWorker(self.service, tasks, self)
        processed = {"count": 0}

        def on_task_done(result):
            processed["count"] += 1
            progress.setValue(processed["count"])
            name = _object_name(result.source)
            state = "成功" if result.ok else "未完成"
            progress.setLabelText(f"[{processed['count']}/{len(tasks)}] {name}：{state}\n{result.message}")

        worker.task_done.connect(on_task_done)
        worker.progress.connect(lambda p: progress.setLabelText(p.message or "正在恢复…"))
        worker.done.connect(lambda results: self._on_resume_finished(results, progress))
        worker.finished.connect(worker.deleteLater)
        progress.canceled.connect(worker.cancel)
        self._resume_worker = worker
        self._resume_progress = progress
        progress.show()
        worker.start()
        self._set_status(f"正在恢复 {len(tasks)} 个迁移任务…", WARN)

    def _on_resume_finished(self, results, progress) -> None:
        progress.close()
        self._resume_worker = None
        self._resume_progress = None
        ok = [r for r in results if r.ok]
        bad = [r for r in results if not r.ok]
        sources = [r.source for r in ok]
        if sources:
            self.browse_page.on_migration_finished(sources)
        self._refresh_after_change()
        if bad:
            details = "\n".join(
                f"{_object_name(r.source)}：{r.message}" + (f"\n原始错误：{r.error_raw}" if r.error_raw else "")
                for r in bad
            )
            MessageDialog(
                self,
                "恢复任务结束",
                f"成功恢复 {len(ok)} 项，仍有 {len(bad)} 项未完成。可以处理问题后再次点击“恢复任务”。",
                details,
                "warning",
            ).exec()
            self._set_status(f"恢复结束：成功 {len(ok)} 项，未完成 {len(bad)} 项", WARN)
        else:
            show_info(self, "恢复完成", f"{len(ok)} 个迁移任务已全部完成。", level="success")
            self._set_status(f"恢复完成：{len(ok)} 项", GOOD)

    # ---------- 设置 ----------
    def _open_settings(self) -> None:
        dialog = SettingsDialog(self, self.config)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        values = dialog.values()
        self.config.update(values)
        self.logs.retention_days = self.config.log_retention_days
        self.logs.max_entries = self.config.log_max_entries
        try:
            removed = self.logs.cleanup()
        except OSError:
            removed = 0
        self.browse_page.apply_config()
        self.junctions_page.apply_config()
        self._apply_readonly()
        self.logs_page.reload()
        message = "设置已保存。"
        if removed:
            message += f"按新的保留策略清理了 {removed} 条旧日志。"
        self._set_status(message, GOOD)

    def _apply_readonly(self) -> None:
        read_only = self.config.read_only
        self.readonly_badge.setVisible(read_only)

    # ---------- 窗口状态 ----------
    def _restore_geometry(self) -> None:
        geometry = self.config.get("window_geometry", "")
        if geometry:
            try:
                self.restoreGeometry(QByteArray.fromBase64(geometry.encode("ascii")))
            except (ValueError, TypeError):
                pass
        state = self.config.get("window_state", "")
        if state:
            try:
                self.restoreState(QByteArray.fromBase64(state.encode("ascii")))
            except (ValueError, TypeError):
                pass

    def _save_geometry(self) -> None:
        self.config.set(
            "window_geometry",
            bytes(self.saveGeometry().toBase64()).decode("ascii"),
            save=False,
        )
        self.config.set(
            "window_state",
            bytes(self.saveState().toBase64()).decode("ascii"),
            save=False,
        )
        self.config.save()

    def _set_status(self, text: str, color: str = MUTED) -> None:
        self.status_text.setText(text)
        self.status_text.setStyleSheet(f"color:{color};")

    def closeEvent(self, event: QCloseEvent) -> None:
        if self._resume_worker and self._resume_worker.isRunning():
            show_info(self, "恢复任务进行中", "请等待恢复完成，或先在进度窗口点击“取消”后再退出。")
            event.ignore()
            return
        self._refresh_timer.stop()
        try:
            self.browse_page.shutdown()
            self.junctions_page.shutdown()
        except Exception:  # noqa: BLE001
            pass
        try:
            self._save_geometry()
        except OSError:
            pass
        super().closeEvent(event)