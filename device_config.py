#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
单张大尺寸压力传感垫（JQGY-YL-295）设备连接配置、方向旋转设置与后台连接工作线程。

保留原有医院蓝白对话框风格与可靠的 DeviceConnectionWorker 线程切换机制，
简化为单张大垫真实 COM 口自动扫描与直连配置。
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
from mat_profile import DEFAULT_MAT_PROFILE, MatHardwareProfile, get_mat_profile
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
                        if not ports or not str(ports[0]).strip():
                            raise OSError("未配置可用的 COM 端口，请先在【设备配置】中选择传感垫串口")
                        port_arg = str(ports[0]).strip()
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
        """设置单张传感垫配置并实例化真实串口采集接口。"""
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
    """单张大垫（JQGY-YL-295）设备连接配置对话框（医院风格）。"""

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
            self.parent, WindowLevel.DIALOG, "传感垫连接配置", (560, 270)
        )
        self.dialog.withdraw()
        self.dialog.transient(self.parent)
        self.dialog.configure(bg="#ffffff")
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
        root_frame = ttk.Frame(self.dialog, padding=18, style="Hospital.TFrame")
        root_frame.pack(fill="both", expand=True)

        # 串口连接设置（正式商业版直连真实 COM 传感垫）
        conn_frame = ttk.LabelFrame(root_frame, text="连接设置", padding=12, style="Hospital.TLabelframe")
        conn_frame.pack(fill="x", pady=(0, 12))

        port_row = ttk.Frame(conn_frame, style="Hospital.TFrame")
        port_row.pack(fill="x", pady=(0, 6))
        ttk.Label(port_row, text="选择 COM 端口:", font=("Microsoft YaHei UI", 10), style="Hospital.TLabel").pack(side="left", padx=(0, 8))
        self.port_var = tk.StringVar(value="")
        self.port_combo = ttk.Combobox(port_row, textvariable=self.port_var, width=28, state="readonly")
        self.port_combo.pack(side="left", padx=(0, 10))
        ttk.Button(port_row, text="🔄 刷新扫描", command=self._start_scan, style="Hospital.TButton").pack(side="left")

        self.scan_status_label = tk.Label(
            conn_frame, text="🔍 正在扫描串口...", bg="#ffffff", fg="#1976d2",
            font=("Microsoft YaHei UI", 9), anchor="w",
        )
        self.scan_status_label.pack(fill="x", pady=(4, 0))

        # 摆放标准说明（固定横向 1650×900 mm）
        rot_frame = ttk.LabelFrame(root_frame, text="传感垫标准摆放说明", padding=10, style="Hospital.TLabelframe")
        rot_frame.pack(fill="x", pady=(0, 12))

        tk.Label(
            rot_frame,
            text="场地标准：长边(1650mm)平行靠墙/桌距 10–15cm，有扶手靠椅置于左侧短边外。\n"
                 "软件固定按横向 1650×900 mm 真实矩形比例显示与采集。",
            font=("Microsoft YaHei UI", 9),
            bg="#ffffff",
            fg="#495057",
            anchor="w",
            justify="left",
        ).pack(fill="x")

        # 底部按钮
        btn_row = ttk.Frame(root_frame, style="Hospital.TFrame")
        btn_row.pack(fill="x", side="bottom", pady=(4, 0))
        ttk.Button(btn_row, text="取消", command=self._on_close, style="Hospital.TButton").pack(side="right", padx=(10, 0))
        ttk.Button(btn_row, text="保存并连接", command=self._on_save, style="Success.TButton").pack(side="right")

    def _load_saved_to_ui(self):
        cfg = self.db.get_mat_config()
        if not cfg or cfg.get("is_simulated"):
            return
        saved_port = str(cfg.get("port") or "").strip()
        if saved_port and saved_port.upper() != "SIM_MAT":
            self.port_var.set(saved_port)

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
                    self.update_queue.put(("status", (dev, "检测到传感垫数据" if ok else "无有效帧")))
            except Exception as exc:
                self.update_queue.put(("error", str(exc)))

        threading.Thread(target=worker, daemon=True).start()

    def _poll_queue(self):
        self._poll_after_id = None
        if not self.dialog or not self.dialog.winfo_exists():
            return
        try:
            if not self.scan_status_label.winfo_exists():
                return
            while True:
                kind, data = self.update_queue.get_nowait()
                if kind == "ports":
                    self.available_ports = data
                    self._refresh_port_combo()
                    if data:
                        self.scan_status_label.config(text=f"✅ 发现 {len(data)} 个 COM 端口（正在检测数据流...）", foreground="#28a745")
                    else:
                        self.scan_status_label.config(text="⚠️ 未检测到传感垫 COM 端口，请检查 USB 线缆或驱动后点击【刷新扫描】", foreground="#d48806")
                elif kind == "status":
                    dev, st = data
                    self.port_status[dev] = st
                    self._refresh_port_combo()
                    if st in ("检测到传感垫数据", "已连接") and not self.port_var.get():
                        self.port_var.set(f"{dev} ({st})")
                elif kind == "error":
                    self.scan_status_label.config(text=f"❌ 串口扫描失败: {data}", foreground="#dc3545")
        except queue.Empty:
            pass
        except tk.TclError:
            return
        if self.dialog and self.dialog.winfo_exists():
            self._poll_after_id = self.dialog.after(120, self._poll_queue)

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
            preferred = next((it for it in items if "检测到传感垫数据" in it or "已连接" in it), items[0])
            self.port_var.set(preferred)

    def _on_save(self):
        port_name = self.port_var.get().split(" ")[0].strip() if self.port_var.get() else ""
        if not port_name or port_name.upper() == "SIM_MAT":
            messagebox.showwarning("未选择端口", "请先连接传感垫并选择一个可用的 COM 端口。", parent=self.dialog)
            return

        rot = 0
        self.db.save_mat_config(
            port=port_name,
            rotation_deg=rot,
            spec_id=DEFAULT_MAT_PROFILE.spec_id,
            is_simulated=False,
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
                "is_simulated": False,
            }
        }
        self._on_close()

    def _on_close(self):
        self._stop_probes.set()
        poll_id = getattr(self, "_poll_after_id", None)
        if poll_id is not None:
            try:
                if self.dialog and self.dialog.winfo_exists():
                    self.dialog.after_cancel(poll_id)
            except Exception:
                pass
            self._poll_after_id = None
        try:
            if self.dialog and self.dialog.winfo_exists():
                self.dialog.destroy()
        except Exception:
            pass
