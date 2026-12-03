"""Regression cases for scene rollback, small trials and sample acceptance."""

from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "board"))
import rkaiq_bridge as bridge
from rkaiq_desktop.acceptance import check_device
from rkaiq_desktop.scenes import gamma_trial, PLANS, trial_values


class SceneTests(unittest.TestCase):
    def session(self):
        live = {"brightness": 130, "contrast": 128}
        session = bridge.TuningSession("", {}, {}, {}, (0, 0), "", "", {}, live.copy(), Mock(scene_key="scene_isp30"))
        session.initial["brightness"] = 128
        session.remember_write({"brightness": 130})
        session.edited.add("brightness")
        self.enterContext(patch.object(bridge, "read_live", side_effect=lambda *_: {"state": live.copy()}))
        self.enterContext(patch.object(bridge.preview, "capture", return_value={}))
        self.enterContext(patch.object(bridge, "update_live", side_effect=lambda _, updates, **kw: live.update(updates) or {}))
        bridge.scene_step(session, "begin")
        session.remember_write({"contrast": 129})
        session.edited.add("contrast")
        live["contrast"] = 129
        return session, live

    def test_undo_preserves_previous_step_and_exit_ownership(self):
        session, live = self.session()
        self.assertNotIn("warning", bridge.scene_step(session, "undo"))
        self.assertEqual(live, {"brightness": 130, "contrast": 128})
        self.assertEqual(session.edited, {"brightness"})
        self.assertEqual(session.touched, {"brightness": 130})
        self.assertIsNone(session.checkpoint)

    def test_undo_preserves_external_write_and_checkpoint(self):
        session, live = self.session()
        live["contrast"] = 140
        self.assertIn("warning", bridge.scene_step(session, "undo"))
        self.assertEqual(live["contrast"], 140)
        self.assertIsNotNone(session.checkpoint)

    def test_gamma_preserves_black_white_and_monotonicity(self):
        curve = [20, 500, 1200, 3000, 4000]
        for choice in (2, 3):
            result = gamma_trial(choice, {"gamma_curve": curve}, None)["gamma_curve"]
            self.assertEqual(result, sorted(result))
            self.assertEqual((result[0], result[-1]), (20, 4000))
            self.assertEqual(result[2] > curve[2], choice == 3)

    def test_sharpen_trial_uses_only_nodes_bracketing_measured_iso(self):
        sheet = dict(id="cal1", topic="sharp", axis="ISO", rows=[50, 100, 200], columns=[["力度", 0, 32, 3]])
        work = SimpleNamespace(scene_tables=[sheet], calibration=SimpleNamespace(runtime={"iso": 140}))
        state = {f"cal1/{i}/0": 1.0 for i in range(3)}
        self.assertEqual(trial_values("sharp", 1, state, work, None), {"cal1/1/0": 1.25, "cal1/2/0": 1.25})
        work.scene_tables.append(sheet)
        with self.assertRaisesRegex(ValueError, "无法唯一确定"):
            trial_values("sharp", 1, state, work, None)

    def test_sample_requires_a_distinct_instance_matching_specs_and_all_scenes(self):
        device = dict(board_id="board", service_instance="old", loaded_selection=True, base_sha256="hash",
                      sensor_model="sensor", module="module", lens="lens", isp=39, mode="linear",
                      resolution="1920x1080", iq_scene="normal / day", rkaiq_package="6")
        record = dict(device=device, sha256="hash", unit="A", usage="室外",
                      scenes={k: {"status": "已保留"} for k in PLANS["室外"]},
                      verification={"reload": {"instance": "reloaded"}, "samples": {}})
        with self.assertRaisesRegex(ValueError, "原机验收"):
            check_device(record, dict(device, service_instance="reloaded"), "B")
        sample = dict(device, board_id="board2", service_instance="new")
        self.assertTrue(check_device(record, sample, "B"))
        self.assertFalse(check_device(record, dict(device, service_instance="reloaded"), "A"))
        with self.assertRaisesRegex(ValueError, "镜头"):
            check_device(record, dict(sample, lens="other"), "B")
        record["scenes"]["day"]["status"] = "待复看"
        with self.assertRaisesRegex(ValueError, "待复看"):
            check_device(record, sample, "B")
