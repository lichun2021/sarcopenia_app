#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
智能肌少症检测系统 - 压力传感器数据可视化界面
模块化重构版本 - 主UI控制器
"""

import tkinter as tk
from tkinter import ttk, scrolledtext, messagebox, filedialog
import threading
import queue
from pathlib import Path
from analysis_job import run_analysis
import time
import os
import json
import sqlite3
from datetime import datetime

# 导入自定义模块
from data_processor import DataProcessor
from visualization import HeatmapVisualizer
from device_config import DeviceConfigDialog, DeviceManager, DeviceConnectionWorker, read_device_config
from patient_manager_ui import PatientManagerDialog
from sarcopenia_database import db
from detection_wizard_ui import DetectionWizardDialog
from window_manager import WindowManager, WindowLevel, setup_fullscreen

# 导入 SarcNeuro Edge 相关模块
try:
    from sarcneuro_service import SarcNeuroEdgeService
    from data_converter import SarcopeniaDataConverter
    from patient_info_dialog import PatientInfoDialog
    SARCNEURO_AVAILABLE = True
except ImportError as e:
    from logger_utils import log_warn
    log_warn(f"SarcNeuro Edge 功能不可用: {e}", "INTEGRATION")
    SARCNEURO_AVAILABLE = False

class PressureSensorUI:
    """主UI控制器类"""
    
    def __init__(self, root):
        print("[DEBUG] PressureSensorUI.__init__开始")
        self.root = root
        
        # 先隐藏窗口，避免初始化时的闪烁
        print("[DEBUG] 隐藏窗口")
        self.root.withdraw()
        
        # 设置窗口标题
        self.root.title("智能肌少症检测系统 - 压力传感器可视化 (模块化版本)")
        
        # 设置背景和基本样式
        self.root.configure(bg='#ffffff')  # 纯白背景，医院风格
        
        # 启用双缓冲减少重绘闪烁
        self.root.option_add('*tearOff', False)
        
        # 设置窗口图标
        try:
            self.root.iconbitmap("icon.ico")
        except Exception:
            # 如果图标文件不存在，使用默认图标
            pass
        
        # 清理过期会话数据
        self._cleanup_expired_sessions()
        
        # 初始化多设备管理器
        self.device_manager = DeviceManager()
        self._connection_worker = None
        self._connection_request = 0
        self.device_connection_state = "idle"
        self.device_connection_error = None
        self.serial_interface = None  # 将根据当前设备动态获取
        self.data_processor = DataProcessor(array_rows=32, array_cols=32)
        self.visualizer = None  # 在UI设置后创建
        
        # 设备配置状态
        self.device_configured = False
        
        # SarcNeuro Edge 服务
        print("[DEBUG] 初始化SarcNeuro服务")
        self.sarcneuro_service = None
        self.init_sarcneuro_service()
        self._analysis_cancel = None
        print("[DEBUG] SarcNeuro服务初始化完成")
        
        # 患者和检测管理
        self.current_patient = None
        self.current_session = None
        self.detection_in_progress = False
        
        # 数据监控
        self.is_running = False
        self.update_thread = None
        self.data_rate = 0
        self.last_frame_count = 0
        self.last_time = time.time()
        self.last_data_time = time.time()
        self.auto_reconnect_enabled = True
        self.device_lost_warned = False  # 防止重复弹窗
        
        # 活动的检测向导引用
        self._active_detection_wizard = None
        
        # 界面设置
        self.setup_ui()
        # 延迟初始化可视化器，减少启动时间
        self.visualizer = None
        self._visualizer_initialized = False
        
        # 分阶段完成初始化以提升响应速度
        self._complete_initialization()
        
        # 在主循环空闲时初始化可视化器
        self.root.after_idle(self._lazy_init_visualizer)
    
    def _lazy_init_visualizer(self):
        """延迟初始化可视化器"""
        if not self._visualizer_initialized:
            self.setup_visualizer()
            self._visualizer_initialized = True
    
    def _complete_initialization(self):
        """分阶段完成初始化，提升启动响应速度"""
        # 第一阶段：立即显示窗口（100ms后）
        self.root.after(100, self._stage1_show_window)
    
    def _stage1_show_window(self):
        """第一阶段：显示窗口"""
        print("[DEBUG] 显示窗口并设置全屏")
        
        # 先显示窗口
        self.root.deiconify()
        
        # 设置全屏模式（在窗口显示后进行）
        setup_fullscreen(self.root, "智能肌少症检测系统 - 压力传感器可视化 (模块化版本)")
        
        # 显示启动状态
        print("[DEBUG] 显示启动状态")
        self._show_startup_status("🔄 正在初始化核心服务...")
        
        # 第二阶段：启动核心服务（300ms后，给窗口更多时间完成最大化）
        print("[DEBUG] 安排第二阶段启动")
        self.root.after(300, self._stage2_start_services)
        print("[DEBUG] _stage1_show_window完成")
    
    def _stage2_start_services(self):
        """第二阶段：启动核心服务"""
        # 更新启动状态
        self._show_startup_status("⚡ 启动数据更新服务...")
        
        # 启动更新循环
        self.start_update_loop()
        
        # 启动连接监控
        self.start_connection_monitor()
        
        # 第三阶段：集成扩展功能（400ms后）
        self.root.after(400, self._stage3_integrate_features)
    
    def _stage3_integrate_features(self):
        """第三阶段：集成扩展功能"""
        # 更新启动状态
        self._show_startup_status("🧠 集成智能分析功能...")
        
        # 集成肌少症分析功能
        self.integrate_sarcneuro_analysis()
        
        
        # 第四阶段：自动加载配置（600ms后）
        self.root.after(600, self._stage4_load_config)
    
    def _stage4_load_config(self):
        """第四阶段：加载设备配置"""
        # 更新启动状态
        self._show_startup_status("⚙️ 正在加载设备配置...")
        
        # 延迟加载配置，给用户看到状态
        self.root.after(200, self._finalize_startup)
    
    def _finalize_startup(self):
        """完成启动流程"""
        # 隐藏启动状态
        self._hide_startup_status()
        
        # 加载配置
        self.auto_load_or_show_config()
    
    def _show_startup_status(self, message):
        """显示启动状态信息"""
        if hasattr(self, 'status_bar') and self.status_bar:
            self.status_bar.config(text=message, foreground='blue')
    
    def _hide_startup_status(self):
        """隐藏启动状态信息"""
        if hasattr(self, 'status_bar') and self.status_bar:
            self.status_bar.config(text="系统就绪", foreground='green')
    
    def auto_load_or_show_config(self):
        """后台读取设备配置，Tk 线程负责展示结果。"""
        from concurrent.futures import Future
        pending = Future()
        self._device_config_load = pending

        def read_config():
            try:
                pending.set_result(read_device_config("device_config.db"))
            except Exception as exc:
                pending.set_exception(exc)

        def apply_config():
            if self._device_config_load is not pending:
                return
            if not pending.done():
                self.root.after(30, apply_config)
                return
            self._device_config_load = None
            try:
                configs = pending.result()
                if configs:
                    self._apply_device_config(configs)
                    self.log_message(f"[OK] 自动加载了 {len(configs)} 个设备配置")
                    return
            except Exception as exc:
                self.log_message(f"[ERROR] 读取设备配置失败：{exc}")
            self.show_device_config()

        threading.Thread(target=read_config, daemon=True).start()
        self.root.after(30, apply_config)

    def show_device_config(self):
        """显示设备配置对话框"""
        self._device_config_load = None
        skip_ports = []
        if self.device_connection_state == "connecting" or self.is_running:
            info = self.device_manager.get_current_device_info()
            if info:
                skip_ports = info.get('ports') or [info.get('port')]

        try:
            config_dialog = DeviceConfigDialog(self.root, skip_port_detection=skip_ports)
            device_configs = config_dialog.show_dialog()
        except (OSError, sqlite3.Error) as exc:
            messagebox.showerror("设备配置", f"无法打开设备配置：{exc}", parent=self.root)
            return
        
        if device_configs:
            self._apply_device_config(device_configs)
            self.log_message("[OK] 设备配置完成！")
        else:
            # 用户取消配置，显示警告但不退出程序
            if not self.device_configured:
                messagebox.showinfo("提示", "未配置硬件设备\n\n您仍可以使用以下功能：\n• CSV数据分析\n• 报告生成\n• 患者档案管理")
    
    def update_device_list(self):
        """更新设备选择列表"""
        device_list = self.device_manager.get_device_list()
        device_options = [f"{icon} {name}" for _, name, icon in device_list]
        self.device_combo['values'] = device_options
        
        if device_options:
            self.device_combo.config(state="readonly")
        else:
            self.device_combo.config(state="disabled")
    
    def _apply_device_config(self, configs):
        # 旧连接仍归工作线程所有，直到新请求接管并关闭它。
        manager = DeviceManager()
        manager.setup_devices(configs)
        self.device_manager = manager
        self.device_configured = bool(manager.devices)
        self.update_device_list()
        if manager.current_device:
            self.select_device_for_step(manager.current_device)

    def on_device_changed(self, event):
        selected = self.device_var.get()
        for device_id, name, icon in self.device_manager.get_device_list():
            if selected == f"{icon} {name}":
                self.select_device_for_step(device_id)
                break

    def _display_selected_device(self, device_id):
        info = self.device_manager.devices[device_id]
        self.device_manager.current_device = device_id
        self.serial_interface = self.device_manager.get_current_serial_interface()
        self.device_var.set(f"{info['icon']} {info['name']}")
        ports = info.get('ports') or [info.get('port')]
        self.port_info_label.config(text=f"端口: {', '.join(ports)}")
        self.auto_config_array_size(info['array_size'])
        if self.visualizer and hasattr(self.visualizer, "canvas"):
            self.visualizer.canvas.draw_idle()
        self.root.title(f"智能肌少症检测系统 - {info['icon']} {info['name']}")

    def select_device_for_step(self, device_id):
        """在 Tk 线程选择设备。返回 True 表示已提交或已连接。"""
        interface = self.device_manager.serial_interfaces.get(device_id)
        if interface is None:
            return False
        if self.serial_interface is interface and self.device_manager.current_device == device_id:
            if self.device_connection_state == "connecting" or (self.is_running and interface.is_connected()):
                return True
        self._display_selected_device(device_id)
        self.auto_reconnect_enabled = True
        self._request_device_connection()
        return True

    def auto_connect_device(self):
        if self.device_configured and self.device_manager.current_device:
            self.select_device_for_step(self.device_manager.current_device)

    def _request_device_connection(self, force=False):
        info = self.device_manager.get_current_device_info()
        ports = info.get('ports') or [info['port']]
        if self._connection_worker is None:
            self._connection_worker = DeviceConnectionWorker()
        self.is_running = False
        self.device_connection_state = "connecting"
        self._recovering_device = force
        self.device_connection_error = None
        self.status_label.config(text=f"正在连接 {info['name']}…", foreground="blue")
        ticket = self._connection_worker.request(self.serial_interface, ports, force=force)
        self._connection_request = ticket
        self.root.after(30, self._poll_device_connection, ticket)

    def _poll_device_connection(self, ticket):
        if ticket != self._connection_request:
            return
        result = self._connection_worker.result
        if result is None or result[0] != ticket:
            self.root.after(30, self._poll_device_connection, ticket)
            return
        _, active, error = result
        self.device_connection_error = error
        self.is_running = active is not None and active.is_connected()
        if error:
            # 目标 COM 不存在时，工作线程保留先前正常工作的设备。
            for device_id, interface in self.device_manager.serial_interfaces.items():
                if active is interface:
                    self._display_selected_device(device_id)
                    break
            else:
                self.is_running = False
                if active is not None:
                    self._connection_request = self._connection_worker.request(None, ())
            self.device_connection_state = "failed"
            self.status_label.config(text=f"连接失败：{error}", foreground="red")
            self.log_message(f"[ERROR] 连接失败：{error}")
            if self._recovering_device and self.auto_reconnect_enabled:
                self.show_device_lost_warning(self.device_manager.get_current_device_info())
            return
        self.device_connection_state = "connected"
        self.last_data_time = self.last_time = time.time()
        self.last_frame_count = active.get_frame_count()
        self.device_lost_warned = False
        self.status_label.config(text="🟢 已连接", foreground="green")
        self.log_message("[OK] 设备连接成功")

    def start_connection_monitor(self):
        """启动连接监控"""
        self.connection_monitor()
    
    def connection_monitor(self):
        """连接监控和自动重连"""
        try:
            if self.device_configured and self.is_running and self.auto_reconnect_enabled:
                if time.time() - self.last_data_time > 10 and not self.device_lost_warned:
                    self.device_lost_warned = True
                    self.log_message("[WARN] 数据接收超时，正在重新连接设备")
                    self._request_device_connection(force=True)

        except Exception as e:
            self.log_message(f"[ERROR] 连接监控出错: {e}")
        
        # 每5秒检查一次连接状态
        self.root.after(5000, self.connection_monitor)
    
    def show_device_lost_warning(self, device_info):
        """显示设备丢失警告"""
        ticket = self._connection_request

        def show_warning():
            if ticket != self._connection_request:
                return
            # 显示设备端口信息
            com_ports = device_info.get('com_ports', 1)
            if com_ports > 1:
                ports = device_info.get('ports', [])
                port_display = ', '.join(ports)
            else:
                port_display = device_info.get('port') or device_info.get('ports', ['未知'])[0]
            
            result = messagebox.askretrycancel(
                "设备连接丢失", 
                f"[WARN] 设备连接已丢失\n\n"
                f"设备: {device_info['icon']} {device_info['name']}\n"
                f"端口: {port_display}\n\n"
                f"请检查设备连接状态\n\n"
                f"点击'重试'继续尝试连接\n"
                f"点击'取消'停止重连"
            )
            
            if ticket != self._connection_request:
                return
            if result:
                self._request_device_connection(force=True)
            else:
                # 用户选择取消，停止重连
                self.auto_reconnect_enabled = False
                self.stop_connection()
                self.log_message("[INFO] 用户取消重连，已停止自动连接")
        
        # 在主线程中显示警告
        self.root.after(0, show_warning)
        
    def create_menubar(self):
        """创建医院风格的专业菜单栏"""
        menubar = tk.Menu(self.root, 
                         bg='#ffffff',       # 纯白背景，医院清洁风格
                         fg='#1a1a1a',       # 深黑色文字，最高对比度
                         activebackground='#f0f8ff',  # 极淡蓝色悬停，医疗风格
                         activeforeground='#0066cc',  # 专业医疗蓝色文字
                         font=('Microsoft YaHei UI', 12, 'normal'),  # 增大字体提高高度
                         borderwidth=0,      # 无边框，清洁感
                         relief='flat',      # 平滑无立体效果
                         selectcolor='#4a90e2',  # 选中时的蓝色
                         activeborderwidth=1,  # 悬停时细边框
                         disabledforeground='#888888',  # 禁用项灰色
                         postcommand=lambda: None)  # 减少自动展开行为
        self.root.config(menu=menubar)
        
        # 创建"文件"菜单 (医院风格配色)
        file_menu = tk.Menu(menubar, tearoff=0,
                           bg='#ffffff',        # 纯白背景，医院风格
                           fg='#37474f',        # 深灰色文字
                           activebackground='#e8f5e8',  # 淡绿色悬停（健康色调）
                           activeforeground='#2e7d32',   # 深绿色悬停文字
                           font=('Microsoft YaHei UI', 11),
                           borderwidth=1,
                           relief='solid',
                           selectcolor='#4caf50')
        menubar.add_cascade(label="  📄 文件  ", menu=file_menu, 
                          activebackground='#f0f8ff', activeforeground='#0066cc')
        
        # 添加文件菜单项
        file_menu.add_separator()
        file_menu.add_command(label="💾 导出AI分析日志", command=self.save_log)
        file_menu.add_command(label="📸 保存热力图快照", command=self.save_snapshot)
        file_menu.add_separator()
        file_menu.add_command(label="❌ 退出系统", command=self.on_closing)
        
        # 创建"检测"菜单（使用医疗蓝色主题）
        detection_menu = tk.Menu(menubar, tearoff=0,
                               bg='#ffffff',        # 纯白背景
                               fg='#37474f',        # 深灰色文字
                               activebackground='#e3f2fd',  # 淡蓝色悬停
                               activeforeground='#1976d2',   # 医疗蓝悬停文字
                               font=('Microsoft YaHei UI', 11),
                               borderwidth=1,
                               relief='solid',
                               selectcolor='#2196f3')
        menubar.add_cascade(label="  🔬 检测  ", menu=detection_menu, 
                          activebackground='#f0f8ff', activeforeground='#0066cc')
        
        # 添加检测菜单项
        detection_menu.add_command(label="🚀 开始检测", command=self.start_detection_process)
        detection_menu.add_separator()
        detection_menu.add_command(label="👥 患者档案管理", command=self.show_patient_manager)
        detection_menu.add_command(label="📋 检测会话管理", command=self.show_session_manager)
        detection_menu.add_command(label="📋 检测流程指导", command=self.show_detection_process_dialog)
        # detection_menu.add_separator()
        # detection_menu.add_command(label="⚙️ 设备配置管理", command=self.show_device_config)
        
        # 创建"设备"菜单（使用淡紫色医疗主题）
        device_menu = tk.Menu(menubar, tearoff=0,
                             bg='#ffffff',        # 纯白背景
                             fg='#37474f',        # 深灰色文字
                             activebackground='#f3e5f5',  # 淡紫色悬停
                             activeforeground='#7b1fa2',   # 深紫色悬停文字
                             font=('Microsoft YaHei UI', 11),
                             borderwidth=1,
                             relief='solid',
                             selectcolor='#9c27b0')
        menubar.add_cascade(label="  📱 设备  ", menu=device_menu,
                          activebackground='#f0f8ff', activeforeground='#0066cc')
        
        # 添加设备菜单项
        device_menu.add_command(label="🔍 设备配置", command=lambda: self.show_device_config())
  
        
        # 创建"分析"菜单（使用医疗红色主题）
        analysis_menu = tk.Menu(menubar, tearoff=0,
                              bg='#ffffff',        # 纯白背景
                              fg='#37474f',        # 深灰色文字
                              activebackground='#ffebee',  # 淡红色悬停
                              activeforeground='#c62828',   # 深红色悬停文字
                              font=('Microsoft YaHei UI', 11),
                              borderwidth=1,
                              relief='solid',
                              selectcolor='#f44336')
        menubar.add_cascade(label="  🧠 AI分析  ", menu=analysis_menu,
                          activebackground='#f0f8ff', activeforeground='#0066cc')
        
        # 添加分析菜单项
        analysis_menu.add_command(label="📄 导入CSV生成报告", command=self.import_csv_for_analysis)
        analysis_menu.add_command(label="🤖 Sarcneuro Edge服务状态", command=self.show_service_status)
        
        # 创建"帮助"菜单（使用医疗绿色主题）
        help_menu = tk.Menu(menubar, tearoff=0,
                           bg='#ffffff',        # 纯白背景
                           fg='#37474f',        # 深灰色文字
                           activebackground='#e8f5e8',  # 淡绿色悬停
                           activeforeground='#2e7d32',   # 深绿色悬停文字
                           font=('Microsoft YaHei UI', 11),
                           borderwidth=1,
                           relief='solid',
                           selectcolor='#4caf50')
        menubar.add_cascade(label="  ❓ 帮助  ", menu=help_menu,
                          activebackground='#f0f8ff', activeforeground='#0066cc')
        
        # 添加帮助菜单项
        help_menu.add_command(label="📖 操作指南手册", command=self.show_help_dialog)
        # help_menu.add_command(label="🚀 快速入门教程", command=lambda: messagebox.showinfo("快速入门", 
        #                         "智能肌少症检测系统快速入门:\n\n1️⃣ 设备配置\n   • 点击'设备配置'选择设备类型\n   • 配置COM端口连接\n\n2️⃣ 开始检测\n   • 确保设备连接正常\n   • 观察热力图实时显示\n\n3️⃣ 数据分析\n   • 查看右侧统计数据\n   • 保存检测快照和日志"))
        # help_menu.add_separator()
        # help_menu.add_command(label="🏥 产品介绍", command=lambda: messagebox.showinfo("产品介绍", 
        #                         "智能肌少症检测系统\n\n🔬 专业医疗设备\n• 压力传感器阵列技术\n• 实时数据可视化分析\n• 标准化检测流程\n\n🏥 适用场景\n• 医院康复科\n• 体检中心\n• 养老机构\n• 健康管理中心"))
        # help_menu.add_separator()
        # help_menu.add_command(label="🌐 官方网站", command=lambda: messagebox.showinfo("联系方式", 
        #                         "威海聚桥工业科技有限公司\n\n🌐 官方网站: www.jq-tech.com\n📧 技术支持: support@jq-tech.com\n📱 客服热线: 400-xxx-xxxx"))
        # help_menu.add_command(label="📞 技术支持", command=lambda: messagebox.showinfo("技术支持", 
        #                         "24小时技术支持服务:\n\n📧 邮箱: support@jq-tech.com\n📱 热线: 400-xxx-xxxx\n💬 微信: JQ-Tech-Support\n⏰ 服务时间: 7×24小时\n\n🔧 远程协助服务可用"))
        # help_menu.add_separator()
        help_menu.add_command(label="ℹ️ 关于本系统", command=self.show_about_dialog)
    
  

    def show_detection_process_dialog(self):
        """显示检测流程对话框"""
        dialog = WindowManager.create_managed_window(self.root, WindowLevel.DIALOG,
                                                   "检测流程说明", (750, 600))
        dialog.grab_set()
        dialog.transient(self.root)
        
        # 创建滚动文本框架
        main_frame = ttk.Frame(dialog, padding=20)
        main_frame.pack(fill=tk.BOTH, expand=True)
        
        # 标题
        title_label = ttk.Label(main_frame, text="[INFO] 智能肌少症检测系统 - 检测流程指南", 
                               font=("Arial", 14, "bold"))
        title_label.pack(pady=(0, 20))
        
        # 创建带滚动条的文本框
        text_frame = ttk.Frame(main_frame)
        text_frame.pack(fill=tk.BOTH, expand=True)
        
        text_widget = scrolledtext.ScrolledText(text_frame, wrap=tk.WORD, font=("Microsoft YaHei", 11))
        text_widget.pack(fill=tk.BOTH, expand=True)
        
        # 检测流程内容（之前的帮助内容）
        process_content = """
