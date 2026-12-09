#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
V2.0 七维度满分 100 分评分模型与医学人形分部位得分聚合器。

严格遵循已确认规则：
  - 7 维度固定权重：下肢力量 25 + 静态平衡 20 + 动态平衡 20 + 步态节律 10 + 左右对称 10 + 支撑依赖 10 + 耐力疲劳 5 = 100 分
  - 动作跳过/缺失 -> 对应维度记 0 分（人形图标灰：缺失 0 分）
  - 未做满规定次数/时长 -> 按实际完成比例折算部分分
  - 手扶不对其他 6 个维度做额外手动扣分，由“支撑依赖（10 分）”自动客观计算
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

import numpy as np

from assessment_protocol import (
    ACTION_HEEL_RAISE,
    ACTION_QUIET_STAND,
    ACTION_SINGLE_LEG,
    ACTION_SIT_TO_STAND,
    ACTION_STEPPING,
    DIMENSION_WEIGHTS,
    SIDE_LEFT,
    SIDE_RIGHT,
    score_tier_style,
)
from assessment_engine.analyzers import analyze_trial_recording
from assessment_engine.preprocessor import load_trial_csv
from mat_profile import DEFAULT_MAT_PROFILE, FACING_AWAY_CHAIR


def _piecewise(x: float, points: List[Tuple[float, float]]) -> float:
    """分段线性插值，自动钳位至首尾端点。"""
    if x <= points[0][0]:
        return points[0][1]
    if x >= points[-1][0]:
        return points[-1][1]
    for (x0, y0), (x1, y1) in zip(points, points[1:]):
        if x0 <= x <= x1:
            t = (x - x0) / max(x1 - x0, 1e-9)
            return y0 + t * (y1 - y0)
    return points[-1][1]


def _symmetry_50_quality(left_ratio: float) -> float:
    """50:50 负重对称性得分率（0~1）：偏差 <=5% 满分，>=25% 归零。"""
    dev = abs(left_ratio - 50.0)
    return _piecewise(dev, [(0.0, 1.0), (5.0, 1.0), (12.0, 0.65), (20.0, 0.25), (28.0, 0.0)])


def _sls_hold_quality(hold_sec: float, touchdown_count: int = 0) -> float:
    """单腿站立保持时间得分率（0~1）：5s(Vellas界值)=0.55，10s=0.80，15s(老年友好满分上限)=1.0。"""
    base = _piecewise(hold_sec, [(0.0, 0.0), (2.0, 0.25), (5.0, 0.55), (10.0, 0.80), (15.0, 1.0)])
    if touchdown_count > 1:
        base = max(0.0, base - 0.05 * (touchdown_count - 1))
    return base


def _aggregate_sit_to_stand(trials: List[Dict[str, Any]]) -> Dict[str, Any]:
    valid = [t for t in trials if t.get("valid") and t.get("completed_reps", 0) > 0]
    if not valid:
        return {"performed": False, "trials": trials}
    # 选完成次数最多、同次数耗时最短的为较佳遍
    best = min(valid, key=lambda m: (-m["completed_reps"], m["total_time_sec"]))
    out = {
        "performed": True,
        "trial_count": len(valid),
        "best": best,
        "trials": valid,
        "completed_reps": best["completed_reps"],
        "target_reps": best["target_reps"],
        "completion_ratio": best["completion_ratio"],
        "total_time_sec": best["total_time_sec"],
        "equivalent_5_time_sec": best["equivalent_5_time_sec"],
        "mean_rep_time_sec": best["mean_rep_time_sec"],
        "left_load_ratio": best["left_load_ratio"],
        "right_load_ratio": best["right_load_ratio"],
        "support_ratio_pct": round(float(np.mean([m["support_ratio_pct"] for m in valid])), 1),
    }
    if len(valid) >= 2:
        t1, t2 = valid[0]["equivalent_5_time_sec"], valid[1]["equivalent_5_time_sec"]
        out["trial2_slowdown_pct"] = round(max(0.0, (t2 - t1) / max(t1, 1e-6) * 100.0), 1)
    else:
        out["trial2_slowdown_pct"] = None
    reps = best.get("rep_durations") or []
    if len(reps) >= 4:
        mid = len(reps) // 2
        m1 = float(np.mean(reps[:mid]))
        m2 = float(np.mean(reps[mid:]))
        out["intra_slowdown_pct"] = round(max(0.0, (m2 - m1) / max(m1, 1e-6) * 100.0), 1)
    else:
        out["intra_slowdown_pct"] = 0.0
    return out


