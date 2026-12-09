#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
医学人形下肢功能分部位着色图（纯离线矢量 SVG）。

视觉规范：
  - 0 分 / 缺失未测：浅灰填充 (#e0e0e0) + 深灰虚线描边，文字标注 "0分(缺失)"
  - < 60%：医疗红 (#dc3545) — 偏弱
  - 60% ~ 79.9%：暖橙黄 (#f0ad4e) — 待改善
  - >= 80%：康复绿 (#28a745) — 良好
  左右分侧直观呈现：左/右大腿（坐站）、左/右小腿与踝（提踵）、左/右静态平衡（单腿）、
  双足动态步态（踏步）以及上肢脱手独立性（支撑依赖）。
"""

from __future__ import annotations

from html import escape
from typing import Any, Dict

from security_utils import validate_hex_color


def _style_attrs(part: Dict[str, Any], opacity: float = 0.88) -> str:
    fill = validate_hex_color(part.get("fill"), "#e0e0e0")
    stroke = validate_hex_color(part.get("stroke"), "#7f8c8d")
    if part.get("missing") or part.get("tier") == "missing":
        return f'fill="{fill}" fill-opacity="0.75" stroke="{stroke}" stroke-width="1.8" stroke-dasharray="5,3"'
    return f'fill="{fill}" fill-opacity="{opacity}" stroke="{stroke}" stroke-width="1.6"'


def _callout_card(x: int, y: int, w: int, h: int, part: Dict[str, Any], align_right: bool = False) -> str:
    label = escape(str(part.get("label", "")))
    score = float(part.get("score", 0.0))
    max_s = float(part.get("max_score", 10.0))
    missing = bool(part.get("missing"))
    tier_label = "缺失(0分)" if missing else escape(str(part.get("tier_label") or _tier_cn(part.get("tier", ""))))
    trend = escape(str(part.get("trend_text", "")))
    detail = escape(str(part.get("detail", "")))
    accent = validate_hex_color(part.get("fill"), "#e0e0e0")
    text_col = validate_hex_color(part.get("text_color"), "#333333")

    if missing:
        score_line = f"0.0 / {max_s:.0f} 分  {trend}（0分）" if trend else f"0.0 / {max_s:.0f} 分（{tier_label}）"
    else:
        score_line = f"{score:.1f} / {max_s:.0f} 分"
        if trend:
            score_line += f"  {trend}"
        score_line += f"（{tier_label}）"

    bar_x = x + w - 5 if align_right else x
    dash = ' stroke-dasharray="4,2"' if missing else ""
    tx = x + 10
    return f"""
    <g>
      <rect x="{x}" y="{y}" width="{w}" height="{h}" rx="4" fill="#ffffff" stroke="#cccccc" stroke-width="1"{dash}/>
      <rect x="{bar_x}" y="{y}" width="5" height="{h}" rx="2" fill="{accent}"/>
      <text x="{tx}" y="{y + 17}" font-size="11.5" font-weight="bold" fill="#222222">{label}</text>
      <text x="{tx}" y="{y + 33}" font-size="10.8" font-weight="bold" fill="{text_col}">{score_line}</text>
      <text x="{tx}" y="{y + 47}" font-size="9.5" fill="#555555">{detail}</text>
    </g>
    """


def _tier_cn(tier: str) -> str:
    return {"missing": "缺失(0分)", "weak": "偏弱", "moderate": "待改善", "good": "良好"}.get(tier, "")


def render_human_body_svg(body_parts: Dict[str, Dict[str, Any]], total_score: float,
                          total_change_text: str = "") -> str:
    """渲染内嵌式 A4 报告医学人形分部位着色矢量图（680 × 390）。"""
    upper = body_parts["upper_support"]
    l_thigh = body_parts["left_thigh"]
    r_thigh = body_parts["right_thigh"]
    l_calf = body_parts["left_calf"]
    r_calf = body_parts["right_calf"]
    l_bal = body_parts["left_balance"]
    r_bal = body_parts["right_balance"]
    gait = body_parts["dynamic_gait"]

    l_bal_fill = validate_hex_color(l_bal.get("fill"), "#e0e0e0")
    r_bal_fill = validate_hex_color(r_bal.get("fill"), "#e0e0e0")
    gait_fill = validate_hex_color(gait.get("fill"), "#e0e0e0")

    # 总分徽章颜色
    if total_score >= 80.0:
        tot_color, tot_bg = "#28a745", "#eefaf1"
    elif total_score >= 60.0:
        tot_color, tot_bg = "#d48806", "#fff8eb"
    else:
        tot_color, tot_bg = "#dc3545", "#fff1f0"

    change_short = escape(total_change_text[:22]) if total_change_text else "普通人达标线 ≥80分"

    # 中心 X = 340
    svg = f"""
<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 680 400" width="100%" style="max-width:680px;display:block;margin:0 auto;font-family:'SimSun','Microsoft YaHei',sans-serif;">
  <rect x="0" y="0" width="680" height="400" fill="#fcfcfd" stroke="#d9d9d9" stroke-width="1" rx="6"/>

  <!-- 顶部图例与左右标识 -->
  <text x="160" y="22" font-size="11" font-weight="bold" fill="#555555" text-anchor="middle">← 患者左侧</text>
  <text x="340" y="22" font-size="12.5" font-weight="bold" fill="#111111" text-anchor="middle">下肢功能解剖部位评分图</text>
  <text x="520" y="22" font-size="11" font-weight="bold" fill="#555555" text-anchor="middle">患者右侧 →</text>

  <!-- 颜色图例 -->
  <g transform="translate(148, 30)">
    <rect x="0" y="0" width="14" height="10" fill="#e0e0e0" stroke="#7f8c8d" stroke-dasharray="3,2"/>
    <text x="19" y="9" font-size="10" fill="#444">0分 / 缺失未测</text>
    <rect x="108" y="0" width="14" height="10" fill="#dc3545"/>
    <text x="127" y="9" font-size="10" fill="#444">&lt;60% 偏弱</text>
    <rect x="196" y="0" width="14" height="10" fill="#f0ad4e"/>
    <text x="215" y="9" font-size="10" fill="#444">60~79% 待改善</text>
    <rect x="304" y="0" width="14" height="10" fill="#28a745"/>
    <text x="323" y="9" font-size="10" fill="#444">≥80% 良好</text>
  </g>

  <!-- ================= 中心医学人形轮廓 (中心 x=340) ================= -->
  <g id="medical-silhouette">
    <!-- 头部与颈部（中性结构） -->
    <circle cx="340" cy="72" r="18" fill="#f2f4f7" stroke="#5c6b73" stroke-width="1.5"/>
    <rect x="333" y="89" width="14" height="11" rx="3" fill="#f2f4f7" stroke="#5c6b73" stroke-width="1.2"/>

    <!-- 躯干核心（中性浅灰） -->
    <path d="M 312 100 Q 340 94 368 100 L 363 176 Q 340 183 317 176 Z"
          fill="#f4f6f8" stroke="#5c6b73" stroke-width="1.5"/>
    <!-- 骨盆过渡带 -->
    <path d="M 317 174 Q 340 181 363 174 L 367 195 Q 340 202 313 195 Z"
          fill="#ebeff3" stroke="#5c6b73" stroke-width="1.3"/>

    <!-- 上肢左右手臂：对应【上肢脱手独立性 / 支撑依赖】 -->
    <path d="M 312 102 C 299 106, 294 128, 291 154 L 288 182 C 287 188, 296 190, 298 183 L 303 154 L 311 124 Z"
          {_style_attrs(upper)}/>
    <path d="M 368 102 C 381 106, 386 128, 389 154 L 392 182 C 393 188, 384 190, 382 183 L 377 154 L 369 124 Z"
          {_style_attrs(upper)}/>

    <!-- 左右静态平衡稳定弧环（环绕左右髋/下肢外侧，对应【单腿站立】） -->
    <path d="M 301 196 A 52 52 0 0 0 296 296"
          fill="none" stroke="{l_bal_fill}" stroke-width="6"
          {'stroke-dasharray="6,4"' if l_bal['missing'] else ''} stroke-linecap="round"/>
    <circle cx="291" cy="246" r="10" {_style_attrs(l_bal, opacity=0.95)}/>
    <text x="291" y="250" font-size="9" font-weight="bold" fill="{'#555555' if l_bal['missing'] else '#ffffff'}" text-anchor="middle">平</text>

    <path d="M 379 196 A 52 52 0 0 1 384 296"
          fill="none" stroke="{r_bal_fill}" stroke-width="6"
          {'stroke-dasharray="6,4"' if r_bal['missing'] else ''} stroke-linecap="round"/>
    <circle cx="389" cy="246" r="10" {_style_attrs(r_bal, opacity=0.95)}/>
    <text x="389" y="250" font-size="9" font-weight="bold" fill="{'#555555' if r_bal['missing'] else '#ffffff'}" text-anchor="middle">平</text>

    <!-- 左大腿（对应【坐站起立左侧肌力】） -->
    <path d="M 314 194 L 337 198 L 335 256 L 314 256 Z"
          {_style_attrs(l_thigh)}/>
    <!-- 右大腿（对应【坐站起立右侧肌力】） -->
    <path d="M 343 198 L 366 194 L 366 256 L 345 256 Z"
          {_style_attrs(r_thigh)}/>

    <!-- 膝关节节点 -->
    <ellipse cx="324.5" cy="259" rx="10" ry="5" fill="#ffffff" stroke="#5c6b73" stroke-width="1.2"/>
    <ellipse cx="355.5" cy="259" rx="10" ry="5" fill="#ffffff" stroke="#5c6b73" stroke-width="1.2"/>

    <!-- 左小腿与踝（对应【提踵左侧小腿力量与耐力】） -->
    <path d="M 315 264 L 334 264 L 331 316 L 318 316 Z"
          {_style_attrs(l_calf)}/>
    <!-- 右小腿与踝（对应【提踵右侧小腿力量与耐力】） -->
    <path d="M 346 264 L 365 264 L 362 316 L 349 316 Z"
          {_style_attrs(r_calf)}/>

    <!-- 双足与动态步态踏步底台（对应【原地踏步动态平衡与节律】） -->
    <ellipse cx="340" cy="332" rx="44" ry="12" {_style_attrs(gait, opacity=0.35)}/>
    <ellipse cx="324" cy="326" rx="11" ry="6" {_style_attrs(gait, opacity=0.95)}/>
    <ellipse cx="356" cy="326" rx="11" ry="6" {_style_attrs(gait, opacity=0.95)}/>
  </g>

  <!-- ================= 引线 ================= -->
  <g stroke="#7f8c8d" stroke-width="1.1" fill="none">
    <!-- 左侧 4 条引线 -->
    <polyline points="216,84 265,84 295,132"/>
    <polyline points="216,154 275,154 316,222"/>
    <polyline points="216,224 260,224 282,246"/>
    <polyline points="216,294 278,294 318,292"/>
    <!-- 右侧 3 条引线（右上为总分徽章） -->
    <polyline points="464,154 405,154 364,222"/>
    <polyline points="464,224 420,224 398,246"/>
    <polyline points="464,294 402,294 362,292"/>
    <!-- 底部动态步态引线 -->
    <line x1="340" y1="344" x2="340" y2="352"/>
  </g>

  <!-- ================= 左侧 4 个部位卡片 ================= -->
  {_callout_card(14, 56, 202, 56, upper, align_right=False)}
  {_callout_card(14, 126, 202, 56, l_thigh, align_right=False)}
  {_callout_card(14, 196, 202, 56, l_bal, align_right=False)}
  {_callout_card(14, 266, 202, 56, l_calf, align_right=False)}

  <!-- ================= 右上综合总分卡片 ================= -->
  <g>
    <rect x="464" y="56" width="202" height="56" rx="4" fill="{tot_bg}" stroke="{tot_color}" stroke-width="1.8"/>
    <text x="565" y="74" font-size="11" font-weight="bold" fill="#333333" text-anchor="middle">综合下肢功能评分（满分100）</text>
    <text x="565" y="95" font-size="18" font-weight="bold" fill="{tot_color}" text-anchor="middle">{total_score:.1f} 分</text>
    <text x="565" y="108" font-size="9.5" fill="#444444" text-anchor="middle">{change_short}</text>
  </g>

  <!-- ================= 右侧 3 个部位卡片 ================= -->
  {_callout_card(464, 126, 202, 56, r_thigh, align_right=True)}
  {_callout_card(464, 196, 202, 56, r_bal, align_right=True)}
  {_callout_card(464, 266, 202, 56, r_calf, align_right=True)}

  <!-- ================= 底部双足动态步态卡片 ================= -->
  <g>
    <rect x="200" y="352" width="280" height="40" rx="4" fill="#ffffff" stroke="#cccccc" stroke-width="1"
          {'stroke-dasharray="4,2"' if gait['missing'] else ''}/>
    <rect x="200" y="352" width="5" height="40" rx="2" fill="{gait_fill}"/>
    <text x="214" y="369" font-size="11.5" font-weight="bold" fill="#222222">
      {escape(gait['label'])}：{"0.0" if gait['missing'] else f"{gait['score']:.1f}"} / {gait['max_score']:.0f} 分（{_tier_cn(gait['tier'])}）{escape(' ' + gait.get('trend_text', ''))}
    </text>
    <text x="214" y="385" font-size="9.5" fill="#555555">{escape(gait['detail'])}</text>
  </g>
</svg>
"""
    return svg.strip()
