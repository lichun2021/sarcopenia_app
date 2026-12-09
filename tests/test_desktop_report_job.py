#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""V2.0 算法引擎、7 维度满分 100 分、双标准灵活对比与 A4 PDF 导出端到端测试。"""

import csv
import json
import math
from pathlib import Path
import tempfile
import unittest

import numpy as np

from analysis_job import run_local_session_analysis
from assessment_database import AssessmentDatabase
from assessment_engine.analyzers import analyze_quiet_stand, analyze_single_leg, analyze_sit_to_stand
from assessment_engine.body_map_svg import render_human_body_svg
from assessment_engine.pdf_report import _fallback_reportlab_pdf
from assessment_engine.preprocessor import find_left_right_split_col, frames_to_recording, load_trial_csv
from mat_profile import FACING_AWAY_CHAIR, FACING_WALL, synthesize_foot_frame


def _write_csv(path: Path, times, frames, facing: str):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(["time", "max", "timestamp", "area", "press", "data"])
        for t, mat in zip(times, frames):
            w.writerow([round(float(t), 4), int(mat.max()), "2026/12/08 10:00:00:000",
                        int(np.count_nonzero(mat > 2)), int(mat.sum()),
                        json.dumps(mat.ravel().tolist(), separators=(",", ":"))])
    path.with_suffix(".meta.json").write_text(
        json.dumps({"rows": 32, "cols": 32, "facing": facing, "mat_rotation_deg": 0, "spec_id": "jqgy_yl_295"}),
        encoding="utf-8",
    )


def _gen_quiet(fps=45.0, dur=8.0):
    n = int(fps * dur)
    return np.arange(n) / fps, [synthesize_foot_frame(95, 100, 95, 100, FACING_AWAY_CHAIR) for _ in range(n)]


def _gen_sts(reps=5, period=2.2, support=0.95, left_bias=0.50, fps=45.0):
    n = int(fps * (reps * period + 1.2))
    times = np.arange(n) / fps
    frames = []
    for t in times:
        if t < 0.5 or t > 0.5 + reps * period:
            lvl = 0.20
        else:
            ph = ((t - 0.5) % period) / period
            lvl = 0.20 + (support - 0.20) * (0.5 - 0.5 * math.cos(2 * math.pi * ph))
        lk, rk = left_bias * 2.0, (1.0 - left_bias) * 2.0
        frames.append(synthesize_foot_frame(95 * lvl * lk, 100 * lvl * lk, 95 * lvl * rk, 100 * lvl * rk, FACING_AWAY_CHAIR))
    return times, frames


