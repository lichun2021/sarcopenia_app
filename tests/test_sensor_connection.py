import sqlite3
import tempfile
import threading
import time
import unittest
from collections import deque
from contextlib import closing
from datetime import datetime
from pathlib import Path
from unittest.mock import Mock, patch

import numpy as np

from device_config import DeviceConfigDialog, DeviceConnectionWorker, read_device_config
from serial_interface import SerialInterface


class SensorTests(unittest.TestCase):
    def setUp(self):
        self.interface = SerialInterface()
        self.addCleanup(self.interface.disconnect)

    def test_offset_bursts_pair_once_and_drop_outside_tolerance(self):
        interface = self.interface
        interface.set_multi_port_config([dict(device_id=0, port="L"), dict(device_id=1, port="R")])
        for key in (0, 1):
            interface.device_data_buffers[key] = deque()
            interface.device_frame_counts[key] = interface.pair_dropped[key] = 0

        def receive(key, batch):
            frames = [(stamp, datetime.now(), bytes([value]) * 1024) for stamp, value in batch]
            with patch.object(interface, "_read_frames", return_value=iter(frames)):
                interface._multi_port_data_receiver(key, None, None)

        interface.data_merge_thread = threading.Thread(target=interface._multi_port_data_merger)
        interface.data_merge_thread.start()
        receive(0, [(1.000, 1)])
        receive(1, [(1.002, 11)])
        receive(0, [(1.025, 2), (1.050, 3)])
        receive(1, [(1.051, 13)])
        for expected in [(1, 11), (3, 13)]:
            frame = interface.data_queue.get(timeout=1)
            mat = np.frombuffer(frame['data'], np.uint8).reshape(32, 64)
            self.assertEqual((mat[0, 0], mat[0, 32]), expected)
        self.assertEqual(interface.pair_dropped, {0: 1, 1: 0})
        receive(0, [(2.0 + i, i) for i in range(interface.PORT_BUFFER_SIZE + 5)])
        self.assertEqual(len(interface.device_data_buffers[0]), interface.PORT_BUFFER_SIZE)
        self.assertEqual(interface.pair_dropped[0], 6)

    def test_every_received_frame_reaches_listener_before_preview_sampling(self):
        frames = [(i / 60, datetime.now(), bytes([i]) * 1024) for i in range(60)]
        recorded = []
        self.interface.set_frame_listener(lambda frame: recorded.append(frame['frame_number']))
        with patch.object(self.interface, "_read_frames", return_value=iter(frames)):
            self.interface._data_receiver_thread(None, None)
        self.interface.set_frame_listener(None)
        self.assertEqual(recorded, list(range(1, 61)))
        self.assertEqual(self.interface.get_multiple_data(10)[-1]['frame_number'], 10)

    def test_single_port_connect_delivers_first_frames_and_joins_reader(self):
        header = self.interface.FRAME_HEADER
        stream = bytearray(header)
        for value in range(1, 9):
            stream.extend(bytes([value]) * 1024 + header)

        class Port:
            name = "S"
            is_open = True

            @property
            def in_waiting(self):
                return len(stream)

            def read(self, count):
                if not stream:
                    time.sleep(.005)
                chunk = bytes(stream[:count])
                del stream[:count]
                return chunk

            def close(self):
                self.is_open = False

        port = Port()
        with patch("serial_interface.serial.Serial", return_value=port) as open_port:
            self.assertTrue(self.interface.connect("S"))
            for expected in range(1, 9):
                frame = self.interface.data_queue.get(timeout=1)
                self.assertEqual(frame["data"], bytes([expected]) * 1024)
                self.assertEqual(frame["connection_generation"], 1)
            self.assertTrue(self.interface.connect("S"))
            open_port.assert_called_once()
            reader = self.interface.data_thread
            self.interface.disconnect()
            self.assertFalse(reader.is_alive())
            self.assertFalse(port.is_open)

    def test_connection_failure_closes_partially_opened_device(self):
        interface = self.interface
        interface.set_multi_port_config([dict(device_id=0, port="L"), dict(device_id=1, port="R")])
        port = Mock()
        with patch("serial_interface.serial.Serial", side_effect=[port, OSError("busy")]):
            self.assertFalse(interface.connect("L"))
        port.close.assert_called_once()
        self.assertFalse(interface.is_connected())
        self.assertEqual(interface.serial_ports, {})
        self.assertEqual(interface.last_error, "busy")

    def test_split_headers_and_silent_device_cleanup(self):
        h = self.interface.FRAME_HEADER
        raw = b"junk" + h + b"abc" + h + b"xyz" + h
        chunks = [raw[:5], raw[5:13], raw[13:]]
        client = Mock(in_waiting=4)
        def read(count):
            if chunks:
                return chunks.pop(0)
            self.interface._stopped.set()
            return b""
        client.read.side_effect = read
        frames = self.interface._read_frames(client, threading.Event())
        self.assertEqual([data for _, _, data in frames], [b'abc', b'xyz'])

        port = Mock(in_waiting=0)
        def idle(count):
            time.sleep(.01)
            return b''
        port.read.side_effect = idle
        with patch("serial_interface.serial.Serial", return_value=port):
            with self.assertRaisesRegex(OSError, "未收到数据"):
                self.interface.connect("S")
        port.close.assert_called_once()
        self.assertIsNone(self.interface.data_thread)


