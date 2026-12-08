#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
检测向导界面组件 - 翻页式检测流程
用于6步检测流程的连续界面显示
"""

import tkinter as tk
from tkinter import ttk, messagebox
import csv
import json
import queue
import re
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from data_processor import DataProcessor
from sarcopenia_database import db


class StepRecorder:
    """接收线程仅入队。工作线程负责逐帧转换、写文件并在结束时关闭文件。"""

    def __init__(self, path, interface, device_info):
        self.path = path
        self.partial_path = path.with_suffix('.csv.partial')
        self.interface = interface
        self.generation = interface.connection_generation
        self.pair_drops_at_start = sum(interface.pair_dropped.copy().values())
        rows, cols = map(int, device_info['array_size'].split('x'))
        self.processor = DataProcessor(rows, cols)
        self.single_port = device_info.get('com_ports', 1) == 1
        self.started_at = datetime.now()
        self.started_monotonic = time.monotonic()
        self.frames = queue.Queue(maxsize=512)
        self.stopping = threading.Event()
        self.done = threading.Event()
        self.rows = 0
        self.error = None
        self.commit_requested = False
        self.worker = threading.Thread(target=self._write, name='step-csv-writer', daemon=False)

    def start(self):
        self.worker.start()
        self.interface.set_frame_listener(self.accept)

    def accept(self, frame):
        if self.error or self.stopping.is_set() or frame['captured_monotonic'] < self.started_monotonic:
            return
        if frame['connection_generation'] != self.generation:
            self.error = "采集中设备重新连接，请重新执行此步"
            return
        try:
            self.frames.put_nowait(frame)
        except queue.Full:
            self.error = "写入队列已满，未能保存全部采集帧，请重新执行此步"

    def stop(self, complete=False):
        self.interface.set_frame_listener(None)
        self.pair_drops = max(0, sum(self.interface.pair_dropped.copy().values()) - self.pair_drops_at_start)
        self.commit_requested = complete
        self.stopping.set()

    def _write(self):
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.partial_path.open('x', newline='', encoding='utf-8') as output:
                writer = csv.writer(output)
                writer.writerow(['time', 'max', 'timestamp', 'area', 'press', 'data'])
                while not self.stopping.is_set() or not self.frames.empty():
                    try:
                        frame = self.frames.get(timeout=0.05)
                    except queue.Empty:
                        continue
                    if len(frame['data']) != self.processor.total_points:
                        raise ValueError("收到的帧尺寸与本步骤配置不符")
                    if self.single_port:
                        result = self.processor.process_frame_data(frame)
                        if 'error' in result:
                            raise ValueError(result['error'])
                        matrix = result['matrix_2d']
                        stats = result['statistics']
                    else:
                        # 多口接口已逐板完成 JQ 与横向拼接，包括旧版三口步道。
                        values, _ = self.processor.prepare_data(frame['data'])
                        matrix = values.reshape(self.processor.array_rows, self.processor.array_cols)
                        stats = self.processor.calculate_statistics(matrix)
                    elapsed = frame['captured_monotonic'] - self.started_monotonic
                    timestamp = self.started_at + timedelta(seconds=elapsed)
                    wall_time = frame.get('timestamp') or timestamp.strftime('%H:%M:%S.%f')[:-3]
                    csv_timestamp = f"{timestamp:%Y/%m/%d} {wall_time.replace('.', ':')}"
                    values = matrix.ravel().tolist()
                    writer.writerow((elapsed, stats['max_value'], csv_timestamp,
                                     stats['contact_area'], stats['sum_value'], json.dumps(values, separators=(',', ':'))))
                    self.rows += 1
            if self.commit_requested and not self.error and self.rows:
                self.partial_path.rename(self.path)
            elif not self.rows:
                self.partial_path.unlink()
        except Exception as exc:
            self.error = f"保存检测数据失败：{exc}"
        finally:
            self.done.set()


class DetectionWizardDialog:
    """检测向导对话框 - 翻页式6步检测"""
    
    def __init__(self, parent, patient_info, session_info):
        # 区分UI parent和主界面对象
        if hasattr(parent, 'root'):
            # parent是主界面对象
            self.main_ui = parent
            self.parent = parent.root  # 用于创建Tkinter对话框
        else:
            # parent是Tkinter root对象
            self.parent = parent
            self.main_ui = None
        
        self.patient_info = patient_info
        self.session_info = session_info
        self.total_steps = 6
        
        steps = db.get_session_steps(session_info['id'])
        self.step_ids = {step['step_number']: step['id'] for step in steps}
        self.step_results = {step['step_number']: step for step in steps if step['status'] == 'completed'}
        self.current_step = next((n for n in range(1, self.total_steps + 1) if n not in self.step_results), self.total_steps)
        self.is_running = False
        self.recorder = None
        self._callback = None
        self._finishing = False
        self._waiting_device = False
        
        # 将自己注册到主界面作为活动检测向导
        if self.main_ui and hasattr(self.main_ui, '_active_detection_wizard'):
            self.main_ui._active_detection_wizard = self
        
        # 6步检测配置
        self.steps_config = {
            1: {
                "name": "静坐检测",
                "device": "坐垫", 
                "duration": 10,
                "auto_finish": True,
                "description": "请患者在坐垫上保持静坐姿势，身体放松，双脚平放在地面上。\n此步骤用于测量静态坐位时的压力分布。"
            },
            2: {
                "name": "起坐测试",
                "device": "坐垫",
                "duration": 30, 
                "auto_finish": True,
                "description": "请患者进行5次起坐动作，从坐位到站立再到坐位。\n动作要缓慢平稳，测量动态起坐过程中的压力变化。"
            },
            3: {
                "name": "静态站立",
                "device": "脚垫",
                "duration": 10,
                "auto_finish": True,
                "description": "请患者在脚垫上保持自然站立姿势，双脚分开与肩同宽。\n此步骤用于测量静态站立时的压力分布和平衡能力。"
            },
            4: {
                "name": "前后脚站立", 
                "device": "脚垫",
                "duration": 10,
                "auto_finish": True,
                "description": "请患者在脚垫上采用前后脚站立姿势（一脚在前，一脚在后）。\n此步骤用于测量非对称站立时的平衡控制能力。"
            },
            5: {
                "name": "双脚前后站立",
                "device": "脚垫", 
                "duration": 10,
                "auto_finish": True,
                "description": "请患者在脚垫上采用双脚前后站立姿势，脚跟对脚尖排列。\n此步骤用于测量更高难度的平衡控制能力。"
            },
            6: {
                "name": "4.5米步道折返",
                "device": "步道",
                "duration": 60,
                "auto_finish": False,
                "description": "请患者在4.5米长的步道上来回行走，保持正常步行速度。\n此步骤用于测量步态参数和行走过程中的压力分布。"
            }
        }
        
        # 创建对话框窗口 - 优化显示避免闪烁
        self.dialog = tk.Toplevel(self.parent)
        self.dialog.title(f"🔬 肌少症检测向导 - {patient_info['name']}")
        
        # 先隐藏窗口，避免初始化时的闪烁
        self.dialog.withdraw()
        
        self.dialog.geometry("800x800")  # 增加窗口高度
        self.dialog.resizable(False, False)
        self.dialog.grab_set()  # 模态对话框
        
        # 居中显示
        self.dialog.transient(self.parent)
        
        # 设置图标
        try:
            self.dialog.iconbitmap("icon.ico")
        except:
            pass
        
        # 创建界面
        self.create_ui()
        self.update_step_content()
        
        # 绑定关闭事件
        self.dialog.protocol("WM_DELETE_WINDOW", self.on_closing)
        self.dialog.bind("<Destroy>", self._on_destroy, add="+")
        
        # 居中显示并显示窗口
        self.center_window()
        self.dialog.deiconify()
        
        # 初始检查：如果当前步骤设备未配置，给出提示
        self.check_initial_device_status()
        
        # 等待对话框关闭
        self.dialog.wait_window()
    
    def center_window(self):
        """居中显示窗口"""
        self.dialog.update_idletasks()
        screen_width = self.dialog.winfo_screenwidth()
        screen_height = self.dialog.winfo_screenheight()
        x = (screen_width - 800) // 2
        y = (screen_height - 800) // 2
        self.dialog.geometry(f"800x800+{x}+{y}")
    
    def create_ui(self):
        """创建用户界面"""
        # 主框架
        main_frame = ttk.Frame(self.dialog, padding="20")
        main_frame.pack(fill="both", expand=True)
        
        # 顶部患者信息和进度
        header_frame = ttk.Frame(main_frame)
        header_frame.pack(fill="x", pady=(0, 20))
        
        # 患者信息
        patient_label = ttk.Label(header_frame, 
                                 text=f"👤 患者: {self.patient_info['name']} ({self.patient_info['gender']}, {self.patient_info['age']}岁)",
                                 font=('Microsoft YaHei UI', 12, 'bold'))
        patient_label.pack(side="left")
        
        # 进度显示
        self.progress_label = ttk.Label(header_frame, 
                                       text=f"第 {self.current_step}/{self.total_steps} 步",
                                       font=('Microsoft YaHei UI', 14, 'bold'),
                                       foreground="#2196f3")
        self.progress_label.pack(side="right")
        
        # 进度条
        progress_frame = ttk.Frame(main_frame)
        progress_frame.pack(fill="x", pady=(0, 20))
        
        self.step_progress = ttk.Progressbar(progress_frame, mode='determinate', 
                                           length=600, style="TProgressbar")
        self.step_progress.pack(fill="x")
        self.step_progress['maximum'] = self.total_steps
        self.step_progress['value'] = self.current_step
        
        # 步骤内容区域
        content_frame = ttk.LabelFrame(main_frame, text="检测步骤", padding="20")
        content_frame.pack(fill="x", pady=(0, 15))
        
        # 步骤标题
        self.step_title = ttk.Label(content_frame, 
                                   text="",
                                   font=('Microsoft YaHei UI', 16, 'bold'))
        self.step_title.pack(pady=(0, 15))
        
        # 设备信息
        device_frame = ttk.Frame(content_frame)
        device_frame.pack(fill="x", pady=(0, 15))
        
        ttk.Label(device_frame, text="🔧 检测设备:", 
                 font=('Microsoft YaHei UI', 11, 'bold')).pack(side="left")
        self.device_label = ttk.Label(device_frame, text="", 
                                     font=('Microsoft YaHei UI', 11),
                                     foreground="#ff5722")
        self.device_label.pack(side="left", padx=(10, 0))
        
        ttk.Label(device_frame, text="⏱️ 检测时长:", 
                 font=('Microsoft YaHei UI', 11, 'bold')).pack(side="left", padx=(30, 0))
        self.duration_label = ttk.Label(device_frame, text="", 
                                       font=('Microsoft YaHei UI', 11),
                                       foreground="#4caf50")
        self.duration_label.pack(side="left", padx=(10, 0))
        
        # 检测说明
        desc_frame = ttk.LabelFrame(content_frame, text="检测说明", padding="15")
        desc_frame.pack(fill="x", pady=(0, 15))
        
        self.description_text = tk.Text(desc_frame, height=3, width=70,
                                       font=('Microsoft YaHei UI', 10),
                                       wrap=tk.WORD, relief='solid', borderwidth=1,
                                       bg='#f8f9fa', fg='#495057', state='disabled')
        self.description_text.pack(fill="x")
        
        # 状态和计时区域
        status_frame = ttk.LabelFrame(content_frame, text="检测状态", padding="15")
        status_frame.pack(fill="x", pady=(0, 15))
        
        # 状态标签
        self.status_label = ttk.Label(status_frame, text="⏸️ 等待开始", 
                                     font=('Microsoft YaHei UI', 14, 'bold'),
                                     foreground="#2196f3")
        self.status_label.pack(pady=(0, 10))
        
        # 时间显示
        time_frame = ttk.Frame(status_frame)
        time_frame.pack(fill="x")
        
        ttk.Label(time_frame, text="已用时间:", 
                 font=('Microsoft YaHei UI', 11)).pack(side="left")
        self.elapsed_label = ttk.Label(time_frame, text="00:00", 
                                      font=('Microsoft YaHei UI', 14, 'bold'),
                                      foreground="#ff5722")
        self.elapsed_label.pack(side="left", padx=(10, 30))
        
        ttk.Label(time_frame, text="剩余时间:", 
                 font=('Microsoft YaHei UI', 11)).pack(side="left")
        self.remaining_label = ttk.Label(time_frame, text="", 
                                        font=('Microsoft YaHei UI', 14, 'bold'),
                                        foreground="#4caf50")
        self.remaining_label.pack(side="left", padx=(10, 0))
        
        # 时间进度条
        self.time_progress = ttk.Progressbar(status_frame, mode='determinate', 
                                           length=500, style="TProgressbar")
        self.time_progress.pack(fill="x", pady=(10, 0))
        
        # 数据收集信息
        data_frame = ttk.LabelFrame(content_frame, text="数据记录", padding="10")
        data_frame.pack(fill="x", pady=(0, 10))
        
        self.data_info_label = ttk.Label(data_frame, 
                                        text="📊 数据记录：未开始",
                                        font=('Microsoft YaHei UI', 10))
        self.data_info_label.pack()
        
        # 底部按钮区域 - 重新布局
        button_frame = ttk.Frame(main_frame)
        button_frame.pack(fill="x", pady=(20, 0))
        
        # 单行按钮布局
        self.prev_btn = ttk.Button(button_frame, text="◀️ 上一步", 
                                  command=self.prev_step, state="disabled")
        self.prev_btn.pack(side="left", padx=(0, 10))
        
        self.next_btn = ttk.Button(button_frame, text="下一步 ▶️", 
                                  command=self.next_step, state="disabled")
        self.next_btn.pack(side="left", padx=(0, 50))  # 增加间距
        
        # 右侧按钮组
        self.start_btn = ttk.Button(button_frame, text="🚀 开始检测", 
                                   command=self.start_current_step,
                                   style="Success.TButton")
        self.start_btn.pack(side="right", padx=(10, 0))
        
        self.finish_btn = ttk.Button(button_frame, text="✅ 完成此步", 
                                    command=self.finish_current_step,
                                    state="disabled")
        self.finish_btn.pack(side="right")
    
    def update_step_content(self):
        """更新当前步骤的内容显示"""
        step_config = self.steps_config[self.current_step]
        
        # 更新进度标签
        self.progress_label.config(text=f"第 {self.current_step}/{self.total_steps} 步")
        self.step_progress['value'] = self.current_step
        
        # 更新步骤标题
        self.step_title.config(text=f"第{self.current_step}步：{step_config['name']}")
        
        # 更新设备和时长信息，添加状态图标
        device_configured, device_type = self.check_device_configured()
        status_icon = "✅" if device_configured else "❌"
        self.device_label.config(text=f"{status_icon} {step_config['device']}")
        self.duration_label.config(text=f"{step_config['duration']}秒")
        
        # 更新描述
        self.description_text.config(state='normal')
        self.description_text.delete(1.0, tk.END)
        
        # 如果设备未配置，添加警告信息
        if not device_configured:
            warning_text = f"⚠️ 警告：{device_type}设备未配置！\n请先在设备管理中配置设备。\n\n"
            self.description_text.insert(1.0, warning_text + step_config['description'])
        else:
            self.description_text.insert(1.0, step_config['description'])
        self.description_text.config(state='disabled')
        
        # 重置状态
        self.status_label.config(text="⏸️ 等待开始", foreground="#2196f3")
        self.elapsed_label.config(text="00:00")
        self.remaining_label.config(text=f"{step_config['duration']//60:02d}:{step_config['duration']%60:02d}")
        self.time_progress['maximum'] = step_config['duration']
        self.time_progress['value'] = 0
        self.data_info_label.config(text="📊 数据记录：未开始")
        
        self.prev_btn.config(state="normal" if self.current_step > 1 else "disabled")
        completed = self.current_step in self.step_results
        self.next_btn.config(text="完成检测" if self.current_step == self.total_steps else "下一步 ▶️",
                             state="normal" if completed else "disabled")
        self.start_btn.config(text="✅ 已完成" if completed else "🚀 开始检测",
                              state="normal" if device_configured and not completed else "disabled")
        self.finish_btn.config(state="disabled")
        if completed:
            self.status_label.config(text="✅ 步骤已完成")

    def _device_key(self):
        return {'坐垫': 'cushion', '脚垫': 'footpad', '步道': 'walkway_dual'}[self.steps_config[self.current_step]['device']]

    def check_device_configured(self):
        name = self.steps_config[self.current_step]['device']
        configured = self.main_ui is not None and self._device_key() in self.main_ui.device_manager.devices
        return configured, name

    def _ready_interface(self):
        ui = self.main_ui
        if (ui and ui.device_manager.current_device == self._device_key() and ui.is_running
                and ui.serial_interface and ui.serial_interface.is_connected()):
            return ui.serial_interface
        return None

    def _cancel_callback(self):
        if self._callback is not None:
            self.dialog.after_cancel(self._callback)
            self._callback = None

    def _schedule(self, delay, action):
        self._cancel_callback()
        def invoke():
            self._callback = None
            action()
        self._callback = self.dialog.after(delay, invoke)

    def start_current_step(self):
        if self.recorder or self._waiting_device or self._finishing or self.current_step in self.step_results:
            return
        configured, name = self.check_device_configured()
        if not configured or not self.main_ui.select_device_for_step(self._device_key()):
            messagebox.showwarning("设备未就绪", f"请检查{name}的设备配置。", parent=self.dialog)
            return
        self.start_btn.config(state="disabled")
        self.status_label.config(text=f"正在连接{name}…")
        self._waiting_device = True
        deadline = time.monotonic() + 15
        def check():
            interface = self._ready_interface()
            if interface:
                self._waiting_device = False
                self._begin_recording(interface)
            elif self.main_ui.device_connection_state == 'failed' or time.monotonic() >= deadline:
                self._waiting_device = False
                self.update_step_content()
                reason = self.main_ui.device_connection_error or "连接超时"
                messagebox.showwarning("设备未就绪", f"{name}：{reason}，请检查后重试。", parent=self.dialog)
            else:
                self._schedule(100, check)
        check()

    def _begin_recording(self, interface):
        now = datetime.now()
        config = self.steps_config[self.current_step]
        name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', '_', self.patient_info['name'])
        filename = f"{name}-第{self.current_step}步-{config['name']}-{now:%Y%m%d_%H%M%S_%f}.csv"
        path = Path('tmp') / now.date().isoformat() / 'detection_data' / filename
        try:
            if not db.update_test_step_status(self.step_ids[self.current_step], 'in_progress', start_time=now.isoformat()):
                raise RuntimeError("无法更新步骤状态")
            self.recorder = StepRecorder(path, interface, self.main_ui.device_manager.get_current_device_info())
            self.recorder.start()
        except Exception as exc:
            if self.recorder:
                self.recorder.stop()
                self.recorder = None
            if self.current_step in self.step_ids:
                db.update_test_step_status(self.step_ids[self.current_step], 'pending')
            self.update_step_content()
            messagebox.showerror("开始检测失败", str(exc), parent=self.dialog)
            return
        self.is_running = True
        self.status_label.config(text="🔄 检测进行中")
        self.finish_btn.config(state="normal")
        self.data_info_label.config(text="正在记录设备帧")
        self._timer_tick()

    def _device_lost(self):
        interface = self._ready_interface()
        return interface is not self.recorder.interface or interface.connection_generation != self.recorder.generation

    def _timer_tick(self):
        recorder = self.recorder
        if not self.is_running or not recorder:
            return
        if self._device_lost():
            recorder.error = recorder.error or "设备连接已中断，请重新执行此步"
        if recorder.error:
            self.finish_current_step()
            return
        elapsed = int(time.monotonic() - recorder.started_monotonic)
        config = self.steps_config[self.current_step]
        remaining = max(0, config['duration'] - elapsed)
        self.elapsed_label.config(text=f"{elapsed//60:02d}:{elapsed%60:02d}")
        self.remaining_label.config(text=f"{remaining//60:02d}:{remaining%60:02d}")
        self.time_progress['value'] = min(config['duration'], elapsed)
        if remaining == 0 and config['auto_finish']:
            self.finish_current_step(automatic=True)
        else:
            self._schedule(250, self._timer_tick)

    def _drain_recording(self, complete, on_done):
        """先摘除当前设备的回调，等待后台写盘收尾，再执行导航或提交步骤。"""
        self._cancel_callback()
        self._waiting_device = False
        recorder = self.recorder
        if recorder is None:
            on_done(None)
            return
        self._finishing = True
        self.is_running = False
        self.prev_btn.config(state="disabled")
        self.next_btn.config(state="disabled")
        self.finish_btn.config(state="disabled")
        self.status_label.config(text="正在保存采集数据…")
        recorder.stop(complete)
        def check():
            if not recorder.done.is_set():
                self._schedule(25, check)
                return
            self.recorder = None
            self._finishing = False
            on_done(recorder)
        check()

    def finish_current_step(self, automatic=False):
        if not self.is_running or self._finishing:
            return
        if self._device_lost():
            self.recorder.error = self.recorder.error or "设备连接已中断，请重新执行此步"
        def saved(recorder):
            if recorder.error or not recorder.rows:
                db.update_test_step_status(self.step_ids[self.current_step], 'pending')
                self.update_step_content()
                messagebox.showwarning("请重新检测", recorder.error or "未收到压力帧，请检查设备后重新执行此步。", parent=self.dialog)
                return
            notes = f"已保存 {recorder.rows} 帧，未配对帧 {recorder.pair_drops}"
            if not db.update_test_step_status(self.step_ids[self.current_step], 'completed',
                    data_file_path=str(recorder.path), end_time=datetime.now().isoformat(), notes=notes):
                self.update_step_content()
                messagebox.showerror("保存步骤失败", f"数据已写入 {recorder.path}，会话进度未保存。", parent=self.dialog)
                return
            self.step_results[self.current_step] = {'status': 'completed', 'data_file_path': str(recorder.path)}
            self.update_step_content()
            self.data_info_label.config(text=notes)
            if self.current_step == self.total_steps:
                self.complete_all_steps()
            elif automatic or messagebox.askyesno("步骤完成", "是否进入下一步？", parent=self.dialog):
                self._schedule(500, self.next_step)
        self._drain_recording(True, saved)

    def _leave_step(self, action):
        if self._finishing:
            return
        if self.is_running:
            # 模态确认框仍运行 Tk 事件循环。暂停计时，避免确认期间自动完成并跳页。
            self._cancel_callback()
            if not messagebox.askyesno("离开检测", "本步采集尚未完成，确定离开并保留已完成的步骤？", parent=self.dialog):
                self._timer_tick()
                return
        def left(recorder):
            if recorder:
                db.update_test_step_status(self.step_ids[self.current_step], 'pending')
            action()
        self._drain_recording(False, left)

    def prev_step(self):
        if self.current_step > 1:
            def previous():
                self.current_step -= 1
                self.update_step_content()
            self._leave_step(previous)

    def next_step(self):
        if self._finishing or self.current_step not in self.step_results:
            return
        self._cancel_callback()
        if self.current_step == self.total_steps:
            self.complete_all_steps()
        else:
            self.current_step += 1
            self.update_step_content()

    def complete_all_steps(self):
        missing = next((n for n in range(1, self.total_steps + 1) if n not in self.step_results), None)
        if missing:
            self.current_step = missing
            self.update_step_content()
            return
        if db.update_test_session_progress(self.session_info['id'], self.total_steps, 'completed'):
            self.dialog.destroy()
        else:
            messagebox.showerror("保存进度失败", "请重试完成检测。", parent=self.dialog)

    def exit_wizard(self):
        def leave():
            if db.update_test_session_progress(self.session_info['id'], len(self.step_results), 'interrupted'):
                self.dialog.destroy()
            else:
                self.update_step_content()
                messagebox.showerror("保存进度失败", "请重试退出。", parent=self.dialog)
        self._leave_step(leave)

    def on_closing(self):
        self.exit_wizard()

    def _on_destroy(self, event):
        if event.widget is self.dialog:
            self._cancel_callback()
            if self.recorder:
                # 主窗口退出会直接销毁向导；仍要摘回调、排空队列并保留可恢复的会话。
                if not self.recorder.stopping.is_set():
                    self.recorder.stop()
                db.update_test_step_status(self.step_ids[self.current_step], 'pending')
                db.update_test_session_progress(self.session_info['id'], len(self.step_results), 'interrupted')

    def check_initial_device_status(self):
        if not self.check_device_configured()[0]:
            messagebox.showwarning("设备未配置", "请先配置本步骤需要的设备。已完成的步骤将保留。", parent=self.dialog)


# 测试代码
if __name__ == "__main__":
    from sarcopenia_database import db
    
    root = tk.Tk()
    root.withdraw()  # 隐藏主窗口
    
    # 测试数据
    patient_info = {
        'id': 1,
        'name': '测试患者',
        'gender': '男',
        'age': 65
    }
    
    session_info = {
        'id': 1,
        'name': '测试会话'
    }
    
    # 创建检测向导
    wizard = DetectionWizardDialog(root, patient_info, session_info)
    
    root.destroy()