def _aggregate_heel_raise(trials: List[Dict[str, Any]]) -> Dict[str, Any]:
    valid = [t for t in trials if t.get("valid") and t.get("attempted_reps", 0) > 0]
    if not valid:
        return {"performed": False, "trials": trials}
    best = max(valid, key=lambda m: (m["achieved_reps"], m["attempted_reps"]))
    out = {
        "performed": True,
        "trial_count": len(valid),
        "best": best,
        "trials": valid,
        "attempted_reps": best["attempted_reps"],
        "achieved_reps": best["achieved_reps"],
        "target_reps": best["target_reps"],
        "completion_rate_pct": best["completion_rate_pct"],
        "mean_rep_time_sec": best["mean_rep_time_sec"],
        "rhythm_cv_pct": round(float(np.mean([m["rhythm_cv_pct"] for m in valid])), 1),
        "forefoot_left_ratio": best["forefoot_left_ratio"],
        "forefoot_right_ratio": best["forefoot_right_ratio"],
        "support_ratio_pct": round(float(np.mean([m["support_ratio_pct"] for m in valid])), 1),
    }
    if len(valid) >= 2:
        g1, g2 = valid[0]["completion_rate_pct"], valid[1]["completion_rate_pct"]
        out["group1_rate_pct"] = g1
        out["group2_rate_pct"] = g2
        out["fatigue_drop_pct"] = round(max(0.0, g1 - g2), 1)
        out["has_two_groups"] = True
    else:
        out["group1_rate_pct"] = valid[0]["completion_rate_pct"]
        out["group2_rate_pct"] = None
        out["fatigue_drop_pct"] = valid[0].get("intra_set_drop_pct", 0.0)
        out["has_two_groups"] = False
    return out


def _aggregate_single_leg(trials: List[Dict[str, Any]]) -> Dict[str, Any]:
    left_valid = [t for t in trials if t.get("side") == SIDE_LEFT and t.get("valid")]
    right_valid = [t for t in trials if t.get("side") == SIDE_RIGHT and t.get("valid")]
    if not left_valid and not right_valid:
        return {"performed": False, "left_performed": False, "right_performed": False, "trials": trials}

    best_l = max(left_valid, key=lambda m: m["hold_time_sec"]) if left_valid else None
    best_r = max(right_valid, key=lambda m: m["hold_time_sec"]) if right_valid else None

    l_time = best_l["hold_time_sec"] if best_l else 0.0
    r_time = best_r["hold_time_sec"] if best_r else 0.0

    if best_l and best_r:
        mean_time = round(0.5 * (l_time + r_time), 2)
        sym_ratio = round((min(l_time, r_time) / max(l_time, r_time) * 100.0) if max(l_time, r_time) > 1e-6 else 100.0, 1)
    elif best_l:
        mean_time = round(l_time * 0.5, 2)
        sym_ratio = 0.0
    else:
        mean_time = round(r_time * 0.5, 2)
        sym_ratio = 0.0

    all_v = left_valid + right_valid
    return {
        "performed": True,
        "left_performed": best_l is not None,
        "right_performed": best_r is not None,
        "best_left": best_l,
        "best_right": best_r,
        "trials": all_v,
        "best_left_sec": round(l_time, 2),
        "best_right_sec": round(r_time, 2),
        "best_mean_sec": mean_time,
        "left_touchdowns": best_l["touchdown_count"] if best_l else None,
        "right_touchdowns": best_r["touchdown_count"] if best_r else None,
        "symmetry_ratio_pct": sym_ratio,
        "time_diff_sec": round(abs(l_time - r_time), 2),
        "support_ratio_pct": round(float(np.mean([m["support_ratio_pct"] for m in all_v])), 1),
        "cop_left_path_mm": best_l["cop_path_mm"] if best_l else None,
        "cop_right_path_mm": best_r["cop_path_mm"] if best_r else None,
        "cop_left_area_mm2": best_l["cop_area_mm2"] if best_l else None,
        "cop_right_area_mm2": best_r["cop_area_mm2"] if best_r else None,
    }


