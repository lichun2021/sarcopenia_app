#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
V2.0 五阶段（基准标定 静立称重 + 4 个基础动作）足底压力专项信号分析器。

全部核心指标严格来自大幅负荷跳变信号：
  - 基准 0 静立称重：体重基准 F_base、静立左右负重比、双足分界列（与热力图共用平稳时间窗）
  - 动作 1 坐站起立：有效站直次数、5次总时间、单次坐站耗时、站直左右负重比、手扶支撑比例
  - 动作 2 提踵：完成次数、足跟离地到位率、单次用时与节律CV、左右前掌负重比、手扶支撑比例
  - 动作 3 单腿站立：保持时间、对侧触地次数、手扶支撑比例（COP 仅取抬脚后0.5s至落地前0.2s稳定段）
  - 动作 4 原地踏步：步频、左右单脚支撑时间、双脚同时着地占比、左右对称偏差、节律变异CV、手扶支撑比例
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

import numpy as np

from assessment_protocol import (
    ACTION_HEEL_RAISE,
    ACTION_QUIET_STAND,
    ACTION_SINGLE_LEG,
    ACTION_SIT_TO_STAND,
    ACTION_STEPPING,
    SIDE_LEFT,
    SIDE_RIGHT,
    STATUS_ATTEMPTED_INCOMPLETE,
    STATUS_COMPLETED,
    STATUS_INVALID,
    is_unassisted_support,
)
from assessment_engine.preprocessor import (
    TrialRecording,
    clean_trial_recording,
    compute_cop_metrics,
    compute_forefoot_heel_series,
    compute_left_right_series,
    extract_single_leg_support_series,
    select_quiet_stand_stable_slice,
    smooth_1d,
)

# N6：单腿站立抬脚与触地滞回双阈值（占静立体重基准比例）
SLS_LIFT_OFF_THR = 0.08     # 抬起脚负荷降至 <8% 基准负荷且支撑脚承重 >25% 判定为完全抬离进入计时
SLS_TOUCHDOWN_THR = 0.15    # 保持期间抬起脚负荷回升至 >=15% 基准负荷判定为对侧脚触地


def _clip_support_ratio_pct(
    load_values: np.ndarray,
    baseline_load: float,
    baseline_assisted: bool = False,
    support_mode: Optional[str] = None,
) -> Optional[float]:
    # N1：轻扶基准或当前动作选择“不扶 / 双手交叉胸前”时，不计算手扶支撑依赖比例
    if baseline_assisted:
        return None
    if support_mode is not None and is_unassisted_support(support_mode):
        return None
    if baseline_load <= 1e-6 or load_values.size == 0:
        return 0.0
    mean_load = float(np.mean(load_values))
    ratio = np.clip((baseline_load - mean_load) / baseline_load, 0.0, 1.0)
    return round(float(ratio * 100.0), 1)


def _debounce_binary(signal: np.ndarray, min_run_frames: int) -> np.ndarray:
    """滤除短于 min_run_frames 的瞬态脉冲抖动。"""
    arr = np.asarray(signal, dtype=bool).copy()
    n = arr.size
    if n <= min_run_frames * 2 or min_run_frames <= 1:
        return arr
    idx = 0
    while idx < n:
        end = idx + 1
        while end < n and arr[end] == arr[idx]:
            end += 1
        run_len = end - idx
        if run_len < min_run_frames and idx > 0 and end < n:
            arr[idx:end] = not arr[idx]
        idx = end
    return arr


def analyze_quiet_stand(rec: TrialRecording, assisted: bool = False) -> Dict[str, Any]:
    """基准标定：静立称重（10 秒）— 使用全报告统一的平稳时间窗提取 F_base 与左右负荷比例。"""
    rec = clean_trial_recording(rec, action_code=ACTION_QUIET_STAND, allow_zero_gaps=False)
    s, total, left, right, split_col = select_quiet_stand_stable_slice(
        rec.frames_body, rec.fps, lr_pitch_mm=rec.lr_pitch_mm,
    )

    stable_total = total[s]
    stable_left = left[s]
    stable_right = right[s]

    baseline_load = float(np.median(stable_total)) if stable_total.size else 0.0
    mean_total = float(np.mean(stable_total)) if stable_total.size else 0.0
    std_total = float(np.std(stable_total)) if stable_total.size else 0.0
    stability_cv = round((std_total / mean_total * 100.0) if mean_total > 1e-6 else 0.0, 1)

    l_sum = float(np.sum(stable_left))
    r_sum = float(np.sum(stable_right))
    lr_sum = l_sum + r_sum
    left_ratio = round((l_sum / lr_sum * 100.0) if lr_sum > 1e-6 else 50.0, 1)
    right_ratio = round(100.0 - left_ratio, 1) if lr_sum > 1e-6 else 50.0

    valid = baseline_load > 50.0 and stable_total.size >= 5
    cop = compute_cop_metrics(rec.frames_body[s], rec.fwd_pitch_mm, rec.lr_pitch_mm, slice(None)) if valid else {
        "cop_path_mm": 0.0, "cop_area_mm2": 0.0,
    }
    return {
        "action_code": ACTION_QUIET_STAND,
        "valid": valid,
        "suggested_status": STATUS_COMPLETED if valid else STATUS_INVALID,
        "qc_reason": "" if valid else "未检测到有效双足站立压力信号，标定异常，请重新称重",
        "baseline_total_load": round(baseline_load, 1),
        "assisted": bool(assisted),
        "left_ratio": left_ratio,
        "right_ratio": right_ratio,
        "stability_cv": stability_cv,
        "cop_path_mm": cop["cop_path_mm"],
        "cop_area_mm2": cop["cop_area_mm2"],
        "split_col": int(split_col),
        "sample_rate_hz": round(float(rec.fps), 1),
        "duration_sec": round(rec.duration_sec, 2),
        "frame_count": rec.frame_count,
        "summary_text": (
            f"标定完成：基准负荷 {baseline_load:.0f}（左 {left_ratio:.1f}% / 右 {right_ratio:.1f}%）"
            + (" [双手轻扶标定]" if assisted else " [独立站立]")
            if valid else "标定异常：未检测到有效站立压力信号，请确认受试者双脚已站在垫面中央"
        ),
    }


