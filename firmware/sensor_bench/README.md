# AQC sensor bench (Arduino UNO R4 WiFi)

Portable reference for testing SCD41, BMP581, SHT45, SGP41 and SPS30, calibrating CO2, and hunting CO2 and VOC sources by hand. Any subset of the sensors may be connected. The page only offers the sensors that answer on I2C.

The sketch uses only the libraries that ship with the UNO R4 WiFi core (Wire, WiFiS3, EEPROM). Do not install the Sensirion or Bosch Arduino libraries next to it. Their HAL layers conflict, and this folder already contains the drivers it needs. The Sensirion Gas Index Algorithm is vendored under the BSD-3-Clause license (`sensirion_gas_index_algorithm.c` / `.h`).

## Flash

1. Install the **Arduino UNO R4 WiFi** board package (core 1.6.0 or newer).
2. Open `sensor_bench.ino`.
3. Board: **Arduino UNO R4 WiFi**.
4. Upload. No extra libraries.

Compiled size on core 1.6.0 is about 141 KB of flash (53%) and 18 KB of SRAM (54%).

On the serial monitor at 115200 the board prints the access-point name, the page address, and the sensors it found.

## Onboard LED matrix

The 12×8 matrix on the UNO R4 shows the current readings. It is a glanceable copy of the page, not a replacement. The library ships with the board core, so nothing extra is installed.

The page has an **LED matrix** card. Tick the fields that should scroll, and press **Save LED**. Unchecked fields are left out. The choice is stored on the Uno and survives a restart. With every field off, the matrix stays dark.

**Fixed number** replaces that scroll with one static value, redrawn whenever the number changes. No label, no unit, no other fields. The list has three groups. **Change since mark** needs **Mark reference** and shows the live change of CO2 (ppm), VOC raw, NOx raw, PM2.5 (µg/m³), pressure (pascals), temperature (°C) or humidity (%). Positive means higher than the mark. **Height** shows metres versus the first stored survey point, or versus the previous point, with the same formula as the BMP581 card. It needs at least one saved point and no air reference. **Absolute value** needs no mark: CO2 in ppm, VOC and NOx raw, PM2.5, pressure in hPa, temperature or humidity. A horizontal bar means that sensor has no sample yet, is still conditioning or cleaning, the quantity was not in the mark, or no height point is stored. Temperature and humidity follow the same source as the scroll: SHT45, otherwise SCD41, otherwise BMP581 temperature only. An older save of "VOC delta only" still selects the VOC change.

The scrolling line, when that mode is off, is rebuilt at the end of each pass from the ticked fields:

| Field | Meaning |
|---|---|
| `CO2` | SCD41, ppm |
| `VOC` / `NOX` | SGP41 raw signals, not the gas index |
| `PM` | SPS30 PM2.5, µg/m³. Hidden during the 10 s fan clean |
| `P` | BMP581, hPa |
| `23.4C 41%` | SHT45 when it is present, otherwise the SCD41, otherwise BMP581 temperature only |

`WAIT` means a ticked sensor is connected but has not reported yet. `NO SENSOR` means none of the ticked sensors were found. The scroll does not stop the sensors or the web page.

## Wi-Fi

By default the board creates its own access point. It does not need a house network, so the bench still works away from home.

| | |
|---|---|
| SSID | `AQC-Bench` |
| Password | `airquality` |
| Channel | 6 |

Connect a phone or laptop to that network, then open `http://192.168.4.1/` (the serial line prints the address if it is different). There is no captive portal. Type the address yourself.

The page can also join a house network. The Uno R4 radio does one network at a time, so **Join the house network** turns `AQC-Bench` off. The board then uses the address the router assigns, which is printed on the serial line at 115200. The name and password are stored in a separate EEPROM block and survive a restart. Leave the password blank to keep the one already stored. If the house network does not answer, or it drops for about 15 seconds, `AQC-Bench` comes back on its own. **Forget** erases the stored network. A comma, a double quote or a backslash cannot be stored: the board's Wi-Fi bridge misreads those characters.

If the access point never starts, update the UNO R4 WiFi firmware with the Arduino IDE **WiFi firmware updater**, then upload this sketch again. Change `AP_SSID`, `AP_PASS` and `AP_CHANNEL` at the top of `bench.cpp` if you want different access-point credentials.

## Wiring

I2C is SDA on **D18 / A4** and SCL on **D19 / A5**. The bus runs at **100 kHz**, which is the maximum the SCD41 and the SPS30 allow. Share one ground. Do not add 5 V pull-ups if a Qwiic cable is already pulling the bus up to 3.3 V.

| Sensor | Power | I2C address | Notes |
|---|---|---|---|
| SCD41 | 3.3 V (Qwiic) | `0x62` | CO2, temperature, humidity |
| BMP581 | 3.3 V (Qwiic) | `0x47`, else `0x46` | Pressure. SDO high is `0x47` |
| SHT45 | 3.3 V (Qwiic) | `0x44`, else `0x45` | Temperature and humidity |
| SGP41 | 3.3 V (Qwiic) | `0x59` | VOC and NOx raw signals |
| SPS30 | **5 V** | `0x69` | Particulate. About 60–80 mA. Do not power it from 3.3 V |

SPS30 SEL must float or be tied to GND so the sensor stays in I2C mode. Tying SEL to VDD selects UART and the sensor will not answer. The UNO R4 Qwiic connector is 3.3 V and level-shifted. A4 and A5 on the header are 5 V logic. Prefer the Qwiic connector for the 3.3 V sensors.

