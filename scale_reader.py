"""Serial scale reader implementation with reconnect and status reporting."""

import logging
import math
import os
import re
import time
from datetime import datetime, timezone
from threading import Event, Lock, Thread

import serial
from dotenv import load_dotenv

logger = logging.getLogger(__name__)

# One complete frame, e.g. "+0012.45kg" or "ST,GS,+0012.45kg".
FRAME_PATTERN = re.compile(
    r"(?:(?P<state>ST|US|OL),(?:GS|NT),)?\s*(?P<weight>[+-]? *\d+(?:\.\d+)?)\s*kg",
    re.IGNORECASE,
)
MAX_BUFFER = 256


class ScaleReader:
    """Read and parse weight values from a serial-connected scale device."""

    def __init__(
        self,
        port: str = "COM5",
        baudrate: int = 9600,
        timeout: float = 1.0,
        max_age: float = 3.0,
        max_weight: float = 500.0,
    ):
        for name, value in (("timeout", timeout), ("max_age", max_age), ("max_weight", max_weight)):
            if not (math.isfinite(value) and value > 0):
                raise ValueError(f"{name} must be a positive finite number")
        self.port = port
        self.baudrate = baudrate
        self.timeout = timeout
        self.max_age = max_age
        self.max_weight = max_weight
        self.serial_conn = None
        self.lock = Lock()
        self.thread = None
        self.last_error = None
        self.last_timestamp = None
        self._latest = None  # (data, monotonic time)
        self._stop_event = Event()
        self._buffer = b""
        self._discard_next = True

    @property
    def running(self) -> bool:
        return bool(self.thread and self.thread.is_alive())

    def connect(self):
        """Attempt a single serial connection.

        Returns:
            bool: True when the serial connection is open, False otherwise.
        """
        try:
            self.serial_conn = serial.Serial(
                port=self.port,
                baudrate=self.baudrate,
                bytesize=serial.EIGHTBITS,
                parity=serial.PARITY_NONE,
                stopbits=serial.STOPBITS_ONE,
                timeout=self.timeout,
            )
        except (serial.SerialException, OSError, ValueError) as exc:
            self._set_error(f"Failed to connect: {exc}")
            return False
        # The first frame after opening may have lost its leading digits.
        self._buffer = b""
        self._discard_next = True
        if (self.last_error or "").startswith("Failed to connect"):
            self.last_error = None
        logger.info("Connected to scale on %s", self.port)
        return True

    def parse_weight(self, frame: bytes):
        """Return the weight of one complete, stable frame, or None."""
        try:
            match = FRAME_PATTERN.fullmatch(frame.decode("ascii").strip())
        except UnicodeDecodeError:
            return None
        if not match or (match["state"] or "ST").upper() != "ST":
            return None
        weight = float(match["weight"].replace(" ", ""))
        if not 0 <= weight <= self.max_weight:
            return None
        return weight + 0.0  # turns -0.0 into 0.0

    def feed(self, chunk: bytes):
        """Buffer raw bytes and handle every frame terminated by CR or LF."""
        *frames, self._buffer = re.split(rb"[\r\n]", self._buffer + chunk)
        for frame in frames:
            if self._discard_next:
                self._discard_next = False
            elif frame.strip():
                self._handle_frame(frame)
        if len(self._buffer) > MAX_BUFFER:
            self._buffer = b""
            self._discard_next = True
            self._invalidate()
            self._set_error("No line terminator received; check baudrate and protocol")

    def _handle_frame(self, frame: bytes):
        weight = self.parse_weight(frame)
        if weight is None:
            # Unstable, negative, overloaded or unreadable: the old value is no longer true.
            self._invalidate()
            message = f"Rejected frame: {frame[:64]!r}"
            # Unstable values keep changing while loading; warn once per run of rejects.
            if (self.last_error or "").startswith("Rejected frame"):
                self.last_error = message
            else:
                self._set_error(message)
            return
        timestamp = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
        data = {"weight": weight, "unit": "kg", "timestamp": timestamp}
        with self.lock:
            previous = self._latest
            self._latest = (data, time.monotonic())
            self.last_timestamp = timestamp
        self.last_error = None
        if previous is None or previous[0]["weight"] != weight:
            logger.info("New weight: %s", data)

    def _set_error(self, message: str):
        # Log on change only, so a dead or noisy device does not flood the log.
        if message != self.last_error:
            logger.warning("%s", message)
        self.last_error = message

    def _invalidate(self):
        with self.lock:
            self._latest = None

    def _disconnect(self):
        self._invalidate()
        conn, self.serial_conn = self.serial_conn, None
        if conn:
            try:
                conn.close()
            except (serial.SerialException, OSError) as exc:
                logger.warning("Failed to close %s: %s", self.port, exc)

    def read_loop(self):
        """Continuously read from serial connection and update latest weight."""
        try:
            while not self._stop_event.is_set():
                try:
                    if not self.serial_conn or not self.serial_conn.is_open:
                        if not self.connect():
                            self._stop_event.wait(2)
                            continue
                    self.feed(self.serial_conn.read(self.serial_conn.in_waiting or 1))
                except Exception as exc:
                    # pyserial leaves is_open True after a failed read; close to force a reopen.
                    self._set_error(f"Serial read error: {exc}")
                    logger.debug("Serial read traceback", exc_info=True)
                    self._disconnect()
                    self._stop_event.wait(1)
        finally:
            self._disconnect()

    def start(self):
        """Start the background reader thread if it is not already running."""
        if self.running:
            return
        self._stop_event.clear()
        self.thread = Thread(target=self.read_loop, daemon=True)
        self.thread.start()
        logger.info("ScaleReader started")

    def get_latest_data(self):
        """Return the latest reading, or an empty one if missing or older than max_age."""
        with self.lock:
            latest = self._latest
        if latest is None or time.monotonic() - latest[1] > self.max_age:
            return {"weight": None, "unit": "kg", "timestamp": None}
        return latest[0].copy()

    def get_status(self):
        """Return reader runtime status and latest error context."""
        conn = self.serial_conn
        return {
            "running": self.running,
            "serial_connected": bool(conn and conn.is_open),
            "port": self.port,
            "last_timestamp": self.last_timestamp,
            "last_error": self.last_error,
        }

    def stop(self):
        """Stop the reader thread; the thread closes the port itself."""
        self._stop_event.set()
        if self.thread:
            self.thread.join(timeout=self.timeout + 3)
        logger.info("ScaleReader stopped")


def reader_from_env() -> ScaleReader:
    return ScaleReader(
        port=os.getenv("SCALE_PORT", "COM5"),
        baudrate=int(os.getenv("SCALE_BAUDRATE", "9600")),
        timeout=float(os.getenv("SCALE_TIMEOUT", "1")),
        max_age=float(os.getenv("SCALE_MAX_AGE", "3")),
        max_weight=float(os.getenv("SCALE_MAX_WEIGHT", "500")),
    )


if __name__ == "__main__":
    load_dotenv()
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )

    reader = reader_from_env()
    reader.start()
    try:
        while True:
            print(reader.get_latest_data())
            time.sleep(2)
    except KeyboardInterrupt:
        reader.stop()
