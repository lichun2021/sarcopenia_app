#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""V2.0 数据库、TrialRecorder 录制与单腿触地实时监测工作流测试。"""

import csv
from datetime import date
import json
from pathlib import Path
import tempfile
import unittest

import numpy as np

from assessment_database import AssessmentDatabase
from detection_wizard_ui import TrialRecorder
from mat_profile import (
    DEFAULT_MAT_PROFILE,
    FACING_AWAY_CHAIR,
    inverse_remap_jqgy_yl_295,
    synthesize_foot_frame,
)


class FakeMatDevice:
    connection_generation = 1

    def __init__(self):
        self.pair_dropped = {}
        self.listener = None

    def set_frame_listener(self, listener):
        self.listener = listener

    def is_connected(self):
        return True

    def emit_spatial(self, start_t, idx, spatial_2d, fps=45.0):
        # spatial_2d 为横向(1650×900)标准视图，先逆转回硬件原始轴向(rows=1650mm)再做逆重映射
        hw = np.rot90(spatial_2d, k=1).copy() if DEFAULT_MAT_PROFILE.long_edge_axis == "rows" else spatial_2d
        raw = inverse_remap_jqgy_yl_295(hw)
        self.listener({
            "captured_monotonic": start_t + idx / fps,
            "connection_generation": self.connection_generation,
            "timestamp": "10:00:00.000",
            "data": raw,
        })


class DesktopWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.db = AssessmentDatabase(str(self.root / "workflow.db"))
        self.device = FakeMatDevice()

    def test_database_patient_pages_mat_config_and_11_trial_plan(self):
        self.assertTrue(self.db.save_mat_config("COM5", rotation_deg=180, is_simulated=False))
        cfg = self.db.get_mat_config()
        self.assertEqual((cfg["port"], cfg["rotation_deg"], cfg["is_simulated"]), ("COM5", 180, False))
        # 遗留 90° 自动归一化回 0° 横向标准方向
        self.assertTrue(self.db.save_mat_config("COM5", rotation_deg=90, is_simulated=False))
        self.assertEqual(self.db.get_mat_config()["rotation_deg"], 0)

        pids = [self.db.add_patient(f"患者{i}", "男", 65 + i) for i in range(3)]
        rows, total, page = self.db.get_patient_page("", page=2, page_size=2)
        self.assertEqual((len(rows), total, page), (1, 3, 2))

        sid1 = self.db.create_assessment_session(pids[0], "首评")
        trials = self.db.get_session_trials(sid1)
        self.assertEqual(len(trials), 6)
        self.assertEqual(
            [(t["action_code"], t["side"], t["trial_index"]) for t in trials],
            [
                ("QUIET_STAND", "BOTH", 1),
                ("SIT_TO_STAND", "BOTH", 1),
                ("HEEL_RAISE", "BOTH", 1),
                ("SINGLE_LEG", "LEFT", 1),
                ("SINGLE_LEG", "RIGHT", 1),
                ("STEPPING", "BOTH", 1),
            ],
        )

        today_sessions = self.db.get_sessions_on_date(date.today())
        self.assertEqual(today_sessions[0]["id"], sid1)

    def test_trial_recorder_saves_csv_meta_and_detects_single_leg_touchdown(self):
        csv_path = self.root / "sls_left.csv"
        dev_info = {"spec_id": DEFAULT_MAT_PROFILE.spec_id, "rotation_deg": DEFAULT_MAT_PROFILE.default_rotation_deg}
        trial_meta = {
            "action_code": "SINGLE_LEG",
            "trial_index": 1,
            "side": "LEFT",
            "support_mode": "NONE",
            "facing": FACING_AWAY_CHAIR,
        }
        both_frame = synthesize_foot_frame(95, 100, 95, 100, FACING_AWAY_CHAIR)
        left_only = synthesize_foot_frame(180, 195, 0, 0, FACING_AWAY_CHAIR)
        base_load = float(both_frame.sum())

        rec = TrialRecorder(csv_path, self.device, dev_info, trial_meta, baseline_load=base_load)
        rec.start()
        idx = 0
        for _ in range(15):
            self.device.emit_spatial(rec.started_monotonic, idx, both_frame)
            idx += 1
        for _ in range(90):  # 2 秒单腿保持
            self.device.emit_spatial(rec.started_monotonic, idx, left_only)
            idx += 1
        for _ in range(15):  # 对侧脚触地
            self.device.emit_spatial(rec.started_monotonic, idx, both_frame)
            idx += 1

        rec.stop(complete=True)
        self.assertTrue(rec.done.wait(5))
        self.assertIsNone(rec.error)
        self.assertEqual(rec.rows, 120)
        snap = rec.get_live_snapshot()
        self.assertFalse(snap["sls_lifted"])  # 触地后恢复双足状态，允许再次抬脚，不中断采集
        self.assertTrue(snap["sls_auto_touchdown"])
        self.assertEqual(snap["sls_touchdowns"], 1)
        self.assertGreater(snap["sls_best_hold_sec"], 1.5)

        self.assertTrue(csv_path.is_file())
        self.assertTrue(csv_path.with_suffix(".meta.json").is_file())
        with csv_path.open(encoding="utf-8", newline="") as f:
            rows = list(csv.DictReader(f))
        self.assertEqual(len(rows), 120)
        meta = json.loads(csv_path.with_suffix(".meta.json").read_text(encoding="utf-8"))
        self.assertEqual(meta["model_code"], "JQGY-YL-295")
        self.assertEqual(meta["side"], "LEFT")
        self.assertAlmostEqual(meta["row_span_mm"], 900.0)
        self.assertAlmostEqual(meta["col_span_mm"], 1650.0)
        self.assertAlmostEqual(meta["row_pitch_mm"], 900.0 / 32.0)
        self.assertAlmostEqual(meta["col_pitch_mm"], 1650.0 / 32.0)
        self.assertEqual(meta["storage_order"], "row_major_landscape")

    def test_generation_change_rejects_commit(self):
        csv_path = self.root / "aborted.csv"
        rec = TrialRecorder(
            csv_path, self.device,
            {"spec_id": DEFAULT_MAT_PROFILE.spec_id, "rotation_deg": 0},
            {"action_code": "QUIET_STAND", "facing": FACING_AWAY_CHAIR},
        )
        rec.start()
        self.device.connection_generation += 1
        self.device.emit_spatial(rec.started_monotonic, 0, synthesize_foot_frame(95, 100, 95, 100))
        rec.stop(complete=True)
        self.assertTrue(rec.done.wait(5))
        self.assertTrue(rec.error)
        self.assertFalse(csv_path.exists())

    def test_detection_wizard_dialog_opens_cleanly_without_tkinter_error(self):
        import time
        import tkinter as tk
        from unittest.mock import patch
        from detection_wizard_ui import DetectionWizardDialog
        from mat_profile import FACING_WALL

        pid = self.db.add_patient("测试患者", "男", 68)
        sid = self.db.create_assessment_session(pid, "首次测试")
        pat = self.db.get_patient_by_id(pid)
        ses = self.db.get_session_by_id(sid)

        root = tk.Tk()
        root.withdraw()
        self.addCleanup(root.destroy)
        checked = {"diagrams": 0, "error": None}
        orig_create = DetectionWizardDialog.create_ui

        def hooked_create(wiz):
            orig_create(wiz)

            def verify_and_close():
                try:
                    wiz.dialog.update()
                    dw = wiz.dialog.winfo_width()
                    dh = wiz.dialog.winfo_height()
                    rx0, ry0 = wiz.dialog.winfo_rootx(), wiz.dialog.winfo_rooty()
                    # 已移除红色急停按钮、180° 翻转按钮与热力图中心 COP 蓝点
                    self.assertFalse(hasattr(wiz, "abort_btn"))
                    self.assertFalse(hasattr(wiz, "hm_flip_btn"))
                    self.assertFalse(hasattr(wiz.live_heatmap, "_cop_inner_id"))

                    # 严格断言：采集状态提示、时间行、进度条、质检栏、热力图、站姿图示与底部按钮均绝不被裁切
                    for w in (
                        wiz.status_label,
                        wiz.elapsed_label,
                        wiz.remaining_label,
                        wiz.live_load_label,
                        wiz.time_progress,
                        wiz.data_info_label,
                        wiz.live_heatmap.canvas,
                        wiz.hm_smooth_btn,
                        wiz.stance_canvas,
                        wiz.facing_short_rb,
                        wiz.facing_wall_rb,
                        wiz.prev_btn,
                        wiz.complete_session_btn,
                        wiz.start_btn,
                    ):
                        right_edge = (w.winfo_rootx() - rx0) + w.winfo_width()
                        bottom_edge = (w.winfo_rooty() - ry0) + w.winfo_height()
                        self.assertGreater(w.winfo_height(), 4, f"控件 {w} 高度被挤压归零")
                        self.assertLessEqual(right_edge, dw, f"控件 {w} 右侧被裁切: {right_edge} > {dw}")
                        self.assertLessEqual(bottom_edge, dh, f"控件 {w} 底部被裁切: {bottom_edge} > {dh}")

                    # 验证测试期间站向单选按钮锁定不可修改，结束后恢复可用
                    wiz._set_trial_options_locked(True)
                    self.assertEqual(str(wiz.facing_short_rb.cget("state")), "disabled")
                    self.assertEqual(str(wiz.facing_wall_rb.cget("state")), "disabled")
                    wiz._set_trial_options_locked(False)
                    self.assertEqual(str(wiz.facing_short_rb.cget("state")), "normal")
                    self.assertEqual(str(wiz.facing_wall_rb.cget("state")), "normal")

                    # 验证内嵌实时热力图可高速渲染足底压力帧并切换平滑/网格模式
                    foot_frame = synthesize_foot_frame(140, 180, 130, 175)
                    t0 = time.perf_counter()
                    wiz.live_heatmap.update_data(
                        foot_frame,
                        {"max_value": 180, "sum_value": int(foot_frame.sum()), "left_ratio": 51.0, "right_ratio": 49.0, "nonzero_count": 32},
                        force=True,
                    )
                    render_ms = (time.perf_counter() - t0) * 1000.0
                    self.assertLess(render_ms, 80.0, f"内嵌热力图单帧渲染过慢: {render_ms:.1f}ms")
                    self.assertTrue(wiz.live_heatmap.is_connected)
                    wiz._toggle_wizard_smoothing()
                    self.assertFalse(wiz.live_heatmap.enable_smoothing)
                    wiz._toggle_wizard_smoothing()
                    self.assertTrue(wiz.live_heatmap.enable_smoothing)

                    exp_sw, exp_sh = wiz._stance_size
                    for idx in range(6):
                        wiz.current_idx = idx
                        wiz.update_trial_view()
                        self.assertEqual(len(wiz.stance_canvas.find_all()), 1)
                        self.assertIsNotNone(wiz._stance_photo)
                        self.assertEqual((wiz._stance_photo.width(), wiz._stance_photo.height()), (exp_sw, exp_sh))
                        wiz.facing_var.set(FACING_WALL)
                        wiz._on_facing_changed()
                        self.assertEqual(len(wiz.stance_canvas.find_all()), 1)
                        checked["diagrams"] += 1
                except BaseException as exc:
                    checked["error"] = exc
                finally:
                    wiz.dialog.destroy()

            root.after(60, verify_and_close)

        # 同时验证常规屏幕与小屏高缩放（1280×720 / 150% DPI 笔记本）下零裁切
        for mock_wa in (None, (0, 0, 1280, 680)):
            checked["diagrams"] = 0
            checked["error"] = None
            ctx_wa = (
                patch.object(DetectionWizardDialog, "_get_desktop_work_area", return_value=mock_wa)
                if mock_wa is not None else patch.object(DetectionWizardDialog, "_get_desktop_work_area", wraps=DetectionWizardDialog._get_desktop_work_area, autospec=True)
            )
            with patch.object(DetectionWizardDialog, "create_ui", hooked_create), \
                 patch("detection_wizard_ui.messagebox.showwarning"), \
                 ctx_wa:
                wiz = DetectionWizardDialog(root, pat, ses, database=self.db)
            if checked["error"] is not None:
                raise checked["error"]
            self.assertEqual(wiz.total_trials, 6)
            self.assertEqual(checked["diagrams"], 6)


if __name__ == "__main__":
    unittest.main()
