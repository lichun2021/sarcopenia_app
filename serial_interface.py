#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""串口连接与单张大垫（JQGY-YL-295）高帧率压力帧解析。"""

from collections import deque
from datetime import datetime
import logging
import queue
import threading
import time

import numpy as np
import serial

from date import FRAME_HEADER, auto_find_working_port, find_available_ports, test_port_connection
from data_processor import DataProcessor
from mat_profile import DEFAULT_MAT_PROFILE, MatHardwareProfile


def probe_mat_port(port_name: str, profile: MatHardwareProfile = DEFAULT_MAT_PROFILE, timeout: float = 0.45) -> bool:
    """
    精准探测指定 COM 端口是否正在发送目标传感垫（JQGY-YL-295）有效协议帧（校验帧头 AA 55 03 99）。
    """
    ser = None
    try:
        ser = serial.Serial(port_name, profile.baudrate, timeout=0.15)
        deadline = time.monotonic() + timeout
        buf = bytearray()
        target_bytes = max(2056, profile.frame_total_bytes * 2)
        while time.monotonic() < deadline and len(buf) < target_bytes:
            chunk = ser.read(min(1028, ser.in_waiting) or 256)
            if chunk:
                buf.extend(chunk)
                if profile.frame_header in buf:
                    return True
            else:
                time.sleep(0.02)
        return profile.frame_header in buf
    except Exception:
        return False
    finally:
        if ser is not None:
            try:
                ser.close()
            except Exception:
                pass


def auto_discover_mat_port(
    profile: MatHardwareProfile = DEFAULT_MAT_PROFILE,
    skip_ports=(),
) -> str | None:
    """扫描系统串口，优先检测 CH340/USB 串口，返回首个匹配 JQGY-YL-295 帧头的 COM 口名称。"""
    ports = find_available_ports()
    if not ports:
        return None
    skip_set = set(skip_ports or ())

    def _priority(p):
        desc = f"{p.get('description', '')} {p.get('hwid', '')}".upper()
        # 优先探测 CH340 / CP210 / FTDI / USB-SERIAL 串口
        if any(k in desc for k in ("CH340", "1A86:7523", "USB-SERIAL", "CP210", "FTDI")):
            return 0
        if "BLUETOOTH" in desc or "BTHENUM" in desc:
            return 2
        return 1

    for p in sorted(ports, key=_priority):
        dev = p["device"]
        if dev in skip_set:
            continue
        if probe_mat_port(dev, profile=profile):
            return dev
    return None


