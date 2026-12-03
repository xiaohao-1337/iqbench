"""Everyday shooting tasks and small, reversible trials for the novice workbench."""

from dataclasses import dataclass

from PySide6.QtWidgets import QComboBox, QHBoxLayout, QLineEdit, QPushButton, QVBoxLayout, QWidget

from board.rkaiq_controls import EXPOSURE_FRAMES, PARAMETERS, WB_GAIN, WB_MANUAL
from .comparison import neutral_sample
from .widgets import label


@dataclass(frozen=True)
class Scene:
    name: str
    topic: str
    setup: str
    judge: str


SCENES = {
    "window": Scene("窗边明暗层次", "gamma_curve", "固定机位，把深色布、有字的书和明亮窗帘放进同一画面。",
                    "看暗布纹理和窗帘褶皱。先微调曝光；曝光稳定后再用 Gamma 调中间调。"),
    "day": Scene("自然光下的白平衡", "wb_mode", "在窗边或室外阴影下放一张灰卡或无反光白纸，旁边放熟悉颜色的物体。",
                 "点击灰卡或纸面，比较同一小块区域。白纸只作目视参考。"),
    "lamp": Scene("室内灯下的白平衡", "wb_mode", "把同一张灰卡或白纸移到单一室内灯下，等自动白平衡稳定。",
                  "纸面和熟悉物体的颜色都应自然。需适应多种光源时，复看自动白平衡的跟随效果。"),
    "dim": Scene("弱光噪点和纹理", "cnr", "调暗室内光线，同时拍平墙和毛巾。对比噪声图时先保持画面静止。",
                 "墙上彩噪应减少，毛巾纤维仍要可见。另在实时画面里挥手检查拖影。"),
    "text": Scene("文字和轮廓", "sharp", "在实际使用地点拍包装盒、招牌或书脊。固定对焦后点击小字边缘。",
                  "在原大图中看笔画和边缘。字应容易辨认，黑白交界处应没有明显白边。"),
    "shade": Scene("室外阴影和高光", "gamma_curve", "在室外固定机位，让阳光下的浅色墙和阴影里的树皮同时入画。",
                   "放大比较亮墙纹理和树皮，回看室内或窗边场景的层次。"),
}
PLANS = {"室内": ("window", "day", "lamp", "dim", "text"),
         "室外": ("shade", "day", "text"), "室内和室外": tuple(SCENES)}
TRIALS = {
    "gamma_curve": ("降低曝光", "提高曝光", "压暗中间调", "提亮中间调"),
    "wb_mode": ("自动跟随光源", "固定光源试调"),
    "cnr": ("减弱色度降噪", "加强色度降噪"),
    "sharp": ("减弱锐化", "加强锐化"),
}


def gamma_trial(choice, state, work):
    def adjust(curve):
        if len(curve) < 2 or not all(type(n) is int and 0 <= n <= 4095 for n in curve) or sorted(curve) != curve:
            raise ValueError("当前 Gamma 曲线无法安全微调，请检查曲线节点。")
        lo, hi = curve[0], curve[-1]
        if hi == lo:
            return curve
        power = .94 if choice == 3 else 1.06
        return [lo + round((hi-lo)*((v-lo)/(hi-lo))**power) for v in curve]
    if state.get("gamma_enable") is False:
        raise ValueError("当前 Gamma 已关闭，可在参数页查看其使能条件。")
    if "gamma_curve" in state:
        return {"gamma_curve": adjust(state["gamma_curve"])}
    tables = [s for s in work.scene_tables if s["topic"] == "gamma_curve" and s.get("iso") is not None]
    if len(tables) > 1:
        iso = work.calibration.runtime.get("iso")
        if not iso:
            raise ValueError("请先刷新当前 ISO，再调节 Gamma。")
        axis = [s["iso"] for s in tables]
        lo = max((n for n in axis if n <= iso), default=min(axis))
        hi = min((n for n in axis if n >= iso), default=max(axis))
        tables = [s for s in tables if s["iso"] in (lo, hi)]
    result = {}
    for sheet in tables:
        keys = [f"{sheet['id']}/{row}/0" for row in range(len(sheet["rows"]))]
        if not keys or not all(k in state for k in keys):
            raise ValueError("当前 Gamma 表缺少完整读数。")
        result.update(zip(keys, adjust([state[k] for k in keys])))
    if not result:
        raise ValueError("此工作模式未提供可读的 Gamma 曲线。")
    return result