📋 标准化健康检测流程说明

本系统采用7步标准化检测流程，通过顺序检测降噪提升检测精准度，确保结果的准确性和可重复性。

🎯 检测目标
通过压力传感器阵列监测人体平衡能力、肌力表现和步态稳定性，综合评估肌少症风险。

⏱️ 检测流程（总时长约2-3分钟）

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

第一步：静坐检测（10秒）    🪑
──────────────────────────────────────────
• 请坐在检测区域，保持自然坐姿
• 双脚平放，身体放松  
• 系统将记录基础压力分布数据
• 用途：建立个人基准数据，排除外界干扰

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

第二步：起坐测试（5次重复）    🏃
──────────────────────────────────────────
• 从坐姿快速起立至完全站直
• 重复5次，动作要连贯有力
• 系统监测起立时的力量变化
• 用途：评估下肢肌力和协调性

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

第三步：静态站立（10秒）    🧍
──────────────────────────────────────────
• 双脚并拢，身体直立
• 目视前方，保持平衡
• 避免左右摇摆或前后晃动
• 用途：测试静态平衡能力

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

第四步：前后脚站立（10秒）    🦶
──────────────────────────────────────────
• 一脚在前，一脚在后，呈一条直线
• 保持身体平衡，不扶任何支撑物
• 可选择左脚或右脚在前
• 用途：测试动态平衡和本体感觉

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

第五步：双脚前后站立（10秒）    👣
──────────────────────────────────────────
• 双脚前后交替站立
• 每只脚轮流承重，类似走路预备姿势
• 保持上身稳定
• 用途：评估步态预备能力和平衡调节

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

第六步：握力检测    ✋
──────────────────────────────────────────
• 站在检测区域，使用握力计测量
• 双手各测量3次，取最高值
• 与压力传感器数据同步记录
• 用途：评估上肢肌力表现

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

第七步：4.5米步道折返    🚶
──────────────────────────────────────────
• 以正常速度行走4.5米
• 转身后返回起点
• 系统记录完整步态数据
• 用途：分析步态稳定性和行走能力

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

⚠️ 注意事项
• 检测过程中请穿着舒适、防滑的鞋子
• 如有身体不适或平衡困难，请立即停止检测
• 检测区域周围应有安全保护措施  
• 建议由专业人员陪同指导完成

📊 数据分析
系统将综合所有检测数据，通过AI算法分析：
• 静态平衡评分
• 动态平衡评分
• 肌力指数
• 步态稳定性指数
• 综合健康风险评估

🎯 检测意义
通过多维度数据融合，提供科学、客观的肌少症风险评估，为健康管理和康复训练提供数据支持。

💡 温馨提示
定期检测有助于及时发现健康问题，建议每月进行一次完整检测，跟踪健康状态变化。
        """
        
        text_widget.insert(tk.END, process_content.strip())
        text_widget.config(state=tk.DISABLED)
        
        # 关闭按钮
        btn_frame = ttk.Frame(main_frame)
        btn_frame.pack(pady=(15, 0))
        ttk.Button(btn_frame, text="关闭", command=dialog.destroy, width=15).pack()
    
    def show_help_dialog(self):
        """显示操作帮助对话框"""
        dialog = WindowManager.create_managed_window(self.root, WindowLevel.DIALOG,
                                                   "操作帮助", (700, 650))
        dialog.grab_set()
        
        dialog.transient(self.root)
        
        # 创建滚动文本框架
        main_frame = ttk.Frame(dialog, padding=20)
        main_frame.pack(fill=tk.BOTH, expand=True)
        
        # 标题
        title_label = ttk.Label(main_frame, text="❓ 智能肌少症检测系统 - 操作帮助", 
                               font=("Arial", 14, "bold"))
        title_label.pack(pady=(0, 20))
        
        # 创建带滚动条的文本框
        text_frame = ttk.Frame(main_frame)
        text_frame.pack(fill=tk.BOTH, expand=True)
        
        text_widget = scrolledtext.ScrolledText(text_frame, wrap=tk.WORD, font=("Microsoft YaHei", 11))
        text_widget.pack(fill=tk.BOTH, expand=True)
        
        # 操作帮助内容
        help_content = """
系统操作指南

本指南将帮助您快速掌握智能肌少症检测系统的各项功能和操作方法。

快速开始

1. 首次使用系统
   • 启动程序后会自动弹出设备配置对话框
   • 选择您的检测设备类型（32x32, 32x64, 32x96）
   • 配置COM端口和设备参数
   • 点击"确认配置"完成初始化

2. 设备连接
   • 确保压力传感器设备已正确连接电脑
   • 检查USB或串口线连接状态
   • 系统会自动检测并连接配置的设备
   • 连接成功后状态栏显示"已连接"

主界面操作

 热力图显示区域
   • 实时显示压力传感器数据的热力图
   • 颜色越红表示压力越大，越蓝表示压力越小
   • 支持32x32, 32x64, 32x96多种阵列规格
   • 自动适配显示比例和颜色映射

实时统计面板
   • 最大值：当前帧的最大压力值
   • 最小值：当前帧的最小压力值  
   • 平均值：所有传感器点的平均压力
   • 标准差：压力分布的离散程度
   • 有效点：非零压力点的数量

数据日志区域
   • 实时显示接收到的数据帧信息
   • 包含时间戳、帧编号、统计数据
   • JQ变换标识（已应用或原始数据）
   • 支持日志清除和保存功能

控制面板功能

设备管理
   • 设备选择：从下拉菜单选择当前使用的设备
   • 设备配置：重新配置设备参数和端口设置
   • 自动连接：系统会自动连接选择的设备
   • 连接监控：自动检测连接状态并尝试重连

功能按钮
   • 保存快照：保存当前热力图为PNG图片文件
   • 保存日志：将当前日志内容保存为文本文件
   • 清除日志：清空日志显示区域

菜单栏功能



其他菜单
   • 操作帮助：查看本操作指南（当前页面）
   • 关于系统：查看系统版本和开发信息

设备配置详解

支持的设备类型
   • 32x32阵列：标准检测模式，适用于静态平衡测试
   • 32x64阵列：扩展检测模式，适用于动态平衡测试
   • 32x96阵列：步道模式，适用于步态分析和行走测试

端口配置
   • 自动检测：系统会扫描可用的COM端口
   • 手动选择：可以指定特定的COM端口
   • 波特率：默认1,000,000 bps（无需修改）
   • 连接测试：配置时会自动测试端口连通性

性能优化设置

运行模式
   • 标准模式：run_ui.py - 20 FPS，平衡性能与稳定性
   • 快速模式：run_ui_fast.py - 100 FPS，高刷新率显示
   • 极速模式：run_ui_ultra.py - 200 FPS，极致响应速度

数据处理
   • JQ变换：威海聚桥工业科技专用数据变换算法
   • 自动应用于32x32和32x96阵列数据
   • 提供数据镜像翻转和重排序功能
   • 优化数据显示效果和分析精度

故障排除

常见问题
   • 设备无法连接：检查USB线缆和端口选择
   • 数据接收异常：确认设备电源和波特率设置
   • 热力图不更新：检查设备连接状态和数据流
   • 程序运行缓慢：尝试使用标准模式或重启程序

解决方案
   • 重启设备：断开并重新连接检测设备
   • 重新配置：通过"设备配置"重新设置参数
   • 端口切换：尝试不同的COM端口
   • 程序重启：关闭并重新启动检测软件

📞 技术支持

如果遇到无法解决的问题，请联系：
• 威海聚桥工业科技有限公司
• 技术支持邮箱：support@jq-tech.com
• 客服电话：400-xxx-xxxx

💡 使用技巧

✨ 提高检测精度
   • 确保检测环境安静无干扰
   • 检测前校准设备基准数据
   • 选择合适的数组大小和模式
   • 定期清洁传感器表面

   数据分析
   • 观察热力图的颜色分布模式
   • 关注压力峰值的位置和变化
   • 结合统计数据进行综合判断
   • 保存关键时刻的快照用于对比

