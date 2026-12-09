#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
商业化桌面端运行期基础设施：
  - Windows 单实例互斥锁（防止诊室误双击多开导致串口与 SQLite 争抢）
  - 脱敏滚动崩溃日志（RotatingFileHandler 2 MB × 5）
  - 全局未捕获异常兜底（sys / threading / Tk 回调）
  - 临时缓存与残留 .part / .bak 文件清理
"""

from __future__ import annotations

import ctypes
from datetime import datetime, timedelta
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import sys
import threading
import traceback
from typing import Optional, Tuple

from security_utils import mask_sensitive_text


ERROR_ALREADY_EXISTS = 183
ERROR_ACCESS_DENIED = 5
DEFAULT_MUTEX_BASENAME = "SarcopeniaApp_SingleInstance_V2"


class _SanitizingFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        return mask_sensitive_text(super().format(record))


class SingleInstanceGuard:
    """跨进程 Windows Named Mutex 单实例保护器（优先 Global\\，受限账户自动降级 Local\\）。"""

    def __init__(self, basename: str = DEFAULT_MUTEX_BASENAME):
        self.basename = basename
        self._handle: Optional[int] = None
        self.active_mutex_name: Optional[str] = None

    def acquire(self) -> bool:
        """尝试获取单实例锁。成功返回 True，若已有实例在运行返回 False。"""
        if self._handle is not None:
            return True
        if sys.platform != "win32":
            return True

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_bool, ctypes.c_wchar_p]
        kernel32.CreateMutexW.restype = ctypes.c_void_p
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        kernel32.CloseHandle.restype = ctypes.c_bool

        candidates = (
            [self.basename]
            if self.basename.startswith(("Global\\", "Local\\"))
            else [f"Global\\{self.basename}", f"Local\\{self.basename}"]
        )

        for name in candidates:
            ctypes.set_last_error(0)
            handle = kernel32.CreateMutexW(None, True, name)
            err = ctypes.get_last_error()
            if handle:
                if err == ERROR_ALREADY_EXISTS:
                    kernel32.CloseHandle(handle)
                    return False
                self._handle = int(handle)
                self.active_mutex_name = name
                return True
            if err == ERROR_ACCESS_DENIED:
                continue
            # 其他未知错误不阻塞启动，继续尝试下一个命名空间
            continue
        return True

    def release(self) -> None:
        if self._handle is None:
            return
        if sys.platform == "win32":
            try:
                kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
                kernel32.ReleaseMutex.argtypes = [ctypes.c_void_p]
                kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
                kernel32.ReleaseMutex(ctypes.c_void_p(self._handle))
                kernel32.CloseHandle(ctypes.c_void_p(self._handle))
            except Exception:
                pass
        self._handle = None
        self.active_mutex_name = None

    def __enter__(self) -> "SingleInstanceGuard":
        return self

    def __exit__(self, _exc_type, _exc_val, _exc_tb) -> None:
        self.release()


def setup_runtime_logging(log_dir: str | Path = "logs", filename: str = "sarcopenia_runtime.log") -> Path:
    """初始化脱敏滚动文件日志（2 MB × 5 份），返回日志文件路径。"""
    target_dir = Path(log_dir)
    target_dir.mkdir(parents=True, exist_ok=True)
    log_path = target_dir / filename

    logger = logging.getLogger("sarcopenia.runtime")
    logger.setLevel(logging.INFO)
    logger.propagate = False

    resolved_target = str(log_path.resolve())
    for handler in list(logger.handlers):
        if isinstance(handler, RotatingFileHandler) and getattr(handler, "baseFilename", "") == resolved_target:
            return log_path

    handler = RotatingFileHandler(
        resolved_target,
        maxBytes=2 * 1024 * 1024,
        backupCount=5,
        encoding="utf-8",
    )
    handler.setFormatter(_SanitizingFormatter("%(asctime)s [%(levelname)s] %(message)s"))
    logger.addHandler(handler)
    return log_path


def install_global_exception_hooks(root=None, log_path: Optional[Path] = None) -> Path:
    """安装 sys / threading / Tkinter 全局未捕获异常钩子，防止打包后静默闪退。"""
    effective_log = log_path or setup_runtime_logging()
    logger = logging.getLogger("sarcopenia.runtime")
    dialog_lock = threading.Lock()
    state = {"showing": False}

    def _record_and_notify(source: str, exc_type, exc_value, exc_tb, allow_dialog: bool = False):
        if issubclass(exc_type, KeyboardInterrupt):
            return
        tb_text = "".join(traceback.format_exception(exc_type, exc_value, exc_tb))
        logger.error("未捕获异常 [%s]:\n%s", source, tb_text)

        if allow_dialog:
            with dialog_lock:
                if state["showing"]:
                    return
                state["showing"] = True
            try:
                from tkinter import messagebox
                messagebox.showerror(
                    "系统运行异常",
                    f"发生未预期的运行错误：\n{mask_sensitive_text(str(exc_value) or exc_type.__name__)}\n\n"
                    f"诊断日志已安全保存至：\n{effective_log}",
                    parent=root if (root is not None and root.winfo_exists()) else None,
                )
            except Exception:
                pass
            finally:
                with dialog_lock:
                    state["showing"] = False

    def _sys_hook(exc_type, exc_value, exc_tb):
        _record_and_notify("main", exc_type, exc_value, exc_tb, allow_dialog=True)

    def _thread_hook(args):
        _record_and_notify(
            f"thread:{getattr(args.thread, 'name', 'unknown')}",
            args.exc_type,
            args.exc_value,
            args.exc_traceback,
            allow_dialog=False,
        )

    sys.excepthook = _sys_hook
    threading.excepthook = _thread_hook

    if root is not None:
        def _tk_callback_exception(exc_type, exc_value, exc_tb):
            _record_and_notify("tk-callback", exc_type, exc_value, exc_tb, allow_dialog=True)

        root.report_callback_exception = _tk_callback_exception

    return effective_log


def cleanup_temp_cache_files(
    tmp_dir: str | Path = "tmp",
    updates_dir: str | Path = "updates",
    stale_hours: int = 24,
) -> Tuple[int, int]:
    """
    安全清理无用的临时缓存文件（仅清理中断残留 .part、临时报告 .html、更新暂存旧包与 .bak），
    绝不删除已生成的正式 PDF 报告和 SQLite 数据库。
    返回：(删除文件数量, 释放字节数)。
    """
    removed = 0
    freed = 0
    cutoff = datetime.now() - timedelta(hours=max(0, int(stale_hours)))

    def _try_remove(p: Path):
        nonlocal removed, freed
        try:
            size = p.stat().st_size
            p.unlink()
            removed += 1
            freed += size
        except OSError:
            pass

    tmp_root = Path(tmp_dir)
    if tmp_root.is_dir():
        for p in tmp_root.rglob("*"):
            if not p.is_file():
                continue
            low = p.name.lower()
            if low.endswith(".part") or low.endswith(".tmp"):
                _try_remove(p)
            elif low.endswith(".html") and p.parent.name.lower() == "reports":
                # 仅当同名 PDF 已存在时安全清理旧版遗留的明文 HTML 副本
                if p.with_suffix(".pdf").is_file():
                    _try_remove(p)

    upd_root = Path(updates_dir)
    if upd_root.is_dir():
        for p in upd_root.rglob("*"):
            if not p.is_file():
                continue
            try:
                mtime = datetime.fromtimestamp(p.stat().st_mtime)
            except OSError:
                continue
            if p.name.lower().endswith((".part", ".ps1", ".bak")) or mtime < cutoff:
                _try_remove(p)

    # 清理工作目录下残留的升级 .bak 文件
    cwd = Path.cwd()
    for p in cwd.glob("*.bak"):
        if p.is_file():
            _try_remove(p)

    return removed, freed
