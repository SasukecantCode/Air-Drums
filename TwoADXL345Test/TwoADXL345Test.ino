#include <Wire.h>

#define ADXL1 0x53   // Sensor 1: SDO -> GND
#define ADXL2 0x1D   // Sensor 2: SDO -> 3.3V

#define ADXL345_REG_DEVID 0x00
#define ADXL345_REG_POWER_CTL 0x2D
#define ADXL345_REG_DATA_FORMAT 0x31
#define ADXL345_REG_DATAX0 0x32

#define ADXL345_DEVID_VALUE 0xE5

// On-board calibration: averages a still pose to compute offsets.
// Raw values still print as before; calibrated values print on a second line.
static const float CAL_SECONDS = 2.5;

int16_t off1x = 0, off1y = 0, off1z = 0;
int16_t off2x = 0, off2y = 0, off2z = 0;

bool writeRegister(byte device, byte reg, byte value) {
  Wire.beginTransmission(device);
  Wire.write(reg);
  Wire.write(value);
  return Wire.endTransmission() == 0;
}

bool readRegister(byte device, byte reg, byte &value) {
  Wire.beginTransmission(device);
  Wire.write(reg);
  if (Wire.endTransmission(false) != 0) return false;

  Wire.requestFrom(device, (byte)1);
  if (Wire.available() < 1) return false;
  value = Wire.read();
  return true;
}

void i2cScan() {
  Serial.println("I2C scan...");
  byte found = 0;
  for (byte address = 1; address < 127; address++) {
    Wire.beginTransmission(address);
    byte error = Wire.endTransmission();
    if (error == 0) {
      Serial.print("  Found 0x");
      if (address < 16) Serial.print('0');
      Serial.println(address, HEX);
      found++;
    }
  }
  if (found == 0) {
    Serial.println("  No I2C devices found");
  }
}

bool isAdxl345(byte device) {
  byte devid = 0;
  if (!readRegister(device, ADXL345_REG_DEVID, devid)) return false;
  return devid == ADXL345_DEVID_VALUE;
}

bool initAdxl345(byte device) {
  if (!isAdxl345(device)) return false;
  // Measurement mode
  if (!writeRegister(device, ADXL345_REG_POWER_CTL, 0x08)) return false;
  // Full-resolution, +/-2g (0b00001000)
  if (!writeRegister(device, ADXL345_REG_DATA_FORMAT, 0x08)) return false;
  return true;
}

bool readXYZ(byte device, int16_t &x, int16_t &y, int16_t &z) {
  Wire.beginTransmission(device);
  Wire.write(ADXL345_REG_DATAX0);                 // Start at DATAX0
  if (Wire.endTransmission(false) != 0) return false;

  Wire.requestFrom(device, (byte)6);
  if (Wire.available() < 6) return false;

  x = Wire.read() | (Wire.read() << 8);
  y = Wire.read() | (Wire.read() << 8);
  z = Wire.read() | (Wire.read() << 8);
  return true;
}

void calibrateOffsets(float seconds) {
  unsigned long endMs = millis() + (unsigned long)(seconds * 1000.0f);
  long s1x = 0, s1y = 0, s1z = 0;
  long s2x = 0, s2y = 0, s2z = 0;
  long n1 = 0, n2 = 0;

  Serial.print("Calibrating on-board for ");
  Serial.print(seconds, 1);
  Serial.println("s... keep sensors still");

  while ((long)(millis() - endMs) < 0) {
    int16_t x1, y1, z1;
    int16_t x2, y2, z2;

    bool ok1 = readXYZ(ADXL1, x1, y1, z1);
    bool ok2 = readXYZ(ADXL2, x2, y2, z2);

    if (ok1) {
      s1x += x1;
      s1y += y1;
      s1z += z1;
      n1++;
    }
    if (ok2) {
      s2x += x2;
      s2y += y2;
      s2z += z2;
      n2++;
    }
    delay(20);
  }

  if (n1 > 0) {
    off1x = (int16_t)((s1x + (n1 / 2)) / n1);
    off1y = (int16_t)((s1y + (n1 / 2)) / n1);
    off1z = (int16_t)((s1z + (n1 / 2)) / n1);
  }
  if (n2 > 0) {
    off2x = (int16_t)((s2x + (n2 / 2)) / n2);
    off2y = (int16_t)((s2y + (n2 / 2)) / n2);
    off2z = (int16_t)((s2z + (n2 / 2)) / n2);
  }

  Serial.print("On-board offsets set. S1(");
  Serial.print(off1x);
  Serial.print(",");
  Serial.print(off1y);
  Serial.print(",");
  Serial.print(off1z);
  Serial.print(") S2(");
  Serial.print(off2x);
  Serial.print(",");
  Serial.print(off2y);
  Serial.print(",");
  Serial.print(off2z);
  Serial.println(")");
}

void setup() {
  Serial.begin(115200);
  Wire.begin();

  // Optional: faster I2C (leave commented if you see instability)
  // Wire.setClock(400000);

  delay(50);
  i2cScan();

  Serial.print("Expecting ADXL345 at 0x");
  Serial.println(ADXL1, HEX);
  Serial.print("Expecting ADXL345 at 0x");
  Serial.println(ADXL2, HEX);

  bool init1 = initAdxl345(ADXL1);
  bool init2 = initAdxl345(ADXL2);

  Serial.print("S1 init: ");
  Serial.println(init1 ? "OK" : "FAILED");
  Serial.print("S2 init: ");
  Serial.println(init2 ? "OK" : "FAILED");
  Serial.println("Two ADXL345 test starting...");

  // Auto-calibrate once at boot so monitor shows near-zero calibrated values.
  calibrateOffsets(CAL_SECONDS);
  Serial.println("Tip: send 'c' to recalibrate while running");
}

void loop() {
  int16_t x1, y1, z1;
  int16_t x2, y2, z2;

  if (Serial.available()) {
    char ch = (char)Serial.read();
    if (ch == 'c' || ch == 'C') {
      calibrateOffsets(CAL_SECONDS);
    }
  }

  bool ok1 = readXYZ(ADXL1, x1, y1, z1);
  bool ok2 = readXYZ(ADXL2, x2, y2, z2);

  // Calibrated line (these should be near 0,0,0 when held still at the calibrated pose)
  if (ok1) {
    Serial.print("S1C -> X: ");
    Serial.print((int16_t)(x1 - off1x));
    Serial.print("  Y: ");
    Serial.print((int16_t)(y1 - off1y));
    Serial.print("  Z: ");
    Serial.print((int16_t)(z1 - off1z));
  } else {
    Serial.print("S1C not detected");
  }

  Serial.print("   ||   ");

  if (ok2) {
    Serial.print("S2C -> X: ");
    Serial.print((int16_t)(x2 - off2x));
    Serial.print("  Y: ");
    Serial.print((int16_t)(y2 - off2y));
    Serial.print("  Z: ");
    Serial.print((int16_t)(z2 - off2z));
  } else {
    Serial.print("S2C not detected");
  }

  Serial.println();
  delay(300);
}