🎯 检测建议
   • 建议连续检测获得更准确结果
   • 注意观察被检测者的动作规范性
   • 记录检测过程中的特殊情况
   • 定期备份检测档案和数据
        """
        
        text_widget.insert(tk.END, help_content.strip())
        text_widget.config(state=tk.DISABLED)  # 设为只读
        
        # 关闭按钮
        btn_frame = ttk.Frame(main_frame)
        btn_frame.pack(pady=(15, 0))
        ttk.Button(btn_frame, text="关闭", command=dialog.destroy, width=15).pack()

    def show_about_dialog(self):
        """显示美观的关于对话框"""
        dialog = WindowManager.create_managed_window(self.root, WindowLevel.DIALOG,
                                                   "关于 - 智能肌少症检测系统", (720, 650))
        dialog.grab_set()
        dialog.transient(self.root)
        
        # 设置对话框样式
        dialog.configure(bg='#f8f9fa')
        
        # 创建滚动框架
        canvas = tk.Canvas(dialog, bg='#f8f9fa', highlightthickness=0)
        scrollbar = ttk.Scrollbar(dialog, orient="vertical", command=canvas.yview)
        scrollable_frame = ttk.Frame(canvas)
        
        scrollable_frame.bind(
            "<Configure>",
            lambda e: canvas.configure(scrollregion=canvas.bbox("all"))
        )
        
        canvas.create_window((0, 0), window=scrollable_frame, anchor="nw")
        canvas.configure(yscrollcommand=scrollbar.set)
        
        # 主框架
        main_frame = ttk.Frame(scrollable_frame, padding=30)
        main_frame.pack(fill=tk.BOTH, expand=True)
        
        # 顶部装饰区域
        header_frame = tk.Frame(main_frame, bg='#2c3e50', height=120)
        header_frame.pack(fill=tk.X, pady=(0, 25))
        header_frame.pack_propagate(False)
        
        # 应用图标和标题 (在深色背景上)
        title_label = tk.Label(header_frame, text="🔬 智能肌少症检测系统", 
                               font=("Microsoft YaHei UI", 20, "bold"),
                               bg='#2c3e50', fg='#ffffff')
        title_label.pack(pady=(15, 5))
        
        subtitle_label = tk.Label(header_frame, text="Intelligent Sarcopenia Detection System", 
                                  font=("Arial", 12, "italic"),
                                  bg='#2c3e50', fg='#bdc3c7')
        subtitle_label.pack(pady=(0, 5))
        
        version_label = tk.Label(header_frame, text="压力传感器数据可视化界面 v1.2", 
                                font=("Microsoft YaHei UI", 10),
                                bg='#2c3e50', fg='#ecf0f1')
        version_label.pack(pady=(0, 15))
        
        # 系统信息卡片
        info_card = tk.Frame(main_frame, bg='#ffffff', relief='solid', bd=1)
        info_card.pack(fill=tk.X, pady=(0, 20))
        
        info_title = tk.Label(info_card, text="[INFO] 系统信息", 
                             font=("Microsoft YaHei UI", 14, "bold"),
                             bg='#ffffff', fg='#2c3e50')
        info_title.pack(anchor="w", padx=20, pady=(15, 10))
        
        # 创建信息网格
        info_grid_frame = tk.Frame(info_card, bg='#ffffff')
        info_grid_frame.pack(fill=tk.X, padx=20, pady=(0, 15))
        
        info_items = [
            ("🏷️ 软件版本:", "v1.2.0 模块化专业版", "#27ae60"),
            ("📐 支持阵列:", "32×32, 32×64, 32×96 多规格", "#9b59b6"),
            ("📅 开发时间:", "2024年 (持续更新中)", "#34495e"),
            ("💻 运行环境:", "Windows 10/11, Python 3.7+", "#16a085"),
            ("🌐 通信协议:", "串口 1000000 bps 高速传输", "#e74c3c"),
        ]
        
        for i, (label, value, color) in enumerate(info_items):
            row = i // 2
            col = (i % 2) * 3
            
            label_widget = tk.Label(info_grid_frame, text=label, 
                                   font=("Microsoft YaHei UI", 10, "bold"),
                                   bg='#ffffff', fg='#2c3e50')
            label_widget.grid(row=row, column=col, sticky="e", padx=(0, 8), pady=6)
            
            value_widget = tk.Label(info_grid_frame, text=value, 
                                   font=("Microsoft YaHei UI", 10),
                                   bg='#ffffff', fg=color)
            value_widget.grid(row=row, column=col+1, sticky="w", padx=(0, 30), pady=6)
        
        # 核心功能卡片
        features_card = tk.Frame(main_frame, bg='#ffffff', relief='solid', bd=1)
        features_card.pack(fill=tk.X, pady=(0, 20))
        
        features_title = tk.Label(features_card, text="⚡ 核心功能特性", 
                                 font=("Microsoft YaHei UI", 14, "bold"),
                                 bg='#ffffff', fg='#2c3e50')
        features_title.pack(anchor="w", padx=20, pady=(15, 10))
        
        features_frame = tk.Frame(features_card, bg='#ffffff')
        features_frame.pack(fill=tk.X, padx=20, pady=(0, 15))
        
        features_list = [
            "实时压力数据可视化热力图显示",
            "多设备智能配置和无缝切换管理系统",
            "标准化健康检测流程指导和档案管理",
            "智能端口检测和自动连接重连机制",
        ]
        
        for i, feature in enumerate(features_list):
            feature_label = tk.Label(features_frame, text=feature, 
                                    font=("Microsoft YaHei UI", 10),
                                    bg='#ffffff', fg='#2c3e50',
                                    justify=tk.LEFT, anchor="w")
            feature_label.pack(anchor="w", pady=3, padx=10)
        
        # 技术规格卡片
        specs_card = tk.Frame(main_frame, bg='#ffffff', relief='solid', bd=1)
        specs_card.pack(fill=tk.X, pady=(0, 20))
        
        specs_title = tk.Label(specs_card, text="⚙️ 技术规格", 
                              font=("Microsoft YaHei UI", 14, "bold"),
                              bg='#ffffff', fg='#2c3e50')
        specs_title.pack(anchor="w", padx=20, pady=(15, 10))
        
        specs_text = """
