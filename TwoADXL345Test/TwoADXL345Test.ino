#include <Wire.h>

#define ADXL1 0x53   // Sensor 1: SDO -> GND
#define ADXL2 0x1D   // Sensor 2: SDO -> 3.3V

#define ADXL345_REG_DEVID 0x00
#define ADXL345_REG_POWER_CTL 0x2D
#define ADXL345_REG_DATA_FORMAT 0x31
#define ADXL345_REG_DATAX0 0x32

#define ADXL345_DEVID_VALUE 0xE5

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
}

void loop() {
  int16_t x1, y1, z1;
  int16_t x2, y2, z2;

  bool ok1 = readXYZ(ADXL1, x1, y1, z1);
  bool ok2 = readXYZ(ADXL2, x2, y2, z2);

  if (ok1) {
    Serial.print("S1 -> X: ");
    Serial.print(x1);
    Serial.print("  Y: ");
    Serial.print(y1);
    Serial.print("  Z: ");
    Serial.print(z1);
  } else {
    Serial.print("S1 not detected");
  }

  Serial.print("   ||   ");

  if (ok2) {
    Serial.print("S2 -> X: ");
    Serial.print(x2);
    Serial.print("  Y: ");
    Serial.print(y2);
    Serial.print("  Z: ");
    Serial.print(z2);
  } else {
    Serial.print("S2 not detected");
  }

  Serial.println();
  delay(300);
}
