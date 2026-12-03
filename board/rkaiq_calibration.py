"""Rockchip IQ calibration tables. Each editable cell maps to one existing IQ leaf."""

from dataclasses import dataclass
import math
from typing import NamedTuple


class Column(NamedTuple):
    field: str
    label: str
    low: float
    high: float
    digits: int = 6

    def accepts(self, value):
        return (type(value) in (int, float) and math.isfinite(value) and self.low <= value <= self.high
                and (self.digits != 0 or type(value) is int))


def get(node, path):
    for part in path:
        node = node[part]
    return node


def same(a, b):
    # RKAIQ's JSON reader prints floats with six significant digits.
    return a == b or (type(a) in (float, int) and type(b) in (float, int)
                      and (float(f"{a:.6g}") == b or float(f"{b:.6g}") == a))


@dataclass
class Sheet:
    root: str
    name: str
    topic: str
    note: str
    axis: str
    labels: list
    columns: tuple
    rows: list
    identity: dict
    lengths: dict
    source: dict

    def read(self, node):
        try:
            if any(not isinstance(arr := get(node, path), list) or len(arr) != size
                   for path, size in self.lengths.items()):
                return {}
            if any(not same(get(node, path), value) for path, value in self.identity.items()):
                return {}
            values = {}
            for i, row in enumerate(self.rows):
                for j, path in enumerate(row):
                    value = get(node, path)
                    if self.columns[j].accepts(value):
                        values[i, j] = value
            return values
        except (KeyError, IndexError, TypeError):
            return {}

    def metadata(self, key):
        return dict(id=key, name=self.name, topic=self.topic, note=self.note, axis=self.axis, iso=self.identity.get(("iso",)),
                    rows=self.labels, columns=[list(col[1:]) for col in self.columns],
                    profile={p[0]: value for p, value in self.identity.items()
                             if len(p) == 1 and isinstance(value, str)}, curve=self.curve_metadata())

    def curve_metadata(self):
        # Each group addresses consecutive rows of this sheet only. Supply actual
        # abscissas, including the separate luma axis used by temporal lo/hi sigma.
        if self.axis in ("ISO", "CtrlData"):
            return dict(axis=self.axis, groups=[dict(label=self.axis, start=0, axes=[self.labels])])
        if self.axis == "ISO · 亮度":
            groups = []
            for n, point in enumerate(self.source["Calib_ISO"]):
                axes = [point["lumapoint" if c.field == "sigma" else "lumapoint2"] for c in self.columns]
                groups.append(dict(label=f"ISO {point['iso']}", start=n*16, axes=axes))
            return dict(axis="亮度", groups=groups)
        if self.topic == "lsc":
            return dict(axis="网格列", groups=[
                dict(label=f"网格第 {r+1} 行", start=r*17, axes=[list(range(1, 18))]) for r in range(17)])
        if self.topic in ("lut3d", "gamma_curve"):
            return dict(axis=self.axis, groups=[dict(label="全部采样点", start=0, axes=[self.labels])])
        return None  # CCM output channels are categories, not successive samples.


