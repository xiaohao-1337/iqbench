"""RK3576 ISP39 NewStruct field and enum mappings for the common desktop controls."""

from rkaiq_controls import AE_CONTROLS, COLORS, EXPOSURE, WB_CONTROLS

EXP_ATTR = "/uapi/0/ae_uapi/expSwAttr"
EXP_INFO = "/uapi/0/ae_uapi/queryExpInfo"
LUT_STATUS = "/uapi/0/lut3d_uapi/info"
LUT_ATTR = "/uapi/0/lut3d_uapi/attr"
LUT_FIELDS = {"lut3d": "en", "lut_mode": "opMode"}
WB = "/wb/wbGainCtrl"
AE_AUTO = {"ae_ev": "/linAeCtrl/sw_aeT_evBias_strg", "hdr_ev": "/hdrAeCtrl/sw_aeT_evBias_strg",
           "ae_flicker": "/commCtrl/antiFlicker/sw_aeT_antiFlicker_en",
           "ae_flicker_hz": "/commCtrl/antiFlicker/sw_aeT_antiFlicker_freq"}


def exposure_field(field):
    if field == "/AecOpType":
        return "/commCtrl/sw_aeT_opt_mode"
    _, _, group, leaf, *index = field.split("/")
    group = {"LinearAE": "linMe", "HdrAE": "hdrMe"}[group]
    leaf = {"TimeValue": "sw_aeT_manTime_val", "GainValue": "sw_aeT_manGain_val",
            "ManualTimeEn": "sw_aeT_manTime_en", "ManualGainEn": "sw_aeT_manGain_en"}[leaf]
    return "/".join(("", "commCtrl", "meCtrl", group, leaf, *index))


PATHS = {
    **{k: "/ae_calib" + f for k, f in AE_AUTO.items()},
    **{k: "/lut3d/tunning/" + v for k, v in LUT_FIELDS.items()},
    **{key: "/ae_calib" + exposure_field(spec.path.removeprefix(EXPOSURE)) for key, spec in AE_CONTROLS.items()},
    "wb_mode": WB + "/opMode",
    "wb_manual": WB + "/manualPara/mode",
    "wb_temperature": WB + "/manualPara/cfg/cct/cct",
    "wb_scene": WB + "/manualPara/cfg/scene_mode",
    **{key: WB + f"/manualPara/cfg/manual_wbgain/{i}" for i, key in enumerate(("wb_r", "wb_gr", "wb_gb", "wb_b"))},
}
ENUMS = {
    "ae_flicker_hz": {f"AECV2_FLICKER_FREQUENCY_{hz}HZ": f"ae_antiFlicker_{hz}hz_freq" for hz in (50, 60)},
    "wb_mode": {k: k.replace("CALIB_WB_MODE_", "RK_AIQ_OP_MODE_") for k, _ in WB_CONTROLS["wb_mode"].choices},
    "wb_manual": {k: k.removeprefix("CALIB_").lower() for k, _ in WB_CONTROLS["wb_manual"].choices},
    "wb_scene": {k: k.replace("CALIB_WB_SCENE_", "mwb_scene_").lower() for k, _ in WB_CONTROLS["wb_scene"].choices},
}


def native(key, value):
    return ENUMS[key].get(value, value) if key in ENUMS else value


def desktop(key, value):
    if key in ENUMS:
        return next((ui for ui, board in ENUMS[key].items() if value == board), None)
    return value


def paths_for(scene):
    paths = PATHS.copy()
    cp = scene.get("cp", {})
    mode = cp.get("opMode") if isinstance(cp, dict) else None
    branch = {"RK_AIQ_OP_MODE_AUTO": "stAuto", "RK_AIQ_OP_MODE_MANUAL": "stMan"}.get(mode)
    if branch:
        paths["enable"] = "/cp/en"
        paths.update({key: f"/cp/{branch}/sta/{key}" for key in COLORS})
    return paths
