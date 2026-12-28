# 🪖 Smart Combat Helmet — Setup Guide
## Soldier Motion & Fall Monitoring | Final Year Project

---

## HOW IT WORKS

```
[SOLDIER HELMET]                    [BASE CAMP]
RPi 4 + Sensors                   Android Phone
  ↓                                     ↑
  ↓ Emergency detected                  ↑
  ↓ Connect to any WiFi hotspot         ↑
  ↓ (2 seconds)                         ↑
  └──── Twilio API ──── SMS ───────────┘
        (internet)
```

No GSM module. No SIM card on helmet. No dashboard.
Just sensors → WiFi → Twilio → SMS to base camp phone.

---

## SENSORS USED

| Sensor  | Purpose |
|---------|---------|
| MPU6050 | Accelerometer + Gyroscope — fall, impact, tilt detection |
| NEO-6M  | GPS — soldier location in every alert SMS |

> ⚠️ MAX30100 (heart rate / SpO2) is **not used** in this version.

---

## STEP 1 — Create FREE Twilio Account

1. Go to: **https://www.twilio.com/try-twilio**
2. Sign up with your email (free, no credit card needed)
3. Verify your phone number
4. After login, go to **Console Dashboard**
5. Note down:
   ```
   Account SID  : ACxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx
   Auth Token   : xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx
   Phone Number : +1xxxxxxxxxx  (Twilio gives you one free)
   ```

> ✅ Free trial gives you $15 credit ≈ 500 SMS messages

---

## STEP 2 — Verify Base Camp Phone Number

On free trial, Twilio only sends SMS to verified numbers:

1. Twilio Console → **Phone Numbers → Verified Caller IDs**
2. Click **"Add a new number"**
3. Enter base camp Android phone number (with +91 country code)
4. Enter the OTP received on that phone
5. ✅ Now Twilio can SMS that number

---

## STEP 3 — Edit helmet_monitor.py

```python
CONFIG = {
    "SOLDIER_ID"      : "HELMET-001",          # Your soldier ID
    "SOLDIER_NAME"    : "Your Name",            # Soldier name

    "TWILIO_SID"      : "ACxxxxxxxxxxxx",       # ← Paste Account SID
    "TWILIO_TOKEN"    : "your_auth_token",      # ← Paste Auth Token
    "TWILIO_FROM"     : "+1xxxxxxxxxx",         # ← Your Twilio number
    "BASE_CAMP_PHONE" : "+91xxxxxxxxxx",        # ← Base camp phone
}
```

---

## STEP 4 — Install on Raspberry Pi

```bash
# Update RPi
sudo apt update && sudo apt upgrade -y

# Enable I2C (for MPU6050)
sudo raspi-config
# → Interface Options → I2C → Enable

# Enable Serial UART (for GPS)
sudo raspi-config
# → Interface Options → Serial Port
#   → Login shell: NO
#   → Hardware enabled: YES

# Reboot
sudo reboot

# Install Python packages
cd ~/smart_helmet
pip3 install -r requirements.txt
```

---

## STEP 5 — Transfer Files to RPi

```bash
scp -r smart_helmet/ pi@192.168.1.XXX:/home/pi/
```
(replace XXX with your RPi IP address)

---

## STEP 6 — Connect WiFi Hotspot

```bash
sudo nmcli dev wifi connect "YourHotspotName" password "YourPassword"
ping google.com -c 3
```

---

## STEP 7 — Run the System

```bash
cd /home/pi/smart_helmet
python3 helmet_monitor.py
```

Live output:
```
╔══════════════════════════════════════════════╗
║      SMART COMBAT HELMET — MONITORING        ║
║  Soldier : Nandinee                          ║
║  ID      : HELMET-001                        ║
║  Mode    : HARDWARE                          ║
╚══════════════════════════════════════════════╝

TIME                   ACCEL(g)  PITCH°  ROLL°  TEMP°C  FALL  STATUS
────────────────────────────────────────────────────────────────────────────
2024-01-15 14:30:01      1.002     2.1    1.3    36.5     no  ✓ NORMAL
2024-01-15 14:30:02      1.001     2.0    1.2    36.5     no  ✓ NORMAL
```

Alert SMS received at base camp:
```
🚨 SMART HELMET ALERT 🚨
Soldier  : Nandinee (HELMET-001)
Alert    : FALL DETECTED
Accel    : 3.24 g
Head Tilt: Pitch 12.5° | Roll 8.3°
Location : 18.520412, 73.856712
Maps     : https://maps.google.com/?q=18.520412,73.856712
Time     : 2024-01-15 14:30:05
```

---

## WIRING

### MPU6050 → RPi 4

| MPU6050 | RPi Pin         |
|---------|-----------------|
| VCC     | Pin 1 (3.3V)    |
| GND     | Pin 9 (GND)     |
| SDA     | Pin 3 (GPIO2)   |
| SCL     | Pin 5 (GPIO3)   |
| AD0     | Pin 9 (GND)     |

### NEO-6M GPS → RPi 4

| NEO-6M | RPi Pin          |
|--------|------------------|
| VCC    | Pin 4 (5V)       |
| GND    | Pin 14 (GND)     |
| TX     | Pin 10 (RXD)     |
| RX     | Pin 8  (TXD)     |

---

## ALERT CONDITIONS

| Condition | Threshold | SMS Sent |
|-----------|-----------|----------|
| Fall Detected | Accel > 2.5g OR Gyro > 200°/s | ✅ Yes |
| High Impact / Blast | Accel > 3.5g | ✅ Yes |
| Soldier Unconscious | No movement 30 s after fall | ✅ Yes |
| Abnormal Head Tilt | Pitch or Roll > 60° | ✅ Yes |

---

## TESTING WITHOUT HARDWARE

Run on any laptop/PC — simulation mode fires automatically:

```bash
pip install twilio
python3 helmet_monitor.py
```

Simulation timeline:

| Second | Event |
|--------|-------|
| 20 | Fall spike injected (3.2g, gyro 260°/s) → SMS |
| 50 | High-impact / blast event (4.1g) → SMS |
| 50 | No-movement timer starts; at 80 s → Unconscious SMS |

---

## TROUBLESHOOTING

| Problem | Fix |
|---------|-----|
| "Authentication Error" | Check TWILIO_SID and TWILIO_TOKEN in config |
| SMS not received | Verify base camp number in Twilio console |
| I2C sensor not found | Run `i2cdetect -y 1` — check wiring |
| GPS no fix | Place outdoors, wait 2–5 minutes for satellite lock |
| No internet for SMS | Check hotspot: `ping google.com` |