BLACK = tuple(Column(channel + "_Channel", channel, 0, 4095) for channel in ("R", "Gr", "Gb", "B"))
# Limits and field types follow the ISP30 iq_parser_v2 headers.
PARALLEL = (
    ("ablc_calib/BlcTuningPara/BLC_Data", "BLC0 · 黑电平", "blc",
     "按 ISO 填写遮光 RAW 测得的四路黑电平码值。提高某一路会从该通道多减去一些暗信号。", "ISO", BLACK),
    ("ablc_calib/Blc1TuningPara/BLC_Data", "BLC1 · 第二级黑电平", "blc1",
     "第二级用于线性模式。先核对本级开关与一级校正后的残余偏移，再决定是否补偿。", "ISO", BLACK),
    ("agic_calib_v21/GicTuningPara/GicData", "GIC · 绿色不平衡", "gic",
     "按 ISO 调整校正强度，放大中性平坦区域检查交替绿色纹理。", "ISO",
     (Column("globalStrength", "校正强度", 0, 2),)),
    ("adpcc_calib/DpccTuningPara/Fast_Mode/Fast_Data", "DPCC · 快速模式等级", "dpcc",
     "各列分别针对单、双、三像素坏点。配合快速模式使用，同时检查真实的小亮点。", "ISO",
     tuple(Column(field, name, 0, 10, 0) for field, name in
           (("Single_level", "单点"), ("Double_level", "双点"), ("Triple_level", "三点")))),
    ("debayer/param/array", "去马赛克 · 插值", "debayer", "自动模式按 ISO 取值。", "ISO",
     (Column("sharp_strength", "插值锐度", 0, 255, 0), Column("debayer_hf_offset", "高频偏移", 0, 255, 0))),
    ("adrc_calib_v11/DrcTuningPara/HiLight", "DRC · 高光", "drc", "高光组采用 IQ 配置时生效。", "CtrlData",
     (Column("Strength", "高光强度", 0, 1),)),
    ("adrc_calib_v11/DrcTuningPara/LocalSetting/LocalData", "DRC · 局部对比", "drc",
     "局部对比组采用 IQ 配置时生效。", "CtrlData",
     tuple(Column(field, label, 0, 1) for field, label in (("LocalWeit", "局部权重"),
           ("GlobalContrast", "全局对比"), ("LoLitContrast", "暗部对比")))),
    ("adrc_calib_v11/DrcTuningPara/DrcGain", "DRC · 动态范围增益", "drc",
     "按控制点调整动态范围增益，再检查阴影、高光和局部对比。", "CtrlData",
     (Column("DrcGain", "增益", 1, 8), Column("Alpha", "Alpha", 0, 1), Column("Clip", "Clip", 0, 64))),
    ("adehaze_calib_v11/DehazeTuningPara/dehaze_setting/DehazeData", "去雾 · 透射率与权重", "dehaze_filter",
     "环境控制点的 IQ 系数。使用去雾子功能时检查远景和天空。", "CtrlData",
     (Column("cfg_wt", "去雾权重", 0, 1), Column("cfg_tmax", "透射率", 0, 1))),
    ("adehaze_calib_v11/DehazeTuningPara/enhance_setting/EnhanceData", "去雾 · 增强强度", "enhance",
     "分别改变对比和色彩增强。结合父模块与增强开关，比较远景层次和天空噪声。", "CtrlData",
     (Column("enhance_value", "增强强度", 1, 16), Column("enhance_chroma", "色彩增强", 1, 16))),
)
TUNING = (
    ("bayer2dnr_v2", "RAW 空域降噪", "bayer2d", (Column("filter_strength", "滤波强度", 0, 16),)),
    ("bayertnr_v2", "RAW 时域降噪", "bayer3d", (Column("lo_filter_strength", "低频强度", 0, 16),
                                          Column("hi_filter_strength", "高频强度", 0, 16))),
    ("ynr_v3", "亮度降噪", "ynr", (Column("low_bf1", "低频 BF1", 0.1, 32), Column("low_bf2", "低频 BF2", 0.1, 32))),
    ("cnr_v2", "色度降噪", "cnr", (Column("hf_denoise_strength", "高频强度", 1, 1023),
                                  Column("lf_denoise_strength", "低频强度", 1, 1023))),
    ("sharp_v4", "锐化", "sharp", (Column("sharp_ratio", "锐化倍率", 0, 32),)),
)


def lookup(node, path):
    try:
        return get(node, path.split("/"))
    except (KeyError, TypeError):
        return None


