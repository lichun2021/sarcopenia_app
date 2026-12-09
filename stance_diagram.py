#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
高质量抗锯齿俯视站姿示意图生成器（基于 Pillow 3× 超采样贝塞尔解剖足印）。

用于检测向导右侧实时直观展示：
  - 1650×900 mm 传感垫、靠墙/桌长边、左侧靠椅与中心十字虚线
  - 真实解剖左右脚印（含内侧足弓弧线、足跟、前脚掌与 5 根大小递减的独立脚趾，大脚趾在内侧）
  - 明确脚尖朝向箭头（面向短边 → / 面向长边 ↑）及动作状态（单腿绿实心支撑/灰虚线抬起、提踵前掌高亮）
"""

from __future__ import annotations

import math
from typing import Dict, List, Optional, Tuple

from PIL import Image, ImageDraw, ImageFont

from assessment_protocol import (
    ACTION_HEEL_RAISE,
    ACTION_SINGLE_LEG,
    ACTION_SIT_TO_STAND,
)
from mat_profile import FACING_AWAY_CHAIR, FACING_WALL


# 标准解剖左脚（脚尖朝上 -y，大脚趾在 +x 内侧）的三次贝塞尔足底轮廓控制段
# 坐标系范围约 x in [-30, +28], y in [-62, +74]
_LEFT_SOLE_CUBICS: List[Tuple[Tuple[float, float], Tuple[float, float], Tuple[float, float], Tuple[float, float]]] = [
    ((16.0, -25.0), (24.0, -20.0), (24.5, -5.0), (19.0, 7.0)),     # 前掌内侧球部
    ((19.0, 7.0), (13.0, 19.0), (10.0, 27.0), (12.5, 42.0)),       # 内侧足弓凹弧
    ((12.5, 42.0), (15.5, 57.0), (13.0, 69.0), (1.0, 73.0)),       # 足跟内后侧
    ((1.0, 73.0), (-11.0, 75.5), (-20.0, 66.0), (-21.0, 52.0)),    # 足跟外后侧
    ((-21.0, 52.0), (-22.5, 34.0), (-23.0, 14.0), (-24.5, -2.0)),  # 足外侧缘
    ((-24.5, -2.0), (-26.0, -16.0), (-22.0, -25.0), (-14.0, -28.0)),  # 外侧前掌
    ((-14.0, -28.0), (-3.0, -32.0), (8.0, -30.0), (16.0, -25.0)),  # 跖趾横弓前缘
]

# 5 根解剖脚趾：(cx, cy, rx, ry, angle_deg)，左脚大脚趾在 +x 内侧
_LEFT_TOES: List[Tuple[float, float, float, float, float]] = [
    (15.5, -45.5, 9.2, 13.0, -8.0),   # 大脚趾（内侧）
    (1.8, -48.5, 5.2, 8.8, -2.0),     # 第 2 趾
    (-8.2, -44.5, 4.6, 7.8, 5.0),     # 第 3 趾
    (-16.8, -38.5, 4.1, 6.8, 11.0),   # 第 4 趾
    (-23.5, -30.5, 3.6, 5.6, 18.0),   # 小脚趾（外侧）
]

_FONT_CACHE: Dict[Tuple[int, bool], ImageFont.FreeTypeFont] = {}
_IMAGE_CACHE: Dict[Tuple[str, str, str, int, int], Image.Image] = {}


def _load_font(size: int, bold: bool = False):
    key = (size, bold)
    if key in _FONT_CACHE:
        return _FONT_CACHE[key]
    candidates = (
        ["C:/Windows/Fonts/msyhbd.ttc", "C:/Windows/Fonts/simhei.ttf", "C:/Windows/Fonts/msyh.ttc"]
        if bold else
        ["C:/Windows/Fonts/msyh.ttc", "C:/Windows/Fonts/simhei.ttf", "C:/Windows/Fonts/simsun.ttc"]
    )
    for path in candidates:
        try:
            font = ImageFont.truetype(path, size)
            _FONT_CACHE[key] = font
            return font
        except Exception:
            continue
    return ImageFont.load_default()


def _sample_cubic(p0, p1, p2, p3, steps: int = 16) -> List[Tuple[float, float]]:
    pts = []
    for k in range(steps):
        t = k / float(steps)
        u = 1.0 - t
        x = (u ** 3) * p0[0] + 3 * (u ** 2) * t * p1[0] + 3 * u * (t ** 2) * p2[0] + (t ** 3) * p3[0]
        y = (u ** 3) * p0[1] + 3 * (u ** 2) * t * p1[1] + 3 * u * (t ** 2) * p2[1] + (t ** 3) * p3[1]
        pts.append((x, y))
    return pts


def _sample_oval(cx: float, cy: float, rx: float, ry: float, angle_deg: float, steps: int = 24) -> List[Tuple[float, float]]:
    rad = math.radians(angle_deg)
    ca, sa = math.cos(rad), math.sin(rad)
    pts = []
    for k in range(steps):
        th = 2.0 * math.pi * k / float(steps)
        lx, ly = rx * math.cos(th), ry * math.sin(th)
        pts.append((cx + lx * ca - ly * sa, cy + lx * sa + ly * ca))
    return pts


def _transform_pts(
    pts: List[Tuple[float, float]],
    cx: float,
    cy: float,
    scale: float,
    mirror_x: bool,
    rotate_cw90: bool,
) -> List[Tuple[float, float]]:
    out = []
    for x, y in pts:
        if mirror_x:
            x = -x
        if rotate_cw90:
            # 屏幕坐标系（+x右, +y下）顺时针 90°：(x', y') = (-y, x)
            x, y = -y, x
        out.append((cx + x * scale, cy + y * scale))
    return out


def _draw_dashed_line(draw: ImageDraw.ImageDraw, x1: float, y1: float, x2: float, y2: float,
                      fill: str, width: int, dash: int = 12, gap: int = 9):
    length = math.hypot(x2 - x1, y2 - y1)
    if length <= 0:
        return
    dx, dy = (x2 - x1) / length, (y2 - y1) / length
    pos = 0.0
    while pos < length:
        end = min(length, pos + dash)
        draw.line([(x1 + dx * pos, y1 + dy * pos), (x1 + dx * end, y1 + dy * end)], fill=fill, width=width)
        pos += dash + gap


def _draw_dashed_polygon(draw: ImageDraw.ImageDraw, pts: List[Tuple[float, float]],
                         fill: str, outline: str, width: int):
    draw.polygon(pts, fill=fill)
    n = len(pts)
    for i in range(0, n, 2):
        p1 = pts[i]
        p2 = pts[(i + 1) % n]
        draw.line([p1, p2], fill=outline, width=width)


def _draw_arrow(draw: ImageDraw.ImageDraw, x1: float, y1: float, x2: float, y2: float,
                color: str, width: int, head_len: float = 20.0, head_w: float = 12.0):
    angle = math.atan2(y2 - y1, x2 - x1)
    bx = x2 - head_len * math.cos(angle)
    by = y2 - head_len * math.sin(angle)
    draw.line([(x1, y1), (bx, by)], fill=color, width=width)
    perp = angle + math.pi / 2.0
    p_left = (bx + head_w * math.cos(perp), by + head_w * math.sin(perp))
    p_right = (bx - head_w * math.cos(perp), by - head_w * math.sin(perp))
    draw.polygon([(x2, y2), p_left, p_right], fill=color)


def _draw_anatomical_foot(
    draw: ImageDraw.ImageDraw,
    cx: float,
    cy: float,
    scale: float,
    is_right_foot: bool,
    rotate_cw90: bool,
    fill: str,
    outline: str,
    dashed: bool = False,
    forefoot_highlight: Optional[str] = None,
    label: str = "",
    label_color: str = "#ffffff",
    label_font=None,
    stroke_w: int = 4,
):
    sole_raw: List[Tuple[float, float]] = []
    for seg in _LEFT_SOLE_CUBICS:
        sole_raw.extend(_sample_cubic(*seg, steps=14))
    sole_pts = _transform_pts(sole_raw, cx, cy, scale, mirror_x=is_right_foot, rotate_cw90=rotate_cw90)

    if dashed:
        _draw_dashed_polygon(draw, sole_pts, fill=fill, outline=outline, width=stroke_w)
    else:
        draw.polygon(sole_pts, fill=fill, outline=outline)
        # 加粗光滑轮廓边
        draw.line(sole_pts + [sole_pts[0]], fill=outline, width=stroke_w, joint="curve")

    # 提踵前脚掌核心着重高亮区
    if forefoot_highlight and not dashed:
        ball_pts = _transform_pts(
            _sample_oval(0.0, -10.0, 17.0, 13.0, -6.0, steps=24),
            cx, cy, scale, mirror_x=is_right_foot, rotate_cw90=rotate_cw90,
        )
        draw.polygon(ball_pts, fill=forefoot_highlight)

    # 5 根解剖脚趾
    for toe in _LEFT_TOES:
        t_pts = _transform_pts(
            _sample_oval(*toe, steps=18),
            cx, cy, scale, mirror_x=is_right_foot, rotate_cw90=rotate_cw90,
        )
        if dashed:
            _draw_dashed_polygon(draw, t_pts, fill=fill, outline=outline, width=max(2, stroke_w - 1))
        else:
            draw.polygon(t_pts, fill=fill, outline=outline)
            draw.line(t_pts + [t_pts[0]], fill=outline, width=max(2, stroke_w - 1), joint="curve")

    if label and label_font is not None:
        # 文字放在足中-足跟居中位置避免挡住前掌和脚趾
        lx_off, ly_off = (0.0, 22.0)
        if is_right_foot:
            lx_off = -lx_off
        if rotate_cw90:
            lx_off, ly_off = -ly_off, lx_off
        tx, ty = cx + lx_off * scale, cy + ly_off * scale
        draw.text((tx, ty), label, fill=label_color, font=label_font, anchor="mm")


def render_stance_diagram_image(
    action_code: str,
    side: str = "BOTH",
    facing: str = FACING_AWAY_CHAIR,
    width: int = 290,
    height: int = 148,
) -> Image.Image:
    """渲染高清晰抗锯齿（3×超采样）俯视站姿示意图，返回 Pillow RGB Image。"""
    cache_key = (action_code, side, facing, width, height)
    if cache_key in _IMAGE_CACHE:
        return _IMAGE_CACHE[cache_key]

    ss = 3  # 3× 超采样抗锯齿
    W, H = width * ss, height * ss
    img = Image.new("RGB", (W, H), "#ffffff")
    draw = ImageDraw.Draw(img)

    f_wall = _load_font(int(8.5 * ss), bold=True)
    f_chair = _load_font(int(8.5 * ss), bold=True)
    f_foot = _load_font(int(8.5 * ss), bold=True)
    f_arrow = _load_font(int(8.5 * ss), bold=True)
    f_tip = _load_font(int(8.5 * ss), bold=True)

    # 1. 顶部墙 / 桌子 / 屏幕长边条
    mx1, my1, mx2, my2 = 44 * ss, 27 * ss, (width - 10) * ss, (height - 22) * ss
    wall_fill = "#1976d2" if facing == FACING_WALL else "#78909c"
    draw.rounded_rectangle([mx1, 4 * ss, mx2, 22 * ss], radius=4 * ss, fill=wall_fill)
    draw.text(((mx1 + mx2) / 2, 13 * ss), "▲ 墙壁 / 桌子 / 屏幕（长边 1650mm）", fill="#ffffff", font=f_wall, anchor="mm")

    # 2. 左侧靠椅
    chair_active = (facing == FACING_AWAY_CHAIR) or (action_code == ACTION_SIT_TO_STAND)
    draw.rounded_rectangle(
        [4 * ss, 44 * ss, 36 * ss, 110 * ss],
        radius=5 * ss,
        fill="#fff3e0" if chair_active else "#f1f5f9",
        outline="#f57c00" if chair_active else "#cbd5e1",
        width=2 * ss,
    )
    draw.text((20 * ss, 69 * ss), "靠", fill="#e65100" if chair_active else "#94a3b8", font=f_chair, anchor="mm")
    draw.text((20 * ss, 85 * ss), "椅", fill="#e65100" if chair_active else "#94a3b8", font=f_chair, anchor="mm")

    # 3. 1650×900 传感垫矩形本体 + 中心定位十字虚线
    draw.rounded_rectangle([mx1, my1, mx2, my2], radius=5 * ss, fill="#EEF6FF", outline="#1976d2", width=2 * ss)
    cx = (mx1 + mx2) / 2.0
    cy = (my1 + my2) / 2.0
    _draw_dashed_line(draw, cx, my1 + 3 * ss, cx, my2 - 3 * ss, fill="#90caf9", width=1 * ss, dash=5 * ss, gap=4 * ss)
    _draw_dashed_line(draw, mx1 + 3 * ss, cy, mx2 - 3 * ss, cy, fill="#90caf9", width=1 * ss, dash=5 * ss, gap=4 * ss)

    def foot_palette(which: str):
        if action_code == ACTION_SINGLE_LEG:
            if which == side:
                lbl = "左撑" if which == "LEFT" else "右撑"
                return "#28a745", "#14532d", False, None, lbl, "#ffffff"
            lbl = "抬左" if which == "LEFT" else "抬右"
            return "#e2e8f0", "#94a3b8", True, None, lbl, "#475569"
        if action_code == ACTION_HEEL_RAISE:
            return "#fb923c", "#c2410c", False, "#ea580c", ("左" if which == "LEFT" else "右"), "#ffffff"
        return "#1e88e5", "#0d47a1", False, None, ("左" if which == "LEFT" else "右"), "#ffffff"

    if facing == FACING_AWAY_CHAIR:
        # 面向右侧短边：脚尖朝右 →，左脚在水平虚线上方，右脚在下方
        scale = 0.44 * ss
        fx = cx - 8 * ss
        for which, fy, is_r in (("LEFT", cy - 22 * ss, False), ("RIGHT", cy + 22 * ss, True)):
            fill, outline, dashed, fore_hl, lbl, lcol = foot_palette(which)
            _draw_anatomical_foot(
                draw, fx, fy, scale, is_right_foot=is_r, rotate_cw90=True,
                fill=fill, outline=outline, dashed=dashed, forefoot_highlight=fore_hl,
                label=lbl, label_color=lcol, label_font=f_foot, stroke_w=max(2, int(1.4 * ss)),
            )
        # 红色朝向箭头 →
        _draw_arrow(draw, fx + 34 * ss, cy, mx2 - 12 * ss, cy, color="#dc2626", width=int(2.6 * ss),
                    head_len=10 * ss, head_w=6 * ss)
        draw.text((fx + 66 * ss, cy - 12 * ss), "脚尖朝右", fill="#dc2626", font=f_arrow, anchor="mm")
        bottom_tip = "面向短边 · 双脚分踩水平虚线上下"
    else:
        # 面向顶部墙/桌/屏：脚尖朝上 ↑，左脚在竖直虚线左侧，右脚在右侧
        scale = 0.43 * ss
        fy = cy + 4 * ss
        for which, fx, is_r in (("LEFT", cx - 26 * ss, False), ("RIGHT", cx + 26 * ss, True)):
            fill, outline, dashed, fore_hl, lbl, lcol = foot_palette(which)
            _draw_anatomical_foot(
                draw, fx, fy, scale, is_right_foot=is_r, rotate_cw90=False,
                fill=fill, outline=outline, dashed=dashed, forefoot_highlight=fore_hl,
                label=lbl, label_color=lcol, label_font=f_foot, stroke_w=max(2, int(1.4 * ss)),
            )
        # 红色朝向箭头 ↑
        _draw_arrow(draw, cx, fy + 8 * ss, cx, my1 + 6 * ss, color="#dc2626", width=int(2.6 * ss),
                    head_len=10 * ss, head_w=6 * ss)
        draw.text((cx + 76 * ss, cy - 10 * ss), "脚尖朝墙/屏↑", fill="#dc2626", font=f_arrow, anchor="mm")
        bottom_tip = "面向长边 · 双脚分踩竖直虚线左右"

    if action_code == ACTION_HEEL_RAISE:
        bottom_tip += "（抬脚跟）"
    elif action_code == ACTION_SINGLE_LEG:
        bottom_tip = f"{'左脚支撑（实心绿）/ 抬右脚' if side == 'LEFT' else '右脚支撑（实心绿）/ 抬左脚'}"

    draw.text(((mx1 + mx2) / 2, (height - 10) * ss), bottom_tip, fill="#1976d2", font=f_tip, anchor="mm")

    result = img.resize((width, height), Image.Resampling.LANCZOS)
    _IMAGE_CACHE[cache_key] = result
    return result
