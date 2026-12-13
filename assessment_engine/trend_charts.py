#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
线程安全的历史评估双参考线趋势图与七维度对比图生成器（输出 Base64 PNG，供离线 HTML / PDF 内嵌）。

修复（对应 E4 / C1 / C6）：
  - 七维度图横轴严格上限为 100%（不超出 100%）
  - 未评估 / 不适用 / 采集无效项不画 0 分条，直接清晰标注状态文字
  - 统一数值写法：“X.X / Y 分（Z%）”
  - 参考线统一称为“参考值”并实时读取运行时配置
"""

from __future__ import annotations

import base64
import io
from typing import Any, Dict, List, Optional, Tuple

from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.figure import Figure
import matplotlib
import numpy as np

from assessment_config import get_runtime_references
from assessment_protocol import STATUS_INVALID, STATUS_NOT_APPLICABLE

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
    """绘制唯一七维度得分率横向条形图（E4：横轴上限 100%，未评估/不适用/采集无效不画 0 分条）。"""
    keys = list(dimensions.keys())
    labels = []
    for k in keys:
        d = dimensions[k]
        max_pts = d.get("max_score") if not d.get("missing") else d.get("full_max_score", d.get("max_score", 0))
        if d.get("status") == STATUS_NOT_APPLICABLE:
            labels.append(f"{d['label']}\n(不适用)")
        elif d.get("status") == "truncated_early":
            labels.append(f"{d['label']}\n(未测满)")
        else:
            labels.append(f"{d['label']}\n(满分{float(max_pts or 0):g})")

    cur_pcts = [0.0 if dimensions[k].get("missing") else min(100.0, float(dimensions[k]["ratio"]) * 100.0) for k in keys]
    cur_colors = [dimensions[k]["fill"] for k in keys]

    has_base = compared_session is not None and bool(compared_session.get("dimension_scores"))
    base_dims = (compared_session.get("dimension_scores") or {}) if has_base else {}
    base_pcts = [
        0.0 if base_dims.get(k, {}).get("missing") else min(100.0, float(base_dims.get(k, {}).get("ratio", 0.0)) * 100.0)
        for k in keys
    ]

    fig = Figure(figsize=(7.2, 3.65), dpi=150, facecolor="white")
    ax = fig.add_subplot(111)
    y = np.arange(len(keys))

    def _status_text(d: Dict[str, Any], pct: float) -> Tuple[str, str]:
        st = d.get("status")
        if st == STATUS_NOT_APPLICABLE:
            reason = str(d.get("na_reason") or "").strip()
            return (f"不适用：{reason}（不计入分母）" if reason else "不适用（已从分母扣除）"), "#546e7a"
        if st == "truncated_early":
            return "未测满（手动终止，建议重测）", "#546e7a"
        if st == STATUS_INVALID:
            return "采集无效（不计分）", "#842029"
        if d.get("missing"):
            return "未评估", "#666666"
        tier_lbl = d.get("tier_label") or ""
        tier_part = f"·{tier_lbl}" if tier_lbl else ""
        note = "（部分子项未测）" if d.get("partial_missing") else ""
        return f"{d['score']:.1f}/{d['max_score']:.1f}分（{pct:.0f}%{tier_part}）{note}", "#222222"

    if has_base:
        h = 0.36
        # 仅绘制非缺失的历史基准条
        base_draw = [p if not base_dims.get(k, {}).get("missing") else 0.0 for p, k in zip(base_pcts, keys)]
        ax.barh(y + h / 2, base_draw, height=h, color="#90a4ae", alpha=0.75, label=f"对比基准：{compared_label}")
        bars = ax.barh(y - h / 2, cur_pcts, height=h, color=cur_colors, alpha=0.92, label="本次评估")
        for bar, pct, k in zip(bars, cur_pcts, keys):
            d = dimensions[k]
            txt, col = _status_text(d, pct)
            cy = bar.get_y() + bar.get_height() / 2
            if d.get("missing"):
                ax.text(2.0, cy, txt, va="center", ha="left", fontsize=8.0, color=col, style="italic")
            elif pct >= 66.0:
                ax.text(pct - 2.0, cy, txt, va="center", ha="right", fontsize=7.8, color="#ffffff", fontweight="bold")
            else:
                ax.text(min(99.0, pct + 1.8), cy, txt, va="center", ha="left", fontsize=7.8, color=col)
    else:
        bars = ax.barh(y, cur_pcts, height=0.56, color=cur_colors, alpha=0.92, label="本次评估")
        for bar, pct, k in zip(bars, cur_pcts, keys):
            d = dimensions[k]
            txt, col = _status_text(d, pct)
            cy = bar.get_y() + bar.get_height() / 2
            if d.get("missing"):
                ax.text(2.0, cy, txt, va="center", ha="left", fontsize=8.3, color=col, style="italic")
            elif pct >= 64.0:
                ax.text(pct - 2.0, cy, txt, va="center", ha="right", fontsize=8.2, color="#ffffff", fontweight="bold")
            else:
                ax.text(min(99.0, pct + 1.8), cy, txt, va="center", ha="left", fontsize=8.2, color=col)

    ax.axvline(80.0, color="#28a745", linestyle="--", linewidth=1.3, label="参考良好线 (80%)")
    ax.set_yticks(y)
    ax.set_yticklabels(labels, fontsize=8.5)
    ax.invert_yaxis()
    ax.set_xlim(0, 100)
    ax.set_xticks([0, 20, 40, 60, 80, 100])
    ax.set_xlabel("维度达标率（%，按维度评级标注）", fontsize=9)
    ax.set_title("七维度功能得分率与维度评级对比（适用项 100 分折算体系）", fontsize=10.5, fontweight="bold", pad=24)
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
    population_changed: bool = False,
) -> List[Dict[str, str]]:
    """绘制历次评估双参考线趋势图（绿色虚线=参考值，橙色虚线=个人历史对比基准）。"""
    refs = get_runtime_references()
    by_id: Dict[int, Dict[str, Any]] = {}
    for s in history_sessions:
        by_id[int(s["id"])] = dict(s)
    cur_entry = dict(current_session)
    cur_entry["total_score"] = current_eval.get("total_score")
    cur_entry["action_metrics"] = current_eval.get("action_metrics") or {}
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
            return sts.get("total_time_sec") if (sts.get("performed") and sts.get("completed_reps", 0) > 0) else None
        if key == "hr_completion_rate":
            hr = am.get("heel_raise") or {}
            return hr.get("completion_rate_pct") if hr.get("performed") else None
        if key == "sls_best_mean":
            sls = am.get("single_leg") or {}
            return sls.get("best_mean_sec") if sls.get("performed") else None
        if key == "step_double_support_pct":
            st = am.get("stepping") or {}
            return st.get("double_support_pct") if (st.get("performed") and st.get("step_count", 0) >= 2) else None
        if key == "avg_support_ratio":
            return am.get("avg_support_ratio_pct")
        return None

    chart_specs: List[Tuple[str, str]] = [
        ("sts_total_time", "5次坐站起立总时间趋势（s，越低越好）"),
        ("hr_completion_rate", "提踵足跟离地到位率趋势（%，越高越好）"),
        ("sls_best_mean", "单腿站立平均保持时间趋势（s，越高越好）"),
        ("step_double_support_pct", "原地踏步双脚着地占比趋势（%，越低越好）"),
        ("avg_support_ratio", "平均支撑依赖度趋势（%，越低越好）"),
    ]
    # 复评分型变更时不跨分型直接对比综合总分（仅在分型一致时绘制总分趋势）
    if not population_changed:
        chart_specs.insert(0, ("total_score", "综合下肢功能评分趋势（满分100分）"))

    valid_series = []
    for key, title in chart_specs:
        vals = [extract_val(s, key) for s in ordered]
        if sum(1 for v in vals if v is not None) >= 1:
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
            ref = refs[key]
            xs = [j for j, v in enumerate(vals) if v is not None]
            ys = [float(v) for v in vals if v is not None]

            ax.plot(xs, ys, marker="o", linewidth=2.0, markersize=5.5, color="#1976d2", label="历次实测")
            for xv, yv in zip(xs, ys):
                ax.annotate(f"{yv:.1f}", (xv, yv), textcoords="offset points", xytext=(0, 6),
                            ha="center", fontsize=7.5, color="#1976d2", fontweight="bold")

            ax.axhline(ref.ref_line, color="#28a745", linestyle="--", linewidth=1.3,
                       label=f"参考值 ({ref.ref_line:g}{ref.unit})")

            if base_val is not None:
                ax.axhline(float(base_val), color="#f0ad4e", linestyle="-.", linewidth=1.3,
                           label=f"对比基准 ({float(base_val):.1f}{ref.unit})")

            ax.set_xticks(range(len(x_labels)))
            ax.set_xticklabels(x_labels, fontsize=7.5)
            ax.set_title(title, fontsize=9.2, fontweight="bold", pad=6)
            ax.grid(True, linestyle=":", alpha=0.45)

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
