#include <Arduino.h>
#include <Wire.h>

uint8_t addr = 0x6A;
bool imuOK = false;
uint32_t sample = 0;

bool writeReg(uint8_t reg, uint8_t val) {
    Wire.beginTransmission(addr);
    Wire.write(reg);
    Wire.write(val);
    return Wire.endTransmission() == 0;
}

bool readReg(uint8_t reg, uint8_t *buf, uint8_t n) {
    Wire.beginTransmission(addr);
    Wire.write(reg);
    if (Wire.endTransmission(false) != 0)
        return false;
    if (Wire.requestFrom(addr, n) != n)
        return false;
    for (int i = 0; i < n; i++)
        buf[i] = Wire.read();
    return true;
}

bool initIMU() {
    for (addr = 0x6A; addr <= 0x6B; addr++) {
        uint8_t id = 0;
        if (readReg(0x0F, &id, 1) && id == 0x6A) {
            return writeReg(0x12, 0x44) &&
                   writeReg(0x10, 0x40) &&
                   writeReg(0x11, 0x40);
        }
    }
    return false;
}

void setup() {
    Serial.begin(115200);
    analogReadResolution(12);
    pinMode(A0, INPUT);
    Wire.begin();
    Wire.setClock(100000);
    delay(100);
    imuOK = initIMU();
    delay(100);
}

void loop() {
    if (!Serial.available()) return;
    String cmd = Serial.readStringUntil('\n');
    cmd.trim();

    if (cmd == "PING") {
        Serial.println("PONG");
    }
    else if (cmd == "STATUS") {
        Serial.println("TEENSY_OK");
    }
    else if (cmd == "IMU_STATUS") {
        Serial.println(imuOK ? "IMU_OK" : "IMU_NOT_FOUND");
    }
    else if (cmd == "SAMPLE") {
        uint8_t buf[12];
        int16_t raw[6] = {0};
        bool valid = imuOK && readReg(0x22, buf, 12);
        if (valid) {
            for (int i = 0; i < 6; i++) {
                raw[i] = (int16_t)(
                    ((uint16_t)buf[2*i+1] << 8) |
                    buf[2*i]
                );
            }
        }
        Serial.print(sample++);
        Serial.print(',');
        Serial.print(micros());
        Serial.print(',');
        Serial.print(valid ? 1 : 0);
        for (int i = 0; i < 6; i++) {
            Serial.print(',');
            Serial.print(raw[i]);
        }
        Serial.print(',');
        Serial.print(analogRead(A0));
        Serial.println(",-1,-1,-1,-1");
    }
    else {
        Serial.println("UNKNOWN_COMMAND");
    }
}
