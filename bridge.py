#!/usr/bin/env python3
"""
DIY Car Controller - PC bridge v2 (smooth steering, Linux-friendly)

Steering modes (--steer):
  pwm      (default) Taps Left/Right keys rapidly; the further you turn the
           knob, the longer the key is held. Works with ANY keyboard game.
  gamepad  Virtual Xbox-style controller with a real analog steering axis.
           Smoothest, but only for games that support gamepads.
  digital  Old behaviour: full left / center / full right.

Key backends (--backend), for pwm/digital modes:
  uinput   works on Wayland and X11      pynput  X11 only
  auto     uinput on Wayland, pynput otherwise

Examples:
    python bridge.py --monitor --center 503     # calibration view
    python bridge.py --center 503               # smooth steering, arrow keys
    python bridge.py --center 503 --keys wasd
    python bridge.py --steer gamepad --center 503

Arduino message format: "<S><G><B><l><r>,<pot>"  e.g. "C1000,503"
Left/Right buttons override the knob while held (ramping smoothly).
Ctrl+C quits and releases everything.
"""

import argparse
import atexit
import os
import sys
import time

import serial
from serial.tools import list_ports

LAYOUTS = {
    "arrows": {"left": "left", "right": "right", "gas": "up", "brake": "down"},
    "wasd":   {"left": "a",    "right": "d",     "gas": "w",  "brake": "s"},
}

WATCHDOG_S = 0.5      # release everything if no data arrives for this long
AUTOCENTER_SAMPLES = 30


# ------------------------------------------------------------ key backends
class PynputBackend:
    name = "pynput"

    def __init__(self, key_names):
        from pynput.keyboard import Controller, Key
        self.kb = Controller()
        special = {"left": Key.left, "right": Key.right, "up": Key.up, "down": Key.down}
        self.keys = {n: special.get(n, n) for n in key_names}

    def press(self, n):
        self.kb.press(self.keys[n])

    def release(self, n):
        self.kb.release(self.keys[n])

    def close(self):
        pass


class UinputBackend:
    name = "uinput"

    def __init__(self, key_names):
        from evdev import UInput, ecodes
        self.ecodes = ecodes
        self.codes = {n: ecodes.ecodes["KEY_" + n.upper()] for n in key_names}
        try:
            self.ui = UInput({ecodes.EV_KEY: list(self.codes.values())},
                             name="DIY Car Controller")
        except Exception as e:
            print(f"Cannot open /dev/uinput: {e}")
            print("Fix: sudo modprobe uinput && sudo chmod 666 /dev/uinput "
                  "(or do the permanent udev setup).")
            sys.exit(1)
        time.sleep(0.5)

    def press(self, n):
        self.ui.write(self.ecodes.EV_KEY, self.codes[n], 1)
        self.ui.syn()

    def release(self, n):
        self.ui.write(self.ecodes.EV_KEY, self.codes[n], 0)
        self.ui.syn()

    def close(self):
        self.ui.close()


def make_key_backend(choice, key_names):
    if choice == "auto":
        wayland = os.environ.get("XDG_SESSION_TYPE", "").lower() == "wayland"
        choice = "uinput" if wayland else "pynput"
    try:
        backend = UinputBackend(key_names) if choice == "uinput" else PynputBackend(key_names)
    except ImportError as e:
        print(f"Missing library for backend '{choice}': {e}")
        print(f"Install it with:  pip install {'evdev' if choice == 'uinput' else 'pynput'}")
        sys.exit(1)
    print(f"Key backend: {backend.name}")
    return backend


class KeyDriver:
    """Tracks held keys so only changes are sent (no repeats, no stuck keys)."""

    def __init__(self, backend, layout):
        self.backend = backend
        self.layout = layout
        self.held = set()

    def set(self, logical, want_down):
        key = self.layout[logical]
        if want_down and logical not in self.held:
            self.backend.press(key)
            self.held.add(logical)
        elif not want_down and logical in self.held:
            self.backend.release(key)
            self.held.discard(logical)

    def release_all(self):
        for logical in list(self.held):
            try:
                self.backend.release(self.layout[logical])
            except Exception:
                pass
        self.held.clear()