通信参数: 串口通信，波特率1,000,000 bps，帧头AA 55 03 99
阵列规格: 支持32×32(1024点)、32×64(2048点)、32×96(3072点)
数据精度: 8位无符号整数 (0-255)，压力范围0-60mmHg
刷新性能: 标准20FPS/快速100FPS/极速200FPS三种模式
系统要求: Windows 10/11，Python 3.7+，4GB内存，USB端口
数据处理: JQ变换算法，NumPy向量化计算，多线程架构
        """
        
        specs_label = tk.Label(specs_card, text=specs_text.strip(), 
                              font=("Consolas", 9),
                              bg='#ffffff', fg='#34495e',
                              justify=tk.LEFT, anchor="w")
        specs_label.pack(anchor="w", padx=20, pady=(0, 15))
        
        # 联系方式卡片
        # contact_card = tk.Frame(main_frame, bg='#2c3e50')
        # contact_card.pack(fill=tk.X, pady=(0, 20))
        
        # contact_title = tk.Label(contact_card, text="📞 联系方式与技术支持", 
        #                         font=("Microsoft YaHei UI", 14, "bold"),
        #                         bg='#2c3e50', fg='#ffffff')
        # contact_title.pack(anchor="w", padx=20, pady=(15, 10))
        
        # contact_info = [
        #     "🏢 威海聚桥工业科技有限公司",
        #     "🌐 官方网站: www.jq-tech.com",
        #     "📧 技术支持: support@jq-tech.com", 
        #     "📱 客服热线: 400-xxx-xxxx (工作日 9:00-18:00)",
        #     "📍 公司地址: 山东省威海市环翠区工业园区",
        #     "💬 微信客服: JQ-Tech-Support",
        # ]
        
        # for info in contact_info:
        #     info_label = tk.Label(contact_card, text=info, 
        #                          font=("Microsoft YaHei UI", 10),
        #                          bg='#2c3e50', fg='#ecf0f1')
        #     info_label.pack(anchor="w", padx=20, pady=2)
        
        # contact_bottom = tk.Label(contact_card, text="🤝 感谢您使用智能肌少症检测系统！", 
        #                          font=("Microsoft YaHei UI", 11, "bold"),
        #                          bg='#2c3e50', fg='#f1c40f')
        # contact_bottom.pack(anchor="center", pady=(10, 15))
        
        # 按钮区域
        # btn_frame = tk.Frame(main_frame, bg='#f8f9fa')
        # btn_frame.pack(pady=(0, 0))
        

        
        info_btn = tk.Button(main_frame, text="https://www.jq-tech.com", 
                            command=self.open_website,
                            font=("Microsoft YaHei UI", 11),
                            bg='#27ae60', fg='white',
                            # activebackground='#229954',
                            # activeforeground='white',
                            relief='flat', bd=0,
                            # padx=20, pady=8,
                            cursor='hand2')
        info_btn.pack(anchor="center", pady=10)
        
        # 打包滚动区域
        canvas.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")
        
        # 绑定鼠标滚轮事件（安全版本）
        def _on_mousewheel(event):
            try:
                if canvas.winfo_exists():
                    canvas.yview_scroll(int(-1*(event.delta/120)), "units")
            except tk.TclError:
                # 忽略widget已销毁的错误
                pass
        canvas.bind_all("<MouseWheel>", _on_mousewheel)
        
    def _setup_styles(self):
        """配置TTK样式（只执行一次）"""
        style = ttk.Style()
        style.theme_use('clam')  # 使用清洁的clam主题
        
        # 自定义医院风格样式
        style.configure('Hospital.TLabelframe', 
                       background='#ffffff',
                       foreground='#2c3e50',
                       borderwidth=1,
                       relief='solid')
        style.configure('Hospital.TLabelframe.Label', 
                       background='#ffffff',
                       foreground='#1976d2',
                       font=('Microsoft YaHei UI', 11, 'bold'))
        style.configure('Hospital.TFrame', background='#ffffff')
        style.configure('Hospital.TLabel', 
                       background='#ffffff',
                       foreground='#37474f',
                       font=('Microsoft YaHei UI', 10))
        style.configure('Hospital.TButton',
                       background='#f8f9fa',
                       foreground='#2c3e50',
                       borderwidth=1,
                       focuscolor='none',
                       font=('Microsoft YaHei UI', 9))
        style.map('Hospital.TButton',
                 background=[('active', '#e3f2fd'),
                           ('pressed', '#bbdefb')])
        
        # 成功按钮样式（绿色主题）
        style.configure('Success.TButton',
                       background='#28a745',
                       foreground='white',
                       borderwidth=2,
                       focuscolor='none',
                       font=('Microsoft YaHei UI', 10, 'bold'))
        style.map('Success.TButton',
                 background=[('active', '#218838'),
                           ('pressed', '#1e7e34')])
    
    def setup_ui(self):
        """设置用户界面"""
        # 创建菜单栏
        self.create_menubar()
        
        # 配置ttk样式为医院风格（使用全局缓存）
        if not hasattr(self.__class__, '_styles_configured'):
            self._setup_styles()
            self.__class__._styles_configured = True
        
        # 主框架 - 医院白色
        main_frame = ttk.Frame(self.root, style='Hospital.TFrame')
        main_frame.pack(fill=tk.BOTH, expand=True, padx=15, pady=15)
        
        # 顶部控制面板 - 医院风格
        control_frame = ttk.LabelFrame(main_frame, text="🎛️ 控制面板", 
                                     padding=15, style='Hospital.TLabelframe')
        control_frame.pack(fill=tk.X, pady=(0, 15))
        
        # 第一行：设备和连接控制
        # 设备选择
        ttk.Label(control_frame, text="设备:", style='Hospital.TLabel').grid(row=0, column=0, padx=(0, 8))
        self.device_var = tk.StringVar()
        self.device_combo = ttk.Combobox(control_frame, textvariable=self.device_var, 
                                       width=15, state="readonly",
                                       font=('Microsoft YaHei UI', 10))
        self.device_combo.grid(row=0, column=1, padx=(0, 15))
        self.device_combo.bind('<<ComboboxSelected>>', self.on_device_changed)
        
        # 设备配置按钮
        ttk.Button(control_frame, text="⚙️ 设备配置", 
                  command=self.show_device_config, 
                  style='Hospital.TButton').grid(row=0, column=2, padx=(0, 25))
        
        # 创建一个Frame用于右对齐患者信息
        right_frame = ttk.Frame(control_frame)
        right_frame.grid(row=0, column=10, sticky='e', padx=(0, 10))
        control_frame.columnconfigure(10, weight=1)  # 让这一列占据剩余空间
        
        # 状态标签 - 医院配色
        self.status_label = tk.Label(right_frame, text="⚙️ 未选择患者", 
                                   foreground="#ff6b35", bg='#ffffff',
                                   font=('Microsoft YaHei UI', 10, 'bold'))
        self.status_label.pack(side='right')
        
        # 端口信息显示
        self.port_info_label = tk.Label(control_frame, text="端口: 未知",
                                      bg='#ffffff', fg='#6c757d',
                                      font=('Microsoft YaHei UI', 9))
        self.port_info_label.grid(row=0, column=4, padx=(0, 15))
        
        # 快速检测按钮 - 在第一行右边
        self.start_detection_btn = ttk.Button(control_frame, text="🚀 快速检测", 
                                            command=self.start_detection_process,
                                            style='Success.TButton')
        self.start_detection_btn.grid(row=0, column=5, padx=(0, 15), sticky='e')
        
        # 生成报告按钮 - 在快速检测按钮旁边
        self.generate_report_btn = ttk.Button(control_frame, text="📊 生成报告", 
                                            command=self.generate_report_for_patient,
                                            style='Hospital.TButton')
        self.generate_report_btn.grid(row=0, column=6, padx=(0, 0), sticky='e')
        
        
        
        
        # 中间内容区域 - 医院白色背景
        content_frame = ttk.Frame(main_frame, style='Hospital.TFrame')
        content_frame.pack(fill=tk.BOTH, expand=True)
        
        # 左侧：热力图显示 - 医院风格边框
        self.plot_frame = ttk.LabelFrame(content_frame, 
                                       text="压力传感器热力图", 
                                       padding=15, style='Hospital.TLabelframe')
        self.plot_frame.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=(0, 15))
        
        # 右侧：数据日志和统计 - 医院白色
        right_frame = ttk.Frame(content_frame, style='Hospital.TFrame')
        right_frame.pack(side=tk.RIGHT, fill=tk.BOTH, padx=(0, 0))
        right_frame.config(width=550)  # 增加右侧面板宽度
        
        # 统计信息面板 - 医院风格
        stats_frame = ttk.LabelFrame(right_frame, text="实时统计", 
                                   padding=15, style='Hospital.TLabelframe')
        stats_frame.pack(fill=tk.X, pady=(0, 15))
        
        self.stats_labels = {}
        stats_items = [("最大值:", "max_value"),  ("平均值:", "mean_value"), 
                       ("标准差:", "std_value"), ("有效点:", "nonzero_count")]
        
        for i, (text, key) in enumerate(stats_items):
            row = i // 2
            col = (i % 2) * 2
            # 标签使用医院风格
            label_text = tk.Label(stats_frame, text=text, 
                                bg='#ffffff', fg='#495057',
                                font=('Microsoft YaHei UI', 10))
            label_text.grid(row=row, column=col, sticky="e", padx=(0, 8))
            
            # 数值使用突出颜色
            label = tk.Label(stats_frame, text="0", 
                           font=("Consolas", 11, "bold"),
                           bg='#ffffff', fg='#1976d2')
            label.grid(row=row, column=col+1, sticky="w", padx=(0, 25))
            self.stats_labels[key] = label
        
        # AI分析日志区域 - 占用整个空间
        ai_log_frame = ttk.LabelFrame(right_frame, text="AI 分析日志", 
                                    padding=(10, 5, 10, 5), style='Hospital.TLabelframe')
        ai_log_frame.pack(fill=tk.BOTH, expand=True)
        
        # AI日志控制按钮
        ai_btn_frame = ttk.Frame(ai_log_frame, style='Hospital.TFrame')
        ai_btn_frame.pack(fill=tk.X, pady=(0, 5))
        
        # AI分析状态标签
        ttk.Label(ai_btn_frame, text="AI分析状态", 
                 style='Hospital.TLabel').pack(side=tk.LEFT)
        
        # 清除AI日志按钮
        ttk.Button(ai_btn_frame, text="🗑️ 清除日志", 
                  command=self.clear_ai_log,
                  style='Hospital.TButton').pack(side=tk.RIGHT)
        
        self.ai_log_text = scrolledtext.ScrolledText(ai_log_frame, width=70,
                                                   font=("Consolas", 9),
                                                   bg='#f8f9ff',  # 淡蓝色背景
                                                   fg='#2c3e50',
                                                   selectbackground='#e3f2fd',
                                                   selectforeground='#1976d2',
                                                   insertbackground='#1976d2',
                                                   borderwidth=1,
                                                   relief='solid')
        self.ai_log_text.pack(fill=tk.BOTH, expand=True)
        
        # 底部状态栏 - 医院风格
        status_frame = ttk.Frame(main_frame, style='Hospital.TFrame')
        status_frame.pack(fill=tk.X, pady=(15, 0))
        
        # 创建状态栏背景
        status_bg = tk.Frame(status_frame, bg='#ffffff', height=35, relief='flat', bd=0)
        status_bg.pack(fill=tk.X)
        
        self.frame_count_label = tk.Label(status_bg, text="📦 接收帧数: 0",
                                        bg='#ffffff', fg='#495057',
                                        font=('Microsoft YaHei UI', 9))
        self.frame_count_label.pack(side=tk.LEFT, padx=(15, 0), pady=8)
        
        self.data_rate_label = tk.Label(status_bg, text="📈 数据速率: 0 帧/秒",
                                      bg='#ffffff', fg='#495057',
                                      font=('Microsoft YaHei UI', 9))
        self.data_rate_label.pack(side=tk.RIGHT, padx=(0, 15), pady=8)
        
        # 启动状态指示器
        self.status_bar = tk.Label(status_bg, text="🔄 正在启动系统...",
                                 bg='#ffffff', fg='#007bff',
                                 font=('Microsoft YaHei UI', 9, 'bold'))
        self.status_bar.pack(side=tk.LEFT, padx=(30, 0), pady=8)
    
    def setup_visualizer(self):
        """设置可视化模块"""
        array_info = self.data_processor.get_array_info()
        self.visualizer = HeatmapVisualizer(
            self.plot_frame, 
            array_rows=array_info['rows'], 
            array_cols=array_info['cols']
        )
        
        # 延迟触发布局更新，确保窗口最大化完成后热力图获取正确尺寸
        def trigger_resize():
            if self.visualizer and hasattr(self.visualizer, 'canvas'):
                canvas_widget = self.visualizer.canvas.get_tk_widget()
                
                # 强制更新布局获取最新的canvas尺寸
                canvas_widget.update_idletasks()
                
                # 获取canvas当前尺寸
                canvas_width = canvas_widget.winfo_width()
                canvas_height = canvas_widget.winfo_height()
                
                print(f"[DEBUG] 热力图初始化时canvas尺寸: {canvas_width}x{canvas_height}")
                
                # 如果canvas尺寸太小，说明窗口还没完全最大化，再等待
                if canvas_width < 100 or canvas_height < 100:
                    print("[DEBUG] canvas尺寸太小，窗口可能还在最大化中，再等待200ms")
                    self.root.after(200, trigger_resize)
                    return
                
                # 触发matplotlib的resize事件，让热力图适应正确的canvas尺寸
                try:
                    self.visualizer.canvas.resize(canvas_width, canvas_height)
                except:
                    # 如果resize方法不存在，尝试重新绘制
                    try:
                        self.visualizer.fig.set_size_inches(canvas_width/100, canvas_height/100)
                        self.visualizer.fig.tight_layout()
                    except:
                        pass
                self.visualizer.canvas.draw_idle()
        
        # 延迟500ms执行，等待窗口最大化完全完成
        self.root.after(500, trigger_resize)
        
    def auto_config_array_size(self, array_size_str):
        """自动配置数组大小"""
        try:
            if array_size_str == "32x32":
                rows, cols = 32, 32
            elif array_size_str == "32x64":
                rows, cols = 32, 64
            elif array_size_str == "32x96":
                rows, cols = 32, 96
            else:
                self.log_message(f"[ERROR] 不支持的阵列大小: {array_size_str}")
                return
            
            # 更新数据处理器
            self.data_processor.set_array_size(rows, cols)
            
            # 更新可视化器
            if self.visualizer:
                self.visualizer.set_array_size(rows, cols)
                
                # 强制重新布局热力图
                if hasattr(self.visualizer, 'canvas'):
                    # 获取新的图形对象
                    fig = self.visualizer.get_figure()
                    
                    # 更新画布大小
                    self.visualizer.canvas.figure = fig
                    
                    # 强制重绘
                    self.visualizer.canvas.draw()
                    
                    # 更新Tkinter容器
                    if hasattr(self.visualizer.canvas, 'get_tk_widget'):
                        tk_widget = self.visualizer.canvas.get_tk_widget()
                        tk_widget.update_idletasks()
            
            # 更新标题
            self.plot_frame.config(text=f"压力传感器热力图 ({rows}x{cols})")
            
            # 更新整个绘图框架的布局
            self.plot_frame.update_idletasks()
            
            self.log_message(f"[OK] 已自动配置阵列大小: {rows}x{cols}")
            
        except Exception as e:
            self.log_message(f"[ERROR] 自动配置阵列大小失败: {e}")
            
    def save_snapshot(self):
        """保存热力图快照"""
        try:
            from datetime import datetime
            import os
            
            # 直接保存到当前目录，不弹窗选择
            timestamp = datetime.now().strftime('%Y%m%d_%H%M%S')
            device_info = self.device_manager.get_current_device_info()
            device_name = device_info.get('name', 'Unknown') if device_info else 'Unknown'
            
            filename = f"压力传感器_{device_name}_{timestamp}.png"
            
            if self.visualizer.save_snapshot(filename):
                self.log_message(f"📸 快照已保存: {filename}")
            else:
                self.log_message("[ERROR] 保存快照失败")
        except Exception as e:
            self.log_message(f"[ERROR] 保存快照出错: {e}")
    
            
    def save_log(self):
        """保存AI分析日志"""
        try:
            from datetime import datetime
            
            # 直接保存到当前目录，不弹窗选择
            timestamp = datetime.now().strftime('%Y%m%d_%H%M%S')
            
            filename = f"AI分析日志_{timestamp}.txt"
            
            with open(filename, 'w', encoding='utf-8') as f:
                if hasattr(self, 'ai_log_text'):
                    f.write(self.ai_log_text.get("1.0", tk.END))
                else:
                    f.write("AI分析日志为空\n")
            self.log_ai_message(f"[OK] AI分析日志已保存: {filename}")
        except Exception as e:
            self.log_ai_message(f"[ERROR] 保存日志失败: {e}")
            
            
    def stop_connection(self):
        self.is_running = False
        self.device_connection_state = "idle"
        if self._connection_worker is not None:
            self._connection_request = self._connection_worker.request(None, ())
        self.status_label.config(text="⚫ 未连接", foreground="red")
        self.log_message("[INFO] 连接已断开")

    def start_update_loop(self):
        """启动数据更新循环"""
        self.update_data()
        
    def update_data(self):
        """数据更新循环 - 从串口接口获取数据并处理"""
        try:
            if self.is_running and self.serial_interface.is_connected():
                # 使用批量获取，减少函数调用开销
                frame_data_list = self.serial_interface.get_multiple_data(max_count=10)
                
                if frame_data_list:
                    # 更新数据接收时间
                    self.last_data_time = time.time()
                    self.device_lost_warned = False  # 重置警告状态
                    
                    # 先检查设备信息并设置正确的数组大小
                    device_info = self.device_manager.get_current_device_info()
                    if device_info and device_info.get('com_ports', 1) > 1:
                        # 多端口设备，先设置正确的数组大小
                        com_ports = device_info.get('com_ports', 1)
                        if com_ports == 2:
                            self.data_processor.set_array_size(32, 64)  # 32x64: 左右拼接两个32x32
                        elif com_ports == 3:
                            self.data_processor.set_array_size(32, 96)  # 32x96: 左右拼接三个32x32
                    
                    # 只处理最新的帧，丢弃过旧的数据以减少延迟
                    frame_data = frame_data_list[-1]  # 取最新帧
                    
                    # 调试：检查多端口设备的数据
                    if device_info and device_info.get('com_ports', 1) > 1:
                        com_ports = device_info.get('com_ports', 1)
                        expected_length = com_ports * 1024
                        actual_length = len(frame_data.get('data', b''))
                            
                    
                    # 正确的JQ转换逻辑：
                    # 单端口设备：这里需要JQ转换（原始数据→JQ转换→热力图）
                    # 多端口设备：这里不需要JQ转换（已在合并时对每个端口进行了JQ转换）
                    if device_info:
                        com_ports = device_info.get('com_ports', 1)
                        if com_ports == 1:
                            enable_jq = True
                            jq_reason = "单端口设备需要JQ转换"
                        else:
                            enable_jq = False
                            jq_reason = f"多端口设备({com_ports}端口)已在合并时JQ转换"
                    else:
                        enable_jq = True
                        jq_reason = "默认启用JQ转换"
                    
                    processed_data = self.data_processor.process_frame_data(frame_data, enable_jq)
                    
                    
                    if 'error' not in processed_data:
                        # 更新可视化显示
                        matrix_2d = processed_data['matrix_2d']
                        statistics = processed_data['statistics']
                        
                        # 确保可视化器已初始化
                        if self.visualizer is not None:
                            self.visualizer.update_data(matrix_2d, statistics)
                        elif not self._visualizer_initialized:
                            # 触发延迟初始化
                            self._lazy_init_visualizer()
                        
                        # 更新统计显示和日志
                        self.update_statistics_display(statistics)
                        self.log_processed_data(processed_data)
                        
                        # 显示丢弃的帧数（如果有）- 已禁用日志
                        dropped_frames = len(frame_data_list) - 1
                        # 移除丢帧日志信息，避免日志冗余
                    else:
                        # 详细的错误调试信息
                        error_msg = processed_data['error']
                        frame_info = processed_data.get('original_frame', {})
                        data_length = len(frame_info.get('data', b'')) if 'data' in frame_info else 0
                        data_type = type(frame_info.get('data', None)).__name__
                        
                        self.log_message(f"[ERROR] Data processing error: {error_msg}")
                        self.log_message(f"[DEBUG] Frame info - length: {data_length}, type: {data_type}")
                        
                        # 如果是字符串错误，显示前50个字符的十六进制
                        if 'data' in frame_info:
                            data_sample = frame_info['data']
                            if isinstance(data_sample, bytes):
                                hex_sample = data_sample[:20].hex()
                                self.log_message(f"[DEBUG] Data sample (hex): {hex_sample}")
                            elif isinstance(data_sample, str):
                                self.log_message(f"[DEBUG] String data detected: {repr(data_sample[:50])}")
                            else:
                                self.log_message(f"[DEBUG] Data type: {type(data_sample)}")
                        
                        # 获取当前设备信息
                        if device_info:
                            self.log_message(f"[DEBUG] Device info - ports: {device_info.get('com_ports', 1)}, "
                                           f"array_size: {device_info.get('array_size', 'unknown')}")
                        
                        # 获取数据处理器状态
                        self.log_message(f"[DEBUG] Processor - array: {self.data_processor.array_rows}x{self.data_processor.array_cols}")
                
                # 计算数据速率
                self.calculate_data_rate()
                
        except Exception as e:
            self.log_message(f"[ERROR] 更新数据时出错: {e}")
        
        # 继续更新循环 (22ms ≈ 45 FPS，平衡性能和响应速度)
        self.root.after(22, self.update_data)
    
    def update_statistics_display(self, statistics):
        """更新统计信息显示（节流以提高性能）"""
        try:
            # 节流：每100ms更新一次统计显示，减少UI操作频率
            current_time = time.time()
            if not hasattr(self, '_last_stats_update') or current_time - self._last_stats_update >= 0.1:
                for key, label in self.stats_labels.items():
                    if key in statistics:
                        value = statistics[key]
                        if isinstance(value, float):
                            label.config(text=f"{value:.1f}")
                        else:
                            label.config(text=str(value))
                self._last_stats_update = current_time
        except Exception as e:
            self.log_message(f"[ERROR] 更新统计显示出错: {e}")
            
    def log_processed_data(self, processed_data):
        """记录处理后的数据日志（已禁用帧数据日志）"""
        # 帧数据日志已被移除，只保留必要的错误信息
        pass
            
    def calculate_data_rate(self):
        """计算数据速率"""
        try:
            current_time = time.time()
            current_frame_count = self.serial_interface.get_frame_count()
            
            if current_time - self.last_time >= 0.5:  # 更频繁的速率更新
                frame_diff = current_frame_count - self.last_frame_count
                time_diff = current_time - self.last_time
                self.data_rate = int(frame_diff / time_diff) if time_diff > 0 else 0
                self.last_frame_count = current_frame_count
                self.last_time = current_time
                
                # 更新状态栏（减少字符串格式化）
                if not hasattr(self, '_last_displayed_count') or current_frame_count != self._last_displayed_count:
                    self.frame_count_label.config(text=f"📦 接收帧数: {current_frame_count}")
                    self._last_displayed_count = current_frame_count
                
                if not hasattr(self, '_last_displayed_rate') or self.data_rate != self._last_displayed_rate:
                    self.data_rate_label.config(text=f"📈 数据速率: {self.data_rate} 帧/秒")
                    self._last_displayed_rate = self.data_rate
        except:
            pass
                

            
    def toggle_log_pause(self):
        """切换日志暂停/继续状态（保留兼容性）"""
        # 已移除设备日志，此方法保留用于兼容性
        pass

    def _force_log_message(self, message):
        """强制记录日志消息（重定向到AI日志）"""
        # 将强制日志重定向到AI日志
        self.log_ai_message(message)

    def log_message(self, message):
        """添加日志消息（重定向到AI日志）"""
        # 将设备日志重定向到AI日志
        self.log_ai_message(message)
    
    def log_ai_message(self, message):
        """添加AI分析日志消息（优化性能）"""
        # 限制日志频率，避免过多的UI更新
        if not hasattr(self, '_last_log_time'):
            self._last_log_time = 0
            self._log_queue = []
        
        current_time = time.time()
        
        # 将消息加入队列
        self._log_queue.append(message)
        
        # 每100ms批量处理一次日志
        if current_time - self._last_log_time >= 0.1:
            self._last_log_time = current_time
            # 批量处理队列中的日志
            self.root.after(0, self._flush_log_queue)
    
    def _flush_log_queue(self):
        """批量刷新日志队列"""
        if not hasattr(self, '_log_queue') or not self._log_queue:
            return
        
        if hasattr(self, 'ai_log_text'):
            timestamp = datetime.now().strftime("%H:%M:%S")
            
            # 批量插入所有待处理的日志
            batch_content = ""
            for msg in self._log_queue:
                batch_content += f"[{timestamp}] {msg}\n"
            
            self.ai_log_text.insert(tk.END, batch_content)
            self.ai_log_text.see(tk.END)
            
            # 限制日志行数
            lines = self.ai_log_text.get("1.0", tk.END).count('\n')
            if lines > 500:
                self.ai_log_text.delete("1.0", "50.0")
        
        # 清空队列
        self._log_queue.clear()
        
    def clear_log(self):
        """清除日志（保留兼容性）"""
        # 已移除设备日志，此方法保留用于兼容性
        pass
    
    def clear_ai_log(self):
        """清除AI分析日志"""
        if hasattr(self, 'ai_log_text'):
            self.ai_log_text.delete("1.0", tk.END)
            self.log_ai_message("📝 AI分析日志已清除")
        
    def integrate_sarcneuro_analysis(self):
        """集成肌少症分析功能"""
        try:
            from integration_ui import integrate_sarcneuro_analysis
            # 传递正确的参数类型
            integrate_sarcneuro_analysis(self)
            print("[OK] 肌少症分析功能集成成功")
        except Exception as e:
            print(f"[WARN] 肌少症分析功能集成失败: {e}")
            # 不影响主程序运行，继续使用原有功能
            self.sarcneuro_panel = None
    
    def _cleanup_expired_sessions(self):
        """清理过期的会话数据"""
        try:
            # 获取今天的日期
            today = datetime.now().strftime('%Y-%m-%d')
            
            # 由于没有get_all_test_sessions方法，我们需要通过其他方式清理
            # 这里可以通过SQL直接清理，或者后续完善数据库接口
            # 暂时跳过此功能，避免影响系统启动
            print(f"[INFO] 过期会话清理功能暂时跳过")
                
        except Exception as e:
            print(f"[ERROR] 清理过期会话失败: {e}")
    
    # ============= SarcNeuro Edge AI 分析功能 =============
    
    def init_sarcneuro_service(self):
        """初始化 SarcNeuro Edge 服务"""
        if not SARCNEURO_AVAILABLE:
            return
            
        try:
            # 使用标准服务管理器
            self.sarcneuro_service = SarcNeuroEdgeService()
            self.data_converter = SarcopeniaDataConverter()
            print("[OK] SarcNeuro Edge 服务初始化完成")
        except Exception as e:
            print(f"[WARN] SarcNeuro Edge 服务初始化失败: {e}")
            self.sarcneuro_service = None
            self.data_converter = None
    
    def show_patient_info_dialog(self, csv_file_path):
        """显示患者信息收集对话框 - 医院风格"""
        import os
        import re
        
        dialog = WindowManager.create_managed_window(self.root, WindowLevel.DIALOG,
                                                   "AI肌少症分析 - 患者信息录入", (500, 650))
        dialog.grab_set()
        dialog.transient(self.root)
        
        # 设置窗口图标
        try:
            dialog.iconbitmap("icon.ico")
        except:
            pass
        
        # 设置医院风格背景色
        dialog.config(bg='#f8f9fa')
        
        result = {}
        
        # 从文件名尝试解析基本信息
        filename = os.path.basename(csv_file_path)
        filename_without_ext = os.path.splitext(filename)[0]
        
        default_name = ""
        default_age = ""
        default_activity = ""
        
        try:
            # 解析文件名格式: 姓名-活动描述-年龄岁.csv
            pattern = r'^(.+?)-(.+?)-(\d+)岁?$'
            match = re.match(pattern, filename_without_ext)
            if match:
                default_name = match.group(1).strip()
                default_activity = match.group(2).strip()
                default_age = str(match.group(3))
        except:
            pass
        
        # 主框架 - 医院风格
        main_frame = tk.Frame(dialog, bg='#ffffff', relief='raised', bd=1, padx=20, pady=15)
        main_frame.pack(fill=tk.BOTH, expand=True, padx=10, pady=10)
        
        # 标题 - 医疗专业风格
        title_label = tk.Label(main_frame, 
                              text="[AI] 智能肌少症风险分析", 
                              font=("Microsoft YaHei", 16, "bold"),
                              bg='#ffffff', fg='#1a472a')
        title_label.pack(pady=(0, 5))
        
        subtitle_label = tk.Label(main_frame, 
                                 text="请完整填写患者信息以确保分析准确性", 
                                 font=("Microsoft YaHei", 10),
                                 bg='#ffffff', fg='#666666')
        subtitle_label.pack(pady=(0, 15))
        
        # 文件信息区域
        file_frame = tk.LabelFrame(main_frame, text=" 数据文件信息 ", 
                                  font=("Microsoft YaHei", 10, "bold"),
                                  bg='#ffffff', fg='#2c5282',
                                  relief='groove', bd=2, padx=15, pady=10)
        file_frame.pack(fill=tk.X, pady=(0, 10))
        
        file_label = tk.Label(file_frame, text=f"CSV文件: {filename}", 
                             font=("Consolas", 9), bg='#ffffff', fg='#4a5568')
        file_label.pack(anchor=tk.W)
        
        # 患者基本信息区域
        info_frame = tk.LabelFrame(main_frame, text=" 患者基本信息 (*必填) ", 
                                  font=("Microsoft YaHei", 10, "bold"),
                                  bg='#ffffff', fg='#2c5282',
                                  relief='groove', bd=2, padx=15, pady=15)
        info_frame.pack(fill=tk.X, pady=(0, 10))
        
        # 网格配置
        info_frame.grid_columnconfigure(1, weight=1)
        
        # 姓名
        tk.Label(info_frame, text="患者姓名 *:", font=("Microsoft YaHei", 10, "bold"),
                bg='#ffffff', fg='#2d3748', width=12, anchor='e').grid(row=0, column=0, sticky="e", padx=(0, 15), pady=8)
        name_var = tk.StringVar(value=default_name)
        name_entry = tk.Entry(info_frame, textvariable=name_var, font=("Microsoft YaHei", 10),
                             width=20, relief='solid', bd=1)
        name_entry.grid(row=0, column=1, sticky="w", pady=8)
        
        # 年龄
        tk.Label(info_frame, text="年龄 *:", font=("Microsoft YaHei", 10, "bold"),
                bg='#ffffff', fg='#2d3748', width=12, anchor='e').grid(row=1, column=0, sticky="e", padx=(0, 15), pady=8)
        age_var = tk.StringVar(value=default_age)
        age_frame = tk.Frame(info_frame, bg='#ffffff')
        age_frame.grid(row=1, column=1, sticky="w", pady=8)
        age_entry = tk.Entry(age_frame, textvariable=age_var, font=("Microsoft YaHei", 10),
                            width=10, relief='solid', bd=1)
        age_entry.pack(side=tk.LEFT)
        tk.Label(age_frame, text="岁", font=("Microsoft YaHei", 10),
                bg='#ffffff', fg='#666666').pack(side=tk.LEFT, padx=(5, 0))
        
        # 性别
        tk.Label(info_frame, text="性别 *:", font=("Microsoft YaHei", 10, "bold"),
                bg='#ffffff', fg='#2d3748', width=12, anchor='e').grid(row=2, column=0, sticky="e", padx=(0, 15), pady=8)
        gender_var = tk.StringVar(value="MALE")
        gender_frame = tk.Frame(info_frame, bg='#ffffff')
        gender_frame.grid(row=2, column=1, sticky="w", pady=8)
        tk.Radiobutton(gender_frame, text="男", variable=gender_var, value="MALE",
                      font=("Microsoft YaHei", 10), bg='#ffffff', fg='#2d3748',
                      selectcolor='#e6fffa', activebackground='#ffffff').pack(side=tk.LEFT)
        tk.Radiobutton(gender_frame, text="女", variable=gender_var, value="FEMALE",
                      font=("Microsoft YaHei", 10), bg='#ffffff', fg='#2d3748',
                      selectcolor='#e6fffa', activebackground='#ffffff').pack(side=tk.LEFT, padx=(20, 0))
        
        # 身高（可选）
        tk.Label(info_frame, text="身高:", font=("Microsoft YaHei", 10),
                bg='#ffffff', fg='#666666', width=12, anchor='e').grid(row=3, column=0, sticky="e", padx=(0, 15), pady=8)
        height_var = tk.StringVar()
        height_frame = tk.Frame(info_frame, bg='#ffffff')
        height_frame.grid(row=3, column=1, sticky="w", pady=8)
        height_entry = tk.Entry(height_frame, textvariable=height_var, font=("Microsoft YaHei", 10),
                               width=10, relief='solid', bd=1)
        height_entry.pack(side=tk.LEFT)
        tk.Label(height_frame, text="cm", font=("Microsoft YaHei", 10),
                bg='#ffffff', fg='#666666').pack(side=tk.LEFT, padx=(5, 0))
        
        # 体重（可选）
        tk.Label(info_frame, text="体重:", font=("Microsoft YaHei", 10),
                bg='#ffffff', fg='#666666', width=12, anchor='e').grid(row=4, column=0, sticky="e", padx=(0, 15), pady=8)
        weight_var = tk.StringVar()
        weight_frame = tk.Frame(info_frame, bg='#ffffff')
        weight_frame.grid(row=4, column=1, sticky="w", pady=8)
        weight_entry = tk.Entry(weight_frame, textvariable=weight_var, font=("Microsoft YaHei", 10),
                               width=10, relief='solid', bd=1)
        weight_entry.pack(side=tk.LEFT)
        tk.Label(weight_frame, text="kg", font=("Microsoft YaHei", 10),
                bg='#ffffff', fg='#666666').pack(side=tk.LEFT, padx=(5, 0))
        
        # 测试信息区域
        test_frame = tk.LabelFrame(main_frame, text=" 检测配置信息 ", 
                                  font=("Microsoft YaHei", 10, "bold"),
                                  bg='#ffffff', fg='#2c5282',
                                  relief='groove', bd=2, padx=15, pady=15)
        test_frame.pack(fill=tk.X, pady=(0, 10))
        
        # 网格配置
        test_frame.grid_columnconfigure(1, weight=1)
        
        # 测试项目选择（下拉框）
        tk.Label(test_frame, text="测试项目:", font=("Microsoft YaHei", 10, "bold"),
                bg='#ffffff', fg='#2d3748', width=12, anchor='e').grid(row=0, column=0, sticky="e", padx=(0, 15), pady=8)
        
        # 测试类型选项
        test_type_options = [
            ("COMPREHENSIVE", "综合评估"),
            ("WALK_4_LAPS", "步道4圈"),
            ("WALK_7_LAPS", "步道7圈"),
            ("STAND_LEFT", "左脚站立"),
            ("STAND_RIGHT", "右脚站立"),
            ("SIT_TO_STAND_5", "起坐5次")
        ]
        
        test_type_var = tk.StringVar(value="综合评估")
        test_type_combo = ttk.Combobox(test_frame, textvariable=test_type_var, 
                                      values=[text for _, text in test_type_options],
                                      state="readonly", width=18, font=("Microsoft YaHei", 10))
        test_type_combo.grid(row=0, column=1, sticky="w", pady=8)
        
        # 活动描述已移除，直接使用默认值
        
        # 按钮区域 - 医院风格
        button_frame = tk.Frame(main_frame, bg='#ffffff')
        button_frame.pack(fill=tk.X, pady=(15, 15))
        
        def on_confirm():
            # 验证必填字段
            if not name_var.get().strip():
                messagebox.showerror("输入错误", "请输入患者姓名", parent=dialog)
                name_entry.focus()
                return
            
            if not age_var.get().strip():
                messagebox.showerror("输入错误", "请输入患者年龄", parent=dialog)
                age_entry.focus()
                return
            
            try:
                age = int(age_var.get())
                if age <= 0 or age > 150:
                    raise ValueError()
            except ValueError:
                messagebox.showerror("输入错误", "请输入有效的年龄（1-150）", parent=dialog)
                age_entry.focus()
                return
            
            # 获取选中的测试类型（从下拉框）
            selected_text = test_type_combo.get()
            if not selected_text:
                messagebox.showerror("选择错误", "请选择测试项目", parent=dialog)
                return
            
            # 查找对应的API值
            primary_type = "COMPREHENSIVE"
            selected_name = selected_text
            for api_val, cn_name in test_type_options:
                if cn_name == selected_text:
                    primary_type = api_val
                    selected_name = cn_name
                    break
            
            selected_types = [primary_type]
            selected_names = [selected_name]
            
            # 构建患者信息
            result['patient_info'] = {
                'name': name_var.get().strip(),
                'age': age,
                'gender': gender_var.get(),
                'height': height_var.get().strip() if height_var.get().strip() else None,
                'weight': weight_var.get().strip() if weight_var.get().strip() else None,
                'test_date': datetime.now().strftime("%Y-%m-%d"),
                'test_type': primary_type,  # 主要测试类型
                'test_types': selected_types,  # 所有选中的测试类型
                'test_names': selected_names,  # 中文测试名称
                'notes': default_activity if default_activity else '从CSV文件导入的数据',
                'created_time': datetime.now().isoformat()
            }
            
            dialog.destroy()
        
        def on_cancel():
            dialog.destroy()
            
        # 医院风格按钮 - 居中显示
        cancel_btn = tk.Button(button_frame, text="取消", command=on_cancel,
                              font=("Microsoft YaHei", 11), 
                              bg='#dc3545', fg='white', relief='raised', bd=2,
                              activebackground='#c82333', activeforeground='white',
                              cursor='hand2', width=8, height=1)
        cancel_btn.pack(side=tk.LEFT, padx=(80, 15), pady=5)
        
        confirm_btn = tk.Button(button_frame, text="开始AI分析", command=on_confirm,
                               font=("Microsoft YaHei", 11, "bold"), 
                               bg='#28a745', fg='white', relief='raised', bd=2,
                               activebackground='#218838', activeforeground='white', 
                               cursor='hand2', width=12, height=1)
        confirm_btn.pack(side=tk.LEFT, pady=5)
        
        # 设置焦点到姓名输入框
        name_entry.focus()
        
        # 绑定回车键
        def on_enter(event):
            on_confirm()
        
        dialog.bind('<Return>', on_enter)
        
        # 等待用户操作
        dialog.wait_window()
        
        return result.get('patient_info', None)
    
    def _start_report_job(self, paths, patient, session_id=None, missing_steps=()):
        """Run file and network I/O in the worker. Only the Tk loop touches widgets."""
        if self._analysis_cancel is not None:
            messagebox.showinfo("报告生成中", "已有报告正在生成，请等待当前任务结束。")
            return
        if not self.sarcneuro_service:
            messagebox.showerror("分析不可用", "本地分析服务未初始化。")
            return

        events = queue.Queue()
        cancel = threading.Event()
        paths = tuple(paths)
        patient = dict(patient)
        dialog = WindowManager.create_managed_window(
            self.root, WindowLevel.DIALOG, "生成分析报告", (420, 180))
        dialog.transient(self.root)
        label = ttk.Label(dialog, text="正在准备分析")
        label.pack(padx=20, pady=14)
        bar = ttk.Progressbar(dialog, maximum=100, length=340)
        bar.pack(padx=20, fill="x")

        def stop_waiting():
            cancel.set()
            dialog.withdraw()

        ttk.Button(dialog, text="停止等待", command=stop_waiting).pack(pady=12)
        dialog.protocol("WM_DELETE_WINDOW", stop_waiting)
        self._analysis_cancel = cancel
        self.generate_report_btn.config(state="disabled")

        def progress(message, value):
            events.put(("progress", (message, value)))

        def worker():
            try:
                data, path = run_analysis(self.sarcneuro_service, paths, patient, cancel, progress, missing_steps)
                if session_id is not None and not db.save_session_report(session_id, path, data):
                    raise RuntimeError(f"报告已保存到 {path}，但未能关联到原检测会话。")
                events.put(("done", (data, path)))
            except Exception as exc:
                events.put(("error", str(exc)))

        def poll():
            while not events.empty():
                kind, value = events.get_nowait()
                if kind == "progress":
                    message, percent = value
                    label.config(text=message)
                    if percent is not None:
                        bar["value"] = percent
                    continue
                self._analysis_cancel = None
                self.generate_report_btn.config(state="normal")
                dialog.destroy()
                if kind == "done" and session_id is not None:
                    self.notify_patient_list_refresh()
                if not cancel.is_set():
                    if kind == "error":
                        messagebox.showerror("报告生成失败", value)
                    else:
                        self.show_analysis_complete_dialog(*value)
                return
            self.root.after(80, poll)

        threading.Thread(target=worker, name="report-analysis", daemon=True).start()
        self.root.after(0, poll)

    def import_csv_for_analysis(self):
        if not self.sarcneuro_service:
            messagebox.showerror("分析不可用", "本地分析服务未初始化。")
            return
        paths = filedialog.askopenfilenames(title="选择压力传感器 CSV 文件",
                                           filetypes=[("CSV 文件", "*.csv"), ("所有文件", "*.*")])
        if not paths:
            return
        patient = self.show_patient_info_dialog(paths[0])
        if not patient:
            return
        if len(paths) > 1:
            files = "\n".join(os.path.basename(path) for path in paths)
            if not messagebox.askyesno("确认多文件分析", f"为 {patient['name']} 分析以下文件？\n\n{files}"):
                return
        self._start_report_job(paths, patient)

    def generate_pdf_report(self):
        """生成当前数据的报告"""
        if not SARCNEURO_AVAILABLE or not self.sarcneuro_service:
            messagebox.showerror("功能不可用", "SarcNeuro Edge AI分析功能不可用")
            return
        
        # 检查是否有数据
        if not hasattr(self.data_processor, 'latest_pressure_array') or self.data_processor.latest_pressure_array is None:
            messagebox.showwarning("无数据", "当前没有压力传感器数据\n请先连接设备并采集数据")
            return
        
        # 显示患者信息输入对话框
        patient_dialog = PatientInfoDialog(self.root)
        if not patient_dialog.result:
            return
        
        patient_info = patient_dialog.result
        
        # 收集当前数据
        messagebox.showinfo("数据收集", "将收集30秒的实时数据进行分析\n请保持设备连接正常")
        
        # 实现数据收集和分析逻辑
        self.collect_and_analyze_data(patient_info)
    
    def start_sarcneuro_service(self):
        self._request_service_status(start=True)

    def show_analysis_history(self):
        """显示分析历史"""
        messagebox.showinfo("分析历史", "分析历史功能正在开发中\n\n当前会话的分析结果将显示在日志中\n未来版本将提供完整的历史记录管理")
    
    def show_service_status(self):
        self._request_service_status(start=False)

    def _request_service_status(self, start):
        service = self.sarcneuro_service
        if not service:
            messagebox.showwarning("服务不可用", "本地分析服务未初始化。")
            return
        result = queue.Queue()

        def check():
            try:
                if start and not service.start_service():
                    raise RuntimeError("无法启动本地分析服务，请检查端口及日志。")
                result.put((service.get_service_status(), None))
            except Exception as exc:
                result.put((None, str(exc)))

        def display():
            if result.empty():
                self.root.after(100, display)
                return
            status, error = result.get_nowait()
            if error:
                messagebox.showerror("分析服务", error)
            else:
                state = "运行中" if status['is_running'] else "未启动"
                messagebox.showinfo("分析服务", f"状态  {state}\n服务地址  {status['base_url']}")

        threading.Thread(target=check, daemon=True).start()
        self.root.after(0, display)

    def generate_analysis_pdf(self, analysis_data, patient_info, source_file, metadata=None):
        """生成分析报告文件"""
        try:
            from datetime import datetime
            import os
            
            # 生成报告文件名
            timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            patient_name = patient_info.get('name', '未知患者').replace(' ', '_')
            report_filename = f"肌少症分析报告_{patient_name}_{timestamp}.txt"
            
            # 确保在当前工作目录生成
            report_path = os.path.join(os.getcwd(), report_filename)
            
            self.log_ai_message(f"📁 报告文件路径: {report_path}")
            
            # 生成详细的分析报告
            report_content = f"""
