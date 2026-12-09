#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""自动更新引擎与更新弹窗端到端离线测试（含本地 HTTP 服务器与真实 PowerShell 原子替换验证）。"""

from __future__ import annotations

import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
import zipfile

from updater import (
    UpdateConfig,
    apply_update_and_restart,
    build_windows_swap_script,
    check_for_updates,
    compare_versions,
    download_update_package,
    is_newer_version,
    load_update_config,
    save_update_config,
    validate_update_url,
)


def _make_zip_bytes(entries: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return buf.getvalue()


class UpdaterTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

        self.fake_exe_bytes = b"MZ" + b"SARCOPENIA_V2_1_0_BINARY_PAYLOAD_" * 200
        self.fake_exe_sha = hashlib.sha256(self.fake_exe_bytes).hexdigest()
        # 使用不可压缩随机载荷确保测试 ZIP 大于 4KB，真实测试 Zip-Slip 与合法 ZIP 校验路径
        import random
        zip_payload = b"MZ" + random.Random(42).randbytes(4096)
        self.good_zip_bytes = _make_zip_bytes({
            "SarcopeniaApp/SarcopeniaApp.exe": zip_payload,
            "SarcopeniaApp/readme.txt": b"v2.1.0",
        })
        self.good_zip_sha = hashlib.sha256(self.good_zip_bytes).hexdigest()
        self.slip_zip_bytes = _make_zip_bytes({"../evil.txt": zip_payload})
        self.not_pe_bytes = b"<html>404 Not Found</html>" * 100

        routes: dict[str, bytes] = {}
        self.routes = routes

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self_h):
                body = routes.get(self_h.path)
                if body is None:
                    self_h.send_response(404)
                    self_h.end_headers()
                    return
                self_h.send_response(200)
                self_h.send_header("Content-Length", str(len(body)))
                self_h.send_header("Content-Type", "application/json" if self_h.path.endswith(".json") else "application/octet-stream")
                self_h.end_headers()
                self_h.wfile.write(body)

            def log_message(self_h, format, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        self.base_url = f"http://127.0.0.1:{self.port}"
        self.server_thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.server_thread.start()

        routes["/app.exe"] = self.fake_exe_bytes
        routes["/good.zip"] = self.good_zip_bytes
        routes["/slip.zip"] = self.slip_zip_bytes
        routes["/bad_magic.exe"] = self.not_pe_bytes
        routes["/latest.json"] = json.dumps({
            "version": "2.1.0",
            "download_url": f"{self.base_url}/app.exe",
            "package_type": "exe",
            "sha256": self.fake_exe_sha,
            "size_bytes": len(self.fake_exe_bytes),
            "release_date": "2026-12-10",
            "release_notes": "修复若干问题并优化体验",
        }).encode("utf-8")
        routes["/same.json"] = json.dumps({
            "version": "2.0.0",
            "download_url": f"{self.base_url}/app.exe",
        }).encode("utf-8")
        routes["/tampered.json"] = json.dumps({
            "version": "2.1.0",
            "download_url": f"{self.base_url}/app.exe",
            "sha256": "0" * 64,
        }).encode("utf-8")
        routes["/bad_magic.json"] = json.dumps({
            "version": "2.1.0",
            "download_url": f"{self.base_url}/bad_magic.exe",
            "package_type": "exe",
        }).encode("utf-8")
        routes["/slip_zip.json"] = json.dumps({
            "version": "2.1.0",
            "download_url": f"{self.base_url}/slip.zip",
            "package_type": "zip",
        }).encode("utf-8")
        routes["/good_zip.json"] = json.dumps({
            "version": "2.1.0",
            "download_url": f"{self.base_url}/good.zip",
            "package_type": "zip",
            "sha256": self.good_zip_sha,
        }).encode("utf-8")

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.tmp.cleanup()

    def test_semver_comparison_and_url_security(self):
        self.assertTrue(is_newer_version("2.10.0", "2.2.0"))
        self.assertTrue(is_newer_version("v2.0.1", "2.0.0"))
        self.assertFalse(is_newer_version("2.0.0", "2.0.0"))
        self.assertFalse(is_newer_version("1.9.9", "2.0.0"))
        self.assertEqual(compare_versions("2.1", "2.1.0"), 0)
        self.assertLess(compare_versions("2.1.0-beta", "2.1.0"), 0)

        with self.assertRaises(ValueError):
            validate_update_url("http://example.com/latest.json", allow_http=False)
        with self.assertRaises(ValueError):
            validate_update_url("file:///C:/Windows/win.ini", allow_http=True)
        self.assertEqual(validate_update_url("https://example.com/latest.json"), "https://example.com/latest.json")
        self.assertEqual(validate_update_url("http://127.0.0.1/latest.json", allow_http=True), "http://127.0.0.1/latest.json")

    def test_config_roundtrip(self):
        cfg_file = self.root / "config.ini"
        cfg_file.write_text("[DEBUG]\nenable_debug = true\n", encoding="utf-8")
        save_update_config(
            UpdateConfig(manifest_url="https://updates.example.com/latest.json", auto_check_on_startup=False, allow_http=True, timeout_sec=15),
            cfg_file,
        )
        loaded = load_update_config(cfg_file)
        self.assertEqual(loaded.manifest_url, "https://updates.example.com/latest.json")
        self.assertFalse(loaded.auto_check_on_startup)
        self.assertTrue(loaded.allow_http)
        self.assertEqual(loaded.timeout_sec, 15.0)

    def test_remote_check_download_verify_and_tamper_rejection(self):
        # 1. 同版本无需更新
        same = check_for_updates(f"{self.base_url}/same.json", current_version="2.0.0", allow_http=True)
        self.assertFalse(same.has_update)

        # 2. 更高版本发现更新并完整流式下载 + SHA-256 校验通过
        res = check_for_updates(f"{self.base_url}/latest.json", current_version="2.0.0", allow_http=True)
        self.assertTrue(res.has_update)
        self.assertEqual(res.manifest.version, "2.1.0")
        prog_calls = []
        dl_path = download_update_package(
            res.manifest, dest_dir=self.root / "dl", allow_http=True,
            progress=lambda d, t, s: prog_calls.append((d, t)),
        )
        self.assertTrue(dl_path.is_file())
        self.assertEqual(dl_path.read_bytes(), self.fake_exe_bytes)
        self.assertTrue(prog_calls)

        # 3. 篡改 SHA-256 必须拦截并清理残留文件
        tampered = check_for_updates(f"{self.base_url}/tampered.json", current_version="2.0.0", allow_http=True)
        with self.assertRaises(ValueError):
            download_update_package(tampered.manifest, dest_dir=self.root / "dl_bad", allow_http=True)
        self.assertEqual(list((self.root / "dl_bad").glob("*")), [])

        # 4. 非 PE (缺 MZ 头) 拦截
        bad_magic = check_for_updates(f"{self.base_url}/bad_magic.json", current_version="2.0.0", allow_http=True)
        with self.assertRaises(ValueError):
            download_update_package(bad_magic.manifest, dest_dir=self.root / "dl_magic", allow_http=True)

        # 5. Zip-Slip 恶意压缩包拦截，合法 ZIP 通过
        slip = check_for_updates(f"{self.base_url}/slip_zip.json", current_version="2.0.0", allow_http=True)
        with self.assertRaises(ValueError):
            download_update_package(slip.manifest, dest_dir=self.root / "dl_slip", allow_http=True)

        good_zip = check_for_updates(f"{self.base_url}/good_zip.json", current_version="2.0.0", allow_http=True)
        zip_path = download_update_package(good_zip.manifest, dest_dir=self.root / "dl_zip", allow_http=True)
        self.assertTrue(zip_path.is_file())

    def test_dev_mode_guard_and_windows_atomic_exe_swap_script(self):
        res = check_for_updates(f"{self.base_url}/latest.json", current_version="2.0.0", allow_http=True)
        dl_path = download_update_package(res.manifest, dest_dir=self.root / "dl", allow_http=True)

        # 源码运行模式绝不覆盖 python.exe
        dev_res = apply_update_and_restart(dl_path, res.manifest, force_frozen=False)
        self.assertFalse(dev_res.launched)
        self.assertTrue(dev_res.dev_mode_only)

        # 在真实 Windows PowerShell 上验证原子替换脚本确实将旧 EXE 替换为新 EXE 并保留 .bak
        if sys.platform == "win32":
            install_dir = self.root / "install"
            install_dir.mkdir()
            old_exe = install_dir / "SarcopeniaApp.exe"
            old_bytes = b"MZ_OLD_V2_0_0_CONTENT"
            old_exe.write_bytes(old_bytes)

            script_txt = build_windows_swap_script(
                pid=99999999,  # 不存在的 PID，脚本立即跳过等待进入替换
                target_exe=old_exe,
                new_package=dl_path,
                package_type="exe",
                relaunch=False,
            )
            ps1 = self.root / "test_swap.ps1"
            ps1.write_text(script_txt, encoding="utf-8-sig")
            proc = subprocess.run(
                ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(ps1)],
                capture_output=True, text=True, timeout=20,
            )
            self.assertEqual(proc.returncode, 0, f"PowerShell 替换脚本失败: {proc.stderr}")
            self.assertEqual(old_exe.read_bytes(), self.fake_exe_bytes)
            self.assertEqual(old_exe.with_suffix(".exe.bak").read_bytes(), old_bytes)
            self.assertFalse(dl_path.exists())
            self.assertFalse(ps1.exists())

    def test_update_dialog_shows_download_button_only_for_higher_version(self):
        import tkinter as tk
        from update_dialog_ui import UpdateDialog

        res_new = check_for_updates(f"{self.base_url}/latest.json", current_version="2.0.0", allow_http=True)
        res_same = check_for_updates(f"{self.base_url}/same.json", current_version="2.0.0", allow_http=True)

        root = tk.Tk()
        root.withdraw()
        self.addCleanup(root.destroy)
        cfg_file = self.root / "ui_cfg.ini"

        for res, expect_visible in ((res_new, True), (res_same, False)):
            observed = {"mapped": None}
            orig_build = UpdateDialog._build_ui

            def hooked_build(dlg):
                orig_build(dlg)

                def check_and_close():
                    try:
                        dlg.dialog.update()
                        observed["mapped"] = bool(dlg.download_btn.winfo_manager())
                    finally:
                        dlg.dialog.destroy()

                root.after(60, check_and_close)

            from unittest.mock import patch
            with patch.object(UpdateDialog, "_build_ui", hooked_build):
                UpdateDialog(root, initial_result=res, config_path=str(cfg_file))
            self.assertEqual(observed["mapped"], expect_visible)


if __name__ == "__main__":
    unittest.main()
