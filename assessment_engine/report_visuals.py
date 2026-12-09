#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
V2.0 专业医疗报告可视化引擎（基于真实清洗后的传感垫采集帧离线生成高清 Base64 PNG）：
  1. 足底压力分布热力图组（全垫双足分布 + 左脚/右脚高密放大三区压力图 + 前掌/中足/后跟实测特征）
  2. 静立与单腿站立 COP（压力中心）晃动轨迹图（带 95% 稳定椭圆包络、路径长 mm 与面积 mm²）
  3. 动作生物力学过程波形图（坐站起立负荷周期 + 提踵前掌/后跟分离 + 原地踏步左右交替节律）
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
from scipy import ndimage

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
    compute_forefoot_heel_series,
    compute_left_right_series,
    find_left_right_split_col,
    load_trial_csv,
)
from mat_profile import FACING_AWAY_CHAIR

matplotlib.rcParams["font.sans-serif"] = ["Microsoft YaHei", "SimHei", "SimSun", "DejaVu Sans"]
matplotlib.rcParams["axes.unicode_minus"] = False


def _medical_cmap() -> LinearSegmentedColormap:
    """医用足底压力方案 A 色阶（冰蓝底 -> 青绿 -> 明黄 -> 橙红 -> 深红）。"""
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
    """严格保正零振铃物理等比例高清平滑，仅用于报告视觉呈现。"""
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
    up = ndimage.zoom(cleaned, (zr, zc), order=1, mode="nearest")
    up = ndimage.gaussian_filter(up, sigma=2.0, mode="nearest")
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
    """
    从单脚子矩阵（行 0=脚尖、行末=脚跟）提取前脚掌 / 中足 / 后脚跟压力占比及裁剪框 (r0, r1, c0, c1)。
    """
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
    # 按脚长解剖比例划分：前掌 0~42%、中足/足弓 42~68%、后脚跟 68~100%
    if h >= 3:
        b1 = max(1, int(round(h * 0.42)))
        b2 = max(b1 + 1, int(round(h * 0.68)))
        b2 = min(b2, h - 1) if h >= 3 else h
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


