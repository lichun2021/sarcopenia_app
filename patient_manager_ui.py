#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
患者档案管理界面（严格保持现有医院风格）。

升级接入 V2.0 独立数据库 lower_limb_assessment.db：
  - 展示评估次数、最近 100 分评分与 PDF 报告状态
  - 双击/右键直接用系统默认 PDF 阅读器打开最新 PDF 报告
  - 无需人群分型字段（全部为确诊肌少症患者）
"""

from __future__ import annotations

import os
import subprocess
import sys
import tkinter as tk
from tkinter import messagebox, ttk
import webbrowser

from assessment_database import AssessmentDatabase, assessment_db as db
from window_manager import WindowLevel, WindowManager


def open_local_file(file_path: str):
    """跨平台打开本地 PDF 或 HTML 报告文件。"""
    if not file_path or not os.path.exists(file_path):
        raise FileNotFoundError(f"报告文件不存在：\n{file_path}")
    abs_path = os.path.abspath(file_path)
    if sys.platform == "win32":
        os.startfile(abs_path)
    elif sys.platform == "darwin":
        subprocess.Popen(["open", abs_path])
    else:
        webbrowser.open(f"file:///{abs_path}")


class PatientManagerDialog:
    """患者档案管理对话框（保持现有医院管理窗风格）。"""

    def __init__(self, parent, title="患者档案管理", select_mode=False, database: AssessmentDatabase = db):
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

        # 顶部工具栏
        toolbar_frame = ttk.Frame(main_frame)
        toolbar_frame.pack(fill="x", pady=(0, 10))

        search_frame = ttk.Frame(toolbar_frame)
        search_frame.pack(side="left", fill="x", expand=True)

        ttk.Label(search_frame, text="🔍 搜索患者:").pack(side="left", padx=(0, 5))
        self.search_var = tk.StringVar()
        self.search_entry = ttk.Entry(search_frame, textvariable=self.search_var, width=22)
        self.search_entry.pack(side="left", padx=(0, 10))
        self.search_entry.bind("<KeyRelease>", self.on_search_change)

        button_frame = ttk.Frame(toolbar_frame)
        button_frame.pack(side="right")

        self.new_btn = ttk.Button(button_frame, text="➕ 新建患者", command=self.new_patient)
        self.new_btn.pack(side="left", padx=(0, 5))

        self.edit_btn = ttk.Button(button_frame, text="✏️ 编辑", command=self.edit_patient, state="disabled")
        self.edit_btn.pack(side="left", padx=(0, 5))

        self.delete_btn = ttk.Button(button_frame, text="🗑️ 删除", command=self.delete_patients, state="disabled")
        self.delete_btn.pack(side="left", padx=(0, 5))

        self.select_all_btn = ttk.Button(button_frame, text="✅ 全选本页", command=self.toggle_select_all)
        self.select_all_btn.pack(side="left", padx=(0, 5))

        ttk.Button(button_frame, text="🔄 刷新", command=self.refresh_patient_list).pack(side="left")

        # 患者列表
        list_frame = ttk.LabelFrame(main_frame, text="患者档案列表（双击可查看最新 PDF 报告）", padding="5")
        list_frame.pack(fill="both", expand=True, pady=(0, 10))

        columns = ("姓名", "性别", "年龄", "身高", "体重", "评估次数", "最近评分", "检测状态", "创建时间")
        self.patient_tree = ttk.Treeview(list_frame, columns=columns, show="headings", height=15, selectmode="extended")

        widths = {
            "姓名": 110, "性别": 60, "年龄": 65, "身高": 80, "体重": 80,
            "评估次数": 80, "最近评分": 90, "检测状态": 140, "创建时间": 155,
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

        # 患者详情区域
        detail_frame = ttk.LabelFrame(main_frame, text="患者详情与历史评估摘要", padding="10")
        detail_frame.pack(fill="x", pady=(0, 10))

        self.detail_text = tk.Text(
            detail_frame, height=4, width=70, font=("Microsoft YaHei UI", 9),
            wrap=tk.WORD, relief="solid", borderwidth=1, state="disabled",
        )
        detail_scroll = ttk.Scrollbar(detail_frame, orient="vertical", command=self.detail_text.yview)
        self.detail_text.configure(yscrollcommand=detail_scroll.set)
        self.detail_text.pack(side="left", fill="both", expand=True)
        detail_scroll.pack(side="right", fill="y")

        # 底部按钮
        bottom_frame = ttk.Frame(main_frame)
        bottom_frame.pack(fill="x")

        cancel_text = "❌ 取消" if self.select_mode else "🚪 关闭"
        ttk.Button(bottom_frame, text=cancel_text, command=self.close_dialog).pack(side="right", padx=(10, 0))
        self.select_btn = ttk.Button(
            bottom_frame, text="✅ 选择此患者", command=self.select_patient,
            state="disabled", style="Success.TButton",
        )
        self.select_btn.pack(side="right")

    def refresh_patient_list(self):
        keyword = self.search_var.get().strip()
        patients, total, self.page = self.db.get_patient_page(keyword, self.page, self.page_size)
        pages = max(1, (total + self.page_size - 1) // self.page_size)
        self.page_label.config(text=f"第 {self.page} / {pages} 页，共 {total} 人")
        self.previous_page.config(state="normal" if self.page > 1 else "disabled")
        self.next_page.config(state="normal" if self.page < pages else "disabled")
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
            score_str = f"{score_val:.1f} 分" if score_val is not None else "-"
            visits_str = f"{int(p.get('completed_visits') or 0)} 次"

            values = (
                p["name"],
                p["gender"],
                f"{p['age']}岁",
                f"{p['height']:.1f}cm" if p.get("height") else "-",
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
        self.page = 1
        if self._search_after_id is not None:
            self.dialog.after_cancel(self._search_after_id)

        def _do():
            self._search_after_id = None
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
            self._set_detail_text(f"已多选 {len(selection)} 位患者：{'、'.join(names[:12])}" + ("..." if len(names) > 12 else ""))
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
        sessions = self.db.get_patient_completed_sessions(patient["id"], ascending=False)
        reports = self.db.get_patient_reports(patient["id"])

        history_desc = "暂无已完成评估"
        if sessions:
            parts = []
            for s in sessions[:4]:
                sc = f"{s['total_score']:.1f}分" if s.get("total_score") is not None else "待分析"
                parts.append(f"第{s['visit_number']}次({str(s['created_time'])[:10]}: {sc})")
            history_desc = " → ".join(reversed(parts))

        text = (
            f"基本信息：{patient['name']}（{patient['gender']}，{patient['age']}岁）  |  "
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
        elif messagebox.askyesno("暂无 PDF 报告", "该患者尚未生成 PDF 评估报告，是否编辑患者信息？", parent=self.dialog):
            self.edit_patient()

    def on_patient_right_click(self, event=None):
        item = self.patient_tree.identify_row(event.y)
        if not item:
            return
        self.patient_tree.selection_set(item)
        patient_id = int(self.patient_tree.item(item)["tags"][0])
        reports = self.db.get_patient_reports(patient_id)

        menu = tk.Menu(self.dialog, tearoff=0)
        menu.add_command(label="✅ 选择此患者", command=self.select_patient)
        menu.add_command(label="✏️ 编辑患者信息", command=self.edit_patient)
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
        menu.add_command(label="🗑️ 删除患者", command=self.delete_patients)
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
        """子对话框关闭后恢复当前窗口焦点与模态句柄，避免 Windows 下点击失灵。"""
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
        dlg = PatientEditDialog(self.dialog, title="新建患者档案")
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
        dlg = PatientEditDialog(self.dialog, title="编辑患者档案", patient_data=self.selected_patient)
        self._restore_modal_focus()
        if dlg.result:
            self.db.update_patient(pid, **dlg.result)
            self.refresh_patient_list()
            self._select_patient_by_id(pid)

    def delete_patients(self):
        selection = self.patient_tree.selection()
        if not selection:
            return
        if not messagebox.askyesno("确认删除", f"确定删除选中的 {len(selection)} 位患者档案吗？", parent=self.dialog):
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
            self.dialog.destroy()

    def close_dialog(self):
        self.selected_patient = None
        self.dialog.destroy()


class PatientEditDialog:
    """新建/编辑患者基本信息对话框（保持医院表单风格）。"""

    def __init__(self, parent, title="患者档案", patient_data=None):
        self.parent = parent
        self.patient_data = patient_data
        self.result = None

        self.dialog = WindowManager.create_managed_window(parent, WindowLevel.DIALOG, title, (460, 430))
        self.dialog.withdraw()
        self.dialog.transient(parent)
        try:
            self.dialog.iconbitmap("icon.ico")
        except Exception:
            pass

        try:
            self._build_ui()
            if patient_data:
                self._fill_data(patient_data)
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

    def _build_ui(self):
        frame = ttk.Frame(self.dialog, padding=18)
        frame.pack(fill="both", expand=True)

        form = ttk.LabelFrame(frame, text="患者基本信息", padding=14)
        form.pack(fill="both", expand=True, pady=(0, 14))

        self.name_var = tk.StringVar()
        self.gender_var = tk.StringVar(value="男")
        self.age_var = tk.StringVar()
        self.height_var = tk.StringVar()
        self.weight_var = tk.StringVar()
        self.phone_var = tk.StringVar()

        self.name_entry = ttk.Entry(form, textvariable=self.name_var, width=28)
        rows = [
            ("姓名 *:", self.name_entry),
            ("性别 *:", ttk.Combobox(form, textvariable=self.gender_var, values=["男", "女"], state="readonly", width=25)),
            ("年龄 (岁) *:", ttk.Entry(form, textvariable=self.age_var, width=28)),
            ("身高 (cm):", ttk.Entry(form, textvariable=self.height_var, width=28)),
            ("体重 (kg):", ttk.Entry(form, textvariable=self.weight_var, width=28)),
            ("联系电话:", ttk.Entry(form, textvariable=self.phone_var, width=28)),
        ]
        for r, (label, widget) in enumerate(rows):
            ttk.Label(form, text=label, font=("Microsoft YaHei UI", 10)).grid(row=r, column=0, sticky="w", pady=5, padx=(0, 10))
            widget.grid(row=r, column=1, sticky="ew", pady=5)
        ttk.Label(form, text="临床备注:", font=("Microsoft YaHei UI", 10)).grid(row=len(rows), column=0, sticky="nw", pady=5, padx=(0, 10))
        self.notes_text = tk.Text(form, height=3, width=28, font=("Microsoft YaHei UI", 9), relief="solid", borderwidth=1)
        self.notes_text.grid(row=len(rows), column=1, sticky="ew", pady=5)
        form.columnconfigure(1, weight=1)

        btns = ttk.Frame(frame)
        btns.pack(fill="x")
        ttk.Button(btns, text="❌ 取消", command=self.dialog.destroy).pack(side="right", padx=(10, 0))
        ttk.Button(btns, text="✅ 保存", command=self._save, style="Success.TButton").pack(side="right")

        self.dialog.bind("<Return>", lambda _e: self._save())
        self.dialog.bind("<Escape>", lambda _e: self.dialog.destroy())

    def _fill_data(self, p):
        self.name_var.set(p.get("name") or "")
        self.gender_var.set(p.get("gender") or "男")
        self.age_var.set(str(p.get("age") or ""))
        if p.get("height") is not None:
            self.height_var.set(str(p["height"]))
        if p.get("weight") is not None:
            self.weight_var.set(str(p["weight"]))
        self.phone_var.set(p.get("phone") or "")
        if p.get("notes"):
            self.notes_text.insert("1.0", p["notes"])

    def _save(self):
        name = self.name_var.get().strip()
        if not name:
            messagebox.showerror("输入错误", "请输入患者姓名", parent=self.dialog)
            return
        try:
            age = int(self.age_var.get().strip())
            if not (1 <= age <= 120):
                raise ValueError
        except ValueError:
            messagebox.showerror("输入错误", "请输入 1-120 之间的有效年龄", parent=self.dialog)
            return

        def opt_float(raw, lo, hi, label):
            txt = raw.strip()
            if not txt:
                return None
            val = float(txt)
            if not (lo <= val <= hi):
                raise ValueError(f"{label}应在 {lo}-{hi} 之间")
            return val

        try:
            height = opt_float(self.height_var.get(), 50, 250, "身高")
            weight = opt_float(self.weight_var.get(), 10, 300, "体重")
        except ValueError as exc:
            messagebox.showerror("输入错误", str(exc), parent=self.dialog)
            return

        self.result = {
            "name": name,
            "gender": self.gender_var.get(),
            "age": age,
            "height": height,
            "weight": weight,
            "phone": self.phone_var.get().strip() or None,
            "notes": self.notes_text.get("1.0", tk.END).strip() or None,
        }
        self.dialog.destroy()
