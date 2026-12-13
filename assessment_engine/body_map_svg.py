#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
双下肢功能解剖部位实测着色图（纯离线矢量 SVG，后视图与患者同向）。

规范（对应 C1 / C2 / C4 / E4 / E5）：
  - E5：明确标注“后视图（与患者同向）”，左侧对应患者左侧，与下方足底压力热力图方向完全一致
  - C2：不再独立计算第二套 100 分，卡片直接展现实测核心指标与全报告统一等级（良好 / 待改善 / 偏弱 / 未评估 / 不适用 / 采集无效）
  - C1：评估不完整时，总分卡片显式展示“评估不完整（未出具综合评分）”，绝不展示误导性低分
  - 安全：全部颜色经过 validate_hex_color 白名单校验，杜绝 SVG 属性注入
"""

from __future__ import annotations

from html import escape
from typing import Any, Dict, Optional

from security_utils import validate_hex_color


def _style_attrs(part: Dict[str, Any], opacity: float = 0.88) -> str:
    fill = validate_hex_color(part.get("fill"), "#e0e0e0")
    stroke = validate_hex_color(part.get("stroke"), "#7f8c8d")
    if part.get("missing") or part.get("unrated") or part.get("tier") in ("missing", "not_applicable", "invalid", "unrated"):
        return f'fill="{fill}" fill-opacity="0.72" stroke="{stroke}" stroke-width="1.6" stroke-dasharray="5,3"'
    return f'fill="{fill}" fill-opacity="{opacity}" stroke="{stroke}" stroke-width="1.6"'


def _tier_cn(tier: str) -> str:
    return {
        "missing": "未评估",
        "not_applicable": "不适用",
        "invalid": "采集无效",
        "unrated": "未测满",
        "weak": "偏弱",
        "moderate": "待改善",
        "good": "良好",
    }.get(tier, "未评估")


def _callout_card(x: int, y: int, w: int, h: int, part: Dict[str, Any], align_right: bool = False) -> str:
    label = escape(str(part.get("label", "")))
    missing = bool(part.get("missing"))
    unrated = bool(part.get("unrated"))
    tier_label = escape(str(part.get("tier_label") or _tier_cn(part.get("tier", ""))))
    metric_text = escape(str(part.get("metric_text") or (tier_label if missing else "")))
    trend = escape(str(part.get("trend_text", "")))
    detail = escape(str(part.get("detail", "")))
    accent = validate_hex_color(part.get("fill"), "#e0e0e0")
    text_col = validate_hex_color(part.get("text_color"), "#333333")

    if missing or unrated:
        main_line = f"{metric_text}" if metric_text else tier_label
        if tier_label and tier_label not in main_line:
            main_line = f"{main_line}（{tier_label}）"
    else:
        main_line = f"{metric_text}（{tier_label}）" if metric_text else tier_label
        if trend:
            main_line += f" {trend}"

    bar_x = x + w - 5 if align_right else x
    dash = ' stroke-dasharray="4,2"' if (missing or unrated) else ""
    tx = x + 10
    return f"""
    <g>
      <rect x="{x}" y="{y}" width="{w}" height="{h}" rx="4" fill="#ffffff" stroke="#cccccc" stroke-width="1"{dash}/>
      <rect x="{bar_x}" y="{y}" width="5" height="{h}" rx="2" fill="{accent}"/>
      <text x="{tx}" y="{y + 17}" font-size="10.8" font-weight="bold" fill="#222222">{label}</text>
      <text x="{tx}" y="{y + 33}" font-size="10.0" font-weight="bold" fill="{text_col}">{main_line}</text>
      <text x="{tx}" y="{y + 47}" font-size="9.0" fill="#555555">{detail}</text>
    </g>
    """


def render_human_body_svg(
    body_parts: Dict[str, Dict[str, Any]],
    total_score: Optional[float],
    total_change_text: str = "",
    evaluation_complete: Optional[bool] = None,
    is_normalized_score: bool = False,
    applicable_max_score: float = 100.0,
) -> str:
    """渲染内嵌式 A4 报告双下肢功能解剖部位实测图（后视图与患者同向，双侧指标居中不重复）。"""
    upper = body_parts["upper_support"]
    l_thigh = body_parts["left_thigh"]
    r_thigh = body_parts["right_thigh"]
    l_calf = body_parts["left_calf"]
    r_calf = body_parts["right_calf"]
    l_bal = body_parts["left_balance"]
    r_bal = body_parts["right_balance"]
    gait = body_parts["dynamic_gait"]
    bi_sts = body_parts.get("bilateral_sts")
    bi_hr = body_parts.get("bilateral_hr")

    l_bal_fill = validate_hex_color(l_bal.get("fill"), "#e0e0e0")
    r_bal_fill = validate_hex_color(r_bal.get("fill"), "#e0e0e0")
    gait_fill = validate_hex_color(gait.get("fill"), "#e0e0e0")

    is_complete = (total_score is not None) if evaluation_complete is None else bool(evaluation_complete and total_score is not None)

    if not is_complete:
        tot_color, tot_bg = "#607d8b", "#f4f6f8"
        score_main = "评估不完整"
        score_sub = "必做动作未全部有效，未出具综合评分"
    else:
        ts = float(total_score)
        if ts >= 80.0:
            tot_color, tot_bg = "#28a745", "#eefaf1"
            tot_tier = "良好"
        elif ts >= 60.0:
            tot_color, tot_bg = "#d48806", "#fff8eb"
            tot_tier = "待改善"
        else:
            tot_color, tot_bg = "#dc3545", "#fff1f0"
            tot_tier = "偏弱"
        score_main = f"{ts:.1f} 分（{tot_tier}）"
        if is_normalized_score:
            score_sub = f"按适用项折算，适用满分 {applicable_max_score:g} 分"
        elif total_change_text:
            score_sub = escape(total_change_text[:24])
        else:
            score_sub = "七维度综合评分（参考良好线 ≥80）"

    has_bilateral = bool(bi_sts and bi_hr)
    svg_h = 464 if has_bilateral else 404
    gait_y = 416 if has_bilateral else 355

    bilateral_block = ""
    if has_bilateral:
        bilateral_block = (
            _callout_card(12, 352, 322, 56, bi_sts, align_right=False)
            + _callout_card(346, 352, 322, 56, bi_hr, align_right=True)
        )

    gait_metric = escape(str(gait.get("metric_text") or _tier_cn(gait.get("tier", ""))))
    gait_tier = escape(str(gait.get("tier_label") or _tier_cn(gait.get("tier", ""))))
    gait_head = (
        f"{escape(gait['label'])}：{gait_metric}"
        if gait.get("missing")
        else f"{escape(gait['label'])}：{gait_metric}（{gait_tier}）"
    )

    l_bal_dim = bool(l_bal.get("missing") or l_bal.get("unrated"))
    r_bal_dim = bool(r_bal.get("missing") or r_bal.get("unrated"))

    svg = f"""
