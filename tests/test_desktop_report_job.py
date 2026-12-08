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
from assessment_engine.body_map_svg import render_human_body_svg
from assessment_engine.pdf_report import _fallback_reportlab_pdf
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
        json.dumps({"rows": 32, "cols": 32, "facing": facing, "mat_rotation_deg": 90, "spec_id": "jqgy_yl_295"}),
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


if __name__ == "__main__":
    unittest.main()