def _aggregate_stepping(trials: List[Dict[str, Any]]) -> Dict[str, Any]:
    valid = [t for t in trials if t.get("valid") and t.get("step_count", 0) >= 2]
    if not valid:
        return {"performed": False, "trials": trials}
    # 选有效时长最长、双支撑占比更低的遍为较佳遍
    best = min(valid, key=lambda m: (-m["duration_ratio"], m["double_support_pct"]))
    out = {
        "performed": True,
        "trial_count": len(valid),
        "best": best,
        "trials": valid,
        "step_count": best["step_count"],
        "cadence_spm": best["cadence_spm"],
        "left_cadence_spm": best.get("left_cadence_spm", best["cadence_spm"]),
        "right_cadence_spm": best.get("right_cadence_spm", best["cadence_spm"]),
        "left_stance_pct": best.get("left_stance_pct", 0.0),
        "right_stance_pct": best.get("right_stance_pct", 0.0),
        "left_swing_pct": best.get("left_swing_pct", 0.0),
        "right_swing_pct": best.get("right_swing_pct", 0.0),
        "left_single_support_sec": best["left_single_support_sec"],
        "right_single_support_sec": best["right_single_support_sec"],
        "double_support_time_sec": best["double_support_time_sec"],
        "double_support_pct": best["double_support_pct"],
        "symmetry_error_pct": best["symmetry_error_pct"],
        "rhythm_cv_pct": best["rhythm_cv_pct"],
        "duration_sec": best["duration_sec"],
        "duration_ratio": best["duration_ratio"],
        "intra_cadence_drop_pct": best.get("intra_cadence_drop_pct", 0.0),
        "support_ratio_pct": round(float(np.mean([m["support_ratio_pct"] for m in valid])), 1),
    }
    if len(valid) >= 2:
        ds1, ds2 = valid[0]["double_support_pct"], valid[1]["double_support_pct"]
        out["trial2_ds_increase_pct"] = round(max(0.0, ds2 - ds1), 1)
    else:
        out["trial2_ds_increase_pct"] = None
    return out