def analyze_sit_to_stand(
    rec: TrialRecording,
    baseline_load: float,
    target_reps: int = 5,
    hint_split_col: Optional[int] = None,
    baseline_assisted: bool = False,
    support_mode: Optional[str] = None,
) -> Dict[str, Any]:
    """
    动作 1：坐站起立（默认 5 次/遍）
    N3：若采集开始时受试者尚处于站姿，等待首次完全坐下后再开始计第 1 次起立；
        5 次总耗时从第 1 次起立起点计至第 5 次完全站直（AWGS 2019 标准）。
    """
    rec = clean_trial_recording(rec, action_code=ACTION_SIT_TO_STAND, allow_zero_gaps=True)
    total, left, right, split_col = compute_left_right_series(
        rec.frames_body, hint_split_col=hint_split_col, lr_pitch_mm=rec.lr_pitch_mm,
    )
    smooth_total = smooth_1d(total, rec.fps, cutoff_hz=3.5)
    t = rec.times

    effective_base = baseline_load if baseline_load > 50.0 else (float(np.percentile(smooth_total, 95)) if smooth_total.size else 0.0)
    if effective_base <= 50.0 or total.size < 5:
        return {
            "action_code": ACTION_SIT_TO_STAND, "valid": False,
            "suggested_status": STATUS_INVALID,
            "qc_reason": "未采集到有效足底压力信号，请检查站位并重测",
            "completed_reps": 0, "target_reps": target_reps, "completion_ratio": 0.0,
            "sample_rate_hz": round(float(rec.fps), 1),
            "duration_sec": round(rec.duration_sec, 2), "frame_count": rec.frame_count,
            "summary_text": "采集无效：无有效足底压力信号",
        }

    ratio = smooth_total / effective_base
    sit_floor = min(0.45, float(np.percentile(ratio, 15)))
    stand_peak = float(np.percentile(ratio, 97))
    span = stand_peak - sit_floor

    if span < 0.25 or stand_peak < 0.45:
        has_foot_presence = float(np.max(total)) > 80.0 and rec.duration_sec >= 2.5
        return {
            "action_code": ACTION_SIT_TO_STAND,
            "valid": False,
            "suggested_status": STATUS_INVALID,
            "needs_operator_confirm": has_foot_presence,
            "qc_reason": "未检测到明显的坐-站完全站直跃升（请先检查姿势并重测；如受试者确实无法站起，可手动标记为【尝试未完成】）",
            "completed_reps": 0, "detected_reps": 0, "target_reps": target_reps, "completion_ratio": 0.0,
            "total_time_sec": round(rec.duration_sec, 2), "equivalent_5_time_sec": 0.0,
            "mean_rep_time_sec": 0.0, "rep_durations": [], "rep_peak_times": [],
            "left_load_ratio": None, "right_load_ratio": None,
            "support_ratio_pct": None,
            "sample_rate_hz": round(float(rec.fps), 1),
            "duration_sec": round(rec.duration_sec, 2), "frame_count": rec.frame_count,
            "summary_text": "未检测到明显坐-站负荷跃升（建议重测，或由操作员确认标记为尝试未完成）",
        }

    stand_thr = max(0.55, min(0.84, sit_floor + 0.68 * span))
    rise_thr = sit_floor + 0.25 * span
    sit_return_thr = sit_floor + 0.35 * span
    min_cycle_sec = 0.55

    # N3：开始时若处于站姿（>= sit_return_thr），先进入 WAIT_INITIAL_SIT 等待首次真正坐下，避免把初始站姿误记为第 1 次起立
    started_standing = bool(ratio[0] >= sit_return_thr)
    state = "WAIT_INITIAL_SIT" if started_standing else "SIT"
    rise_start_idx = 0
    stand_enter_idx = 0
    cycles: List[Dict[str, Any]] = []

    for i in range(1, ratio.size):
        r = ratio[i]
        if state == "WAIT_INITIAL_SIT":
            if r <= sit_return_thr:
                state = "SIT"
        elif state == "SIT":
            if r >= rise_thr:
                state = "RISING"
                rise_start_idx = i
        elif state == "RISING":
            if r >= stand_thr:
                state = "STANDING"
                stand_enter_idx = i
            elif r < sit_floor + 0.15 * span:
                state = "SIT"
        elif state == "STANDING":
            if r <= sit_return_thr:
                cycle_dur = float(t[i] - t[rise_start_idx])
                seg_l = float(np.sum(left[stand_enter_idx:i + 1]))
                seg_r = float(np.sum(right[stand_enter_idx:i + 1]))
                seg_lr = seg_l + seg_r
                bilateral_ok = (seg_lr > 1e-6) and (min(seg_l, seg_r) / seg_lr >= 0.12)
                if cycle_dur >= min_cycle_sec and bilateral_ok:
                    peak_idx = stand_enter_idx + int(np.argmax(ratio[stand_enter_idx:i + 1]))
                    cycles.append({
                        "start_idx": rise_start_idx,
                        "stand_enter_idx": stand_enter_idx,
                        "peak_idx": peak_idx,
                        "end_idx": i,
                        "start_t": float(t[rise_start_idx]),
                        "stand_t": float(t[peak_idx]),
                        "end_t": float(t[i]),
                        "duration_sec": round(cycle_dur, 2),
                        "peak_ratio": round(float(ratio[peak_idx]), 3),
                    })
                state = "SIT"

    if state == "STANDING" and (t[-1] - t[rise_start_idx]) >= 0.4:
        seg_l = float(np.sum(left[stand_enter_idx:]))
        seg_r = float(np.sum(right[stand_enter_idx:]))
        seg_lr = seg_l + seg_r
        if seg_lr > 1e-6 and (min(seg_l, seg_r) / seg_lr >= 0.12):
            peak_idx = stand_enter_idx + int(np.argmax(ratio[stand_enter_idx:]))
            cycles.append({
                "start_idx": rise_start_idx,
                "stand_enter_idx": stand_enter_idx,
                "peak_idx": peak_idx,
                "end_idx": int(ratio.size - 1),
                "start_t": float(t[rise_start_idx]),
                "stand_t": float(t[peak_idx]),
                "end_t": float(t[-1]),
                "duration_sec": round(float(t[-1] - t[rise_start_idx]), 2),
                "peak_ratio": round(float(ratio[peak_idx]), 3),
            })

    detected_reps = len(cycles)
    used_cycles = cycles[:target_reps]
    completed_reps = len(used_cycles)
    completion_ratio = round(min(1.0, completed_reps / float(max(target_reps, 1))), 3)

    if completed_reps > 0:
        # N3：5 次坐站总耗时计自第 1 次起立起点至第 N 次完全站直（站直峰），贴合临床 5×STS 计时标准
        if completed_reps >= 2:
            total_time = float(used_cycles[-1]["stand_t"] - used_cycles[0]["start_t"])
        else:
            total_time = float(used_cycles[0]["stand_t"] - used_cycles[0]["start_t"])
        if total_time <= 0.1:
            total_time = sum(c["duration_sec"] for c in used_cycles)

        # 仅统计计分的前 target_reps 次站直平台期左右负重与支撑比例，不受尾随多余起立污染
        plateau_mask = np.zeros(ratio.size, dtype=bool)
        for cyc in used_cycles:
            s_i = int(cyc["stand_enter_idx"])
            e_i = int(cyc["end_idx"])
            plateau_mask[s_i:e_i + 1] |= (ratio[s_i:e_i + 1] >= stand_thr)
        if not np.any(plateau_mask):
            plateau_mask = ratio >= stand_thr
        l_stand = float(np.sum(left[plateau_mask]))
        r_stand = float(np.sum(right[plateau_mask]))
        lr_sum = l_stand + r_stand
        left_ratio = round((l_stand / lr_sum * 100.0) if lr_sum > 1e-6 else 50.0, 1)
        right_ratio = round(100.0 - left_ratio, 1)
        support_ratio_pct = _clip_support_ratio_pct(
            total[plateau_mask], effective_base, baseline_assisted, support_mode=support_mode
        )
        rep_durations = [c["duration_sec"] for c in used_cycles]
        rep_peak_times = [round(c["stand_t"], 2) for c in used_cycles]
        sts_window_start_sec = round(used_cycles[0]["start_t"], 2)
        sts_window_end_sec = round(used_cycles[-1]["stand_t"], 2)
        mean_rep = round(float(np.mean(rep_durations)), 2)
        sugg = STATUS_COMPLETED if completed_reps >= target_reps else STATUS_ATTEMPTED_INCOMPLETE
        qc_msg = "" if completed_reps >= target_reps else f"仅完成 {completed_reps}/{target_reps} 次，已记录为【尝试未完成】"
    else:
        total_time = 0.0
        left_ratio = None
        right_ratio = None
        support_ratio_pct = None
        rep_durations = []
        rep_peak_times = []
        sts_window_start_sec = None
        sts_window_end_sec = None
        mean_rep = 0.0
        sugg = STATUS_INVALID
        qc_msg = "未识别到完整起立周期，请确认从坐姿开始双足站直后重测（或确认为能力不足后标记尝试未完成）"

    equiv_5_time = round(total_time / completion_ratio, 2) if completion_ratio > 0 else 0.0
    if baseline_assisted:
        sup_txt = "轻扶基准(不计算)"
    elif support_mode is not None and is_unassisted_support(support_mode):
        sup_txt = "不适用(未扶)"
    elif support_ratio_pct is None:
        sup_txt = "不适用"
    else:
        sup_txt = f"{support_ratio_pct:.1f}%"

    return {
        "action_code": ACTION_SIT_TO_STAND,
        "valid": completed_reps > 0,
        "suggested_status": sugg,
        "needs_operator_confirm": completed_reps == 0,
        "qc_reason": qc_msg,
        "completed_reps": completed_reps,
        "detected_reps": detected_reps,
        "target_reps": target_reps,
        "completion_ratio": completion_ratio,
        "total_time_sec": round(total_time, 2),
        "equivalent_5_time_sec": equiv_5_time,
        "mean_rep_time_sec": mean_rep,
        "rep_durations": rep_durations,
        "rep_peak_times": rep_peak_times,
        "sts_window_start_sec": sts_window_start_sec,
        "sts_window_end_sec": sts_window_end_sec,
        "started_standing_skipped": started_standing,
        "left_load_ratio": left_ratio,
        "right_load_ratio": right_ratio,
        "support_ratio_pct": support_ratio_pct,
        "sample_rate_hz": round(float(rec.fps), 1),
        "duration_sec": round(rec.duration_sec, 2),
        "frame_count": rec.frame_count,
        "summary_text": (
            f"识别有效起立 {completed_reps}/{target_reps} 次，总耗时 {total_time:.1f}s（单次均值 {mean_rep:.2f}s），"
            f"站直左右负重 {left_ratio:.1f}%/{right_ratio:.1f}%，支撑分担 {sup_txt}"
            if completed_reps > 0 else qc_msg
        ),
    }


