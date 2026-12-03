"""Calibration table, slider and curve editors sharing one device selection."""

from PySide6.QtCore import QLocale, QSignalBlocker, Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QDoubleSpinBox, QHBoxLayout, QHeaderView, QTabWidget,
    QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from board.rkaiq_controls import MANUAL_EXPOSURE, PARAMETERS

from .calibration_curve import CalibrationCurve, drag_value
from .lut_curve import LutEditor
from .widgets import Combo, Slider, button, label


def display(value):
    return "—" if value is None else format(value, ".10g")


class CalibrationEditor(QWidget):
    changed = Signal(str, object)
    batch_changed = Signal(dict)
    example_requested = Signal(str)
    topic_changed = Signal(str)

    def __init__(self):
        super().__init__()
        self.sheet = None
        self.runtime = {}
        self.optics = {}
        self.defaults = {}
        self.state = {}
        self.targets = {}
        self.editable = False
        self.session_editable = False
        self.last_display = None
        self.slider_origin = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        top = QHBoxLayout()
        self.selector = Combo()
        self.selector.setAccessibleName("选择标定表或配置")
        top.addWidget(self.selector, 1)
        self.lut_mode = Combo()
        self.lut_mode.setAccessibleName("3D LUT 模式")
        for value, text in PARAMETERS["lut_mode"].choices:
            self.lut_mode.addItem(text, value)
        self.lut_mode.activated.connect(lambda _: self.changed.emit("lut_mode", self.lut_mode.currentData()))
        top.addWidget(self.lut_mode)
        self.example = button("看同组示例", self.open_example, "example")
        top.addWidget(self.example)
        layout.addLayout(top)
        self.note = label("", "muted", wrap=True)
        layout.addWidget(self.note)
        self.grid = QTableWidget()
        self.grid.setAccessibleName("标定表设备回读")
        self.grid.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.grid.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.grid.setAlternatingRowColors(True)
        self.grid.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.grid.setMinimumHeight(158)
        self.views = QTabWidget()
        self.views.addTab(self.grid, "表格")
        curve_page = QWidget()
        curve_layout = QVBoxLayout(curve_page)
        curve_layout.setContentsMargins(6, 4, 6, 4)
        selectors = QHBoxLayout()
        self.channel = Combo()
        self.channel.setAccessibleName("曲线参数列")
        self.channel.setMinimumWidth(132)
        self.slice = Combo()
        self.slice.setAccessibleName("曲线数据分组")
        self.slice.setMinimumWidth(138)
        selectors.addWidget(self.channel)
        selectors.addWidget(self.slice)
        selectors.addStretch()
        self.full_scale = QCheckBox("纵轴全量程")
        selectors.addWidget(self.full_scale)
        curve_layout.addLayout(selectors)
        self.curve = CalibrationCurve()
        curve_layout.addWidget(self.curve, 1)
        self.lut = LutEditor()
        curve_layout.addWidget(self.lut, 1)
        self.curve_hint = label("", "muted", wrap=True)
        curve_layout.addWidget(self.curve_hint)
        self.views.addTab(curve_page, "曲线")
        self.detail = label("", wrap=True)
        layout.addWidget(self.detail)
        edit = QHBoxLayout()
        edit.addWidget(label("目标值"))
        self.value = QDoubleSpinBox()
        self.value.setLocale(QLocale.c())
        self.value.setAccessibleName("所选标定单元格目标值")
        self.value.setKeyboardTracking(False)
        self.value.lineEdit().returnPressed.connect(self.commit)
        edit.addWidget(self.value)
        self.slider = Slider(Qt.Orientation.Horizontal)
        self.slider.setAccessibleName("所选标定值，拖动后松开应用")
        self.slider.setToolTip("拖动预览，松开后应用当前值")
        edit.addWidget(self.slider, 1)
        self.apply = button("应用此值", self.commit, "primary")
        edit.addWidget(self.apply)
        layout.addLayout(edit)
        layout.addWidget(self.views, 1)
        self.selector.currentIndexChanged.connect(self.select)
        self.grid.currentCellChanged.connect(self.selected_cell)
        self.grid.cellDoubleClicked.connect(lambda *_: self.value.setFocus())
        self.channel.currentIndexChanged.connect(self.choose_curve)
        self.slice.currentIndexChanged.connect(self.choose_curve)
        self.views.currentChanged.connect(self.view_changed)
        self.full_scale.toggled.connect(self.refresh_curve)
        self.curve.selected.connect(self.select_point)
        self.curve.preview.connect(self.preview_curve)
        self.curve.committed.connect(self.commit_curve)
        self.lut.selected.connect(self.select_lut_point)
        self.lut.plot.committed.connect(self.commit_lut)
        self.slider.sliderPressed.connect(self.start_slide)
        self.slider.valueChanged.connect(self.slide)
        self.slider.sliderReleased.connect(self.finish_slide)
        self.value.valueChanged.connect(self.sync_slider)
        self.set_catalog([], {})

    def set_catalog(self, tables, defaults, lut_issues=()):
        self.defaults = defaults
        self.lut_issues = lut_issues
        self.state, self.targets = {}, {}
        self.editable = False
        self.session_editable = False
        with QSignalBlocker(self.selector):
            self.selector.clear()
            for table in tables:
                self.selector.addItem(table["name"], table)
        self.select(self.selector.currentIndex())

    def select(self, index):
        self.sheet = self.selector.itemData(index) if index >= 0 else None
        self.last_display = None
        self.slider_origin = None
        self.curve.cancel()
        self.lut.plot.cancel()
        self.lut.plot.fit()
        self.curves = self.sheet.get("curve") if self.sheet else None
        self.is_lut = bool(self.curves and self.sheet["topic"] == "lut3d")
        with QSignalBlocker(self.channel), QSignalBlocker(self.slice), QSignalBlocker(self.views):
            self.channel.clear()
            self.slice.clear()
            if self.is_lut:
                self.views.setCurrentIndex(1)
            elif self.curves:
                self.channel.addItems([c[0] for c in self.sheet["columns"]])
                self.slice.addItems([g["label"] for g in self.curves["groups"]])
            else:
                self.views.setCurrentIndex(0)
            self.slice.setVisible(self.slice.count() > 1)
            self.channel.setVisible(not self.is_lut)
            self.full_scale.setVisible(not self.is_lut)
            self.curve.setVisible(not self.is_lut)
            self.lut.setVisible(self.is_lut)
            self.views.setTabEnabled(1, bool(self.curves))
            self.views.setTabToolTip(1, "" if self.curves else "此表按独立通道编辑，可使用滑块或数值框")
        self.example.setEnabled(bool(self.sheet))
        with QSignalBlocker(self.grid):
            self.grid.clear()
            self.grid.setRowCount(len(self.sheet["rows"]) if self.sheet else 0)
            self.grid.setColumnCount(len(self.sheet["columns"]) if self.sheet else 0)
            if self.sheet:
                self.grid.setHorizontalHeaderLabels([c[0] for c in self.sheet["columns"]])
                self.grid.setVerticalHeaderLabels([str(v) for v in self.sheet["rows"]])
                for row in range(self.grid.rowCount()):
                    for col in range(self.grid.columnCount()):
                        self.grid.setItem(row, col, QTableWidgetItem())
                self.grid.setCurrentCell(0, 0)
                self.grid.scrollToTop()
        note = self.sheet["note"] + "  行索引：" + self.sheet["axis"] if self.sheet else "所选 IQ 场景没有支持的标定表。"
        self.note.setText(" ".join([note, *self.lut_issues]))
        self.render(self.state, self.targets, self.session_editable)
        if self.sheet:
            self.topic_changed.emit(self.sheet["topic"])

    def open_example(self):
        if self.sheet:
            self.example_requested.emit(self.sheet["topic"])

    def key(self, row, col):
        return f"{self.sheet['id']}/{row}/{col}"

    def render(self, state, targets, editable):
        self.session_editable = editable
        self.state, self.targets, self.editable = state, targets, editable
        self.lut_mode.setVisible(self.is_lut and "lut_mode" in state)
        self.lut_mode.setEnabled(editable and "lut_mode" in state)
        self.lut_mode.setCurrentIndex(self.lut_mode.findData(targets.get("lut_mode", state.get("lut_mode"))))
        if self.is_lut and "lut_mode" in state:
            manual = self.sheet["name"].endswith("· 手动")
            self.editable = editable and (state["lut_mode"] == MANUAL_EXPOSURE) == manual
        if self.sheet and self.grid.isVisible():
            for row in range(self.grid.rowCount()):
                for col in range(self.grid.columnCount()):
                    key = self.key(row, col)
                    item = self.grid.item(row, col)
                    value = display(state.get(key))
                    if item.text() != value:
                        item.setText(value)
        self.selected_cell()

    def showEvent(self, event):
        super().showEvent(event)
        self.render(self.state, self.targets, self.session_editable)

    def selected_cell(self, *_):
        row, col = self.grid.currentRow(), self.grid.currentColumn()
        valid = self.sheet and row >= 0 and col >= 0
        key = self.key(row, col) if valid else None
        enabled = bool(self.editable and key in self.state)
        self.apply.setEnabled(enabled)
        self.value.setEnabled(enabled)
        self.slider.setEnabled(enabled)
        if not valid:
            self.detail.clear()
            return
        name, low, high, digits = self.sheet["columns"][col]
        live = self.state.get(key)
        target = self.targets.get(key, live)
        old = self.last_display
        if old != (key, target) or not enabled:
            self.slider_origin = None
            with QSignalBlocker(self.value):
                self.value.setDecimals(digits)
                self.value.setRange(low, high)
                step = .0625 if self.sheet["topic"] in ("blc", "blc1") else .01
                self.value.setSingleStep(step if digits else 1)
                self.value.setValue(target if target is not None else self.defaults.get(key, low))
            with QSignalBlocker(self.slider):
                self.slider.setRange(0, round(high-low) if digits == 0 else 10000)
            self.sync_slider(self.value.value())
            self.last_display = (key, target)
        status = (f"待回读 {display(self.targets[key])}" if key in self.targets else
                  "当前节点未提供匹配的表或有效读数" if live is None else "")
        status += "  " + self.participation(row, col)
        self.detail.setText(f"{self.sheet['axis']} {self.sheet['rows'][row]} · {name}     "
                            f"设备 {display(live)}     IQ 基线 {display(self.defaults.get(key))}     "
                            f"范围 {display(low)}–{display(high)}  {status}")
        self.refresh_curve()

    def participation(self, row, col):
        sheet, ctx = self.sheet, self.runtime
        topic = sheet["topic"]
        dependencies = [topic]
        if topic == "dpcc":
            dependencies += ["dpcc_fast", ("dpcc_single", "dpcc_double", "dpcc_triple")[col]]
        if topic in ("dehaze_filter", "enhance"):
            dependencies.append("dehaze")
        disabled = [PARAMETERS[k].label for k in dependencies if self.state.get(k) is False and k in PARAMETERS]
        if disabled:
            return "仅预置 · 已关闭：" + "、".join(disabled)
        if topic == "csm":
            mode = ctx.get("csm_mode")
            if mode == MANUAL_EXPOSURE:
                return "运行时 CSM 为手动模式 · 请对照输出色卡核对矩阵"
            if mode == "RK_AIQ_OP_MODE_AUTO":
                return "仅预置 · 运行时 CSM 为自动模式"
            return f"IQ 模式 {self.state.get('csm', '未知')} · 运行时 CSM 模式未确认"
        if topic == "ccm":
            names = [str(ctx[k]) for k in ("ccm1", "ccm2") if ctx.get(k)]
            return f"回读模式 {ctx.get('ccm_mode', '未知')} · 当前矩阵 {' / '.join(dict.fromkeys(names)) or '未知'}"
        if topic == "lut3d":
            if "lut_enabled" in ctx:
                if self.state.get("lut3d", ctx["lut_enabled"]) == 0 or ctx.get("lut_bypass") == 1:
                    return "仅预置 · 板端 3D LUT 已关闭或处于旁路"
                live_mode = self.state.get("lut_mode", ctx.get("lut_mode"))
                if (live_mode == MANUAL_EXPOSURE) != sheet["name"].endswith("· 手动"):
                    return "切换上方 3D LUT 模式后可编辑此表"
                if live_mode == MANUAL_EXPOSURE:
                    return "手动表已选中 · 用色卡核对修改区域"
                mode = {"RK_AIQ_OP_MODE_AUTO": "自动"}.get(live_mode, "未确认")
                return f"板端{mode}模式 · 活动光源 {ctx.get('lut_light') or '未确认'} · 混合系数 {display(ctx.get('lut_alpha'))}"
            return f"回读模式 {ctx.get('lut_mode', '未知')} · 当前光源表及混合强度未确认"
        if topic == "lsc":
            profile = sheet.get("profile", {})
            return (f"镜头 {self.optics.get('lens', '未知')} · 传感器 {self.optics.get('resolution', '未知')} · "
                    f"编辑 {profile.get('resolution', '未知')} / {profile.get('illumination', '未知')} · 活动光源表未确认")
        if topic == "drc":
            values = (("增益", "drc_gain"), ("高光", "highlight"), ("局部权重", "local_weight"))
            readings = " / ".join(f"{label} {ctx.get(key, '未知')}" for label, key in values)
            return f"运行值 {readings} · 本组 IQ／API 控制来源未确认"
        if topic in ("dehaze_filter", "enhance"):
            return f"运行时去雾力度 {ctx.get('dehaze_strength', '未知')} · 增强力度 {ctx.get('enhance_strength', '未知')}；此处编辑 IQ 标定"
        if sheet["axis"].startswith("ISO"):
            iso = ctx.get("iso")
            if not isinstance(iso, (int, float)) or iso <= 0:
                return "当前 ISO 与活动配置未知"
            if sheet["axis"] == "ISO":
                axis, selected = sheet["rows"], sheet["rows"][row]
            else:
                groups = sheet["curve"]["groups"]
                axis = [float(g["label"].split()[-1]) for g in groups]
                selected = axis[row // 16]
            lo = max((x for x in axis if x <= iso), default=min(axis))
            hi = min((x for x in axis if x >= iso), default=max(axis))
            relation = "所选节点在当前区间" if selected in (lo, hi) else "所选节点供其他 ISO 使用"
            return f"回读 ISO {iso:g} · 本表对应节点 {lo:g} / {hi:g} · {relation}；当前配置是否选中未确认"
        return "当前活动配置未确认"

    def sync_slider(self, value):
        low, high = self.value.minimum(), self.value.maximum()
        if high > low:
            with QSignalBlocker(self.slider):
                self.slider.setValue(round((value-low)/(high-low)*self.slider.maximum()))

    def start_slide(self):
        self.slider_origin = (self.last_display, self.slider.value(), self.value.value())

    def slide(self, position):
        if not self.slider.isEnabled():
            return
        if self.slider.isSliderDown() and self.slider_origin is None:
            return
        low, high = self.value.minimum(), self.value.maximum()
        value = drag_value(low+(high-low)*position/self.slider.maximum(), low, high, self.value.decimals())
        if self.slider_origin and position == self.slider_origin[1]:
            value = self.slider_origin[2]
        with QSignalBlocker(self.value):
            self.value.setValue(value)
        if not self.slider.isSliderDown():
            self.commit()

    def finish_slide(self):
        origin, self.slider_origin = self.slider_origin, None
        if origin and origin[0] == self.last_display and origin[1] != self.slider.value():
            self.commit()

    def view_changed(self, _):
        self.curve.cancel()
        self.lut.plot.cancel()
        self.render(self.state, self.targets, self.session_editable)

    def choose_curve(self, _):
        group = self.curves["groups"][self.slice.currentIndex()]
        row = self.grid.currentRow()
        if not group["start"] <= row < group["start"]+len(group["axes"][0]):
            row = group["start"]
        self.grid.setCurrentCell(row, self.channel.currentIndex())

    def select_point(self, index):
        group = self.curves["groups"][self.slice.currentIndex()]
        self.grid.setCurrentCell(group["start"]+index, self.channel.currentIndex())
        self.selected_cell()

    def select_lut_point(self, row, col):
        if (row, col) == (self.grid.currentRow(), self.grid.currentColumn()):
            self.selected_cell()
        else:
            self.grid.setCurrentCell(row, col)

    def commit_lut(self, changes):
        col = self.lut.plot.active
        batch = {self.key(row, col): value for row, value in changes.items()}
        if self.is_lut and self.editable and batch.keys() <= self.state.keys():
            self.batch_changed.emit(batch)

    def refresh_curve(self, *_):
        if self.views.currentIndex() != 1 or not self.curves:
            return
        row, col = self.grid.currentRow(), self.grid.currentColumn()
        if self.is_lut:
            columns = self.sheet["columns"]
            keys = [[self.key(i, c) for i in range(len(self.sheet["rows"]))] for c in range(len(columns))]
            channels = [[self.targets.get(k, self.state[k]) if k in self.state else None for k in series]
                        for series in keys]
            editable = self.editable and any(v is not None for values in channels for v in values)
            self.lut.set_table(self.sheet["id"], columns, channels, [self.defaults.get(k) for k in keys[col]],
                               row, col, editable)
            hint = "直接拖动彩线，松开应用，Esc 取消。" if editable else "曲线只读，可勾选 IQ 基线查看参考值。"
            self.curve_hint.setText("滚轮以指针为中心缩放，点「回到全图」复位。" + hint)
            return
        groups = self.curves["groups"]
        group_index = next(i for i, g in enumerate(groups) if row < g["start"]+len(g["axes"][0]))
        group = groups[group_index]
        with QSignalBlocker(self.slice), QSignalBlocker(self.channel):
            self.slice.setCurrentIndex(group_index)
            self.channel.setCurrentIndex(col)
        axes = group["axes"]
        xlabels = axes[0] if len(axes) == 1 else axes[col]
        keys = [self.key(group["start"]+i, col) for i in range(len(xlabels))]
        values = [self.targets.get(k, self.state[k]) if k in self.state else None for k in keys]
        editable = self.editable and any(v is not None for v in values)
        self.curve.set_series((self.sheet["id"], group_index, col), self.curves["axis"], xlabels,
                              self.sheet["columns"][col], values,
                              [self.defaults.get(k) for k in keys], row-group["start"], editable,
                              self.full_scale.isChecked())
        hint = "实线为调节值，虚线为 IQ 基线。上下拖动改一点，横向划过可改多点。松开应用，Esc 取消。"
        if None in values:
            hint += " 缺少回读的节点会中断笔画。"
        self.curve_hint.setText(hint if editable else "曲线只读，当前会话或本组节点暂无可调读数。")

    def preview_curve(self, index, value):
        self.curve_hint.setText(f"{self.curves['axis']} {self.curve.xlabels[index]}  ·  "
                                f"{self.channel.currentText()} {display(value)}    松开应用，Esc 取消")

    def commit_curve(self, changes):
        group = self.curves["groups"][self.slice.currentIndex()]
        col = self.channel.currentIndex()
        batch = {self.key(group["start"]+i, col): v for i, v in changes.items()}
        if self.editable and batch.keys() <= self.state.keys():
            self.batch_changed.emit(batch)

    def commit(self):
        if self.apply.isEnabled():
            key = self.key(self.grid.currentRow(), self.grid.currentColumn())
            self.value.interpretText()
            value = self.value.value()
            if self.value.decimals() == 0:
                value = int(value)
            if value != self.targets.get(key, self.state.get(key)):
                self.changed.emit(key, value)
