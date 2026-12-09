#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
V2.0 五阶段（准备0 静立称重 + 4 个基础动作）足底压力专项信号分析器。

全部核心指标严格来自大幅负荷跳变信号：
  - 准备 0 静立称重：体重基准 F_base、静立左右负重比、双足分界列
  - 动作 1 坐站起立：有效站直次数、5次总时间、单次耗时、站直左右负重比、手扶支撑比例
  - 动作 2 提踵：完成次数、足跟离地到位率、单次用时与节律CV、左右前掌负重比、手扶支撑比例
  - 动作 3 单腿站立：保持时间、对侧触地次数、手扶支撑比例（支撑脚COP仅作参考）
  - 动作 4 原地踏步：步频、单脚支撑时间、双脚同时着地时间及占比、左右对称偏差、节律变异CV、手扶支撑比例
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
)
from assessment_engine.preprocessor import (
    TrialRecording,
    clean_trial_recording,
    compute_cop_metrics,
    compute_forefoot_heel_series,
    compute_left_right_series,
    smooth_1d,
)


def _clip_support_ratio_pct(load_values: np.ndarray, baseline_load: float) -> float:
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
    """准备 0：静立称重（10 秒）— 先自动清洗上垫/走过干扰，再锁定最稳定静立窗口提取 F_base。"""
    rec = clean_trial_recording(rec, action_code=ACTION_QUIET_STAND, allow_zero_gaps=False)
    total, left, right, split_col = compute_left_right_series(rec.frames_body, lr_pitch_mm=rec.lr_pitch_mm)
    n = total.size
    if n >= 18:
        # 在有效站立段内滑动搜索最平稳的连续窗口（约 4 秒或总长的 55%），自动避开开头走上垫与末尾走下垫的脚步波动
        win = max(8, min(int(round(rec.fps * 4.0)), int(round(n * 0.55))))
        best_score = float("inf")
        best_s = slice(int(round(n * 0.15)), max(int(round(n * 0.15)) + 3, n - int(round(n * 0.15))))
        step = max(1, win // 12)
        global_med = float(np.median(total[total > 40.0])) if np.any(total > 40.0) else 0.0
        for i in range(0, n - win + 1, step):
            seg_t = total[i:i + win]
            mean_t = float(np.mean(seg_t))
            if mean_t < max(50.0, global_med * 0.65):
                continue
            seg_l = left[i:i + win]
            seg_r = right[i:i + win]
            # 综合总负荷波动 CV 与左右脚波动（走路脚步会导致左右剧烈交替波动）
            lr_ratio_seg = seg_l / np.maximum(seg_l + seg_r, 1.0)
            score = float(np.std(seg_t)) / mean_t + 1.5 * float(np.std(lr_ratio_seg))
            if score < best_score:
                best_score = score
                best_s = slice(i, i + win)
        s = best_s
    elif n >= 10:
        margin = int(round(n * 0.15))
        s = slice(margin, max(margin + 3, n - margin))
    else:
        s = slice(0, n)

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

    valid = baseline_load > 50.0
    cop = compute_cop_metrics(rec.frames_body[s], rec.fwd_pitch_mm, rec.lr_pitch_mm, slice(None)) if valid else {
        "cop_path_mm": 0.0, "cop_area_mm2": 0.0,
    }
    return {
        "action_code": ACTION_QUIET_STAND,
        "valid": valid,
        "baseline_total_load": round(baseline_load, 1),
        "assisted": bool(assisted),
        "left_ratio": left_ratio,
        "right_ratio": right_ratio,
        "stability_cv": stability_cv,
        "cop_path_mm": cop["cop_path_mm"],
        "cop_area_mm2": cop["cop_area_mm2"],
        "split_col": int(split_col),
        "duration_sec": round(rec.duration_sec, 2),
        "frame_count": rec.frame_count,
        "summary_text": (
            f"静立称重基准负荷 {baseline_load:.0f}（左 {left_ratio:.1f}% / 右 {right_ratio:.1f}%）"
            + (" [轻扶标注]" if assisted else "")
            if valid else "未检测到有效站立压力信号，请确认受试者双脚已站在垫面中央"
        ),
    }


def analyze_sit_to_stand(
    rec: TrialRecording,
    baseline_load: float,
    target_reps: int = 5,
    hint_split_col: Optional[int] = None,
) -> Dict[str, Any]:
    """
    动作 1：坐站起立（5 次）
    核心信号：坐位 0~20% 体重 → 站直 ~100% 体重（手扶时略有下降）。
    先自动清洗边缘干扰与首尾长空等，再通过双滞回状态机+双足承重校验识别每一次“完全站直”周期（剔除单脚走过误触）。
    """
    rec = clean_trial_recording(rec, action_code=ACTION_SIT_TO_STAND, allow_zero_gaps=True)
    total, left, right, split_col = compute_left_right_series(
        rec.frames_body, hint_split_col=hint_split_col, lr_pitch_mm=rec.lr_pitch_mm,
    )
    smooth_total = smooth_1d(total, rec.fps, cutoff_hz=3.5)
    t = rec.times

    effective_base = baseline_load if baseline_load > 50.0 else float(np.percentile(smooth_total, 95))
    if effective_base <= 50.0:
        return {
            "action_code": ACTION_SIT_TO_STAND, "valid": False, "completed_reps": 0,
            "target_reps": target_reps, "completion_ratio": 0.0, "summary_text": "无有效足底压力信号",
        }

    ratio = smooth_total / effective_base
    sit_floor = min(0.45, float(np.percentile(ratio, 15)))
    # 兼容坐位压力接近 0 且起坐停顿较长的情况：取 97 分位捕捉真实站直平台峰值
    stand_peak = float(np.percentile(ratio, 97))
    span = stand_peak - sit_floor

    if span < 0.25 or stand_peak < 0.45:
        return {
            "action_code": ACTION_SIT_TO_STAND, "valid": False, "completed_reps": 0,
            "target_reps": target_reps, "completion_ratio": 0.0,
            "duration_sec": round(rec.duration_sec, 2),
            "summary_text": "未检测到明显的坐-站负荷跃升（请确认起立时完全站直）",
        }

    # 判定完全站直的双滞回阈值：既尊重“接近体重基准”，也兼容扶手时峰值略低于 100% 的情况
    stand_thr = max(0.55, min(0.84, sit_floor + 0.68 * span))
    rise_thr = sit_floor + 0.25 * span
    sit_return_thr = sit_floor + 0.35 * span
    min_cycle_sec = 0.55

    # 状态机：SIT -> RISING -> STANDING -> SITTING -> SIT
    state = "SIT" if ratio[0] < stand_thr else "STANDING"
    rise_start_idx = 0
    stand_enter_idx = 0
    cycles: List[Dict[str, Any]] = []
    plateau_mask = np.zeros(ratio.size, dtype=bool)

    for i in range(1, ratio.size):
        r = ratio[i]
        if state == "SIT":
            if r >= rise_thr:
                state = "RISING"
                rise_start_idx = i
        elif state == "RISING":
            if r >= stand_thr:
                state = "STANDING"
                stand_enter_idx = i
            elif r < sit_floor + 0.15 * span:
                # 半途放弃未站直，退回坐位
                state = "SIT"
        elif state == "STANDING":
            plateau_mask[i] = True
            if r <= sit_return_thr:
                # 完成一次站直并回坐：额外校验站直平台期非单脚瞬间踩过（双足均承重 >= 12%）
                cycle_dur = float(t[i] - t[rise_start_idx])
                seg_l = float(np.sum(left[stand_enter_idx:i + 1]))
                seg_r = float(np.sum(right[stand_enter_idx:i + 1]))
                seg_lr = seg_l + seg_r
                bilateral_ok = (seg_lr > 1e-6) and (min(seg_l, seg_r) / seg_lr >= 0.12)
                if cycle_dur >= min_cycle_sec and bilateral_ok:
                    peak_idx = stand_enter_idx + int(np.argmax(ratio[stand_enter_idx:i + 1]))
                    cycles.append({
                        "start_t": float(t[rise_start_idx]),
                        "stand_t": float(t[peak_idx]),
                        "end_t": float(t[i]),
                        "duration_sec": round(cycle_dur, 2),
                        "peak_ratio": round(float(ratio[peak_idx]), 3),
                    })
                state = "SIT"

    # 若结束时受试者停留在最后一次完全站直状态（第 5 次站直即完成），也计入最后一次
    if state == "STANDING" and (t[-1] - t[rise_start_idx]) >= 0.4:
        seg_l = float(np.sum(left[stand_enter_idx:]))
        seg_r = float(np.sum(right[stand_enter_idx:]))
        seg_lr = seg_l + seg_r
        if seg_lr > 1e-6 and (min(seg_l, seg_r) / seg_lr >= 0.12):
            peak_idx = stand_enter_idx + int(np.argmax(ratio[stand_enter_idx:]))
            cycles.append({
                "start_t": float(t[rise_start_idx]),
                "stand_t": float(t[peak_idx]),
                "end_t": float(t[-1]),
                "duration_sec": round(float(t[-1] - t[rise_start_idx]), 2),
                "peak_ratio": round(float(ratio[peak_idx]), 3),
            })

    detected_reps = len(cycles)
    used_cycles = cycles[:target_reps]
    completed_reps = len(used_cycles)
    completion_ratio = round(min(1.0, completed_reps / float(target_reps)), 3)

    if completed_reps > 0:
        # 总时间口径：从第 1 次离开坐位启动，至第 N 次完成站直/周期结束
        total_time = float(used_cycles[-1]["end_t"] - used_cycles[0]["start_t"])
        if completed_reps == target_reps and total_time <= 0:
            total_time = sum(c["duration_sec"] for c in used_cycles)
        # 平台期左右负重比与手扶支撑比例
        if not np.any(plateau_mask):
            plateau_mask = ratio >= stand_thr
        l_stand = float(np.sum(left[plateau_mask]))
        r_stand = float(np.sum(right[plateau_mask]))
        lr_sum = l_stand + r_stand
        left_ratio = round((l_stand / lr_sum * 100.0) if lr_sum > 1e-6 else 50.0, 1)
        right_ratio = round(100.0 - left_ratio, 1)
        support_ratio_pct = _clip_support_ratio_pct(total[plateau_mask], effective_base)
        rep_durations = [c["duration_sec"] for c in used_cycles]
        mean_rep = round(float(np.mean(rep_durations)), 2)
    else:
        total_time = 0.0
        left_ratio = 50.0
        right_ratio = 50.0
        support_ratio_pct = 0.0
        rep_durations = []
        mean_rep = 0.0

    # 等效 5 次总时间（未做满 5 次时仅供内部参考，报告优先展示实测次数与实测时间）
    equiv_5_time = round(total_time / completion_ratio, 2) if completion_ratio > 0 else 0.0

    return {
        "action_code": ACTION_SIT_TO_STAND,
        "valid": completed_reps > 0,
        "completed_reps": completed_reps,
        "detected_reps": detected_reps,
        "target_reps": target_reps,
        "completion_ratio": completion_ratio,
        "total_time_sec": round(total_time, 2),
        "equivalent_5_time_sec": equiv_5_time,
        "mean_rep_time_sec": mean_rep,
        "rep_durations": rep_durations,
        "left_load_ratio": left_ratio,
        "right_load_ratio": right_ratio,
        "support_ratio_pct": support_ratio_pct,
        "duration_sec": round(rec.duration_sec, 2),
        "frame_count": rec.frame_count,
        "summary_text": (
            f"识别有效起立 {completed_reps}/{target_reps} 次，总耗时 {total_time:.1f}s，"
            f"站直左右负重 {left_ratio:.1f}%/{right_ratio:.1f}%，手扶支撑 {support_ratio_pct:.1f}%"
            if completed_reps > 0 else "未识别到完整起立周期，建议检查姿势后重测"
        ),
    }


def analyze_heel_raise(
    rec: TrialRecording,
    baseline_load: float,
    target_reps: int = 10,
    hint_split_col: Optional[int] = None,
) -> Dict[str, Any]:
    """
    动作 2：提踵（10 次/组）
    核心信号：提踵抬起时双足足跟区压力降至接近零，双侧前脚掌同时承重（过滤走上/走下垫单脚脚步干扰）。
    """
    rec = clean_trial_recording(rec, action_code=ACTION_HEEL_RAISE, allow_zero_gaps=False)
    total, left, right, split_col = compute_left_right_series(
        rec.frames_body, hint_split_col=hint_split_col, lr_pitch_mm=rec.lr_pitch_mm,
    )
    fh = compute_forefoot_heel_series(rec.frames_body, split_col, rec.fps)
    effective_base = baseline_load if baseline_load > 50.0 else float(np.percentile(total, 90))
    if effective_base <= 50.0:
        return {
            "action_code": ACTION_HEEL_RAISE, "valid": False, "attempted_reps": 0,
            "achieved_reps": 0, "target_reps": target_reps, "completion_rate_pct": 0.0,
            "summary_text": "无有效压力信号",
        }

    total_heel = smooth_1d(fh["total_heel"], rec.fps, cutoff_hz=3.5)
    total_fore = smooth_1d(fh["total_fore"], rec.fps, cutoff_hz=3.5)
    denom = np.maximum(total_heel + total_fore, 1.0)
    heel_share = total_heel / denom
    t = rec.times

    # 平站期足跟负荷占比基准（取高分位数代表双脚平放状态）
    heel_flat = float(np.percentile(heel_share, 85))
    if heel_flat < 0.12:
        return {
            "action_code": ACTION_HEEL_RAISE, "valid": False, "attempted_reps": 0,
            "achieved_reps": 0, "target_reps": target_reps, "completion_rate_pct": 0.0,
            "duration_sec": round(rec.duration_sec, 2),
            "summary_text": "平站足跟区压力过低，请确认双足全掌落在垫面并面向长边站立",
        }

    enter_thr = heel_flat * 0.58       # 低于平站足跟占比 58% 视为开始抬踵
    exit_thr = heel_flat * 0.75        # 恢复至 75% 以上视为放下完成一次
    achieved_thr = max(0.08, heel_flat * 0.18)  # 足跟压力降至接近零（到位判据）

    in_raise = False
    start_idx = 0
    episodes: List[Dict[str, Any]] = []
    peak_mask = np.zeros(heel_share.size, dtype=bool)

    for i in range(1, heel_share.size):
        hs = heel_share[i]
        if not in_raise:
            if hs <= enter_thr:
                in_raise = True
                start_idx = i
        else:
            if hs >= exit_thr or i == heel_share.size - 1:
                dur = float(t[i] - t[start_idx])
                # 剔除走上/走下垫时的单脚脚步干扰：真实双足提踵顶峰期左右前掌应同时受力（较轻侧 >= 15%）
                ep_lf = float(np.sum(fh["left_fore"][start_idx:i + 1]))
                ep_rf = float(np.sum(fh["right_fore"][start_idx:i + 1]))
                ep_lrf = ep_lf + ep_rf
                bilateral_fore = (ep_lrf > 1e-6) and (min(ep_lf, ep_rf) / ep_lrf >= 0.15)
                if dur >= 0.40 and bilateral_fore:
                    seg = heel_share[start_idx:i + 1]
                    min_hs = float(np.min(seg))
                    min_idx = start_idx + int(np.argmin(seg))
                    achieved = min_hs <= achieved_thr
                    # 标记该次提踵的顶部承重窗口用于统计前掌左右比例
                    top_win = seg <= (min_hs + 0.08)
                    peak_mask[start_idx:i + 1] |= top_win
                    episodes.append({
                        "start_t": float(t[start_idx]),
                        "peak_t": float(t[min_idx]),
                        "end_t": float(t[i]),
                        "duration_sec": round(dur, 2),
                        "min_heel_share": round(min_hs, 3),
                        "achieved": bool(achieved),
                    })
                in_raise = False

    attempted_reps = len(episodes)
    achieved_reps = sum(1 for ep in episodes if ep["achieved"])
    completion_rate_pct = round(min(100.0, achieved_reps / float(target_reps) * 100.0), 1)
    quality_rate_pct = round((achieved_reps / attempted_reps * 100.0) if attempted_reps > 0 else 0.0, 1)

    if attempted_reps >= 2:
        intervals = np.diff([ep["peak_t"] for ep in episodes])
        mean_interval = float(np.mean(intervals))
        rhythm_cv = round((float(np.std(intervals)) / mean_interval * 100.0) if mean_interval > 1e-6 else 0.0, 1)
        mean_rep_sec = round(float(np.mean([ep["duration_sec"] for ep in episodes])), 2)
    elif attempted_reps == 1:
        rhythm_cv = 0.0
        mean_rep_sec = round(episodes[0]["duration_sec"], 2)
    else:
        rhythm_cv = 0.0
        mean_rep_sec = 0.0

    # 左右前脚掌负重比例（在抬起顶点期统计）
    active_mask = peak_mask if np.any(peak_mask) else (total > effective_base * 0.3)
    lf = float(np.sum(fh["left_fore"][active_mask]))
    rf = float(np.sum(fh["right_fore"][active_mask]))
    lrf = lf + rf
    fore_left_ratio = round((lf / lrf * 100.0) if lrf > 1e-6 else 50.0, 1)
    fore_right_ratio = round(100.0 - fore_left_ratio, 1)
    support_ratio_pct = _clip_support_ratio_pct(total[active_mask], effective_base)

    # 组内前半 vs 后半到位率（供仅完成 1 组时评估耐力参考）
    if attempted_reps >= 4:
        mid = attempted_reps // 2
        first_half_rate = sum(1 for e in episodes[:mid] if e["achieved"]) / mid * 100.0
        second_half_rate = sum(1 for e in episodes[mid:] if e["achieved"]) / (attempted_reps - mid) * 100.0
        intra_drop = round(max(0.0, first_half_rate - second_half_rate), 1)
    else:
        intra_drop = 0.0

    return {
        "action_code": ACTION_HEEL_RAISE,
        "valid": attempted_reps > 0,
        "attempted_reps": attempted_reps,
        "achieved_reps": achieved_reps,
        "target_reps": target_reps,
        "completion_rate_pct": completion_rate_pct,
        "attempt_quality_pct": quality_rate_pct,
        "mean_rep_time_sec": mean_rep_sec,
        "rhythm_cv_pct": rhythm_cv,
        "forefoot_left_ratio": fore_left_ratio,
        "forefoot_right_ratio": fore_right_ratio,
        "support_ratio_pct": support_ratio_pct,
        "intra_set_drop_pct": intra_drop,
        "duration_sec": round(rec.duration_sec, 2),
        "frame_count": rec.frame_count,
        "summary_text": (
            f"完成提踵 {attempted_reps} 次，足跟离地到位 {achieved_reps}/{target_reps} 次（到位率 {completion_rate_pct:.1f}%），"
            f"前掌左右 {fore_left_ratio:.1f}%/{fore_right_ratio:.1f}%，手扶支撑 {support_ratio_pct:.1f}%"
            if attempted_reps > 0 else "未识别到明显足跟抬离过程，建议重新测试"
        ),
    }


def analyze_single_leg(
    rec: TrialRecording,
    baseline_load: float,
    support_side: str,
    max_duration: float = 15.0,
    hint_split_col: Optional[int] = None,
) -> Dict[str, Any]:
    """
    动作 3：单腿站立（左/右各最多 15 秒，对老年肌少症患者更友好；落脚即自动停表）
    先清洗首尾空垫与走过垫面的边缘干扰，再识别主有效单腿保持段（自动跳过开头 <0.6s 的上垫迈步）。
    """
    rec = clean_trial_recording(rec, action_code=ACTION_SINGLE_LEG, allow_zero_gaps=False)
    total, left, right, split_col = compute_left_right_series(
        rec.frames_body, hint_split_col=hint_split_col, lr_pitch_mm=rec.lr_pitch_mm,
    )
    effective_base = baseline_load if baseline_load > 50.0 else float(np.percentile(total, 95))
    if effective_base <= 50.0:
        return {
            "action_code": ACTION_SINGLE_LEG, "side": support_side, "valid": False,
            "hold_time_sec": 0.0, "touchdown_count": 0, "support_ratio_pct": 0.0,
            "summary_text": "无有效足底压力信号",
        }

    t = rec.times
    h, w = rec.frames_body.shape[1], rec.frames_body.shape[2]
    lr_pitch = float(rec.lr_pitch_mm) if rec.lr_pitch_mm > 0 else 28.125
    col_p = rec.frames_body.sum(axis=1)  # shape (N, W)
    frame_tot = col_p.sum(axis=1)

    # 基于真实物理毫米宽度的单足自适应识别：兼容受试者站在垫面中线(第16列)或任意左右位置单腿站立
    peak_per_frame = col_p.max(axis=1, keepdims=True)
    active_mask = col_p > np.maximum(peak_per_frame * 0.08, 8.0)
    spans_mm = np.zeros(col_p.shape[0], dtype=np.float64)
    centroids_col = np.full(col_p.shape[0], -1.0, dtype=np.float64)
    col_indices = np.arange(w, dtype=np.float64)
    for i in range(col_p.shape[0]):
        nz = np.nonzero(active_mask[i])[0]
        if nz.size > 0:
            spans_mm[i] = float(nz[-1] - nz[0] + 1) * lr_pitch
            w_sub = col_p[i, nz]
            w_sum = float(w_sub.sum())
            if w_sum > 0:
                centroids_col[i] = float(np.dot(nz, w_sub) / w_sum)

    single_foot_max_mm = max(185.0, lr_pitch * 3.6)
    one_foot_candidates = (spans_mm > 0.0) & (spans_mm <= single_foot_max_mm) & (frame_tot > effective_base * 0.30)
    min_run = max(2, int(round(rec.fps * 0.12)))

    if int(np.sum(one_foot_candidates)) >= min_run:
        # 锁定支撑脚在单腿期内的中心列，构造 ±98mm 支撑足包络带，带外任何压力即判定为对侧脚触地
        c_sup = float(np.median(centroids_col[one_foot_candidates]))
        band_mask = np.abs(col_indices - c_sup) * lr_pitch <= 98.0
        band_cols = np.nonzero(band_mask)[0]
        c_lo = int(band_cols[0]) if band_cols.size else 0
        c_hi = int(band_cols[-1]) + 1 if band_cols.size else w
        support_col_slice = slice(c_lo, c_hi)
        support_load = col_p[:, c_lo:c_hi].sum(axis=1)
        lifted_load = np.maximum(0.0, frame_tot - support_load)
    else:
        if support_side == SIDE_LEFT:
            support_load = left
            lifted_load = right
            support_col_slice = slice(0, split_col)
        else:
            support_load = right
            lifted_load = left
            support_col_slice = slice(split_col, w)

    lifted_ratio = smooth_1d(lifted_load / effective_base, rec.fps, cutoff_hz=6.0)
    support_ratio = smooth_1d(support_load / effective_base, rec.fps, cutoff_hz=6.0)

    # 抬起侧离地状态（带外/对侧 < 6% 体重且支撑侧 > 30% 体重）
    off_mask = (lifted_ratio < 0.06) & (support_ratio > 0.30)
    off_clean = _debounce_binary(off_mask, min_run_frames=min_run)

    # 寻找最长连续单腿保持段（以及起始后首次落地前的保持段）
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
        return {
            "action_code": ACTION_SINGLE_LEG, "side": support_side, "valid": True,
            "hold_time_sec": 0.0, "touchdown_count": 1, "ended_by": "未能离地",
            "support_ratio_pct": _clip_support_ratio_pct(total, effective_base),
            "cop_path_mm": 0.0, "cop_area_mm2": 0.0,
            "duration_sec": round(rec.duration_sec, 2), "frame_count": rec.frame_count,
            "summary_text": "未检测到对侧脚明显离地（保持时间 0.0s）",
        }

    # 清洗上垫走步干扰：若前段存在短暂上垫迈步（<0.8s）而随后有更长的正式单腿保持段，取最长有效保持段作为主评估段
    best_seg = max(segments, key=lambda seg: seg[2])
    s_idx, e_idx, raw_dur = best_seg
    hold_time = min(max_duration, raw_dur)
    # 结束原因：若保持满 15s 上限为达标上限；若该段结束后对侧脚出现压力回升则为触地结束
    touched_after = (e_idx < n - 2) and bool(np.any(lifted_ratio[e_idx + 1:] > 0.09))
    if hold_time >= max_duration - 0.15:
        ended_by = "达到 15s 满分上限"
        touchdown_count = 0
    elif touched_after:
        ended_by = "对侧脚触地"
        # 仅统计有效保持段之后发生的触地次数（排除前导走上垫的迈步）
        valid_segs = [seg for seg in segments if seg[2] >= 0.8 or seg is best_seg]
        touchdown_count = max(1, sum(1 for _, ei, _ in valid_segs if ei < n - 2 and np.any(lifted_ratio[ei + 1:] > 0.09)))
    else:
        ended_by = "手动结束"
        touchdown_count = 0

    hold_mask = np.zeros(n, dtype=bool)
    hold_mask[s_idx:e_idx + 1] = True
    support_ratio_pct = _clip_support_ratio_pct(total[hold_mask], effective_base)
    cop = compute_cop_metrics(rec.frames_body, rec.fwd_pitch_mm, rec.lr_pitch_mm, support_col_slice, frame_mask=hold_mask)

    side_cn = "左脚" if support_side == SIDE_LEFT else "右脚"
    return {
        "action_code": ACTION_SINGLE_LEG,
        "side": support_side,
        "valid": True,
        "hold_time_sec": round(hold_time, 2),
        "touchdown_count": int(touchdown_count),
        "ended_by": ended_by,
        "support_ratio_pct": support_ratio_pct,
        "cop_path_mm": cop["cop_path_mm"],
        "cop_area_mm2": cop["cop_area_mm2"],
        "duration_sec": round(rec.duration_sec, 2),
        "frame_count": rec.frame_count,
        "summary_text": (
            f"{side_cn}单腿保持 {hold_time:.1f}s（{ended_by}，触地 {touchdown_count} 次），"
            f"手扶支撑 {support_ratio_pct:.1f}%"
        ),
    }


def analyze_stepping(
    rec: TrialRecording,
    baseline_load: float,
    target_duration: float = 30.0,
    hint_split_col: Optional[int] = None,
) -> Dict[str, Any]:
    """
    动作 4：原地踏步（30 秒/遍）
    核心信号：左右脚交替整只脚离地/落地；先清洗首尾空垫与边缘干扰，并剔除首尾 1.5s 起停过渡段。
    """
    rec = clean_trial_recording(rec, action_code=ACTION_STEPPING, allow_zero_gaps=False)
    total, left, right, split_col = compute_left_right_series(
        rec.frames_body, hint_split_col=hint_split_col, lr_pitch_mm=rec.lr_pitch_mm,
    )
    effective_base = baseline_load if baseline_load > 50.0 else float(np.percentile(total, 95))
    if effective_base <= 50.0:
        return {
            "action_code": ACTION_STEPPING, "valid": False, "step_count": 0,
            "cadence_spm": 0.0, "double_support_pct": 100.0,
            "summary_text": "无有效足底压力信号",
        }

    t = rec.times
    l_ratio = smooth_1d(left / effective_base, rec.fps, cutoff_hz=10.0)
    r_ratio = smooth_1d(right / effective_base, rec.fps, cutoff_hz=10.0)

    def hysteresis_contact(arr: np.ndarray, on_thr: float = 0.14, off_thr: float = 0.07) -> np.ndarray:
        state = bool(arr[0] >= on_thr)
        out = np.zeros(arr.size, dtype=bool)
        for i in range(arr.size):
            if state:
                if arr[i] < off_thr:
                    state = False
            else:
                if arr[i] >= on_thr:
                    state = True
            out[i] = state
        return _debounce_binary(out, min_run_frames=max(2, int(round(rec.fps * 0.06))))

    c_l = hysteresis_contact(l_ratio)
    c_r = hysteresis_contact(r_ratio)

    # 若持续时间 >= 10 秒，剔除首尾各 1.5 秒起步/停止过渡段
    if rec.duration_sec >= 10.0:
        steady_mask = (t >= 1.5) & (t <= t[-1] - 1.5)
    else:
        steady_mask = np.ones(t.size, dtype=bool)

    idx_steady = np.nonzero(steady_mask)[0]
    if idx_steady.size < 10:
        idx_steady = np.arange(t.size)

    ts = t[idx_steady]
    cl = c_l[idx_steady]
    cr = c_r[idx_steady]
    steady_dur = float(ts[-1] - ts[0]) if ts.size >= 2 else 0.0

    # 检测左/右脚落地事件（0 -> 1 跳变）
    l_strikes = ts[1:][(cl[1:]) & (~cl[:-1])]
    r_strikes = ts[1:][(cr[1:]) & (~cr[:-1])]
    all_strikes = np.sort(np.concatenate((l_strikes, r_strikes)))
    step_count = int(all_strikes.size)

    if step_count >= 2 and steady_dur > 0:
        step_intervals = np.diff(all_strikes)
        valid_intervals = step_intervals[(step_intervals >= 0.22) & (step_intervals <= 2.5)]
        if valid_intervals.size >= 2:
            mean_step_int = float(np.mean(valid_intervals))
            cadence_spm = round(60.0 / mean_step_int, 1)
            rhythm_cv = round(float(np.std(valid_intervals)) / mean_step_int * 100.0, 1)
        else:
            cadence_spm = round(step_count / steady_dur * 60.0, 1)
            rhythm_cv = 0.0
    elif step_count == 1 and steady_dur > 0:
        cadence_spm = round(step_count / steady_dur * 60.0, 1)
        rhythm_cv = 0.0
    else:
        cadence_spm = 0.0
        rhythm_cv = 0.0

    # 单脚支撑与双脚同时着地相位统计（若有连续有效踏步，则限定在首末落地之间的实际踏步区间内统计，避免开拍前/结束前站立停顿虚高双支撑占比）
    if step_count >= 4 and float(all_strikes[-1] - all_strikes[0]) >= 3.0:
        active_step_mask = (ts >= all_strikes[0]) & (ts <= all_strikes[-1])
        ts_phase = ts[active_step_mask]
        cl_phase = cl[active_step_mask]
        cr_phase = cr[active_step_mask]
    else:
        ts_phase, cl_phase, cr_phase = ts, cl, cr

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

    # 左右脚分别步频估算（步/分钟，以单侧落地间隔折算双足等效步频用于左右对比表）
    def _side_cadence(strikes: np.ndarray) -> float:
        if strikes.size >= 2:
            diffs = np.diff(strikes)
            diffs = diffs[(diffs >= 0.40) & (diffs <= 5.0)]
            if diffs.size >= 1:
                return round(120.0 / float(np.mean(diffs)), 1)
        return cadence_spm

    left_cadence_spm = _side_cadence(l_strikes)
    right_cadence_spm = _side_cadence(r_strikes)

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

    left_ss_sec = mean_episode_duration(cl & (~cr), ts)
    right_ss_sec = mean_episode_duration(cr & (~cl), ts)
    double_ep_sec = mean_episode_duration(cl & cr, ts)

    mean_lr = 0.5 * (left_ss_sec + right_ss_sec)
    if mean_lr > 1e-6:
        sym_error_pct = round(abs(left_ss_sec - right_ss_sec) / mean_lr * 100.0, 1)
    else:
        sym_error_pct = 0.0

    active_total = total[idx_steady]
    active_total = active_total[active_total > effective_base * 0.25]
    support_ratio_pct = _clip_support_ratio_pct(active_total, effective_base)

    # 遍内前半 vs 后半步频对比（用于仅 1 遍时的耐力估算）
    if all_strikes.size >= 6:
        mid_t = 0.5 * (ts[0] + ts[-1])
        first_c = int(np.sum(all_strikes < mid_t)) / max(mid_t - ts[0], 1e-6) * 60.0
        second_c = int(np.sum(all_strikes >= mid_t)) / max(ts[-1] - mid_t, 1e-6) * 60.0
        cadence_drop_pct = round(max(0.0, (first_c - second_c) / max(first_c, 1e-6) * 100.0), 1)
    else:
        cadence_drop_pct = 0.0

    duration_ratio = round(min(1.0, rec.duration_sec / float(target_duration)), 3)
    valid = step_count >= 2

    return {
        "action_code": ACTION_STEPPING,
        "valid": valid,
        "step_count": step_count,
        "cadence_spm": cadence_spm,
        "left_cadence_spm": left_cadence_spm,
        "right_cadence_spm": right_cadence_spm,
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
        "intra_cadence_drop_pct": cadence_drop_pct,
        "duration_sec": round(rec.duration_sec, 2),
        "duration_ratio": duration_ratio,
        "frame_count": rec.frame_count,
        "summary_text": (
            f"有效踏步 {step_count} 步，步频 {cadence_spm:.1f} 步/分，双脚着地占比 {double_support_pct:.1f}%，"
            f"左右支撑偏差 {sym_error_pct:.1f}%，手扶支撑 {support_ratio_pct:.1f}%"
            if valid else "未识别到明显的左右交替踏步，请确认双脚依次抬离垫面"
        ),
    }


def analyze_trial_recording(
    action_code: str,
    rec: TrialRecording,
    baseline_load: float = 0.0,
    side: str = "BOTH",
    assisted: bool = False,
    hint_split_col: Optional[int] = None,
) -> Dict[str, Any]:
    """统一分发接口：按动作类型对单试次记录执行分析（向导即时质检与后台完整分析共用）。"""
    if action_code == ACTION_QUIET_STAND:
        return analyze_quiet_stand(rec, assisted=assisted)
    if action_code == ACTION_SIT_TO_STAND:
        return analyze_sit_to_stand(rec, baseline_load=baseline_load, hint_split_col=hint_split_col)
    if action_code == ACTION_HEEL_RAISE:
        return analyze_heel_raise(rec, baseline_load=baseline_load, hint_split_col=hint_split_col)
    if action_code == ACTION_SINGLE_LEG:
        return analyze_single_leg(rec, baseline_load=baseline_load, support_side=side, hint_split_col=hint_split_col)
    if action_code == ACTION_STEPPING:
        return analyze_stepping(rec, baseline_load=baseline_load, hint_split_col=hint_split_col)
    raise ValueError(f"未知动作代码：{action_code}")
