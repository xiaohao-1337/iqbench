"""Keep calibrated leaf writes scoped to their scene, profile and channel."""

from copy import deepcopy
import io
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "board"))
import rkaiq_bridge as bridge
from rkaiq_calibration import Calibration


def fixture():
    data = {"ISO": [50, 100], **{c+"_Channel": [256.25, 257] for c in ("R", "Gr", "Gb", "B")}}
    return {"ablc_calib": {"BlcTuningPara": {"enable": 1, "BLC_Data": data}}}


class CalibrationTests(unittest.TestCase):
    def setUp(self):
        scene = fixture()
        self.live = deepcopy(scene)
        self.iq = {"main_scene": [{"sub_scene": [{"scene_isp30": scene}, {"name": "night"}]}]}
        self.cal = Calibration(scene)
        self.cell = "cal0/0/3"
        self.session = bridge.TuningSession("", self.iq, self.cal.defaults, scene, (0, 1), "", "", {},
                                            self.cal.defaults.copy(), self.cal)
        self.writes = []
        self.exchange = patch.object(bridge, "exchange", side_effect=self.device)
        self.exchange.start()
        self.addCleanup(self.exchange.stop)

    def device(self, _, reads, changes=None):
        for path, value in (changes or {}).items():
            parent, index = path.rsplit("/", 1)
            bridge.iq_value(self.live, parent)[int(index)] = value
            self.writes.append((path, value))
        return {p: bridge.iq_value(self.live, p) for p in reads}

    def test_inherited_scene_sparse_export_and_restore(self):
        reply = bridge.update_live(self.session, {self.cell: 257.3125})
        self.assertEqual(reply["state"][self.cell], 257.3125)
        self.assertEqual(self.writes, [("/ablc_calib/BlcTuningPara/BLC_Data/B_Channel/0", 257.3125)])
        result = bridge.export_iq(self.session)
        patch_scene = result["main_scene"][0]["sub_scene"][1]["scene_isp30"]
        self.assertEqual(patch_scene, {"ablc_calib": {"BlcTuningPara": {"BLC_Data": {"B_Channel": [257.3125, 257]}}}})
        self.assertEqual(result["main_scene"][0]["sub_scene"][0], self.iq["main_scene"][0]["sub_scene"][0])
        bridge.update_live(self.session, {self.cell: 256.25})
        self.assertEqual(bridge.export_iq(self.session), self.iq)

    def test_range_precision_and_axis_mismatch_prevent_writes(self):
        for invalid in (False, float("nan"), -1, 4096, 256.25001):
            self.assertIn("warning", bridge.update_live(self.session, {self.cell: invalid}))
        data = self.live["ablc_calib"]["BlcTuningPara"]["BLC_Data"]
        data["ISO"].reverse()
        self.assertIn("warning", bridge.update_live(self.session, {self.cell: 257}))
        self.assertNotIn(self.cell, bridge.update_live(self.session, {})["state"])
        self.assertEqual(self.writes, [])

    def test_external_change_blocks_whole_curve_batch(self):
        changes = {self.cell: 258.25, "cal0/1/3": 259}
        self.live["ablc_calib"]["BlcTuningPara"]["BLC_Data"]["B_Channel"][1] = 260
        self.assertIn("warning", bridge.update_live(self.session, changes))
        self.assertFalse(self.writes)
        self.assertFalse(self.session.edited)

    def test_export_conflicts_are_per_cell_and_revalidated(self):
        other = "cal0/1/3"
        bridge.update_live(self.session, {self.cell: 258.25, other: 259})
        data = self.live["ablc_calib"]["BlcTuningPara"]["BLC_Data"]["B_Channel"]
        data[0] = 300
        with self.assertRaises(bridge.ExportConflicts) as raised:
            bridge.export_iq(self.session)
        entry = raised.exception.conflicts[self.cell]
        self.assertEqual((entry["target"], entry["live"]), (258.25, 300))
        for use in ("target", "live"):
            decision = {self.cell: {**entry, "use": use}}
            result = bridge.export_iq(self.session, decision)
            patch_scene = result["main_scene"][0]["sub_scene"][1]["scene_isp30"]
            self.assertEqual(patch_scene["ablc_calib"]["BlcTuningPara"]["BLC_Data"]["B_Channel"],
                             [entry[use], 259])
        data[0] = 301
        with self.assertRaises(bridge.ExportConflicts):
            bridge.export_iq(self.session, decision)

    def test_profile_identity_and_shape_mismatch(self):
        profile = {"SNR_Mode": "LSNR", "Sensor_Mode": "lcg", "Tuning_ISO": [{"iso": 50, "sharp_ratio": 1.2}]}
        cal = Calibration({"sharp_v4": {"TuningPara": {"Setting": [profile]}}})
        sheet = cal.tables["cal0"]
        self.assertTrue(sheet.read(profile))
        for changed in (dict(profile, SNR_Mode="HSNR"), dict(profile, Tuning_ISO=profile["Tuning_ISO"]*2)):
            self.assertFalse(sheet.read(changed))
        self.assertFalse(Calibration({"sharp_v4": {"TuningPara": {"Setting": [{}]}}}).tables)