# ------------------------------------------------------------ steering math
class Steering:
    """Turns knob + Left/Right buttons into a smooth steering value (-1..+1).

    - Knob: deadzone, curve, light smoothing.
    - Buttons: while held, steering ramps toward full lock at `button_rate`
      per second; on release it eases back (twice as fast) to the knob value.
    """

    def __init__(self, center, deadzone, travel, curve, smooth, invert, button_rate):
        self.center = center
        self.deadzone = deadzone
        self.travel = max(travel, deadzone + 1)
        self.curve = curve
        self.smooth = smooth
        self.invert = invert
        self.button_rate = button_rate
        self.value = 0.0
        self.releasing = False
        self.last_t = None

    def _pot_target(self, pot):
        if pot is None:
            return 0.0
        x = pot - self.center
        if self.invert:
            x = -x
        mag = abs(x)
        if mag <= self.deadzone:
            return 0.0
        t = min((mag - self.deadzone) / (self.travel - self.deadzone), 1.0)
        return (t ** self.curve) * (1 if x > 0 else -1)

    def update(self, pot, btn_left, btn_right, now):
        dt = 0.01 if self.last_t is None else min(max(now - self.last_t, 0.0), 0.1)
        self.last_t = now

        if btn_left or btn_right:
            # Buttons win. Both together = straight.
            if btn_left and btn_right:
                target = 0.0
            else:
                target = -1.0 if btn_left else 1.0
            step = self.button_rate * dt
            self.value += max(-step, min(step, target - self.value))
            self.releasing = True
        else:
            pot_target = self._pot_target(pot)
            if self.releasing:
                step = self.button_rate * 2 * dt
                diff = pot_target - self.value
                if abs(diff) <= step:
                    self.value = pot_target
                    self.releasing = False
                else:
                    self.value += step if diff > 0 else -step
            else:
                self.value += self.smooth * (pot_target - self.value)
                if abs(self.value) < 0.02:
                    self.value = 0.0
        return self.value


# ------------------------------------------------------------ outputs
class DigitalOutput:
    """Old behaviour: Arduino's L/C/R decides the steering keys."""

    def __init__(self, driver):
        self.driver = driver

    def update(self, letter, value, gas, brake):
        self.driver.set("left", letter == "L")
        self.driver.set("right", letter == "R")
        self.driver.set("gas", gas)
        self.driver.set("brake", brake)

    def tick(self, now):
        pass

    def release_all(self):
        self.driver.release_all()

    def close(self):
        self.driver.backend.close()


class PwmOutput:
    """Proportional steering by rapidly tapping the Left/Right keys."""

    MIN_DUTY = 0.05   # below this, don't tap at all
    FULL_DUTY = 0.95  # above this, just hold the key down

    def __init__(self, driver, period):
        self.driver = driver
        self.period = period
        self.value = 0.0

    def update(self, letter, value, gas, brake):
        self.value = value
        self.driver.set("gas", gas)
        self.driver.set("brake", brake)

    def tick(self, now):
        v = self.value
        mag = abs(v)
        if mag < self.MIN_DUTY:
            on = False
        elif mag > self.FULL_DUTY:
            on = True
        else:
            on = ((now % self.period) / self.period) < mag
        self.driver.set("left", on and v < 0)
        self.driver.set("right", on and v > 0)

    def release_all(self):
        self.value = 0.0
        self.driver.release_all()

    def close(self):
        self.driver.backend.close()


