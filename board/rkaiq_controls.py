"""Metadata shared by the board bridge and desktop control panel."""

from typing import NamedTuple


class Control(NamedTuple):
    label: str
    path: str
    minimum: float | None = None
    maximum: float | None = None
    step: float | None = None
    choices: tuple[tuple[int | str, str], ...] = ()
    scale: float = 1
    hint: str = ""

    @property
    def switch(self):
        return self.step is None and not self.choices


CPROC = "/cproc/param"
GAMMA_PATH = "/agamma_calib_v11/GammaTuningPara"
GAMMA_CURVE = f"{GAMMA_PATH}/Gamma_curve"
GRAY_CPSL, GRAY_OFF, GRAY_ON = range(3)
COLORS = {key: Control(label, f"{CPROC}/{key}", 0, 255, 1) for key, label in (
    ("brightness", "亮度"), ("contrast", "对比度"), ("saturation", "饱和度"), ("hue", "色相"),
)}
MODES = {
    "gray": Control("黑白模式", "/colorAsGrey/param/enable", choices=((GRAY_OFF, "关闭"), (GRAY_ON, "开启"))),
    "enable": Control("色彩处理（CPROC）", f"{CPROC}/enable"),
}
GAMMA = {
    "gamma_enable": Control("启用 Gamma", f"{GAMMA_PATH}/Gamma_en"),
    "gamma_offset": Control("输出偏移", f"{GAMMA_PATH}/Gamma_out_offset", 0, 4095, 1),
}

EXPOSURE = "/uapi/0/ae_uapi/expsw_attr"
EXPOSURE_INFO = "/uapi/0/ae_uapi/expinfo"
WORK_MODE = "/uapi/0/system/work_mode"
MANUAL_EXPOSURE = "RK_AIQ_OP_MODE_MANUAL"
EXPOSURE_FRAMES = {
    "RK_AIQ_WORKING_MODE_NORMAL": 1,
    "RK_AIQ_WORKING_MODE_ISP_HDR2": 2,
    "RK_AIQ_WORKING_MODE_ISP_HDR3": 3,
}

AE_GROUPS = (
    ("LinearAE", ("ae_time",), ("ae_gain",)),
    ("HdrAE", tuple(f"hdr{frame}_time" for frame in range(1, 4)),
     tuple(f"hdr{frame}_gain" for frame in range(1, 4))),
)

AE_FLAGS = {
    f"{prefix}_fix_{kind}": Control(f"固定{label}", f"{EXPOSURE}/stManual/{group}/{flag}",
                                    hint=f"启用后使用手动{label}；关闭后由 AE 调整该分量。")
    for prefix, group in (("ae", "LinearAE"), ("hdr", "HdrAE"))
    for kind, label, flag in (("time", "曝光时间", "ManualTimeEn"), ("gain", "模拟增益", "ManualGainEn"))
}


def exposure_flag(key):
    prefix, kind = key.split("_", 1)
    return f"{'ae' if prefix == 'ae' else 'hdr'}_fix_{kind}"


def manual_controls():
    for group, times, gains in AE_GROUPS:
        for frame, (time, gain) in enumerate(zip(times, gains)):
            prefix = "" if group == "LinearAE" else f"HDR 帧 {frame + 1} · "
            index = "" if group == "LinearAE" else f"/{frame}"
            path = f"{EXPOSURE}/stManual/{group}"
            yield time, Control(prefix + "曝光时间 (ms)", f"{path}/TimeValue{index}", step=0.001, scale=1000)
            yield gain, Control(prefix + "模拟增益 (×)", f"{path}/GainValue{index}", step=0.001)


LIVE_AE_CONTROLS = {
    "ae_mode": Control("曝光模式", EXPOSURE + "/AecOpType", choices=(
        ("RK_AIQ_OP_MODE_AUTO", "自动"), (MANUAL_EXPOSURE, "手动"))),
    **dict(manual_controls()),
    **AE_FLAGS,
}

# Older desktops construct the linear sliders from these bounds. Live validation uses device ranges.
AE_CONTROLS = {
    **LIVE_AE_CONTROLS,
    "ae_time": LIVE_AE_CONTROLS["ae_time"]._replace(minimum=0.1, maximum=30, step=0.1),
    "ae_gain": LIVE_AE_CONTROLS["ae_gain"]._replace(minimum=1, maximum=31.6, step=0.1),
}

