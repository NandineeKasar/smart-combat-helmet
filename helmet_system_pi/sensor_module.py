"""
sensor_module.py
================
Manages three hardware sensors on the helmet:

  1. MAX30102  – Heart-rate via I²C (bus 1, addr 0x57)
  2. MPU6050   – Accelerometer / Gyroscope via I²C (bus 1, addr 0x68)
  3. NEO-6M    – GPS via UART (/dev/ttyAMA0 or /dev/ttyS0)

Each sensor runs in its own daemon thread.
The SensorHub aggregates readings and fires an emergency_callback when
any of the following conditions are met:

  • Heart rate < HEART_RATE_LOW_BPM (default 50)
  • Fall detected (sudden spike in accelerometer magnitude)

In emergency, GPS coordinates are logged and the callback is invoked.
"""

import logging
import math
import struct
import threading
import time
from dataclasses import dataclass, field
from typing import Callable, Optional

logger = logging.getLogger(__name__)

# ──────────────────────────────────────────────────────────────
# Tunable thresholds
# ──────────────────────────────────────────────────────────────
HEART_RATE_LOW_BPM   = 50    # BPM below which we declare emergency
FALL_G_THRESHOLD     = 2.5   # g-force spike that indicates a fall
FALL_STILLNESS_G     = 0.3   # g-force after fall (person lying still)
FALL_WINDOW_SEC      = 1.5   # time within which stillness must follow spike
SENSOR_POLL_HZ       = 5     # samples per second for MPU6050 & MAX30102
GPS_READ_TIMEOUT     = 2.0   # seconds to wait for a valid NMEA sentence

# ──────────────────────────────────────────────────────────────
# I²C addresses
# ──────────────────────────────────────────────────────────────
MAX30102_ADDR = 0x57
MPU6050_ADDR  = 0x68
I2C_BUS       = 1

# ──────────────────────────────────────────────────────────────
# GPS serial port – change if your OS maps it differently
# ──────────────────────────────────────────────────────────────
GPS_PORT      = "/dev/ttyS0"   # Pi 4: ttyAMA0 is Bluetooth; primary UART is ttyS0
GPS_BAUD      = 9600


# ──────────────────────────────────────────────────────────────
# Data containers
# ──────────────────────────────────────────────────────────────
@dataclass
class SensorReading:
    heart_rate_bpm:  Optional[float] = None
    latitude:        Optional[float] = None
    longitude:       Optional[float] = None
    gps_fixed:       bool            = False
    accel_g:         Optional[float] = None   # resultant g-force
    fall_detected:   bool            = False
    timestamp:       float           = field(default_factory=time.time)


@dataclass
class EmergencyEvent:
    reason:    str
    latitude:  Optional[float]
    longitude: Optional[float]
    timestamp: str = field(
        default_factory=lambda: time.strftime("%Y-%m-%d %H:%M:%S")
    )


