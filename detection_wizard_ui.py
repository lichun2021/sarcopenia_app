#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
V2.0 五阶段多试次检测向导（保持现有医院风格）。

核心能力：
  - 统一执行 准备0(静立称重) + 4 动作(坐站起立/提踵/单腿站立左·右/原地踏步) 共 6 个有序试次
  - 支持未做满次数按比例折算、跳过动作/单侧(记 0 分)、单试次重测
  - 采集期自动执行“双足物理轴向方向异常监测”，偏差约 90° 时弹窗提示引导受试者调整朝向后重测
  - 单腿站立实时监测离地起表与对侧触地自动停表（患者友好上限 15s，坚持不到 15s 落脚即停）
  - 试次间可选短暂休息，支持直接进入下一项
  - 右侧常驻实时 1650×900 足底压力热力图（测前校准站位、测中实时可见），与下方站姿图示 1:1 方向同步
  - 每个试次保存后立即在本地执行轻量算法质检并展示即时结果
"""

from __future__ import annotations

import csv
from datetime import datetime, timedelta
import json
from pathlib import Path
import queue
import re
import threading
import time
import tkinter as tk
from tkinter import messagebox, simpledialog, ttk
from typing import Any, Dict, List, Optional

import numpy as np

from PIL import ImageTk

from assessment_database import AssessmentDatabase, assessment_db as db
from assessment_engine.analyzers import analyze_trial_recording
from assessment_engine.preprocessor import load_trial_csv
from assessment_protocol import (
    ACTION_DEFINITIONS,
    ACTION_HEEL_RAISE,
    ACTION_ORDER,
    ACTION_QUIET_STAND,
    ACTION_SINGLE_LEG,
    ACTION_SIT_TO_STAND,
    ACTION_STEPPING,
    SIDE_LEFT,
    SIDE_RIGHT,
    SUPPORT_LABELS,
    SUPPORT_NONE,
    SUPPORT_ONE_HAND,
    SUPPORT_TWO_HANDS,
)
from data_processor import DataProcessor
from mat_profile import (
    DEFAULT_MAT_PROFILE,
    FACING_AWAY_CHAIR,
    FACING_WALL,
    MatHardwareProfile,
    detect_orientation_mismatch,
    get_mat_profile,
    orient_to_body_frame,
)
from stance_diagram import render_stance_diagram_image
from visualization import LiveHeatmapCanvas


class TrialRecorder:
    """采集线程仅入队；后台工作线程执行 JQGY-YL-295 三步重映射、旋转、写 CSV + .meta.json 并维护实时监控快照。"""

    def __init__(
        self,
        path: Path,
        interface,
        device_info: Dict[str, Any],
        trial_meta: Dict[str, Any],
        baseline_load: float = 0.0,
    ):
        self.path = Path(path)
        self.partial_path = self.path.with_suffix(".csv.partial")
        self.meta_path = self.path.with_suffix(".meta.json")
        self.interface = interface
        self.generation = interface.connection_generation
        self.pair_drops_at_start = sum(getattr(interface, "pair_dropped", {}).copy().values())
        self.profile: MatHardwareProfile = get_mat_profile(device_info.get("spec_id"))
        raw_rot = int(device_info.get("rotation_deg", self.profile.default_rotation_deg))
        self.rotation_deg = 180 if (raw_rot % 360) == 180 else 0
        self.processor = DataProcessor(
            self.profile.array_rows,
            self.profile.array_cols,
            profile=self.profile,
            rotation_deg=self.rotation_deg,
        )
        self.trial_meta = dict(trial_meta)
        self.baseline_load = float(baseline_load or 0.0)

        self.started_at = datetime.now()
        self.started_monotonic = time.monotonic()
        self.frames: queue.Queue = queue.Queue(maxsize=512)
        self.stopping = threading.Event()
        self.paused = threading.Event()
        self.done = threading.Event()
        self.rows = 0
        self.dropped_bad_frames = 0
        self.duration_sec = 0.0
        self.error: Optional[str] = None
        self.commit_requested = False

        # 实时状态快照（供向导 UI 定时读取：方向自检缓冲、实时负荷、单腿离地/触地自动监测）
        self._live_lock = threading.Lock()
        self._orient_buffer: List[np.ndarray] = []
        self.live_total_load = 0.0
        self.live_left_ratio = 50.0
        self.live_right_ratio = 50.0
        self.sls_lifted_since: Optional[float] = None
        self.sls_hold_sec = 0.0
        self.sls_auto_touchdown = False
        self._sls_off_streak = 0
        self._sls_touch_streak = 0

        self.worker = threading.Thread(target=self._write, name="trial-csv-writer", daemon=False)

    def start(self):
        self.worker.start()
        self.interface.set_frame_listener(self.accept)

    def accept(self, frame):
        if self.error or self.stopping.is_set() or self.paused.is_set() or frame["captured_monotonic"] < self.started_monotonic:
            return
        if frame["connection_generation"] != self.generation:
            self.error = "采集中设备重新连接，请重新执行本试次"
            return
        try:
            self.frames.put_nowait(frame)
        except queue.Full:
            self.error = "写入队列已满，未能保存全部采集帧，请重新执行本试次"

    def stop(self, complete: bool = False):
        self.interface.set_frame_listener(None)
        self.pair_drops = max(0, sum(getattr(self.interface, "pair_dropped", {}).copy().values()) - self.pair_drops_at_start)
        self.commit_requested = complete
        self.stopping.set()
        try:
            self.frames.put_nowait(None)  # 哨兵立即唤醒写盘线程，免去 50ms 队列超时等待
        except queue.Full:
            pass

    def get_orientation_sample(self) -> List[np.ndarray]:
        with self._live_lock:
            return list(self._orient_buffer)

    def get_live_snapshot(self) -> Dict[str, Any]:
        with self._live_lock:
            return {
                "rows": self.rows,
                "total_load": self.live_total_load,
                "left_ratio": self.live_left_ratio,
                "right_ratio": self.live_right_ratio,
                "sls_lifted": self.sls_lifted_since is not None,
                "sls_hold_sec": self.sls_hold_sec,
                "sls_auto_touchdown": self.sls_auto_touchdown,
                "orient_frames": len(self._orient_buffer),
            }

    def _update_live_monitors(self, matrix_2d: np.ndarray, elapsed: float, stats: Dict[str, Any]):
        action_code = self.trial_meta.get("action_code")
        facing = self.trial_meta.get("facing", FACING_AWAY_CHAIR)
        side = self.trial_meta.get("side", "BOTH")

        # 旋转到人体规范坐标系用于单腿实时判定与左右统计
        body_mat, _, lr_pitch_mm = orient_to_body_frame(
            matrix_2d.astype(np.float64), facing, self.profile, self.rotation_deg
        )
        mid_c = body_mat.shape[1] // 2
        l_sum = float(body_mat[:, :mid_c].sum())
        r_sum = float(body_mat[:, mid_c:].sum())
        tot = l_sum + r_sum
        l_pct = (l_sum / tot * 100.0) if tot > 10 else 50.0
        r_pct = (100.0 - l_pct) if tot > 10 else 50.0

        with self._live_lock:
            self.live_total_load = tot
            self.live_left_ratio = round(l_pct, 1)
            self.live_right_ratio = round(r_pct, 1)

            # 采集前 ~2.5 秒（最多 90 帧）缓存用于双足物理轴向方向自检
            if action_code != ACTION_SINGLE_LEG and len(self._orient_buffer) < 90 and tot > 80.0:
                self._orient_buffer.append(matrix_2d.copy())

            # 单腿站立实时物理宽度离地起表 / 对侧触地自动停表（兼容受试者站在中线或任意位置单腿站立）
            if action_code == ACTION_SINGLE_LEG:
                base = self.baseline_load if self.baseline_load > 50.0 else max(tot, 1.0)
                col_p = body_mat.sum(axis=0)
                peak_c = float(col_p.max()) if col_p.size else 0.0
                nz = np.nonzero(col_p > max(peak_c * 0.08, 8.0))[0]
                span_mm = float(nz[-1] - nz[0] + 1) * lr_pitch_mm if nz.size > 0 else 0.0
                single_max_mm = max(185.0, lr_pitch_mm * 3.6)
                is_one_foot = (0.0 < span_mm <= single_max_mm) and (tot > base * 0.30)

                if self.sls_lifted_since is None:
                    if is_one_foot:
                        self._sls_off_streak += 1
                        if self._sls_off_streak >= 8:  # 约 0.18s 确认抬脚离地
                            self.sls_lifted_since = elapsed
                            self._sls_touch_streak = 0
                    else:
                        self._sls_off_streak = 0
                else:
                    self.sls_hold_sec = max(0.0, elapsed - self.sls_lifted_since)
                    if (not is_one_foot) and (span_mm > single_max_mm + 25.0 or tot < base * 0.20):
                        self._sls_touch_streak += 1
                        if self._sls_touch_streak >= 4:  # 约 0.09s 确认对侧脚触地
                            if self.sls_hold_sec >= 0.8:
                                self.sls_auto_touchdown = True
                            else:
                                # 短于 0.8s 视为上垫迈步过渡，自动重置等待正式单腿抬脚
                                self.sls_lifted_since = None
                                self.sls_hold_sec = 0.0
                                self._sls_off_streak = 0
                                self._sls_touch_streak = 0
                    else:
                        self._sls_touch_streak = 0

    def _write(self):
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            last_elapsed = 0.0
            with self.partial_path.open("x", newline="", encoding="utf-8") as output:
                writer = csv.writer(output)
                writer.writerow(["time", "max", "timestamp", "area", "press", "data"])
                while not self.stopping.is_set() or not self.frames.empty():
                    try:
                        frame = self.frames.get(timeout=0.05)
                    except queue.Empty:
                        continue
                    if frame is None:
                        continue
                    if len(frame["data"]) != self.profile.expected_payload_bytes:
                        # 串口偶发残帧静默跳过，避免因单帧丢字节中断整次患者评估
                        self.dropped_bad_frames += 1
                        continue
                    result = self.processor.process_frame_data(frame, enable_jq_transform=True)
                    if "error" in result:
                        raise ValueError(result["error"])
                    matrix = result["matrix_2d"]
                    stats = result["statistics"]
                    elapsed = frame["captured_monotonic"] - self.started_monotonic
                    last_elapsed = max(last_elapsed, elapsed)
                    timestamp = self.started_at + timedelta(seconds=elapsed)
                    wall_time = frame.get("timestamp") or timestamp.strftime("%H:%M:%S.%f")[:-3]
                    csv_timestamp = f"{timestamp:%Y/%m/%d} {wall_time.replace('.', ':')}"
                    values = matrix.ravel().tolist()
                    writer.writerow((
                        round(elapsed, 5),
                        stats["max_value"],
                        csv_timestamp,
                        stats["contact_area"],
                        stats["sum_value"],
                        json.dumps(values, separators=(",", ":")),
                    ))
                    self.rows += 1
                    self._update_live_monitors(matrix, elapsed, stats)

            self.duration_sec = round(last_elapsed, 3)
            if self.commit_requested and not self.error and self.rows:
                self.partial_path.rename(self.path)
                row_pitch_mm, col_pitch_mm = self.profile.cell_pitches_mm(self.rotation_deg)
                row_span_mm, col_span_mm = self.profile.physical_size_mm(self.rotation_deg)
                meta = {
                    **self.trial_meta,
                    "spec_id": self.profile.spec_id,
                    "model_code": self.profile.model_code,
                    "rows": int(self.profile.array_rows),
                    "cols": int(self.profile.array_cols),
                    "row_span_mm": round(float(row_span_mm), 3),
                    "col_span_mm": round(float(col_span_mm), 3),
                    "row_pitch_mm": round(float(row_pitch_mm), 6),
                    "col_pitch_mm": round(float(col_pitch_mm), 6),
                    "storage_order": "row_major_landscape",
                    "mat_rotation_deg": self.rotation_deg,
                    "physical_length_mm": self.profile.physical_length_mm,
                    "physical_width_mm": self.profile.physical_width_mm,
                    "frame_count": self.rows,
                    "duration_sec": self.duration_sec,
                    "recorded_at": self.started_at.isoformat(),
                }
                self.meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
            elif self.partial_path.exists():
                self.partial_path.unlink(missing_ok=True)
        except Exception as exc:
            self.error = f"保存采集数据失败：{exc}"
            self.partial_path.unlink(missing_ok=True)
        finally:
            self.done.set()


# 兼容旧名称引用
StepRecorder = TrialRecorder


class DetectionWizardDialog:
    """V2.0 五阶段多试次检测向导（医院白底蓝字卡片风格）。"""

    def __init__(self, parent, patient_info: Dict[str, Any], session_info: Dict[str, Any],
                 database: AssessmentDatabase = db):
        if hasattr(parent, "root"):
            self.main_ui = parent
            self.parent = parent.root
        else:
            self.parent = parent
            self.main_ui = None

        self.db = database
        self.patient_info = patient_info
        self.session_info = self.db.get_session_by_id(session_info["id"]) or session_info
        self.trials: List[Dict[str, Any]] = self.db.get_session_trials(self.session_info["id"])
        self.total_trials = len(self.trials)

        # 定位到第一个未处理（pending / in_progress）的试次
        self.current_idx = next(
            (i for i, tr in enumerate(self.trials) if tr["status"] not in ("completed", "skipped")),
            max(0, self.total_trials - 1),
        )
        self.is_running = False
        self.recorder: Optional[TrialRecorder] = None
        self._callback = None
        self._rest_callback = None
        self._rest_remaining = 0
        self._finishing = False
        self._waiting_device = False
        self._orientation_checked_this_trial = False
        self.completed_session = False

        if self.main_ui and hasattr(self.main_ui, "_active_detection_wizard"):
            self.main_ui._active_detection_wizard = self

        self.dialog = tk.Toplevel(self.parent)
        self.dialog.title(f"🔬 智能肌少症检测向导 (V2.0) - {patient_info['name']}")
        self.dialog.withdraw()
        self.dialog.resizable(True, True)
        self.dialog.transient(self.parent)
        self.dialog.configure(bg="#ffffff")
        try:
            self.dialog.iconbitmap("icon.ico")
        except Exception:
            pass

        try:
            self.create_ui()
            self.update_trial_view()
            vis = getattr(self.main_ui, "visualizer", None)
            if vis is not None and getattr(vis, "_last_raw_matrix", None) is not None and self._ready_interface() is not None:
                self.update_live_heatmap(vis._last_raw_matrix, getattr(vis, "_last_stats", None))
        except Exception:
            try:
                self.dialog.destroy()
            except Exception:
                pass
            raise

        self.dialog.protocol("WM_DELETE_WINDOW", self.on_closing)
        self.dialog.bind("<Destroy>", self._on_destroy, add="+")

        self.center_window()
        self.dialog.deiconify()
        self.dialog.lift()
        self.dialog.focus_force()
        self.dialog.grab_set()
        self.check_initial_device_status()
        if self.dialog.winfo_exists():
            self.dialog.wait_window()

    def center_window(self):
        self.dialog.update_idletasks()
        sw = self.dialog.winfo_screenwidth()
        sh = self.dialog.winfo_screenheight()
        req_w = self.dialog.winfo_reqwidth()
        req_h = self.dialog.winfo_reqheight()
        w = min(max(1140, req_w + 16), max(960, sw - 40))
        h = min(max(690, req_h + 16), max(620, sh - 60))
        self.dialog.minsize(min(1040, w), min(640, h))
        x = max(0, (sw - w) // 2)
        y = max(0, (sh - h) // 2)
        self.dialog.geometry(f"{w}x{h}+{x}+{y}")

    def create_ui(self):
        main_frame = ttk.Frame(self.dialog, padding="14 10 14 10", style="Hospital.TFrame")
        main_frame.pack(fill="both", expand=True)

        # 底部单行精简按钮区优先固定在窗口底端，确保任何分辨率下所有主按钮绝不被裁切
        bottom_area = ttk.Frame(main_frame, style="Hospital.TFrame")
        bottom_area.pack(side="bottom", fill="x", pady=(8, 0))

        self.prev_btn = ttk.Button(bottom_area, text="◀️ 上一项", command=self.prev_trial)
        self.prev_btn.pack(side="left", padx=(0, 6))

        self.next_btn = ttk.Button(bottom_area, text="下一项 ▶️", command=self.next_trial)
        self.next_btn.pack(side="left", padx=(0, 6))

        self.skip_btn = ttk.Button(bottom_area, text="⏭️ 跳过此项(0分)", command=self.skip_current_trial)
        self.skip_btn.pack(side="left", padx=(0, 6))

        self.retry_btn = ttk.Button(bottom_area, text="🔄 重测此项", command=self.retry_current_trial)
        self.retry_btn.pack(side="left", padx=(0, 6))

        self.complete_session_btn = ttk.Button(
            bottom_area, text="📄 结束评估并生成 PDF 报告", command=self.finish_assessment_now,
        )
        self.complete_session_btn.pack(side="right", padx=(8, 0))

        self.start_btn = ttk.Button(bottom_area, text="🚀 开始采集", command=self.start_current_trial,
                                    style="Success.TButton")
        self.start_btn.pack(side="right", padx=(8, 0))

        self.finish_btn = ttk.Button(bottom_area, text="✅ 完成本试次", command=self.finish_current_trial, state="disabled")
        self.finish_btn.pack(side="right")

        # 顶部患者与总体进度
        header = ttk.Frame(main_frame, style="Hospital.TFrame")
        header.pack(fill="x", pady=(0, 6))

        visit_no = self.session_info.get("visit_number", 1)
        ttk.Label(
            header,
            text=f"👤 患者: {self.patient_info['name']}（{self.patient_info['gender']}，{self.patient_info['age']}岁）  |  第 {visit_no} 次评估",
            font=("Microsoft YaHei UI", 12, "bold"),
            background="#ffffff",
            foreground="#2c3e50",
        ).pack(side="left")

        self.progress_label = ttk.Label(
            header, text="", font=("Microsoft YaHei UI", 11, "bold"),
            background="#ffffff", foreground="#1976d2",
        )
        self.progress_label.pack(side="right")

        # 6 步独立可视化指示条（将左脚单腿与右脚单腿明确拆为两步，避免漏看单侧引导）
        stage_bar = ttk.Frame(main_frame, style="Hospital.TFrame")
        stage_bar.pack(fill="x", pady=(0, 5))
        self.stage_badges: List[tk.Label] = []
        for idx, tr in enumerate(self.trials):
            short_title = self._badge_title_for_trial(idx, tr)
            lbl = tk.Label(
                stage_bar,
                text=short_title,
                font=("Microsoft YaHei UI", 9, "bold"),
                bg="#f1f5f9",
                fg="#475569",
                padx=6,
                pady=4,
                relief="solid",
                bd=1,
            )
            lbl.pack(side="left", expand=True, fill="x", padx=2)
            self.stage_badges.append(lbl)

        self.step_progress = ttk.Progressbar(main_frame, mode="determinate", maximum=max(1, self.total_trials))
        self.step_progress.pack(fill="x", pady=(0, 8))

        # 主体双栏驾驶舱：左栏=当前试次指令与采集反馈；右栏=实时足底压力热力图 + 同步站姿参考
        body_grid = ttk.Frame(main_frame, style="Hospital.TFrame")
        body_grid.pack(fill="both", expand=True)
        body_grid.columnconfigure(0, weight=1, minsize=460)
        body_grid.columnconfigure(1, weight=0)
        body_grid.rowconfigure(0, weight=1)

        # ==================== 左栏：当前试次指令、计时与质检 ====================
        left_col = ttk.Frame(body_grid, style="Hospital.TFrame")
        left_col.grid(row=0, column=0, sticky="nsew", padx=(0, 10))

        content = ttk.LabelFrame(left_col, text="当前评估试次", padding="10", style="Hospital.TLabelframe")
        content.pack(fill="both", expand=True, pady=(0, 6))

        title_row = ttk.Frame(content, style="Hospital.TFrame")
        title_row.pack(fill="x", pady=(0, 5))
        self.step_title = ttk.Label(title_row, text="", font=("Microsoft YaHei UI", 14, "bold"),
                                    background="#ffffff", foreground="#1976d2")
        self.step_title.pack(side="left")
        self.trial_status_badge = tk.Label(title_row, text="待检测", font=("Microsoft YaHei UI", 9, "bold"),
                                           bg="#e3f2fd", fg="#1976d2", padx=8, pady=2)
        self.trial_status_badge.pack(side="right")

        # 设备与时长信息行
        meta_row = ttk.Frame(content, style="Hospital.TFrame")
        meta_row.pack(fill="x", pady=(0, 4))
        self.device_label = ttk.Label(meta_row, text="", font=("Microsoft YaHei UI", 9), background="#ffffff")
        self.device_label.pack(side="left", padx=(0, 12))
        self.duration_label = ttk.Label(meta_row, text="", font=("Microsoft YaHei UI", 9, "bold"),
                                        background="#ffffff", foreground="#28a745")
        self.duration_label.pack(side="left")

        # 支撑方式轻量标注独立一行，防止文字过宽拥挤
        self.option_container = ttk.Frame(content, style="Hospital.TFrame")
        self.option_container.pack(fill="x", pady=(0, 6))
        self.support_var = tk.StringVar(value=SUPPORT_NONE)
        self.assisted_var = tk.BooleanVar(value=bool(self.session_info.get("baseline_assisted", False)))

        # 操作说明与安全要点
        desc_frame = ttk.LabelFrame(content, text="操作说明与安全要点", padding="8", style="Hospital.TLabelframe")
        desc_frame.pack(fill="both", expand=True, pady=(0, 6))

        self.description_text = tk.Text(
            desc_frame, width=42, height=6, font=("Microsoft YaHei UI", 9),
            wrap=tk.WORD, relief="flat", bg="#f8f9fa", fg="#2c3e50", state="disabled",
        )
        self.description_text.pack(fill="both", expand=True)
        self.safety_label = tk.Label(
            desc_frame, text="", font=("Microsoft YaHei UI", 9, "bold"),
            bg="#fff8e1", fg="#b45309", anchor="w", justify="left", wraplength=470, padx=8, pady=5,
        )
        self.safety_label.pack(fill="x", pady=(6, 0))

        # 计时与实时监测区域
        status_frame = ttk.LabelFrame(content, text="采集状态与实时反馈", padding="8", style="Hospital.TLabelframe")
        status_frame.pack(fill="x", pady=(0, 2))

        self.status_label = tk.Label(
            status_frame, text="⏸️ 等待开始", font=("Microsoft YaHei UI", 11, "bold"),
            bg="#ffffff", fg="#1976d2",
        )
        self.status_label.pack(pady=(0, 4))

        time_row = ttk.Frame(status_frame, style="Hospital.TFrame")
        time_row.pack(fill="x")
        ttk.Label(time_row, text="已用:", font=("Microsoft YaHei UI", 9), background="#ffffff").pack(side="left")
        self.elapsed_label = tk.Label(time_row, text="00:00", font=("Consolas", 11, "bold"), bg="#ffffff", fg="#e65100")
        self.elapsed_label.pack(side="left", padx=(4, 14))

        ttk.Label(time_row, text="上限/剩余:", font=("Microsoft YaHei UI", 9), background="#ffffff").pack(side="left")
        self.remaining_label = tk.Label(time_row, text="00:10", font=("Consolas", 11, "bold"), bg="#ffffff", fg="#28a745")
        self.remaining_label.pack(side="left", padx=(4, 10))

        self.live_load_label = tk.Label(time_row, text="实时负荷：--  |  左/右：--", font=("Microsoft YaHei UI", 9),
                                        bg="#ffffff", fg="#37474f")
        self.live_load_label.pack(side="right")

        self.time_progress = ttk.Progressbar(status_frame, mode="determinate")
        self.time_progress.pack(fill="x", pady=(6, 2))

        # 休息倒计时条（默认隐藏）
        self.rest_frame = tk.Frame(status_frame, bg="#e8f5e9", bd=1, relief="solid", padx=8, pady=4)
        self.rest_label = tk.Label(self.rest_frame, text="", font=("Microsoft YaHei UI", 9, "bold"),
                                   bg="#e8f5e9", fg="#1b5e20")
        self.rest_label.pack(side="left")
        ttk.Button(self.rest_frame, text="⏭️ 跳过休息", command=self.skip_rest_timer).pack(side="right")

        # 试次即时质检结果区
        data_frame = ttk.LabelFrame(left_col, text="本试次质检结果", padding="8", style="Hospital.TLabelframe")
        data_frame.pack(fill="x")
        self.data_info_label = tk.Label(
            data_frame, text="📊 等待开始采集（完成后自动执行本地信号质检）",
            font=("Microsoft YaHei UI", 9), bg="#ffffff", fg="#37474f",
            anchor="w", justify="left", wraplength=480,
        )
        self.data_info_label.pack(fill="x")

        # ==================== 右栏：实时足底压力热力图 + 同步站姿图示 ====================
        right_col = ttk.Frame(body_grid, style="Hospital.TFrame")
        right_col.grid(row=0, column=1, sticky="nsew")

        # 右上：实时压力热力图（测前校准站位 & 测中实时观察压力分布）
        hm_frame = ttk.LabelFrame(
            right_col, text="实时足底压力热力图（1650×900 mm）", padding="8 6 8 6", style="Hospital.TLabelframe"
        )
        hm_frame.pack(fill="x", pady=(0, 6))

        hm_top = ttk.Frame(hm_frame, style="Hospital.TFrame")
        hm_top.pack(fill="x", pady=(0, 4))
        self.hm_stats_label = tk.Label(
            hm_top, text="峰值: 0  |  总负荷: 0  |  左/右: 0% / 0%  |  触点: 0",
            font=("Microsoft YaHei UI", 9, "bold"), bg="#ffffff", fg="#1976d2", anchor="w",
        )
        self.hm_stats_label.pack(side="left")

        init_connected = self._ready_interface() is not None
        init_smooth = bool(getattr(getattr(self.main_ui, "visualizer", None), "enable_smoothing", True))
        self.hm_conn_badge = tk.Label(
            hm_top,
            text="● 实时在线" if init_connected else "○ 未连接",
            font=("Microsoft YaHei UI", 9, "bold"),
            bg="#ffffff",
            fg="#28a745" if init_connected else "#90a4ae",
        )
        self.hm_conn_badge.pack(side="right")

        self.live_heatmap = LiveHeatmapCanvas(
            hm_frame,
            profile=self._get_mat_profile(),
            rotation_deg=self._get_mat_rotation(),
            enable_smoothing=init_smooth,
            connected=init_connected,
            mat_width_px=440,
            mat_height_px=240,
        )
        self.live_heatmap.canvas.pack()

        hm_ctrl = ttk.Frame(hm_frame, style="Hospital.TFrame")
        hm_ctrl.pack(fill="x", pady=(4, 0))
        self.hm_smooth_btn = ttk.Button(
            hm_ctrl,
            text="✨ 高清平滑" if init_smooth else "▦ 原始网格",
            command=self._toggle_wizard_smoothing,
        )
        self.hm_smooth_btn.pack(side="left", padx=(0, 6))

        self.hm_flip_btn = ttk.Button(hm_ctrl, text="🔄 翻转180°", command=self._flip_wizard_180)
        self.hm_flip_btn.pack(side="left", padx=(0, 6))

        ttk.Label(
            hm_ctrl, text="● 蓝点 = 实时重心(COP)",
            font=("Microsoft YaHei UI", 8), background="#ffffff", foreground="#607d8b",
        ).pack(side="right")

        # 右下：1650×900 传感垫俯视站姿图示 + 站向切换（与上方热力图 1:1 方向一致）
        stance_frame = ttk.LabelFrame(
            right_col, text="推荐站姿图示与朝向切换（与上方热力图同向）", padding="8 6 8 6", style="Hospital.TLabelframe"
        )
        stance_frame.pack(fill="both", expand=True)

        stance_row = ttk.Frame(stance_frame, style="Hospital.TFrame")
        stance_row.pack(fill="both", expand=True)

        self.stance_canvas = tk.Canvas(
            stance_row, width=290, height=144, bg="#ffffff",
            highlightthickness=1, highlightbackground="#cfd8dc",
        )
        self.stance_canvas.pack(side="left")
        self._stance_photo = None

        self.facing_var = tk.StringVar(value=FACING_AWAY_CHAIR)
        facing_col = ttk.Frame(stance_row, style="Hospital.TFrame")
        facing_col.pack(side="left", fill="both", expand=True, padx=(12, 0))

        ttk.Label(facing_col, text="受试者站立朝向：", font=("Microsoft YaHei UI", 9, "bold"),
                  background="#ffffff", foreground="#37474f").pack(anchor="w", pady=(4, 6))
        ttk.Radiobutton(
            facing_col, text="面向短边（背对靠椅）", variable=self.facing_var,
            value=FACING_AWAY_CHAIR, command=self._on_facing_changed,
        ).pack(anchor="w", pady=(0, 6))
        ttk.Radiobutton(
            facing_col, text="面向长边（墙 / 屏幕）", variable=self.facing_var,
            value=FACING_WALL, command=self._on_facing_changed,
        ).pack(anchor="w", pady=(0, 8))
        ttk.Label(
            facing_col,
            text="提示：站上垫子后可直接对照上方\n实时热力图与左侧站姿图校准位置。",
            font=("Microsoft YaHei UI", 8), background="#ffffff", foreground="#607d8b", justify="left",
        ).pack(anchor="w")

    def _current_trial(self) -> Dict[str, Any]:
        return self.trials[self.current_idx]

    def _rebuild_option_widgets(self, trial: Dict[str, Any]):
        for w in self.option_container.winfo_children():
            w.destroy()
        if trial["action_code"] == ACTION_QUIET_STAND:
            ttk.Checkbutton(
                self.option_container,
                text="不能独立站立（双手轻扶标注）",
                variable=self.assisted_var,
            ).pack(side="left")
        else:
            self.support_var.set(trial.get("support_mode") or SUPPORT_NONE)
            ttk.Label(self.option_container, text="实际支撑:", font=("Microsoft YaHei UI", 9, "bold"),
                      background="#ffffff", foreground="#37474f").pack(side="left", padx=(0, 6))
            for code in (SUPPORT_NONE, SUPPORT_ONE_HAND, SUPPORT_TWO_HANDS):
                ttk.Radiobutton(
                    self.option_container,
                    text=SUPPORT_LABELS[code],
                    variable=self.support_var,
                    value=code,
                    command=self._on_support_mode_changed,
                ).pack(side="left", padx=(0, 8))

    def _on_support_mode_changed(self):
        trial = self._current_trial()
        if trial["action_code"] == ACTION_STEPPING:
            if self.support_var.get() == SUPPORT_TWO_HANDS:
                self.facing_var.set(FACING_WALL)
            else:
                self.facing_var.set(trial.get("facing") or FACING_AWAY_CHAIR)
            self._draw_stance_diagram()

    def _on_facing_changed(self):
        self._draw_stance_diagram()

    def _draw_stance_diagram(self):
        """在向导右侧渲染抗锯齿解剖足印俯视站姿示意图（含 5 根脚趾、足弓、墙/桌、靠椅与脚尖朝向箭头）。"""
        c = getattr(self, "stance_canvas", None)
        if c is None:
            return
        trial = self._current_trial()
        action = trial["action_code"]
        side = trial.get("side", "BOTH")
        facing = self.facing_var.get() or trial.get("facing") or FACING_AWAY_CHAIR

        pil_img = render_stance_diagram_image(action, side=side, facing=facing, width=290, height=144)
        self._stance_photo = ImageTk.PhotoImage(pil_img, master=self.dialog)
        c.delete("all")
        c.create_image(0, 0, anchor="nw", image=self._stance_photo)

    def _badge_title_for_trial(self, idx: int, tr: Dict[str, Any]) -> str:
        code = tr["action_code"]
        if code == ACTION_SINGLE_LEG:
            side_txt = "左脚单腿" if tr.get("side") == SIDE_LEFT else "右脚单腿"
            return f"{idx + 1}. {side_txt}"
        return f"{idx + 1}. {ACTION_DEFINITIONS[code].short_name}"

    def _refresh_stage_badges(self):
        for idx, (tr, badge) in enumerate(zip(self.trials, self.stage_badges)):
            st = tr.get("status", "pending")
            if idx == self.current_idx:
                badge.config(bg="#1976d2", fg="#ffffff")
            elif st == "completed":
                badge.config(bg="#d4edda", fg="#155724")
            elif st == "skipped":
                badge.config(bg="#e2e8f0", fg="#64748b")
            else:
                badge.config(bg="#f1f5f9", fg="#475569")

    def update_trial_view(self):
        self._cancel_rest_timer()
        trial = self._current_trial()
        ad = ACTION_DEFINITIONS[trial["action_code"]]
        done_count = sum(1 for t in self.trials if t["status"] in ("completed", "skipped"))

        self.progress_label.config(text=f"试次 {self.current_idx + 1} / {self.total_trials}（已处理 {done_count}）")
        self.step_progress["value"] = done_count
        self._refresh_stage_badges()

        self.step_title.config(text=f"第 {self.current_idx + 1} 步：{trial['label']}")

        status_styles = {
            "pending": ("待采集", "#e3f2fd", "#1976d2"),
            "in_progress": ("采集中", "#fff3cd", "#856404"),
            "completed": ("已完成", "#d4edda", "#155724"),
            "skipped": ("已跳过(0分)", "#e2e8f0", "#64748b"),
            "aborted": ("已中止", "#f8d7da", "#721c24"),
        }
        st_txt, st_bg, st_fg = status_styles.get(trial["status"], ("待采集", "#e3f2fd", "#1976d2"))
        self.trial_status_badge.config(text=st_txt, bg=st_bg, fg=st_fg)

        configured = self._is_mat_configured()
        rot = self._get_mat_rotation()
        flip_txt = " · 翻转180°" if (rot % 360) == 180 else ""
        self.device_label.config(
            text=f"{'✅' if configured else '❌'} JQGY-YL-295 单垫（1650×900{flip_txt}）",
            foreground="#28a745" if configured else "#dc3545",
        )
        dur_hint = f"{ad.target_duration_sec}秒" + (" 自动结束" if ad.auto_finish_on_time else " 上限 / 满次可结束")
        self.duration_label.config(text=f"⏱️ {dur_hint}")

        self._rebuild_option_widgets(trial)
        self.facing_var.set(trial.get("facing") or ad.default_facing)
        self._draw_stance_diagram()

        self.description_text.config(state="normal")
        self.description_text.delete("1.0", tk.END)
        if trial["action_code"] == ACTION_SINGLE_LEG:
            if trial.get("side") == SIDE_LEFT:
                sls_guide = (
                    "【当前引导：左脚踩稳垫面，请抬起右脚】\n"
                    "1. 侧对墙或桌子站在传感垫中央，左脚踩稳，将右脚完全抬离垫面约一拳高（右脚不要靠在左腿上）。\n"
                    "2. 右脚离地后自动开始计时，最长 15 秒即达标自动结束；坚持不到 15 秒时右脚一落地即自动停表。\n"
                    "3. 完成左脚后再进入下一步测量右脚；如单侧无法完成可直接跳过。"
                )
            else:
                sls_guide = (
                    "【当前引导：右脚踩稳垫面，请抬起左脚】\n"
                    "1. 侧对墙或桌子站在传感垫中央，右脚踩稳，将左脚完全抬离垫面约一拳高（左脚不要靠在右腿上）。\n"
                    "2. 左脚离地后自动开始计时，最长 15 秒即达标自动结束；坚持不到 15 秒时左脚一落地即自动停表。\n"
                    "3. 如单侧无法完成可直接跳过。"
                )
            self.description_text.insert("1.0", f"{sls_guide}\n{ad.facing_tip}")
        else:
            self.description_text.insert("1.0", f"{ad.instructions}\n{ad.facing_tip}")
        self.description_text.config(state="disabled")
        self.safety_label.config(text=f"⚠️ {ad.safety_tip}")

        self.elapsed_label.config(text="00:00")
        self.remaining_label.config(text=f"{ad.target_duration_sec // 60:02d}:{ad.target_duration_sec % 60:02d}")
        self.time_progress["maximum"] = max(1, ad.target_duration_sec)
        self.time_progress["value"] = 0
        self.live_load_label.config(text="实时负荷：--  |  左/右：--")

        is_done = trial["status"] == "completed"
        is_skipped = trial["status"] == "skipped"
        quiet_done = any(t["action_code"] == ACTION_QUIET_STAND and t["status"] == "completed" for t in self.trials)
        any_action_done = any(t["action_code"] != ACTION_QUIET_STAND and t["status"] == "completed" for t in self.trials)

        if is_done:
            self.status_label.config(text="✅ 本试次已完成", fg="#28a745")
            summary = (trial.get("trial_metrics") or {}).get("summary_text") or trial.get("notes") or "已保存采集数据"
            self.data_info_label.config(text=f"✅ {summary}")
        elif is_skipped:
            self.status_label.config(text="⏭️ 已跳过此试次", fg="#64748b")
            self.data_info_label.config(text="⏭️ 此项已跳过（整项动作跳过时对应部位记 0 分）")
        else:
            self.status_label.config(text="⏸️ 等待开始", fg="#1976d2")
            self.data_info_label.config(text="📊 等待开始采集（完成后自动执行本地信号质检）")

        self.prev_btn.config(state="normal" if self.current_idx > 0 else "disabled")
        self.next_btn.config(state="normal" if self.current_idx < self.total_trials - 1 else "disabled")
        self.skip_btn.config(state="disabled" if (ad.is_mandatory or is_done) else "normal")
        self.retry_btn.config(state="normal" if (is_done or is_skipped) else "disabled")
        self.start_btn.config(
            text="✅ 已完成" if is_done else "🚀 开始采集",
            state="normal" if (configured and not is_done) else "disabled",
        )
        self.finish_btn.config(state="disabled")
        if hasattr(self, "hm_flip_btn"):
            self.hm_flip_btn.config(state="normal" if configured else "disabled")
        # 只要静立称重完成且至少完成了 1 个动作试次，即可随时结束评估出 PDF 报告
        self.complete_session_btn.config(state="normal" if (quiet_done and any_action_done) else "disabled")

    def _get_mat_profile(self) -> MatHardwareProfile:
        if self.main_ui and getattr(self.main_ui, "profile", None):
            return self.main_ui.profile
        return get_mat_profile(self.session_info.get("mat_spec_id"))

    def update_live_heatmap(self, matrix_2d: Optional[np.ndarray], stats: Optional[Dict[str, Any]] = None):
        """接收主界面实时传感帧并刷新向导内嵌热力图（纯 NumPy+Pillow，约 1.5ms/帧，不阻塞采集）。"""
        if not self.dialog or not self.dialog.winfo_exists() or not hasattr(self, "live_heatmap"):
            return
        connected = self._ready_interface() is not None
        self.live_heatmap.set_connection_state(connected)
        if connected:
            self.hm_conn_badge.config(text="● 实时在线", fg="#28a745")
        else:
            self.hm_conn_badge.config(text="○ 未连接", fg="#90a4ae")
            self.hm_stats_label.config(text="峰值: 0  |  总负荷: 0  |  左/右: 0% / 0%  |  触点: 0")
            return
        if matrix_2d is not None:
            self.live_heatmap.update_data(matrix_2d, stats)
        if stats:
            self.hm_stats_label.config(
                text=(
                    f"峰值: {stats.get('max_value', 0)}  |  总负荷: {stats.get('sum_value', 0)}  |  "
                    f"左/右: {stats.get('left_ratio', 0.0):.0f}% / {stats.get('right_ratio', 0.0):.0f}%  |  "
                    f"触点: {stats.get('nonzero_count', 0)}"
                )
            )

    def _toggle_wizard_smoothing(self):
        if not hasattr(self, "live_heatmap"):
            return
        new_state = not self.live_heatmap.enable_smoothing
        self.live_heatmap.set_smoothing_enabled(new_state)
        self.hm_smooth_btn.config(text="✨ 高清平滑" if new_state else "▦ 原始网格")
        # 同步到主界面热力图，保持两处视图一致
        if self.main_ui and getattr(self.main_ui, "visualizer", None):
            if self.main_ui.visualizer.enable_smoothing != new_state:
                self.main_ui.toggle_heatmap_smoothing()

    def _flip_wizard_180(self):
        if self.is_running or self._finishing:
            return
        if self.main_ui and hasattr(self.main_ui, "flip_mat_180"):
            self.main_ui.flip_mat_180()
            rot = self._get_mat_rotation()
        else:
            rot = 0 if (self._get_mat_rotation() % 360) == 180 else 180
        if hasattr(self, "live_heatmap"):
            self.live_heatmap.set_rotation(rot)
        self.update_trial_view()

    def _is_mat_configured(self) -> bool:
        return bool(self.main_ui and self.main_ui.device_manager.get_current_device_info())

    def _get_mat_rotation(self) -> int:
        if self.main_ui:
            return self.main_ui.device_manager.get_rotation_deg()
        return int(self.session_info.get("mat_rotation_deg", DEFAULT_MAT_PROFILE.default_rotation_deg))

    def _ready_interface(self):
        ui = self.main_ui
        if ui and ui.is_running and ui.serial_interface and ui.serial_interface.is_connected():
            return ui.serial_interface
        return None

    def _cancel_callback(self):
        if self._callback is not None:
            try:
                self.dialog.after_cancel(self._callback)
            except Exception:
                pass
            self._callback = None

    def _schedule(self, delay_ms: int, fn):
        self._cancel_callback()

        def _run():
            self._callback = None
            fn()

        self._callback = self.dialog.after(delay_ms, _run)

    def _cancel_rest_timer(self):
        if self._rest_callback is not None:
            try:
                self.dialog.after_cancel(self._rest_callback)
            except Exception:
                pass
            self._rest_callback = None
        self._rest_remaining = 0
        self.rest_frame.pack_forget()

    def _start_rest_timer(self, seconds: int):
        if seconds <= 0:
            return
        self._cancel_rest_timer()
        self._rest_remaining = int(seconds)
        self.rest_frame.pack(fill="x", pady=(6, 0))
        self._tick_rest()

    def _tick_rest(self):
        if self._rest_remaining <= 0:
            self._cancel_rest_timer()
            self.status_label.config(text="✅ 休息结束，可开始下一遍采集", fg="#28a745")
            return
        m, s = divmod(self._rest_remaining, 60)
        self.rest_label.config(text=f"⏳ 遍/组间休息倒计时：{m:02d}:{s:02d}（让受试者充分恢复，也可点击右侧跳过）")
        self._rest_remaining -= 1
        self._rest_callback = self.dialog.after(1000, self._tick_rest)

    def skip_rest_timer(self):
        self._cancel_rest_timer()
        self.status_label.config(text="⏸️ 等待开始", fg="#1976d2")

    def start_current_trial(self):
        if self.recorder or self._waiting_device or self._finishing:
            self.status_label.config(text="⏳ 正在完成上一项保存或设备连接，请稍候 1 秒后再点开始...", fg="#d48806")
            return
        trial = self._current_trial()
        if trial["status"] == "completed":
            return
        # 强制先完成静立称重
        if trial["action_code"] != ACTION_QUIET_STAND:
            quiet_ok = any(t["action_code"] == ACTION_QUIET_STAND and t["status"] == "completed" for t in self.trials)
            if not quiet_ok:
                messagebox.showwarning("请先完成静立称重", "准备 0（静立称重）为体重基准必做项，请先完成第 1 步静立称重。", parent=self.dialog)
                self.current_idx = 0
                self.update_trial_view()
                return

        if not self._is_mat_configured():
            messagebox.showwarning("设备未配置", "请先在主界面配置 JQGY-YL-295 传感垫。", parent=self.dialog)
            return

        self._cancel_rest_timer()
        self.start_btn.config(state="disabled")
        self.status_label.config(text="🔄 正在检查传感垫连接...", fg="#1976d2")
        self._waiting_device = True
        if self.main_ui and not self._ready_interface():
            self.main_ui.auto_connect_device()

        deadline = time.monotonic() + 12.0

        def _wait():
            iface = self._ready_interface()
            if iface:
                self._waiting_device = False
                self._begin_recording(iface)
            elif (self.main_ui and self.main_ui.device_connection_state == "failed") or time.monotonic() >= deadline:
                self._waiting_device = False
                self.update_trial_view()
                reason = (self.main_ui.device_connection_error if self.main_ui else None) or "连接超时"
                messagebox.showwarning("设备未就绪", f"传感垫连接失败：{reason}", parent=self.dialog)
            else:
                self._schedule(100, _wait)

        _wait()

    def _begin_recording(self, interface):
        trial = self._current_trial()
        now = datetime.now()
        safe_name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", self.patient_info["name"])
        support_mode = SUPPORT_NONE if trial["action_code"] == ACTION_QUIET_STAND else self.support_var.get()
        facing = self.facing_var.get() or trial["facing"]

        filename = (
            f"{safe_name}-S{self.session_info['id']}-T{trial['trial_order']:02d}-"
            f"{trial['action_code']}-{trial['side']}-{now:%Y%m%d_%H%M%S}.csv"
        )
        path = Path("tmp") / now.date().isoformat() / "detection_data" / filename

        # 若为模拟大垫，自动切换对应动作波形方便联调演示
        if hasattr(interface, "set_simulation_mode"):
            interface.set_simulation_mode(trial["action_code"], side=trial["side"], facing=facing)

        dev_info = dict(self.main_ui.device_manager.get_current_device_info())
        trial_meta = {
            "session_id": self.session_info["id"],
            "trial_id": trial["id"],
            "action_code": trial["action_code"],
            "trial_index": trial["trial_index"],
            "side": trial["side"],
            "support_mode": support_mode,
            "facing": facing,
            "label": trial["label"],
        }
        try:
            self.db.update_trial(
                trial["id"], "in_progress",
                support_mode=support_mode, facing=facing, start_time=now.isoformat(),
            )
            self.recorder = TrialRecorder(
                path=path,
                interface=interface,
                device_info=dev_info,
                trial_meta=trial_meta,
                baseline_load=float(self.session_info.get("baseline_total_load") or 0.0),
            )
            self.recorder.start()
        except Exception as exc:
            if self.recorder:
                self.recorder.stop(False)
                self.recorder = None
            self.db.update_trial(trial["id"], "pending")
            self.update_trial_view()
            messagebox.showerror("启动采集失败", str(exc), parent=self.dialog)
            return

        self.is_running = True
        self._orientation_checked_this_trial = False
        self.status_label.config(text="🔴 正在采集中...", fg="#d32f2f")
        self.finish_btn.config(state="normal")
        self.skip_btn.config(state="disabled")
        self.retry_btn.config(state="disabled")
        if hasattr(self, "hm_flip_btn"):
            self.hm_flip_btn.config(state="disabled")
        self.data_info_label.config(text="📡 正在以 45 Hz 记录 JQGY-YL-295 压力矩阵帧...")
        self._timer_tick()

    def _device_lost(self) -> bool:
        iface = self._ready_interface()
        return self.recorder is None or iface is not self.recorder.interface or iface.connection_generation != self.recorder.generation

    def _timer_tick(self):
        rec = self.recorder
        if not self.is_running or rec is None:
            return
        if self._device_lost():
            rec.error = rec.error or "传感垫连接已中断，请检查连接后重测本试次"
        if rec.error:
            self.finish_current_trial()
            return

        trial = self._current_trial()
        ad = ACTION_DEFINITIONS[trial["action_code"]]
        elapsed = max(0.0, time.monotonic() - rec.started_monotonic)
        elapsed_i = int(elapsed)

        snap = rec.get_live_snapshot()
        if trial["action_code"] == ACTION_SINGLE_LEG:
            hold_sec = float(snap["sls_hold_sec"]) if snap["sls_lifted"] else 0.0
            remaining = max(0, int(ad.target_duration_sec - hold_sec))
            self.elapsed_label.config(text=f"{int(hold_sec) // 60:02d}:{int(hold_sec) % 60:02d}")
            self.remaining_label.config(text=f"{remaining // 60:02d}:{remaining % 60:02d}")
            self.time_progress["value"] = min(ad.target_duration_sec, hold_sec)
        else:
            remaining = max(0, ad.target_duration_sec - elapsed_i)
            self.elapsed_label.config(text=f"{elapsed_i // 60:02d}:{elapsed_i % 60:02d}")
            self.remaining_label.config(text=f"{remaining // 60:02d}:{remaining % 60:02d}")
            self.time_progress["value"] = min(ad.target_duration_sec, elapsed)

        base_load = float(self.session_info.get("baseline_total_load") or 0.0)
        if base_load > 50:
            pct_bw = snap["total_load"] / base_load * 100.0
            self.live_load_label.config(
                text=f"负荷：{pct_bw:.0f}% 体重  |  左 {snap['left_ratio']:.0f}% / 右 {snap['right_ratio']:.0f}%  |  {snap['rows']} 帧"
            )
        else:
            self.live_load_label.config(
                text=f"总负荷：{snap['total_load']:.0f}  |  左 {snap['left_ratio']:.0f}% / 右 {snap['right_ratio']:.0f}%  |  {snap['rows']} 帧"
            )

        # ---- 数据驱动方向异常自动监测（采集约 2 秒时检测一次）----
        if (
            not self._orientation_checked_this_trial
            and trial["action_code"] != ACTION_SINGLE_LEG
            and snap["orient_frames"] >= 45
        ):
            self._orientation_checked_this_trial = True
            sample = rec.get_orientation_sample()
            chk = detect_orientation_mismatch(
                sample,
                expected_facing=rec.trial_meta["facing"],
                profile=rec.profile,
                mat_rotation_deg=rec.rotation_deg,
            )
            if chk.is_mismatch:
                self._cancel_callback()
                rec.paused.set()
                pause_start = time.monotonic()
                other_facing = FACING_WALL if rec.trial_meta["facing"] == FACING_AWAY_CHAIR else FACING_AWAY_CHAIR
                other_cn = "面向长边(墙/屏)" if other_facing == FACING_WALL else "面向短边(背靠椅)"
                choice = messagebox.askyesnocancel(
                    "检测到受试者站立朝向与图示不一致",
                    f"{chk.message}\n\n"
                    f"【是】：按您当前站姿自动切换为【{other_cn}】并停止重测（无需人转身）；\n"
                    "【否】：保持原图示朝向，停止本次采集并调整站姿后重测；\n"
                    "【取消】：忽略提示，继续当前采集。",
                    parent=self.dialog,
                )
                if choice is True:
                    def _after_switch(_r):
                        self.db.update_trial(trial["id"], "pending", facing=other_facing)
                        self.trials = self.db.get_session_trials(self.session_info["id"])
                        self.update_trial_view()

                    self._drain_recording(False, _after_switch)
                    return
                if choice is False:
                    def _after_abort(_r):
                        self.db.update_trial(trial["id"], "pending")
                        self.trials = self.db.get_session_trials(self.session_info["id"])
                        self.update_trial_view()

                    self._drain_recording(False, _after_abort)
                    return
                # 忽略提示继续采集：扣除弹窗停留时长并恢复收帧，防止产生超大文件或直接超时
                rec.started_monotonic += (time.monotonic() - pause_start)
                rec.paused.clear()

        # ---- 单腿站立实时提示与触地自动停表 ----
        if trial["action_code"] == ACTION_SINGLE_LEG:
            sup_cn = "左脚" if trial.get("side") == SIDE_LEFT else "右脚"
            lift_cn = "右脚" if trial.get("side") == SIDE_LEFT else "左脚"
            if snap["sls_lifted"]:
                self.status_label.config(
                    text=f"🟢 {sup_cn}单腿保持中（{lift_cn}已离地）：{snap['sls_hold_sec']:.1f} 秒（满 {ad.target_duration_sec}s 即达标，落脚自动停表）",
                    fg="#28a745",
                )
                if snap["sls_auto_touchdown"] or snap["sls_hold_sec"] >= ad.target_duration_sec:
                    self.finish_current_trial(automatic=True)
                    return
            else:
                self.status_label.config(
                    text=f"🔴 请【{sup_cn}踩稳】，抬起【{lift_cn}】离开垫面（离地起表，{lift_cn}落地即停）...",
                    fg="#d32f2f",
                )
            # 单腿站立预留最多 15s 站稳准备缓冲，避免准备几秒就把 15s 保持时间提前截断
            if elapsed >= ad.target_duration_sec + 15:
                self.finish_current_trial(automatic=True)
            else:
                self._schedule(200, self._timer_tick)
            return

        if remaining == 0 and ad.auto_finish_on_time:
            self.finish_current_trial(automatic=True)
        elif elapsed >= ad.target_duration_sec:
            self.finish_current_trial(automatic=True)
        else:
            self._schedule(200, self._timer_tick)

    def _drain_recording(self, complete: bool, on_done):
        self._cancel_callback()
        self._waiting_device = False
        rec = self.recorder
        if rec is None:
            on_done(None)
            return
        self._finishing = True
        self.is_running = False
        self.prev_btn.config(state="disabled")
        self.next_btn.config(state="disabled")
        self.finish_btn.config(state="disabled")
        self.status_label.config(text="💾 正在保存并执行本地信号质检...", fg="#1976d2")
        rec.stop(complete)

        def _poll():
            if not rec.done.is_set():
                self._schedule(10, _poll)
                return
            self.recorder = None
            self._finishing = False
            on_done(rec)

        _poll()

    def finish_current_trial(self, automatic: bool = False):
        if not self.is_running or self._finishing:
            return
        if self._device_lost() and self.recorder:
            self.recorder.error = self.recorder.error or "设备连接中断，请重测本试次"

        trial = self._current_trial()

        def _saved(rec: Optional[TrialRecorder]):
            if rec is None or rec.error or not rec.rows:
                self.db.update_trial(trial["id"], "pending")
                self.trials = self.db.get_session_trials(self.session_info["id"])
                self.update_trial_view()
                messagebox.showwarning("请重测", (rec.error if rec else None) or "未收到有效压力帧。", parent=self.dialog)
                return

            base_load = float(self.session_info.get("baseline_total_load") or 0.0)
            base_meta = self.session_info.get("baseline_meta") or {}
            same_facing_hint = (
                base_meta.get("split_col")
                if base_meta.get("facing") == rec.trial_meta["facing"]
                else None
            )
            assisted = bool(self.assisted_var.get()) if trial["action_code"] == ACTION_QUIET_STAND else False
            self._finishing = True

            def _apply_metrics(metrics: Dict[str, Any]):
                self._finishing = False
                if not self.dialog or not self.dialog.winfo_exists():
                    return
                if trial["action_code"] == ACTION_QUIET_STAND:
                    if not metrics.get("valid"):
                        self.db.update_trial(trial["id"], "pending")
                        self.trials = self.db.get_session_trials(self.session_info["id"])
                        self.update_trial_view()
                        messagebox.showwarning("静立称重无效", metrics.get("summary_text", "未检测到有效双足站立负荷，请重测。"), parent=self.dialog)
                        return
                    self.db.update_session_baseline(
                        self.session_info["id"],
                        baseline_total_load=metrics["baseline_total_load"],
                        baseline_assisted=assisted,
                        baseline_meta={
                            "left_ratio": metrics["left_ratio"],
                            "right_ratio": metrics["right_ratio"],
                            "split_col": metrics["split_col"],
                            "facing": rec.trial_meta["facing"],
                        },
                    )
                    self.session_info = self.db.get_session_by_id(self.session_info["id"]) or self.session_info

                notes = f"已保存 {rec.rows} 帧 ({rec.duration_sec:.1f}s) | {metrics.get('summary_text', '')}"
                self.db.update_trial(
                    trial["id"],
                    "completed",
                    support_mode=rec.trial_meta["support_mode"],
                    facing=rec.trial_meta["facing"],
                    data_file_path=str(rec.path),
                    frame_count=rec.rows,
                    duration_sec=rec.duration_sec,
                    sample_rate_hz=rec.profile.expected_fps,
                    trial_metrics=metrics,
                    end_time=datetime.now().isoformat(),
                    notes=notes,
                )
                self.trials = self.db.get_session_trials(self.session_info["id"])
                self.update_trial_view()

                # 自动推进逻辑：单腿站立若保持过短(<2.0s，疑似误触/刚上垫落脚)则停留本步提醒重测或手动下一项，绝不悄悄跳过左脚
                rest_sec = int(trial.get("rest_after_sec") or 0)
                if self.current_idx < self.total_trials - 1:
                    next_trial = self.trials[self.current_idx + 1]
                    is_short_sls = (
                        trial["action_code"] == ACTION_SINGLE_LEG
                        and float(metrics.get("hold_time_sec") or 0.0) < 2.0
                    )
                    if is_short_sls:
                        sup_cn = "左脚" if trial.get("side") == SIDE_LEFT else "右脚"
                        hold_s = float(metrics.get("hold_time_sec") or 0.0)
                        self.status_label.config(
                            text=f"⚠️ {sup_cn}单腿仅保持 {hold_s:.1f}s（可点【🔄 重测此项】重测，或点【下一项 ▶️】继续）",
                            fg="#d48806",
                        )
                    elif rest_sec > 0 and next_trial["action_code"] == trial["action_code"]:
                        self.current_idx += 1
                        self.update_trial_view()
                        self._start_rest_timer(rest_sec)
                    elif automatic:
                        def _advance_with_banner():
                            prev_label = trial["label"]
                            self.next_trial()
                            if self.dialog and self.dialog.winfo_exists():
                                cur_t = self._current_trial()
                                self.status_label.config(
                                    text=f"✅ 上一项已完成 → 当前请准备【{cur_t['label']}】",
                                    fg="#1976d2",
                                )
                        self._schedule(1200, _advance_with_banner)
                else:
                    if messagebox.askyesno("全部试次完成", "所有评估试次已完成！是否立即结束评估并生成 PDF 报告？", parent=self.dialog):
                        self.finish_assessment_now()

            # 在后台线程解析 CSV 并执行本地信号质检，主线程轻量轮询收结果（严禁子线程调用 Tk .after）
            qc_done = threading.Event()
            qc_holder: Dict[str, Any] = {"metrics": None}

            def _qc_worker():
                try:
                    loaded = load_trial_csv(rec.path, facing=rec.trial_meta["facing"], mat_rotation_deg=rec.rotation_deg)
                    res = analyze_trial_recording(
                        trial["action_code"], loaded,
                        baseline_load=base_load,
                        side=trial["side"],
                        assisted=assisted,
                        hint_split_col=same_facing_hint,
                    )
                except Exception as exc:
                    res = {"valid": False, "summary_text": f"质检解析异常：{exc}"}
                qc_holder["metrics"] = res
                qc_done.set()

            def _poll_qc():
                if not self.dialog or not self.dialog.winfo_exists():
                    self._finishing = False
                    return
                if not qc_done.is_set():
                    self._schedule(10, _poll_qc)
                    return
                _apply_metrics(qc_holder["metrics"])

            threading.Thread(target=_qc_worker, name="trial-local-qc", daemon=True).start()
            self._schedule(10, _poll_qc)

        self._drain_recording(True, _saved)

    def _leave_trial(self, action):
        if self._finishing:
            return
        self._cancel_rest_timer()
        if self.is_running:
            self._cancel_callback()
            if not messagebox.askyesno("中断当前试次", "当前试次正在采集中，离开将丢弃本试次未完成数据，确定吗？", parent=self.dialog):
                self._timer_tick()
                return

        def _after(rec):
            if rec:
                self.db.update_trial(self._current_trial()["id"], "pending")
                self.trials = self.db.get_session_trials(self.session_info["id"])
            action()

        self._drain_recording(False, _after)

    def prev_trial(self):
        if self.current_idx > 0:
            def _go():
                self.current_idx -= 1
                self.update_trial_view()
            self._leave_trial(_go)

    def next_trial(self):
        if self.current_idx < self.total_trials - 1:
            def _go():
                self.current_idx += 1
                self.update_trial_view()
            self._leave_trial(_go)

    def skip_current_trial(self):
        trial = self._current_trial()
        ad = ACTION_DEFINITIONS[trial["action_code"]]
        if ad.is_mandatory:
            messagebox.showinfo("必做项", "静立称重为必做项，不可跳过。", parent=self.dialog)
            return

        def _do_skip():
            self.db.update_trial(trial["id"], "skipped", notes="操作员手动跳过")
            self.trials = self.db.get_session_trials(self.session_info["id"])
            if self.current_idx < self.total_trials - 1:
                self.current_idx += 1
            self.update_trial_view()

        self._leave_trial(_do_skip)

    def retry_current_trial(self):
        trial = self._current_trial()
        if not messagebox.askyesno("重测确认", f"确定清除并重新采集【{trial['label']}】吗？", parent=self.dialog):
            return

        def _do_retry():
            self.db.update_trial(trial["id"], "pending", notes="")
            self.trials = self.db.get_session_trials(self.session_info["id"])
            self.update_trial_view()

        self._leave_trial(_do_retry)

    def finish_assessment_now(self):
        """完成评估：将剩余未做的可选/跳过试次标记为 skipped，并关闭向导进入 PDF 报告生成。"""
        def _finish():
            quiet_ok = any(t["action_code"] == ACTION_QUIET_STAND and t["status"] == "completed" for t in self.trials)
            any_act = any(t["action_code"] != ACTION_QUIET_STAND and t["status"] == "completed" for t in self.trials)
            if not quiet_ok or not any_act:
                messagebox.showwarning("数据不足", "请至少完成【静立称重】和任意 1 个评估动作后再结束评估。", parent=self.dialog)
                return
            for t in self.trials:
                if t["status"] in ("pending", "in_progress"):
                    self.db.update_trial(t["id"], "skipped", notes="提前结束评估未执行")
            self.db.update_session_status(self.session_info["id"], "completed")
            self.completed_session = True
            self.dialog.destroy()

        self._leave_trial(_finish)

    def on_closing(self):
        def _leave():
            self.db.update_session_status(self.session_info["id"], "interrupted")
            self.dialog.destroy()

        self._leave_trial(_leave)

    def _on_destroy(self, event):
        if event.widget is self.dialog:
            self._cancel_callback()
            self._cancel_rest_timer()
            if self.main_ui and getattr(self.main_ui, "_active_detection_wizard", None) is self:
                self.main_ui._active_detection_wizard = None
            if self.recorder:
                if not self.recorder.stopping.is_set():
                    self.recorder.stop(False)
                self.db.update_trial(self._current_trial()["id"], "pending")
                self.db.update_session_status(self.session_info["id"], "interrupted")

    def check_initial_device_status(self):
        if not self._is_mat_configured():
            messagebox.showwarning("设备未配置", "请先在主界面配置 JQGY-YL-295 传感垫后再开始采集。", parent=self.dialog)
