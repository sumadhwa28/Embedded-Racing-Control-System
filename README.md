# Embedded Racing — DIY Arduino Car Controller

A low-cost, DIY steering wheel and button controller built with an **Arduino Uno R3**, cardboard steering wheel, potentiometer, push buttons, and a Python PC bridge script. It works with both keyboard-based and gamepad-supported PC racing games on **Linux** and **Windows**.

![Embedded Racing Setup](assets/setup.png)

## Features

- **Dual Steering Inputs:** Turn the potentiometer steering wheel for analog control, or use the Left/Right push buttons to override the wheel with smooth ramping (pressing both buttons together centers the steering).
- **3 Steering Modes:**
  - `pwm` *(default)* — Rapidly taps Left/Right keys proportionally to how far you turn the wheel. Works with any keyboard racing game on **Linux and Windows**.
  - `gamepad` *(Linux only)* — Emulates a virtual Xbox 360 controller with a true analog steering axis and triggers.
  - `digital` — Classic full-left / center / full-right key presses on **Linux and Windows**.
- **Wayland, X11 & Windows Support:** Automatically uses `uinput` on Linux Wayland and `pynput` on Linux X11 and Windows.
- **Visual Feedback:** 4 status LEDs mirror active steering, gas, and brake inputs, plus a startup LED self-test.
- **Safety Watchdog:** Automatically releases all keys/axes if the serial connection drops for more than 0.5 s or when you press `Ctrl+C`.

## Hardware & Wiring

### Components
- 1× Arduino Uno R3
- 1× Potentiometer (mounted to the steering wheel)
- 4× Push buttons (Gas, Brake, Left, Right)
- 4× LEDs + current-limiting resistors
- Breadboards and jumper wires

### Pin Assignments

| Component | Arduino Pin | Notes |
| :--- | :---: | :--- |
| Steering Potentiometer (Wiper) | `A0` | Outer pins to `5V` and `GND` |
| Gas Button | `2` | Wired to `GND` (`INPUT_PULLUP`) |
| Brake Button | `3` | Wired to `GND` (`INPUT_PULLUP`) |
| Left LED | `4` | With resistor to `GND` |
| Right LED | `5` | With resistor to `GND` |
| Gas LED | `6` | With resistor to `GND` |
| Brake LED | `7` | With resistor to `GND` |
| Left Steering Button | `8` | Wired to `GND` (`INPUT_PULLUP`) |
| Right Steering Button | `9` | Wired to `GND` (`INPUT_PULLUP`) |

## Setup & Installation

### 1. Flash the Arduino (All Platforms)
1. Open `arduino/car_controller.ino` in the Arduino IDE.
2. Select **Arduino Uno** and your serial port.
3. Upload the sketch. The 4 LEDs will blink in sequence to confirm wiring.
4. **Close the Arduino Serial Monitor** before running `bridge.py`.

---

### 2. PC Setup

#### Linux
1. **Install Python dependencies:**
   ```bash
   pip install -r requirements.txt
   ```
2. **Grant serial port access:**
   ```bash
   sudo usermod -aG dialout $USER
   ```
   *(Log out and back in for this change to take effect.)*
3. **Enable `/dev/uinput`** *(required for Wayland or `--steer gamepad` mode)*:
   ```bash
   sudo modprobe uinput
   sudo chmod 666 /dev/uinput
   ```

#### Windows
1. **Install Python dependencies** (in Command Prompt or PowerShell):
   ```powershell
   pip install -r requirements.txt
   ```
   *(The Linux-only `evdev` package is automatically skipped on Windows.)*
2. **Check your COM port** *(optional — `bridge.py` auto-detects it)*:
   - Open **Device Manager → Ports (COM & LPT)** to confirm your Arduino port (e.g., `COM3`).
   - *Note:* If your Uno clone uses a CH340 USB chip and isn't detected, install the CH340 Windows driver first.

---

## Usage

### Calibration (All Platforms)
Run monitor mode first to find your steering wheel's exact center value without pressing any keys:
```bash
# Linux
python3 bridge.py --monitor

# Windows
python bridge.py --monitor
```
Alternatively, hold the wheel straight at startup and pass `--autocenter`.

### Playing Games

#### Linux
Supports **Wayland** (`uinput`), **X11** (`pynput`), and **Virtual Xbox 360 Gamepad** mode:
```bash
# Smooth PWM steering with Arrow keys (default)
python3 bridge.py --center 503

# Smooth PWM steering with WASD keys
python3 bridge.py --center 503 --keys wasd

# Virtual Xbox 360 Gamepad mode (smoothest analog steering)
python3 bridge.py --steer gamepad --center 503

# Auto-center at startup
python3 bridge.py --autocenter

# Specify port manually if auto-detect fails
python3 bridge.py --port /dev/ttyACM0 --center 503
```

#### Windows
Supports **PWM** and **Digital** keyboard modes via `pynput` *(Note: `--steer gamepad` and `--backend uinput` are Linux-only)*:
```powershell
# Smooth PWM steering with Arrow keys (default)
python bridge.py --center 503

# Smooth PWM steering with WASD keys
python bridge.py --center 503 --keys wasd

# Auto-center at startup
python bridge.py --autocenter

# Specify COM port manually if auto-detect fails
python bridge.py --port COM3 --center 503
```

### Tuning & CLI Options

| Flag | Default | Description |
| :--- | :---: | :--- |
| `--port` | auto | Serial port (e.g., `/dev/ttyACM0` on Linux, `COM3` on Windows) |
| `--baud` | `115200` | Serial baud rate |
| `--keys` | `arrows` | Key layout: `arrows` or `wasd` |
| `--steer` | `pwm` | Mode: `pwm`, `gamepad` *(Linux only)*, or `digital` |
| `--backend` | `auto` | Key backend: `auto`, `uinput` *(Linux only)*, or `pynput` |
| `--monitor` | `False` | Print live sensor values without pressing any keys |
| `--center` | `512` | Potentiometer value when the wheel is straight |
| `--autocenter` | `False` | Measure and set the wheel's center position automatically at startup |
| `--deadzone` | `25` | Counts around center ignored |
| `--travel` | `300` | Counts from center to full lock (smaller = more sensitive) |
| `--curve` | `1.3` | Response curve (`1.0` = linear; higher = gentler near center) |
| `--smooth` | `0.35` | Smoothing factor (`0.05` = very smooth/laggy, `1.0` = none) |
| `--invert` | `False` | Flip left/right direction of the steering knob |
| `--button-rate` | `3.0` | How fast Left/Right buttons ramp to full lock (per second) |
| `--pwm-period` | `0.040` | Seconds per tap cycle in `pwm` mode |

## Serial Protocol

The Arduino communicates at **115200 baud** using newline-terminated messages sent immediately on any state change, plus every `10 ms` (100 Hz heartbeat):

```text
<S><G><B><l><r>,<pot>
```

- `S`: Combined steering state (`L`, `C`, or `R`)
- `G`, `B`: Gas and Brake buttons (`1` = pressed, `0` = released)
- `l`, `r`: Left and Right override buttons (`1` = pressed, `0` = released)
- `pot`: Smoothed potentiometer reading (`0`–`1023`)

Example: `C1000,503` (Centered, Gas pressed, Brake/Left/Right released, potentiometer at `503`).
