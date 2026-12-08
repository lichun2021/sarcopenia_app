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

try:
    from scipy.signal import butter, filtfilt
    _HAS_SCIPY = True
except Exception:
    _HAS_SCIPY = False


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
    """对 1D 负荷曲线做零相移低通平滑，滤除毛刺并保留整脚离地/落地的跳变沿。"""
    arr = np.asarray(values, dtype=np.float64)
    n = arr.size
    if n < 5:
        return arr.copy()
    if _HAS_SCIPY and fps > cutoff_hz * 2.2 and n >= 15:
        try:
            b, a = butter(3, cutoff_hz / (0.5 * fps), btype="low")
            return filtfilt(b, a, arr)
        except Exception:
            pass
    # 降级：对称滑动平均
    win = max(3, int(round(fps / max(cutoff_hz * 2.0, 1.0))))
    if win % 2 == 0:
        win += 1
    win = min(win, n if n % 2 == 1 else n - 1)
    if win < 3:
        return arr.copy()
    pad = win // 2
    padded = np.pad(arr, (pad, pad), mode="edge")
    kernel = np.ones(win, dtype=np.float64) / win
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


def load_trial_csv(
    csv_path: str | Path,
    facing: Optional[str] = None,
    mat_rotation_deg: Optional[int] = None,
    profile: Optional[MatHardwareProfile] = None,
    noise_floor: float = 2.0,
) -> TrialRecording:
    """
    读取单个试次的 CSV 文件（兼容伴随 .meta.json 元数据）。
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

    times: List[float] = []
    frames: List[np.ndarray] = []
    with path.open("r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        for row in reader:
            raw_t = row.get("time")
            raw_d = row.get("data")
            if raw_t is None or not raw_d:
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
            times.append(t_val)
            frames.append(arr.reshape(rows, cols))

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
