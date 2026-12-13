#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
V2.0 协议参数与参考值可视化配置弹窗（C6 + B2-B5）。

支持临床与科研人员在桌面端直接调整：
  - Tab 1：核心参考值（含 AWGS 2019 / Vellas 1997 出处、暂定参考值及三档支撑依赖上限）
  - Tab 2：五类评估分型默认动作配置（启用/不适用、支撑方式、遍数/组数、单腿上限、踏步时长与休息秒数）
  - 一键恢复 V2.0 默认配置
"""

from __future__ import annotations

import copy
import tkinter as tk
from tkinter import messagebox, ttk
from typing import Any, Dict, Optional

from assessment_config import load_raw_settings, reset_runtime_settings, save_raw_settings
from assessment_protocol import (
    ACTION_DEFINITIONS,
    ACTION_ORDER,
    ACTION_QUIET_STAND,
    NORMAL_REFERENCES,
    POPULATION_LABELS,
    POPULATION_ORDER,
    SUPPORT_LABELS,
    get_support_choices,
)
from window_manager import WindowLevel, WindowManager


class AssessmentSettingsDialog:
    """参考值与 V2.0 分型协议配置弹窗。"""

    def __init__(self, parent, config_path=None):
        self.parent = parent
        self.config_path = config_path
        self.saved = False
        self.raw_data: Dict[str, Any] = copy.deepcopy(load_raw_settings(config_path))

        self.dialog = WindowManager.create_managed_window(
            parent, WindowLevel.MANAGEMENT, "协议参数与参考值设置（V2.0）", (900, 620)
        )
        self.dialog.withdraw()
        self.dialog.transient(parent)
        try:
            self.dialog.iconbitmap("icon.ico")
        except Exception:
            pass

        self._ref_vars: Dict[str, Dict[str, tk.Variable]] = {}
        self._proto_vars: Dict[str, Dict[str, Dict[str, tk.Variable]]] = {}
        self._opt_vars: Dict[str, tk.Variable] = {}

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
        self.dialog.focus_force()
        self.dialog.grab_set()
        self.dialog.wait_window()

    def _build_ui(self):
        root = ttk.Frame(self.dialog, padding=12)
        root.pack(fill="both", expand=True)

        header = ttk.Label(
            root,
            text="⚙️ 双下肢功能动作评估 V2.0 — 参考值与分型协议配置（支持按年龄段或临床要求调整）",
            font=("Microsoft YaHei UI", 11, "bold"),
            foreground="#1565c0",
        )
        header.pack(anchor="w", pady=(0, 8))

        footer = ttk.Frame(root)
        footer.pack(side="bottom", fill="x", pady=(8, 0))
        ttk.Button(footer, text="🔄 恢复 V2.0 默认值", command=self._on_reset).pack(side="left")
        ttk.Label(
            footer,
            text="提示：保存后将立即应用于后续新建评估及报告生成。",
            font=("Microsoft YaHei UI", 9),
            foreground="#607d8b",
        ).pack(side="left", padx=12)
        self.cancel_btn = ttk.Button(footer, text="❌ 取消", command=self.dialog.destroy)
        self.cancel_btn.pack(side="right", padx=(8, 0))
        self.save_btn = ttk.Button(footer, text="✅ 保存配置", command=self._on_save, style="Success.TButton")
        self.save_btn.pack(side="right")

        notebook = ttk.Notebook(root)
        notebook.pack(fill="both", expand=True, pady=(0, 4))

        ref_tab = ttk.Frame(notebook, padding=8)
        proto_tab = ttk.Frame(notebook, padding=8)
        opt_tab = ttk.Frame(notebook, padding=12)
        notebook.add(ref_tab, text=" 📊 参考值设置（C6 / C3） ")
        notebook.add(proto_tab, text=" 📋 分型动作协议配置（B2–B5） ")
        notebook.add(opt_tab, text=" 🛠️ 报告与显示选项（N13 / N17） ")

        self._build_reference_tab(ref_tab)
        self._build_protocol_tab(proto_tab)
        self._build_options_tab(opt_tab)

    def _build_reference_tab(self, parent):
        canvas = tk.Canvas(parent, highlightthickness=0, bg="#ffffff")
        vbar = ttk.Scrollbar(parent, orient="vertical", command=canvas.yview)
        inner = ttk.Frame(canvas, padding=6)
        inner.bind("<Configure>", lambda _e: canvas.configure(scrollregion=canvas.bbox("all")))
        canvas.create_window((0, 0), window=inner, anchor="nw")
        canvas.configure(yscrollcommand=vbar.set)
        canvas.pack(side="left", fill="both", expand=True)
        vbar.pack(side="right", fill="y")

        headers = ["指标名称", "单位", "方向", "下限 (low)", "上限 (high)", "参考线", "出处 / 临床说明"]
        widths = [24, 7, 9, 10, 10, 10, 32]
        for c, (h, w) in enumerate(zip(headers, widths)):
            ttk.Label(inner, text=h, width=w, font=("Microsoft YaHei UI", 9, "bold"), anchor="w").grid(
                row=0, column=c, sticky="w", padx=4, pady=(0, 6)
            )

        dir_cn = {"lower": "越小越好", "higher": "越大越好", "range": "区间范围", "target_50": "趋近50%"}
        refs_cfg = self.raw_data["references"]

        for r_idx, (key, base) in enumerate(NORMAL_REFERENCES.items(), start=1):
            cfg = refs_cfg.get(key) or {}
            low_v = tk.StringVar(value="" if cfg.get("low") is None else str(cfg.get("low")))
            high_v = tk.StringVar(value="" if cfg.get("high") is None else str(cfg.get("high")))
            line_v = tk.StringVar(value=str(cfg.get("ref_line", base.ref_line)))
            src_v = tk.StringVar(value=str(cfg.get("source_note", base.source_note)))
            self._ref_vars[key] = {"low": low_v, "high": high_v, "ref_line": line_v, "source_note": src_v}

            ttk.Label(inner, text=base.label, font=("Microsoft YaHei UI", 9)).grid(row=r_idx, column=0, sticky="w", padx=4, pady=3)
            ttk.Label(inner, text=base.unit, font=("Microsoft YaHei UI", 9)).grid(row=r_idx, column=1, sticky="w", padx=4, pady=3)
            ttk.Label(inner, text=dir_cn.get(base.direction, base.direction), font=("Microsoft YaHei UI", 9), foreground="#546e7a").grid(
                row=r_idx, column=2, sticky="w", padx=4, pady=3
            )

            e_low = ttk.Entry(inner, textvariable=low_v, width=9)
            if base.direction == "lower":
                e_low.config(state="disabled")
            e_low.grid(row=r_idx, column=3, sticky="w", padx=4, pady=3)

            e_high = ttk.Entry(inner, textvariable=high_v, width=9)
            if base.direction == "higher" and base.high is None:
                e_high.config(state="disabled")
            e_high.grid(row=r_idx, column=4, sticky="w", padx=4, pady=3)

            ttk.Entry(inner, textvariable=line_v, width=9).grid(row=r_idx, column=5, sticky="w", padx=4, pady=3)
            ttk.Entry(inner, textvariable=src_v, width=32).grid(row=r_idx, column=6, sticky="ew", padx=4, pady=3)

    def _build_protocol_tab(self, parent):
        sub_nb = ttk.Notebook(parent)
        sub_nb.pack(fill="both", expand=True)

        protos = self.raw_data["protocols"]
        for pop in POPULATION_ORDER:
            tab = ttk.Frame(sub_nb, padding=10)
            sub_nb.add(tab, text=f" {POPULATION_LABELS[pop]} ")
            self._proto_vars[pop] = {}

            cols = ["动作环节", "适用/启用", "默认支撑方式", "遍数/组数", "目标次数", "时长上限(秒)", "组间休息(秒)"]
            for c, h in enumerate(cols):
                ttk.Label(tab, text=h, font=("Microsoft YaHei UI", 9, "bold")).grid(row=0, column=c, sticky="w", padx=6, pady=(0, 8))

            for r_idx, act in enumerate(ACTION_ORDER, start=1):
                cfg = protos[pop][act]
                ad = ACTION_DEFINITIONS[act]
                en_v = tk.BooleanVar(value=bool(cfg.get("enabled", True)))
                choices = get_support_choices(act)
                sup_labels = [SUPPORT_LABELS[c] for c in choices]
                cur_sup_code = str(cfg.get("default_support", choices[0]))
                sup_v = tk.StringVar(value=SUPPORT_LABELS.get(cur_sup_code, sup_labels[0]))
                trials_v = tk.StringVar(value=str(cfg.get("trials", 1)))
                reps_v = tk.StringVar(value=str(cfg.get("target_reps", 0)))
                dur_v = tk.StringVar(value=str(cfg.get("duration_sec", 10)))
                rest_v = tk.StringVar(value=str(cfg.get("rest_sec", 0)))

                self._proto_vars[pop][act] = {
                    "enabled": en_v,
                    "default_support_label": sup_v,
                    "trials": trials_v,
                    "target_reps": reps_v,
                    "duration_sec": dur_v,
                    "rest_sec": rest_v,
                }

                ttk.Label(tab, text=ad.name, font=("Microsoft YaHei UI", 9)).grid(row=r_idx, column=0, sticky="w", padx=6, pady=6)
                cb = ttk.Checkbutton(tab, variable=en_v)
                if act == ACTION_QUIET_STAND:
                    cb.config(state="disabled")
                cb.grid(row=r_idx, column=1, sticky="w", padx=14, pady=6)

                sup_box = ttk.Combobox(tab, textvariable=sup_v, values=sup_labels, state="readonly", width=14)
                if act == ACTION_QUIET_STAND:
                    sup_box.config(state="disabled")
                sup_box.grid(row=r_idx, column=2, sticky="w", padx=6, pady=6)

                e_tr = ttk.Entry(tab, textvariable=trials_v, width=8)
                if act == ACTION_QUIET_STAND:
                    e_tr.config(state="disabled")
                e_tr.grid(row=r_idx, column=3, sticky="w", padx=6, pady=6)

                ttk.Entry(tab, textvariable=reps_v, width=8).grid(row=r_idx, column=4, sticky="w", padx=6, pady=6)
                ttk.Entry(tab, textvariable=dur_v, width=10).grid(row=r_idx, column=5, sticky="w", padx=6, pady=6)
                ttk.Entry(tab, textvariable=rest_v, width=10).grid(row=r_idx, column=6, sticky="w", padx=6, pady=6)

            note_txt = {
                "VITALITY": "说明：活力型默认 4 个动作均不扶，单腿站立上限 30 秒×每侧 2 次。",
                "PRE_FRAIL": "说明：衰弱前期型坐站不扶，其余单手扶，单腿站立上限 10 秒×每侧 2 次。",
                "FRAIL": "说明：衰弱型坐站单手扶椅、提踵双手扶、单腿与踏步单手扶，单腿上限 10 秒×每侧 2 次。",
                "FUNCTIONALLY_LIMITED": "说明：功能受限型默认不做单腿站立（不适用，不计分），静立允许双手轻扶标注。",
                "POST_OP": "说明：术后人群默认不启用单腿站立（须医生允许患侧完全负重后在评估前勾选启用）。",
            }.get(pop, "")
            ttk.Label(tab, text=note_txt, font=("Microsoft YaHei UI", 9), foreground="#455a64").grid(
                row=len(ACTION_ORDER) + 2, column=0, columnspan=7, sticky="w", padx=6, pady=(14, 0)
            )

    def _build_options_tab(self, parent):
        opts = self.raw_data.get("options") or {}
        v_fall = tk.BooleanVar(value=bool(opts.get("show_experimental_fall_risk", False)))
        v_step_rate = tk.BooleanVar(value=bool(opts.get("rate_stepping_with_walk_ref", False)))
        self._opt_vars = {
            "show_experimental_fall_risk": v_fall,
            "rate_stepping_with_walk_ref": v_step_rate,
        }

        ttk.Label(
            parent,
            text="科研报告展示与评级控制选项",
            font=("Microsoft YaHei UI", 11, "bold"),
            foreground="#1565c0",
        ).pack(anchor="w", pady=(0, 12))

        cb1 = ttk.Checkbutton(
            parent,
            text="在报告中显示「综合跌倒风险评分（试验性）」（默认隐藏；开启后亦仅显示数值，不作等级与临床判定）",
            variable=v_fall,
        )
        cb1.pack(anchor="w", pady=6)

        cb2 = ttk.Checkbutton(
            parent,
            text="对原地踏步步频 / 站立支撑相 / 单足摆动相按借用行走参考值进行红/橙/绿评级（默认仅展示数值并标明借用行走参考值）",
            variable=v_step_rate,
        )
        cb2.pack(anchor="w", pady=6)

        ttk.Label(
            parent,
            text=(
                "说明：\n"
                "• 压力传感垫在加载出厂标定曲线前，不扶动作（不扶/双手交叉胸前）默认不计算手扶支撑依赖，避免非线性读数误判。\n"
                "• 试验性跌倒风险模型待临床随访队列标定前建议保持默认隐藏，或仅在科研内部对比时开启。\n"
                "• 原地踏步的步频与支撑相特征与平地行走存在差异，临床团队标定本系统实测常模后可在参考值页更新并开启评级。"
            ),
            font=("Microsoft YaHei UI", 9),
            foreground="#546e7a",
            justify="left",
            wraplength=780,
        ).pack(anchor="w", pady=(16, 0))

    def _collect_and_validate(self) -> Dict[str, Any]:
        out = copy.deepcopy(self.raw_data)
        label_to_support = {v: k for k, v in SUPPORT_LABELS.items()}

        for key, base in NORMAL_REFERENCES.items():
            v = self._ref_vars[key]
            low_txt = v["low"].get().strip()
            high_txt = v["high"].get().strip()
            line_txt = v["ref_line"].get().strip()
            src_txt = v["source_note"].get().strip() or base.source_note

            low_val = float(low_txt) if low_txt else None
            high_val = float(high_txt) if high_txt else None
            line_val = float(line_txt) if line_txt else base.ref_line

            if low_val is not None and low_val < 0:
                raise ValueError(f"【{base.label}】下限不能为负数")
            if high_val is not None and high_val < 0:
                raise ValueError(f"【{base.label}】上限不能为负数")
            if low_val is not None and high_val is not None and low_val > high_val:
                raise ValueError(f"【{base.label}】下限 ({low_val}) 不能大于上限 ({high_val})")

            out["references"][key].update({
                "low": low_val,
                "high": high_val,
                "ref_line": line_val,
                "display_text": "",  # 交由运行时自动按最新数值格式化
                "source_note": src_txt,
                "is_provisional": ("AWGS" not in src_txt and "Vellas" not in src_txt),
            })

        for pop in POPULATION_ORDER:
            for act in ACTION_ORDER:
                v = self._proto_vars[pop][act]
                trials = int(v["trials"].get().strip())
                reps = int(v["target_reps"].get().strip())
                dur = int(v["duration_sec"].get().strip())
                rest = int(v["rest_sec"].get().strip())
                if not (1 <= trials <= 5):
                    raise ValueError(f"【{POPULATION_LABELS[pop]} - {ACTION_DEFINITIONS[act].short_name}】遍/组数应在 1–5 之间")
                if reps < 0 or reps > 100:
                    raise ValueError(f"【{POPULATION_LABELS[pop]} - {ACTION_DEFINITIONS[act].short_name}】目标次数应在 0–100 之间")
                if dur < 0 or dur > 600:
                    raise ValueError(f"【{POPULATION_LABELS[pop]} - {ACTION_DEFINITIONS[act].short_name}】时长上限应在 0–600 秒之间")
                if rest < 0 or rest > 300:
                    raise ValueError(f"【{POPULATION_LABELS[pop]} - {ACTION_DEFINITIONS[act].short_name}】组间休息应在 0–300 秒之间")
                sup_code = label_to_support.get(v["default_support_label"].get().strip(), "NONE")
                out["protocols"][pop][act].update({
                    "enabled": bool(v["enabled"].get()),
                    "default_support": sup_code,
                    "trials": trials,
                    "target_reps": reps,
                    "duration_sec": dur,
                    "rest_sec": rest,
                })
        out.setdefault("options", {}).update({
            "show_experimental_fall_risk": bool(self._opt_vars["show_experimental_fall_risk"].get()),
            "rate_stepping_with_walk_ref": bool(self._opt_vars["rate_stepping_with_walk_ref"].get()),
        })
        return out

    def _on_save(self):
        try:
            validated = self._collect_and_validate()
        except Exception as exc:
            messagebox.showerror("参数校验失败", str(exc), parent=self.dialog)
            return
        save_raw_settings(validated, config_path=self.config_path)
        self.saved = True
        messagebox.showinfo("保存成功", "参考值与 V2.0 分型协议配置已保存生效。", parent=self.dialog)
        self.dialog.destroy()

    def _on_reset(self):
        if not messagebox.askyesno("恢复默认确认", "确定将全部参考值与分型协议参数恢复为 V2.0 默认设置吗？", parent=self.dialog):
            return
        reset_runtime_settings(config_path=self.config_path)
        self.saved = True
        messagebox.showinfo("已恢复默认", "已恢复全部 V2.0 默认参考值与分型配置。", parent=self.dialog)
        self.dialog.destroy()
