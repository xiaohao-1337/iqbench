"""Serve the Windows panel over an SSH session's standard input and output."""

import hashlib
import json
import math
import os
import select
import signal
import socket
import struct
import subprocess
import sys
import time
from copy import deepcopy
from dataclasses import dataclass, field

import rkaiq_newstruct as isp39
import rkaiq_preview as preview
from rkaiq_calibration import Calibration, same as same_calibration
from rkaiq_controls import (
    AE_CONTROLS, AE_FLAGS, AE_GROUPS, exposure_flag, COLORS, CPROC, EXPOSURE, EXPOSURE_FRAMES, EXPOSURE_INFO,
    GAMMA_CURVE, GAMMA_PATH, GRAY_CPSL, GRAY_OFF, GRAY_ON, IQ_CONTROLS, MANUAL_EXPOSURE, PARAMETERS, WORK_MODE,
)
from rkaiq_gray import GRAY_SET, U32, gray_mode, read_exact, request
from rkaiq_media import (
    discover, iq_choices, iq_files, iq_name, isp_version, listener_for, loaded_iq, optical_context, owner, process_handles, profile_context, server_handles,
)


HEADER = struct.Struct("<4siiIII")
MAGIC = b"R\xaa\xffK"
# Keep the receiver through short pauses to inspect the image. Release it
# while the desktop is idle so another camera tool can use the same endpoint.
IDLE_RELEASE_SECONDS = 8
AE_COMM = "/ae_calib/CommCtrl"
AE_MANUAL = AE_COMM + "/AecManualCtrl"
CPSL = "/cpsl/param/enable"
IQ_PATHS = {
    **{key: spec.path for key, spec in IQ_CONTROLS.items()},
    "gamma_curve": GAMMA_CURVE,
    "ae_mode": AE_COMM + "/AecOpType",
    **{key: AE_MANUAL + spec.path.removeprefix(EXPOSURE + "/stManual")
       for key, spec in AE_CONTROLS.items() if key != "ae_mode"},
    "gray": PARAMETERS["gray"].path,
}
IQ_READS = {key: path.rsplit("/", 1)[0] if path.startswith((CPROC + "/", GAMMA_PATH + "/")) else path
            for key, path in IQ_PATHS.items() if key not in AE_CONTROLS and key != "gray"}
UNREACHABLE = (ConnectionError, TimeoutError, FileNotFoundError, PermissionError)
READ_ERRORS = (OSError, ValueError, TypeError, KeyError, IndexError, AttributeError, struct.error)


@dataclass
class TuningSession:
    path: str
    iq: dict
    baseline: dict
    reference: dict
    scene_index: tuple[int, int]
    pid: str
    listener: str
    route: dict
    state: dict
    calibration: Calibration
    api: object = field(default=None)
    initial: dict = field(init=False)
    edited: set = field(default_factory=set)
    touched: dict = field(default_factory=dict)
    calibration_targets: dict = field(default_factory=dict)
    checkpoint: dict | None = None
    step_writes: dict = field(default_factory=dict)
    wrote: bool = False

    def __post_init__(self):
        self.initial = self.state.copy()
        if self.api is None:
            self.api = self.path

    def remember_write(self, changes):
        # Record before the socket write: it can take effect even if readback fails.
        self.wrote = True
        for key, value in changes.items():
            if key not in self.initial:
                self.initial[key] = self.state[key]
            self.touched[key] = value
            if self.checkpoint is not None:
                self.step_writes[key] = value


def iq_packet(command, operations):
    payload = json.dumps(operations, separators=(",", ":")).encode("ascii")
    return HEADER.pack(MAGIC, command, 0, 0, len(payload), len(payload)) + payload + bytes(4)


def iq_reply(connection):
    magic, command, result, _, length, packet_length = HEADER.unpack(read_exact(connection, HEADER.size))
    if magic != MAGIC or command not in (0, 1) or length > 512 * 1024:
        raise OSError("无效的 RKAIQ 回包头")
    # The C receiver includes a status note and the total frame size. The older
    # C++ receiver puts the JSON size in both fields and only replies to reads.
    if packet_length == HEADER.size + 128 + length + 4:
        note = read_exact(connection, 128).split(b"\0", 1)[0].decode("utf-8", "replace")
        if result != 0xff00:
            raise OSError(note or f"RKAIQ 拒绝操作（{result:#x}）")
    elif packet_length != length or result:
        raise OSError("无效的 RKAIQ 参数响应")
    payload = read_exact(connection, length)
    read_exact(connection, 4)
    return command, payload


class SessionSocket:
    """Reuse the ISP39 receiver while servicing one desktop session."""
    def __init__(self, path):
        self.path = path
        self.connection = None

    def close(self):
        if self.connection is not None:
            self.connection.close()
            self.connection = None

    def request(self, reads, changes):
        # A broken idle connection is safe to retry only for a read.
        retry = self.connection is not None and not changes
        for attempt in range(2 if retry else 1):
            try:
                if self.connection is None:
                    self.connection = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                    self.connection.settimeout(4)
                    self.connection.connect(self.path)
                return socket_request(self.connection, reads, changes)
            except (OSError, ValueError, KeyError, TypeError, struct.error) as error:
                self.close()
                if not retry or attempt or not isinstance(error, (ConnectionError, TimeoutError)):
                    raise


def exchange(path, reads, changes=None):
    if isinstance(path, SessionSocket):
        return path.request(reads, changes)
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
        connection.settimeout(4)
        connection.connect(path)
        return socket_request(connection, reads, changes)


def socket_request(connection, reads, changes):
    if changes:
        connection.sendall(iq_packet(0, [
            {"op": "replace", "path": field, "value": value}
            for field, value in changes.items()
        ]))
    connection.sendall(iq_packet(1, [{"path": field} for field in reads]))
    command, payload = iq_reply(connection)
    if changes and command == 0:
        command, payload = iq_reply(connection)
    if command != 1 or not payload:
        raise OSError("RKAIQ 未返回参数读数")
    items = json.loads(payload)
    return {item["path"]: item["value"] for item in items}


def optional_value(document, path):
    try:
        return iq_value(document, path)
    except (KeyError, IndexError, TypeError, ValueError):
        return None


def read_parameters(path, reads):
    # Some SDKs reject an entire request when any path is unknown.
    try:
        return exchange(path, reads)
    except UNREACHABLE:
        return {}
    except READ_ERRORS:
        values = {}
        for key in reads if len(reads) > 1 else ():
            try:
                values.update(exchange(path, [key]))
            except UNREACHABLE:
                break
            except READ_ERRORS:
                continue
        return values