class GamepadOutput:
    """Virtual Xbox-360-style controller: analog steering on the left stick X.

    Gas   -> right trigger (RT) + A button
    Brake -> left trigger (LT)  + B button
    """

    def __init__(self):
        try:
            from evdev import UInput, ecodes, AbsInfo
        except ImportError as e:
            print(f"Missing library: {e}\nInstall it with:  pip install evdev")
            sys.exit(1)
        e = ecodes
        self.e = e
        stick = AbsInfo(0, -32768, 32767, 16, 128, 0)
        trig = AbsInfo(0, 0, 255, 0, 0, 0)
        hat = AbsInfo(0, -1, 1, 0, 0, 0)
        caps = {
            e.EV_KEY: [e.BTN_SOUTH, e.BTN_EAST, e.BTN_NORTH, e.BTN_WEST, e.BTN_TL,
                       e.BTN_TR, e.BTN_SELECT, e.BTN_START, e.BTN_MODE,
                       e.BTN_THUMBL, e.BTN_THUMBR],
            e.EV_ABS: [(e.ABS_X, stick), (e.ABS_Y, stick), (e.ABS_Z, trig),
                       (e.ABS_RX, stick), (e.ABS_RY, stick), (e.ABS_RZ, trig),
                       (e.ABS_HAT0X, hat), (e.ABS_HAT0Y, hat)],
        }
        try:
            self.ui = UInput(caps, name="Microsoft X-Box 360 pad",
                             vendor=0x045E, product=0x028E, version=0x0110)
        except Exception as ex:
            print(f"Cannot open /dev/uinput: {ex}")
            print("Fix: sudo modprobe uinput && sudo chmod 666 /dev/uinput")
            sys.exit(1)
        self.last = {}
        time.sleep(0.5)

    def _send(self, etype, code, val):
        if self.last.get((etype, code)) != val:
            self.ui.write(etype, code, val)
            self.last[(etype, code)] = val
            return True
        return False

    def update(self, letter, value, gas, brake):
        e = self.e
        changed = False
        changed |= self._send(e.EV_ABS, e.ABS_X, int(value * 32767))
        changed |= self._send(e.EV_ABS, e.ABS_RZ, 255 if gas else 0)
        changed |= self._send(e.EV_ABS, e.ABS_Z, 255 if brake else 0)
        changed |= self._send(e.EV_KEY, e.BTN_SOUTH, int(gas))
        changed |= self._send(e.EV_KEY, e.BTN_EAST, int(brake))
        if changed:
            self.ui.syn()

    def tick(self, now):
        pass

    def release_all(self):
        self.update("C", 0.0, False, False)

    def close(self):
        self.ui.close()


def make_output(args, layout):
    if args.steer == "gamepad":
        print("Steering mode: gamepad (virtual Xbox controller)")
        return GamepadOutput()
    backend = make_key_backend(args.backend, set(layout.values()))
    driver = KeyDriver(backend, layout)
    if args.steer == "pwm":
        print(f"Steering mode: pwm (period {args.pwm_period * 1000:.0f} ms)")
        return PwmOutput(driver, args.pwm_period)
    print("Steering mode: digital")
    return DigitalOutput(driver)


# ------------------------------------------------------------ helpers
def find_arduino_port():
    ports = list(list_ports.comports())
    for p in ports:
        text = f"{p.description} {p.manufacturer or ''}".lower()
        if any(k in text for k in ("arduino", "ch340", "ch341", "wch")):
            return p.device
    for p in ports:
        if "ttyACM" in p.device or "ttyUSB" in p.device:
            return p.device
    return None


def parse_line(line):
    """'L1010,512' -> ('L', gas, brake, btn_left, btn_right, pot). None if invalid.
    The older 3-character format ('L10,512') is accepted too."""
    state, _, raw = line.strip().partition(",")
    if len(state) not in (3, 5) or state[0] not in "LCR" or any(c not in "01" for c in state[1:]):
        return None
    try:
        pot = int(raw) if raw else None
    except ValueError:
        pot = None
    btn_l = len(state) == 5 and state[3] == "1"
    btn_r = len(state) == 5 and state[4] == "1"
    return state[0], state[1] == "1", state[2] == "1", btn_l, btn_r, pot


