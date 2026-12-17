/*
    AQC sensor bench for Arduino UNO R4 WiFi.

    Field reference for SCD41, BMP581, SHT45, SGP41 and SPS30.
    Any subset of the sensors may be connected. The sketch serves a
    page on its own Wi-Fi access point and scrolls the live readings
    on the onboard 12x8 LED matrix.

    Open sensor_bench.ino in the Arduino IDE, select
    "Arduino UNO R4 WiFi", and upload. No extra libraries.

    See README.md for wiring, the access-point password, and the
    calibration procedure.
*/

#include "bench_api.h"

void setup() {
  benchSetup();
}

void loop() {
  benchLoop();
}