def iq_parameters(path, updates, available, edited=None):
    fields = {key: field for key, field in IQ_READS.items() if key in (updates or available)}
    if not fields:
        return {}
    reads = list(dict.fromkeys(fields.values()))
    if updates:
        changes = {IQ_PATHS[key]: int(value) if type(value) is bool else value for key, value in updates.items()}
        values = exchange(path, reads, changes)
    else:
        values = read_parameters(path, reads)
    state = {}
    for key, field in fields.items():
        value = values.get(field)
        if field != IQ_PATHS[key]:
            value = optional_value(value, IQ_PATHS[key][len(field):])
        if compatible_value(key, value):
            state[key] = normalize_value(key, value)
    confirm_updates(state, updates, edited)
    return state


def matches(actual, requested):
    if type(requested) is float:
        return isinstance(actual, (int, float)) and math.isclose(actual, requested, rel_tol=1e-5, abs_tol=1e-5)
    return actual == requested


def confirm_updates(state, updates, edited):
    confirmed = {key for key, value in updates.items() if matches(state.get(key), value)}
    if edited is not None:
        edited.update(confirmed)
    if rejected := updates.keys() - confirmed:
        raise OSError("设备回读与请求值不一致：" + ", ".join(sorted(rejected)))


def number(value):
    return type(value) in (int, float) and math.isfinite(value)


def exposure_state(attributes, keys, modern=False):
    state = {}
    for key in keys:
        spec = AE_CONTROLS[key]
        field = spec.path.removeprefix(EXPOSURE)
        value = optional_value(attributes, isp39.exposure_field(field) if modern else field)
        if compatible_value(key, value):
            state[key] = normalize_value(key, value)
    return state


def exposure_capabilities(path, attributes, modern=False):
    mode = read_parameters(path, [WORK_MODE]).get(WORK_MODE)
    mode = optional_value(mode, "/mode")
    mode = mode if isinstance(mode, str) else None
    frames = EXPOSURE_FRAMES.get(mode)
    if frames is None:
        return mode, None, {}, {}
    group, times, gains = AE_GROUPS[frames > 1]
    prefix = "Lin" if frames == 1 else "Hdr"
    endpoint = isp39.EXP_INFO if modern else EXPOSURE_INFO
    info = read_parameters(path, [endpoint]).get(endpoint)
    root = f"/{prefix}AeInfo"
    ranges, current = {}, {}
    for field, keys, real_field in (("stExpTimeRange", times, "integration_time"),
                                    ("stGainRange", gains, "analog_gain")):
        for frame, key in enumerate(keys[:frames]):
            index = "" if frames == 1 else f"/{frame}"
            suffix = f"{prefix}AeRange/{field}{index}"
            if modern:
                section = "/linExpInfo" if frames == 1 else "/hdrExpInfo"
                quantity = "time" if field == "stExpTimeRange" else "gain"
                names = (f"sw_aeT_{quantity}_min", f"sw_aeT_{quantity}_max")
                candidates = (optional_value(info, f"{section}/expRange{index}"),)
                value = optional_value(info, f"{section}/expParam{index}/{real_field}")
            else:
                names = ("Min", "Max")
                candidates = (optional_value(info, f"{root}/{suffix}"), optional_value(attributes, f"/stAuto/{suffix}"))
                exp = "LinearExp" if frames == 1 else f"HdrExp/{frame}"
                value = optional_value(info, f"{root}/{exp}/{real_field}")
            for bounds in candidates:
                if isinstance(bounds, dict):
                    low, high = (bounds.get(k) for k in names)
                    if number(low) and number(high) and 0 < low <= high:
                        scale = AE_CONTROLS[key].scale
                        ranges[key] = (low * scale, high * scale)
                        break
            if number(value) and value > 0:
                current[key] = value * AE_CONTROLS[key].scale
    if frames == 1:
        luma = optional_value(info, "/linExpInfo/meanLuma" if modern else "/LinAeInfo/MeanLuma")
        if number(luma):
            current["mean_luma"] = luma
        if modern:
            iso = optional_value(info, "/linExpInfo/expParam/iso")
            if number(iso) and iso > 0:
                current["iso"] = iso
    return mode, group, ranges, current


def ae_parameters(path, updates, available, edited=None, *, restoring=False, modern=False, before_write=None):
    endpoint = isp39.EXP_ATTR if modern else EXPOSURE
    attributes = (exchange(path, [endpoint]) if updates else read_parameters(path, [endpoint])).get(endpoint)
    mode, group, ranges, current = exposure_capabilities(path, attributes, modern)
    flags = {k for k, spec in AE_FLAGS.items() if group and f"/{group}/" in spec.path}
    keys = ({"ae_mode"} | ranges.keys() | flags) & available
    state = exposure_state(attributes, keys, modern)
    if not updates:
        return state, ranges, mode, current
    if not updates.keys() <= state.keys():
        raise ValueError("工作模式或曝光能力已变化，请刷新后重试")
    desired = {**state, **updates}
    manual = desired.get("ae_mode") == MANUAL_EXPOSURE
    if updates.keys() - {"ae_mode"} and not manual and not restoring:
        raise ValueError("需使用手动曝光才能调整固定分量")
    if manual and state.get("ae_mode") != MANUAL_EXPOSURE and (not flags or not flags <= state.keys()):
        raise ValueError("缺少当前工作模式的手动分量使能读数")

    # Preserve each independent flag. Seed only a newly fixed component.
    changes = updates.copy()
    for key in ranges:
        flag = exposure_flag(key)
        if key in updates and not desired.get(flag) and not restoring:
            raise ValueError(f"需先启用{AE_FLAGS[flag].label}")
        if not restoring and manual and desired.get(flag) and (state.get("ae_mode") != MANUAL_EXPOSURE or not state.get(flag)):
            if key not in state:
                raise ValueError("设备缺少可读的手动曝光值")
            low, high = ranges[key]
            changes.setdefault(key, min(high, max(low, current.get(key, state[key]))))
    for flag in flags:
        if changes.get(flag) or (manual and state.get("ae_mode") != MANUAL_EXPOSURE and desired.get(flag)):
            component = flag.rsplit("_", 1)[1]
            if sum(k.endswith("_"+component) for k in ranges.keys() & state.keys()) != EXPOSURE_FRAMES[mode]:
                raise ValueError("缺少固定曝光分量的有效范围")
    writes = {}
    for key, value in changes.items():
        spec = AE_CONTROLS[key]
        if key in ranges:
            low, high = ranges[key]
            if not low <= value <= high:
                raise ValueError(f"{spec.label} 超出设备范围 {low:.6g}–{high:.6g}")
            value /= spec.scale
        field = endpoint + isp39.exposure_field(spec.path.removeprefix(EXPOSURE)) if modern else spec.path
        writes[field] = int(value) if key in flags else value
    if before_write is not None:
        before_write(changes)
    confirmed_attributes = exchange(path, [endpoint], writes)[endpoint]
    state = exposure_state(confirmed_attributes, keys, modern)
    confirm_updates(state, changes, edited)
    mode_after, _, ranges_after, current_after = exposure_capabilities(path, confirmed_attributes, modern)
    if mode_after != mode:
        raise ValueError("工作模式在写入后发生变化，请重新核对刷新的读数")
    return state, ranges_after, mode_after, current_after