# ──────────────────────────────────────────────────────────────
# SensorHub
# ──────────────────────────────────────────────────────────────
class SensorHub:
    """
    Aggregates all sensor threads and exposes a single .get_reading() call.
    Pass emergency_callback(EmergencyEvent) to receive alerts.
    """

    def __init__(self, emergency_callback: Optional[Callable] = None):
        self._cb        = emergency_callback
        self._lock      = threading.Lock()
        self._stop      = threading.Event()
        self._reading   = SensorReading()
        self._emergency_fired = False   # debounce – fire once per event

        # Sub-modules
        self._hr   = HeartRateReader(I2C_BUS, MAX30102_ADDR)
        self._imu  = IMUReader(I2C_BUS, MPU6050_ADDR)
        self._gps  = GPSReader(GPS_PORT, GPS_BAUD)

        self._threads: list = []

    # ── Public ────────────────────────────────────────────────

    def start(self):
        """Start all sensor polling threads."""
        jobs = [
            ("HR",  self._poll_heart_rate),
            ("IMU", self._poll_imu),
            ("GPS", self._poll_gps),
        ]
        for name, target in jobs:
            t = threading.Thread(target=target, daemon=True, name=f"sensor-{name}")
            t.start()
            self._threads.append(t)
        logger.info("SensorHub started (%d threads).", len(self._threads))

    def stop(self):
        self._stop.set()
        logger.info("SensorHub stopped.")

    def get_reading(self) -> SensorReading:
        """Return a snapshot of the latest sensor data (thread-safe)."""
        with self._lock:
            return SensorReading(
                heart_rate_bpm = self._reading.heart_rate_bpm,
                latitude       = self._reading.latitude,
                longitude      = self._reading.longitude,
                gps_fixed      = self._reading.gps_fixed,
                accel_g        = self._reading.accel_g,
                fall_detected  = self._reading.fall_detected,
                timestamp      = self._reading.timestamp,
            )

    # ── Heart-rate poller ─────────────────────────────────────

    def _poll_heart_rate(self):
        if not self._hr.init():
            logger.warning("MAX30102 not found – heart-rate monitoring disabled.")
            return
        logger.info("MAX30102 online.")
        while not self._stop.is_set():
            bpm = self._hr.read_bpm()
            with self._lock:
                self._reading.heart_rate_bpm = bpm
                self._reading.timestamp      = time.time()
            if bpm is not None and bpm < HEART_RATE_LOW_BPM:
                self._trigger_emergency(f"Low heart rate: {bpm:.0f} BPM")
            else:
                self._emergency_fired = False   # reset after recovery
            time.sleep(1.0 / SENSOR_POLL_HZ)

    # ── IMU poller ────────────────────────────────────────────

    def _poll_imu(self):
        if not self._imu.init():
            logger.warning("MPU6050 not found – fall detection disabled.")
            return
        logger.info("MPU6050 online.")
        spike_time: Optional[float] = None

        while not self._stop.is_set():
            gx, gy, gz = self._imu.read_accel_g()
            magnitude  = math.sqrt(gx**2 + gy**2 + gz**2)

            with self._lock:
                self._reading.accel_g     = round(magnitude, 3)
                self._reading.timestamp   = time.time()

            now = time.time()

            # Detect spike
            if magnitude > FALL_G_THRESHOLD:
                spike_time = now

            # Detect stillness shortly after spike → fall
            if (spike_time is not None
                    and (now - spike_time) <= FALL_WINDOW_SEC
                    and magnitude < FALL_STILLNESS_G):
                with self._lock:
                    self._reading.fall_detected = True
                self._trigger_emergency(
                    f"Fall detected (peak >{FALL_G_THRESHOLD}g, "
                    f"then <{FALL_STILLNESS_G}g)"
                )
                spike_time = None   # reset

            time.sleep(1.0 / SENSOR_POLL_HZ)

    # ── GPS poller ────────────────────────────────────────────

    def _poll_gps(self):
        if not self._gps.init():
            logger.warning("NEO-6M not found – GPS disabled.")
            return
        logger.info("NEO-6M online.")
        while not self._stop.is_set():
            fix = self._gps.read_fix()
            if fix:
                lat, lon = fix
                with self._lock:
                    self._reading.latitude  = lat
                    self._reading.longitude = lon
                    self._reading.gps_fixed = True
            else:
                with self._lock:
                    self._reading.gps_fixed = False
            time.sleep(1.0)

    # ── Emergency dispatcher ──────────────────────────────────

    def _trigger_emergency(self, reason: str):
        if self._emergency_fired:
            return   # debounce
        self._emergency_fired = True

        with self._lock:
            lat = self._reading.latitude
            lon = self._reading.longitude

        event = EmergencyEvent(reason=reason, latitude=lat, longitude=lon)

        msg = (
            f"[EMERGENCY] {event.timestamp}  Reason: {reason}\n"
            f"  GPS: {'%.6f, %.6f' % (lat, lon) if lat else 'No fix'}"
        )
        logger.critical(msg)
        print(f"\n{'='*60}\n{msg}\n{'='*60}\n")

        # Write to log file
        try:
            with open("emergency_log.txt", "a") as f:
                f.write(msg + "\n")
        except Exception:
            pass

        if lat and lon:
            rescue_msg = (
                f"Soldier needs rescue at location: {lat:.6f}, {lon:.6f}"
            )
            logger.critical(rescue_msg)
            print(rescue_msg)

        if self._cb:
            try:
                self._cb(event)
            except Exception as exc:
                logger.error("Emergency callback error: %s", exc)