<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 680 {svg_h}" width="100%" style="max-width:680px;display:block;margin:0 auto;font-family:'SimSun','Microsoft YaHei',sans-serif;">
  <rect x="0" y="0" width="680" height="{svg_h}" fill="#fcfcfd" stroke="#d9d9d9" stroke-width="1" rx="6"/>

  <!-- E5：明确标注后视图（与患者同向）与左右标识 -->
  <text x="122" y="21" font-size="10.8" font-weight="bold" fill="#555555" text-anchor="middle">← 患者左侧</text>
  <text x="340" y="21" font-size="12.2" font-weight="bold" fill="#111111" text-anchor="middle">双下肢功能实测分布图 · 后视图（与患者同向）</text>
  <text x="558" y="21" font-size="10.8" font-weight="bold" fill="#555555" text-anchor="middle">患者右侧 →</text>

  <!-- 统一等级颜色图例 (C4) -->
  <g transform="translate(110, 30)">
    <rect x="0" y="0" width="14" height="10" fill="#e0e0e0" stroke="#7f8c8d" stroke-dasharray="3,2"/>
    <text x="19" y="9" font-size="9.5" fill="#444">未评估/不适用/未测满</text>
    <rect x="148" y="0" width="14" height="10" fill="#dc3545"/>
    <text x="167" y="9" font-size="9.5" fill="#444">偏弱</text>
    <rect x="218" y="0" width="14" height="10" fill="#f0ad4e"/>
    <text x="237" y="9" font-size="9.5" fill="#444">待改善</text>
    <rect x="298" y="0" width="14" height="10" fill="#28a745"/>
    <text x="317" y="9" font-size="9.5" fill="#444">良好</text>
    <rect x="364" y="0" width="14" height="10" fill="#f8d7da" stroke="#842029" stroke-dasharray="3,2"/>
    <text x="383" y="9" font-size="9.5" fill="#842029">采集无效</text>
  </g>

  <!-- ================= 中心人形轮廓 (后视图，中心 x=340) ================= -->
  <g id="medical-silhouette">
    <circle cx="340" cy="74" r="18" fill="#f2f4f7" stroke="#5c6b73" stroke-width="1.5"/>
    <rect x="333" y="91" width="14" height="11" rx="3" fill="#f2f4f7" stroke="#5c6b73" stroke-width="1.2"/>

    <path d="M 312 102 Q 340 96 368 102 L 363 178 Q 340 185 317 178 Z"
          fill="#f4f6f8" stroke="#5c6b73" stroke-width="1.5"/>
    <path d="M 317 176 Q 340 183 363 176 L 367 197 Q 340 204 313 197 Z"
          fill="#ebeff3" stroke="#5c6b73" stroke-width="1.3"/>

    <!-- 上肢扶手支撑依赖 -->
    <path d="M 312 104 C 299 108, 294 130, 291 156 L 288 184 C 287 190, 296 192, 298 185 L 303 156 L 311 126 Z"
          {_style_attrs(upper)}/>
    <path d="M 368 104 C 381 108, 386 130, 389 156 L 392 184 C 393 190, 384 192, 382 185 L 377 156 L 369 126 Z"
          {_style_attrs(upper)}/>

    <!-- 左右静态平衡（单腿站立） -->
    <path d="M 301 198 A 52 52 0 0 0 296 298"
          fill="none" stroke="{l_bal_fill}" stroke-width="6"
          {'stroke-dasharray="6,4"' if l_bal_dim else ''} stroke-linecap="round"/>
    <circle cx="291" cy="248" r="10" {_style_attrs(l_bal, opacity=0.95)}/>
    <text x="291" y="252" font-size="9" font-weight="bold" fill="{'#555555' if l_bal_dim else '#ffffff'}" text-anchor="middle">平</text>

    <path d="M 379 198 A 52 52 0 0 1 384 298"
          fill="none" stroke="{r_bal_fill}" stroke-width="6"
          {'stroke-dasharray="6,4"' if r_bal_dim else ''} stroke-linecap="round"/>
    <circle cx="389" cy="248" r="10" {_style_attrs(r_bal, opacity=0.95)}/>
    <text x="389" y="252" font-size="9" font-weight="bold" fill="{'#555555' if r_bal_dim else '#ffffff'}" text-anchor="middle">平</text>

    <!-- 左右大腿（坐站负重） -->
    <path d="M 314 196 L 337 200 L 335 258 L 314 258 Z" {_style_attrs(l_thigh)}/>
    <path d="M 343 200 L 366 196 L 366 258 L 345 258 Z" {_style_attrs(r_thigh)}/>

    <ellipse cx="324.5" cy="261" rx="10" ry="5" fill="#ffffff" stroke="#5c6b73" stroke-width="1.2"/>
    <ellipse cx="355.5" cy="261" rx="10" ry="5" fill="#ffffff" stroke="#5c6b73" stroke-width="1.2"/>

    <!-- 左右小腿与踝（提踵前掌承重） -->
    <path d="M 315 266 L 334 266 L 331 318 L 318 318 Z" {_style_attrs(l_calf)}/>
    <path d="M 346 266 L 365 266 L 362 318 L 349 318 Z" {_style_attrs(r_calf)}/>

    <!-- 双足动态步态（原地踏步） -->
    <ellipse cx="340" cy="334" rx="44" ry="12" {_style_attrs(gait, opacity=0.35)}/>
    <ellipse cx="324" cy="328" rx="11" ry="6" {_style_attrs(gait, opacity=0.95)}/>
    <ellipse cx="356" cy="328" rx="11" ry="6" {_style_attrs(gait, opacity=0.95)}/>
  </g>

  <!-- 引线 -->
  <g stroke="#7f8c8d" stroke-width="1.1" fill="none">
    <polyline points="218,86 265,86 295,134"/>
    <polyline points="218,156 275,156 316,224"/>
    <polyline points="218,226 260,226 282,248"/>
    <polyline points="218,296 278,296 318,294"/>
    <polyline points="462,156 405,156 364,224"/>
    <polyline points="462,226 420,226 398,248"/>
    <polyline points="462,296 402,296 362,294"/>
  </g>

  <!-- 左侧 4 卡片（仅展示左侧对应单项实测与评级） -->
  {_callout_card(12, 58, 206, 56, upper, align_right=False)}
  {_callout_card(12, 128, 206, 56, l_thigh, align_right=False)}
  {_callout_card(12, 198, 206, 56, l_bal, align_right=False)}
  {_callout_card(12, 268, 206, 56, l_calf, align_right=False)}

  <!-- 右上唯一七维度综合总分卡片 -->
  <g>
    <rect x="462" y="58" width="206" height="56" rx="4" fill="{tot_bg}" stroke="{tot_color}" stroke-width="1.8"/>
    <text x="565" y="75" font-size="10.5" font-weight="bold" fill="#333333" text-anchor="middle">综合下肢功能评分（七维度100分）</text>
    <text x="565" y="95" font-size="15.2" font-weight="bold" fill="{tot_color}" text-anchor="middle">{score_main}</text>
    <text x="565" y="109" font-size="8.6" fill="#444444" text-anchor="middle">{score_sub}</text>
  </g>

  <!-- 右侧 3 卡片（仅展示右侧对应单项实测与评级） -->
  {_callout_card(462, 128, 206, 56, r_thigh, align_right=True)}
  {_callout_card(462, 198, 206, 56, r_bal, align_right=True)}
  {_callout_card(462, 268, 206, 56, r_calf, align_right=True)}

  <!-- N11：双侧共享核心指标居中区（坐站总时间 / 提踵到位率，避免左右重复展示） -->
  {bilateral_block}

  <!-- 底部双足动态步态卡片 -->
  <g>
    <rect x="92" y="{gait_y}" width="496" height="40" rx="4" fill="#ffffff" stroke="#cccccc" stroke-width="1"
          {'stroke-dasharray="4,2"' if gait['missing'] else ''}/>
    <rect x="92" y="{gait_y}" width="5" height="40" rx="2" fill="{gait_fill}"/>
    <text x="106" y="{gait_y + 17}" font-size="10.6" font-weight="bold" fill="#222222">{gait_head}</text>
    <text x="106" y="{gait_y + 32}" font-size="9.0" fill="#555555">{escape(str(gait.get('detail', '')))}</text>
  </g>
</svg>
"""
    return svg.strip()