def compatible_value(key, value):
    if key == "gray":
        return type(value) is int and value in (GRAY_CPSL, GRAY_OFF, GRAY_ON)
    if key == "gamma_curve":
        return (isinstance(value, list) and len(value) == 49
                and all(type(point) is int and 0 <= point <= 4095 for point in value)
                and all(left <= right for left, right in zip(value, value[1:])))
    spec = PARAMETERS[key]
    if isinstance(spec.step, int) and key not in ("ae_ev", "hdr_ev"):
        return type(value) is int and spec.minimum <= value <= spec.maximum
    if spec.choices:
        return any(value == option for option, _ in spec.choices)
    if spec.switch:
        return type(value) in (bool, int) and value in (0, 1)
    return number(value)


def normalize_value(key, value):
    spec = PARAMETERS.get(key)
    if spec is None:
        return value
    if spec.switch:
        return bool(value)
    return value * spec.scale if spec.scale != 1 else value


def runtime_context(path, available):
    # Expose only read-back algorithm results; the selected IQ scene can differ from the active one.
    probes = {
        "drc": ("/uapi/0/adrc_uapi/Info", {"iso": "/CtrlInfo/ISO", "env": "/CtrlInfo/EnvLv",
                                          "drc_gain": "/ValidParams/DrcGain/DrcGain",
                                          "highlight": "/ValidParams/HiLight/Strength",
                                          "local_weight": "/ValidParams/LocalSetting/LocalWeit"}),
        "enhance": ("/uapi/0/adehaze_uapi/Info", {"dehaze_strength": "/MDehazeStrth",
                                                    "enhance_strength": "/MEnhanceStrth"}),
        "csm": ("/uapi/0/acsm_uapi/manual", {"csm_mode": "/op_mode", "full_range": "/full_range"}),
        "ccm": ("/uapi/0/accm_uapi/Info", {"ccm1": "/ccmname1", "ccm2": "/ccmname2"}),
        "ccm_mode": ("/uapi/0/accm_uapi/mode", {"ccm_mode": "/mode"}),
        "lut3d": ("/uapi/0/a3dlut_uapi/mode", {"lut_mode": "/mode"}),
    }
    active = [entry for k, entry in probes.items() if ("ccm" if k == "ccm_mode" else k) in available]
    if "drc" not in available and available & {"ynr", "cnr", "sharp", "blc", "bayer2d", "bayer3d", "gic"}:
        active.append(probes["drc"])
    if "ldch_level" in available:
        active.append(("/aldch/param", {"ldch_max": "/correct_level_max"}))
    ctx = {}
    if active:
        raw = read_parameters(path, [root for root, _ in active])
        for root, fields in active:
            for name, member in fields.items():
                value = optional_value(raw.get(root), member)
                if isinstance(value, bool) or (isinstance(value, str) and value.strip()) or number(value):
                    ctx[name] = value
    return ctx


def isp39_parameters(path, keys, calibration, updates=None, edited=None):
    updates = updates or {}
    paths = calibration.control_paths
    state = {}
    lut = {k: f for k, f in isp39.LUT_FIELDS.items() if k in keys}
    if lut:
        changes = {isp39.LUT_ATTR + "/" + lut[k]: int(v) if type(v) is bool else v
                   for k, v in updates.items() if k in lut}
        if changes:
            exchange(path, [isp39.LUT_ATTR], changes)
        deadline = time.monotonic() + 1.0
        while True:
            status = read_parameters(path, [isp39.LUT_STATUS]).get(isp39.LUT_STATUS) or {}
            for key, field in lut.items():
                if compatible_value(key, status.get(field)):
                    state[key] = normalize_value(key, status[field])
            if not changes or all(state.get(k) == updates[k] for k in updates if k in lut) or time.monotonic() >= deadline:
                break
            time.sleep(.04)
    wb = {k: paths[k] for k in keys if k.startswith("wb_") and k in paths}
    if wb:
        root = "/uapi/0/awb_uapi/attr/wbGainCtrl"
        changes = {root + wb[k][len(isp39.WB):]: isp39.native(k, v) for k, v in updates.items() if k in wb}
        raw = (exchange(path, [root], changes) if changes else read_parameters(path, [root])).get(root)
        for k, field in wb.items():
            value = isp39.desktop(k, optional_value(raw, field[len(isp39.WB):]))
            if compatible_value(k, value):
                state[k] = normalize_value(k, value)
    cp = {k: paths[k] for k in keys if k in (*COLORS, "enable") and k in paths}
    if cp:
        attr = "/uapi/0/cp_uapi/attr"
        info = "/uapi/0/cp_uapi/info"
        raw = read_parameters(path, [attr]).get(attr)
        branch = {"RK_AIQ_OP_MODE_MANUAL": "stMan", "RK_AIQ_OP_MODE_AUTO": "stAuto"}.get(optional_value(raw, "/opMode"))
        fields = {k: field[3:] for k, field in cp.items() if k == "enable" or field.startswith(f"/cp/{branch}/")}
        if updates.keys() & (cp.keys() - fields.keys()):
            raise ValueError("色彩处理模式与 IQ 基线不同，请重新选择与板卡匹配的文件")
        changes = {attr + fields[k]: int(v) for k, v in updates.items() if k in fields}
        if changes:
            raw = exchange(path, [attr], changes).get(attr)
        for k, field in fields.items():
            value = optional_value(raw, field)
            if compatible_value(k, value):
                state[k] = normalize_value(k, value)
        if changes and raw and not raw.get("bypass"):
            deadline = time.monotonic() + 1.0
            while True:
                actual = read_parameters(path, [info]).get(info)
                expected = {k: v for k, v in updates.items() if k in fields and (k == "enable" or raw.get("en"))}
                if all(matches(optional_value(actual, "/en" if k == "enable" else "/stMan/sta/" + k), v)
                       for k, v in expected.items()):
                    break
                if time.monotonic() >= deadline:
                    raise OSError("色彩处理配置已写入，但运行状态尚未确认。请刷新后核对画面")
                time.sleep(0.04)
    confirm_updates(state, updates, edited)
    return state


