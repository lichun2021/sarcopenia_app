#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
V2.0 五阶段多试次检测向导（保持现有医院风格）。

核心能力：
  - 统一执行 准备0(静立称重) + 4 动作(坐站起立/提踵/单腿站立左·右/原地踏步) 共 6 个有序试次
  - 支持未做满次数按比例折算、跳过动作/单侧(记 0 分)、单试次重测
  - 采集期自动执行“双足物理轴向方向异常监测”，偏差约 90° 时弹窗提示引导受试者调整朝向后重测
  - 单腿站立实时监测抬脚时长与触地（按分型上限 30s/10s 或对侧脚落地触地自动结束，手动提前停止标“未测满”）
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
    RESOLVED_STATUSES,
    SCORABLE_STATUSES,
    SIDE_LEFT,
    SIDE_RIGHT,
    STATUS_ATTEMPTED_INCOMPLETE,
    STATUS_COMPLETED,
    STATUS_INVALID,
    STATUS_NOT_APPLICABLE,
    STATUS_PENDING,
    STATUS_SKIPPED,
    SUPPORT_LABELS,
    SUPPORT_NONE,
    SUPPORT_ONE_HAND,
    SUPPORT_TWO_HANDS,
    get_population_label,
    get_support_choices,
    normalize_support_mode,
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
from security_utils import check_disk_free_mb, sanitize_filename
from stance_diagram import render_stance_diagram_image
from visualization import LiveHeatmapCanvas


