"""Connect the scene page to the workbench's serialized SSH request queue."""

from pathlib import Path
from tempfile import mkdtemp
from uuid import uuid4

from PySide6.QtWidgets import QFileDialog

from . import acceptance
from .comparison import Shot, save_png
from .scenes import PLANS, SCENES, trial_values


class SceneWorkflow:
    def __init__(self, window):
        self.window = window
        self.work = window.workbench
        self.page = self.work.scene_page
        self.panel = self.work.comparison
        self.device = {}
        self.check = None
        for key, widget in self.page.actions.items():
            widget.clicked.connect(getattr(self, key))
        for i, widget in enumerate(self.page.trials):
            widget.clicked.connect(lambda _, index=i: self.trial(index))
        self.page.verify.clicked.connect(self.verify)

    def opened(self, reply):
        self.check = None
        self.device = {**reply.get("profile", {}), **reply.get("optics", {}), "iq_scene": reply.get("iq_scene"),
                       "mode": reply.get("work_mode"), "base_file": reply["iq_file"]}
        self.page.hint.setText(self.panel.issue or "选一个能布置的场景，稳定光照后拍摄基准。照片只保存在 PC。")

    def idle(self):
        w = self.window
        return bool(w.session and w.state and not any((w.closing, w.operation, w.pending, w.sent, w.export_target,
                        w.reference_target, w.capture_queued, w.restore_queued, w.refresh_queued, w.scan_queued)))

    def render(self):
        p = self.page
        p.controls(self.idle(), not self.panel.issue)
        if p.active:
            self.panel.save.setEnabled(False)
            self.work.compare.setEnabled(False)
            self.work.save.setEnabled(False)
        else:
            self.work.compare.setEnabled(True)

    def send(self, name, message):
        self.window.submit(name, message)
        self.window.render()

    def local_path(self, suffix):
        return self.page.folder / f"{self.page.selector.currentData()}-{uuid4().hex}-{suffix}.png"

    def begin(self):
        if not self.idle() or self.page.active:
            return
        if not self.page.folder:
            parent = QFileDialog.getExistingDirectory(self.window, "选择本机实拍照片保存目录")
            if not parent or not self.idle():
                return
            try:
                self.page.folder = Path(mkdtemp(prefix="IQBench-", dir=parent))
            except OSError as error:
                self.page.hint.setText(str(error))
                return
        self.send("scene_begin", {"scene_step": "begin"})

    def keep(self):
        if not self.idle() or not self.page.active or not self.page.ready_frame:
            return
        try:
            self.after = self.local_path("after")
            save_png(self.after, self.panel.views[1].shot.photo)
        except OSError as error:
            self.page.hint.setText(str(error))
            return
        self.send("scene_keep", {"scene_step": "keep"})

    def undo(self):
        if self.page.active and self.idle():
            self.send("scene_undo", {"scene_step": "undo"})

    def skip(self):
        key = self.page.selector.currentData()
        if not self.page.active and self.idle():
            if not self.page.records.get(key, {}).get("after"):
                self.page.records[key] = {"status": "稍后再拍"}
            self.advance()

    def advance(self):
        self.page.populate()
        combo = self.page.selector
        for offset in range(1, combo.count()+1):
            idx = (combo.currentIndex()+offset) % combo.count()
            if self.page.records.get(combo.itemData(idx), {}).get("status") not in ("已保留", "复看通过", "稍后再拍"):
                combo.setCurrentIndex(idx)
                break
        self.page.describe()

    def adjust(self):
        if self.page.active:
            topic = SCENES[self.page.active].topic
            if topic in self.work.table_topics or topic in self.window.state:
                self.work.jump_to_control(topic)
                self.work.set_status("调好后点左侧「场景调优」保留或撤销本步。")
            else:
                self.page.hint.setText("当前节点没有此项的可读接口，可按画面复核或稍后再拍。")

    def trial(self, index):
        if not self.idle() or not self.page.active or not self.page.ready_frame:
            return
        topic = SCENES[self.page.active].topic
        try:
            changes = trial_values(topic, index, self.window.state, self.work, self.panel)
            changes = {k: v for k, v in changes.items() if self.window.state[k] != v}
            if not changes:
                raise ValueError("当前设置已是该值或已达到范围边界。")
            self.window.change_many(changes)
            self.page.hint.setText("请等设备回读和复拍，然后对照同一位置。"
                                   + (" 固定光源试调只适用于当前光源；多光源产品请复核自动模式。" if topic == "wb_mode" else ""))
        except ValueError as error:
            self.page.hint.setText(str(error))

    def changed(self):
        if self.page.active:
            self.page.mutated = True
            self.page.ready_frame = False
        elif self.page.records:
            self.page.invalidate_reviews()

    def review(self):
        if self.idle() and not self.page.active:
            self.send("scene_review", {"capture": True})

    def verify(self):
        if not self.idle() or self.page.active:
            return
        filename, _ = QFileDialog.getOpenFileName(self.window, "选择要验收的本机记录", "", "IQBench 验收记录 (*.iqbench)")
        if not filename or not self.idle():
            return
        try:
            path = Path(filename)
            record = acceptance.load_record(path)
            unit = self.page.unit.text().strip()
            sample = acceptance.check_device(record, self.device, unit)
            key = self.page.selector.currentData()
            if sample and key not in PLANS[record["usage"]]:
                raise ValueError("请在场景列表中选择此次导出的目标场景。")
            if sample:
                acceptance.evidence_path(path, record["scenes"][key])
            self.check = path, record, sample, unit, key
            self.send("scene_verify", {"verify_profile": record["sha256"], "keys": record["keys"], "mode": self.device["mode"]})
        except (OSError, ValueError, KeyError, TypeError) as error:
            self.page.hint.setText(str(error))

    def finish(self, operation, reply):
        page, panel = self.page, self.panel
        self.window.apply_readback(reply)
        key = page.selector.currentData()
        try:
            if "error" in reply or "warning" in reply:
                raise ValueError(reply.get("error") or reply["warning"])
            if operation == "scene_begin":
                page.active = key  # The board checkpoint exists even if the local PNG write fails.
                page.mutated = page.ready_frame = False
                self.work.compare.setChecked(True)
                self.window.capture_queued = False
                panel.reset()
                shot = Shot.read(reply["frame"])
                before = self.local_path("before")
                save_png(before, shot.photo)
                panel.topic = SCENES[key].topic
                panel.show_shot(shot, before)
                panel.mode.setCurrentIndex(2 if panel.topic == "cnr" else 0)
                self.readings = dict(iso=reply.get("runtime", {}).get("iso"), exposure=reply.get("actual_exposure", {}),
                                     source=shot.source)
                page.ready_frame = True
                page.hint.setText("基准已保存。可小步试调或打开对应参数；撤销本步会恢复这张基准拍摄时的设置。")
            elif operation == "scene_keep":
                if page.mutated:
                    page.invalidate_reviews(key)
                page.records[key] = dict(before=str(panel.path), after=str(self.after), status="已保留", readings=self.readings)
                self.finished_step("本步已保留。请按提示布置下一场景；先前场景若显示「待复看」，请跨场景复拍。")
            elif operation == "scene_undo":
                self.finished_step("本步参数已撤销并回读，之前保留的场景仍可复看。")
            elif operation == "scene_review":
                entry = page.records[key]
                shot = Shot.read(reply["frame"])
                if acceptance.compare_scene(self.window, key, entry["after"], shot.photo):
                    after = self.local_path("review")
                    save_png(after, shot.photo)
                    entry.update(status="复看通过", review=str(after))
                else:
                    entry["status"] = "待复看"
                page.populate()
            elif operation == "scene_verify":
                path, record, sample, unit, key = self.check
                shot = Shot.read(reply["frame"])
                accepted = True
                if sample:
                    reference = acceptance.evidence_path(path, record["scenes"][key])
                    accepted = acceptance.compare_scene(self.window, key, reference, shot.photo)
                status = acceptance.record_check(path, record, sample, unit, self.device["service_instance"],
                                                 key, shot.photo, reply["checked"], accepted)
                page.hint.setText(status)
        except (OSError, ValueError, KeyError, TypeError) as error:
            if operation == "scene_undo":
                page.ready_frame = False
            page.hint.setText(str(error))
            self.work.set_status(str(error), "error")
        finally:
            self.check = None
            self.window.render()

    def finished_step(self, message):
        self.page.active = None
        self.page.ready_frame = False
        self.work.compare.setChecked(False)
        self.panel.reset()
        self.page.hint.setText(message)
        self.advance()