def compute_scores_from_aggregates(
    quiet: Dict[str, Any],
    sts: Dict[str, Any],
    hr: Dict[str, Any],
    sls: Dict[str, Any],
    step: Dict[str, Any],
) -> Dict[str, Any]:
    """根据准备0 + 4动作汇总指标计算 7 维度满分 100 分及医学人形各部位得分。"""
    # --- 1. 下肢力量（25 分 = 坐站 15 + 提踵 10）---
    if sts["performed"]:
        sts_comp = sts["completion_ratio"]
        # 5次等效耗时评分（AWGS 2019: <12s 为达标线）
        sts_time_q = _piecewise(
            sts["equivalent_5_time_sec"],
            [(8.0, 1.0), (10.0, 0.96), (12.0, 0.80), (16.0, 0.55), (22.0, 0.25), (30.0, 0.10)],
        )
        sts_strength_score = round(15.0 * sts_comp * sts_time_q, 2)
        sts_sym_q = _symmetry_50_quality(sts["left_load_ratio"])
    else:
        sts_strength_score = 0.0
        sts_sym_q = 0.0

    if hr["performed"]:
        hr_rate_q = _piecewise(hr["completion_rate_pct"], [(0.0, 0.0), (50.0, 0.50), (80.0, 0.85), (90.0, 1.0), (100.0, 1.0)])
        hr_strength_score = round(10.0 * hr_rate_q, 2)
        hr_sym_q = _symmetry_50_quality(hr["forefoot_left_ratio"])
    else:
        hr_strength_score = 0.0
        hr_sym_q = 0.0

    dim_strength = round(sts_strength_score + hr_strength_score, 2)

    # --- 2. 静态平衡（20 分 = 左腿 10 + 右腿 10）---
    if sls["performed"]:
        left_sls_q = _sls_hold_quality(sls["best_left_sec"], sls["left_touchdowns"] or 0) if sls["left_performed"] else 0.0
        right_sls_q = _sls_hold_quality(sls["best_right_sec"], sls["right_touchdowns"] or 0) if sls["right_performed"] else 0.0
        dim_static = round(10.0 * left_sls_q + 10.0 * right_sls_q, 2)
        sls_sym_q = _piecewise(sls["symmetry_ratio_pct"], [(0.0, 0.0), (50.0, 0.45), (85.0, 1.0), (100.0, 1.0)]) if (sls["left_performed"] and sls["right_performed"]) else 0.0
    else:
        left_sls_q = 0.0
        right_sls_q = 0.0
        dim_static = 0.0
        sls_sym_q = 0.0

    # --- 3. 动态平衡（20 分 = 原地踏步）---
    if step["performed"]:
        ds_q = _piecewise(step["double_support_pct"], [(15.0, 1.0), (25.0, 0.90), (35.0, 0.65), (50.0, 0.30), (70.0, 0.10)])
        dim_dynamic = round(20.0 * step["duration_ratio"] * ds_q, 2)
        step_sym_q = _piecewise(step["symmetry_error_pct"], [(0.0, 1.0), (10.0, 1.0), (20.0, 0.65), (35.0, 0.25), (50.0, 0.0)])
    else:
        ds_q = 0.0
        dim_dynamic = 0.0
        step_sym_q = 0.0

    # --- 4. 步态节律（10 分 = 踏步 7 + 提踵 3）---
    if step["performed"]:
        cad = step["cadence_spm"]
        if 95.0 <= cad <= 125.0:
            cad_q = 1.0
        elif cad < 95.0:
            cad_q = _piecewise(cad, [(40.0, 0.15), (75.0, 0.65), (95.0, 1.0)])
        else:
            cad_q = _piecewise(cad, [(125.0, 1.0), (150.0, 0.70), (180.0, 0.35)])
        step_cv_q = _piecewise(step["rhythm_cv_pct"], [(0.0, 1.0), (8.0, 1.0), (15.0, 0.68), (25.0, 0.30), (40.0, 0.10)])
        step_rhythm_score = round(7.0 * step["duration_ratio"] * (0.5 * cad_q + 0.5 * step_cv_q), 2)
    else:
        step_rhythm_score = 0.0

    if hr["performed"]:
        hr_cv_q = _piecewise(hr["rhythm_cv_pct"], [(0.0, 1.0), (15.0, 1.0), (25.0, 0.65), (40.0, 0.25), (60.0, 0.10)])
        hr_rhythm_score = round(3.0 * min(1.0, hr["attempted_reps"] / 10.0) * hr_cv_q, 2)
    else:
        hr_rhythm_score = 0.0

    dim_rhythm = round(step_rhythm_score + hr_rhythm_score, 2)

    # --- 5. 左右对称（10 分 = 4 动作各 2.5 分）---
    dim_symmetry = round(2.5 * sts_sym_q + 2.5 * hr_sym_q + 2.5 * sls_sym_q + 2.5 * step_sym_q, 2)

    # --- 6. 支撑依赖（10 分 = 各已执行动作相对静立基准的脱手独立性）---
    support_ratios = [
        a["support_ratio_pct"]
        for a in (sts, hr, sls, step)
        if a["performed"]
    ]
    if support_ratios:
        avg_support_ratio = round(float(np.mean(support_ratios)), 1)
        sup_q = _piecewise(avg_support_ratio, [(0.0, 1.0), (5.0, 1.0), (15.0, 0.78), (30.0, 0.45), (50.0, 0.15), (70.0, 0.0)])
        dim_support = round(10.0 * sup_q, 2)
    else:
        avg_support_ratio = None
        dim_support = 0.0

    # --- 7. 耐力疲劳（5 分 = 提踵 3 + 坐站/踏步维持 2，单遍内前半 vs 后半即可打满 5 分）---
    if hr["performed"]:
        drop = hr["fatigue_drop_pct"]
        hr_end_q = _piecewise(drop, [(0.0, 1.0), (10.0, 1.0), (25.0, 0.60), (45.0, 0.20), (70.0, 0.0)])
        hr_comp = min(1.0, hr["attempted_reps"] / float(max(hr.get("target_reps", 10), 1)))
        hr_endurance = round(3.0 * hr_comp * hr_end_q, 2)
    else:
        hr_endurance = 0.0

    sec_endurance_parts = []
    if sts["performed"]:
        slow = sts["trial2_slowdown_pct"] if sts["trial2_slowdown_pct"] is not None else sts.get("intra_slowdown_pct", 0.0)
        sts_end_q = _piecewise(slow, [(0.0, 1.0), (10.0, 1.0), (30.0, 0.50), (60.0, 0.15)])
        sec_endurance_parts.append(sts["completion_ratio"] * sts_end_q)
    if step["performed"]:
        if step["trial2_ds_increase_pct"] is not None:
            step_end_q = _piecewise(step["trial2_ds_increase_pct"], [(0.0, 1.0), (5.0, 1.0), (15.0, 0.55), (30.0, 0.15)])
        else:
            step_end_q = _piecewise(step.get("intra_cadence_drop_pct", 0.0), [(0.0, 1.0), (8.0, 1.0), (20.0, 0.55), (40.0, 0.15)])
        sec_endurance_parts.append(step["duration_ratio"] * step_end_q)
    sec_endurance = round(2.0 * (float(np.mean(sec_endurance_parts)) if sec_endurance_parts else 0.0), 2)
    dim_endurance = round(hr_endurance + sec_endurance, 2)

    dimension_raw = {
        "lower_limb_strength": (dim_strength, not (sts["performed"] or hr["performed"])),
        "static_balance": (dim_static, not sls["performed"]),
        "dynamic_balance": (dim_dynamic, not step["performed"]),
        "gait_rhythm": (dim_rhythm, not (step["performed"] or hr["performed"])),
        "bilateral_symmetry": (dim_symmetry, not any(a["performed"] for a in (sts, hr, sls, step))),
        "support_independence": (dim_support, not bool(support_ratios)),
        "endurance_fatigue": (dim_endurance, not any(a["performed"] for a in (sts, hr, step))),
    }

    dimensions: Dict[str, Dict[str, Any]] = {}
    total_score = 0.0
    for key, (label, max_pts) in DIMENSION_WEIGHTS.items():
        val, is_missing = dimension_raw[key]
        val = round(max(0.0, min(max_pts, val)), 1)
        total_score += val
        ratio = (val / max_pts) if max_pts > 0 else 0.0
        tier = score_tier_style(ratio, missing=is_missing)
        dimensions[key] = {
            "key": key,
            "label": label,
            "score": val,
            "max_score": max_pts,
            "ratio": round(ratio, 3),
            "missing": is_missing,
            **tier,
        }
    total_score = round(min(100.0, total_score), 1)

    # ==================== 医学人形图分部位得分（左/右分侧，缺失=0分灰）====================
    def make_part(part_key: str, label: str, score: float, max_score: float, missing: bool, detail: str) -> Dict[str, Any]:
        s = 0.0 if missing else round(max(0.0, min(max_score, score)), 1)
        r = 0.0 if (missing or max_score <= 0) else (s / max_score)
        tier = score_tier_style(r, missing=missing)
        return {
            "key": part_key,
            "label": label,
            "score": s,
            "max_score": max_score,
            "ratio": round(r, 3),
            "missing": missing,
            "detail": detail,
            **tier,
        }

    # 左/右大腿（坐站力量 × 该侧承重贡献，各占 10 分）
    if sts["performed"]:
        sts_base_ratio = sts_strength_score / 15.0
        l_share = min(1.0, sts["left_load_ratio"] / 48.0)
        r_share = min(1.0, sts["right_load_ratio"] / 48.0)
        left_thigh = make_part("left_thigh", "左大腿（坐站肌力）", 10.0 * sts_base_ratio * (0.65 + 0.35 * l_share), 10.0, False,
                               f"坐站 {sts['total_time_sec']:.1f}s / 左负重 {sts['left_load_ratio']:.1f}%")
        right_thigh = make_part("right_thigh", "右大腿（坐站肌力）", 10.0 * sts_base_ratio * (0.65 + 0.35 * r_share), 10.0, False,
                                f"坐站 {sts['total_time_sec']:.1f}s / 右负重 {sts['right_load_ratio']:.1f}%")
    else:
        left_thigh = make_part("left_thigh", "左大腿（坐站肌力）", 0.0, 10.0, True, "坐站起立未测")
        right_thigh = make_part("right_thigh", "右大腿（坐站肌力）", 0.0, 10.0, True, "坐站起立未测")

    # 左/右小腿与踝（提踵力量+耐力 × 前掌该侧承重，各占 10 分）
    if hr["performed"]:
        hr_base_ratio = (hr_strength_score + hr_endurance) / 13.0
        lf_share = min(1.0, hr["forefoot_left_ratio"] / 48.0)
        rf_share = min(1.0, hr["forefoot_right_ratio"] / 48.0)
        left_calf = make_part("left_calf", "左小腿与踝（提踵）", 10.0 * hr_base_ratio * (0.65 + 0.35 * lf_share), 10.0, False,
                              f"到位率 {hr['completion_rate_pct']:.0f}% / 左前掌 {hr['forefoot_left_ratio']:.1f}%")
        right_calf = make_part("right_calf", "右小腿与踝（提踵）", 10.0 * hr_base_ratio * (0.65 + 0.35 * rf_share), 10.0, False,
                               f"到位率 {hr['completion_rate_pct']:.0f}% / 右前掌 {hr['forefoot_right_ratio']:.1f}%")
    else:
        left_calf = make_part("left_calf", "左小腿与踝（提踵）", 0.0, 10.0, True, "提踵未测")
        right_calf = make_part("right_calf", "右小腿与踝（提踵）", 0.0, 10.0, True, "提踵未测")

    # 左/右静态平衡（单腿站立，各占 10 分）
    if sls["performed"] and sls["left_performed"]:
        left_balance = make_part("left_balance", "左侧静态平衡", 10.0 * left_sls_q, 10.0, False,
                                 f"左腿保持 {sls['best_left_sec']:.1f}s")
    else:
        left_balance = make_part("left_balance", "左侧静态平衡", 0.0, 10.0, True, "左单腿未测")

    if sls["performed"] and sls["right_performed"]:
        right_balance = make_part("right_balance", "右侧静态平衡", 10.0 * right_sls_q, 10.0, False,
                                  f"右腿保持 {sls['best_right_sec']:.1f}s")
    else:
        right_balance = make_part("right_balance", "右侧静态平衡", 0.0, 10.0, True, "右单腿未测")

    # 双足动态步态与节律（原地踏步，占 30 分）
    if step["performed"]:
        gait_ratio = (dim_dynamic + step_rhythm_score) / 27.0
        dynamic_gait = make_part("dynamic_gait", "双足动态步态（踏步）", 30.0 * gait_ratio, 30.0, False,
                                 f"步频 {step['cadence_spm']:.0f} 步/分 / 双支撑 {step['double_support_pct']:.1f}%")
    else:
        dynamic_gait = make_part("dynamic_gait", "双足动态步态（踏步）", 0.0, 30.0, True, "原地踏步未测")

    # 上肢扶手独立性（支撑依赖，占 10 分）
    if support_ratios:
        upper_support = make_part("upper_support", "上肢脱手独立性", dim_support, 10.0, False,
                                  f"手扶分担 {avg_support_ratio:.1f}%")
    else:
        upper_support = make_part("upper_support", "上肢脱手独立性", 0.0, 10.0, True, "无动态动作数据")

    body_parts = {
        "upper_support": upper_support,
        "left_thigh": left_thigh,
        "right_thigh": right_thigh,
        "left_calf": left_calf,
        "right_calf": right_calf,
        "left_balance": left_balance,
        "right_balance": right_balance,
        "dynamic_gait": dynamic_gait,
    }

    action_metrics = {
        "quiet_stand": quiet,
        "sit_to_stand": sts,
        "heel_raise": hr,
        "single_leg": sls,
        "stepping": step,
        "avg_support_ratio_pct": avg_support_ratio,
        "completed_action_count": sum(1 for a in (sts, hr, sls, step) if a["performed"]),
        "missing_actions": [
            name for name, a in (
                ("坐站起立", sts), ("提踵", hr), ("单腿站立", sls), ("原地踏步", step),
            ) if not a["performed"]
        ],
    }

    return {
        "total_score": total_score,
        "dimensions": dimensions,
        "body_parts": body_parts,
        "action_metrics": action_metrics,
    }