def isp39_auto_exposure(path, keys, mode, updates=None, *, restoring=False):
    frames = EXPOSURE_FRAMES.get(mode)
    fields = {k: v for k, v in isp39.AE_AUTO.items() if k in keys}
    for key, applicable in (("ae_ev", frames == 1), ("hdr_ev", frames in (2, 3))):
        if not applicable:
            fields.pop(key, None)
    if not fields:
        return {}
    root = "/uapi/0/ae_uapi/attr"
    updates = updates or {}
    if not updates.keys() <= fields.keys():
        raise ValueError("当前工作模式与曝光补偿分支不符，请刷新")
    if updates and not restoring:
        op = isp39.EXP_ATTR + "/commCtrl/sw_aeT_opt_mode"
        if read_parameters(path, [op]).get(op) != "RK_AIQ_OP_MODE_AUTO":
            raise ValueError("请切换到自动曝光后调整曝光补偿或防频闪")
    writes = {root + fields[k]: int(v) if isinstance(v, bool) else isp39.native(k, v) for k, v in updates.items()}
    data = (exchange(path, [root], writes) if writes else read_parameters(path, [root])).get(root)
    state = {}
    for key, field in fields.items():
        value = isp39.desktop(key, optional_value(data, field))
        if compatible_value(key, value):
            state[key] = normalize_value(key, value)
    return state


def read_live(path, available, calibration, *, runtime=True):
    modern = calibration.scene_key == "scene_isp39"
    state = isp39_parameters(path, available, calibration) if modern else iq_parameters(path, {}, available)
    if "gray" in available:
        try:
            state["gray"] = gray_mode(path)
        except READ_ERRORS:
            pass
    ae, ranges, mode, current = ae_parameters(path, {}, available, modern=modern) if available & AE_CONTROLS.keys() else ({}, {}, None, {})
    if mode is None and available & {"ae_ev", "hdr_ev"}:
        mode = optional_value(read_parameters(path, [WORK_MODE]).get(WORK_MODE), "/mode")
    state.update(ae)
    if modern:
        state.update(isp39_auto_exposure(path, available, mode))
    state.update(calibration.read(path, available, read_parameters))
    reply = {"state": state, "ranges": ranges, "work_mode": mode, "actual_exposure": current, "full_state": True}
    if runtime:
        reply["runtime"] = runtime_context(path, available) if calibration.scene_key == "scene_isp30" else {}
        if "iso" in current:
            reply["runtime"]["iso"] = current["iso"]
        if modern and any(t.topic == "lut3d" for t in calibration.tables.values()):
            status = read_parameters(path, [isp39.LUT_STATUS]).get(isp39.LUT_STATUS) or {}
            detail = status.get("alut3dStatus") or {}
            reply["runtime"].update(lut_mode=status.get("opMode"), lut_enabled=status.get("en"),
                                    lut_bypass=status.get("bypass"), lut_light=detail.get("sw_lut3dC_illuUsed_name"),
                                    lut_alpha=detail.get("sw_lut3dT_alpha_val"))
    return reply


def update_live(session, updates, *, restoring=False):
    if not isinstance(updates, dict):
        raise ValueError("无效的参数请求")
    if not updates:
        reply = read_live(session.api, session.baseline.keys(), session.calibration)
        session.state = reply["state"]
        return reply
    groups, errors = {}, []
    for key, value in updates.items():
        if cell := session.calibration.cells.get(key):
            if key not in session.state or not cell[2].accepts(value):
                errors.append(f"{key} 标定值不可用或超出范围")
            else:
                groups.setdefault(cell[0], {})[key] = value
            continue
        spec = IQ_CONTROLS.get(key)
        if key not in session.state or not compatible_value(key, value) or (
                spec and spec.minimum is not None and not spec.minimum <= value <= spec.maximum):
            errors.append(f"{key} 当前不可调或超出范围")
            continue
        if session.calibration.scene_key == "scene_isp39" and key in isp39.AE_AUTO:
            group = "ae_auto"
        else:
            group = "ae" if key in AE_CONTROLS else "gray" if key == "gray" else IQ_PATHS[key].split("/", 2)[1]
        groups.setdefault(group, {})[key] = value
    reply = {"state": {}}
    for group, changes in groups.items():
        try:
            if group in session.calibration.tables:
                state = update_calibration(session, group, changes)
            elif group == "ae":
                state, ranges, mode, current = ae_parameters(
                    session.api, changes, session.baseline.keys(), session.edited, restoring=restoring,
                    modern=session.calibration.scene_key == "scene_isp39", before_write=session.remember_write)
                reply.update(ranges=ranges, work_mode=mode, actual_exposure=current)
                for key in AE_CONTROLS:
                    session.state.pop(key, None)
            elif group == "ae_auto":
                mode = optional_value(read_parameters(session.api, [WORK_MODE]).get(WORK_MODE), "/mode")
                session.remember_write(changes)
                state = isp39_auto_exposure(session.api, changes, mode, changes, restoring=restoring)
                confirm_updates(state, changes, session.edited)
            elif session.calibration.scene_key == "scene_isp39":
                session.remember_write(changes)
                state = isp39_parameters(session.api, changes.keys(), session.calibration, changes, session.edited)
            elif group == "gray":
                session.remember_write(changes)
                request(session.api, GRAY_SET, U32.pack(changes["gray"]))
                state = {"gray": gray_mode(session.api)}
                confirm_updates(state, changes, session.edited)
            else:
                if "dehaze_filter" in changes or "enhance" in changes:
                    changes = changes.copy()
                    if changes.get("dehaze_filter") and changes.get("enhance") and not restoring:
                        raise ValueError("去雾与增强不能同时启用")
                    for key, other in (("dehaze_filter", "enhance"), ("enhance", "dehaze_filter")):
                        if changes.get(key) and not restoring:
                            if other not in session.state:
                                raise ValueError("无法确认互斥子功能状态")
                            changes[other] = False
                if "ae_ev" in changes or "hdr_ev" in changes:
                    work = read_parameters(session.api, [WORK_MODE]).get(WORK_MODE)
                    frames = EXPOSURE_FRAMES.get(optional_value(work, "/mode"))
                    if not restoring and (not frames or ("ae_ev" in changes) != (frames == 1)):
                        raise ValueError("当前工作模式与补偿分支不符，请刷新")
                    if not restoring:
                        ae = read_parameters(session.api, [EXPOSURE]).get(EXPOSURE)
                        if optional_value(ae, "/AecOpType") != "RK_AIQ_OP_MODE_AUTO":
                            raise ValueError("需确认自动曝光模式后调整曝光补偿")
                if "af_position" in changes:
                    if not restoring:
                        mode_path = IQ_PATHS["af_mode"]
                        af_mode = changes.get("af_mode") or read_parameters(session.api, [mode_path]).get(mode_path)
                        if af_mode != "CalibDbV2_AFMODE_FIXED":
                            raise ValueError("当前焦点未处于固定模式")
                    bounds = optical_context(session.route).get("focus_range")
                    if not bounds or not bounds[0] <= changes["af_position"] <= bounds[1]:
                        raise ValueError("未确认当前镜头支持此焦点位置")
                if not restoring and ("csm_full" in changes or changes.get("csm") == MANUAL_EXPOSURE):
                    if "csm_full" not in session.state or not changes.get("csm_full", True):
                        raise ValueError("ISP30 手动 CSM 需要启用全范围转换；有限范围请使用 CGC")
                    changes = {**changes, "csm_full": True}
                if "ldch_level" in changes:
                    limit_path = "/aldch/param/correct_level_max"
                    limits = [optional_value(session.reference, limit_path),
                              read_parameters(session.api, [limit_path]).get(limit_path)]
                    if any(number(limit) and changes["ldch_level"] > limit for limit in limits):
                        raise ValueError("等级超出当前镜头的校正上限")
                session.remember_write(changes)
                state = iq_parameters(session.api, changes, session.state.keys(), session.edited)
            reply["state"].update(state)
        except READ_ERRORS as error:
            errors.append(str(error))
    session.state.update(reply["state"])
    if errors:
        reply["warning"] = " · ".join(errors)
    return reply