def analyze_heel_raise(
    rec: TrialRecording,
    baseline_load: float,
    target_reps: int = 10,
    hint_split_col: Optional[int] = None,
    baseline_assisted: bool = False,
    support_mode: Optional[str] = None,
) -> Dict[str, Any]:
    """
    动作 2：提踵（10 次/组）
    N8：超过目标次数时仅取前 target_reps 次计分（显示“到位 X/10 次”，另注实际总次数）。
    """
    rec = clean_trial_recording(rec, action_code=ACTION_HEEL_RAISE, allow_zero_gaps=False)
    total, left, right, split_col = compute_left_right_series(
        rec.frames_body, hint_split_col=hint_split_col, lr_pitch_mm=rec.lr_pitch_mm,
    )
    fh = compute_forefoot_heel_series(rec.frames_body, split_col, rec.fps)
    effective_base = baseline_load if baseline_load > 50.0 else (float(np.percentile(total, 90)) if total.size else 0.0)
    if effective_base <= 50.0 or total.size < 5:
        return {
            "action_code": ACTION_HEEL_RAISE, "valid": False,
            "suggested_status": STATUS_INVALID,
            "qc_reason": "无有效足底压力信号，请重新测试",
            "attempted_reps": 0, "achieved_reps": 0, "target_reps": target_reps, "completion_rate_pct": 0.0,
            "sample_rate_hz": round(float(rec.fps), 1),
            "duration_sec": round(rec.duration_sec, 2), "frame_count": rec.frame_count,
            "summary_text": "采集无效：无有效压力信号",
        }

    total_heel = smooth_1d(fh["total_heel"], rec.fps, cutoff_hz=3.5)
    total_fore = smooth_1d(fh["total_fore"], rec.fps, cutoff_hz=3.5)
    denom = np.maximum(total_heel + total_fore, 1.0)
    heel_share = total_heel / denom
    t = rec.times

    heel_flat = float(np.percentile(heel_share, 85))
    if heel_flat < 0.12:
        return {
            "action_code": ACTION_HEEL_RAISE, "valid": False,
            "suggested_status": STATUS_INVALID,
            "qc_reason": "平站足跟区压力过低，请确认双足全掌落在垫面并面向长边站立后重测",
            "attempted_reps": 0, "achieved_reps": 0, "target_reps": target_reps, "completion_rate_pct": 0.0,
            "sample_rate_hz": round(float(rec.fps), 1),
            "duration_sec": round(rec.duration_sec, 2), "frame_count": rec.frame_count,
            "summary_text": "采集无效：平站足跟区压力过低，请检查站位后重测",
        }

    enter_thr = heel_flat * 0.58
    exit_thr = heel_flat * 0.75
    achieved_thr = max(0.08, heel_flat * 0.18)

    in_raise = False
    start_idx = 0
    episodes: List[Dict[str, Any]] = []

    for i in range(1, heel_share.size):
        hs = heel_share[i]
        if not in_raise:
            if hs <= enter_thr:
                in_raise = True
                start_idx = i
        else:
            if hs >= exit_thr or i == heel_share.size - 1:
                dur = float(t[i] - t[start_idx])
                ep_lf = float(np.sum(fh["left_fore"][start_idx:i + 1]))
                ep_rf = float(np.sum(fh["right_fore"][start_idx:i + 1]))
                ep_lrf = ep_lf + ep_rf
                bilateral_fore = (ep_lrf > 1e-6) and (min(ep_lf, ep_rf) / ep_lrf >= 0.15)
                if dur >= 0.40 and bilateral_fore:
                    seg = heel_share[start_idx:i + 1]
                    min_hs = float(np.min(seg))
                    min_idx = start_idx + int(np.argmin(seg))
                    achieved = min_hs <= achieved_thr
                    episodes.append({
                        "start_idx": start_idx,
                        "end_idx": i,
                        "start_t": float(t[start_idx]),
                        "peak_t": float(t[min_idx]),
                        "end_t": float(t[i]),
                        "duration_sec": round(dur, 2),
                        "min_heel_share": round(min_hs, 3),
                        "achieved": bool(achieved),
                    })
                in_raise = False

    # N8：严格仅取前 target_reps 次（默认前 10 次）计算到位率与节奏，同时保留实际完成总次数供备注
    total_attempted_reps = len(episodes)
    total_achieved_reps = sum(1 for ep in episodes if ep["achieved"])
    scored_episodes = episodes[:target_reps]
    attempted_reps = len(scored_episodes)
    achieved_reps = sum(1 for ep in scored_episodes if ep["achieved"])
    completion_rate_pct = round(min(100.0, achieved_reps / float(max(target_reps, 1)) * 100.0), 1)
    quality_rate_pct = round((achieved_reps / attempted_reps * 100.0) if attempted_reps > 0 else 0.0, 1)

    peak_mask = np.zeros(heel_share.size, dtype=bool)
    for ep in scored_episodes:
        s_i, e_i = int(ep["start_idx"]), int(ep["end_idx"])
        seg = heel_share[s_i:e_i + 1]
        peak_mask[s_i:e_i + 1] |= (seg <= (ep["min_heel_share"] + 0.08))

    if attempted_reps >= 2:
        intervals = np.diff([ep["peak_t"] for ep in scored_episodes])
        mean_interval = float(np.mean(intervals))
        rhythm_cv = round((float(np.std(intervals)) / mean_interval * 100.0) if mean_interval > 1e-6 else 0.0, 1)
        mean_rep_sec = round(float(np.mean([ep["duration_sec"] for ep in scored_episodes])), 2)
    elif attempted_reps == 1:
        rhythm_cv = 0.0
        mean_rep_sec = round(scored_episodes[0]["duration_sec"], 2)
    else:
        rhythm_cv = 0.0
        mean_rep_sec = 0.0

    if attempted_reps > 0:
        active_mask = peak_mask if np.any(peak_mask) else (total > effective_base * 0.3)
        lf = float(np.sum(fh["left_fore"][active_mask]))
        rf = float(np.sum(fh["right_fore"][active_mask]))
        lrf = lf + rf
        fore_left_ratio: Optional[float] = round((lf / lrf * 100.0) if lrf > 1e-6 else 50.0, 1)
        fore_right_ratio: Optional[float] = round(100.0 - fore_left_ratio, 1)
        support_ratio_pct = _clip_support_ratio_pct(
            total[active_mask], effective_base, baseline_assisted, support_mode=support_mode
        )
    else:
        fore_left_ratio = None
        fore_right_ratio = None
        support_ratio_pct = None

    if attempted_reps >= 4:
        mid = attempted_reps // 2
        first_half_rate = sum(1 for e in scored_episodes[:mid] if e["achieved"]) / mid * 100.0
        second_half_rate = sum(1 for e in scored_episodes[mid:] if e["achieved"]) / (attempted_reps - mid) * 100.0
        intra_drop = round(max(0.0, first_half_rate - second_half_rate), 1)
    else:
        intra_drop = 0.0

    achieved_peak_times = [round(ep["peak_t"], 2) for ep in scored_episodes if ep["achieved"]]

    if attempted_reps >= target_reps:
        sugg = STATUS_COMPLETED
        qc_msg = ""
        valid = True
        need_confirm = False
    elif attempted_reps > 0:
        sugg = STATUS_ATTEMPTED_INCOMPLETE
        qc_msg = f"仅完成 {attempted_reps}/{target_reps} 次提踵，已记录为【尝试未完成】"
        valid = True
        need_confirm = False
    else:
        has_stand = float(np.mean(total)) > effective_base * 0.30 and rec.duration_sec >= 2.5
        sugg = STATUS_INVALID
        valid = False
        need_confirm = has_stand
        qc_msg = "未识别到明显足跟抬离（建议重测；若受试者确实无法抬起脚跟，可手动标记为【尝试未完成】）"

    if baseline_assisted:
        sup_txt = "轻扶基准(不计算)"
    elif support_mode is not None and is_unassisted_support(support_mode):
        sup_txt = "不适用(未扶)"
    elif support_ratio_pct is None:
        sup_txt = "不适用"
    else:
        sup_txt = f"{support_ratio_pct:.1f}%"

    extra_note = f"（实际共做 {total_attempted_reps} 次，按前 {target_reps} 次计分）" if total_attempted_reps > target_reps else ""
    return {
        "action_code": ACTION_HEEL_RAISE,
        "valid": valid,
        "suggested_status": sugg,
        "needs_operator_confirm": need_confirm,
        "qc_reason": qc_msg,
        "attempted_reps": attempted_reps,
        "achieved_reps": achieved_reps,
        "total_attempted_reps": total_attempted_reps,
        "total_achieved_reps": total_achieved_reps,
        "target_reps": target_reps,
        "completion_rate_pct": completion_rate_pct,
        "attempt_quality_pct": quality_rate_pct,
        "mean_rep_time_sec": mean_rep_sec,
        "rhythm_cv_pct": rhythm_cv,
        "forefoot_left_ratio": fore_left_ratio,
        "forefoot_right_ratio": fore_right_ratio,
        "support_ratio_pct": support_ratio_pct,
        "intra_set_drop_pct": intra_drop,
        "achieved_peak_times": achieved_peak_times,
        "sample_rate_hz": round(float(rec.fps), 1),
        "duration_sec": round(rec.duration_sec, 2),
        "frame_count": rec.frame_count,
        "summary_text": (
            f"足跟离地到位 {achieved_reps}/{target_reps} 次（到位率 {completion_rate_pct:.1f}%）{extra_note}，"
            f"前掌左右 {fore_left_ratio:.1f}%/{fore_right_ratio:.1f}%，支撑分担 {sup_txt}"
            if attempted_reps > 0 else qc_msg
        ),
    }