Plug sensors in before power-up, or use **Rescan** on the page. Rescan only starts sensors that are missing. A sensor that is already measuring is left alone.

## What is stored where

| Setting | Where it lives |
|---|---|
| SCD41 temperature offset, altitude, ASC on/off, ASC target, last FRC | Inside the SCD41. Written only when you press Save or run FRC. Not overwritten at boot. |
| SCD41 low-power periodic mode | UNO EEPROM. The sensor itself does not remember this. Default is normal periodic (5 s). |
| Live pressure compensation | RAM only. Sent to the SCD41 while a BMP581 is online. Lost when the SCD41 power-cycles, which is correct: altitude is then used again. |
| BMP581 oversampling, ODR, IIR, power mode | UNO EEPROM |
| SHT45 precision | UNO EEPROM |
| SGP41 compensation source, manual T/RH, gas-index tuning | UNO EEPROM |
| Gas-index baseline | RAM only. Reset on every power-up, which is what a portable bench wants. |
| SPS30 auto-clean interval | Inside the SPS30 |
| SPS30 display smoothing | UNO EEPROM. A moving average for the page only. Diagnostics still show the raw frame. |
| Height points and the source-hunt reference | RAM only. Cleared on restart. |

## SCD41

Periodic measurement only (every 5 s, or every 30 s in low-power mode). There is no single-shot mode.

If a BMP581 is present, its current pressure is pushed to the SCD41 and overrides the stored altitude until the SCD41 loses power or the bench releases the override. If the BMP581 drops offline, the bench writes 0 so the SCD41 falls back to altitude. The first sample after start can still be uncompensated.

**Forced recalibration.** Put the sensor in stable reference air for at least 3 minutes. Outdoor air is about 420 ppm. The target must be 400–2000 ppm. The correction is stored in the sensor by the FRC command itself. A failed FRC does not change the previous calibration.

**Save** writes offset (0–20 °C), altitude (0–3000 m), ASC enable, and the ASC target (SCD41 only, 400–2000 ppm), then calls the sensor’s persist command. Low-power mode is saved on the UNO and applied the next time periodic measurement starts.

Self-test takes about 10 seconds. CO2 pauses. The other sensors keep measuring. Factory reset restores the sensor EEPROM and needs a confirmation click.

## BMP581 height survey

Each click stores the current pressure. The list holds 30 points and is cleared on restart. For every point the page shows:

- height difference versus the previous point
- height difference versus the first point (total from the start)

A positive number means the later point is higher.

```
Δh = (R / g) * T_avg * ln(P_from / P_to)
R = 287.05287 J/(kg·K)
g = 9.80665 m/s²
```

`T_avg` is the mean of the two point temperatures in kelvin. Temperature comes from the SHT45 when its sample is under 5 seconds old, otherwise from the BMP581 die. If that temperature is not plausible, 20 °C is used.

The page also previews “now versus previous” and “now versus start” before you store a point. Undo removes the last point. Clear wipes the list.

Default measurement: pressure oversampling 128x, temperature oversampling 1x, 1 Hz, pressure IIR coefficient 3, temperature IIR bypass, normal mode. The factory NVM is never written. If the sensor cannot honour the requested oversampling or rate, the diagnostic line says so.

## SHT45 heater

The heater is a sequence of 1 to 5 pulses at low, medium or high power, short (~0.1 s) or long (~1 s). The pulse reading is hot and dry. Do not treat it as room air. After the pulses the sketch waits about 1.5 s and takes one recovery measurement. That recovery is the trusted humidity.

Precision (high / medium / low) is the only SHT45 setting stored across a restart. Default is high.

## SGP41

Conditioning is exactly 10 samples at about 1 Hz after power-up. Those samples are not fed to the gas index. The index then stays at 0 for a further blackout of about 45 seconds (`GasIndexAlgorithm` initial blackout). After that the index is 1–500. **SRAW VOC and SRAW NOx are the signals to watch while hunting a source.** The index is secondary and will slowly learn a constant source away.

Compensation can be fixed 25 °C / 50 % RH, live SHT45 (falls back to the fixed values if the SHT45 sample is older than 10 s), or a manual temperature and humidity. The source is stored on the UNO.

**Slow learning** sets both VOC and NOx learning times to 1000 hours so a source is not adapted away during a survey. Saving tuning or applying a preset restarts the index. SRAW is unchanged. The heater-off command is never sent between 1 Hz samples.

## SPS30

The page shows mass concentrations (1.0 / 2.5 / 4 / 10 µm), number concentrations (0.5 / 1 / 2.5 / 4 / 10 µm) and typical particle size, plus the raw frame next to the smoothed values. Smoothing is 1–16 samples (1 = off) and lives on the UNO.

The auto-clean interval is stored in the SPS30, in hours on the page (0 disables it). The factory default is 168 hours. Firmware older than 2.2 may keep reporting the previous interval until the next restart. Manual fan cleaning takes about 10 seconds, during which the readings are invalid. Status bits cover fan error, laser error and fan-speed warning.

## Page

Live tiles, 3-minute charts in the browser, and a **Mark reference** button that shows deltas and peaks against the air you marked. CO2 is green under 800 ppm, amber under 1200 ppm, and red from 1200 ppm up. Settings forms are filled again only when that sensor’s configuration sequence changes, so typing is not overwritten by the live refresh.
