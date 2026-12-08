#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
单张大尺寸压力传感垫（JQGY-YL-295）设备连接配置、方向旋转设置与后台连接工作线程。

保留原有医院蓝白对话框风格与可靠的 DeviceConnectionWorker 线程切换机制，
简化为单张大垫直连（支持真实 COM 口自动扫描验证 + 内置 45 Hz 模拟传感垫模式）。
"""

from __future__ import annotations

from contextlib import closing
import json
from pathlib import Path
import queue
import sqlite3
import threading
import time
import tkinter as tk
from tkinter import messagebox, ttk
from typing import Any, Dict, List, Optional

from assessment_database import AssessmentDatabase, assessment_db
from mat_profile import DEFAULT_MAT_PROFILE, MatHardwareProfile, SimulatedMatInterface, get_mat_profile
from serial_interface import SerialInterface, probe_mat_port
from window_manager import WindowLevel, WindowManager


def read_device_config(config_db=None, database: Optional[AssessmentDatabase] = None) -> Dict[str, Any]:
    """兼容接口：优先从 lower_limb_assessment.db 读取单张大垫配置；如传入旧 sqlite 路径则兼容读取。"""
    if config_db is not None and str(config_db).endswith("device_config.db"):
        path = Path(config_db)
        if not path.exists():
            return {}
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
            if not conn.execute("PRAGMA table_info(device_configs)").fetchone():
                return {}
            conn.row_factory = sqlite3.Row
            out = {}
            for row in conn.execute("SELECT * FROM device_configs"):
                data = dict(row)
                port = data.get("port")
                try:
                    ports = json.loads(data.get("ports") or "[]")
                except (ValueError, TypeError):
                    ports = []
                if not isinstance(ports, list) or not ports:
                    ports = [port] if port else []
                count = data.get("com_ports") or len(ports) or 1
                mode = data.get("device_type") or {2: "dual_1024", 3: "triple_1024"}.get(count, "single")
                out[data["device_id"]] = dict(
                    name=data["name"], icon=data["icon"], array_size=data["array_size"],
                    port=port, ports=ports, com_ports=count, device_type=mode,
                )
            return out

    db_inst = database or assessment_db
    cfg = db_inst.get_mat_config()
    if not cfg:
        return {}
    profile = get_mat_profile(cfg.get("spec_id"))
    return {
        "primary_mat": {
            "name": profile.display_name,
            "icon": "👣",
            "spec_id": profile.spec_id,
            "array_size": profile.array_size_str,
            "port": cfg.get("port"),
            "ports": [cfg["port"]] if cfg.get("port") else [],
            "com_ports": profile.com_ports,
            "device_type": "single",
            "rotation_deg": 180 if (int(cfg.get("rotation_deg", profile.default_rotation_deg)) % 360) == 180 else 0,
            "is_simulated": bool(cfg.get("is_simulated", False)),
        }
    }


class DeviceConnectionWorker:
    """单后台线程管理串口打开/重连/关闭，防止串口阻塞冻结 Tk UI 线程。"""

    def __init__(self):
        self._changed = threading.Condition()
        self._generation = 0
        self._pending = None
        self._closed = False
        self.result = None
        self._thread = threading.Thread(target=self._run, name="device-connection", daemon=True)
        self._thread.start()

    def request(self, target, ports, force=False):
        with self._changed:
            self._generation += 1
            generation = self._generation
            self._pending = (generation, target, list(ports or []), force)
            self.result = None
            self._changed.notify()
            return generation

    def take_result(self, generation):
        with self._changed:
            if self.result is None or self.result[0] != generation:
                return None
            result = self.result
            self.result = None
            return result

    def close(self):
        with self._changed:
            self._closed = True
            self._pending = None
            self._generation += 1
            self._changed.notify()

    def _run(self):
        active = None
        try:
            while True:
                with self._changed:
                    self._changed.wait_for(lambda: self._closed or self._pending is not None)
                    if self._closed:
                        return
                    generation, target, ports, force = self._pending
                    self._pending = None
                error = None
                opened = False
                try:
                    if active and (active is not target or force or not active.is_connected()):
                        active.disconnect()
                        active = None
                    with self._changed:
                        if self._generation != generation:
                            continue
                    if target is not None and active is None:
                        port_arg = ports[0] if ports else "SIM_MAT"
                        if not target.connect(port_arg):
                            raise OSError(getattr(target, "last_error", None) or "传感垫连接失败")
                        active = target
                        opened = True
                except Exception as exc:
                    error = str(exc)
                with self._changed:
                    if self._generation == generation:
                        self.result = (generation, active, error)
                        continue
                if opened:
                    active.disconnect()
                    active = None
        finally:
            if active is not None:
                active.disconnect()


class DeviceManager:
    """单张大尺寸传感垫管理器（兼容原有调用方式）。"""

    def __init__(self, profile: MatHardwareProfile = DEFAULT_MAT_PROFILE):
        self.profile = profile
        self.devices: Dict[str, Dict[str, Any]] = {}
        self.current_device: Optional[str] = None
        self.serial_interfaces: Dict[str, Any] = {}

    def setup_devices(self, device_configs: Dict[str, Dict[str, Any]]):
        """设置单张传感垫配置并按是否模拟模式实例化采集接口。"""
        # 清理旧接口
        for iface in list(self.serial_interfaces.values()):
            try:
                iface.disconnect()
            except Exception:
                pass
        self.serial_interfaces.clear()
        self.devices = dict(device_configs or {})
        for device_id, config in self.devices.items():
            profile = get_mat_profile(config.get("spec_id"))
            self.profile = profile
            if config.get("is_simulated"):
                self.serial_interfaces[device_id] = SimulatedMatInterface(profile=profile)
            else:
                self.serial_interfaces[device_id] = SerialInterface(profile=profile)
        self.current_device = next(iter(self.devices), None)

    def get_current_device_info(self) -> Optional[Dict[str, Any]]:
        if self.current_device and self.current_device in self.devices:
            return self.devices[self.current_device]
        return None

    def get_current_serial_interface(self):
        if self.current_device and self.current_device in self.serial_interfaces:
            return self.serial_interfaces[self.current_device]
        return None

    def get_rotation_deg(self) -> int:
        info = self.get_current_device_info()
        raw = int(info.get("rotation_deg", self.profile.default_rotation_deg)) if info else self.profile.default_rotation_deg
        return 180 if (raw % 360) == 180 else 0

    def set_rotation_deg(self, rotation_deg: int):
        info = self.get_current_device_info()
        if info is not None:
            info["rotation_deg"] = 180 if (int(rotation_deg) % 360) == 180 else 0

    def disconnect_current_device(self):
        iface = self.get_current_serial_interface()
        if iface is not None:
            iface.disconnect()


class DeviceConfigDialog:
    """单张大垫（JQGY-YL-295）设备连接与摆放方向配置对话框（医院风格）。"""

    ROTATION_CHOICES = [
        (0, "正常方向（横向 1650×900 mm，顶边靠墙 / 左侧靠椅）"),
        (180, "翻转 180°（横向 1650×900 mm，出线口换端时使用）"),
    ]

    def __init__(self, parent, skip_port_detection=None, db: AssessmentDatabase = assessment_db):
        self.parent = parent
        self.db = db
        self.result: Optional[Dict[str, Any]] = None
        self.dialog: Optional[tk.Toplevel] = None
        self.skip_port_detection = set(skip_port_detection or [])
        self.serial_interface = SerialInterface(profile=DEFAULT_MAT_PROFILE)
        self.available_ports: List[Dict[str, str]] = []
        self.port_status: Dict[str, str] = {}
        self.update_queue: queue.Queue = queue.Queue()
        self._stop_probes = threading.Event()

    def show_dialog(self) -> Optional[Dict[str, Any]]:
        self.dialog = WindowManager.create_managed_window(
            self.parent, WindowLevel.DIALOG, "传感垫连接与方向配置 (JQGY-YL-295)", (660, 520)
        )
        self.dialog.withdraw()
        self.dialog.transient(self.parent)
        try:
            self.dialog.iconbitmap("icon.ico")
        except Exception:
            pass

        try:
            self._build_ui()
            self._load_saved_to_ui()
            self._start_scan()
            self._poll_queue()
        except Exception:
            self._on_close()
            raise

        self.dialog.protocol("WM_DELETE_WINDOW", self._on_close)
        self.dialog.deiconify()
        self.dialog.lift()
        self.dialog.grab_set()
        self.dialog.wait_window()
        return self.result

    def _build_ui(self):
        root_frame = ttk.Frame(self.dialog, padding=18)
        root_frame.pack(fill="both", expand=True)

        # 顶部规格说明卡
        spec_frame = ttk.LabelFrame(root_frame, text="传感垫硬件规格", padding=12)
        spec_frame.pack(fill="x", pady=(0, 12))
        ttk.Label(
            spec_frame,
            text=(
                f"型号：{DEFAULT_MAT_PROFILE.model_code}（1024 步道单张大垫）   |   "
                f"物理尺寸：1650 × 900 mm   |   阵列：32 × 32\n"
                f"串口参数：1,000,000 bps · 45 Hz · 帧头 AA 55 03 99 · 三步布线重映射（含左右镜像）"
            ),
            font=("Microsoft YaHei UI", 9),
            foreground="#2c3e50",
        ).pack(anchor="w")

        # 连接方式与端口选择
        conn_frame = ttk.LabelFrame(root_frame, text="连接设置", padding=12)
        conn_frame.pack(fill="x", pady=(0, 12))

        self.mode_var = tk.StringVar(value="serial")
        mode_row = ttk.Frame(conn_frame)
        mode_row.pack(fill="x", pady=(0, 10))
        ttk.Radiobutton(mode_row, text="🔌 真实串口传感垫（COM 口）", variable=self.mode_var,
                        value="serial", command=self._on_mode_change).pack(side="left", padx=(0, 20))
        ttk.Radiobutton(mode_row, text="🧪 内置模拟传感垫（45 Hz 演示/离线联调）", variable=self.mode_var,
                        value="sim", command=self._on_mode_change).pack(side="left")

        port_row = ttk.Frame(conn_frame)
        port_row.pack(fill="x", pady=(0, 6))
        ttk.Label(port_row, text="选择 COM 端口:", font=("Microsoft YaHei UI", 10)).pack(side="left", padx=(0, 8))
        self.port_var = tk.StringVar(value="")
        self.port_combo = ttk.Combobox(port_row, textvariable=self.port_var, width=28, state="readonly")
        self.port_combo.pack(side="left", padx=(0, 10))
        ttk.Button(port_row, text="🔄 刷新扫描", command=self._start_scan).pack(side="left")

        self.scan_status_label = ttk.Label(conn_frame, text="🔍 正在扫描串口...", foreground="#1976d2",
                                           font=("Microsoft YaHei UI", 9))
        self.scan_status_label.pack(anchor="w", pady=(4, 0))

        # 摆放方向设置
        rot_frame = ttk.LabelFrame(root_frame, text="传感垫摆放方向校准", padding=12)
        rot_frame.pack(fill="x", pady=(0, 14))

        ttk.Label(
            rot_frame,
            text="场地标准：长边(1650mm)平行靠墙/桌距 10–15cm，有扶手靠椅置于短边外。\n"
                 "软件固定按横向 1650×900mm 真实矩形显示；如垫子首尾倒放（出线口在另一端），勾选“翻转 180°”即可。",
            font=("Microsoft YaHei UI", 9),
            foreground="#495057",
        ).pack(anchor="w", pady=(0, 8))

        self.rotation_var = tk.IntVar(value=DEFAULT_MAT_PROFILE.default_rotation_deg)
        rot_row = ttk.Frame(rot_frame)
        rot_row.pack(fill="x")
        for deg, label in self.ROTATION_CHOICES:
            ttk.Radiobutton(rot_row, text=label, variable=self.rotation_var, value=deg).pack(anchor="w", pady=2)

        # 底部按钮
        btn_row = ttk.Frame(root_frame)
        btn_row.pack(fill="x", side="bottom", pady=(6, 0))
        ttk.Button(btn_row, text="❌ 取消", command=self._on_close).pack(side="right", padx=(10, 0))
        ttk.Button(btn_row, text="✅ 保存并连接", command=self._on_save, style="Success.TButton").pack(side="right")

    def _on_mode_change(self):
        is_sim = self.mode_var.get() == "sim"
        self.port_combo.config(state="disabled" if is_sim else "readonly")

    def _load_saved_to_ui(self):
        cfg = self.db.get_mat_config()
        if not cfg:
            return
        saved_rot = 180 if (int(cfg.get("rotation_deg", 0)) % 360) == 180 else 0
        self.rotation_var.set(saved_rot)
        if cfg.get("is_simulated"):
            self.mode_var.set("sim")
        else:
            self.mode_var.set("serial")
            if cfg.get("port"):
                self.port_var.set(cfg["port"])
        self._on_mode_change()

    def _start_scan(self):
        self._stop_probes.clear()
        self.scan_status_label.config(text="🔍 正在扫描可用 COM 端口...", foreground="#1976d2")

        def worker():
            try:
                ports = self.serial_interface.get_available_ports()
                self.update_queue.put(("ports", ports))
                for p in ports:
                    if self._stop_probes.is_set():
                        return
                    dev = p["device"]
                    if dev in self.skip_port_detection:
                        self.update_queue.put(("status", (dev, "已连接")))
                        continue
                    ok = probe_mat_port(dev, profile=DEFAULT_MAT_PROFILE)
                    self.update_queue.put(("status", (dev, "检测到 JQGY-YL-295 数据" if ok else "无有效帧")))
            except Exception as exc:
                self.update_queue.put(("error", str(exc)))

        threading.Thread(target=worker, daemon=True).start()

    def _poll_queue(self):
        if not self.dialog or not self.dialog.winfo_exists():
            return
        try:
            while True:
                kind, data = self.update_queue.get_nowait()
                if kind == "ports":
                    self.available_ports = data
                    self._refresh_port_combo()
                    if data:
                        self.scan_status_label.config(text=f"✅ 发现 {len(data)} 个 COM 端口（正在检测数据流...）", foreground="#28a745")
                    else:
                        self.scan_status_label.config(text="⚠️ 未检测到物理 COM 端口（可选择上方“内置模拟传感垫”进行离线测试）", foreground="#d48806")
                elif kind == "status":
                    dev, st = data
                    self.port_status[dev] = st
                    self._refresh_port_combo()
                    if st in ("检测到 JQGY-YL-295 数据", "已连接") and not self.port_var.get():
                        self.port_var.set(f"{dev} ({st})")
                elif kind == "error":
                    self.scan_status_label.config(text=f"❌ 串口扫描失败: {data}", foreground="#dc3545")
        except queue.Empty:
            pass
        self.dialog.after(120, self._poll_queue)

    def _refresh_port_combo(self):
        items = []
        current_dev = self.port_var.get().split(" ")[0] if self.port_var.get() else ""
        matched_display = None
        for p in self.available_ports:
            dev = p["device"]
            st = self.port_status.get(dev, "检测中")
            disp = f"{dev} ({st})"
            items.append(disp)
            if dev == current_dev:
                matched_display = disp
        self.port_combo["values"] = items
        if matched_display:
            self.port_var.set(matched_display)
        elif items and not current_dev:
            # 优先选中检测到数据流的端口
            preferred = next((it for it in items if "检测到 JQGY-YL-295 数据" in it or "已连接" in it), items[0])
            self.port_var.set(preferred)

    def _on_save(self):
        is_sim = self.mode_var.get() == "sim"
        port_name = "SIM_MAT" if is_sim else (self.port_var.get().split(" ")[0].strip() if self.port_var.get() else "")
        if not is_sim and not port_name:
            messagebox.showwarning("未选择端口", "请选择一个 COM 端口，或切换至“内置模拟传感垫”。", parent=self.dialog)
            return

        rot = int(self.rotation_var.get()) % 360
        self.db.save_mat_config(
            port=port_name,
            rotation_deg=rot,
            spec_id=DEFAULT_MAT_PROFILE.spec_id,
            is_simulated=is_sim,
        )
        self.result = {
            "primary_mat": {
                "name": DEFAULT_MAT_PROFILE.display_name,
                "icon": "👣",
                "spec_id": DEFAULT_MAT_PROFILE.spec_id,
                "array_size": DEFAULT_MAT_PROFILE.array_size_str,
                "port": port_name,
                "ports": [port_name],
                "com_ports": 1,
                "device_type": "single",
                "rotation_deg": rot,
                "is_simulated": is_sim,
            }
        }
        self._on_close()

    def _on_close(self):
        self._stop_probes.set()
        try:
            if self.dialog and self.dialog.winfo_exists():
                self.dialog.destroy()
        except Exception:
            pass
