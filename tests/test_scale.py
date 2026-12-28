import sys
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import serial
from fastapi.testclient import TestClient

import api
from scale_reader import ScaleReader


class FakeSerial:
    """Sends one partial and one good frame, then behaves like an unplugged device."""

    opens = 0

    def __init__(self, **_):
        FakeSerial.opens += 1
        self.is_open = True
        self.chunks = [b"45kg\r\n+0012.45kg\r\n"]
        self.in_waiting = 0

    def read(self, _):
        if self.chunks:
            return self.chunks.pop()
        time.sleep(0.2)
        raise serial.SerialException("unplugged")

    def close(self):
        self.is_open = False


def synced_reader(**kwargs):
    reader = ScaleReader(**kwargs)
    reader.feed(b"\n")
    return reader


class ParserTests(unittest.TestCase):
    def test_accepts_complete_stable_frames(self):
        reader = ScaleReader()
        for frame in (b"+0012.45kg", b"12.45 kg", b"ST,GS,+0012.45kg", b"+ 12.45KG"):
            self.assertEqual(reader.parse_weight(frame), 12.45, frame)

    def test_rejects_bad_frames(self):
        reader = ScaleReader()
        for frame in (b"1_2kg", b"1kg2", b"US,GS,+0012.45kg", b"OL,GS,+0012.45kg",
                      b"-0001.20kg", b"+\t12kg", b"501kg", b"nankg", b"12.45", b"\xff12kg", b""):
            self.assertIsNone(reader.parse_weight(frame), frame)


class StreamTests(unittest.TestCase):
    def weight(self, reader):
        return reader.get_latest_data()["weight"]

    def test_first_frame_after_connect_is_discarded(self):
        reader = ScaleReader()
        reader.feed(b"5kg\r\n")
        self.assertIsNone(self.weight(reader))

    def test_unterminated_frame_waits_for_the_rest(self):
        reader = synced_reader()
        reader.feed(b"+0012")
        self.assertIsNone(self.weight(reader))
        reader.feed(b".45kg\r")
        self.assertEqual(self.weight(reader), 12.45)

    def test_rejected_frame_clears_previous_weight(self):
        reader = synced_reader()
        reader.feed(b"12kg\rUS,GS,13kg\r")
        self.assertIsNone(self.weight(reader))

    def test_reading_expires(self):
        reader = synced_reader(max_age=0.05)
        reader.feed(b"12kg\r")
        time.sleep(0.1)
        self.assertIsNone(self.weight(reader))

    def test_non_finite_limits_are_refused(self):
        for name in ("timeout", "max_age", "max_weight"):
            for value in (float("nan"), float("inf"), 0):
                with self.assertRaises(ValueError, msg=f"{name}={value}"):
                    ScaleReader(**{name: value})

    def test_negative_zero_is_plain_zero(self):
        self.assertEqual(str(ScaleReader().parse_weight(b"-0.00kg")), "0.0")

    def test_reconnect_clears_connect_error(self):
        reader = ScaleReader()
        reader.last_error = "Failed to connect: busy"
        with mock.patch("serial.Serial"):
            reader.connect()
        self.assertIsNone(reader.last_error)

    def test_endless_line_is_dropped(self):
        reader = synced_reader()
        reader.feed(b"x" * 300)
        self.assertEqual(reader._buffer, b"")
        reader.feed(b"tail\r12kg\r")
        self.assertEqual(self.weight(reader), 12.0)


class ReconnectTests(unittest.TestCase):
    def test_disconnect_clears_weight_and_reopens(self):
        FakeSerial.opens = 0
        reader = ScaleReader(timeout=0.1)
        with mock.patch("serial.Serial", FakeSerial):
            reader.start()
            time.sleep(0.1)
            self.assertEqual(reader.get_latest_data()["weight"], 12.45)
            time.sleep(0.5)
            self.assertIsNone(reader.get_latest_data()["weight"])
            self.assertFalse(reader.get_status()["serial_connected"])
            time.sleep(1.2)
            reader.stop()
        self.assertGreaterEqual(FakeSerial.opens, 2)
        self.assertFalse(reader.running)


class ApiTests(unittest.TestCase):
    # TestClient without "with" does not run the lifespan, so no serial port is opened.
    def setUp(self):
        self.reader = synced_reader()
        patcher = mock.patch.object(api, "scale_reader", self.reader)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.client = TestClient(api.app)

    @mock.patch.object(api, "API_KEY", "")
    def test_status_codes(self):
        self.assertEqual(self.client.get("/api/weight").status_code, 503)
        degraded = self.client.get("/api/health")
        self.assertEqual((degraded.status_code, degraded.json()["status"]), (503, "degraded"))
        self.reader.feed(b"12kg\r")
        self.assertEqual(self.client.get("/api/weight").json()["weight"], 12.0)
        self.assertEqual(self.client.get("/api/health").status_code, 200)

    @mock.patch.object(api, "API_KEY", "k")
    def test_api_key(self):
        self.reader.feed(b"12kg\r")
        for url in ("/api/weight", "/api/health"):
            self.assertEqual(self.client.get(url).status_code, 401)
            self.assertEqual(self.client.get(url, headers={"X-API-Key": "x"}).status_code, 401)
            self.assertEqual(self.client.get(url, headers={"X-API-Key": "k"}).status_code, 200)


if __name__ == "__main__":
    unittest.main()