def evaluate_session_trials(
    trials_rows: List[Dict[str, Any]],
    session_info: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    从数据库中的试次列表加载 CSV（或复用已计算的 trial_metrics），完成整次会话的 7 维度 100 分评估。
    """
    session_info = session_info or {}
    mat_rot = int(session_info.get("mat_rotation_deg", DEFAULT_MAT_PROFILE.default_rotation_deg))
    baseline_assisted = bool(session_info.get("baseline_assisted", False))

    # 1. 先解析准备 0（静立称重）建立体重基准 F_base 与双足分界列
    quiet_metrics: Dict[str, Any] = {
        "performed": False,
        "baseline_total_load": float(session_info.get("baseline_total_load") or 0.0),
        "assisted": baseline_assisted,
        "split_col": None,
    }
    quiet_facing = FACING_AWAY_CHAIR
    for tr in trials_rows:
        if tr["action_code"] == ACTION_QUIET_STAND and tr["status"] == "completed":
            quiet_facing = tr.get("facing") or FACING_AWAY_CHAIR
            if tr.get("data_file_path"):
                rec = load_trial_csv(tr["data_file_path"], facing=tr.get("facing"), mat_rotation_deg=mat_rot)
                qm = analyze_trial_recording(ACTION_QUIET_STAND, rec, assisted=baseline_assisted)
                quiet_metrics = {**qm, "performed": True}
            elif tr.get("trial_metrics"):
                quiet_metrics = {**tr["trial_metrics"], "performed": True}
            break

    baseline_load = float(quiet_metrics.get("baseline_total_load") or 0.0)
    hint_split = quiet_metrics.get("split_col")

    # 2. 按动作归类解析全部已完成试次
    grouped: Dict[str, List[Dict[str, Any]]] = {
        ACTION_SIT_TO_STAND: [],
        ACTION_HEEL_RAISE: [],
        ACTION_SINGLE_LEG: [],
        ACTION_STEPPING: [],
    }
    for tr in trials_rows:
        code = tr["action_code"]
        if code not in grouped or tr["status"] != "completed":
            continue
        if tr.get("data_file_path"):
            tr_facing = tr.get("facing") or FACING_AWAY_CHAIR
            rec = load_trial_csv(tr["data_file_path"], facing=tr_facing, mat_rotation_deg=mat_rot)
            # 仅在物理左右轴与静立称重一致（同朝向）时复用 hint_split_col，避免跨 900mm/1650mm 轴误传
            same_axis_hint = hint_split if tr_facing == quiet_facing else None
            tm = analyze_trial_recording(
                code, rec, baseline_load=baseline_load, side=tr.get("side", "BOTH"), hint_split_col=same_axis_hint,
            )
            tm["trial_index"] = tr.get("trial_index", 1)
            tm["support_mode"] = tr.get("support_mode", "NONE")
            tm["label"] = tr.get("label", "")
            grouped[code].append(tm)
        elif tr.get("trial_metrics"):
            tm = dict(tr["trial_metrics"])
            tm.setdefault("trial_index", tr.get("trial_index", 1))
            tm.setdefault("support_mode", tr.get("support_mode", "NONE"))
            tm.setdefault("label", tr.get("label", ""))
            grouped[code].append(tm)

    sts_agg = _aggregate_sit_to_stand(grouped[ACTION_SIT_TO_STAND])
    hr_agg = _aggregate_heel_raise(grouped[ACTION_HEEL_RAISE])
    sls_agg = _aggregate_single_leg(grouped[ACTION_SINGLE_LEG])
    step_agg = _aggregate_stepping(grouped[ACTION_STEPPING])

    return compute_scores_from_aggregates(quiet_metrics, sts_agg, hr_agg, sls_agg, step_agg)