def sheets(scene):
    for path, name, topic, note, axis, columns in PARALLEL:
        node = lookup(scene, path)
        if not isinstance(node, dict) or not isinstance(node.get(axis), list):
            continue
        labels = node[axis]
        if topic == "debayer" and len(labels) != 9:
            continue
        if not labels or not all(type(v) in (int, float) for v in labels):
            continue
        if not all(isinstance(node.get(c.field), list) and len(node[c.field]) == len(labels) for c in columns):
            continue
        rows = [[(c.field, i) for c in columns] for i in range(len(labels))]
        lengths = {(field,): len(labels) for field in [axis, *(c.field for c in columns)]}
        identity = {(axis, i): value for i, value in enumerate(labels)}
        yield Sheet("/"+path, name, topic, note, axis, labels, columns, rows, identity, lengths, node)

    for module, name, topic, columns in TUNING:
        path = module + "/TuningPara/Setting"
        for i, node in profiles(scene, path, ("SNR_Mode", "Sensor_Mode")):
            points = node.get("Tuning_ISO")
            if not isinstance(points, list) or not points or not all(
                    isinstance(p, dict) and type(p.get("iso")) in (int, float) for p in points):
                continue
            identity = {(k,): node[k] for k in ("SNR_Mode", "Sensor_Mode")}
            labels = [p["iso"] for p in points]
            identity.update({("Tuning_ISO", n, "iso"): v for n, v in enumerate(labels)})
            rows = [[("Tuning_ISO", n, c.field) for c in columns] for n in range(len(labels))]
            yield Sheet(f"/{path}/{i}", f"{name} · {node['SNR_Mode']} / {node['Sensor_Mode']}", topic,
                        "选择与采集一致的噪声和传感器模式，再按 ISO 调整对应频段或滤波级。",
                        "ISO", labels, columns, rows, identity, {("Tuning_ISO",): len(points)}, node)

    for module, name, topic in (("bayer2dnr_v2", "RAW 空域", "bayer2d"), ("bayertnr_v2", "RAW 时域", "bayer3d")):
        path = module + "/CalibPara/Setting"
        for i, node in profiles(scene, path, ("SNR_Mode", "Sensor_Mode")):
            points = node.get("Calib_ISO")
            curves = [("sigma", "噪声 σ", "lumapoint")]
            if topic == "bayer3d":
                curves.extend([("lo_sigma", "低频 σ", "lumapoint2"), ("hi_sigma", "高频 σ", "lumapoint2")])
            sizes = {key: 16 for field, _, axis in curves for key in (field, axis)}
            if not isinstance(points, list) or not points or not all(
                    array_sizes(p, sizes) and type(p.get("iso")) in (int, float) for p in points):
                continue
            identity = {(k,): node[k] for k in ("SNR_Mode", "Sensor_Mode")}
            lengths = {("Calib_ISO",): len(points)}
            rows, labels = [], []
            for n, point in enumerate(points):
                prefix = ("Calib_ISO", n)
                identity[prefix+("iso",)] = point["iso"]
                lengths.update({prefix+(field,): size for field, size in sizes.items()})
                for j in range(16):
                    luminances = [point[axis][j] for axis in dict.fromkeys(axis for _, _, axis in curves)]
                    labels.append(f"{point['iso']} · " + " / ".join(map(str, luminances)))
                    rows.append([prefix+(field, j) for field, _, _ in curves])
                    for _, _, axis in curves:
                        identity[prefix+(axis, j)] = point[axis][j]
            columns = tuple(Column(field, title, 0, 65535, 0) for field, title, _ in curves)
            yield Sheet(f"/{path}/{i}", f"{name}噪声模型 · {node['SNR_Mode']} / {node['Sensor_Mode']}",
                        topic, "σ 描述该 ISO 和亮度下的噪声幅度，建议用多帧 RAW 实测。时域表第二组亮度坐标对应低频和高频 σ。",
                        "ISO · 亮度", labels, columns, rows, identity, lengths, node)

    csm = lookup(scene, "csm/TuningPara")
    if array_sizes(csm, {"coeff": 9}):
        columns = tuple(Column("coeff", "输入 "+ch, -2, 1.992) for ch in "RGB")
        rows = [[("coeff", 3*r+c) for c in range(3)] for r in range(3)]
        yield Sheet("/csm/TuningPara", "CSM · 转换矩阵", "csm", "手动模式使用这组 RGB 到 YUV 系数。",
                    "输出", list("YUV"), columns, rows, {}, {("coeff",): 9}, csm)

    path = "ccm_calib/TuningPara/matrixAll"
    for i, node in profiles(scene, path, ("name", "illumination")):
        if not array_sizes(node, {"ccMatrix": 9, "ccOffsets": 3}):
            continue
        channels = ("R", "G", "B")
        columns = tuple(Column("ccMatrix", "输入 "+c, -8, 7.992) for c in channels) + (
            Column("ccOffsets", "偏移", -4095, 4095),)
        rows = [[("ccMatrix", row*3+col) for col in range(3)] + [("ccOffsets", row)] for row in range(3)]
        yield Sheet(f"/{path}/{i}", "CCM · "+node["name"], "ccm", "每行对应一个输出通道。用同一光源下的色卡核对色块和中性灰。",
                    "输出", list(channels), columns, rows, {(k,): node[k] for k in ("name", "illumination", "saturation") if k in node},
                    {("ccMatrix",): 9, ("ccOffsets",): 3}, node)

    path = "lsc_v2/tbl/tableAll"
    for i, node in profiles(scene, path, ("name", "resolution", "illumination")):
        columns = tuple(Column("lsc_samples_"+field, channel, 0, 8191, 0) for field, channel in
                        (("red", "R"), ("greenR", "Gr"), ("greenB", "Gb"), ("blue", "B")))
        if not all(array_sizes(node.get(c.field), {"uCoeff": 289}) for c in columns):
            continue
        rows = [[(c.field, "uCoeff", n) for c in columns] for n in range(289)]
        yield Sheet(f"/{path}/{i}", "LSC · "+node["name"], "lsc",
                    "网格从左上角起按行排列，1024 表示 1×。在均匀平场下对比中心与四角的亮度和颜色。",
                    "网格 (行, 列)", [f"{n//17+1}, {n%17+1}" for n in range(289)], columns, rows,
                    {(k,): node[k] for k in ("name", "resolution", "illumination", "vignetting") if k in node},
                    {(c.field, "uCoeff"): 289 for c in columns}, node)


