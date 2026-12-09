#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
单张大尺寸柔性纤维足底压力传感垫硬件规格抽象、布线重映射与方向自检模块。

默认内置规格：JQGY-YL-295（1024 步道，1650 × 900 mm，32 × 32，单串口 1Mbps / 45Hz）。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import math
import queue
import threading
import time
from typing import Callable, Dict, List, Optional, Sequence, Tuple

import numpy as np


# 统一站立朝向常量（相对横向摆放的传感垫：长边 1650mm 在水平列方向、顶边靠墙、左侧放靠椅）
FACING_AWAY_CHAIR = "FACING_AWAY_CHAIR"  # 面向短边（背靠左侧椅子，静立称重 / 坐站 / 单腿 / 无扶或单手扶踏步）
FACING_WALL = "FACING_WALL"              # 面向长边墙壁（提踵 / 双手扶踏步）


@dataclass(frozen=True)
class MatHardwareProfile:
    """单张传感垫硬件规格描述（可插拔替换）。"""
    spec_id: str
    display_name: str
    model_code: str
    physical_length_mm: float
    physical_width_mm: float
    array_rows: int
    array_cols: int
    com_ports: int = 1
    baudrate: int = 1_000_000
    expected_fps: float = 45.0
    frame_header: bytes = bytes([0xAA, 0x55, 0x03, 0x99])
    sample_dtype: str = "uint8"
    transform_mode: str = "jqgy_yl_295_3step"
    long_edge_axis: str = "rows"  # 原始硬件重映射后哪一维是 1650mm 长边；驱动层自动对齐到横向 1650×900mm
    default_rotation_deg: int = 0  # 横向矩形仅支持 0°(正常) 与 180°(倒置翻转)
    adc_max: int = 255
    calibration_label: str = "相对负荷（ADC 0-255，未加载厂家标定曲线）"
    calibration_fn: Optional[Callable[[np.ndarray], np.ndarray]] = None

    @property
    def total_points(self) -> int:
        return self.array_rows * self.array_cols

    @property
    def bytes_per_cell(self) -> int:
        return 2 if self.sample_dtype == "uint16" else 1

    @property
    def expected_payload_bytes(self) -> int:
        return self.total_points * self.bytes_per_cell

    @property
    def frame_total_bytes(self) -> int:
        return len(self.frame_header) + self.expected_payload_bytes

    @property
    def array_size_str(self) -> str:
        return f"{self.array_rows}x{self.array_cols}"

    def cell_pitches_mm(self, rotation_deg: int = 0) -> Tuple[float, float]:
        """
        返回对齐到横向标准视图（1650×900mm，仅支持 0°/180° 翻转）后的 (row_pitch_mm, col_pitch_mm)。
        横向视图始终为：行向 = 900mm 短边 (28.125 mm/格)，列向 = 1650mm 长边 (51.5625 mm/格)。
        """
        return self.physical_width_mm / self.array_rows, self.physical_length_mm / self.array_cols

    def physical_size_mm(self, rotation_deg: int = 0) -> Tuple[float, float]:
        """横向标准视图始终保持 (height_mm=900.0, width_mm=1650.0) 矩形比例。"""
        return self.physical_width_mm, self.physical_length_mm


# 规格书确认的默认单张大垫规格（实测 32 行 = 1650mm 长边，32 列 = 900mm 宽边）
DEFAULT_MAT_PROFILE = MatHardwareProfile(
    spec_id="jqgy_yl_295",
    display_name="1024 步道传感垫 (JQGY-YL-295, 1650×900mm)",
    model_code="JQGY-YL-295",
    physical_length_mm=1650.0,
    physical_width_mm=900.0,
    array_rows=32,
    array_cols=32,
    com_ports=1,
    baudrate=1_000_000,
    expected_fps=45.0,
    frame_header=bytes([0xAA, 0x55, 0x03, 0x99]),
    sample_dtype="uint8",
    transform_mode="jqgy_yl_295_3step",
    long_edge_axis="rows",
    default_rotation_deg=0,
)