# ──────────────────────────────────────────────────────────────
# MAX30102 Heart-Rate Reader
# ──────────────────────────────────────────────────────────────
class HeartRateReader:
    """
    Minimal MAX30102 driver using smbus2.
    Uses IR channel peak-detection to estimate BPM.
    For production use, replace with the adafruit_max30102 library
    or a proper peak-detection algorithm.
    """

    # Register map (subset)
    _REG_INTR_STATUS_1 = 0x00
    _REG_MODE_CONFIG   = 0x09
    _REG_SPO2_CONFIG   = 0x0A
    _REG_LED1_PA       = 0x0C   # Red LED
    _REG_LED2_PA       = 0x0D   # IR  LED
    _REG_FIFO_DATA     = 0x07
    _REG_FIFO_WR_PTR   = 0x04
    _REG_FIFO_RD_PTR   = 0x06
    _MODE_HR           = 0x02   # HR-only mode (IR LED only)

    def __init__(self, bus: int, addr: int):
        self._bus_num = bus
        self._addr    = addr
        self._bus     = None
        # Simple IBI tracking
        self._ir_buffer   = []
        self._last_peak   = None
        self._ibis: list  = []

    def init(self) -> bool:
        try:
            import smbus2
            self._bus = smbus2.SMBus(self._bus_num)
            # Reset
            self._bus.write_byte_data(self._addr, self._REG_MODE_CONFIG, 0x40)
            time.sleep(0.1)
            # HR mode
            self._bus.write_byte_data(self._addr, self._REG_MODE_CONFIG, self._MODE_HR)
            # SPO2 config: 400Hz, 18-bit, 411µs pulse
            self._bus.write_byte_data(self._addr, self._REG_SPO2_CONFIG, 0x27)
            # LED power (~10 mA)
            self._bus.write_byte_data(self._addr, self._REG_LED1_PA, 0x24)
            self._bus.write_byte_data(self._addr, self._REG_LED2_PA, 0x24)
            return True
        except Exception as exc:
            logger.debug("MAX30102 init failed: %s", exc)
            return False

    def read_bpm(self) -> Optional[float]:
        """Read FIFO and return estimated BPM, or None if insufficient data."""
        if self._bus is None:
            return None
        try:
            wr  = self._bus.read_byte_data(self._addr, self._REG_FIFO_WR_PTR)
            rd  = self._bus.read_byte_data(self._addr, self._REG_FIFO_RD_PTR)
            num = (wr - rd) & 0x1F
            if num == 0:
                return None

            # Each sample: 3 bytes red + 3 bytes IR (18-bit each)
            raw = self._bus.read_i2c_block_data(
                self._addr, self._REG_FIFO_DATA, num * 6
            )
            for i in range(num):
                ir_raw = (
                    ((raw[i*6+3] & 0x03) << 16) |
                    (raw[i*6+4]          << 8)  |
                    raw[i*6+5]
                )
                self._ir_buffer.append(ir_raw)

            if len(self._ir_buffer) > 200:
                self._ir_buffer = self._ir_buffer[-200:]

            return self._compute_bpm()
        except Exception as exc:
            logger.debug("MAX30102 read error: %s", exc)
            return None

    def _compute_bpm(self) -> Optional[float]:
        """Naive peak detection on IR buffer → BPM."""
        if len(self._ir_buffer) < 50:
            return None
        buf = self._ir_buffer[-100:]
        mn, mx = min(buf), max(buf)
        if mx - mn < 500:   # signal too flat → no finger on sensor
            return None
        threshold = mn + (mx - mn) * 0.6
        peaks = []
        for i in range(1, len(buf) - 1):
            if buf[i] > threshold and buf[i] > buf[i-1] and buf[i] > buf[i+1]:
                peaks.append(i)
        if len(peaks) < 2:
            return None
        intervals = [peaks[j+1] - peaks[j] for j in range(len(peaks)-1)]
        avg_interval_samples = sum(intervals) / len(intervals)
        # Samples at ~100 Hz (400 / SENSOR_POLL_HZ decimation)
        sample_rate = 100
        bpm = 60.0 / (avg_interval_samples / sample_rate)
        return round(bpm, 1) if 30 < bpm < 250 else None


