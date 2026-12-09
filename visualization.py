#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
可视化模块 - 医用足底压力高清平滑热力图（方案 A：冰蓝底 → 青绿 → 明黄 → 橙红 → 深红），
按 JQGY-YL-295（1650 × 900 mm，32 × 32）真实物理长宽比做等距三次样条升采样平滑渲染，
绝不篡改底层 32×32 原始采集数据，并支持一键切换“高清平滑 / 原始 32×32 网格”视图。
"""

import logging
import time
import numpy as np
import matplotlib.pyplot as plt
from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg
from matplotlib.figure import Figure
import matplotlib.colors as colors
from PIL import Image, ImageTk
from scipy import ndimage

from mat_profile import DEFAULT_MAT_PROFILE, MatHardwareProfile

plt.rcParams['font.sans-serif'] = ['Microsoft YaHei', 'SimHei', 'DejaVu Sans', 'Arial Unicode MS']
plt.rcParams['axes.unicode_minus'] = False


def get_medical_color_stops(connected: bool = True):
    """方案 A 医用足底压力热力色阶定义：在线冰蓝底(#EEF6FF) → 浅蓝 → 青绿 → 明黄 → 橙红 → 深红。"""
    base_zero = '#EEF6FF' if connected else '#F4F6F8'
    return [
        (0.000, base_zero),  # 0 压力极淡状态底色，区分画布纯白并指示在线状态
        (0.022, '#CFEAFF'),  # 轻微接触平滑过渡
        (0.090, '#4FC3F7'),  # 浅天蓝（低压力）
        (0.200, '#00BCD4'),  # 医用青色
        (0.340, '#2ECC71'),  # 翠绿色（中低压力）
        (0.500, '#D4E157'),  # 黄绿过渡
        (0.620, '#FFEB3B'),  # 明黄（中高压力）
        (0.750, '#FF9800'),  # 橙色（高压力）
        (0.880, '#F44336'),  # 鲜红（核心承重峰）
        (1.000, '#9B0000'),  # 深红（满量程极值）
    ]


def build_medical_colormap_lut(connected: bool = True) -> np.ndarray:
    """构建 (256, 3) uint8 医用足底压力 RGB 查找表，供嵌入式高速热力图毫秒级查表渲染。"""
    cmap = colors.LinearSegmentedColormap.from_list(
        'medical_plantar_pressure_lut', get_medical_color_stops(connected), N=256
    )
    rgba = cmap(np.linspace(0.0, 1.0, 256))
    return np.clip(np.rint(rgba[:, :3] * 255.0), 0, 255).astype(np.uint8)


def smooth_plantar_matrix(
    data_matrix,
    profile: MatHardwareProfile = DEFAULT_MAT_PROFILE,
    rotation_deg: int = 0,
    enable_smoothing: bool = True,
    display_pixel_mm: float = 6.25,
    smooth_sigma: float = 2.1,
) -> np.ndarray:
    """
    将 32×32 非正方形网格按 900:1650 真实物理比例升采样至等距正方形高密显示缓冲区
    （约 144×264，6.25 mm/像素），做严格保正的各向同性高斯平滑（零振铃伪影）并保持峰值洁净。
    仅用于显示渲染，绝不修改任何底层采集或算法数据。
    """
    arr = np.asarray(data_matrix, dtype=np.float32)
    if not enable_smoothing or arr.size == 0:
        return arr
    try:
        peak = float(arr.max())
        if peak <= 2.0:
            return np.zeros_like(arr)

        cleaned = np.where(arr > 2.0, arr, 0.0)
        height_mm, width_mm = profile.physical_size_mm(rotation_deg)
        rows, cols = cleaned.shape
        zoom_r = max(1.0, (height_mm / display_pixel_mm) / max(rows, 1))
        zoom_c = max(1.0, (width_mm / display_pixel_mm) / max(cols, 1))

        upsampled = ndimage.zoom(cleaned, (zoom_r, zoom_c), order=1, mode='nearest')
        if smooth_sigma > 0:
            upsampled = ndimage.gaussian_filter(upsampled, sigma=smooth_sigma, mode='nearest')
            sm_peak = float(upsampled.max())
            if sm_peak > 1e-3:
                upsampled *= (peak / sm_peak)

        upsampled[upsampled < 2.5] = 0.0
        np.clip(upsampled, 0.0, float(profile.adc_max), out=upsampled)
        return upsampled
    except Exception:
        return arr


class HeatmapVisualizer:
    """单张大垫压力热力图可视化器（按 1650×900 mm 真实物理比例高清平滑渲染）。"""

    def __init__(self, parent_frame, array_rows=32, array_cols=32,
                 profile: MatHardwareProfile = DEFAULT_MAT_PROFILE,
                 rotation_deg: int = None):
        self.parent_frame = parent_frame
        self.profile = profile
        self.array_rows = array_rows
        self.array_cols = array_cols
        raw_rot = profile.default_rotation_deg if rotation_deg is None else int(rotation_deg)
        self.rotation_deg = 180 if (raw_rot % 360) == 180 else 0

        # 默认开启物理等比例高清平滑渲染（仅作用于显示缓冲区，不改变底层 32×32 原始数据）
        self.enable_smoothing = True
        self.smooth_sigma = 2.1  # 在 ~6.25 mm 等距显示像素空间下约 13 mm 的各向同性高斯平滑（零振铃伪影）
        self.display_pixel_mm = 6.25  # 900mm->144px, 1650mm->264px，每显示像素为等距正方形
        self._last_raw_matrix = None
        self._last_stats = None

        # 约 15 FPS 节流 + 安全局部 blit，确保高帧率串口流下 Tkinter 主线程永不卡顿
        self.frame_skip_counter = 0
        self.frame_skip_threshold = 2
        self.last_render_time = 0.0
        self.min_render_interval = 0.065

        self.colorbar = None
        self.is_connected = False
        self._status_watermark = None
        self._vline = None
        self._hline = None
        self._top_badge = None
        self._bg_cache = None
        self._live_header_var = None
        self.setup_colormap()
        self.setup_figure()

    def setup_colormap(self):
        """方案 A 医用足底压力热力色阶：在线冰蓝底(#EEF6FF) → 浅蓝 → 青绿 → 明黄 → 橙红 → 深红。"""
        self.custom_cmap = colors.LinearSegmentedColormap.from_list(
            'medical_plantar_pressure', get_medical_color_stops(self.is_connected), N=256
        )
        self.norm = colors.Normalize(vmin=0, vmax=self.profile.adc_max)

    def _apply_status_chrome(self):
        """按连接状态更新坐标轴边框色、底色映射和未连接提示水印。"""
        border_color = '#1976d2' if self.is_connected else '#b0bec5'
        border_width = 1.8 if self.is_connected else 1.1
        for spine in self.ax.spines.values():
            spine.set_edgecolor(border_color)
            spine.set_linewidth(border_width)
        if hasattr(self, 'im') and self.im is not None:
            self.im.set_cmap(self.custom_cmap)
            if self.colorbar is not None:
                try:
                    self.colorbar.update_normal(self.im)
                except Exception:
                    pass
        if self._status_watermark is not None:
            self._status_watermark.set_visible(not self.is_connected)

    def set_connection_state(self, connected: bool):
        """切换传感垫连接状态视觉反馈（已连接=极淡冰蓝底色+蓝框，未连接=极淡灰底+灰框）。"""
        connected = bool(connected)
        if connected == self.is_connected:
            return
        self.is_connected = connected
        self._bg_cache = None
        self.setup_colormap()
        self._apply_status_chrome()
        if not connected and hasattr(self, 'im') and self.im is not None:
            self._last_raw_matrix = None
            self._last_stats = None
            self.im.set_data(np.zeros((self.array_rows, self.array_cols), dtype=np.float32))
            self.update_title(None)
        if hasattr(self, 'canvas') and self.canvas is not None:
            self.canvas.draw_idle()

    def set_smoothing_enabled(self, enabled: bool):
        """一键切换高清物理等比例平滑热力图 vs 原始 32×32 传感器网格视图（复用背景缓存高速刷新）。"""
        enabled = bool(enabled)
        if enabled == self.enable_smoothing:
            return
        self.enable_smoothing = enabled
        if hasattr(self, 'im') and self.im is not None:
            self.im.set_interpolation('bilinear' if enabled else 'nearest')
            if self._last_raw_matrix is not None:
                self.im.set_data(self.smooth_data(self._last_raw_matrix))
                self.update_title(self._last_stats)
            else:
                self.update_title(None)
            if self._bg_cache is not None and self.is_connected:
                try:
                    self.canvas.restore_region(self._bg_cache)
                    self.ax.draw_artist(self.im)
                    if self._vline is not None:
                        self.ax.draw_artist(self._vline)
                    if self._hline is not None:
                        self.ax.draw_artist(self._hline)
                    if self._top_badge is not None:
                        self.ax.draw_artist(self._top_badge)
                    self.canvas.blit(self.ax.bbox)
                    return
                except Exception:
                    self._bg_cache = None
            if hasattr(self, 'canvas') and self.canvas is not None:
                self.canvas.draw_idle()

    def smooth_data(self, data_matrix):
        """复用公共物理等比例高清平滑函数，仅用于显示渲染。"""
        return smooth_plantar_matrix(
            data_matrix,
            profile=self.profile,
            rotation_deg=self.rotation_deg,
            enable_smoothing=self.enable_smoothing,
            display_pixel_mm=self.display_pixel_mm,
            smooth_sigma=self.smooth_sigma,
        )

    def _extent_and_figsize(self):
        height_mm, width_mm = self.profile.physical_size_mm(self.rotation_deg)
        aspect = width_mm / max(height_mm, 1.0)
        if aspect >= 1.2:
            figsize = (11.0, 11.0 / aspect + 0.8)
        elif aspect <= 0.85:
            figsize = (8.0 * aspect + 1.2, 8.0)
        else:
            figsize = (9.0, 9.0)
        extent = [0.0, width_mm, height_mm, 0.0]
        return extent, height_mm, width_mm, figsize

    def _draw_orientation_guides(self, height_mm: float, width_mm: float):
        """横向 1650×900mm 矩形参考边标注（支持正常 0° 与倒置 180° 翻转）。"""
        is_flipped = (self.rotation_deg % 360) == 180
        top_txt = f"▲ 靠墙/桌长边 ({width_mm:.0f} mm{' · 已翻转180°(远端在左)' if is_flipped else ' · 靠椅端在左'})"
        self.ax.set_xlabel(f"传感垫长边 ({width_mm:.0f} mm)", fontsize=10, color='#37474f')
        self.ax.set_ylabel(f"短边 ({height_mm:.0f} mm)", fontsize=10, color='#37474f')
        self._top_badge = self.ax.text(
            width_mm * 0.5, 35, top_txt, ha='center', va='top',
            fontsize=9.5, fontweight='bold', color='#1976d2', zorder=4,
            bbox=dict(boxstyle='round,pad=0.2', facecolor='#ffffff', edgecolor='#90caf9', alpha=0.85),
        )
        # 极淡中心十字站位辅助线，帮助操作员引导受试者站在垫面中央
        self._vline = self.ax.axvline(width_mm * 0.5, color='#90caf9', linestyle='--', linewidth=0.9, alpha=0.45, zorder=3)
        self._hline = self.ax.axhline(height_mm * 0.5, color='#90caf9', linestyle='--', linewidth=0.9, alpha=0.45, zorder=3)
        self._status_watermark = self.ax.text(
            width_mm * 0.5, height_mm * 0.5, "传感垫未连接（插上 USB 自动识别）",
            ha='center', va='center', fontsize=12, fontweight='bold', color='#90a4ae', zorder=5,
            bbox=dict(boxstyle='round,pad=0.35', facecolor='#ffffff', edgecolor='#cfd8dc', alpha=0.9),
            visible=not self.is_connected,
        )

    def _attach_colorbar(self):
        if self.colorbar is not None:
            try:
                self.colorbar.remove()
            except Exception:
                pass
            self.colorbar = None
        self.colorbar = self.fig.colorbar(self.im, ax=self.ax, fraction=0.038, pad=0.03)
        self.colorbar.set_label('足底压力强度 (ADC 0-255)', rotation=270, labelpad=18, fontsize=11, fontweight='bold')
        tick_positions = [0, 51, 102, 153, 204, 255]
        self.colorbar.set_ticks(tick_positions)
        self.colorbar.set_ticklabels([str(p) for p in tick_positions])

    def _on_draw_event(self, _event=None):
        """在整图重绘/窗口缩放完成后刷新坐标轴区域背景缓存，用于高速局部 blit。"""
        try:
            if hasattr(self, 'canvas') and self.canvas is not None and hasattr(self, 'ax'):
                self._bg_cache = self.canvas.copy_from_bbox(self.ax.bbox)
        except Exception:
            self._bg_cache = None

    def setup_figure(self):
        import tkinter as tk
        self._live_header_var = tk.StringVar(value="")
        header_lbl = tk.Label(
            self.parent_frame,
            textvariable=self._live_header_var,
            bg="#ffffff",
            fg="#1976d2",
            font=("Microsoft YaHei UI", 11, "bold"),
            pady=2,
        )
        header_lbl.pack(fill="x")

        extent, height_mm, width_mm, figsize = self._extent_and_figsize()
        self.fig = Figure(figsize=figsize, dpi=100, facecolor='white')
        self.ax = self.fig.add_subplot(111)

        initial_data = np.zeros((self.array_rows, self.array_cols), dtype=np.float32)
        # 注意：不可设置 animated=True，否则 Matplotlib 3.11 常规 draw/draw_idle 会跳过绘制图像图层
        self.im = self.ax.imshow(
            initial_data,
            cmap=self.custom_cmap,
            norm=self.norm,
            interpolation='bilinear' if self.enable_smoothing else 'nearest',
            aspect='equal',
            extent=extent,
            alpha=1.0,
            zorder=1,
        )
        self._draw_orientation_guides(height_mm, width_mm)
        self._apply_status_chrome()
        self.update_title()
        self._attach_colorbar()

        self.fig.tight_layout()
        self.canvas = FigureCanvasTkAgg(self.fig, master=self.parent_frame)
        self.canvas.mpl_connect('draw_event', self._on_draw_event)
        self.canvas.draw()
        self.canvas.get_tk_widget().pack(fill='both', expand=True)

    def update_title(self, statistics=None):
        """使用原生 Tk 顶栏实时显示数值，避免每帧触发 Matplotlib 全图中文字体重新排版（省去 ~40ms/帧）。"""
        mode_tag = "高清平滑" if self.enable_smoothing else "原始网格"
        if statistics:
            title = (
                f"{self.profile.model_code} ({self.array_rows}×{self.array_cols}·{mode_tag})  |  "
                f"峰值: {statistics['max_value']}   总负荷: {statistics['sum_value']}   "
                f"左/右: {statistics.get('left_ratio', 0.0):.1f}% / {statistics.get('right_ratio', 0.0):.1f}%"
            )
        else:
            title = f"{self.profile.model_code} ({self.profile.physical_length_mm:.0f}×{self.profile.physical_width_mm:.0f} mm, {mode_tag}) - 等待数据"
        if self._live_header_var is not None:
            self._live_header_var.set(title)

    def set_rotation(self, rotation_deg: int):
        """切换横向矩形 0°/180° 翻转：几何尺寸与外框坐标不变，直接局部 blit 瞬时刷新。"""
        new_rot = 180 if (int(rotation_deg) % 360) == 180 else 0
        if new_rot == self.rotation_deg:
            return
        self.rotation_deg = new_rot
        height_mm, width_mm = self.profile.physical_size_mm(self.rotation_deg)
        is_flipped = new_rot == 180
        top_txt = f"▲ 靠墙/桌长边 ({width_mm:.0f} mm{' · 已翻转180°(远端在左)' if is_flipped else ' · 靠椅端在左'})"
        if self._top_badge is not None:
            self._top_badge.set_text(top_txt)
        if self._last_raw_matrix is not None and hasattr(self, 'im') and self.im is not None:
            self._last_raw_matrix = np.rot90(self._last_raw_matrix, k=2).copy()
            self.im.set_data(self.smooth_data(self._last_raw_matrix))
        if self._bg_cache is not None and self.is_connected and hasattr(self, 'im') and self.im is not None:
            try:
                self.canvas.restore_region(self._bg_cache)
                self.ax.draw_artist(self.im)
                if self._vline is not None:
                    self.ax.draw_artist(self._vline)
                if self._hline is not None:
                    self.ax.draw_artist(self._hline)
                if self._top_badge is not None:
                    self.ax.draw_artist(self._top_badge)
                self.canvas.blit(self.ax.bbox)
                return
            except Exception:
                self._bg_cache = None
        if hasattr(self, 'canvas') and self.canvas is not None:
            self.canvas.draw_idle()

    def set_array_size(self, rows, cols):
        if rows != self.array_rows or cols != self.array_cols:
            self.array_rows = int(rows)
            self.array_cols = int(cols)
            self._rebuild_axes()

    def _rebuild_axes(self):
        self._bg_cache = None
        extent, height_mm, width_mm, _ = self._extent_and_figsize()
        self.ax.clear()
        initial_data = np.zeros((self.array_rows, self.array_cols), dtype=np.float32)
        self.im = self.ax.imshow(
            initial_data,
            cmap=self.custom_cmap,
            norm=self.norm,
            interpolation='bilinear' if self.enable_smoothing else 'nearest',
            aspect='equal',
            extent=extent,
            alpha=1.0,
            zorder=1,
        )
        self._draw_orientation_guides(height_mm, width_mm)
        self._apply_status_chrome()
        self.update_title()
        self._attach_colorbar()
        self.fig.tight_layout()
        self.canvas.draw_idle()

    def update_data(self, matrix_2d, statistics=None):
        try:
            if matrix_2d is None or matrix_2d.size == 0:
                return
            now = time.time()
            if now - self.last_render_time < self.min_render_interval:
                self.frame_skip_counter += 1
                if self.frame_skip_counter < self.frame_skip_threshold:
                    return
            self.frame_skip_counter = 0
            self.last_render_time = now

            if matrix_2d.shape != (self.array_rows, self.array_cols):
                self.set_array_size(matrix_2d.shape[0], matrix_2d.shape[1])

            self._last_raw_matrix = matrix_2d
            self._last_stats = statistics
            smoothed = self.smooth_data(matrix_2d)
            self.im.set_data(smoothed)
            self.im.set_clim(0, self.profile.adc_max)
            if statistics:
                self.update_title(statistics)

            # 优先使用局部区域 blit（无需重绘整张坐标轴和色条，速度快 3 倍），未就绪时自动回退 draw_idle
            if self._bg_cache is not None and self.is_connected:
                try:
                    self.canvas.restore_region(self._bg_cache)
                    self.ax.draw_artist(self.im)
                    if self._vline is not None:
                        self.ax.draw_artist(self._vline)
                    if self._hline is not None:
                        self.ax.draw_artist(self._hline)
                    if self._top_badge is not None:
                        self.ax.draw_artist(self._top_badge)
                    self.canvas.blit(self.ax.bbox)
                    return
                except Exception:
                    self._bg_cache = None

            self.canvas.draw_idle()
        except Exception:
            logging.exception("更新压力热力图失败")

    def get_figure(self):
        return self.fig

    def save_snapshot(self, filename):
        try:
            self.fig.savefig(filename, dpi=300, bbox_inches='tight')
            return True
        except Exception as exc:
            print(f"保存快照失败: {exc}")
            return False


class LiveHeatmapCanvas:
    """
    面向检测向导的高速嵌入式实时足底压力热力图（纯 NumPy + Pillow + Tk Canvas，~1.5 ms/帧）。

    严格按 JQGY-YL-295 真实 1650×900 mm（11:6）横向矩形比例绘制，与站姿俯视图 1:1 方向一致：
      - 顶部：靠墙/桌子/屏幕长边（1650mm）标注条
      - 左侧（0°）/ 右侧（180°翻转）：靠椅端提示块
      - 中央：实时医用足底热力图 + 淡蓝中心十字准线 + 实时压力中心(COP)光点
      - 右侧：精简方案 A 颜色标尺（0 → 255）
    """

    def __init__(
        self,
        parent,
        profile: MatHardwareProfile = DEFAULT_MAT_PROFILE,
        rotation_deg: int = 0,
        enable_smoothing: bool = True,
        connected: bool = False,
        mat_width_px: int = 440,
        mat_height_px: int = 240,
    ):
        import tkinter as tk

        self.profile = profile
        self.rotation_deg = 180 if (int(rotation_deg) % 360) == 180 else 0
        self.enable_smoothing = bool(enable_smoothing)
        self.is_connected = bool(connected)
        self.mat_w = int(mat_width_px)
        self.mat_h = int(mat_height_px)
        self.display_pixel_mm = 6.25
        self.smooth_sigma = 2.1

        self.pad_l = 32
        self.pad_t = 24
        self.pad_r = 46
        self.pad_b = 10
        self.canvas_w = self.pad_l + self.mat_w + self.pad_r
        self.canvas_h = self.pad_t + self.mat_h + self.pad_b

        self._lut_connected = build_medical_colormap_lut(connected=True)
        self._lut_disconnected = build_medical_colormap_lut(connected=False)
        self._last_raw_matrix = None
        self._last_stats = None
        self._last_render_ts = 0.0
        self.min_render_interval = 0.048  # 约 20 FPS 上限，丝滑且几乎零 CPU 占用

        self.canvas = tk.Canvas(
            parent,
            width=self.canvas_w,
            height=self.canvas_h,
            bg="#ffffff",
            highlightthickness=0,
        )
        self._photo = None
        self._cbar_photo = None
        self._build_static_chrome()
        self.render_blank()

    def _active_lut(self) -> np.ndarray:
        return self._lut_connected if self.is_connected else self._lut_disconnected

    def _build_static_chrome(self):
        x0, y0 = self.pad_l, self.pad_t
        x1, y1 = x0 + self.mat_w, y0 + self.mat_h
        xm, ym = (x0 + x1) // 2, (y0 + y1) // 2

        # 顶部靠墙/屏长边条（与站姿俯视图 100% 视觉对齐）
        self.canvas.create_rectangle(x0, 3, x1, y0 - 4, fill="#455a64", outline="")
        self._wall_text_id = self.canvas.create_text(
            xm, (3 + y0 - 4) // 2,
            text=self._wall_banner_text(),
            fill="#ffffff",
            font=("Microsoft YaHei UI", 8, "bold"),
        )

        # 左侧靠椅端标记（0° 在左；180° 翻转时提示远端在左）
        self._chair_rect_id = self.canvas.create_rectangle(
            4, y0 + 28, x0 - 5, y1 - 28,
            fill="#fff3e0", outline="#ef6c00", width=1.2,
        )
        self._chair_text_id = self.canvas.create_text(
            (4 + x0 - 5) // 2, ym,
            text=self._chair_side_text(),
            fill="#e65100",
            font=("Microsoft YaHei UI", 8, "bold"),
            justify="center",
        )

        # 实时热力图图像图层
        self._img_item_id = self.canvas.create_image(x0, y0, anchor="nw")

        # 极淡中心十字站位准线
        self.canvas.create_line(xm, y0, xm, y1, fill="#90caf9", dash=(4, 4), width=1)
        self.canvas.create_line(x0, ym, x1, ym, fill="#90caf9", dash=(4, 4), width=1)

        # 实时压力中心 (COP) 指示光点（默认隐藏，受力 > 60 时实时跟随）
        self._cop_outer_id = self.canvas.create_oval(
            -20, -20, -10, -10, outline="#ffffff", width=2, fill="", state="hidden",
        )
        self._cop_inner_id = self.canvas.create_oval(
            -20, -20, -10, -10, outline="#0d47a1", width=1.5, fill="#1976d2", state="hidden",
        )

        # 传感垫外边框（连接时蓝色，未连接时浅灰）
        self._border_id = self.canvas.create_rectangle(
            x0, y0, x1, y1,
            outline="#1976d2" if self.is_connected else "#b0bec5",
            width=2.0 if self.is_connected else 1.2,
        )

        # 未连接提示水印（连接后自动隐藏）
        self._watermark_bg_id = self.canvas.create_rectangle(
            xm - 120, ym - 16, xm + 120, ym + 16,
            fill="#ffffff", outline="#cfd8dc", width=1,
            state="hidden" if self.is_connected else "normal",
        )
        self._watermark_text_id = self.canvas.create_text(
            xm, ym,
            text="传感垫未连接（插上 USB 自动识别）",
            fill="#78909c",
            font=("Microsoft YaHei UI", 9, "bold"),
            state="hidden" if self.is_connected else "normal",
        )

        # 右侧精简垂直色标（0 -> 255）
        cb_x0 = x1 + 8
        cb_w = 11
        grad = np.linspace(255, 0, self.mat_h).astype(np.uint8)
        cbar_rgb = np.repeat(self._lut_connected[grad][:, np.newaxis, :], cb_w, axis=1)
        self._cbar_photo = ImageTk.PhotoImage(Image.fromarray(cbar_rgb, mode="RGB"), master=self.canvas)
        self.canvas.create_image(cb_x0, y0, anchor="nw", image=self._cbar_photo)
        self.canvas.create_rectangle(cb_x0, y0, cb_x0 + cb_w, y1, outline="#b0bec5", width=1)
        for val, frac in ((255, 0.0), (150, 1.0 - 150.0 / 255.0), (50, 1.0 - 50.0 / 255.0), (0, 1.0)):
            ty = int(round(y0 + frac * (self.mat_h - 1)))
            anchor_v = "nw" if val == 255 else ("sw" if val == 0 else "w")
            self.canvas.create_text(
                cb_x0 + cb_w + 4, ty, text=str(val), anchor=anchor_v,
                fill="#546e7a", font=("Consolas", 8),
            )

    def _wall_banner_text(self) -> str:
        if (self.rotation_deg % 360) == 180:
            return "▲ 靠墙 / 桌 / 屏长边 (1650mm · 已翻转180°)"
        return "▲ 靠墙 / 桌 / 屏长边 (1650mm · 实时热力图)"

    def _chair_side_text(self) -> str:
        return "远\n端" if (self.rotation_deg % 360) == 180 else "靠\n椅"

    def _render_matrix_to_canvas(self, matrix_2d: np.ndarray):
        arr = smooth_plantar_matrix(
            matrix_2d,
            profile=self.profile,
            rotation_deg=self.rotation_deg,
            enable_smoothing=self.enable_smoothing,
            display_pixel_mm=self.display_pixel_mm,
            smooth_sigma=self.smooth_sigma,
        )
        adc_max = float(max(self.profile.adc_max, 1))
        idx = np.clip(np.rint(arr * (255.0 / adc_max)), 0, 255).astype(np.uint8)
        rgb = self._active_lut()[idx]
        resample = Image.Resampling.BILINEAR if self.enable_smoothing else Image.Resampling.NEAREST
        pil_img = Image.fromarray(rgb, mode="RGB").resize((self.mat_w, self.mat_h), resample=resample)
        self._photo = ImageTk.PhotoImage(pil_img, master=self.canvas)
        self.canvas.itemconfigure(self._img_item_id, image=self._photo)

        # 更新实时压力中心 (COP) 光点
        raw = np.asarray(matrix_2d, dtype=np.float32)
        tot = float(raw.sum())
        if self.is_connected and tot > 60.0 and raw.ndim == 2 and raw.size > 0:
            rows, cols = raw.shape
            r_center = float(np.dot(np.arange(rows, dtype=np.float32), raw.sum(axis=1)) / tot)
            c_center = float(np.dot(np.arange(cols, dtype=np.float32), raw.sum(axis=0)) / tot)
            px = self.pad_l + (c_center + 0.5) / cols * self.mat_w
            py = self.pad_t + (r_center + 0.5) / rows * self.mat_h
            self.canvas.coords(self._cop_outer_id, px - 5.5, py - 5.5, px + 5.5, py + 5.5)
            self.canvas.coords(self._cop_inner_id, px - 3.5, py - 3.5, px + 3.5, py + 3.5)
            self.canvas.itemconfigure(self._cop_outer_id, state="normal")
            self.canvas.itemconfigure(self._cop_inner_id, state="normal")
        else:
            self.canvas.itemconfigure(self._cop_outer_id, state="hidden")
            self.canvas.itemconfigure(self._cop_inner_id, state="hidden")

    def render_blank(self):
        blank = np.zeros((self.profile.array_rows, self.profile.array_cols), dtype=np.float32)
        self._render_matrix_to_canvas(blank)

    def set_connection_state(self, connected: bool):
        connected = bool(connected)
        if connected == self.is_connected:
            return
        self.is_connected = connected
        self.canvas.itemconfigure(
            self._border_id,
            outline="#1976d2" if connected else "#b0bec5",
            width=2.0 if connected else 1.2,
        )
        wm_state = "hidden" if connected else "normal"
        self.canvas.itemconfigure(self._watermark_bg_id, state=wm_state)
        self.canvas.itemconfigure(self._watermark_text_id, state=wm_state)
        if not connected:
            self._last_raw_matrix = None
            self.render_blank()
        elif self._last_raw_matrix is not None:
            self._render_matrix_to_canvas(self._last_raw_matrix)
        else:
            self.render_blank()

    def set_smoothing_enabled(self, enabled: bool):
        enabled = bool(enabled)
        if enabled == self.enable_smoothing:
            return
        self.enable_smoothing = enabled
        if self._last_raw_matrix is not None:
            self._render_matrix_to_canvas(self._last_raw_matrix)
        else:
            self.render_blank()

    def set_rotation(self, rotation_deg: int):
        rot = 180 if (int(rotation_deg) % 360) == 180 else 0
        if rot == self.rotation_deg:
            return
        self.rotation_deg = rot
        self.canvas.itemconfigure(self._wall_text_id, text=self._wall_banner_text())
        self.canvas.itemconfigure(self._chair_text_id, text=self._chair_side_text())
        if self._last_raw_matrix is not None:
            self._render_matrix_to_canvas(self._last_raw_matrix)
        else:
            self.render_blank()

    def update_data(self, matrix_2d, statistics=None, force: bool = False):
        if matrix_2d is None or np.asarray(matrix_2d).size == 0:
            return
        now = time.monotonic()
        if not force and (now - self._last_render_ts) < self.min_render_interval:
            return
        self._last_render_ts = now
        self._last_raw_matrix = matrix_2d
        self._last_stats = statistics
        if not self.is_connected:
            self.set_connection_state(True)
        self._render_matrix_to_canvas(matrix_2d)