==========================================
🧠 SarcNeuro 肌少症智能分析报告
==========================================

[INFO] 患者基本信息
------------------------------------------
• 姓名: {patient_info.get('name', 'N/A')}
• 年龄: {patient_info.get('age', 'N/A')} 岁
• 性别: {patient_info.get('gender', 'N/A')}
• 身高: {patient_info.get('height', 'N/A')} cm
• 体重: {patient_info.get('weight', 'N/A')} kg
• 检测日期: {patient_info.get('test_date', 'N/A')}
• 检测类型: {patient_info.get('test_type', '综合分析')}

[DATA] AI分析结果
------------------------------------------
• 综合评分: {analysis_data.get('overall_score', 0):.1f}/100
• 风险等级: {analysis_data.get('risk_level', 'UNKNOWN')}
• 分析置信度: {analysis_data.get('confidence', 0):.1%}

🔬 详细分析数据
------------------------------------------"""

            # 添加详细分析数据
            detailed = analysis_data.get('detailed_analysis', {})
            if detailed:
                # 步态分析
                gait = detailed.get('gait_analysis', {})
                if gait:
                    report_content += f"""
🚶 步态分析:
  - 步行速度: {gait.get('walking_speed', 0):.3f} m/s
  - 步长: {gait.get('step_length', 0):.1f} cm
  - 步频: {gait.get('cadence', 0):.1f} 步/分钟
  - 步态不对称指数: {gait.get('asymmetry_index', 0):.3f}
  - 步态稳定性评分: {gait.get('stability_score', 0):.1f}/100"""

                # 平衡分析
                balance = detailed.get('balance_analysis', {})
                if balance:
                    report_content += f"""