def _gen_heel(reps=10, achieved=10, period=1.8, support=0.95, fps=45.0):
    n = int(fps * (reps * period + 1.6))
    times = np.arange(n) / fps
    frames = []
    for t in times:
        if t < 0.8 or t > 0.8 + reps * period:
            heel, fore = 95.0 * support, 100.0 * support
        else:
            idx = int((t - 0.8) // period)
            ph = ((t - 0.8) % period) / period
            lift = max(0.0, math.sin(math.pi * ph)) ** 1.4
            if idx < achieved:
                heel = 95.0 * support * max(0.0, 1.0 - 1.25 * lift)
                fore = (100.0 + 95.0 * min(1.0, lift)) * support
            else:
                heel = 95.0 * support * max(0.45, 1.0 - 0.55 * lift)
                fore = (100.0 + 40.0 * lift) * support
        frames.append(synthesize_foot_frame(heel, fore, heel, fore, FACING_WALL))
    return times, frames


def _gen_sls(side="LEFT", hold=10.0, support=0.95, fps=45.0):
    n = int(fps * (hold + 1.6))
    times = np.arange(n) / fps
    frames = []
    for t in times:
        if t < 0.6 or t > 0.6 + hold:
            frames.append(synthesize_foot_frame(95, 100, 95, 100, FACING_AWAY_CHAIR))
        elif side == "LEFT":
            frames.append(synthesize_foot_frame(180 * support, 195 * support, 0, 0, FACING_AWAY_CHAIR))
        else:
            frames.append(synthesize_foot_frame(0, 0, 180 * support, 195 * support, FACING_AWAY_CHAIR))
    return times, frames


def _gen_step(dur=20.0, cadence=104.0, ds_frac=0.22, support=0.95, fps=45.0):
    n = int(fps * dur)
    times = np.arange(n) / fps
    stride = 120.0 / cadence
    half_ds = 0.5 * ds_frac
    frames = []
    for t in times:
        ph = (t % stride) / stride
        l_on = ph < (0.5 + half_ds)
        r_on = ph >= 0.5 or ph < half_ds
        if l_on and r_on:
            frames.append(synthesize_foot_frame(95 * support, 100 * support, 95 * support, 100 * support, FACING_AWAY_CHAIR))
        elif l_on:
            frames.append(synthesize_foot_frame(175 * support, 185 * support, 0, 0, FACING_AWAY_CHAIR))
        else:
            frames.append(synthesize_foot_frame(0, 0, 175 * support, 185 * support, FACING_AWAY_CHAIR))
    return times, frames


class AssessmentEngineAndPdfTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.db = AssessmentDatabase(str(self.root / "test_v2.db"))
        self.pid = self.db.add_patient("李阿姨", "女", 71, height=158.0, weight=54.0)

    def _populate_session(self, name, sts_args, hr_args, sls_l, sls_r, step_args, skip_sls=False):
        sid = self.db.create_assessment_session(self.pid, name)
        sdir = self.root / f"s_{sid}"
        trials = {(t["action_code"], t["trial_index"], t["side"]): t for t in self.db.get_session_trials(sid)}

        def record(key, data_pair, facing):
            tr = trials[key]
            p = sdir / f"{key[0]}_{key[1]}_{key[2]}.csv"
            _write_csv(p, data_pair[0], data_pair[1], facing)
            self.db.update_trial(tr["id"], "completed", data_file_path=str(p),
                                 frame_count=len(data_pair[1]), duration_sec=float(data_pair[0][-1]))

        record(("QUIET_STAND", 1, "BOTH"), _gen_quiet(), FACING_AWAY_CHAIR)
        record(("SIT_TO_STAND", 1, "BOTH"), _gen_sts(**sts_args), FACING_AWAY_CHAIR)
        record(("HEEL_RAISE", 1, "BOTH"), _gen_heel(**hr_args), FACING_WALL)
        if skip_sls:
            for k in (("SINGLE_LEG", 1, "LEFT"), ("SINGLE_LEG", 1, "RIGHT")):
                self.db.update_trial(trials[k]["id"], "skipped")
        else:
            record(("SINGLE_LEG", 1, "LEFT"), _gen_sls("LEFT", hold=sls_l), FACING_AWAY_CHAIR)
            record(("SINGLE_LEG", 1, "RIGHT"), _gen_sls("RIGHT", hold=sls_r), FACING_AWAY_CHAIR)
        record(("STEPPING", 1, "BOTH"), _gen_step(**step_args), FACING_AWAY_CHAIR)
        self.db.update_session_status(sid, "completed")
        return sid

    def test_three_visits_flexible_baseline_and_pdf_export(self):
        # 第 1 次（T0）：跳过单腿站立，坐站仅做 3 次、手扶偏多
        s1 = self._populate_session(
            "首次基线", {"reps": 3, "period": 3.2, "support": 0.72},
            {"reps": 8, "achieved": 5, "support": 0.78}, 0, 0,
            {"dur": 18.0, "cadence": 86.0, "ds_frac": 0.36, "support": 0.78}, skip_sls=True,
        )
        d1, pdf1 = run_local_session_analysis(self.db, s1, output_dir=str(self.root / "reports"))
        self.assertFalse(d1["has_baseline"])
        self.assertEqual(d1["dimensions"]["static_balance"]["score"], 0.0)
        self.assertTrue(d1["body_parts"]["left_balance"]["missing"])
        self.assertEqual(d1["body_parts"]["left_balance"]["fill"], "#e0e0e0")
        self.assertGreater(d1["action_metrics"]["sit_to_stand"]["completed_reps"], 0)
        self.assertLess(d1["total_score"], 60.0)
        p1 = Path(pdf1)
        self.assertTrue(p1.is_file() and p1.read_bytes().startswith(b"%PDF-"))

        # 确认人形 SVG 含“缺失(0分)”及灰色填充
        svg1 = render_human_body_svg(d1["body_parts"], d1["total_score"])
        self.assertIn("缺失(0分)", svg1)
        self.assertIn("#e0e0e0", svg1)

        # 第 2 次：康复进步，默认对比上一次（即第 1 次）
        s2 = self._populate_session(
            "第2次复评", {"reps": 5, "period": 2.4, "support": 0.88},
            {"reps": 10, "achieved": 8, "support": 0.88}, 6.5, 6.0,
            {"dur": 25.0, "cadence": 98.0, "ds_frac": 0.28, "support": 0.88}, skip_sls=False,
        )
        d2, pdf2 = run_local_session_analysis(self.db, s2, output_dir=str(self.root / "reports"))
        self.assertTrue(d2["has_baseline"])
        self.assertEqual(d2["compared_session"]["id"], s1)
        self.assertGreater(d2["total_score"], d1["total_score"] + 20.0)
        self.assertTrue(Path(pdf2).read_bytes().startswith(b"%PDF-"))

        # 第 3 次：继续进步，默认对比上一次（第 2 次）
        s3 = self._populate_session(
            "第3次复评", {"reps": 5, "period": 1.9, "support": 0.97},
            {"reps": 10, "achieved": 10, "support": 0.97}, 16.0, 15.0,
            {"dur": 30.0, "cadence": 108.0, "ds_frac": 0.20, "support": 0.97}, skip_sls=False,
        )
        d3_prev, _ = run_local_session_analysis(self.db, s3, output_dir=str(self.root / "reports"))
        self.assertEqual(d3_prev["compared_session"]["id"], s2)
        self.assertGreater(d3_prev["total_score"], d2["total_score"])

        # 手动指定对比首次 T0（s1）
        d3_t0, pdf3_t0 = run_local_session_analysis(
            self.db, s3, compared_session_id=s1, compared_label="首次测试 T0",
            use_default_comparison=False, output_dir=str(self.root / "reports"),
        )
        self.assertEqual(d3_t0["compared_session"]["id"], s1)
        self.assertGreater(d3_t0["score_delta"], d3_prev["score_delta"])
        self.assertTrue(Path(pdf3_t0).read_bytes().startswith(b"%PDF-"))
        # 验证升级后的综合报告完整保留原有医疗报告板块并做加法（足底热力图/COP轨迹/动作波形/分项汇总/左右步态/平衡表/医学建议）
        self.assertTrue((d3_t0.get("visuals") or {}).get("plantar_heatmap_b64"))
        self.assertTrue((d3_t0.get("visuals") or {}).get("cop_trajectory_b64"))
        self.assertTrue((d3_t0.get("visuals") or {}).get("action_waveforms_b64"))
        self.assertGreaterEqual(len(d3_t0.get("trial_summary_rows") or []), 6)
        self.assertGreaterEqual(len(d3_t0.get("gait_lr_rows") or []), 5)
        self.assertGreaterEqual(len(d3_t0.get("balance_rows") or []), 4)
        self.assertTrue(d3_t0.get("medical_advice"))

        # 手动指定仅普通人标准（不对比历史）
        d3_norm, _ = run_local_session_analysis(
            self.db, s3, compared_session_id=None, use_default_comparison=False,
            output_dir=str(self.root / "reports"),
        )
        self.assertFalse(d3_norm["has_baseline"])

        # 验证 ReportLab 兜底 PDF 同样能无报错产出有效 PDF
        fb_pdf = self.root / "fallback.pdf"
        self.assertTrue(_fallback_reportlab_pdf(d3_t0, fb_pdf))
        self.assertTrue(fb_pdf.read_bytes().startswith(b"%PDF-"))

    def test_off_center_and_narrow_stance_physical_mm_splitting(self):
        # 1. 面朝 1650mm 长边墙时，整体向右站偏 +7 列（两脚均落在第 16 列中线右侧，约 20 列和 26 列）
        wall_shifted = [
            synthesize_foot_frame(95, 100, 95, 100, FACING_WALL, cop_shift=(0.0, 7.0))
            for _ in range(15)
        ]
        rec_wall = frames_to_recording(np.arange(15) / 45.0, wall_shifted, facing=FACING_WALL)
        self.assertAlmostEqual(rec_wall.fwd_pitch_mm, 900.0 / 32.0)
        self.assertAlmostEqual(rec_wall.lr_pitch_mm, 1650.0 / 32.0)
        qm_wall = analyze_quiet_stand(rec_wall)
        self.assertGreaterEqual(qm_wall["split_col"], 22)
        self.assertAlmostEqual(qm_wall["left_ratio"], 50.0, delta=3.5)

        # 2. 面朝 900mm 短边时，整体向左站偏 -5 列（两脚偏离中线）
        away_shifted = [
            synthesize_foot_frame(95, 100, 95, 100, FACING_AWAY_CHAIR, cop_shift=(0.0, -5.0))
            for _ in range(15)
        ]
        rec_away = frames_to_recording(np.arange(15) / 45.0, away_shifted, facing=FACING_AWAY_CHAIR)
        self.assertAlmostEqual(rec_away.fwd_pitch_mm, 1650.0 / 32.0)
        self.assertAlmostEqual(rec_away.lr_pitch_mm, 900.0 / 32.0)
        qm_away = analyze_quiet_stand(rec_away)
        self.assertLessEqual(qm_away["split_col"], 13)
        self.assertAlmostEqual(qm_away["left_ratio"], 50.0, delta=3.5)

        # 3. 单腿站立（单峰）不可将单脚误劈为两半，必须回退到同朝向 hint_split_col
        one_foot = [
            synthesize_foot_frame(180, 195, 0, 0, FACING_AWAY_CHAIR, cop_shift=(0.0, -5.0))
            for _ in range(15)
        ]
        rec_sls = frames_to_recording(np.arange(15) / 45.0, one_foot, facing=FACING_AWAY_CHAIR)
        split_sls = find_left_right_split_col(
            rec_sls.frames_body, hint_split_col=qm_away["split_col"], lr_pitch_mm=rec_sls.lr_pitch_mm
        )
        self.assertEqual(split_sls, qm_away["split_col"])

        # 4. 验证 .meta.json 显式写入 row_pitch_mm / col_pitch_mm 时 load_trial_csv 优先采用
        custom_csv = self.root / "custom_pitch.csv"
        _write_csv(custom_csv, np.arange(10) / 45.0, wall_shifted[:10], FACING_WALL)
        custom_csv.with_suffix(".meta.json").write_text(
            json.dumps({
                "rows": 32, "cols": 32, "facing": FACING_WALL, "mat_rotation_deg": 0,
                "spec_id": "jqgy_yl_295", "row_span_mm": 800.0, "col_span_mm": 1500.0,
                "row_pitch_mm": 25.0, "col_pitch_mm": 46.875, "storage_order": "row_major_landscape",
            }),
            encoding="utf-8",
        )
        loaded_custom = load_trial_csv(custom_csv)
        self.assertAlmostEqual(loaded_custom.fwd_pitch_mm, 25.0)
        self.assertAlmostEqual(loaded_custom.lr_pitch_mm, 46.875)

        # 5. 验证坐站起立中“坐下时脚底压力几乎为 0（测不到）”也能准确识别全部 5 次起立
        fps = 45.0
        n = int(fps * 16.0)
        t_sts = np.arange(n) / fps
        zero_mat = np.zeros((32, 32), dtype=np.uint8)
        stand_mat = synthesize_foot_frame(95, 100, 95, 100, FACING_AWAY_CHAIR)
        base_f = float(stand_mat.sum())
        frames_zero_sit = []
        for t in t_sts:
            # 前 4 秒完全静坐（全 0 压力），之后 5 次起立-回坐（每次坐下压力回落到 0）
            if t < 4.0 or t >= 15.0:
                frames_zero_sit.append(zero_mat)
            else:
                ph = ((t - 4.0) % 2.2) / 2.2
                lvl = max(0.0, math.sin(math.pi * ph)) ** 1.2 if ph < 0.75 else 0.0
                frames_zero_sit.append(
                    synthesize_foot_frame(95 * lvl, 100 * lvl, 95 * lvl, 100 * lvl, FACING_AWAY_CHAIR)
                    if lvl > 0.05 else zero_mat
                )
        rec_sts_zero = frames_to_recording(t_sts, frames_zero_sit, facing=FACING_AWAY_CHAIR)
        sts_res = analyze_sit_to_stand(rec_sts_zero, baseline_load=base_f)
        self.assertTrue(sts_res["valid"])
        self.assertEqual(sts_res["completed_reps"], 5)

        # 6. 验证单腿站立时受试者将支撑脚踩在垫面中线(第16列)也能精准识别保持时长与触地
        both_f = synthesize_foot_frame(95, 100, 95, 100, FACING_AWAY_CHAIR)
        center_one_f = synthesize_foot_frame(180, 195, 0, 0, FACING_AWAY_CHAIR, cop_shift=(0.0, 5.0))
        t_sls = np.arange(int(45 * 8.0)) / 45.0
        sls_frames = [
            both_f if (t < 0.8 or t >= 6.8) else center_one_f
            for t in t_sls
        ]
        rec_sls_center = frames_to_recording(t_sls, sls_frames, facing=FACING_AWAY_CHAIR)
        sls_res = analyze_single_leg(rec_sls_center, baseline_load=float(both_f.sum()), support_side="LEFT")
        self.assertTrue(sls_res["valid"])
        self.assertGreater(sls_res["hold_time_sec"], 5.2)
        self.assertEqual(sls_res["ended_by"], "对侧脚触地")

    def test_data_cleaning_removes_walk_through_edge_passerby_and_caps_sls_15s(self):
        from assessment_engine.analyzers import analyze_heel_raise

        fps = 45.0
        zero_f = np.zeros((32, 32), dtype=np.uint8)
        both_f = synthesize_foot_frame(95, 100, 95, 100, FACING_AWAY_CHAIR)
        left_only = synthesize_foot_frame(175, 190, 0, 0, FACING_AWAY_CHAIR)
        right_only = synthesize_foot_frame(0, 0, 175, 190, FACING_AWAY_CHAIR)
        base_f = float(both_f.sum())

        # 1. 静立称重：开头 2s 空垫 + 2s 上垫走步 + 5s 正式静立（同时远端边角被旁人误踩） + 1.5s 空垫
        both_with_bystander = both_f.copy()
        both_with_bystander[28:31, 0:3] = 180  # 远端角落旁人踩边干扰（距受试者 >600mm）
        q_frames = (
            [zero_f] * int(fps * 2.0)
            + [left_only] * int(fps * 0.5) + [right_only] * int(fps * 0.5)
            + [left_only] * int(fps * 0.5) + [right_only] * int(fps * 0.5)
            + [both_with_bystander] * int(fps * 5.0)
            + [zero_f] * int(fps * 1.5)
        )
        rec_q = frames_to_recording(np.arange(len(q_frames)) / fps, q_frames, facing=FACING_AWAY_CHAIR)
        qm = analyze_quiet_stand(rec_q)
        self.assertTrue(qm["valid"])
        self.assertAlmostEqual(qm["baseline_total_load"], base_f, delta=base_f * 0.08)
        self.assertAlmostEqual(qm["left_ratio"], 50.0, delta=4.0)

        # 2. 单腿站立：开头 1.5s 空垫 + 0.4s 上垫迈步干扰 + 1.0s 双足 + 6.5s 正式单腿 + 触地
        sls_frames = (
            [zero_f] * int(fps * 1.5)
            + [left_only] * int(fps * 0.4)
            + [both_f] * int(fps * 1.0)
            + [left_only] * int(fps * 6.5)
            + [both_f] * int(fps * 1.0)
        )
        rec_sls = frames_to_recording(np.arange(len(sls_frames)) / fps, sls_frames, facing=FACING_AWAY_CHAIR)
        sls_m = analyze_single_leg(rec_sls, baseline_load=base_f, support_side="LEFT")
        self.assertGreater(sls_m["hold_time_sec"], 5.8)
        self.assertLess(sls_m["hold_time_sec"], 7.2)
        self.assertEqual(sls_m["ended_by"], "对侧脚触地")

        # 3. 单腿站立坚持超过 15s（20s）应按 15s 患者友好满分上限截断
        sls_20 = [both_f] * int(fps * 0.6) + [left_only] * int(fps * 20.0)
        rec_20 = frames_to_recording(np.arange(len(sls_20)) / fps, sls_20, facing=FACING_AWAY_CHAIR)
        sls_cap = analyze_single_leg(rec_20, baseline_load=base_f, support_side="LEFT")
        self.assertEqual(sls_cap["hold_time_sec"], 15.0)
        self.assertIn("15s", sls_cap["ended_by"])

        # 4. 提踵：前段混入单脚走上垫脚步干扰，不能被误计入提踵次数
        t_hr, hr_frames = _gen_heel(reps=5, achieved=5, period=1.8, support=0.95, fps=fps)
        walk_wall_l = synthesize_foot_frame(160, 170, 0, 0, FACING_WALL)
        walk_wall_r = synthesize_foot_frame(0, 0, 160, 170, FACING_WALL)
        dirty_hr = [zero_f] * 30 + [walk_wall_l] * 25 + [walk_wall_r] * 25 + list(hr_frames) + [zero_f] * 30
        rec_hr = frames_to_recording(np.arange(len(dirty_hr)) / fps, dirty_hr, facing=FACING_WALL)
        hr_m = analyze_heel_raise(rec_hr, baseline_load=base_f)
        self.assertEqual(hr_m["achieved_reps"], 5)

        # 5. 原地踏步：按下开始后有人从垫子中央走过(1.0s) -> 空垫 1.5s -> 受试者站立停顿 3.0s 后再正式踏步 12s
        from assessment_engine.analyzers import analyze_stepping
        _, clean_step_frames = _gen_step(dur=12.0, cadence=108.0, ds_frac=0.22, support=0.95, fps=fps)
        dirty_step = (
            [zero_f] * int(fps * 0.5)
            + [left_only] * int(fps * 0.5) + [right_only] * int(fps * 0.5)  # 路人走过中央
            + [zero_f] * int(fps * 1.5)  # 空垫间隔
            + [both_f] * int(fps * 3.0)  # 受试者站稳等待 3s
            + list(clean_step_frames)
            + [zero_f] * int(fps * 1.0)
        )
        rec_step = frames_to_recording(np.arange(len(dirty_step)) / fps, dirty_step, facing=FACING_AWAY_CHAIR)
        step_m = analyze_stepping(rec_step, baseline_load=base_f)
        self.assertTrue(step_m["valid"])
        self.assertAlmostEqual(step_m["cadence_spm"], 108.0, delta=6.0)
        self.assertLess(step_m["double_support_pct"], 32.0)


if __name__ == "__main__":
    unittest.main()
