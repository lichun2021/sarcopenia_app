#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
线程安全的历史评估双参考线趋势图与七维度对比图生成器（输出 Base64 PNG，供离线 HTML / PDF 内嵌）。

每张历史趋势图均叠加两条标准参考线：
  - 绿色虚线：普通人参考标准线（目标方向）
  - 橙色虚线：患者选定个人对比基准线（默认上一次 / 手动选择首次 T0 或指定次）
"""

from __future__ import annotations

import base64
import io
from typing import Any, Dict, List, Optional, Tuple

from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.figure import Figure
import matplotlib
import numpy as np

from assessment_protocol import NORMAL_REFERENCES

# 配置中文字体（Windows 优先使用 SimHei / Microsoft YaHei）
matplotlib.rcParams["font.sans-serif"] = ["Microsoft YaHei", "SimHei", "SimSun", "DejaVu Sans"]
matplotlib.rcParams["axes.unicode_minus"] = False


def _fig_to_base64_png(fig: Figure, dpi: int = 150) -> str:
    canvas = FigureCanvasAgg(fig)
    buf = io.BytesIO()
    canvas.print_png(buf)
    return base64.b64encode(buf.getvalue()).decode("ascii")


def render_dimension_comparison_chart(
    dimensions: Dict[str, Dict[str, Any]],
    compared_session: Optional[Dict[str, Any]] = None,
    compared_label: str = "",
) -> str:
    """绘制 7 维度得分率横向条形图（若为复评，则与所选个人基准并排对比，附 80% 达标参考线）。"""
    keys = list(dimensions.keys())
    labels = [f"{dimensions[k]['label']}\n(满分{dimensions[k]['max_score']:.0f})" for k in keys]
    cur_pcts = [dimensions[k]["ratio"] * 100.0 for k in keys]
    cur_colors = [dimensions[k]["fill"] for k in keys]

    has_base = compared_session is not None and bool(compared_session.get("dimension_scores"))
    base_dims = (compared_session.get("dimension_scores") or {}) if has_base else {}
    base_pcts = [float(base_dims.get(k, {}).get("ratio", 0.0)) * 100.0 for k in keys]

    fig = Figure(figsize=(7.2, 3.55), dpi=150, facecolor="white")
    ax = fig.add_subplot(111)

    y = np.arange(len(keys))
    if has_base:
        h = 0.36
        ax.barh(y + h / 2, base_pcts, height=h, color="#90a4ae", alpha=0.75, label=f"对比基准：{compared_label}")
        bars = ax.barh(y - h / 2, cur_pcts, height=h, color=cur_colors, alpha=0.92, label="本次评估")
        for bar, pct, k in zip(bars, cur_pcts, keys):
            txt = "0分(缺失)" if dimensions[k]["missing"] else f"{dimensions[k]['score']:.1f}分 ({pct:.0f}%)"
            ax.text(min(103, pct + 1.5), bar.get_y() + bar.get_height() / 2, txt, va="center", fontsize=8, color="#222")
    else:
        bars = ax.barh(y, cur_pcts, height=0.55, color=cur_colors, alpha=0.92, label="本次评估")
        for bar, pct, k in zip(bars, cur_pcts, keys):
            txt = "0分(缺失)" if dimensions[k]["missing"] else f"{dimensions[k]['score']:.1f}分 ({pct:.0f}%)"
            ax.text(min(103, pct + 1.5), bar.get_y() + bar.get_height() / 2, txt, va="center", fontsize=8.5, color="#222")

    ax.axvline(80.0, color="#28a745", linestyle="--", linewidth=1.3, label="普通人良好标准 (80%)")
    ax.set_yticks(y)
    ax.set_yticklabels(labels, fontsize=8.5)
    ax.invert_yaxis()
    ax.set_xlim(0, 128)
    ax.set_xlabel("维度达标率 (%)", fontsize=9)
    ax.set_title("七维度功能得分对比", fontsize=11, fontweight="bold", pad=24)
    ax.grid(axis="x", linestyle=":", alpha=0.5)
    ax.legend(loc="lower center", bbox_to_anchor=(0.5, 1.01), ncol=3, fontsize=7.8, frameon=True)
    fig.tight_layout()
    return _fig_to_base64_png(fig)


def render_history_trend_charts(
    history_sessions: List[Dict[str, Any]],
    current_session: Dict[str, Any],
    current_eval: Dict[str, Any],
    compared_session: Optional[Dict[str, Any]] = None,
    compared_label: str = "",
) -> List[Dict[str, str]]:
    """
    绘制历次评估双参考线趋势图（绿色虚线=普通人标准，橙色虚线=当前对比基准）。
    返回 [{'title': ..., 'image_b64': ...}, ...] 列表，无缝适配原有 .history-section 版式。
    """
    # 合并并按时间升序排列（防止重复包含当前会话）
    by_id: Dict[int, Dict[str, Any]] = {}
    for s in history_sessions:
        by_id[int(s["id"])] = dict(s)
    cur_entry = dict(current_session)
    cur_entry["total_score"] = current_eval["total_score"]
    cur_entry["action_metrics"] = current_eval["action_metrics"]
    by_id[int(current_session["id"])] = cur_entry

    ordered = sorted(by_id.values(), key=lambda item: (str(item.get("created_time", "")), int(item["id"])))
    if len(ordered) < 2:
        return []

    x_labels = [
        f"第{s.get('visit_number', idx + 1)}次\n{str(s.get('created_time', ''))[5:10]}"
        for idx, s in enumerate(ordered)
    ]

    def extract_val(s: Dict[str, Any], key: str) -> Optional[float]:
        if key == "total_score":
            return s.get("total_score")
        am = s.get("action_metrics") or {}
        if key == "sts_total_time":
            sts = am.get("sit_to_stand") or {}
            return sts.get("total_time_sec") if sts.get("performed") else None
        if key == "hr_completion_rate":
            hr = am.get("heel_raise") or {}
            return hr.get("completion_rate_pct") if hr.get("performed") else None
        if key == "sls_best_mean":
            sls = am.get("single_leg") or {}
            return sls.get("best_mean_sec") if sls.get("performed") else None
        if key == "step_double_support_pct":
            st = am.get("stepping") or {}
            return st.get("double_support_pct") if st.get("performed") else None
        if key == "avg_support_ratio":
            return am.get("avg_support_ratio_pct")
        return None

    chart_specs: List[Tuple[str, str]] = [
        ("total_score", "综合下肢功能评分趋势（满分100分）"),
        ("sts_total_time", "5次坐站起立总时间趋势（s，越低越好）"),
        ("hr_completion_rate", "提踵足跟离地到位率趋势（%，越高越好）"),
        ("sls_best_mean", "单腿站立平均保持时间趋势（s，越高越好）"),
        ("step_double_support_pct", "原地踏步双脚着地占比趋势（%，越低越好）"),
        ("avg_support_ratio", "平均手扶支撑依赖比例趋势（%，越低越好）"),
    ]

    # 两两合并成紧凑的双列大图（A4 打印最省纸且清晰）
    valid_series = []
    for key, title in chart_specs:
        vals = [extract_val(s, key) for s in ordered]
        if any(v is not None for v in vals):
            base_val = extract_val(compared_session, key) if compared_session else None
            valid_series.append((key, title, vals, base_val))

    if not valid_series:
        return []

    charts_out: List[Dict[str, str]] = []
    for i in range(0, len(valid_series), 2):
        pair = valid_series[i:i + 2]
        cols = len(pair)
        fig = Figure(figsize=(7.2, 2.75), dpi=150, facecolor="white")
        for idx, (key, title, vals, base_val) in enumerate(pair, 1):
            ax = fig.add_subplot(1, cols, idx)
            ref = NORMAL_REFERENCES[key]
            xs = [j for j, v in enumerate(vals) if v is not None]
            ys = [float(v) for v in vals if v is not None]

            ax.plot(xs, ys, marker="o", linewidth=2.0, markersize=5.5, color="#1976d2", label="历次实测")
            for xv, yv in zip(xs, ys):
                ax.annotate(f"{yv:.1f}", (xv, yv), textcoords="offset points", xytext=(0, 6),
                            ha="center", fontsize=7.5, color="#1976d2", fontweight="bold")

            # 标准一：普通人参考标准线（绿色虚线）
            ax.axhline(ref.ref_line, color="#28a745", linestyle="--", linewidth=1.3,
                       label=f"普通人标准 ({ref.ref_line:g}{ref.unit})")

            # 标准二：当前选定个人对比基准线（橙色虚线）
            if base_val is not None:
                ax.axhline(float(base_val), color="#f0ad4e", linestyle="-.", linewidth=1.3,
                           label=f"对比基准 ({float(base_val):.1f}{ref.unit})")

            ax.set_xticks(range(len(x_labels)))
            ax.set_xticklabels(x_labels, fontsize=7.5)
            ax.set_title(title, fontsize=9.2, fontweight="bold", pad=6)
            ax.grid(True, linestyle=":", alpha=0.45)

            # 留出适当上下边距避免标签压线
            all_y = list(ys) + [ref.ref_line] + ([float(base_val)] if base_val is not None else [])
            ymin, ymax = min(all_y), max(all_y)
            pad = max(2.0, (ymax - ymin) * 0.25)
            ax.set_ylim(max(0.0, ymin - pad * 0.5), ymax + pad)
            ax.legend(loc="best", fontsize=6.8, frameon=True, framealpha=0.88)

        fig.tight_layout()
        group_title = " / ".join(item[1].split("趋势")[0] for item in pair)
        charts_out.append({
            "title": group_title,
            "image_b64": _fig_to_base64_png(fig),
        })

    return charts_out
