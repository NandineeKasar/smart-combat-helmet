"""
camera_handler.py
=================
Manages 4 USB cameras for 360° helmet-based threat detection.

Camera Mapping:
  Index 0 → Front
  Index 1 → Back
  Index 2 → Left
  Index 3 → Right

State Machine:
  MONITORING → (10s no threat) → SWITCH_CAMERA
  MONITORING → (threat found)  → ALERT (20s) → MONITORING (same cam) → SWITCH_CAMERA
"""

import cv2
import time
import logging
import threading
import numpy as np
from collections import deque
from enum import Enum, auto
from dataclasses import dataclass, field
from typing import Optional, Tuple

logger = logging.getLogger(__name__)

# ──────────────────────────────────────────────────────────────
# Configuration constants  (edit here to tune behaviour)
# ──────────────────────────────────────────────────────────────
CAMERA_INDICES    = {0: 0, 1: 2, 2: 4, 3: 6}
CAMERA_DIRECTIONS = {0: "Front", 1: "Back", 2: "Left", 3: "Right"}
MONITOR_DURATION   = 15   # seconds each camera stays active (no threat)
ALERT_DURATION     = 15   # seconds to display alert before cycling
FRAME_WIDTH        = 640
FRAME_HEIGHT       = 480
CAMERA_FPS         = 15   # target FPS per active camera
MOTION_THRESHOLD   = 1500 # pixel-diff area to flag as motion
MOTION_BLUR_KSIZE  = 21   # Gaussian blur kernel for motion detection


# ──────────────────────────────────────────────────────────────
# State machine states
# ──────────────────────────────────────────────────────────────
class CamState(Enum):
    MONITORING = auto()   # reading frames, no threat
    ALERT      = auto()   # threat locked; blinking overlay for ALERT_DURATION
    SWITCHING  = auto()   # transitional state while opening next camera


@dataclass
class ThreatInfo:
    """Carries everything the display layer needs about a detected threat."""
    bbox: Tuple[int, int, int, int]   # (x1, y1, x2, y2)
    label: str
    confidence: float
    distance_m: float
    direction: str
    timestamp: float = field(default_factory=time.time)