# 已注册硬件规格表（后续如有新规格在此注册即可无缝切换）
MAT_PROFILES: Dict[str, MatHardwareProfile] = {
    DEFAULT_MAT_PROFILE.spec_id: DEFAULT_MAT_PROFILE,
}


def get_mat_profile(spec_id: Optional[str] = None) -> MatHardwareProfile:
    if not spec_id:
        return DEFAULT_MAT_PROFILE
    return MAT_PROFILES.get(spec_id, DEFAULT_MAT_PROFILE)


def remap_jqgy_yl_295(raw_data) -> np.ndarray:
    """
    严格按产品规格书（JQGY-YL-295，2.2 节）执行 1024 字节三步布线重映射，返回 32×32 uint8 矩阵：
      步骤 1：前 15 行对称翻转（第 i 行 <-> 第 14-i 行，i = 0..7）
      步骤 2：行块重排 — 将原第 1~15 行移至末尾（1-15-16-32 -> 16-32-1-15）
      步骤 3：左右翻转（每行列序镜像，第 j 列 <-> 第 31-j 列，j = 0..15）
    """
    if isinstance(raw_data, (bytes, bytearray)):
        arr = np.frombuffer(raw_data, dtype=np.uint8)
    else:
        arr = np.asarray(raw_data, dtype=np.uint8)
    if arr.size != 1024:
        raise ValueError(f"JQGY-YL-295 载荷长度必须为 1024 字节，实际 {arr.size}")
    ws = arr.reshape(32, 32).copy()
    # 步骤 1：前 15 行对称翻转
    ws[:15] = ws[14::-1]
    # 步骤 2：行块重排，前 15 行移至末尾
    ws = np.vstack((ws[15:], ws[:15]))
    # 步骤 3：左右镜像翻转
    ws = ws[:, ::-1].copy()
    return ws


def inverse_remap_jqgy_yl_295(spatial_2d: np.ndarray) -> bytes:
    """三步布线重映射的严格逆变换（用于模拟传感垫发射真实协议帧与单元测试）。"""
    ws = np.asarray(spatial_2d, dtype=np.uint8)
    if ws.shape != (32, 32):
        raise ValueError(f"空间矩阵必须为 (32, 32)，实际 {ws.shape}")
    # 逆步骤 3：左右翻转
    ws = ws[:, ::-1]
    # 逆步骤 2：末尾 15 行移回前 15 行
    ws = np.vstack((ws[17:], ws[:17]))
    # 逆步骤 1：前 15 行对称翻转
    ws = ws.copy()
    ws[:15] = ws[14::-1]
    return ws.ravel().tobytes()


def transform_raw_payload(raw_data, profile: MatHardwareProfile = DEFAULT_MAT_PROFILE,
                          rotation_deg: int = 0) -> np.ndarray:
    """将原始串口载荷转为重映射并按用户配置旋转后的二维矩阵。"""
    dtype = np.uint16 if profile.sample_dtype == "uint16" else np.uint8
    if isinstance(raw_data, (bytes, bytearray)):
        arr = np.frombuffer(raw_data, dtype=dtype)
    else:
        arr = np.asarray(raw_data, dtype=dtype)
    if arr.size != profile.total_points:
        raise ValueError(f"帧点数不匹配：期望 {profile.total_points}，实际 {arr.size}")

    if profile.transform_mode == "jqgy_yl_295_3step":
        matrix = remap_jqgy_yl_295(arr)
    elif profile.transform_mode == "jq_32x32_legacy":
        ws = arr.reshape(32, 32).copy()
        ws[:15] = ws[14::-1]
        matrix = np.vstack((ws[15:], ws[:15]))
    else:
        matrix = arr.reshape(profile.array_rows, profile.array_cols).copy()

    # 若硬件原始阵列以行方向为 1650mm 长边，驱动层直接归一化为横向(32行=900mm, 32列=1650mm)标准矩形
    if profile.long_edge_axis == "rows":
        matrix = np.rot90(matrix, k=-1).copy()

    # 矩形垫仅支持 0°(正常) 与 180°(首尾倒置翻转)，严禁 90° 破坏矩形长宽
    flip = 180 if (int(rotation_deg) % 360) == 180 else 0
    return apply_mat_rotation(matrix, flip)