# ------------------------------------------------------------ main
def main():
    ap = argparse.ArgumentParser(description="Arduino car controller bridge")
    ap.add_argument("--port", help="e.g. /dev/ttyACM0 (auto-detect if omitted)")
    ap.add_argument("--baud", type=int, default=115200)
    ap.add_argument("--keys", choices=LAYOUTS.keys(), default="arrows")
    ap.add_argument("--backend", choices=("auto", "uinput", "pynput"), default="auto")
    ap.add_argument("--steer", choices=("pwm", "gamepad", "digital"), default="pwm")
    ap.add_argument("--monitor", action="store_true", help="print data only, press nothing")

    g = ap.add_argument_group("steering tuning")
    g.add_argument("--center", type=float, default=512, help="pot value when straight (default 512)")
    g.add_argument("--autocenter", action="store_true",
                   help="use the knob position at startup as center (start it straight!)")
    g.add_argument("--deadzone", type=float, default=25, help="counts around center ignored (default 25)")
    g.add_argument("--travel", type=float, default=300,
                   help="counts from center to full lock (default 300; smaller = more sensitive)")
    g.add_argument("--curve", type=float, default=1.3,
                   help="1.0 linear; higher = gentler near center (default 1.3)")
    g.add_argument("--smooth", type=float, default=0.35,
                   help="0.05 very smooth/laggy ... 1.0 no smoothing (default 0.35)")
    g.add_argument("--invert", action="store_true", help="swap left/right of the KNOB (analog modes)")
    g.add_argument("--button-rate", type=float, default=3.0,
                   help="how fast Left/Right buttons turn to full lock, per second "
                        "(default 3.0 = 1/3 s; higher = snappier)")
    g.add_argument("--pwm-period", type=float, default=0.040,
                   help="seconds per tap cycle in pwm mode (default 0.040)")
    args = ap.parse_args()

    port = args.port or find_arduino_port()
    if not port:
        print("Could not auto-detect the Arduino. Available ports:")
        for p in list_ports.comports():
            print(f"  {p.device}  -  {p.description}")
        sys.exit(1)

    layout = LAYOUTS[args.keys]
    out = None
    if not args.monitor:
        out = make_output(args, layout)
        atexit.register(out.release_all)

    try:
        ser = serial.Serial(port, args.baud, timeout=0)   # non-blocking
    except serial.SerialException as e:
        print(f"Cannot open {port}: {e}")
        print("Check the 'dialout' group and close the Arduino Serial Monitor.")
        sys.exit(1)

    steer = Steering(args.center, args.deadzone, args.travel,
                     args.curve, args.smooth, args.invert, args.button_rate)
    print(f"Connected to {port}. Center={args.center:g} deadzone={args.deadzone:g} "
          f"travel={args.travel:g}. Ctrl+C to quit.")
    time.sleep(2)               # Uno resets when the port opens
    ser.reset_input_buffer()

    calib = [] if args.autocenter else None
    if calib is not None:
        print("Auto-centering: keep the knob straight...")

    buf = bytearray()
    last_data = time.monotonic()
    last_print = 0.0
    released = True

    try:
        while True:
            now = time.monotonic()

            n = ser.in_waiting
            if n:
                buf.extend(ser.read(n))
                if len(buf) > 512 and b"\n" not in buf:
                    buf.clear()
            else:
                time.sleep(0.001)

            while True:
                idx = buf.find(b"\n")
                if idx < 0:
                    break
                line = bytes(buf[:idx])
                del buf[:idx + 1]
                parsed = parse_line(line.decode("ascii", errors="ignore"))
                if not parsed:
                    continue
                letter, gas, brake, btn_l, btn_r, pot = parsed
                last_data = now
                if args.steer != "digital" and pot is None:
                    continue

                if calib is not None:
                    calib.append(pot)
                    if len(calib) >= AUTOCENTER_SAMPLES:
                        steer.center = sum(calib) / len(calib)
                        print(f"Center set to {steer.center:.0f}. Ready!")
                        calib = None
                    continue

                value = steer.update(pot, btn_l, btn_r, now)
                if out:
                    out.update(letter, value, gas, brake)
                    released = False
                elif now - last_print > 0.1:
                    last_print = now
                    print(f"steer={value:+.2f} gas={int(gas)} brake={int(brake)} "
                          f"btnL={int(btn_l)} btnR={int(btn_r)} pot={pot}")

            if out:
                out.tick(now)
                if not released and (now - last_data) > WATCHDOG_S:
                    out.release_all()
                    released = True
                    print("No data from Arduino - everything released.")

    except KeyboardInterrupt:
        print("\nExiting...")
    except serial.SerialException as e:
        print(f"\nSerial connection lost: {e}")
    finally:
        if out:
            out.release_all()
            out.close()
        if ser.is_open:
            ser.close()
        print("All released. Bye!")


if __name__ == "__main__":
    main()