class SerialInterface:
    FRAME_HEADER = bytes(FRAME_HEADER)
    PAIR_TOLERANCE = 0.010
    PORT_BUFFER_SIZE = 32

    def __init__(self, baudrate=None, profile: MatHardwareProfile = DEFAULT_MAT_PROFILE):
        self.profile = profile
        self.baudrate = baudrate if baudrate is not None else profile.baudrate
        self.FRAME_HEADER = profile.frame_header
        self.expected_payload_bytes = profile.expected_payload_bytes
        self.serial_port = None
        self.serial_ports = {}
        self.multi_port_config = None
        self.is_running = False
        self.data_queue = queue.Queue()
        self.data_thread = None
        self.multi_port_threads = {}
        self.data_merge_thread = None
        self.frame_count = 0
        self.dropped_frames = 0
        self.connection_generation = 0
        self.last_error = None
        self.device_data_buffers = {}
        self.device_frame_counts = {}
        self.pair_dropped = {}
        self._pair_ready = threading.Condition()
        self._stopped = threading.Event()
        self._lifecycle_lock = threading.RLock()
        self._listener_lock = threading.Lock()
        self._frame_listener = None
        self.jq_processor = DataProcessor(profile.array_rows, profile.array_cols, profile=profile)
        self.set_device_mode("single")

    def set_profile(self, profile: MatHardwareProfile):
        self.profile = profile
        self.baudrate = profile.baudrate
        self.FRAME_HEADER = profile.frame_header
        self.expected_payload_bytes = profile.expected_payload_bytes
        self.jq_processor.set_profile(profile)

    def get_available_ports(self):
        return find_available_ports()

    def test_port(self, port_name):
        return test_port_connection(port_name, self.baudrate)

    def auto_detect_port(self):
        return auto_find_working_port()

    def set_device_mode(self, device_type):
        modes = {"single": 1, "dual_1024": 2, "triple_1024": 3, "walkway": 3}
        if device_type not in modes:
            raise ValueError(f"不支持的设备类型: {device_type}")
        self.expected_device_frames = modes[device_type]
        self.device_type = device_type
        self.is_multi_device_mode = self.expected_device_frames > 1
        self.is_walkway_mode = device_type == "walkway"
        self.expected_walkway_frames = self.expected_device_frames

    def set_walkway_mode(self, is_walkway):
        self.set_device_mode("walkway" if is_walkway else "single")

    def set_multi_port_config(self, port_configs):
        self.multi_port_config = port_configs
        if port_configs and len(port_configs) in (2, 3):
            self.set_device_mode("dual_1024" if len(port_configs) == 2 else "triple_1024")

    def set_frame_listener(self, callback):
        """录制回调在采集线程执行，仅应入队。注销后旧回调已执行完毕。"""
        with self._listener_lock:
            self._frame_listener = callback

    def _publish(self, frame):
        frame["connection_generation"] = self.connection_generation
        with self._listener_lock:
            if self._frame_listener is not None:
                try:
                    self._frame_listener(frame)
                except Exception:
                    logging.exception("压力帧录制回调失败")
        self.data_queue.put(frame)

    def connect(self, port_name):
        with self._lifecycle_lock:
            if self.is_connected() and self.get_current_port() == port_name:
                return True
            self.disconnect()
            self.connection_generation += 1
            self.last_error = None
            self._stopped.clear()
            multi_port = self.multi_port_config and len(self.multi_port_config) > 1
            try:
                if multi_port:
                    return self._connect_multi_port()
                self.serial_port = serial.Serial(port_name, self.baudrate, timeout=0.1)
                # 1Mbps 串口将 Windows 内核接收缓冲扩至 64KB（约 1.4 秒容量），防止弹窗初始化瞬间丢字节
                try:
                    self.serial_port.set_buffer_size(rx_size=65536, tx_size=16384)
                except Exception:
                    pass
                self.dropped_frames = 0
                receiving = threading.Event()
                self.is_running = True
                self.data_thread = threading.Thread(
                    target=self._data_receiver_thread, args=(self.serial_port, receiving), daemon=True)
                self.data_thread.start()
                self._check_receivers({port_name: receiving})
                return True
            except Exception as exc:
                self.last_error = str(exc)
                self.disconnect()
                if multi_port:
                    return False
                raise

    def _connect_multi_port(self):
        receiving = {}
        for config in self.multi_port_config:
            device_id, port_name = config["device_id"], config["port"]
            if device_id in self.serial_ports:
                raise ValueError(f"重复的板编号 {device_id}")
            self.serial_ports[device_id] = serial.Serial(port_name, self.baudrate, timeout=0.1)
            self.device_data_buffers[device_id] = deque()
            self.device_frame_counts[device_id] = 0
            self.pair_dropped[device_id] = 0
            receiving[port_name] = threading.Event()
        self.is_running = True
        for config in self.multi_port_config:
            device_id, port_name = config["device_id"], config["port"]
            reader = threading.Thread(target=self._multi_port_data_receiver,
                                      args=(device_id, self.serial_ports[device_id], receiving[port_name]),
                                      daemon=True)
            self.multi_port_threads[device_id] = reader
            reader.start()
        self.data_merge_thread = threading.Thread(target=self._multi_port_data_merger, daemon=True)
        self.data_merge_thread.start()
        self._check_receivers(receiving)
        return True

    def _check_receivers(self, receiving):
        deadline = time.monotonic() + 0.65
        for port_name, ready in receiving.items():
            if not ready.wait(max(0, deadline - time.monotonic())) or self._stopped.is_set():
                raise OSError(self.last_error or f"端口 {port_name} 未收到数据")

    def get_current_port(self):
        port = next(iter(self.serial_ports.values()), self.serial_port)
        return port.name if port is not None and port.is_open else None

    def disconnect(self):
        with self._lifecycle_lock:
            self.is_running = False
            self._stopped.set()
            with self._pair_ready:
                self._pair_ready.notify_all()
            ports = list(self.serial_ports.values())
            if self.serial_port is not None:
                ports.append(self.serial_port)
            for port in ports:
                try:
                    port.close()
                except Exception:
                    logging.exception("关闭串口失败")
            threads = [self.data_thread, self.data_merge_thread, *self.multi_port_threads.values()]
            for thread in threads:
                if thread is not None and thread.ident is not None:
                    thread.join()
            self.serial_port = self.data_thread = self.data_merge_thread = None
            self.serial_ports.clear()
            self.multi_port_threads.clear()
            self.device_data_buffers.clear()
            self.data_queue = queue.Queue()

    def get_data(self, timeout=0.1):
        try:
            return self.data_queue.get_nowait()
        except queue.Empty:
            return None

    def get_multiple_data(self, max_count=5):
        frames = []
        try:
            for _ in range(max_count):
                frames.append(self.data_queue.get_nowait())
        except queue.Empty:
            pass
        return frames

    def get_frame_count(self):
        return self.frame_count

    def is_connected(self):
        if not self.is_running or self._stopped.is_set():
            return False
        if self.multi_port_config and len(self.multi_port_config) > 1:
            return len(self.serial_ports) == len(self.multi_port_config) and all(
                port.is_open for port in tuple(self.serial_ports.values()))
        port = self.serial_port
        return port is not None and port.is_open

    def _read_frames(self, port, receiving):
        buffer = bytearray()
        received = 0
        header = self.FRAME_HEADER
        header_len = len(header)
        payload_len = self.expected_payload_bytes
        frame_len = header_len + payload_len
        chunk_limit = max(4096, frame_len * 2)
        max_buffer = max(8192, frame_len * 6)
        try:
            while not self._stopped.is_set():
                waiting = port.in_waiting
                chunk = port.read(min(chunk_limit, waiting) if waiting > 0 else 1)
                if not chunk:
                    continue
                received += len(chunk)
                if received >= 11 and not receiving.is_set():
                    receiving.set()
                buffer.extend(chunk)
                while True:
                    start = buffer.find(header)
                    if start < 0:
                        if len(buffer) >= header_len:
                            del buffer[:-(header_len - 1)]
                        break
                    if start > 0:
                        del buffer[:start]

                    # 定长帧双帧头校验（4B 帧头 + 1024B 载荷 + 下一帧 4B 帧头），避免载荷偶现帧头或串口丢字节污染上层
                    if len(buffer) < frame_len + header_len:
                        if len(buffer) > max_buffer:
                            del buffer[:-(header_len - 1)]
                        break

                    if buffer[frame_len:frame_len + header_len] == header:
                        payload = bytes(buffer[header_len:frame_len])
                        del buffer[:frame_len]
                        yield time.monotonic(), datetime.now(), payload
                    else:
                        # 串口偶发丢字节（如 1001 字节残帧）或前导伪帧头：静默丢弃并立刻重同步至下一个真实帧头
                        self.dropped_frames += 1
                        next_hdr = buffer.find(header, header_len)
                        if next_hdr < 0:
                            del buffer[:-(header_len - 1)]
                            break
                        del buffer[:next_hdr]
        except Exception as exc:
            if not self._stopped.is_set():
                self.last_error = str(exc)
                self._stopped.set()
                with self._pair_ready:
                    self._pair_ready.notify_all()
                logging.warning("串口接收中断: %s", exc)
        finally:
            receiving.set()

    def _data_receiver_thread(self, port, receiving):
        segments = []
        for captured, wall_time, payload in self._read_frames(port, receiving):
            if len(payload) != self.expected_payload_bytes:
                self.dropped_frames += 1
                continue
            self.frame_count += 1
            frame = {}
            if self.is_multi_device_mode and len(payload) == self.expected_payload_bytes:
                segments.append(payload)
                if len(segments) < self.expected_device_frames:
                    continue
                frame.update(device_frames=len(segments), device_type=self.device_type)
                if self.is_walkway_mode:
                    frame["walkway_frames"] = len(segments)
                payload = b"".join(segments)
                segments.clear()
            frame.update(data=payload, data_length=len(payload), frame_number=self.frame_count,
                         timestamp=wall_time.strftime("%H:%M:%S.%f")[:-3], captured_monotonic=captured)
            self._publish(frame)

    def _multi_port_data_receiver(self, device_id, port, receiving):
        for captured, wall_time, payload in self._read_frames(port, receiving):
            if len(payload) != self.expected_payload_bytes:
                continue
            with self._pair_ready:
                pending = self.device_data_buffers[device_id]
                if len(pending) >= self.PORT_BUFFER_SIZE:
                    pending.popleft()
                    self.pair_dropped[device_id] += 1
                pending.append((captured, wall_time, payload))
                self.device_frame_counts[device_id] += 1
                self._pair_ready.notify()

    def _multi_port_data_merger(self):
        device_ids = sorted(self.device_data_buffers)
        buffers = self.device_data_buffers
        while True:
            with self._pair_ready:
                self._pair_ready.wait_for(lambda: self._stopped.is_set() or all(buffers.values()))
                if self._stopped.is_set():
                    return
                oldest = min(device_ids, key=lambda key: buffers[key][0][0])
                latest = max(buffers[key][0][0] for key in device_ids)
                if latest - buffers[oldest][0][0] > self.PAIR_TOLERANCE:
                    buffers[oldest].popleft()
                    self.pair_dropped[oldest] += 1
                    continue
                parts = [buffers[key].popleft() for key in device_ids]
            matrices = []
            results = []
            for device_id, (_, _, payload) in zip(device_ids, parts):
                data = np.frombuffer(payload, dtype=np.uint8)
                try:
                    data = self.jq_processor.jqbed_transform(data)
                    results.append(f"设备{device_id}: JQ转化成功")
                except ValueError as exc:
                    results.append(f"设备{device_id}: JQ转化失败({exc})")
                matrices.append(data.reshape(self.profile.array_rows, self.profile.array_cols))
            merged = np.hstack(matrices).tobytes()
            captured, wall_time, _ = max(parts, key=lambda part: part[0])
            self.frame_count += 1
            frame = dict(data=merged, data_length=len(merged), frame_number=self.frame_count,
                         device_frames=len(parts), device_type=self.device_type, jq_transform_results=results,
                         timestamp=wall_time.strftime("%H:%M:%S.%f")[:-3], captured_monotonic=captured)
            if self.is_walkway_mode:
                frame["walkway_frames"] = len(parts)
            self._publish(frame)