class TrialRecorder:
    """采集线程仅入队；后台工作线程执行 JQGY-YL-295 三步重映射、旋转、写 CSV + .meta.json 并维护实时监控快照。"""

    MIN_DISK_FREE_MB = 100.0
    MAX_TRIAL_FRAMES = 9000
    MAX_TRIAL_DURATION_SEC = 180.0

    def __init__(
        self,
        path: Path,
        interface,
        device_info: Dict[str, Any],
        trial_meta: Dict[str, Any],
        baseline_load: float = 0.0,
        min_disk_free_mb: float = MIN_DISK_FREE_MB,
        max_frames: int = MAX_TRIAL_FRAMES,
        max_duration_sec: float = MAX_TRIAL_DURATION_SEC,
        tare_matrix: Optional[np.ndarray] = None,
        hint_split_col: Optional[int] = None,
        target_reps: int = 0,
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
        self.min_disk_free_mb = float(min_disk_free_mb)
        self.max_frames = max(1, int(max_frames))
        self.max_duration_sec = max(1.0, float(max_duration_sec))
        self.tare_matrix = (
            np.asarray(tare_matrix, dtype=np.int16).copy()
            if tare_matrix is not None else None
        )
        self.hint_split_col = int(hint_split_col) if hint_split_col is not None else None
        self.target_reps = int(target_reps or trial_meta.get("target_reps") or 0)
        self.limit_reached = False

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
        self.sls_best_hold_sec = 0.0
        self.sls_touchdowns = 0
        self.sls_auto_touchdown = False
        self.sls_wrong_side = False
        self.sls_detected_side: Optional[str] = None
        self._sls_off_streak = 0
        self._sls_touch_streak = 0

        # N3 / N8：坐站起立与提踵实时计次监测（达到第 5 次站直自动结束；提踵第 10 次提示停止）
        self.sts_live_reps = 0
        self.sts_auto_done = False
        self._sts_state: Optional[str] = None
        self._sts_last_stand_t = 0.0
        self._sts_done_since: Optional[float] = None
        self.hr_live_reps = 0
        self._hr_in_raise = False
        self._hr_raise_start_t = 0.0
        self._hr_flat_heel_share = 0.45

        self.worker = threading.Thread(target=self._write, name="trial-csv-writer", daemon=False)

    def start(self):
        ok, free_mb = check_disk_free_mb(self.path.parent, self.min_disk_free_mb)
        if not ok:
            raise RuntimeError(
                f"磁盘可用空间不足（仅剩 {free_mb:.1f} MB，至少需要 {self.min_disk_free_mb:.0f} MB），"
                "请先清理磁盘或点击【帮助 → 清理临时缓存文件】后再开始采集。"
            )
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
                "sls_best_hold_sec": self.sls_best_hold_sec,
                "sls_touchdowns": self.sls_touchdowns,
                "sls_auto_touchdown": self.sls_auto_touchdown,
                "sls_wrong_side": self.sls_wrong_side,
                "sls_detected_side": self.sls_detected_side,
                "sts_live_reps": self.sts_live_reps,
                "sts_auto_done": self.sts_auto_done,
                "hr_live_reps": self.hr_live_reps,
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

            # 单腿站立实时物理宽度离地起表 / 对侧触地监控 + N2 左右承重侧自动校验
            if action_code == ACTION_SINGLE_LEG:
                base = self.baseline_load if self.baseline_load > 50.0 else max(tot, 1.0)
                col_p = body_mat.sum(axis=0)
                peak_c = float(col_p.max()) if col_p.size else 0.0
                nz = np.nonzero(col_p > max(peak_c * 0.08, 8.0))[0]
                span_mm = float(nz[-1] - nz[0] + 1) * lr_pitch_mm if nz.size > 0 else 0.0
                single_max_mm = max(195.0, lr_pitch_mm * 4.2)
                is_one_foot = (0.0 < span_mm <= single_max_mm) and (tot > base * 0.25)

                if is_one_foot and nz.size > 0:
                    w_sub = col_p[nz]
                    c_cent = float(np.dot(nz, w_sub) / max(float(w_sub.sum()), 1e-6))
                    ref_mid = float(self.hint_split_col) if self.hint_split_col is not None else (body_mat.shape[1] * 0.5)
                    off_mm = (c_cent - ref_mid) * lr_pitch_mm
                    if abs(off_mm) >= 80.0:
                        det_side = SIDE_LEFT if off_mm < 0 else SIDE_RIGHT
                        self.sls_detected_side = det_side
                        self.sls_wrong_side = (det_side != side)
                    else:
                        self.sls_wrong_side = False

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
                    if self.sls_hold_sec > self.sls_best_hold_sec:
                        self.sls_best_hold_sec = self.sls_hold_sec
                    if (not is_one_foot) and (span_mm > single_max_mm + 25.0 or tot < base * 0.20):
                        self._sls_touch_streak += 1
                        if self._sls_touch_streak >= 4:  # 约 0.09s 确认对侧脚触地
                            if self.sls_hold_sec >= 0.8:
                                self.sls_auto_touchdown = True
                                self.sls_touchdowns += 1
                            self.sls_lifted_since = None
                            self.sls_hold_sec = 0.0
                            self._sls_off_streak = 0
                            self._sls_touch_streak = 0
                    else:
                        self._sls_touch_streak = 0

            # N3：坐站起立实时计次，首次站姿自动跳过，识别满第 5 次站直后延迟 0.5s 自动结束本遍
            elif action_code == ACTION_SIT_TO_STAND and self.baseline_load > 50.0:
                ratio = tot / self.baseline_load
                if self._sts_state is None:
                    self._sts_state = "WAIT_SIT" if ratio >= 0.50 else "SIT"
                elif self._sts_state == "WAIT_SIT":
                    if ratio <= 0.42:
                        self._sts_state = "SIT"
                elif self._sts_state == "SIT":
                    if ratio >= 0.68 and (elapsed - self._sts_last_stand_t) >= 0.55:
                        self._sts_state = "STANDING"
                        self._sts_last_stand_t = elapsed
                        self.sts_live_reps += 1
                        if self.target_reps > 0 and self.sts_live_reps >= self.target_reps and self._sts_done_since is None:
                            self._sts_done_since = elapsed
                elif self._sts_state == "STANDING":
                    if ratio <= 0.45:
                        self._sts_state = "SIT"
                if self._sts_done_since is not None and (elapsed - self._sts_done_since) >= 0.50:
                    self.sts_auto_done = True

            # N8：提踵实时计次（到达第 10 次在 UI 提示受试者停止）
            elif action_code == ACTION_HEEL_RAISE and tot > 80.0:
                h_rows = body_mat.shape[0]
                row_p = body_mat.sum(axis=1)
                nz_r = np.nonzero(row_p > max(float(row_p.max()) * 0.08, 6.0))[0]
                if nz_r.size >= 3:
                    mid_r = int((nz_r[0] + nz_r[-1]) // 2) + 1
                    fore_v = float(body_mat[:mid_r, :].sum())
                    heel_v = float(body_mat[mid_r:, :].sum())
                    heel_sh = heel_v / max(fore_v + heel_v, 1.0)
                    if not self._hr_in_raise and heel_sh > 0.20:
                        self._hr_flat_heel_share = 0.92 * self._hr_flat_heel_share + 0.08 * heel_sh
                    if not self._hr_in_raise:
                        if heel_sh <= self._hr_flat_heel_share * 0.55:
                            self._hr_in_raise = True
                            self._hr_raise_start_t = elapsed
                    else:
                        if heel_sh >= self._hr_flat_heel_share * 0.72:
                            if (elapsed - self._hr_raise_start_t) >= 0.35:
                                self.hr_live_reps += 1
                            self._hr_in_raise = False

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
                    if self.tare_matrix is not None and matrix.shape == self.tare_matrix.shape:
                        matrix = np.maximum(0, matrix.astype(np.int16) - self.tare_matrix).astype(np.uint8)
                        stats = {
                            "max_value": int(matrix.max()),
                            "sum_value": int(matrix.sum()),
                            "contact_area": int(np.count_nonzero(matrix > 2)),
                        }
                    else:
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
                    if self.rows >= self.max_frames or elapsed >= self.max_duration_sec:
                        self.limit_reached = True
                        self.stopping.set()
                        break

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
                    "tare_applied": bool(self.tare_matrix is not None),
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

        # 定位到第一个未处理（pending / in_progress）的适用试次
        self.current_idx = next(
            (i for i, tr in enumerate(self.trials) if tr["status"] not in RESOLVED_STATUSES),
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
        self._tare_matrix: Optional[np.ndarray] = None
        self._latest_live_matrix: Optional[np.ndarray] = None
        self._latest_live_load: float = 0.0
        self.completed_session = False

        if self.main_ui and hasattr(self.main_ui, "_active_detection_wizard"):
            self.main_ui._active_detection_wizard = self

        self.dialog = tk.Toplevel(self.parent)
        self.dialog.title(f"🔬 双下肢功能动作评估向导 (V2.0) - {patient_info['name']}")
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

    def _get_desktop_work_area(self) -> tuple[int, int, int, int]:
        """获取扣除 Windows 任务栏后的真实可用桌面区域 (left, top, width, height)，自动适配 100%/125%/150%/200% DPI 缩放。"""
        sw = max(800, int(self.dialog.winfo_screenwidth()))
        sh = max(600, int(self.dialog.winfo_screenheight()))
        try:
            import ctypes
            class _RECT(ctypes.Structure):
                _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long), ("right", ctypes.c_long), ("bottom", ctypes.c_long)]
            rect = _RECT()
            if ctypes.windll.user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(rect), 0):  # SPI_GETWORKAREA
                # 若 Tk 运行在系统 DPI 逻辑坐标而 Win32 返回物理像素，则按缩放比折算为逻辑像素
                wa_w = rect.right - rect.left
                wa_h = rect.bottom - rect.top
                phys_w = ctypes.windll.user32.GetSystemMetrics(0)
                phys_h = ctypes.windll.user32.GetSystemMetrics(1)
                if phys_w > 0 and phys_h > 0 and wa_w > 0 and wa_h > 0:
                    scale_x = sw / float(phys_w)
                    scale_y = sh / float(phys_h)
                    return (
                        int(round(rect.left * scale_x)),
                        int(round(rect.top * scale_y)),
                        int(round(wa_w * scale_x)),
                        int(round(wa_h * scale_y)),
                    )
        except Exception:
            pass
        return (0, 0, sw, max(540, sh - 48))

    def _compute_responsive_metrics(self) -> Dict[str, Any]:
        """按屏幕真实可用宽高计算三档自适应布局参数，保证 1280×720(150%缩放) / 1366×768 / 1536×864 / 1920×1080 / 4K 均零裁切。"""
        wa_l, wa_t, wa_w, wa_h = self._get_desktop_work_area()
        # 扣除标题栏与窗口外边距后的客户区可用预算
        avail_w = max(860, wa_w - 32)
        avail_h = max(560, wa_h - 46)

        if avail_h <= 685 or avail_w <= 1160:
            # 紧凑档（如 1920×1080@150% = 1280×720、1366×768@100%）
            return {
                "tier": "compact",
                "wa": (wa_l, wa_t, wa_w, wa_h),
                "mat_w": 352, "mat_h": 192,        # 精确 1650:900 = 11:6
                "stance_w": 232, "stance_h": 116,
                "outer_pad": "10 6 10 6",
                "card_pad": "6 5 6 5",
                "gap_y": 4,
                "title_pt": 12,
                "header_pt": 11,
                "status_pt": 10,
                "desc_lines": 4,
                "left_min_w": 420,
            }
        if avail_h <= 830 or avail_w <= 1460:
            # 标准档（如 1920×1080@125% = 1536×864、1440×900）
            return {
                "tier": "standard",
                "wa": (wa_l, wa_t, wa_w, wa_h),
                "mat_w": 418, "mat_h": 228,        # 精确 1650:900 = 11:6
                "stance_w": 270, "stance_h": 135,
                "outer_pad": "12 8 12 8",
                "card_pad": "8 6 8 6",
                "gap_y": 6,
                "title_pt": 13,
                "header_pt": 11,
                "status_pt": 11,
                "desc_lines": 5,
                "left_min_w": 450,
            }
        # 宽屏大屏档（如 1920×1080@100%、2K/4K）
        return {
            "tier": "large",
            "wa": (wa_l, wa_t, wa_w, wa_h),
            "mat_w": 484, "mat_h": 264,            # 精确 1650:900 = 11:6
            "stance_w": 300, "stance_h": 150,
            "outer_pad": "14 10 14 10",
            "card_pad": "10 8 10 8",
            "gap_y": 7,
            "title_pt": 14,
            "header_pt": 12,
            "status_pt": 11,
            "desc_lines": 6,
            "left_min_w": 480,
        }

    def center_window(self):
        self.dialog.update_idletasks()
        wa_l, wa_t, wa_w, wa_h = self._layout_metrics["wa"]
        req_w = self.dialog.winfo_reqwidth()
        req_h = self.dialog.winfo_reqheight()
        max_w = max(860, wa_w - 24)
        max_h = max(560, wa_h - 44)
        w = min(max(req_w + 18, 960), max_w)
        h = min(max(req_h + 14, 580), max_h)
        self.dialog.minsize(min(900, w), min(560, h))
        x = wa_l + max(0, (wa_w - w) // 2)
        y = wa_t + max(0, (wa_h - h - 24) // 2)
        self.dialog.geometry(f"{w}x{h}+{x}+{y}")

    def create_ui(self):
        m = self._compute_responsive_metrics()
        self._layout_metrics = m
        self._stance_size = (m["stance_w"], m["stance_h"])
        self._option_controls: List[Any] = []

        main_frame = ttk.Frame(self.dialog, padding=m["outer_pad"], style="Hospital.TFrame")
        main_frame.pack(fill="both", expand=True)

        # 底部单行精简按钮区优先固定在窗口底端，确保任何分辨率下所有主按钮绝不被裁切
        bottom_area = ttk.Frame(main_frame, style="Hospital.TFrame")
        bottom_area.pack(side="bottom", fill="x", pady=(m["gap_y"], 0))

        self.prev_btn = ttk.Button(bottom_area, text="◀️ 上一项", command=self.prev_trial)
        self.prev_btn.pack(side="left", padx=(0, 6))

        self.next_btn = ttk.Button(bottom_area, text="下一项 ▶️", command=self.next_trial)
        self.next_btn.pack(side="left", padx=(0, 6))

        self.skip_btn = ttk.Button(bottom_area, text="⏭️ 跳过 / 不适用", command=self.skip_current_trial)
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
        header.pack(fill="x", pady=(0, m["gap_y"]))

        visit_no = self.session_info.get("visit_number", 1)
        pop_lbl = get_population_label(self.session_info.get("population_type") or self.patient_info.get("population_type"))
        ttk.Label(
            header,
            text=f"👤 {self.patient_info['name']}（{self.patient_info['gender']}，{self.patient_info['age']}岁 · {pop_lbl}） | 第 {visit_no} 次评估",
            font=("Microsoft YaHei UI", m["header_pt"], "bold"),
            background="#ffffff",
            foreground="#2c3e50",
        ).pack(side="left")

        self.progress_label = ttk.Label(
            header, text="", font=("Microsoft YaHei UI", max(10, m["header_pt"] - 1), "bold"),
            background="#ffffff", foreground="#1976d2",
        )
        self.progress_label.pack(side="right")

        # 5 阶段总览指示条（按静立称重 + 4大动作聚合展示多遍进度，适配小屏零溢出）
        stage_bar = ttk.Frame(main_frame, style="Hospital.TFrame")
        stage_bar.pack(fill="x", pady=(0, m["gap_y"]))
        self.stage_badges: Dict[str, tk.Label] = {}
        for idx, code in enumerate(ACTION_ORDER):
            ad = ACTION_DEFINITIONS[code]
            lbl = tk.Label(
                stage_bar,
                text=f"{idx}. {ad.short_name}",
                font=("Microsoft YaHei UI", 9, "bold"),
                bg="#f1f5f9",
                fg="#475569",
                padx=5,
                pady=3,
                relief="solid",
                bd=1,
            )
            lbl.pack(side="left", expand=True, fill="x", padx=2)
            self.stage_badges[code] = lbl

        self.step_progress = ttk.Progressbar(main_frame, mode="determinate", maximum=max(1, self.total_trials))
        self.step_progress.pack(fill="x", pady=(0, m["gap_y"] + 1))

        # 主体双栏驾驶舱：左栏弹性伸缩（Grid 分层锁死状态栏绝不裁切）；右栏按屏幕档位固定完整展示热力图与站姿图
        body_grid = ttk.Frame(main_frame, style="Hospital.TFrame")
        body_grid.pack(fill="both", expand=True)
        body_grid.columnconfigure(0, weight=1, minsize=m["left_min_w"])
        body_grid.columnconfigure(1, weight=0)
        body_grid.rowconfigure(0, weight=1)

        # ==================== 左栏：使用严格 Grid 权重隔离，杜绝采集状态与质检栏被挤压裁切 ====================
        left_col = ttk.Frame(body_grid, style="Hospital.TFrame")
        left_col.grid(row=0, column=0, sticky="nsew", padx=(0, 10))
        left_col.columnconfigure(0, weight=1)
        left_col.rowconfigure(0, weight=1)
        left_col.rowconfigure(1, weight=0)

        content = ttk.LabelFrame(left_col, text="当前评估试次", padding=m["card_pad"], style="Hospital.TLabelframe")
        content.grid(row=0, column=0, sticky="nsew", pady=(0, m["gap_y"]))
        content.columnconfigure(0, weight=1)
        content.rowconfigure(0, weight=0)  # 标题行
        content.rowconfigure(1, weight=0)  # 设备与时长行
        content.rowconfigure(2, weight=0)  # 支撑方式行
        content.rowconfigure(3, weight=1)  # 操作说明区（唯一可弹性压缩且带滚动条的区域）
        content.rowconfigure(4, weight=0)  # 采集状态与实时反馈（永不裁切！）

        title_row = ttk.Frame(content, style="Hospital.TFrame")
        title_row.grid(row=0, column=0, sticky="ew", pady=(0, 4))
        self.step_title = ttk.Label(title_row, text="", font=("Microsoft YaHei UI", m["title_pt"], "bold"),
                                    background="#ffffff", foreground="#1976d2")
        self.step_title.pack(side="left")
        self.trial_status_badge = tk.Label(title_row, text="待检测", font=("Microsoft YaHei UI", 9, "bold"),
                                           bg="#e3f2fd", fg="#1976d2", padx=8, pady=2)
        self.trial_status_badge.pack(side="right")

        meta_row = ttk.Frame(content, style="Hospital.TFrame")
        meta_row.grid(row=1, column=0, sticky="ew", pady=(0, 3))
        self.device_label = ttk.Label(meta_row, text="", font=("Microsoft YaHei UI", 9), background="#ffffff")
        self.device_label.pack(side="left", padx=(0, 12))
        self.duration_label = ttk.Label(meta_row, text="", font=("Microsoft YaHei UI", 9, "bold"),
                                        background="#ffffff", foreground="#28a745")
        self.duration_label.pack(side="left")

        self.option_container = ttk.Frame(content, style="Hospital.TFrame")
        self.option_container.grid(row=2, column=0, sticky="ew", pady=(0, 4))
        self.support_var = tk.StringVar(value=SUPPORT_NONE)
        self.assisted_var = tk.BooleanVar(value=bool(self.session_info.get("baseline_assisted", False)))

        # 操作说明与安全要点（唯一弹性区域 + 内置细滚动条，任何窗口高度下文字都能完整阅读）
        desc_frame = ttk.LabelFrame(content, text="操作说明与安全要点", padding="6 5 6 5", style="Hospital.TLabelframe")
        desc_frame.grid(row=3, column=0, sticky="nsew", pady=(0, m["gap_y"]))
        desc_frame.columnconfigure(0, weight=1)
        desc_frame.rowconfigure(0, weight=1)
        desc_frame.rowconfigure(1, weight=0)

        text_wrap = ttk.Frame(desc_frame, style="Hospital.TFrame")
        text_wrap.grid(row=0, column=0, sticky="nsew")
        text_wrap.columnconfigure(0, weight=1)
        text_wrap.rowconfigure(0, weight=1)

        self.description_text = tk.Text(
            text_wrap, width=38, height=m["desc_lines"], font=("Microsoft YaHei UI", 9),
            wrap=tk.CHAR, relief="flat", bg="#f8f9fa", fg="#2c3e50", state="disabled",
        )
        desc_sb = ttk.Scrollbar(text_wrap, orient="vertical", command=self.description_text.yview)
        self.description_text.configure(yscrollcommand=desc_sb.set)
        self.description_text.grid(row=0, column=0, sticky="nsew")
        desc_sb.grid(row=0, column=1, sticky="ns")

        self.safety_label = tk.Label(
            desc_frame, text="", font=("Microsoft YaHei UI", 9, "bold"),
            bg="#fff8e1", fg="#b45309", anchor="w", justify="left", wraplength=420, padx=8, pady=4,
        )
        self.safety_label.grid(row=1, column=0, sticky="ew", pady=(5, 0))

        # 计时与实时监测区域（weight=0 固定完整展示，彻底修复底部时间/负荷行与进度条被裁切的问题）
        status_frame = ttk.LabelFrame(content, text="采集状态与实时反馈", padding="8 6 8 6", style="Hospital.TLabelframe")
        status_frame.grid(row=4, column=0, sticky="ew")
        status_frame.columnconfigure(0, weight=1)

        self.status_label = tk.Label(
            status_frame, text="⏸️ 等待开始", font=("Microsoft YaHei UI", m["status_pt"], "bold"),
            bg="#ffffff", fg="#1976d2", justify="center", wraplength=420,
        )
        self.status_label.pack(fill="x", pady=(0, 5))

        time_row = ttk.Frame(status_frame, style="Hospital.TFrame")
        time_row.pack(fill="x", pady=(0, 4))
        ttk.Label(time_row, text="已用:", font=("Microsoft YaHei UI", 9), background="#ffffff").pack(side="left")
        self.elapsed_label = tk.Label(time_row, text="00:00", font=("Consolas", 11, "bold"), bg="#ffffff", fg="#e65100")
        self.elapsed_label.pack(side="left", padx=(4, 12))

        ttk.Label(time_row, text="上限/剩余:", font=("Microsoft YaHei UI", 9), background="#ffffff").pack(side="left")
        self.remaining_label = tk.Label(time_row, text="00:10", font=("Consolas", 11, "bold"), bg="#ffffff", fg="#28a745")
        self.remaining_label.pack(side="left", padx=(4, 8))

        self.live_load_label = tk.Label(time_row, text="实时负荷：--  |  左/右：--", font=("Microsoft YaHei UI", 9),
                                        bg="#ffffff", fg="#37474f")
        self.live_load_label.pack(side="right")

        self.time_progress = ttk.Progressbar(status_frame, mode="determinate")
        self.time_progress.pack(fill="x", pady=(2, 2))

        # 休息倒计时条（默认隐藏）
        self.rest_frame = tk.Frame(status_frame, bg="#e8f5e9", bd=1, relief="solid", padx=8, pady=4)
        self.rest_label = tk.Label(self.rest_frame, text="", font=("Microsoft YaHei UI", 9, "bold"),
                                   bg="#e8f5e9", fg="#1b5e20")
        self.rest_label.pack(side="left")
        ttk.Button(self.rest_frame, text="⏭️ 跳过休息", command=self.skip_rest_timer).pack(side="right")

        # 试次即时质检结果区（weight=0 固定在左栏底端，永不裁切）
        data_frame = ttk.LabelFrame(left_col, text="本试次质检结果", padding="8 6 8 6", style="Hospital.TLabelframe")
        data_frame.grid(row=1, column=0, sticky="ew")
        self.data_info_label = tk.Label(
            data_frame, text="📊 等待开始采集（完成后自动执行本地信号质检）",
            font=("Microsoft YaHei UI", 9), bg="#ffffff", fg="#37474f",
            anchor="w", justify="left", wraplength=430,
        )
        self.data_info_label.pack(fill="x")

        # 绑定动态自动换行：窗口缩放或不同分辨率下，所有提示文字自动按容器实时宽度折行绝不截断
        def _bind_wrap(container, label, pad_px: int = 24):
            def _on_cfg(ev):
                try:
                    if not label.winfo_exists():
                        return
                    w = max(200, int(ev.width) - pad_px)
                    if label.cget("wraplength") != w:
                        label.config(wraplength=w)
                except tk.TclError:
                    pass
            container.bind("<Configure>", _on_cfg, add="+")

        _bind_wrap(desc_frame, self.safety_label, 28)
        _bind_wrap(status_frame, self.status_label, 22)
        _bind_wrap(data_frame, self.data_info_label, 22)

        # ==================== 右栏：实时足底压力热力图 + 同步站姿图示 ====================
        right_col = ttk.Frame(body_grid, style="Hospital.TFrame")
        right_col.grid(row=0, column=1, sticky="nsew")
        right_col.columnconfigure(0, weight=1)
        right_col.rowconfigure(0, weight=0)
        right_col.rowconfigure(1, weight=1)

        # 右上：实时压力热力图（无中心蓝点、无翻转 180° 按钮，纯净 1650×900 横向热力图）
        hm_frame = ttk.LabelFrame(
            right_col, text="实时足底压力热力图（1650×900 mm）", padding=m["card_pad"], style="Hospital.TLabelframe"
        )
        hm_frame.grid(row=0, column=0, sticky="ew", pady=(0, m["gap_y"]))

        hm_top = ttk.Frame(hm_frame, style="Hospital.TFrame")
        hm_top.pack(fill="x", pady=(0, 3))
        self.hm_stats_label = tk.Label(
            hm_top, text="峰值: 0  |  总负荷: 0  |  左/右: 0% / 0%  |  触点: 0",
            font=("Microsoft YaHei UI", 9, "bold"), bg="#ffffff", fg="#1976d2", anchor="w",
        )
        self.hm_stats_label.pack(side="left")

        init_connected = self._ready_interface() is not None
        self.hm_conn_badge = tk.Label(
            hm_top,
            text="● 实时在线" if init_connected else "○ 未连接",
            font=("Microsoft YaHei UI", 9, "bold"),
            bg="#ffffff",
            fg="#28a745" if init_connected else "#90a4ae",
        )
        self.hm_conn_badge.pack(side="right")

        self.tare_btn = ttk.Button(
            hm_top, text="⚖ 空垫调零", command=self._tare_empty_mat, width=10
        )
        self.tare_btn.pack(side="right", padx=(0, 8))

        self.live_heatmap = LiveHeatmapCanvas(
            hm_frame,
            profile=self._get_mat_profile(),
            rotation_deg=0,
            enable_smoothing=True,
            connected=init_connected,
            mat_width_px=m["mat_w"],
            mat_height_px=m["mat_h"],
        )
        self.live_heatmap.canvas.pack()

        # 右下：1650×900 传感垫俯视站姿图示 + 站向切换（测试期间自动锁定不可修改）
        stance_frame = ttk.LabelFrame(
            right_col, text="推荐站姿图示与朝向切换（与上方热力图同向）", padding=m["card_pad"], style="Hospital.TLabelframe"
        )
        stance_frame.grid(row=1, column=0, sticky="nsew")

        stance_row = ttk.Frame(stance_frame, style="Hospital.TFrame")
        stance_row.pack(fill="both", expand=True)

        self.stance_canvas = tk.Canvas(
            stance_row, width=m["stance_w"], height=m["stance_h"], bg="#ffffff",
            highlightthickness=1, highlightbackground="#cfd8dc",
        )
        self.stance_canvas.pack(side="left", anchor="n")
        self._stance_photo = None

        self.facing_var = tk.StringVar(value=FACING_AWAY_CHAIR)
        facing_col = ttk.Frame(stance_row, style="Hospital.TFrame")
        facing_col.pack(side="left", fill="both", expand=True, padx=(10, 0))

        ttk.Label(facing_col, text="受试者站立朝向：", font=("Microsoft YaHei UI", 9, "bold"),
                  background="#ffffff", foreground="#37474f").pack(anchor="w", pady=(2, 4))
        self.facing_short_rb = ttk.Radiobutton(
            facing_col, text="面向短边（背对靠椅）", variable=self.facing_var,
            value=FACING_AWAY_CHAIR, command=self._on_facing_changed,
        )
        self.facing_short_rb.pack(anchor="w", pady=(0, 4))
        self.facing_wall_rb = ttk.Radiobutton(
            facing_col, text="面向长边（墙 / 屏幕）", variable=self.facing_var,
            value=FACING_WALL, command=self._on_facing_changed,
        )
        self.facing_wall_rb.pack(anchor="w", pady=(0, 5))

        self.facing_lock_label = tk.Label(
            facing_col,
            text="提示：测试开始前可切换朝向，\n采集期间自动锁定不可调整。",
            font=("Microsoft YaHei UI", 8), background="#ffffff", foreground="#607d8b",
            anchor="w", justify="left", wraplength=190,
        )
        self.facing_lock_label.pack(anchor="w", fill="x")
        _bind_wrap(facing_col, self.facing_lock_label, 8)

    def _current_trial(self) -> Dict[str, Any]:
        return self.trials[self.current_idx]

    def _rebuild_option_widgets(self, trial: Dict[str, Any]):
        for w in self.option_container.winfo_children():
            w.destroy()
        self._option_controls = []
        if trial["action_code"] == ACTION_QUIET_STAND:
            cb = ttk.Checkbutton(
                self.option_container,
                text="不能独立站立（双手轻扶标注，后续不计算手扶分担比例）",
                variable=self.assisted_var,
            )
            cb.pack(side="left")
            self._option_controls.append(cb)
        else:
            choices = get_support_choices(trial["action_code"])
            norm_sup = normalize_support_mode(trial["action_code"], trial.get("support_mode"))
            self.support_var.set(norm_sup)
            ttk.Label(self.option_container, text="支撑方式:", font=("Microsoft YaHei UI", 9, "bold"),
                      background="#ffffff", foreground="#37474f").pack(side="left", padx=(0, 6))
            for code in choices:
                rb = ttk.Radiobutton(
                    self.option_container,
                    text=SUPPORT_LABELS[code],
                    variable=self.support_var,
                    value=code,
                    command=self._on_support_mode_changed,
                )
                rb.pack(side="left", padx=(0, 8))
                self._option_controls.append(rb)

    def _set_trial_options_locked(self, locked: bool):
        """测试等待/采集中锁定站立朝向与支撑选项，严禁在采集期间中途变更站向。"""
        state = "disabled" if locked else "normal"
        for w in (getattr(self, "facing_short_rb", None), getattr(self, "facing_wall_rb", None)):
            if w is not None:
                try:
                    w.config(state=state)
                except Exception:
                    pass
        for w in getattr(self, "_option_controls", []):
            try:
                w.config(state=state)
            except Exception:
                pass
        if hasattr(self, "facing_lock_label"):
            if locked:
                self.facing_lock_label.config(text="🔒 采集中已锁定站立朝向（不可调整）", fg="#d48806")
            else:
                self.facing_lock_label.config(text="提示：测试开始前可切换朝向，\n采集期间自动锁定不可调整。", fg="#607d8b")

    def _on_support_mode_changed(self):
        if self.is_running or self._waiting_device or self._finishing:
            return
        trial = self._current_trial()
        if trial["action_code"] == ACTION_STEPPING:
            if self.support_var.get() == SUPPORT_TWO_HANDS:
                self.facing_var.set(FACING_WALL)
            else:
                self.facing_var.set(trial.get("facing") or FACING_AWAY_CHAIR)
            self._draw_stance_diagram()

    def _on_facing_changed(self):
        if self.is_running or self._waiting_device or self._finishing:
            return
        self._draw_stance_diagram()

    def _draw_stance_diagram(self):
        """在向导右侧渲染抗锯齿解剖足印俯视站姿示意图（按当前屏幕自适应尺寸渲染）。"""
        c = getattr(self, "stance_canvas", None)
        if c is None:
            return
        trial = self._current_trial()
        action = trial["action_code"]
        side = trial.get("side", "BOTH")
        facing = self.facing_var.get() or trial.get("facing") or FACING_AWAY_CHAIR
        sw_px, sh_px = getattr(self, "_stance_size", (270, 135))

        pil_img = render_stance_diagram_image(action, side=side, facing=facing, width=sw_px, height=sh_px)
        self._stance_photo = ImageTk.PhotoImage(pil_img, master=self.dialog)
        c.delete("all")
        c.create_image(0, 0, anchor="nw", image=self._stance_photo)

    def _trial_duration_sec(self, trial: Dict[str, Any]) -> int:
        ad = ACTION_DEFINITIONS[trial["action_code"]]
        val = int(trial.get("target_duration_sec") or 0)
        return val if val > 0 else ad.target_duration_sec

    def _refresh_stage_badges(self):
        cur_code = self._current_trial()["action_code"]
        for idx, code in enumerate(ACTION_ORDER):
            lbl = self.stage_badges.get(code)
            if lbl is None:
                continue
            ad = ACTION_DEFINITIONS[code]
            group = [t for t in self.trials if t["action_code"] == code]
            if not group:
                continue
            done_cnt = sum(1 for t in group if t["status"] in SCORABLE_STATUSES)
            na_all = all(t["status"] == STATUS_NOT_APPLICABLE for t in group)
            inv_any = any(t["status"] == STATUS_INVALID for t in group) and done_cnt == 0
            if na_all:
                txt = f"{idx}. {ad.short_name}(不适用)"
                bg, fg = "#eceff1", "#607d8b"
            else:
                txt = f"{idx}. {ad.short_name}({done_cnt}/{len(group)})" if len(group) > 1 else f"{idx}. {ad.short_name}"
                if code == cur_code:
                    bg, fg = "#1976d2", "#ffffff"
                elif done_cnt == len(group):
                    bg, fg = "#d4edda", "#155724"
                elif done_cnt > 0:
                    bg, fg = "#fff3cd", "#856404"
                elif inv_any:
                    bg, fg = "#f8d7da", "#842029"
                elif all(t["status"] == STATUS_SKIPPED for t in group):
                    bg, fg = "#e2e8f0", "#64748b"
                else:
                    bg, fg = "#f1f5f9", "#475569"
            lbl.config(text=txt, bg=bg, fg=fg)

    def update_trial_view(self):
        self._cancel_rest_timer()
        trial = self._current_trial()
        ad = ACTION_DEFINITIONS[trial["action_code"]]
        target_dur = self._trial_duration_sec(trial)
        done_count = sum(1 for t in self.trials if t["status"] in RESOLVED_STATUSES)

        self.progress_label.config(text=f"试次 {self.current_idx + 1} / {self.total_trials}（已处理 {done_count}）")
        self.step_progress["value"] = done_count
        self._refresh_stage_badges()

        self.step_title.config(text=f"第 {self.current_idx + 1} 步：{trial['label']}")

        status_styles = {
            STATUS_PENDING: ("待采集", "#e3f2fd", "#1976d2"),
            "in_progress": ("采集中", "#fff3cd", "#856404"),
            STATUS_COMPLETED: ("已完成", "#d4edda", "#155724"),
            STATUS_ATTEMPTED_INCOMPLETE: ("尝试未完成", "#fff3cd", "#856404"),
            STATUS_SKIPPED: ("已跳过(未评估)", "#e2e8f0", "#64748b"),
            STATUS_NOT_APPLICABLE: ("不适用", "#eceff1", "#546e7a"),
            STATUS_INVALID: ("采集无效", "#f8d7da", "#842029"),
            "aborted": ("已中止", "#f8d7da", "#721c24"),
        }
        st_txt, st_bg, st_fg = status_styles.get(trial["status"], ("待采集", "#e3f2fd", "#1976d2"))
        self.trial_status_badge.config(text=st_txt, bg=st_bg, fg=st_fg)

        configured = self._is_mat_configured()
        self.device_label.config(
            text=f"{'✅' if configured else '❌'} 足底压力传感垫（1650×900）",
            foreground="#28a745" if configured else "#dc3545",
        )
        if trial["status"] == STATUS_NOT_APPLICABLE:
            dur_hint = "不适用（不做，不计分）"
        else:
            dur_hint = f"{target_dur}秒" + (" 自动结束" if ad.auto_finish_on_time else " 上限 / 满次可结束")
        self.duration_label.config(text=f"⏱️ {dur_hint}")

        self._rebuild_option_widgets(trial)
        self.facing_var.set(trial.get("facing") or ad.default_facing)
        self._draw_stance_diagram()

        self.description_text.config(state="normal")
        self.description_text.delete("1.0", tk.END)
        if trial["action_code"] == ACTION_SINGLE_LEG:
            if trial["status"] == STATUS_NOT_APPLICABLE:
                sls_guide = "【当前分型/医嘱设置本项为“不适用”】\n无需执行单腿站立，本项不计分（如需启用可点击下方【🔄 重测此项】解除不适用状态）。"
            elif trial.get("side") == SIDE_LEFT:
                sls_guide = (
                    f"【当前引导：左脚踩稳垫面，请抬起右脚（上限 {target_dur} 秒）】\n"
                    "1. 侧对墙或桌子站在传感垫中央，左脚踩稳，将右脚完全抬离垫面约一拳高（不靠支撑腿）。\n"
                    f"2. 达到 {target_dur} 秒上限或对侧脚落地触地时将自动结束本试次（请勿无故手动提前结束，否则标为未测满）。\n"
                    "3. 系统自动记录最长连续保持时间与对侧脚触地次数。"
                )
            else:
                sls_guide = (
                    f"【当前引导：右脚踩稳垫面，请抬起左脚（上限 {target_dur} 秒）】\n"
                    "1. 侧对墙或桌子站在传感垫中央，右脚踩稳，将左脚完全抬离垫面约一拳高（不靠支撑腿）。\n"
                    f"2. 达到 {target_dur} 秒上限或对侧脚落地触地时将自动结束本试次（请勿无故手动提前结束，否则标为未测满）。"
                )
            self.description_text.insert("1.0", f"{sls_guide}\n{ad.facing_tip}")
        else:
            self.description_text.insert("1.0", f"{ad.instructions}\n{ad.facing_tip}")
        self.description_text.config(state="disabled")
        self.safety_label.config(text=f"⚠️ {ad.safety_tip}")

        self.elapsed_label.config(text="00:00")
        self.remaining_label.config(text=f"{target_dur // 60:02d}:{target_dur % 60:02d}")
        self.time_progress["maximum"] = max(1, target_dur)
        self.time_progress["value"] = 0
        self.live_load_label.config(text="实时负荷：--  |  左/右：--")

        st = trial["status"]
        is_done = st in SCORABLE_STATUSES
        is_resolved = st in RESOLVED_STATUSES
        quiet_done = any(t["action_code"] == ACTION_QUIET_STAND and t["status"] in SCORABLE_STATUSES for t in self.trials)
        any_action_done = any(t["action_code"] != ACTION_QUIET_STAND and t["status"] in SCORABLE_STATUSES for t in self.trials)

        if st == STATUS_COMPLETED:
            self.status_label.config(text="✅ 本试次已完成", fg="#28a745")
            summary = (trial.get("trial_metrics") or {}).get("summary_text") or trial.get("notes") or "已保存采集数据"
            self.data_info_label.config(text=f"✅ {summary}")
        elif st == STATUS_ATTEMPTED_INCOMPLETE:
            self.status_label.config(text="🟡 尝试未完成（按实测计分）", fg="#d48806")
            summary = (trial.get("trial_metrics") or {}).get("summary_text") or trial.get("notes") or "已按实际结果记录"
            self.data_info_label.config(text=f"🟡 {summary}")
        elif st == STATUS_NOT_APPLICABLE:
            self.status_label.config(text="➖ 本项不适用（不计分）", fg="#546e7a")
            self.data_info_label.config(text="➖ 分型或医嘱规定不做，报告显示“不适用”且不计分")
        elif st == STATUS_INVALID:
            self.status_label.config(text="❌ 采集无效（不计分，建议重测）", fg="#b71c1c")
            summary = (trial.get("trial_metrics") or {}).get("qc_reason") or trial.get("notes") or "信号/识别无效"
            self.data_info_label.config(text=f"❌ {summary}")
        elif st == STATUS_SKIPPED:
            self.status_label.config(text="⏭️ 已跳过（未评估，不计分）", fg="#64748b")
            self.data_info_label.config(text=f"⏭️ {trial.get('notes') or '已跳过'}（必做项跳过将导致报告显示“评估不完整”）")
        else:
            self.status_label.config(text="⏸️ 等待开始", fg="#1976d2")
            self.data_info_label.config(text="📊 等待开始采集（完成后自动执行本地信号质检）")

        self.prev_btn.config(state="normal" if self.current_idx > 0 else "disabled")
        self.next_btn.config(state="normal" if self.current_idx < self.total_trials - 1 else "disabled")
        self.skip_btn.config(state="disabled" if (ad.is_mandatory or is_done) else "normal")
        self.retry_btn.config(state="normal" if is_resolved else "disabled")
        self.start_btn.config(
            text="✅ 已完成" if is_done else ("➖ 不适用" if st == STATUS_NOT_APPLICABLE else "🚀 开始采集"),
            state="normal" if (configured and not is_done and st != STATUS_NOT_APPLICABLE) else "disabled",
        )
        self.finish_btn.config(state="disabled")
        self._set_trial_options_locked(is_done or st == STATUS_NOT_APPLICABLE or self.is_running or self._waiting_device or self._finishing)
        self.complete_session_btn.config(state="normal" if (quiet_done and any_action_done) else "disabled")

    def _get_mat_profile(self) -> MatHardwareProfile:
        if self.main_ui and getattr(self.main_ui, "profile", None):
            return self.main_ui.profile
        return get_mat_profile(self.session_info.get("mat_spec_id"))

    def update_live_heatmap(self, matrix_2d: Optional[np.ndarray], stats: Optional[Dict[str, Any]] = None):
        """接收主界面实时传感帧并刷新向导内嵌热力图（纯 NumPy+Pillow，约 1.5ms/帧，不阻塞采集）。"""
        if (
            not self.dialog
            or not self.dialog.winfo_exists()
            or not hasattr(self, "live_heatmap")
            or not self.hm_conn_badge.winfo_exists()
            or not self.hm_stats_label.winfo_exists()
        ):
            return
        try:
            connected = self._ready_interface() is not None
            self.live_heatmap.set_connection_state(connected)
            if connected:
                self.hm_conn_badge.config(text="● 实时在线", fg="#28a745")
            else:
                self.hm_conn_badge.config(text="○ 未连接", fg="#90a4ae")
                self.hm_stats_label.config(text="峰值: 0  |  总负荷: 0  |  左/右: 0% / 0%  |  触点: 0")
                return
            if matrix_2d is not None:
                self._latest_live_matrix = matrix_2d.copy()
                disp_mat = matrix_2d
                if self._tare_matrix is not None and matrix_2d.shape == self._tare_matrix.shape:
                    disp_mat = np.maximum(0, matrix_2d.astype(np.int16) - self._tare_matrix).astype(np.uint8)
                    self._latest_live_load = float(disp_mat.sum())
                    disp_stats = dict(stats or {})
                    disp_stats["max_value"] = int(disp_mat.max())
                    disp_stats["sum_value"] = int(disp_mat.sum())
                    disp_stats["nonzero_count"] = int(np.count_nonzero(disp_mat > 2))
                    stats = disp_stats
                else:
                    self._latest_live_load = float(matrix_2d.sum())
                self.live_heatmap.update_data(disp_mat, stats)
            if stats:
                self.hm_stats_label.config(
                    text=(
                        f"峰值: {stats.get('max_value', 0)}  |  总负荷: {stats.get('sum_value', 0)}  |  "
                        f"左/右: {stats.get('left_ratio', 0.0):.0f}% / {stats.get('right_ratio', 0.0):.0f}%  |  "
                        f"触点: {stats.get('nonzero_count', 0)}"
                    )
                )
        except tk.TclError:
            return

    def _tare_empty_mat(self):
        """N6：空垫一键调零，采集当前空垫漂移矩阵并在后续所有试次中实时扣除。"""
        if self.is_running:
            messagebox.showwarning("正在采集中", "请先结束当前试次后再执行空垫调零。", parent=self.dialog)
            return
        if self._latest_live_matrix is None:
            if self._tare_matrix is not None:
                self._tare_matrix = None
                self.tare_btn.config(text="⚖ 空垫调零")
                self.data_info_label.config(text="ℹ️ 已清除空垫调零偏置。")
            else:
                messagebox.showinfo("提示", "尚未收到实时压力帧，请先确认传感垫在线且无人站在垫上。", parent=self.dialog)
            return
        raw_sum = float(self._latest_live_matrix.sum())
        if raw_sum > 800.0:
            if not messagebox.askyesno(
                "检测到垫面有较大压力",
                f"当前垫面读数总和为 {raw_sum:.0f}（疑似有人或椅脚压在垫上）。\n\n"
                "空垫调零须在无人站在传感垫上时执行。确定仍要将当前读数设为零点吗？",
                parent=self.dialog,
            ):
                return
        self._tare_matrix = self._latest_live_matrix.astype(np.int16).copy()
        self.tare_btn.config(text="✅ 已调零")
        self.data_info_label.config(text=f"✅ 空垫调零完成（已扣除零点漂移总和 {raw_sum:.0f}），后续采集将自动生效。")

    def _is_mat_configured(self) -> bool:
        return bool(self.main_ui and self.main_ui.device_manager.get_current_device_info())

    def _get_mat_rotation(self) -> int:
        return 0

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
        if not self.dialog or not self.dialog.winfo_exists():
            return

        def _run():
            self._callback = None
            if not self.dialog or not self.dialog.winfo_exists():
                return
            fn()

        self._callback = self.dialog.after(delay_ms, _run)

    def _cancel_rest_timer(self):
        if self._rest_callback is not None:
            try:
                if self.dialog and self.dialog.winfo_exists():
                    self.dialog.after_cancel(self._rest_callback)
            except Exception:
                pass
            self._rest_callback = None
        self._rest_remaining = 0
        try:
            if hasattr(self, "rest_frame") and self.rest_frame.winfo_exists():
                self.rest_frame.pack_forget()
        except tk.TclError:
            pass

    def _start_rest_timer(self, seconds: int):
        if seconds <= 0 or not self.dialog or not self.dialog.winfo_exists():
            return
        self._cancel_rest_timer()
        self._rest_remaining = int(seconds)
        self.rest_frame.pack(fill="x", pady=(6, 0))
        self._tick_rest()

    def _tick_rest(self):
        if not self.dialog or not self.dialog.winfo_exists():
            self._rest_callback = None
            return
        if self._rest_remaining <= 0:
            self._cancel_rest_timer()
            try:
                if self.status_label.winfo_exists():
                    self.status_label.config(text="✅ 休息结束，可开始下一遍采集", fg="#28a745")
            except tk.TclError:
                pass
            return
        m, s = divmod(self._rest_remaining, 60)
        try:
            if self.rest_label.winfo_exists():
                self.rest_label.config(text=f"⏳ 遍/组间休息倒计时：{m:02d}:{s:02d}（让受试者充分恢复，也可点击右侧跳过）")
        except tk.TclError:
            return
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
        if trial["status"] in SCORABLE_STATUSES or trial["status"] == STATUS_NOT_APPLICABLE:
            return
        # 强制先完成静立称重
        if trial["action_code"] != ACTION_QUIET_STAND:
            quiet_ok = any(t["action_code"] == ACTION_QUIET_STAND and t["status"] in SCORABLE_STATUSES for t in self.trials)
            if not quiet_ok:
                messagebox.showwarning("请先完成静立称重", "基准标定（静立称重）为必做项，请先完成第 1 步静立称重。", parent=self.dialog)
                self.current_idx = 0
                self.update_trial_view()
                return

        if not self._is_mat_configured():
            messagebox.showwarning("设备未配置", "请先在主界面配置足底压力传感垫。", parent=self.dialog)
            return

        # N3：坐站起立开始前严格检测坐姿（足底负荷须低于阈值才允许开始计时），杜绝把初始站姿误计为第 1 次起立
        base_load = float(self.session_info.get("baseline_total_load") or 0.0)
        if trial["action_code"] == ACTION_SIT_TO_STAND and base_load > 50.0 and self._latest_live_load >= base_load * 0.55:
            messagebox.showwarning(
                "请先坐稳再开始（坐姿检测）",
                f"当前垫面负荷约占静立基准 {self._latest_live_load / base_load * 100.0:.0f}%（未标定），检测到受试者尚处于站姿。\n\n"
                "坐站起立必须从坐姿开始计时（系统将在第 5 次站直后自动结束）。\n"
                "请受试者平稳坐回椅子上（待垫面负荷降至 50% 以下），再点击【开始采集】。",
                parent=self.dialog,
            )
            return

        self._cancel_rest_timer()
        self.start_btn.config(state="disabled")
        self._set_trial_options_locked(True)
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
        safe_name = sanitize_filename(self.patient_info["name"])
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
            base_meta = self.session_info.get("baseline_meta") or {}
            same_hint = base_meta.get("split_col") if base_meta.get("facing") == facing else None
            self.recorder = TrialRecorder(
                path=path,
                interface=interface,
                device_info=dev_info,
                trial_meta=trial_meta,
                baseline_load=float(self.session_info.get("baseline_total_load") or 0.0),
                tare_matrix=self._tare_matrix,
                hint_split_col=same_hint,
                target_reps=int(trial.get("target_reps") or 0),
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
        self._set_trial_options_locked(True)
        self.data_info_label.config(text="📡 正在以 45 Hz 实时采集足底压力数据...")
        self._timer_tick()

    def _device_lost(self) -> bool:
        iface = self._ready_interface()
        return self.recorder is None or iface is not self.recorder.interface or iface.connection_generation != self.recorder.generation

    def _timer_tick(self):
        rec = self.recorder
        if not self.is_running or rec is None or not self.dialog or not self.dialog.winfo_exists():
            return
        if self._device_lost():
            rec.error = rec.error or "传感垫连接已中断，请检查连接后重测本试次"
        if rec.error:
            self.finish_current_trial()
            return

        trial = self._current_trial()
        ad = ACTION_DEFINITIONS[trial["action_code"]]
        target_dur = self._trial_duration_sec(trial)
        elapsed = max(0.0, time.monotonic() - rec.started_monotonic)
        elapsed_i = int(elapsed)
        remaining = max(0, target_dur - elapsed_i)

        snap = rec.get_live_snapshot()
        self.elapsed_label.config(text=f"{elapsed_i // 60:02d}:{elapsed_i % 60:02d}")
        self.remaining_label.config(text=f"{remaining // 60:02d}:{remaining % 60:02d}")
        self.time_progress["value"] = min(target_dur, elapsed)

        base_load = float(self.session_info.get("baseline_total_load") or 0.0)
        if base_load > 50:
            pct_bw = snap["total_load"] / base_load * 100.0
            self.live_load_label.config(
                text=f"负荷：{pct_bw:.0f}% 相对基准（未标定）  |  左 {snap['left_ratio']:.0f}% / 右 {snap['right_ratio']:.0f}%  |  {snap['rows']} 帧"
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

        # ---- 动作专项实时提示（N2 单腿左右告警 / N3 坐站满 5 次自动结束 / N8 提踵满 10 次提示停止）----
        if trial["action_code"] == ACTION_SINGLE_LEG:
            sup_cn = "左脚" if trial.get("side") == SIDE_LEFT else "右脚"
            lift_cn = "右脚" if trial.get("side") == SIDE_LEFT else "左脚"
            best_s = float(snap.get("sls_best_hold_sec") or 0.0)
            if snap.get("sls_wrong_side"):
                det_cn = "左脚" if snap.get("sls_detected_side") == SIDE_LEFT else "右脚"
                self.status_label.config(
                    text=f"⚠️ 检测到【{det_cn}】承重！本试次要求【{sup_cn}支撑、抬起{lift_cn}】，请核对是否抬错脚！",
                    fg="#c62828",
                )
            elif snap.get("sls_auto_touchdown"):
                # N5：单腿站立在对侧脚触地落地时自动结束本试次（避免误测或手动提前截断）
                self.status_label.config(
                    text=f"🟡 {lift_cn}已落地触地（本次保持 {best_s:.1f}s），自动结束本试次...",
                    fg="#d48806",
                )
                self.finish_current_trial(automatic=True)
                return
            elif snap["sls_lifted"]:
                self.status_label.config(
                    text=f"🟢 {sup_cn}单腿保持中（{lift_cn}已离地）：{snap['sls_hold_sec']:.1f} 秒（上限 {target_dur}s）",
                    fg="#28a745",
                )
            else:
                self.status_label.config(
                    text=f"🔴 请【{sup_cn}踩稳】，抬起【{lift_cn}】离开垫面（满 {target_dur}s 或落地触地自动结束）...",
                    fg="#d32f2f",
                )
        elif trial["action_code"] == ACTION_SIT_TO_STAND:
            tgt_r = int(trial.get("target_reps") or 5)
            cur_r = int(snap.get("sts_live_reps") or 0)
            if snap.get("sts_auto_done"):
                self.status_label.config(text=f"✅ 已完成 {tgt_r}/{tgt_r} 次坐站，自动结束本遍...", fg="#28a745")
                self.finish_current_trial(automatic=True)
                return
            self.status_label.config(
                text=f"🔴 坐站起立采集中：已识别 {cur_r}/{tgt_r} 次站直（满 {tgt_r} 次将自动结束）",
                fg="#1976d2" if cur_r > 0 else "#d32f2f",
            )
        elif trial["action_code"] == ACTION_HEEL_RAISE:
            tgt_r = int(trial.get("target_reps") or 10)
            cur_r = int(snap.get("hr_live_reps") or 0)
            if cur_r >= tgt_r:
                self.status_label.config(
                    text=f"✅ 已完成 {cur_r}/{tgt_r} 次提踵！请提示受试者停止并点击【✅ 完成本试次】",
                    fg="#28a745",
                )
            else:
                self.status_label.config(
                    text=f"🔴 提踵采集中：已识别 {cur_r}/{tgt_r} 次（满 {tgt_r} 次后停止）",
                    fg="#1976d2" if cur_r > 0 else "#d32f2f",
                )

        if remaining == 0 and ad.auto_finish_on_time:
            self.finish_current_trial(automatic=True)
        elif elapsed >= target_dur:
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
            baseline_assisted = bool(self.session_info.get("baseline_assisted", False))
            self._finishing = True

            def _apply_metrics(metrics: Dict[str, Any]):
                self._finishing = False
                if not self.dialog or not self.dialog.winfo_exists():
                    return
                if trial["action_code"] == ACTION_QUIET_STAND:
                    if not metrics.get("valid"):
                        self.db.update_trial(trial["id"], STATUS_PENDING)
                        self.trials = self.db.get_session_trials(self.session_info["id"])
                        self.update_trial_view()
                        messagebox.showwarning("静立称重标定异常", metrics.get("summary_text", "未检测到有效双足站立负荷，请重测。"), parent=self.dialog)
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
                    final_status = STATUS_COMPLETED
                else:
                    sugg = str(metrics.get("suggested_status") or STATUS_COMPLETED)
                    need_confirm = bool(metrics.get("needs_operator_confirm"))
                    if sugg == STATUS_INVALID or need_confirm:
                        qc_msg = metrics.get("qc_reason") or metrics.get("summary_text") or "未识别到完整有效动作"
                        choice = messagebox.askyesnocancel(
                            "现场质控提示（D4/D5）",
                            f"【{trial['label']}】质检提醒：\n{qc_msg}\n\n"
                            "【是】立即重测本试次（推荐，排查站位/识别问题）；\n"
                            "【否】受试者已尽力尝试但能力不足 → 标记为【尝试未完成】（计分）；\n"
                            "【取消】保留数据但标记为【采集无效】（不计分，不参与综合评分）。",
                            parent=self.dialog,
                        )
                        if choice is True:
                            self.db.update_trial(trial["id"], STATUS_PENDING, notes="质控提醒后重测")
                            self.trials = self.db.get_session_trials(self.session_info["id"])
                            self.update_trial_view()
                            return
                        if choice is False:
                            final_status = STATUS_ATTEMPTED_INCOMPLETE
                        else:
                            final_status = STATUS_INVALID
                    else:
                        final_status = sugg if sugg in (STATUS_COMPLETED, STATUS_ATTEMPTED_INCOMPLETE) else STATUS_COMPLETED

                notes = f"已保存 {rec.rows} 帧 ({rec.duration_sec:.1f}s) | {metrics.get('summary_text', '')}"
                self.db.update_trial(
                    trial["id"],
                    final_status,
                    support_mode=rec.trial_meta["support_mode"],
                    facing=rec.trial_meta["facing"],
                    data_file_path=str(rec.path),
                    frame_count=rec.rows,
                    duration_sec=rec.duration_sec,
                    sample_rate_hz=float(metrics.get("sample_rate_hz") or rec.profile.expected_fps),
                    trial_metrics=metrics,
                    end_time=datetime.now().isoformat(),
                    notes=notes,
                )
                self.trials = self.db.get_session_trials(self.session_info["id"])
                self.update_trial_view()

                # 查找下一个待采集（非不适用）的试次
                next_pending_idx = next(
                    (i for i in range(self.current_idx + 1, self.total_trials) if self.trials[i]["status"] != STATUS_NOT_APPLICABLE),
                    None,
                )
                rest_sec = int(trial.get("rest_after_sec") or 0)
                if next_pending_idx is not None and final_status in SCORABLE_STATUSES:
                    next_trial = self.trials[next_pending_idx]
                    is_short_sls = (
                        trial["action_code"] == ACTION_SINGLE_LEG
                        and (float(metrics.get("hold_time_sec") or 0.0) < 2.0 or bool(metrics.get("truncated_early")))
                    )
                    if is_short_sls:
                        sup_cn = "左脚" if trial.get("side") == SIDE_LEFT else "右脚"
                        hold_s = float(metrics.get("hold_time_sec") or 0.0)
                        if metrics.get("truncated_early"):
                            self.status_label.config(
                                text=f"⚠️ {sup_cn}单腿于 {hold_s:.1f}s 手动提前终止（未满 {target_dur}s 上限，报告将标为未测满，建议【🔄 重测此项】）",
                                fg="#d48806",
                            )
                        else:
                            self.status_label.config(
                                text=f"⚠️ {sup_cn}单腿保持 {hold_s:.1f}s（可点【🔄 重测此项】重测，或点【下一项 ▶️】继续）",
                                fg="#d48806",
                            )
                    elif rest_sec > 0 and next_trial["action_code"] == trial["action_code"]:
                        self.current_idx = next_pending_idx
                        self.update_trial_view()
                        self._start_rest_timer(rest_sec)
                    elif automatic:
                        def _advance_with_banner():
                            self.current_idx = next_pending_idx
                            self.update_trial_view()
                            if self.dialog and self.dialog.winfo_exists():
                                cur_t = self._current_trial()
                                self.status_label.config(
                                    text=f"✅ 上一项已完成 → 当前请准备【{cur_t['label']}】",
                                    fg="#1976d2",
                                )
                        self._schedule(1200, _advance_with_banner)
                elif next_pending_idx is None:
                    if messagebox.askyesno("全部适用试次已处理", "全部适用评估试次已完成！是否立即结束评估并生成 PDF 报告？", parent=self.dialog):
                        self.finish_assessment_now()

            qc_done = threading.Event()
            qc_holder: Dict[str, Any] = {"metrics": None}
            target_dur = self._trial_duration_sec(trial)
            target_reps = int(trial.get("target_reps") or 0) or None

            def _qc_worker():
                try:
                    loaded = load_trial_csv(rec.path, facing=rec.trial_meta["facing"], mat_rotation_deg=rec.rotation_deg)
                    res = analyze_trial_recording(
                        trial["action_code"], loaded,
                        baseline_load=base_load,
                        side=trial["side"],
                        assisted=assisted,
                        hint_split_col=same_facing_hint,
                        baseline_assisted=baseline_assisted,
                        target_reps=target_reps,
                        target_duration=float(target_dur),
                        support_mode=rec.trial_meta["support_mode"],
                    )
                except Exception as exc:
                    res = {"valid": False, "suggested_status": STATUS_INVALID, "summary_text": f"质检解析异常：{exc}"}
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
            messagebox.showinfo("必做项", "静立称重为基准标定必做项，不可跳过。", parent=self.dialog)
            return

        choice = messagebox.askyesnocancel(
            "选择未执行状态（C1 五态规则）",
            f"请选择【{trial['label']}】的标记方式：\n\n"
            "【是】跳过（因身体不适、拒绝等原因未执行；不计分，报告将提示评估不完整）；\n"
            "【否】设为不适用（分型或医嘱规定不做；不计分，不影响其余适用项综合评分）；\n"
            "【取消】返回当前试次。",
            parent=self.dialog,
        )
        if choice is None:
            return

        def _do_mark():
            if choice is True:
                reason = simpledialog.askstring("跳过原因（可选）", "可填写跳过原因（如身体不适/拒绝/疲劳）：", parent=self.dialog)
                note = f"跳过：{reason.strip()}" if (reason and reason.strip()) else "操作员手动跳过"
                self.db.update_trial(trial["id"], STATUS_SKIPPED, notes=note)
            else:
                self.db.update_trial(trial["id"], STATUS_NOT_APPLICABLE, is_applicable=False, notes="分型/医嘱设为不适用")
            self.trials = self.db.get_session_trials(self.session_info["id"])
            if self.current_idx < self.total_trials - 1:
                self.current_idx += 1
            self.update_trial_view()

        self._leave_trial(_do_mark)

    def retry_current_trial(self):
        trial = self._current_trial()
        msg = (
            f"确定解除【{trial['label']}】的“不适用”状态并启用采集吗？"
            if trial["status"] == STATUS_NOT_APPLICABLE
            else f"确定清除并重新采集【{trial['label']}】吗？"
        )
        if not messagebox.askyesno("重测 / 启用确认", msg, parent=self.dialog):
            return

        def _do_retry():
            self.db.update_trial(trial["id"], STATUS_PENDING, is_applicable=True, notes="")
            self.trials = self.db.get_session_trials(self.session_info["id"])
            self.update_trial_view()

        self._leave_trial(_do_retry)

    def finish_assessment_now(self):
        """完成评估：将剩余未做的适用试次标记为 skipped，并关闭向导进入 PDF 报告生成。"""
        def _finish():
            quiet_ok = any(t["action_code"] == ACTION_QUIET_STAND and t["status"] in SCORABLE_STATUSES for t in self.trials)
            any_act = any(t["action_code"] != ACTION_QUIET_STAND and t["status"] in SCORABLE_STATUSES for t in self.trials)
            if not quiet_ok or not any_act:
                messagebox.showwarning("数据不足", "请至少完成【静立称重】和任意 1 个评估动作后再结束评估。", parent=self.dialog)
                return
            remaining_pending = [t for t in self.trials if t["status"] in (STATUS_PENDING, "in_progress")]
            if remaining_pending:
                if not messagebox.askyesno(
                    "存在未完成试次",
                    f"尚有 {len(remaining_pending)} 个适用试次未执行。提前结束将把剩余项标记为【跳过（未评估）】，"
                    "若必做动作未全部有效，报告将显示“评估不完整，未出具综合评分”。\n\n确定立即结束吗？",
                    parent=self.dialog,
                ):
                    return
                for t in remaining_pending:
                    self.db.update_trial(t["id"], STATUS_SKIPPED, notes="提前结束评估未执行")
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
            messagebox.showwarning("设备未配置", "请先在主界面配置足底压力传感垫后再开始采集。", parent=self.dialog)
