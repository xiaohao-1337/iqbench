"""Exercise ISP30 mode and enable dependencies through the board bridge."""

from copy import deepcopy
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "board"))
import rkaiq_bridge as bridge
from rkaiq_calibration import Calibration


class ExposureTests(unittest.TestCase):
    def setUp(self):
        manual = {"TimeValue": .008, "GainValue": 2., "ManualTimeEn": 0, "ManualGainEn": 0}
        auto = "RK_AIQ_OP_MODE_AUTO"
        self.attrs = {"AecOpType": auto, "stManual": {"LinearAE": manual.copy()}}
        self.info = {"LinAeInfo": {
            "MeanLuma": 75, "LinearExp": {"integration_time": .005, "analog_gain": 3.5},
            "LinAeRange": {"stExpTimeRange": {"Min": .001, "Max": .03}, "stGainRange": {"Min": 1, "Max": 16}}}}
        scene = {"ae_calib": {"CommCtrl": {"AecOpType": auto, "AecManualCtrl": {"LinearAE": manual}}}}
        iq = {"main_scene": [{"sub_scene": [{"scene_isp30": scene}]}]}
        self.mode = "RK_AIQ_WORKING_MODE_NORMAL"
        self.enterContext(patch.object(bridge, "exchange", side_effect=self.device))
        defaults, cal = bridge.defaults_for(scene), Calibration(scene)
        opened = bridge.read_live("", defaults.keys(), cal)
        self.session = bridge.TuningSession("", iq, defaults, scene, (0, 0), "", "", {}, opened["state"], cal)

    def device(self, _, reads, changes=None):
        for path, v in (changes or {}).items():
            fields = path.removeprefix(bridge.EXPOSURE + "/").split("/")
            parent = self.attrs
            for part in fields[:-1]:
                parent = parent[part]
            parent[fields[-1]] = v
        nodes = {bridge.EXPOSURE: self.attrs, bridge.EXPOSURE_INFO: self.info,
                 bridge.WORK_MODE: {"mode": self.mode}}
        return {p: deepcopy(nodes[p]) for p in reads}

    def test_independent_flags_export_and_restore(self):
        session = self.session
        written = bridge.update_live(session, {"ae_mode": bridge.MANUAL_EXPOSURE, "ae_fix_time": True})
        self.assertNotIn("warning", written)
        self.assertEqual(written["actual_exposure"]["ae_gain"], 3.5)
        self.assertEqual(written["state"]["ae_time"], 5)
        self.assertFalse(written["state"]["ae_fix_gain"])
        self.assertIn("warning", bridge.update_live(session, {"ae_gain": 7}))
        exported = bridge.export_iq(session)["main_scene"][0]["sub_scene"][0]["scene_isp30"]
        manual = bridge.iq_value(exported, bridge.AE_MANUAL + "/LinearAE")
        self.assertEqual((manual["TimeValue"], manual["ManualTimeEn"], manual["ManualGainEn"]), (.005, 1, 0))
        restored = bridge.restore_initial(session)
        self.assertNotIn("warning", restored)
        self.assertEqual(restored["state"], session.initial)
        self.assertEqual(bridge.export_iq(session), session.iq)

    def test_disabling_and_reenabling_only_seeds_selected_component(self):
        bridge.update_live(self.session, {"ae_mode": bridge.MANUAL_EXPOSURE})
        bridge.update_live(self.session, {"ae_fix_gain": True, "ae_gain": 5})
        state = bridge.update_live(self.session, {"ae_fix_time": True})["state"]
        self.assertEqual((state["ae_time"], state["ae_gain"]), (5, 5))
        bridge.update_live(self.session, {"ae_fix_gain": False})
        self.assertAlmostEqual(self.attrs["stManual"]["LinearAE"]["TimeValue"], .005)

    def test_read_only_results_never_fall_back_to_manual_preset(self):
        del self.info["LinAeInfo"]["LinearExp"]
        result = bridge.read_live("", self.session.baseline.keys(), self.session.calibration)
        self.assertEqual(result["actual_exposure"], {"mean_luma": 75})
        self.assertEqual(result["state"]["ae_time"], 8)


class ModuleTests(unittest.TestCase):
    def test_mutually_exclusive_dehaze_update_and_export(self):
        scene = {"adehaze_calib_v11": {"DehazeTuningPara": {
            "Enable": 1, "dehaze_setting": {"en": 0}, "enhance_setting": {"en": 1}}}}
        live = deepcopy(scene)
        def device(_, reads, changes=None):
            for path, value in (changes or {}).items():
                parent, leaf = path.rsplit("/", 1)
                bridge.iq_value(live, parent)[leaf] = value
            return {p: deepcopy(bridge.iq_value(live, p)) for p in reads}

        defaults = bridge.defaults_for(scene)
        session = bridge.TuningSession("", {"main_scene": [{"sub_scene": [{"scene_isp30": scene}]}]},
                                       defaults, scene, (0, 0), "", "", {}, defaults.copy(), Calibration(scene))
        with patch.object(bridge, "exchange", side_effect=device):
            result = bridge.update_live(session, {"dehaze_filter": True})
            self.assertEqual(result["state"], {"dehaze_filter": True, "enhance": False})
            result = bridge.update_live(session, {"dehaze_filter": True, "enhance": True})
            self.assertIn("warning", result)
            iq = bridge.export_iq(session)["main_scene"][0]["sub_scene"][0]["scene_isp30"]
            self.assertEqual(bridge.iq_value(iq, bridge.IQ_PATHS["enhance"]), 0)

    def test_export_scene_enable_difference_can_be_preserved_or_reproduced(self):
        scene = {"cproc": {"param": {"enable": 0, "brightness": 128}}}
        defaults = bridge.defaults_for(scene)
        session = bridge.TuningSession("", {"main_scene": [{"sub_scene": [{"scene_isp30": scene}]}]},
                                       defaults, scene, (0, 0), "", "", {},
                                       {"enable": True, "brightness": 128}, Calibration(scene))
        session.edited.add("brightness")
        device = {"state": {"enable": True, "brightness": 154}, "ranges": {}}
        def snapshot(*_, **kwargs):
            return deepcopy(device)
        with patch.object(bridge, "read_live", side_effect=snapshot):
            with self.assertRaises(bridge.ExportConflicts) as offered:
                bridge.export_iq(session)
            key = "dependency/enable"
            entry = offered.exception.conflicts[key]
            for choice, enabled in (("target", 0), ("live", 1)):
                result = bridge.export_iq(session, {key: {**entry, "use": choice}})
                self.assertEqual(result["main_scene"][0]["sub_scene"][0]["scene_isp30"]["cproc"]["param"],
                                 {"enable": enabled, "brightness": 154})

    def test_dpcc_accepts_zero_and_debayer_requires_nine_points(self):
        dpcc = {"ISO": [100], "Single_level": [0], "Double_level": [1], "Triple_level": [10]}
        table = {"ISO": list(range(9)), "sharp_strength": [4]*9, "debayer_hf_offset": [1]*9}
        scene = {"adpcc_calib": {"DpccTuningPara": {"Fast_Mode": {"Fast_Data": dpcc}}},
                 "debayer": {"param": {"array": table}}}
        cal = Calibration(scene)
        self.assertEqual([s.topic for s in cal.tables.values()], ["dpcc", "debayer"])
        self.assertEqual(cal.defaults["cal0/0/0"], 0)
        for a in table.values():
            a.pop()
        self.assertEqual([s.topic for s in Calibration(scene).tables.values()], ["dpcc"])


if __name__ == "__main__":
    unittest.main()