def lut_sheets(scene, scene_key, issues):
    # These two RKAIQ ABIs both declare a fixed 9³ mesh, with different IQ members.
    edge = 9
    modern = scene_key == "scene_isp39" and "lut3d" in scene
    fields = ("hw_lut3dC_lutR_val", "hw_lut3dC_lutG_val", "hw_lut3dC_lutB_val") if modern else (
        "look_up_table_r", "look_up_table_g", "look_up_table_b")
    columns = tuple(Column(field, "输出 "+ch, 0, hi, 0) for field, ch, hi in zip(fields, "RGB", (1023, 4095, 1023)))
    tables = []
    if modern:
        db = lookup(scene, "lut3d/calibdb")
        if isinstance(db, dict):
            illuminants = db.get("tableAll")
            active = db.get("sw_lut3dC_tblAll_len")
            if isinstance(illuminants, list) and type(active) is int and 0 <= active <= min(4, len(illuminants)):
                for i, profile in enumerate(illuminants[:active]):
                    name = profile.get("sw_lut3dC_illu_name") if isinstance(profile, dict) else None
                    if not isinstance(name, str) or not name:
                        issues.append(f"ISP39 自动 LUT 第 {i+1} 张缺少光源名。")
                        continue
                    prefix = ("tableAll", i)
                    identity = {("sw_lut3dC_tblAll_len",): active, prefix+("sw_lut3dC_illu_name",): name}
                    tables.append(("自动 · "+name, "/lut3d/calibdb", db, prefix+("meshGain",), identity))
            else:
                issues.append("ISP39 自动 LUT 光源表与有效表数不匹配。")
        manual = lookup(scene, "lut3d/tunning/stMan/dyn")
        if isinstance(manual, dict):
            tables.append(("手动", "/lut3d/tunning/stMan/dyn", manual, ("meshGain",), {}))
    elif "lut3d_calib" in scene:
        path = "lut3d_calib/ALut3D/lutAll"
        for i, node in profiles(scene, path, ("name",)):
            tables.append((node["name"], f"/{path}/{i}", node, ("Table",), {("name",): node["name"]}))
    if not tables and ("lut3d" in scene or "lut3d_calib" in scene) and not issues:
        issues.append("当前 IQ 的 3D LUT 结构未识别或未配置采样表。")
    for name, root, node, prefix, identity in tables:
        mesh = get(node, prefix[:-1]).get(prefix[-1])
        sizes = [len(a) if isinstance(mesh, dict) and isinstance(a := mesh.get(c.field), list) else None for c in columns]
        if sizes != [edge**3]*3:
            found = "/".join(str(n) if n is not None else "缺失" for n in sizes)
            issues.append(f"LUT {name} 的 RGB 点数为 {found}，此格式要求每通道 {edge**3} 点。")
            continue
        count = sizes[0]
        rows = [[prefix+(c.field, n) for c in columns] for n in range(count)]
        yield Sheet(root, "3D LUT · "+name, "lut3d",
                    f"{scene_key.removeprefix('scene_').upper()} · {edge}×{edge}×{edge} 网格 · {count} 个 RGB 采样点。"
                    "按 IQ 存储索引编辑，用色卡核对相邻色的过渡。",
                    "采样索引", list(range(count)), columns, rows, identity,
                    {prefix+(c.field,): count for c in columns}, node)


