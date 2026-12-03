"""Read-only device context and editable live ISP controls."""

from PySide6.QtCore import QEvent, QSettings, QSignalBlocker, Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView, QButtonGroup, QCheckBox, QGridLayout, QHBoxLayout, QHeaderView, QPushButton,
    QScrollArea, QStackedWidget, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from board.rkaiq_controls import (
    AE_CONTROLS, AE_FLAGS, COLOR_SPACE, OPTICS, exposure_flag, COLORS, DETAIL_CONTROLS, EXPOSURE_FRAMES, EXPOSURE_IQ_CONTROLS, GAMMA, GRAY_CPSL,
    MANUAL_EXPOSURE, MODES, PARAMETERS, TONE_CONTROLS, WB_CCT, WB_GAIN, WB_MANUAL, WB_SCENE,
)

from .theme import update_style
from .calibration import CalibrationEditor
from .comparison import Comparison
from .guide import GuideWindow
from .guide_topics import TOPICS
from .scenes import ScenePage
from .widgets import Combo, GammaPlot, Slider, box, button, label


PAGES = ("基本参数", "Gamma 曲线", "曝光", "白平衡", "ISP 模块", "标定参数", "IQ 默认值")
METADATA = {"host": "设备地址", "video": "ISP 主链路", "media": "Media 节点",
            "sensor": "Sensor", "iq_file": "IQ 基线文件", "loaded_iq": "3A 启动加载", "iq_scene": "IQ 导出场景"}


def display_value(key, value):
    if value is None:
        return "—"
    if key == "gamma_curve":
        return f"{len(value)} 个采样点"
    if key == "gray" and value == GRAY_CPSL:
        return "跟随补光"
    if isinstance(value, bool):
        return "开启" if value else "关闭"
    if spec := PARAMETERS.get(key):
        if spec.choices:
            return dict(spec.choices).get(value, str(value))
    return f"{value:.6g}" if isinstance(value, (int, float)) else str(value)


