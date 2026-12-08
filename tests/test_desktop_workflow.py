import csv
from contextlib import closing
from datetime import date
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import Mock, patch


class Device:
    connection_generation = 1

    def __init__(self):
        self.pair_dropped = {}
        self.listener = None

    def set_frame_listener(self, listener):
        self.listener = listener

    def is_connected(self):
        return True

    def emit(self, start, number, size=1024):
        self.listener({'captured_monotonic': start + number / 100,
                       'connection_generation': self.connection_generation,
                       'data': bytes([number % 255]) * size})


class AfterQueue:
    def __init__(self):
        self.pending = {}
        self.counter = 0

    def after(self, delay, callback):
        self.counter += 1
        self.pending[self.counter] = callback
        return self.counter

    def after_cancel(self, token):
        del self.pending[token]

    def run(self, token):
        self.pending.pop(token)()


class DesktopWorkflowTests(unittest.TestCase):
    def setUp(self):
        # 桌面模块在导入时创建默认 SQLite 数据库，先切换到隔离目录。
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(temp.name)
        import detection_wizard_ui as wizard
        from sarcopenia_database import SarcopeniaDatabase
        self.module = wizard
        self.db = SarcopeniaDatabase("test.db")
        self.enterContext(patch.object(wizard, 'db', self.db))
        self.messages = self.enterContext(patch.object(wizard, 'messagebox'))
        self.messages.askyesno.return_value = True
        self.device = Device()

    def test_patient_pages_day_bounds_and_report_ownership(self):
        sessions = []
        for key in ('A', 'B', 'C'):
            patient = self.db.add_patient(key, '女', 70)
            sessions.append(self.db.create_test_session(patient, key))
        with closing(sqlite3.connect(self.db.db_path)) as conn, conn:
            conn.executemany("UPDATE test_sessions SET created_time = ? WHERE id = ?",
                             zip(('2025-07-26T00:00:00', '2025-07-26 23:59:59', '2025-07-27T00:00:00'), sessions))
        self.assertEqual([r['id'] for r in self.db.get_sessions_on_date(date(2025, 7, 26))],
                         [sessions[1], sessions[0]])
        rows, total, page = self.db.get_patient_page('', 2, 2)
        self.assertEqual((len(rows), total, page), (1, 3, 2))
        report = Path("report.html")
        report.write_text("example", encoding="utf-8")
        self.assertTrue(self.db.save_session_report(sessions[0], str(report), {'confidence': 0.5}))
        self.assertTrue(self.db.save_session_report(sessions[0], str(report)))
        self.assertFalse(self.db.save_session_report(sessions[1], str(report)))
        self.assertEqual(self.db.find_session_reports(sessions[0]), [str(report.resolve())])
        self.assertEqual(self.db.find_session_reports(sessions[1]), [])
        self.assertTrue(self.db.get_patient_page('A', 1)[0][0]['has_report'])

    def test_csv_flush_preserves_acquisition_timing_and_all_rows(self):
        path = Path("walkway.csv")
        recorder = self.module.StepRecorder(path, self.device, {'array_size': '32x64', 'com_ports': 2})
        recorder.start()
        for number in range(120):
            self.device.emit(recorder.started_monotonic, number, size=2048)
        recorder.stop(complete=True)
        self.assertTrue(recorder.done.wait(5))
        self.assertIsNone(recorder.error)
        with path.open(encoding='utf-8', newline='') as csv_file:
            rows = list(csv.DictReader(csv_file))
        self.assertEqual(len(rows), 120)
        self.assertEqual([int(row['max']) for row in rows], list(range(120)))
        self.assertAlmostEqual(float(rows[-1]['time']), 1.19, places=5)
        self.assertEqual(json.loads(rows[-1]['data']), [119] * 2048)

    def test_generation_change_and_queue_overrun_reject_completion(self):
        for mode in ('generation', 'full'):
            with self.subTest(mode=mode):
                recorder = self.module.StepRecorder(Path(mode + '.csv'), self.device, {'array_size': '32x32'})
                if mode == 'full':
                    # 在写线程启动前堵满队列，稳定重现背压。
                    recorder.frames.maxsize = 1
                    self.device.set_frame_listener(recorder.accept)
                    self.device.emit(recorder.started_monotonic, 0)
                    self.device.emit(recorder.started_monotonic, 1)
                    recorder.worker.start()
                else:
                    recorder.start()
                    self.device.connection_generation += 1
                    self.device.emit(recorder.started_monotonic, 0)
                recorder.stop(complete=True)
                self.assertTrue(recorder.done.wait(5))
                self.assertTrue(recorder.error)
                self.assertFalse(recorder.path.exists())

    def test_legacy_three_port_frames_keep_their_merged_order(self):
        recorder = self.module.StepRecorder(Path("legacy.csv"), self.device, {'array_size': '32x96', 'com_ports': 3})
        payload = bytes(range(256)) * 12
        recorder.start()
        self.device.listener({'captured_monotonic': recorder.started_monotonic, 'connection_generation': 1,
                              'timestamp': '11:22:33.456', 'data': payload})
        recorder.stop(complete=True)
        self.assertTrue(recorder.done.wait(5))
        with recorder.path.open(encoding='utf-8', newline='') as source:
            row = next(csv.DictReader(source))
        self.assertEqual(json.loads(row['data']), list(payload))
        self.assertTrue(row['timestamp'].endswith('11:22:33:456'))

    def test_step_navigation_and_empty_capture(self):
        patient_id = self.db.add_patient("Test", '男', 66)
        session_id = self.db.create_test_session(patient_id, 'Test')
        w = self.module.DetectionWizardDialog.__new__(self.module.DetectionWizardDialog)
        w.main_ui = Mock(is_running=True, serial_interface=self.device)
        w.main_ui.device_manager.current_device = 'cushion'
        w.main_ui.device_manager.devices = {'cushion': {'array_size': '32x32'}}
        w.main_ui.device_manager.get_current_device_info.return_value = {'array_size': '32x32'}
        w.dialog = AfterQueue()
        w.steps_config = {n: {'device': '坐垫', 'name': str(n), 'duration': 10, 'auto_finish': True} for n in (1, 2)}
        w.step_ids = {step['step_number']: step['id'] for step in self.db.get_session_steps(session_id)}
        w.current_step, w.total_steps, w.step_results = 1, 6, {}
        w.is_running = w._waiting_device = w._finishing = False
        w.recorder = w._callback = None
        w.patient_info = {'name': 'Test'}
        w.session_info = {'id': session_id}
        for widget in ('start_btn', 'status_label', 'finish_btn', 'data_info_label', 'prev_btn', 'next_btn',
                       'elapsed_label', 'remaining_label'):
            setattr(w, widget, Mock())
        w.time_progress = {}
        w.update_step_content = Mock()

        def drain(recorder):
            self.assertTrue(recorder.done.wait(5))
            if w._finishing:
                w.dialog.run(w._callback)

        w.start_current_step()
        rec = w.recorder
        w.finish_current_step()
        drain(rec)
        self.assertEqual(self.db.get_session_steps(session_id)[0]['status'], 'pending')
        self.assertFalse(rec.path.exists())
        w.start_current_step()
        rec = w.recorder
        self.device.emit(rec.started_monotonic, 0)
        w.finish_current_step(automatic=True)
        drain(rec)
        self.assertEqual(self.db.get_session_steps(session_id)[0]['status'], 'completed')
        w.next_step()
        self.assertEqual(w.current_step, 2)
        self.assertFalse(w.dialog.pending)
        w.start_current_step()
        rec = w.recorder
        self.device.emit(rec.started_monotonic, 1)
        w.prev_step()
        self.assertIsNone(self.device.listener)
        drain(rec)
        self.assertEqual(w.current_step, 1)
        self.assertFalse(w.dialog.pending)
        self.assertEqual(self.db.get_session_steps(session_id)[1]['status'], 'pending')
