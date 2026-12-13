#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
V2.0 报告离线可视化引擎（基于真实清洗后的传感垫采集帧离线生成高清 Base64 PNG）：
  1. 足底压力分布热力图组：
     - D7 统一使用 select_quiet_stand_stable_slice 平稳时间窗，全报告静立左右负重比例 100% 一致
     - D9 色标标注“相对压力（未标定）”（加载压力标定曲线后显示 kPa）
     - E2 删除扁平足/足弓塌陷等诊断性语言，只客观陈述三区占比并按统一 5% 阈值判定对称性
  2. 静立与单腿站立 COP 轨迹图（仅作辅助参考）：
     - D6 单腿站立仅截取抬脚后 0.5s 至落地前 0.2s 的稳定单脚支撑段绘制
  3. E3 & D3 分动作完整波形图组（每个已完成动作各出独立一张完整时间轴高清波形图）：
     - 坐站起立：总负荷曲线（%体重），标出每次起立波峰
     - 提踵：前脚掌与后脚跟负荷分离曲线，标出足跟离地到位点
     - 单腿站立（左/右）：左/右脚负荷曲线，绿色高亮阴影标出计时起止段
     - 原地踏步：完整实测时长左右脚交替负荷曲线（取消原 15 秒截断）
"""

from __future__ import annotations

import base64
import io
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import matplotlib
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.colors import LinearSegmentedColormap
from matplotlib.figure import Figure
from matplotlib.patches import Ellipse
import numpy as np

from assessment_protocol import (
    ACTION_HEEL_RAISE,
    ACTION_QUIET_STAND,
    ACTION_SINGLE_LEG,
    ACTION_SIT_TO_STAND,
    ACTION_STEPPING,
    SCORABLE_STATUSES,
    SIDE_LEFT,
    SIDE_RIGHT,
)
from assessment_engine.analyzers import SLS_LIFT_OFF_THR, SLS_TOUCHDOWN_THR
from assessment_engine.preprocessor import (
    TrialRecording,
    clean_trial_recording,
    compute_forefoot_heel_series,
    compute_left_right_series,
    extract_single_leg_support_series,
    load_trial_csv,
    select_quiet_stand_stable_slice,
)
from mat_profile import DEFAULT_MAT_PROFILE, FACING_AWAY_CHAIR, upsample_and_gaussian_smooth_2d

matplotlib.rcParams["font.sans-serif"] = ["Microsoft YaHei", "SimHei", "SimSun", "DejaVu Sans"]
matplotlib.rcParams["axes.unicode_minus"] = False

ZONE_SYMMETRY_DIFF_THR = 5.0  # E2：前后掌/足跟左右分区对称统一阈值（差值 <=5% 为基本对称）


def _medical_cmap() -> LinearSegmentedColormap:
    stops = [
        (0.000, "#EEF6FF"),
        (0.025, "#CFEAFF"),
        (0.095, "#4FC3F7"),
        (0.210, "#00BCD4"),
        (0.360, "#2ECC71"),
        (0.520, "#D4E157"),
        (0.640, "#FFEB3B"),
        (0.770, "#FF9800"),
        (0.900, "#F44336"),
        (1.000, "#9B0000"),
    ]
    return LinearSegmentedColormap.from_list("report_plantar_cmap", stops, N=256)


def _fig_to_b64(fig: Figure, dpi: int = 150) -> str:
    canvas = FigureCanvasAgg(fig)
    buf = io.BytesIO()
    canvas.print_png(buf)
    return base64.b64encode(buf.getvalue()).decode("ascii")


def _smooth_physical(mat: np.ndarray, row_pitch_mm: float, col_pitch_mm: float, px_mm: float = 5.0) -> np.ndarray:
    arr = np.asarray(mat, dtype=np.float32)
    if arr.size == 0:
        return arr
    peak = float(arr.max())
    if peak <= 2.0:
        return np.zeros_like(arr)
    cleaned = np.where(arr > 2.0, arr, 0.0)
    h, w = cleaned.shape
    zr = max(1.0, (h * max(row_pitch_mm, 10.0) / px_mm) / max(h, 1))
    zc = max(1.0, (w * max(col_pitch_mm, 10.0) / px_mm) / max(w, 1))
    up = upsample_and_gaussian_smooth_2d(cleaned, zr, zc, sigma=2.0)
    sm_peak = float(up.max())
    if sm_peak > 1e-3:
        up *= (peak / sm_peak)
    up[up < 2.5] = 0.0
    return np.clip(up, 0.0, 255.0)


def _load_cleaned_trial(trial: Dict[str, Any], default_rot: int = 0) -> Optional[TrialRecording]:
    fp = trial.get("data_file_path")
    if not fp or not Path(fp).is_file():
        return None
    try:
        facing = trial.get("facing") or FACING_AWAY_CHAIR
        rec = load_trial_csv(fp, facing=facing, mat_rotation_deg=default_rot)
        allow_zero = (trial.get("action_code") == ACTION_SIT_TO_STAND)
        return clean_trial_recording(rec, action_code=str(trial.get("action_code") or ""), allow_zero_gaps=allow_zero)
    except Exception:
        return None


def _compute_single_foot_zones(foot_mat: np.ndarray) -> Tuple[float, float, float, Optional[Tuple[int, int, int, int]]]:
    arr = np.asarray(foot_mat, dtype=np.float64)
    tot = float(arr.sum())
    if tot <= 10.0:
        return 0.0, 0.0, 0.0, None
    peak = float(arr.max())
    nz_r, nz_c = np.nonzero(arr > max(peak * 0.06, 2.5))
    if nz_r.size == 0:
        return 0.0, 0.0, 0.0, None
    r0, r1 = int(nz_r.min()), int(nz_r.max())
    c0, c1 = int(nz_c.min()), int(nz_c.max())
    sub = arr[r0:r1 + 1, c0:c1 + 1]
    h = sub.shape[0]
    row_sums = sub.sum(axis=1)
    if h >= 3:
        b1 = max(1, int(round(h * 0.42)))
        b2 = max(b1 + 1, int(round(h * 0.68)))
        b2 = min(b2, h - 1)
        fore = float(row_sums[:b1].sum())
        mid = float(row_sums[b1:b2].sum())
        heel = float(row_sums[b2:].sum())
    elif h == 2:
        fore = float(row_sums[0])
        mid = 0.0
        heel = float(row_sums[1])
    else:
        fore = float(row_sums[0]) * 0.5
        mid = 0.0
        heel = float(row_sums[0]) * 0.5
    s = max(fore + mid + heel, 1e-6)
    return round(fore / s * 100.0, 1), round(mid / s * 100.0, 1), round(heel / s * 100.0, 1), (r0, r1, c0, c1)


def _render_plantar_pressure_panel(
    rec: TrialRecording,
    quiet_metrics: Optional[Dict[str, Any]] = None,
    is_calibrated: bool = False,
) -> Dict[str, Any]:
    """
    基于与 analyze_quiet_stand 严格一致的平稳时间窗，生成静立足底压力三联热力图与客观文字特征（D7 / D9 / E2）。
    """
    frames = rec.frames_body
    if frames.shape[0] == 0:
        return {"heatmap_b64": None, "zones": None, "features": []}

    s, _tot, stable_left, stable_right, split_col = select_quiet_stand_stable_slice(
        frames, rec.fps, lr_pitch_mm=rec.lr_pitch_mm,
    )
    window_frames = frames[s]
    if window_frames.shape[0] == 0:
        return {"heatmap_b64": None, "zones": None, "features": []}

    mean_body = window_frames.mean(axis=0)
    h, w = mean_body.shape
    left_full = mean_body[:, :split_col]
    right_full = mean_body[:, split_col:]

    # D7：优先复用 quiet_metrics 中已计算的同一窗口左右比例，保证全报告分毫不差
    if quiet_metrics and quiet_metrics.get("left_ratio") is not None:
        l_pct = round(float(quiet_metrics["left_ratio"]), 1)
        r_pct = round(100.0 - l_pct, 1)
    else:
        l_sum = float(np.sum(stable_left[s]))
        r_sum = float(np.sum(stable_right[s]))
        tot_lr = max(l_sum + r_sum, 1e-6)
        l_pct = round(l_sum / tot_lr * 100.0, 1)
        r_pct = round(100.0 - l_pct, 1)

    lf, lm, lh, l_box = _compute_single_foot_zones(left_full)
    rf, rm, rh, r_box = _compute_single_foot_zones(right_full)

    nz_r, nz_c = np.nonzero(mean_body > max(float(mean_body.max()) * 0.05, 2.0))
    pad_r = max(2, int(round(140.0 / max(rec.fwd_pitch_mm, 10.0))))
    pad_c = max(2, int(round(160.0 / max(rec.lr_pitch_mm, 10.0))))
    if nz_r.size > 0:
        wr0, wr1 = max(0, int(nz_r.min()) - pad_r), min(h - 1, int(nz_r.max()) + pad_r)
        wc0, wc1 = max(0, int(nz_c.min()) - pad_c), min(w - 1, int(nz_c.max()) + pad_c)
    else:
        wr0, wr1, wc0, wc1 = 0, h - 1, 0, w - 1

    bilateral_crop = mean_body[wr0:wr1 + 1, wc0:wc1 + 1]
    bilat_sm = _smooth_physical(bilateral_crop, rec.fwd_pitch_mm, rec.lr_pitch_mm, px_mm=4.5)
    bilat_h_mm = bilateral_crop.shape[0] * rec.fwd_pitch_mm
    bilat_w_mm = bilateral_crop.shape[1] * rec.lr_pitch_mm

    rr, cc = np.mgrid[0:bilateral_crop.shape[0], 0:bilateral_crop.shape[1]]
    bc_tot = max(float(bilateral_crop.sum()), 1e-6)
    cop_r_mm = float((rr * bilateral_crop).sum() / bc_tot + 0.5) * rec.fwd_pitch_mm
    cop_c_mm = float((cc * bilateral_crop).sum() / bc_tot + 0.5) * rec.lr_pitch_mm
    split_x_mm = (split_col - wc0) * rec.lr_pitch_mm

    cmap = _medical_cmap()
    vmax = max(60.0, float(mean_body.max()) * 1.05)
    cbar_label = "压强 (kPa)" if is_calibrated else "相对压力（未标定）"

    fig = Figure(figsize=(7.2, 2.75), dpi=150, facecolor="white")
    gs = fig.add_gridspec(1, 3, width_ratios=[1.55, 1.0, 1.08], wspace=0.22)

    ax0 = fig.add_subplot(gs[0, 0])
    ax0.imshow(
        bilat_sm, cmap=cmap, vmin=0.0, vmax=vmax,
        extent=[0.0, bilat_w_mm, bilat_h_mm, 0.0], aspect="equal", interpolation="bilinear",
    )
    if 0.0 < split_x_mm < bilat_w_mm:
        ax0.axvline(split_x_mm, color="#1976d2", linestyle="--", linewidth=1.0, alpha=0.65)
    ax0.scatter([cop_c_mm], [cop_r_mm], s=42, facecolor="#1976d2", edgecolor="#ffffff", linewidth=1.4, zorder=5, label="压力中心 COP")
    ax0.set_title(f"双足静立压力分布（左 {l_pct:.1f}% / 右 {r_pct:.1f}%）", fontsize=8.6, fontweight="bold", pad=5)
    ax0.set_xlabel("左右方向 (mm)", fontsize=7.5)
    ax0.set_ylabel("脚尖 ↑  前后方向 (mm)", fontsize=7.5)
    ax0.tick_params(labelsize=6.8)
    ax0.legend(loc="lower right", fontsize=6.6, framealpha=0.88)

    def _plot_single_foot(ax, side_arr: np.ndarray, box, title: str, f_p: float, m_p: float, h_p: float, add_cbar: bool = False):
        if box is not None:
            r0, r1, c0, c1 = box
            pr = max(1, int(round(55.0 / max(rec.fwd_pitch_mm, 10.0))))
            pc = max(1, int(round(55.0 / max(rec.lr_pitch_mm, 10.0))))
            sr0, sr1 = max(0, r0 - pr), min(side_arr.shape[0] - 1, r1 + pr)
            sc0, sc1 = max(0, c0 - pc), min(side_arr.shape[1] - 1, c1 + pc)
            sub = side_arr[sr0:sr1 + 1, sc0:sc1 + 1]
            foot_y0 = (r0 - sr0) * rec.fwd_pitch_mm
            foot_y1 = (r1 - sr0 + 1) * rec.fwd_pitch_mm
        else:
            sub = side_arr
            foot_y0, foot_y1 = 0.0, sub.shape[0] * rec.fwd_pitch_mm
        sh_mm = sub.shape[0] * rec.fwd_pitch_mm
        sw_mm = sub.shape[1] * rec.lr_pitch_mm
        sm = _smooth_physical(sub, rec.fwd_pitch_mm, rec.lr_pitch_mm, px_mm=3.5)
        im = ax.imshow(
            sm, cmap=cmap, vmin=0.0, vmax=vmax,
            extent=[0.0, sw_mm, sh_mm, 0.0], aspect="equal", interpolation="bilinear",
        )
        flen = max(foot_y1 - foot_y0, 20.0)
        y_b1 = foot_y0 + flen * 0.42
        y_b2 = foot_y0 + flen * 0.68
        ax.axhline(y_b1, color="#546e7a", linestyle=":", linewidth=0.9, alpha=0.75)
        ax.axhline(y_b2, color="#546e7a", linestyle=":", linewidth=0.9, alpha=0.75)
        tx = sw_mm * 0.96
        ax.text(tx, foot_y0 + flen * 0.20, f"前掌 {f_p:.0f}%", ha="right", va="center", fontsize=6.6,
                color="#1a237e", fontweight="bold", bbox=dict(boxstyle="round,pad=0.12", fc="#ffffff", ec="none", alpha=0.75))
        ax.text(tx, foot_y0 + flen * 0.55, f"中足 {m_p:.0f}%", ha="right", va="center", fontsize=6.6,
                color="#37474f", bbox=dict(boxstyle="round,pad=0.12", fc="#ffffff", ec="none", alpha=0.75))
        ax.text(tx, foot_y0 + flen * 0.84, f"后跟 {h_p:.0f}%", ha="right", va="center", fontsize=6.6,
                color="#b71c1c", fontweight="bold", bbox=dict(boxstyle="round,pad=0.12", fc="#ffffff", ec="none", alpha=0.75))
        ax.set_title(title, fontsize=8.6, fontweight="bold", pad=5)
        ax.set_xticks([])
        ax.set_yticks([])
        for sp in ax.spines.values():
            sp.set_edgecolor("#90a4ae")
            sp.set_linewidth(1.0)
        if add_cbar:
            cb = fig.colorbar(im, ax=ax, fraction=0.07, pad=0.04)
            cb.set_label(cbar_label, fontsize=6.8)
            cb.ax.tick_params(labelsize=6.5)

    _plot_single_foot(fig.add_subplot(gs[0, 1]), left_full, l_box, f"左脚三区占比 ({l_pct:.1f}%)", lf, lm, lh, add_cbar=False)
    _plot_single_foot(fig.add_subplot(gs[0, 2]), right_full, r_box, f"右脚三区占比 ({r_pct:.1f}%)", rf, rm, rh, add_cbar=True)

    fig.subplots_adjust(left=0.07, right=0.92, top=0.88, bottom=0.15)
    heatmap_b64 = _fig_to_b64(fig)

    # E2：纯客观陈述各区占比并按统一阈值（差值 <=5% 为基本对称，>5% 指出差值与偏高侧），删除全部诊断性用语
    features: List[Dict[str, str]] = []
    fore_diff = round(abs(lf - rf), 1)
    if fore_diff <= ZONE_SYMMETRY_DIFF_THR:
        fore_desc = f"左前脚掌占比 {lf:.1f}%，右前脚掌占比 {rf:.1f}%（左右差 {fore_diff:.1f}%，处于 ≤{ZONE_SYMMETRY_DIFF_THR:.0f}% 对称参考阈值内，分布基本对称）。"
    else:
        hi = "左前脚掌" if lf > rf else "右前脚掌"
        fore_desc = f"左前脚掌占比 {lf:.1f}%，右前脚掌占比 {rf:.1f}%（左右差 {fore_diff:.1f}%，超出 {ZONE_SYMMETRY_DIFF_THR:.0f}% 对称阈值，{hi}占比偏高）。"
    features.append({"zone": "前脚掌区域", "detail": fore_desc})

    mid_diff = round(abs(lm - rm), 1)
    mid_desc = (
        f"左中足占比 {lm:.1f}%，右中足占比 {rm:.1f}%（左右差 {mid_diff:.1f}%）。"
        "注：受传感单元物理间距限制，此处仅客观呈现中足区压力占比，不作足弓形态诊断。"
    )
    features.append({"zone": "中足区域", "detail": mid_desc})

    heel_diff = round(abs(lh - rh), 1)
    if heel_diff <= ZONE_SYMMETRY_DIFF_THR:
        heel_desc = f"左后脚跟占比 {lh:.1f}%，右后脚跟占比 {rh:.1f}%（左右差 {heel_diff:.1f}%，处于 ≤{ZONE_SYMMETRY_DIFF_THR:.0f}% 对称参考阈值内，分布基本对称）。"
    else:
        hi = "左后脚跟" if lh > rh else "右后脚跟"
        heel_desc = f"左后脚跟占比 {lh:.1f}%，右后脚跟占比 {rh:.1f}%（左右差 {heel_diff:.1f}%，超出 {ZONE_SYMMETRY_DIFF_THR:.0f}% 对称阈值，{hi}占比偏高）。"
    features.append({"zone": "后脚跟区域", "detail": heel_desc})

    lr_dev = round(abs(l_pct - 50.0), 1)
    if lr_dev <= 5.0:
        sym_desc = f"静立双足总负重左 {l_pct:.1f}% / 右 {r_pct:.1f}%（相对 50% 偏差 {lr_dev:.1f}%），处于 45%–55% 对称参考区间内。"
    else:
        heavier = "左侧" if l_pct > r_pct else "右侧"
        sym_desc = f"静立双足总负重左 {l_pct:.1f}% / 右 {r_pct:.1f}%（相对 50% 偏差 {lr_dev:.1f}%），{heavier}静态承重占比偏高。"
    features.append({"zone": "双侧总负重比例", "detail": sym_desc})

    return {
        "heatmap_b64": heatmap_b64,
        "zones": {
            "left_pct": l_pct, "right_pct": r_pct,
            "left_ratio": l_pct, "right_ratio": r_pct,
            "left_forefoot": lf, "left_midfoot": lm, "left_heel": lh,
            "right_forefoot": rf, "right_midfoot": rm, "right_heel": rh,
        },
        "features": features,
    }


def _extract_cop_xy_mm(
    rec: TrialRecording,
    t_start: Optional[float] = None,
    t_end: Optional[float] = None,
    trim_steady: bool = False,
) -> Tuple[np.ndarray, np.ndarray]:
    """提取相对质心的 COP (x_mm 左右, y_mm 前后) 轨迹序列；D6 支持截取稳定单腿段（抬脚后0.5s至落地前0.2s）。"""
    frames = rec.frames_body
    times = rec.times
    totals = frames.sum(axis=(1, 2))
    mask = totals > 60.0
    if t_start is not None and t_end is not None and t_end > t_start:
        dur = t_end - t_start
        if trim_steady and dur > 1.2:
            lo, hi = t_start + 0.5, t_end - 0.2
        elif trim_steady and dur > 0.6:
            lo, hi = t_start + 0.15, t_end - 0.15
        else:
            lo, hi = t_start, t_end
        time_mask = (times >= lo) & (times <= hi)
        if int(np.sum(mask & time_mask)) >= 3:
            mask = mask & time_mask
    if int(np.sum(mask)) < 3:
        return np.array([]), np.array([])
    valid = frames[mask]
    tots = totals[mask]
    _, h, w = valid.shape
    rows = np.arange(h, dtype=np.float64)[None, :, None]
    cols = np.arange(w, dtype=np.float64)[None, None, :]
    r_c = (valid * rows).sum(axis=(1, 2)) / tots
    c_c = (valid * cols).sum(axis=(1, 2)) / tots
    x_mm = (c_c - np.mean(c_c)) * rec.lr_pitch_mm
    y_mm = (np.mean(r_c) - r_c) * rec.fwd_pitch_mm
    return x_mm, y_mm


def _render_cop_trajectory_panel(
    quiet_rec: Optional[TrialRecording],
    sls_l_rec: Optional[TrialRecording],
    sls_r_rec: Optional[TrialRecording],
    am: Dict[str, Any],
) -> Optional[str]:
    """生成静立 + 左/右单腿稳定段 COP 压力中心轨迹图（仅作辅助参考，C8 & D6）。"""
    panels: List[Tuple[str, Optional[TrialRecording], str, Optional[float], Optional[float], bool]] = []
    q = am.get("quiet_stand") or {}
    if quiet_rec is not None:
        sub = f"参考路径 {q.get('cop_path_mm', 0.0):.1f}mm / 面积 {q.get('cop_area_mm2', 0.0):.0f}mm²"
        panels.append(("双足静立 COP（辅助参考）", quiet_rec, sub, None, None, False))

    sls = am.get("single_leg") or {}
    best_l = sls.get("best_left") or {}
    best_r = sls.get("best_right") or {}
    if sls_l_rec is not None and sls.get("left_performed"):
        lp = sls.get("cop_left_path_mm") or 0.0
        la = sls.get("cop_left_area_mm2") or 0.0
        lh = sls.get("best_left_sec") or 0.0
        if lh > 0.0:
            panels.append((
                f"左脚单腿稳态 COP（{lh:.1f}s）", sls_l_rec,
                f"参考路径 {lp:.1f}mm / 面积 {la:.0f}mm²",
                best_l.get("hold_start_sec"), best_l.get("hold_end_sec"), True,
            ))
        else:
            panels.append(("左脚单腿 COP（0.0s）", None, "未能离地，无单腿稳态段", None, None, False))
    if sls_r_rec is not None and sls.get("right_performed"):
        rp = sls.get("cop_right_path_mm") or 0.0
        ra = sls.get("cop_right_area_mm2") or 0.0
        rh = sls.get("best_right_sec") or 0.0
        if rh > 0.0:
            panels.append((
                f"右脚单腿稳态 COP（{rh:.1f}s）", sls_r_rec,
                f"参考路径 {rp:.1f}mm / 面积 {ra:.0f}mm²",
                best_r.get("hold_start_sec"), best_r.get("hold_end_sec"), True,
            ))
        else:
            panels.append(("右脚单腿 COP（0.0s）", None, "未能离地，无单腿稳态段", None, None, False))

    if not panels:
        return None

    ncols = len(panels)
    fig = Figure(figsize=(7.2, 2.35), dpi=150, facecolor="white")
    for idx, (title, rec, sub_txt, ts, te, trim_s) in enumerate(panels, 1):
        ax = fig.add_subplot(1, ncols, idx)
        x_mm, y_mm = _extract_cop_xy_mm(rec, ts, te, trim_steady=trim_s) if rec is not None else (np.array([]), np.array([]))
        if x_mm.size >= 3:
            ax.plot(x_mm, y_mm, color="#1976d2", linewidth=1.1, alpha=0.82)
            ax.scatter([x_mm[0]], [y_mm[0]], s=22, color="#28a745", zorder=4, label="起点")
            ax.scatter([x_mm[-1]], [y_mm[-1]], s=22, color="#dc3545", zorder=4, label="终点")
            sx = max(float(np.std(x_mm)), 1.0)
            sy = max(float(np.std(y_mm)), 1.0)
            ell = Ellipse((0.0, 0.0), width=sx * 4.9, height=sy * 4.9,
                          facecolor="#bbdefb", edgecolor="#1565c0", linestyle="--", linewidth=1.0, alpha=0.25)
            ax.add_patch(ell)
            lim = max(35.0, float(np.max(np.abs(np.concatenate([x_mm, y_mm])))) * 1.25)
            ax.set_xlim(-lim, lim)
            ax.set_ylim(-lim, lim)
        else:
            msg = "无有效单腿稳态 COP 轨迹"
            ax.text(0.0, 0.0, msg, ha="center", va="center", fontsize=7.8, color="#90a4ae")
            ax.set_xlim(-40, 40)
            ax.set_ylim(-40, 40)
        ax.axhline(0, color="#cfd8dc", linewidth=0.7)
        ax.axvline(0, color="#cfd8dc", linewidth=0.7)
        ax.set_aspect("equal", adjustable="box")
        ax.set_title(f"{title}\n{sub_txt}", fontsize=7.8, fontweight="bold", pad=4)
        ax.set_xlabel("左右偏移 (mm)", fontsize=7)
        if idx == 1:
            ax.set_ylabel("前后偏移 (mm)", fontsize=7)
        ax.tick_params(labelsize=6.5)
        ax.grid(True, linestyle=":", alpha=0.45)

    fig.tight_layout()
    return _fig_to_b64(fig)


def _render_single_action_waveform(
    code: str,
    rec: TrialRecording,
    baseline_load: float,
    metrics: Optional[Dict[str, Any]] = None,
    side: str = "BOTH",
    title_override: Optional[str] = None,
    hint_split_col: Optional[int] = None,
    is_calibrated: bool = False,
) -> Dict[str, str]:
    """
    E3 / D3 / N1 / N2 / N3 / N4 / N6 / N8：
      - 为每个已完成动作生成独立、完整时间轴高清波形图并标注关键事件点
      - 未标定前纵轴显式注明“（未标定）”
      - 单腿站立复用 extract_single_leg_support_series 单脚主簇曲线，彻底消除中心站位切片导致的伪 7% 曲线
    """
    m = metrics or {}
    t = rec.times
    total, left, right, split_col = compute_left_right_series(
        rec.frames_body, hint_split_col=hint_split_col, lr_pitch_mm=rec.lr_pitch_mm
    )
    eff_base = baseline_load if baseline_load > 50.0 else max(float(np.percentile(total, 95)), 1.0)
    cal_tag = "" if is_calibrated else "（未标定）"

    fig = Figure(figsize=(7.2, 2.30), dpi=150, facecolor="white")
    ax = fig.add_subplot(111)

    if code == ACTION_SIT_TO_STAND:
        pct = total / eff_base * 100.0
        ax.plot(t, pct, color="#1976d2", linewidth=1.3, label="足底总负荷")
        ax.axhline(100.0, color="#28a745", linestyle="--", linewidth=0.9, label="静立基准 100%")
        ax.fill_between(t, 0, pct, color="#bbdefb", alpha=0.25)
        ws, we = m.get("sts_window_start_sec"), m.get("sts_window_end_sec")
        if ws is not None and we is not None and float(we) > float(ws):
            ax.axvspan(float(ws), float(we), color="#e8f5e9", alpha=0.45, label=f"计分5次段 ({float(m.get('total_time_sec', float(we)-float(ws))):.1f}s)")
        peaks = m.get("rep_peak_times") or []
        for idx_p, pt in enumerate(peaks, 1):
            p_idx = int(np.argmin(np.abs(t - float(pt))))
            ax.scatter([t[p_idx]], [pct[p_idx]], color="#d93025", s=26, zorder=5)
            ax.annotate(f"起立{idx_p}", (t[p_idx], pct[p_idx]), textcoords="offset points",
                        xytext=(0, 6), ha="center", fontsize=6.8, color="#b71c1c", fontweight="bold")
        skip_note = "，已剔除初始站姿" if m.get("started_standing_skipped") else ""
        title = title_override or f"动作 1：坐站起立 · 足底总负荷波形（计分 {m.get('completed_reps', len(peaks))}/{m.get('target_reps', 5)} 次{skip_note}）"
        ax.set_ylim(0, max(135.0, float(pct.max()) * 1.18))

    elif code == ACTION_HEEL_RAISE:
        fh = compute_forefoot_heel_series(rec.frames_body, split_col, rec.fps)
        fore_pct = fh["total_fore"] / eff_base * 100.0
        heel_pct = fh["total_heel"] / eff_base * 100.0
        ax.plot(t, fore_pct, color="#1976d2", linewidth=1.25, label="前脚掌负荷")
        ax.plot(t, heel_pct, color="#f57c00", linewidth=1.15, alpha=0.88, label="后脚跟负荷")
        ach_times = m.get("achieved_peak_times") or []
        if ach_times:
            pts_x, pts_y = [], []
            for pt in ach_times:
                p_idx = int(np.argmin(np.abs(t - float(pt))))
                pts_x.append(t[p_idx])
                pts_y.append(heel_pct[p_idx])
            ax.scatter(pts_x, pts_y, color="#2e7d32", s=24, marker="v", zorder=5, label=f"计分到位点 ({len(ach_times)}次)")
        tot_att = int(m.get("total_attempted_reps", m.get("attempted_reps", len(ach_times))))
        tgt = int(m.get("target_reps", 10))
        extra_note = f"，实做{tot_att}次取前{tgt}次" if tot_att > tgt else ""
        title = title_override or f"动作 2：提踵 · 前掌/足跟负荷分离波形（到位 {m.get('achieved_reps', len(ach_times))}/{tgt} 次{extra_note}）"

    elif code == ACTION_SINGLE_LEG:
        # N2 / N6：复用与 analyze_single_leg 完全一致的单脚簇分离算法，消除居中单腿被中线误切产生的 7% 伪曲线
        ext = extract_single_leg_support_series(rec, side, eff_base, hint_split_col=hint_split_col)
        sup_pct = ext["support_load"] / eff_base * 100.0
        lift_pct = ext["lifted_load"] / eff_base * 100.0
        ax.plot(t, sup_pct, color="#1976d2", linewidth=1.25, label="支撑脚负荷（主足簇）")
        ax.plot(t, lift_pct, color="#ff7043", linewidth=1.2, alpha=0.90, label="抬起脚负荷")
        ax.axhline(SLS_LIFT_OFF_THR * 100.0, color="#2e7d32", linestyle=":", linewidth=0.8, label=f"抬脚阈值 ({SLS_LIFT_OFF_THR*100:.0f}%)")
        ax.axhline(SLS_TOUCHDOWN_THR * 100.0, color="#c62828", linestyle=":", linewidth=0.8, label=f"触地阈值 ({SLS_TOUCHDOWN_THR*100:.0f}%)")
        hs = m.get("hold_start_sec")
        he = m.get("hold_end_sec")
        hold_v = float(m.get("hold_time_sec") or 0.0)
        if hs is not None and he is not None and he > hs:
            hold_lbl = f"有效保持段 (≥{hold_v:.1f}s 未测满)" if m.get("truncated_early") else f"有效保持段 ({hold_v:.1f}s)"
            ax.axvspan(float(hs), float(he), color="#c8e6c9", alpha=0.35, label=hold_lbl)
            ax.axvline(float(hs), color="#2e7d32", linestyle="--", linewidth=0.9)
            ax.axvline(float(he), color="#c62828", linestyle="--", linewidth=0.9)
        side_cn = "左脚支撑" if side == SIDE_LEFT else "右脚支撑"
        hold_txt = f"≥{hold_v:.1f}s·手动终止" if m.get("truncated_early") else f"保持 {hold_v:.1f}s"
        warn_txt = "【复核：实测承重侧相反】" if m.get("wrong_side_detected") else ""
        title = title_override or f"动作 3：单腿站立（{side_cn}）· 支撑/抬脚负荷波形（{hold_txt}{warn_txt}）"

    else:
        # D3 / N4：完整时间轴绘制原地踏步左右脚交替曲线，步数与步频与正文 100% 统一
        l_pct = left / eff_base * 100.0
        r_pct = right / eff_base * 100.0
        ax.plot(t, l_pct, color="#1976d2", linewidth=1.1, label="左脚负荷")
        ax.plot(t, r_pct, color="#ff7043", linewidth=1.1, alpha=0.88, label="右脚负荷")
        eff_d = float(m.get("effective_duration_sec") or m.get("duration_sec") or float(t[-1]))
        l_cnt = int(m.get("left_step_count", 0))
        r_cnt = int(m.get("right_step_count", 0))
        cnt_sub = f"（左{l_cnt}+右{r_cnt}）" if (l_cnt + r_cnt) > 0 else ""
        title = title_override or (
            f"动作 4：原地踏步 · 完整时间轴波形（{m.get('step_count', 0)} 步{cnt_sub} / 有效 {eff_d:.1f}s，步频 {float(m.get('cadence_spm') or 0.0):.1f} 步/分）"
        )

    ax.set_title(title, fontsize=8.6, fontweight="bold", pad=5)
    ax.set_xlabel(f"时间 (s)（全长 {float(t[-1]):.1f}s）", fontsize=7.6)
    ax.set_ylabel(f"相对静立基准{cal_tag} (%)", fontsize=7.4)
    ax.tick_params(labelsize=6.8)
    ax.grid(True, linestyle=":", alpha=0.45)
    ax.legend(loc="upper right", fontsize=6.4, framealpha=0.88, ncol=3)
    fig.tight_layout()
    return {"action_code": code, "title": title, "image_b64": _fig_to_b64(fig)}


def build_session_report_visuals(
    trials: List[Dict[str, Any]],
    action_metrics: Dict[str, Any],
    session: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    离线提取并渲染全部实测可视化资产：
      - plantar_heatmap_b64 / plantar_zones / plantar_features（D7 / D9 / E2）
      - cop_trajectory_b64（C8 / D6）
      - action_waveform_charts：每个已完成动作独立一张完整波形图（D3 / E3）
      - action_waveforms_b64：向后兼容字段（首个波形图 Base64）
      - total_frames（总有效采集帧数）
    """
    default_rot = int((session or {}).get("mat_rotation_deg") or 0)
    scorable = [t for t in trials if t.get("status") in SCORABLE_STATUSES]
    total_frames = sum(int(t.get("frame_count") or 0) for t in scorable)
    if total_frames <= 0:
        total_frames = int((action_metrics.get("quiet_stand") or {}).get("frame_count") or 0) + sum(
            int(tm.get("frame_count") or 0)
            for k in ("sit_to_stand", "heel_raise", "single_leg", "stepping")
            for tm in ((action_metrics.get(k) or {}).get("trials") or [])
        )

    by_id = {t.get("id"): t for t in scorable if t.get("id") is not None}

    def _pick_for_metric(code: str, best_metric: Optional[Dict[str, Any]] = None, side: Optional[str] = None) -> Optional[TrialRecording]:
        if best_metric and best_metric.get("trial_id") in by_id:
            rec = _load_cleaned_trial(by_id[best_metric["trial_id"]], default_rot=default_rot)
            if rec is not None and rec.frame_count >= 2:
                return rec
        for t in scorable:
            if t.get("action_code") == code and (side is None or t.get("side") == side):
                rec = _load_cleaned_trial(t, default_rot=default_rot)
                if rec is not None and rec.frame_count >= 2:
                    return rec
        return None

    quiet_m = action_metrics.get("quiet_stand") or {}
    sts_m = action_metrics.get("sit_to_stand") or {}
    hr_m = action_metrics.get("heel_raise") or {}
    sls_m = action_metrics.get("single_leg") or {}
    step_m = action_metrics.get("stepping") or {}

    quiet_rec = _pick_for_metric(ACTION_QUIET_STAND)
    sts_rec = _pick_for_metric(ACTION_SIT_TO_STAND, sts_m.get("best")) if sts_m.get("performed") else None
    hr_rec = _pick_for_metric(ACTION_HEEL_RAISE, hr_m.get("best")) if hr_m.get("performed") else None
    sls_l_rec = _pick_for_metric(ACTION_SINGLE_LEG, sls_m.get("best_left"), SIDE_LEFT) if sls_m.get("left_performed") else None
    sls_r_rec = _pick_for_metric(ACTION_SINGLE_LEG, sls_m.get("best_right"), SIDE_RIGHT) if sls_m.get("right_performed") else None
    step_rec = _pick_for_metric(ACTION_STEPPING, step_m.get("best")) if step_m.get("performed") else None

    is_calibrated = DEFAULT_MAT_PROFILE.calibration_fn is not None
    plantar_src = quiet_rec or hr_rec or sts_rec
    if plantar_src is not None:
        plantar = _render_plantar_pressure_panel(
            plantar_src,
            quiet_metrics=quiet_m if plantar_src is quiet_rec else None,
            is_calibrated=is_calibrated,
        )
    else:
        plantar = {"heatmap_b64": None, "zones": None, "features": []}

    cop_b64 = _render_cop_trajectory_panel(quiet_rec, sls_l_rec, sls_r_rec, action_metrics)
    base_load = float(quiet_m.get("baseline_total_load") or (session or {}).get("baseline_total_load") or 0.0)
    quiet_split = quiet_m.get("split_col")
    quiet_facing = quiet_rec.metadata.get("facing") if quiet_rec is not None else None

    def _same_hint(rec_obj: Optional[TrialRecording]) -> Optional[int]:
        if rec_obj is None or quiet_split is None:
            return None
        if quiet_facing is None or rec_obj.metadata.get("facing") == quiet_facing:
            return int(quiet_split)
        return None

    # E3：每个已完成/尝试未完成的动作独立出一张完整波形图
    waveform_charts: List[Dict[str, str]] = []
    if sts_rec is not None and sts_rec.frame_count >= 5:
        waveform_charts.append(_render_single_action_waveform(
            ACTION_SIT_TO_STAND, sts_rec, base_load, sts_m.get("best") or sts_m,
            hint_split_col=_same_hint(sts_rec), is_calibrated=is_calibrated,
        ))
    if hr_rec is not None and hr_rec.frame_count >= 5:
        waveform_charts.append(_render_single_action_waveform(
            ACTION_HEEL_RAISE, hr_rec, base_load, hr_m.get("best") or hr_m,
            hint_split_col=_same_hint(hr_rec), is_calibrated=is_calibrated,
        ))
    if sls_l_rec is not None and sls_l_rec.frame_count >= 5:
        waveform_charts.append(_render_single_action_waveform(
            ACTION_SINGLE_LEG, sls_l_rec, base_load, sls_m.get("best_left"), side=SIDE_LEFT,
            hint_split_col=_same_hint(sls_l_rec), is_calibrated=is_calibrated,
        ))
    if sls_r_rec is not None and sls_r_rec.frame_count >= 5:
        waveform_charts.append(_render_single_action_waveform(
            ACTION_SINGLE_LEG, sls_r_rec, base_load, sls_m.get("best_right"), side=SIDE_RIGHT,
            hint_split_col=_same_hint(sls_r_rec), is_calibrated=is_calibrated,
        ))
    if step_rec is not None and step_rec.frame_count >= 5:
        waveform_charts.append(_render_single_action_waveform(
            ACTION_STEPPING, step_rec, base_load, step_m.get("best") or step_m,
            hint_split_col=_same_hint(step_rec), is_calibrated=is_calibrated,
        ))

    return {
        "plantar_heatmap_b64": plantar["heatmap_b64"],
        "plantar_zones": plantar["zones"],
        "plantar_features": plantar["features"],
        "cop_trajectory_b64": cop_b64,
        "action_waveform_charts": waveform_charts,
        "action_waveforms_b64": waveform_charts[0]["image_b64"] if waveform_charts else None,
        "total_frames": total_frames,
    }
