# Helmet-Based 360° Threat Detection & Soldier Monitoring System
## Complete Setup Guide

---

## 1. Hardware Requirements

| Component | Quantity | Connection |
|---|---|---|
| Raspberry Pi 4 (4 GB+ recommended) | 1 | — |
| USB cameras (wide-angle preferred) | 4 | USB hub → Pi |
| Powered USB 3.0 hub | 1 | Pi USB port |
| NEO-6M GPS module | 1 | UART (GPIO 14/15) |
| MAX30102 Heart Rate sensor | 1 | I²C (GPIO 2/3) |
| MPU6050 IMU | 1 | I²C (GPIO 2/3) |
| Active buzzer (3.3 V or 5 V) | 1 | GPIO 18 + GND |
| MicroSD (32 GB+, Class 10) | 1 | Pi slot |

---

## 2. Raspberry Pi OS & System Setup

```bash
# 1. Flash Raspberry Pi OS (64-bit, Bookworm) via Raspberry Pi Imager

# 2. Enable interfaces
sudo raspi-config
#   → Interface Options → I2C       → Enable
#   → Interface Options → Serial    → Disable login shell, Enable hardware serial
#   → Interface Options → Camera    → (not needed for USB cams)

# 3. Update OS
sudo apt update && sudo apt upgrade -y

# 4. Install system dependencies
sudo apt install -y \
    python3 python3-pip python3-venv \
    libopencv-dev python3-opencv \
    espeak espeak-ng libespeak-dev \
    i2c-tools git build-essential \
    python3-smbus libjpeg-dev libpng-dev

# 5. Add user to groups
sudo usermod -aG i2c,dialout,gpio,video $USER
newgrp i2c
```

---

## 3. Python Environment

```bash
# Create and activate virtual environment
cd ~
python3 -m venv helmet_env
source helmet_env/bin/activate

# Install Python packages
pip install --upgrade pip

# Core
pip install opencv-python-headless numpy

# YOLO options (install ONE):
# Option A: Ultralytics YOLOv8 (recommended)
pip install ultralytics

# Option B: YOLOv5 via torch (heavier, slower)
pip install torch torchvision --index-url https://download.pytorch.org/whl/cpu

# Sensors
pip install smbus2 pyserial RPi.GPIO adafruit-circuitpython-max30102

# TTS
pip install pyttsx3
```

---

## 4. Camera Index Detection

Plug in all 4 cameras via the powered USB hub, then run:

```bash
# List all video devices
ls /dev/video*
# Expected output: /dev/video0  /dev/video1  /dev/video2  /dev/video3
# (Each camera usually creates 2 entries: video0+video1, video2+video3…)
# Actual capture devices are the even-numbered ones on most Pi setups.

# Test each camera individually
python3 - << 'EOF'
import cv2
for i in range(8):
    cap = cv2.VideoCapture(i)
    if cap.isOpened():
        ret, frame = cap.read()
        print(f"Camera {i}: {'OK' if ret else 'opened but no frame'}")
        cap.release()
    else:
        print(f"Camera {i}: not available")
EOF
```

Update `camera_handler.py` → `CAMERA_DIRECTIONS` dict if your indices differ:

```python
CAMERA_DIRECTIONS = {
    0: "Front",   # ← change index if needed
    1: "Back",
    2: "Left",
    3: "Right",
}
```

---

## 5. Sensor Wiring

### MAX30102 (Heart Rate) — I²C

```
MAX30102 Pin    →   Raspberry Pi Pin
VIN / VCC       →   Pin 1  (3.3 V)
GND             →   Pin 6  (GND)
SDA             →   Pin 3  (GPIO 2, SDA1)
SCL             →   Pin 5  (GPIO 3, SCL1)
```

### MPU6050 (IMU) — I²C  (shares same I²C bus, different address)

```
MPU6050 Pin     →   Raspberry Pi Pin
VCC             →   Pin 1  (3.3 V)
GND             →   Pin 6  (GND)
SDA             →   Pin 3  (GPIO 2, SDA1)
SCL             →   Pin 5  (GPIO 3, SCL1)
AD0             →   GND    (sets address to 0x68)
```

### NEO-6M GPS — UART

```
NEO-6M Pin      →   Raspberry Pi Pin
VCC             →   Pin 2  (5 V)
GND             →   Pin 6  (GND)
TX (GPS out)    →   Pin 10 (GPIO 15, RXD)
RX (GPS in)     →   Pin 8  (GPIO 14, TXD)
```

### Buzzer — GPIO

```
Buzzer (+)      →   Pin 12 (GPIO 18)
Buzzer (–)      →   Pin 6  (GND)
```

> **Note**: For a 5 V active buzzer use a transistor (e.g., 2N2222) with a
> 1 kΩ base resistor between GPIO 18 and the transistor base.

### Verify I²C devices

```bash
sudo i2cdetect -y 1
# Expected:
#   0x57  → MAX30102
#   0x68  → MPU6050
```