def restore_initial(session, *, on_exit=False):
    initial = {k: session.initial[k] for k in session.touched} if on_exit else session.initial.copy()
    reply = restore_values(session, initial, session.touched if on_exit else None)
    if "warning" not in reply:
        session.touched.clear()
        session.checkpoint = None
        session.step_writes.clear()
    return reply


def restore_values(session, initial, last_writes=None):
    overview = read_live(session.api, session.baseline.keys(), session.calibration)
    current = overview["state"]
    session.state = current
    changes = {key: value for key, value in initial.items() if key in current and current[key] != value}
    warnings = []
    if last_writes is not None:
        # Preserve newer writes made by another controller to the same setting.
        conflicts = [k for k in changes if not matches(current[k], last_writes[k])]
        for key in conflicts:
            del changes[key]
        if conflicts:
            warnings.append("设备读数与本会话写入值不同，已保留：" + "、".join(conflicts[:12]))
    if session.calibration.scene_key == "scene_isp39" and "lut_mode" in session.initial:
        by_mode = {}
        for key in list(changes):
            cell = session.calibration.cells.get(key)
            if cell and (mode := lut_table_mode(session.calibration.tables[cell[0]])):
                by_mode.setdefault(mode, {})[key] = changes.pop(key)
        if by_mode:
            initial.setdefault("lut_mode", current["lut_mode"])
            changes["lut_mode"] = initial["lut_mode"]
            for mode, cells in by_mode.items():
                if session.state.get("lut_mode") != mode:
                    switched = update_live(session, {"lut_mode": mode}, restoring=True)
                    if "warning" in switched:
                        warnings.append(switched["warning"])
                        continue
                restored = update_live(session, cells, restoring=True)
                if "warning" in restored:
                    warnings.append(restored["warning"])
    if changes:
        partial = update_live(session, changes, restoring=True)
        if "warning" in partial:
            warnings.append(partial["warning"])
    reply = read_live(session.api, session.baseline.keys(), session.calibration) if changes or warnings else overview
    session.state = reply["state"].copy()
    remaining = [k for k, value in initial.items() if not matches(session.state.get(k), value)]
    if remaining:
        reply["warning"] = "未能恢复：" + "、".join(remaining[:12])
        if warnings:
            reply["warning"] += " · " + " · ".join(warnings)
    return reply


def scene_step(session, action):
    if action == "begin":
        if session.checkpoint is not None:
            raise ValueError("请先完成当前场景。")
        live = read_live(session.api, session.baseline.keys(), session.calibration)
        frame = preview.capture(session.route)
        session.state = live["state"].copy()
        session.checkpoint = dict(state=session.state.copy(), touched=session.touched.copy(),
                                  edited=session.edited.copy(), targets=session.calibration_targets.copy())
        session.step_writes.clear()
        return {**live, "frame": frame}
    checkpoint = session.checkpoint
    if checkpoint is None or action not in ("keep", "undo"):
        raise ValueError("当前没有可处理的场景。")
    reply = {}
    if action == "undo":
        missing = session.step_writes.keys() - checkpoint["state"].keys()
        if missing:
            raise ValueError("场景开始时缺少读数，无法确认撤销：" + "、".join(sorted(missing)[:12]))
        values = {key: checkpoint["state"][key] for key in session.step_writes}
        reply = restore_values(session, values, session.step_writes.copy())
        if "warning" in reply:
            return reply
        session.touched = checkpoint["touched"]
        session.edited = checkpoint["edited"]
        session.calibration_targets = checkpoint["targets"]
    session.checkpoint = None
    session.step_writes.clear()
    return reply


def lut_table_mode(sheet):
    if sheet.root.startswith("/lut3d/"):
        return MANUAL_EXPOSURE if "/stMan/" in sheet.root else "RK_AIQ_OP_MODE_AUTO"


def update_calibration(session, group, changes):
    cal = session.calibration
    sheet = cal.tables[group]
    if cal.read_paths.get(sheet.root, sheet.root) != sheet.root and (mode := lut_table_mode(sheet)):
        status = read_parameters(session.api, [isp39.LUT_STATUS]).get(isp39.LUT_STATUS) or {}
        if status.get("opMode") != mode:
            label = "手动表" if mode == MANUAL_EXPOSURE else "自动选光源"
            raise ValueError(f"请先将 3D LUT 模式切换至「{label}」，再编辑此表")
    before = cal.read(session.api, changes, read_parameters)
    if any(k not in before or not same_calibration(before[k], session.state[k]) for k in changes):
        raise ValueError("标定表的读数、索引或配置已变化，请核对刷新结果后再调节")
    if any(before[k] != value and same_calibration(before[k], value) for k, value in changes.items()):
        raise ValueError("改变量小于设备可区分的回读精度，请核对当前值并增大步长")
    root = cal.read_paths.get(sheet.root, sheet.root)
    paths = {root + cal.cells[k][1][len(sheet.root):]: v for k, v in changes.items()}
    if sheet.topic == "gamma_curve":
        current = cal.read(session.api, {f"{group}/{i}/0" for i in range(len(sheet.rows))}, read_parameters)
        curve = [changes.get(key, current.get(key)) for key in (f"{group}/{i}/0" for i in range(len(sheet.rows)))]
        if None in curve or any(a > b for a, b in zip(curve, curve[1:])):
            raise ValueError("Gamma 曲线必须从暗到亮保持单调，请核对相邻采样点")
    session.remember_write(changes)
    raw = exchange(session.api, [root], paths)
    result = {f"{group}/{r}/{c}": v for (r, c), v in sheet.read(raw.get(root)).items()}
    confirmed = {k for k, v in changes.items() if k in result and same_calibration(result[k], v)}
    session.edited.update(confirmed)
    session.calibration_targets.update({k: changes[k] for k in confirmed})
    if confirmed != changes.keys():
        raise OSError("设备未确认标定值，正在重新读取标定表")
    return {k: result[k] for k in confirmed}