def apply_mat_rotation(matrix_2d: np.ndarray, rotation_deg: int = 0) -> np.ndarray:
    """旋转二维传感垫矩阵（对外矩形翻转仅使用 0° 与 180°）。"""
    rot = int(rotation_deg) % 360
    if rot == 0:
        return matrix_2d
    if rot not in (90, 180, 270):
        raise ValueError(f"仅支持 0/90/180/270 度旋转，实际 {rotation_deg}")
    return np.rot90(matrix_2d, k=-(rot // 90)).copy()


def orient_to_body_frame(matrix_2d: np.ndarray, facing: str,
                         profile: MatHardwareProfile = DEFAULT_MAT_PROFILE,
                         mat_rotation_deg: Optional[int] = None) -> Tuple[np.ndarray, float, float]:
    """
    将已按 mat_rotation_deg 旋转后的传感垫矩阵转换到“人体规范坐标系”：
      - row=0（上）= 脚尖前向，row=H-1（下）= 足跟后向
      - col=0（左）= 受试者左脚，col=W-1（右）= 受试者右脚
    自动适配当前矩阵是横向（cols=1650mm, rows=900mm）还是竖向（rows=1650mm, cols=900mm）。
    返回：(body_matrix, forward_pitch_mm, lr_pitch_mm)。
    """
    rot = profile.default_rotation_deg if mat_rotation_deg is None else int(mat_rotation_deg) % 360
    row_pitch_mm, col_pitch_mm = profile.cell_pitches_mm(rot)
    is_landscape = col_pitch_mm >= row_pitch_mm

    if facing == FACING_WALL:
        # 面对 1650mm 长边：横放时已在人体坐标系；竖放时需逆时针转 90° 使长边处于左右轴
        if is_landscape:
            return matrix_2d, row_pitch_mm, col_pitch_mm
        return np.rot90(matrix_2d, k=1), col_pitch_mm, row_pitch_mm
    if facing == FACING_AWAY_CHAIR:
        # 面对 900mm 短边（沿 1650mm 长边站立）：横放时逆时针转 90°；竖放时已在人体坐标系
        if is_landscape:
            return np.rot90(matrix_2d, k=1), col_pitch_mm, row_pitch_mm
        return matrix_2d, row_pitch_mm, col_pitch_mm
    raise ValueError(f"不支持的站立朝向: {facing}")


@dataclass(frozen=True)
class OrientationCheckResult:
    """双足物理轴向方向自检结果。"""
    checked: bool
    is_mismatch: bool
    angle_error_deg: float
    foot_distance_mm: float
    measured_axis: str        # "cols" | "rows" | "unknown"
    expected_axis: str        # "cols" | "rows"
    suggested_rotation_delta: int
    message: str


def _split_two_feet_centroids(mean_mat: np.ndarray, row_pitch_mm: float, col_pitch_mm: float,
                              noise_threshold: float = 4.0) -> Optional[Tuple[Tuple[float, float], Tuple[float, float], float]]:
    """
    在平均压力矩阵中识别双足质心（物理毫米坐标）。
    通过主方差方向 1D 投影寻找双峰/K-means 2-cluster 划分，抗噪声且不依赖 scipy 即可运行。
    返回：((r1_mm, c1_mm), (r2_mm, c2_mm), balance_ratio) 或 None。
    """
    rows, cols = np.nonzero(mean_mat > noise_threshold)
    if rows.size < 4:
        return None
    weights = mean_mat[rows, cols].astype(np.float64)
    total_w = float(weights.sum())
    if total_w <= 0:
        return None

    pts = np.column_stack((rows * row_pitch_mm, cols * col_pitch_mm))
    mean_pt = np.average(pts, axis=0, weights=weights)
    centered = pts - mean_pt
    cov = (centered.T * weights) @ centered / total_w
    eigvals, eigvecs = np.linalg.eigh(cov)
    principal = eigvecs[:, int(np.argmax(eigvals))]

    # 沿主轴初始化两个聚类中心并做 8 轮加权 K-means
    proj = centered @ principal
    c1 = pts[int(np.argmin(proj))].copy()
    c2 = pts[int(np.argmax(proj))].copy()
    for _ in range(8):
        d1 = np.sum((pts - c1) ** 2, axis=1)
        d2 = np.sum((pts - c2) ** 2, axis=1)
        mask1 = d1 <= d2
        mask2 = ~mask1
        if not np.any(mask1) or not np.any(mask2):
            return None
        w1 = weights[mask1]
        w2 = weights[mask2]
        c1 = np.average(pts[mask1], axis=0, weights=w1)
        c2 = np.average(pts[mask2], axis=0, weights=w2)

    w1_sum = float(weights[mask1].sum())
    w2_sum = float(weights[mask2].sum())
    balance = min(w1_sum, w2_sum) / total_w
    return (float(c1[0]), float(c1[1])), (float(c2[0]), float(c2[1])), balance


def detect_orientation_mismatch(
    frames_2d: Sequence[np.ndarray],
    expected_facing: str,
    profile: MatHardwareProfile = DEFAULT_MAT_PROFILE,
    mat_rotation_deg: Optional[int] = None,
    noise_threshold: float = 4.0,
) -> OrientationCheckResult:
    """
    利用双足站立时两脚质心连线的物理方向，自动检测传感垫摆放或受试者站立朝向是否旋转偏差约 90°。
    - expected_facing == FACING_AWAY_CHAIR（面朝短边）：双脚应沿短边（900mm 轴）左右分开
    - expected_facing == FACING_WALL（面朝长边墙）：双脚应沿长边（1650mm 轴）左右分开
    """
    rot = profile.default_rotation_deg if mat_rotation_deg is None else int(mat_rotation_deg) % 360
    row_pitch_mm, col_pitch_mm = profile.cell_pitches_mm(rot)
    long_axis = "cols" if col_pitch_mm >= row_pitch_mm else "rows"
    short_axis = "rows" if long_axis == "cols" else "cols"
    expected_axis = long_axis if expected_facing == FACING_WALL else short_axis
    if not frames_2d:
        return OrientationCheckResult(False, False, 0.0, 0.0, "unknown", expected_axis, 0, "暂无有效帧")

    stack = np.asarray(frames_2d, dtype=np.float64)
    loads = stack.sum(axis=(1, 2))
    active = stack[loads > noise_threshold * 10]
    if active.shape[0] < 3:
        return OrientationCheckResult(False, False, 0.0, 0.0, "unknown", expected_axis, 0, "有效压力帧不足")

    mean_mat = active.mean(axis=0)
    split = _split_two_feet_centroids(mean_mat, row_pitch_mm, col_pitch_mm, noise_threshold=noise_threshold)
    if split is None:
        return OrientationCheckResult(False, False, 0.0, 0.0, "unknown", expected_axis, 0, "未识别到清晰双足印")

    (r1, c1), (r2, c2), balance = split
    dr = abs(r2 - r1)
    dc = abs(c2 - c1)
    dist = math.hypot(dr, dc)

    # 双脚间距须处于合理站立步宽范围，且非单腿站立（较轻脚至少占 20% 负荷）
    if dist < 110.0 or dist > 680.0 or balance < 0.20:
        return OrientationCheckResult(
            False, False, 0.0, dist, "unknown", expected_axis, 0,
            "非典型双足并立姿态，跳过方向校验"
        )

    measured_axis = "cols" if dc >= dr else "rows"
    if expected_axis == "rows":
        # 期望向量沿 row 轴（dr 大、dc 小）
        angle_err = math.degrees(math.atan2(dc, max(dr, 1e-6)))
    else:
        # 期望向量沿 col 轴（dc 大、dr 小）
        angle_err = math.degrees(math.atan2(dr, max(dc, 1e-6)))

    is_mismatch = angle_err >= 55.0
    if is_mismatch:
        expected_desc = "面向长边靠墙站立" if expected_facing == FACING_WALL else "面向短边（背对椅子）站立"
        msg = (
            f"检测到双脚连线方向与预期偏差 {angle_err:.0f}°（双足间距约 {dist:.0f} mm）。\n"
            f"当前动作要求【{expected_desc}】，请核对受试者站立朝向是否正确（面向短边或长边墙壁）。"
        )
        return OrientationCheckResult(True, True, angle_err, dist, measured_axis, expected_axis, 0, msg)

    return OrientationCheckResult(True, False, angle_err, dist, measured_axis, expected_axis, 0, "站立方向与传感垫设定一致")


def synthesize_foot_frame(
    left_heel: float,
    left_fore: float,
    right_heel: float,
    right_fore: float,
    facing: str = FACING_AWAY_CHAIR,
    noise_level: float = 0.0,
    rng: Optional[np.random.Generator] = None,
    cop_shift: Tuple[float, float] = (0.0, 0.0),
) -> np.ndarray:
    """
    合成一帧符合 JQGY-YL-295（32×32，1650×900mm）物理几何特征的足底压力空间矩阵（uint8）。
    先在人体规范坐标系绘制左/右足前掌与足跟高斯压力斑块，再变换回标准横向传感垫视图。
    """
    body = np.zeros((32, 32), dtype=np.float64)
    rr, cc = np.mgrid[0:32, 0:32]
    dr, dc = cop_shift

    def add_blob(r0: float, c0: float, sr: float, sc: float, amp: float):
        if amp <= 0.0:
            return
        body[:] += amp * np.exp(-0.5 * (((rr - (r0 + dr)) / sr) ** 2 + ((cc - (c0 + dc)) / sc) ** 2))

    # 人体规范坐标系：上(r小)=脚尖前掌，下(r大)=足跟；左(c小)=左脚，右(c大)=右脚
    if facing == FACING_AWAY_CHAIR:
        # 前后轴=长边(51.56mm/格)，足长约5格；左右轴=短边(28.13mm/格)，步宽约10格
        add_blob(13.0, 11.0, 1.2, 1.3, left_fore)
        add_blob(17.5, 11.0, 1.1, 1.2, left_heel)
        add_blob(13.0, 21.0, 1.2, 1.3, right_fore)
        add_blob(17.5, 21.0, 1.1, 1.2, right_heel)
    else:
        # FACING_WALL：前后轴=短边(28.13mm/格)，足长约9格；左右轴=长边(51.56mm/格)，步宽约6格
        add_blob(11.5, 13.0, 1.8, 0.9, left_fore)
        add_blob(19.5, 13.0, 1.6, 0.85, left_heel)
        add_blob(11.5, 19.0, 1.8, 0.9, right_fore)
        add_blob(19.5, 19.0, 1.6, 0.85, right_heel)

    if noise_level > 0.0:
        gen = rng or np.random.default_rng(0)
        body += gen.uniform(0.0, noise_level, size=body.shape)

    clipped = np.clip(np.rint(body), 0, 255).astype(np.uint8)
    if facing == FACING_WALL:
        return clipped
    # FACING_AWAY_CHAIR 的 body frame 是逆时针转 90° 得到的，故逆变换顺时针转 90°
    return np.rot90(clipped, k=-1).copy()


class SimulatedMatInterface:
    """
    内置模拟 JQGY-YL-295 单张大垫采集接口（45 Hz）。
    发射经过 inverse_remap_jqgy_yl_295 编码的原始 1024 字节协议帧，
    使上层 DataProcessor / StepRecorder / UI 走完全相同的真实解包路径。
    """

    def __init__(self, profile: MatHardwareProfile = DEFAULT_MAT_PROFILE):
        self.profile = profile
        self.is_running = False
        self.connection_generation = 0
        self.frame_count = 0
        self.last_error = None
        self.pair_dropped = {}
        self.data_queue: queue.Queue = queue.Queue()
        self._stopped = threading.Event()
        self._listener_lock = threading.Lock()
        self._frame_listener = None
        self._thread: Optional[threading.Thread] = None
        self._mode_lock = threading.Lock()
        self._sim_mode = "QUIET_STAND"
        self._sim_side = "LEFT"
        self._sim_facing = FACING_AWAY_CHAIR
        self._sim_start = time.monotonic()

    def set_simulation_mode(self, action_code: str, side: str = "BOTH", facing: str = FACING_AWAY_CHAIR):
        with self._mode_lock:
            self._sim_mode = action_code
            self._sim_side = side
            self._sim_facing = facing
            self._sim_start = time.monotonic()

    def set_frame_listener(self, callback):
        with self._listener_lock:
            self._frame_listener = callback

    def connect(self, port_name: str = "SIM_MAT") -> bool:
        if self.is_connected():
            return True
        self.disconnect()
        self.connection_generation += 1
        self._stopped.clear()
        self.is_running = True
        self._sim_start = time.monotonic()
        self._thread = threading.Thread(target=self._loop, name="sim-jqgy-yl-295", daemon=True)
        self._thread.start()
        return True

    def disconnect(self):
        self.is_running = False
        self._stopped.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=2.0)
        self._thread = None
        self.data_queue = queue.Queue()

    def is_connected(self) -> bool:
        return self.is_running and not self._stopped.is_set()

    def get_current_port(self) -> Optional[str]:
        return "SIM_MAT" if self.is_connected() else None

    def get_data(self, timeout: float = 0.0):
        try:
            return self.data_queue.get_nowait()
        except queue.Empty:
            return None

    def get_multiple_data(self, max_count: int = 5):
        out = []
        try:
            for _ in range(max_count):
                out.append(self.data_queue.get_nowait())
        except queue.Empty:
            pass
        return out

    def get_frame_count(self) -> int:
        return self.frame_count

    def _generate_spatial_frame(self, elapsed: float, mode: str, side: str, facing: str,
                                rng: np.random.Generator) -> np.ndarray:
        if mode == "SIT_TO_STAND":
            # 2.2s 一个完整坐站周期（5次约 11s），负荷从 20% 跃升至 100%
            phase = (elapsed % 2.2) / 2.2
            level = 0.20 + 0.80 * (0.5 - 0.5 * math.cos(2.0 * math.pi * phase))
            return synthesize_foot_frame(
                95 * level, 105 * level, 90 * level, 100 * level,
                facing=facing, noise_level=1.2, rng=rng,
            )
        if mode == "HEEL_RAISE":
            # 2.4s 一次提踵，足跟降至 0、前掌升至全负荷
            phase = (elapsed % 2.4) / 2.4
            lift = max(0.0, math.sin(math.pi * phase)) ** 1.5
            heel = 95.0 * max(0.0, 1.0 - 1.25 * lift)
            fore = 100.0 + 95.0 * min(1.0, lift)
            return synthesize_foot_frame(
                heel, fore, heel * 0.96, fore * 0.96,
                facing=FACING_WALL, noise_level=1.2, rng=rng,
            )
        if mode == "SINGLE_LEG":
            # 0.8s 双足准备，随后单腿支撑 8.5s，再落地
            if elapsed < 0.8 or elapsed > 9.3:
                return synthesize_foot_frame(95, 100, 95, 100, facing=facing, noise_level=1.2, rng=rng)
            if side == "LEFT":
                return synthesize_foot_frame(175, 190, 0, 0, facing=facing, noise_level=1.2, rng=rng)
            return synthesize_foot_frame(0, 0, 175, 190, facing=facing, noise_level=1.2, rng=rng)
        if mode == "STEPPING":
            # 约 100 步/分（1.2s 左右一个双步周期，含 ~22% 双支撑相）
            cycle = (elapsed % 1.2) / 1.2
            left_on = cycle < 0.61
            right_on = cycle >= 0.50 or cycle < 0.11
            if left_on and right_on:
                return synthesize_foot_frame(90, 95, 90, 95, facing=facing, noise_level=1.2, rng=rng)
            if left_on:
                return synthesize_foot_frame(165, 180, 0, 0, facing=facing, noise_level=1.2, rng=rng)
            return synthesize_foot_frame(0, 0, 165, 180, facing=facing, noise_level=1.2, rng=rng)
        # QUIET_STAND 默认安静双足站立
        return synthesize_foot_frame(95, 100, 93, 98, facing=facing, noise_level=1.2, rng=rng)

    def _loop(self):
        rng = np.random.default_rng(42)
        interval = 1.0 / self.profile.expected_fps
        next_tick = time.monotonic()
        while not self._stopped.is_set():
            now = time.monotonic()
            with self._mode_lock:
                mode, side, facing, start_t = self._sim_mode, self._sim_side, self._sim_facing, self._sim_start
            spatial = self._generate_spatial_frame(now - start_t, mode, side, facing, rng)
            # spatial 为横向(cols=1650, rows=900)标准视图；逆转换回硬件原始轴向(rows=1650, cols=900)后再做逆重映射
            hw_spatial = np.rot90(spatial, k=1).copy() if self.profile.long_edge_axis == "rows" else spatial
            raw_payload = inverse_remap_jqgy_yl_295(hw_spatial)
            self.frame_count += 1
            frame = {
                "data": raw_payload,
                "data_length": len(raw_payload),
                "frame_number": self.frame_count,
                "timestamp": datetime.now().strftime("%H:%M:%S.%f")[:-3],
                "captured_monotonic": now,
                "connection_generation": self.connection_generation,
            }
            with self._listener_lock:
                listener = self._frame_listener
            if listener is not None:
                try:
                    listener(frame)
                except Exception:
                    pass
            try:
                self.data_queue.put_nowait(frame)
            except queue.Full:
                pass
            next_tick += interval
            wait = next_tick - time.monotonic()
            if wait > 0:
                self._stopped.wait(wait)
            else:
                next_tick = time.monotonic()


def upsample_and_gaussian_smooth_2d(
    matrix: np.ndarray,
    zoom_r: float,
    zoom_c: float,
    sigma: float = 2.0,
) -> np.ndarray:
    """
    纯 NumPy 双线性升采样 + 可分离各向同性高斯平滑（零 scipy 依赖，严格保正无振铃）。
    用于热力图按 1650×900 mm 物理比例高密平滑显示，不修改任何底层采集数据。
    """
    arr = np.asarray(matrix, dtype=np.float32)
    if arr.ndim != 2 or arr.size == 0:
        return arr

    in_h, in_w = arr.shape
    out_h = max(1, int(round(in_h * max(float(zoom_r), 1.0))))
    out_w = max(1, int(round(in_w * max(float(zoom_c), 1.0))))

    if out_h != in_h or out_w != in_w:
        r_coords = np.linspace(0.0, max(in_h - 1, 0), out_h, dtype=np.float32)
        c_coords = np.linspace(0.0, max(in_w - 1, 0), out_w, dtype=np.float32)
        r0 = np.floor(r_coords).astype(np.intp)
        c0 = np.floor(c_coords).astype(np.intp)
        r1 = np.minimum(r0 + 1, in_h - 1)
        c1 = np.minimum(c0 + 1, in_w - 1)
        dr = (r_coords - r0)[:, None]
        dc = (c_coords - c0)[None, :]

        top = arr[r0[:, None], c0[None, :]] * (1.0 - dc) + arr[r0[:, None], c1[None, :]] * dc
        bot = arr[r1[:, None], c0[None, :]] * (1.0 - dc) + arr[r1[:, None], c1[None, :]] * dc
        up = (top * (1.0 - dr) + bot * dr).astype(np.float32, copy=False)
    else:
        up = arr.copy()

    sig = float(sigma)
    if sig > 0.0 and up.shape[0] > 1 and up.shape[1] > 1:
        radius = max(1, int(round(3.0 * sig)))
        x = np.arange(-radius, radius + 1, dtype=np.float32)
        kernel = np.exp(-0.5 * (x / sig) ** 2).astype(np.float32)
        kernel /= float(kernel.sum())

        pad0 = np.pad(up, ((radius, radius), (0, 0)), mode="edge")
        win0 = np.lib.stride_tricks.sliding_window_view(pad0, 2 * radius + 1, axis=0)
        up = np.tensordot(win0, kernel, axes=([-1], [0])).astype(np.float32, copy=False)

        pad1 = np.pad(up, ((0, 0), (radius, radius)), mode="edge")
        win1 = np.lib.stride_tricks.sliding_window_view(pad1, 2 * radius + 1, axis=1)
        up = np.tensordot(win1, kernel, axes=([-1], [0])).astype(np.float32, copy=False)

    return up
