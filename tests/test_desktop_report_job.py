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
import assessment_config
from assessment_database import AssessmentDatabase
from assessment_engine.analyzers import (
    analyze_heel_raise,
    analyze_quiet_stand,
    analyze_single_leg,
    analyze_sit_to_stand,
    analyze_stepping,
)
from assessment_engine.body_map_svg import render_human_body_svg
from assessment_engine.comparator import build_dual_standard_report_data
from assessment_engine.pdf_report import _fallback_reportlab_pdf, render_report_html
from assessment_engine.preprocessor import find_left_right_split_col, frames_to_recording, load_trial_csv
from assessment_engine.scorer import evaluate_session_trials
from assessment_protocol import (
    POP_LIMITED,
    POP_POST_OP,
    POP_VITALITY,
    STATUS_ATTEMPTED_INCOMPLETE,
    STATUS_COMPLETED,
    STATUS_NOT_APPLICABLE,
    STATUS_SKIPPED,
    SUPPORT_NONE,
    SUPPORT_ONE_HAND,
    SUPPORT_TWO_HANDS,
)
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
        # 第 1 次（T0）：跳过单腿站立 -> 按 C1 规则判定为评估不完整，不出具综合评分与试验性跌倒风险评分
        s1 = self._populate_session(
            "首次基线", {"reps": 3, "period": 3.2, "support": 0.72},
            {"reps": 8, "achieved": 5, "support": 0.78}, 0, 0,
            {"dur": 18.0, "cadence": 86.0, "ds_frac": 0.36, "support": 0.78}, skip_sls=True,
        )
        d1, pdf1 = run_local_session_analysis(self.db, s1, output_dir=str(self.root / "reports"))
        self.assertFalse(d1["has_baseline"])
        self.assertFalse(d1["evaluation_complete"])
        self.assertIsNone(d1["total_score"])
        self.assertIsNone(d1["fall_risk_score"])
        self.assertEqual(d1["dimensions"]["static_balance"]["score"], 0.0)
        self.assertTrue(d1["body_parts"]["left_balance"]["missing"])
        self.assertEqual(d1["body_parts"]["left_balance"]["fill"], "#e0e0e0")
        self.assertGreater(d1["action_metrics"]["sit_to_stand"]["completed_reps"], 0)
        p1 = Path(pdf1)
        self.assertTrue(p1.is_file() and p1.read_bytes().startswith(b"%PDF-"))

        # 确认后视图人形 SVG 标注“后视图（与患者同向）”、“评估不完整”、“未评估”，绝不出现“缺失(0分)”
        svg1 = render_human_body_svg(d1["body_parts"], d1["total_score"], evaluation_complete=d1["evaluation_complete"])
        self.assertIn("后视图（与患者同向）", svg1)
        self.assertIn("评估不完整", svg1)
        self.assertIn("未评估", svg1)
        self.assertNotIn("缺失(0分)", svg1)
        self.assertIn("#e0e0e0", svg1)

        # 第 2 次：全部适用动作完成 -> 出具综合评分，默认对比上一次（即第 1 次）
        s2 = self._populate_session(
            "第2次复评", {"reps": 5, "period": 2.4, "support": 0.88},
            {"reps": 10, "achieved": 8, "support": 0.88}, 6.5, 6.0,
            {"dur": 25.0, "cadence": 98.0, "ds_frac": 0.28, "support": 0.88}, skip_sls=False,
        )
        d2, pdf2 = run_local_session_analysis(self.db, s2, output_dir=str(self.root / "reports"))
        self.assertTrue(d2["has_baseline"])
        self.assertTrue(d2["evaluation_complete"])
        self.assertIsNotNone(d2["total_score"])
        self.assertIsNotNone(d2["fall_risk_score"])
        self.assertEqual(d2["compared_session"]["id"], s1)
        self.assertTrue(Path(pdf2).read_bytes().startswith(b"%PDF-"))

        # 第 3 次：继续进步，默认对比上一次（第 2 次）
        s3 = self._populate_session(
            "第3次复评", {"reps": 5, "period": 1.9, "support": 0.97},
            {"reps": 10, "achieved": 10, "support": 0.97}, 10.0, 10.0,
            {"dur": 30.0, "cadence": 108.0, "ds_frac": 0.20, "support": 0.97}, skip_sls=False,
        )
        d3_prev, _ = run_local_session_analysis(self.db, s3, output_dir=str(self.root / "reports"))
        self.assertEqual(d3_prev["compared_session"]["id"], s2)
        self.assertGreater(d3_prev["total_score"], d2["total_score"])
        self.assertGreater(d3_prev["score_delta"], 0.0)

        # 手动指定对比首次 T0（s1，空总分基线亦可安全渲染）
        d3_t0, pdf3_t0 = run_local_session_analysis(
            self.db, s3, compared_session_id=s1, compared_label="首次测试 T0",
            use_default_comparison=False, output_dir=str(self.root / "reports"),
        )
        self.assertEqual(d3_t0["compared_session"]["id"], s1)
        self.assertTrue(Path(pdf3_t0).read_bytes().startswith(b"%PDF-"))
        # 验证十模块视觉资产与合规口径
        vis3 = d3_t0.get("visuals") or {}
        self.assertTrue(vis3.get("plantar_heatmap_b64"))
        self.assertTrue(vis3.get("cop_trajectory_b64"))
        self.assertGreaterEqual(len(vis3.get("action_waveform_charts") or []), 5)
        self.assertGreaterEqual(len(d3_t0.get("trial_summary_rows") or []), 6)
        self.assertGreaterEqual(len(d3_t0.get("gait_lr_rows") or []), 5)
        self.assertGreaterEqual(len(d3_t0.get("balance_rows") or []), 4)
        self.assertEqual(d3_t0.get("medical_advice"), [])

        html3 = render_report_html(d3_t0)
        for forbidden in (
            "肌少症", "处方", "普通人标准", "扁平足", "足弓塌陷",
            "蛋白质", "维生素 D", "维生素D", "专业医学评估", "严重风险", "高危预警", "防滑障碍",
            "每日 2–3 组", "95–110 步/分",
        ):
            self.assertNotIn(forbidden, html3, f"合规报告不应出现禁止词: {forbidden}")
        # N17：默认隐藏试验性跌倒风险评分行，绝不显示“较低/中等/偏高”分档
        self.assertNotIn("综合跌倒风险评分（试验性）", html3)
        for required in (
            "双下肢功能动作评估报告",
            "协议版本：V2.0",
            "后视图（与患者同向）",
            "AWGS 2019",
            "Vellas 1997",
            "暂定参考值，待临床确认",
            "借用行走参考值，待临床标定",
            "辅助参考（不作异常判定）",
            "（未标定）",
            "踏步步数",
            "七、指标算法定义与检测循环说明",
            "下肢功能训练建议（仅供参考，须由医师确认）",
            "本报告仅供科研使用，不作为临床诊断依据",
        ):
            self.assertIn(required, html3, f"合规报告缺少必要内容: {required}")

        # N17 开启展示时：仅显示数值与试验说明，绝不输出“较低/中等/偏高”等级标签
        d3_with_fr = build_dual_standard_report_data(
            patient=d3_t0["patient"],
            current_session=d3_t0["session"],
            eval_result={
                "total_score": d3_t0["total_score"],
                "evaluation_complete": d3_t0["evaluation_complete"],
                "is_normalized_score": d3_t0["is_normalized_score"],
                "raw_applicable_score": d3_t0["raw_applicable_score"],
                "applicable_max_score": d3_t0["applicable_max_score"],
                "dimensions": d3_t0["dimensions"],
                "body_parts": d3_t0["body_parts"],
                "action_metrics": d3_t0["action_metrics"],
            },
            runtime_options={"show_experimental_fall_risk": True},
        )
        html3_fr = render_report_html(d3_with_fr)
        self.assertIn("综合跌倒风险评分（试验性）", html3_fr)
        self.assertIn("试验性参考指标（未作等级与临床判定）", html3_fr)
        for bad_tier in ("较低（试验性", "中等（试验性", "偏高（试验性"):
            self.assertNotIn(bad_tier, html3_fr)

        # 手动指定仅参考值（不对比历史）
        d3_norm, _ = run_local_session_analysis(
            self.db, s3, compared_session_id=None, use_default_comparison=False,
            output_dir=str(self.root / "reports"),
        )
        self.assertFalse(d3_norm["has_baseline"])

        # 验证 ReportLab 兜底 PDF 在完整与不完整会话下均可产出有效 PDF
        for idx_fb, rd in enumerate((d3_t0, d1)):
            fb_pdf = self.root / f"fallback_{idx_fb}.pdf"
            self.assertTrue(_fallback_reportlab_pdf(rd, fb_pdf))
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

    def test_functionally_limited_3_action_normalization_and_assisted_baseline(self):
        # 功能受限型 + 静立双手轻扶基准：单腿不适用(3/3动作) + 支撑依赖不计分，剩余 70 分等比例折算至 100 分
        pid = self.db.add_patient("周奶奶", "女", 82, height=154.0, weight=48.0, population_type=POP_LIMITED)
        sid = self.db.create_assessment_session(pid, "受限轻扶评估", department="老年康复科", operator_name="陈治疗师")
        self.db.update_session_baseline(sid, 0.0, baseline_assisted=True)
        sdir = self.root / f"s_{sid}"
        trials = {(t["action_code"], t["trial_index"], t["side"]): t for t in self.db.get_session_trials(sid)}

        def rec_t(key, pair, facing):
            tr = trials[key]
            p = sdir / f"{key[0]}_{key[1]}_{key[2]}.csv"
            _write_csv(p, pair[0], pair[1], facing)
            self.db.update_trial(tr["id"], STATUS_COMPLETED, data_file_path=str(p),
                                 facing=facing,
                                 frame_count=len(pair[1]), duration_sec=float(pair[0][-1]))

        rec_t(("QUIET_STAND", 1, "BOTH"), _gen_quiet(), FACING_AWAY_CHAIR)
        rec_t(("SIT_TO_STAND", 1, "BOTH"), _gen_sts(reps=5, period=2.2, support=0.80), FACING_AWAY_CHAIR)
        rec_t(("HEEL_RAISE", 1, "BOTH"), _gen_heel(reps=10, achieved=9, support=0.80), FACING_WALL)
        rec_t(("STEPPING", 1, "BOTH"), _gen_step(dur=20.0, cadence=100.0, ds_frac=0.22, support=0.80), FACING_AWAY_CHAIR)
        self.db.update_session_status(sid, "completed")

        rd, _ = run_local_session_analysis(self.db, sid, output_dir=str(self.root / "reports"))
        self.assertTrue(rd["evaluation_complete"])
        self.assertEqual(rd["applicable_action_count"], 3)
        self.assertEqual(rd["completed_action_count"], 3)
        self.assertEqual(rd["action_completion_text"], "3/3 项")
        self.assertTrue(rd["is_normalized_score"])
        self.assertAlmostEqual(rd["applicable_max_score"], 67.5, delta=3.0)
        self.assertIsNotNone(rd["total_score"])
        self.assertIsNone(rd["action_metrics"]["avg_support_ratio_pct"])
        self.assertEqual(rd["dimensions"]["static_balance"]["status"], STATUS_NOT_APPLICABLE)
        self.assertEqual(rd["dimensions"]["support_independence"]["status"], STATUS_NOT_APPLICABLE)

        html = render_report_html(rd)
        self.assertIn("完成动作 3/3 项", html)
        self.assertIn("轻扶基准（不计算）", html)
        self.assertIn("陈治疗师", html)
        self.assertIn("老年康复科", html)

    def test_post_op_affected_side_labeling_and_multi_trial_aggregation(self):
        # 术后人群（右侧患侧）+ 多遍汇总规则（B4/B5/B6）：坐站取较快遍、提踵两组算衰减、踏步取均值
        pid = self.db.add_patient(
            "王先生", "男", 64, height=172.0, weight=70.0,
            population_type=POP_POST_OP, surgery_type="右膝关节置换术",
            affected_side="RIGHT", post_op_days=28,
        )
        sid = self.db.create_assessment_session(pid, "术后4周复查")
        sdir = self.root / f"s_{sid}"
        trials = {(t["action_code"], t["trial_index"], t["side"]): t for t in self.db.get_session_trials(sid)}

        def rec_t(key, pair, facing):
            tr = trials[key]
            p = sdir / f"{key[0]}_{key[1]}_{key[2]}.csv"
            _write_csv(p, pair[0], pair[1], facing)
            self.db.update_trial(tr["id"], STATUS_COMPLETED, data_file_path=str(p),
                                 facing=facing,
                                 frame_count=len(pair[1]), duration_sec=float(pair[0][-1]))

        rec_t(("QUIET_STAND", 1, "BOTH"), _gen_quiet(), FACING_AWAY_CHAIR)
        # 坐站第 1 遍慢(period=2.8)，第 2 遍快(period=1.8，右侧患侧偏轻 left_bias=0.60)
        rec_t(("SIT_TO_STAND", 1, "BOTH"), _gen_sts(reps=5, period=2.8, support=0.90, left_bias=0.58), FACING_AWAY_CHAIR)
        rec_t(("SIT_TO_STAND", 2, "BOTH"), _gen_sts(reps=5, period=1.8, support=0.90, left_bias=0.60), FACING_AWAY_CHAIR)
        # 提踵第 1 组 10/10(100%)，第 2 组 7/10(70%) -> 衰减 30%
        rec_t(("HEEL_RAISE", 1, "BOTH"), _gen_heel(reps=10, achieved=10, support=0.92), FACING_WALL)
        rec_t(("HEEL_RAISE", 2, "BOTH"), _gen_heel(reps=10, achieved=7, support=0.92), FACING_WALL)
        # 踏步两遍取均值
        rec_t(("STEPPING", 1, "BOTH"), _gen_step(dur=20.0, cadence=96.0, ds_frac=0.22, support=0.92), FACING_AWAY_CHAIR)
        rec_t(("STEPPING", 2, "BOTH"), _gen_step(dur=20.0, cadence=112.0, ds_frac=0.22, support=0.92), FACING_AWAY_CHAIR)
        self.db.update_session_status(sid, "completed")

        rd, _ = run_local_session_analysis(self.db, sid, output_dir=str(self.root / "reports"))
        am = rd["action_metrics"]
        self.assertTrue(rd["evaluation_complete"])
        self.assertTrue(rd["is_post_op"])
        # 坐站应取第 2 遍较快一遍（< 11s，而不是第 1 遍 > 13s）
        self.assertLess(am["sit_to_stand"]["total_time_sec"], 11.5)
        # 提踵应记录两组且组间衰减约 30%
        self.assertTrue(am["heel_raise"]["has_two_groups"])
        self.assertAlmostEqual(am["heel_raise"]["group1_rate_pct"], 100.0, delta=5.0)
        self.assertAlmostEqual(am["heel_raise"]["group2_rate_pct"], 70.0, delta=10.0)
        self.assertGreaterEqual(am["heel_raise"]["fatigue_drop_pct"], 20.0)
        # 踏步应取两遍均值（约 104 步/分）
        self.assertAlmostEqual(am["stepping"]["cadence_spm"], 104.0, delta=4.0)

        html = render_report_html(rd)
        self.assertIn("右膝关节置换术", html)
        self.assertIn("术后第 28 天", html)
        self.assertIn("患侧(右)", html)
        self.assertIn("健侧(左)", html)
        self.assertIn("术后渐进负重与安全保护提示", html)

    def test_d6_d7_c3_c7_e6_and_zero_rep_edge_cases(self):
        fps = 45.0
        # 1. D6：单腿站立起止瞬间的过渡跳变不得污染稳定段 COP 路径
        both_f = synthesize_foot_frame(95, 100, 95, 100, FACING_AWAY_CHAIR)
        steady_l = synthesize_foot_frame(180, 195, 0, 0, FACING_AWAY_CHAIR)
        jump_l = synthesize_foot_frame(180, 195, 0, 0, FACING_AWAY_CHAIR, cop_shift=(0.0, 5.0))
        sls_frames = (
            [both_f] * int(fps * 0.6)
            + [jump_l] * int(fps * 0.3)    # 抬脚前 0.3s 过渡跳变
            + [steady_l] * int(fps * 5.0)  # 中间 5.0s 稳定保持
            + [jump_l] * int(fps * 0.15)   # 落地前 0.15s 过渡跳变
            + [both_f] * int(fps * 0.6)
        )
        rec_sls = frames_to_recording(np.arange(len(sls_frames)) / fps, sls_frames, facing=FACING_AWAY_CHAIR)
        sls_m = analyze_single_leg(rec_sls, baseline_load=float(both_f.sum()), support_side="LEFT", max_duration=10.0)
        self.assertTrue(sls_m["valid"])
        self.assertIsNotNone(sls_m["cop_path_mm"])
        self.assertLess(sls_m["cop_path_mm"], 40.0)

        # 2. D4/D5：0 次坐站必须触发人工确认且左右负重为 None（绝不填 50% 假对称）
        zero_sts_frames = [synthesize_foot_frame(20, 20, 20, 20, FACING_AWAY_CHAIR) for _ in range(int(fps * 4.0))]
        rec_sts0 = frames_to_recording(np.arange(len(zero_sts_frames)) / fps, zero_sts_frames, facing=FACING_AWAY_CHAIR)
        sts0 = analyze_sit_to_stand(rec_sts0, baseline_load=float(both_f.sum()))
        self.assertEqual(sts0["completed_reps"], 0)
        self.assertTrue(sts0["needs_operator_confirm"])
        self.assertIsNone(sts0["left_load_ratio"])

        # 3. C3（分支撑方式评分）+ C7（单腿任一侧为 0 对称比无法计算，不列异常）+ E6（未测动作不触发对称建议）
        quiet_trial = {
            "action_code": "QUIET_STAND", "side": "BOTH", "status": STATUS_COMPLETED, "support_mode": SUPPORT_NONE,
            "trial_metrics": {"valid": True, "baseline_total_load": 5000.0, "left_ratio": 50.0, "right_ratio": 50.0, "assisted": False},
        }
        step_metrics = {
            "valid": True, "duration_sec": 30.0, "step_count": 50, "cadence_spm": 100.0,
            "double_support_pct": 20.0, "symmetry_error_pct": 2.0, "rhythm_cv_pct": 4.0,
            "left_single_support_sec": 0.42, "right_single_support_sec": 0.41,
            "support_ratio_pct": 20.0, "intra_cadence_drop_pct": 2.0,
        }
        trials_one = [
            quiet_trial,
            {"action_code": "SIT_TO_STAND", "side": "BOTH", "status": STATUS_SKIPPED, "support_mode": SUPPORT_ONE_HAND},
            {"action_code": "HEEL_RAISE", "side": "BOTH", "status": STATUS_SKIPPED, "support_mode": SUPPORT_ONE_HAND},
            {
                "action_code": "SINGLE_LEG", "side": "LEFT", "status": STATUS_COMPLETED, "support_mode": SUPPORT_ONE_HAND,
                "target_duration_sec": 10, "trial_metrics": {"valid": True, "hold_time_sec": 8.0, "touchdown_count": 0, "support_ratio_pct": 20.0},
            },
            {
                "action_code": "SINGLE_LEG", "side": "RIGHT", "status": STATUS_ATTEMPTED_INCOMPLETE, "support_mode": SUPPORT_ONE_HAND,
                "target_duration_sec": 10, "trial_metrics": {"valid": True, "hold_time_sec": 0.0, "touchdown_count": 0, "support_ratio_pct": 20.0},
            },
            {"action_code": "STEPPING", "side": "BOTH", "status": STATUS_COMPLETED, "support_mode": SUPPORT_ONE_HAND, "trial_metrics": step_metrics},
        ]
        ev_one = evaluate_session_trials(trials_one, session_info={"baseline_total_load": 5000.0, "baseline_assisted": False})
        # 单手扶 20% <= 25% 上限 -> 支撑依赖满分 10.0；若同样 20% 标为不扶(上限 5%)则显著更低
        self.assertAlmostEqual(ev_one["dimensions"]["support_independence"]["score"], 10.0, delta=0.1)

        # N1：全部未扶动作 -> 支撑依赖不适用（从分母中扣除，不计分）
        trials_none = [
            quiet_trial,
            {"action_code": "SIT_TO_STAND", "side": "BOTH", "status": STATUS_SKIPPED, "support_mode": SUPPORT_NONE},
            {"action_code": "HEEL_RAISE", "side": "BOTH", "status": STATUS_SKIPPED, "support_mode": SUPPORT_NONE},
            {"action_code": "SINGLE_LEG", "side": "LEFT", "status": STATUS_NOT_APPLICABLE, "support_mode": SUPPORT_NONE},
            {"action_code": "SINGLE_LEG", "side": "RIGHT", "status": STATUS_NOT_APPLICABLE, "support_mode": SUPPORT_NONE},
            {"action_code": "STEPPING", "side": "BOTH", "status": STATUS_COMPLETED, "support_mode": SUPPORT_NONE, "trial_metrics": step_metrics},
        ]
        ev_none = evaluate_session_trials(trials_none, session_info={"baseline_total_load": 5000.0, "baseline_assisted": False})
        self.assertEqual(ev_none["dimensions"]["support_independence"]["status"], STATUS_NOT_APPLICABLE)
        self.assertTrue(ev_none["action_metrics"]["all_unassisted"])
        self.assertIsNone(ev_none["action_metrics"]["avg_support_ratio_pct"])

        # C3：同样 35% 手扶比例下，双手扶(参考上限 40%)应高于单手扶(参考上限 25%)得分
        step_35 = dict(step_metrics, support_ratio_pct=35.0)
        ev_1h_35 = evaluate_session_trials(
            [quiet_trial, {"action_code": "STEPPING", "side": "BOTH", "status": STATUS_COMPLETED, "support_mode": SUPPORT_ONE_HAND, "trial_metrics": step_35}],
            session_info={"baseline_total_load": 5000.0, "baseline_assisted": False},
        )
        ev_2h_35 = evaluate_session_trials(
            [quiet_trial, {"action_code": "STEPPING", "side": "BOTH", "status": STATUS_COMPLETED, "support_mode": SUPPORT_TWO_HANDS, "trial_metrics": step_35}],
            session_info={"baseline_total_load": 5000.0, "baseline_assisted": False},
        )
        self.assertGreater(
            ev_2h_35["dimensions"]["support_independence"]["score"],
            ev_1h_35["dimensions"]["support_independence"]["score"],
        )

        # C7：单腿对称比应为 None -> 报告显示“无法计算”且不进入 abnormal_findings
        self.assertIsNone(ev_one["action_metrics"]["single_leg"]["symmetry_ratio_pct"])
        rd_c7 = build_dual_standard_report_data(
            patient={"name": "测试者", "gender": "男", "age": 70},
            current_session={"id": 99, "visit_number": 1, "created_time": "2026-12-11T10:00:00"},
            eval_result=ev_one,
        )
        sls_sym_row = next(r for r in rd_c7["table_rows"] if r["key"] == "sls_symmetry_ratio")
        self.assertEqual(sls_sym_row["current_display"], "无法计算")
        self.assertFalse(any("单腿左右对称比" in f for f in rd_c7["abnormal_findings"]))
        # E6：全部实测对称指标均正常（未测动作未触发假不对称）-> 不得触发 R05_BILATERAL_SYMMETRY
        self.assertFalse(any(r.get("rule_id") == "R05_BILATERAL_SYMMETRY" for r in rd_c7["recommendations"]))

        # 4. D7：静立热力图与分析引擎共用平稳时间窗，左右比例 100% 一致
        pid_d7 = self.db.add_patient("一致性测试", "男", 65, population_type=POP_VITALITY)
        sid_d7 = self.db.create_assessment_session(pid_d7, "D7检验")
        q_asym = [synthesize_foot_frame(110, 115, 80, 85, FACING_AWAY_CHAIR) for _ in range(int(fps * 6.0))]
        tr_q = self.db.get_session_trials(sid_d7)[0]
        pq = self.root / "d7_quiet.csv"
        _write_csv(pq, np.arange(len(q_asym)) / fps, q_asym, FACING_AWAY_CHAIR)
        self.db.update_trial(tr_q["id"], STATUS_COMPLETED, data_file_path=str(pq), frame_count=len(q_asym), duration_sec=6.0)
        rd_d7, _ = run_local_session_analysis(self.db, sid_d7, output_dir=str(self.root / "reports"))
        q_lr = rd_d7["action_metrics"]["quiet_stand"]["left_ratio"]
        hm_lr = rd_d7["visuals"]["plantar_zones"]["left_ratio"]
        self.assertAlmostEqual(q_lr, hm_lr, delta=0.05)

    def test_runtime_config_override_and_reset(self):
        cfg_file = self.root / "assessment_settings.json"
        orig = assessment_config.load_raw_settings(cfg_file)
        modified = json.loads(json.dumps(orig))
        modified["references"]["sts_total_time"]["high"] = 10.0
        assessment_config.save_raw_settings(modified, cfg_file)

        refs = assessment_config.get_runtime_references(cfg_file)
        self.assertEqual(refs["sts_total_time"].high, 10.0)
        self.assertEqual(refs["sts_total_time"].display_text, "< 10.0")

        # 校验非有限数值或 low > high 会被拦截
        bad = json.loads(json.dumps(orig))
        bad["references"]["step_cadence"]["low"] = 140.0
        bad["references"]["step_cadence"]["high"] = 100.0
        with self.assertRaises(ValueError):
            assessment_config.save_raw_settings(bad, cfg_file)

        assessment_config.reset_runtime_settings(cfg_file)
        reset_refs = assessment_config.get_runtime_references(cfg_file)
        self.assertEqual(reset_refs["sts_total_time"].high, 12.0)

    def test_round2_review_fixes_n1_to_n18_and_population_change(self):
        """集中覆盖第二轮临床复核意见 N1–N18、C1 适用项折算与复评分型变更规则。"""
        fps = 45.0
        both_f = synthesize_foot_frame(95, 100, 95, 100, FACING_AWAY_CHAIR)
        base_f = float(both_f.sum())

        # N3：坐站起立开头先站立 2s（易被旧版误计为第 1 次起立），再坐下完成 5 次起立
        t_lead, f_lead = _gen_sts(reps=5, period=2.4, support=0.95, fps=fps)
        n_stand = int(fps * 2.0)
        n_sit = int(fps * 1.2)
        sit_f = synthesize_foot_frame(18, 20, 18, 20, FACING_AWAY_CHAIR)
        full_sts_frames = [both_f] * n_stand + [sit_f] * n_sit + list(f_lead)
        rec_sts = frames_to_recording(np.arange(len(full_sts_frames)) / fps, full_sts_frames, facing=FACING_AWAY_CHAIR)
        sts_m = analyze_sit_to_stand(rec_sts, baseline_load=base_f, support_mode=SUPPORT_NONE)
        self.assertTrue(sts_m["started_standing_skipped"])
        self.assertEqual(sts_m["completed_reps"], 5)
        self.assertLess(sts_m["total_time_sec"], 13.5)
        self.assertIsNone(sts_m["support_ratio_pct"])  # N1：未扶不计算手扶比例

        # N8：提踵实际做 13 次 -> 仅按前 10 次计分，保留 total_attempted_reps == 13
        t_hr13, f_hr13 = _gen_heel(reps=13, achieved=13, period=1.5, support=0.95, fps=fps)
        rec_hr13 = frames_to_recording(t_hr13, f_hr13, facing=FACING_WALL)
        hr_m13 = analyze_heel_raise(rec_hr13, baseline_load=base_f, target_reps=10, support_mode=SUPPORT_NONE)
        self.assertEqual(hr_m13["achieved_reps"], 10)
        self.assertEqual(hr_m13["attempted_reps"], 10)
        self.assertEqual(hr_m13["total_attempted_reps"], 13)
        self.assertAlmostEqual(hr_m13["completion_rate_pct"], 100.0, delta=1.0)
        self.assertIsNone(hr_m13["support_ratio_pct"])

        # N2 + N5 + N6：活力型 30s 上限，标注 LEFT 但实际踩在右脚(wrong_side)，且在 12s 手动提前停止(truncated_early)，并带边缘坏点
        right_only = synthesize_foot_frame(0, 0, 180, 195, FACING_AWAY_CHAIR)
        stuck_frames = []
        for idx_f in range(int(fps * 13.0)):
            fr = (both_f if idx_f < int(fps * 0.8) else right_only).copy()
            fr[0, 31] = 65  # 边缘常亮坏点（N6 应自动滤除）
            stuck_frames.append(fr)
        rec_sls_ws = frames_to_recording(np.arange(len(stuck_frames)) / fps, stuck_frames, facing=FACING_AWAY_CHAIR)
        sls_ws = analyze_single_leg(
            rec_sls_ws, baseline_load=base_f, support_side="LEFT",
            max_duration=30.0, hint_split_col=16, support_mode=SUPPORT_NONE,
        )
        self.assertTrue(sls_ws["wrong_side_detected"])
        self.assertTrue(sls_ws["truncated_early"])
        self.assertEqual(sls_ws["ended_by"], "手动终止")
        self.assertIsNone(sls_ws["support_ratio_pct"])

        # N4：原地踏步总步数 == 左步数 + 右步数，步频 == 总步数 / 有效时长 * 60
        t_st, f_st = _gen_step(dur=18.0, cadence=96.0, ds_frac=0.22, support=0.95, fps=fps)
        rec_st = frames_to_recording(t_st, f_st, facing=FACING_AWAY_CHAIR)
        st_m = analyze_stepping(rec_st, baseline_load=base_f, support_mode=SUPPORT_NONE)
        self.assertEqual(st_m["step_count"], st_m["left_step_count"] + st_m["right_step_count"])
        expected_cad = round(st_m["step_count"] / st_m["effective_duration_sec"] * 60.0, 1)
        self.assertAlmostEqual(st_m["cadence_spm"], expected_cad, delta=0.15)
        self.assertIsNone(st_m["support_ratio_pct"])

        # 端到端构造活力型会话（仅采 1 遍坐站/提踵/单腿提前终止/踏步，全未扶），验证 N1/N4/N5/N7/N8/N9/N10/N11/N12/N15
        pid = self.db.add_patient("第二轮核验", "男", 62, height=170.0, weight=66.0, population_type=POP_VITALITY)
        s_vit = self.db.create_assessment_session(pid, "活力首评", operator_name="测试")
        sdir = self.root / f"s_{s_vit}"
        tmap = {(t["action_code"], t["trial_index"], t["side"]): t for t in self.db.get_session_trials(s_vit)}

        def _rec(key, times, frames, facing):
            tr = tmap[key]
            p = sdir / f"{key[0]}_{key[1]}_{key[2]}.csv"
            _write_csv(p, times, frames, facing)
            self.db.update_trial(tr["id"], STATUS_COMPLETED, data_file_path=str(p),
                                 facing=facing, support_mode=SUPPORT_NONE,
                                 frame_count=len(frames), duration_sec=float(times[-1]))

        qt_t, qt_f = _gen_quiet()
        _rec(("QUIET_STAND", 1, "BOTH"), qt_t, qt_f, FACING_AWAY_CHAIR)
        _rec(("SIT_TO_STAND", 1, "BOTH"), np.arange(len(full_sts_frames)) / fps, full_sts_frames, FACING_AWAY_CHAIR)
        _rec(("HEEL_RAISE", 1, "BOTH"), t_hr13, f_hr13, FACING_WALL)
        # 左右单腿均提前手动终止（12s < 30s 上限，无触地）
        left_only = synthesize_foot_frame(180, 195, 0, 0, FACING_AWAY_CHAIR)
        sls_l_trunc = [both_f] * int(fps * 0.8) + [left_only] * int(fps * 12.0)
        sls_r_trunc = [both_f] * int(fps * 0.8) + [right_only] * int(fps * 12.0)
        _rec(("SINGLE_LEG", 1, "LEFT"), np.arange(len(sls_l_trunc)) / fps, sls_l_trunc, FACING_AWAY_CHAIR)
        _rec(("SINGLE_LEG", 1, "RIGHT"), np.arange(len(sls_r_trunc)) / fps, sls_r_trunc, FACING_AWAY_CHAIR)
        _rec(("STEPPING", 1, "BOTH"), t_st, f_st, FACING_AWAY_CHAIR)
        self.db.update_session_status(s_vit, "completed")

        rd_vit, _ = run_local_session_analysis(self.db, s_vit, output_dir=str(self.root / "reports"))
        # N1 + N5 + N12：单腿提前手动终止 -> 静态平衡维度标“未测满（不评级）”、不参与评分与综合总分，触发补测提示
        self.assertFalse(rd_vit["evaluation_complete"])
        self.assertIsNone(rd_vit["total_score"])
        self.assertEqual(rd_vit["dimensions"]["static_balance"]["status"], "truncated_early")
        self.assertTrue(rd_vit["dimensions"]["static_balance"]["missing"])
        self.assertEqual(rd_vit["dimensions"]["static_balance"]["tier_label"], "未测满（不评级）")
        self.assertEqual(rd_vit["dimensions"]["support_independence"]["status"], STATUS_NOT_APPLICABLE)
        self.assertFalse(any(r.get("rule_id") == "R06_SUPPORT_REDUCTION" for r in rd_vit["recommendations"]))
        sls_l_row = next(r for r in rd_vit["table_rows"] if r["key"] == "sls_best_left")
        self.assertIn("未测满", sls_l_row["current_display"])
        self.assertEqual(sls_l_row["normal_status"], "未测满（不评级）")
        self.assertTrue(any(r.get("rule_id") == "R03_SLS_TRUNCATED" for r in rd_vit["recommendations"]))
        self.assertFalse(any("重点强化较弱一侧" in r["content"] for r in rd_vit["recommendations"]))
        # N9：提踵仅 1 组时参数名为“组内前半与后半到位率变化”
        hr_fat_row = next(r for r in rd_vit["table_rows"] if r["key"] == "hr_fatigue_drop")
        self.assertEqual(hr_fat_row["param_name"], "组内前半与后半到位率变化")
        # N4：表 2.1 无“踏步步频”，有“踏步步数”
        lr_params = [g["param"] for g in rd_vit["gait_lr_rows"]]
        self.assertIn("踏步步数", lr_params)
        self.assertNotIn("踏步步频", lr_params)
        # N11：人形图双侧综合卡片独立存在，避免左右重复展示坐站/提踵
        self.assertIn("bilateral_sts", rd_vit["body_parts"])
        self.assertIn("bilateral_hr", rd_vit["body_parts"])
        # N15：已完成动作执行状态 CSS 保持中性 exec-done / exec-partial
        sts_ov = next(r for r in rd_vit["action_overview_rows"] if r["action_name"] == "坐站起立")
        self.assertEqual(sts_ov["status_css"], "exec-done")
        html_vit = render_report_html(rd_vit)
        self.assertIn("不适用（未扶）", html_vit)
        self.assertIn("七、指标算法定义与检测循环说明", html_vit)

        # 场景 B：活力型全未扶 + 单腿规范测完（12s 后落地触地结束）-> N1/C1 按适用满分 90 分折算至 100 分，且验证 N7 与 N13
        s_vit_full = self.db.create_assessment_session(pid, "活力完整未扶", operator_name="测试")
        sdir_f = self.root / f"s_{s_vit_full}"
        tmap_f = {(t["action_code"], t["trial_index"], t["side"]): t for t in self.db.get_session_trials(s_vit_full)}

        def _rec_f(key, times, frames, facing):
            tr = tmap_f[key]
            p = sdir_f / f"{key[0]}_{key[1]}_{key[2]}.csv"
            _write_csv(p, times, frames, facing)
            self.db.update_trial(tr["id"], STATUS_COMPLETED, data_file_path=str(p),
                                 facing=facing, support_mode=SUPPORT_NONE,
                                 frame_count=len(frames), duration_sec=float(times[-1]))

        _rec_f(("QUIET_STAND", 1, "BOTH"), qt_t, qt_f, FACING_AWAY_CHAIR)
        _rec_f(("SIT_TO_STAND", 1, "BOTH"), np.arange(len(full_sts_frames)) / fps, full_sts_frames, FACING_AWAY_CHAIR)
        _rec_f(("HEEL_RAISE", 1, "BOTH"), t_hr13, f_hr13, FACING_WALL)
        sls_l_td = [both_f] * int(fps * 0.8) + [left_only] * int(fps * 12.0) + [both_f] * int(fps * 1.0)
        sls_r_td = [both_f] * int(fps * 0.8) + [right_only] * int(fps * 12.0) + [both_f] * int(fps * 1.0)
        _rec_f(("SINGLE_LEG", 1, "LEFT"), np.arange(len(sls_l_td)) / fps, sls_l_td, FACING_AWAY_CHAIR)
        _rec_f(("SINGLE_LEG", 1, "RIGHT"), np.arange(len(sls_r_td)) / fps, sls_r_td, FACING_AWAY_CHAIR)
        _rec_f(("STEPPING", 1, "BOTH"), t_st, f_st, FACING_AWAY_CHAIR)
        self.db.update_session_status(s_vit_full, "completed")

        rd_full, _ = run_local_session_analysis(self.db, s_vit_full, output_dir=str(self.root / "reports"))
        self.assertTrue(rd_full["evaluation_complete"])
        self.assertTrue(rd_full["is_normalized_score"])
        self.assertAlmostEqual(rd_full["applicable_max_score"], 90.0, delta=0.5)
        self.assertIn("按适用项折算，适用满分 90.0 分", rd_full["total_score_display"])
        self.assertIn("未采满计划遍数", rd_full["completion_status_summary"])
        html_full = render_report_html(rd_full)
        self.assertIn("按适用项折算，适用满分 90.0 分", html_full)

        # N13：默认不拿借用行走步频 95–125 惩罚原地踏步，慢步频（70 步/分）且节奏平稳时步态节律维度不因步频扣分
        slow_step_trial = [
            {"action_code": "QUIET_STAND", "side": "BOTH", "status": STATUS_COMPLETED, "support_mode": SUPPORT_NONE,
             "trial_metrics": {"valid": True, "baseline_total_load": 5000.0, "left_ratio": 50.0, "right_ratio": 50.0, "assisted": False}},
            {"action_code": "STEPPING", "side": "BOTH", "status": STATUS_COMPLETED, "support_mode": SUPPORT_NONE,
             "trial_metrics": {"valid": True, "duration_sec": 30.0, "step_count": 35, "cadence_spm": 70.0,
                               "double_support_pct": 22.0, "symmetry_error_pct": 2.0, "rhythm_cv_pct": 4.0,
                               "left_single_support_sec": 0.55, "right_single_support_sec": 0.54,
                               "support_ratio_pct": None, "intra_cadence_drop_pct": 1.0}},
        ]
        ev_n13_off = evaluate_session_trials(slow_step_trial, runtime_options={"rate_stepping_with_walk_ref": False})
        ev_n13_on = evaluate_session_trials(slow_step_trial, runtime_options={"rate_stepping_with_walk_ref": True})
        self.assertGreater(
            ev_n13_off["dimensions"]["gait_rhythm"]["score"],
            ev_n13_on["dimensions"]["gait_rhythm"]["score"],
        )

        # 复评分型变更测试（活力型 -> 功能受限型）：不直接对比综合总分，提示“分型变更”
        self.db.update_patient(pid, population_type=POP_LIMITED)
        s_lim = self.db.create_assessment_session(pid, "分型变更复评", operator_name="测试")
        sdir2 = self.root / f"s_{s_lim}"
        tmap2 = {(t["action_code"], t["trial_index"], t["side"]): t for t in self.db.get_session_trials(s_lim)}

        def _rec2(key, times, frames, facing):
            tr = tmap2[key]
            p = sdir2 / f"{key[0]}_{key[1]}_{key[2]}.csv"
            _write_csv(p, times, frames, facing)
            self.db.update_trial(tr["id"], STATUS_COMPLETED, data_file_path=str(p),
                                 facing=facing, support_mode=SUPPORT_ONE_HAND,
                                 frame_count=len(frames), duration_sec=float(times[-1]))

        _rec2(("QUIET_STAND", 1, "BOTH"), qt_t, qt_f, FACING_AWAY_CHAIR)
        sts_t2, sts_f2 = _gen_sts(reps=5, period=2.2, support=0.82, fps=fps)
        _rec2(("SIT_TO_STAND", 1, "BOTH"), sts_t2, sts_f2, FACING_AWAY_CHAIR)
        hr_t2, hr_f2 = _gen_heel(reps=10, achieved=9, support=0.82, fps=fps)
        _rec2(("HEEL_RAISE", 1, "BOTH"), hr_t2, hr_f2, FACING_WALL)
        _rec2(("STEPPING", 1, "BOTH"), t_st, f_st, FACING_AWAY_CHAIR)
        self.db.update_session_status(s_lim, "completed")

        rd_lim, _ = run_local_session_analysis(self.db, s_lim, output_dir=str(self.root / "reports"))
        self.assertTrue(rd_lim["population_changed"])
        self.assertIsNone(rd_lim["score_delta"])
        self.assertIn("分型变更", rd_lim["total_change_text"])
        html_lim = render_report_html(rd_lim)
        self.assertIn("分型变更提示", html_lim)
        # 有单手扶动作时支撑依赖标记“未标定”
        sup_row_lim = next(r for r in rd_lim["table_rows"] if r["key"] == "avg_support_ratio")
        self.assertIn("未标定", sup_row_lim["current_display"])


if __name__ == "__main__":
    unittest.main()