def trial_values(topic, choice, state, work, panel):
    if topic == "gamma_curve":
        if choice >= 2:
            return gamma_trial(choice, state, work)
        frames = EXPOSURE_FRAMES.get(work.work_mode)
        key = "ae_ev" if frames == 1 else "hdr_ev"
        if not frames or key not in state or state.get("ae_mode") != "RK_AIQ_OP_MODE_AUTO":
            raise ValueError("当前模式无法微调自动曝光补偿，可打开参数页检查曝光或 Gamma。")
        spec = PARAMETERS[key]
        return {key: max(spec.minimum, min(spec.maximum, state[key] + (5 if choice else -5)))}
    if topic == "wb_mode":
        if "wb_mode" not in state:
            raise ValueError("当前设备未提供白平衡模式回读。")
        if choice == 0:
            return {"wb_mode": "CALIB_WB_MODE_AUTO"}
        if not {"wb_manual", "wb_r", "wb_b"} <= state.keys():
            raise ValueError("当前设备未提供手动通道增益。")
        if state["wb_mode"] != WB_MANUAL or state["wb_manual"] != WB_GAIN:
            return {"wb_mode": WB_MANUAL, "wb_manual": WB_GAIN}
        view = panel.views[1]
        if not view.mark or not view.shot:
            raise ValueError("请先点击当前帧中的灰卡或白纸，再次点击固定光源试调。")
        rgb, bad = neutral_sample(view.shot.photo, view.center)
        if bad or min(rgb) < 12:
            raise ValueError("选区过亮、过暗或有明显颜色，请重新选取中性区域。")
        values = {}
        for channel, key in ((0, "wb_r"), (2, "wb_b")):
            spec = PARAMETERS[key]
            ratio = max(.95, min(1.05, rgb[1]/rgb[channel]))
            values[key] = round(max(spec.minimum, min(spec.maximum, state[key]*ratio)), 3)
        return values
    tables = [sheet for sheet in work.scene_tables if sheet["topic"] == topic and sheet["axis"] == "ISO"]
    iso = work.calibration.runtime.get("iso")
    if len(tables) != 1 or not isinstance(iso, (int, float)) or iso <= 0:
        raise ValueError("当前 ISO 或活动参数表无法唯一确定，请刷新读数或打开参数页核对。")
    if state.get(topic) is False:
        raise ValueError("当前模块已关闭，请在参数页确认其工作模式。")
    table = tables[0]
    axis = table["rows"]
    if not axis or not all(type(n) in (float, int) for n in axis):
        raise ValueError("未取得可用的 ISO 轴。")
    lo = max((n for n in axis if n <= iso), default=min(axis))
    hi = min((n for n in axis if n >= iso), default=max(axis))
    _, low, high, digits = table["columns"][0]
    step = min((high-low)*.02, .25) if high-low < 100 else (high-low)*.01
    values = {}
    for row in {axis.index(lo), axis.index(hi)}:
        key = f"{table['id']}/{row}/0"
        if key not in state:
            raise ValueError("当前 ISO 节点缺少设备回读。")
        value = max(low, min(high, state[key] + (step if choice else -step)))
        values[key] = round(value, digits) if digits else round(value)
    return values