class LutCompatibilityTests(unittest.TestCase):
    def setUp(self):
        self.mesh = {f"hw_lut3dC_lut{ch}_val": [v]*729 for ch, v in zip("RGB", (1, 100, 3))}
        profiles = [dict(sw_lut3dC_illu_name=name, meshGain=deepcopy(self.mesh)) for name in ("D65", "A", "")]
        self.scene = {"lut3d": {"calibdb": dict(tableAll=profiles, sw_lut3dC_tblAll_len=2),
                                "tunning": {"stMan": {"dyn": {"meshGain": deepcopy(self.mesh)}}}}}
        self.iq = {"main_scene": [{"name": "normal", "sub_scene": [
            {"name": "day", "scene_isp39": self.scene}, {"name": "night"}, {"name": "other", "scene_isp30": {}}]}]}

    def test_isp39_node_selection_update_export_and_live_shape_guards(self):
        live = deepcopy(self.scene)
        writes = []

        def exchange(_, reads, changes=None):
            for path, value in (changes or {}).items():
                parent, index = path.rsplit("/", 1)
                bridge.iq_value(live, parent)[int(index)] = value
                writes.append(path)
            return {p: bridge.iq_value(live, p) for p in reads}

        route = dict(video="v", media="m", sensor="s", camera_id=0)
        with TemporaryDirectory() as folder:
            f = Path(folder)/"iq.json"
            f.write_text(json.dumps(self.iq), encoding="utf8")
            with (patch.object(bridge, "discover", return_value=[route]), patch.object(bridge, "iq_files", return_value={f.name:f}),
                  patch.object(bridge, "server_handles", return_value={"123":set()}), patch.object(bridge, "owner", return_value="123"),
                  patch.object(bridge, "loaded_iq", return_value=None), patch.object(bridge, "listener_for", return_value="sock"),
                  patch.object(bridge.os.path, "lexists", return_value=True), patch.object(bridge, "exchange", side_effect=exchange)):
                select = ("v", "m", "s", f.name)
                self.assertEqual(bridge.select_node(*select, scene_lookup=True)[0]["iq_scenes"], [("normal","day"),("normal","night")])
                with patch.object(bridge, "isp_version", return_value=30), self.assertRaisesRegex(ValueError, "ISP30"):
                    bridge.select_node(*select)
                reply, session = bridge.select_node(*select, ["normal", "night"])
                self.assertEqual(len(reply["calibration"]), 3)  # Two active illuminants and one manual mesh.
                self.assertEqual(len(reply["state"]), 3*729*3)
                self.assertEqual(reply["lut_issues"], [])
                changes = {"cal1/728/1": 2222, "cal2/0/2": 4}
                self.assertEqual(bridge.update_live(session, changes)["state"], changes)
                self.assertEqual(writes, ["/lut3d/calibdb/tableAll/1/meshGain/hw_lut3dC_lutG_val/728",
                                          "/lut3d/tunning/stMan/dyn/meshGain/hw_lut3dC_lutB_val/0"])
                exported = bridge.export_iq(session)
                night = exported["main_scene"][0]["sub_scene"][1]
                self.assertEqual(set(night), {"name", "scene_isp39"})
                self.assertEqual(bridge.merge_scene(self.scene, night["scene_isp39"]), live)
                self.assertEqual(exported["main_scene"][0]["sub_scene"][0], self.iq["main_scene"][0]["sub_scene"][0])
                live["lut3d"]["calibdb"]["sw_lut3dC_tblAll_len"] = 1
                live["lut3d"]["tunning"]["stMan"]["dyn"]["meshGain"]["hw_lut3dC_lutR_val"].pop()
                self.assertIn("warning", bridge.update_live(session, {"cal1/728/1": 1111, "cal2/0/2": 5}))
                self.assertEqual(len(writes), 2)

    def test_unknown_and_unequal_shapes_are_never_writable(self):
        for sizes in ((4913,)*3, (728,729,729), (0,)*3):
            table = {"look_up_table_"+ch: [1]*n for ch, n in zip("rgb", sizes)}
            scene = {"lut3d_calib": {"ALut3D": {"lutAll": [{"name":"N","Table":table}]}}}
            cal = Calibration(scene)
            self.assertFalse(cal.cells)
            self.assertIn("/".join(map(str, sizes)), cal.lut_issues[0])
        self.iq["main_scene"][0]["sub_scene"][0]["scene_isp42"] = {}
        with self.assertRaisesRegex(ValueError, "scene_isp42"):
            bridge.iq_scenes(self.iq)

    def test_statistics_node_reports_driver_revision_not_generation(self):
        fcntl = Mock()
        with patch.dict(sys.modules, {"fcntl": fcntl}):
            for driver, expected in ((b"rkisp_v6", 30), (b"rkisp_v10", 39), (b"other", None)):
                def query(fd, request, cap):
                    self.assertEqual(request, 0x80685600)
                    cap[:len(driver)] = driver
                fcntl.ioctl.side_effect = query
                self.assertEqual(bridge.isp_version({"stats_node": __file__}), expected)

    def test_rkaiq_legacy_and_extended_replies(self):
        self.enterContext(patch.object(bridge.socket, "AF_UNIX", 1, create=True))
        payload = b'[{"path":"/field","value":4}]'

        def frame(cmd, body, status, extended):
            note = b"device status".ljust(128, b"\0") if extended else b""
            size = len(body) + (156 if extended else 0)
            return bridge.HEADER.pack(bridge.MAGIC, cmd, status, 0, len(body), size) + note + body + bytes(4)

        for extended in (False, True):
            success = 0xff00 if extended else 0
            ack = frame(0, b"", success, True) if extended else b""
            stream = io.BytesIO(ack + frame(1, payload, success, extended))
            with patch.object(bridge.socket, "socket") as socket_factory:
                socket_factory.return_value.__enter__.return_value.recv.side_effect = stream.read
                self.assertEqual(bridge.exchange("sock", ["/field"], {"/field": 4}), {"/field": 4})
                self.assertEqual(stream.read(), b"")
        with patch.object(bridge.socket, "socket") as socket_factory:
            socket_factory.return_value.__enter__.return_value.recv.side_effect = io.BytesIO(frame(0, b"", 0xff03, True)).read
            with self.assertRaisesRegex(OSError, "device status"):
                bridge.exchange("sock", ["/field"], {"/field": 4})