class ParameterRow(QWidget):
    changed = Signal(str, object)
    example_requested = Signal(str)

    def __init__(self, key):
        super().__init__()
        self.key = key
        self.spec = spec = PARAMETERS[key]
        self.bounds = None
        self.rendered = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 2, 0, 2)
        layout.setSpacing(1)
        row = QHBoxLayout()
        layout.addLayout(row)
        row.setSpacing(6)
        caption = label(spec.label, wrap=True)
        caption.setMinimumWidth(133)
        row.addWidget(caption)
        self.example = button("看示例" if TOPICS[key].states else "参数说明", lambda: self.example_requested.emit(key), "example")
        self.example.setAccessibleName(f"看示例 · {spec.label}")
        self.example.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        row.addWidget(self.example)
        if spec.choices:
            control = Combo()
            control.setSizeAdjustPolicy(Combo.SizeAdjustPolicy.AdjustToContents)
            for value, text in spec.choices:
                control.addItem(text, value)
            control.activated.connect(lambda index: self.edit(control.itemData(index)))
        elif spec.step is not None:
            control = Slider(Qt.Orientation.Horizontal)
            control.setMinimumHeight(23)
            control.setRange(0, 1000 if spec.minimum is None else round((spec.maximum - spec.minimum) / spec.step))
            control.setPageStep(max(1, control.maximum() // 16))
            control.valueChanged.connect(self.slide)
        else:
            control = QPushButton()
            control.setObjectName("toggle")
            control.setCheckable(True)
            control.setMinimumWidth(64)
            control.toggled.connect(self.toggle)
        self.control = control
        control.setAccessibleName(spec.label)
        caption.setBuddy(control)
        if spec.choices or spec.step is None:
            row.addStretch()
        row.addWidget(control, 1 if spec.step is not None else 0)
        self.value = label("—", "value")
        self.value.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.value.setMinimumWidth(61)
        self.value.setVisible(spec.step is not None)
        row.addWidget(self.value)
        self.iq = label("—", "muted")
        self.iq.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.iq.setMinimumWidth(69)
        row.addWidget(self.iq)
        self.hint = label(TOPICS[key].hint, "muted", wrap=True)
        layout.addWidget(self.hint)
        control.setAccessibleDescription(TOPICS[key].hint + " 按 F1 看示例。")

    def slide(self, index):
        spec = self.spec
        if self.bounds is not None:
            low, high = self.bounds
            value = high if index == self.control.maximum() else low + (high - low) * index / self.control.maximum()
        elif spec.minimum is None:
            return
        else:
            raw = spec.minimum + index * spec.step
            value = int(raw) if isinstance(spec.step, int) else round(raw, 6)
        self.value.setText(display_value(self.key, value))
        self.edit(value)

    def toggle(self, checked):
        self.control.setText("开启" if checked else "关闭")
        self.edit(checked)

    def edit(self, value):
        self.rendered = None
        self.changed.emit(self.key, value)

    def show_default(self, value):
        self.iq.setText(display_value(self.key, value))
        self.iq.setToolTip("IQ 文件基线")

    def render(self, value, reason, pending, notice=""):
        if self.rendered == (value, reason, pending, notice):
            return
        self.rendered = value, reason, pending, notice
        control, spec = self.control, self.spec
        dynamic = spec.step is not None and spec.minimum is None
        control.setEnabled(not reason)
        if spec.choices:
            with QSignalBlocker(control):
                index = control.findData(value) if value is not None else -1
                if index < 0:
                    control.setPlaceholderText(display_value(self.key, value))
                    control.updateGeometry()
                control.setCurrentIndex(index)
        elif spec.step is not None:
            self.value.setText(display_value(self.key, value))
            if value is not None and (not dynamic or self.bounds is not None):
                with QSignalBlocker(control):
                    if dynamic:
                        low, high = self.bounds
                        position = round((value - low) * control.maximum() / (high - low)) if high > low else 0
                    else:
                        position = round((value - spec.minimum) / spec.step)
                    control.setValue(position)
        else:
            with QSignalBlocker(control):
                control.setChecked(bool(value))
            control.setText(display_value(self.key, value))
        bounds = f"设备范围 {self.bounds[0]:.6g}–{self.bounds[1]:.6g}" if self.bounds is not None else ""
        control.setToolTip(reason or notice or ("正在等待设备确认" if pending else bounds))
        self.value.setToolTip(control.toolTip())
        self.example.setToolTip(reason or "打开参数说明 · F1")
        self.hint.setText("  ".join(filter(None, (TOPICS[self.key].hint, reason, notice))))


class Workbench(QWidget):
    changed = Signal(str, object)
    batch_changed = Signal(dict)
    save_requested = Signal()
    refresh_requested = Signal()
    restore_requested = Signal()
    gamma_requested = Signal()
    scan_requested = Signal()
    disconnect_requested = Signal()
    quit_requested = Signal()

    def __init__(self):
        super().__init__()
        self.rows = {}
        self.defaults = {}
        self.settings = QSettings("IQBench", "Workbench")
        self.guide = None
        self.active_key = "brightness"
        self.clear_guide_context()
        outer = QVBoxLayout(self)
        outer.setContentsMargins(16, 12, 16, 12)
        outer.setSpacing(10)
        body = QHBoxLayout()
        body.setSpacing(12)
        outer.addLayout(body, 1)

        rail, nav = box(self, "rail", (11, 14, 11, 14), 6)
        rail.setFixedWidth(152)
        nav.addWidget(label("调参工作台", "inverse"))
        self.platform = label("RKISP", "inverseNote")
        nav.addWidget(self.platform)
        nav.addSpacing(8)
        self.pages = QStackedWidget()
        self.navigation = QButtonGroup(self)
        self.scene_page = ScenePage()
        self.scene_nav = button("场景调优", lambda: self.pages.setCurrentIndex(len(PAGES)), "nav")
        self.scene_nav.setCheckable(True)
        self.navigation.addButton(self.scene_nav, len(PAGES))
        nav.addWidget(self.scene_nav)
        for index, name in enumerate(PAGES):
            navigation = button(name, lambda index=index: self.pages.setCurrentIndex(index), "nav")
            navigation.setCheckable(True)
            self.navigation.addButton(navigation, index)
            nav.addWidget(navigation)
        nav.addStretch()
        nav.addWidget(button("重选节点 / IQ", self.scan_requested.emit, "nav"))
        nav.addWidget(button("切换设备", self.disconnect_requested.emit, "nav"))
        body.addWidget(rail)

        content = QVBoxLayout()
        content.setSpacing(9)
        body.addLayout(content, 1)
        context, context_body = box(self, "readonly", (13, 8, 13, 8), 5)
        heading = QHBoxLayout()
        heading.addWidget(label("设备与校准信息", "eyebrow"))
        heading.addWidget(label("只读", "badge"))
        heading.addStretch()
        self.show_hints = QCheckBox("行内提示")
        self.show_hints.setChecked(self.settings.value("guide/hints", True, type=bool))
        heading.addWidget(self.show_hints)
        context_body.addLayout(heading)
        fields = QGridLayout()
        fields.setHorizontalSpacing(12)
        fields.setVerticalSpacing(3)
        self.metadata = {}
        for index, (key, title) in enumerate(METADATA.items()):
            column = index % 3
            line = index // 3
            field = label("—", wrap=True)
            field.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            field.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            fields.addWidget(label(title, "muted"), line * 2, column)
            fields.addWidget(field, line * 2 + 1, column)
            fields.setColumnStretch(column, 1)
            self.metadata[key] = field
        context_body.addLayout(fields)
        content.addWidget(context)
        self.comparison = Comparison()
        self.comparison.hide()
        content.addWidget(self.comparison)
        content.addWidget(self.pages, 1)
        self.build_pages()
        scene_scroll = QScrollArea()
        scene_scroll.setWidgetResizable(True)
        scene_scroll.setWidget(self.scene_page)
        self.pages.addWidget(scene_scroll)
        self.set_hints(self.show_hints.isChecked())
        self.show_hints.toggled.connect(self.set_hints)

        footer, footer_body = box(self, "footer", (12, 8, 12, 8), 6)
        self.status = label("", "status", wrap=True)
        self.status.setAccessibleName("调参状态")
        footer_body.addWidget(self.status)
        actions = QHBoxLayout()
        self.refresh = button("刷新读数", self.refresh_requested.emit)
        self.restore = button("恢复原配置", self.restore_requested.emit)
        self.restore.setToolTip("一次恢复打开本次调参时的全部参数，包括曝光、白平衡和标定表。")
        self.compare = QPushButton("实拍对比")
        self.compare.setCheckable(True)
        self.compare.toggled.connect(context.setHidden)
        self.compare.toggled.connect(self.comparison.setVisible)
        self.comparison.jump_requested.connect(self.jump_to_control)
        self.save = button("导出 IQ 到本机", self.save_requested.emit, "primary")
        actions.addWidget(self.refresh)
        actions.addWidget(self.compare)
        actions.addWidget(self.restore)
        actions.addStretch()
        actions.addWidget(button("退出", self.quit_requested.emit))
        actions.addWidget(self.save)
        footer_body.addLayout(actions)
        outer.addWidget(footer)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        height = max(84, min(230, round((self.height() - 245) * .39)))
        for view in self.comparison.views:
            view.setFixedHeight(height)

    def build_pages(self):
        layouts = []
        for name in PAGES:
            page = QWidget()
            page.setObjectName("surface")
            layout = QVBoxLayout(page)
            layout.setContentsMargins(1, 0, 6, 6)
            layout.setSpacing(8)
            layout.addWidget(label(name, "section"))
            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            scroll.setWidget(page)
            self.pages.addWidget(scroll)
            layouts.append(layout)
        basic, gamma, exposure, balance, modules, calibration, defaults = layouts
        self.group(basic, "图像模式", MODES)
        self.group(basic, "色彩参数", COLORS, "点「实拍对比」保存基准，再小幅调整一项。右列显示 IQ 默认值。")

        gamma_card, gamma_body = box(self)
        gamma_tools = QHBoxLayout()
        gamma_tools.addWidget(label("整体 Gamma · 49 点", "eyebrow"))
        self.gamma_example = button("看示例", lambda: self.open_guide("gamma_curve"), "example")
        self.gamma_example.setAccessibleName("看示例 · 整体 Gamma 曲线")
        self.gamma_example.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        gamma_tools.addWidget(self.gamma_example)
        gamma_tools.addStretch()
        self.gamma_reset = button("恢复 IQ 曲线", self.gamma_requested.emit)
        gamma_tools.addWidget(self.gamma_reset)
        gamma_body.addLayout(gamma_tools)
        gamma_body.addWidget(label("拖动蓝色控制点调整输出。蓝色实线为当前曲线，灰色虚线为 IQ 参考。", "muted", wrap=True))
        self.gamma_hint = label(TOPICS["gamma_curve"].hint, "muted", wrap=True)
        gamma_body.addWidget(self.gamma_hint)
        self.gamma_plot = GammaPlot()
        self.gamma_plot.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.watch_topic(self.gamma_plot, "gamma_curve")
        self.watch_topic(self.gamma_example, "gamma_curve")
        self.gamma_plot.changed.connect(lambda curve: self.changed.emit("gamma_curve", curve))
        gamma_body.addWidget(self.gamma_plot)
        gamma.addWidget(gamma_card)
        self.group(gamma, "曲线设置", GAMMA)
        self.group(exposure, "工作模式", ("ae_mode",))
        self.exposure_note = label("", "muted", wrap=True)
        exposure.addWidget(self.exposure_note)
        self.group(exposure, "手动曝光", tuple(key for key in AE_CONTROLS if key != "ae_mode"))
        self.group(exposure, "自动曝光", EXPOSURE_IQ_CONTROLS)
        self.group(balance, "工作模式", ("wb_mode", "wb_manual"))
        self.group(balance, "色温与光源", ("wb_temperature", "wb_scene"))
        self.group(balance, "通道增益", ("wb_r", "wb_gr", "wb_gb", "wb_b"))
        self.group(modules, "降噪与细节", DETAIL_CONTROLS)
        self.group(modules, "动态范围与校正", TONE_CONTROLS)
        self.tone_readings = label("", "muted", wrap=True)
        modules.addWidget(self.tone_readings)
        self.group(modules, "镜头与对焦", OPTICS)
        self.group(modules, "输出色彩空间", COLOR_SPACE)
        self.calibration = CalibrationEditor()
        self.calibration.changed.connect(self.changed)
        self.calibration.batch_changed.connect(self.batch_changed)
        self.calibration.example_requested.connect(self.open_guide)
        self.calibration.topic_changed.connect(self.calibration_topic)
        self.calibration_controls = (self.calibration.grid, self.calibration.value, self.calibration.example,
                                     self.calibration.slider, self.calibration.curve, self.calibration.channel,
                                     self.calibration.slice, self.calibration.lut.plot, self.calibration.lut.index,
                                     self.calibration.lut.reference, self.calibration.lut.fit_button,
                                     *self.calibration.lut.buttons.buttons())
        for widget in self.calibration_controls:
            self.watch_topic(widget, "blc")
        self.calibration_links = {}
        for key in (*DETAIL_CONTROLS, *TONE_CONTROLS, "csm"):
            row = self.rows[key]
            link = button("标定表", lambda key=key: self.show_calibration(key), "example")
            link.setVisible(False)
            row.layout().itemAt(0).layout().insertWidget(2, link)
            self.calibration_links[key] = link
        calibration.addWidget(self.calibration, 1)
        defaults.addWidget(label("所选场景的 IQ 基线。导出时，已确认的改动写入本机 JSON。", "muted", wrap=True))
        self.table = QTableWidget(0, 2)
        self.table.setHorizontalHeaderLabels(("参数", "IQ 文件默认值"))
        self.table.verticalHeader().hide()
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.setMinimumHeight(235)
        defaults.addWidget(self.table, 1)
        for page in layouts[:-2]:
            page.addStretch()

    def calibration_topic(self, key):
        for widget in self.calibration_controls:
            widget.setProperty("guideKey", key)
        if self.pages.currentIndex() == PAGES.index("标定参数"):
            self.active_key = key
            if self.guide:
                self.guide.follow(key)

    def show_calibration(self, key):
        selector = self.calibration.selector
        for i in range(selector.count()):
            if selector.itemData(i)["topic"] == key:
                self.navigation.button(PAGES.index("标定参数")).click()
                selector.setCurrentIndex(i)
                self.calibration.grid.setFocus()
                return

    def jump_to_control(self, topic):
        if topic == "wb_mode":
            self.navigation.button(PAGES.index("白平衡")).click()
        elif topic in self.table_topics:
            self.show_calibration(topic)
        else:
            page = "Gamma 曲线" if topic == "gamma_curve" else "ISP 模块"
            self.navigation.button(PAGES.index(page)).click()

    def group(self, parent, title, keys, note=""):
        card, layout = box(self, margins=(12, 10, 12, 10), spacing=4)
        heading = QHBoxLayout()
        heading.addWidget(label(title, "eyebrow"))
        heading.addStretch()
        iq = label("IQ 默认", "muted")
        iq.setMinimumWidth(69)
        iq.setAlignment(Qt.AlignmentFlag.AlignCenter)
        heading.addWidget(iq)
        layout.addLayout(heading)
        if note:
            layout.addWidget(label(note, "muted", wrap=True))
        for key in keys:
            row = self.rows[key] = ParameterRow(key)
            row.changed.connect(self.changed)
            row.example_requested.connect(self.open_guide)
            self.watch_topic(row.control, key)
            self.watch_topic(row.example, key)
            layout.addWidget(row)
        parent.addWidget(card)

    def watch_topic(self, widget, key):
        widget.setProperty("guideKey", key)
        widget.installEventFilter(self)

    def eventFilter(self, widget, event):
        if event.type() in (QEvent.Type.FocusIn, QEvent.Type.MouseButtonPress):
            self.active_key = widget.property("guideKey")
            if self.guide:
                self.guide.follow(self.active_key)
        elif event.type() == QEvent.Type.KeyPress and event.key() == Qt.Key.Key_F1:
            self.open_guide(widget.property("guideKey"))
            return True
        return super().eventFilter(widget, event)

    def open_guide(self, key=None):
        if self.guide is None:
            self.guide = GuideWindow(self, self.settings)
        self.guide.open_topic(key or self.active_key)

    def set_hints(self, visible):
        for row in self.rows.values():
            row.hint.setVisible(visible)
        self.gamma_hint.setVisible(visible)
        self.calibration.note.setVisible(visible)
        self.settings.setValue("guide/hints", visible)

    def clear_guide_context(self):
        self.defaults = {}
        self.readings = {}
        self.targets = {}
        self.reasons = {}
        self.work_mode = None
        self.session_info = ""
        self.guide_warning = ""
        if self.guide:
            self.guide.refresh_context()

    def guide_context(self, key):
        if not self.session_info:
            return "设备会话未打开 · 可离线浏览全部示例"
        parts = [self.session_info]
        if (self.pages.currentIndex() == PAGES.index("标定参数") and self.calibration.sheet
                and self.calibration.sheet["topic"] == key):
            parts.extend((self.calibration.sheet["name"], self.calibration.detail.text()))
        if key.startswith(("ae_", "hdr")):
            frames = EXPOSURE_FRAMES.get(self.work_mode, 0)
            parts.append({0: "帧模式未确认", 1: "线性", 2: "HDR2", 3: "HDR3"}[frames])
            parts.append("曝光：" + display_value("ae_mode", self.readings.get("ae_mode")))
        elif key.startswith("wb_"):
            parts.append("白平衡：" + display_value("wb_mode", self.readings.get("wb_mode")))
            if self.readings.get("wb_mode") == WB_MANUAL:
                parts.append(display_value("wb_manual", self.readings.get("wb_manual")))
        parts.append("已回读：" + display_value(key, self.readings.get(key)))
        if key in self.targets:
            parts.append("待确认目标：" + display_value(key, self.targets[key]))
        parts.append("IQ 基线：" + display_value(key, self.defaults.get(key)))
        if reason := self.reasons.get(key):
            parts.append(reason)
        if self.guide_warning:
            parts.append(self.guide_warning)
        return "  ·  ".join(parts)

    def update_targets(self, targets):
        self.targets = targets
        self.calibration.targets = targets
        self.calibration.selected_cell()
        if self.guide and self.guide.isVisible():
            self.guide.refresh_context()

    def open(self, host, reply):
        self.session_info = " / ".join(filter(None, (reply.get("video"), reply.get("iq_scene")))) or host
        self.modern = reply.get("scene_key") == "scene_isp39"
        platform = {"scene_isp30": "ISP30", "scene_isp39": "ISP39"}.get(reply.get("scene_key"))
        self.platform.setText(f"RKISP / {platform}" if platform else "RKISP")
        for row in self.rows.values():
            row.show()
            row.parentWidget().show()
        self.defaults = reply["defaults"]
        sheets = reply.get("calibration", [])
        self.scene_tables = sheets
        self.scene_page.reset()
        self.calibration.set_catalog(sheets, self.defaults, reply.get("lut_issues", ()))
        available = {sheet["topic"] for sheet in sheets}
        self.table_topics = available
        self.compare.setChecked(False)
        self.comparison.reset(reply.get("offline") or reply.get("preview_issue",""))
        jump = self.comparison.jump
        jump.clear()
        jump.addItem("跳到调节项")
        for topic, name in (("wb_mode","白平衡"),("cnr","色度降噪"),("ynr","亮度降噪"),
                            ("bayer3d","时域降噪"),("sharp","锐化"),("gamma_curve","Gamma")):
            if topic in available or topic in reply["state"]:
                jump.addItem(name, topic)
        for key, link in self.calibration_links.items():
            link.setVisible(key in available)
        self.calibration.optics = reply.get("optics", {})
        self.set_runtime(reply.get("runtime", {}))
        focus = self.rows["af_position"]
        low, high = self.calibration.optics.get("focus_range", (0, 64))
        with QSignalBlocker(focus.control):
            focus.control.setRange(low, high)
        focus.rendered = None
        self.set_exposure(reply.get("ranges", {}), reply.get("work_mode"), reply.get("actual_exposure", {}))
        for key, widget in self.metadata.items():
            widget.setText(host if key == "host" else reply.get(key) or "未确认")
            widget.setToolTip(widget.text())
        for key, row in self.rows.items():
            row.show_default(self.defaults.get(key))
        entries = [(key, value) for key, value in self.defaults.items() if key in PARAMETERS or key == "gamma_curve"]
        self.table.setRowCount(len(entries))
        for index, (key, value) in enumerate(entries):
            name = PARAMETERS[key].label if key in PARAMETERS else "Gamma 曲线"
            self.table.setItem(index, 0, QTableWidgetItem(name))
            self.table.setItem(index, 1, QTableWidgetItem(display_value(key, value)))
        if self.modern:
            state = reply["state"]
            supported = (bool(state.keys() & (MODES.keys() | COLORS.keys())), "gamma_curve" in state,
                         bool(state.keys() & AE_CONTROLS.keys()), "wb_mode" in state,
                         bool(state.keys() & (DETAIL_CONTROLS.keys() | TONE_CONTROLS.keys() | OPTICS.keys() | COLOR_SPACE.keys())),
                         bool(sheets), True)
            for i, usable in enumerate(supported):
                self.navigation.button(i).setVisible(usable)
            self.pages.setCurrentIndex(next(i for i, usable in enumerate(supported) if usable))
        else:
            for i in range(len(PAGES)):
                self.navigation.button(i).show()
            self.rows["lut_mode"].setVisible("lut_mode" in self.defaults)
            self.pages.setCurrentIndex(PAGES.index("IQ 默认值") if "offline" in reply else 0)
        self.scene_nav.setVisible(bool(reply["state"]))
        if reply["state"]:
            self.pages.setCurrentIndex(len(PAGES))
        self.navigation.button(self.pages.currentIndex()).setChecked(True)

    def set_runtime(self, runtime):
        self.calibration.runtime = runtime
        if getattr(self, "modern", False):
            self.tone_readings.setText("降噪、锐化及 Gamma 请到「标定参数」选择对应的表。")
        else:
            self.tone_readings.setText(f"运行时力度（只读） · 去雾 {runtime.get('dehaze_strength', '未知')} / "
                                       f"增强 {runtime.get('enhance_strength', '未知')}；IQ 曲线可在标定表中调整。")
        limit = runtime.get("ldch_max")
        row = self.rows["ldch_level"]
        with QSignalBlocker(row.control):
            row.control.setMaximum(limit if type(limit) is int and 0 <= limit <= 255 else 255)
        row.rendered = None

    def set_exposure(self, ranges, mode, actual=None):
        self.work_mode = mode
        frames = EXPOSURE_FRAMES.get(mode, 0)
        name = "线性" if frames == 1 else f"HDR{frames}" if frames else "未确认"
        readings = [f"{PARAMETERS[key].label} {value:.6g}" if key in PARAMETERS else
                    f"{'ISO' if key == 'iso' else '平均亮度'} {value:.5g}"
                    for key, value in (actual or {}).items()]
        self.exposure_note.setText(f"设备工作模式 · {name}。实际曝光（回读时） · {' / '.join(readings) or '未知'}。"
                                   + ("滑块使用设备回报的范围。" if ranges else "设备未提供可用的手动曝光范围。"))
        for key in AE_CONTROLS.keys() - {"ae_mode"}:
            row = self.rows[key]
            if key in AE_FLAGS:
                row.setVisible(frames > 0 and (frames > 1) == key.startswith("hdr"))
                continue
            row.bounds = ranges.get(key)
            row.rendered = None
            row.setVisible(key in ranges or (not key.startswith("hdr") and frames < 2))

    def set_status(self, text, tone=""):
        self.status.setText(text)
        update_style(self.status, "tone", tone)
        self.guide_warning = text if tone == "error" else ""
        if self.guide and self.guide.isVisible():
            self.guide.refresh_context()

    def render(self, state, targets, editable):
        manual_ae = state.get("ae_mode") == MANUAL_EXPOSURE
        wb_mode = state.get("wb_manual") if state.get("wb_mode") == WB_MANUAL else None
        conditions = {}
        if not manual_ae:
            conditions.update(dict.fromkeys(AE_CONTROLS.keys() - {"ae_mode"}, "需切换至手动曝光。"))
        frames = EXPOSURE_FRAMES.get(self.work_mode, 0)
        for key in ("ae_ev", "hdr_ev"):
            self.rows[key].setVisible(not frames or (key == "ae_ev") == (frames == 1))
            if not frames or (key == "ae_ev") != (frames == 1):
                conditions[key] = "当前帧模式不使用此曝光分支。"
        if manual_ae:
            for key in AE_CONTROLS.keys() - AE_FLAGS.keys() - {"ae_mode"}:
                flag = exposure_flag(key)
                if flag not in state:
                    conditions[key] = "当前设备未提供固定分量使能读数。"
                elif not state[flag]:
                    conditions[key] = "需先启用" + AE_FLAGS[flag].label + "。"
            conditions.update(dict.fromkeys(EXPOSURE_IQ_CONTROLS, "需切换至自动曝光。"))
        elif not state.get("ae_flicker"):
            conditions["ae_flicker_hz"] = "需先开启防频闪。"
        for key, mode in (("wb_temperature", WB_CCT), ("wb_scene", WB_SCENE),
                          *((key, WB_GAIN) for key in ("wb_r", "wb_gr", "wb_gb", "wb_b"))):
            if wb_mode != mode:
                conditions[key] = "需选择手动白平衡和「" + display_value("wb_manual", mode) + "」。"
        if wb_mode is None:
            conditions["wb_manual"] = "需启用手动白平衡并取得手动方式读数。"
        notices = {}

        def preset(keys, parent, label):
            if state.get(parent) is False:
                notices.update(dict.fromkeys(keys, f"仅预置；开启{label}后生效。"))

        preset(COLORS, "enable", "色彩处理")
        preset(("gamma_curve", "gamma_offset"), "gamma_enable", "Gamma")
        preset(("dehaze_filter", "enhance"), "dehaze", "去雾／增强模块")
        preset(("dpcc_single", "dpcc_double", "dpcc_triple"), "dpcc_fast", "快速模式")
        preset(("dpcc_fast", "dpcc_single", "dpcc_double", "dpcc_triple"), "dpcc", "坏点校正")
        preset(("ldch_level",), "ldch", "水平畸变校正")
        if state.get("csm_full") is True:
            conditions["csm_full"] = "ISP30 要求全范围转换；有限范围输出由 CGC 设置。"
        if state.get("csm") != MANUAL_EXPOSURE:
            notices.update(dict.fromkeys(("csm_c", "csm_y"), "仅预置；CSM 手动模式使用此偏移。"))
        if state.get("cgc") != MANUAL_EXPOSURE:
            notices.update(dict.fromkeys(("cgc_limit", "cgc_ratio"), "仅预置；CGC 手动模式使用此参数。"))
        else:
            preset(("cgc_ratio",), "cgc_limit", "有限范围输出")
        for key in OPTICS:
            if key == "af_position" and state.get("af_mode") != "CalibDbV2_AFMODE_FIXED":
                conditions[key] = "需选择固定焦点模式。"
            elif key.startswith("af_") and key not in ("af_mode", "af_position"):
                mode = state.get("af_mode")
                if not mode or mode.endswith(("_FIXED", "_INFINITY", "_MACRO", "_EDOF")):
                    notices[key] = "仅预置；自动搜索时使用对焦窗口。"
                elif ("video_" in key) != mode.endswith("_CONT_VIDEO"):
                    notices[key] = "当前 AF 模式使用另一组窗口。"
        for key in ("ae_ev", "hdr_ev"):
            notices[key] = "曝光补偿调整自动曝光的目标亮度。请小幅调节，并核对实际曝光及画面高光。"
        self.readings = state
        self.calibration.render(state, targets, editable)
        for key in (*self.rows, "gamma_curve"):
            reason = conditions.get(key, "")
            if key not in state:
                reason = "当前节点未提供此项读数。"
            elif not editable:
                reason = "当前会话暂不可编辑。"
            elif not reason and key in AE_CONTROLS and key not in AE_FLAGS and key != "ae_mode":
                bounds = self.rows[key].bounds
                if not bounds or bounds[0] >= bounds[1]:
                    reason = "设备未提供可调范围。"
            self.reasons[key] = reason
        for key, row in self.rows.items():
            row.render(targets.get(key, state.get(key)), self.reasons[key], key in targets, notices.get(key, ""))
        if getattr(self, "modern", False):
            cards = {}
            for key, row in self.rows.items():
                row.setVisible(key in state)
                card = row.parentWidget()
                cards[card] = cards.get(card, False) or key in state
            for card, visible in cards.items():
                card.setVisible(visible)
        self.gamma_hint.setText(TOPICS["gamma_curve"].hint + "  " + (self.reasons["gamma_curve"] or notices.get("gamma_curve", "")))
        self.update_targets(targets)
        self.gamma_plot.render_curves(targets.get("gamma_curve", state.get("gamma_curve")),
                                      self.defaults.get("gamma_curve"), editable and "gamma_curve" in state)
        self.gamma_reset.setEnabled(editable and "gamma_curve" in self.defaults and "gamma_curve" in state)
        for widget in (self.refresh, self.restore, self.save):
            widget.setEnabled(editable)
