#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
简洁商业化「软件更新」对话框：
  - 面向终端临床用户，不暴露远程 JSON URL 或协议开关等运维配置
  - 自动拉取内置更新源并展示「当前版本」与「最新版本」
  - 仅当检测到更高远程版本时显示绿色「立即下载更新」按钮（以及更新说明）
  - 下载过程实时显示进度与速率，校验通过后执行 Windows 标准替换/安装升级并重启
"""

from __future__ import annotations

import threading
import tkinter as tk
from tkinter import messagebox, ttk
from typing import Any, Callable, Dict, Optional

from app_version import APP_NAME, APP_PROTOCOL, APP_PUBLISHER, APP_VERSION
from updater import (
    UpdateCheckResult,
    UpdateConfig,
    UpdateManifest,
    apply_update_and_restart,
    check_for_updates,
    download_update_package,
    load_update_config,
)


def _fmt_size(num_bytes: Optional[int]) -> str:
    if not num_bytes or num_bytes <= 0:
        return ""
    mb = num_bytes / (1024.0 * 1024.0)
    if mb >= 1.0:
        return f"{mb:.1f} MB"
    return f"{num_bytes / 1024.0:.0f} KB"


class UpdateDialog:
    """简洁商业化软件更新弹窗（医院纯白蓝字风格）。"""

    def __init__(
        self,
        parent,
        initial_result: Optional[UpdateCheckResult] = None,
        on_ready_to_exit: Optional[Callable[[], None]] = None,
        is_busy_check: Optional[Callable[[], bool]] = None,
        config_path: str = "config.ini",
    ):
        self.parent = parent
        self.on_ready_to_exit = on_ready_to_exit
        self.is_busy_check = is_busy_check
        self.config_path = config_path

        self.cfg: UpdateConfig = load_update_config(self.config_path)
        self.check_result: Optional[UpdateCheckResult] = initial_result
        self.manifest: Optional[UpdateManifest] = initial_result.manifest if initial_result else None

        self._checking = False
        self._downloading = False
        self._downloaded_path = None
        self._cancel_event = threading.Event()
        self._poll_after_id = None

        self.dialog = tk.Toplevel(parent)
        self.dialog.title(f"关于 {APP_NAME}")
        self.dialog.withdraw()
        self.dialog.resizable(False, False)
        self.dialog.transient(parent)
        self.dialog.configure(bg="#ffffff")
        try:
            self.dialog.iconbitmap("icon.ico")
        except Exception:
            pass

        try:
            self._build_ui()
            if initial_result is not None:
                self._apply_check_result(initial_result)
            elif self.cfg.manifest_url:
                self._start_check()
            else:
                self._show_no_update_state(
                    remote_text=f"v{APP_VERSION}",
                    badge_text="已是最新",
                    badge_bg="#eefaf1",
                    badge_fg="#2e7d32",
                    hint="当前已是最新版本，无需更新。",
                )
        except Exception:
            try:
                self.dialog.destroy()
            except Exception:
                pass
            raise

        self.dialog.protocol("WM_DELETE_WINDOW", self._on_close)
        self._fit_and_center()
        self.dialog.deiconify()
        self.dialog.lift()
        self.dialog.focus_force()
        self.dialog.grab_set()
        if self.dialog.winfo_exists():
            self.dialog.wait_window()

    def _fit_and_center(self):
        self.dialog.update_idletasks()
        w = max(460, min(520, self.dialog.winfo_reqwidth()))
        h = max(250, self.dialog.winfo_reqheight())
        sw = self.dialog.winfo_screenwidth()
        sh = self.dialog.winfo_screenheight()
        x = max(0, (sw - w) // 2)
        y = max(0, (sh - h) // 2)
        self.dialog.geometry(f"{w}x{h}+{x}+{y}")

    def _build_ui(self):
        self._root = tk.Frame(self.dialog, bg="#ffffff", padx=24, pady=20)
        self._root.pack(fill="both", expand=True)

        # 1. 顶部产品信息（关于系统）
        tk.Label(
            self._root,
            text=APP_NAME,
            font=("Microsoft YaHei UI", 14, "bold"),
            bg="#ffffff",
            fg="#1976d2",
            anchor="w",
        ).pack(fill="x")
        tk.Label(
            self._root,
            text=f"{APP_PUBLISHER}  ·  {APP_PROTOCOL} 双下肢功能评估协议",
            font=("Microsoft YaHei UI", 9),
            bg="#ffffff",
            fg="#546e7a",
            anchor="w",
        ).pack(fill="x", pady=(2, 8))
        tk.Label(
            self._root,
            text=(
                "适配设备：柔性足底压力传感垫（1650×900mm，32×32共1024点，约45Hz）\n"
                "核心特性：基准标定 + 4 动作评估 · 七维度 100 分 · 双标准对比 · 离线 PDF 报告"
            ),
            font=("Microsoft YaHei UI", 8),
            bg="#ffffff",
            fg="#78909c",
            anchor="w",
            justify="left",
        ).pack(fill="x", pady=(0, 14))

        # 2. 核心版本对比卡片（只展示当前版本与远程最新版本）
        card = tk.Frame(
            self._root,
            bg="#f8fafc",
            highlightbackground="#dce6f1",
            highlightthickness=1,
            padx=16,
            pady=14,
        )
        card.pack(fill="x")

        row_cur = tk.Frame(card, bg="#f8fafc")
        row_cur.pack(fill="x", pady=(0, 8))
        tk.Label(
            row_cur, text="当前版本", font=("Microsoft YaHei UI", 10), bg="#f8fafc", fg="#546e7a"
        ).pack(side="left")
        tk.Label(
            row_cur, text=f"v{APP_VERSION}", font=("Microsoft YaHei UI", 10, "bold"), bg="#f8fafc", fg="#263238"
        ).pack(side="right")

        tk.Frame(card, bg="#e8eef5", height=1).pack(fill="x", pady=(0, 8))

        row_new = tk.Frame(card, bg="#f8fafc")
        row_new.pack(fill="x")
        tk.Label(
            row_new, text="最新版本", font=("Microsoft YaHei UI", 10), bg="#f8fafc", fg="#546e7a"
        ).pack(side="left")

        right_ver = tk.Frame(row_new, bg="#f8fafc")
        right_ver.pack(side="right")
        self.remote_badge = tk.Label(
            right_ver, text="", font=("Microsoft YaHei UI", 8, "bold"),
            bg="#f8fafc", fg="#2e7d32", padx=6, pady=1,
        )
        self.remote_ver_label = tk.Label(
            right_ver, text="正在检查...", font=("Microsoft YaHei UI", 10, "bold"),
            bg="#f8fafc", fg="#1976d2",
        )
        self.remote_ver_label.pack(side="right")

        # 3. 简洁状态提示（一行文字）
        self.status_label = tk.Label(
            self._root,
            text="",
            font=("Microsoft YaHei UI", 9),
            bg="#ffffff",
            fg="#546e7a",
            anchor="w",
            justify="left",
            wraplength=420,
        )
        self.status_label.pack(fill="x", pady=(12, 0))

        # 4. 更新内容说明（默认隐藏，仅发现更高版本且存在更新日志时显示）
        self.notes_section = tk.Frame(self._root, bg="#ffffff")
        self.notes_meta_label = tk.Label(
            self.notes_section, text="更新内容", font=("Microsoft YaHei UI", 9, "bold"),
            bg="#ffffff", fg="#37474f", anchor="w",
        )
        self.notes_meta_label.pack(fill="x", pady=(0, 4))

        notes_box = tk.Frame(
            self.notes_section, bg="#f8fafc",
            highlightbackground="#dce6f1", highlightthickness=1,
        )
        notes_box.pack(fill="both", expand=True)
        self.notes_text = tk.Text(
            notes_box, width=48, height=5, font=("Microsoft YaHei UI", 9),
            wrap=tk.CHAR, relief="flat", bd=0, padx=10, pady=8,
            bg="#f8fafc", fg="#37474f", state="disabled",
        )
        self._notes_sb = ttk.Scrollbar(notes_box, orient="vertical", command=self.notes_text.yview)
        self.notes_text.configure(yscrollcommand=self._notes_sb.set)
        self.notes_text.pack(side="left", fill="both", expand=True)
        self._notes_sb.pack(side="right", fill="y")

        # 5. 下载进度区（默认隐藏，仅点击下载更新后展开）
        self.prog_section = tk.Frame(self._root, bg="#ffffff")
        self.progress_bar = ttk.Progressbar(self.prog_section, mode="determinate", maximum=100)
        self.progress_bar.pack(fill="x")
        self.progress_detail = tk.Label(
            self.prog_section, text="", font=("Microsoft YaHei UI", 8),
            bg="#ffffff", fg="#546e7a", anchor="w",
        )
        self.progress_detail.pack(fill="x", pady=(4, 0))

        # 6. 底部按钮区（无更新时仅显示重新检查与关闭；有更高版本才出现绿色下载按钮）
        self.btn_row = tk.Frame(self._root, bg="#ffffff")
        self.btn_row.pack(fill="x", pady=(18, 0))

        self.check_btn = ttk.Button(
            self.btn_row, text="检查更新", command=self._start_check, style="Hospital.TButton",
        )
        self.check_btn.pack(side="left")

        self.close_btn = ttk.Button(
            self.btn_row, text="关闭", command=self._on_close, style="Hospital.TButton",
        )
        self.close_btn.pack(side="right", padx=(8, 0))

        self.cancel_dl_btn = ttk.Button(
            self.btn_row, text="取消下载", command=self._cancel_download, style="Hospital.TButton",
        )

        self.download_btn = ttk.Button(
            self.btn_row, text="立即下载更新", command=self._start_download, style="Success.TButton",
        )
        # 默认不 pack：仅在远程版本高于本地版本时显示

    def _set_badge(self, text: str = "", bg: str = "#eefaf1", fg: str = "#2e7d32"):
        if text:
            self.remote_badge.config(text=text, bg=bg, fg=fg)
            self.remote_badge.pack(side="right", padx=(0, 8))
        else:
            self.remote_badge.pack_forget()

    def _show_no_update_state(
        self,
        remote_text: str,
        badge_text: str,
        badge_bg: str,
        badge_fg: str,
        hint: str,
        hint_fg: str = "#546e7a",
    ):
        self.remote_ver_label.config(text=remote_text, fg="#263238")
        self._set_badge(badge_text, bg=badge_bg, fg=badge_fg)
        self.status_label.config(text=hint, fg=hint_fg)
        self.notes_section.pack_forget()
        self.prog_section.pack_forget()
        self.download_btn.pack_forget()
        self._fit_and_center()

    def _cancel_poll(self):
        if self._poll_after_id is not None:
            try:
                self.dialog.after_cancel(self._poll_after_id)
            except Exception:
                pass
            self._poll_after_id = None

    def _start_check(self):
        if self._checking or self._downloading:
            return

        self.cfg = load_update_config(self.config_path)
        if not self.cfg.manifest_url:
            self._show_no_update_state(
                remote_text=f"v{APP_VERSION}",
                badge_text="已是最新",
                badge_bg="#eefaf1",
                badge_fg="#2e7d32",
                hint="当前已是最新版本，无需更新。",
            )
            return

        self._checking = True
        self._downloaded_path = None
        self.download_btn.pack_forget()
        self.notes_section.pack_forget()
        self.prog_section.pack_forget()
        self.check_btn.config(state="disabled")
        self.remote_ver_label.config(text="正在检查...", fg="#1976d2")
        self._set_badge("")
        self.status_label.config(text="正在连接更新服务获取最新版本信息...", fg="#1976d2")
        self._fit_and_center()

        state: Dict[str, Any] = {"done": False, "result": None, "error": None}
        lock = threading.Lock()

        def worker():
            try:
                res = check_for_updates(
                    manifest_url=self.cfg.manifest_url,
                    current_version=APP_VERSION,
                    allow_http=self.cfg.allow_http,
                    timeout_sec=self.cfg.timeout_sec,
                )
                with lock:
                    state["result"] = res
            except Exception as exc:
                with lock:
                    state["error"] = str(exc)
            finally:
                with lock:
                    state["done"] = True

        threading.Thread(target=worker, name="update-check-worker", daemon=True).start()

        def poll():
            if not self.dialog.winfo_exists():
                return
            with lock:
                done = state["done"]
                res = state["result"]
                err = state["error"]
            if not done:
                self._poll_after_id = self.dialog.after(60, poll)
                return
            self._poll_after_id = None
            self._checking = False
            self.check_btn.config(state="normal")
            if err:
                self._show_no_update_state(
                    remote_text="未获取到",
                    badge_text="连接失败",
                    badge_bg="#fff1f0",
                    badge_fg="#c62828",
                    hint="暂时无法连接更新服务器，请检查网络后点击“重新检查”。",
                    hint_fg="#c62828",
                )
                return
            self._apply_check_result(res)

        self._poll_after_id = self.dialog.after(60, poll)

    def _apply_check_result(self, res: UpdateCheckResult):
        self.check_result = res
        self.manifest = res.manifest
        if res.has_update and res.manifest is not None:
            m = res.manifest
            self.remote_ver_label.config(text=f"v{m.version}", fg="#2e7d32")
            self._set_badge("重要更新" if m.mandatory else "有新版本", bg="#e8f5e9", fg="#2e7d32")

            meta_bits = []
            if m.release_date:
                meta_bits.append(f"发布日期 {m.release_date}")
            size_txt = _fmt_size(m.size_bytes)
            if size_txt:
                meta_bits.append(f"安装包约 {size_txt}")
            subtitle = "  ·  ".join(meta_bits)
            self.status_label.config(
                text=f"检测到新版本 v{m.version}" + (f"（{subtitle}）" if subtitle else ""),
                fg="#2e7d32",
            )

            if m.release_notes:
                self.notes_text.config(state="normal")
                self.notes_text.delete("1.0", tk.END)
                self.notes_text.insert("1.0", m.release_notes)
                self.notes_text.config(state="disabled")
                self.notes_section.pack(fill="both", expand=True, pady=(10, 0), before=self.btn_row)
            else:
                self.notes_section.pack_forget()

            self.download_btn.config(state="normal", text="立即下载更新")
            self.download_btn.pack(side="right")
            self._fit_and_center()
        else:
            remote_ver = f"v{res.manifest.version}" if res.manifest is not None else f"v{APP_VERSION}"
            self._show_no_update_state(
                remote_text=remote_ver,
                badge_text="已是最新",
                badge_bg="#eefaf1",
                badge_fg="#2e7d32",
                hint="当前软件已是最新版本，无需更新。",
            )

    def _prompt_and_apply_update(self, package_path, manifest: UpdateManifest):
        if not messagebox.askyesno(
            "确认安装更新",
            f"新版本 v{manifest.version} 已下载完成。\n\n"
            "是否立即关闭当前软件并完成更新升级？",
            parent=self.dialog,
        ):
            self.download_btn.config(state="normal", text="立即安装更新")
            self.download_btn.pack(side="right")
            self.status_label.config(text="更新包已就绪，可随时点击“立即安装更新”。", fg="#1976d2")
            return

        try:
            apply_res = apply_update_and_restart(package_path, manifest)
        except Exception as exc:
            self.download_btn.config(state="normal", text="立即下载更新")
            self.download_btn.pack(side="right")
            self.status_label.config(text="启动更新程序失败。", fg="#c62828")
            messagebox.showerror("启动更新失败", str(exc), parent=self.dialog)
            return

        if apply_res.dev_mode_only:
            self.download_btn.config(state="normal", text="立即下载更新")
            self.download_btn.pack(side="right")
            self.status_label.config(text="源码模式：更新包已下载并校验完成。", fg="#1976d2")
            messagebox.showinfo("提示", apply_res.message, parent=self.dialog)
            return

        if apply_res.launched:
            try:
                self.dialog.destroy()
            except Exception:
                pass
            if self.on_ready_to_exit is not None:
                self.on_ready_to_exit()

    def _start_download(self):
        if self._downloading or self.manifest is None:
            return
        if self.is_busy_check and self.is_busy_check():
            messagebox.showwarning(
                "正在检测中",
                "当前正在进行患者检测或报告生成，请完成后再执行软件更新，以免丢失采集数据。",
                parent=self.dialog,
            )
            return
        if self._downloaded_path is not None and self._downloaded_path.is_file():
            self._prompt_and_apply_update(self._downloaded_path, self.manifest)
            return

        self._downloading = True
        self._cancel_event.clear()
        self.download_btn.pack_forget()
        self.check_btn.config(state="disabled")
        self.close_btn.config(state="disabled")
        self.cancel_dl_btn.config(state="normal")
        self.cancel_dl_btn.pack(side="right")

        self.progress_bar["value"] = 0
        self.progress_detail.config(text="正在连接下载服务器...")
        self.prog_section.pack(fill="x", pady=(12, 0), before=self.btn_row)
        self.status_label.config(text=f"正在下载新版本 v{self.manifest.version}，请稍候...", fg="#1976d2")
        self._fit_and_center()

        state: Dict[str, Any] = {
            "done": False, "path": None, "error": None,
            "downloaded": 0, "total": int(self.manifest.size_bytes or 0), "speed": 0.0,
        }
        lock = threading.Lock()
        manifest = self.manifest

        def on_progress(dl: int, total: int, speed: float):
            with lock:
                state["downloaded"] = dl
                state["total"] = total
                state["speed"] = speed

        def worker():
            try:
                path = download_update_package(
                    manifest=manifest,
                    allow_http=self.cfg.allow_http,
                    timeout_sec=max(30.0, self.cfg.timeout_sec),
                    cancel=self._cancel_event,
                    progress=on_progress,
                )
                with lock:
                    state["path"] = path
            except Exception as exc:
                with lock:
                    state["error"] = str(exc)
            finally:
                with lock:
                    state["done"] = True

        threading.Thread(target=worker, name="update-download-worker", daemon=True).start()

        def poll():
            if not self.dialog.winfo_exists():
                return
            with lock:
                done = state["done"]
                dl = state["downloaded"]
                total = state["total"]
                speed = state["speed"]
                path = state["path"]
                err = state["error"]

            if total > 0:
                pct = min(100.0, dl / float(total) * 100.0)
                self.progress_bar["value"] = pct
                speed_txt = _fmt_size(int(speed))
                self.progress_detail.config(
                    text=f"已下载 {pct:.1f}%（{_fmt_size(dl)} / {_fmt_size(total)}）"
                    + (f"  ·  {speed_txt}/s" if speed_txt else "")
                )
            elif dl > 0:
                speed_txt = _fmt_size(int(speed))
                self.progress_detail.config(
                    text=f"已下载 {_fmt_size(dl)}" + (f"  ·  {speed_txt}/s" if speed_txt else "")
                )

            if not done:
                self._poll_after_id = self.dialog.after(70, poll)
                return

            self._poll_after_id = None
            self._downloading = False
            self.cancel_dl_btn.pack_forget()
            self.check_btn.config(state="normal")
            self.close_btn.config(state="normal")

            if err:
                self.download_btn.config(state="normal", text="立即下载更新")
                self.download_btn.pack(side="right")
                if self._cancel_event.is_set():
                    self.status_label.config(text="已取消下载更新。", fg="#d48806")
                else:
                    self.status_label.config(text="下载失败，请稍后重试。", fg="#c62828")
                    messagebox.showerror("下载更新失败", err, parent=self.dialog)
                self._fit_and_center()
                return

            self._downloaded_path = path
            self.progress_bar["value"] = 100
            self.progress_detail.config(text="下载完成并已通过安全校验")
            self.status_label.config(text=f"v{manifest.version} 已准备就绪，即将安装更新...", fg="#2e7d32")
            self._prompt_and_apply_update(path, manifest)

        self._poll_after_id = self.dialog.after(70, poll)

    def _cancel_download(self):
        self._cancel_event.set()
        self.cancel_dl_btn.config(state="disabled")
        self.status_label.config(text="正在取消下载...", fg="#d48806")

    def _on_close(self):
        if self._downloading:
            if not messagebox.askyesno("取消下载", "正在下载更新包，确定取消并关闭吗？", parent=self.dialog):
                return
            self._cancel_event.set()
        self._cancel_poll()
        self.dialog.destroy()


AboutSystemDialog = UpdateDialog