EXPOSURE_IQ_CONTROLS = {
    "ae_ev": Control("线性曝光补偿 (%)", "/ae_calib/LinearAeCtrl/Evbias", -500, 500, 1),
    "hdr_ev": Control("多帧曝光补偿 (%)", "/ae_calib/HdrAeCtrl/Evbias", -500, 500, 1,
                      hint="在多帧自动曝光下调整目标亮度。"),
    "ae_flicker": Control("防频闪", "/ae_calib/CommCtrl/AecAntiFlicker/enable"),
    "ae_flicker_hz": Control("防频闪频率", "/ae_calib/CommCtrl/AecAntiFlicker/Frequency", choices=(
        ("AECV2_FLICKER_FREQUENCY_50HZ", "50 Hz"), ("AECV2_FLICKER_FREQUENCY_60HZ", "60 Hz"))),
}

WB_MANUAL = "CALIB_WB_MODE_MANUAL"
WB_GAIN = "CALIB_MWB_MODE_WBGAIN"
WB_CCT = "CALIB_MWB_MODE_CCT"
WB_SCENE = "CALIB_MWB_MODE_SCENE"
WB_CONTROLS = {
    "wb_mode": Control("白平衡模式", "/wb_v21/control/mode", choices=(
        ("CALIB_WB_MODE_AUTO", "自动"), (WB_MANUAL, "手动"))),
    "wb_manual": Control("手动方式", "/wb_v21/manualPara/mode", choices=(
        (WB_CCT, "色温"), (WB_SCENE, "光源预设"), (WB_GAIN, "通道增益"))),
    "wb_temperature": Control("色温 (K)", "/wb_v21/manualPara/cfg/cct/CCT", 2500, 8000, 50),
    "wb_scene": Control("光源预设", "/wb_v21/manualPara/cfg/scene", choices=(
        ("CALIB_WB_SCENE_INCANDESCENT", "白炽灯"), ("CALIB_WB_SCENE_FLUORESCENT", "荧光灯"),
        ("CALIB_WB_SCENE_WARM_FLUORESCENT", "暖色荧光灯"), ("CALIB_WB_SCENE_DAYLIGHT", "日光"),
        ("CALIB_WB_SCENE_CLOUDY_DAYLIGHT", "阴天"), ("CALIB_WB_SCENE_TWILIGHT", "黄昏"),
        ("CALIB_WB_SCENE_SHADE", "阴影"))),
    **{f"wb_{key.lower()}": Control(f"{key} 增益 (×)", f"/wb_v21/manualPara/cfg/mwbGain/{index}", 0.5, 4, 0.02)
       for index, key in enumerate(("R", "Gr", "Gb", "B"))},
}

DETAIL_CONTROLS = {
    "bayer2d": Control("RAW 空域降噪", "/bayer2dnr_v2/TuningPara/enable"),
    "bayer3d": Control("RAW 时域降噪", "/bayertnr_v2/TuningPara/enable"),
    "ynr": Control("亮度降噪（YNR）", "/ynr_v3/TuningPara/enable"),
    "cnr": Control("色度降噪（CNR）", "/cnr_v2/TuningPara/enable"),
    "sharp": Control("锐化", "/sharp_v4/TuningPara/enable"),
    "dpcc": Control("坏点校正（DPCC）", "/adpcc_calib/DpccTuningPara/Enable"),
    **{key: Control(name, "/adpcc_calib/DpccTuningPara/Fast_Mode/"+field,
                    hint="当前 ISO 的对应等级只在模块、快速模式及对应坏点类型均开启时参与处理。")
       for key, name, field in (("dpcc_fast", "快速坏点校正", "Fast_mode_en"),
                                ("dpcc_single", "单坏点", "Single_enable"),
                                ("dpcc_double", "双坏点", "Double_enable"),
                                ("dpcc_triple", "三坏点", "Triple_enable"))},
    "gic": Control("绿色不平衡校正（GIC）", "/agic_calib_v21/GicTuningPara/enable"),
    "debayer": Control("去马赛克", "/debayer/param/debayer_en", hint="按 ISO 调整插值锐度及高频偏移。"),
}

