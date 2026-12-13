#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
受试者档案管理界面（V2.0 双下肢功能动作评估系统）。

升级特性：
  - 档案绑定评估分型（活力型 / 衰弱前期型 / 衰弱型 / 功能受限型 / 术后人群）
  - 术后人群必填手术类型、患侧（左/右/双侧）与术后天数
  - 展示评估次数、最近综合评分（未完整时显示“不完整”）与 PDF 报告状态
  - 双击/右键直接用系统默认 PDF 阅读器打开最新 PDF 报告
"""

from __future__ import annotations

import os
import subprocess
import sys
import tkinter as tk
from tkinter import messagebox, ttk
import webbrowser

from assessment_database import AssessmentDatabase, assessment_db as db
from assessment_protocol import (
    AFFECTED_SIDE_LABELS,
    POP_FRAIL,
    POP_POST_OP,
    POPULATION_BY_LABEL,
    POPULATION_LABELS,
    POPULATION_ORDER,
    get_population_label,
)
from security_utils import validate_openable_report_path, validate_patient_form
from window_manager import WindowLevel, WindowManager


def open_local_file(file_path: str):
    """跨平台安全打开本地 PDF/HTML/PNG 报告文件（严格拦截可执行与脚本后缀）。"""
    safe_path = validate_openable_report_path(file_path)
    abs_path = str(safe_path)
    if sys.platform == "win32":
        os.startfile(abs_path)
    elif sys.platform == "darwin":
        subprocess.Popen(["open", abs_path])
    else:
        webbrowser.open(safe_path.as_uri())


class PatientManagerDialog:
    """受试者档案管理对话框（保持医院管理窗风格）。"""

    def __init__(self, parent, title="受试者档案管理", select_mode=False, database: AssessmentDatabase = db):
        self.parent = parent
        self.db = database
        self.select_mode = select_mode
        self.selected_patient = None
        self.page = 1
        self.page_size = 50
        self._search_after_id = None

        self.dialog = WindowManager.create_managed_window(parent, WindowLevel.MANAGEMENT, title)
        self.dialog.withdraw()
        self.dialog.transient(parent)
        try:
            self.dialog.iconbitmap("icon.ico")
        except Exception:
            pass

        try:
            self.create_ui()
            self.refresh_patient_list()
        except Exception:
            try:
                self.dialog.destroy()
            except Exception:
                pass
            raise

        self.dialog.protocol("WM_DELETE_WINDOW", self.close_dialog)
        self.dialog.bind("<Destroy>", self._on_destroy)
        self.dialog.deiconify()
        self.dialog.lift()
        self.dialog.focus_force()
        self.dialog.grab_set()
        if hasattr(self, "name_entry"):
            self.name_entry.focus_set()
        self.dialog.wait_window()

    def create_ui(self):
        main_frame = ttk.Frame(self.dialog, padding="10")
        main_frame.pack(fill="both", expand=True)

        toolbar_frame = ttk.Frame(main_frame)
        toolbar_frame.pack(fill="x", pady=(0, 10))

        search_frame = ttk.Frame(toolbar_frame)
        search_frame.pack(side="left", fill="x", expand=True)

        ttk.Label(search_frame, text="🔍 搜索受试者:").pack(side="left", padx=(0, 5))
        self.search_var = tk.StringVar()
        self.search_entry = ttk.Entry(search_frame, textvariable=self.search_var, width=22)
        self.search_entry.pack(side="left", padx=(0, 10))
        self.search_entry.bind("<KeyRelease>", self.on_search_change)

        button_frame = ttk.Frame(toolbar_frame)
        button_frame.pack(side="right")

        self.new_btn = ttk.Button(button_frame, text="➕ 新建档案", command=self.new_patient)
        self.new_btn.pack(side="left", padx=(0, 5))

        self.edit_btn = ttk.Button(button_frame, text="✏️ 编辑", command=self.edit_patient, state="disabled")
        self.edit_btn.pack(side="left", padx=(0, 5))

        self.delete_btn = ttk.Button(button_frame, text="🗑️ 删除", command=self.delete_patients, state="disabled")
        self.delete_btn.pack(side="left", padx=(0, 5))

        self.select_all_btn = ttk.Button(button_frame, text="✅ 全选本页", command=self.toggle_select_all)
        self.select_all_btn.pack(side="left", padx=(0, 5))

        ttk.Button(button_frame, text="🔄 刷新", command=self.refresh_patient_list).pack(side="left")

        list_frame = ttk.LabelFrame(main_frame, text="受试者档案列表（双击可查看最新 PDF 报告）", padding="5")
        list_frame.pack(fill="both", expand=True, pady=(0, 10))

        columns = ("姓名", "性别", "年龄", "评估分型", "体重", "评估次数", "最近评分", "检测状态", "创建时间")
        self.patient_tree = ttk.Treeview(list_frame, columns=columns, show="headings", height=15, selectmode="extended")

        widths = {
            "姓名": 100, "性别": 55, "年龄": 60, "评估分型": 100, "体重": 75,
            "评估次数": 75, "最近评分": 90, "检测状态": 140, "创建时间": 145,
        }
        for col in columns:
            self.patient_tree.heading(col, text=col)
            self.patient_tree.column(col, width=widths.get(col, 90), minwidth=50, anchor="center")

        scrollbar_v = ttk.Scrollbar(list_frame, orient="vertical", command=self.patient_tree.yview)
        self.patient_tree.configure(yscrollcommand=scrollbar_v.set)

        self.patient_tree.grid(row=0, column=0, sticky="nsew")
        scrollbar_v.grid(row=0, column=1, sticky="ns")
        list_frame.grid_rowconfigure(0, weight=1)
        list_frame.grid_columnconfigure(0, weight=1)

        pager = ttk.Frame(list_frame)
        pager.grid(row=1, column=0, sticky="e", pady=(5, 0))
        self.previous_page = ttk.Button(pager, text="上一页", command=lambda: self.change_page(-1))
        self.previous_page.pack(side="left")
        self.page_label = ttk.Label(pager)
        self.page_label.pack(side="left", padx=8)
        self.next_page = ttk.Button(pager, text="下一页", command=lambda: self.change_page(1))
        self.next_page.pack(side="left")

        self.patient_tree.bind("<<TreeviewSelect>>", self.on_patient_select)
        self.patient_tree.bind("<Double-1>", self.on_patient_double_click)
        self.patient_tree.bind("<Button-3>", self.on_patient_right_click)

        detail_frame = ttk.LabelFrame(main_frame, text="受试者详情与历史评估摘要", padding="10")
        detail_frame.pack(fill="x", pady=(0, 10))

        self.detail_text = tk.Text(
            detail_frame, height=4, width=70, font=("Microsoft YaHei UI", 9),
            wrap=tk.WORD, relief="solid", borderwidth=1, state="disabled",
        )
        detail_scroll = ttk.Scrollbar(detail_frame, orient="vertical", command=self.detail_text.yview)
        self.detail_text.configure(yscrollcommand=detail_scroll.set)
        self.detail_text.pack(side="left", fill="both", expand=True)
        detail_scroll.pack(side="right", fill="y")

        bottom_frame = ttk.Frame(main_frame)
        bottom_frame.pack(fill="x")

        cancel_text = "❌ 取消" if self.select_mode else "🚪 关闭"
        ttk.Button(bottom_frame, text=cancel_text, command=self.close_dialog).pack(side="right", padx=(10, 0))
        self.select_btn = ttk.Button(
            bottom_frame, text="✅ 选择此受试者", command=self.select_patient,
            state="disabled", style="Success.TButton",
        )
        self.select_btn.pack(side="right")

    def _cancel_search_timer(self):
        if self._search_after_id is not None:
            try:
                if self.dialog and self.dialog.winfo_exists():
                    self.dialog.after_cancel(self._search_after_id)
            except Exception:
                pass
            self._search_after_id = None

    def _on_destroy(self, event=None):
        if event is None or event.widget is self.dialog:
            self._cancel_search_timer()

    def refresh_patient_list(self):
        if not self.dialog or not self.dialog.winfo_exists():
            return
        if not hasattr(self, "page_label") or not self.page_label.winfo_exists():
            return
        keyword = self.search_var.get().strip()
        patients, total, self.page = self.db.get_patient_page(keyword, self.page, self.page_size)
        pages = max(1, (total + self.page_size - 1) // self.page_size)
        try:
            self.page_label.config(text=f"第 {self.page} / {pages} 页，共 {total} 人")
            self.previous_page.config(state="normal" if self.page > 1 else "disabled")
            self.next_page.config(state="normal" if self.page < pages else "disabled")
        except tk.TclError:
            return
        self.selected_patient = None

        for item in self.patient_tree.get_children():
            self.patient_tree.delete(item)

        for p in patients:
            st = p.get("latest_status")
            if st in ("completed", "aborted"):
                status_str = "✅ 已出 PDF 报告" if p.get("has_report") else "📋 已完成(待出报告)"
            elif st == "in_progress":
                status_str = "🔄 检测进行中"
            elif st == "interrupted":
                status_str = "⏸️ 已中断(可恢复)"
            else:
                status_str = "⏳ 尚未检测"

            score_val = p.get("latest_score")
            if score_val is not None:
                score_str = f"{score_val:.1f} 分"
            elif st in ("completed", "aborted") and p.get("latest_complete") == 0:
                score_str = "评估不完整"
            else:
                score_str = "-"
            visits_str = f"{int(p.get('completed_visits') or 0)} 次"
            pop_str = get_population_label(p.get("population_type"))

            values = (
                p["name"],
                p["gender"],
                f"{p['age']}岁",
                pop_str,
                f"{p['weight']:.1f}kg" if p.get("weight") else "-",
                visits_str,
                score_str,
                status_str,
                p["created_time"][:16].replace("T", " "),
            )
            self.patient_tree.insert("", "end", values=values, tags=(str(p["id"]),))

    def change_page(self, delta: int):
        self.page += delta
        self.refresh_patient_list()

    def on_search_change(self, event=None):
        if not self.dialog or not self.dialog.winfo_exists():
            return
        self.page = 1
        self._cancel_search_timer()

        def _do():
            self._search_after_id = None
            if self.dialog and self.dialog.winfo_exists():
                self.refresh_patient_list()

        self._search_after_id = self.dialog.after(280, _do)

    def on_patient_select(self, event=None):
        selection = self.patient_tree.selection()
        all_items = self.patient_tree.get_children()
        self.select_all_btn.config(
            text="❌ 取消本页全选" if (len(selection) == len(all_items) and all_items) else "✅ 全选本页"
        )
        if not selection:
            self._set_detail_text("")
            self.edit_btn.config(state="disabled")
            self.delete_btn.config(state="disabled", text="🗑️ 删除")
            self.select_btn.config(state="disabled")
            self.selected_patient = None
            return

        if len(selection) > 1:
            names = [self.patient_tree.item(iid)["values"][0] for iid in selection]
            self._set_detail_text(f"已多选 {len(selection)} 位受试者：{'、'.join(names[:12])}" + ("..." if len(names) > 12 else ""))
            self.edit_btn.config(state="disabled")
            self.delete_btn.config(state="normal", text=f"🗑️ 删除 ({len(selection)})")
            self.select_btn.config(state="disabled")
            self.selected_patient = None
            return

        patient_id = int(self.patient_tree.item(selection[0])["tags"][0])
        patient = self.db.get_patient_by_id(patient_id)
        if patient:
            self.selected_patient = patient
            self.show_patient_detail(patient)
            self.edit_btn.config(state="normal")
            self.delete_btn.config(state="normal", text="🗑️ 删除")
            self.select_btn.config(state="normal")

    def _set_detail_text(self, text: str):
        self.detail_text.config(state="normal")
        self.detail_text.delete("1.0", tk.END)
        self.detail_text.insert("1.0", text)
        self.detail_text.config(state="disabled")

    def show_patient_detail(self, patient):
        h_str = f"{patient['height']:.1f}cm" if patient.get("height") else "未填写"
        w_str = f"{patient['weight']:.1f}kg" if patient.get("weight") else "未填写"
        pop_lbl = get_population_label(patient.get("population_type"))
        post_op_str = ""
        if patient.get("population_type") == POP_POST_OP:
            side_lbl = AFFECTED_SIDE_LABELS.get(patient.get("affected_side") or "", "未填写")
            days_txt = f"{patient['post_op_days']}天" if patient.get("post_op_days") is not None else "未填写"
            post_op_str = f"  |  术后信息：{patient.get('surgery_type') or '未填写'}（患侧：{side_lbl}，术后 {days_txt}）"

        sessions = self.db.get_patient_completed_sessions(patient["id"], ascending=False)
        reports = self.db.get_patient_reports(patient["id"])

        history_desc = "暂无已完成评估"
        if sessions:
            parts = []
            for s in sessions[:4]:
                if s.get("total_score") is not None:
                    sc = f"{s['total_score']:.1f}分"
                elif s.get("action_metrics"):
                    sc = "评估不完整"
                else:
                    sc = "待分析"
                parts.append(f"第{s['visit_number']}次({str(s['created_time'])[:10]}: {sc})")
            history_desc = " → ".join(reversed(parts))

        text = (
            f"基本信息：{patient['name']}（{patient['gender']}，{patient['age']}岁）  |  评估分型：【{pop_lbl}】{post_op_str}\n"
            f"身高/体重：{h_str} / {w_str}  |  电话：{patient.get('phone') or '未填写'}\n"
            f"评估轨迹：{history_desc}  |  已生成 PDF 报告：{len(reports)} 份\n"
            f"备注：{patient.get('notes') or '无'}"
        )
        self._set_detail_text(text)

    def on_patient_double_click(self, event=None):
        if self.select_mode:
            self.select_patient()
            return
        selection = self.patient_tree.selection()
        if not selection:
            return
        patient_id = int(self.patient_tree.item(selection[0])["tags"][0])
        reports = self.db.get_patient_reports(patient_id)
        if reports:
            self.open_report(reports[0]["pdf_path"])
        elif messagebox.askyesno("暂无 PDF 报告", "该受试者尚未生成 PDF 评估报告，是否编辑档案信息？", parent=self.dialog):
            self.edit_patient()

    def on_patient_right_click(self, event=None):
        item = self.patient_tree.identify_row(event.y)
        if not item:
            return
        self.patient_tree.selection_set(item)
        patient_id = int(self.patient_tree.item(item)["tags"][0])
        reports = self.db.get_patient_reports(patient_id)

        menu = tk.Menu(self.dialog, tearoff=0)
        menu.add_command(label="✅ 选择此受试者", command=self.select_patient)
        menu.add_command(label="✏️ 编辑档案信息", command=self.edit_patient)
        if reports:
            menu.add_separator()
            menu.add_command(label="📄 打开最新 PDF 报告", command=lambda: self.open_report(reports[0]["pdf_path"]))
            if len(reports) > 1:
                sub = tk.Menu(menu, tearoff=0)
                for r in reports[:10]:
                    lbl = f"第{r['visit_number']}次 ({r['compared_label']}) - {str(r['created_time'])[:16].replace('T', ' ')}"
                    sub.add_command(label=lbl, command=lambda p=r["pdf_path"]: self.open_report(p))
                menu.add_cascade(label="📁 历史 PDF 报告", menu=sub)
        menu.add_separator()
        menu.add_command(label="🗑️ 删除受试者", command=self.delete_patients)
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()

    def open_report(self, report_path: str):
        try:
            open_local_file(report_path)
        except Exception as exc:
            messagebox.showerror("打开报告失败", str(exc), parent=self.dialog)

    def _restore_modal_focus(self):
        try:
            if self.dialog and self.dialog.winfo_exists():
                self.dialog.lift()
                self.dialog.focus_force()
                self.dialog.grab_set()
        except Exception:
            pass

    def _select_patient_by_id(self, patient_id: int):
        for iid in self.patient_tree.get_children():
            if str(self.patient_tree.item(iid)["tags"][0]) == str(patient_id):
                self.patient_tree.selection_set(iid)
                self.patient_tree.focus(iid)
                self.patient_tree.see(iid)
                self.on_patient_select()
                break

    def new_patient(self):
        dlg = PatientEditDialog(self.dialog, title="新建受试者档案")
        if not self.dialog or not self.dialog.winfo_exists():
            return
        self._restore_modal_focus()
        if dlg.result:
            pid = self.db.add_patient(**dlg.result)
            if pid > 0:
                self.refresh_patient_list()
                self._select_patient_by_id(pid)

    def edit_patient(self):
        if not self.selected_patient:
            return
        pid = self.selected_patient["id"]
        dlg = PatientEditDialog(self.dialog, title="编辑受试者档案", patient_data=self.selected_patient)
        if not self.dialog or not self.dialog.winfo_exists():
            return
        self._restore_modal_focus()
        if dlg.result:
            self.db.update_patient(pid, **dlg.result)
            self.refresh_patient_list()
            self._select_patient_by_id(pid)

    def delete_patients(self):
        selection = self.patient_tree.selection()
        if not selection:
            return
        if not messagebox.askyesno("确认删除", f"确定删除选中的 {len(selection)} 位受试者档案吗？", parent=self.dialog):
            return
        for iid in selection:
            pid = int(self.patient_tree.item(iid)["tags"][0])
            self.db.delete_patient(pid)
        self.refresh_patient_list()

    def toggle_select_all(self):
        all_items = self.patient_tree.get_children()
        if len(self.patient_tree.selection()) == len(all_items):
            self.patient_tree.selection_remove(all_items)
        else:
            self.patient_tree.selection_set(all_items)
        self.on_patient_select()

    def select_patient(self):
        if self.selected_patient:
            self._cancel_search_timer()
            if self.dialog and self.dialog.winfo_exists():
                self.dialog.destroy()

    def close_dialog(self):
        self.selected_patient = None
        self._cancel_search_timer()
        if self.dialog and self.dialog.winfo_exists():
            self.dialog.destroy()


class PatientEditDialog:
    """新建/编辑受试者基本信息与评估分型对话框（B2 含术后必填字段，底部按钮固定永不裁切）。"""

    def __init__(self, parent, title="受试者档案", patient_data=None):
        self.parent = parent
        self.patient_data = patient_data
        self.result = None

        self.dialog = tk.Toplevel(parent)
        self.dialog.title(title)
        self.dialog.withdraw()
        self.dialog.transient(parent)
        self.dialog.resizable(True, True)
        try:
            self.dialog.iconbitmap("icon.ico")
        except Exception:
            pass

        try:
            self._build_ui()
            if patient_data:
                self._fill_data(patient_data)
            self._toggle_post_op_fields()
            self._fit_window_size()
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
        if hasattr(self, "name_entry"):
            self.name_entry.focus_set()
        self.dialog.wait_window()

    def _fit_window_size(self):
        """按实际内容自适应窗口尺寸并居中，保证底部保存/取消按钮在任何缩放下绝不被裁切。"""
        self.dialog.update_idletasks()
        sw = self.dialog.winfo_screenwidth()
        sh = self.dialog.winfo_screenheight()
        req_w = max(520, self.dialog.winfo_reqwidth() + 12)
        req_h = self.dialog.winfo_reqheight() + 12
        w = min(req_w, max(480, sw - 60))
        h = min(max(430, req_h), max(430, sh - 80))
        x = max(0, (sw - w) // 2)
        y = max(0, (sh - h) // 2)
        self.dialog.minsize(min(480, w), min(380, h))
        self.dialog.geometry(f"{w}x{h}+{x}+{y}")

    def _build_ui(self):
        frame = ttk.Frame(self.dialog, padding=(16, 12, 16, 12))
        frame.pack(fill="both", expand=True)

        # 底部操作按钮最先固定在窗口底端，绝不会被上方表单或备注框挤出窗口
        btns = ttk.Frame(frame)
        btns.pack(side="bottom", fill="x", pady=(8, 0))
        ttk.Separator(frame, orient="horizontal").pack(side="bottom", fill="x", pady=(6, 0))
        self.cancel_btn = ttk.Button(btns, text="❌ 取消", command=self.dialog.destroy)
        self.cancel_btn.pack(side="right", padx=(10, 0))
        self.save_btn = ttk.Button(btns, text="✅ 保存", command=self._save, style="Success.TButton")
        self.save_btn.pack(side="right")

        form = ttk.LabelFrame(frame, text="受试者基本信息与评估分型", padding=(12, 8))
        form.pack(fill="x", pady=(0, 8))

        self.name_var = tk.StringVar()
        self.gender_var = tk.StringVar(value="男")
        self.age_var = tk.StringVar()
        self.height_var = tk.StringVar()
        self.weight_var = tk.StringVar()
        self.phone_var = tk.StringVar()
        self.pop_label_var = tk.StringVar(value=POPULATION_LABELS[POP_FRAIL])

        pop_values = [POPULATION_LABELS[p] for p in POPULATION_ORDER]
        self.pop_combo = ttk.Combobox(form, textvariable=self.pop_label_var, values=pop_values, state="readonly", width=28)
        self.pop_combo.bind("<<ComboboxSelected>>", lambda _e: self._toggle_post_op_fields())

        self.name_entry = ttk.Entry(form, textvariable=self.name_var, width=30)

        # 紧凑规范排布（5 行）：性别+年龄同行、身高+体重同行，避免高 DPI 小屏纵向溢出
        ttk.Label(form, text="姓名 *:", font=("Microsoft YaHei UI", 10)).grid(row=0, column=0, sticky="w", pady=4, padx=(0, 8))
        self.name_entry.grid(row=0, column=1, columnspan=3, sticky="ew", pady=4)

        ttk.Label(form, text="性别 *:", font=("Microsoft YaHei UI", 10)).grid(row=1, column=0, sticky="w", pady=4, padx=(0, 8))
        ttk.Combobox(form, textvariable=self.gender_var, values=["男", "女"], state="readonly", width=10).grid(
            row=1, column=1, sticky="ew", pady=4, padx=(0, 14)
        )
        ttk.Label(form, text="年龄 (岁) *:", font=("Microsoft YaHei UI", 10)).grid(row=1, column=2, sticky="w", pady=4, padx=(0, 8))
        ttk.Entry(form, textvariable=self.age_var, width=10).grid(row=1, column=3, sticky="ew", pady=4)

        ttk.Label(form, text="评估分型 *:", font=("Microsoft YaHei UI", 10)).grid(row=2, column=0, sticky="w", pady=4, padx=(0, 8))
        self.pop_combo.grid(row=2, column=1, columnspan=3, sticky="ew", pady=4)

        ttk.Label(form, text="身高 (cm):", font=("Microsoft YaHei UI", 10)).grid(row=3, column=0, sticky="w", pady=4, padx=(0, 8))
        ttk.Entry(form, textvariable=self.height_var, width=10).grid(row=3, column=1, sticky="ew", pady=4, padx=(0, 14))
        ttk.Label(form, text="体重 (kg):", font=("Microsoft YaHei UI", 10)).grid(row=3, column=2, sticky="w", pady=4, padx=(0, 8))
        ttk.Entry(form, textvariable=self.weight_var, width=10).grid(row=3, column=3, sticky="ew", pady=4)

        ttk.Label(form, text="联系电话:", font=("Microsoft YaHei UI", 10)).grid(row=4, column=0, sticky="w", pady=4, padx=(0, 8))
        ttk.Entry(form, textvariable=self.phone_var, width=30).grid(row=4, column=1, columnspan=3, sticky="ew", pady=4)

        form.columnconfigure(1, weight=1)
        form.columnconfigure(3, weight=1)

        # 术后人群专用信息栏（仅选择“术后人群”时展开显示，避免无谓占用非术后表单高度）
        self.post_op_frame = ttk.LabelFrame(frame, text="术后人群信息（选择“术后人群”时必填）", padding=(12, 8))

        self.surgery_var = tk.StringVar()
        self.affected_side_var = tk.StringVar(value="左侧")
        self.post_op_days_var = tk.StringVar()

        self.surgery_entry = ttk.Entry(self.post_op_frame, textvariable=self.surgery_var, width=30)
        self.side_combo = ttk.Combobox(
            self.post_op_frame, textvariable=self.affected_side_var,
            values=list(AFFECTED_SIDE_LABELS.values()), state="readonly", width=10,
        )
        self.days_entry = ttk.Entry(self.post_op_frame, textvariable=self.post_op_days_var, width=10)

        ttk.Label(self.post_op_frame, text="手术类型 *:", font=("Microsoft YaHei UI", 10)).grid(row=0, column=0, sticky="w", pady=3, padx=(0, 8))
        self.surgery_entry.grid(row=0, column=1, columnspan=3, sticky="ew", pady=3)
        ttk.Label(self.post_op_frame, text="患侧 *:", font=("Microsoft YaHei UI", 10)).grid(row=1, column=0, sticky="w", pady=3, padx=(0, 8))
        self.side_combo.grid(row=1, column=1, sticky="ew", pady=3, padx=(0, 14))
        ttk.Label(self.post_op_frame, text="术后天数 *:", font=("Microsoft YaHei UI", 10)).grid(row=1, column=2, sticky="w", pady=3, padx=(0, 8))
        self.days_entry.grid(row=1, column=3, sticky="ew", pady=3)
        self.post_op_frame.columnconfigure(1, weight=1)
        self.post_op_frame.columnconfigure(3, weight=1)

        self.notes_frame = ttk.LabelFrame(frame, text="临床备注", padding=(10, 6))
        self.notes_frame.pack(fill="both", expand=True, pady=(0, 4))
        self.notes_text = tk.Text(self.notes_frame, height=3, width=36, font=("Microsoft YaHei UI", 9), relief="solid", borderwidth=1)
        self.notes_text.pack(fill="both", expand=True)

        self.dialog.bind("<Return>", lambda _e: self._save())
        self.dialog.bind("<Escape>", lambda _e: self.dialog.destroy())

    def _toggle_post_op_fields(self):
        is_post_op = POPULATION_BY_LABEL.get(self.pop_label_var.get()) == POP_POST_OP
        st = "normal" if is_post_op else "disabled"
        cb_st = "readonly" if is_post_op else "disabled"
        self.surgery_entry.config(state=st)
        self.days_entry.config(state=st)
        self.side_combo.config(state=cb_st)
        if is_post_op:
            if not self.post_op_frame.winfo_ismapped():
                self.post_op_frame.pack(fill="x", pady=(0, 8), before=self.notes_frame)
        else:
            if self.post_op_frame.winfo_ismapped():
                self.post_op_frame.pack_forget()
        self._fit_window_size()

    def _fill_data(self, p):
        self.name_var.set(p.get("name") or "")
        self.gender_var.set(p.get("gender") or "男")
        self.age_var.set(str(p.get("age") or ""))
        self.pop_label_var.set(get_population_label(p.get("population_type")))
        if p.get("height") is not None:
            self.height_var.set(str(p["height"]))
        if p.get("weight") is not None:
            self.weight_var.set(str(p["weight"]))
        self.phone_var.set(p.get("phone") or "")
        self.surgery_var.set(p.get("surgery_type") or "")
        if p.get("affected_side") in AFFECTED_SIDE_LABELS:
            self.affected_side_var.set(AFFECTED_SIDE_LABELS[p["affected_side"]])
        if p.get("post_op_days") is not None:
            self.post_op_days_var.set(str(p["post_op_days"]))
        if p.get("notes"):
            self.notes_text.insert("1.0", p["notes"])

    def _save(self):
        pop_code = POPULATION_BY_LABEL.get(self.pop_label_var.get(), POP_FRAIL)
        is_post_op = (pop_code == POP_POST_OP)
        try:
            validated = validate_patient_form(
                name=self.name_var.get(),
                gender=self.gender_var.get(),
                age_raw=self.age_var.get(),
                height_raw=self.height_var.get(),
                weight_raw=self.weight_var.get(),
                phone_raw=self.phone_var.get(),
                notes_raw=self.notes_text.get("1.0", tk.END),
                population_type=pop_code,
                surgery_type_raw=self.surgery_var.get() if is_post_op else "",
                affected_side_raw=self.affected_side_var.get() if is_post_op else "",
                post_op_days_raw=self.post_op_days_var.get() if is_post_op else "",
            )
        except ValueError as exc:
            messagebox.showerror("输入错误", str(exc), parent=self.dialog)
            return

        self.result = validated
        self.dialog.destroy()
