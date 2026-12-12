/*
  DIY Car Controller - Arduino Uno R3
  ------------------------------------
  Inputs : 1x potentiometer (steering knob)
           4x push buttons (Gas, Brake, Left, Right)
  Outputs: 4x LEDs (left, right, gas, brake) + serial messages to the PC

  Steering sources:
    - Knob: analog steering (with deadzone + hysteresis for the L/C/R state)
    - Left / Right buttons: override the knob while held
      (both buttons pressed together = straight)

  Serial protocol (115200 baud), one line per message:

      <S><G><B><l><r>,<pot>\n      e.g.  "C1000,503"   "L1010,201"

      S = combined steering : L, C or R
      G = gas button        : 1 pressed, 0 released
      B = brake button      : 1 pressed, 0 released
      l = left button       : 1 pressed, 0 released
      r = right button      : 1 pressed, 0 released
      pot = smoothed potentiometer value (0-1023)

  A line is sent immediately whenever anything changes, plus every
  HEARTBEAT_MS so the PC sees smooth knob movement and knows we're alive.
*/

// ---------------------- PIN ASSIGNMENTS ----------------------
const uint8_t PIN_POT        = A0;  // potentiometer wiper
const uint8_t PIN_BTN_GAS    = 2;   // button to GND (INPUT_PULLUP)
const uint8_t PIN_BTN_BRAKE  = 3;   // button to GND (INPUT_PULLUP)
const uint8_t PIN_LED_LEFT   = 4;
const uint8_t PIN_LED_RIGHT  = 5;
const uint8_t PIN_LED_GAS    = 6;
const uint8_t PIN_LED_BRAKE  = 7;
const uint8_t PIN_BTN_LEFT   = 8;   // button to GND (INPUT_PULLUP)
const uint8_t PIN_BTN_RIGHT  = 9;   // button to GND (INPUT_PULLUP)

// ---------------------- TUNING (edit these) ----------------------
const int  POT_CENTER       = 512;   // raw value at the straight-ahead position
const int  DEADZONE         = 60;    // +/- counts around center treated as "straight" (for LEDs / digital mode)
const int  HYSTERESIS       = 15;    // extra margin to leave Left/Right (stops flicker)
const bool INVERT_STEERING  = false; // set true if the KNOB's left/right feel swapped

const unsigned long BAUD_RATE      = 115200;
const unsigned long DEBOUNCE_MS    = 10;   // button debounce time
const unsigned long HEARTBEAT_MS   = 10;   // send state every 10 ms (100 Hz)
const unsigned long LOOP_PERIOD_US = 1000; // ~1 kHz main loop

// ---------------------- BUTTON DEBOUNCE ----------------------
struct Button {
  uint8_t pin;
  bool stableState;        // debounced state: true = pressed
  bool lastRawState;       // last raw reading
  unsigned long lastChange;
};

Button gasBtn   = {PIN_BTN_GAS,   false, false, 0};
Button brakeBtn = {PIN_BTN_BRAKE, false, false, 0};
Button leftBtn  = {PIN_BTN_LEFT,  false, false, 0};
Button rightBtn = {PIN_BTN_RIGHT, false, false, 0};

// Updates the button and returns its debounced pressed state.
bool updateButton(Button &b) {
  bool raw = (digitalRead(b.pin) == LOW);  // INPUT_PULLUP: pressed = LOW
  unsigned long now = millis();
  if (raw != b.lastRawState) {
    b.lastRawState = raw;
    b.lastChange = now;
  }
  if ((now - b.lastChange) >= DEBOUNCE_MS) {
    b.stableState = raw;
  }
  return b.stableState;
}

// ---------------------- STEERING ----------------------
enum Steer { STEER_LEFT, STEER_CENTER, STEER_RIGHT };
Steer potSteer = STEER_CENTER;   // state from the knob alone
Steer steerOut = STEER_CENTER;   // final state (knob + buttons)
int potFiltered = POT_CENTER;

// Average several reads, then low-pass filter to remove jitter.
int readPotSmoothed() {
  long sum = 0;
  for (uint8_t i = 0; i < 4; i++) sum += analogRead(PIN_POT);
  int avg = sum / 4;
  potFiltered += (avg - potFiltered) / 3;
  return potFiltered;
}