# ──────────────────────────────────────────────────────────────
# MPU6050 IMU Reader
# ──────────────────────────────────────────────────────────────
class IMUReader:
    """Minimal MPU6050 driver for raw accelerometer readings."""

    _REG_PWR_MGMT_1 = 0x6B
    _REG_ACCEL_XOUT = 0x3B
    _ACCEL_SCALE    = 16384.0   # ±2g range → 1g = 16384 LSB

    def __init__(self, bus: int, addr: int):
        self._bus_num = bus
        self._addr    = addr
        self._bus     = None

    def init(self) -> bool:
        try:
            import smbus2
            self._bus = smbus2.SMBus(self._bus_num)
            # Wake up (clear sleep bit)
            self._bus.write_byte_data(self._addr, self._REG_PWR_MGMT_1, 0x00)
            time.sleep(0.1)
            return True
        except Exception as exc:
            logger.debug("MPU6050 init failed: %s", exc)
            return False

    def read_accel_g(self) -> tuple:
        """Return (ax, ay, az) in g-units."""
        if self._bus is None:
            return (0.0, 0.0, 1.0)
        try:
            data = self._bus.read_i2c_block_data(
                self._addr, self._REG_ACCEL_XOUT, 6
            )
            ax = self._to_signed(data[0] << 8 | data[1]) / self._ACCEL_SCALE
            ay = self._to_signed(data[2] << 8 | data[3]) / self._ACCEL_SCALE
            az = self._to_signed(data[4] << 8 | data[5]) / self._ACCEL_SCALE
            return ax, ay, az
        except Exception as exc:
            logger.debug("MPU6050 read error: %s", exc)
            return (0.0, 0.0, 1.0)

    @staticmethod
    def _to_signed(val: int) -> int:
        return val - 65536 if val > 32767 else val


# ──────────────────────────────────────────────────────────────
# NEO-6M GPS Reader
# ──────────────────────────────────────────────────────────────
class GPSReader:
    """
    Reads NMEA sentences from NEO-6M over UART.
    Parses $GPRMC and $GPGGA for lat/lon.
    """

    def __init__(self, port: str, baud: int):
        self._port = port
        self._baud = baud
        self._ser  = None

    def init(self) -> bool:
        try:
            import serial
            self._ser = serial.Serial(
                self._port, self._baud,
                timeout=GPS_READ_TIMEOUT,
            )
            logger.info("GPS serial open: %s @ %d", self._port, self._baud)
            return True
        except Exception as exc:
            logger.debug("GPS init failed (%s): %s", self._port, exc)
            return False

    def read_fix(self) -> Optional[tuple]:
        """Return (lat, lon) as floats or None if no fix."""
        if self._ser is None:
            return None
        try:
            for _ in range(10):   # try up to 10 lines
                line = self._ser.readline().decode("ascii", errors="ignore").strip()
                result = self._parse_nmea(line)
                if result:
                    return result
        except Exception as exc:
            logger.debug("GPS read error: %s", exc)
        return None

    @staticmethod
    def _parse_nmea(sentence: str) -> Optional[tuple]:
        """Parse $GPRMC or $GPGGA and return (lat, lon)."""
        try:
            if not sentence.startswith("$"):
                return None
            parts = sentence.split(",")
            tag = parts[0]

            if tag in ("$GPRMC", "$GNRMC"):
                if len(parts) < 7 or parts[2] != "A":
                    return None   # not active
                lat = GPSReader._nmea_to_decimal(parts[3], parts[4])
                lon = GPSReader._nmea_to_decimal(parts[5], parts[6])
                return (lat, lon) if lat and lon else None

            if tag in ("$GPGGA", "$GNGGA"):
                if len(parts) < 7 or parts[6] == "0":
                    return None   # no fix
                lat = GPSReader._nmea_to_decimal(parts[2], parts[3])
                lon = GPSReader._nmea_to_decimal(parts[4], parts[5])
                return (lat, lon) if lat and lon else None

        except Exception:
            pass
        return None

    @staticmethod
    def _nmea_to_decimal(raw: str, hemi: str) -> Optional[float]:
        """Convert NMEA ddmm.mmmm[NS/EW] to decimal degrees."""
        if not raw:
            return None
        try:
            dot = raw.index(".")
            deg = int(raw[:dot - 2])
            mn  = float(raw[dot - 2:])
            val = deg + mn / 60.0
            if hemi.upper() in ("S", "W"):
                val = -val
            return round(val, 7)
        except Exception:
            return None