def iq_scenes(iq):
    first = optional_value(iq, "/main_scene/0/sub_scene/0")
    versions = [k for k in first if k.startswith("scene_isp")] if isinstance(first, dict) else []
    if len(versions) != 1 or versions[0] not in ("scene_isp30", "scene_isp39"):
        raise ValueError("无法确定 IQ 场景版本（" + (", ".join(versions) or "缺少版本") +
                         "）。当前支持 ISP30 和 ISP39。")
    scene_key = versions[0]
    base = first[scene_key]
    if not isinstance(base, dict):
        raise ValueError("所选 IQ 文件缺少有效默认场景")
    scenes = {}
    for main_index, main in enumerate(iq["main_scene"]):
        if not isinstance(main, dict) or not isinstance(main.get("sub_scene"), list):
            continue
        for sub_index, sub in enumerate(main["sub_scene"]):
            if not isinstance(sub, dict) or not all(isinstance(item, str) and item
                                                   for item in (main.get("name"), sub.get("name"))):
                continue
            patch = sub.get(scene_key, {})
            if isinstance(patch, dict) and not any(key.startswith("scene_isp") and key != scene_key for key in sub):
                name = (main["name"], sub["name"])
                if name in scenes:
                    raise ValueError("IQ 文件含有重名场景，无法确认导出位置")
                scenes[name] = (main_index, sub_index)
    if not scenes:
        raise ValueError("所选 IQ 文件缺少可识别的场景")
    return scene_key, base, scenes


def merge_scene(base, patch):
    # RKAIQ treats later scenes as merge patches over the first scene.
    result = dict(base) if isinstance(base, dict) else {}
    for key, value in patch.items():
        if value is None:
            result.pop(key, None)
        else:
            result[key] = merge_scene(result.get(key), value) if isinstance(value, dict) else value
    return result


def scene_entry(iq, position):
    main, sub = position
    return iq["main_scene"][main]["sub_scene"][sub]


def iq_value(scene, path):
    for field in path.strip("/").split("/"):
        scene = scene[int(field) if isinstance(scene, list) else field]
    return scene


def defaults_for(scene, paths=None):
    defaults = {}
    for key, path in (IQ_PATHS if paths is None else paths).items():
        value = optional_value(scene, path)
        if paths is not None:
            value = isp39.desktop(key, value)
        if key == "gray":
            if type(value) not in (bool, int) or value not in (0, 1):
                continue
            value = GRAY_ON if value else GRAY_CPSL if optional_value(scene, CPSL) else GRAY_OFF
        elif not compatible_value(key, value):
            continue
        defaults[key] = normalize_value(key, value)
    return defaults


def replace_iq_value(patch, scene, path, value, *, exact=False):
    original = iq_value(scene, path)
    if type(original) is bool and type(value) is int and value in (0, 1):
        value = bool(value)
    elif type(value) is bool and type(original) is int:
        value = int(value)
    if not exact and type(value) is float and math.isclose(original, value, rel_tol=1e-6, abs_tol=1e-9):
        return
    if original == value:
        return
    fields = path.strip("/").split("/")
    for field in fields[:-1]:
        if isinstance(scene, list):
            field = int(field)
        scene = scene[field]
        if isinstance(patch, dict) and field not in patch:
            # JSON merge patches replace arrays as a unit, so retain other frame values.
            patch[field] = deepcopy(scene) if isinstance(scene, list) else {}
        patch = patch[field]
    field = int(fields[-1]) if isinstance(patch, list) else fields[-1]
    patch[field] = value


class ExportConflicts(ValueError):
    def __init__(self, conflicts):
        super().__init__("标定值在确认后发生变化")
        self.conflicts = conflicts


def export_choice(decisions, key, entry, conflicts):
    decision = (decisions or {}).get(key)
    if (isinstance(decision, dict) and decision.get("target") == entry["target"]
            and decision.get("live") == entry["live"] and decision.get("use") in ("target", "live")):
        return decision["use"]
    conflicts[key] = entry
    return None


def export_dependencies(session, key):
    cell = session.calibration.cells.get(key)
    if cell:
        sheet = session.calibration.tables[cell[0]]
        topic = sheet.topic
        if topic == "lut3d" and session.calibration.scene_key == "scene_isp39":
            return ("lut3d", "lut_mode")
        if topic == "dpcc":
            column = sheet.columns[int(key.rsplit("/", 1)[1])].field
            return ("dpcc", "dpcc_fast", "dpcc_" + column.split("_")[0].lower())
        if topic in ("enhance", "dehaze_filter"):
            return ("dehaze", topic)
        if topic == "csm":
            return ("csm", "csm_full")
        return (topic,)
    if key in COLORS:
        return ("enable",)
    if key in ("gamma_curve", "gamma_offset"):
        return ("gamma_enable",)
    if key in AE_FLAGS:
        return ("ae_mode",)
    if key in AE_CONTROLS and key != "ae_mode":
        return ("ae_mode", exposure_flag(key))
    if key.startswith("wb_") and key != "wb_mode":
        return ("wb_mode",) if key == "wb_manual" else ("wb_mode", "wb_manual")
    if key.startswith("dpcc_"):
        return ("dpcc",) if key == "dpcc_fast" else ("dpcc", "dpcc_fast")
    if key.startswith("af_") and key != "af_mode":
        return ("af_mode",)
    return {"dehaze_filter": ("dehaze",), "enhance": ("dehaze",), "ldch_level": ("ldch",),
            "csm": ("csm_full",),
            "csm_y": ("csm", "csm_full"), "csm_c": ("csm", "csm_full"), "cgc_limit": ("cgc",),
            "cgc_ratio": ("cgc", "cgc_limit"), "ae_flicker_hz": ("ae_flicker",)}.get(key, ())


