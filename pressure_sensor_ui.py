#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
双下肢功能动作评估系统 — V2.0 主界面控制器

严格保持现有医院纯白蓝字 UI 风格与布局：
  - 顶部控制面板：单张 JQGY-YL-295 大垫连接状态、设备配置、快速评估、生成 PDF 报告、受试者状态
  - 中部左右分栏：左侧 1650×900mm 真实比例实时热力图，右侧实时统计 + 淡蓝底评估日志
  - 底部状态栏：接收帧数、系统状态、实时帧率
  - 报告生成：进程内本地引擎直接输出 A4 宋体 PDF（含后视图人形与唯一七维度 100 分体系），复评默认对比“上一次”并支持手选 T0 或任意历史次
"""

from __future__ import annotations

from datetime import date, datetime
import os
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox, scrolledtext, ttk
from typing import Any, Dict, List, Optional

from analysis_job import run_local_session_analysis
from app_runtime import (
    SingleInstanceGuard,
    bring_existing_window_to_front,
    cleanup_temp_cache_files,
    get_reports_storage_dir,
    install_global_exception_hooks,
    is_kiosk_mode_enabled,
    open_local_directory,
    reset_reports_storage_dir,
    save_reports_storage_dir,
    set_runtime_ui_log_callback,
    setup_runtime_logging,
)
from app_version import APP_NAME, APP_PROTOCOL, APP_PUBLISHER, APP_VERSION
from assessment_config import get_runtime_options, save_last_operator_name
from assessment_database import AssessmentDatabase, assessment_db as db
from assessment_protocol import (
    ACTION_DEFINITIONS,
    ACTION_HEEL_RAISE,
    ACTION_ORDER,
    ACTION_QUIET_STAND,
    ACTION_SINGLE_LEG,
    ACTION_SIT_TO_STAND,
    ACTION_STEPPING,
    AFFECTED_SIDE_LABELS,
    DIMENSION_WEIGHTS,
    POP_POST_OP,
    get_population_label,
)
from data_processor import DataProcessor
from detection_wizard_ui import DetectionWizardDialog
from device_config import (
    DeviceConfigDialog,
    DeviceConnectionWorker,
    DeviceManager,
    read_device_config,
)
from mat_profile import DEFAULT_MAT_PROFILE, get_mat_profile
from patient_manager_ui import PatientManagerDialog, open_local_file
from serial_interface import auto_discover_mat_port
from settings_dialog_ui import AssessmentSettingsDialog
from update_dialog_ui import AboutSystemDialog
from updater import check_for_updates, cleanup_old_update_artifacts, load_update_config
from visualization import HeatmapVisualizer
from window_manager import WindowLevel, WindowManager, setup_fullscreen


class ReportBaselineDialog:
    """选择要生成 PDF 报告的评估会话以及个人对比基准（默认上次，可手选 T0 或任意历史次）。"""

    def __init__(self, parent, patient: Dict[str, Any], sessions: List[Dict[str, Any]],
                 database: AssessmentDatabase = db):
        self.parent = parent
        self.patient = patient
        self.sessions = sessions  # 按新到旧排序
        self.db = database
        self.result: Optional[Dict[str, Any]] = None

        self.dialog = WindowManager.create_managed_window(
            parent, WindowLevel.DIALOG, f"生成 PDF 评估报告 - {patient['name']}", (660, 500)
        )
        self.dialog.withdraw()
        self.dialog.transient(parent)
        try:
            self.dialog.iconbitmap("icon.ico")
        except Exception:
            pass

        try:
            self._build_ui()
        except Exception:
            try:
                self.dialog.destroy()
            except Exception:
                pass
            raise
        self.dialog.deiconify()
        self.dialog.lift()
        self.dialog.grab_set()
        self.dialog.wait_window()

    def _build_ui(self):
        frame = ttk.Frame(self.dialog, padding=18)
        frame.pack(fill="both", expand=True)

        ttk.Label(
            frame,
            text=f"患者：{self.patient['name']}（{self.patient['gender']}，{self.patient['age']}岁）",
            font=("Microsoft YaHei UI", 12, "bold"),
            foreground="#1976d2",
        ).pack(anchor="w", pady=(0, 12))

        # 1. 选择本次要出报告的评估会话
        s_frame = ttk.LabelFrame(frame, text="1. 选择需要生成 PDF 报告的评估记录", padding=10)
        s_frame.pack(fill="both", expand=True, pady=(0, 12))

        self.session_listbox = tk.Listbox(s_frame, font=("Microsoft YaHei UI", 10), height=6, exportselection=False)
        sb = ttk.Scrollbar(s_frame, orient="vertical", command=self.session_listbox.yview)
        self.session_listbox.configure(yscrollcommand=sb.set)
        self.session_listbox.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")

        for s in self.sessions:
            dt = str(s["created_time"])[:16].replace("T", " ")
            if s.get("total_score") is not None:
                sc = f"{s['total_score']:.1f}分"
            elif s.get("action_metrics"):
                sc = "评估不完整"
            else:
                sc = "待分析"
            tag = "（部分中止）" if s["status"] == "aborted" else ""
            self.session_listbox.insert(tk.END, f"第 {s['visit_number']} 次评估 | {dt} | 评分：{sc} {tag}")
        self.session_listbox.selection_set(0)
        self.session_listbox.bind("<<ListboxSelect>>", self._on_session_selected)

        # 2. 选择双标准中的“个人对比基准”
        b_frame = ttk.LabelFrame(frame, text="2. 双标准对照设置（参考值 + 个人历史基准）", padding=10)
        b_frame.pack(fill="x", pady=(0, 14))

        self.baseline_hint = ttk.Label(
            b_frame, text="", font=("Microsoft YaHei UI", 9), foreground="#37474f"
        )
        self.baseline_hint.pack(anchor="w", pady=(0, 6))

        self.baseline_var = tk.StringVar()
        self.baseline_combo = ttk.Combobox(b_frame, textvariable=self.baseline_var, state="readonly", width=56)
        self.baseline_combo.pack(fill="x")
        self._baseline_options: List[tuple[Optional[int], str]] = []

        # 3. PDF 报告存储目录（支持现场快速调整）
        d_frame = ttk.LabelFrame(frame, text="3. PDF 报告存储目录（仅保存正式 PDF）", padding=10)
        d_frame.pack(fill="x", pady=(0, 14))
        self.output_dir_var = tk.StringVar(value=str(get_reports_storage_dir()))
        dir_row = ttk.Frame(d_frame)
        dir_row.pack(fill="x")
        ttk.Entry(dir_row, textvariable=self.output_dir_var, state="readonly").pack(
            side="left", fill="x", expand=True, padx=(0, 8)
        )
        ttk.Button(dir_row, text="📁 更改目录...", command=self._choose_output_dir).pack(side="right")

        # 底部按钮
        btns = ttk.Frame(frame)
        btns.pack(fill="x")
        ttk.Button(btns, text="❌ 取消", command=self.dialog.destroy).pack(side="right", padx=(10, 0))
        ttk.Button(btns, text="📄 生成高清 PDF 报告", command=self._confirm, style="Success.TButton").pack(side="right")

        self._on_session_selected()

    def _choose_output_dir(self):
        chosen = filedialog.askdirectory(
            parent=self.dialog,
            title="选择患者 PDF 报告存储目录",
            initialdir=self.output_dir_var.get() or None,
        )
        if not chosen:
            return
        try:
            saved = save_reports_storage_dir(chosen)
            self.output_dir_var.set(str(saved))
        except Exception as exc:
            messagebox.showerror("目录不可用", str(exc), parent=self.dialog)

    def _on_session_selected(self, _event=None):
        sel = self.session_listbox.curselection()
        if not sel:
            return
        target = self.sessions[sel[0]]
        prior = self.db.get_comparable_history_sessions(self.patient["id"], target["id"])

        self._baseline_options = []
        if not prior:
            self.baseline_hint.config(text="说明：这是该受试者第 1 次评估，将采用【V2.0 参考值】对照，并存档为首次基线 T0。")
            self._baseline_options.append((None, "仅对照参考值（首次建档 T0）"))
            self.baseline_combo["values"] = [opt[1] for opt in self._baseline_options]
            self.baseline_combo.current(0)
            self.baseline_combo.config(state="disabled")
            return

        self.baseline_hint.config(
            text="说明：复评默认对比【上一次评估】；您也可手动切换为【首次测试 T0】或任意历史次进行阶段对比。"
        )
        for idx, h in enumerate(prior):
            dt = str(h["created_time"])[:10]
            sc = f"{h['total_score']:.1f}分" if h.get("total_score") is not None else "待算"
            if idx == 0:
                prefix = "【默认·上次】"
                short_lbl = f"上次/首次T0 ({dt})" if h["visit_number"] == 1 else f"上次评估 第{h['visit_number']}次 ({dt})"
            elif h["visit_number"] == 1 or idx == len(prior) - 1:
                prefix = "【首次基线 T0】"
                short_lbl = f"首次测试 T0 ({dt})"
            else:
                prefix = "【历史复评】"
                short_lbl = f"第{h['visit_number']}次评估 ({dt})"
            display = f"{prefix} 第{h['visit_number']}次评估 · {dt} · 评分 {sc}"
            self._baseline_options.append((h["id"], short_lbl))
            # combo 显示完整文本
        displays = []
        for idx, h in enumerate(prior):
            dt = str(h["created_time"])[:10]
            sc = f"{h['total_score']:.1f}分" if h.get("total_score") is not None else "待算"
            if idx == 0:
                prefix = "【默认·上次】"
            elif h["visit_number"] == 1 or idx == len(prior) - 1:
                prefix = "【首次基线 T0】"
            else:
                prefix = "【历史复评】"
            displays.append(f"{prefix} 第{h['visit_number']}次 · {dt} · {sc}")
        self._baseline_options.append((None, "仅参考值（不对比历史）"))
        displays.append("仅参考值（不对比历史）")

        self.baseline_combo.config(state="readonly")
        self.baseline_combo["values"] = displays
        self.baseline_combo.current(0)

    def _confirm(self):
        sel = self.session_listbox.curselection()
        if not sel:
            return
        target = self.sessions[sel[0]]
        b_idx = max(0, self.baseline_combo.current())
        comp_id, comp_label = self._baseline_options[b_idx]
        self.result = {
            "session_id": target["id"],
            "compared_session_id": comp_id,
            "compared_label": comp_label if comp_id is not None else None,
            "use_default_comparison": False,
            "output_dir": self.output_dir_var.get().strip() or None,
        }
        self.dialog.destroy()


class ReportStorageDialog:
    """患者 PDF 报告存储目录设置弹窗（医院纯白蓝字风格）。"""

    def __init__(self, parent, config_path: str = "config.ini"):
        self.parent = parent
        self.config_path = config_path
        self.saved_dir: Optional[str] = None

        self.dialog = tk.Toplevel(parent)
        self.dialog.title("报告存储目录设置")
        self.dialog.withdraw()
        self.dialog.resizable(False, False)
        self.dialog.transient(parent)
        self.dialog.configure(bg="#ffffff")
        try:
            self.dialog.iconbitmap("icon.ico")
        except Exception:
            pass

        self._build_ui()
        self.dialog.update_idletasks()
        w = max(540, self.dialog.winfo_reqwidth())
        h = max(220, self.dialog.winfo_reqheight())
        x = max(0, (self.dialog.winfo_screenwidth() - w) // 2)
        y = max(0, (self.dialog.winfo_screenheight() - h) // 2)
        self.dialog.geometry(f"{w}x{h}+{x}+{y}")
        self.dialog.deiconify()
        self.dialog.lift()
        self.dialog.focus_force()
        self.dialog.grab_set()
        if self.dialog.winfo_exists():
            self.dialog.wait_window()

    def _build_ui(self):
        root = tk.Frame(self.dialog, bg="#ffffff", padx=22, pady=18)
        root.pack(fill="both", expand=True)

        tk.Label(
            root, text="患者 PDF 报告存储目录",
            font=("Microsoft YaHei UI", 13, "bold"), bg="#ffffff", fg="#1976d2", anchor="w",
        ).pack(fill="x")
        tk.Label(
            root, text="生成的患者评估报告仅保存正式 PDF 文件（不保留 HTML），将自动归档至下方目录：",
            font=("Microsoft YaHei UI", 9), bg="#ffffff", fg="#546e7a", anchor="w",
        ).pack(fill="x", pady=(4, 12))

        self.dir_var = tk.StringVar(value=str(get_reports_storage_dir(self.config_path)))
        row = tk.Frame(root, bg="#ffffff")
        row.pack(fill="x", pady=(0, 16))
        ttk.Entry(row, textvariable=self.dir_var, state="readonly", width=54).pack(
            side="left", fill="x", expand=True, padx=(0, 8)
        )
        ttk.Button(row, text="浏览...", command=self._browse, style="Hospital.TButton").pack(side="right")

        btns = tk.Frame(root, bg="#ffffff")
        btns.pack(fill="x")
        ttk.Button(btns, text="打开目录", command=self._open_dir, style="Hospital.TButton").pack(side="left")
        ttk.Button(btns, text="恢复默认", command=self._reset_default, style="Hospital.TButton").pack(
            side="left", padx=(8, 0)
        )
        ttk.Button(btns, text="取消", command=self.dialog.destroy, style="Hospital.TButton").pack(
            side="right", padx=(8, 0)
        )
        ttk.Button(btns, text="保存设置", command=self._save, style="Success.TButton").pack(side="right")

    def _browse(self):
        chosen = filedialog.askdirectory(
            parent=self.dialog,
            title="选择患者 PDF 报告存储目录",
            initialdir=self.dir_var.get() or None,
        )
        if chosen:
            self.dir_var.set(chosen)

    def _open_dir(self):
        try:
            open_local_directory(self.dir_var.get())
        except Exception as exc:
            messagebox.showerror("打开失败", f"无法打开目录：\n{exc}", parent=self.dialog)

    def _reset_default(self):
        default_dir = reset_reports_storage_dir(self.config_path)
        self.dir_var.set(str(default_dir))
        self.saved_dir = str(default_dir)

    def _save(self):
        try:
            saved = save_reports_storage_dir(self.dir_var.get(), self.config_path)
        except Exception as exc:
            messagebox.showerror("保存失败", str(exc), parent=self.dialog)
            return
        self.saved_dir = str(saved)
        self.dialog.destroy()


class ProtocolGuideDialog:
    """V2.0 下肢功能评估流程说明（现代医院卡片式专业弹窗，支持小屏自动滚动）。"""

    _STEP_BADGES = {
        ACTION_QUIET_STAND: ("准备 0", "#1976d2", "#e3f2fd", "10 秒 · 必做基准"),
        ACTION_SIT_TO_STAND: ("动作 1", "#00897b", "#e0f2f1", "5 次 · 面向短边"),
        ACTION_HEEL_RAISE: ("动作 2", "#0288d1", "#e1f5fe", "10 次 · 面向长边"),
        ACTION_SINGLE_LEG: ("动作 3", "#5e35b1", "#ede7f6", "活力30s / 衰弱10s"),
        ACTION_STEPPING: ("动作 4", "#2e7d32", "#e8f5e9", "30 秒 · 满10秒可完成"),
    }

    def __init__(self, parent):
        self.parent = parent
        self.dialog = tk.Toplevel(parent)
        self.dialog.title(f"{APP_PROTOCOL} 下肢功能评估流程说明")
        self.dialog.withdraw()
        self.dialog.transient(parent)
        self.dialog.configure(bg="#ffffff")
        self.dialog.resizable(False, True)
        try:
            self.dialog.iconbitmap("icon.ico")
        except Exception:
            pass

        self._build_ui()
        self.dialog.update_idletasks()
        sw = self.dialog.winfo_screenwidth()
        sh = self.dialog.winfo_screenheight()
        w = min(760, max(640, sw - 80))
        req_h = self._header.winfo_reqheight() + self._content_req_height() + self._footer.winfo_reqheight() + 14
        h = min(req_h, max(540, sh - 80))
        x = max(0, (sw - w) // 2)
        y = max(0, (sh - h) // 2)
        self.dialog.geometry(f"{w}x{h}+{x}+{y}")
        self.dialog.bind("<Escape>", lambda _e: self.dialog.destroy())
        self.dialog.bind("<Return>", lambda _e: self.dialog.destroy())

        self.dialog.deiconify()
        self.dialog.lift()
        self.dialog.focus_force()
        self.dialog.grab_set()
        if self.dialog.winfo_exists():
            self.dialog.wait_window()

    def _content_req_height(self) -> int:
        self._inner.update_idletasks()
        return int(self._inner.winfo_reqheight())

    def _build_ui(self):
        # 1. 顶部医疗蓝白横幅
        self._header = tk.Frame(self.dialog, bg="#f0f7ff", padx=22, pady=12)
        self._header.pack(fill="x")
        header = self._header
        tk.Frame(self.dialog, bg="#d6e6f7", height=1).pack(fill="x")

        tk.Label(
            header,
            text=f"{APP_PROTOCOL} 下肢功能足底压力评估流程",
            font=("Microsoft YaHei UI", 14, "bold"),
            bg="#f0f7ff",
            fg="#1565c0",
            anchor="w",
        ).pack(fill="x")

        pills = tk.Frame(header, bg="#f0f7ff")
        pills.pack(fill="x", pady=(8, 0))
        for text, bg, fg in (
            ("足底压力传感垫 (1650×900mm)", "#e3f2fd", "#1565c0"),
            ("共 6 步 · 每项测 1 遍", "#e8f5e9", "#2e7d32"),
            ("全程约 5 分钟", "#fff3e0", "#e65100"),
            ("7 维度满分 100 分", "#ede7f6", "#5e35b1"),
        ):
            tk.Label(
                pills, text=text, font=("Microsoft YaHei UI", 8, "bold"),
                bg=bg, fg=fg, padx=8, pady=3,
            ).pack(side="left", padx=(0, 8))

        # 2. 中部可滚动主体（高分辨率屏一屏全览，小屏自动支持滚轮滚动）
        body_wrap = tk.Frame(self.dialog, bg="#ffffff")
        body_wrap.pack(fill="both", expand=True)

        self._canvas = tk.Canvas(body_wrap, bg="#ffffff", highlightthickness=0, bd=0)
        sb = ttk.Scrollbar(body_wrap, orient="vertical", command=self._canvas.yview)
        self._canvas.configure(yscrollcommand=sb.set)
        self._canvas.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")

        self._inner = tk.Frame(self._canvas, bg="#ffffff", padx=22, pady=12)
        win_id = self._canvas.create_window((0, 0), window=self._inner, anchor="nw")

        def _sync_width(event):
            self._canvas.itemconfigure(win_id, width=event.width)

        def _sync_scroll(_event=None):
            self._canvas.configure(scrollregion=self._canvas.bbox("all"))
            if self._inner.winfo_reqheight() <= self._canvas.winfo_height() + 4:
                sb.pack_forget()
            else:
                if not sb.winfo_manager():
                    sb.pack(side="right", fill="y")

        self._canvas.bind("<Configure>", lambda e: (_sync_width(e), _sync_scroll()))
        self._inner.bind("<Configure>", _sync_scroll)
        self.dialog.bind(
            "<MouseWheel>",
            lambda e: self._canvas.yview_scroll(int(-1 * (e.delta / 120)), "units")
            if self._inner.winfo_reqheight() > self._canvas.winfo_height()
            else None,
        )

        # 区块 A：0+4 动作卡片
        tk.Label(
            self._inner,
            text="一、评估动作流程（0 + 4 精简方案）",
            font=("Microsoft YaHei UI", 10, "bold"),
            bg="#ffffff",
            fg="#1976d2",
            anchor="w",
        ).pack(fill="x", pady=(0, 8))

        for code in ACTION_ORDER:
            ad = ACTION_DEFINITIONS[code]
            step_tag, accent, accent_bg, dur_tag = self._STEP_BADGES.get(
                code, (f"阶段 {ad.stage_order}", "#1976d2", "#e3f2fd", "")
            )
            card = tk.Frame(
                self._inner,
                bg="#ffffff",
                highlightbackground="#dce6f1",
                highlightthickness=1,
            )
            card.pack(fill="x", pady=(0, 6))
            tk.Frame(card, bg=accent, width=4).pack(side="left", fill="y")

            content = tk.Frame(card, bg="#ffffff", padx=12, pady=6)
            content.pack(side="left", fill="both", expand=True)

            top_row = tk.Frame(content, bg="#ffffff")
            top_row.pack(fill="x")
            tk.Label(
                top_row, text=step_tag, font=("Microsoft YaHei UI", 8, "bold"),
                bg=accent, fg="#ffffff", padx=7, pady=1,
            ).pack(side="left", padx=(0, 8))
            title_txt = ad.short_name + ("（左/右脚各 1 次）" if code == ACTION_SINGLE_LEG else "")
            tk.Label(
                top_row, text=title_txt, font=("Microsoft YaHei UI", 10, "bold"),
                bg="#ffffff", fg="#263238",
            ).pack(side="left")
            if dur_tag:
                tk.Label(
                    top_row, text=dur_tag, font=("Microsoft YaHei UI", 8, "bold"),
                    bg=accent_bg, fg=accent, padx=7, pady=1,
                ).pack(side="right")

            tk.Label(
                content,
                text=f"评估重点：{ad.evaluation_focus}",
                font=("Microsoft YaHei UI", 9),
                bg="#ffffff",
                fg="#455a64",
                anchor="w",
                justify="left",
                wraplength=650,
            ).pack(fill="x", pady=(4, 4))

            tip_clean = ad.safety_tip.replace("安全提示：", "").strip()
            tip_box = tk.Frame(content, bg="#fff9eb", padx=8, pady=3)
            tip_box.pack(fill="x")
            tk.Label(
                tip_box,
                text=f"⚠ 安全要点：{tip_clean}",
                font=("Microsoft YaHei UI", 8),
                bg="#fff9eb",
                fg="#9c5700",
                anchor="w",
                justify="left",
                wraplength=635,
            ).pack(fill="x")

        # 区块 B：7 维度评分与双标准对比
        tk.Label(
            self._inner,
            text="二、七维度 100 分权重与双标准对比规则",
            font=("Microsoft YaHei UI", 10, "bold"),
            bg="#ffffff",
            fg="#1976d2",
            anchor="w",
        ).pack(fill="x", pady=(6, 8))

        score_panel = tk.Frame(
            self._inner,
            bg="#f8fafc",
            highlightbackground="#dce6f1",
            highlightthickness=1,
            padx=12,
            pady=10,
        )
        score_panel.pack(fill="x")

        dims_grid = tk.Frame(score_panel, bg="#f8fafc")
        dims_grid.pack(fill="x", pady=(0, 8))
        for idx, (_key, (dim_name, weight)) in enumerate(DIMENSION_WEIGHTS.items()):
            dims_grid.columnconfigure(idx, weight=1)
            chip = tk.Frame(
                dims_grid,
                bg="#ffffff",
                highlightbackground="#e2e8f0",
                highlightthickness=1,
                padx=4,
                pady=5,
            )
            chip.grid(row=0, column=idx, sticky="ew", padx=(0 if idx == 0 else 4, 0))
            tk.Label(
                chip, text=dim_name, font=("Microsoft YaHei UI", 8),
                bg="#ffffff", fg="#546e7a",
            ).pack()
            tk.Label(
                chip, text=f"{int(weight)} 分", font=("Microsoft YaHei UI", 9, "bold"),
                bg="#ffffff", fg="#1976d2",
            ).pack()

        tk.Label(
            score_panel,
            text=(
                "• 首次评估：自动对照【普通人参考标准】生成 7 维度评分，并存档为个人首次基线 T0。\n"
                "• 复评随访：默认采用【参考值 + 上一次评估】双标准对比，并支持手动切换【首次基线 T0】或任意历史评估。"
            ),
            font=("Microsoft YaHei UI", 9),
            bg="#f8fafc",
            fg="#37474f",
            anchor="w",
            justify="left",
            wraplength=660,
        ).pack(fill="x")

        # 3. 底部固定栏
        tk.Frame(self.dialog, bg="#e8eef5", height=1).pack(fill="x")
        self._footer = tk.Frame(self.dialog, bg="#ffffff", padx=22, pady=10)
        self._footer.pack(fill="x")
        footer = self._footer
        tk.Label(
            footer,
            text=f"{APP_PUBLISHER}  ·  {APP_PROTOCOL} 临床评估规范",
            font=("Microsoft YaHei UI", 8),
            bg="#ffffff",
            fg="#90a4ae",
        ).pack(side="left")
        ttk.Button(
            footer,
            text="我知道了",
            command=self.dialog.destroy,
            style="Success.TButton",
        ).pack(side="right")


class PreAssessmentConfirmDialog:
    """开启新评估前的简洁确认弹窗：核对档案分型、术后单腿医嘱、操作人员与科室（B2 / 报告模块2）。"""

    def __init__(self, parent, patient: Dict[str, Any]):
        self.patient = patient
        self.result: Optional[Dict[str, Any]] = None
        self.pop_code = patient.get("population_type") or "FRAIL"

        self.dialog = tk.Toplevel(parent)
        self.dialog.title("开始 V2.0 评估前确认")
        self.dialog.withdraw()
        self.dialog.transient(parent)
        self.dialog.resizable(False, False)
        try:
            self.dialog.iconbitmap("icon.ico")
        except Exception:
            pass
        self._build_ui()
        self.dialog.update_idletasks()
        sw, sh = self.dialog.winfo_screenwidth(), self.dialog.winfo_screenheight()
        w = max(480, self.dialog.winfo_reqwidth() + 16)
        h = max(290, self.dialog.winfo_reqheight() + 16)
        self.dialog.geometry(f"{w}x{h}+{max(0, (sw - w) // 2)}+{max(0, (sh - h) // 2)}")
        self.dialog.deiconify()
        self.dialog.lift()
        self.dialog.focus_force()
        self.dialog.grab_set()
        self.dialog.wait_window()

    def _build_ui(self):
        frame = ttk.Frame(self.dialog, padding=16)
        frame.pack(fill="both", expand=True)

        # 底部按钮优先固定在底端，确保术后人群多出一行复选框时绝不裁切
        btns = ttk.Frame(frame)
        btns.pack(fill="x", side="bottom", pady=(8, 0))
        self.cancel_btn = ttk.Button(btns, text="❌ 取消", command=self.dialog.destroy)
        self.cancel_btn.pack(side="right", padx=(8, 0))
        self.confirm_btn = ttk.Button(btns, text="🚀 确认并进入评估", command=self._confirm, style="Success.TButton")
        self.confirm_btn.pack(side="right")

        pop_lbl = get_population_label(self.pop_code)
        info_txt = f"受试者：{self.patient['name']}（{self.patient['gender']}，{self.patient['age']}岁）\n评估分型：【{pop_lbl}】"
        if self.pop_code == POP_POST_OP:
            side_lbl = AFFECTED_SIDE_LABELS.get(self.patient.get("affected_side") or "", "未填写")
            info_txt += f"\n术后信息：{self.patient.get('surgery_type') or '-'} | 患侧：{side_lbl} | 术后 {self.patient.get('post_op_days', '-')} 天"

        ttk.Label(frame, text=info_txt, font=("Microsoft YaHei UI", 10, "bold"), foreground="#1565c0").pack(anchor="w", pady=(0, 10))

        form = ttk.Frame(frame)
        form.pack(fill="x", pady=(0, 10))
        opts = get_runtime_options()
        self.dept_var = tk.StringVar(value="康复医学科")
        self.operator_var = tk.StringVar(value=opts.get("last_operator_name") or "")

        ttk.Label(form, text="评估科室：").grid(row=0, column=0, sticky="w", pady=4)
        ttk.Entry(form, textvariable=self.dept_var, width=28).grid(row=0, column=1, sticky="ew", pady=4)
        ttk.Label(form, text="操作人员*：").grid(row=1, column=0, sticky="w", pady=4)
        ttk.Entry(form, textvariable=self.operator_var, width=28).grid(row=1, column=1, sticky="ew", pady=4)
        ttk.Label(
            form, text="注：正式评估必填操作员姓名（测试可填“测试”）。",
            font=("Microsoft YaHei UI", 8), foreground="#607d8b",
        ).grid(row=2, column=0, columnspan=2, sticky="w", pady=(0, 2))
        form.columnconfigure(1, weight=1)

        self.post_op_allow_sls = tk.BooleanVar(value=False)
        if self.pop_code == POP_POST_OP:
            ttk.Checkbutton(
                frame,
                text="医生已明确允许患侧完全负重 → 启用【单腿站立】项目（默认不适用）",
                variable=self.post_op_allow_sls,
            ).pack(anchor="w", pady=(2, 10))

    def _confirm(self):
        op_name = self.operator_var.get().strip()
        if not op_name or op_name in ("系统核验", "未填写"):
            messagebox.showwarning(
                "请填写操作人员",
                "正式评估必须填写操作人员姓名（不得为空或系统默认值；测试场景可填写“测试”）。",
                parent=self.dialog,
            )
            return
        try:
            save_last_operator_name(op_name)
        except Exception:
            pass
        self.result = {
            "department": self.dept_var.get().strip() or "康复医学科",
            "operator_name": op_name,
            "sls_applicable": True if (self.pop_code == POP_POST_OP and self.post_op_allow_sls.get()) else (False if self.pop_code == POP_POST_OP else None),
        }
        self.dialog.destroy()


class PressureSensorUI:
    """双下肢功能动作评估系统 V2.0 主界面控制器（保持医院蓝白视觉体系）。"""

    def __init__(self, root: tk.Tk, database: AssessmentDatabase = db, kiosk_mode: Optional[bool] = None):
        self.root = root
        self.db = database
        self.kiosk_mode = is_kiosk_mode_enabled() if kiosk_mode is None else bool(kiosk_mode)
        self._allow_kiosk_exit = False
        self._kiosk_fullscreen_active = False
        self.root.withdraw()
        self.root.title(APP_NAME)
        self.root.configure(bg="#ffffff")
        self.root.option_add("*tearOff", False)
        try:
            self.root.iconbitmap("icon.ico")
        except Exception:
            pass

        self.profile = DEFAULT_MAT_PROFILE
        self.device_manager = DeviceManager(profile=self.profile)
        self._connection_worker: Optional[DeviceConnectionWorker] = None
        self._connection_request = 0
        self.device_connection_state = "idle"
        self.device_connection_error: Optional[str] = None
        self.serial_interface = None
        self.data_processor = DataProcessor(self.profile.array_rows, self.profile.array_cols, profile=self.profile)
        self.visualizer: Optional[HeatmapVisualizer] = None
        self._visualizer_initialized = False

        self.current_patient: Optional[Dict[str, Any]] = None
        self.current_session: Optional[Dict[str, Any]] = None
        self.detection_in_progress = False
        self._active_detection_wizard = None
        self._analysis_cancel: Optional[threading.Event] = None

        self.is_running = False
        self.data_rate = 0.0
        self.last_frame_count = 0
        self.last_time = time.time()
        self._ui_loop_after_id = None
        self._hotplug_after_id = None
        self._kiosk_hotkey_after_id = None
        self._kiosk_exit_latch = False
        self._kiosk_toggle_latch = False
        self._kiosk_confirming_exit = False
        self._auto_discovering = False
        self._in_device_config_dialog = False
        self._last_failed_ports: Dict[str, float] = {}
        self._pending_update_result = None

        cleanup_old_update_artifacts()
        self.setup_ui()
        self.root.after(80, self._stage1_show_window)
        self.root.after_idle(self._lazy_init_visualizer)
        self.root.after(3000, self._background_check_update)

    def _setup_styles(self):
        """严格沿用原有医院蓝白 TTK 样式定义。"""
        style = ttk.Style()
        style.theme_use("clam")
        style.configure("Hospital.TLabelframe", background="#ffffff", foreground="#2c3e50", borderwidth=1, relief="solid")
        style.configure("Hospital.TLabelframe.Label", background="#ffffff", foreground="#1976d2",
                        font=("Microsoft YaHei UI", 11, "bold"))
        style.configure("Hospital.TFrame", background="#ffffff")
        style.configure("Hospital.TLabel", background="#ffffff", foreground="#37474f", font=("Microsoft YaHei UI", 10))
        style.configure("Hospital.TButton", background="#f8f9fa", foreground="#2c3e50", borderwidth=1,
                        focuscolor="none", font=("Microsoft YaHei UI", 9))
        style.map("Hospital.TButton", background=[("active", "#e3f2fd"), ("pressed", "#bbdefb")])
        style.configure("Success.TButton", background="#28a745", foreground="white", borderwidth=2,
                        focuscolor="none", font=("Microsoft YaHei UI", 10, "bold"))
        style.map("Success.TButton", background=[("active", "#218838"), ("pressed", "#1e7e34")])
        style.configure("TRadiobutton", background="#ffffff", foreground="#2c3e50", font=("Microsoft YaHei UI", 9))
        style.map("TRadiobutton", background=[("active", "#f1f8ff")])
        style.configure("TCheckbutton", background="#ffffff", foreground="#2c3e50", font=("Microsoft YaHei UI", 9))
        style.map("TCheckbutton", background=[("active", "#f1f8ff")])

    def create_menubar(self):
        menubar = tk.Menu(self.root)
        self.root.config(menu=menubar)

        patient_menu = tk.Menu(menubar, tearoff=0)
        menubar.add_cascade(label="患者管理", menu=patient_menu)
        patient_menu.add_command(label="👥 患者档案管理", command=self.show_patient_manager)
        patient_menu.add_command(label="✅ 选择检测患者", command=self.select_patient_for_detection)

        detect_menu = tk.Menu(menubar, tearoff=0)
        menubar.add_cascade(label="检测与报告", menu=detect_menu)
        detect_menu.add_command(label="🚀 开始/恢复 V2.0 评估", command=self.start_detection_process)
        detect_menu.add_command(label="📊 生成双标准 PDF 报告", command=self.generate_report_for_patient)
        detect_menu.add_separator()
        detect_menu.add_command(label="⚙️ 协议参数与参考值设置...", command=self.show_assessment_settings)
        detect_menu.add_command(label="📁 报告存储目录设置...", command=self.show_report_storage_dialog)
        detect_menu.add_command(label="📂 打开报告存储目录", command=self.open_reports_folder)
        detect_menu.add_separator()
        detect_menu.add_command(label="📅 今日评估记录", command=self.show_today_sessions)

        dev_menu = tk.Menu(menubar, tearoff=0)
        menubar.add_cascade(label="传感垫设置", menu=dev_menu)
        dev_menu.add_command(label="⚙️ 传感垫连接配置", command=self.show_device_config)
        dev_menu.add_command(label="🔌 重新连接传感垫", command=lambda: self.auto_connect_device(force=True))
        dev_menu.add_separator()
        dev_menu.add_command(label="📷 保存当前热力图快照", command=self.save_snapshot)

        help_menu = tk.Menu(menubar, tearoff=0)
        menubar.add_cascade(label="帮助", menu=help_menu)
        help_menu.add_command(label="💾 数据库安全备份", command=self.backup_database_dialog)
        help_menu.add_command(label="🧹 清理临时缓存文件", command=self.cleanup_temp_cache)
        help_menu.add_separator()
        help_menu.add_command(label="📋 V2.0 精简评估流程说明", command=self.show_protocol_help)
        help_menu.add_command(label="ℹ️ 关于系统", command=self.show_about_dialog)
        if self.kiosk_mode:
            help_menu.add_separator()
            help_menu.add_command(label="🖥️ 切换全屏 / 窗口模式 (Ctrl+Shift+W)", command=self._admin_toggle_fullscreen)
            help_menu.add_command(label="🔓 退出系统 (Ctrl+Shift+Q)", command=self._admin_request_exit)

    def setup_ui(self):
        self.create_menubar()
        if not hasattr(self.__class__, "_styles_configured"):
            self._setup_styles()
            self.__class__._styles_configured = True

        sw = self.root.winfo_screenwidth()
        pad_main = 10 if sw <= 1366 else 15
        main_frame = ttk.Frame(self.root, style="Hospital.TFrame")
        main_frame.pack(fill=tk.BOTH, expand=True, padx=pad_main, pady=pad_main)

        # 顶部控制面板（保持医院风格，小屏自动收紧间距适配 1280×720 / 1366×768 ~ 4K）
        control_frame = ttk.LabelFrame(main_frame, text="🎛️ 控制面板", padding=8 if sw <= 1366 else 12, style="Hospital.TLabelframe")
        control_frame.pack(fill=tk.X, pady=(0, 10 if sw <= 1366 else 14))

        ttk.Label(control_frame, text="传感垫:", style="Hospital.TLabel").grid(row=0, column=0, padx=(0, 5))
        self.mat_status_label = tk.Label(
            control_frame, text="足底压力传感垫 (未配置)", bg="#ffffff", fg="#dc3545",
            font=("Microsoft YaHei UI", 9 if sw <= 1366 else 10, "bold"),
        )
        self.mat_status_label.grid(row=0, column=1, padx=(0, 10))

        ttk.Button(control_frame, text="⚙️ 设备配置", command=self.show_device_config,
                   style="Hospital.TButton").grid(row=0, column=2, padx=(0, 10))

        self.port_info_label = tk.Label(control_frame, text="端口: 未连接", bg="#ffffff", fg="#6c757d",
                                        font=("Microsoft YaHei UI", 9))
        self.port_info_label.grid(row=0, column=3, padx=(0, 12))

        self.start_detection_btn = ttk.Button(
            control_frame, text="🚀 快速检测", command=self.start_detection_process, style="Success.TButton"
        )
        self.start_detection_btn.grid(row=0, column=4, padx=(0, 8))

        self.generate_report_btn = ttk.Button(
            control_frame, text="📄 生成 PDF 报告", command=self.generate_report_for_patient, style="Hospital.TButton"
        )
        self.generate_report_btn.grid(row=0, column=5, padx=(0, 8))

        ttk.Button(control_frame, text="👥 患者档案", command=self.select_patient_for_detection,
                   style="Hospital.TButton").grid(row=0, column=6, padx=(0, 8))

        right_ctrl = ttk.Frame(control_frame, style="Hospital.TFrame")
        right_ctrl.grid(row=0, column=9, sticky="e", padx=(0, 4))
        control_frame.columnconfigure(9, weight=1)

        self.status_label = tk.Label(
            right_ctrl, text="⚙️ 未选择患者", foreground="#ff6b35", bg="#ffffff",
            font=("Microsoft YaHei UI", 9 if sw <= 1366 else 10, "bold"),
        )
        self.status_label.pack(side="right")

        # 发现远程更高版本时自动浮现的升级提醒按钮（默认隐藏不占空间）
        self.update_badge_btn = tk.Button(
            right_ctrl, text="", command=self.show_update_dialog,
            bg="#e8f5e9", fg="#1b5e20", activebackground="#c8e6c9", activeforeground="#1b5e20",
            font=("Microsoft YaHei UI", 9, "bold"), relief="solid", bd=1, padx=8, pady=2, cursor="hand2",
        )

        # 中部左右分栏（响应式宽比：小屏自动压缩右栏宽度，确保左侧 1650×900 热力图始终宽大清晰）
        content_frame = ttk.Frame(main_frame, style="Hospital.TFrame")
        content_frame.pack(fill=tk.BOTH, expand=True)
        content_frame.columnconfigure(0, weight=3, minsize=520)
        content_frame.columnconfigure(1, weight=1, minsize=310 if sw <= 1366 else 380)
        content_frame.rowconfigure(0, weight=1)

        self.plot_frame = ttk.LabelFrame(
            content_frame, text="足底压力实时热力图 (1650×900mm)",
            padding=8 if sw <= 1366 else 12, style="Hospital.TLabelframe",
        )
        self.plot_frame.grid(row=0, column=0, sticky="nsew", padx=(0, 10 if sw <= 1366 else 14))

        right_panel = ttk.Frame(content_frame, style="Hospital.TFrame")
        right_panel.grid(row=0, column=1, sticky="nsew")

        # 实时统计卡片
        stats_frame = ttk.LabelFrame(right_panel, text="实时统计", padding=8 if sw <= 1366 else 12, style="Hospital.TLabelframe")
        stats_frame.pack(fill=tk.X, pady=(0, 10 if sw <= 1366 else 14))

        self.stats_labels: Dict[str, tk.Label] = {}
        stats_items = [
            ("压力峰值:", "max_value"),
            ("足底总负荷:", "sum_value"),
            ("左/右负重:", "lr_ratio"),
            ("有效接触点:", "nonzero_count"),
        ]
        for idx, (label_txt, key) in enumerate(stats_items):
            r, c = idx // 2, (idx % 2) * 2
            tk.Label(stats_frame, text=label_txt, bg="#ffffff", fg="#495057",
                     font=("Microsoft YaHei UI", 9 if sw <= 1366 else 10)).grid(row=r, column=c, sticky="e", padx=(0, 4), pady=3)
            val_lbl = tk.Label(stats_frame, text="0", font=("Consolas", 10 if sw <= 1366 else 11, "bold"), bg="#ffffff", fg="#1976d2")
            val_lbl.grid(row=r, column=c + 1, sticky="w", padx=(0, 12), pady=3)
            self.stats_labels[key] = val_lbl

        # 评估与分析日志区（保持淡蓝底，弹性列宽适配不同屏幕）
        log_frame = ttk.LabelFrame(right_panel, text="评估与分析日志", padding=(8, 5, 8, 6), style="Hospital.TLabelframe")
        log_frame.pack(fill=tk.BOTH, expand=True)

        log_top = ttk.Frame(log_frame, style="Hospital.TFrame")
        log_top.pack(fill=tk.X, pady=(0, 5))
        ttk.Label(log_top, text="本地分析引擎：就绪", style="Hospital.TLabel").pack(side=tk.LEFT)
        ttk.Button(log_top, text="🗑️ 清除日志", command=self.clear_log, style="Hospital.TButton").pack(side=tk.RIGHT)

        self.ai_log_text = scrolledtext.ScrolledText(
            log_frame, width=36, font=("Consolas", 9),
            bg="#f8f9ff", fg="#2c3e50", borderwidth=1, relief="solid",
        )
        self.ai_log_text.pack(fill=tk.BOTH, expand=True)

        # 底部状态栏
        status_frame = ttk.Frame(main_frame, style="Hospital.TFrame")
        status_frame.pack(fill=tk.X, pady=(12, 0))
        status_bg = tk.Frame(status_frame, bg="#ffffff", height=32)
        status_bg.pack(fill=tk.X)

        self.frame_count_label = tk.Label(status_bg, text="📦 接收帧数: 0", bg="#ffffff", fg="#495057",
                                          font=("Microsoft YaHei UI", 9))
        self.frame_count_label.pack(side=tk.LEFT, padx=(10, 0), pady=6)

        self.status_bar = tk.Label(status_bg, text="🔄 正在启动系统...", bg="#ffffff", fg="#1976d2",
                                   font=("Microsoft YaHei UI", 9, "bold"))
        self.status_bar.pack(side=tk.LEFT, padx=(25, 0), pady=6)

        self.data_rate_label = tk.Label(status_bg, text="📈 数据速率: 0 帧/秒", bg="#ffffff", fg="#495057",
                                        font=("Microsoft YaHei UI", 9))
        self.data_rate_label.pack(side=tk.RIGHT, padx=(0, 10), pady=6)

    def _lazy_init_visualizer(self):
        if not self._visualizer_initialized:
            rot = self.device_manager.get_rotation_deg()
            self.visualizer = HeatmapVisualizer(
                self.plot_frame, self.profile.array_rows, self.profile.array_cols,
                profile=self.profile, rotation_deg=rot,
            )
            self.visualizer.set_connection_state(self.is_running)
            self._visualizer_initialized = True

    def _stage1_show_window(self):
        self.root.deiconify()
        if self.kiosk_mode:
            self._apply_strict_kiosk_mode()
        else:
            setup_fullscreen(self.root, APP_NAME)
        self.add_log(f"{APP_NAME} {APP_PROTOCOL} 已启动（足底压力动作评估 + 7 维度 100 分 + 双标准 PDF 报告）")
        if self.kiosk_mode:
            self.add_log("严格专机全屏模式已启用（退出：Ctrl+Shift+Q / Ctrl+Shift+F12 或【帮助 → 退出系统】；切换窗口：Ctrl+Shift+W / F11）")
        self.root.after(200, self._load_initial_device_config)

    def _apply_strict_kiosk_mode(self):
        """启用严格专机全屏独占模式：无边框覆盖任务栏、屏蔽常规关闭与 Alt+F4，仅管理员快捷键或菜单确认可退出。"""
        sw = self.root.winfo_screenwidth()
        sh = self.root.winfo_screenheight()
        self.root.title(APP_NAME)
        self.root.geometry(f"{sw}x{sh}+0+0")
        self.root.attributes("-fullscreen", True)
        self.root.lift()
        try:
            self.root.focus_force()
        except Exception:
            pass
        self._kiosk_fullscreen_active = True
        WindowManager._real_available_width = sw
        WindowManager._real_available_height = sh

        # 拦截 Alt+F4，防止患者或访客误操作关闭返回桌面
        self.root.bind("<Alt-F4>", self._block_kiosk_alt_f4)
        # 统一通过原始 keycode + 修饰位掩码监听快捷键（免疫 NumLock / CapsLock / 中文输入法干扰）
        self.root.bind_all("<KeyPress>", self._on_kiosk_keypress, add="+")
        # 同时启用 Windows 底层硬件按键轮询兜底（免疫子控件失焦或输入法吞键）
        self._schedule_kiosk_hotkey_poll()

    def _on_kiosk_keypress(self, event):
        if not self.kiosk_mode:
            return None
        state = int(getattr(event, "state", 0) or 0)
        keycode = int(getattr(event, "keycode", 0) or 0)
        keysym = str(getattr(event, "keysym", "") or "").lower()
        ctrl = bool(state & 0x0004)
        shift = bool(state & 0x0001)
        if not (ctrl and shift):
            return None
        # Ctrl+Shift+Q (81) 或 Ctrl+Shift+F12 (123) -> 管理员退出
        if keycode in (81, 123) or keysym in ("q", "f12"):
            return self._admin_request_exit()
        # Ctrl+Shift+W (87) 或 Ctrl+Shift+F11 (122) -> 切换全屏/窗口维护模式
        if keycode in (87, 122) or keysym in ("w", "f11"):
            return self._admin_toggle_fullscreen()
        return None

    def _schedule_kiosk_hotkey_poll(self):
        if not self.kiosk_mode or os.name != "nt":
            return
        if self._kiosk_hotkey_after_id is not None:
            try:
                self.root.after_cancel(self._kiosk_hotkey_after_id)
            except Exception:
                pass
        if self.root.winfo_exists():
            self._kiosk_hotkey_after_id = self.root.after(100, self._poll_win32_kiosk_hotkeys)

    def _poll_win32_kiosk_hotkeys(self):
        self._kiosk_hotkey_after_id = None
        if not self.kiosk_mode or not self.root.winfo_exists():
            return
        try:
            import ctypes
            user32 = ctypes.windll.user32
            user32.GetAsyncKeyState.restype = ctypes.c_short
            # 仅当本进程窗口位于前台时响应，避免窗口维护模式下误干扰其他应用
            fg_hwnd = user32.GetForegroundWindow()
            fg_pid = ctypes.c_ulong(0)
            if fg_hwnd:
                user32.GetWindowThreadProcessId(fg_hwnd, ctypes.byref(fg_pid))
            if fg_pid.value == os.getpid():
                ctrl = bool(user32.GetAsyncKeyState(0x11) & 0x8000)
                shift = bool(user32.GetAsyncKeyState(0x10) & 0x8000)
                exit_pressed = ctrl and shift and (
                    bool(user32.GetAsyncKeyState(0x7B) & 0x8000)  # VK_F12
                    or bool(user32.GetAsyncKeyState(0x51) & 0x8000)  # VK_Q
                )
                toggle_pressed = ctrl and shift and (
                    bool(user32.GetAsyncKeyState(0x7A) & 0x8000)  # VK_F11
                    or bool(user32.GetAsyncKeyState(0x57) & 0x8000)  # VK_W
                )
                if exit_pressed and not self._kiosk_exit_latch:
                    self._kiosk_exit_latch = True
                    self._admin_request_exit()
                elif not exit_pressed:
                    self._kiosk_exit_latch = False

                if toggle_pressed and not self._kiosk_toggle_latch:
                    self._kiosk_toggle_latch = True
                    self._admin_toggle_fullscreen()
                elif not toggle_pressed:
                    self._kiosk_toggle_latch = False
            else:
                self._kiosk_exit_latch = False
                self._kiosk_toggle_latch = False
        except Exception:
            pass
        finally:
            if self.root.winfo_exists():
                self._schedule_kiosk_hotkey_poll()

    def _block_kiosk_alt_f4(self, _event=None):
        if self.kiosk_mode and not self._allow_kiosk_exit:
            return "break"
        return None

    def _admin_toggle_fullscreen(self, _event=None):
        if not self.kiosk_mode:
            return
        self._kiosk_fullscreen_active = not self._kiosk_fullscreen_active
        self.root.attributes("-fullscreen", self._kiosk_fullscreen_active)
        if not self._kiosk_fullscreen_active:
            try:
                self.root.state("zoomed")
            except Exception:
                pass
            self.add_log("管理员已临时切换为窗口维护模式（再按 Ctrl+Shift+W / F11 恢复全屏独占）")
        else:
            self.add_log("已恢复严格专机全屏独占模式")
        return "break"

    def _admin_request_exit(self, _event=None):
        if not self.root.winfo_exists() or self._kiosk_confirming_exit:
            return "break"
        self._kiosk_confirming_exit = True
        try:
            if messagebox.askyesno(
                "管理员退出确认",
                f"确定退出专机全屏模式并关闭{APP_NAME}吗？",
                parent=self.root,
            ):
                self._allow_kiosk_exit = True
                self.on_closing(force=True)
        finally:
            self._kiosk_confirming_exit = False
        return "break"

    def _load_initial_device_config(self):
        configs = read_device_config(database=self.db)
        if configs:
            self._apply_device_config(configs)
        else:
            self.status_bar.config(text="🔍 正在自动识别足底压力传感垫...")
            self.add_log("首次启动，正在自动扫描 COM 端口识别传感垫...")
            self._trigger_auto_discover(reason="启动自动识别")
        self._schedule_hotplug_watch()

    def _schedule_hotplug_watch(self):
        if self._hotplug_after_id is not None:
            try:
                self.root.after_cancel(self._hotplug_after_id)
            except Exception:
                pass
        if self.root.winfo_exists():
            self._hotplug_after_id = self.root.after(2500, self._hotplug_check)

    def _hotplug_check(self):
        self._hotplug_after_id = None
        if not self.root.winfo_exists():
            return
        try:
            # 检测真机运行中意外拔出
            if self.is_running and self.serial_interface and not self.serial_interface.is_connected():
                self.is_running = False
                self.device_connection_state = "disconnected"
                if self.visualizer:
                    self.visualizer.set_connection_state(False)
                self.mat_status_label.config(text="足底压力传感垫 (已断开)", fg="#dc3545")
                self.status_bar.config(text="⚠️ 传感垫已断开，正在等待重新插拔...")
                self.add_log("检测到传感垫连接已断开，重新插入后将自动重连。")

            # 未连接时，后台自动扫描插上的传感垫
            if (
                not self.is_running
                and not self._auto_discovering
                and not self._in_device_config_dialog
                and self.device_connection_state != "connecting"
            ):
                self._trigger_auto_discover(reason="热插拔自动识别")
        finally:
            self._schedule_hotplug_watch()

    def _trigger_auto_discover(self, reason: str = "自动识别"):
        if self._auto_discovering:
            return
        self._auto_discovering = True
        saved_rot = self.device_manager.get_rotation_deg()
        done = threading.Event()
        holder: Dict[str, Optional[str]] = {"found": None}

        def _scan():
            try:
                now = time.monotonic()
                # 冷却 8 秒内刚连接失败的端口，避免死循环频繁开闭无效口
                skip = [p for p, ts in list(self._last_failed_ports.items()) if now - ts < 8.0]
                holder["found"] = auto_discover_mat_port(profile=self.profile, skip_ports=skip)
            finally:
                done.set()

        def _poll_discover():
            if not self.root.winfo_exists():
                self._auto_discovering = False
                return
            if not done.is_set():
                self.root.after(80, _poll_discover)
                return
            self._auto_discovering = False
            if self.is_running or self._in_device_config_dialog:
                return
            found = holder["found"]
            if found:
                self.db.save_mat_config(
                    port=found, rotation_deg=saved_rot,
                    spec_id=self.profile.spec_id, is_simulated=False,
                )
                self.add_log(f"{reason}成功：发现足底压力传感垫 ({found})，正在自动连接...")
                self._apply_device_config(read_device_config(database=self.db))
            elif not self.device_manager.get_current_device_info():
                self.status_bar.config(text="⚠️ 未检测到传感垫（插上 USB 后将自动识别连接，也可在【设备配置】中手动选择 COM 口）")

        threading.Thread(target=_scan, name="mat-auto-discover", daemon=True).start()
        self.root.after(80, _poll_discover)

    def _format_mat_badge(self, mode_tag: str, rot: int) -> str:
        suffix = " · 翻转180°" if (rot % 360) == 180 else ""
        return f"足底压力传感垫 ({mode_tag}{suffix})"

    def _apply_device_config(self, configs: Dict[str, Any]):
        self.device_manager.setup_devices(configs)
        info = self.device_manager.get_current_device_info()
        if not info:
            return
        rot = 180 if (int(info.get("rotation_deg", 0)) % 360) == 180 else 0
        info["rotation_deg"] = rot
        self.profile = get_mat_profile(info.get("spec_id"))
        self.data_processor.set_profile(self.profile, rotation_deg=rot)
        if self.visualizer:
            self.visualizer.set_rotation(rot)
        mode_tag = str(info.get("port") or "未选口")
        self.mat_status_label.config(text=self._format_mat_badge(mode_tag, rot), fg="#1976d2")
        self.port_info_label.config(text=f"端口: {mode_tag}")
        self.auto_connect_device(force=True)

    def apply_mat_rotation(self, new_rotation_deg: int):
        """更新传感垫 0°/180° 翻转状态并同步至热力图、数据处理器与数据库（始终保持 1650×900 横向矩形）。"""
        rot = 180 if (int(new_rotation_deg) % 360) == 180 else 0
        self.device_manager.set_rotation_deg(rot)
        self.data_processor.set_rotation(rot)
        if self.visualizer:
            self.visualizer.set_rotation(rot)
        info = self.device_manager.get_current_device_info()
        if info:
            self.db.save_mat_config(
                port=info.get("port"),
                rotation_deg=rot,
                spec_id=info.get("spec_id", DEFAULT_MAT_PROFILE.spec_id),
                is_simulated=False,
            )
            mode_tag = str(info.get("port") or "未选口")
            self.mat_status_label.config(
                text=self._format_mat_badge(mode_tag, rot),
                fg="#28a745" if self.is_running else "#1976d2",
            )
        self.add_log("传感垫方向已切换为：" + ("翻转 180°（横向 1650×900）" if rot == 180 else "正常方向（横向 1650×900）"))

    def flip_mat_180(self):
        cur = 180 if (self.device_manager.get_rotation_deg() % 360) == 180 else 0
        self.apply_mat_rotation(0 if cur == 180 else 180)

    def rotate_mat_90(self):
        self.flip_mat_180()

    def show_device_config(self):
        used = []
        if self.serial_interface and self.serial_interface.is_connected():
            p = self.serial_interface.get_current_port()
            if p:
                used.append(p)
        self._in_device_config_dialog = True
        try:
            dlg = DeviceConfigDialog(self.root, skip_port_detection=used, db=self.db)
            cfg = dlg.show_dialog()
        finally:
            self._in_device_config_dialog = False
        if cfg:
            self._last_failed_ports.clear()
            self._apply_device_config(cfg)

    def auto_connect_device(self, force: bool = False):
        info = self.device_manager.get_current_device_info()
        iface = self.device_manager.get_current_serial_interface()
        if not info or not iface:
            return
        if self._connection_worker is None:
            self._connection_worker = DeviceConnectionWorker()
        self.device_connection_state = "connecting"
        self.device_connection_error = None
        self.status_bar.config(text=f"🔌 正在连接传感垫 ({info.get('port')})...")
        ticket = self._connection_worker.request(iface, info.get("ports") or [info.get("port")], force=force)
        self._connection_request = ticket
        self.root.after(80, lambda: self._poll_connection(ticket))

    def _poll_connection(self, ticket: int):
        if ticket != self._connection_request or not self._connection_worker:
            return
        res = self._connection_worker.take_result(ticket)
        if res is None:
            self.root.after(80, lambda: self._poll_connection(ticket))
            return
        _, active, error = res
        info = self.device_manager.get_current_device_info() or {}
        mode_tag = str(info.get("port") or "")
        rot = int(info.get("rotation_deg", self.profile.default_rotation_deg)) % 360
        if error or active is None:
            self.serial_interface = None
            self.is_running = False
            self.device_connection_state = "failed"
            self.device_connection_error = error or "连接失败"
            if self.visualizer:
                self.visualizer.set_connection_state(False)
            if info.get("port"):
                self._last_failed_ports[info["port"]] = time.monotonic()
            self.mat_status_label.config(text="足底压力传感垫 (未连接)", fg="#dc3545")
            self.status_bar.config(text=f"❌ 传感垫连接失败：{self.device_connection_error}（将自动搜索可用端口）")
            self.add_log(f"传感垫连接失败：{self.device_connection_error}")
            # 若原配置 COM 口失效（如换了 USB 口导致 COM 号变化），立刻自动搜索其他端口
            self._trigger_auto_discover(reason="端口失效自动重寻")
            return

        self.serial_interface = active
        self.is_running = True
        self.device_connection_state = "connected"
        self.device_connection_error = None
        if self.visualizer:
            self.visualizer.set_connection_state(True)
        self.mat_status_label.config(text=self._format_mat_badge(mode_tag, rot), fg="#28a745")
        self.status_bar.config(text=f"✅ 传感垫已连接（{mode_tag}，45 Hz）")
        orient_desc = "翻转 180°" if (rot % 360) == 180 else "横向 1650×900 正常方向"
        self.add_log(f"传感垫已成功连接：{mode_tag}（{orient_desc}）")
        self._start_preview_loop()

    def _start_preview_loop(self):
        if self._ui_loop_after_id is not None:
            return
        self._preview_tick()

    def _safe_grab_current_path(self) -> str:
        """直接通过 Tcl 查询当前 grab 窗口路径，彻底避免 ttk.Combobox 下拉框（popdown）触发 KeyError: 'popdown'。"""
        try:
            return str(self.root.tk.call("grab", "current", self.root._w) or "")
        except Exception:
            return ""

    def _preview_tick(self):
        self._ui_loop_after_id = None
        if not self.root.winfo_exists():
            return
        wiz = self._active_detection_wizard
        try:
            wiz_alive = bool(wiz is not None and getattr(wiz, "dialog", None) and wiz.dialog.winfo_exists())
            wiz_path = str(wiz.dialog) if wiz_alive else ""
        except tk.TclError:
            wiz_alive = False
            wiz_path = ""
        if self.is_running and self.serial_interface and self.serial_interface.is_connected():
            frames = self.serial_interface.get_multiple_data(max_count=16)
            grab_path = self._safe_grab_current_path()
            wiz_owns_grab = (not grab_path) or (wiz_path and (grab_path == wiz_path or grab_path.startswith(wiz_path + ".")))
            if frames:
                if wiz_alive and wiz_owns_grab:
                    # 检测向导处于前台时，将最新帧直接推送给向导内嵌的高速实时热力图（~1.5ms/帧）
                    latest = frames[-1]
                    processed = self.data_processor.process_frame_data(latest, enable_jq_transform=True)
                    if "error" not in processed:
                        try:
                            wiz.update_live_heatmap(processed["matrix_2d"], processed["statistics"])
                        except tk.TclError:
                            pass
                elif not grab_path:
                    # 仅在无模态弹窗或下拉框占用 grab 时重绘主界面 Matplotlib 热力图，避免抢占弹窗响应
                    latest = frames[-1]
                    processed = self.data_processor.process_frame_data(latest, enable_jq_transform=True)
                    if "error" not in processed:
                        mat = processed["matrix_2d"]
                        stats = processed["statistics"]
                        if self.visualizer:
                            self.visualizer.update_data(mat, stats)
                        self.stats_labels["max_value"].config(text=str(stats["max_value"]))
                        self.stats_labels["sum_value"].config(text=str(stats["sum_value"]))
                        self.stats_labels["lr_ratio"].config(text=f"{stats['left_ratio']:.0f}% / {stats['right_ratio']:.0f}%")
                        self.stats_labels["nonzero_count"].config(text=str(stats["nonzero_count"]))

            now = time.time()
            dt = now - self.last_time
            if dt >= 1.0:
                cnt = self.serial_interface.get_frame_count()
                self.data_rate = (cnt - self.last_frame_count) / dt
                self.last_frame_count = cnt
                self.last_time = now
                self.frame_count_label.config(text=f"📦 接收帧数: {cnt}")
                self.data_rate_label.config(text=f"📈 数据速率: {self.data_rate:.1f} 帧/秒")
        elif wiz_alive:
            try:
                wiz.update_live_heatmap(None, None)
            except tk.TclError:
                pass

        if self.root.winfo_exists():
            self._ui_loop_after_id = self.root.after(55, self._preview_tick)

    # ==================== 患者与 V2.0 检测流程 ====================
    def show_patient_manager(self):
        dlg = PatientManagerDialog(self.root, title="患者档案管理", select_mode=False, database=self.db)
        if dlg.selected_patient:
            self.current_patient = dlg.selected_patient
            self.update_patient_status()

    def select_patient_for_detection(self) -> bool:
        dlg = PatientManagerDialog(self.root, title="选择检测患者", select_mode=True, database=self.db)
        if dlg.selected_patient:
            self.current_patient = dlg.selected_patient
            self.update_patient_status()
            return True
        return False

    def update_patient_status(self):
        if not self.current_patient:
            self.status_label.config(text="⚙️ 未选择患者", fg="#ff6b35")
            return
        completed = self.db.get_patient_completed_sessions(self.current_patient["id"])
        visit_txt = f"已评 {len(completed)} 次" if completed else "首次建档"
        pop_lbl = get_population_label(self.current_patient.get("population_type"))
        self.status_label.config(
            text=f"👤 {self.current_patient['name']}（{self.current_patient['gender']}，{self.current_patient['age']}岁 · {pop_lbl} · {visit_txt}）",
            fg="#1976d2",
        )

    def show_assessment_settings(self):
        dlg = AssessmentSettingsDialog(self.root)
        if dlg.saved:
            self.add_log("已更新 V2.0 参考值与分型协议参数配置")

    def start_detection_process(self):
        if not self.current_patient:
            if not self.select_patient_for_detection():
                return

        if not self.device_manager.get_current_device_info():
            if messagebox.askyesno("未配置传感垫", "尚未配置足底压力传感垫，是否现在打开配置窗口？"):
                self.show_device_config()
            if not self.device_manager.get_current_device_info():
                return

        # 检查是否有未完成/中断会话可供恢复
        all_sessions = self.db.get_patient_sessions(self.current_patient["id"])
        resumable = [s for s in all_sessions if s["status"] in ("pending", "in_progress", "interrupted")]
        session = None
        if resumable:
            latest = resumable[0]
            choice = messagebox.askyesnocancel(
                "检测到未完成评估",
                f"患者 {self.current_patient['name']} 存在未完成的评估记录（{latest['session_name']}）。\n\n"
                "【是】继续恢复该次评估；\n【否】开启一次全新的评估；\n【取消】返回主界面。",
            )
            if choice is None:
                return
            if choice:
                session = latest

        if session is None:
            confirm_dlg = PreAssessmentConfirmDialog(self.root, self.current_patient)
            if not confirm_dlg.result:
                return
            sid = self.db.create_assessment_session(
                self.current_patient["id"],
                mat_spec_id=self.profile.spec_id,
                mat_rotation_deg=self.device_manager.get_rotation_deg(),
                sls_applicable=confirm_dlg.result.get("sls_applicable"),
                operator_name=confirm_dlg.result.get("operator_name"),
                department=confirm_dlg.result.get("department") or "康复医学科",
            )
            session = self.db.get_session_by_id(sid)
            self.add_log(f"创建新评估会话：{session['session_name']}（{get_population_label(session.get('population_type'))}）")

        self.current_session = session
        self.detection_in_progress = True
        self.start_detection_btn.config(state="disabled")
        try:
            wizard = DetectionWizardDialog(self, self.current_patient, session, database=self.db)
        except Exception as exc:
            self.add_log(f"打开检测向导异常：{exc}")
            messagebox.showerror("无法打开检测向导", f"初始化检测向导失败：\n{exc}")
            return
        finally:
            self.detection_in_progress = False
            self._active_detection_wizard = None
            self.start_detection_btn.config(state="normal")
            self.update_patient_status()

        refreshed = self.db.get_session_by_id(session["id"])
        if refreshed and refreshed["status"] in ("completed", "aborted"):
            self.add_log(f"评估完成：{refreshed['session_name']}，准备生成双标准 PDF 报告。")
            if messagebox.askyesno("评估已完成", f"患者 {self.current_patient['name']} 的评估已完成！\n\n是否立即生成双标准 A4 PDF 报告？"):
                self.generate_report_for_session_interactive(self.current_patient, refreshed["id"])

    # ==================== 双标准 PDF 报告生成 ====================
    def generate_report_for_patient(self):
        if not self.current_patient:
            if not self.select_patient_for_detection():
                return
        sessions = self.db.get_patient_completed_sessions(self.current_patient["id"], ascending=False)
        if not sessions:
            messagebox.showinfo("暂无已完成评估", f"患者 {self.current_patient['name']} 尚无已完成的评估记录。")
            return
        dlg = ReportBaselineDialog(self.root, self.current_patient, sessions, database=self.db)
        if dlg.result:
            self._run_pdf_report_worker(
                session_id=dlg.result["session_id"],
                compared_session_id=dlg.result["compared_session_id"],
                compared_label=dlg.result["compared_label"],
                use_default_comparison=dlg.result["use_default_comparison"],
                output_dir=dlg.result.get("output_dir"),
            )

    def generate_report_for_session_interactive(self, patient: Dict[str, Any], session_id: int):
        """评估刚结束时调用：若已有历史记录则弹出对比基准选择（默认上次），否则直接首次建档出 PDF。"""
        prior = self.db.get_comparable_history_sessions(patient["id"], session_id)
        if not prior:
            self._run_pdf_report_worker(session_id=session_id, compared_session_id=None, use_default_comparison=False)
            return
        sessions = self.db.get_patient_completed_sessions(patient["id"], ascending=False)
        dlg = ReportBaselineDialog(self.root, patient, sessions, database=self.db)
        if dlg.result:
            self._run_pdf_report_worker(
                session_id=dlg.result["session_id"],
                compared_session_id=dlg.result["compared_session_id"],
                compared_label=dlg.result["compared_label"],
                use_default_comparison=dlg.result["use_default_comparison"],
                output_dir=dlg.result.get("output_dir"),
            )

    def _run_pdf_report_worker(
        self,
        session_id: int,
        compared_session_id: Optional[int] = None,
        compared_label: Optional[str] = None,
        use_default_comparison: bool = True,
        output_dir: Optional[str] = None,
    ):
        resolved_out_dir = output_dir or str(get_reports_storage_dir())
        cancel = threading.Event()
        self._analysis_cancel = cancel

        prog_dlg = WindowManager.create_managed_window(self.root, WindowLevel.DIALOG, "正在生成 PDF 评估报告", (460, 185))
        prog_dlg.grab_set()
        prog_dlg.transient(self.root)
        pf = ttk.Frame(prog_dlg, padding=18)
        pf.pack(fill="both", expand=True)

        msg_label = ttk.Label(pf, text="正在准备分析...", font=("Microsoft YaHei UI", 10, "bold"))
        msg_label.pack(anchor="w", pady=(0, 10))
        bar = ttk.Progressbar(pf, mode="determinate", maximum=100)
        bar.pack(fill="x", pady=(0, 14))
        ttk.Button(pf, text="取消", command=cancel.set).pack(side="right")

        state: Dict[str, Any] = {"done": False, "error": None, "data": None, "pdf": None, "msg": "正在初始化...", "pct": 5}
        lock = threading.Lock()

        def on_progress(text, pct):
            with lock:
                state["msg"] = text
                if pct is not None:
                    state["pct"] = pct

        def worker():
            try:
                data, pdf_path = run_local_session_analysis(
                    db=self.db,
                    session_id=session_id,
                    compared_session_id=compared_session_id,
                    compared_label=compared_label,
                    use_default_comparison=use_default_comparison,
                    cancel=cancel,
                    progress=on_progress,
                    output_dir=resolved_out_dir,
                )
                with lock:
                    state["data"] = data
                    state["pdf"] = pdf_path
            except Exception as exc:
                with lock:
                    state["error"] = str(exc)
            finally:
                with lock:
                    state["done"] = True

        threading.Thread(target=worker, daemon=True).start()

        def _poll():
            with lock:
                done = state["done"]
                msg = state["msg"]
                pct = state["pct"]
                err = state["error"]
                data = state["data"]
                pdf = state["pdf"]
            if prog_dlg.winfo_exists():
                msg_label.config(text=msg)
                bar["value"] = pct
            if not done:
                self.root.after(80, _poll)
                return
            if prog_dlg.winfo_exists():
                prog_dlg.destroy()
            self._analysis_cancel = None
            if err:
                self.add_log(f"PDF 报告生成失败：{err}")
                messagebox.showerror("生成报告失败", err)
                return

            score = data.get("total_score")
            score_desc = f"综合评分 {score:.1f}/100 分" if score is not None else "评估不完整（未出具综合评分）"
            self.add_log(f"PDF 报告已生成：{pdf}（{score_desc}，对比基准：{data['compared_label']}）")
            self.update_patient_status()
            try:
                open_local_file(pdf)
            except Exception as exc:
                messagebox.showinfo("报告已保存", f"PDF 报告已保存至：\n{pdf}\n（自动打开失败：{exc}）")

        self.root.after(80, _poll)

    # ==================== 今日评估与辅助窗口 ====================
    def show_today_sessions(self):
        sessions = self.db.get_sessions_on_date(date.today())
        dlg = WindowManager.create_managed_window(self.root, WindowLevel.MANAGEMENT, "今日评估记录", (820, 480))
        dlg.grab_set()
        dlg.transient(self.root)
        f = ttk.Frame(dlg, padding=14)
        f.pack(fill="both", expand=True)

        cols = ("患者", "性别/年龄", "次序", "评分", "状态", "时间")
        tree = ttk.Treeview(f, columns=cols, show="headings", height=14)
        for col, w in zip(cols, (120, 95, 75, 95, 110, 165)):
            tree.heading(col, text=col)
            tree.column(col, width=w, anchor="center")
        tree.pack(fill="both", expand=True, pady=(0, 12))

        for s in sessions:
            sc = f"{s['total_score']:.1f} 分" if s.get("total_score") is not None else "-"
            tree.insert("", "end", values=(
                s["patient_name"],
                f"{s['patient_gender']} / {s['patient_age']}岁",
                f"第 {s['visit_number']} 次",
                sc,
                s["status"],
                str(s["created_time"])[:16].replace("T", " "),
            ), tags=(str(s["id"]), str(s["patient_id"])))

        def _gen():
            sel = tree.selection()
            if not sel:
                return
            tags = tree.item(sel[0])["tags"]
            sid, pid = int(tags[0]), int(tags[1])
            p = self.db.get_patient_by_id(pid)
            dlg.destroy()
            if p:
                self.current_patient = p
                self.update_patient_status()
                self.generate_report_for_session_interactive(p, sid)

        btns = ttk.Frame(f)
        btns.pack(fill="x")
        ttk.Button(btns, text="📄 为选中记录生成 PDF 报告", command=_gen, style="Success.TButton").pack(side="left")
        ttk.Button(btns, text="关闭", command=dlg.destroy).pack(side="right")

    def save_snapshot(self):
        if not self.visualizer:
            return
        path = filedialog.asksaveasfilename(
            title="保存热力图快照",
            defaultextension=".png",
            filetypes=[("PNG 图片", "*.png")],
            initialfile=f"压力热力图_{datetime.now():%Y%m%d_%H%M%S}.png",
        )
        if path and self.visualizer.save_snapshot(path):
            self.add_log(f"热力图快照已保存：{path}")

    def show_protocol_help(self):
        ProtocolGuideDialog(self.root)

    def show_report_storage_dialog(self):
        dlg = ReportStorageDialog(self.root)
        if dlg.saved_dir:
            self.add_log(f"患者 PDF 报告存储目录已更新为：{dlg.saved_dir}")

    def open_reports_folder(self):
        try:
            folder = open_local_directory(get_reports_storage_dir())
            self.add_log(f"已打开 PDF 报告存储目录：{folder}")
        except Exception as exc:
            messagebox.showerror("打开失败", f"无法打开报告存储目录：\n{exc}", parent=self.root)

    def show_update_dialog(self):
        AboutSystemDialog(
            self.root,
            initial_result=self._pending_update_result,
            on_ready_to_exit=lambda: self.on_closing(force=True),
            is_busy_check=lambda: bool(self.detection_in_progress or self._analysis_cancel is not None),
        )

    def backup_database_dialog(self):
        """使用 SQLite 在线热备份 API 安全导出数据库副本。"""
        default_name = f"sarcopenia_backup_{datetime.now():%Y%m%d_%H%M%S}.db"
        dest = filedialog.asksaveasfilename(
            parent=self.root,
            title="数据库安全备份",
            defaultextension=".db",
            initialfile=default_name,
            filetypes=[("SQLite 数据库备份", "*.db"), ("所有文件", "*.*")],
        )
        if not dest:
            return
        try:
            saved = self.db.backup_database(dest)
            self.add_log(f"数据库已安全备份至：{saved}")
            messagebox.showinfo(
                "备份成功",
                f"患者档案与评估历史已一致性备份至：\n{saved}",
                parent=self.root,
            )
        except Exception as exc:
            messagebox.showerror("备份失败", f"数据库备份失败：\n{exc}", parent=self.root)

    def cleanup_temp_cache(self):
        """安全清理中断残留 .part、旧版临时 HTML 及更新残留文件，不触碰正式 PDF 与数据库。"""
        if self.detection_in_progress or self._analysis_cancel is not None:
            messagebox.showwarning("正在运行", "当前正在采集或生成报告，请稍后再清理临时缓存。", parent=self.root)
            return
        removed, freed = cleanup_temp_cache_files()
        freed_mb = freed / (1024.0 * 1024.0)
        self.add_log(f"临时缓存清理完成：共清理 {removed} 个冗余文件，释放 {freed_mb:.2f} MB。")
        messagebox.showinfo(
            "清理完成",
            f"已安全清理 {removed} 个临时缓存/残留文件，共释放 {freed_mb:.2f} MB。\n"
            "（正式 PDF 报告与患者数据库未受任何影响）",
            parent=self.root,
        )

    def _background_check_update(self):
        """启动后在后台静默检查远程 JSON 版本（离线或未配置地址时静默跳过，绝不阻塞主界面）。"""
        cfg = load_update_config()
        if not cfg.auto_check_on_startup or not cfg.manifest_url:
            return
        state: Dict[str, Any] = {"done": False, "result": None}
        lock = threading.Lock()

        def worker():
            try:
                res = check_for_updates(
                    manifest_url=cfg.manifest_url,
                    current_version=APP_VERSION,
                    allow_http=cfg.allow_http,
                    timeout_sec=cfg.timeout_sec,
                )
                with lock:
                    state["result"] = res
            except Exception:
                pass
            finally:
                with lock:
                    state["done"] = True

        def poll():
            if not self.root.winfo_exists():
                return
            with lock:
                done = state["done"]
                res = state["result"]
            if not done:
                self.root.after(200, poll)
                return
            if res is not None and res.has_update and res.manifest is not None:
                self._pending_update_result = res
                self.update_badge_btn.config(text=f"🔔 新版本 v{res.manifest.version}")
                self.update_badge_btn.pack(side="right", padx=(0, 10))
                self.add_log(f"发现新版本 v{res.manifest.version}（当前 v{APP_VERSION}），点击顶部提醒或【帮助 → 关于系统】即可升级。")

        threading.Thread(target=worker, name="startup-update-check", daemon=True).start()
        self.root.after(200, poll)

    def show_about_dialog(self):
        self.show_update_dialog()

    def clear_log(self):
        self.ai_log_text.delete("1.0", tk.END)

    def add_log(self, message: str):
        def _append():
            ts = datetime.now().strftime("%H:%M:%S")
            try:
                if hasattr(self, "ai_log_text") and self.ai_log_text.winfo_exists():
                    self.ai_log_text.insert(tk.END, f"[{ts}] {message}\n")
                    self.ai_log_text.see(tk.END)
            except Exception:
                pass

        if threading.current_thread() is not threading.main_thread():
            try:
                if self.root and self.root.winfo_exists():
                    self.root.after(0, _append)
            except Exception:
                pass
            return
        _append()

    def on_closing(self, force: bool = False):
        if self.kiosk_mode and not self._allow_kiosk_exit and not force:
            # 严格专机模式下屏蔽常规关闭按钮与 Alt+F4，仅允许管理员快捷键或升级器退出
            return
        set_runtime_ui_log_callback(None)
        for aid in (self._ui_loop_after_id, self._hotplug_after_id, self._kiosk_hotkey_after_id):
            if aid is not None:
                try:
                    self.root.after_cancel(aid)
                except Exception:
                    pass
        if self._analysis_cancel is not None:
            self._analysis_cancel.set()
        if self._connection_worker is not None:
            self._connection_worker.close()
        self.device_manager.disconnect_current_device()
        self.root.destroy()


def main():
    log_path = setup_runtime_logging()
    guard = SingleInstanceGuard()
    if not guard.acquire():
        if bring_existing_window_to_front(APP_NAME):
            return
        tmp_root = tk.Tk()
        tmp_root.withdraw()
        messagebox.showwarning(
            "程序已在运行",
            f"{APP_NAME}已在运行中，请勿重复打开。\n（单实例保护可避免串口设备与受试者数据库冲突）",
            parent=tmp_root,
        )
        tmp_root.destroy()
        return

    try:
        root = tk.Tk()
        install_global_exception_hooks(root=root, log_path=log_path)
        app = PressureSensorUI(root)
        set_runtime_ui_log_callback(app.add_log)
        root.protocol("WM_DELETE_WINDOW", app.on_closing)
        root.mainloop()
    finally:
        guard.release()


if __name__ == "__main__":
    main()