// Deadzone with hysteresis for the knob.
void updatePotSteer(int pot) {
  int offset = pot - POT_CENTER;
  if (INVERT_STEERING) offset = -offset;

  switch (potSteer) {
    case STEER_CENTER:
      if (offset >  DEADZONE) potSteer = STEER_RIGHT;
      else if (offset < -DEADZONE) potSteer = STEER_LEFT;
      break;
    case STEER_RIGHT:
      if (offset < DEADZONE - HYSTERESIS) potSteer = STEER_CENTER;
      break;
    case STEER_LEFT:
      if (offset > -(DEADZONE - HYSTERESIS)) potSteer = STEER_CENTER;
      break;
  }
}

// Buttons override the knob. Both together = straight.
Steer combineSteer(bool leftPressed, bool rightPressed) {
  if (leftPressed && rightPressed) return STEER_CENTER;
  if (leftPressed)  return STEER_LEFT;
  if (rightPressed) return STEER_RIGHT;
  return potSteer;
}

// ---------------------- SERIAL ----------------------
char steerChar(Steer s) {
  return s == STEER_LEFT ? 'L' : (s == STEER_RIGHT ? 'R' : 'C');
}

void sendState(Steer s, bool gas, bool brake, bool l, bool r, int pot) {
  Serial.print(steerChar(s));
  Serial.print(gas   ? '1' : '0');
  Serial.print(brake ? '1' : '0');
  Serial.print(l     ? '1' : '0');
  Serial.print(r     ? '1' : '0');
  Serial.print(',');
  Serial.println(pot);
}

// ---------------------- SETUP / LOOP ----------------------
void setup() {
  pinMode(PIN_BTN_GAS, INPUT_PULLUP);
  pinMode(PIN_BTN_BRAKE, INPUT_PULLUP);
  pinMode(PIN_BTN_LEFT, INPUT_PULLUP);
  pinMode(PIN_BTN_RIGHT, INPUT_PULLUP);
  pinMode(PIN_LED_LEFT, OUTPUT);
  pinMode(PIN_LED_RIGHT, OUTPUT);
  pinMode(PIN_LED_GAS, OUTPUT);
  pinMode(PIN_LED_BRAKE, OUTPUT);

  Serial.begin(BAUD_RATE);
  potFiltered = analogRead(PIN_POT);  // start the filter at the real position

  // Quick LED self-test so you know the wiring works
  const uint8_t leds[4] = {PIN_LED_LEFT, PIN_LED_GAS, PIN_LED_BRAKE, PIN_LED_RIGHT};
  for (uint8_t i = 0; i < 4; i++) {
    digitalWrite(leds[i], HIGH); delay(100); digitalWrite(leds[i], LOW);
  }
}

void loop() {
  static unsigned long lastLoopUs = 0;
  static unsigned long lastSendMs = 0;
  static char lastSteer = 0;
  static bool lastGas = false, lastBrake = false, lastL = false, lastR = false;

  // Fixed-rate loop
  unsigned long nowUs = micros();
  if (nowUs - lastLoopUs < LOOP_PERIOD_US) return;
  lastLoopUs = nowUs;

  // 1) Read inputs
  int  pot    = readPotSmoothed();
  bool gas    = updateButton(gasBtn);
  bool brake  = updateButton(brakeBtn);
  bool leftB  = updateButton(leftBtn);
  bool rightB = updateButton(rightBtn);
  updatePotSteer(pot);
  steerOut = combineSteer(leftB, rightB);

  // 2) LEDs mirror the active inputs
  digitalWrite(PIN_LED_LEFT,  steerOut == STEER_LEFT);
  digitalWrite(PIN_LED_RIGHT, steerOut == STEER_RIGHT);
  digitalWrite(PIN_LED_GAS,   gas);
  digitalWrite(PIN_LED_BRAKE, brake);

  // 3) Send on change, or as a regular update
  char s = steerChar(steerOut);
  bool changed = (s != lastSteer) || (gas != lastGas) || (brake != lastBrake) ||
                 (leftB != lastL) || (rightB != lastR);
  unsigned long nowMs = millis();

  if (changed || (nowMs - lastSendMs) >= HEARTBEAT_MS) {
    sendState(steerOut, gas, brake, leftB, rightB, pot);
    lastSendMs = nowMs;
    lastSteer = s; lastGas = gas; lastBrake = brake; lastL = leftB; lastR = rightB;
  }
}
