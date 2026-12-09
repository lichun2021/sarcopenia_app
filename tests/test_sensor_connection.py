#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""JQGY-YL-295 硬件规格、三步布线重映射、方向自检与串口帧解析测试。"""

import threading
import time
import unittest
from unittest.mock import Mock, patch

import numpy as np

from data_processor import DataProcessor
from device_config import DeviceConnectionWorker
from mat_profile import (
    DEFAULT_MAT_PROFILE,
    FACING_AWAY_CHAIR,
    FACING_WALL,
    SimulatedMatInterface,
    apply_mat_rotation,
    detect_orientation_mismatch,
    inverse_remap_jqgy_yl_295,
    orient_to_body_frame,
    remap_jqgy_yl_295,
    synthesize_foot_frame,
)
from serial_interface import SerialInterface, auto_discover_mat_port, probe_mat_port


def js_spec_reference_remap(arr_1024):
    """严格逐行直译 JQGY-YL-295 产品规格书第 1-2 页的 JavaScript 重映射伪代码。"""
    ws = list(arr_1024)
    # 步骤 1：前 15 行对称翻转（第 i 行 <-> 第 14-i 行，i = 0..7）
    for i in range(8):
        for j in range(32):
            ws[i * 32 + j], ws[(14 - i) * 32 + j] = ws[(14 - i) * 32 + j], ws[i * 32 + j]
    # 步骤 2：行块重排 — 将原第 1~15 行移至末尾
    b = ws[:15 * 32]
    ws = ws[15 * 32:] + b
    # 步骤 3：左右翻转（每行列序镜像）
    for i in range(32):
        for j in range(16):
            ws[i * 32 + j], ws[i * 32 + 31 - j] = ws[i * 32 + 31 - j], ws[i * 32 + j]
    return np.asarray(ws, dtype=np.uint8).reshape(32, 32)


