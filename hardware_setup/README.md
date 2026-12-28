# Hardware Setup

## Components
- Raspberry Pi 4 (4 GB or more recommended)
- microSD card (32 GB or more) and power supply
- 4 USB cameras and a powered USB hub
- MPU6050 accelerometer and gyroscope
- MAX30102 heart rate sensor
- NEO-6M GPS module
- Buzzer
- Jumper wires

## Connections
| Component | Component pin | Raspberry Pi pin |
|---|---|---|
| MPU6050 | VCC, GND, SDA, SCL, AD0 | 1 (3.3 V), 9, 3, 5, 9 |
| MAX30102 | VIN, GND, SDA, SCL | 1 (3.3 V), 6, 3, 5 |
| NEO-6M GPS | VCC, GND, TX, RX | 4 (5 V), 14, 10, 8 |
| Buzzer | +, - | 12 (GPIO 18), any free GND |
| Cameras | USB | Powered USB hub to Pi |

A 5 V buzzer needs a transistor driver; don't connect it straight to GPIO.

## Photos