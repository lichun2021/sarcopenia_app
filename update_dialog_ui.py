#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
医院风格「检查更新与在线升级」桌面对话框。

交互流程：
  1. 支持展示已配置的远程 JSON 清单地址（也可在界面中修改并自动写入 config.ini [UPDATE]）
  2. 点击「检查更新」（或由启动静默检测带入新版本结果）比较远程版本号与本地 APP_VERSION
  3. 当远程版本号高于本地时，显示绿色「⬇️ 下载并更新」按钮与完整更新说明
  4. 下载过程在后台线程流式执行，主线程轻量轮询刷新进度条/速率/校验状态，支持随时取消
  5. 下载并通过 SHA-256 与文件头校验后，安全关闭设备与主窗口并调用 Windows 替换重启流程
"""

from __future__ import annotations

import threading
import tkinter as tk
from tkinter import messagebox, ttk
from typing import Any, Callable, Dict, Optional

from app_version import APP_NAME, APP_VERSION
from updater import (
    UpdateCheckResult,
    UpdateConfig,
    UpdateManifest,
    apply_update_and_restart,
    check_for_updates,
    download_update_package,
    load_update_config,
    save_update_config,
)


def _fmt_size(num_bytes: int) -> str:
    if num_bytes <= 0:
        return "未知"
    mb = num_bytes / (1024.0 * 1024.0)
    if mb >= 1.0:
        return f"{mb:.2f} MB"
    return f"{num_bytes / 1024.0:.1f} KB"


class UpdateDialog:
    """软件更新检查与下载安装弹窗（医院纯白蓝字风格）。"""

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
        self._cancel_event = threading.Event()
        self._poll_after_id = None

        self.dialog = tk.Toplevel(parent)
        self.dialog.title(f"🔄 软件更新 - {APP_NAME}")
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
                self._set_status("请先填写远程更新清单 JSON 地址，然后点击【检查更新】。", "#607d8b")
        except Exception:
            try:
                self.dialog.destroy()
            except Exception:
                pass
            raise

        self.dialog.protocol("WM_DELETE_WINDOW", self._on_close)
        self._center()
        self.dialog.deiconify()
        self.dialog.lift()
        self.dialog.focus_force()
        self.dialog.grab_set()
        if self.dialog.winfo_exists():
            self.dialog.wait_window()

    def _center(self):
        self.dialog.update_idletasks()
        w = max(560, self.dialog.winfo_reqwidth() + 12)
        h = max(440, self.dialog.winfo_reqheight() + 12)
        sw = self.dialog.winfo_screenwidth()
        sh = self.dialog.winfo_screenheight()
        w = min(w, max(500, sw - 60))
        h = min(h, max(380, sh - 80))
        x = max(0, (sw - w) // 2)
        y = max(0, (sh - h) // 2)
        self.dialog.geometry(f"{w}x{h}+{x}+{y}")

    def _build_ui(self):
        root = ttk.Frame(self.dialog, padding="16 14 16 14", style="Hospital.TFrame")
        root.pack(fill="both", expand=True)

        # 1. 顶部版本状态头
        top = ttk.Frame(root, style="Hospital.TFrame")
        top.pack(fill="x", pady=(0, 10))
        tk.Label(
            top, text=f"{APP_NAME} · 在线升级",
            font=("Microsoft YaHei UI", 13, "bold"), bg="#ffffff", fg="#1976d2",
        ).pack(side="left")
        tk.Label(
            top, text=f"当前版本：v{APP_VERSION}",
            font=("Microsoft YaHei UI", 10, "bold"), bg="#e3f2fd", fg="#1565c0", padx=8, pady=2,
        ).pack(side="right")

        # 2. 更新源配置卡片（支持界面直接填写 JSON URL 并保存到 config.ini）
        src_frame = ttk.LabelFrame(root, text="更新清单源（远程 JSON 地址）", padding="10 8 10 8", style="Hospital.TLabelframe")
        src_frame.pack(fill="x", pady=(0, 10))

        url_row = ttk.Frame(src_frame, style="Hospital.TFrame")
        url_row.pack(fill="x")
        self.url_var = tk.StringVar(value=self.cfg.manifest_url)
        self.url_entry = ttk.Entry(url_row, textvariable=self.url_var, width=52)
        self.url_entry.pack(side="left", fill="x", expand=True, padx=(0, 8))
        self.check_btn = ttk.Button(url_row, text="🔍 检查更新", command=self._start_check, style="Hospital.TButton")
        self.check_btn.pack(side="right")

        opt_row = ttk.Frame(src_frame, style="Hospital.TFrame")
        opt_row.pack(fill="x", pady=(6, 0))
        self.allow_http_var = tk.BooleanVar(value=self.cfg.allow_http)
        self.allow_http_cb = ttk.Checkbutton(
            opt_row, text="允许内网 HTTP 更新源（公网部署请保持取消，仅用 HTTPS）",
            variable=self.allow_http_var,
        )
        self.allow_http_cb.pack(side="left")

        # 3. 远程版本信息与更新日志
        info_frame = ttk.LabelFrame(root, text="版本比对与更新说明", padding="10 8 10 8", style="Hospital.TLabelframe")
        info_frame.pack(fill="both", expand=True, pady=(0, 10))

        self.status_label = tk.Label(
            info_frame, text="正在准备检查更新...",
            font=("Microsoft YaHei UI", 10, "bold"), bg="#ffffff", fg="#1976d2",
            anchor="w", justify="left", wraplength=500,
        )
        self.status_label.pack(fill="x", pady=(0, 6))

        self.meta_label = tk.Label(
            info_frame, text="",
            font=("Microsoft YaHei UI", 9), bg="#ffffff", fg="#546e7a",
            anchor="w", justify="left",
        )
        self.meta_label.pack(fill="x", pady=(0, 6))

        notes_wrap = ttk.Frame(info_frame, style="Hospital.TFrame")
        notes_wrap.pack(fill="both", expand=True)
        self.notes_text = tk.Text(
            notes_wrap, width=58, height=7, font=("Microsoft YaHei UI", 9),
            wrap=tk.CHAR, relief="solid", bd=1, bg="#f8fafc", fg="#2c3e50", state="disabled",
        )
        sb = ttk.Scrollbar(notes_wrap, orient="vertical", command=self.notes_text.yview)
        self.notes_text.configure(yscrollcommand=sb.set)
        self.notes_text.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")

        # 4. 下载进度区
        prog_frame = ttk.Frame(root, style="Hospital.TFrame")
        prog_frame.pack(fill="x", pady=(0, 10))
        self.progress_bar = ttk.Progressbar(prog_frame, mode="determinate", maximum=100)
        self.progress_bar.pack(fill="x")
        self.progress_detail = tk.Label(
            prog_frame, text="", font=("Consolas", 9), bg="#ffffff", fg="#455a64", anchor="w",
        )
        self.progress_detail.pack(fill="x", pady=(3, 0))

        # 5. 底部按钮区（发现更高版本才显示并启用绿色下载更新按钮）
        btn_row = ttk.Frame(root, style="Hospital.TFrame")
        btn_row.pack(fill="x")

        self.close_btn = ttk.Button(btn_row, text="关闭", command=self._on_close, style="Hospital.TButton")
        self.close_btn.pack(side="right", padx=(8, 0))

        self.cancel_dl_btn = ttk.Button(
            btn_row, text="⏹ 取消下载", command=self._cancel_download, style="Hospital.TButton",
        )

        self.download_btn = ttk.Button(
            btn_row, text="⬇️ 下载并更新", command=self._start_download, style="Success.TButton",
        )
        # 默认隐藏，仅在确认远程版本高于本地时出现

    def _set_status(self, text: str, fg: str = "#1976d2"):
        self.status_label.config(text=text, fg=fg)

    def _set_notes(self, text: str):
        self.notes_text.config(state="normal")
        self.notes_text.delete("1.0", tk.END)
        self.notes_text.insert("1.0", text or "（暂无更新说明）")
        self.notes_text.config(state="disabled")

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
        url = self.url_var.get().strip()
        if not url:
            messagebox.showwarning("未填写更新地址", "请先输入远程更新清单 JSON 地址（例如 https://.../latest.json）。", parent=self.dialog)
            return

        # 持久化用户输入的更新源配置
        self.cfg.manifest_url = url
        self.cfg.allow_http = bool(self.allow_http_var.get())
        try:
            save_update_config(self.cfg, self.config_path)
        except Exception:
            pass

        self._checking = True
        self.download_btn.pack_forget()
        self.check_btn.config(state="disabled")
        self.url_entry.config(state="disabled")
        self._set_status("🔄 正在连接远程服务器检查最新版本...", "#1976d2")
        self.meta_label.config(text="")
        self.progress_bar["value"] = 0
        self.progress_detail.config(text="")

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
            self.url_entry.config(state="normal")
            if err:
                self._set_status(f"❌ 检查更新失败：{err}", "#dc3545")
                self._set_notes("请检查网络连接与远程 JSON 地址是否正确。")
                return
            self._apply_check_result(res)

        self._poll_after_id = self.dialog.after(60, poll)

    def _apply_check_result(self, res: UpdateCheckResult):
        self.check_result = res
        self.manifest = res.manifest
        if res.has_update and res.manifest is not None:
            m = res.manifest
            badge = "（重要推荐更新）" if m.mandatory else ""
            self._set_status(f"🎉 发现新版本：v{m.version}{badge}（当前 v{res.current_version}）", "#28a745")
            mode_cn = {"exe": "直接替换 EXE 并重启", "installer": "运行 Windows 安装程序", "zip": "更新程序目录并重启"}.get(m.package_type, m.package_type)
            parts = [f"升级方式：{mode_cn}"]
            if m.release_date:
                parts.append(f"发布日期：{m.release_date}")
            if m.size_bytes:
                parts.append(f"包体积：{_fmt_size(m.size_bytes)}")
            parts.append("SHA-256 校验：已启用" if m.sha256 else "SHA-256 校验：未配置")
            self.meta_label.config(text="  |  ".join(parts))
            self._set_notes(m.release_notes or f"版本 v{m.version} 已发布，点击下方【⬇️ 下载并更新】即可自动升级。")
            self.download_btn.config(state="normal", text=f"⬇️ 下载并更新至 v{m.version}")
            self.download_btn.pack(side="right")
        else:
            self._set_status(f"✅ {res.message}", "#28a745")
            if res.manifest is not None:
                self.meta_label.config(text=f"远程最新版本：v{res.manifest.version}  |  无需升级")
                self._set_notes(res.manifest.release_notes or "当前软件已为最新版本。")
            self.download_btn.pack_forget()

    def _start_download(self):
        if self._downloading or self.manifest is None:
            return
        if self.is_busy_check and self.is_busy_check():
            messagebox.showwarning(
                "检测正在进行",
                "当前正在进行患者检测或报告生成，请先完成并关闭当前检测后再执行软件更新，以免丢失采集数据。",
                parent=self.dialog,
            )
            return

        self._downloading = True
        self._cancel_event.clear()
        self.download_btn.config(state="disabled")
        self.check_btn.config(state="disabled")
        self.url_entry.config(state="disabled")
        self.allow_http_cb.config(state="disabled")
        self.close_btn.config(state="disabled")
        self.cancel_dl_btn.pack(side="right", padx=(0, 8))
        self._set_status(f"⬇️ 正在下载 v{self.manifest.version} 更新包，请勿关闭电源...", "#1976d2")
        self.progress_bar["value"] = 0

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
                self.progress_detail.config(
                    text=f"进度：{pct:5.1f}%  |  {_fmt_size(dl)} / {_fmt_size(total)}  |  速度：{_fmt_size(int(speed))}/s"
                )
            elif dl > 0:
                self.progress_detail.config(text=f"已下载：{_fmt_size(dl)}  |  速度：{_fmt_size(int(speed))}/s")

            if not done:
                self._poll_after_id = self.dialog.after(70, poll)
                return

            self._poll_after_id = None
            self._downloading = False
            self.cancel_dl_btn.pack_forget()
            self.check_btn.config(state="normal")
            self.url_entry.config(state="normal")
            self.allow_http_cb.config(state="normal")
            self.close_btn.config(state="normal")

            if err:
                self.download_btn.config(state="normal")
                if self._cancel_event.is_set():
                    self._set_status("⏹️ 已取消下载更新。", "#d48806")
                else:
                    self._set_status(f"❌ 下载或校验失败：{err}", "#dc3545")
                    messagebox.showerror("更新下载失败", err, parent=self.dialog)
                return

            self.progress_bar["value"] = 100
            self._set_status("✅ 下载并校验完成，正在准备替换更新...", "#28a745")
            if not messagebox.askyesno(
                "确认立即安装更新",
                f"新版本 v{manifest.version} 已下载并通过完整性校验！\n\n"
                "点击【是】将立即关闭当前程序、完成 Windows 替换升级并自动重启。\n"
                "点击【否】暂不安装。",
                parent=self.dialog,
            ):
                self.download_btn.config(state="normal")
                self._set_status("⏸️ 更新包已就绪，可随时再次点击安装。", "#1976d2")
                return

            try:
                apply_res = apply_update_and_restart(path, manifest)
            except Exception as exc:
                self.download_btn.config(state="normal")
                self._set_status(f"❌ 启动更新程序失败：{exc}", "#dc3545")
                messagebox.showerror("启动更新失败", str(exc), parent=self.dialog)
                return

            if apply_res.dev_mode_only:
                self.download_btn.config(state="normal")
                self._set_status("ℹ️ 源码开发模式：更新包已下载校验完成。", "#1976d2")
                messagebox.showinfo("开发模式提示", apply_res.message, parent=self.dialog)
                return

            if apply_res.launched:
                try:
                    self.dialog.destroy()
                except Exception:
                    pass
                if self.on_ready_to_exit is not None:
                    self.on_ready_to_exit()

        self._poll_after_id = self.dialog.after(70, poll)

    def _cancel_download(self):
        self._cancel_event.set()
        self.cancel_dl_btn.config(state="disabled")
        self._set_status("⏳ 正在取消下载...", "#d48806")

    def _on_close(self):
        if self._downloading:
            if not messagebox.askyesno("取消下载", "正在下载更新包，确定取消并关闭窗口吗？", parent=self.dialog):
                return
            self._cancel_event.set()
        self._cancel_poll()
        self.dialog.destroy()
