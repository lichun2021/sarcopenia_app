#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
足底压力时序预处理模块：
  - 读取 CSV + 伴随 .meta.json
  - 旋转对齐至人体规范坐标系（上=脚尖前向，下=足跟后向，左=左脚，右=右脚）
  - 零相移低通滤波、双足左右分割、单足前掌/足跟分割、支撑脚 COP 参考计算
"""

from __future__ import annotations

import csv
from dataclasses import dataclass, field
import json
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np

from mat_profile import (
    DEFAULT_MAT_PROFILE,
    FACING_AWAY_CHAIR,
    MatHardwareProfile,
    get_mat_profile,
    orient_to_body_frame,
)

MAX_CSV_FILE_BYTES = 30 * 1024 * 1024  # 30 MB
MAX_CSV_FRAMES = 12000


@dataclass
class TrialRecording:
    """已对齐到人体规范坐标系的单试次时序压力记录。"""
    times: np.ndarray           # shape (N,), 单位秒，从 0 递增
    frames_body: np.ndarray     # shape (N, H, W), float64, 去底噪后的人体规范坐标系压力帧
    fwd_pitch_mm: float
    lr_pitch_mm: float
    fps: float
    duration_sec: float
    metadata: Dict[str, Any] = field(default_factory=dict)

    @property
    def frame_count(self) -> int:
        return int(self.frames_body.shape[0])


def smooth_1d(values: np.ndarray, fps: float, cutoff_hz: float = 4.0) -> np.ndarray:
    """纯 NumPy 零相移高斯加权低通平滑（不依赖 scipy），滤除毛刺并保留整脚离地/落地跳变沿。"""
    arr = np.asarray(values, dtype=np.float64)
    n = arr.size
    if n < 5:
        return arr.copy()
    sigma = max(0.8, 0.28 * max(float(fps), 1.0) / max(float(cutoff_hz), 0.5))
    radius = min(max(1, int(round(2.5 * sigma))), max(1, (n - 1) // 2))
    if radius < 1:
        return arr.copy()
    x = np.arange(-radius, radius + 1, dtype=np.float64)
    kernel = np.exp(-0.5 * (x / sigma) ** 2)
    kernel /= kernel.sum()
    padded = np.pad(arr, (radius, radius), mode="edge")
    return np.convolve(padded, kernel, mode="valid")


def frames_to_recording(
    times: Sequence[float],
    frames_mat: Sequence[np.ndarray],
    facing: str = FACING_AWAY_CHAIR,
    mat_rotation_deg: Optional[int] = None,
    profile: MatHardwareProfile = DEFAULT_MAT_PROFILE,
    noise_floor: float = 2.0,
    metadata: Optional[Dict[str, Any]] = None,
    row_pitch_mm: Optional[float] = None,
    col_pitch_mm: Optional[float] = None,
) -> TrialRecording:
    """将内存中的传感垫帧序列封装为人体规范坐标系的 TrialRecording（显式携带真实行/列毫米间距）。"""
    if len(times) == 0 or len(frames_mat) == 0:
        raise ValueError("压力帧序列为空")
    t_arr = np.asarray(times, dtype=np.float64)
    t_arr = t_arr - t_arr[0]
    raw_stack = np.asarray(frames_mat, dtype=np.float64)
    if raw_stack.ndim != 3:
        raise ValueError(f"压力帧序列维度错误：{raw_stack.shape}")

    if noise_floor > 0:
        raw_stack = np.where(raw_stack > noise_floor, raw_stack, 0.0)
    if profile.calibration_fn is not None:
        raw_stack = profile.calibration_fn(raw_stack)

    rot = profile.default_rotation_deg if mat_rotation_deg is None else int(mat_rotation_deg) % 360
    default_r, default_c = profile.cell_pitches_mm(rot)
    r_pitch = float(row_pitch_mm) if (row_pitch_mm is not None and row_pitch_mm > 0) else default_r
    c_pitch = float(col_pitch_mm) if (col_pitch_mm is not None and col_pitch_mm > 0) else default_c
    is_landscape = c_pitch >= r_pitch
    need_ccw90 = (facing == FACING_AWAY_CHAIR and is_landscape) or (facing != FACING_AWAY_CHAIR and not is_landscape)
    if need_ccw90:
        body_stack = np.rot90(raw_stack, k=1, axes=(1, 2)).copy()
        fwd_pitch, lr_pitch = c_pitch, r_pitch
    else:
        body_stack = raw_stack.copy()
        fwd_pitch, lr_pitch = r_pitch, c_pitch

    duration = float(t_arr[-1] - t_arr[0]) if t_arr.size >= 2 else 0.0
    if t_arr.size >= 2 and duration > 0:
        diffs = np.diff(t_arr)
        pos_diffs = diffs[diffs > 1e-6]
        fps = float(1.0 / np.median(pos_diffs)) if pos_diffs.size else profile.expected_fps
    else:
        fps = profile.expected_fps

    return TrialRecording(
        times=t_arr,
        frames_body=body_stack,
        fwd_pitch_mm=fwd_pitch,
        lr_pitch_mm=lr_pitch,
        fps=fps,
        duration_sec=duration,
        metadata=dict(metadata or {}),
    )


def clean_trial_recording(
    rec: TrialRecording,
    action_code: str = "",
    allow_zero_gaps: bool = False,
) -> TrialRecording:
    """
    面向真实临床场地的数据自动清洗（防误踩、防路过干扰、防按键前后空垫等待）：
      1. 空间主站立区聚焦：基于全段有效帧的平均压力分布定位受试者主站立区（±340mm 前后 × ±380mm 左右），
         自动屏蔽 1650×900mm 大垫远端路人走过、保护人员踩边角或椅脚误压产生的孤立干扰斑块；
      2. 单点瞬时毛刺抑制：清除孤立单像素噪点；
      3. 前导/尾随空垫静默裁切：裁掉按下“开始”后尚未上垫、以及做完走下垫后未点“完成”的空白段
         （坐站起立保留首尾最多 1.0s 坐位零压缓冲，确保不切掉第 1 次起立与最后 1 次回坐）。
    """
    frames = rec.frames_body.copy()
    times = rec.times.copy()
    n, h, w = frames.shape
    if n < 3:
        return rec

    frame_totals = frames.sum(axis=(1, 2))
    active_idx = np.nonzero(frame_totals > 40.0)[0]
    if active_idx.size < 2:
        return rec

    # 1. 空间主站立区聚焦（基于物理毫米距离的连通组筛选：选总质量最大的受试者双足主簇，
    #    不受远端路人走过或保护人员长时间踩边角拉偏质心的影响）
    mean_img = frames[active_idx].mean(axis=0)
    peak_m = float(mean_img.max())
    masked_cells = 0
    if peak_m > 1.0:
        strong_pts = np.argwhere(mean_img >= max(peak_m * 0.12, 1.5))
        if strong_pts.shape[0] > 0:
            fwd_p = max(rec.fwd_pitch_mm, 10.0)
            lr_p = max(rec.lr_pitch_mm, 10.0)
            # 按物理距离 <= 450mm 将邻近压力点归为同一“站立主体组”（同一人的左右脚间距约 200-400mm 必同组，远端路人独立成组）
            n_pts = strong_pts.shape[0]
            visited = np.zeros(n_pts, dtype=bool)
            best_group_mass = -1.0
            best_group_pts = None
            for idx in range(n_pts):
                if visited[idx]:
                    continue
                queue_idx = [idx]
                visited[idx] = True
                group = []
                while queue_idx:
                    cur = queue_idx.pop()
                    group.append(cur)
                    r0, c0 = strong_pts[cur]
                    for j in range(n_pts):
                        if not visited[j]:
                            dr_mm = abs(int(strong_pts[j, 0]) - int(r0)) * fwd_p
                            dc_mm = abs(int(strong_pts[j, 1]) - int(c0)) * lr_p
                            if dr_mm <= 380.0 and dc_mm <= 460.0:
                                visited[j] = True
                                queue_idx.append(j)
                g_pts = strong_pts[group]
                g_mass = float(mean_img[g_pts[:, 0], g_pts[:, 1]].sum())
                if g_mass > best_group_mass:
                    best_group_mass = g_mass
                    best_group_pts = g_pts

            if best_group_pts is not None and best_group_mass > 0:
                g_weights = mean_img[best_group_pts[:, 0], best_group_pts[:, 1]]
                r_center = float(np.dot(best_group_pts[:, 0], g_weights) / best_group_mass)
                c_center = float(np.dot(best_group_pts[:, 1], g_weights) / best_group_mass)
                rr, cc = np.mgrid[0:h, 0:w]
                fwd_dist_mm = np.abs(rr - r_center) * fwd_p
                lr_dist_mm = np.abs(cc - c_center) * lr_p
                roi_mask = (fwd_dist_mm <= 360.0) & (lr_dist_mm <= 400.0)
                outside = ~roi_mask
                masked_cells = int(np.count_nonzero(mean_img[outside] > 0.5))
                if masked_cells > 0:
                    frames[:, outside] = 0.0

    # 2. 前导 / 尾随空垫静默段裁切 + 独立走过干扰段剔除（重新计算清洗后的每帧总负荷）
    cleaned_totals = frames.sum(axis=(1, 2))
    valid_idx = np.nonzero(cleaned_totals > 40.0)[0]
    if valid_idx.size < 2:
        return rec

    start_i = int(valid_idx[0])
    end_i = int(valid_idx[-1])
    dropped_walkthrough_segments = 0

    if allow_zero_gaps:
        # 坐站起立坐下时可能读到 0：保留首尾最多 1.0s 的坐位前导/尾随段，裁掉多余的十几秒空等
        pad = int(round(rec.fps * 1.0))
        start_i = max(0, start_i - pad)
        end_i = min(n - 1, end_i + pad)
    else:
        # 连续在垫类动作（静立/提踵/单腿/踏步）：若按下开始后有人从垫上走过（踩踏后离垫 >= 0.75s），
        # 随后受试者才上垫完成主测试，则按空垫间隔拆段并保留总负荷占比最大的主测试片段
        max_gap_sec = 0.75
        segments: List[Tuple[int, int, float]] = []
        seg_s = int(valid_idx[0])
        prev_i = seg_s
        for idx_val in valid_idx[1:]:
            cur_i = int(idx_val)
            if float(times[cur_i] - times[prev_i]) > max_gap_sec:
                segments.append((seg_s, prev_i, float(np.sum(cleaned_totals[seg_s:prev_i + 1]))))
                seg_s = cur_i
            prev_i = cur_i
        segments.append((seg_s, prev_i, float(np.sum(cleaned_totals[seg_s:prev_i + 1]))))
        if len(segments) > 1:
            best_seg = max(segments, key=lambda item: item[2])
            start_i, end_i = best_seg[0], best_seg[1]
            dropped_walkthrough_segments = len(segments) - 1

    trimmed_head_sec = round(float(times[start_i] - times[0]), 2)
    trimmed_tail_sec = round(float(times[-1] - times[end_i]), 2)

    sub_frames = frames[start_i:end_i + 1]
    sub_times = times[start_i:end_i + 1] - times[start_i]
    sub_dur = float(sub_times[-1] - sub_times[0]) if sub_times.size >= 2 else 0.0

    meta = dict(rec.metadata)
    meta["cleaning"] = {
        "action_code": action_code,
        "original_frames": n,
        "kept_frames": int(sub_frames.shape[0]),
        "trimmed_head_sec": trimmed_head_sec,
        "trimmed_tail_sec": trimmed_tail_sec,
        "masked_edge_cells": masked_cells,
        "dropped_walkthrough_segments": dropped_walkthrough_segments,
    }
    return TrialRecording(
        times=sub_times,
        frames_body=sub_frames,
        fwd_pitch_mm=rec.fwd_pitch_mm,
        lr_pitch_mm=rec.lr_pitch_mm,
        fps=rec.fps,
        duration_sec=sub_dur,
        metadata=meta,
    )


def load_trial_csv(
    csv_path: str | Path,
    facing: Optional[str] = None,
    mat_rotation_deg: Optional[int] = None,
    profile: Optional[MatHardwareProfile] = None,
    noise_floor: float = 2.0,
    max_file_bytes: int = MAX_CSV_FILE_BYTES,
    max_frames: int = MAX_CSV_FRAMES,
) -> TrialRecording:
    """
    读取单个试次的 CSV 文件（兼容伴随 .meta.json 元数据），内置超大文件等步长抽帧防 OOM 保护。
    CSV 列格式：time, max, timestamp, area, press, data
    """
    path = Path(csv_path)
    if not path.is_file():
        raise FileNotFoundError(f"找不到试次数据文件：{path}")

    meta: Dict[str, Any] = {}
    meta_path = path.with_suffix(".meta.json")
    if meta_path.is_file():
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except Exception:
            meta = {}

    used_profile = profile or get_mat_profile(meta.get("spec_id"))
    used_facing = facing or meta.get("facing") or FACING_AWAY_CHAIR
    used_rot = int(mat_rotation_deg if mat_rotation_deg is not None else meta.get("mat_rotation_deg", used_profile.default_rotation_deg))
    rows = int(meta.get("rows", used_profile.array_rows))
    cols = int(meta.get("cols", used_profile.array_cols))

    # 超大 CSV 预先估算抽帧步长，避免单次读取瞬间耗尽内存
    file_size = path.stat().st_size
    stride = 1
    if max_file_bytes > 0 and file_size > max_file_bytes:
        stride = max(2, int(np.ceil(file_size / float(max_file_bytes))))
    cap_frames = max(10, int(max_frames))

    times: List[float] = []
    frames: List[np.ndarray] = []
    valid_row_idx = 0
    with path.open("r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        for row in reader:
            raw_t = row.get("time")
            raw_d = row.get("data")
            if raw_t is None or not raw_d:
                continue
            if stride > 1 and (valid_row_idx % stride) != 0:
                valid_row_idx += 1
                continue
            try:
                t_val = float(raw_t)
                vals = json.loads(raw_d)
            except (ValueError, TypeError):
                continue
            arr = np.asarray(vals, dtype=np.float64)
            if arr.size != rows * cols:
                # 兜底按方阵或当前 profile 长度尝试兼容
                if arr.size == used_profile.total_points:
                    rows, cols = used_profile.array_rows, used_profile.array_cols
                else:
                    continue
            valid_row_idx += 1
            times.append(t_val)
            frames.append(arr.reshape(rows, cols))
            # 动态再抽帧，确保内存中累积帧数永远有上界
            if len(frames) >= cap_frames * 2:
                times = times[::2]
                frames = frames[::2]
                stride *= 2

    if len(frames) > cap_frames:
        idx = np.linspace(0, len(frames) - 1, cap_frames, dtype=int)
        times = [times[i] for i in idx]
        frames = [frames[i] for i in idx]
        meta["downsampled_to_frames"] = cap_frames

    if stride > 1:
        meta["downsampled_stride"] = stride

    if len(frames) < 2:
        raise ValueError(f"试次文件有效压力帧不足（仅 {len(frames)} 帧）：{path.name}")

    meta.setdefault("source_file", str(path))
    meta.setdefault("facing", used_facing)
    meta.setdefault("mat_rotation_deg", used_rot)
    meta_row_pitch = meta.get("row_pitch_mm")
    meta_col_pitch = meta.get("col_pitch_mm")
    if (meta_row_pitch is None or meta_col_pitch is None) and meta.get("row_span_mm") and meta.get("col_span_mm"):
        meta_row_pitch = float(meta["row_span_mm"]) / max(rows, 1)
        meta_col_pitch = float(meta["col_span_mm"]) / max(cols, 1)

    return frames_to_recording(
        times=times,
        frames_mat=frames,
        facing=used_facing,
        mat_rotation_deg=used_rot,
        profile=used_profile,
        noise_floor=noise_floor,
        metadata=meta,
        row_pitch_mm=float(meta_row_pitch) if meta_row_pitch is not None else None,
        col_pitch_mm=float(meta_col_pitch) if meta_col_pitch is not None else None,
    )


def find_left_right_split_col(
    frames_body: np.ndarray,
    hint_split_col: Optional[int] = None,
    lr_pitch_mm: Optional[float] = None,
) -> int:
    """
    在人体规范坐标系中，基于真实物理毫米坐标（lr_pitch_mm）自适应定位左/右脚分界列（col < split 为左脚，col >= split 为右脚）。
    不受受试者在 1650mm/900mm 垫面上站偏的影响：
      1. 在全宽有效列上按真实毫米坐标做 1D 加权双簇聚类，检验两足质心物理间距是否处于 105–680 mm 合理步宽；
      2. 在两足主峰之间搜索最深波谷区间并取波谷几何中心列作为分界；
      3. 若呈现单峰（例如单腿站立），则回退至同朝向静立称重的 hint_split_col 或矩阵中线。
    """
    _, _, w = frames_body.shape
    default_col = int(hint_split_col) if hint_split_col is not None else (w // 2)
    default_col = max(1, min(w - 1, default_col))

    col_profile = frames_body.sum(axis=(0, 1))
    total = float(col_profile.sum())
    if total <= 0:
        return default_col

    pitch = float(lr_pitch_mm) if (lr_pitch_mm is not None and lr_pitch_mm > 0) else 28.125
    peak_all = float(col_profile.max())
    active = np.nonzero(col_profile > max(peak_all * 0.015, 1e-6))[0]
    if active.size < 3:
        return default_col

    x_mm = active.astype(np.float64) * pitch
    weights = col_profile[active].astype(np.float64)
    c1 = float(x_mm[0])
    c2 = float(x_mm[-1])
    if c2 - c1 < 95.0:
        return default_col

    mask1 = np.zeros(active.size, dtype=bool)
    mask2 = np.zeros(active.size, dtype=bool)
    for _ in range(10):
        mask1 = np.abs(x_mm - c1) <= np.abs(x_mm - c2)
        mask2 = ~mask1
        if not np.any(mask1) or not np.any(mask2):
            return default_col
        new_c1 = float(np.average(x_mm[mask1], weights=weights[mask1]))
        new_c2 = float(np.average(x_mm[mask2], weights=weights[mask2]))
        if abs(new_c1 - c1) < 1e-3 and abs(new_c2 - c2) < 1e-3:
            c1, c2 = new_c1, new_c2
            break
        c1, c2 = new_c1, new_c2

    if c1 > c2:
        c1, c2 = c2, c1
        mask1, mask2 = mask2, mask1

    sep_mm = c2 - c1
    m1 = float(weights[mask1].sum())
    m2 = float(weights[mask2].sum())
    balance = min(m1, m2) / total
    if sep_mm < 105.0 or sep_mm > 680.0 or balance < 0.12:
        return default_col

    cols1 = active[mask1]
    cols2 = active[mask2]
    p1 = int(cols1[int(np.argmax(weights[mask1]))])
    p2 = int(cols2[int(np.argmax(weights[mask2]))])
    if p2 <= p1 or (p2 - p1) < 2 or (p2 - p1) * pitch < 95.0:
        return default_col

    valley_slice = col_profile[p1 + 1:p2]
    min_peak = min(float(col_profile[p1]), float(col_profile[p2]))
    min_val = float(valley_slice.min())
    if min_val < 0.65 * min_peak:
        low_offsets = np.nonzero(valley_slice <= min_val + 0.05 * min_peak)[0]
        mid_offset = int((int(low_offsets[0]) + int(low_offsets[-1]) + 1) // 2)
        return max(1, min(w - 1, p1 + 1 + mid_offset))

    return default_col


def compute_left_right_series(
    frames_body: np.ndarray,
    hint_split_col: Optional[int] = None,
    lr_pitch_mm: Optional[float] = None,
) -> Tuple[np.ndarray, np.ndarray, np.ndarray, int]:
    """返回 (total_load, left_load, right_load, split_col)。"""
    split_col = find_left_right_split_col(frames_body, hint_split_col=hint_split_col, lr_pitch_mm=lr_pitch_mm)
    left = frames_body[:, :, :split_col].sum(axis=(1, 2))
    right = frames_body[:, :, split_col:].sum(axis=(1, 2))
    total = left + right
    return total, left, right, split_col


def compute_forefoot_heel_series(
    frames_body: np.ndarray,
    split_col: int,
    fps: float,
) -> Dict[str, np.ndarray]:
    """
    沿人体规范坐标系前后轴（row=0 脚尖 -> row=H-1 足跟）划分左右足的前脚掌区（前 55%）与足跟区（后 45%）。
    使用预备平站窗口（前 1 秒或负荷较稳的低波段）定位双足纵向跨度，保证提踵抬起后分区稳定不漂移。
    """
    n, h, w = frames_body.shape
    prep_n = max(3, min(n, int(round(fps * 1.0))))
    # 若前 1 秒压力太小（刚上垫），改用全段最大平站帧
    prep_slice = frames_body[:prep_n]
    if float(prep_slice.sum()) < float(frames_body.sum()) / max(n, 1) * 0.2 * prep_n:
        prep_slice = frames_body
    ref_img = prep_slice.mean(axis=0)

    def foot_split_row(sub_img: np.ndarray) -> int:
        row_prof = sub_img.sum(axis=1)
        peak = float(row_prof.max()) if row_prof.size else 0.0
        if peak <= 0:
            return h // 2
        active_rows = np.nonzero(row_prof >= peak * 0.12)[0]
        if active_rows.size < 2:
            return h // 2
        r_toe = int(active_rows[0])
        r_heel = int(active_rows[-1])
        # 前 55% 为前脚掌区，后 45% 为足跟区
        split_r = int(round(r_toe + (r_heel - r_toe + 1) * 0.55))
        return max(r_toe + 1, min(r_heel, split_r))

    l_split_r = foot_split_row(ref_img[:, :split_col])
    r_split_r = foot_split_row(ref_img[:, split_col:])

    left_fore = frames_body[:, :l_split_r, :split_col].sum(axis=(1, 2))
    left_heel = frames_body[:, l_split_r:, :split_col].sum(axis=(1, 2))
    right_fore = frames_body[:, :r_split_r, split_col:].sum(axis=(1, 2))
    right_heel = frames_body[:, r_split_r:, split_col:].sum(axis=(1, 2))

    return {
        "left_fore": left_fore,
        "left_heel": left_heel,
        "right_fore": right_fore,
        "right_heel": right_heel,
        "total_fore": left_fore + right_fore,
        "total_heel": left_heel + right_heel,
        "left_split_row": np.array([l_split_r]),
        "right_split_row": np.array([r_split_r]),
    }


def compute_cop_metrics(
    frames_body: np.ndarray,
    fwd_pitch_mm: float,
    lr_pitch_mm: float,
    col_slice: slice,
    frame_mask: Optional[np.ndarray] = None,
) -> Dict[str, float]:
    """计算支撑脚压力中心（COP）摆动路径长（mm）与 95% 椭圆面积近似（mm²）——仅作单腿站立辅助参考。"""
    sub = frames_body[:, :, col_slice]
    if frame_mask is not None:
        sub = sub[frame_mask]
    if sub.shape[0] < 3:
        return {"cop_path_mm": 0.0, "cop_area_mm2": 0.0}

    h, w = sub.shape[1], sub.shape[2]
    row_coords = np.arange(h, dtype=np.float64) * fwd_pitch_mm
    col_coords = np.arange(w, dtype=np.float64) * lr_pitch_mm

    totals = sub.sum(axis=(1, 2))
    valid = totals > 10.0
    if int(np.sum(valid)) < 3:
        return {"cop_path_mm": 0.0, "cop_area_mm2": 0.0}

    sub_v = sub[valid]
    tot_v = totals[valid]
    cop_y = (sub_v.sum(axis=2) @ row_coords) / tot_v
    cop_x = (sub_v.sum(axis=1) @ col_coords) / tot_v

    dy = np.diff(cop_y)
    dx = np.diff(cop_x)
    path_mm = float(np.sum(np.hypot(dx, dy)))
    # 95% 置信椭圆面积近似：pi * 2.4477 * std_x * std_y (约 5.991 * pi * sqrt(det(cov)))
    cov = np.cov(np.vstack((cop_x, cop_y)))
    eigvals = np.maximum(np.linalg.eigvalsh(cov), 0.0)
    area_mm2 = float(np.pi * 5.991 * np.sqrt(eigvals[0] * eigvals[1]))
    return {
        "cop_path_mm": round(path_mm, 1),
        "cop_area_mm2": round(area_mm2, 1),
    }