def array_sizes(node, sizes):
    return isinstance(node, dict) and all(isinstance(node.get(k), list) and len(node[k]) == n for k, n in sizes.items())


def profiles(scene, path, names):
    items = lookup(scene, path)
    if isinstance(items, list):
        for i, node in enumerate(items):
            if isinstance(node, dict) and all(isinstance(node.get(k), str) for k in names):
                yield i, node


ISO_PATH = "/sensor_calib/iso_list"
ISP39_AUTO = (
    ("blc", "BLC · TNR 前黑电平", "blc", tuple(
        ("obcPreTnr", Column(f"hw_blcC_ob{c}_val", c, -4096, 4095, 0)) for c in ("R", "Gr", "Gb", "B"))),
    ("bayertnr", "RAW 时域降噪", "bayer3d", (
        ("curFrmSpNr", Column("hw_btnrT_spNrOut_alpha", "当前帧空滤权重", 0, 1)),
        ("preFrmSpNr", Column("hw_btnrT_spNrOut_alpha", "前帧空滤权重", 0, 1)))),
    ("ynr", "亮度降噪", "ynr", (("loNr_bifilt", Column("hw_ynrT_bifiltOut_alpha", "低频双边输出权重", 0, 1)),)),
    ("cnr", "色度降噪", "cnr", (
        ("loNrGuide_bifilt", Column("hw_cnrT_bifiltOut_alpha", "低频双边输出权重", 0, 1)),
        ("hiNr_bifilt", Column("hw_cnrT_bifiltOut_alpha", "高频双边输出权重", 0, 1)))),
    ("sharp", "锐化", "sharp", (("sharpOpt", Column("hw_sharpT_hfHiGlbShpScl_val", "高频全局锐化强度", 0, 31.275)),)),
)


def isp39_sheets(scene, iso_axis):
    if (isinstance(iso_axis, list) and len(iso_axis) == 13 and all(type(x) is int and x > 0 for x in iso_axis)
            and all(a < b for a, b in zip(iso_axis, iso_axis[1:]))):
        for module, title, topic, fields in ISP39_AUTO:
            path = f"{module}/stAuto/dyn"
            node = lookup(scene, path)
            if not isinstance(node, list) or len(node) != len(iso_axis):
                continue
            rows = [[(i, group, col.field) for group, col in fields] for i in range(len(node))]
            yield Sheet("/"+path, title+" · 自动", topic, "按传感器 ISO 表编辑自动参数。",
                        "ISO", iso_axis, tuple(col for _, col in fields), rows, {}, {(): len(node)}, node)
    gamma = lookup(scene, "gamma/stAuto/dyn")
    curve = "hw_gammaT_outCurve_val"
    for i, node in enumerate(gamma if isinstance(gamma, list) else []):
        if not array_sizes(node, {curve: 49}) or type(node.get("iso")) is not int:
            continue
        yield Sheet(f"/gamma/stAuto/dyn/{i}", f"Gamma · 自动 · ISO {node['iso']}", "gamma_curve",
                    "横轴为硬件采样序号。调整后保持灰阶单调。", "采样索引", list(range(49)),
                    (Column(curve, "输出码值", 0, 4095, 0),), [[(curve, j)] for j in range(49)],
                    {("iso",): node["iso"]}, {(curve,): 49}, node)