TONE_CONTROLS = {
    "blc": Control("黑电平校正（BLC0）", "/ablc_calib/BlcTuningPara/enable"),
    "blc1": Control("第二级黑电平（BLC1）", "/ablc_calib/Blc1TuningPara/enable"),
    "ccm": Control("颜色校正矩阵（CCM）", "/ccm_calib/control/enable"),
    "lsc": Control("镜头阴影校正（LSC）", "/lsc_v2/common/enable"),
    "lut3d": Control("3D LUT", "/lut3d_calib/common/enable"),
    "lut_mode": Control("3D LUT 模式", "/lut3d/tunning/opMode",
                        choices=(("RK_AIQ_OP_MODE_AUTO", "自动选光源"), (MANUAL_EXPOSURE, "手动表")),
                        hint="自动模式按光源混合标定表。编辑手动表前切换至手动模式，并对照采集画面。"),
    "drc": Control("动态范围压缩（DRC）", "/adrc_calib_v11/DrcTuningPara/Enable"),
    "dehaze": Control("去雾／增强模块", "/adehaze_calib_v11/DehazeTuningPara/Enable"),
    "dehaze_filter": Control("去雾子功能", "/adehaze_calib_v11/DehazeTuningPara/dehaze_setting/en",
                             hint="开启去雾时关闭增强；总开关决定是否处理。"),
    "enhance": Control("细节增强", "/adehaze_calib_v11/DehazeTuningPara/enhance_setting/en"),
}

IQ_MODES = (("RK_AIQ_OP_MODE_AUTO", "自动"), (MANUAL_EXPOSURE, "手动"))
OPTICS = {
    "ldch": Control("水平畸变校正", "/aldch/param/ldch_en", hint="使用当前镜头的畸变标定。"),
    "ldch_level": Control("畸变校正等级", "/aldch/param/correct_level", 0, 255, 1,
                          hint="启用 LDCH 后生效，上限取所选镜头的有效配置。"),
    "af_mode": Control("对焦标定模式", "/af_v30/TuningPara/af_mode", choices=tuple(
        ("CalibDbV2_AFMODE_"+field, label) for field, label in (
            ("AUTO","自动"), ("MACRO","微距"), ("INFINITY","无穷远"), ("FIXED","固定"),
            ("EDOF","扩展景深"), ("CONT_VIDEO","连续视频"), ("CONT_PICTURE","连续拍照"),
            ("ZOOM_ONESHOT","变焦后单次"))), hint="选择 AF 标定分支。镜头运动依赖对焦马达。"),
    "af_position": Control("固定焦点标定码", "/af_v30/TuningPara/fixed_mode/code", 0, 64, 1,
                           hint="固定对焦模式使用此码值。范围取当前镜头马达与 IQ 的交集。"),
    **{f"af_{kind}{axis}": Control(f"{name}窗口{label}", f"/af_v30/TuningPara/{kind}win_{axis}",
                                  0, 2000, 1, hint="调整对焦统计的取样区域。")
       for kind, name in (("", "拍照"), ("video_", "视频"))
       for axis, label in (("h_offs", "水平偏移"), ("v_offs", "垂直偏移"),
                           ("h_size", "宽度"), ("v_size", "高度"))},
}
COLOR_SPACE = {
    "csm": Control("色彩空间转换模式", "/csm/TuningPara/op_mode", choices=IQ_MODES,
                   hint="手动使用自定义 3×3 系数和偏移。ISP30 全范围转换配合 CGC 控制输出范围。"),
    "csm_full": Control("CSM 全范围输出", "/csm/TuningPara/full_range",
                        hint="ISP30 使用全范围 CSM；切到手动时一并开启。有限范围由 CGC 设置。"),
    "csm_y": Control("Y 偏移", "/csm/TuningPara/y_offset", 0, 63, 1, hint="CSM 手动模式使用该偏移。"),
    "csm_c": Control("色度偏移", "/csm/TuningPara/c_offset", 0, 255, 1, hint="CSM 手动模式使用该偏移。"),
    "cgc": Control("色域压缩模式", "/cgc/TuningPara/op_mode", choices=IQ_MODES, hint="切到手动后设置输出范围和压缩。"),
    "cgc_limit": Control("有限范围输出", "/cgc/TuningPara/cgc_yuv_limit", hint="手动模式开启后执行范围转换。"),
    "cgc_ratio": Control("色域压缩", "/cgc/TuningPara/cgc_ratio_en", hint="在手动、有限范围输出时使用。"),
}

IQ_CONTROLS = {**COLORS, "enable": MODES["enable"], **GAMMA, **EXPOSURE_IQ_CONTROLS,
               **WB_CONTROLS, **DETAIL_CONTROLS, **TONE_CONTROLS, **OPTICS, **COLOR_SPACE}
PARAMETERS = {**MODES, **IQ_CONTROLS, **LIVE_AE_CONTROLS}
