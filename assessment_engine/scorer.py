#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
V2.0 七维度满分 100 分唯一评分模型与五态评估聚合器。

核心规则：
  1. C2 唯一评分体系：7 维度固定权重（下肢力量 25 + 静态平衡 20 + 动态平衡 20 + 步态节律 10 + 左右对称 10 + 支撑依赖 10 + 耐力疲劳 5 = 100 分）
     人形图不再独立计算第二套 100 分，仅映射对应动作/部位的客观实测核心值与统一等级颜色。
  2. C1 五态定义：已完成、尝试未完成（按实际结果计分）；跳过、不适用、采集无效（均不计分）。
     必做适用动作未全部有效（存在跳过/采集无效/待采集）时不出综合评分（total_score = None，显示“评估不完整”）。
     存在“不适用”动作（如功能受限型单腿站立，或轻扶基准下支撑依赖不计算）时，将剩余适用维度得分等比例归一化折算为 100 分制。
  3. C3 支撑依赖按各动作所选支撑方式（不扶/单手扶/双手扶）对照运行时可配置参考值独立计分。
  4. B4 多遍/多组取值规则：
     - 坐站起立：取较快一遍（优先完成次数最多中耗时最短）
     - 提踵：两组分别显示，基础指标取较佳组，两组差值用于耐力疲劳
     - 单腿站立：每侧取较长一次（按分型上限 30s / 10s / 15s 计分）
     - 原地踏步：多遍均有效时取两遍均值
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

import numpy as np

