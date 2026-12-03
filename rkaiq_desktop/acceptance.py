"""PC-side shooting evidence and acceptance of an externally reloaded standard IQ."""

from datetime import datetime
import hashlib
import json
from pathlib import Path
import shutil
from types import SimpleNamespace
from uuid import uuid4

from PySide6.QtCore import QLockFile
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QDialog, QDialogButtonBox, QHBoxLayout, QVBoxLayout

from .scenes import PLANS, SCENES
from .comparison import FrameView, save_png
from .session import save_iq
from .widgets import button, label


def now():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def export_record(reply, device, page):
    iq = Path(reply["saved"])
    record_path = iq.with_suffix(".iqbench")
    folder = iq.parent / (iq.stem + "-evidence") / uuid4().hex
    records = {}
    for key in PLANS[page.usage.currentText()]:
        record = page.records.get(key, {})
        entry = {"status": record.get("status", "待拍")}
        for field in ("before", "after", "review"):
            if field in record:
                folder.mkdir(parents=True, exist_ok=True)
                destination = folder / f"{key}-{field}.png"
                shutil.copyfile(record[field], destination)
                entry[field] = destination.relative_to(iq.parent).as_posix()
                entry[field+"_sha256"] = digest(destination)
        if "readings" in record:
            entry["readings"] = record["readings"]
        records[key] = entry
    data = dict(format="iqbench-acceptance-v1", iq=iq.name, sha256=reply["sha256"], created=now(),
                device=device, unit=page.unit.text().strip(), usage=page.usage.currentText(), scenes=records,
                written=reply["written"], keys=reply["checks"], verification={"reload": None, "samples": {}})
    save_iq(record_path, data)
    return record_path


def load_record(path):
    data = json.loads(path.read_text(encoding="utf-8"))
    if (not isinstance(data, dict) or data.get("format") != "iqbench-acceptance-v1"
            or not isinstance(data.get("iq"), str) or Path(data["iq"]).name != data["iq"]
            or Path(data["iq"]).suffix.lower() != ".json" or not isinstance(data.get("keys"), list)
            or not isinstance(data.get("device"), dict) or not isinstance(data.get("scenes"), dict)
            or not isinstance(data.get("verification"), dict) or data.get("usage") not in PLANS):
        raise ValueError("验收记录无效，请选择导出 IQ 旁的 .iqbench 文件。")
    if digest(path.parent / data["iq"]) != data.get("sha256"):
        raise ValueError("本机 JSON 与导出时的 SHA-256 不一致。")
    return data


def check_device(record, current, unit):
    original = record["device"]
    if not current.get("loaded_selection") or current["base_sha256"] != record["sha256"]:
        raise ValueError("请按板卡现有流程加载导出的 JSON，重新连接并选择 3A 实际加载的 IQ。")
    if not original.get("service_instance") or not current.get("service_instance") or current["service_instance"] == original["service_instance"]:
        raise ValueError("尚未确认新的 3A 启动实例。")
    if not current.get("board_id") or not original.get("board_id"):
        raise ValueError("缺少设备身份，无法区分原机和抽验设备。")
    if not unit or not record.get("unit"):
        raise ValueError("导出和验收时都需填写实物样机或模组编号。")
    sample = unit != record["unit"]
    if not sample and current["board_id"] != original["board_id"]:
        raise ValueError("相同样机编号出现在另一台板卡上，请核对实物编号。")
    runtime_key = "rkaiq_package" if original.get("rkaiq_package") else "rkaiq_library_sha256"
    fields = {"sensor_model": "传感器", "isp": "ISP 版本", "mode": "工作模式", "resolution": "分辨率",
              "iq_scene": "IQ 场景", "module": "模组", "lens": "镜头", runtime_key: "RKAIQ 版本"}
    for key, name in fields.items():
        if current.get(key) != original.get(key) or (sample and not current.get(key)):
            raise ValueError(f"规格不匹配或未经确认 · {name}")
    if sample:
        if not record["verification"].get("reload"):
            raise ValueError("请先用原样机完成本机重载验收。")
        if record["verification"]["reload"]["instance"] == current["service_instance"]:
            raise ValueError("更换实物样机后请重新启动 3A 并连接；本次实例已用于原机验收。")
        if any(name != unit and item["instance"] == current["service_instance"]
               for name, item in record["verification"]["samples"].items()):
            raise ValueError("当前 3A 实例已登记为另一台样机，请核对编号。")
        if any(record["scenes"].get(k, {}).get("status") not in ("已保留", "复看通过")
               for k in PLANS[record["usage"]]):
            raise ValueError("导出时还有目标场景待拍或待复看，请补齐并重新导出后做样机抽验。")
    return sample


