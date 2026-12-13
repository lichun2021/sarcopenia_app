#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""V2.0 数据库、TrialRecorder 录制与单腿触地实时监测工作流测试。"""

import csv
from datetime import date
import gc
import json
from pathlib import Path
import tempfile
import unittest

import numpy as np

from assessment_database import AssessmentDatabase
from assessment_protocol import (
    POP_FRAIL,
    POP_LIMITED,
    POP_POST_OP,
    POP_VITALITY,
    STATUS_NOT_APPLICABLE,
)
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

        # 1. 默认（衰弱型）生成 11 试次（静立1 + 坐站2 + 提踵2 + 单腿左/右各2 + 踏步2），单腿上限 10s
        sid1 = self.db.create_assessment_session(pids[0], "首评")
        trials = self.db.get_session_trials(sid1)
        self.assertEqual(len(trials), 11)
        self.assertEqual(
            [(t["action_code"], t["side"], t["trial_index"]) for t in trials],
            [
                ("QUIET_STAND", "BOTH", 1),
                ("SIT_TO_STAND", "BOTH", 1),
                ("SIT_TO_STAND", "BOTH", 2),
                ("HEEL_RAISE", "BOTH", 1),
                ("HEEL_RAISE", "BOTH", 2),
                ("SINGLE_LEG", "LEFT", 1),
                ("SINGLE_LEG", "RIGHT", 1),
                ("SINGLE_LEG", "LEFT", 2),
                ("SINGLE_LEG", "RIGHT", 2),
                ("STEPPING", "BOTH", 1),
                ("STEPPING", "BOTH", 2),
            ],
        )
        sls_frail = [t for t in trials if t["action_code"] == "SINGLE_LEG"]
        self.assertTrue(all(int(t["target_duration_sec"]) == 10 for t in sls_frail))

        # 2. 活力型单腿计时上限锁定为 30s（B2）
        pid_vit = self.db.add_patient("活力受试者", "男", 58, population_type=POP_VITALITY)
        sid_vit = self.db.create_assessment_session(pid_vit, "活力评估")
        sls_vit = [t for t in self.db.get_session_trials(sid_vit) if t["action_code"] == "SINGLE_LEG"]
        self.assertEqual(len(sls_vit), 4)
        self.assertTrue(all(int(t["target_duration_sec"]) == 30 for t in sls_vit))

        # 3. 功能受限型单腿默认标为不适用（8 试次，提踵1组，单腿2条占位 not_applicable）
        pid_lim = self.db.add_patient("受限受试者", "女", 80, population_type=POP_LIMITED)
        sid_lim = self.db.create_assessment_session(pid_lim, "受限评估")
        lim_trials = self.db.get_session_trials(sid_lim)
        self.assertEqual(len(lim_trials), 8)
        sls_lim = [t for t in lim_trials if t["action_code"] == "SINGLE_LEG"]
        self.assertTrue(all(t["status"] == STATUS_NOT_APPLICABLE and not t["is_applicable"] for t in sls_lim))

        # 4. 术后人群默认禁用单腿（9 试次），勾选医嘱允许完全负重后启用（11 试次）
        pid_po = self.db.add_patient(
            "术后受试者", "男", 66, population_type=POP_POST_OP,
            surgery_type="右膝置换", affected_side="RIGHT", post_op_days=30,
        )
        sid_po_default = self.db.create_assessment_session(pid_po, "术后默认")
        po_default_trials = self.db.get_session_trials(sid_po_default)
        self.assertEqual(len(po_default_trials), 9)
        self.assertTrue(all(t["status"] == STATUS_NOT_APPLICABLE for t in po_default_trials if t["action_code"] == "SINGLE_LEG"))

        sid_po_ok = self.db.create_assessment_session(pid_po, "术后医嘱允许", sls_applicable=True)
        po_ok_trials = self.db.get_session_trials(sid_po_ok)
        self.assertEqual(len(po_ok_trials), 11)
        self.assertTrue(all(t["status"] == "pending" for t in po_ok_trials if t["action_code"] == "SINGLE_LEG"))

        today_sessions = self.db.get_sessions_on_date(date.today())
        self.assertIn(sid1, [s["id"] for s in today_sessions])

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

        def _cleanup_tk():
            try:
                root.destroy()
            finally:
                gc.collect()

        self.addCleanup(_cleanup_tk)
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
                    # 已移除红色急停按钮、180° 翻转按钮、热力图视图切换按钮与中心 COP 蓝点
                    self.assertFalse(hasattr(wiz, "abort_btn"))
                    self.assertFalse(hasattr(wiz, "hm_flip_btn"))
                    self.assertFalse(hasattr(wiz, "hm_smooth_btn"))
                    self.assertFalse(hasattr(wiz.live_heatmap, "_cop_inner_id"))

                    # 严格断言：采集状态提示、时间行、进度条、质检栏、调零按钮、热力图、站姿图示与底部按钮均绝不被裁切
                    self.assertTrue(hasattr(wiz, "tare_btn"))
                    for w in (
                        wiz.status_label,
                        wiz.elapsed_label,
                        wiz.remaining_label,
                        wiz.live_load_label,
                        wiz.time_progress,
                        wiz.data_info_label,
                        wiz.tare_btn,
                        wiz.live_heatmap.canvas,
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

                    # 验证内嵌实时热力图可高速渲染足底压力帧（商业版固定高清平滑，不再暴露切换按钮）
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
                    self.assertTrue(wiz.live_heatmap.enable_smoothing)
                    self.assertFalse(hasattr(wiz, "_toggle_wizard_smoothing"))

                    exp_sw, exp_sh = wiz._stance_size
                    self.assertEqual(len(wiz.stage_badges), 5)
                    for idx in range(wiz.total_trials):
                        wiz.current_idx = idx
                        wiz.update_trial_view()
                        self.assertEqual(len(wiz.stance_canvas.find_all()), 1)
                        self.assertIsNotNone(wiz._stance_photo)
                        self.assertEqual((wiz._stance_photo.width(), wiz._stance_photo.height()), (exp_sw, exp_sh))
                        # 校验 B3 动作级动态支撑方式选项
                        code = wiz.trials[idx]["action_code"]
                        opt_texts = [
                            str(child.cget("text"))
                            for child in wiz.option_container.winfo_children()
                            if "text" in child.keys()
                        ]
                        if code == "SIT_TO_STAND":
                            self.assertIn("双手交叉胸前", opt_texts)
                        elif code in ("HEEL_RAISE", "SINGLE_LEG", "STEPPING"):
                            self.assertIn("不扶", opt_texts)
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
            self.assertEqual(wiz.total_trials, 11)
            self.assertEqual(checked["diagrams"], 11)
            del wiz
            gc.collect()

    def test_trial_recorder_tare_wrong_side_and_sts_auto_finish(self):
        """验证 N2 单腿错侧实时预警、N3 坐站 5 次实时自动结束、N6 空垫调零扣底噪。"""
        dev_info = {"spec_id": DEFAULT_MAT_PROFILE.spec_id, "rotation_deg": DEFAULT_MAT_PROFILE.default_rotation_deg}
        both_frame = synthesize_foot_frame(95, 100, 95, 100, FACING_AWAY_CHAIR)
        right_only = synthesize_foot_frame(0, 0, 180, 195, FACING_AWAY_CHAIR)
        base_load = float(both_frame.sum())

        # 1. N6 空垫调零 + N2 单腿错侧实时检测（标注 LEFT 却站在右脚）
        tare = np.zeros((32, 32), dtype=np.float32)
        tare[0, 31] = 60.0  # 模拟边缘漂移常亮坏点
        csv_ws = self.root / "sls_wrong_side.csv"
        rec_ws = TrialRecorder(
            csv_ws, self.device, dev_info,
            {"action_code": "SINGLE_LEG", "trial_index": 1, "side": "LEFT", "support_mode": "NONE", "facing": FACING_AWAY_CHAIR},
            baseline_load=base_load, hint_split_col=16, tare_matrix=tare,
        )
        rec_ws.start()
        idx = 0
        for _ in range(12):
            fr = both_frame.copy()
            fr[0, 31] = 60
            self.device.emit_spatial(rec_ws.started_monotonic, idx, fr)
            idx += 1
        for _ in range(45):  # 1s 错侧单腿站立
            fr = right_only.copy()
            fr[0, 31] = 60
            self.device.emit_spatial(rec_ws.started_monotonic, idx, fr)
            idx += 1
        rec_ws.stop(complete=True)
        self.assertTrue(rec_ws.done.wait(5))
        snap_ws = rec_ws.get_live_snapshot()
        self.assertTrue(snap_ws["sls_wrong_side"])
        meta_ws = json.loads(csv_ws.with_suffix(".meta.json").read_text(encoding="utf-8"))
        self.assertTrue(meta_ws["tare_applied"])
        # 验证写入的 CSV 帧已扣除边缘坏点 tare[0, 31]
        with csv_ws.open(encoding="utf-8", newline="") as f:
            first_row = next(csv.DictReader(f))
        mat0 = np.array(json.loads(first_row["data"]), dtype=np.int32).reshape(32, 32)
        self.assertEqual(int(mat0[0, 31]), 0)

        # 2. N3 坐站起立 5 次实时计数与自动结束（开头先站立 0.5s 应自动等待回坐后再计数）
        csv_sts = self.root / "sts_auto.csv"
        rec_sts = TrialRecorder(
            csv_sts, self.device, dev_info,
            {"action_code": "SIT_TO_STAND", "trial_index": 1, "side": "BOTH", "support_mode": "CHEST_CROSS",
             "facing": FACING_AWAY_CHAIR, "target_reps": 5},
            baseline_load=base_load,
        )
        rec_sts.start()
        sit_frame = synthesize_foot_frame(15, 18, 15, 18, FACING_AWAY_CHAIR)
        idx = 0
        # 起始站姿 -> 回坐 -> 5 次起立-回坐
        for _ in range(20):
            self.device.emit_spatial(rec_sts.started_monotonic, idx, both_frame)
            idx += 1
        for _ in range(25):
            self.device.emit_spatial(rec_sts.started_monotonic, idx, sit_frame)
            idx += 1
        for _ in range(5):
            for _ in range(28):
                self.device.emit_spatial(rec_sts.started_monotonic, idx, both_frame)
                idx += 1
            for _ in range(28):
                self.device.emit_spatial(rec_sts.started_monotonic, idx, sit_frame)
                idx += 1
        rec_sts.stop(complete=True)
        self.assertTrue(rec_sts.done.wait(5))
        snap_sts = rec_sts.get_live_snapshot()
        self.assertEqual(snap_sts["sts_live_reps"], 5)
        self.assertTrue(snap_sts["sts_auto_done"])

    def test_all_ui_dialogs_open_cleanly_and_no_float_tk_fonts(self):
        """回归测试：静态杜绝所有 Tkinter 浮点字号（防止 expected integer but got '9.5'），并实测各弹窗无异常打开。"""
        import ast
        import tkinter as tk
        from unittest.mock import patch

        from patient_manager_ui import PatientEditDialog
        from pressure_sensor_ui import PreAssessmentConfirmDialog, ProtocolGuideDialog
        from settings_dialog_ui import AssessmentSettingsDialog

        # 1. 全仓库静态 AST 扫描：禁止浮点 Tkinter 字号，且禁止调用易触发 KeyError: 'popdown' 的 grab_current()
        repo_root = Path(__file__).resolve().parent.parent
        bad_fonts = []
        bad_grabs = []
        for py_file in repo_root.glob("*.py"):
            tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
            for node in ast.walk(tree):
                if isinstance(node, ast.keyword) and node.arg == "font":
                    if isinstance(node.value, (ast.Tuple, ast.List)) and len(node.value.elts) >= 2:
                        sz = node.value.elts[1]
                        if isinstance(sz, ast.Constant) and isinstance(sz.value, float):
                            bad_fonts.append(f"{py_file.name}:{node.lineno} -> {sz.value}")
                if isinstance(node, ast.Attribute) and node.attr == "grab_current":
                    bad_grabs.append(f"{py_file.name}:{node.lineno}")
        self.assertEqual(bad_fonts, [], f"检测到非法 Tkinter 浮点字号: {bad_fonts}")
        self.assertEqual(bad_grabs, [], f"检测到易触发 Combobox popdown 异常的 grab_current 调用: {bad_grabs}")

        # 2. 真实实例化打开新建档案、协议设置、评估前确认、流程说明弹窗并验证零异常
        root = tk.Tk()
        root.withdraw()

        def _cleanup_tk():
            try:
                root.destroy()
            finally:
                gc.collect()

        self.addCleanup(_cleanup_tk)

        def _open_and_auto_close(cls, *args, check_fn=None, **kwargs):
            orig_build = cls._build_ui
            err = {"exc": None}

            def hooked_build(dlg_self):
                orig_build(dlg_self)

                def _verify_and_close():
                    try:
                        if dlg_self.dialog.winfo_exists():
                            dlg_self.dialog.update()
                            if check_fn is not None:
                                check_fn(dlg_self)
                    except BaseException as exc:
                        err["exc"] = exc
                    finally:
                        if dlg_self.dialog.winfo_exists():
                            dlg_self.dialog.destroy()

                root.after(60, _verify_and_close)

            with patch.object(cls, "_build_ui", hooked_build):
                try:
                    cls(*args, **kwargs)
                except Exception as exc:
                    err["exc"] = exc
            if err["exc"] is not None:
                raise err["exc"]

        def _assert_buttons_visible(dlg_self, *btn_names):
            dh = dlg_self.dialog.winfo_height()
            dw = dlg_self.dialog.winfo_width()
            ry0 = dlg_self.dialog.winfo_rooty()
            rx0 = dlg_self.dialog.winfo_rootx()
            for name in btn_names:
                btn = getattr(dlg_self, name)
                bh = btn.winfo_height()
                bw = btn.winfo_width()
                bottom = (btn.winfo_rooty() - ry0) + bh
                right = (btn.winfo_rootx() - rx0) + bw
                self.assertGreaterEqual(bh, 20, f"{type(dlg_self).__name__}.{name} 高度异常被挤压: {bh}")
                self.assertLessEqual(bottom, dh, f"{type(dlg_self).__name__}.{name} 底部被裁切: {bottom} > {dh}")
                self.assertLessEqual(right, dw, f"{type(dlg_self).__name__}.{name} 右侧被裁切: {right} > {dw}")

        def _check_patient_edit(dlg_self):
            # 默认分型下保存/取消按钮完整可见
            _assert_buttons_visible(dlg_self, "save_btn", "cancel_btn")
            # 切换为“术后人群”展开术后必填栏后，保存/取消按钮依然必须完整可见
            from assessment_protocol import POPULATION_LABELS
            dlg_self.pop_label_var.set(POPULATION_LABELS[POP_POST_OP])
            dlg_self._toggle_post_op_fields()
            dlg_self.dialog.update()
            self.assertTrue(dlg_self.post_op_frame.winfo_ismapped())
            _assert_buttons_visible(dlg_self, "save_btn", "cancel_btn")

        _open_and_auto_close(PatientEditDialog, root, title="新建受试者档案", check_fn=_check_patient_edit)
        _open_and_auto_close(
            AssessmentSettingsDialog, root,
            config_path=self.root / "settings.json",
            check_fn=lambda d: _assert_buttons_visible(d, "save_btn", "cancel_btn"),
        )
        _open_and_auto_close(
            PreAssessmentConfirmDialog, root,
            {"id": 1, "name": "测试患者", "gender": "男", "age": 65, "population_type": POP_POST_OP,
             "surgery_type": "右膝置换", "affected_side": "RIGHT", "post_op_days": 28},
            check_fn=lambda d: _assert_buttons_visible(d, "confirm_btn", "cancel_btn"),
        )
        _open_and_auto_close(ProtocolGuideDialog, root)

        # 3. 精确复现并防回归：患者管理窗口触发搜索防抖(280ms)后立刻关闭，后续 350ms 主循环绝不可抛 invalid command name
        from patient_manager_ui import PatientManagerDialog
        self.db.add_patient("竞态复现", "男", 66)
        tk_errors = []
        orig_report_cb = root.report_callback_exception
        root.report_callback_exception = lambda exc, val, tb: tk_errors.append(val)
        try:
            orig_pm_ui = PatientManagerDialog.create_ui

            def hooked_pm_ui(pm_self):
                orig_pm_ui(pm_self)

                def _trigger_and_close():
                    pm_self.search_var.set("竞态")
                    pm_self.on_search_change()
                    pm_self.close_dialog()

                root.after(40, _trigger_and_close)

            with patch.object(PatientManagerDialog, "create_ui", hooked_pm_ui):
                PatientManagerDialog(root, title="受试者管理", select_mode=True, database=self.db)

            # 驱动主事件循环超过 350ms，验证已取消的 280ms 定时回调与 300ms WindowManager 延迟回调均不报错
            done_wait = tk.BooleanVar(value=False)
            root.after(380, lambda: done_wait.set(True))
            root.wait_variable(done_wait)
            self.assertEqual(tk_errors, [], f"关闭弹窗后仍有残留回调报错: {tk_errors}")
        finally:
            root.report_callback_exception = orig_report_cb

        # 4. 验证全局异常钩子输出至右侧 UI 日志回调 + 控制台 + 日志文件，绝不弹出 messagebox.showerror
        import io
        from app_runtime import install_global_exception_hooks, set_runtime_ui_log_callback
        fake_stderr = io.StringIO()
        ui_logs = []
        log_file = self.root / "hook_test.log"
        try:
            with patch("sys.stderr", fake_stderr), patch("tkinter.messagebox.showerror") as mock_err:
                install_global_exception_hooks(root=root, log_path=log_file, on_log=ui_logs.append)
                try:
                    raise KeyError("popdown")
                except KeyError as exc:
                    root.report_callback_exception(type(exc), exc, exc.__traceback__)
                mock_err.assert_not_called()
                self.assertIn("KeyError: 'popdown'", fake_stderr.getvalue())
                self.assertTrue(any("KeyError" in line and "popdown" in line for line in ui_logs))
        finally:
            set_runtime_ui_log_callback(None)


if __name__ == "__main__":
    unittest.main()