from assessment_config import get_runtime_options, get_runtime_references
from assessment_protocol import (
    ACTION_HEEL_RAISE,
    ACTION_QUIET_STAND,
    ACTION_SINGLE_LEG,
    ACTION_SIT_TO_STAND,
    ACTION_STEPPING,
    DIMENSION_WEIGHTS,
    DYNAMIC_ACTION_ORDER,
    SCORABLE_STATUSES,
    SIDE_LEFT,
    SIDE_RIGHT,
    STATUS_ATTEMPTED_INCOMPLETE,
    STATUS_COMPLETED,
    STATUS_INVALID,
    STATUS_NOT_APPLICABLE,
    STATUS_SKIPPED,
    is_unassisted_support,
    normalize_population_type,
    score_tier_style,
    support_category,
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
    """50:50 负重对称性得分率（0~1）：偏差 <=5% 满分，>=28% 归零。"""
    dev = abs(left_ratio - 50.0)
    return _piecewise(dev, [(0.0, 1.0), (5.0, 1.0), (12.0, 0.65), (20.0, 0.25), (28.0, 0.0)])


def _sls_hold_quality(hold_sec: float, touchdown_count: int = 0, cap_sec: float = 15.0) -> float:
    """按分型单腿计时上限（10s / 15s / 30s）计算单腿静态平衡得分率（0~1）。"""
    cap = float(cap_sec or 15.0)
    if cap <= 10.5:
        pts = [(0.0, 0.0), (2.0, 0.30), (5.0, 0.65), (8.0, 0.88), (10.0, 1.0)]
    elif cap >= 25.0:
        pts = [(0.0, 0.0), (2.0, 0.20), (5.0, 0.50), (12.0, 0.72), (20.0, 0.88), (30.0, 1.0)]
    else:
        pts = [(0.0, 0.0), (2.0, 0.25), (5.0, 0.55), (10.0, 0.80), (15.0, 1.0)]
    base = _piecewise(hold_sec, pts)
    if touchdown_count > 1:
        base = max(0.0, base - 0.05 * (touchdown_count - 1))
    return base


def _support_ratio_quality(ratio_pct: float, mode: Optional[str], refs: Dict[str, Any]) -> float:
    """C3：按所选支撑方式（不扶/单手扶/双手扶）对照可配置参考上限计算支撑独立性得分率（0~1）。"""
    cat = support_category(mode)
    if cat == "two_hands":
        lim = float(getattr(refs.get("support_ratio_two_hands"), "high", 45.0) or 45.0)
    elif cat == "one_hand":
        lim = float(getattr(refs.get("support_ratio_one_hand"), "high", 25.0) or 25.0)
    else:
        lim = float(getattr(refs.get("support_ratio_none"), "high", 5.0) or 5.0)
    return _piecewise(
        float(ratio_pct),
        [(0.0, 1.0), (lim, 1.0), (lim + 15.0, 0.72), (lim + 30.0, 0.40), (lim + 50.0, 0.0)],
    )


def _resolve_action_status(raw_trials: List[Dict[str, Any]], valid_trials: List[Dict[str, Any]]) -> str:
    if valid_trials:
        if any(t.get("trial_status") == STATUS_COMPLETED for t in valid_trials):
            return STATUS_COMPLETED
        return STATUS_ATTEMPTED_INCOMPLETE
    if not raw_trials:
        return STATUS_SKIPPED
    statuses = [t.get("status", STATUS_SKIPPED) for t in raw_trials]
    if all(s == STATUS_NOT_APPLICABLE for s in statuses):
        return STATUS_NOT_APPLICABLE
    if any(s == STATUS_INVALID for s in statuses):
        return STATUS_INVALID
    return STATUS_SKIPPED


def _mean_or_none(vals: List[Optional[float]], digits: int = 1) -> Optional[float]:
    clean = [float(v) for v in vals if v is not None]
    if not clean:
        return None
    return round(float(np.mean(clean)), digits)


def _planned_count(raw_trials: List[Dict[str, Any]], valid_count: int) -> int:
    if not raw_trials:
        return valid_count
    return sum(1 for t in raw_trials if t.get("status") != STATUS_NOT_APPLICABLE)


def _aggregate_sit_to_stand(valid: List[Dict[str, Any]], raw_trials: List[Dict[str, Any]]) -> Dict[str, Any]:
    action_status = _resolve_action_status(raw_trials, valid)
    planned = _planned_count(raw_trials, len(valid))
    if not valid:
        return {
            "performed": False, "status": action_status, "trials": [], "raw_trials": raw_trials,
            "trial_count": 0, "planned_trial_count": planned, "under_planned": False,
        }

    # B4：坐站取较快一遍（优先完成次数最多，同次数耗时最短）
    with_reps = [t for t in valid if t.get("completed_reps", 0) > 0]
    best = min(with_reps, key=lambda m: (-m["completed_reps"], m["total_time_sec"])) if with_reps else valid[0]

    out = {
        "performed": True,
        "status": action_status,
        "trial_count": len(valid),
        "planned_trial_count": planned,
        "under_planned": planned > 0 and len(valid) < planned,
        "best": best,
        "trials": valid,
        "raw_trials": raw_trials,
        "completed_reps": best.get("completed_reps", 0),
        "detected_reps": best.get("detected_reps", best.get("completed_reps", 0)),
        "target_reps": best.get("target_reps", 5),
        "completion_ratio": best.get("completion_ratio", 0.0),
        "total_time_sec": best.get("total_time_sec", 0.0),
        "equivalent_5_time_sec": best.get("equivalent_5_time_sec", 0.0),
        "mean_rep_time_sec": best.get("mean_rep_time_sec", 0.0),
        "rep_durations": best.get("rep_durations", []),
        "left_load_ratio": best.get("left_load_ratio"),
        "right_load_ratio": best.get("right_load_ratio"),
        "support_ratio_pct": _mean_or_none([m.get("support_ratio_pct") for m in valid], 1),
        "support_mode": best.get("support_mode", "CHEST_CROSS"),
    }
    if len(with_reps) >= 2:
        t1, t2 = with_reps[0]["equivalent_5_time_sec"], with_reps[1]["equivalent_5_time_sec"]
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


def _aggregate_heel_raise(valid: List[Dict[str, Any]], raw_trials: List[Dict[str, Any]]) -> Dict[str, Any]:
    action_status = _resolve_action_status(raw_trials, valid)
    planned = _planned_count(raw_trials, len(valid))
    if not valid:
        return {
            "performed": False, "status": action_status, "trials": [], "raw_trials": raw_trials,
            "trial_count": 0, "planned_trial_count": planned, "under_planned": False,
        }

    # B4：提踵两组分别显示，基础指标取较佳组，两组差值用于耐力疲劳
    with_reps = [t for t in valid if t.get("attempted_reps", 0) > 0]
    best = max(with_reps, key=lambda m: (m["achieved_reps"], m["attempted_reps"])) if with_reps else valid[0]

    out = {
        "performed": True,
        "status": action_status,
        "trial_count": len(valid),
        "planned_trial_count": planned,
        "under_planned": planned > 0 and len(valid) < planned,
        "best": best,
        "trials": valid,
        "raw_trials": raw_trials,
        "attempted_reps": best.get("attempted_reps", 0),
        "achieved_reps": best.get("achieved_reps", 0),
        "total_attempted_reps": best.get("total_attempted_reps", best.get("attempted_reps", 0)),
        "target_reps": best.get("target_reps", 10),
        "completion_rate_pct": best.get("completion_rate_pct", 0.0),
        "mean_rep_time_sec": best.get("mean_rep_time_sec", 0.0),
        "rhythm_cv_pct": round(float(np.mean([m.get("rhythm_cv_pct", 0.0) for m in with_reps])), 1) if with_reps else 0.0,
        "forefoot_left_ratio": best.get("forefoot_left_ratio"),
        "forefoot_right_ratio": best.get("forefoot_right_ratio"),
        "support_ratio_pct": _mean_or_none([m.get("support_ratio_pct") for m in valid], 1),
        "support_mode": best.get("support_mode", "NONE"),
    }
    if len(valid) >= 2:
        g1 = float(valid[0].get("completion_rate_pct", 0.0))
        g2 = float(valid[1].get("completion_rate_pct", 0.0))
        out["group1_rate_pct"] = round(g1, 1)
        out["group2_rate_pct"] = round(g2, 1)
        out["group2_change_pct"] = round(g2 - g1, 1)
        out["fatigue_drop_pct"] = round(max(0.0, g1 - g2), 1)
        out["has_two_groups"] = True
    else:
        g1 = float(valid[0].get("completion_rate_pct", 0.0))
        drop = float(valid[0].get("intra_set_drop_pct", 0.0))
        out["group1_rate_pct"] = round(g1, 1)
        out["group2_rate_pct"] = None
        out["group2_change_pct"] = round(-drop, 1)
        out["fatigue_drop_pct"] = round(drop, 1)
        out["has_two_groups"] = False
    return out


def _aggregate_single_leg(valid: List[Dict[str, Any]], raw_trials: List[Dict[str, Any]]) -> Dict[str, Any]:
    left_raw = [t for t in raw_trials if t.get("side") == SIDE_LEFT]
    right_raw = [t for t in raw_trials if t.get("side") == SIDE_RIGHT]
    left_valid = [t for t in valid if t.get("side") == SIDE_LEFT]
    right_valid = [t for t in valid if t.get("side") == SIDE_RIGHT]

    left_status = _resolve_action_status(left_raw, left_valid)
    right_status = _resolve_action_status(right_raw, right_valid)
    overall_status = _resolve_action_status(raw_trials, valid)
    planned = _planned_count(raw_trials, len(valid))

    if not left_valid and not right_valid:
        return {
            "performed": False,
            "status": overall_status,
            "left_status": left_status,
            "right_status": right_status,
            "left_performed": False,
            "right_performed": False,
            "trial_count": 0,
            "planned_trial_count": planned,
            "under_planned": False,
            "trials": [],
            "raw_trials": raw_trials,
        }

    # B4：单腿每侧取较长一次
    best_l = max(left_valid, key=lambda m: m.get("hold_time_sec", 0.0)) if left_valid else None
    best_r = max(right_valid, key=lambda m: m.get("hold_time_sec", 0.0)) if right_valid else None

    l_time = float(best_l["hold_time_sec"]) if best_l else 0.0
    r_time = float(best_r["hold_time_sec"]) if best_r else 0.0

    if best_l and best_r:
        mean_time = round(0.5 * (l_time + r_time), 2)
    elif best_l:
        mean_time = round(l_time, 2)
    else:
        mean_time = round(r_time, 2)

    # C7：任一侧为 0 或未测时，对称比设为 None（显示“无法计算”，不单独列为异常）
    if best_l and best_r and l_time > 1e-6 and r_time > 1e-6:
        sym_ratio: Optional[float] = round(min(l_time, r_time) / max(l_time, r_time) * 100.0, 1)
    else:
        sym_ratio = None

    all_v = left_valid + right_valid
    support_mode = (best_l or best_r or {}).get("support_mode", "NONE")
    return {
        "performed": True,
        "status": overall_status,
        "left_status": left_status,
        "right_status": right_status,
        "left_performed": best_l is not None,
        "right_performed": best_r is not None,
        "trial_count": len(all_v),
        "planned_trial_count": planned,
        "under_planned": planned > 0 and len(all_v) < planned,
        "best_left": best_l,
        "best_right": best_r,
        "left_trials": left_valid,
        "right_trials": right_valid,
        "trials": all_v,
        "raw_trials": raw_trials,
        "best_left_sec": round(l_time, 2) if best_l is not None else None,
        "best_right_sec": round(r_time, 2) if best_r is not None else None,
        "best_mean_sec": mean_time,
        "left_touchdowns": best_l.get("touchdown_count", 0) if best_l else None,
        "right_touchdowns": best_r.get("touchdown_count", 0) if best_r else None,
        "left_truncated_early": bool(best_l.get("truncated_early", False)) if best_l else False,
        "right_truncated_early": bool(best_r.get("truncated_early", False)) if best_r else False,
        "left_ended_by": best_l.get("ended_by", "") if best_l else "",
        "right_ended_by": best_r.get("ended_by", "") if best_r else "",
        "left_wrong_side": bool(best_l.get("wrong_side_detected", False)) if best_l else False,
        "right_wrong_side": bool(best_r.get("wrong_side_detected", False)) if best_r else False,
        "symmetry_ratio_pct": sym_ratio,
        "time_diff_sec": round(abs(l_time - r_time), 2) if (best_l and best_r) else None,
        "support_ratio_pct": _mean_or_none([m.get("support_ratio_pct") for m in all_v], 1),
        "support_mode": support_mode,
        "cop_left_path_mm": best_l.get("cop_path_mm") if best_l else None,
        "cop_right_path_mm": best_r.get("cop_path_mm") if best_r else None,
        "cop_left_area_mm2": best_l.get("cop_area_mm2") if best_l else None,
        "cop_right_area_mm2": best_r.get("cop_area_mm2") if best_r else None,
    }


def _aggregate_stepping(valid: List[Dict[str, Any]], raw_trials: List[Dict[str, Any]]) -> Dict[str, Any]:
    action_status = _resolve_action_status(raw_trials, valid)
    planned = _planned_count(raw_trials, len(valid))
    scorable = [t for t in valid if t.get("step_count", 0) >= 2]
    if not scorable:
        if valid and action_status == STATUS_ATTEMPTED_INCOMPLETE:
            first = valid[0]
            return {
                "performed": True,
                "has_valid_steps": False,
                "status": STATUS_ATTEMPTED_INCOMPLETE,
                "trial_count": len(valid),
                "planned_trial_count": planned,
                "under_planned": planned > 0 and len(valid) < planned,
                "best": first,
                "trials": valid,
                "raw_trials": raw_trials,
                "step_count": int(first.get("step_count", 0)),
                "left_step_count": int(first.get("left_step_count", 0)),
                "right_step_count": int(first.get("right_step_count", 0)),
                "cadence_spm": float(first.get("cadence_spm", 0.0)),
                "left_stance_pct": float(first.get("left_stance_pct", 100.0)),
                "right_stance_pct": float(first.get("right_stance_pct", 100.0)),
                "left_swing_pct": float(first.get("left_swing_pct", 0.0)),
                "right_swing_pct": float(first.get("right_swing_pct", 0.0)),
                "left_single_support_sec": float(first.get("left_single_support_sec", 0.0)),
                "right_single_support_sec": float(first.get("right_single_support_sec", 0.0)),
                "double_support_time_sec": float(first.get("double_support_time_sec", 0.0)),
                "double_support_pct": float(first.get("double_support_pct", 100.0)),
                "symmetry_error_pct": None,
                "rhythm_cv_pct": float(first.get("rhythm_cv_pct", 0.0)),
                "duration_sec": float(first.get("duration_sec", 0.0)),
                "effective_duration_sec": float(first.get("effective_duration_sec", first.get("duration_sec", 0.0))),
                "duration_ratio": float(first.get("duration_ratio", 0.0)),
                "intra_cadence_drop_pct": 0.0,
                "support_ratio_pct": _mean_or_none([m.get("support_ratio_pct") for m in valid], 1),
                "support_mode": first.get("support_mode", "NONE"),
                "trial2_ds_increase_pct": None,
            }
        return {
            "performed": False, "has_valid_steps": False, "status": action_status,
            "trial_count": 0, "planned_trial_count": planned, "under_planned": False,
            "trials": [], "raw_trials": raw_trials,
        }

    # B4 & N4：踏步多遍有效时取均值，且总步数、左右步数与步频严格满足 步频 = 总步数 / 有效时长 * 60
    best = min(scorable, key=lambda m: (-float(m.get("duration_ratio", 1.0)), float(m.get("double_support_pct", 100.0))))
    avg_left_steps = int(round(float(np.mean([m.get("left_step_count", m.get("step_count", 0) // 2) for m in scorable]))))
    avg_right_steps = int(round(float(np.mean([m.get("right_step_count", m.get("step_count", 0) - m.get("step_count", 0) // 2) for m in scorable]))))
    avg_steps = avg_left_steps + avg_right_steps if len(scorable) == 1 else int(round(float(np.mean([m.get("step_count", 0) for m in scorable]))))
    eff_durs = [float(m.get("effective_duration_sec") or m.get("duration_sec") or 0.0) for m in scorable]
    avg_eff_dur = round(float(np.mean(eff_durs)), 2) if eff_durs else 0.0
    if len(scorable) == 1 and best.get("cadence_spm") is not None:
        unified_cad = round(float(best["cadence_spm"]), 1)
    elif avg_eff_dur > 0.5:
        unified_cad = round(avg_steps / avg_eff_dur * 60.0, 1)
    else:
        unified_cad = round(float(np.mean([m.get("cadence_spm", 0.0) for m in scorable])), 1)

    out = {
        "performed": True,
        "has_valid_steps": True,
        "status": action_status,
        "trial_count": len(scorable),
        "planned_trial_count": planned,
        "under_planned": planned > 0 and len(scorable) < planned,
        "best": best,
        "trials": scorable,
        "raw_trials": raw_trials,
        "step_count": avg_steps,
        "left_step_count": avg_left_steps,
        "right_step_count": avg_right_steps,
        "cadence_spm": unified_cad,
        "left_stance_pct": round(float(np.mean([m.get("left_stance_pct", 0.0) for m in scorable])), 1),
        "right_stance_pct": round(float(np.mean([m.get("right_stance_pct", 0.0) for m in scorable])), 1),
        "left_swing_pct": round(float(np.mean([m.get("left_swing_pct", 0.0) for m in scorable])), 1),
        "right_swing_pct": round(float(np.mean([m.get("right_swing_pct", 0.0) for m in scorable])), 1),
        "left_single_support_sec": round(float(np.mean([m.get("left_single_support_sec", 0.0) for m in scorable])), 3),
        "right_single_support_sec": round(float(np.mean([m.get("right_single_support_sec", 0.0) for m in scorable])), 3),
        "double_support_time_sec": round(float(np.mean([m.get("double_support_time_sec", 0.0) for m in scorable])), 3),
        "double_support_pct": round(float(np.mean([m.get("double_support_pct", 0.0) for m in scorable])), 1),
        "symmetry_error_pct": round(float(np.mean([m.get("symmetry_error_pct", 0.0) for m in scorable])), 1),
        "rhythm_cv_pct": round(float(np.mean([m.get("rhythm_cv_pct", 0.0) for m in scorable])), 1),
        "duration_sec": round(float(np.mean([m.get("duration_sec", 0.0) for m in scorable])), 2),
        "effective_duration_sec": avg_eff_dur,
        "duration_ratio": round(float(np.mean([m.get("duration_ratio", 1.0) for m in scorable])), 3),
        "intra_cadence_drop_pct": round(float(np.mean([m.get("intra_cadence_drop_pct", 0.0) for m in scorable])), 1),
        "support_ratio_pct": _mean_or_none([m.get("support_ratio_pct") for m in scorable], 1),
        "support_mode": best.get("support_mode", "NONE"),
    }
    if len(scorable) >= 2:
        ds1, ds2 = scorable[0]["double_support_pct"], scorable[1]["double_support_pct"]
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
    sls_cap_sec: float = 15.0,
    runtime_refs: Optional[Dict[str, Any]] = None,
    runtime_options: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    根据静立称重 + 4 动作汇总指标计算唯一七维度 100 分体系，
    并按五态（已完成 / 尝试未完成 / 跳过 / 不适用 / 采集无效）+ N5 手动终止未测满判定评估完整性与归一化总分。
    """
    refs = runtime_refs or get_runtime_references()
    opts = dict(get_runtime_options())
    if runtime_options:
        opts.update(runtime_options)
    rate_stepping_with_walk_ref = bool(opts.get("rate_stepping_with_walk_ref", False))
    sts_status = sts.get("status", STATUS_SKIPPED)
    hr_status = hr.get("status", STATUS_SKIPPED)
    sls_status = sls.get("status", STATUS_SKIPPED)
    step_status = step.get("status", STATUS_SKIPPED)

    # --- 1. 下肢力量（25 分 = 坐站 15 + 提踵 10）---
    sts_has_reps = sts["performed"] and sts.get("completed_reps", 0) > 0
    if sts_has_reps:
        sts_comp = sts["completion_ratio"]
        sts_cut = float(getattr(refs.get("sts_total_time"), "high", 12.0) or 12.0)
        sts_time_q = _piecewise(
            sts["equivalent_5_time_sec"],
            [(sts_cut * 0.67, 1.0), (sts_cut * 0.83, 0.96), (sts_cut, 0.80), (sts_cut * 1.33, 0.55), (sts_cut * 1.83, 0.25), (sts_cut * 2.5, 0.10)],
        )
        sts_strength_score = round(15.0 * sts_comp * sts_time_q, 2)
        sts_sym_q = _symmetry_50_quality(sts["left_load_ratio"]) if sts.get("left_load_ratio") is not None else 0.0
    else:
        sts_strength_score = 0.0
        sts_sym_q = 0.0

    hr_has_reps = hr["performed"] and hr.get("attempted_reps", 0) > 0
    if hr_has_reps:
        hr_rate_ref = float(getattr(refs.get("hr_completion_rate"), "low", 90.0) or 90.0)
        hr_rate_q = _piecewise(hr["completion_rate_pct"], [(0.0, 0.0), (hr_rate_ref * 0.55, 0.50), (hr_rate_ref * 0.88, 0.85), (hr_rate_ref, 1.0), (100.0, 1.0)])
        hr_strength_score = round(10.0 * hr_rate_q, 2)
        hr_sym_q = _symmetry_50_quality(hr["forefoot_left_ratio"]) if hr.get("forefoot_left_ratio") is not None else 0.0
    else:
        hr_strength_score = 0.0
        hr_sym_q = 0.0

    strength_app_max = (15.0 if sts_status != STATUS_NOT_APPLICABLE else 0.0) + (10.0 if hr_status != STATUS_NOT_APPLICABLE else 0.0)
    strength_perf_max = (15.0 if sts["performed"] else 0.0) + (10.0 if hr["performed"] else 0.0)
    dim_strength = round(sts_strength_score + hr_strength_score, 2)

    # --- 2. 静态平衡（20 分 = 左腿 10 + 右腿 10；N5 手动提前终止未测满侧不参与评级与计分）---
    l_trunc = bool(sls.get("left_truncated_early"))
    r_trunc = bool(sls.get("right_truncated_early"))
    sls_any_truncated = bool((sls.get("left_performed") and l_trunc) or (sls.get("right_performed") and r_trunc))
    static_all_truncated = False
    if sls_status == STATUS_NOT_APPLICABLE:
        left_sls_q = 0.0
        right_sls_q = 0.0
        dim_static = 0.0
        static_app_max = 0.0
        static_perf_max = 0.0
        sls_sym_q = 0.0
        sls_sym_calculable = False
    elif sls["performed"]:
        l_na = sls.get("left_status") == STATUS_NOT_APPLICABLE
        r_na = sls.get("right_status") == STATUS_NOT_APPLICABLE
        l_scorable = bool(sls["left_performed"] and not l_trunc)
        r_scorable = bool(sls["right_performed"] and not r_trunc)
        left_sls_q = _sls_hold_quality(sls["best_left_sec"] or 0.0, sls["left_touchdowns"] or 0, cap_sec=sls_cap_sec) if l_scorable else 0.0
        right_sls_q = _sls_hold_quality(sls["best_right_sec"] or 0.0, sls["right_touchdowns"] or 0, cap_sec=sls_cap_sec) if r_scorable else 0.0
        dim_static = round(10.0 * left_sls_q + 10.0 * right_sls_q, 2)
        static_app_max = (0.0 if l_na else 10.0) + (0.0 if r_na else 10.0)
        static_perf_max = (10.0 if l_scorable else 0.0) + (10.0 if r_scorable else 0.0)
        static_all_truncated = (static_perf_max <= 0.0) and sls_any_truncated
        # N5：任一侧手动提前终止未测满时，不拿截断值计算单腿对称分，防止产生虚假 100% 对称分
        if sls["symmetry_ratio_pct"] is not None and not l_trunc and not r_trunc:
            sls_sym_ref = float(getattr(refs.get("sls_symmetry_ratio"), "low", 85.0) or 85.0)
            sls_sym_q = _piecewise(sls["symmetry_ratio_pct"], [(0.0, 0.0), (50.0, 0.45), (sls_sym_ref, 1.0), (100.0, 1.0)])
            sls_sym_calculable = True
        else:
            # C7 / N5：任一侧为 0、未测或未测满时，对称比不计分，不重复扣分
            sls_sym_q = 0.0
            sls_sym_calculable = False
    else:
        left_sls_q = 0.0
        right_sls_q = 0.0
        dim_static = 0.0
        static_app_max = 20.0
        static_perf_max = 0.0
        sls_sym_q = 0.0
        sls_sym_calculable = False

    # --- 3. 动态平衡（20 分 = 原地踏步）---
    step_has_steps = step["performed"] and step.get("has_valid_steps", True) and step.get("step_count", 0) >= 2
    if step_status == STATUS_NOT_APPLICABLE:
        dim_dynamic = 0.0
        dynamic_app_max = 0.0
        dynamic_perf_max = 0.0
        step_sym_q = 0.0
    elif step_has_steps:
        ds_ref = float(getattr(refs.get("step_double_support_pct"), "high", 25.0) or 25.0)
        ds_q = _piecewise(step["double_support_pct"], [(ds_ref * 0.6, 1.0), (ds_ref, 0.90), (ds_ref + 10.0, 0.65), (ds_ref + 25.0, 0.30), (ds_ref + 45.0, 0.10)])
        dim_dynamic = round(20.0 * step["duration_ratio"] * ds_q, 2)
        dynamic_app_max = 20.0
        dynamic_perf_max = 20.0
        sym_err_ref = float(getattr(refs.get("step_symmetry_error"), "high", 10.0) or 10.0)
        step_sym_q = _piecewise(step["symmetry_error_pct"], [(0.0, 1.0), (sym_err_ref, 1.0), (sym_err_ref + 10.0, 0.65), (sym_err_ref + 25.0, 0.25), (sym_err_ref + 40.0, 0.0)])
    elif step["performed"]:
        # 尝试未完成且步数 <2：动态平衡记 0 分，有效分母 20.0
        dim_dynamic = 0.0
        dynamic_app_max = 20.0
        dynamic_perf_max = 20.0
        step_sym_q = 0.0
    else:
        dim_dynamic = 0.0
        dynamic_app_max = 20.0
        dynamic_perf_max = 0.0
        step_sym_q = 0.0

    # --- 4. 步态节律（10 分 = 踏步 7 + 提踵 3；N13 默认不拿借用行走步频 95–125 扣分）---
    if step_has_steps:
        cv_ref = float(getattr(refs.get("step_rhythm_cv"), "high", 8.0) or 8.0)
        step_cv_q = _piecewise(step["rhythm_cv_pct"], [(0.0, 1.0), (cv_ref, 1.0), (cv_ref + 7.0, 0.68), (cv_ref + 17.0, 0.30), (cv_ref + 32.0, 0.10)])
        if rate_stepping_with_walk_ref:
            cad = step["cadence_spm"]
            cad_lo = float(getattr(refs.get("step_cadence"), "low", 95.0) or 95.0)
            cad_hi = float(getattr(refs.get("step_cadence"), "high", 125.0) or 125.0)
            if cad_lo <= cad <= cad_hi:
                cad_q = 1.0
            elif cad < cad_lo:
                cad_q = _piecewise(cad, [(max(20.0, cad_lo - 55.0), 0.15), (cad_lo - 20.0, 0.65), (cad_lo, 1.0)])
            else:
                cad_q = _piecewise(cad, [(cad_hi, 1.0), (cad_hi + 25.0, 0.70), (cad_hi + 55.0, 0.35)])
            step_rhythm_score = round(7.0 * step["duration_ratio"] * (0.5 * cad_q + 0.5 * step_cv_q), 2)
        else:
            step_rhythm_score = round(7.0 * step["duration_ratio"] * step_cv_q, 2)
        step["cadence_used_in_scoring"] = rate_stepping_with_walk_ref
    else:
        step_rhythm_score = 0.0

    if hr_has_reps:
        hr_cv_ref = float(getattr(refs.get("hr_rhythm_cv"), "high", 15.0) or 15.0)
        hr_cv_q = _piecewise(hr["rhythm_cv_pct"], [(0.0, 1.0), (hr_cv_ref, 1.0), (hr_cv_ref + 10.0, 0.65), (hr_cv_ref + 25.0, 0.25), (hr_cv_ref + 45.0, 0.10)])
        hr_rhythm_score = round(3.0 * min(1.0, hr["attempted_reps"] / max(hr.get("target_reps", 10), 1)) * hr_cv_q, 2)
    else:
        hr_rhythm_score = 0.0

    rhythm_app_max = (7.0 if step_status != STATUS_NOT_APPLICABLE else 0.0) + (3.0 if hr_status != STATUS_NOT_APPLICABLE else 0.0)
    rhythm_perf_max = (7.0 if step["performed"] else 0.0) + (3.0 if hr["performed"] else 0.0)
    dim_rhythm = round(step_rhythm_score + hr_rhythm_score, 2)

    # --- 5. 左右对称（10 分 = 各可计算对称性的适用动作各 2.5 分；C7 无法计算时不重复扣分）---
    sym_app_max = 0.0
    sym_perf_max = 0.0
    if sts_status != STATUS_NOT_APPLICABLE:
        sym_app_max += 2.5
        if sts["performed"]:
            sym_perf_max += 2.5
    if hr_status != STATUS_NOT_APPLICABLE:
        sym_app_max += 2.5
        if hr["performed"]:
            sym_perf_max += 2.5
    if sls_status != STATUS_NOT_APPLICABLE:
        if not sls["performed"] or sls_sym_calculable:
            sym_app_max += 2.5
            if sls["performed"] and sls_sym_calculable:
                sym_perf_max += 2.5
    if step_status != STATUS_NOT_APPLICABLE:
        sym_app_max += 2.5
        if step["performed"]:
            sym_perf_max += 2.5
    dim_symmetry = round(2.5 * sts_sym_q + 2.5 * hr_sym_q + (2.5 * sls_sym_q if sls_sym_calculable else 0.0) + 2.5 * step_sym_q, 2)

    # --- 6. 支撑依赖（10 分 = N1：仅手扶动作计分；静立轻扶基准或全程未扶时本维度标为不适用并从分母剔除）---
    baseline_assisted = bool(quiet.get("assisted"))
    performed_dyn = [a for a in (sts, hr, sls, step) if a["performed"]]
    assisted_trials_entries: List[Tuple[float, str]] = []
    has_any_assisted_trial = False
    for a in performed_dyn:
        for tm in a.get("trials") or []:
            mode_t = str(tm.get("support_mode") or a.get("support_mode") or "NONE")
            if not is_unassisted_support(mode_t):
                has_any_assisted_trial = True
                if tm.get("support_ratio_pct") is not None:
                    assisted_trials_entries.append((float(tm["support_ratio_pct"]), mode_t))
        if not (a.get("trials") or []):
            mode_a = str(a.get("support_mode") or "NONE")
            if not is_unassisted_support(mode_a):
                has_any_assisted_trial = True
                if a.get("support_ratio_pct") is not None:
                    assisted_trials_entries.append((float(a["support_ratio_pct"]), mode_a))

    all_unassisted = bool(performed_dyn) and (not has_any_assisted_trial)
    support_na_reason = ""
    if baseline_assisted:
        avg_support_ratio = None
        dim_support = 0.0
        support_app_max = 0.0
        support_perf_max = 0.0
        support_na_reason = "轻扶基准（不计算）"
    elif all_unassisted:
        # N1：未扶动作不计算支撑依赖，从综合评分分母中扣除并按适用项折算为 100 分
        avg_support_ratio = None
        dim_support = 0.0
        support_app_max = 0.0
        support_perf_max = 0.0
        support_na_reason = "未扶动作不计算"
    elif assisted_trials_entries:
        avg_support_ratio = round(float(np.mean([r for r, _ in assisted_trials_entries])), 1)
        per_action_qs = [_support_ratio_quality(r, mode, refs) for r, mode in assisted_trials_entries]
        dim_support = round(10.0 * float(np.mean(per_action_qs)), 2)
        support_app_max = 10.0
        support_perf_max = 10.0
    else:
        avg_support_ratio = None
        dim_support = 0.0
        support_app_max = 10.0
        support_perf_max = 0.0

    # --- 7. 耐力疲劳（5 分 = 提踵 3 + 坐站/踏步维持 2）---
    if hr_has_reps:
        drop = hr["fatigue_drop_pct"]
        drop_ref = float(getattr(refs.get("hr_fatigue_drop"), "high", 10.0) or 10.0)
        hr_end_q = _piecewise(drop, [(0.0, 1.0), (drop_ref, 1.0), (drop_ref + 15.0, 0.60), (drop_ref + 35.0, 0.20), (drop_ref + 60.0, 0.0)])
        hr_comp = min(1.0, hr["attempted_reps"] / float(max(hr.get("target_reps", 10), 1)))
        hr_endurance = round(3.0 * hr_comp * hr_end_q, 2)
    else:
        hr_endurance = 0.0

    sec_endurance_parts = []
    if sts_has_reps:
        slow = sts["trial2_slowdown_pct"] if sts["trial2_slowdown_pct"] is not None else sts.get("intra_slowdown_pct", 0.0)
        sts_end_q = _piecewise(slow, [(0.0, 1.0), (10.0, 1.0), (30.0, 0.50), (60.0, 0.15)])
        sec_endurance_parts.append(sts["completion_ratio"] * sts_end_q)
    elif sts["performed"]:
        sec_endurance_parts.append(0.0)

    if step_has_steps:
        if step["trial2_ds_increase_pct"] is not None:
            step_end_q = _piecewise(step["trial2_ds_increase_pct"], [(0.0, 1.0), (5.0, 1.0), (15.0, 0.55), (30.0, 0.15)])
        else:
            step_end_q = _piecewise(step.get("intra_cadence_drop_pct", 0.0), [(0.0, 1.0), (8.0, 1.0), (20.0, 0.55), (40.0, 0.15)])
        sec_endurance_parts.append(step["duration_ratio"] * step_end_q)
    elif step["performed"]:
        sec_endurance_parts.append(0.0)

    sec_endurance = round(2.0 * (float(np.mean(sec_endurance_parts)) if sec_endurance_parts else 0.0), 2)
    endurance_app_max = (3.0 if hr_status != STATUS_NOT_APPLICABLE else 0.0) + (
        2.0 if (sts_status != STATUS_NOT_APPLICABLE or step_status != STATUS_NOT_APPLICABLE) else 0.0
    )
    endurance_perf_max = (3.0 if hr["performed"] else 0.0) + (2.0 if (sts["performed"] or step["performed"]) else 0.0)
    dim_endurance = round(hr_endurance + sec_endurance, 2)

    # --- 组装 7 维度唯一评分（区分未评估 / 不适用 / 采集无效 / 部分已完成 / 完整计分）---
    def _dim_status(performed: bool, app_max: float, rel_statuses: Tuple[str, ...]) -> Optional[str]:
        if app_max <= 0:
            return STATUS_NOT_APPLICABLE
        if performed:
            return None
        if STATUS_INVALID in rel_statuses and not any(s in SCORABLE_STATUSES for s in rel_statuses):
            return STATUS_INVALID
        return STATUS_SKIPPED

    dim_specs = {
        "lower_limb_strength": (dim_strength, strength_app_max, strength_perf_max, sts["performed"] or hr["performed"], (sts_status, hr_status)),
        "static_balance": (dim_static, static_app_max, static_perf_max, sls["performed"] and (not static_all_truncated), (sls_status,)),
        "dynamic_balance": (dim_dynamic, dynamic_app_max, dynamic_perf_max, step["performed"], (step_status,)),
        "gait_rhythm": (dim_rhythm, rhythm_app_max, rhythm_perf_max, step["performed"] or hr["performed"], (step_status, hr_status)),
        "bilateral_symmetry": (dim_symmetry, sym_app_max, sym_perf_max, sym_perf_max > 0, (sts_status, hr_status, sls_status, step_status)),
        "support_independence": (dim_support, support_app_max, support_perf_max, bool(assisted_trials_entries), (sts_status, hr_status, sls_status, step_status)),
        "endurance_fatigue": (dim_endurance, endurance_app_max, endurance_perf_max, any(a["performed"] for a in (sts, hr, step)), (sts_status, hr_status, step_status)),
    }

    dimensions: Dict[str, Dict[str, Any]] = {}
    raw_applicable_score = 0.0
    applicable_max_score = 0.0
    for key, (label, full_max) in DIMENSION_WEIGHTS.items():
        val, app_max, perf_max, performed, rel_st = dim_specs[key]
        if key == "static_balance" and static_all_truncated:
            # N5：单腿全部手动提前终止（未测满）-> 静态平衡维度不参与评级与计分，标“未测满（不评级）”
            dimensions[key] = {
                "key": key,
                "label": label,
                "score": 0.0,
                "max_score": round(app_max, 1),
                "full_max_score": full_max,
                "ratio": 0.0,
                "missing": True,
                "unrated": True,
                "partial_missing": False,
                "status": "truncated_early",
                "na_reason": "手动提前终止（未测满）",
                "tier": "missing",
                "tier_label": "未测满（不评级）",
                "fill": "#e0e0e0",
                "border": "#9e9e9e",
                "text_color": "#666666",
                "css_class": "status-missing",
            }
            continue

        st_flag = _dim_status(performed, app_max, rel_st)
        is_missing = st_flag is not None
        partial_missing = (not is_missing) and (perf_max > 0) and (perf_max < app_max - 1e-6)
        if st_flag == STATUS_NOT_APPLICABLE:
            val_out = 0.0
            eff_max = 0.0
            ratio = 0.0
            tier = score_tier_style(None, missing=True, status=STATUS_NOT_APPLICABLE)
        elif is_missing:
            val_out = 0.0
            eff_max = round(app_max, 1)
            ratio = 0.0
            tier = score_tier_style(None, missing=True, status=st_flag)
        else:
            # 若复合维度内仅有部分子动作完成，以实际已完成子动作满分 perf_max 计算该维度的有效达标率，不把未测项当 0 分惩罚
            eff_max = round(perf_max if partial_missing else app_max, 1)
            val_out = round(max(0.0, min(eff_max, val)), 1)
            raw_applicable_score += val_out
            applicable_max_score += eff_max
            ratio = (val_out / eff_max) if eff_max > 0 else 0.0
            tier = score_tier_style(ratio, missing=False)

        dimensions[key] = {
            "key": key,
            "label": label,
            "score": val_out,
            "max_score": eff_max,
            "full_max_score": full_max,
            "ratio": round(ratio, 3),
            "missing": is_missing,
            "partial_missing": partial_missing,
            "status": st_flag or STATUS_COMPLETED,
            **tier,
        }
        if key == "support_independence" and st_flag == STATUS_NOT_APPLICABLE and support_na_reason:
            dimensions[key]["na_reason"] = support_na_reason

    # --- C1 & N5 评估完整性判定（必做适用动作全部规范测完才出具综合评分；手动提前终止未测满不出总分）---
    quiet_ok = bool(quiet.get("performed"))
    applicable_actions = []
    completed_actions = []
    missing_actions = []
    incomplete_reasons: List[str] = []

    action_map = (
        (ACTION_SIT_TO_STAND, "坐站起立", sts),
        (ACTION_HEEL_RAISE, "提踵", hr),
        (ACTION_SINGLE_LEG, "单腿站立", sls),
        (ACTION_STEPPING, "原地踏步", step),
    )
    for code, cn_name, agg in action_map:
        st = agg.get("status", STATUS_SKIPPED)
        if st == STATUS_NOT_APPLICABLE:
            continue
        applicable_actions.append(cn_name)
        if code == ACTION_SINGLE_LEG:
            l_st = agg.get("left_status", STATUS_SKIPPED)
            r_st = agg.get("right_status", STATUS_SKIPPED)
            l_ok = ((l_st in SCORABLE_STATUSES) and not l_trunc) or (l_st == STATUS_NOT_APPLICABLE)
            r_ok = ((r_st in SCORABLE_STATUSES) and not r_trunc) or (r_st == STATUS_NOT_APPLICABLE)
            if l_ok and r_ok and agg.get("performed"):
                completed_actions.append(cn_name)
            else:
                missing_actions.append(cn_name)
                if not l_ok:
                    if l_st in SCORABLE_STATUSES and l_trunc:
                        incomplete_reasons.append("单腿站立(左脚)手动提前终止（未测满）")
                    else:
                        incomplete_reasons.append(f"单腿站立(左脚){'采集无效' if l_st == STATUS_INVALID else '未评估'}")
                if not r_ok:
                    if r_st in SCORABLE_STATUSES and r_trunc:
                        incomplete_reasons.append("单腿站立(右脚)手动提前终止（未测满）")
                    else:
                        incomplete_reasons.append(f"单腿站立(右脚){'采集无效' if r_st == STATUS_INVALID else '未评估'}")
        else:
            if agg.get("performed"):
                completed_actions.append(cn_name)
            else:
                missing_actions.append(cn_name)
                incomplete_reasons.append(f"{cn_name}{'采集无效' if st == STATUS_INVALID else '未评估'}")

    evaluation_complete = quiet_ok and (len(missing_actions) == 0) and (applicable_max_score > 0)
    if not quiet_ok:
        incomplete_reasons.insert(0, "静立称重未完成标定")

    if evaluation_complete:
        total_score: Optional[float] = round(min(100.0, raw_applicable_score / applicable_max_score * 100.0), 1)
        is_normalized = abs(applicable_max_score - 100.0) > 0.1
        normalization_note = (
            f"按适用项折算，适用满分 {applicable_max_score:.1f} 分（原始 {raw_applicable_score:.1f} ÷ {applicable_max_score:.1f} × 100）"
            if is_normalized else ""
        )
    else:
        total_score = None
        is_normalized = False
        normalization_note = ""

    # N7：统计未采满计划遍数的动作数
    under_planned_actions = [
        cn_name
        for _, cn_name, agg in action_map
        if agg.get("performed") and agg.get("under_planned")
    ]

    # ==================== C2 / N10 / N11 人形图部位实测映射 ====================
    # N11：坐站总时间与提踵到位率归入双侧居中指标（bilateral_sts / bilateral_hr），左右侧仅展示各自负重比例，消除重复显示
    # N10：人形图单侧卡片与单项表格评级口径完全一致；单腿手动提前终止标“未测满”不误评“良好”
    def make_part(
        part_key: str,
        label: str,
        ratio: Optional[float],
        status: Optional[str],
        metric_text: str,
        detail: str,
        unrated_label: Optional[str] = None,
    ) -> Dict[str, Any]:
        if unrated_label:
            return {
                "key": part_key,
                "label": label,
                "ratio": 0.0,
                "missing": False,
                "unrated": True,
                "status": status or STATUS_COMPLETED,
                "metric_text": metric_text,
                "detail": detail,
                "tier": "unrated",
                "tier_label": unrated_label,
                "fill": "#eceff1",
                "stroke": "#78909c",
                "text_color": "#546e7a",
                "css_class": "status-missing",
            }
        is_miss = (status is not None and status not in SCORABLE_STATUSES) or ratio is None
        tier = score_tier_style(ratio, missing=is_miss, status=status)
        return {
            "key": part_key,
            "label": label,
            "ratio": 0.0 if is_miss else round(max(0.0, min(1.0, float(ratio))), 3),
            "missing": is_miss,
            "unrated": False,
            "status": status or STATUS_COMPLETED,
            "metric_text": metric_text,
            "detail": detail,
            **tier,
        }

    def _lr_balance_ratio(val: Optional[float]) -> Optional[float]:
        if val is None:
            return None
        dev = abs(float(val) - 50.0)
        if dev <= 5.0:
            return 0.90
        if dev <= 10.0:
            return 0.68
        return 0.35

    sts_lim = float(getattr(refs.get("sts_total_time"), "high", 12.0) or 12.0)
    if sts["performed"]:
        l_ratio_v = sts.get("left_load_ratio")
        r_ratio_v = sts.get("right_load_ratio")
        if sts_has_reps:
            sts_item_r = 0.90 if (sts["completed_reps"] >= sts["target_reps"] and sts["total_time_sec"] < sts_lim) else (
                0.68 if (sts["completed_reps"] >= sts["target_reps"] and sts["total_time_sec"] <= sts_lim * 1.25) else 0.35
            )
            bilateral_sts = make_part(
                "bilateral_sts", "坐站起立（双侧）", sts_item_r, sts_status,
                f"完成 {sts['completed_reps']}/{sts['target_reps']} 次 · 总耗时 {sts['total_time_sec']:.1f}s",
                f"单次均值 {sts['mean_rep_time_sec']:.2f}s（AWGS 2019 参考 <{sts_lim:.0f}s）",
            )
            left_thigh = make_part(
                "left_thigh", "左大腿负重（坐站）", _lr_balance_ratio(l_ratio_v), sts_status,
                f"左负重 {l_ratio_v:.1f}%" if l_ratio_v is not None else "无法计算",
                "参考 45%–55% 左右均衡",
            )
            right_thigh = make_part(
                "right_thigh", "右大腿负重（坐站）", _lr_balance_ratio(r_ratio_v), sts_status,
                f"右负重 {r_ratio_v:.1f}%" if r_ratio_v is not None else "无法计算",
                "参考 45%–55% 左右均衡",
            )
        else:
            bilateral_sts = make_part("bilateral_sts", "坐站起立（双侧）", 0.0, sts_status, f"完成 0/{sts['target_reps']} 次", "尝试未完成（0次）")
            left_thigh = make_part("left_thigh", "左大腿负重（坐站）", 0.0, sts_status, "无法计算", "尝试未完成（0次）")
            right_thigh = make_part("right_thigh", "右大腿负重（坐站）", 0.0, sts_status, "无法计算", "尝试未完成（0次）")
    else:
        st_lbl = "采集无效" if sts_status == STATUS_INVALID else ("不适用" if sts_status == STATUS_NOT_APPLICABLE else "未评估")
        bilateral_sts = make_part("bilateral_sts", "坐站起立（双侧）", None, sts_status, st_lbl, f"坐站起立{st_lbl}")
        left_thigh = make_part("left_thigh", "左大腿负重（坐站）", None, sts_status, st_lbl, f"坐站起立{st_lbl}")
        right_thigh = make_part("right_thigh", "右大腿负重（坐站）", None, sts_status, st_lbl, f"坐站起立{st_lbl}")

    hr_lim = float(getattr(refs.get("hr_completion_rate"), "low", 90.0) or 90.0)
    if hr["performed"]:
        lf_v = hr.get("forefoot_left_ratio")
        rf_v = hr.get("forefoot_right_ratio")
        if hr_has_reps:
            hr_item_r = 0.90 if hr["completion_rate_pct"] >= hr_lim else (0.68 if hr["completion_rate_pct"] >= hr_lim * 0.75 else 0.35)
            tot_att = int(hr.get("total_attempted_reps", hr["attempted_reps"]))
            extra_t = f"（实做 {tot_att} 次取前 {hr['target_reps']} 次）" if tot_att > hr["target_reps"] else f"（节律 CV {hr['rhythm_cv_pct']:.1f}%）"
            bilateral_hr = make_part(
                "bilateral_hr", "提踵（双侧）", hr_item_r, hr_status,
                f"到位 {hr['achieved_reps']}/{hr['target_reps']} 次 · 到位率 {hr['completion_rate_pct']:.0f}%",
                extra_t,
            )
            left_calf = make_part(
                "left_calf", "左小腿前掌承重（提踵）", _lr_balance_ratio(lf_v), hr_status,
                f"左前掌 {lf_v:.1f}%" if lf_v is not None else "无法计算",
                "参考 45%–55% 左右均衡",
            )
            right_calf = make_part(
                "right_calf", "右小腿前掌承重（提踵）", _lr_balance_ratio(rf_v), hr_status,
                f"右前掌 {rf_v:.1f}%" if rf_v is not None else "无法计算",
                "参考 45%–55% 左右均衡",
            )
        else:
            bilateral_hr = make_part("bilateral_hr", "提踵（双侧）", 0.0, hr_status, f"到位 0/{hr['target_reps']} 次", "尝试未完成（0次）")
            left_calf = make_part("left_calf", "左小腿前掌承重（提踵）", 0.0, hr_status, "无法计算", "尝试未完成（0次）")
            right_calf = make_part("right_calf", "右小腿前掌承重（提踵）", 0.0, hr_status, "无法计算", "尝试未完成（0次）")
    else:
        st_lbl = "采集无效" if hr_status == STATUS_INVALID else ("不适用" if hr_status == STATUS_NOT_APPLICABLE else "未评估")
        bilateral_hr = make_part("bilateral_hr", "提踵（双侧）", None, hr_status, st_lbl, f"提踵{st_lbl}")
        left_calf = make_part("left_calf", "左小腿前掌承重（提踵）", None, hr_status, st_lbl, f"提踵{st_lbl}")
        right_calf = make_part("right_calf", "右小腿前掌承重（提踵）", None, hr_status, st_lbl, f"提踵{st_lbl}")

    sls_ref_lim = float(getattr(refs.get("sls_best_left"), "low", 5.0) or 5.0)
    l_sls_st = sls.get("left_status", sls_status)
    if sls_status == STATUS_NOT_APPLICABLE or l_sls_st == STATUS_NOT_APPLICABLE:
        left_balance = make_part("left_balance", "左侧静态平衡（单腿）", None, STATUS_NOT_APPLICABLE, "不适用", "分型/医嘱不做")
    elif sls.get("left_performed"):
        l_sec = float(sls["best_left_sec"] or 0.0)
        if sls.get("left_truncated_early"):
            left_balance = make_part(
                "left_balance", "左侧静态平衡（单腿）", None, l_sls_st,
                f"≥{l_sec:.1f}s（未测满）",
                f"手动终止，上限 {int(sls_cap_sec)}s，建议重测",
                unrated_label="未测满",
            )
        else:
            l_item_r = 0.90 if l_sec >= sls_ref_lim else (0.68 if l_sec >= sls_ref_lim * 0.75 else 0.35)
            left_balance = make_part(
                "left_balance", "左侧静态平衡（单腿）", l_item_r, l_sls_st,
                f"保持 {l_sec:.1f}s",
                f"触地 {sls['left_touchdowns'] or 0} 次（上限 {int(sls_cap_sec)}s）",
            )
    else:
        st_lbl = "采集无效" if l_sls_st == STATUS_INVALID else "未评估"
        left_balance = make_part("left_balance", "左侧静态平衡（单腿）", None, l_sls_st, st_lbl, f"左单腿{st_lbl}")

    r_sls_st = sls.get("right_status", sls_status)
    if sls_status == STATUS_NOT_APPLICABLE or r_sls_st == STATUS_NOT_APPLICABLE:
        right_balance = make_part("right_balance", "右侧静态平衡（单腿）", None, STATUS_NOT_APPLICABLE, "不适用", "分型/医嘱不做")
    elif sls.get("right_performed"):
        r_sec = float(sls["best_right_sec"] or 0.0)
        if sls.get("right_truncated_early"):
            right_balance = make_part(
                "right_balance", "右侧静态平衡（单腿）", None, r_sls_st,
                f"≥{r_sec:.1f}s（未测满）",
                f"手动终止，上限 {int(sls_cap_sec)}s，建议重测",
                unrated_label="未测满",
            )
        else:
            r_item_r = 0.90 if r_sec >= sls_ref_lim else (0.68 if r_sec >= sls_ref_lim * 0.75 else 0.35)
            right_balance = make_part(
                "right_balance", "右侧静态平衡（单腿）", r_item_r, r_sls_st,
                f"保持 {r_sec:.1f}s",
                f"触地 {sls['right_touchdowns'] or 0} 次（上限 {int(sls_cap_sec)}s）",
            )
    else:
        st_lbl = "采集无效" if r_sls_st == STATUS_INVALID else "未评估"
        right_balance = make_part("right_balance", "右侧静态平衡（单腿）", None, r_sls_st, st_lbl, f"右单腿{st_lbl}")

    if step["performed"]:
        gait_ratio = (dim_dynamic + step_rhythm_score) / 27.0 if step_has_steps else 0.0
        metric_t = (
            f"{step['step_count']} 步 · 步频 {step['cadence_spm']:.1f} 步/分 · 双支撑 {step['double_support_pct']:.1f}%"
            if step_has_steps else f"尝试未完成（{step['step_count']} 步）"
        )
        detail_t = (
            f"左{step.get('left_step_count', 0)}/右{step.get('right_step_count', 0)}步 · 单足支撑 左{step['left_single_support_sec']:.2f}s / 右{step['right_single_support_sec']:.2f}s"
            if step_has_steps else "未能形成连续交替踏步"
        )
        dynamic_gait = make_part("dynamic_gait", "双足动态步态（原地踏步）", gait_ratio, step_status, metric_t, detail_t)
    else:
        st_lbl = "采集无效" if step_status == STATUS_INVALID else ("不适用" if step_status == STATUS_NOT_APPLICABLE else "未评估")
        dynamic_gait = make_part("dynamic_gait", "双足动态步态（原地踏步）", None, step_status, st_lbl, f"原地踏步{st_lbl}")

    # N1 / C3：支撑依赖度（轻扶基准或全程未扶均标为不适用并从评分分母剔除）
    if baseline_assisted:
        upper_support = make_part(
            "upper_support", "支撑依赖度（手扶比例）", None, STATUS_NOT_APPLICABLE,
            "轻扶基准（不计算）", "静立称重含轻扶，仅记录支撑方式",
        )
    elif all_unassisted:
        upper_support = make_part(
            "upper_support", "支撑依赖度（手扶比例）", None, STATUS_NOT_APPLICABLE,
            "不适用（未扶）", "未扶动作不计算手扶分担比例",
        )
    elif assisted_trials_entries:
        upper_support = make_part(
            "upper_support", "支撑依赖度（手扶比例）", dim_support / 10.0, STATUS_COMPLETED,
            f"手扶分担 {avg_support_ratio:.1f}%（未标定）",
            "仅统计单/双手扶动作，对照支撑方式参考值",
        )
    else:
        upper_support = make_part(
            "upper_support", "支撑依赖度（手扶比例）", None, STATUS_SKIPPED,
            "未评估", "无有效手扶动作数据",
        )

    body_parts = {
        "upper_support": upper_support,
        "bilateral_sts": bilateral_sts,
        "bilateral_hr": bilateral_hr,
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
        "all_unassisted": all_unassisted,
        "support_na_reason": support_na_reason,
        "completed_action_count": len(completed_actions),
        "applicable_action_count": len(applicable_actions),
        "completed_actions": completed_actions,
        "missing_actions": missing_actions,
        "under_planned_actions": under_planned_actions,
        "evaluation_complete": evaluation_complete,
        "incomplete_reasons": incomplete_reasons,
        "raw_applicable_score": round(raw_applicable_score, 1),
        "applicable_max_score": round(applicable_max_score, 1),
        "is_normalized_score": is_normalized,
        "normalization_note": normalization_note,
        "sls_cap_sec": int(round(sls_cap_sec)),
    }

    return {
        "total_score": total_score,
        "evaluation_complete": evaluation_complete,
        "raw_applicable_score": round(raw_applicable_score, 1),
        "applicable_max_score": round(applicable_max_score, 1),
        "is_normalized_score": is_normalized,
        "normalization_note": normalization_note,
        "dimensions": dimensions,
        "body_parts": body_parts,
        "action_metrics": action_metrics,
    }


def evaluate_session_trials(
    trials_rows: List[Dict[str, Any]],
    session_info: Optional[Dict[str, Any]] = None,
    runtime_refs: Optional[Dict[str, Any]] = None,
    runtime_options: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    从数据库试次列表加载 CSV（或复用 trial_metrics），按 V2.0 五态与分型规则完成评估计算。
    """
    session_info = session_info or {}
    mat_rot = int(session_info.get("mat_rotation_deg", DEFAULT_MAT_PROFILE.default_rotation_deg))
    baseline_assisted = bool(session_info.get("baseline_assisted", False))
    pop_type = normalize_population_type(session_info.get("population_type"))

    sls_caps = [
        float(tr.get("target_duration_sec") or 0.0)
        for tr in trials_rows
        if tr.get("action_code") == ACTION_SINGLE_LEG and float(tr.get("target_duration_sec") or 0.0) > 0
    ]
    if sls_caps:
        sls_cap_sec = max(sls_caps)
    elif pop_type == "VITALITY":
        sls_cap_sec = 30.0
    elif pop_type in ("PRE_FRAIL", "FRAIL", "POST_OP"):
        sls_cap_sec = 10.0
    else:
        sls_cap_sec = 15.0

    # 1. 解析基准标定：静立称重
    quiet_metrics: Dict[str, Any] = {
        "performed": False,
        "baseline_total_load": float(session_info.get("baseline_total_load") or 0.0),
        "assisted": baseline_assisted,
        "split_col": None,
        "status": STATUS_SKIPPED,
    }
    quiet_facing = FACING_AWAY_CHAIR
    for tr in trials_rows:
        if tr["action_code"] == ACTION_QUIET_STAND and tr["status"] in SCORABLE_STATUSES:
            quiet_facing = tr.get("facing") or FACING_AWAY_CHAIR
            if tr.get("data_file_path"):
                rec = load_trial_csv(tr["data_file_path"], facing=tr.get("facing"), mat_rotation_deg=mat_rot)
                qm = analyze_trial_recording(ACTION_QUIET_STAND, rec, assisted=baseline_assisted)
                quiet_metrics = {**qm, "performed": bool(qm.get("valid")), "status": tr["status"]}
            elif tr.get("trial_metrics"):
                qm = dict(tr["trial_metrics"])
                quiet_metrics = {**qm, "performed": bool(qm.get("valid", True)), "status": tr["status"]}
            break

    baseline_load = float(quiet_metrics.get("baseline_total_load") or 0.0)
    hint_split = quiet_metrics.get("split_col")

    # 2. 按动作分组收集全部原始试次 + 可计分试次
    raw_grouped: Dict[str, List[Dict[str, Any]]] = {c: [] for c in DYNAMIC_ACTION_ORDER}
    valid_grouped: Dict[str, List[Dict[str, Any]]] = {c: [] for c in DYNAMIC_ACTION_ORDER}

    for tr in trials_rows:
        code = tr["action_code"]
        if code not in raw_grouped:
            continue
        raw_grouped[code].append(tr)
        if tr["status"] not in SCORABLE_STATUSES:
            continue

        tm: Optional[Dict[str, Any]] = None
        if tr.get("data_file_path"):
            tr_facing = tr.get("facing") or FACING_AWAY_CHAIR
            rec = load_trial_csv(tr["data_file_path"], facing=tr_facing, mat_rotation_deg=mat_rot)
            same_axis_hint = hint_split if tr_facing == quiet_facing else None
            tm = analyze_trial_recording(
                code, rec,
                baseline_load=baseline_load,
                side=tr.get("side", "BOTH"),
                hint_split_col=same_axis_hint,
                baseline_assisted=baseline_assisted,
                target_reps=tr.get("target_reps") or None,
                target_duration=tr.get("target_duration_sec") or None,
                support_mode=tr.get("support_mode"),
            )
        elif tr.get("trial_metrics"):
            tm = dict(tr["trial_metrics"])

        if tm is not None:
            tm["trial_id"] = tr.get("id")
            tm["trial_index"] = tr.get("trial_index", 1)
            tm["trial_status"] = tr.get("status")
            tm["support_mode"] = tr.get("support_mode", "NONE")
            tm["label"] = tr.get("label", "")
            tm["side"] = tr.get("side", tm.get("side", "BOTH"))
            if baseline_assisted or is_unassisted_support(tm["support_mode"]):
                tm["support_ratio_pct"] = None
            valid_grouped[code].append(tm)

    sts_agg = _aggregate_sit_to_stand(valid_grouped[ACTION_SIT_TO_STAND], raw_grouped[ACTION_SIT_TO_STAND])
    hr_agg = _aggregate_heel_raise(valid_grouped[ACTION_HEEL_RAISE], raw_grouped[ACTION_HEEL_RAISE])
    sls_agg = _aggregate_single_leg(valid_grouped[ACTION_SINGLE_LEG], raw_grouped[ACTION_SINGLE_LEG])
    step_agg = _aggregate_stepping(valid_grouped[ACTION_STEPPING], raw_grouped[ACTION_STEPPING])

    return compute_scores_from_aggregates(
        quiet_metrics, sts_agg, hr_agg, sls_agg, step_agg,
        sls_cap_sec=sls_cap_sec,
        runtime_refs=runtime_refs,
        runtime_options=runtime_options,
    )
