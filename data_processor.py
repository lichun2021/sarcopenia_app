#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
数据处理模块 - 负责单张大尺寸压力传感垫（JQGY-YL-295）的帧重映射、旋转与实时统计。
"""

from datetime import datetime
import numpy as np

from mat_profile import (
    DEFAULT_MAT_PROFILE,
    MatHardwareProfile,
    apply_mat_rotation,
    remap_jqgy_yl_295,
    transform_raw_payload,
)


class DataProcessor:
    """压力传感器数据处理器（默认按 JQGY-YL-295 三步布线重映射）。"""

    def __init__(self, array_rows=32, array_cols=32,
                 profile: MatHardwareProfile = DEFAULT_MAT_PROFILE,
                 rotation_deg: int = None):
        self.profile = profile
        self.array_rows = array_rows or profile.array_rows
        self.array_cols = array_cols or profile.array_cols
        self.total_points = self.array_rows * self.array_cols
        raw_rot = profile.default_rotation_deg if rotation_deg is None else int(rotation_deg)
        self.rotation_deg = 180 if (raw_rot % 360) == 180 else 0

    def set_array_size(self, rows, cols):
        """设置阵列大小。"""
        self.array_rows = int(rows)
        self.array_cols = int(cols)
        self.total_points = self.array_rows * self.array_cols

    def set_profile(self, profile: MatHardwareProfile, rotation_deg: int = None):
        """切换硬件规格配置。"""
        self.profile = profile
        self.set_array_size(profile.array_rows, profile.array_cols)
        if rotation_deg is not None:
            self.rotation_deg = 180 if (int(rotation_deg) % 360) == 180 else 0

    def set_rotation(self, rotation_deg: int):
        """更新横向矩形传感垫的翻转方向（仅支持 0° 正常 / 180° 倒置翻转，严禁 90° 破坏矩形长宽）。"""
        rot = int(rotation_deg) % 360
        if rot not in (0, 180):
            raise ValueError(f"横向矩形传感垫仅支持 0° 或 180° 翻转，实际 {rotation_deg}")
        self.rotation_deg = rot

    def prepare_data(self, raw_data):
        """将原始数据统一转为对应位宽的 1D numpy 数组并校验长度。"""
        dtype = np.uint16 if self.profile.sample_dtype == "uint16" else np.uint8
        if isinstance(raw_data, (bytes, bytearray)):
            data_array = np.frombuffer(raw_data, dtype=dtype)
        elif isinstance(raw_data, list):
            data_array = np.asarray(raw_data, dtype=dtype)
        elif isinstance(raw_data, str):
            raise ValueError(f"不能处理字符串类型的数据: {raw_data[:50]}...")
        else:
            data_array = np.asarray(raw_data, dtype=dtype)

        data_len = data_array.size
        if data_len < self.total_points:
            return np.resize(data_array, self.total_points), f"Padded ({data_len}->{self.total_points})"
        if data_len > self.total_points:
            return data_array[:self.total_points], f"Trimmed ({data_len}->{self.total_points})"
        return data_array, "Perfect match"

    def jqbed_transform(self, data_array):
        """
        JQGY-YL-295 三步布线重映射（兼容原有方法名）：
          1. 前 15 行对称翻转
          2. 行块重排（1-15 移至末尾）
          3. 每行左右镜像翻转
        返回展平的一维 uint8 数组。
        """
        return remap_jqgy_yl_295(data_array).ravel()

    def process_frame_data(self, frame_data_dict, enable_jq_transform=True):
        """处理一帧压力数据并返回重映射+旋转后的 2D 矩阵及实时统计。"""
        try:
            raw_data = frame_data_dict['data']
            if isinstance(raw_data, str):
                raw_data = raw_data.encode('latin-1')
            elif not isinstance(raw_data, (bytes, bytearray, list, np.ndarray)):
                raise ValueError(f"不支持的数据类型: {type(raw_data)}")

            prepared_data, prep_msg = self.prepare_data(raw_data)

            if enable_jq_transform and self.array_rows == self.profile.array_rows and self.array_cols == self.profile.array_cols:
                matrix_2d = transform_raw_payload(prepared_data, self.profile, rotation_deg=self.rotation_deg)
                jq_applied = True
            else:
                matrix_2d = apply_mat_rotation(
                    prepared_data.reshape(self.array_rows, self.array_cols),
                    rotation_deg=self.rotation_deg,
                )
                jq_applied = False

            stats = self.calculate_statistics(matrix_2d)
            return {
                'original_frame': frame_data_dict,
                'matrix_2d': matrix_2d,
                'transformed_data': matrix_2d.ravel(),
                'preparation_msg': prep_msg,
                'statistics': stats,
                'processing_timestamp': datetime.now().strftime("%H:%M:%S.%f")[:-3],
                'array_size': f"{matrix_2d.shape[0]}x{matrix_2d.shape[1]}",
                'rotation_deg': self.rotation_deg,
                'jq_transform_applied': jq_applied,
            }
        except Exception as exc:
            return {'error': str(exc), 'original_frame': frame_data_dict}

    def calculate_statistics(self, matrix_2d):
        """计算单帧统计指标（含基于横向默认摆位的前半/后半与上下侧负荷分布）。"""
        arr = np.asarray(matrix_2d)
        sum_val = int(np.sum(arr))
        nonzero = int(np.count_nonzero(arr > 2))
        # 在横向标准摆位（人背对左椅面向右侧短边）下：上半区(row<mid)为左脚侧，下半区(row>=mid)为右脚侧
        mid_row = arr.shape[0] // 2
        top_sum = float(np.sum(arr[:mid_row, :]))
        bottom_sum = float(np.sum(arr[mid_row:, :]))
        if sum_val > 0:
            left_ratio = round(top_sum / sum_val * 100.0, 1)
            right_ratio = round(bottom_sum / sum_val * 100.0, 1)
        else:
            left_ratio = 0.0
            right_ratio = 0.0
        return {
            'max_value': int(np.max(arr)) if arr.size else 0,
            'min_value': int(np.min(arr)) if arr.size else 0,
            'mean_value': float(np.mean(arr)) if arr.size else 0.0,
            'std_value': float(np.std(arr)) if arr.size else 0.0,
            'sum_value': sum_val,
            'nonzero_count': nonzero,
            'contact_area': nonzero,
            'total_points': int(arr.size),
            'left_ratio': left_ratio,
            'right_ratio': right_ratio,
        }

    def get_array_info(self):
        return {
            'rows': self.array_rows,
            'cols': self.array_cols,
            'total_points': self.total_points,
            'rotation_deg': self.rotation_deg,
            'spec_id': self.profile.spec_id,
        }