class Calibration:
    def __init__(self, scene, scene_key="scene_isp30", *, iso_axis=None, control_paths=None):
        self.scene_key = scene_key
        self.tables = {}
        self.cells = {}
        self.defaults = {}
        self.lut_issues = []
        self.iso_axis = iso_axis
        self.control_paths = control_paths or {}
        self.read_paths = {}
        self.sensor_iso_tables = set()
        catalog = list(sheets(scene)) if scene_key == "scene_isp30" else []
        if scene_key == "scene_isp39":
            catalog.extend(isp39_sheets(scene, iso_axis))
        if scene_key in ("scene_isp30", "scene_isp39"):
            catalog.extend(lut_sheets(scene, scene_key, self.lut_issues))
        for sheet in catalog:
            values = sheet.read(sheet.source)
            if not values:
                continue
            key = f"cal{len(self.tables)}"
            self.tables[key] = sheet
            if scene_key == "scene_isp39" and sheet.axis == "ISO":
                self.sensor_iso_tables.add(key)
            for (r, c), value in values.items():
                cell = f"{key}/{r}/{c}"
                self.defaults[cell] = value
                leaf = "/".join(str(p) for p in sheet.rows[r][c])
                self.cells[cell] = (key, sheet.root+"/"+leaf, sheet.columns[c])

    def metadata(self):
        return [sheet.metadata(key) for key, sheet in self.tables.items()]

    def native_path(self, iq_path):
        if self.scene_key != "scene_isp39":
            return iq_path
        _, module, suffix = iq_path.split("/", 2)
        if module == "lut3d":
            suffix = suffix.replace("tunning/", "attr/", 1)
        else:
            module = "btnr" if module == "bayertnr" else module
            suffix = "attr/" + suffix
        return f"/uapi/0/{module}_uapi/{suffix}"

    def read(self, socket_path, keys, reader):
        wanted = {self.cells[k][0] for k in keys if k in self.cells}
        state = {}
        if wanted & self.sensor_iso_tables and reader(socket_path, [ISO_PATH]).get(ISO_PATH) != self.iso_axis:
            wanted -= self.sensor_iso_tables
        groups = [k for k in self.tables if k in wanted]
        if self.scene_key == "scene_isp39":
            # This receiver returns only the last UAPI endpoint in a mixed read.
            # Share a reply between LUTs belonging to the same calibration DB.
            raw = {}
            for root in dict.fromkeys(self.tables[k].root for k in groups):
                path = self.read_paths.get(root, self.native_path(root))
                value = reader(socket_path, [path]).get(path)
                if value is None and root not in self.read_paths and root.startswith("/lut3d/"):
                    # Older ISP39 receivers expose only IQ JSON paths.
                    path = root
                    value = reader(socket_path, [path]).get(path)
                if value is not None:
                    self.read_paths[root] = path
                raw[root] = value
            return self.read_groups(groups, raw, keys)
        for start in range(0, len(groups), 4):
            batch = groups[start:start+4]
            raw = reader(socket_path, list(dict.fromkeys(self.tables[k].root for k in batch)))
            state.update(self.read_groups(batch, raw, keys))
        return state

    def read_groups(self, groups, raw, keys):
        state = {}
        for k in groups:
            sheet = self.tables[k]
            for (r, c), value in sheet.read(raw.get(sheet.root)).items():
                cell = f"{k}/{r}/{c}"
                if cell in keys and cell in self.cells:
                    state[cell] = value
        return state
