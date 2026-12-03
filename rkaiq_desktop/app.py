"""Qt application and one-in-flight tuning workflow."""

from pathlib import Path
import sys
from datetime import datetime

from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QApplication, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QTableWidget, QTableWidgetItem, QHBoxLayout, QMainWindow, QMessageBox, QScrollArea, QStackedWidget,
    QVBoxLayout, QWidget,
)

from board.rkaiq_controls import AE_CONTROLS

from .connection import ConnectionPage, STEPS
from .acceptance import export_record
from .scene_workflow import SceneWorkflow
from .comparison import Shot, save_png
from .session import SshSession, validate_login
from .theme import STYLE
from .widgets import box, button, label
from .workbench import Workbench


class SessionEvents(QObject):
    received = Signal(str, object)
    finished = Signal(str, bool)


class Window(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("RKAIQ 在线调参")
        self.resize(1030, 725)
        self.setMinimumSize(760, 490)
        self.events = SessionEvents(self)
        self.events.received.connect(self.receive)
        self.events.finished.connect(self.session_finished)
        self.session = None
        self.closing = False
        self.exit_requested = False
        self.operation = None
        self.state = {}
        self.initial = {}
        self.pending = {}
        self.sent = {}
        self.refresh_queued = False
        self.scan_queued = False
        self.export_target = None
        self.export_decisions = {}
        self.restore_queued = False
        self.reference_target = None
        self.capture_queued = False
        self.selection = None
        self.flush = QTimer(self)
        self.flush.setSingleShot(True)
        self.flush.setInterval(85)
        self.flush.timeout.connect(self.dispatch)

        surface = QWidget()
        surface.setObjectName("surface")
        shell = QVBoxLayout(surface)
        shell.setContentsMargins(0, 0, 0, 0)
        shell.setSpacing(0)
        top, header = box(surface, "topbar", (18, 8, 18, 8))
        title = QHBoxLayout()
        title.addWidget(label("RKAIQ", "badge"))
        title.addWidget(label("在线调参工作台", "section"))
        title.addStretch()
        title.addWidget(button("参数指南", lambda: self.workbench.open_guide()))
        title.addWidget(label("RKAIQ  /  LIVE TUNING", "muted"))
        header.addLayout(title)
        shell.addWidget(top)
        self.stack = QStackedWidget()
        self.connection = ConnectionPage()
        self.login_scroll = QScrollArea()
        self.login_scroll.setWidgetResizable(True)
        self.login_scroll.setWidget(self.connection)
        self.workbench = Workbench()
        self.stack.addWidget(self.login_scroll)
        self.stack.addWidget(self.workbench)
        shell.addWidget(self.stack, 1)
        self.setCentralWidget(surface)

        self.connection.login_requested.connect(self.login)
        self.connection.selection_requested.connect(self.select)
        self.connection.scan_requested.connect(self.queue_scan)
        self.connection.disconnect_requested.connect(self.disconnect)
        self.workbench.changed.connect(self.change)
        self.workbench.batch_changed.connect(self.change_many)
        self.workbench.save_requested.connect(self.save)
        self.workbench.refresh_requested.connect(self.refresh)
        self.workbench.restore_requested.connect(self.restore)
        self.workbench.gamma_requested.connect(self.restore_gamma)
        self.workbench.scan_requested.connect(self.queue_scan)
        self.workbench.disconnect_requested.connect(self.disconnect)
        self.workbench.quit_requested.connect(self.close)
        self.workbench.comparison.reference_requested.connect(self.save_reference)
        self.workbench.comparison.retake_requested.connect(self.queue_capture)
        self.workbench.compare.toggled.connect(self.toggle_comparison)
        self.scenes = SceneWorkflow(self)

    def login(self, host, user, password):
        if self.session:
            return
        try:
            validate_login(host, user, password)
        except ValueError as error:
            self.connection.reset(str(error), error=True)
            return
        self.host = host
        self.connection.connecting()
        self.session = SshSession(self.events.received.emit, self.events.finished.emit)
        self.session.start(host, user, password)

    def submit(self, operation, message, target=None):
        self.operation = operation
        self.session.submit(operation, message, target)

    def queue_scan(self):
        self.scan_queued = True
        self.kick()

    def scan(self):
        self.reset_tuning()
        self.stack.setCurrentWidget(self.login_scroll)
        self.connection.scanning()
        self.submit("scan", {"list": True})

    def select(self, message):
        if self.session and not self.closing and self.operation is None:
            stage = ("正在查找该 Sensor 的 IQ 文件" if message["iq_file"] is None else
                     "正在读取 IQ 场景列表" if message["scene_lookup"] else "正在读取所选 IQ 基线并回读设备")
            self.connection.selecting(stage)
            self.submit("select", message)

    def reset_tuning(self):
        self.reference_target = None
        self.capture_queued = False
        self.workbench.compare.setChecked(False)
        self.workbench.comparison.reset()
        self.workbench.scene_page.reset()
        self.scenes.check = None
        self.workbench.clear_guide_context()
        self.flush.stop()
        self.state.clear()
        self.initial.clear()
        self.sent.clear()
        self.pending.clear()
        self.restore_queued = False
        self.export_decisions.clear()
        self.refresh_queued = False
        self.scan_queued = False
        self.export_target = None
        self.selection = None

    def receive(self, operation, reply):
        if self.closing:
            return
        if operation == "phase":
            if reply == "connected":
                self.connection.set_stage(1, 1, "SSH 登录成功，正在检查板卡工具")
            elif reply == "upload":
                self.connection.set_stage(1, 1, "正在将调参脚本传入板端内存")
            elif reply == "start":
                self.scan()
            return
        if operation != self.operation:
            return
        self.operation = None
        if reply.get("reselect"):
            self.reset_tuning()
            self.stack.setCurrentWidget(self.login_scroll)
            self.connection.show_nodes([], reply["error"])
            return
        if operation == "scan":
            self.connection.show_nodes(reply.get("nodes", []), reply.get("error", ""))
        elif operation == "select":
            self.open_selection(reply)
        elif operation in ("reference","capture"):
            self.finish_capture(operation, reply)
        elif operation.startswith("scene_"):
            self.scenes.finish(operation, reply)
        else:
            self.finish_tuning(operation, reply)
        self.kick()

    def apply_readback(self, reply):
        if "state" in reply:
            if reply.get("full_state"):
                self.state.clear()
            elif "ranges" in reply:
                for key in AE_CONTROLS:
                    self.state.pop(key, None)
            self.state.update(reply["state"])
            if "ranges" in reply:
                self.workbench.set_exposure(reply["ranges"], reply.get("work_mode"), reply.get("actual_exposure", {}))
                self.scenes.device["mode"] = reply.get("work_mode")
            if "runtime" in reply:
                self.workbench.set_runtime(reply["runtime"])

    def finish_tuning(self, operation, reply):
        self.sent.clear()
        if operation == "export" and "conflicts" in reply:
            choices = self.resolve_export_conflicts(reply["conflicts"])
            if choices is None:
                self.export_target = None
                self.workbench.set_status("已取消导出")
            else:
                self.export_decisions.update(choices)
            self.render()
            return
        self.apply_readback(reply)
        error = reply.get("error", reply.get("warning"))
        if error is not None or operation == "export":
            self.export_target = None
        self.render()
        if error is not None:
            self.workbench.set_status(error, "error")
            # A failed write may have changed the device before readback.
            if operation == "set":
                self.submit("resync", {"set": {}})
        elif operation == "export":
            try:
                if reply["different_conditions"] or any(self.state.get(k) != v for k, v in reply["observed"].items()):
                    self.workbench.scene_page.invalidate_reviews()
                record = export_record(reply, self.scenes.device, self.workbench.scene_page)
                self.workbench.set_status(f'IQ 已导出 · 本机重载、同规格样机抽验待验证。验收记录 · {record}', "ok")
            except (OSError, ValueError) as exc:
                self.workbench.set_status(f'IQ 已保存至 {reply["saved"]}，验收记录保存失败 · {exc}', "error")
        elif operation == "restore":
            self.workbench.scene_page.reset()
            self.scenes.render()
            self.workbench.set_status("已恢复打开调参时的原配置，设备回读通过。", "ok")
        elif operation != "resync" and self.export_target is None:
            if self.pending:
                self.workbench.set_status("正在应用调参改动…", "busy")
            else:
                self.workbench.set_status("设备已回读 · 参数已同步", "ok")
        if operation in ("set", "restore", "resync") and error is None:
            self.queue_capture()

    def open_selection(self, reply):
        if "error" in reply:
            self.connection.finish_selection(reply["error"])
            return
        if "iq_choices" in reply:
            self.connection.choose_iq(reply["iq_choices"], reply["preferred_iq"], reply["loaded_iq"],
                                      set(reply.get("matched_iq", ())))
            return
        if "iq_scenes" in reply:
            self.connection.choose_scene(reply["iq_scenes"])
            return
        self.selection = reply["iq_file"]
        self.state = reply["state"].copy()
        self.initial = self.state.copy()
        self.workbench.open(self.host, reply)
        self.scenes.opened(reply)
        self.connection.set_stage(4, None, "设备与 IQ 已加载", "ok")
        self.workbench.set_status(
            reply.get("offline", "设备已连接 · 参数已回读"), "error" if "offline" in reply else "ok",
        )
        self.render()
        self.stack.setCurrentWidget(self.workbench)
        self.workbench.navigation.button(self.workbench.pages.currentIndex()).setFocus()

    def change(self, key, value):
        self.change_many({key: value})

    def change_many(self, changes):
        if (self.session and not self.closing and self.export_target is None
                and self.reference_target is None and not self.restore_queued and self.operation != "restore"
                and not (self.operation or "").startswith("scene_")
                and changes and changes.keys() <= self.state.keys()):
            self.scenes.changed()
            if not self.pending:
                self.workbench.set_status("正在应用调参改动…", "busy")
            for key, other in (("enhance", "dehaze_filter"), ("dehaze_filter", "enhance")):
                if changes.get(key) and other in self.state and other not in changes:
                    self.pending[other] = False
            self.pending.update(changes)
            if self.workbench.compare.isChecked() and self.workbench.comparison.path:
                self.workbench.comparison.captions[1].setText("当前帧 · 等待参数回读")
            self.workbench.update_targets({**self.sent, **self.pending})
            self.scenes.render()
            self.kick()

    def render(self):
        editable = bool(self.state) and not self.closing and self.export_target is None
        editing = editable and self.reference_target is None and not self.restore_queued and self.operation != "restore"
        editing = editing and not (self.operation or "").startswith("scene_")
        self.workbench.render(self.state, {**self.sent, **self.pending},
                              editing)
        self.workbench.comparison.actions(editing)
        self.scenes.render()

    def save_reference(self):
        if self.reference_target or not self.state or self.workbench.scene_page.active:
            return
        name = datetime.now().strftime("IQBench-%Y%m%d-%H%M%S.png")
        path, _ = QFileDialog.getSaveFileName(self, "保存实拍基准帧到本机", name, "PNG 图像 (*.png)")
        if path and self.session and not self.closing and self.selection:
            if Path(path).suffix.lower() not in ("", ".png"):
                self.workbench.comparison.note.setText("请用 .png 扩展名保存无损基准帧。")
                return
            self.reference_target = Path(path)
            if not self.reference_target.suffix:
                self.reference_target = self.reference_target.with_suffix(".png")
            self.capture_queued = False
            self.workbench.comparison.note.setText("正在等待参数回读并拍摄基准帧…")
            self.render()
            self.kick()

    def toggle_comparison(self, visible):
        if visible:
            self.queue_capture()
        else:
            self.capture_queued = False

    def queue_capture(self):
        panel = self.workbench.comparison
        if self.workbench.compare.isChecked() and panel.path and self.reference_target is None:
            self.workbench.scene_page.ready_frame = False
            self.capture_queued = True
            panel.captions[1].setText("当前帧 · 等待更新")
            self.scenes.render()
            self.kick()

    def finish_capture(self, operation, reply):
        panel = self.workbench.comparison
        path = self.reference_target if operation == "reference" else None
        if operation == "reference":
            self.reference_target = None
        try:
            if "error" in reply:
                raise ValueError(reply["error"])
            if operation == "capture" and (self.pending or self.restore_queued or self.reference_target or self.capture_queued):
                return
            shot = Shot.read(reply["frame"])
            if path is not None:
                save_png(path, shot.photo)
            panel.show_shot(shot, path)
            if self.workbench.scene_page.active:
                self.workbench.scene_page.ready_frame = True
            if path is not None:
                self.workbench.set_status(f"基准帧已保存 · {path}", "ok")
        except (KeyError, OSError, ValueError) as error:
            if operation == "capture":
                panel.captions[1].setText("当前帧 · 拍摄失败")
            panel.note.setText(str(error))
        finally:
            self.render()

    def refresh(self):
        self.refresh_queued = True
        self.kick()

    def restore(self):
        self.pending.clear()
        self.restore_queued = True
        self.capture_queued = False
        self.render()
        self.kick()

    def restore_gamma(self):
        if "gamma_curve" in self.state and "gamma_curve" in self.workbench.defaults:
            self.change("gamma_curve", self.workbench.defaults["gamma_curve"])

    def resolve_export_conflicts(self, conflicts):
        dialog = QDialog(self)
        dialog.setWindowTitle("核对导出值与生效条件")
        layout = QVBoxLayout(dialog)
        layout.addWidget(label("标定值或所选场景的生效条件有差异。请选择写入 JSON 的值。", wrap=True))
        grid = QTableWidget(len(conflicts), 4)
        grid.setHorizontalHeaderLabels(("参数／依赖", "方案一", "方案二", "导出选择"))
        selectors = {}
        for row, (key, item) in enumerate(conflicts.items()):
            first, second = item.get("labels", ("上次确认", "板端最新"))
            for col, value in enumerate((item["name"], f"{first} · {item['target']}", f"{second} · {item['live']}")):
                cell = QTableWidgetItem(str(value))
                cell.setFlags(cell.flags() & ~Qt.ItemFlag.ItemIsEditable)
                grid.setItem(row, col, cell)
            selector = QComboBox()
            selector.addItem(first, "target")
            selector.addItem(second, "live")
            grid.setCellWidget(row, 3, selector)
            selectors[key] = selector
        grid.resizeColumnsToContents()
        layout.addWidget(grid)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        dialog.resize(720, 360)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            return {k: {**conflicts[k], "use": widget.currentData()} for k, widget in selectors.items()}
        return None

    def save(self):
        if self.workbench.scene_page.active:
            return
        path, _ = QFileDialog.getSaveFileName(
            self, f"保存 IQ 到本机 · {self.workbench.metadata['iq_scene'].text()}",
            f"{Path(self.selection).stem}-tuned.json" if self.selection else "", "RKAIQ IQ JSON (*.json)",
        )
        if path and self.state and self.session and not self.closing:
            target = Path(path)
            if target.suffix and target.suffix.lower() != ".json":
                self.workbench.set_status("请以 .json 扩展名导出 Rockchip IQ。", "error")
                return
            self.export_decisions.clear()
            self.export_target = target if target.suffix else target.with_suffix(".json")
            self.workbench.set_status("正在确认改动并生成本机 IQ 文件…", "busy")
            self.render()
            self.kick()

    def kick(self):
        if (self.session and self.operation is None and not self.closing and not self.flush.isActive()
                and (self.pending or self.restore_queued or self.refresh_queued or self.export_target or self.scan_queued
                     or self.reference_target or self.capture_queued)):
            self.flush.start()

    def dispatch(self):
        # Merge slider edits and wait for readback before sending another request.
        if self.closing or self.session is None or self.operation is not None:
            return
        if self.restore_queued:
            self.restore_queued = False
            self.submit("restore", {"restore": True})
        elif self.pending:
            self.sent, self.pending = self.pending, {}
            self.submit("set", {"set": self.sent})
        elif self.refresh_queued:
            self.refresh_queued = False
            self.submit("refresh", {"set": {}})
        elif self.export_target:
            self.submit("export", {"export": True, "decisions": self.export_decisions.copy()}, self.export_target)
        elif self.scan_queued:
            self.scan()
        elif self.reference_target:
            self.submit("reference", {"capture": True})
        elif self.capture_queued:
            self.capture_queued = False
            self.submit("capture", {"capture": True})

    def disconnect(self):
        if self.session and not self.closing:
            self.closing = True
            self.flush.stop()
            self.render()
            self.workbench.set_status("正在恢复本次调参并释放板端会话…", "busy")
            self.connection.closing()
            self.session.close()

    def session_finished(self, error, cleaned):
        stage = self.connection.active
        if error and stage is not None:
            error = f"{STEPS[stage]}失败 · {error}"
        if not cleaned:
            error = f"{error}\n未能确认板端调参恢复和会话清理".strip()
        self.session = None
        self.operation = None
        self.closing = False
        self.reset_tuning()
        if self.exit_requested:
            if not cleaned:
                QMessageBox.warning(self, "板端清理", error)
            self.close()
        else:
            self.connection.reset(error or "会话已断开", bool(error), completed=(stage or 0) if error else 0)
            self.stack.setCurrentWidget(self.login_scroll)

    def closeEvent(self, event):
        if self.session is None:
            if self.workbench.guide:
                self.workbench.guide.close()
            event.accept()
        else:
            event.ignore()
            self.exit_requested = True
            self.disconnect()


def main():
    app = QApplication(sys.argv)
    app.setApplicationName("RKAIQ Workbench")
    app.setStyle("Fusion")
    app.setEffectEnabled(Qt.UIEffect.UI_AnimateCombo, False)
    app.setFont(QFont("Segoe UI", 10))
    app.setStyleSheet(STYLE)
    window = Window()
    window.show()
    return app.exec()