⚖️ 平衡分析:
  - 压力中心位移: {balance.get('cop_displacement', 0):.2f} mm
  - 身体摆动面积: {balance.get('sway_area', 0):.2f} mm²
  - 摆动速度: {balance.get('sway_velocity', 0):.2f} mm/s
  - 平衡稳定性指数: {balance.get('stability_index', 0):.2f}
  - 跌倒风险评估: {balance.get('fall_risk_score', 0):.1%}"""

            # 医学解释
            interpretation = analysis_data.get('interpretation', '无详细解释')
            report_content += f"""

🏥 医学解释与建议
------------------------------------------
{interpretation}
"""

            # 异常检测
            abnormalities = analysis_data.get('abnormalities', [])
            if abnormalities:
                report_content += f"""
[WARN] 检测到的异常情况 ({len(abnormalities)}项)
------------------------------------------"""
                for i, abnormality in enumerate(abnormalities, 1):
                    report_content += f"""
{i}. {abnormality}"""

            # 康复建议
            recommendations = analysis_data.get('recommendations', [])
            if recommendations:
                report_content += f"""

💡 个性化康复建议 ({len(recommendations)}项)
------------------------------------------"""
                for i, recommendation in enumerate(recommendations, 1):
                    report_content += f"""
{i}. {recommendation}"""

            # 数据来源信息
            report_content += f"""

📁 数据来源信息
------------------------------------------
• 源文件: {os.path.basename(source_file)}
• 文件路径: {source_file}
• 分析时间: {datetime.now().strftime('%Y年%m月%d日 %H:%M:%S')}
• 分析版本: SarcNeuro Edge v1.0.0
• 技术支持: 威海聚桥工业科技有限公司

