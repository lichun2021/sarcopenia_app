#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""串口连接、压力帧解析和多板同步。"""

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


class SerialInterface:
    FRAME_HEADER = bytes(FRAME_HEADER)
    # 协议没有设备时钟。按主机收到完整帧的时刻配对，时间差超出容差的旧帧作废。
    PAIR_TOLERANCE = 0.010
    PORT_BUFFER_SIZE = 32

    def __init__(self, baudrate=1000000):
        self.baudrate = baudrate
        self.serial_port = None
        self.serial_ports = {}
        self.multi_port_config = None
        self.is_running = False
        self.data_queue = queue.Queue()
        self.data_thread = None
        self.multi_port_threads = {}
        self.data_merge_thread = None
        self.frame_count = 0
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
        self.jq_processor = DataProcessor(32, 32)
        self.set_device_mode("single")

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
        # 在已打开的端口上验证输入，所有端口共用一次等待时间。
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
        try:
            while not self._stopped.is_set():
                # 空闲时阻塞等待首字节，有数据时读取当前可用字节，避免等待凑满两帧。
                chunk = port.read(min(1028, port.in_waiting) or 1)
                if not chunk:
                    continue
                received += len(chunk)
                if received >= 11 and not receiving.is_set():
                    receiving.set()
                buffer.extend(chunk)
                while True:
                    start = buffer.find(header)
                    if start < 0:
                        del buffer[:-3]
                        break
                    if start:
                        del buffer[:start]
                    end = buffer.find(header, len(header))
                    if end < 0:
                        if len(buffer) > 5000:
                            del buffer[:-3]
                        break
                    payload = bytes(buffer[len(header):end])
                    del buffer[:end]
                    if payload:
                        yield time.monotonic(), datetime.now(), payload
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
            self.frame_count += 1
            frame = {}
            if self.is_multi_device_mode and len(payload) == 1024:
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
            if len(payload) != 1024:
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
                matrices.append(data.reshape(32, 32))
            merged = np.hstack(matrices).tobytes()
            captured, wall_time, _ = max(parts, key=lambda part: part[0])
            self.frame_count += 1
            frame = dict(data=merged, data_length=len(merged), frame_number=self.frame_count,
                         device_frames=len(parts), device_type=self.device_type, jq_transform_results=results,
                         timestamp=wall_time.strftime("%H:%M:%S.%f")[:-3], captured_monotonic=captured)
            if self.is_walkway_mode:
                frame["walkway_frames"] = len(parts)
            self._publish(frame)