def export_iq(session, decisions=None, evidence=None):
    if not session.edited:
        return session.iq
    if decisions is not None and not isinstance(decisions, dict):
        raise ValueError("无效的导出选择")
    requested = session.edited.copy()
    parents = {key: set(export_dependencies(session, key)) & session.baseline.keys() for key in session.edited}
    for deps in parents.values():
        requested.update(deps)
    if requested & {"dehaze_filter", "enhance"}:
        requested.update({"dehaze_filter", "enhance"} & session.baseline.keys())
    if requested & AE_CONTROLS.keys():
        requested.update(AE_CONTROLS.keys() & session.baseline.keys())
    live = read_live(session.api, requested, session.calibration, runtime=False)
    state = live["state"]
    if missing := session.edited - state.keys():
        raise ValueError("保存前无法确认以下已修改参数：" + "、".join(sorted(missing)))
    conflicts = {}
    for key, target in session.calibration_targets.items():
        live_value = state[key]
        if same_calibration(live_value, target):
            state[key] = target
            continue
        sheet_key, row, col = key.split("/")
        sheet = session.calibration.tables[sheet_key]
        entry = {"name": f"{sheet.name} · {sheet.labels[int(row)]} · {sheet.columns[int(col)].label}",
                 "target": target, "live": live_value}
        choice = export_choice(decisions, key, entry, conflicts)
        if choice:
            state[key] = entry[choice]
    changed = {key for key in session.edited
               if not (same_calibration if key in session.calibration.cells else matches)(
                   state[key], session.initial.get(key, session.baseline[key]))}
    # If the export scene has different parents, retain its preset or explicitly
    # reproduce the live settings. Never alter the running camera to resolve an export.
    entered_manual = "ae_mode" in changed and state["ae_mode"] == MANUAL_EXPOSURE
    if entered_manual:
        changed.update(k for k in live["ranges"] if k in session.edited and state.get(exposure_flag(k)))
    if "csm" in changed and state["csm"] == MANUAL_EXPOSURE and state.get("csm_full"):
        changed.add("csm_full")
    required = {p for key in changed for p in parents.get(key, ())}
    if entered_manual:
        required.update(AE_FLAGS.keys() & state.keys())
    required -= changed
    for key in sorted(required):
        if key not in state:
            raise ValueError(f"无法核对导出依赖：{PARAMETERS[key].label}")
        base = session.baseline[key]
        if matches(state[key], base):
            continue
        entry = {"name": PARAMETERS[key].label, "target": base, "live": state[key],
                 "labels": ["沿用导出场景", "采用板端设置"]}
        choice = export_choice(decisions, "dependency/"+key, entry, conflicts)
        if choice == "live":
            changed.add(key)
    if conflicts:
        raise ExportConflicts(conflicts)
    if not changed:
        return session.iq

    iq = deepcopy(session.iq)
    scene = session.reference
    patch = scene_entry(iq, session.scene_index).setdefault(session.calibration.scene_key, {})
    for key, other in (("dehaze_filter", "enhance"), ("enhance", "dehaze_filter")):
        if key in changed and state[key] and state.get(other) is False:
            changed.add(other)
    for key in changed:
        value = state[key]
        if key in session.calibration.cells:
            replace_iq_value(patch, scene, session.calibration.cells[key][1], value, exact=True)
            continue
        if key == "gray":
            if value != GRAY_ON and bool(optional_value(scene, CPSL)) != (value == GRAY_CPSL):
                raise ValueError("当前灰度模式与 IQ 的补光配置冲突，无法原样保存")
            value = value == GRAY_ON
        elif key in AE_CONTROLS and AE_CONTROLS[key].step:
            value /= AE_CONTROLS[key].scale
        if session.calibration.scene_key == "scene_isp39":
            replace_iq_value(patch, scene, session.calibration.control_paths[key], isp39.native(key, value))
        else:
            replace_iq_value(patch, scene, IQ_PATHS[key], value)
    if evidence is not None:
        evidence["written"] = sorted(changed)
        evidence["checks"] = sorted(changed | required)
        evidence["observed"] = {k: live["state"][k] for k in changed}
        evidence["different_conditions"] = any(k not in changed and not matches(state[k], session.baseline[k])
                                               for k in required) or any(
            key in session.calibration_targets and item.get("use") == "target" for key, item in (decisions or {}).items())
    return iq


def list_nodes():
    return [{key: route[key] for key in ("video", "media", "sensor")} for route in discover()]


def verify_loaded(session, digest, keys, expected_mode):
    if session.wrote:
        raise ValueError("请在加载导出 IQ 后重新连接，并在调参之前验收。")
    files = iq_files()
    loaded = loaded_iq(session.route, session.pid, files.values())
    if loaded is None:
        raise ValueError("3A 启动日志未能确认已加载的 IQ。")
    info = profile_context(session.route, session.pid)
    if loaded.stat().st_ctime >= info.get("service_started", 0) - 1:
        raise ValueError("IQ 文件时间无法确认为早于本次 3A 启动，请重新加载后再验收。")
    if hashlib.sha256(loaded.read_bytes()).hexdigest() != digest:
        raise ValueError("当前 3A 加载文件与导出 JSON 的 SHA-256 不一致。")
    if not isinstance(keys, list) or not keys or any(not isinstance(k, str) or k not in session.baseline for k in keys):
        raise ValueError("没有可核对的导出参数，或当前 IQ 场景与记录不同。")
    if expected_mode is None or optional_value(read_parameters(session.api, [WORK_MODE]).get(WORK_MODE), "/mode") != expected_mode:
        raise ValueError("当前线性或 HDR 模式与导出记录不同，或无法确认。")
    live = read_live(session.api, set(keys), session.calibration, runtime=False)
    different = [k for k in keys if not matches(live["state"].get(k), session.baseline[k])]
    if different:
        raise ValueError("启动回读未通过：" + "、".join(different[:12]))
    return {"frame": preview.capture(session.route), "checked": len(keys)}