def _render_plantar_pressure_panel(rec: TrialRecording, baseline_meta: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """
    基于清洗后的真实静立/双足站立压力矩阵，生成：
      - 3 联高清足底压力热力图（全垫双足分布 + 左脚放大三区 + 右脚放大三区）
      - 左右前掌 / 中足 / 后跟实测占比与临床文字特征
    """
    frames = rec.frames_body
    totals = frames.sum(axis=(1, 2))
    valid = frames[totals > 50.0]
    if valid.shape[0] == 0:
        return {"heatmap_b64": None, "zones": None, "features": []}

    # 取最稳定核心段求平均足底印迹（剔除边缘瞬态）
    n = valid.shape[0]
    s0 = int(round(n * 0.15)) if n >= 8 else 0
    s1 = max(s0 + 1, n - s0) if n >= 8 else n
    mean_body = valid[s0:s1].mean(axis=0)
    h, w = mean_body.shape
    split_col = find_left_right_split_col(valid[s0:s1], lr_pitch_mm=rec.lr_pitch_mm)

    left_full = mean_body[:, :split_col]
    right_full = mean_body[:, split_col:]
    l_sum = float(left_full.sum())
    r_sum = float(right_full.sum())
    tot_lr = max(l_sum + r_sum, 1e-6)
    l_pct = round(l_sum / tot_lr * 100.0, 1)
    r_pct = round(100.0 - l_pct, 1)

    lf, lm, lh, l_box = _compute_single_foot_zones(left_full)
    rf, rm, rh, r_box = _compute_single_foot_zones(right_full)

    # 裁剪全垫双足有效站立视窗（聚焦主体双足周围 ±180mm，兼顾真实比例与大尺寸清晰度）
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

    # 计算总 COP 在裁剪图中的毫米坐标
    rr, cc = np.mgrid[0:bilateral_crop.shape[0], 0:bilateral_crop.shape[1]]
    bc_tot = max(float(bilateral_crop.sum()), 1e-6)
    cop_r_mm = float((rr * bilateral_crop).sum() / bc_tot + 0.5) * rec.fwd_pitch_mm
    cop_c_mm = float((cc * bilateral_crop).sum() / bc_tot + 0.5) * rec.lr_pitch_mm
    split_x_mm = (split_col - wc0) * rec.lr_pitch_mm

    cmap = _medical_cmap()
    vmax = max(60.0, float(mean_body.max()) * 1.05)

    fig = Figure(figsize=(7.2, 2.75), dpi=150, facecolor="white")
    gs = fig.add_gridspec(1, 3, width_ratios=[1.55, 1.0, 1.08], wspace=0.22)

    # Panel 1: 双足整体压力分布 + COP
    ax0 = fig.add_subplot(gs[0, 0])
    ax0.imshow(
        bilat_sm, cmap=cmap, vmin=0.0, vmax=vmax,
        extent=[0.0, bilat_w_mm, bilat_h_mm, 0.0], aspect="equal", interpolation="bilinear",
    )
    if 0.0 < split_x_mm < bilat_w_mm:
        ax0.axvline(split_x_mm, color="#1976d2", linestyle="--", linewidth=1.0, alpha=0.65)
    ax0.scatter([cop_c_mm], [cop_r_mm], s=42, facecolor="#1976d2", edgecolor="#ffffff", linewidth=1.4, zorder=5, label="压力中心 COP")
    ax0.set_title(f"双足整体压力分布（左 {l_pct:.1f}% / 右 {r_pct:.1f}%）", fontsize=8.8, fontweight="bold", pad=5)
    ax0.set_xlabel("左右方向 (mm)", fontsize=7.5)
    ax0.set_ylabel("脚尖 ↑  前后方向 (mm)", fontsize=7.5)
    ax0.tick_params(labelsize=6.8)
    ax0.legend(loc="lower right", fontsize=6.6, framealpha=0.88)

    # Helper: 单脚放大三区热力图
    def _plot_single_foot(ax, side_arr: np.ndarray, box, title: str, f_p: float, m_p: float, h_p: float, add_cbar: bool = False):
        if box is not None:
            r0, r1, c0, c1 = box
            pr = max(1, int(round(55.0 / max(rec.fwd_pitch_mm, 10.0))))
            pc = max(1, int(round(55.0 / max(rec.lr_pitch_mm, 10.0))))
            sr0, sr1 = max(0, r0 - pr), min(side_arr.shape[0] - 1, r1 + pr)
            sc0, sc1 = max(0, c0 - pc), min(side_arr.shape[1] - 1, c1 + pc)
            sub = side_arr[sr0:sr1 + 1, sc0:sc1 + 1]
            # 足部实体在子图中的起止毫米坐标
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
        # 标出前掌 / 中足 / 后跟三区分界虚线与实测占比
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
        ax.set_title(title, fontsize=8.8, fontweight="bold", pad=5)
        ax.set_xticks([])
        ax.set_yticks([])
        for sp in ax.spines.values():
            sp.set_edgecolor("#90a4ae")
            sp.set_linewidth(1.0)
        if add_cbar:
            cb = fig.colorbar(im, ax=ax, fraction=0.07, pad=0.04)
            cb.set_label("ADC 强度", fontsize=7)
            cb.ax.tick_params(labelsize=6.5)

    _plot_single_foot(fig.add_subplot(gs[0, 1]), left_full, l_box, f"左脚三区压力 ({l_pct:.1f}%)", lf, lm, lh, add_cbar=False)
    _plot_single_foot(fig.add_subplot(gs[0, 2]), right_full, r_box, f"右脚三区压力 ({r_pct:.1f}%)", rf, rm, rh, add_cbar=True)

    fig.subplots_adjust(left=0.07, right=0.93, top=0.88, bottom=0.15)
    heatmap_b64 = _fig_to_b64(fig)

    # 基于真实实测值生成临床足底三区特征解读（完全替代原 V1 静态硬编码文案）
    features: List[Dict[str, str]] = []
    fore_diff = abs(lf - rf)
    if fore_diff <= 10.0:
        fore_desc = f"左前脚掌占比 {lf:.1f}%，右前脚掌占比 {rf:.1f}%，双侧前掌受力分布基本均衡。"
    elif lf > rf:
        fore_desc = f"左前脚掌占比 {lf:.1f}% 高于右侧 {rf:.1f}%（差 {fore_diff:.1f}%），提示左侧前掌代偿性承重偏多。"
    else:
        fore_desc = f"右前脚掌占比 {rf:.1f}% 高于左侧 {lf:.1f}%（差 {fore_diff:.1f}%），提示右侧前掌代偿性承重偏多。"
    features.append({"zone": "前脚掌区域", "detail": fore_desc})

    mid_mean = 0.5 * (lm + rm)
    if mid_mean <= 22.0:
        mid_desc = f"左中足占比 {lm:.1f}%、右中足占比 {rm:.1f}%（均值 {mid_mean:.1f}%），足弓受力轻、形态完整，无明显扁平足/足弓塌陷征象。"
    else:
        mid_desc = f"左中足占比 {lm:.1f}%、右中足占比 {rm:.1f}%（均值 {mid_mean:.1f}%），中足接触负荷偏高，建议结合临床观察足弓支撑与内旋情况。"
    features.append({"zone": "中足 / 足弓区域", "detail": mid_desc})

    heel_diff = abs(lh - rh)
    if heel_diff <= 10.0:
        heel_desc = f"左后脚跟占比 {lh:.1f}%，右后脚跟占比 {rh:.1f}%，双侧足跟承重基本对称。"
    elif lh > rh:
        heel_desc = f"左后脚跟占比 {lh:.1f}% 高于右侧 {rh:.1f}%，提示静态承重略向左侧后跟偏移。"
    else:
        heel_desc = f"右后脚跟占比 {rh:.1f}% 高于左侧 {lh:.1f}%，提示静态承重略向右侧后跟偏移。"
    features.append({"zone": "后脚跟区域", "detail": heel_desc})

    lr_dev = abs(l_pct - 50.0)
    if lr_dev <= 5.0:
        sym_desc = f"静立双足总负重左 {l_pct:.1f}% / 右 {r_pct:.1f}%（偏差 {lr_dev:.1f}%），处于正常对称区间（45%~55%）。"
    else:
        heavier = "左侧" if l_pct > r_pct else "右侧"
        lighter = "右侧" if l_pct > r_pct else "左侧"
        sym_desc = f"静立双足总负重左 {l_pct:.1f}% / 右 {r_pct:.1f}%，{heavier}承重偏高，提示{lighter}下肢可能存在保护性减重。"
    features.append({"zone": "双侧总负重均衡性", "detail": sym_desc})

    return {
        "heatmap_b64": heatmap_b64,
        "zones": {
            "left_pct": l_pct, "right_pct": r_pct,
            "left_forefoot": lf, "left_midfoot": lm, "left_heel": lh,
            "right_forefoot": rf, "right_midfoot": rm, "right_heel": rh,
        },
        "features": features,
    }


def _extract_cop_xy_mm(rec: TrialRecording) -> Tuple[np.ndarray, np.ndarray]:
    """提取相对质心的 COP (x_mm 左右, y_mm 前后) 轨迹序列。"""
    frames = rec.frames_body
    totals = frames.sum(axis=(1, 2))
    mask = totals > 60.0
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
    y_mm = (np.mean(r_c) - r_c) * rec.fwd_pitch_mm  # 向上为脚尖前向(+)
    return x_mm, y_mm


def _render_cop_trajectory_panel(
    quiet_rec: Optional[TrialRecording],
    sls_l_rec: Optional[TrialRecording],
    sls_r_rec: Optional[TrialRecording],
    am: Dict[str, Any],
) -> Optional[str]:
    """生成静立 + 左/右单腿 COP 压力中心晃动轨迹图（带 95% 椭圆包络）。"""
    panels: List[Tuple[str, Optional[TrialRecording], str]] = []
    q = am.get("quiet_stand") or {}
    if quiet_rec is not None:
        sub = f"路径 {q.get('cop_path_mm', 0.0):.1f}mm / 面积 {q.get('cop_area_mm2', 0.0):.0f}mm²"
        panels.append(("双足静立 COP 轨迹", quiet_rec, sub))

    sls = am.get("single_leg") or {}
    if sls_l_rec is not None:
        lp = sls.get("cop_left_path_mm") or 0.0
        la = sls.get("cop_left_area_mm2") or 0.0
        lh = sls.get("best_left_sec") or 0.0
        if lh > 0.0:
            panels.append((f"左脚单腿 COP（{lh:.1f}s）", sls_l_rec, f"路径 {lp:.1f}mm / 面积 {la:.0f}mm²"))
        else:
            panels.append(("左脚单腿 COP（0.0s）", None, "未检测到有效离地"))
    if sls_r_rec is not None:
        rp = sls.get("cop_right_path_mm") or 0.0
        ra = sls.get("cop_right_area_mm2") or 0.0
        rh = sls.get("best_right_sec") or 0.0
        if rh > 0.0:
            panels.append((f"右脚单腿 COP（{rh:.1f}s）", sls_r_rec, f"路径 {rp:.1f}mm / 面积 {ra:.0f}mm²"))
        else:
            panels.append(("右脚单腿 COP（0.0s）", None, "未检测到有效离地"))

    if not panels:
        return None

    ncols = len(panels)
    fig = Figure(figsize=(7.2, 2.35), dpi=150, facecolor="white")
    for idx, (title, rec, sub_txt) in enumerate(panels, 1):
        ax = fig.add_subplot(1, ncols, idx)
        x_mm, y_mm = _extract_cop_xy_mm(rec) if rec is not None else (np.array([]), np.array([]))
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
            msg = "未检测到明显单腿离地\n（无单腿 COP 轨迹）" if rec is None else "有效轨迹点不足"
            ax.text(0.0, 0.0, msg, ha="center", va="center", fontsize=7.8, color="#90a4ae")
            ax.set_xlim(-40, 40)
            ax.set_ylim(-40, 40)
        ax.axhline(0, color="#cfd8dc", linewidth=0.7)
        ax.axvline(0, color="#cfd8dc", linewidth=0.7)
        ax.set_aspect("equal", adjustable="box")
        ax.set_title(f"{title}\n{sub_txt}", fontsize=8.0, fontweight="bold", pad=4)
        ax.set_xlabel("左右偏移 (mm)", fontsize=7)
        if idx == 1:
            ax.set_ylabel("前后偏移 (mm)", fontsize=7)
        ax.tick_params(labelsize=6.5)
        ax.grid(True, linestyle=":", alpha=0.45)

    fig.tight_layout()
    return _fig_to_b64(fig)


def _render_action_waveforms_panel(
    sts_rec: Optional[TrialRecording],
    hr_rec: Optional[TrialRecording],
    step_rec: Optional[TrialRecording],
    baseline_load: float,
) -> Optional[str]:
    """生成坐站起立 / 提踵 / 原地踏步三大动态动作的真实足底负荷过程波形图。"""
    items: List[Tuple[str, TrialRecording]] = []
    if sts_rec is not None and sts_rec.frame_count >= 5:
        items.append((ACTION_SIT_TO_STAND, sts_rec))
    if hr_rec is not None and hr_rec.frame_count >= 5:
        items.append((ACTION_HEEL_RAISE, hr_rec))
    if step_rec is not None and step_rec.frame_count >= 5:
        items.append((ACTION_STEPPING, step_rec))
    if not items:
        return None

    fig = Figure(figsize=(7.2, 2.35), dpi=150, facecolor="white")
    ncols = len(items)
    for idx, (code, rec) in enumerate(items, 1):
        ax = fig.add_subplot(1, ncols, idx)
        t = rec.times
        total, left, right, split_col = compute_left_right_series(rec.frames_body, lr_pitch_mm=rec.lr_pitch_mm)
        eff_base = baseline_load if baseline_load > 50.0 else max(float(np.percentile(total, 95)), 1.0)

        if code == ACTION_SIT_TO_STAND:
            pct = total / eff_base * 100.0
            ax.plot(t, pct, color="#1976d2", linewidth=1.25, label="足底总负荷")
            ax.axhline(100.0, color="#28a745", linestyle="--", linewidth=0.9, label="体重基准 100%")
            ax.fill_between(t, 0, pct, color="#bbdefb", alpha=0.28)
            ax.set_title("坐站起立 · 负荷周期波形", fontsize=8.3, fontweight="bold", pad=4)
            ax.set_ylabel("体重占比 (%)", fontsize=7.2)
            ax.set_ylim(0, max(135.0, float(pct.max()) * 1.12))
        elif code == ACTION_HEEL_RAISE:
            fh = compute_forefoot_heel_series(rec.frames_body, split_col, rec.fps)
            fore, heel = fh["total_fore"], fh["total_heel"]
            ax.plot(t, fore / eff_base * 100.0, color="#1976d2", linewidth=1.2, label="前脚掌")
            ax.plot(t, heel / eff_base * 100.0, color="#f57c00", linewidth=1.1, alpha=0.85, label="后脚跟")
            ax.set_title("提踵 · 前掌/后跟分离波形", fontsize=8.3, fontweight="bold", pad=4)
            ax.set_ylabel("体重占比 (%)", fontsize=7.2)
        else:
            # 原地踏步最多截取前 15 秒以保证左右交替波峰清晰可辨
            mask = t <= min(float(t[-1]), 15.0)
            ax.plot(t[mask], left[mask] / eff_base * 100.0, color="#1976d2", linewidth=1.15, label="左脚")
            ax.plot(t[mask], right[mask] / eff_base * 100.0, color="#ff7043", linewidth=1.15, alpha=0.88, label="右脚")
            ax.set_title("原地踏步 · 左右交替节律", fontsize=8.3, fontweight="bold", pad=4)
            ax.set_ylabel("体重占比 (%)", fontsize=7.2)

        ax.set_xlabel("时间 (s)", fontsize=7.2)
        ax.tick_params(labelsize=6.5)
        ax.grid(True, linestyle=":", alpha=0.45)
        ax.legend(loc="upper right", fontsize=6.4, framealpha=0.85)

    fig.tight_layout()
    return _fig_to_b64(fig)


def build_session_report_visuals(
    trials: List[Dict[str, Any]],
    action_metrics: Dict[str, Any],
    session: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    从本次评估已完成的试次 CSV 中离线提取并渲染全部实测可视化资产：
      - plantar_heatmap_b64 / plantar_zones / plantar_features
      - cop_trajectory_b64
      - action_waveforms_b64
      - total_frames（总有效采集帧数）
    """
    default_rot = int((session or {}).get("mat_rotation_deg") or 0)
    completed = [t for t in trials if t.get("status") == "completed"]
    total_frames = sum(int(t.get("frame_count") or 0) for t in completed)

    def _pick(code: str, side: Optional[str] = None) -> Optional[TrialRecording]:
        for t in completed:
            if t.get("action_code") == code and (side is None or t.get("side") == side):
                rec = _load_cleaned_trial(t, default_rot=default_rot)
                if rec is not None and rec.frame_count >= 2:
                    return rec
        return None

    quiet_rec = _pick(ACTION_QUIET_STAND)
    sts_rec = _pick(ACTION_SIT_TO_STAND)
    hr_rec = _pick(ACTION_HEEL_RAISE)
    sls_l_rec = _pick(ACTION_SINGLE_LEG, SIDE_LEFT)
    sls_r_rec = _pick(ACTION_SINGLE_LEG, SIDE_RIGHT)
    step_rec = _pick(ACTION_STEPPING)

    # 足底压力热力图优先采用静立称重，缺失时回退提踵或坐站
    plantar_src = quiet_rec or hr_rec or sts_rec
    if plantar_src is not None:
        plantar = _render_plantar_pressure_panel(plantar_src, (session or {}).get("baseline_meta"))
    else:
        plantar = {"heatmap_b64": None, "zones": None, "features": []}

    cop_b64 = _render_cop_trajectory_panel(quiet_rec, sls_l_rec, sls_r_rec, action_metrics)
    quiet_m = action_metrics.get("quiet_stand") or {}
    base_load = float(quiet_m.get("baseline_total_load") or (session or {}).get("baseline_total_load") or 0.0)
    waveforms_b64 = _render_action_waveforms_panel(sts_rec, hr_rec, step_rec, baseline_load=base_load)

    return {
        "plantar_heatmap_b64": plantar["heatmap_b64"],
        "plantar_zones": plantar["zones"],
        "plantar_features": plantar["features"],
        "cop_trajectory_b64": cop_b64,
        "action_waveforms_b64": waveforms_b64,
        "total_frames": total_frames,
    }