### Verify GPS serial

```bash
sudo cat /dev/ttyAMA0
# You should see NMEA sentences like:
# $GPRMC,123519,A,4807.038,N,01131.000,E,022.4,084.4,230394,003.1,W*6A
```

---

## 6. Project Structure

```
helmet_system/
├── main.py             ← Entry point
├── camera_handler.py   ← Camera state machine + annotation
├── threat_detection.py ← YOLO / ONNX / motion detector
├── sensor_module.py    ← GPS, HR, IMU sensor drivers
├── yolov5n.onnx        ← Downloaded automatically on first run
├── helmet_system.log   ← Auto-generated runtime log
└── emergency_log.txt   ← Auto-generated emergency events
```

---

## 7. Running the System

```bash
# Activate environment
source ~/helmet_env/bin/activate

# Navigate to project folder
cd ~/helmet_system

# Full system with display
python3 main.py

# Headless (SSH / no monitor)
python3 main.py --no-display

# Disable TTS (e.g., testing on desktop)
python3 main.py --no-tts

# Disable buzzer
python3 main.py --no-buzzer

# All flags combined (sensor + log only)
python3 main.py --no-display --no-tts --no-buzzer

# Quit: press Ctrl+C or 'Q' in the display window
```

---

## 8. Autostart on Boot (systemd)

```bash
sudo nano /etc/systemd/system/helmet.service
```

Paste:

```ini
[Unit]
Description=Helmet 360 Threat Detection
After=multi-user.target

[Service]
Type=simple
User=pi
WorkingDirectory=/home/pi/helmet_system
ExecStart=/home/pi/helmet_env/bin/python3 main.py --no-display
Restart=on-failure
RestartSec=5

[Install]
WantedBy=multi-user.target
```

```bash
sudo systemctl daemon-reload
sudo systemctl enable helmet.service
sudo systemctl start  helmet.service
sudo systemctl status helmet.service
```

---

## 9. Adjustable Thresholds

Edit the constants at the top of each file:

### `camera_handler.py`
| Constant | Default | Description |
|---|---|---|
| `MONITOR_DURATION` | 10 s | Time per camera when no threat |
| `ALERT_DURATION` | 20 s | Time camera stays on threat |
| `MOTION_THRESHOLD` | 1500 px² | Contour area to trigger motion alert |
| `CAMERA_FPS` | 15 | Target frame rate |

### `sensor_module.py`
| Constant | Default | Description |
|---|---|---|
| `HEART_RATE_LOW_BPM` | 50 | BPM threshold for emergency |
| `FALL_G_THRESHOLD` | 2.5 g | Peak g-force to detect fall impact |
| `FALL_STILLNESS_G` | 0.3 g | G-force confirming stillness after fall |
| `FALL_WINDOW_SEC` | 1.5 s | Time window for stillness after spike |

### `threat_detection.py`
| Constant | Default | Description |
|---|---|---|
| `CONF_THRESHOLD` | 0.40 | Minimum YOLO confidence |
| `NMS_THRESHOLD` | 0.45 | IoU for NMS |
| `INPUT_SIZE` | 320 | YOLO input resolution (try 256 for more speed) |

---

## 10. Performance Tips (Raspberry Pi 4)

```bash
# 1. Overclock (optional, add heatsink + fan first)
sudo nano /boot/config.txt
# Add:
# over_voltage=6
# arm_freq=2000

# 2. Disable desktop environment for headless
sudo systemctl set-default multi-user.target

# 3. GPU memory split (cameras don't need GPU)
# In /boot/config.txt:
# gpu_mem=64

# 4. Use tmpfs for logs (reduce SD card wear)
# In /etc/fstab:
# tmpfs /tmp tmpfs defaults,noatime,size=100m 0 0
```

---

## 11. Troubleshooting

| Symptom | Fix |
|---|---|
| Camera not opening | Run `ls /dev/video*`, verify hub power supply (≥3 A) |
| `Cannot open camera` error | Try different index (0,2,4,6); USB cameras on Pi often skip indices |
| I²C device not found | Check wiring, run `i2cdetect -y 1`, verify 3.3 V supply |
| GPS no fix | Move outdoors, wait 60–90 s for cold start |
| TTS silent | `sudo apt install espeak`, check `pyttsx3` init |
| High CPU usage | Lower `CAMERA_FPS` and `INPUT_SIZE` in config |
| YOLO download fails | Pre-download model: `python3 -c "from ultralytics import YOLO; YOLO('yolov8n.pt')"` |

---

## 12. Threat Log Format

Threats are appended to `helmet_system.log`:

```
2025-08-15 14:32:11 [WARNING] main: THREAT ALERT: Look at your front, threat detected at 4 meters.
```

Emergencies are also written to `emergency_log.txt`:

```
[EMERGENCY] 2025-08-15 14:35:02  Reason: Low heart rate: 42 BPM
  GPS: 19.076090, 72.877426
Soldier needs rescue at location: 19.076090, 72.877426
```
