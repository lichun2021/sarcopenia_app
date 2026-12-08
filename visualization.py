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
from scipy import ndimage

from mat_profile import DEFAULT_MAT_PROFILE, MatHardwareProfile

plt.rcParams['font.sans-serif'] = ['Microsoft YaHei', 'SimHei', 'DejaVu Sans', 'Arial Unicode MS']
plt.rcParams['axes.unicode_minus'] = False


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
        base_zero = '#EEF6FF' if self.is_connected else '#F4F6F8'
        color_stops = [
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
        self.custom_cmap = colors.LinearSegmentedColormap.from_list('medical_plantar_pressure', color_stops, N=256)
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
        """
        将 32×32 非正方形网格按 900:1650 真实物理比例升采样至等距正方形高密显示缓冲区
        （约 144×264，6.25 mm/像素），做轻量物理各向同性平滑并保持峰值与底噪洁净。
        仅用于热力图显示，不影响任何采集存盘或算法指标计算。
        """
        arr = np.asarray(data_matrix, dtype=np.float32)
        if not self.enable_smoothing or arr.size == 0:
            return arr
        try:
            peak = float(arr.max())
            if peak <= 2.0:
                return np.zeros_like(arr)

            # 滤除极微弱底噪，保证未踩区域保持纯净冰蓝底色
            cleaned = np.where(arr > 2.0, arr, 0.0)
            height_mm, width_mm = self.profile.physical_size_mm(self.rotation_deg)
            rows, cols = cleaned.shape
            zoom_r = max(1.0, (height_mm / self.display_pixel_mm) / max(rows, 1))
            zoom_c = max(1.0, (width_mm / self.display_pixel_mm) / max(cols, 1))

            # 严格保正物理等比例升采样（order=1 零振铃/无虚假鬼影点）+ 等距高斯平滑抹平长方形格线
            upsampled = ndimage.zoom(cleaned, (zoom_r, zoom_c), order=1, mode='nearest')
            if self.smooth_sigma > 0:
                upsampled = ndimage.gaussian_filter(upsampled, sigma=self.smooth_sigma, mode='nearest')
                # 保峰补偿：保持峰值颜色与真实 ADC 峰值对齐，避免平滑压低色彩饱和度
                sm_peak = float(upsampled.max())
                if sm_peak > 1e-3:
                    upsampled *= (peak / sm_peak)

            # 清除极低拖尾，使脚印外轮廓利落干净
            upsampled[upsampled < 2.5] = 0.0
            np.clip(upsampled, 0.0, float(self.profile.adc_max), out=upsampled)
            return upsampled
        except Exception:
            return arr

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