class MatProfileAndSerialTests(unittest.TestCase):
    def test_jqgy_yl_295_three_step_remap_matches_spec_bit_for_bit(self):
        rng = np.random.default_rng(2026)
        raw = rng.integers(0, 256, size=1024, dtype=np.uint8)
        expected = js_spec_reference_remap(raw.tolist())
        actual = remap_jqgy_yl_295(raw)
        np.testing.assert_array_equal(actual, expected)
        # 逆变换必须完全可逆
        recovered = np.frombuffer(inverse_remap_jqgy_yl_295(actual), dtype=np.uint8)
        np.testing.assert_array_equal(recovered, raw)

    def test_physical_pitches_and_body_frame_orientation(self):
        self.assertAlmostEqual(DEFAULT_MAT_PROFILE.physical_length_mm, 1650.0)
        self.assertAlmostEqual(DEFAULT_MAT_PROFILE.physical_width_mm, 900.0)
        # 驱动层内部自动把硬件 32行=1650mm/32列=900mm 对齐为横向标准矩形，0° 和 180° 始终保持 1650×900mm
        for rot in (0, 180):
            r_mm, c_mm = DEFAULT_MAT_PROFILE.cell_pitches_mm(rot)
            self.assertAlmostEqual(r_mm, 900.0 / 32.0)
            self.assertAlmostEqual(c_mm, 1650.0 / 32.0)
            self.assertEqual(DEFAULT_MAT_PROFILE.physical_size_mm(rot), (900.0, 1650.0))

        # 验证仅左脚前掌施压在两种朝向下都能准确映射到人体规范坐标系左上象限（默认横向 0°）
        for facing in (FACING_AWAY_CHAIR, FACING_WALL):
            mat = synthesize_foot_frame(left_heel=0, left_fore=180, right_heel=0, right_fore=0, facing=facing)
            body, _, _ = orient_to_body_frame(mat, facing, DEFAULT_MAT_PROFILE, 0)
            top_left = float(body[:16, :16].sum())
            rest = float(body.sum()) - top_left
            self.assertGreater(top_left, rest * 5.0, f"facing={facing} 未映射到人体左前掌")

    def test_orientation_mismatch_detector(self):
        # 正常背对椅子站立（FACING_AWAY_CHAIR）
        away_frames = [synthesize_foot_frame(95, 100, 95, 100, FACING_AWAY_CHAIR) for _ in range(12)]
        res_ok = detect_orientation_mismatch(away_frames, FACING_AWAY_CHAIR)
        self.assertTrue(res_ok.checked)
        self.assertFalse(res_ok.is_mismatch)

        # 如果期望面朝墙（FACING_WALL）但实际面向短边，应立即检出 ~90° 偏差
        res_bad = detect_orientation_mismatch(away_frames, FACING_WALL)
        self.assertTrue(res_bad.checked)
        self.assertTrue(res_bad.is_mismatch)
        self.assertGreater(res_bad.angle_error_deg, 70.0)

        # 旋转 90° 后的双足不应在单腿站立时误报
        one_leg = [synthesize_foot_frame(180, 190, 0, 0, FACING_AWAY_CHAIR) for _ in range(12)]
        res_sls = detect_orientation_mismatch(one_leg, FACING_WALL)
        self.assertFalse(res_sls.is_mismatch)

    def test_data_processor_applies_remap_and_rotation(self):
        spatial = synthesize_foot_frame(90, 110, 80, 100, FACING_AWAY_CHAIR)
        # 硬件原始行=1650mm 长边，因此发射前先逆转回硬件轴向再做逆布线重映射
        hw_spatial = np.rot90(spatial, k=1).copy()
        raw = inverse_remap_jqgy_yl_295(hw_spatial)
        dp = DataProcessor(32, 32, profile=DEFAULT_MAT_PROFILE, rotation_deg=0)
        out = dp.process_frame_data({"data": raw}, enable_jq_transform=True)
        np.testing.assert_array_equal(out["matrix_2d"], spatial)

        # 矩形垫仅允许 0° / 180° 翻转，禁止 90° 破坏矩形长宽
        with self.assertRaises(ValueError):
            dp.set_rotation(90)

        dp.set_rotation(180)
        out180 = dp.process_frame_data({"data": raw}, enable_jq_transform=True)
        np.testing.assert_array_equal(out180["matrix_2d"], apply_mat_rotation(spatial, 180))

    def test_serial_interface_single_port_1028_bytes_and_split_headers(self):
        iface = SerialInterface(profile=DEFAULT_MAT_PROFILE)
        self.addCleanup(iface.disconnect)
        h = iface.FRAME_HEADER
        stream = bytearray(b"junk" + h)
        # 1. 混入一帧串口偶发丢字节的 1001 字节残帧，必须静默丢弃并自动重同步
        stream.extend(bytes([9]) * 1001 + h)
        # 2. 混入一帧载荷内部恰好出现帧头字节序列 AA 55 03 99 的正常 1024 字节帧，必须完整保留不被截断
        embedded = bytes([1]) * 500 + h + bytes([1]) * 520
        assert len(embedded) == 1024
        stream.extend(embedded + h)
        for v in range(2, 5):
            stream.extend(bytes([v]) * 1024 + h)

        class FakePort:
            name = "COM9"
            is_open = True

            @property
            def in_waiting(self):
                return len(stream)

            def read(self, n):
                if not stream:
                    time.sleep(0.005)
                chunk = bytes(stream[:n])
                del stream[:n]
                return chunk

            def close(self):
                self.is_open = False

        port = FakePort()
        with patch("serial_interface.serial.Serial", return_value=port):
            self.assertTrue(iface.connect("COM9"))
            first = iface.data_queue.get(timeout=1.0)
            self.assertEqual(first["data"], embedded)
            for expected in range(2, 5):
                frame = iface.data_queue.get(timeout=1.0)
                self.assertEqual(frame["data"], bytes([expected]) * 1024)
            self.assertGreaterEqual(iface.dropped_frames, 1)
            iface.disconnect()
            self.assertFalse(port.is_open)

    def test_simulated_mat_interface_emits_decodable_jqgy_frames(self):
        sim = SimulatedMatInterface(profile=DEFAULT_MAT_PROFILE)
        self.addCleanup(sim.disconnect)
        self.assertTrue(sim.connect())
        frame = sim.data_queue.get(timeout=1.0)
        self.assertEqual(len(frame["data"]), 1024)
        dp = DataProcessor(32, 32, profile=DEFAULT_MAT_PROFILE)
        out = dp.process_frame_data(frame, enable_jq_transform=True)
        self.assertNotIn("error", out)
        self.assertGreater(out["statistics"]["sum_value"], 500)

    def test_device_connection_worker_coalesces_requests(self):
        entered, release = threading.Event(), threading.Event()
        worker = DeviceConnectionWorker()
        self.addCleanup(worker._thread.join, 2)
        self.addCleanup(worker.close)
        self.addCleanup(release.set)
        stale, skipped, current = [Mock() for _ in range(3)]
        stale.connect.side_effect = lambda _p: (entered.set(), release.wait(2))[1]
        worker.request(stale, ["COM1"])
        self.assertTrue(entered.wait(1))
        worker.request(skipped, ["COM2"])
        ticket = worker.request(current, ["COM3"])
        release.set()
        deadline = time.monotonic() + 2.0
        while worker.result is None and time.monotonic() < deadline:
            time.sleep(0.005)
        self.assertEqual(worker.result, (ticket, current, None))
        skipped.connect.assert_not_called()
        stale.disconnect.assert_called_once()

    def test_auto_discover_prioritizes_usb_serial_and_validates_frame_header(self):
        ports = [
            {"device": "COM1", "description": "Standard Serial over Bluetooth", "hwid": "BTHENUM"},
            {"device": "COM3", "description": "USB-SERIAL CH340 (COM3)", "hwid": "USB VID:PID=1A86:7523"},
        ]
        probed = []

        def fake_probe(dev, profile=DEFAULT_MAT_PROFILE, timeout=0.45):
            probed.append(dev)
            return dev == "COM3"

        with patch("serial_interface.find_available_ports", return_value=ports), \
             patch("serial_interface.probe_mat_port", side_effect=fake_probe):
            found = auto_discover_mat_port(profile=DEFAULT_MAT_PROFILE)
        self.assertEqual(found, "COM3")
        # 应优先探测 CH340，一次命中即可返回
        self.assertEqual(probed, ["COM3"])

    def test_heatmap_visualizer_actually_renders_pressure_pixels(self):
        import tkinter as tk
        from visualization import HeatmapVisualizer

        root = tk.Tk()
        root.withdraw()
        self.addCleanup(root.destroy)
        viz = HeatmapVisualizer(root, 32, 32, profile=DEFAULT_MAT_PROFILE)
        self.assertFalse(viz.im.get_animated())

        # 全零基线图：未连接(浅灰) vs 已连接(极淡冰蓝) 底色与边框应明显区分
        viz.canvas.draw()
        buf_disconnected = np.asarray(viz.canvas.buffer_rgba()).copy()
        viz.set_connection_state(True)
        viz.canvas.draw()
        buf_zero = np.asarray(viz.canvas.buffer_rgba()).copy()
        state_diff = int(np.sum(np.any(buf_zero[:, :, :3] != buf_disconnected[:, :, :3], axis=2)))
        self.assertGreater(state_diff, 10000)

        # 施加足底压力后的画布像素应显著增加彩色像素
        mat = synthesize_foot_frame(160, 180, 150, 170, FACING_AWAY_CHAIR)
        viz.last_render_time = 0.0
        viz.update_data(mat, {"max_value": int(mat.max()), "sum_value": int(mat.sum()), "left_ratio": 50.0, "right_ratio": 50.0})
        viz.canvas.draw()
        buf_load = np.asarray(viz.canvas.buffer_rgba())
        diff_pixels = int(np.sum(np.any(buf_load[:, :, :3] != buf_zero[:, :, :3], axis=2)))
        self.assertGreater(diff_pixels, 2000)

        # 高清平滑视图应升采样为等物理间距正方形像素缓冲且支持与原始 32×32 网格一键切换
        self.assertTrue(viz.enable_smoothing)
        self.assertEqual(viz.smooth_data(mat).shape, (144, 264))
        viz.set_smoothing_enabled(False)
        self.assertEqual(viz.smooth_data(mat).shape, (32, 32))
        viz.set_smoothing_enabled(True)

        # 翻转 180° 后图像依然保持横向 1650×900 比例、不可设为 animated 且保持可渲染
        viz.set_rotation(180)
        self.assertEqual(viz.rotation_deg, 180)
        self.assertEqual(viz.profile.physical_size_mm(viz.rotation_deg), (900.0, 1650.0))
        self.assertFalse(viz.im.get_animated())

        # 传入 90° 会被归并回 0° 横向矩形，绝不把矩形立起来
        viz.set_rotation(90)
        self.assertEqual(viz.rotation_deg, 0)
        self.assertEqual(viz.profile.physical_size_mm(viz.rotation_deg), (900.0, 1650.0))


if __name__ == "__main__":
    unittest.main()