class ScenePage(QWidget):
    def __init__(self):
        super().__init__()
        layout = QVBoxLayout(self)
        layout.addWidget(label("开始调一颗新摄像头", "section"))
        self.usage = QComboBox()
        self.usage.addItems(PLANS)
        self.usage.setCurrentText("室内和室外")
        self.unit = QLineEdit()
        self.unit.setPlaceholderText("样机或模组编号（用于后续抽验）")
        self.unit.setAccessibleName("样机或模组编号")
        self.usage.setAccessibleName("产品使用环境")
        header = QHBoxLayout()
        header.addWidget(label("使用环境"))
        header.addWidget(self.usage)
        header.addWidget(self.unit, 1)
        layout.addLayout(header)
        self.selector = QComboBox()
        self.selector.setAccessibleName("实拍场景和进度")
        layout.addWidget(self.selector)
        self.instructions = label("", wrap=True)
        layout.addWidget(self.instructions)
        self.hint = label("", "muted", wrap=True)
        layout.addWidget(self.hint)
        self.actions = {}
        for line in ((("begin","拍摄基准并开始"), ("adjust","打开对应参数"), ("review","跨场景复拍")),
                     (("keep","保留本步"), ("undo","撤销本步"), ("skip","稍后再拍"))):
            row = QHBoxLayout()
            for key, name in line:
                widget = QPushButton(name)
                row.addWidget(widget)
                self.actions[key] = widget
            row.addStretch()
            layout.addLayout(row)
        row = QHBoxLayout()
        self.trials = []
        for _ in range(4):
            widget = QPushButton()
            row.addWidget(widget)
            self.trials.append(widget)
        row.addStretch()
        layout.addLayout(row)
        layout.addWidget(label("颜色矩阵需色卡，镜头阴影需均匀光场。没有参考条件时，可沿用基础 IQ 中的对应标定。", "muted", wrap=True))
        self.verify = QPushButton("验收已导出的 IQ")
        layout.addWidget(self.verify)
        layout.addStretch()
        self.usage.currentTextChanged.connect(lambda: self.populate())
        self.selector.currentIndexChanged.connect(self.describe)
        self.reset()

    def reset(self):
        self.active = None
        self.records = {}
        self.folder = None
        self.ready_frame = False
        self.mutated = False
        self.unit.clear()
        self.populate()

    def populate(self):
        current = self.selector.currentData()
        self.selector.clear()
        for key in PLANS[self.usage.currentText()]:
            status = self.records.get(key, {}).get("status", "待拍")
            self.selector.addItem(f"{SCENES[key].name} · {status}", key)
        self.selector.setCurrentIndex(max(0, self.selector.findData(current)))
        self.describe()

    def describe(self):
        key = self.selector.currentData()
        if not key:
            return
        scene = SCENES[key]
        self.instructions.setText(scene.setup + " " + scene.judge)
        for i, widget in enumerate(self.trials):
            options = TRIALS[scene.topic]
            widget.setVisible(i < len(options))
            if i < len(options):
                widget.setText(options[i])
        self.actions["review"].setEnabled(bool(self.records.get(key, {}).get("after")) and not self.active
                                          and self.actions["begin"].isEnabled())

    def controls(self, idle, capture_ok):
        active = bool(self.active)
        self.usage.setEnabled(idle and not active and not self.records)
        self.selector.setEnabled(idle and not active)
        self.actions["begin"].setEnabled(idle and capture_ok and not active)
        self.actions["skip"].setEnabled(idle and not active)
        self.actions["undo"].setEnabled(idle and active)
        for key in ("keep", "adjust"):
            self.actions[key].setEnabled(idle and active and self.ready_frame)
        for trial in self.trials:
            trial.setEnabled(idle and active and self.ready_frame)
        self.verify.setEnabled(idle and not active and capture_ok)
        self.describe()

    def invalidate_reviews(self, except_key=None):
        for key, record in self.records.items():
            if key != except_key and record.get("after"):
                record["status"] = "待复看"
        self.populate()
