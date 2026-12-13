#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
V2.0 商业化安全加固全量回归测试：
  - P0-2: 报告路径扩展名白名单校验（拦截 .exe/.bat/.vbs/.lnk 任意执行）
  - P0-3: Chromium 无头打印最小权限参数校验（无跨文件访问、禁 JS）、可取消回收、默认不留明文 HTML、SHA-256 校验码
  - P0-4: Windows Named Mutex 单实例互斥锁 + SQLite busy_timeout
  - P1-1: 文件名 Windows 保留字净化（CON/NUL/COM1/路径穿越）+ SVG 色值属性注入拦截
  - P1-2: 患者表单边界/有限浮点/手机号/控制字符校验
  - P1-3: load_trial_csv 超大帧数等步长防 OOM 抽帧 + TrialRecorder 磁盘空间与帧数硬保护
  - P1-4: 脱敏滚动日志（手机号/身份证掩码）与临时缓存安全清理
  - P1-5: 临床审计日志表（audit_logs）与 SQLite 在线热备份（backup_database）
  - 去 scipy 瘦身校验：全部核心生产模块加载后 sys.modules 不含 scipy
"""

from __future__ import annotations

from contextlib import closing
import csv
import json
import logging
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

import numpy as np

from app_runtime import (
    SingleInstanceGuard,
    cleanup_temp_cache_files,
    get_reports_storage_dir,
    is_kiosk_mode_enabled,
    reset_reports_storage_dir,
    save_reports_storage_dir,
    setup_runtime_logging,
)
from assessment_database import AssessmentDatabase
from assessment_engine.body_map_svg import render_human_body_svg
from assessment_engine.pdf_report import (
    _build_chromium_print_cmd,
    _run_cancellable_process,
    export_session_pdf_report,
    render_report_html,
)
from assessment_engine.preprocessor import load_trial_csv, smooth_1d
from detection_wizard_ui import TrialRecorder
from mat_profile import DEFAULT_MAT_PROFILE, SimulatedMatInterface, upsample_and_gaussian_smooth_2d
from patient_manager_ui import open_local_file
from security_utils import (
    compute_report_integrity_code,
    mask_sensitive_text,
    sanitize_filename,
    validate_hex_color,
    validate_openable_report_path,
    validate_patient_form,
)


def _sample_body_parts(override_color: str = "#28a745"):
    def _part(label: str, fill: str = override_color):
        return {
            "label": label,
            "ratio": 0.85,
            "missing": False,
            "status": "completed",
            "tier": "good",
            "tier_label": "良好",
            "metric_text": "实测良好",
            "trend_text": "",
            "detail": "客观指标正常",
            "fill": fill,
            "stroke": "#2c3e50",
            "text_color": "#1e7e34",
        }
    return {
        "upper_support": _part("支撑依赖度（手扶比例）"),
        "left_thigh": _part("左大腿（坐站起立）"),
        "right_thigh": _part("右大腿（坐站起立）"),
        "left_calf": _part("左小腿与踝（提踵）"),
        "right_calf": _part("右小腿与踝（提踵）"),
        "left_balance": _part("左侧静态平衡（单腿）"),
        "right_balance": _part("右侧静态平衡（单腿）"),
        "dynamic_gait": _part("双足动态步态（原地踏步）"),
    }


class SecurityHardeningTests(unittest.TestCase):
    def test_filename_sanitization_and_report_path_whitelist(self):
        self.assertEqual(sanitize_filename("CON"), "_CON")
        self.assertEqual(sanitize_filename("nul.txt"), "_nul.txt")
        self.assertEqual(sanitize_filename("COM1"), "_COM1")
        self.assertNotIn("..", sanitize_filename("../../evil/name<>:?*"))
        self.assertLessEqual(len(sanitize_filename("张" * 100, max_len=24)), 24)
        self.assertEqual(sanitize_filename("   ...   "), "患者")

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            evil_exe = root / "report.exe"
            evil_bat = root / "run.bat"
            evil_lnk = root / "shortcut.lnk"
            good_pdf = root / "report.pdf"
            for f in (evil_exe, evil_bat, evil_lnk, good_pdf):
                f.write_bytes(b"dummy")

            for bad in (evil_exe, evil_bat, evil_lnk):
                with self.assertRaises(ValueError):
                    validate_openable_report_path(bad)
                with self.assertRaises(ValueError):
                    open_local_file(str(bad))

            self.assertEqual(validate_openable_report_path(good_pdf), good_pdf.resolve())

    def test_patient_form_validation_blocks_inf_oversize_and_control_chars(self):
        good = validate_patient_form(
            name="  李春\x00\x07 ",
            gender="男",
            age_raw="68",
            height_raw="170.5",
            weight_raw="65.2",
            phone_raw="138-1234-5678",
            notes_raw="复查备注\n第二行\x00",
        )
        self.assertEqual(good["name"], "李春")
        self.assertEqual(good["age"], 68)
        self.assertEqual(good["height"], 170.5)
        self.assertEqual(good["notes"], "复查备注\n第二行")

        with self.assertRaises(ValueError):
            validate_patient_form("李" * 33, "男", "60")
        with self.assertRaises(ValueError):
            validate_patient_form("张三", "男", "60", height_raw="inf")
        with self.assertRaises(ValueError):
            validate_patient_form("张三", "男", "60", weight_raw="nan")
        with self.assertRaises(ValueError):
            validate_patient_form("张三", "男", "60", phone_raw="abc<script>")
        with self.assertRaises(ValueError):
            validate_patient_form("张三", "男", "60", notes_raw="备" * 501)

        # 术后人群必填校验（B5）
        with self.assertRaises(ValueError):
            validate_patient_form("术后患者", "男", "65", population_type="POST_OP")
        post_ok = validate_patient_form(
            "术后患者", "男", "65", population_type="POST_OP",
            surgery_type_raw="右髋关节置换术", affected_side_raw="RIGHT", post_op_days_raw="21",
        )
        self.assertEqual(post_ok["population_type"], "POST_OP")
        self.assertEqual(post_ok["affected_side"], "RIGHT")
        self.assertEqual(post_ok["post_op_days"], 21)

    def test_svg_color_injection_neutralized(self):
        payload = '#ff0000" onload="alert(1)'
        self.assertEqual(validate_hex_color(payload, "#e0e0e0"), "#e0e0e0")
        self.assertEqual(validate_hex_color("#28a745"), "#28a745")

        parts = _sample_body_parts(override_color=payload)
        svg = render_human_body_svg(parts, 78.5, "较上次 +3.0分")
        self.assertNotIn("onload=", svg)
        self.assertNotIn("alert(1)", svg)

    def test_chromium_cmd_flags_cancellable_process_and_no_html_leak(self):
        cmd = _build_chromium_print_cmd("msedge.exe", "C:/tmp/prof", Path("C:/tmp/out.pdf"), "file:///C:/tmp/in.html")
        self.assertNotIn("--allow-file-access-from-files", cmd)
        self.assertIn("--disable-javascript", cmd)

        # 验证取消事件能够立即中止运行中的子进程
        cancel = threading.Event()
        timer = threading.Timer(0.15, cancel.set)
        timer.start()
        t0 = time.monotonic()
        try:
            with self.assertRaises(InterruptedError):
                _run_cancellable_process([sys.executable, "-c", "import time; time.sleep(10)"], timeout_sec=10.0, cancel=cancel)
        finally:
            timer.cancel()
        self.assertLess(time.monotonic() - t0, 3.0)

        # 验证默认 keep_html=False 不会在输出目录留下明文 HTML 副本，且完整 64 位 SHA-256 校验码与科研免责声明存在
        report_data = {
            "patient": {"name": "CON", "gender": "男", "age": 70, "height": 170.0, "weight": 65.0},
            "session": {"id": 1, "session_code": "AS-20261209-1", "visit_number": 1, "created_time": "2026-12-09T12:00:00"},
            "action_metrics": {},
            "body_parts": _sample_body_parts(),
            "dimensions": {
                "lower_limb_strength": {
                    "label": "下肢力量",
                    "score": 20.0,
                    "max_score": 25.0,
                    "full_max_score": 25.0,
                    "ratio": 0.8,
                    "fill": "#28a745",
                    "missing": False,
                    "status": "completed",
                },
            },
            "evaluation_complete": True,
            "total_score": 80.0,
            "total_score_display": "80.0 / 100 分",
            "total_norm_status": "良好",
            "total_norm_css": "status-normal",
            "total_change_text": "首次基线",
            "total_change_css": "normal-value",
            "compared_session": None,
            "compared_label": "参考值",
            "has_baseline": False,
            "history_sessions": [],
            "table_rows": [],
            "conclusions": ["下肢功能良好"],
            "recommendations": [{"category": "力量训练", "trigger_condition": "常规随访", "content": "规律抗阻训练"}],
        }
        code = compute_report_integrity_code(report_data)
        self.assertEqual(len(code), 64)
        self.assertEqual(code, code.upper())
        html = render_report_html(report_data)
        self.assertIn(code, html)
        self.assertIn("本报告仅供科研使用，不作为临床诊断依据", html)
        self.assertNotIn("肌少症", html)

        # 评估不完整（total_score=None）亦可安全渲染
        incomplete_data = dict(report_data, evaluation_complete=False, total_score=None, total_score_display="评估不完整，未出具综合评分")
        html_inc = render_report_html(incomplete_data)
        self.assertIn("评估不完整，未出具综合评分", html_inc)

        with tempfile.TemporaryDirectory() as tmp:
            custom_dir = Path(tmp) / "custom_patient_pdfs"
            cfg_file = Path(tmp) / "custom_cfg.ini"
            cfg_file.write_text("[UPDATE]\nmanifest_url = https://example.com/latest.json\n", encoding="utf-8")

            saved_dir = save_reports_storage_dir(custom_dir, config_path=cfg_file)
            self.assertEqual(saved_dir, custom_dir.resolve())
            self.assertEqual(get_reports_storage_dir(config_path=cfg_file), custom_dir.resolve())
            # 确认未破坏 [UPDATE] 段配置
            self.assertIn("https://example.com/latest.json", cfg_file.read_text(encoding="utf-8"))

            with mock.patch("assessment_engine.pdf_report._find_chromium_executable", return_value=None), \
                 mock.patch("assessment_engine.pdf_report.get_reports_storage_dir", return_value=saved_dir):
                # 即使外部显式传 keep_html=True 也绝不保留任何 HTML 文件，仅输出 PDF 至自定义目录
                pdf_path, html_path = export_session_pdf_report(report_data, keep_html=True)

            self.assertIsNone(html_path)
            self.assertEqual(Path(pdf_path).parent, saved_dir)
            self.assertTrue(Path(pdf_path).is_file())
            self.assertTrue(Path(pdf_path).name.startswith("_CON-"))
            self.assertEqual(list(saved_dir.glob("*.html")), [])
            self.assertEqual(len(list(saved_dir.glob("*.pdf"))), 1)

            default_dir = reset_reports_storage_dir(config_path=cfg_file)
            self.assertEqual(get_reports_storage_dir(config_path=cfg_file), default_dir)

    def test_single_instance_mutex_and_db_audit_and_backup(self):
        mutex_name = f"Local\\SarcopeniaTestMutex_{os.getpid()}_{time.time_ns()}"
        g1 = SingleInstanceGuard(mutex_name)
        g2 = SingleInstanceGuard(mutex_name)
        try:
            self.assertTrue(g1.acquire())
            self.assertFalse(g2.acquire())
        finally:
            g1.release()
        # 释放后新实例应可重新获得锁
        try:
            self.assertTrue(g2.acquire())
        finally:
            g2.release()

        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "test.db"
            backup_path = Path(tmp) / "backup" / "copy.db"
            database = AssessmentDatabase(str(db_path))

            with closing(database._connect()) as conn:
                busy = conn.execute("PRAGMA busy_timeout").fetchone()[0]
                self.assertGreaterEqual(int(busy), 8000)

            pid = database.add_patient("王阿姨", "女", 72, 158.0, 54.0, "13912345678", "测试")
            database.update_patient(pid, weight=55.0)
            sid = database.create_assessment_session(pid)
            database.save_session_report(sid, str(Path(tmp) / "r.pdf"), None, "普通人标准")

            saved_backup = database.backup_database(backup_path)
            self.assertTrue(saved_backup.is_file())

            # 验证备份库完整可读
            with closing(sqlite3.connect(str(saved_backup))) as bconn:
                cnt = bconn.execute("SELECT count(*) FROM patients WHERE id = ?", (pid,)).fetchone()[0]
                self.assertEqual(cnt, 1)

            audits = database.get_recent_audit_logs(20)
            actions = {a["action"] for a in audits}
            self.assertTrue({"patient_create", "patient_update", "session_create", "report_generate", "db_backup"}.issubset(actions))

    def test_oom_csv_downsampling_disk_guard_and_pure_numpy_smoothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            csv_path = Path(tmp) / "huge.csv"
            row_data = json.dumps([0] * 1024, separators=(",", ":"))
            with csv_path.open("w", encoding="utf-8", newline="") as f:
                w = csv.writer(f)
                w.writerow(["time", "max", "timestamp", "area", "press", "data"])
                for i in range(250):
                    w.writerow([round(i / 45.0, 4), 10, "2026/12/09 12:00:00:000", 5, 50, row_data])

            rec = load_trial_csv(csv_path, max_frames=40)
            self.assertLessEqual(rec.frame_count, 40)
            self.assertGreaterEqual(rec.frame_count, 10)

            # 磁盘空间不足拦截测试
            sim = SimulatedMatInterface(DEFAULT_MAT_PROFILE)
            recorder = TrialRecorder(
                path=Path(tmp) / "trial.csv",
                interface=sim,
                device_info={"spec_id": DEFAULT_MAT_PROFILE.spec_id, "rotation_deg": 0},
                trial_meta={"action_code": "quiet_stand"},
                min_disk_free_mb=999_999_999.0,  # 模拟空间不足
            )
            with self.assertRaises(RuntimeError):
                recorder.start()

        # 纯 NumPy 1D / 2D 平滑验证（无 NaN、保正无振铃）
        sig = np.concatenate([np.zeros(20), np.ones(40) * 100.0, np.zeros(20)])
        sm1 = smooth_1d(sig, fps=45.0, cutoff_hz=4.0)
        self.assertEqual(sm1.shape, sig.shape)
        self.assertGreater(float(sm1[40]), 95.0)

        mat = np.zeros((32, 32), dtype=np.float32)
        mat[12:18, 12:18] = 180.0
        sm2 = upsample_and_gaussian_smooth_2d(mat, 4.5, 8.25, sigma=2.0)
        self.assertEqual(sm2.shape, (144, 264))
        self.assertGreaterEqual(float(sm2.min()), 0.0)
        self.assertGreater(float(sm2.max()), 50.0)

    def test_log_masking_temp_cleanup_and_zero_scipy_imports(self):
        self.assertEqual(mask_sensitive_text("患者手机13812345678身份证110101195501011234"),
                         "患者手机138****5678身份证1101**********1234")

        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp) / "tmp"
            rep_dir = tmp_dir / "2026-12-09" / "reports"
            rep_dir.mkdir(parents=True)
            (rep_dir / "a.pdf").write_bytes(b"%PDF-1.4")
            (rep_dir / "a.html").write_text("<html>old</html>", encoding="utf-8")
            (rep_dir / "orphan.part").write_bytes(b"12345")

            removed, freed = cleanup_temp_cache_files(tmp_dir=tmp_dir, updates_dir=Path(tmp) / "updates")
            self.assertEqual(removed, 2)
            self.assertGreater(freed, 0)
            self.assertTrue((rep_dir / "a.pdf").is_file())
            self.assertFalse((rep_dir / "a.html").exists())
            self.assertFalse((rep_dir / "orphan.part").exists())

            log_file = setup_runtime_logging(log_dir=Path(tmp) / "logs", filename="mask_test.log")
            self.assertEqual(log_file.name, "mask_test.log")
            rt_logger = logging.getLogger("lower_limb.runtime")
            try:
                rt_logger.info("脱敏校验 13812345678")
            finally:
                for h in list(rt_logger.handlers):
                    if getattr(h, "baseFilename", "") == str(log_file.resolve()):
                        h.flush()
                        h.close()
                        rt_logger.removeHandler(h)
            log_text = log_file.read_text(encoding="utf-8")
            self.assertIn("138****5678", log_text)
            self.assertNotIn("13812345678", log_text)

        # 独立子进程验证核心业务全模块零 scipy 导入（含 V2.0 新增配置与设置模块）
        code = (
            "import sys; "
            "import pressure_sensor_ui, detection_wizard_ui, visualization, analysis_job, "
            "assessment_config, settings_dialog_ui, "
            "assessment_engine.preprocessor, assessment_engine.report_visuals, assessment_engine.pdf_report; "
            "assert not any(m == 'scipy' or m.startswith('scipy.') for m in sys.modules), "
            "[m for m in sys.modules if m.startswith('scipy')]"
        )
        proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=30)
        self.assertEqual(proc.returncode, 0, msg=f"stderr={proc.stderr}")

    def test_kiosk_mode_flags_and_registry_precedence(self):
        with mock.patch("app_runtime.read_kiosk_mode_from_registry", return_value=True):
            self.assertTrue(is_kiosk_mode_enabled([]))
            self.assertTrue(is_kiosk_mode_enabled(["--kiosk"]))
            self.assertFalse(is_kiosk_mode_enabled(["--windowed"]))
            self.assertFalse(is_kiosk_mode_enabled(["--no-kiosk"]))
        with mock.patch("app_runtime.read_kiosk_mode_from_registry", return_value=False):
            self.assertFalse(is_kiosk_mode_enabled([]))
            self.assertTrue(is_kiosk_mode_enabled(["--kiosk"]))

        # 验证专机按键分发在开启 NumLock(0x08) / CapsLock(0x02) / 中文输入法(keysym='??') 时依然可靠触发
        from types import SimpleNamespace
        from pressure_sensor_ui import PressureSensorUI

        fake = SimpleNamespace(kiosk_mode=True, exits=0, toggles=0)
        fake._admin_request_exit = lambda: (setattr(fake, "exits", fake.exits + 1) or "break")
        fake._admin_toggle_fullscreen = lambda: (setattr(fake, "toggles", fake.toggles + 1) or "break")
        # 模拟 NumLock + CapsLock + Ctrl + Shift + Q(81) / F12(123) 且 keysym 被中文输入法吞成 '??'
        state_ime = 0x0004 | 0x0001 | 0x0002 | 0x0008
        self.assertEqual(PressureSensorUI._on_kiosk_keypress(fake, SimpleNamespace(state=state_ime, keycode=81, keysym="??")), "break")
        self.assertEqual(PressureSensorUI._on_kiosk_keypress(fake, SimpleNamespace(state=state_ime, keycode=123, keysym="??")), "break")
        self.assertEqual(fake.exits, 2)
        self.assertEqual(PressureSensorUI._on_kiosk_keypress(fake, SimpleNamespace(state=state_ime, keycode=87, keysym="??")), "break")
        self.assertEqual(PressureSensorUI._on_kiosk_keypress(fake, SimpleNamespace(state=state_ime, keycode=122, keysym="??")), "break")
        self.assertEqual(fake.toggles, 2)
        # 未按 Ctrl+Shift 时不误触发
        self.assertIsNone(PressureSensorUI._on_kiosk_keypress(fake, SimpleNamespace(state=0x0008, keycode=81, keysym="q")))
        self.assertEqual(fake.exits, 2)

    def test_release_version_auto_bump_and_iss_bom_preservation(self):
        import importlib.util

        script_path = Path(__file__).resolve().parent.parent / ".agents" / "skills" / "build-release" / "scripts" / "bump_version.py"
        spec = importlib.util.spec_from_file_location("bump_version_mod", script_path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "installer").mkdir()
            (root / "app_version.py").write_text('APP_NAME = "X"\nAPP_VERSION = "2.0.0"\n', encoding="utf-8")
            (root / "installer" / "LowerLimbAssessApp.iss").write_text(
                '#ifndef MyAppVersion\n  #define MyAppVersion "2.0.0"\n#endif\n; 中文\n',
                encoding="utf-8-sig",
            )

            old_v, new_v = mod.bump_project_version(root, bump="patch")
            self.assertEqual((old_v, new_v), ("2.0.0", "2.0.1"))
            self.assertEqual(mod.read_app_version(root / "app_version.py"), "2.0.1")
            iss_bytes = (root / "installer" / "LowerLimbAssessApp.iss").read_bytes()
            self.assertTrue(iss_bytes.startswith(b"\xef\xbb\xbf"))
            self.assertIn('#define MyAppVersion "2.0.1"', iss_bytes.decode("utf-8-sig"))

            self.assertEqual(mod.bump_project_version(root, bump="minor"), ("2.0.1", "2.1.0"))
            self.assertEqual(mod.bump_project_version(root, bump="major"), ("2.1.0", "3.0.0"))
            self.assertEqual(mod.bump_project_version(root, bump="none"), ("3.0.0", "3.0.0"))
            self.assertEqual(mod.bump_project_version(root, explicit="2.0.9"), ("3.0.0", "2.0.9"))


if __name__ == "__main__":
    unittest.main()