def evidence_path(record_path, entry):
    field = "review" if entry.get("status") == "复看通过" and "review" in entry else "after"
    path = (record_path.parent / entry[field]).resolve()
    if not path.is_relative_to(record_path.parent.resolve()) or path.suffix.lower() != ".png":
        raise ValueError("验收参考帧路径无效。")
    if digest(path) != entry[field+"_sha256"]:
        raise ValueError("参考帧与导出记录不一致。")
    return path


def compare_scene(parent, key, reference, photo):
    dialog = QDialog(parent)
    dialog.setWindowTitle(SCENES[key].name + " · 复拍验收")
    layout = QVBoxLayout(dialog)
    layout.addWidget(label(SCENES[key].judge, wrap=True))
    photos = QHBoxLayout()
    views = []
    def zoom(x, y, mode=1):
        for view in views:
            view.center = (x, y)
            view.mode = mode
            view.update()
    for title, img in (("已保留效果", QImage(str(reference))), ("本次复拍", photo)):
        if img.isNull():
            raise ValueError("无法读取对照图，请重新采集或检查本地记录。")
        if img.size() != photo.size():
            raise ValueError("复拍帧尺寸与保留的参考帧不同。")
        column = QVBoxLayout()
        column.addWidget(label(title))
        view = FrameView(title)
        view.shot = SimpleNamespace(photo=img)
        view.setFixedHeight(240)
        view.picked.connect(zoom)
        views.append(view)
        column.addWidget(view)
        photos.addLayout(column)
    layout.addLayout(photos)
    layout.addWidget(button("点击画面可同步放大 · 返回全图", lambda: zoom(.5, .5, 0)))
    buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
    buttons.button(QDialogButtonBox.StandardButton.Ok).setText("构图和效果已核对，通过")
    buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("暂不通过")
    buttons.accepted.connect(dialog.accept)
    buttons.rejected.connect(dialog.reject)
    layout.addWidget(buttons)
    dialog.resize(840, 390)
    return dialog.exec() == QDialog.DialogCode.Accepted


def record_check(path, record, sample, unit, instance, key, photo, checked, accepted=True):
    lock = QLockFile(str(path) + ".lock")
    if not lock.tryLock(0):
        raise ValueError("另一窗口正在更新验收记录，请稍后重试。")
    try:
        latest = load_record(path)
        if latest != record:
            raise ValueError("验收记录已更改，请重新打开。")
        result = latest["verification"]
        if sample:
            samples = result["samples"]
            if unit not in samples or samples[unit]["instance"] != instance:
                samples[unit] = {"instance": instance, "scenes": {}}
            entry = samples[unit]
            folder = path.parent / (path.stem + "-evidence")
            folder.mkdir(exist_ok=True)
            capture = folder / f"check-{uuid4().hex}.png"
            save_png(capture, photo)
            entry["scenes"][key] = dict(time=now(), photo=capture.relative_to(path.parent).as_posix(),
                                        sha256=digest(capture), checked=checked, passed=accepted)
            confirmed = {k for k, v in entry["scenes"].items() if v["passed"]}
            passed = set(PLANS[latest["usage"]]) <= confirmed
            entry["passed"] = passed
            status = "同规格样机抽验通过" if passed else f"样机已确认 {len(confirmed)}/{len(PLANS[latest['usage']])} 个场景"
            if not passed:
                status += "。待复拍：" + "、".join(SCENES[k].name for k in PLANS[latest["usage"]] if k not in confirmed)
        else:
            result["reload"] = dict(unit=unit, time=now(), instance=instance, checked=checked)
            status = f"本机重载已验证 · {checked} 项参数回读通过"
        save_iq(path, latest)
        return status
    finally:
        lock.unlock()