------------------------------------------
本报告由SarcNeuro AI智能分析系统生成
仅供医疗专业人员参考，不可替代临床诊断
==========================================
"""
            
            # 保存为文本文件（将来可改为PDF）
            with open(report_path, 'w', encoding='utf-8') as f:
                f.write(report_content)
            
            return report_path
            
        except Exception as e:
            raise Exception(f"报告生成失败: {e}")

    def generate_sarcneuro_report(self, test_id, format_type="pdf", csv_file_path=None, patient_info=None):
        """调用sarcneuro-edge API生成报告"""
        try:
            import requests
            import os
            from datetime import datetime
            
            if not self.sarcneuro_service or not self.sarcneuro_service.is_running:
                raise Exception("SarcNeuro Edge服务未运行")
            
            base_url = self.sarcneuro_service.base_url
            
            # 1. 调用报告生成API
            self.log_ai_message(f"🔗 调用报告生成API (test_id: {test_id})")
            
            generate_data = {
                "test_id": test_id,
                "report_type": "comprehensive",
                "format": format_type
            }
            
            response = requests.post(
                f"{base_url}/api/reports/generate",
                json=generate_data,
                timeout=60,
                headers={"Content-Type": "application/json"}
            )
            
            if response.status_code != 200:
                raise Exception(f"报告生成API调用失败: HTTP {response.status_code} - {response.text}")
            
            result = response.json()
            if result.get('status') != 'success':
                raise Exception(f"报告生成失败: {result.get('message', '未知错误')}")
            
            data = result.get('data', {})
            report_id = data.get('report_id')
            report_number = data.get('report_number')
            
            if not report_id:
                raise Exception("报告生成成功但未返回report_id")
            
            self.log_ai_message(f"[OK] 报告生成成功 (ID: {report_id}, 编号: {report_number})")
            
            # 2. 下载报告文件
            self.log_ai_message("📥 下载报告文件...")
            
            download_response = requests.get(
                f"{base_url}/api/reports/{report_id}/download",
                timeout=30
            )
            
            if download_response.status_code != 200:
                raise Exception(f"报告下载失败: HTTP {download_response.status_code}")
            
            # 3. 按用户要求的规则保存文件
            today = datetime.now().strftime("%Y-%m-%d")
            patient_name = patient_info.get('name', '未知患者') if patient_info else '未知患者'
            
            # 创建日期目录
            date_dir = os.path.join(os.getcwd(), today)
            if not os.path.exists(date_dir):
                os.makedirs(date_dir)
                self.log_ai_message(f"📁 创建日期目录: {date_dir}")
            
            # 使用原CSV文件名，但改为PDF扩展名
            if csv_file_path:
                csv_basename = os.path.splitext(os.path.basename(csv_file_path))[0]
                local_filename = f"{csv_basename}.{format_type}"
            else:
                local_filename = f"{patient_name}_肌少症分析报告.{format_type}"
            
            local_path = os.path.join(date_dir, local_filename)
            
            # 如果同名文件存在，添加时间戳
            if os.path.exists(local_path):
                timestamp = datetime.now().strftime("_%H%M%S")
                name_part = os.path.splitext(local_filename)[0]
                local_filename = f"{name_part}{timestamp}.{format_type}"
                local_path = os.path.join(date_dir, local_filename)
            
            # 写入文件
            with open(local_path, 'wb') as f:
                f.write(download_response.content)
            
            file_size = os.path.getsize(local_path)
            self.log_ai_message(f"💾 报告已保存到: {today}\\{local_filename} ({file_size} 字节)")
            
            return local_path
            
        except requests.exceptions.Timeout:
            raise Exception("报告生成请求超时")
        except requests.exceptions.RequestException as e:
            raise Exception(f"网络请求失败: {e}")
        except Exception as e:
            self.log_ai_message(f"[ERROR] 报告生成详细错误: {e}")
            raise
    
    def show_analysis_complete_dialog(self, data, path):
        score = data.get("overall_score")
        confidence = data.get("confidence")
        score_text = f"{score:.1f}/100" if isinstance(score, (int, float)) else "无数据"
        confidence_text = f"{confidence:.1%}" if isinstance(confidence, (int, float)) else "无数据"
        risks = {"LOW": "低风险", "MEDIUM": "中风险", "HIGH": "高风险", "CRITICAL": "严重风险"}
        risk_text = risks.get(data.get("risk_level"), data.get("risk_level") or "无数据")
        title = "部分文件分析完成" if data["status"] == "PARTIAL" else "分析完成"
        lines = [f"综合评分  {score_text}", f"风险等级  {risk_text}", f"置信度  {confidence_text}"]
        for item in data.get("results", []):
            if item.get("status") == "FAILED":
                lines.append(f"分析失败  {item.get('filename', '')}（{item.get('error', '无详细信息')}）")
        lines.extend(["", f"报告已保存到 {path}", "是否现在打开？"])
        if messagebox.askyesno(title, "\n".join(lines)):
            import webbrowser
            webbrowser.open(Path(path).resolve().as_uri())

    def notify_patient_list_refresh(self):
        """通知患者管理界面刷新列表状态"""
        try:
            # 创建或更新一个全局标记文件，患者管理界面可以监听此文件的变化
            import os
            import time
            refresh_flag_file = "patient_list_refresh.flag"
            with open(refresh_flag_file, 'w', encoding='utf-8') as f:
                f.write(f"refresh_time:{time.time()}\n")
                f.write("reason:report_generated\n")
            
            # 如果能找到患者管理界面的实例，直接调用刷新方法
            # 这需要一个全局注册机制或事件系统
            if hasattr(self, '_notify_patient_refresh_callbacks'):
                for callback in self._notify_patient_refresh_callbacks:
                    try:
                        callback()
                    except Exception as e:
                        print(f"[WARN] 患者列表刷新回调失败: {e}")
                        
        except Exception as e:
            print(f"[WARN] 通知患者列表刷新失败: {e}")
    
    def collect_and_analyze_data(self, patient_info):
        """收集实时数据并进行分析"""
        # 实现30秒数据收集逻辑
        # 这里可以复用integration_ui.py中的收集逻辑
        messagebox.showinfo("功能开发中", "实时数据收集分析功能正在开发中\n请使用CSV导入功能进行分析")

    def on_closing(self):
        """窗口关闭事件"""
        print("[DEBUG] on_closing被调用，程序即将退出")
        try:
            # 重置检测状态，避免影响下次启动
            self.detection_in_progress = False
            self.current_session = None
            self._selecting_for_detection = False
            
            # 重置按钮状态
            if hasattr(self, 'start_detection_btn'):
                try:
                    self.start_detection_btn.config(text="🚀 开始检测", state="normal")
                except:
                    pass
            
            if self._analysis_cancel is not None:
                self._analysis_cancel.set()
            services = {self.sarcneuro_service,
                        getattr(getattr(self, "sarcneuro_panel", None), "sarcneuro_service", None)}
            for service in services:
                if service:
                    threading.Thread(target=service.stop_service, name="analysis-service-stop",
                                     daemon=False).start()
            self.is_running = False
            self._connection_request = -1
            if self._connection_worker is not None:
                self._connection_worker.close()
            print("[DEBUG] 调用root.quit()...")
            self.root.quit()
            print("[DEBUG] 调用root.destroy()...")
            self.root.destroy()
            print("[DEBUG] on_closing完成")
        except Exception as e:
            print(f"[DEBUG] on_closing发生异常: {e}")
            pass
    
    # ==================== 患者档案管理方法 ====================
    def show_patient_manager(self):
        """显示患者档案管理界面"""
        try:
            manager = PatientManagerDialog(self.root, title="患者档案管理", select_mode=False)
            # 如果用户在管理界面中选择了患者，则设置为当前患者
            if hasattr(manager, 'selected_patient') and manager.selected_patient:
                self.current_patient = manager.selected_patient
                self.update_patient_status()
        except Exception as e:
            messagebox.showerror("错误", f"打开患者档案管理失败：{e}")
            print(f"[ERROR] 患者档案管理错误: {e}")
    
    def show_session_manager(self):
        """显示检测会话管理界面"""
        try:
            # 获取所有患者的当天检测会话
            today_sessions = self.get_all_today_sessions()
            
            if not today_sessions:
                messagebox.showinfo("无检测会话", "今天还没有任何检测会话记录")
                return
            
            # 显示会话管理界面
            self.create_session_manager_dialog(today_sessions)
            
        except Exception as e:
            messagebox.showerror("错误", f"打开检测会话管理失败：{e}")
            print(f"[ERROR] 检测会话管理错误: {e}")
    
    def get_all_today_sessions(self):
        """获取所有患者的当天会话"""
        return db.get_sessions_on_date(datetime.now().date())
    
    def create_session_manager_dialog(self, sessions):
        """创建检测会话管理对话框"""
        dialog = WindowManager.create_managed_window(self.root, WindowLevel.MANAGEMENT,
                                                   "检测会话管理 - 今日会话")
        dialog.grab_set()
        dialog.transient(self.root)
        
        # 设置窗口图标
        try:
            dialog.iconbitmap("icon.ico")
        except Exception:
            pass
        
        # 主框架
        main_frame = ttk.Frame(dialog, padding="20")
        main_frame.pack(fill="both", expand=True)
        
        # 标题
        title_label = ttk.Label(main_frame, 
                               text="今日所有检测会话",
                               font=('Microsoft YaHei UI', 14, 'bold'))
        title_label.pack(pady=(0, 15))
        
        # 会话列表
        list_frame = ttk.LabelFrame(main_frame, text="检测会话列表", padding="10")
        list_frame.pack(fill="both", expand=True, pady=(0, 20))
        
        # 创建树状视图 - 支持多选
        columns = ("患者姓名", "性别", "年龄", "会话名称", "状态", "进度", "创建时间")
        session_tree = ttk.Treeview(list_frame, columns=columns, show="headings", height=15, selectmode="extended")
        
        # 设置列标题和宽度
        column_widths = {"患者姓名": 100, "性别": 60, "年龄": 60, "会话名称": 180, "状态": 80, "进度": 80, "创建时间": 150}
        for col in columns:
            session_tree.heading(col, text=col)
            session_tree.column(col, width=column_widths.get(col, 100), minwidth=60, anchor="center")
        
        # 填充数据
        for i, session in enumerate(sessions):
            status_text = "已完成" if session['status'] == 'completed' else \
                         "进行中" if session['status'] == 'in_progress' else \
                         "已中断" if session['status'] == 'interrupted' else \
                         "等待中" if session['status'] == 'pending' else session['status']
            
            values = (
                session.get('patient_name', '未知'),
                session.get('patient_gender', ''),
                f"{session.get('patient_age', '')}岁",
                session['session_name'],
                status_text,
                f"{session['current_step']}/{session['total_steps']}",
                session['created_time'][:19].replace('T', ' ')
            )
            session_tree.insert("", "end", values=values, tags=(str(i),))
        
        # 添加滚动条
        scrollbar = ttk.Scrollbar(list_frame, orient="vertical", command=session_tree.yview)
        session_tree.configure(yscrollcommand=scrollbar.set)
        
        session_tree.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")
        
        # 按钮区域 - 增加垂直间距和高度
        button_frame = ttk.Frame(main_frame)
        button_frame.pack(fill="x", pady=(10, 0))
        
        def on_resume():
            selection = session_tree.selection()
            if not selection:
                messagebox.showwarning("提示", "请选择要恢复的检测会话")
                return
            
            if len(selection) > 1:
                messagebox.showwarning("提示", "一次只能恢复一个检测会话")
                return
            
            # 获取选中项的索引
            tags = session_tree.item(selection[0])['tags']
            if tags:
                session_index = int(tags[0])  # 获取会话索引
                session = sessions[session_index]  # 从sessions列表中获取会话对象
                
                # 先选中对应的患者
                patient_info = {
                    'id': session['patient_id'],
                    'name': session['patient_name'],
                    'gender': session.get('patient_gender', ''),
                    'age': session.get('patient_age', 0)
                }
                self.current_patient = patient_info
                
                # 标记正在恢复会话，避免触发自动检查
                self._resuming_session = True
                self.update_patient_status()
                self._resuming_session = False
                
                if session['status'] in ['pending', 'in_progress', 'interrupted']:
                    # 设置当前会话
                    self.current_session = {
                        'id': session['id'],
                        'name': session['session_name'],
                        'patient_id': session['patient_id'],
                        'current_step': session['current_step'],
                        'total_steps': session['total_steps']
                    }
                    self.detection_in_progress = True
                    dialog.destroy()
                    # 直接显示检测向导，它会自动跳转到正确的步骤
                    self.show_detection_wizard()
                else:
                    messagebox.showwarning("无法恢复", "只能恢复未完成的检测会话")
        
        def on_generate_report():
            selection = session_tree.selection()
            if not selection:
                messagebox.showwarning("提示", "请选择要生成报告的检测会话")
                return
            
            if len(selection) > 1:
                messagebox.showwarning("提示", "一次只能为一个会话生成报告")
                return
            
            # 获取选中项的索引
            tags = session_tree.item(selection[0])['tags']
            if tags:
                session_index = int(tags[0])
                session = sessions[session_index]
                if session['status'] == 'completed':
                    dialog.destroy()
                    self.generate_report_for_session(session['id'])
                else:
                    messagebox.showwarning("无法生成报告", "只能为已完成的检测会话生成报告")
        
        def on_delete_session():
            """删除会话（支持批量删除）"""
            selection = session_tree.selection()
            if not selection:
                messagebox.showwarning("提示", "请选择要删除的检测会话")
                return
            
            # 获取要删除的会话信息
            sessions_to_delete = []
            for item_id in selection:
                tags = session_tree.item(item_id)['tags']
                if tags:
                    session_index = int(tags[0])
                    session = sessions[session_index]
                    sessions_to_delete.append((session['id'], session['patient_name'], session['session_name']))
            
            # 确认删除
            if len(sessions_to_delete) == 1:
                # 单个删除
                session_id, patient_name, session_name = sessions_to_delete[0]
                confirm_msg = f"确定要删除患者 {patient_name} 的会话吗？\n\n会话：{session_name}\n\n此操作不可恢复！"
            else:
                # 批量删除
                if len(sessions_to_delete) <= 5:
                    sessions_list = "\n".join([f"• {name} - {session}" for _, name, session in sessions_to_delete])
                else:
                    sessions_list = "\n".join([f"• {name} - {session}" for _, name, session in sessions_to_delete[:5]])
                    sessions_list += f"\n• ... 等共 {len(sessions_to_delete)} 个会话"
                
                confirm_msg = f"确定要删除以下 {len(sessions_to_delete)} 个检测会话吗？\n\n{sessions_list}\n\n此操作不可恢复！"
            
            if messagebox.askyesno("确认删除", confirm_msg):
                # 执行删除
                success_count = 0
                failed_sessions = []
                
                # 先收集所有要删除的item_id
                items_to_delete = []
                
                for session_id, patient_name, session_name in sessions_to_delete:
                    try:
                        if db.delete_test_session(session_id):
                            success_count += 1
                            # 找到对应的树状视图项
                            for item_id in selection:
                                tags = session_tree.item(item_id)['tags']
                                if tags:
                                    idx = int(tags[0])
                                    if sessions[idx]['id'] == session_id:
                                        items_to_delete.append(item_id)
                                        break
                        else:
                            failed_sessions.append(f"{patient_name} - {session_name}")
                    except Exception as e:
                        failed_sessions.append(f"{patient_name} - {session_name}")
                        print(f"[ERROR] 删除会话失败 {session_id}: {e}")
                
                # 统一删除所有已删除会话对应的树状视图项
                for item_id in items_to_delete:
                    try:
                        session_tree.delete(item_id)
                    except Exception as e:
                        print(f"[ERROR] 删除树状视图项失败: {e}")
                
                # 显示结果
                if failed_sessions:
                    failed_list = "\n".join(failed_sessions[:5])
                    if len(failed_sessions) > 5:
                        failed_list += f"\n... 等共 {len(failed_sessions)} 个会话"
                    messagebox.showwarning("部分删除失败", 
                                         f"成功删除 {success_count} 个会话\n\n"
                                         f"删除失败的会话：\n{failed_list}")
                else:
                    if len(sessions_to_delete) == 1:
                        messagebox.showinfo("删除成功", "会话已成功删除")
                    else:
                        messagebox.showinfo("批量删除成功", f"成功删除 {success_count} 个会话")
                
                # 清除选择并更新按钮状态
                session_tree.selection_remove(*session_tree.selection())
                delete_btn.config(text="🗑️ 删除会话", state="disabled")
                report_btn.config(state="disabled")
                resume_btn.config(state="disabled")
                
                # 更新全选按钮状态
                select_all_btn.config(text="✅ 全选")
        
        # 绑定选择事件
        def on_session_select(event=None):
            """会话选择事件"""
            selection = session_tree.selection()
            
            # 更新全选按钮状态
            all_items = session_tree.get_children()
            if len(selection) == len(all_items) and len(all_items) > 0:
                select_all_btn.config(text="❌ 取消全选")
            else:
                select_all_btn.config(text="✅ 全选")
            
            # 更新删除按钮文本
            if len(selection) > 1:
                delete_btn.config(text=f"🗑️ 删除会话 ({len(selection)})")
            else:
                delete_btn.config(text="🗑️ 删除会话")
        
        session_tree.bind("<<TreeviewSelect>>", on_session_select)
        
        # 按钮布局 - 删除和全选在左边，其他在右边
        # 左侧按钮
        left_buttons = ttk.Frame(button_frame)
        left_buttons.pack(side="left")
        
        delete_btn = ttk.Button(left_buttons, text="🗑️ 删除会话", command=on_delete_session)
        delete_btn.pack(side="left", padx=(0, 10))
        
        # 全选/取消全选按钮
        def toggle_select_all():
            """切换全选/取消全选"""
            all_items = session_tree.get_children()
            if not all_items:
                return
            
            current_selection = session_tree.selection()
            
            if len(current_selection) == len(all_items):
                # 当前是全选状态，取消全选
                session_tree.selection_remove(*all_items)
                select_all_btn.config(text="✅ 全选")
            else:
                # 当前不是全选状态，进行全选
                session_tree.selection_set(all_items)
                select_all_btn.config(text="❌ 取消全选")
        
        select_all_btn = ttk.Button(left_buttons, text="✅ 全选", command=toggle_select_all)
        select_all_btn.pack(side="left", padx=(0, 10))
        
        # 右侧操作按钮
        right_buttons = ttk.Frame(button_frame)
        right_buttons.pack(side="right")
        
        resume_btn = ttk.Button(right_buttons, text="🔄 恢复检测", command=on_resume)
        resume_btn.pack(side="right", padx=(10, 0))
        
        report_btn = ttk.Button(right_buttons, text="📄 生成报告", command=on_generate_report)
        report_btn.pack(side="right", padx=(10, 0))
        
        # 绑定双击事件
        def on_double_click(event):
            on_resume()
        session_tree.bind("<Double-1>", on_double_click)
        
        # 绑定右键菜单
        def on_right_click(event):
            """右键菜单事件"""
            # 获取点击的行
            item = session_tree.identify_row(event.y)
            if item:
                # 如果点击的行不在当前选中项中，则选中该行
                if item not in session_tree.selection():
                    session_tree.selection_set(item)
                
                # 创建右键菜单
                context_menu = tk.Menu(dialog, tearoff=0)
                
                selection = session_tree.selection()
                if len(selection) == 1:
                    # 单选菜单
                    tags = session_tree.item(selection[0])['tags']
                    if tags:
                        session_index = int(tags[0])
                        session = sessions[session_index]
                        
                        if session['status'] in ['pending', 'in_progress', 'interrupted']:
                            context_menu.add_command(label="🔄 恢复检测", command=on_resume)
                        
                        if session['status'] == 'completed':
                            context_menu.add_command(label="📄 生成报告", command=on_generate_report)
                        
                        context_menu.add_separator()
                
                # 删除选项（单选和多选都有）
                if len(selection) > 1:
                    context_menu.add_command(label=f"🗑️ 删除 {len(selection)} 个会话", command=on_delete_session)
                else:
                    context_menu.add_command(label="🗑️ 删除会话", command=on_delete_session)
                
                # 显示菜单
                try:
                    context_menu.tk_popup(event.x_root, event.y_root)
                finally:
                    context_menu.grab_release()
        
        session_tree.bind("<Button-3>", on_right_click)
    
    def select_patient_for_detection(self):
        """为检测选择患者"""
        try:
            # 标记正在为检测选择患者，避免重复弹窗
            self._selecting_for_detection = True
            
            selector = PatientManagerDialog(self.root, title="选择患者档案", select_mode=True)
            if selector.selected_patient:
                self.current_patient = selector.selected_patient
                self.update_patient_status()
                return True
            return False
        except Exception as e:
            messagebox.showerror("错误", f"选择患者失败：{e}")
            print(f"[ERROR] 选择患者错误: {e}")
            return False
        finally:
            # 清除标记
            self._selecting_for_detection = False
    
    def update_patient_status(self):
        """更新患者状态显示"""
        if self.current_patient:
            patient_info = f"患者: {self.current_patient['name']} ({self.current_patient['gender']}, {self.current_patient['age']}岁)"
            self.status_label.config(text=patient_info, foreground="#28a745")
            
            
            # 只在非检测流程中检查未完成检测，避免重复弹窗
            # 通过标记来区分是否是从开始检测按钮触发的患者选择或正在恢复会话
            if not getattr(self, '_selecting_for_detection', False) and not getattr(self, '_resuming_session', False):
                self.root.after(500, self.check_and_resume_detection)
        else:
            self.status_label.config(text="⚙️ 未选择患者", foreground="#ff6b35")
    
    # ==================== 检测流程管理方法 ====================
    def start_detection_process(self):
        """开始检测流程"""
        try:
            # 检查设备配置
            if not self.device_configured:
                messagebox.showwarning("设备未配置", "请先配置检测设备后再开始检测！")
                self.show_device_config()
                return
            
            # 检查是否选择了患者
            if not self.current_patient:
                if not self.select_patient_for_detection():
                    return
            
            # 先检查是否有未完成的会话
            sessions = db.get_patient_test_sessions(self.current_patient['id'])
            incomplete_session = None
            
            # 查找最新的未完成会话
            for session in sessions:
                if session['status'] in ['in_progress', 'interrupted']:
                    incomplete_session = session
                    break
            
            if incomplete_session:
                # 有未完成的会话，检查是否真正完成
                session_steps = db.get_session_steps(incomplete_session['id'])
                completed_steps = len([step for step in session_steps if step['status'] == 'completed'])
                total_steps = incomplete_session['total_steps']
                
                print(f"[DEBUG] 检查会话状态: 已完成{completed_steps}/{total_steps}步")
                
                if completed_steps >= total_steps:
                    # 实际上已经完成了，更新会话状态
                    print(f"[DEBUG] 会话实际已完成，更新状态")
                    db.update_test_session_progress(incomplete_session['id'], total_steps, 'completed')
                    # 继续创建新会话的流程
                else:
                    # 确实未完成，直接恢复（不询问）
                    print(f"[DEBUG] 自动恢复未完成会话: {incomplete_session['session_name']}")
                    self.current_session = incomplete_session
                    self.detection_in_progress = True
                    self.start_detection_btn.config(text="🔄 检测中...", state="disabled")
                    
                    # 显示恢复信息（简短提示）
                    messagebox.showinfo("恢复检测", 
                                      f"自动恢复患者 {self.current_patient['name']} 的检测\n"
                                      f"进度：{completed_steps}/{total_steps} 步")
                    
                    # 启动检测向导恢复会话
                    self.show_detection_wizard()
                    return
            
            # 检查当天是否已有检测会话
            sessions = db.get_patient_sessions(self.current_patient['id'])
            
            # 只保留当天的会话
            today = datetime.now().strftime('%Y-%m-%d')
            today_sessions = []
            for s in sessions:
                # 解析会话创建时间
                created_time = s['created_time']
                # 处理ISO格式的时间
                if 'T' in created_time:
                    session_date = created_time.split('T')[0]
                else:
                    session_date = created_time.split(' ')[0] if ' ' in created_time else created_time
                
                if session_date == today:
                    today_sessions.append(s)
            
            # 检查当日是否已有任何检测记录（包括完成和未完成的）
            if today_sessions:
                session_info = today_sessions[0]  # 取第一个（最新的）会话
                
                if session_info['status'] == 'completed':
                    # 已完成的会话，询问是否生成报告
                    response = messagebox.askyesno(
                        "检测已完成",
                        f"患者 {self.current_patient['name']} 今天的检测已完成。\n\n"
                        f"会话名称：{session_info['session_name']}\n"
                        f"完成时间：{session_info['created_time'][:19].replace('T', ' ')}\n\n"
                        "是否生成AI分析报告？",
                        icon='question'
                    )
                    
                    if response:
                        # 生成报告
                        self.generate_report_for_session(session_info['id'])
                    return
                else:
                    # 未完成的会话，检查是否实际已完成
                    session_steps = db.get_session_steps(session_info['id'])
                    completed_steps = len([step for step in session_steps if step['status'] == 'completed'])
                    total_steps = session_info.get('total_steps', 6)
                    
                    if completed_steps >= total_steps:
                        # 实际已完成，更新会话状态
                        print(f"[DEBUG] 会话实际已完成（{completed_steps}/{total_steps}步），更新状态")
                        db.update_test_session_progress(session_info['id'], total_steps, 'completed')
                        
                        # 询问是否生成报告
                        response = messagebox.askyesno(
                            "检测已完成",
                            f"患者 {self.current_patient['name']} 的检测已完成。\n\n"
                            f"会话名称：{session_info['session_name']}\n"
                            f"完成步骤：{completed_steps}/{total_steps}\n\n"
                            "是否生成AI分析报告？",
                            icon='question'
                        )
                        
                        if response:
                            # 生成报告
                            self.generate_report_for_session(session_info['id'])
                    else:
                        # 确实未完成，询问是否恢复
                        response = messagebox.askyesno(
                            "恢复未完成检测",
                            f"患者 {self.current_patient['name']} 有未完成的检测。\n\n"
                            f"会话名称：{session_info['session_name']}\n"
                            f"进度：{completed_steps}/{total_steps} 步\n\n"
                            "是否恢复检测？",
                            icon='question'
                        )
                        
                        if response:
                            # 恢复检测
                            self.current_session = session_info
                            self.detection_in_progress = True
                            self.start_detection_btn.config(text="🔄 检测中...", state="disabled")
                            self.show_detection_wizard()
                    return
            
            # 如果当日没有检测记录，开始新的检测
            self.start_new_detection()
                
        except Exception as e:
            messagebox.showerror("错误", f"启动检测失败：{e}")
            print(f"[ERROR] 启动检测错误: {e}")
    
    def delete_old_sessions_and_start_new(self):
        """删除旧会话并开始新的检测"""
        try:
            # 获取当前患者的所有会话
            sessions = db.get_patient_test_sessions(self.current_patient['id'])
            
            # 删除所有旧会话
            deleted_count = 0
            for session in sessions:
                if db.delete_test_session(session['id']):
                    deleted_count += 1
            
            if deleted_count > 0:
                print(f"[INFO] 已删除 {deleted_count} 个旧会话")
            
            # 开始新的检测
            self.start_new_detection()
            
        except Exception as e:
            print(f"[ERROR] 删除旧会话失败: {e}")
            messagebox.showerror("错误", f"删除旧会话失败：{e}")
    
    def start_new_detection(self):
        """开始新的检测"""
        try:
            # 创建新的检测会话
            session_name = f"检测-{datetime.now().strftime('%Y%m%d%H%M%S')}"
            print(f"[DEBUG] 创建会话: 患者ID={self.current_patient['id']}, 会话名={session_name}")
            session_id = db.create_test_session(self.current_patient['id'], session_name)
            print(f"[DEBUG] 创建会话结果: session_id={session_id}")
            
            if session_id > 0:
                self.current_session = {
                    'id': session_id,
                    'name': session_name,
                    'patient_id': self.current_patient['id'],
                    'current_step': 1,  # 新建会话从第1步开始
                    'total_steps': 6
                }
                
                self.detection_in_progress = True
                messagebox.showinfo("检测开始", 
                                  f"患者 {self.current_patient['name']} 的检测已开始！\n"
                                  f"检测会话: {session_name}\n\n"
                                  "即将开始第一步：静坐检测（10秒）")
                
                # 更新按钮状态
                self.start_detection_btn.config(text="🔄 检测中...", state="disabled")
                
                # 启动检测向导
                self.show_detection_wizard()
                
            else:
                messagebox.showerror("错误", "创建检测会话失败！")
                
        except Exception as e:
            messagebox.showerror("错误", f"开始检测失败：{e}")
            print(f"[ERROR] 开始检测错误: {e}")
    
    def resume_detection(self):
        """恢复检测"""
        try:
            if not self.current_patient:
                messagebox.showwarning("未选择患者", "请先选择患者档案")
                return
            
            # 获取患者的未完成检测会话
            sessions = db.get_patient_test_sessions(self.current_patient['id'])
            
            # 只保留当天的会话
            today = datetime.now().strftime('%Y-%m-%d')
            today_sessions = []
            for s in sessions:
                # 解析会话创建时间
                created_time = s['created_time']
                # 处理ISO格式的时间
                if 'T' in created_time:
                    session_date = created_time.split('T')[0]
                else:
                    session_date = created_time.split(' ')[0] if ' ' in created_time else created_time
                
                if session_date == today:
                    today_sessions.append(s)
            
            # 从当天会话中筛选未完成的
            unfinished_sessions = [s for s in today_sessions if s['status'] in ['pending', 'in_progress', 'interrupted']]
            
            if not unfinished_sessions:
                messagebox.showinfo("无未完成检测", "该患者没有未完成的检测会话")
                return
            
            # 如果有多个未完成会话，让用户选择
            if len(unfinished_sessions) > 1:
                session = self.select_session_to_resume(unfinished_sessions)
                if not session:
                    return
            else:
                session = unfinished_sessions[0]
            
            # 恢复会话状态
            self.current_session = {
                'id': session['id'],
                'name': session['session_name'],
                'patient_id': session['patient_id'] if 'patient_id' in session else self.current_patient['id'],
                'current_step': session['current_step'],
                'total_steps': session['total_steps']
            }
            
            self.detection_in_progress = True
            
            # 更新按钮状态
            self.start_detection_btn.config(text="🔄 检测中...", state="disabled")
            
            # 显示恢复信息
            messagebox.showinfo("恢复检测", 
                              f"已恢复患者 {self.current_patient['name']} 的检测\n"
                              f"检测会话: {session['session_name']}\n"
                              f"当前进度: {session['current_step']}/{session['total_steps']}")
            
            # 启动检测向导（从当前进度继续）
            self.show_detection_wizard()
                
        except Exception as e:
            messagebox.showerror("错误", f"恢复检测失败：{e}")
            print(f"[ERROR] 恢复检测失败: {e}")
    
    def select_session_to_resume(self, sessions):
        """选择要恢复的检测会话"""
        # 创建会话选择对话框
        dialog = WindowManager.create_managed_window(self.root, WindowLevel.DIALOG,
                                                   "选择检测会话", (700, 450))
        dialog.grab_set()
        dialog.transient(self.root)
        
        result = None
        
        # 标题
        ttk.Label(dialog, text="选择要恢复的检测会话", 
                 font=('Microsoft YaHei UI', 12, 'bold')).pack(pady=10)
        
        # 会话列表
        list_frame = ttk.Frame(dialog)
        list_frame.pack(fill="both", expand=True, padx=20, pady=10)
        
        # 创建列表框
        columns = ("会话名称", "状态", "进度", "创建时间")
        session_tree = ttk.Treeview(list_frame, columns=columns, show="headings", height=12)
        
        # 设置列标题和宽度
        column_widths = {"会话名称": 200, "状态": 100, "进度": 100, "创建时间": 150}
        for col in columns:
            session_tree.heading(col, text=col)
            session_tree.column(col, width=column_widths.get(col, 120), minwidth=80)
        
        # 填充数据
        for session in sessions:
            values = (
                session['session_name'],
                session['status'],
                f"{session['current_step']}/{session['total_steps']}",
                session['created_time'][:19].replace('T', ' ')
            )
            session_tree.insert("", "end", values=values)
        
        # 添加滚动条
        scrollbar = ttk.Scrollbar(list_frame, orient="vertical", command=session_tree.yview)
        session_tree.configure(yscrollcommand=scrollbar.set)
        
        session_tree.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")
        
        # 按钮区域
        button_frame = ttk.Frame(dialog)
        button_frame.pack(fill="x", padx=20, pady=15)
        
        def on_confirm():
            nonlocal result
            selection = session_tree.selection()
            if selection:
                item = session_tree.item(selection[0])
                session_name = item['values'][0]
                # 根据名称找到对应的会话
                for s in sessions:
                    if s['session_name'] == session_name:
                        result = s
                        break
            dialog.destroy()
        
        def on_cancel():
            dialog.destroy()
        
        ttk.Button(button_frame, text="✅ 确认", command=on_confirm).pack(side="right", padx=(10, 0))
        ttk.Button(button_frame, text="❌ 取消", command=on_cancel).pack(side="right")
        
        # 等待对话框关闭
        dialog.wait_window()
        return result
    
    def check_and_resume_detection(self):
        """检查并提示恢复检测"""
        try:
            if not self.current_patient:
                return
            
            # 获取患者的未完成检测会话
            sessions = db.get_patient_test_sessions(self.current_patient['id'])
            
            # 只保留当天的会话
            today = datetime.now().strftime('%Y-%m-%d')
            today_sessions = []
            for s in sessions:
                # 解析会话创建时间
                created_time = s['created_time']
                # 处理ISO格式的时间
                if 'T' in created_time:
                    session_date = created_time.split('T')[0]
                else:
                    session_date = created_time.split(' ')[0] if ' ' in created_time else created_time
                
                if session_date == today:
                    today_sessions.append(s)
            
            # 从当天会话中筛选未完成的
            unfinished_sessions = [s for s in today_sessions if s['status'] in ['pending', 'in_progress', 'interrupted']]
            
            # 只有确实存在未完成的检测会话才提示
            if unfinished_sessions and len(unfinished_sessions) > 0:
                # 检查是否有真正开始的步骤（避免对新创建但未开始的会话误报）
                has_started_steps = False
                for session in unfinished_sessions:
                    steps = db.get_session_steps(session['id'])
                    for step in steps:
                        if step['status'] in ['in_progress', 'completed']:
                            has_started_steps = True
                            break
                    if has_started_steps:
                        break
                
                # 只有真正开始过步骤的会话才提示恢复
                if has_started_steps:
                    if messagebox.askyesno("发现未完成检测", 
                                         f"患者 {self.current_patient['name']} 有 {len(unfinished_sessions)} 个未完成的检测会话。\n\n是否要恢复检测？"):
                        self.resume_detection()
                    
        except Exception as e:
            print(f"[ERROR] 检查恢复检测失败: {e}")
    
    def show_detection_wizard(self):
        """显示检测向导界面"""
        try:
            if not self.current_session or not self.current_patient:
                messagebox.showerror("错误", "没有有效的检测会话或患者信息")
                return
            
            print(f"[DEBUG] 准备创建检测向导")
            
            # 初始化活动检测向导引用
            self._active_detection_wizard = None
            
            # 创建检测向导（它会自动将自己注册为活动向导）
            # 注意：传递self而不是self.root，这样检测向导可以访问主界面对象
            wizard = DetectionWizardDialog(self, self.current_patient, self.current_session)
            
            print(f"[DEBUG] 检测向导对话框已关闭")
            
            # 检测向导关闭后，无论如何都要重置状态，确保用户可以重新开始
            self.detection_in_progress = False
            self.start_detection_btn.config(text="🚀 开始检测", state="normal")
            
            # 清除活动检测向导引用
            self._active_detection_wizard = None
            print(f"[DEBUG] 活动检测向导已清除")
            
            # 检查检测状态
            self.check_detection_completion()
                
        except Exception as e:
            messagebox.showerror("错误", f"显示检测向导失败：{e}")
            print(f"[ERROR] 显示检测向导失败: {e}")
            # 即使出错也要重置状态
            self.detection_in_progress = False
            self.start_detection_btn.config(text="🚀 开始检测", state="normal")
            self._active_detection_wizard = None
    
    def check_detection_completion(self):
        """检查检测完成状态"""
        try:
            # 无论如何都要重置按钮状态，确保用户可以重新开始
            self.start_detection_btn.config(text="🚀 开始检测", state="normal")
            
            if not self.current_session:
                # 没有当前会话，重置状态
                self.detection_in_progress = False
                return
            
            # 获取会话信息
            sessions = db.get_patient_test_sessions(self.current_patient['id'])
            current_session = None
            for session in sessions:
                if session['id'] == self.current_session['id']:
                    current_session = session
                    break
            
            if current_session:
                if current_session['status'] == 'completed':
                    # 检测已完成
                    self.detection_in_progress = False
                    self.current_session = None
                    
                    # 提供AI分析选项
                    if messagebox.askyesno("检测完成", 
                                         f"患者 {self.current_patient['name']} 的检测已完成！\n\n"
                                         "是否要进行AI分析并生成报告？"):
                        self.generate_report_for_session(current_session['id'])
                    
                
                elif current_session['status'] == 'interrupted':
                    # 检测被中断，但仍可以重新开始
                    self.detection_in_progress = False  # 重置状态，允许重新开始
                    self.add_log("检测已暂停，可重新开始")
                
                else:
                    # 其他状态，重置
                    self.detection_in_progress = False
            else:
                # 找不到会话，重置状态
                self.detection_in_progress = False
                self.current_session = None
            
        except Exception as e:
            print(f"[ERROR] 检查检测完成状态失败: {e}")
    
    def ask_for_missing_files(self, missing_files):
        """询问用户手动选择丢失的CSV文件"""
        from tkinter import filedialog
        
        # 显示丢失文件的对话框
        missing_count = len(missing_files)
        missing_steps = ', '.join([f"步骤{f['step_number']}({f['step_name']})" for f in missing_files])
        
        msg = f"检测已完成，但有 {missing_count} 个数据文件丢失：\n\n{missing_steps}\n\n请一次性选择所有缺失的CSV数据文件进行分析。\n\n注意：请按照步骤顺序选择文件，系统将按选择顺序分配给对应步骤。"
        
        if not messagebox.askyesno("数据文件丢失", msg):
            return []
        
        # 一次性选择多个文件
        file_paths = filedialog.askopenfilenames(
            title=f"选择 {missing_count} 个缺失的CSV数据文件（按步骤顺序选择）",
            filetypes=[
                ("CSV files", "*.csv"),
                ("All files", "*.*")
            ],
            initialdir="detection_data"  # 默认从检测数据目录开始
        )
        
        if not file_paths:
            return []
        
        return list(file_paths[:missing_count])

    def generate_report_for_patient(self):
        if not self.current_patient:
            messagebox.showwarning("生成报告", "请先选择患者。")
            return
        self.generate_report_for_patient_id(self.current_patient["id"])

    def generate_report_for_patient_id(self, patient_id):
        sessions = self.get_patient_completed_sessions(patient_id)
        if not sessions:
            messagebox.showinfo("生成报告", "该患者没有可生成报告的已完成检测。")
            return
        session_id = sessions[0]["id"] if len(sessions) == 1 else self.select_session_for_report(sessions)
        if session_id is not None:
            self.generate_report_for_session(session_id)

    def get_patient_completed_sessions(self, patient_id):
        from contextlib import closing
        with closing(sqlite3.connect(db.db_path)) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute("""
                SELECT s.id, s.session_name, s.created_time, COUNT(st.id) AS completed_steps
                FROM test_sessions AS s JOIN test_steps AS st ON st.session_id = s.id
                WHERE s.patient_id = ? AND s.status = 'completed' AND st.status = 'completed'
                GROUP BY s.id HAVING COUNT(st.id) >= 3 ORDER BY s.created_time DESC, s.id DESC
            """, (patient_id,))
            return [dict(row) for row in rows]

    def select_session_for_report(self, sessions):
        """让用户选择要生成报告的检测会话"""
        # 创建选择对话框
        dialog = WindowManager.create_managed_window(self.root, WindowLevel.DIALOG,
                                                   "选择检测会话", (600, 400))
        dialog.grab_set()
        dialog.transient(self.root)
        
        selected_session_id = None
        
        # 主框架
        main_frame = ttk.Frame(dialog, padding=20)
        main_frame.pack(fill=tk.BOTH, expand=True)
        
        ttk.Label(main_frame, text="请选择要生成报告的检测会话：", font=("Arial", 12, "bold")).pack(pady=(0, 15))
        
        # 会话列表
        list_frame = ttk.Frame(main_frame)
        list_frame.pack(fill=tk.BOTH, expand=True, pady=(0, 15))
        
        # 创建列表框
        session_listbox = tk.Listbox(list_frame, font=("Arial", 10))
        scrollbar = ttk.Scrollbar(list_frame, orient="vertical", command=session_listbox.yview)
        session_listbox.configure(yscrollcommand=scrollbar.set)
        
        session_listbox.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        scrollbar.pack(side=tk.RIGHT, fill=tk.Y)
        
        # 填充会话数据
        for i, session in enumerate(sessions):
            created_time = session['created_time']
            if isinstance(created_time, str):
                try:
                    created_time = datetime.fromisoformat(created_time).strftime('%Y-%m-%d %H:%M')
                except:
                    pass
            
            session_text = f"{session['session_name']} ({created_time}) - {session['completed_steps']}个步骤"
            session_listbox.insert(tk.END, session_text)
        
        # 默认选中第一个
        if sessions:
            session_listbox.selection_set(0)
        
        # 按钮框架
        btn_frame = ttk.Frame(main_frame)
        btn_frame.pack(fill=tk.X)
        
        def on_confirm():
            nonlocal selected_session_id
            selection = session_listbox.curselection()
            if selection:
                selected_session_id = sessions[selection[0]]['id']
                dialog.destroy()
        
        def on_cancel():
            dialog.destroy()
        
        ttk.Button(btn_frame, text="确定", command=on_confirm).pack(side=tk.RIGHT, padx=(10, 0))
        ttk.Button(btn_frame, text="取消", command=on_cancel).pack(side=tk.RIGHT)
        
        # 等待用户选择
        dialog.wait_window()
        return selected_session_id
    
    def generate_report_for_session(self, session_id):
        """Resolve patient and files together, independently of the current UI selection."""
        session = db.get_test_session_by_id(session_id)
        patient = db.get_patient_by_id(session["patient_id"]) if session else None
        if not patient:
            messagebox.showerror("无法生成报告", "未找到该会话的患者档案。")
            return
        paths = []
        missing = []
        for step in db.get_session_steps(session_id):
            if step["status"] != "completed":
                continue
            path = step.get("data_file_path")
            if path and os.path.isfile(path):
                paths.append(path)
            else:
                missing.append(step)
        replacements = self.ask_for_missing_files(missing) if missing else []
        paths.extend(replacements)
        if not paths:
            messagebox.showwarning("无法生成报告", "本次检测没有可用的数据文件。")
            return
        missing_names = [s["step_name"] for s in missing[len(replacements):]]
        self._start_report_job(paths, patient, session_id, missing_names)

    def add_log(self, message):
        """添加日志信息（如果有日志控件的话）"""
        try:
            # 尝试在数据日志中添加信息
            if hasattr(self, 'data_log_text'):
                timestamp = datetime.now().strftime("%H:%M:%S")
                log_message = f"[{timestamp}] {message}\n"
                self.data_log_text.insert(tk.END, log_message)
                self.data_log_text.see(tk.END)
            
            # 同时打印到控制台
            print(f"[INFO] {message}")
            
        except Exception:
            print(f"[INFO] {message}")
    
    
    # ==================== AI分析和报告生成 ====================
    def start_ai_analysis(self):
        if self.current_session:
            self.generate_report_for_session(self.current_session["id"])
        else:
            messagebox.showwarning("生成报告", "请先选择检测会话。")

    def open_website(self):
        """打开官方网站"""
        import webbrowser
        try:
            webbrowser.open("https://www.jq-tech.com")
        except Exception as e:
            # 如果无法打开浏览器，显示网址
            messagebox.showinfo("官方网站", 
                              "无法自动打开浏览器，请手动访问:\n\n"
                              "https://www.jq-tech.com\n\n"
                              "您可以复制此链接到浏览器地址栏访问。")
            print(f"[ERROR] 打开网站失败: {e}")
    

def main():
    print("[DEBUG] main函数开始执行")
    # 创建主窗口
    print("[DEBUG] 创建Tkinter主窗口")
    root = tk.Tk()
    print("[DEBUG] 创建PressureSensorUI实例")
    app = PressureSensorUI(root)
    
    # 设置关闭事件
    print("[DEBUG] 设置关闭事件处理")
    root.protocol("WM_DELETE_WINDOW", app.on_closing)
    
    # 启动界面
    print("[DEBUG] 开始mainloop")
    root.mainloop()
    print("[DEBUG] mainloop结束，程序退出")

if __name__ == "__main__":
    main()