class DeviceWorkerTests(unittest.TestCase):
    def test_switch_coalesces_and_stale_connection_is_closed(self):
        entered, release = threading.Event(), threading.Event()
        worker = DeviceConnectionWorker()
        self.addCleanup(worker._thread.join, 2)
        self.addCleanup(worker.close)
        self.addCleanup(release.set)
        stale, skipped, current = [Mock() for _ in range(3)]
        def block(port):
            entered.set()
            return release.wait(2)
        stale.connect.side_effect = block
        worker.request(stale, ['A'])
        self.assertTrue(entered.wait(1))
        worker.request(skipped, ['B'])
        ticket = worker.request(current, ['C'])
        release.set()
        until = time.monotonic() + 2
        while worker.result is None and time.monotonic() < until:
            time.sleep(.005)
        self.assertEqual(worker.result, (ticket, current, None))
        skipped.connect.assert_not_called()
        stale.disconnect.assert_called_once()
        worker.close()
        worker._thread.join(2)
        self.assertFalse(worker._thread.is_alive())
        current.disconnect.assert_called_once()

    def test_legacy_configuration_migration_keeps_existing_rows(self):
        with tempfile.TemporaryDirectory() as temporary:
            db = Path(temporary) / "device.db"
            with closing(sqlite3.connect(db)) as conn, conn:
                conn.execute("CREATE TABLE device_configs (device_id TEXT PRIMARY KEY,port TEXT NOT NULL,"
                             "name TEXT,icon TEXT,array_size TEXT,created_at TEXT)")
                conn.execute("INSERT INTO device_configs VALUES ('walkway','COM8','步道','w','32x96','old')")
            before = read_device_config(db)
            dialog = DeviceConfigDialog.__new__(DeviceConfigDialog)
            dialog.config_db = db
            dialog.init_database()
            self.assertEqual(read_device_config(db), before)
            self.assertEqual(before['walkway']['device_type'], 'walkway')
            with closing(sqlite3.connect(db)) as conn:
                self.assertEqual(conn.execute("SELECT created_at FROM device_configs").fetchone(), ("old",))
            before["walkway"].update(ports=["COM8","COM9"], com_ports=2, array_size="32x64", device_type="dual_1024")
            self.assertTrue(dialog.save_config(before))
            self.assertEqual(read_device_config(db)['walkway']['ports'], ['COM8','COM9'])


if __name__ == "__main__":
    unittest.main()