# ──────────────────────────────────────────────────────────────
# CameraHandler
# ──────────────────────────────────────────────────────────────
class CameraHandler:
    """
    Opens one camera at a time, rotates every MONITOR_DURATION seconds,
    and stays locked on a camera for ALERT_DURATION when a threat is found.

    Thread-safe: a background thread drives the state machine.
    The main thread calls get_annotated_frame() to receive the latest frame.
    """

    def __init__(self, detector, alert_callback=None):
        """
        Parameters
        ----------
        detector       : ThreatDetector instance (has .detect(frame) method)
        alert_callback : callable(ThreatInfo) invoked when a new threat fires
        """
        self.detector        = detector
        self.alert_callback  = alert_callback

        self._lock           = threading.Lock()
        self._stop_event     = threading.Event()

        # Current camera state
        self._cam_index      = 0
        self._cap: Optional[cv2.VideoCapture] = None
        self._state          = CamState.MONITORING
        self._state_started  = time.time()

        # Latest annotated frame (BGR numpy array)
        self._latest_frame: Optional[np.ndarray] = None
        self._latest_threat: Optional[ThreatInfo] = None

        # Motion detection background model
        self._prev_gray: Optional[np.ndarray] = None

        # Blink control (red circle overlay)
        self._blink_on       = False
        self._last_blink     = time.time()
        self._blink_interval = 0.4   # seconds

        # Threat log (direction, label, distance, timestamp)
        self.threat_log: list = []

        logger.info("CameraHandler initialised. Detector: %s", type(detector).__name__)

    # ── Public API ────────────────────────────────────────────

    def start(self):
        """Open first camera and start the background processing thread."""
        self._open_camera(self._cam_index)
        self._thread = threading.Thread(target=self._loop, daemon=True, name="cam-loop")
        self._thread.start()
        logger.info("CameraHandler started.")

    def stop(self):
        """Signal background thread to stop and release camera."""
        self._stop_event.set()
        if self._thread.is_alive():
            self._thread.join(timeout=5)
        self._release_camera()
        logger.info("CameraHandler stopped.")

    def get_annotated_frame(self) -> Optional[np.ndarray]:
        """Return the most recent annotated frame (thread-safe copy)."""
        with self._lock:
            if self._latest_frame is None:
                return None
            return self._latest_frame.copy()

    def get_status(self) -> dict:
        """Return a dict snapshot of current state for the UI."""
        with self._lock:
            threat = self._latest_threat
            return {
                "camera_index": self._cam_index,
                "direction":    CAMERA_DIRECTIONS.get(self._cam_index, "Unknown"),
                "state":        self._state.name,
                "threat":       threat,
            }

    # ── Internal helpers ──────────────────────────────────────

    def _open_camera(self, index: int):
        self._release_camera()
        logger.info("Opening camera %d (%s)…", index, CAMERA_DIRECTIONS.get(index))
        device = CAMERA_INDICES.get(index, index)
        cap = cv2.VideoCapture(device, cv2.CAP_V4L2)
        if not cap.isOpened():
            # Fallback: try without backend hint
            cap = cv2.VideoCapture(device)
        if not cap.isOpened():
            logger.error("Cannot open camera %d – check USB connection.", index)
            cap = None
        else:
            cap.set(cv2.CAP_PROP_FRAME_WIDTH,  FRAME_WIDTH)
            cap.set(cv2.CAP_PROP_FRAME_HEIGHT, FRAME_HEIGHT)
            # Force MJPEG: USB cameras default to raw YUYV which saturates
            # the USB 2.0 bus on Pi 4 and drops FPS below the target rate.
            cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))
            cap.set(cv2.CAP_PROP_FPS,          CAMERA_FPS)
            cap.set(cv2.CAP_PROP_BUFFERSIZE,   1)   # low-latency
        self._cap = cap
        self._prev_gray = None   # reset motion baseline on camera switch

    def _release_camera(self):
        if self._cap is not None:
            try:
                self._cap.release()
            except Exception:
                pass
            self._cap = None

    def _next_camera(self):
        self._cam_index = (self._cam_index + 1) % 4
        logger.info("Switching to camera %d (%s).", self._cam_index,
                    CAMERA_DIRECTIONS.get(self._cam_index))
        self._state = CamState.SWITCHING

    # ── Main loop (runs in background thread) ─────────────────

    def _loop(self):
        while not self._stop_event.is_set():
            # ── Handle SWITCHING state ────────────────────────
            if self._state == CamState.SWITCHING:
                self._open_camera(self._cam_index)
                self._state         = CamState.MONITORING
                self._state_started = time.time()
                with self._lock:
                    self._latest_threat = None
                continue

            # ── Read frame ────────────────────────────────────
            if self._cap is None or not self._cap.isOpened():
                logger.warning("Camera %d unavailable; attempting reopen…", self._cam_index)
                time.sleep(1)
                self._open_camera(self._cam_index)
                continue

            ret, frame = self._cap.read()
            if not ret or frame is None:
                logger.warning("Empty frame from camera %d.", self._cam_index)
                time.sleep(0.05)
                continue

            elapsed = time.time() - self._state_started
            direction = CAMERA_DIRECTIONS.get(self._cam_index, "Unknown")

            # ── MONITORING state ──────────────────────────────
            if self._state == CamState.MONITORING:
                threat = self._detect_threat(frame)

                if threat is not None:
                    threat.direction = direction
                    logger.info("THREAT on %s: %s @ %.1f m", direction,
                                threat.label, threat.distance_m)
                    self.threat_log.append({
                        "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
                        "direction": direction,
                        "label":     threat.label,
                        "distance":  threat.distance_m,
                        "confidence": threat.confidence,
                    })
                    with self._lock:
                        self._latest_threat = threat
                    self._state         = CamState.ALERT
                    self._state_started = time.time()
                    if self.alert_callback:
                        try:
                            self.alert_callback(threat)
                        except Exception as exc:
                            logger.error("Alert callback error: %s", exc)
                else:
                    # No threat – check if monitoring window expired
                    if elapsed >= MONITOR_DURATION:
                        self._next_camera()
                        continue

                annotated = self._annotate_safe(frame, direction, elapsed)

            # ── ALERT state ───────────────────────────────────
            elif self._state == CamState.ALERT:
                with self._lock:
                    threat = self._latest_threat
                    # Re-check for updated detections
                    new_threat = self._detect_threat(frame)
                    if new_threat is not None:
                        new_threat.direction = direction
                        self._latest_threat = new_threat
                        threat = new_threat

                annotated = self._annotate_threat(frame, threat, elapsed)

                if elapsed >= ALERT_DURATION:
                    logger.info("Alert window ended on %s. Continuing monitoring.", direction)
                    self._state         = CamState.MONITORING
                    self._state_started = time.time()

            with self._lock:
                self._latest_frame = annotated

            # Cap CPU usage – sleep for remainder of frame period
            time.sleep(max(0, 1.0 / CAMERA_FPS - 0.005))

    # ── Threat detection (calls injected detector + motion fallback) ──

    def _detect_threat(self, frame: np.ndarray) -> Optional[ThreatInfo]:
        """Run YOLO detector then fall back to motion detection."""
        # 1) YOLO-based detection
        try:
            results = self.detector.detect(frame)
            if results:
                return results[0]   # highest-confidence detection
        except Exception as exc:
            logger.warning("Detector error: %s", exc)

        # 2) Motion-based fallback
        return self._motion_detect(frame)

    def _motion_detect(self, frame: np.ndarray) -> Optional[ThreatInfo]:
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        gray = cv2.GaussianBlur(gray, (MOTION_BLUR_KSIZE, MOTION_BLUR_KSIZE), 0)

        if self._prev_gray is None:
            self._prev_gray = gray
            return None

        diff  = cv2.absdiff(self._prev_gray, gray)
        _, th = cv2.threshold(diff, 25, 255, cv2.THRESH_BINARY)
        conts, _ = cv2.findContours(th, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        self._prev_gray = gray

        for c in conts:
            area = cv2.contourArea(c)
            if area > MOTION_THRESHOLD:
                x, y, w, h = cv2.boundingRect(c)
                dist = self._estimate_distance(h, frame.shape[0])
                return ThreatInfo(
                    bbox       = (x, y, x + w, y + h),
                    label      = "Motion",
                    confidence = 0.60,
                    distance_m = dist,
                    direction  = "",
                )
        return None

    # ── Distance heuristic ────────────────────────────────────

    @staticmethod
    def _estimate_distance(bbox_height_px: int, frame_height: int) -> float:
        """
        Simple heuristic: assume an average person is ~1.7 m tall and occupies
        the full frame height at ~1 m. Scale inversely with bbox height.
        distance ≈ (frame_height / bbox_height) * reference_distance
        """
        if bbox_height_px <= 0:
            return 99.0
        ref_dist   = 1.7   # metres at reference bbox height
        ref_height = frame_height * 0.85   # reference: person fills 85% of frame
        distance   = (ref_height / bbox_height_px) * ref_dist
        return round(min(max(distance, 0.5), 50.0), 1)

    # ── Frame annotation helpers ──────────────────────────────

    def _annotate_safe(self, frame: np.ndarray,
                       direction: str, elapsed: float) -> np.ndarray:
        out = frame.copy()
        h, w = out.shape[:2]

        # Direction label (top-left)
        self._put_label(out, f"DIR: {direction}", (10, 30),
                        color=(0, 220, 0), scale=0.9, thickness=2)
        # Status (top-right)
        self._put_label(out, "STATUS: SAFE", (w - 220, 30),
                        color=(0, 220, 0), scale=0.9, thickness=2)
        # Timer bar at bottom
        remaining = max(0, MONITOR_DURATION - elapsed)
        bar_w = int((remaining / MONITOR_DURATION) * w)
        cv2.rectangle(out, (0, h - 8), (bar_w, h), (0, 200, 0), -1)
        return out

    def _annotate_threat(self, frame: np.ndarray,
                         threat: Optional[ThreatInfo], elapsed: float) -> np.ndarray:
        out = frame.copy()
        h, w = out.shape[:2]
        direction = CAMERA_DIRECTIONS.get(self._cam_index, "Unknown")

        if threat is not None:
            x1, y1, x2, y2 = threat.bbox
            # Red bounding box
            cv2.rectangle(out, (x1, y1), (x2, y2), (0, 0, 255), 3)
            # Label above box
            label_txt = (f"{threat.label} {threat.confidence:.0%} "
                         f"~{threat.distance_m:.1f}m")
            cv2.rectangle(out, (x1, y1 - 26), (x2, y1), (0, 0, 200), -1)
            cv2.putText(out, label_txt, (x1 + 4, y1 - 8),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.55, (255, 255, 255), 1,
                        cv2.LINE_AA)

        # Blinking red circle (top-centre)
        self._update_blink()
        if self._blink_on:
            cx = w // 2
            cv2.circle(out, (cx, 40), 22, (0, 0, 255), -1)
            cv2.putText(out, "!", (cx - 7, 48),
                        cv2.FONT_HERSHEY_SIMPLEX, 1.0, (255, 255, 255), 2,
                        cv2.LINE_AA)

        # Direction label
        self._put_label(out, f"DIR: {direction}", (10, 30),
                        color=(0, 0, 255), scale=0.9, thickness=2)
        # Status
        self._put_label(out, "STATUS: ALERT", (w - 240, 30),
                        color=(0, 0, 255), scale=0.9, thickness=2)
        # Distance
        if threat:
            self._put_label(out,
                            f"THREAT ~ {threat.distance_m:.1f} m",
                            (10, h - 20),
                            color=(0, 0, 255), scale=0.8, thickness=2)

        # Alert countdown bar (red)
        remaining = max(0, ALERT_DURATION - elapsed)
        bar_w = int((remaining / ALERT_DURATION) * w)
        cv2.rectangle(out, (0, h - 8), (bar_w, h), (0, 0, 200), -1)
        return out

    def _update_blink(self):
        now = time.time()
        if now - self._last_blink >= self._blink_interval:
            self._blink_on    = not self._blink_on
            self._last_blink  = now

    @staticmethod
    def _put_label(img, text, pos, color=(255, 255, 255),
                   scale=0.7, thickness=2):
        cv2.putText(img, text, pos,
                    cv2.FONT_HERSHEY_SIMPLEX, scale, (0, 0, 0),
                    thickness + 2, cv2.LINE_AA)          # black outline
        cv2.putText(img, text, pos,
                    cv2.FONT_HERSHEY_SIMPLEX, scale, color,
                    thickness, cv2.LINE_AA)
