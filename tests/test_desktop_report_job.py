"""Exercise the Tk report entry point and the real local HTTP service with synthetic data."""

import csv
import json
import os
from pathlib import Path
import socket
import sys
import tempfile
import threading
import time
import tkinter as tk
from tkinter import ttk
import unittest
from unittest.mock import patch


PROJECT = Path(__file__).resolve().parents[1]


class DesktopReportJobTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.directory = Path(self.tmp.name)
        previous = Path.cwd()
        os.chdir(self.directory)
        self.addCleanup(os.chdir, previous)
        (self.directory / "config.ini").write_text("[DEBUG]\nsave_logs = false\n", encoding="utf-8")
        sys.path.insert(0, str(PROJECT))
        self.addCleanup(sys.path.remove, str(PROJECT))
        service_data = self.directory / "service"
        service_data.mkdir()
        env = patch.dict(os.environ, {"SARCNEURO_DATA_DIR": str(service_data), "PYTHONUTF8": "1"})
        env.start()
        self.addCleanup(env.stop)
        # The desktop modules initialise SQLite on import. Import inside the temporary directory.
        import pressure_sensor_ui as desktop
        from sarcopenia_database import SarcopeniaDatabase
        from sarcneuro_service import SarcNeuroEdgeService

        self.db = SarcopeniaDatabase(str(self.directory / "test.db"))
        binding = patch.object(desktop, "db", self.db)
        binding.start()
        self.addCleanup(binding.stop)
        try:
            self.root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(str(exc))
        self.root.withdraw()
        self.addCleanup(self.root.destroy)
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        self.service = SarcNeuroEdgeService(port=port, service_dir=PROJECT / "sarcneuro-edge")
        self.addCleanup(self.service.stop_service)
        self.ui = desktop.PressureSensorUI.__new__(desktop.PressureSensorUI)
        self.ui.root = self.root
        self.ui.sarcneuro_service = self.service
        self.ui._analysis_cancel = None
        self.ui.generate_report_btn = ttk.Button(self.root)

    def test_session_bound_report_and_responsive_window(self):
        first = self.db.add_patient("当前患者", "女", 61)
        second = self.db.add_patient("检测患者", "男", 72)
        other = self.db.create_test_session(first, "A")
        session = self.db.create_test_session(second, "B")
        self.ui.current_patient = self.db.get_patient_by_id(first)
        self.ui.current_session = {"id": other}
        recording = self.directory / "walkway.csv"
        with recording.open("w", encoding="utf-8", newline="") as output:
            writer = csv.writer(output)
            writer.writerow(["time", "max", "timestamp", "area", "press", "data"])
            for i in range(30):
                values = [0] * 2048
                values[63 + (i % 30) * 64] = 55
                writer.writerow([i / 20, 55, "", 1, 55, json.dumps(values)])
        steps = self.db.get_session_steps(session)
        self.db.update_test_step_status(steps[5]["id"], "completed", str(recording))
        self.db.update_test_step_status(steps[0]["id"], "completed", "missing.csv")
        self.db.update_test_session_progress(session, 6, "completed")

        heartbeats = []
        completed = []
        errors = []
        def tick():
            heartbeats.append(time.monotonic())
            if self.ui._analysis_cancel is not None:
                self.root.after(25, tick)

        def finish(data, path):
            self.assertIs(threading.current_thread(), threading.main_thread())
            completed.append((data, path))

        self.ui.show_analysis_complete_dialog = finish
        self.ui.ask_for_missing_files = lambda _: []
        with patch("tkinter.messagebox.showerror", side_effect=lambda *args: errors.append(args)):
            self.ui.generate_report_for_session(session)
            self.root.after(0, tick)
            deadline = time.monotonic() + 50
            while self.ui._analysis_cancel is not None and time.monotonic() < deadline:
                self.root.update()
                time.sleep(0.005)
        self.assertFalse(errors, errors)
        self.assertEqual(len(completed), 1)
        result, path = completed[0]
        self.assertGreater(len(heartbeats), 3)
        self.assertEqual(result["status"], "PARTIAL")
        self.assertEqual(self.db.find_session_reports(other), [])
        self.assertEqual(self.db.find_session_reports(session), [path])
        html = Path(path).read_text(encoding="utf-8")
        self.assertIn("检测患者", html)
        self.assertNotIn("当前患者", html)
        self.assertIn(f"{result['overall_score']:.1f}", html)
        self.assertIn(steps[0]["step_name"], html)
        self.assertTrue(self.service.is_running)
        self.service.stop_service()
        self.assertIsNone(self.service.process)
        self.assertTrue(self.service.start_service())

    def test_embedded_server_releases_port_for_restart(self):
        from sarcneuro_service import SarcNeuroEdgeService
        with patch.object(sys, "frozen", True, create=True), patch.object(sys, "_MEIPASS", str(PROJECT), create=True):
            service = SarcNeuroEdgeService(port=self.service.port)
            try:
                for _ in range(2):
                    self.assertTrue(service.start_service())
                    self.assertTrue(service.process.is_alive())
                    self.assertTrue(service.get_service_status()["is_running"])
                    service.stop_service()
                    self.assertIsNone(service.process)
            finally:
                service.stop_service()

    def test_csv_import_does_not_bind_to_selected_patient(self):
        self.ui.current_patient = {"id": 99, "name": "当前选择"}
        self.ui.current_session = {"id": 123}
        self.ui.show_patient_info_dialog = lambda _: {"name": "导入患者", "gender": "男", "age": 70}
        completed = []
        def analyze(service, paths, patient, cancel, progress, missing_steps):
            self.assertEqual(paths, ("import.csv",))
            self.assertEqual(patient["name"], "导入患者")
            self.assertIsNot(threading.current_thread(), threading.main_thread())
            return {"status": "COMPLETED"}, str(self.directory / "test.html")
        self.ui.show_analysis_complete_dialog = lambda data, path: completed.append(path)
        with (patch("tkinter.filedialog.askopenfilenames", return_value=("import.csv",)),
              patch("pressure_sensor_ui.run_analysis", side_effect=analyze),
              patch.object(self.db, "save_session_report") as bind,
              patch("tkinter.messagebox.showerror") as error):
            self.ui.import_csv_for_analysis()
            deadline = time.monotonic() + 3
            while self.ui._analysis_cancel is not None and time.monotonic() < deadline:
                self.root.update()
                time.sleep(0.005)
            error.assert_not_called()
            bind.assert_not_called()
        self.assertEqual(completed, [str(self.directory / "test.html")])


if __name__ == "__main__":
    unittest.main()