def analyze_single_leg(
    rec: TrialRecording,
    baseline_load: float,
    support_side: str,
    max_duration: float = 15.0,
    hint_split_col: Optional[int] = None,
    baseline_assisted: bool = False,
    support_mode: Optional[str] = None,
) -> Dict[str, Any]:
    """
    动作 3：单腿站立（计时上限按分型：活力型 30s / 衰弱前期&衰弱型 10s）。
    - N1：未扶支撑方式不计算手扶支撑依赖
    - N2：基于静立分界列自动检测实际承重侧与目标支撑侧是否相反（wrong_side_detected）
    - N5：手动提前终止（未满上限且未触地）标记 truncated_early=True，报告标注“手动终止 / ≥X.Xs（未测满）”
    - N6：抬脚判定阈值（<8%）与触地判定阈值（>=15%）滞回分离
    - D6：稳态单腿 COP 剔除抬脚后前 0.5s 和落地前最后 0.2s
    """
    rec = clean_trial_recording(rec, action_code=ACTION_SINGLE_LEG, allow_zero_gaps=False)
    total_raw = rec.frames_body.sum(axis=(1, 2))
    effective_base = baseline_load if baseline_load > 50.0 else (float(np.percentile(total_raw, 95)) if total_raw.size else 0.0)
    if effective_base <= 50.0 or total_raw.size < 5 or rec.duration_sec < 0.8:
        return {
            "action_code": ACTION_SINGLE_LEG, "side": support_side, "valid": False,
            "suggested_status": STATUS_INVALID,
            "qc_reason": "未采集到有效站立信号（垫面无有效压力或时长过短），请重测",
            "hold_time_sec": 0.0, "touchdown_count": 0, "support_ratio_pct": None,
            "cop_path_mm": 0.0, "cop_area_mm2": 0.0,
            "truncated_early": False, "wrong_side_detected": False,
            "lift_off_thr_pct": round(SLS_LIFT_OFF_THR * 100.0, 1),
            "touchdown_thr_pct": round(SLS_TOUCHDOWN_THR * 100.0, 1),
            "sample_rate_hz": round(float(rec.fps), 1),
            "duration_sec": round(rec.duration_sec, 2), "frame_count": rec.frame_count,
            "summary_text": "采集无效：无有效足底压力信号",
        }

    t = rec.times
    ext = extract_single_leg_support_series(rec, support_side, effective_base, hint_split_col=hint_split_col)
    total = ext["total"]
    support_load = ext["support_load"]
    lifted_load = ext["lifted_load"]
    support_col_slice = ext["support_col_slice"]
    detected_side = ext["detected_support_side"]
    wrong_side_detected = bool(ext["wrong_side_detected"])
    frame_tot = total

    lifted_ratio = smooth_1d(lifted_load / effective_base, rec.fps, cutoff_hz=6.0)
    support_ratio = smooth_1d(support_load / effective_base, rec.fps, cutoff_hz=6.0)

    # N6：滞回双阈值（抬脚 <8% 进入计时；触地 >=15% 退出计时），有效抑制传感器轻度零漂
    in_hold = bool(lifted_ratio[0] < SLS_LIFT_OFF_THR and support_ratio[0] > 0.25)
    off_mask = np.zeros(lifted_ratio.size, dtype=bool)
    for i in range(lifted_ratio.size):
        if not in_hold:
            if lifted_ratio[i] < SLS_LIFT_OFF_THR and support_ratio[i] > 0.25:
                in_hold = True
        else:
            if lifted_ratio[i] >= SLS_TOUCHDOWN_THR or support_ratio[i] <= 0.15:
                in_hold = False
        off_mask[i] = in_hold

    min_run = max(2, int(round(rec.fps * 0.10)))
    off_clean = _debounce_binary(off_mask, min_run_frames=min_run)

    segments: List[tuple[int, int, float]] = []
    idx = 0
    n = off_clean.size
    while idx < n:
        if not off_clean[idx]:
            idx += 1
            continue
        end = idx + 1
        while end < n and off_clean[end]:
            end += 1
        dur = float(t[end - 1] - t[idx])
        if dur >= 0.25:
            segments.append((idx, end - 1, dur))
        idx = end

    if not segments:
        has_standing = float(np.mean(frame_tot > effective_base * 0.25)) >= 0.5
        return {
            "action_code": ACTION_SINGLE_LEG, "side": support_side,
            "valid": has_standing,
            "suggested_status": STATUS_ATTEMPTED_INCOMPLETE if has_standing else STATUS_INVALID,
            "needs_operator_confirm": True,
            "qc_reason": (
                "对侧脚未能明显离开垫面（保持 0.0s）。若属识别问题请重测；若受试者已尽力尝试但无法抬脚，请确认标记为【尝试未完成】"
                if has_standing else "垫面压力不足，采集无效，请重测"
            ),
            "hold_time_sec": 0.0, "touchdown_count": 0, "ended_by": "未能离地",
            "truncated_early": False,
            "detected_support_side": detected_side,
            "wrong_side_detected": wrong_side_detected,
            "lift_off_thr_pct": round(SLS_LIFT_OFF_THR * 100.0, 1),
            "touchdown_thr_pct": round(SLS_TOUCHDOWN_THR * 100.0, 1),
            "support_ratio_pct": _clip_support_ratio_pct(
                total[total > effective_base * 0.25], effective_base, baseline_assisted, support_mode=support_mode
            ),
            "cop_path_mm": 0.0, "cop_area_mm2": 0.0,
            "hold_start_sec": None, "hold_end_sec": None, "max_duration_sec": max_duration,
            "sample_rate_hz": round(float(rec.fps), 1),
            "duration_sec": round(rec.duration_sec, 2), "frame_count": rec.frame_count,
            "summary_text": "未能离地（保持 0.0s，需确认重测或尝试未完成）" if has_standing else "采集无效：垫面有效站立帧不足",
        }

    best_seg = max(segments, key=lambda seg: seg[2])
    s_idx, e_idx, raw_dur = best_seg
    hold_time = min(max_duration, raw_dur)
    touched_after = (e_idx < n - 2) and bool(np.any(lifted_ratio[e_idx + 1:] >= SLS_TOUCHDOWN_THR))
    truncated_early = False
    if hold_time >= max_duration - 0.15:
        ended_by = f"达到 {int(round(max_duration))}s 上限"
        touchdown_count = 0
    elif touched_after:
        ended_by = "对侧脚触地"
        valid_segs = [seg for seg in segments if seg[2] >= 0.8 or seg is best_seg]
        touchdown_count = max(
            1,
            sum(1 for _, ei, _ in valid_segs if ei < n - 2 and np.any(lifted_ratio[ei + 1:] >= SLS_TOUCHDOWN_THR)),
        )
    else:
        ended_by = "手动终止"
        touchdown_count = 0
        # N5：未触地且显著短于分型上限秒数（提前手动结束），标为未测满
        if hold_time < max_duration - 0.5:
            truncated_early = True

    hold_mask = np.zeros(n, dtype=bool)
    hold_mask[s_idx:e_idx + 1] = True
    support_ratio_pct = _clip_support_ratio_pct(
        total[hold_mask], effective_base, baseline_assisted, support_mode=support_mode
    )

    # D6：计算稳定单腿 COP，剔除抬脚后 0.5s 过渡期与落地前 0.2s
    t_start = float(t[s_idx])
    t_end = float(t[e_idx])
    if raw_dur > 1.2:
        steady_cop_mask = hold_mask & (t >= t_start + 0.5) & (t <= t_end - 0.2)
    elif raw_dur > 0.6:
        steady_cop_mask = hold_mask & (t >= t_start + 0.15) & (t <= t_end - 0.15)
    else:
        steady_cop_mask = hold_mask
    if int(np.sum(steady_cop_mask)) < 3:
        steady_cop_mask = hold_mask

    cop = compute_cop_metrics(rec.frames_body, rec.fwd_pitch_mm, rec.lr_pitch_mm, support_col_slice, frame_mask=steady_cop_mask)

    side_cn = "左脚" if support_side == SIDE_LEFT else "右脚"
    sugg = STATUS_COMPLETED if hold_time >= 0.5 else STATUS_ATTEMPTED_INCOMPLETE
    qc_parts: List[str] = []
    need_confirm = False
    if wrong_side_detected:
        det_cn = "左脚" if detected_side == SIDE_LEFT else "右脚"
        qc_parts.append(f"检测到实际承重侧位于【{det_cn}】，与目标【{side_cn}支撑】相反，请核对受试者是否抬错脚或传感垫方向")
        need_confirm = True
    if truncated_early:
        qc_parts.append(f"本试次于 {hold_time:.1f}s 手动提前终止（未满 {int(round(max_duration))}s 上限且未触地），建议重测")
    elif hold_time < 1.5:
        qc_parts.append(f"单腿仅保持 {hold_time:.1f}s，请确认是否为真实能力（可重测或标为【尝试未完成】）")
    qc_msg = "；".join(qc_parts)

    if baseline_assisted:
        sup_txt = "轻扶基准(不计算)"
    elif support_mode is not None and is_unassisted_support(support_mode):
        sup_txt = "不适用(未扶)"
    elif support_ratio_pct is None:
        sup_txt = "不适用"
    else:
        sup_txt = f"{support_ratio_pct:.1f}%"

    hold_disp = f"≥{hold_time:.1f}s（未测满）" if truncated_early else f"{hold_time:.1f}s"
    return {
        "action_code": ACTION_SINGLE_LEG,
        "side": support_side,
        "valid": True,
        "suggested_status": sugg,
        "needs_operator_confirm": need_confirm,
        "qc_reason": qc_msg,
        "hold_time_sec": round(hold_time, 2),
        "touchdown_count": int(touchdown_count),
        "ended_by": ended_by,
        "truncated_early": truncated_early,
        "detected_support_side": detected_side,
        "wrong_side_detected": wrong_side_detected,
        "lift_off_thr_pct": round(SLS_LIFT_OFF_THR * 100.0, 1),
        "touchdown_thr_pct": round(SLS_TOUCHDOWN_THR * 100.0, 1),
        "support_ratio_pct": support_ratio_pct,
        "cop_path_mm": cop["cop_path_mm"],
        "cop_area_mm2": cop["cop_area_mm2"],
        "hold_start_sec": round(t_start, 2),
        "hold_end_sec": round(t_end, 2),
        "max_duration_sec": max_duration,
        "sample_rate_hz": round(float(rec.fps), 1),
        "duration_sec": round(rec.duration_sec, 2),
        "frame_count": rec.frame_count,
        "summary_text": (
            f"{side_cn}单腿保持 {hold_disp}（{ended_by}，触地 {touchdown_count} 次），"
            f"支撑分担 {sup_txt}"
        ),
    }