def select_node(video, media, sensor, filename, scene_name=None, scene_lookup=False):
    route = next((route for route in discover() if route["video"] == video), None)
    if route is None or (route["media"], route["sensor"]) != (media, sensor):
        raise ValueError("所选 ISP 节点或 sensor 已变化，请重新扫描")
    if not route["sensor"]:
        raise ValueError("所选 ISP 没有唯一的已启用 sensor 输入，请检查板卡的 Media 链路")
    files = iq_files()
    if filename is None:
        return iq_choices(route, files), None
    iq_file = files.get(filename)
    if iq_file is None:
        raise ValueError("IQ 文件已变化，请重新扫描并选择")
    iq_bytes = iq_file.read_bytes()
    iq = json.loads(iq_bytes.decode("utf-8-sig"))
    scene_key, base, scenes = iq_scenes(iq)
    hw = isp_version(route)
    if hw is not None and scene_key != f"scene_isp{hw}":
        raise ValueError(f"所选节点是 ISP{hw}，IQ 是 {scene_key.removeprefix('scene_').upper()}，请重选 IQ 文件")
    if scene_lookup:
        return {"iq_scenes": list(scenes)}, None
    if scene_name is not None and (not isinstance(scene_name, list) or not all(isinstance(name, str) for name in scene_name)):
        raise ValueError("无效的 IQ 场景")
    if scene_name is None:
        # Older desktops open normal/day without an explicit scene selection.
        scene = ("normal", "day") if ("normal", "day") in scenes else next(iter(scenes))
    else:
        scene = tuple(scene_name)
    if scene not in scenes:
        raise ValueError("IQ 场景已变化，请重新选择")
    position = scenes[scene]
    patch = scene_entry(iq, position).get(scene_key, {})
    reference = base if patch is base else merge_scene(base, patch)
    modern = scene_key == "scene_isp39"
    paths = isp39.paths_for(reference) if modern else None
    defaults = defaults_for(reference, paths)
    calibration = Calibration(reference, scene_key, iso_axis=optional_value(iq, "/sensor_calib/iso_list"), control_paths=paths)
    defaults.update(calibration.defaults)
    if not defaults:
        raise ValueError(" ".join(calibration.lut_issues) or f"{iq_file.name} 没有面板支持的参数")
    servers = server_handles()
    pid = owner(route, servers)
    loaded = loaded_iq(route, pid, files.values())
    reply = {"state": {}, "defaults": defaults, "calibration": calibration.metadata(),
             "scene_key": scene_key, "lut_issues": calibration.lut_issues,
             "iq_file": filename, "loaded_iq": iq_name(loaded),
             "iq_scene": " / ".join(scene), "sensor": route["sensor"],
             "video": route["video"], "media": route["media"]}
    if not pid or route["camera_id"] is None:
        return {**reply, "offline": "所选节点没有可确认的 RKAIQ 3A 会话"}, None

    path = f'/tmp/UNIX.domain{route["camera_id"]}'
    listener = listener_for(route, path, servers[pid])
    if not listener or not os.path.lexists(path):
        return {**reply, "offline": "所选 sensor 的调参 socket 不可用"}, None

    optics = optical_context(route, focus=not modern)
    if "focus_range" not in optics:
        defaults.pop("af_position", None)
    reply["optics"] = optics
    reply["profile"] = {**profile_context(route, pid), "isp": hw,
                        "base_sha256": hashlib.sha256(iq_bytes).hexdigest(),
                        "loaded_selection": loaded == iq_file}
    api = SessionSocket(path) if modern else path
    try:
        live = read_live(api, defaults.keys(), calibration)
    except BaseException:
        if modern:
            api.close()
        raise
    if not live["state"]:
        if modern:
            api.close()
        return {**reply, "offline": "所选 RKAIQ 会话没有可读回的调参项"}, None
    session = TuningSession(path, iq, defaults, reference, position, pid, listener, route, live["state"].copy(), calibration, api=api)
    return {**reply, **live, "preview_issue": preview.availability(route)}, session


def same_owner(session):
    try:
        handles = process_handles(session.pid)
    except (FileNotFoundError, ProcessLookupError):
        return False
    return os.path.lexists(session.path) and session.listener == listener_for(session.route, session.path, handles)


def finish_selection(session):
    try:
        if session.touched:
            if not same_owner(session):
                raise OSError("原 3A 会话已变化，无法核实本次调参是否恢复")
            result = restore_initial(session, on_exit=True)
            if "warning" in result:
                raise OSError(result["warning"])
    finally:
        if isinstance(session.api, SessionSocket):
            session.api.close()


def main():
    selected = None
    # Bound an abandoned SSH pipe even if TCP never delivers EOF.
    signal.alarm(75)
    try:
        while True:
            line = sys.stdin.readline()
            signal.alarm(0)
            if not line:
                break
            try:
                message = json.loads(line)
                if selected and ("select" in message or message == {"list": True}):
                    finish_selection(selected)
                    selected = None
                if message == {"ping": True}:
                    reply = {"pong": True}
                elif message == {"list": True}:
                    reply = {"nodes": list_nodes()}
                elif "select" in message:
                    reply, selected = select_node(message["select"], message["media"], message["sensor"],
                                                  message.get("iq_file"), message.get("iq_scene"),
                                                  message.get("scene_lookup", False))
                elif selected is None:
                    raise ValueError("请先选择 ISP 节点")
                elif not same_owner(selected):
                    reply = {"error": "所选节点的 3A 会话已变化，请重新扫描", "reselect": True}
                elif message == {"restore": True}:
                    reply = restore_initial(selected)
                elif message == {"capture": True}:
                    reply = {"frame": preview.capture(selected.route)}
                elif "scene_step" in message:
                    reply = scene_step(selected, message["scene_step"])
                elif "verify_profile" in message:
                    reply = verify_loaded(selected, message["verify_profile"], message["keys"], message["mode"])
                elif message.get("export") is True:
                    evidence = {"written": [], "checks": [], "observed": {}, "different_conditions": False}
                    iq = export_iq(selected, message.get("decisions"), evidence)
                    if not evidence["checks"]:
                        evidence["checks"] = [k for k in ("brightness", "contrast", "saturation", "wb_mode", "ae_mode")
                                              if k in selected.baseline and k in selected.state]
                    reply = {"iq": iq, **evidence}
                else:
                    reply = update_live(selected, message["set"])
            except ExportConflicts as conflict:
                reply = {"conflicts": conflict.conflicts}
            except (OSError, ValueError, TypeError, IndexError, KeyError, subprocess.TimeoutExpired) as error:
                reply = {"error": str(error)}
            signal.alarm(75)
            print(json.dumps(reply, ensure_ascii=False, separators=(",", ":")), flush=True)
            if selected and isinstance(selected.api, SessionSocket) and selected.api.connection is not None:
                if not select.select([sys.stdin], [], [], IDLE_RELEASE_SECONDS)[0]:
                    selected.api.close()
    finally:
        signal.alarm(0)
        # sshd may deliver both EOF and HUP; let an in-progress rollback finish.
        for sig in (signal.SIGHUP, signal.SIGTERM):
            signal.signal(sig, signal.SIG_IGN)
        if selected:
            finish_selection(selected)