def analyze_stepping(
    rec: TrialRecording,
    baseline_load: float,
    target_duration: float = 30.0,
    hint_split_col: Optional[int] = None,
    baseline_assisted: bool = False,
    support_mode: Optional[str] = None,
) -> Dict[str, Any]:
    """
    动作 4：原地踏步（30 秒/遍）
    N4 统一定义：
      - 左/右脚落地事件 = 单足离地后再次着地（滞回阈值：离地 <14%，落地 >=22% 单足峰值）
      - 总步数 = 左脚落地次数 + 右脚落地次数（全时长统计，与波形 1:1 吻合）
      - 步频 = 总步数 ÷ 有效踏步时长 × 60（全报告唯一口径）
    """
    rec = clean_trial_recording(rec, action_code=ACTION_STEPPING, allow_zero_gaps=False)
    total, left, right, split_col = compute_left_right_series(
        rec.frames_body, hint_split_col=hint_split_col, lr_pitch_mm=rec.lr_pitch_mm,
    )
    effective_base = baseline_load if baseline_load > 50.0 else (float(np.percentile(total, 95)) if total.size else 0.0)
    if effective_base <= 50.0 or total.size < 5:
        return {
            "action_code": ACTION_STEPPING, "valid": False,
            "suggested_status": STATUS_INVALID,
            "qc_reason": "未采集到有效足底压力信号，请重新测试",
            "step_count": 0, "left_step_count": 0, "right_step_count": 0,
            "cadence_spm": 0.0, "double_support_pct": 100.0,
            "left_single_support_sec": 0.0, "right_single_support_sec": 0.0,
            "effective_duration_sec": 0.0,
            "sample_rate_hz": round(float(rec.fps), 1),
            "duration_sec": round(rec.duration_sec, 2), "frame_count": rec.frame_count,
            "summary_text": "采集无效：无有效足底压力信号",
        }

    t = rec.times
    # N4 / D4：按单足各自 90 分位有效承重做自适应归一化，兼顾重度手扶与单脚读数压缩，同时准确捕捉每一次落地
    l_peak = float(np.percentile(left, 90))
    r_peak = float(np.percentile(right, 90))
    min_foot_peak = max(80.0, effective_base * 0.12)

    def _foot_contact(series: np.ndarray, foot_peak: float) -> np.ndarray:
        if foot_peak < min_foot_peak:
            return np.zeros(series.size, dtype=bool)
        norm = smooth_1d(series / foot_peak, rec.fps, cutoff_hz=8.0)
        on_thr, off_thr = 0.22, 0.14
        state = bool(norm[0] >= on_thr)
        out = np.zeros(norm.size, dtype=bool)
        for i in range(norm.size):
            if state:
                if norm[i] < off_thr:
                    state = False
            else:
                if norm[i] >= on_thr:
                    state = True
            out[i] = state
        return _debounce_binary(out, min_run_frames=max(2, int(round(rec.fps * 0.06))))

    c_l = _foot_contact(left, l_peak)
    c_r = _foot_contact(right, r_peak)

    # 全时长统计所有落地事件（与完整波形图 1:1 吻合，不再静默截去首尾 1.5s）
    l_strikes = t[1:][(c_l[1:]) & (~c_l[:-1])]
    r_strikes = t[1:][(c_r[1:]) & (~c_r[:-1])]
    left_step_count = int(l_strikes.size)
    right_step_count = int(r_strikes.size)
    all_strikes = np.sort(np.concatenate((l_strikes, r_strikes)))
    step_count = left_step_count + right_step_count

    # 有效踏步时长：从首次抬脚/落地状态切换至最后一次状态切换（自动排除起跑前静立等待段）
    l_changes = np.nonzero(c_l[1:] != c_l[:-1])[0] + 1
    r_changes = np.nonzero(c_r[1:] != c_r[:-1])[0] + 1
    all_changes = np.sort(np.concatenate((l_changes, r_changes)))
    if all_changes.size >= 2:
        act_start_i = int(all_changes[0])
        act_end_i = int(all_changes[-1])
        effective_dur = float(t[act_end_i] - t[act_start_i])
        if effective_dur < 0.5:
            effective_dur = max(float(rec.duration_sec), 0.1)
    else:
        act_start_i = 0
        act_end_i = int(t.size - 1)
        effective_dur = max(float(rec.duration_sec), 0.1)

    # N4 唯一步频公式：步频 = 总步数 ÷ 有效踏步时长 × 60
    if step_count >= 1 and effective_dur > 0:
        cadence_spm = round(step_count / effective_dur * 60.0, 1)
    else:
        cadence_spm = 0.0

    if step_count >= 3:
        step_intervals = np.diff(all_strikes)
        valid_intervals = step_intervals[(step_intervals >= 0.20) & (step_intervals <= 2.5)]
        if valid_intervals.size >= 2:
            mean_step_int = float(np.mean(valid_intervals))
            rhythm_cv = round(float(np.std(valid_intervals)) / mean_step_int * 100.0, 1)
        else:
            rhythm_cv = 0.0
    else:
        rhythm_cv = 0.0

    # 相位占比与单足支撑时长均在有效踏步段 [act_start_i, act_end_i] 内计算
    ts_phase = t[act_start_i:act_end_i + 1]
    cl_phase = c_l[act_start_i:act_end_i + 1]
    cr_phase = c_r[act_start_i:act_end_i + 1]

    dt = np.diff(ts_phase)
    if dt.size > 0:
        both_on = cl_phase[:-1] & cr_phase[:-1]
        total_t = float(np.sum(dt))
        double_support_pct = round((float(np.sum(dt[both_on])) / total_t * 100.0) if total_t > 1e-6 else 0.0, 1)
        left_stance_pct = round((float(np.sum(dt[cl_phase[:-1]])) / total_t * 100.0) if total_t > 1e-6 else 0.0, 1)
        right_stance_pct = round((float(np.sum(dt[cr_phase[:-1]])) / total_t * 100.0) if total_t > 1e-6 else 0.0, 1)
        left_swing_pct = round(max(0.0, 100.0 - left_stance_pct), 1)
        right_swing_pct = round(max(0.0, 100.0 - right_stance_pct), 1)
    else:
        double_support_pct = 0.0
        left_stance_pct = 0.0
        right_stance_pct = 0.0
        left_swing_pct = 0.0
        right_swing_pct = 0.0

    def mean_episode_duration(mask: np.ndarray, time_vec: np.ndarray) -> float:
        durs: List[float] = []
        i = 0
        m = mask.size
        while i < m:
            if not mask[i]:
                i += 1
                continue
            j = i + 1
            while j < m and mask[j]:
                j += 1
            dur = float(time_vec[j - 1] - time_vec[i])
            if 0.06 <= dur <= 3.0:
                durs.append(dur)
            i = j
        return round(float(np.mean(durs)), 3) if durs else 0.0

    left_ss_sec = mean_episode_duration(cl_phase & (~cr_phase), ts_phase)
    right_ss_sec = mean_episode_duration(cr_phase & (~cl_phase), ts_phase)
    double_ep_sec = mean_episode_duration(cl_phase & cr_phase, ts_phase)

    mean_lr = 0.5 * (left_ss_sec + right_ss_sec)
    if mean_lr > 1e-6:
        sym_error_pct = round(abs(left_ss_sec - right_ss_sec) / mean_lr * 100.0, 1)
    else:
        sym_error_pct = 0.0

    # N1 / D2：仅在手扶动作且非轻扶基准下计算支撑依赖比例
    steady_tot = total[act_start_i:act_end_i + 1]
    steady_on = (cl_phase | cr_phase) & (steady_tot > effective_base * 0.25)
    active_total = steady_tot[steady_on]
    if active_total.size >= 10:
        lo_q, hi_q = np.percentile(active_total, [10, 95])
        trimmed_tot = active_total[(active_total >= lo_q) & (active_total <= hi_q)]
        if trimmed_tot.size >= 3:
            active_total = trimmed_tot
    support_ratio_pct = _clip_support_ratio_pct(
        active_total, effective_base, baseline_assisted, support_mode=support_mode
    )

    if all_strikes.size >= 6 and effective_dur > 1.0:
        mid_t = 0.5 * (ts_phase[0] + ts_phase[-1])
        first_c = int(np.sum(all_strikes < mid_t)) / max(mid_t - ts_phase[0], 1e-6) * 60.0
        second_c = int(np.sum(all_strikes >= mid_t)) / max(ts_phase[-1] - mid_t, 1e-6) * 60.0
        cadence_drop_pct = round(max(0.0, (first_c - second_c) / max(first_c, 1e-6) * 100.0), 1)
    else:
        cadence_drop_pct = 0.0

    duration_ratio = round(min(1.0, effective_dur / float(max(target_duration, 1.0))), 3)

    if step_count < 2:
        valid = False
        sugg = STATUS_INVALID
        qc_msg = f"仅识别出 {step_count} 步，双足离地动作过少（疑似受试者未充分抬脚或站偏），建议现场重测"
    elif step_count < 4 and rec.duration_sec >= 12.0:
        valid = True
        sugg = STATUS_ATTEMPTED_INCOMPLETE
        qc_msg = f"仅识别出 {step_count} 步（偏少），建议确认是否重测或标记【尝试未完成】"
    elif rec.duration_sec < max(10.0, target_duration * 0.5):
        valid = True
        sugg = STATUS_ATTEMPTED_INCOMPLETE
        qc_msg = f"有效踏步仅持续 {rec.duration_sec:.1f}s（未达规定时长），记为【尝试未完成】"
    else:
        valid = True
        sugg = STATUS_COMPLETED
        qc_msg = ""

    if baseline_assisted:
        sup_txt = "轻扶基准(不计算)"
    elif support_mode is not None and is_unassisted_support(support_mode):
        sup_txt = "不适用(未扶)"
    elif support_ratio_pct is None:
        sup_txt = "不适用"
    else:
        sup_txt = f"{support_ratio_pct:.1f}%"

    return {
        "action_code": ACTION_STEPPING,
        "valid": valid,
        "suggested_status": sugg,
        "needs_operator_confirm": step_count < 2,
        "qc_reason": qc_msg,
        "step_count": step_count,
        "left_step_count": left_step_count,
        "right_step_count": right_step_count,
        "cadence_spm": cadence_spm,
        "left_stance_pct": left_stance_pct,
        "right_stance_pct": right_stance_pct,
        "left_swing_pct": left_swing_pct,
        "right_swing_pct": right_swing_pct,
        "left_single_support_sec": left_ss_sec,
        "right_single_support_sec": right_ss_sec,
        "double_support_time_sec": double_ep_sec,
        "double_support_pct": double_support_pct,
        "symmetry_error_pct": sym_error_pct,
        "rhythm_cv_pct": rhythm_cv,
        "support_ratio_pct": support_ratio_pct,
        "intra_cadence_drop_pct": float(cadence_drop_pct),
        "left_strike_times": [round(float(x), 2) for x in l_strikes[:60]],
        "right_strike_times": [round(float(x), 2) for x in r_strikes[:60]],
        "effective_duration_sec": round(effective_dur, 2),
        "sample_rate_hz": round(float(rec.fps), 1),
        "duration_sec": round(rec.duration_sec, 2),
        "duration_ratio": duration_ratio,
        "frame_count": rec.frame_count,
        "summary_text": (
            f"有效踏步 {step_count} 步（左{left_step_count}/右{right_step_count}），有效时长 {effective_dur:.1f}s，步频 {cadence_spm:.1f} 步/分，"
            f"双脚着地占比 {double_support_pct:.1f}%，单脚支撑 左{left_ss_sec:.2f}s/右{right_ss_sec:.2f}s，支撑分担 {sup_txt}"
            if valid else qc_msg
        ),
    }


def analyze_trial_recording(
    action_code: str,
    rec: TrialRecording,
    baseline_load: float = 0.0,
    side: str = "BOTH",
    assisted: bool = False,
    hint_split_col: Optional[int] = None,
    baseline_assisted: bool = False,
    target_reps: Optional[int] = None,
    target_duration: Optional[float] = None,
    support_mode: Optional[str] = None,
) -> Dict[str, Any]:
    """统一分发接口：按动作类型对单试次记录执行分析（向导即时质检与后台完整分析共用）。"""
    if action_code == ACTION_QUIET_STAND:
        return analyze_quiet_stand(rec, assisted=assisted)
    if action_code == ACTION_SIT_TO_STAND:
        return analyze_sit_to_stand(
            rec, baseline_load=baseline_load,
            target_reps=int(target_reps or 5),
            hint_split_col=hint_split_col,
            baseline_assisted=baseline_assisted,
            support_mode=support_mode,
        )
    if action_code == ACTION_HEEL_RAISE:
        return analyze_heel_raise(
            rec, baseline_load=baseline_load,
            target_reps=int(target_reps or 10),
            hint_split_col=hint_split_col,
            baseline_assisted=baseline_assisted,
            support_mode=support_mode,
        )
    if action_code == ACTION_SINGLE_LEG:
        return analyze_single_leg(
            rec, baseline_load=baseline_load,
            support_side=side,
            max_duration=float(target_duration or 15.0),
            hint_split_col=hint_split_col,
            baseline_assisted=baseline_assisted,
            support_mode=support_mode,
        )
    if action_code == ACTION_STEPPING:
        return analyze_stepping(
            rec, baseline_load=baseline_load,
            target_duration=float(target_duration or 30.0),
            hint_split_col=hint_split_col,
            baseline_assisted=baseline_assisted,
            support_mode=support_mode,
        )
    raise ValueError(f"未知动作代码：{action_code}")
