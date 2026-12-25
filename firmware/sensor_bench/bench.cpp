/*
    Sensor-bench firmware for the Arduino UNO R4 WiFi.

    Talks to whichever of SCD41, BMP581, SHT45, SGP41 and SPS30 answer
    on I2C, serves a single page on its own access point, and scrolls the
    live readings on the onboard 12x8 LED matrix. Settings that a sensor
    does not keep itself are stored in EEPROM.

    Change AP_SSID / AP_PASS below if you want a different access point.
    House Wi-Fi is optional and stored from the page. The radio does one
    network at a time, so joining the house turns this access point off.
    I2C is 100 kHz because that is the maximum for the SCD41 and SPS30.
*/

#include <Arduino.h>
#include <Wire.h>
#include <WiFiS3.h>
#include <EEPROM.h>
#include <math.h>
#include <stdio.h>
#include <string.h>
#include <stdlib.h>

#include "Arduino_LED_Matrix.h"
#include "sensirion_gas_index_algorithm.h"
#include "web_page.h"
#include "bench_api.h"

static const char AP_SSID[] = "AQC-Bench";
static const char AP_PASS[] = "airquality";
static const uint8_t AP_CHANNEL = 6;

static const uint8_t SCD_ADDR = 0x62;
static const uint8_t SGP_ADDR = 0x59;
static const uint8_t SPS_ADDR = 0x69;

static const int MAX_POINTS = 30;
static const size_t JSON_CAP = 5200;

static const uint32_t PERSIST_MAGIC = 0x41514331ul;
static const uint16_t PERSIST_VERSION = 1;

struct Persist {
  uint32_t magic;
  uint16_t version;
  uint16_t crc;
  int16_t manT;
  uint16_t manRh;
  int16_t vocOffset;
  int16_t vocLearnOff;
  int16_t vocLearnGain;
  int16_t vocGate;
  int16_t vocStd;
  int16_t vocGain;
  int16_t noxOffset;
  int16_t noxLearnOff;
  int16_t noxLearnGain;
  int16_t noxGate;
  int16_t noxStd;
  int16_t noxGain;
  uint8_t bmpOsrP;
  uint8_t bmpOsrT;
  uint8_t bmpOdr;
  uint8_t bmpIirP;
  uint8_t bmpIirT;
  uint8_t bmpMode;
  uint8_t shtPrec;
  uint8_t sgpComp;
  uint8_t scdLowPower;
  uint8_t spsSmooth;
  uint8_t reserved[4];
};

static const uint8_t LED_CO2 = 1u << 0;
static const uint8_t LED_VOC = 1u << 1;
static const uint8_t LED_NOX = 1u << 2;
static const uint8_t LED_PM = 1u << 3;
static const uint8_t LED_P = 1u << 4;
static const uint8_t LED_TH = 1u << 5;
static const uint8_t LED_ALL = 0x3F;
static const uint8_t LED_CFG = 0xA5;
// reserved[1] is the fixed-number mode. 1 stays VOC so an older save still means VOC delta.
static const uint8_t LED_FIX_VOC = 1;
static const uint8_t LED_FIX_CO2 = 2;
static const uint8_t LED_FIX_NOX = 3;
static const uint8_t LED_FIX_PM = 4;
static const uint8_t LED_FIX_P = 5;
static const uint8_t LED_FIX_T = 6;
static const uint8_t LED_FIX_RH = 7;
static const uint8_t LED_FIX_HS = 8;
static const uint8_t LED_FIX_HP = 9;
static const uint8_t LED_FIX_CO2_ABS = 10;
static const uint8_t LED_FIX_VOC_ABS = 11;
static const uint8_t LED_FIX_NOX_ABS = 12;
static const uint8_t LED_FIX_PM_ABS = 13;
static const uint8_t LED_FIX_P_ABS = 14;
static const uint8_t LED_FIX_T_ABS = 15;
static const uint8_t LED_FIX_RH_ABS = 16;
static uint16_t ledSeq = 1;
static bool ledForce = false;
static char ledSnap[12];

static Persist persist;

struct ScdState {
  bool present, online, running, is41, asc, have, usingPressure;
  uint8_t fail, err, lowOn, frcOk, stestOk;
  uint16_t alt, ascTarget, co2, rawT, rawRh, readyWord, pushedHpa, samples;
  int16_t frc;
  uint16_t stest;
  float tc, rh, offsetC;
  uint32_t lastMs, lastPush;
  char sn[16];
  uint16_t seq;
};

struct BmpState {
  bool present, online, have, odrOk;
  uint8_t addr, fail, err;
  uint8_t chip, rev, chipSt, intSt, statusReg;
  uint8_t dspReg, iirReg, effP, effT;
  uint32_t rawT, rawP;
  float pPa, tc;
  uint32_t lastMs, lastMeta;
  char tsrc[8];
  char warn[80];
  uint16_t seq;
};

struct ShtState {
  bool present, online, have, heated;
  uint8_t addr, fail, err;
  uint16_t rawT, rawRh;
  uint32_t serial;
  float tc, rh, heatT, heatRh, recT, recRh;
  uint32_t lastMs;
  char sn[12];
  char heat[24];
  uint16_t seq;
};

struct SgpState {
  bool present, online, have, haveNox;
  uint8_t fail, err, condLeft, compUsed, testOk;
  uint16_t voc, nox, tck, rck, test;
  int32_t vi, ni;
  float tc, rh;
  uint32_t lastMs, condStart;
  char sn[16];
  char src[16];
  uint16_t seq;
};

struct SpsState {
  bool present, online, have;
  uint8_t fail, err, fwMaj, fwMin, ready;
  uint32_t status, cleanSec, cleanUntil, lastMs;
  float raw[10], smooth[10];
  char sn[33];
  char fw[12];
  uint16_t seq;
};

struct AltPoint {
  float pPa;
  float tC;
};

struct RefState {
  bool on, hasCo2, hasVoc, hasNox, hasPm, hasP, hasT, hasRh;
  float co2, voc, nox, pm, pPa, tC, rh;
  float maxCo2, maxVoc, maxNox;
  uint8_t tFrom, rhFrom;
};

enum JobKind : uint8_t {
  JOB_NONE = 0,
  JOB_SCD_SAVE,
  JOB_SCD_FRC,
  JOB_SCD_TEST,
  JOB_SCD_FACTORY,
  JOB_SHT_HEAT
};

static ScdState scd;
static BmpState bmp;
static ShtState sht;
static SgpState sgp;
static SpsState sps;
static RefState refMark;
static AltPoint points[MAX_POINTS];
static uint8_t pointN = 0;

static GasIndexAlgorithmParams vocAlg;
static GasIndexAlgorithmParams noxAlg;

static WiFiServer server(80);
static char ipText[16] = "192.168.4.1";
static bool apUp = false;
static bool netSta = false;
static uint8_t staMiss = 0;
static uint8_t wifiApply = 0;
static uint16_t wifiSeq = 1;

static const uint32_t WIFI_MAGIC = 0x41515731ul;
static const int WIFI_EEPROM = 256;

struct WifiStore {
  uint32_t magic;
  uint16_t crc;
  uint8_t on;
  char ssid[33];
  char pass[64];
};

static WifiStore wifiStore;

static uint8_t i2cMap[16];
static uint8_t i2cMapN = 0;

static float spsRing[16][10];
static uint8_t spsRingN = 0;
static uint8_t spsRingI = 0;

static JobKind job = JOB_NONE;
static uint8_t jobPhase = 0;
static bool jobSaveOk = false;
static uint32_t jobWaitUntil = 0;
static uint32_t jobStartMs = 0;
static char busyMsg[96];
static char lastMsg[160];

static uint16_t pAlt = 0;
static uint16_t pOffWord = 0;
static uint8_t pAsc = 1;
static uint16_t pTarget = 400;
static uint8_t pHaveTarget = 0;
static uint8_t pLow = 0;
static uint16_t pPpm = 420;
static uint8_t heatLevel = 2;
static uint8_t heatLong = 1;
static uint8_t heatLeft = 0;
static uint8_t heatTotal = 0;

static uint32_t scdPollAt = 0;
static uint32_t bmpPollAt = 0;
static uint32_t shtPollAt = 0;
static uint32_t sgpPollAt = 0;
static uint32_t spsPollAt = 0;
static uint32_t apCheckAt = 0;
static uint32_t serialAt = 0;

static char jsonBuf[JSON_CAP];
static size_t jsonN = 0;
static bool jsonOver = false;
struct JsonFrame { bool need; };
static JsonFrame frames[8];
static int frameP = 0;

static int clampi(int v, int lo, int hi) {
  if (v < lo) return lo;
  if (v > hi) return hi;
  return v;
}

static void copyMsg(char *dst, size_t n, const char *src) {
  if (n == 0) return;
  strncpy(dst, src ? src : "", n - 1);
  dst[n - 1] = 0;
}

static void bump(uint16_t *seq) {
  uint16_t n = (uint16_t)(*seq + 1);
  *seq = n ? n : 1;
}

static bool scdHeld() {
  return job == JOB_SCD_SAVE || job == JOB_SCD_FRC || job == JOB_SCD_TEST || job == JOB_SCD_FACTORY;
}

static uint8_t sensCrc(const uint8_t *data, int len) {
  uint8_t crc = 0xFF;
  for (int i = 0; i < len; i++) {
    crc ^= data[i];
    for (int b = 0; b < 8; b++) {
      if (crc & 0x80) crc = (uint8_t)((crc << 1) ^ 0x31);
      else crc = (uint8_t)(crc << 1);
    }
  }
  return crc;
}

static uint16_t crc16(const uint8_t *d, size_t n) {
  uint16_t c = 0xFFFF;
  for (size_t i = 0; i < n; i++) {
    c ^= d[i];
    for (int b = 0; b < 8; b++) {
      c = (c & 1) ? (uint16_t)((c >> 1) ^ 0xA001) : (uint16_t)(c >> 1);
    }
  }
  return c;
}

static bool i2cPing(uint8_t addr) {
  Wire1.beginTransmission(addr);
  return Wire1.endTransmission() == 0;
}

static bool sensWrite(uint8_t addr, uint16_t cmd) {
  Wire1.beginTransmission(addr);
  Wire1.write((uint8_t)(cmd >> 8));
  Wire1.write((uint8_t)(cmd & 0xFF));
  return Wire1.endTransmission() == 0;
}

static bool sensWriteWords(uint8_t addr, uint16_t cmd, const uint16_t *words, uint8_t n) {
  Wire1.beginTransmission(addr);
  Wire1.write((uint8_t)(cmd >> 8));
  Wire1.write((uint8_t)(cmd & 0xFF));
  for (uint8_t i = 0; i < n; i++) {
    uint8_t b[2];
    b[0] = (uint8_t)(words[i] >> 8);
    b[1] = (uint8_t)(words[i] & 0xFF);
    Wire1.write(b[0]);
    Wire1.write(b[1]);
    Wire1.write(sensCrc(b, 2));
  }
  return Wire1.endTransmission() == 0;
}

static bool sensReadWords(uint8_t addr, uint16_t *words, uint8_t n) {
  size_t need = (size_t)n * 3;
  if (Wire1.requestFrom(addr, need) != need) return false;
  for (uint8_t i = 0; i < n; i++) {
    uint8_t b[2];
    b[0] = (uint8_t)Wire1.read();
    b[1] = (uint8_t)Wire1.read();
    uint8_t c = (uint8_t)Wire1.read();
    if (sensCrc(b, 2) != c) return false;
    words[i] = ((uint16_t)b[0] << 8) | b[1];
  }
  return true;
}

static bool sensReadRaw(uint8_t addr, uint8_t *out, uint8_t dataLen) {
  if (dataLen & 1) return false;
  size_t words = dataLen / 2;
  size_t need = words * 3;
  if (Wire1.requestFrom(addr, need) != need) return false;
  for (size_t i = 0; i < words; i++) {
    uint8_t b[2];
    b[0] = (uint8_t)Wire1.read();
    b[1] = (uint8_t)Wire1.read();
    uint8_t c = (uint8_t)Wire1.read();
    if (sensCrc(b, 2) != c) return false;
    out[i * 2] = b[0];
    out[i * 2 + 1] = b[1];
  }
  return true;
}

static bool sensCmdWords(uint8_t addr, uint16_t cmd, uint16_t *words, uint8_t n, uint16_t waitMs) {
  if (!sensWrite(addr, cmd)) return false;
  delay(waitMs);
  return sensReadWords(addr, words, n);
}

static void recoverBus() {
  pinMode(SCL, OUTPUT);
  pinMode(SDA, INPUT_PULLUP);
  digitalWrite(SCL, HIGH);
  delay(2);
  if (digitalRead(SDA) == LOW) {
    for (int i = 0; i < 9; i++) {
      digitalWrite(SCL, LOW);
      delayMicroseconds(8);
      digitalWrite(SCL, HIGH);
      delayMicroseconds(8);
    }
  }
  pinMode(SDA, OUTPUT);
  digitalWrite(SDA, LOW);
  delayMicroseconds(8);
  digitalWrite(SCL, HIGH);
  delayMicroseconds(8);
  digitalWrite(SDA, HIGH);
  delay(2);
  pinMode(SDA, INPUT);
  pinMode(SCL, INPUT);
}

static void scanI2c() {
  i2cMapN = 0;
  for (uint8_t a = 1; a < 127; a++) {
    if (!i2cPing(a)) continue;
    if (i2cMapN < sizeof i2cMap) i2cMap[i2cMapN++] = a;
  }
}

static void persistDefaults() {
  memset(&persist, 0, sizeof persist);
  persist.magic = PERSIST_MAGIC;
  persist.version = PERSIST_VERSION;
  persist.manT = 2500;
  persist.manRh = 5000;
  persist.vocOffset = 100;
  persist.vocLearnOff = 12;
  persist.vocLearnGain = 12;
  persist.vocGate = 180;
  persist.vocStd = 50;
  persist.vocGain = 230;
  persist.noxOffset = 1;
  persist.noxLearnOff = 12;
  persist.noxLearnGain = 12;
  persist.noxGate = 720;
  persist.noxStd = 50;
  persist.noxGain = 230;
  persist.bmpOsrP = 7;
  persist.bmpOsrT = 0;
  persist.bmpOdr = 0x1C;
  persist.bmpIirP = 2;
  persist.bmpIirT = 0;
  persist.bmpMode = 1;
  persist.shtPrec = 2;
  persist.sgpComp = 1;
  persist.scdLowPower = 0;
  persist.spsSmooth = 1;
  persist.reserved[0] = LED_ALL;
  persist.reserved[1] = 0;
  persist.reserved[2] = LED_CFG;
}

static void sanitizePersist() {
  if (persist.bmpOsrP > 7) persist.bmpOsrP = 7;
  if (persist.bmpOsrT > 7) persist.bmpOsrT = 0;
  if (persist.bmpOdr > 31) persist.bmpOdr = 0x1C;
  if (persist.bmpIirP > 7) persist.bmpIirP = 2;
  if (persist.bmpIirT > 7) persist.bmpIirT = 0;
  if (persist.bmpMode != 1 && persist.bmpMode != 3) persist.bmpMode = 1;
  if (persist.shtPrec > 2) persist.shtPrec = 2;
  if (persist.sgpComp > 2) persist.sgpComp = 1;
  if (persist.scdLowPower > 1) persist.scdLowPower = 0;
  if (persist.spsSmooth < 1 || persist.spsSmooth > 16) persist.spsSmooth = 1;
  if (persist.manT < -2000 || persist.manT > 6000) persist.manT = 2500;
  if (persist.manRh > 10000) persist.manRh = 5000;
  persist.vocOffset = (int16_t)clampi(persist.vocOffset, 1, 250);
  persist.vocLearnOff = (int16_t)clampi(persist.vocLearnOff, 1, 1000);
  persist.vocLearnGain = (int16_t)clampi(persist.vocLearnGain, 1, 1000);
  persist.vocGate = (int16_t)clampi(persist.vocGate, 0, 3000);
  persist.vocStd = (int16_t)clampi(persist.vocStd, 10, 5000);
  persist.vocGain = (int16_t)clampi(persist.vocGain, 1, 1000);
  persist.noxOffset = (int16_t)clampi(persist.noxOffset, 1, 250);
  persist.noxLearnOff = (int16_t)clampi(persist.noxLearnOff, 1, 1000);
  persist.noxLearnGain = (int16_t)clampi(persist.noxLearnGain, 1, 1000);
  persist.noxGate = (int16_t)clampi(persist.noxGate, 0, 3000);
  persist.noxStd = (int16_t)clampi(persist.noxStd, 10, 5000);
  persist.noxGain = (int16_t)clampi(persist.noxGain, 1, 1000);
  if (persist.reserved[2] != LED_CFG) {
    persist.reserved[0] = LED_ALL;
    persist.reserved[1] = 0;
    persist.reserved[2] = LED_CFG;
    persist.reserved[3] = 0;
  }
  persist.reserved[0] &= LED_ALL;
  if (persist.reserved[1] > LED_FIX_RH_ABS) persist.reserved[1] = 0;
}

static void savePersist() {
  persist.magic = PERSIST_MAGIC;
  persist.version = PERSIST_VERSION;
  persist.crc = 0;
  persist.crc = crc16((const uint8_t *)&persist, sizeof persist);
  EEPROM.put(0, persist);
}

static void loadPersist() {
  Persist got;
  EEPROM.get(0, got);
  persistDefaults();
  if (got.magic != PERSIST_MAGIC || got.version != PERSIST_VERSION) {
    savePersist();
    return;
  }
  uint16_t stored = got.crc;
  got.crc = 0;
  if (crc16((const uint8_t *)&got, sizeof got) != stored) {
    savePersist();
    return;
  }
  got.crc = stored;
  persist = got;
  sanitizePersist();
}

static void saveWifi() {
  wifiStore.magic = WIFI_MAGIC;
  wifiStore.crc = 0;
  wifiStore.ssid[32] = 0;
  wifiStore.pass[63] = 0;
  wifiStore.crc = crc16((const uint8_t *)&wifiStore, sizeof wifiStore);
  EEPROM.put(WIFI_EEPROM, wifiStore);
}

static void loadWifi() {
  memset(&wifiStore, 0, sizeof wifiStore);
  WifiStore got;
  EEPROM.get(WIFI_EEPROM, got);
  if (got.magic != WIFI_MAGIC) return;
  uint16_t stored = got.crc;
  got.crc = 0;
  got.ssid[32] = 0;
  got.pass[63] = 0;
  if (crc16((const uint8_t *)&got, sizeof got) != stored) return;
  if (got.on > 1) return;
  wifiStore = got;
  wifiStore.crc = stored;
}

static void applyTuning() {
  sanitizePersist();
  GasIndexAlgorithm_set_tuning_parameters(
      &vocAlg, persist.vocOffset, persist.vocLearnOff, persist.vocLearnGain,
      persist.vocGate, persist.vocStd, persist.vocGain);
  GasIndexAlgorithm_set_tuning_parameters(
      &noxAlg, persist.noxOffset, persist.noxLearnOff, persist.noxLearnGain,
      persist.noxGate, persist.noxStd, persist.noxGain);
}

static void noteFail(uint8_t *fail, bool *online) {
  if (*fail < 250) (*fail)++;
  if (*fail >= 5) *online = false;
}

static void noteOk(uint8_t *fail, bool *online) {
  *fail = 0;
  *online = true;
}

static bool bmpRead(uint8_t reg, uint8_t *dst, uint8_t len) {
  Wire1.beginTransmission(bmp.addr);
  Wire1.write(reg);
  if (Wire1.endTransmission(false) != 0) return false;
  if (Wire1.requestFrom(bmp.addr, (size_t)len) != len) return false;
  for (uint8_t i = 0; i < len; i++) dst[i] = (uint8_t)Wire1.read();
  return true;
}

static bool bmpWrite(uint8_t reg, const uint8_t *src, uint8_t len) {
  Wire1.beginTransmission(bmp.addr);
  Wire1.write(reg);
  for (uint8_t i = 0; i < len; i++) Wire1.write(src[i]);
  return Wire1.endTransmission() == 0;
}

static bool bmpApply() {
  if (!bmp.addr) return false;
  uint8_t standby = (uint8_t)((1u << 7) | ((persist.bmpOdr & 0x1F) << 2) | 0u);
  if (!bmpWrite(0x37, &standby, 1)) return false;
  delay(3);
  uint8_t osr = (uint8_t)((1u << 6) | ((persist.bmpOsrP & 7) << 3) | (persist.bmpOsrT & 7));
  if (!bmpWrite(0x36, &osr, 1)) return false;
  uint8_t iir = (uint8_t)(((persist.bmpIirP & 7) << 3) | (persist.bmpIirT & 7));
  if (!bmpWrite(0x31, &iir, 1)) return false;
  uint8_t dsp = 0;
  if (bmpRead(0x30, &dsp, 1)) {
    dsp = (uint8_t)(dsp | (1u << 3) | (1u << 5));
    bmpWrite(0x30, &dsp, 1);
  }
  uint8_t mode = (persist.bmpMode == 3) ? 3 : 1;
  uint8_t run = (uint8_t)((1u << 7) | ((persist.bmpOdr & 0x1F) << 2) | mode);
  if (!bmpWrite(0x37, &run, 1)) return false;
  delay(3);
  return true;
}

static void bmpReadMeta() {
  uint8_t b = 0;
  if (bmpRead(0x11, &b, 1)) bmp.chipSt = b;
  uint8_t st[2];
  if (bmpRead(0x27, st, 2)) {
    bmp.intSt = st[0];
    bmp.statusReg = st[1];
  }
  uint8_t os[3];
  if (bmpRead(0x36, os, 3)) {
    bmp.effP = (os[2] >> 3) & 7;
    bmp.effT = os[2] & 7;
    bmp.odrOk = (os[2] & 0x80) != 0;
  }
  uint8_t ds[2];
  if (bmpRead(0x30, ds, 2)) {
    bmp.dspReg = ds[0];
    bmp.iirReg = ds[1];
  }
  bmp.lastMeta = millis();
  if (bmp.have && (bmp.effP < persist.bmpOsrP || bmp.effT < persist.bmpOsrT || !bmp.odrOk)) {
    copyMsg(bmp.warn, sizeof bmp.warn,
            "Effective OSR was reduced or the ODR is not valid. Lower the rate or the oversampling.");
  } else {
    bmp.warn[0] = 0;
  }
}

static bool bmpInit() {
  uint8_t addr = 0;
  if (i2cPing(0x47)) addr = 0x47;
  else if (i2cPing(0x46)) addr = 0x46;
  else return false;
  bmp.addr = addr;
  uint8_t id = 0;
  if (!bmpRead(0x01, &id, 1)) return false;
  if (id != 0x50 && id != 0x51) return false;
  bmp.chip = id;
  uint8_t rev = 0;
  if (bmpRead(0x02, &rev, 1)) bmp.rev = rev;
  uint8_t cmd = 0xB6;
  bmpWrite(0x7E, &cmd, 1);
  delay(10);
  if (!bmpApply()) return false;
  bmp.present = true;
  bmp.online = true;
  bmp.fail = 0;
  bmp.have = false;
  bmpReadMeta();
  bump(&bmp.seq);
  return true;
}

static void pollBmp(uint32_t now) {
  if (!bmp.present || (int32_t)(now - bmpPollAt) < 0) return;
  bmpPollAt = now + 200;
  uint8_t raw[6];
  if (!bmpRead(0x1D, raw, 6)) {
    bmp.err = 1;
    noteFail(&bmp.fail, &bmp.online);
    return;
  }
  int32_t tr = ((int32_t)raw[2] << 16) | ((int32_t)raw[1] << 8) | raw[0];
  if (tr & 0x800000) tr |= (int32_t)0xFF000000;
  uint32_t pr = ((uint32_t)raw[5] << 16) | ((uint32_t)raw[4] << 8) | raw[3];
  float tc = (float)tr / 65536.0f;
  float pa = (float)pr / 64.0f;
  bmp.rawT = (uint32_t)tr & 0xFFFFFFu;
  bmp.rawP = pr;
  if (pa < 30000.0f || pa > 125000.0f || tc < -40.0f || tc > 100.0f) {
    return;
  }
  bmp.tc = tc;
  bmp.pPa = pa;
  bmp.have = true;
  bmp.lastMs = now;
  bmp.err = 0;
  noteOk(&bmp.fail, &bmp.online);
  if ((uint32_t)(now - bmp.lastMeta) > 1000) bmpReadMeta();
}

static bool scdReadCmd(uint16_t cmd, uint16_t *words, uint8_t n) {
  if (!sensWrite(SCD_ADDR, cmd)) return false;
  delay(1);
  return sensReadWords(SCD_ADDR, words, n);
}

static bool scdReadConfig() {
  uint16_t w = 0;
  if (!scdReadCmd(0x2322, &w, 1)) return false;
  scd.alt = w;
  if (!scdReadCmd(0x2318, &w, 1)) return false;
  scd.offsetC = (float)w * 175.0f / 65536.0f;
  if (!scdReadCmd(0x2313, &w, 1)) return false;
  scd.asc = (w != 0);
  if (scdReadCmd(0x233F, &w, 1)) {
    scd.is41 = true;
    scd.ascTarget = w;
  } else {
    scd.is41 = false;
    scd.ascTarget = 0;
  }
  return true;
}

static bool scdStart() {
  bool low = persist.scdLowPower != 0;
  bool ok = true;
  if (low) {
    ok = sensWrite(SCD_ADDR, 0x21AC);
    if (!ok) low = false;
  }
  if (!low) ok = sensWrite(SCD_ADDR, 0x21B1);
  if (!ok) {
    scd.running = false;
    return false;
  }
  scd.running = true;
  scd.lowOn = low ? 1 : 0;
  scd.pushedHpa = 0;
  scd.usingPressure = false;
  scd.lastPush = 0;
  return true;
}

static bool scdInit() {
  if (!i2cPing(SCD_ADDR)) return false;
  sensWrite(SCD_ADDR, 0x36F6);
  delay(30);
  sensWrite(SCD_ADDR, 0x3F86);
  delay(500);
  sensWrite(SCD_ADDR, 0x3646);
  delay(30);
  uint16_t sn[3];
  if (!scdReadCmd(0x3682, sn, 3)) return false;
  snprintf(scd.sn, sizeof scd.sn, "%04X%04X%04X", sn[0], sn[1], sn[2]);
  if (!scdReadConfig()) return false;
  if (!scdStart()) return false;
  scd.present = true;
  scd.online = true;
  scd.fail = 0;
  scd.have = false;
  scd.samples = 0;
  bump(&scd.seq);
  return true;
}

static void pollScd(uint32_t now) {
  if (!scd.present || !scd.running || scdHeld()) return;
  if ((int32_t)(now - scdPollAt) < 0) return;
  scdPollAt = now + 1000;
  uint16_t ready = 0;
  if (!scdReadCmd(0xE4B8, &ready, 1)) {
    scd.err = 1;
    noteFail(&scd.fail, &scd.online);
    return;
  }
  scd.readyWord = ready;
  if ((ready & 0x07FF) == 0) return;
  uint16_t w[3];
  if (!scdReadCmd(0xEC05, w, 3)) {
    scd.err = 2;
    noteFail(&scd.fail, &scd.online);
    return;
  }
  scd.co2 = w[0];
  scd.rawT = w[1];
  scd.rawRh = w[2];
  scd.tc = -45.0f + 175.0f * (float)w[1] / 65536.0f;
  scd.rh = 100.0f * (float)w[2] / 65536.0f;
  if (scd.rh < 0) scd.rh = 0;
  if (scd.rh > 100) scd.rh = 100;
  scd.have = true;
  scd.lastMs = now;
  if (scd.samples < 65535) scd.samples++;
  scd.err = 0;
  noteOk(&scd.fail, &scd.online);
  if (refMark.on && refMark.hasCo2 && scd.co2 > refMark.maxCo2) refMark.maxCo2 = scd.co2;
}

static void pushPressure(uint32_t now) {
  if (!scd.present || !scd.running || scdHeld()) return;
  bool bmpOk = bmp.present && bmp.online && bmp.have && bmp.pPa > 30000.0f && bmp.pPa < 120000.0f;
  if (bmpOk) {
    uint16_t hpa = (uint16_t)(bmp.pPa / 100.0f + 0.5f);
    if (hpa < 700 || hpa > 1200) return;
    bool due = scd.lastPush == 0 || (uint32_t)(now - scd.lastPush) > 30000;
    if (hpa != scd.pushedHpa || due) {
      if (sensWriteWords(SCD_ADDR, 0xE000, &hpa, 1)) {
        scd.pushedHpa = hpa;
        scd.usingPressure = true;
        scd.lastPush = now;
      }
    }
  } else if (scd.usingPressure) {
    uint16_t zero = 0;
    if (sensWriteWords(SCD_ADDR, 0xE000, &zero, 1)) {
      scd.usingPressure = false;
      scd.pushedHpa = 0;
      scd.lastPush = now;
    }
  }
}

static void shtConvert(uint16_t tt, uint16_t rt, float *t, float *rh) {
  *t = -45.0f + 175.0f * (float)tt / 65535.0f;
  float h = -6.0f + 125.0f * (float)rt / 65535.0f;
  if (h < 0) h = 0;
  if (h > 100) h = 100;
  *rh = h;
}

static bool shtReadFrame(uint16_t *tt, uint16_t *rt) {
  if (Wire1.requestFrom(sht.addr, (size_t)6) != 6) return false;
  uint8_t b[6];
  for (int i = 0; i < 6; i++) b[i] = (uint8_t)Wire1.read();
  if (sensCrc(b, 2) != b[2]) return false;
  if (sensCrc(b + 3, 2) != b[5]) return false;
  *tt = ((uint16_t)b[0] << 8) | b[1];
  *rt = ((uint16_t)b[3] << 8) | b[4];
  return true;
}

static bool shtCommand(uint8_t cmd, uint16_t waitMs, uint16_t *tt, uint16_t *rt) {
  Wire1.beginTransmission(sht.addr);
  Wire1.write(cmd);
  if (Wire1.endTransmission() != 0) return false;
  delay(waitMs);
  return shtReadFrame(tt, rt);
}

static bool shtMeasure(uint16_t *tt, uint16_t *rt) {
  static const uint8_t cmd[3] = {0xE0, 0xF6, 0xFD};
  static const uint16_t waitMs[3] = {2, 6, 10};
  uint8_t p = persist.shtPrec;
  if (p > 2) p = 2;
  return shtCommand(cmd[p], waitMs[p], tt, rt);
}

static bool shtInit() {
  uint8_t addr = 0;
  if (i2cPing(0x44)) addr = 0x44;
  else if (i2cPing(0x45)) addr = 0x45;
  else return false;
  sht.addr = addr;
  Wire1.beginTransmission(addr);
  Wire1.write(0x94);
  Wire1.endTransmission();
  delay(2);
  uint16_t a = 0, b = 0;
  if (!shtCommand(0x89, 1, &a, &b)) return false;
  sht.serial = ((uint32_t)a << 16) | b;
  snprintf(sht.sn, sizeof sht.sn, "%08lX", (unsigned long)sht.serial);
  sht.present = true;
  sht.online = true;
  sht.fail = 0;
  sht.have = false;
  copyMsg(sht.heat, sizeof sht.heat, "idle");
  bump(&sht.seq);
  return true;
}

static void pollSht(uint32_t now) {
  if (!sht.present || job == JOB_SHT_HEAT) return;
  if ((int32_t)(now - shtPollAt) < 0) return;
  shtPollAt = now + 1000;
  uint16_t tt = 0, rt = 0;
  if (!shtMeasure(&tt, &rt)) {
    sht.err = 1;
    noteFail(&sht.fail, &sht.online);
    return;
  }
  sht.rawT = tt;
  sht.rawRh = rt;
  shtConvert(tt, rt, &sht.tc, &sht.rh);
  sht.have = true;
  sht.lastMs = now;
  sht.err = 0;
  noteOk(&sht.fail, &sht.online);
}

static uint16_t ticksT(float t) {
  if (t < -45) t = -45;
  if (t > 130) t = 130;
  return (uint16_t)((t + 45.0f) * 65535.0f / 175.0f + 0.5f);
}

static uint16_t ticksRh(float rh) {
  if (rh < 0) rh = 0;
  if (rh > 100) rh = 100;
  return (uint16_t)(rh * 65535.0f / 100.0f + 0.5f);
}

static void sgpPickComp(float *t, float *rh) {
  if (persist.sgpComp == 2) {
    *t = persist.manT / 100.0f;
    *rh = persist.manRh / 100.0f;
    sgp.compUsed = 2;
    copyMsg(sgp.src, sizeof sgp.src, "manual");
    return;
  }
  if (persist.sgpComp == 1 && sht.online && sht.have && (uint32_t)(millis() - sht.lastMs) < 10000) {
    *t = sht.tc;
    *rh = sht.rh;
    sgp.compUsed = 1;
    copyMsg(sgp.src, sizeof sgp.src, "SHT45");
    return;
  }
  *t = 25.0f;
  *rh = 50.0f;
  sgp.compUsed = 0;
  if (persist.sgpComp == 1) copyMsg(sgp.src, sizeof sgp.src, "fixed fallback");
  else copyMsg(sgp.src, sizeof sgp.src, "fixed");
}

static bool sgpInit() {
  if (!i2cPing(SGP_ADDR)) return false;
  uint16_t sn[3];
  if (!sensCmdWords(SGP_ADDR, 0x3682, sn, 3, 1)) return false;
  snprintf(sgp.sn, sizeof sgp.sn, "%04X%04X%04X", sn[0], sn[1], sn[2]);
  sgp.present = true;
  sgp.online = true;
  sgp.fail = 0;
  sgp.have = false;
  sgp.haveNox = false;
  sgp.condLeft = 10;
  sgp.condStart = millis();
  sgp.vi = 0;
  sgp.ni = 0;
  GasIndexAlgorithm_reset(&vocAlg);
  GasIndexAlgorithm_reset(&noxAlg);
  sgpPollAt = millis() + 200;
  bump(&sgp.seq);
  return true;
}

static void pollSgp(uint32_t now) {
  if (!sgp.present) return;
  if ((int32_t)(now - sgpPollAt) < 0) return;
  sgpPollAt += 1000;
  if ((int32_t)(now - sgpPollAt) > 0) sgpPollAt = now + 1000;
  if (sgp.condLeft > 0 && (uint32_t)(now - sgp.condStart) > 12000) sgp.condLeft = 0;

  float t = 25, rh = 50;
  sgpPickComp(&t, &rh);
  uint16_t tr = ticksT(t);
  uint16_t rr = ticksRh(rh);
  uint16_t args[2] = {rr, tr};
  bool conditioning = sgp.condLeft > 0;
  uint16_t cmd = conditioning ? 0x2612 : 0x2619;
  if (!sensWriteWords(SGP_ADDR, cmd, args, 2)) {
    sgp.err = 1;
    noteFail(&sgp.fail, &sgp.online);
    return;
  }
  delay(50);
  if (conditioning) {
    uint16_t w = 0;
    if (!sensReadWords(SGP_ADDR, &w, 1)) {
      sgp.err = 2;
      noteFail(&sgp.fail, &sgp.online);
      return;
    }
    sgp.voc = w;
    sgp.haveNox = false;
    if (sgp.condLeft) sgp.condLeft--;
  } else {
    uint16_t w[2];
    if (!sensReadWords(SGP_ADDR, w, 2)) {
      sgp.err = 2;
      noteFail(&sgp.fail, &sgp.online);
      return;
    }
    sgp.voc = w[0];
    sgp.nox = w[1];
    sgp.haveNox = true;
    int32_t vi = 0, ni = 0;
    GasIndexAlgorithm_process(&vocAlg, (int32_t)sgp.voc, &vi);
    GasIndexAlgorithm_process(&noxAlg, (int32_t)sgp.nox, &ni);
    sgp.vi = vi;
    sgp.ni = ni;
    if (refMark.on && refMark.hasVoc && sgp.voc > refMark.maxVoc) refMark.maxVoc = sgp.voc;
    if (refMark.on && refMark.hasNox && sgp.nox > refMark.maxNox) refMark.maxNox = sgp.nox;
  }
  sgp.tc = t;
  sgp.rh = rh;
  sgp.tck = tr;
  sgp.rck = rr;
  sgp.have = true;
  sgp.lastMs = millis();
  sgp.err = 0;
  noteOk(&sgp.fail, &sgp.online);
}

static uint32_t beU32(const uint8_t *p) {
  return ((uint32_t)p[0] << 24) | ((uint32_t)p[1] << 16) | ((uint32_t)p[2] << 8) | p[3];
}

static float beFloat(const uint8_t *p) {
  uint32_t u = beU32(p);
  float f;
  memcpy(&f, &u, sizeof f);
  return f;
}

static bool spsCmdRead(uint16_t cmd, uint8_t *out, uint8_t len, uint16_t waitMs) {
  if (!sensWrite(SPS_ADDR, cmd)) return false;
  delay(waitMs);
  return sensReadRaw(SPS_ADDR, out, len);
}

static void spsWake() {
  sensWrite(SPS_ADDR, 0x1103);
  delay(5);
  sensWrite(SPS_ADDR, 0x1103);
  delay(20);
}

static void spsCleanSerial(char *s) {
  size_t w = 0;
  for (size_t i = 0; s[i] && i < 32; i++) {
    char c = s[i];
    if (c < 32 || c > 126) continue;
    s[w++] = c;
  }
  while (w > 0 && s[w - 1] == ' ') w--;
  s[w] = 0;
}

static void spsSmoothPush(const float raw[10]) {
  uint8_t win = persist.spsSmooth;
  if (win < 1) win = 1;
  if (win > 16) win = 16;
  memcpy(spsRing[spsRingI], raw, sizeof(float) * 10);
  spsRingI = (uint8_t)((spsRingI + 1) % 16);
  if (spsRingN < 16) spsRingN++;
  uint8_t use = spsRingN < win ? spsRingN : win;
  for (int k = 0; k < 10; k++) {
    float sum = 0;
    for (uint8_t i = 0; i < use; i++) {
      int idx = (int)spsRingI - 1 - (int)i;
      if (idx < 0) idx += 16;
      sum += spsRing[idx][k];
    }
    sps.smooth[k] = sum / (float)use;
  }
}

static bool spsStartMeas() {
  uint16_t fmt = 0x0300;
  if (!sensWriteWords(SPS_ADDR, 0x0010, &fmt, 1)) return false;
  delay(20);
  return true;
}

static bool spsBringUp() {
  spsWake();
  uint8_t buf[32];
  bool ok = false;
  for (int attempt = 0; attempt < 3 && !ok; attempt++) {
    ok = spsCmdRead(0xD033, buf, 32, 10);
    if (!ok) spsWake();
  }
  if (!ok) return false;
  memcpy(sps.sn, buf, 32);
  sps.sn[32] = 0;
  spsCleanSerial(sps.sn);
  uint8_t fw[2] = {0, 0};
  if (spsCmdRead(0xD100, fw, 2, 5)) {
    sps.fwMaj = fw[0];
    sps.fwMin = fw[1];
    snprintf(sps.fw, sizeof sps.fw, "%u.%u", fw[0], fw[1]);
  } else {
    copyMsg(sps.fw, sizeof sps.fw, "—");
  }
  uint8_t st[4];
  if (spsCmdRead(0xD206, st, 4, 5)) sps.status = beU32(st);
  uint8_t iv[4];
  if (spsCmdRead(0x8004, iv, 4, 5)) sps.cleanSec = beU32(iv);
  else sps.cleanSec = 604800;
  if (!spsStartMeas()) return false;
  sps.present = true;
  sps.online = true;
  sps.fail = 0;
  sps.have = false;
  sps.ready = 0;
  bump(&sps.seq);
  return true;
}

static bool spsInit() {
  if (!i2cPing(SPS_ADDR)) return false;
  return spsBringUp();
}

static void pollSps(uint32_t now) {
  if (!sps.present) return;
  if (sps.cleanUntil && (int32_t)(now - sps.cleanUntil) >= 0) sps.cleanUntil = 0;
  if ((int32_t)(now - spsPollAt) < 0) return;
  spsPollAt = now + 1000;
  uint8_t rb[2];
  if (!spsCmdRead(0x0202, rb, 2, 5)) {
    sps.err = 1;
    noteFail(&sps.fail, &sps.online);
    return;
  }
  uint16_t ready = ((uint16_t)rb[0] << 8) | rb[1];
  sps.ready = ready ? 1 : 0;
  if (!ready) return;
  uint8_t raw[40];
  if (!spsCmdRead(0x0300, raw, 40, 5)) {
    sps.err = 2;
    noteFail(&sps.fail, &sps.online);
    return;
  }
  float v[10];
  bool plausible = true;
  for (int i = 0; i < 10; i++) {
    v[i] = beFloat(raw + i * 4);
    if (!(v[i] > -1.0e6f && v[i] < 1.0e8f)) plausible = false;
  }
  if (!plausible) {
    sps.err = 2;
    noteFail(&sps.fail, &sps.online);
    return;
  }
  memcpy(sps.raw, v, sizeof v);
  spsSmoothPush(v);
  sps.have = true;
  sps.lastMs = now;
  sps.err = 0;
  noteOk(&sps.fail, &sps.online);
  uint8_t st[4];
  if (spsCmdRead(0xD206, st, 4, 5)) sps.status = beU32(st);
}

static bool chooseTemp(float *t, const char **src) {
  if (sht.present && sht.online && sht.have && (uint32_t)(millis() - sht.lastMs) < 5000) {
    *t = sht.tc;
    *src = "SHT45";
    return true;
  }
  if (bmp.have) {
    *t = bmp.tc;
    *src = "BMP581";
    return true;
  }
  return false;
}

static bool heightDelta(float pFrom, float tFrom, float pTo, float tTo, float *out) {
  if (pFrom < 30000.0f || pTo < 30000.0f || pFrom > 125000.0f || pTo > 125000.0f) return false;
  float tK = 0.5f * (tFrom + tTo) + 273.15f;
  if (tK < 230.0f || tK > 340.0f) tK = 293.15f;
  *out = (287.05287f / 9.80665f) * tK * logf(pFrom / pTo);
  return true;
}

static void fmtFixed(char *dst, size_t n, float v, int dec);

static void endJob(const char *msg) {
  copyMsg(lastMsg, sizeof lastMsg, msg);
  busyMsg[0] = 0;
  job = JOB_NONE;
  jobPhase = 0;
  jobWaitUntil = 0;
}

static bool beginJob(JobKind kind, const char *busy) {
  if (job != JOB_NONE) return false;
  job = kind;
  jobPhase = 0;
  jobWaitUntil = 0;
  jobStartMs = millis();
  jobSaveOk = false;
  copyMsg(busyMsg, sizeof busyMsg, busy);
  return true;
}

static void serviceJob() {
  if (job == JOB_NONE) return;
  if (jobWaitUntil && (int32_t)(millis() - jobWaitUntil) < 0) return;
  jobWaitUntil = 0;
  if ((uint32_t)(millis() - jobStartMs) > 25000) {
    if (scdHeld()) scdStart();
    endJob("Command timed out. Periodic measurement was restarted when possible.");
    return;
  }

  if (job == JOB_SCD_SAVE || job == JOB_SCD_FRC || job == JOB_SCD_TEST || job == JOB_SCD_FACTORY) {
    if (jobPhase == 0) {
      sensWrite(SCD_ADDR, 0x3F86);
      scd.running = false;
      jobWaitUntil = millis() + 500;
      jobPhase = 1;
      return;
    }
  }

  if (job == JOB_SCD_SAVE) {
    if (jobPhase == 1) {
      bool ok = true;
      uint16_t w = pOffWord;
      ok = sensWriteWords(SCD_ADDR, 0x241D, &w, 1) && ok;
      w = pAlt;
      ok = sensWriteWords(SCD_ADDR, 0x2427, &w, 1) && ok;
      w = pAsc ? 1 : 0;
      ok = sensWriteWords(SCD_ADDR, 0x2416, &w, 1) && ok;
      if (pHaveTarget) {
        w = pTarget;
        ok = sensWriteWords(SCD_ADDR, 0x243A, &w, 1) && ok;
      }
      jobSaveOk = ok;
      if (ok) {
        sensWrite(SCD_ADDR, 0x3615);
        copyMsg(busyMsg, sizeof busyMsg, "Writing SCD41 EEPROM");
        jobWaitUntil = millis() + 800;
        jobPhase = 2;
      } else {
        sensWrite(SCD_ADDR, 0x3646);
        jobWaitUntil = millis() + 30;
        jobPhase = 3;
      }
      return;
    }
    if (jobPhase == 2) {
      sensWrite(SCD_ADDR, 0x3646);
      jobWaitUntil = millis() + 30;
      jobPhase = 3;
      return;
    }
    if (jobPhase == 3) {
      scdReadConfig();
      if (jobSaveOk) {
        persist.scdLowPower = pLow ? 1 : 0;
        savePersist();
      }
      bool started = scdStart();
      if (!started) scd.online = false;
      bump(&scd.seq);
      if (!jobSaveOk) {
        endJob(started
                   ? "SCD41 rejected a setting. EEPROM was not updated. Measurement restarted."
                   : "SCD41 rejected a setting. EEPROM was not updated. Measurement did not restart.");
        return;
      }
      if (!started) {
        endJob("Settings were stored, but periodic measurement did not restart.");
        return;
      }
      char off[16];
      fmtFixed(off, sizeof off, scd.offsetC, 2);
      char msg[160];
      if (persist.scdLowPower && !scd.lowOn) {
        snprintf(msg, sizeof msg,
                 "Stored in SCD41 EEPROM. Low-power mode was rejected, so normal 5 s mode is running. Altitude %u m, offset %s C.",
                 scd.alt, off);
      } else {
        snprintf(msg, sizeof msg,
                 "Stored in SCD41 EEPROM. Altitude %u m, offset %s C, ASC %s.",
                 scd.alt, off, scd.asc ? "on" : "off");
      }
      endJob(msg);
      return;
    }
  }

  if (job == JOB_SCD_FRC) {
    if (jobPhase == 1) {
      uint16_t w = pPpm;
      if (!sensWriteWords(SCD_ADDR, 0x362F, &w, 1)) {
        scd.frcOk = 2;
        scd.frc = 0;
        jobPhase = 3;
        return;
      }
      copyMsg(busyMsg, sizeof busyMsg, "Forced recalibration running");
      jobWaitUntil = millis() + 400;
      jobPhase = 2;
      return;
    }
    if (jobPhase == 2) {
      uint16_t w = 0;
      if (!sensReadWords(SCD_ADDR, &w, 1) || w == 0xFFFF) {
        scd.frcOk = 2;
        scd.frc = 0;
      } else {
        scd.frcOk = 1;
        scd.frc = (int16_t)(w - 0x8000);
      }
      jobPhase = 3;
    }
    if (jobPhase == 3) {
      bool started = scdStart();
      char msg[160];
      if (scd.frcOk == 1) {
        snprintf(msg, sizeof msg, "FRC stored in the SCD41. Correction %d ppm.%s",
                 (int)scd.frc, started ? "" : " Measurement did not restart.");
      } else {
        snprintf(msg, sizeof msg,
                 "FRC failed. Keep the sensor in the reference air for at least 3 minutes, then try again.%s",
                 started ? "" : " Measurement did not restart.");
      }
      endJob(msg);
    }
    return;
  }

  if (job == JOB_SCD_TEST) {
    if (jobPhase == 1) {
      if (!sensWrite(SCD_ADDR, 0x3639)) {
        scd.stestOk = 2;
        scd.stest = 0xFFFF;
        jobPhase = 3;
        return;
      }
      copyMsg(busyMsg, sizeof busyMsg, "SCD41 self-test running, about 10 s. Other sensors keep measuring.");
      jobWaitUntil = millis() + 10000;
      jobPhase = 2;
      return;
    }
    if (jobPhase == 2) {
      uint16_t w = 0xFFFF;
      if (!sensReadWords(SCD_ADDR, &w, 1)) {
        scd.stestOk = 2;
        scd.stest = 0xFFFF;
      } else {
        scd.stest = w;
        scd.stestOk = (w == 0) ? 1 : 2;
      }
      jobPhase = 3;
    }
    if (jobPhase == 3) {
      bool started = scdStart();
      char msg[120];
      if (scd.stestOk == 1) {
        snprintf(msg, sizeof msg, "SCD41 self-test PASS.%s", started ? "" : " Measurement did not restart.");
      } else {
        snprintf(msg, sizeof msg, "SCD41 self-test FAIL (0x%04X).%s", scd.stest,
                 started ? "" : " Measurement did not restart.");
      }
      endJob(msg);
    }
    return;
  }

  if (job == JOB_SCD_FACTORY) {
    if (jobPhase == 1) {
      sensWrite(SCD_ADDR, 0x3632);
      copyMsg(busyMsg, sizeof busyMsg, "SCD41 factory reset");
      jobWaitUntil = millis() + 1200;
      jobPhase = 2;
      return;
    }
    if (jobPhase == 2) {
      sensWrite(SCD_ADDR, 0x3646);
      jobWaitUntil = millis() + 30;
      jobPhase = 3;
      return;
    }
    if (jobPhase == 3) {
      scdReadConfig();
      bump(&scd.seq);
      bool started = scdStart();
      endJob(started ? "Factory reset done. Offset, altitude, ASC and FRC are back to defaults."
                     : "Factory reset finished, but periodic measurement did not restart.");
    }
    return;
  }

  if (job == JOB_SHT_HEAT) {
    static const uint8_t cmd[3][2] = {{0x15, 0x1E}, {0x24, 0x2F}, {0x32, 0x39}};
    static const uint16_t waitMs[2] = {120, 1100};
    if (jobPhase == 0) {
      if (heatLeft == 0) {
        copyMsg(sht.heat, sizeof sht.heat, "cooling");
        copyMsg(busyMsg, sizeof busyMsg, "SHT45 cooling down");
        jobWaitUntil = millis() + 1500;
        jobPhase = 2;
        return;
      }
      uint8_t level = heatLevel;
      if (level > 2) level = 2;
      uint8_t dur = heatLong ? 1 : 0;
      Wire1.beginTransmission(sht.addr);
      Wire1.write(cmd[level][dur]);
      if (Wire1.endTransmission() != 0) {
        endJob("SHT45 heater did not acknowledge.");
        return;
      }
      snprintf(busyMsg, sizeof busyMsg, "SHT45 heater pulse %u/%u",
               (unsigned)(heatTotal - heatLeft + 1), (unsigned)heatTotal);
      snprintf(sht.heat, sizeof sht.heat, "pulse %u/%u",
               (unsigned)(heatTotal - heatLeft + 1), (unsigned)heatTotal);
      jobWaitUntil = millis() + waitMs[dur];
      jobPhase = 1;
      return;
    }
    if (jobPhase == 1) {
      uint16_t tt = 0, rt = 0;
      if (shtReadFrame(&tt, &rt)) {
        shtConvert(tt, rt, &sht.heatT, &sht.heatRh);
        sht.heated = true;
      }
      if (heatLeft) heatLeft--;
      jobPhase = 0;
      return;
    }
    if (jobPhase == 2) {
      uint16_t tt = 0, rt = 0;
      if (shtMeasure(&tt, &rt)) {
        sht.rawT = tt;
        sht.rawRh = rt;
        shtConvert(tt, rt, &sht.tc, &sht.rh);
        sht.recT = sht.tc;
        sht.recRh = sht.rh;
        sht.have = true;
        sht.lastMs = millis();
        noteOk(&sht.fail, &sht.online);
      }
      copyMsg(sht.heat, sizeof sht.heat, "done");
      char pulseT[16], pulseRh[16], recT[16], recRh[16], msg[140];
      fmtFixed(pulseT, sizeof pulseT, sht.heatT, 1);
      fmtFixed(pulseRh, sizeof pulseRh, sht.heatRh, 0);
      fmtFixed(recT, sizeof recT, sht.recT, 1);
      fmtFixed(recRh, sizeof recRh, sht.recRh, 0);
      snprintf(msg, sizeof msg, "Heater done. Pulse %s C / %s %%, recovery %s C / %s %%.",
               pulseT, pulseRh, recT, recRh);
      endJob(msg);
    }
  }
}

static bool qFind(const char *q, const char *key, const char **val) {
  size_t klen = strlen(key);
  const char *p = q ? q : "";
  while (*p) {
    if (strncmp(p, key, klen) == 0 && p[klen] == '=') {
      *val = p + klen + 1;
      return true;
    }
    const char *amp = strchr(p, '&');
    if (!amp) return false;
    p = amp + 1;
  }
  return false;
}

static bool qLong(const char *q, const char *key, long *out) {
  const char *v = 0;
  if (!qFind(q, key, &v)) return false;
  char *end = 0;
  long n = strtol(v, &end, 10);
  if (end == v) return false;
  *out = n;
  return true;
}

static bool qText(const char *q, const char *key, char *dst, size_t cap) {
  const char *v = 0;
  if (!dst || cap == 0) return false;
  dst[0] = 0;
  if (!qFind(q, key, &v)) return false;
  size_t n = 0;
  while (*v && *v != '&') {
    char c = *v++;
    if (c == '+') c = ' ';
    else if (c == '%' && v[0] && v[1]) {
      char h[3] = { v[0], v[1], 0 };
      char *end = 0;
      long b = strtol(h, &end, 16);
      if (end == h + 2) {
        c = (char)b;
        v += 2;
      }
    }
    if (n + 1 >= cap) return false;
    dst[n++] = c;
  }
  dst[n] = 0;
  return true;
}

static bool wifiCharOk(unsigned char c) {
  return c >= 32 && c <= 126 && c != ',' && c != '"' && c != '\\';
}

static void rescanBus() {
  scanI2c();
  if (!i2cPing(SCD_ADDR)) {
    scd.present = false;
    scd.online = false;
    scd.running = false;
  } else if (!scd.present || !scd.online) {
    scdInit();
  }
  if (!i2cPing(0x46) && !i2cPing(0x47)) {
    bmp.present = false;
    bmp.online = false;
  } else if (!bmp.present || !bmp.online) {
    bmpInit();
  }
  if (!i2cPing(0x44) && !i2cPing(0x45)) {
    sht.present = false;
    sht.online = false;
  } else if (!sht.present || !sht.online) {
    shtInit();
  }
  if (!i2cPing(SGP_ADDR)) {
    sgp.present = false;
    sgp.online = false;
  } else if (!sgp.present || !sgp.online) {
    sgpInit();
  }
  if (!i2cPing(SPS_ADDR)) {
    sps.present = false;
    sps.online = false;
  } else if (!sps.present || !sps.online) {
    spsInit();
  }
}

static void jCh(char c) {
  if (jsonN + 1 >= JSON_CAP) {
    jsonOver = true;
    return;
  }
  jsonBuf[jsonN++] = c;
}

static void jLit(const char *s) {
  while (s && *s) jCh(*s++);
}

static void jReset() {
  jsonN = 0;
  jsonOver = false;
  frameP = 0;
  frames[0].need = false;
  jCh('{');
}

static void jFinish() {
  jCh('}');
  if (jsonN < JSON_CAP) jsonBuf[jsonN] = 0;
  else {
    jsonOver = true;
    jsonBuf[JSON_CAP - 1] = 0;
  }
}

static void jKey(const char *k) {
  if (frames[frameP].need) jCh(',');
  jCh('"');
  jLit(k);
  jLit("\":");
}

static void jRaw(const char *v) {
  jLit(v);
  frames[frameP].need = true;
}

static void jInt(const char *k, long v) {
  jKey(k);
  char b[16];
  snprintf(b, sizeof b, "%ld", v);
  jRaw(b);
}

static void jBool(const char *k, bool v) {
  jKey(k);
  jRaw(v ? "true" : "false");
}

static void fmtFixed(char *dst, size_t n, float v, int dec) {
  if (!dst || n == 0) return;
  if (isnan(v) || isinf(v)) {
    snprintf(dst, n, "null");
    return;
  }
  bool neg = v < 0;
  float a = fabsf(v);
  uint32_t scale = 1;
  for (int i = 0; i < dec; i++) scale *= 10u;
  double scaled = (double)a * (double)scale + 0.5;
  if (scaled > 4000000000.0) scaled = 4000000000.0;
  uint32_t ip = (uint32_t)scaled;
  if (ip == 0) neg = false;
  uint32_t whole = dec <= 0 ? ip : ip / scale;
  uint32_t frac = dec <= 0 ? 0 : ip % scale;
  if (dec <= 0) snprintf(dst, n, "%s%lu", neg ? "-" : "", (unsigned long)whole);
  else snprintf(dst, n, "%s%lu.%0*lu", neg ? "-" : "", (unsigned long)whole, dec, (unsigned long)frac);
}

// from: 1 SHT45, 2 SCD41, 3 BMP581. Humidity exists only for 1 and 2.
static bool benchClimate(float *tc, float *rh, bool *haveRh, uint8_t *from) {
  if (sht.present && sht.have) {
    if (tc) *tc = sht.tc;
    if (rh) *rh = sht.rh;
    if (haveRh) *haveRh = true;
    if (from) *from = 1;
    return true;
  }
  if (scd.present && scd.have) {
    if (tc) *tc = scd.tc;
    if (rh) *rh = scd.rh;
    if (haveRh) *haveRh = true;
    if (from) *from = 2;
    return true;
  }
  if (bmp.present && bmp.have) {
    if (tc) *tc = bmp.tc;
    if (haveRh) *haveRh = false;
    if (from) *from = 3;
    return true;
  }
  return false;
}

static void jNum(const char *k, float v, int dec) {
  jKey(k);
  char b[24];
  fmtFixed(b, sizeof b, v, dec);
  jRaw(b);
}

static void jStr(const char *k, const char *v) {
  jKey(k);
  jCh('"');
  if (!v) v = "";
  for (const char *p = v; *p; p++) {
    unsigned char c = (unsigned char)*p;
    if (c < 32) continue;
    if (c == '"' || c == '\\') jCh('\\');
    jCh((char)c);
  }
  jCh('"');
  frames[frameP].need = true;
}

static void jNull(const char *k) {
  jKey(k);
  jRaw("null");
}

static void jKeyObj(const char *k) {
  if (frames[frameP].need) jCh(',');
  jCh('"');
  jLit(k);
  jLit("\":{");
  if (frameP < 6) frames[++frameP].need = false;
}

static void jEndObj() {
  jCh('}');
  if (frameP > 0) frameP--;
  frames[frameP].need = true;
}

static void jKeyArr(const char *k) {
  if (frames[frameP].need) jCh(',');
  jCh('"');
  jLit(k);
  jLit("\":[");
  if (frameP < 6) frames[++frameP].need = false;
}

static void jEndArr() {
  jCh(']');
  if (frameP > 0) frameP--;
  frames[frameP].need = true;
}

static void jItemRaw(const char *v) {
  if (frames[frameP].need) jCh(',');
  jLit(v);
  frames[frameP].need = true;
}

static void jItemNum(float v, int dec) {
  char b[24];
  fmtFixed(b, sizeof b, v, dec);
  jItemRaw(b);
}

static void jItemArr() {
  if (frames[frameP].need) jCh(',');
  jCh('[');
  if (frameP < 6) frames[++frameP].need = false;
}

static void buildLive() {
  jReset();
  jInt("ms", (long)millis());
  jStr("ip", ipText);
  jStr("busy", busyMsg);
  jStr("msg", lastMsg);
  jKeyObj("wifi");
  jInt("seq", wifiSeq);
  jInt("on", wifiStore.on ? 1 : 0);
  jInt("sta", netSta ? 1 : 0);
  jStr("ssid", wifiStore.ssid);
  jInt("hasPass", wifiStore.pass[0] ? 1 : 0);
  jStr("ap", AP_SSID);
  jEndObj();
  jKeyArr("i2c");
  for (uint8_t i = 0; i < i2cMapN; i++) {
    char b[8];
    snprintf(b, sizeof b, "%u", i2cMap[i]);
    jItemRaw(b);
  }
  jEndArr();

  jKeyObj("ref");
  jBool("on", refMark.on);
  if (refMark.on && refMark.hasCo2) {
    jNum("co2", refMark.co2, 0);
    jNum("maxCo2", refMark.maxCo2, 0);
    if (scd.have) jNum("dco2", (float)scd.co2 - refMark.co2, 0);
    else jNull("dco2");
  }
  if (refMark.on && refMark.hasVoc) {
    jNum("voc", refMark.voc, 0);
    jNum("maxVoc", refMark.maxVoc, 0);
    if (sgp.have && sgp.condLeft == 0) jNum("dvoc", (float)sgp.voc - refMark.voc, 0);
    else jNull("dvoc");
  }
  if (refMark.on && refMark.hasNox) {
    jNum("nox", refMark.nox, 0);
    jNum("maxNox", refMark.maxNox, 0);
    if (sgp.haveNox) jNum("dnox", (float)sgp.nox - refMark.nox, 0);
    else jNull("dnox");
  }
  if (refMark.on && refMark.hasPm) {
    jNum("pm", refMark.pm, 2);
    if (sps.have) jNum("dpm", sps.smooth[1] - refMark.pm, 2);
    else jNull("dpm");
  }
  if (refMark.on && refMark.hasP) {
    jNum("p", refMark.pPa, 0);
    if (bmp.have) jNum("dp", bmp.pPa - refMark.pPa, 0);
    else jNull("dp");
  }
  float cT = 0, cRh = 0;
  bool cHaveRh = false;
  uint8_t cFrom = 0;
  bool cOk = benchClimate(&cT, &cRh, &cHaveRh, &cFrom);
  if (refMark.on && refMark.hasT) {
    jNum("t", refMark.tC, 1);
    if (cOk && cFrom == refMark.tFrom) jNum("dt", cT - refMark.tC, 1);
    else jNull("dt");
  }
  if (refMark.on && refMark.hasRh) {
    jNum("rh", refMark.rh, 1);
    if (cOk && cHaveRh && cFrom == refMark.rhFrom) jNum("drh", cRh - refMark.rh, 1);
    else jNull("drh");
  }
  jEndObj();

  if (!scd.present) jNull("scd");
  else {
    jKeyObj("scd");
    jInt("seq", scd.seq);
    jBool("online", scd.online);
    jBool("run", scd.running);
    jBool("is41", scd.is41);
    jBool("asc", scd.asc);
    jBool("press", scd.usingPressure);
    jInt("lp", persist.scdLowPower ? 1 : 0);
    jInt("lowOn", scd.lowOn ? 1 : 0);
    jInt("alt", scd.alt);
    jNum("off", scd.offsetC, 2);
    jInt("asct", scd.ascTarget);
    jInt("hpa", scd.pushedHpa);
    jInt("frc", scd.frc);
    jInt("frcOk", scd.frcOk);
    jInt("stest", scd.stest);
    jInt("stestOk", scd.stestOk);
    jStr("sn", scd.sn);
    jInt("samples", scd.samples);
    jInt("err", scd.err);
    jInt("dr", scd.readyWord);
    if (scd.have) {
      jInt("co2", scd.co2);
      jNum("tc", scd.tc, 2);
      jNum("rh", scd.rh, 2);
      jNum("age", (millis() - scd.lastMs) / 1000.0f, 1);
      jInt("tw", scd.rawT);
      jInt("rw", scd.rawRh);
    } else {
      jNull("co2");
      jNull("tc");
      jNull("rh");
      jNull("age");
      jNull("tw");
      jNull("rw");
    }
    jEndObj();
  }

  if (!bmp.present) jNull("bmp");
  else {
    const char *src = "—";
    float liveT = bmp.tc;
    chooseTemp(&liveT, &src);
    copyMsg(bmp.tsrc, sizeof bmp.tsrc, src);
    jKeyObj("bmp");
    jInt("seq", bmp.seq);
    jBool("online", bmp.online);
    jInt("addr", bmp.addr);
    jInt("osrp", persist.bmpOsrP);
    jInt("osrt", persist.bmpOsrT);
    jInt("odr", persist.bmpOdr);
    jInt("iirp", persist.bmpIirP);
    jInt("iirt", persist.bmpIirT);
    jInt("mode", persist.bmpMode);
    jInt("effp", bmp.effP);
    jInt("efft", bmp.effT);
    jBool("odrok", bmp.odrOk);
    jInt("chip", bmp.chip);
    jInt("rev", bmp.rev);
    jInt("cst", bmp.chipSt);
    jInt("ist", bmp.intSt);
    jInt("st", bmp.statusReg);
    jInt("dsp", bmp.dspReg);
    jInt("iir", bmp.iirReg);
    jInt("rawt", (long)bmp.rawT);
    jInt("rawp", (long)bmp.rawP);
    jStr("warn", bmp.warn);
    jStr("tsrc", bmp.tsrc);
    jInt("err", bmp.err);
    jInt("n", pointN);
    if (bmp.have) {
      jNum("p", bmp.pPa, 1);
      jNum("hpa", bmp.pPa / 100.0f, 3);
      jNum("tc", bmp.tc, 2);
      jNum("age", (millis() - bmp.lastMs) / 1000.0f, 1);
    } else {
      jNull("p");
      jNull("hpa");
      jNull("tc");
      jNull("age");
    }
    if (bmp.have && pointN > 0) {
      float d = 0;
      if (heightDelta(points[pointN - 1].pPa, points[pointN - 1].tC, bmp.pPa, liveT, &d)) jNum("liveDp", d, 3);
      else jNull("liveDp");
      if (heightDelta(points[0].pPa, points[0].tC, bmp.pPa, liveT, &d)) jNum("liveDs", d, 3);
      else jNull("liveDs");
    } else {
      jNull("liveDp");
      jNull("liveDs");
    }
    jKeyArr("pts");
    for (uint8_t i = 0; i < pointN; i++) {
      if (jsonN + 48 >= JSON_CAP) break;
      float dp = 0, ds = 0;
      bool okp = i > 0 && heightDelta(points[i - 1].pPa, points[i - 1].tC, points[i].pPa, points[i].tC, &dp);
      bool oks = i > 0 && heightDelta(points[0].pPa, points[0].tC, points[i].pPa, points[i].tC, &ds);
      jItemArr();
      jItemNum(points[i].pPa / 100.0f, 3);
      jItemNum(points[i].tC, 2);
      jItemNum(okp ? dp : 0, 3);
      jItemNum(oks ? ds : 0, 3);
      jEndArr();
    }
    jEndArr();
    jEndObj();
  }

  if (!sht.present) jNull("sht");
  else {
    jKeyObj("sht");
    jInt("seq", sht.seq);
    jBool("online", sht.online);
    jInt("addr", sht.addr);
    jStr("sn", sht.sn);
    jInt("prec", persist.shtPrec);
    jStr("heat", sht.heat);
    jBool("heated", sht.heated);
    jInt("err", sht.err);
    if (sht.have) {
      jNum("tc", sht.tc, 2);
      jNum("rh", sht.rh, 2);
      jInt("tt", sht.rawT);
      jInt("rt", sht.rawRh);
      jNum("age", (millis() - sht.lastMs) / 1000.0f, 1);
    } else {
      jNull("tc");
      jNull("rh");
      jNull("tt");
      jNull("rt");
      jNull("age");
    }
    if (sht.heated) {
      jNum("ht", sht.heatT, 2);
      jNum("hrh", sht.heatRh, 1);
      jNum("recT", sht.recT, 2);
      jNum("recRh", sht.recRh, 1);
    } else {
      jNull("ht");
      jNull("hrh");
      jNull("recT");
      jNull("recRh");
    }
    jEndObj();
  }

  if (!sgp.present) jNull("sgp");
  else {
    jKeyObj("sgp");
    jInt("seq", sgp.seq);
    jBool("online", sgp.online);
    jStr("sn", sgp.sn);
    jInt("cond", sgp.condLeft);
    jInt("comp", persist.sgpComp);
    jStr("src", sgp.src[0] ? sgp.src : "fixed");
    jNum("mt", persist.manT / 100.0f, 2);
    jNum("mr", persist.manRh / 100.0f, 2);
    jInt("vo", persist.vocOffset);
    jInt("vlo", persist.vocLearnOff);
    jInt("vlg", persist.vocLearnGain);
    jInt("vg", persist.vocGate);
    jInt("vs", persist.vocStd);
    jInt("vf", persist.vocGain);
    jInt("no", persist.noxOffset);
    jInt("nlo", persist.noxLearnOff);
    jInt("nlg", persist.noxLearnGain);
    jInt("ng", persist.noxGate);
    jInt("ns", persist.noxStd);
    jInt("nf", persist.noxGain);
    jInt("test", sgp.test);
    jInt("testOk", sgp.testOk);
    jInt("err", sgp.err);
    jNum("upV", vocAlg.mUptime, 0);
    jNum("upN", noxAlg.mUptime, 0);
    if (sgp.have) {
      jInt("voc", sgp.voc);
      jInt("vi", sgp.vi);
      jNum("tc", sgp.tc, 2);
      jNum("rh", sgp.rh, 1);
      jInt("tck", sgp.tck);
      jInt("rck", sgp.rck);
      jNum("age", (millis() - sgp.lastMs) / 1000.0f, 1);
    } else {
      jNull("voc");
      jNull("vi");
      jNull("tc");
      jNull("rh");
      jNull("tck");
      jNull("rck");
      jNull("age");
    }
    if (sgp.haveNox) {
      jInt("nox", sgp.nox);
      jInt("ni", sgp.ni);
    } else {
      jNull("nox");
      jNull("ni");
    }
    jEndObj();
  }

  if (!sps.present) jNull("sps");
  else {
    jKeyObj("sps");
    jInt("seq", sps.seq);
    jBool("online", sps.online);
    jStr("sn", sps.sn);
    jStr("fw", sps.fw);
    jInt("ready", sps.ready);
    jInt("status", (long)sps.status);
    jInt("fan", (sps.status & (1ul << 4)) ? 1 : 0);
    jInt("laser", (sps.status & (1ul << 5)) ? 1 : 0);
    jInt("spd", (sps.status & (1ul << 21)) ? 1 : 0);
    jInt("clean", (long)sps.cleanSec);
    jInt("smooth", persist.spsSmooth);
    jBool("cleaning", sps.cleanUntil && (int32_t)(millis() - sps.cleanUntil) < 0);
    jInt("err", sps.err);
    if (sps.have) {
      jNum("age", (millis() - sps.lastMs) / 1000.0f, 1);
      jNum("tps", sps.smooth[9], 3);
      jNum("rtps", sps.raw[9], 3);
      jKeyArr("mc");
      for (int i = 0; i < 4; i++) jItemNum(sps.smooth[i], 2);
      jEndArr();
      jKeyArr("nc");
      for (int i = 0; i < 5; i++) jItemNum(sps.smooth[4 + i], 2);
      jEndArr();
      jKeyArr("rmc");
      for (int i = 0; i < 4; i++) jItemNum(sps.raw[i], 2);
      jEndArr();
      jKeyArr("rnc");
      for (int i = 0; i < 5; i++) jItemNum(sps.raw[4 + i], 2);
      jEndArr();
    } else {
      jNull("age");
      jNull("tps");
      jNull("rtps");
      jNull("mc");
      jNull("nc");
      jNull("rmc");
      jNull("rnc");
    }
    jEndObj();
  }
  jKeyObj("led");
  jInt("seq", ledSeq);
  jInt("mask", persist.reserved[0] & LED_ALL);
  jInt("delta", persist.reserved[1]);
  jEndObj();
  jFinish();
}

static void buildAction(bool ok, const char *msg) {
  jReset();
  jBool("ok", ok);
  jStr("msg", msg ? msg : "");
  jFinish();
  if (msg && msg[0]) copyMsg(lastMsg, sizeof lastMsg, msg);
}

static bool writeAll(WiFiClient &client, const uint8_t *data, size_t len) {
  size_t off = 0;
  int stalls = 0;
  while (off < len) {
    size_t n = len - off;
    if (n > 256) n = 256;
    size_t w = client.write(data + off, n);
    if (w == 0) {
      if (++stalls > 40) return false;
      delay(2);
      continue;
    }
    stalls = 0;
    off += w;
  }
  return true;
}

static void sendBody(WiFiClient &client, const char *type, const uint8_t *data, size_t len) {
  char head[160];
  int h = snprintf(head, sizeof head,
                   "HTTP/1.1 200 OK\r\nContent-Type: %s\r\nConnection: close\r\nCache-Control: no-store\r\nContent-Length: %lu\r\n\r\n",
                   type, (unsigned long)len);
  if (h > 0) writeAll(client, (const uint8_t *)head, (size_t)h);
  writeAll(client, data, len);
  client.flush();
}

static void sendJson(WiFiClient &client) {
  if (jsonOver) {
    const char *err = "{\"ok\":false,\"msg\":\"Response too large\"}";
    sendBody(client, "application/json", (const uint8_t *)err, strlen(err));
    return;
  }
  sendBody(client, "application/json", (const uint8_t *)jsonBuf, jsonN);
}

static void sendPlain(WiFiClient &client, int code, const char *status, const char *body) {
  char head[120];
  int h = snprintf(head, sizeof head,
                   "HTTP/1.1 %d %s\r\nContent-Type: text/plain\r\nConnection: close\r\nContent-Length: %u\r\n\r\n",
                   code, status, (unsigned)strlen(body));
  if (h > 0) writeAll(client, (const uint8_t *)head, (size_t)h);
  writeAll(client, (const uint8_t *)body, strlen(body));
  client.flush();
}

static void markRef() {
  memset(&refMark, 0, sizeof refMark);
  refMark.on = true;
  if (scd.have) {
    refMark.hasCo2 = true;
    refMark.co2 = scd.co2;
    refMark.maxCo2 = scd.co2;
  }
  if (sgp.have && sgp.condLeft == 0) {
    refMark.hasVoc = true;
    refMark.voc = sgp.voc;
    refMark.maxVoc = sgp.voc;
    if (sgp.haveNox) {
      refMark.hasNox = true;
      refMark.nox = sgp.nox;
      refMark.maxNox = sgp.nox;
    }
  }
  if (sps.have) {
    refMark.hasPm = true;
    refMark.pm = sps.smooth[1];
  }
  if (bmp.have) {
    refMark.hasP = true;
    refMark.pPa = bmp.pPa;
  }
  float tc = 0, rh = 0;
  bool haveRh = false;
  uint8_t from = 0;
  if (benchClimate(&tc, &rh, &haveRh, &from)) {
    refMark.hasT = true;
    refMark.tC = tc;
    refMark.tFrom = from;
    if (haveRh) {
      refMark.hasRh = true;
      refMark.rh = rh;
      refMark.rhFrom = from;
    }
  }
}

static bool spsSetClean(uint32_t seconds) {
  sensWrite(SPS_ADDR, 0x0104);
  delay(20);
  uint16_t w[2];
  w[0] = (uint16_t)(seconds >> 16);
  w[1] = (uint16_t)(seconds & 0xFFFF);
  bool ok = sensWriteWords(SPS_ADDR, 0x8004, w, 2);
  delay(20);
  uint8_t iv[4];
  if (spsCmdRead(0x8004, iv, 4, 5)) sps.cleanSec = beU32(iv);
  if (!spsStartMeas()) ok = false;
  spsPollAt = millis() + 1000;
  return ok;
}

static void handlePath(WiFiClient &client, const char *path, const char *q) {
  long v = 0;
  if (strcmp(path, "/") == 0) {
    sendBody(client, "text/html; charset=utf-8", (const uint8_t *)INDEX_HTML, INDEX_HTML_LEN);
    return;
  }
  if (strcmp(path, "/live") == 0) {
    buildLive();
    sendJson(client);
    return;
  }
  if (strcmp(path, "/favicon.ico") == 0) {
    sendPlain(client, 404, "Not Found", "no icon");
    return;
  }
  if (job != JOB_NONE && strcmp(path, "/live") != 0) {
    buildAction(false, "Busy. Wait for the current command to finish.");
    sendJson(client);
    return;
  }

  if (strcmp(path, "/wifi/forget") == 0) {
    memset(&wifiStore, 0, sizeof wifiStore);
    saveWifi();
    bump(&wifiSeq);
    wifiApply = 2;
    buildAction(true, "House Wi-Fi forgotten. The access point AQC-Bench is coming back.");
    sendJson(client);
    return;
  }
  if (strcmp(path, "/wifi/save") == 0) {
    long on = 0;
    char ssid[40];
    char pass[80];
    if (!qLong(q, "on", &on) || !qText(q, "ssid", ssid, sizeof ssid) || !qText(q, "pass", pass, sizeof pass)) {
      buildAction(false, "Missing Wi-Fi settings.");
      sendJson(client);
      return;
    }
    if (on != 0 && on != 1) {
      buildAction(false, "Unknown Wi-Fi mode.");
      sendJson(client);
      return;
    }
    if (strlen(ssid) > 32) {
      buildAction(false, "SSID is longer than 32 characters.");
      sendJson(client);
      return;
    }
    for (const char *p = ssid; *p; p++) {
      if (!wifiCharOk((unsigned char)*p)) {
        buildAction(false, "SSID uses a character the Uno R4 Wi-Fi bridge cannot send.");
        sendJson(client);
        return;
      }
    }
    for (const char *p = pass; *p; p++) {
      if (!wifiCharOk((unsigned char)*p)) {
        buildAction(false, "Password cannot contain a comma, quote or backslash on this board.");
        sendJson(client);
        return;
      }
    }
    if (pass[0] && (strlen(pass) < 8 || strlen(pass) > 63)) {
      buildAction(false, "Password must be 8 to 63 characters.");
      sendJson(client);
      return;
    }
    if (on && !ssid[0]) {
      buildAction(false, "SSID is required to join the house network.");
      sendJson(client);
      return;
    }
    if (on && !pass[0] && (strcmp(ssid, wifiStore.ssid) != 0 || !wifiStore.pass[0])) {
      buildAction(false, "Password is required. Leave it blank only to keep the saved one.");
      sendJson(client);
      return;
    }
    bool keepPass = !pass[0];
    char kept[64];
    copyMsg(kept, sizeof kept, wifiStore.pass);
    memset(&wifiStore, 0, sizeof wifiStore);
    wifiStore.on = (uint8_t)on;
    copyMsg(wifiStore.ssid, sizeof wifiStore.ssid, ssid);
    if (keepPass) copyMsg(wifiStore.pass, sizeof wifiStore.pass, kept);
    else copyMsg(wifiStore.pass, sizeof wifiStore.pass, pass);
    saveWifi();
    bump(&wifiSeq);
    wifiApply = on ? 1 : 2;
    buildAction(true, on
      ? "Joining the house network. This access point will drop. If the join fails, AQC-Bench returns."
      : "House network off. The access point AQC-Bench is coming back.");
    sendJson(client);
    return;
  }
  if (strcmp(path, "/rescan") == 0) {
    rescanBus();
    char msg[80];
    snprintf(msg, sizeof msg, "Scan done. %u device%s on I2C.", i2cMapN, i2cMapN == 1 ? "" : "s");
    buildAction(true, msg);
    sendJson(client);
    return;
  }
  if (strcmp(path, "/ref/mark") == 0) {
    markRef();
    buildAction(true, "Reference stored. Deltas are against this air.");
    sendJson(client);
    return;
  }
  if (strcmp(path, "/ref/clear") == 0) {
    memset(&refMark, 0, sizeof refMark);
    buildAction(true, "Reference cleared.");
    sendJson(client);
    return;
  }
  if (strcmp(path, "/led/save") == 0) {
    long co2, voc, nox, pm, p, th, delta;
    if (!qLong(q, "co2", &co2) || !qLong(q, "voc", &voc) || !qLong(q, "nox", &nox) ||
        !qLong(q, "pm", &pm) || !qLong(q, "p", &p) || !qLong(q, "th", &th) || !qLong(q, "delta", &delta)) {
      buildAction(false, "Missing LED settings.");
      sendJson(client);
      return;
    }
    if (delta < 0 || delta > LED_FIX_RH_ABS) {
      buildAction(false, "Unknown LED mode.");
      sendJson(client);
      return;
    }
    uint8_t mask = 0;
    if (co2) mask |= LED_CO2;
    if (voc) mask |= LED_VOC;
    if (nox) mask |= LED_NOX;
    if (pm) mask |= LED_PM;
    if (p) mask |= LED_P;
    if (th) mask |= LED_TH;
    persist.reserved[0] = mask;
    persist.reserved[1] = (uint8_t)delta;
    persist.reserved[2] = LED_CFG;
    savePersist();
    bump(&ledSeq);
    ledForce = true;
    ledSnap[0] = 0;
    const char *msg = "LED fields stored on the Uno.";
    if (delta == LED_FIX_VOC) msg = "LED shows the VOC delta only.";
    else if (delta == LED_FIX_CO2) msg = "LED shows the CO2 delta only.";
    else if (delta == LED_FIX_NOX) msg = "LED shows the NOx delta only.";
    else if (delta == LED_FIX_PM) msg = "LED shows the PM2.5 delta only.";
    else if (delta == LED_FIX_P) msg = "LED shows the pressure delta only.";
    else if (delta == LED_FIX_T) msg = "LED shows the temperature delta only.";
    else if (delta == LED_FIX_RH) msg = "LED shows the humidity delta only.";
    else if (delta == LED_FIX_HS) msg = "LED shows the height versus the start.";
    else if (delta == LED_FIX_HP) msg = "LED shows the height versus the previous point.";
    else if (delta == LED_FIX_CO2_ABS) msg = "LED shows CO2 only.";
    else if (delta == LED_FIX_VOC_ABS) msg = "LED shows the VOC raw value only.";
    else if (delta == LED_FIX_NOX_ABS) msg = "LED shows the NOx raw value only.";
    else if (delta == LED_FIX_PM_ABS) msg = "LED shows PM2.5 only.";
    else if (delta == LED_FIX_P_ABS) msg = "LED shows the pressure only.";
    else if (delta == LED_FIX_T_ABS) msg = "LED shows the temperature only.";
    else if (delta == LED_FIX_RH_ABS) msg = "LED shows the humidity only.";
    buildAction(true, msg);
    sendJson(client);
    return;
  }

  if (strcmp(path, "/scd/save") == 0) {
    if (!scd.present) {
      buildAction(false, "SCD41 is not connected.");
      sendJson(client);
      return;
    }
    long alt, offc, asc, target, lp;
    if (!qLong(q, "alt", &alt) || !qLong(q, "offc", &offc) || !qLong(q, "asc", &asc) || !qLong(q, "lp", &lp)) {
      buildAction(false, "Missing SCD41 settings.");
      sendJson(client);
      return;
    }
    if (alt < 0 || alt > 3000 || offc < 0 || offc > 2000 || (asc != 0 && asc != 1) || (lp != 0 && lp != 1)) {
      buildAction(false, "SCD41 setting out of range. Altitude 0-3000 m, offset 0-20 C.");
      sendJson(client);
      return;
    }
    pAlt = (uint16_t)alt;
    pOffWord = (uint16_t)((float)offc / 100.0f * 65536.0f / 175.0f + 0.5f);
    pAsc = (uint8_t)asc;
    pLow = (uint8_t)lp;
    pHaveTarget = 0;
    if (scd.is41 && qLong(q, "target", &target)) {
      if (target < 400 || target > 2000) {
        buildAction(false, "ASC target must be 400-2000 ppm.");
        sendJson(client);
        return;
      }
      pTarget = (uint16_t)target;
      pHaveTarget = 1;
    }
    if (!beginJob(JOB_SCD_SAVE, "Stopping SCD41 to store settings")) {
      buildAction(false, "Busy.");
      sendJson(client);
      return;
    }
    buildAction(true, "Saving SCD41 settings.");
    sendJson(client);
    return;
  }
  if (strcmp(path, "/scd/frc") == 0) {
    if (!scd.present) {
      buildAction(false, "SCD41 is not connected.");
      sendJson(client);
      return;
    }
    if (!qLong(q, "ppm", &v) || v < 400 || v > 2000) {
      buildAction(false, "FRC reference must be 400-2000 ppm.");
      sendJson(client);
      return;
    }
    pPpm = (uint16_t)v;
    beginJob(JOB_SCD_FRC, "Starting forced recalibration");
    buildAction(true, "Forced recalibration started.");
    sendJson(client);
    return;
  }
  if (strcmp(path, "/scd/test") == 0) {
    if (!scd.present) {
      buildAction(false, "SCD41 is not connected.");
      sendJson(client);
      return;
    }
    beginJob(JOB_SCD_TEST, "Starting SCD41 self-test");
    buildAction(true, "Self-test started. CO2 pauses for about 10 seconds.");
    sendJson(client);
    return;
  }
  if (strcmp(path, "/scd/factory") == 0) {
    if (!scd.present) {
      buildAction(false, "SCD41 is not connected.");
      sendJson(client);
      return;
    }
    if (!qLong(q, "confirm", &v) || v != 1) {
      buildAction(false, "Factory reset was not confirmed.");
      sendJson(client);
      return;
    }
    beginJob(JOB_SCD_FACTORY, "Starting SCD41 factory reset");
    buildAction(true, "Factory reset started.");
    sendJson(client);
    return;
  }

  if (strcmp(path, "/bmp/save") == 0) {
    if (!bmp.present) {
      buildAction(false, "BMP581 is not connected.");
      sendJson(client);
      return;
    }
    long osrp, osrt, odr, iirp, iirt, mode;
    if (!qLong(q, "osrp", &osrp) || !qLong(q, "osrt", &osrt) || !qLong(q, "odr", &odr) ||
        !qLong(q, "iirp", &iirp) || !qLong(q, "iirt", &iirt) || !qLong(q, "mode", &mode)) {
      buildAction(false, "Missing BMP581 settings.");
      sendJson(client);
      return;
    }
    if (osrp < 0 || osrp > 7 || osrt < 0 || osrt > 7 || odr < 0 || odr > 31 ||
        iirp < 0 || iirp > 7 || iirt < 0 || iirt > 7 || (mode != 1 && mode != 3)) {
      buildAction(false, "BMP581 setting out of range.");
      sendJson(client);
      return;
    }
    persist.bmpOsrP = (uint8_t)osrp;
    persist.bmpOsrT = (uint8_t)osrt;
    persist.bmpOdr = (uint8_t)odr;
    persist.bmpIirP = (uint8_t)iirp;
    persist.bmpIirT = (uint8_t)iirt;
    persist.bmpMode = (uint8_t)mode;
    bool ok = bmpApply();
    bmpReadMeta();
    savePersist();
    bump(&bmp.seq);
    buildAction(ok, ok ? "BMP581 settings applied and stored on the Uno."
                       : "Settings were stored, but the sensor did not accept them.");
    sendJson(client);
    return;
  }
  if (strcmp(path, "/bmp/point") == 0) {
    if (!bmp.have) {
      buildAction(false, "No BMP581 pressure yet.");
      sendJson(client);
      return;
    }
    if (pointN >= MAX_POINTS) {
      buildAction(false, "Point list is full (30). Undo or clear it.");
      sendJson(client);
      return;
    }
    float t = bmp.tc;
    const char *src = "BMP581";
    chooseTemp(&t, &src);
    points[pointN].pPa = bmp.pPa;
    points[pointN].tC = t;
    pointN++;
    char msg[64];
    snprintf(msg, sizeof msg, "Point %u stored.", pointN);
    buildAction(true, msg);
    sendJson(client);
    return;
  }
  if (strcmp(path, "/bmp/undo") == 0) {
    if (pointN == 0) {
      buildAction(false, "No point to undo.");
      sendJson(client);
      return;
    }
    pointN--;
    buildAction(true, "Last point removed.");
    sendJson(client);
    return;
  }
  if (strcmp(path, "/bmp/clear") == 0) {
    pointN = 0;
    buildAction(true, "Height points cleared.");
    sendJson(client);
    return;
  }

  if (strcmp(path, "/sht/save") == 0) {
    if (!sht.present) {
      buildAction(false, "SHT45 is not connected.");
      sendJson(client);
      return;
    }
    if (!qLong(q, "prec", &v) || v < 0 || v > 2) {
      buildAction(false, "Precision must be low, medium or high.");
      sendJson(client);
      return;
    }
    persist.shtPrec = (uint8_t)v;
    savePersist();
    bump(&sht.seq);
    buildAction(true, "SHT45 precision stored on the Uno.");
    sendJson(client);
    return;
  }
  if (strcmp(path, "/sht/heat") == 0) {
    if (!sht.present || !sht.online) {
      buildAction(false, "SHT45 is not responding.");
      sendJson(client);
      return;
    }
    long level, dur, n;
    if (!qLong(q, "level", &level) || !qLong(q, "dur", &dur) || !qLong(q, "n", &n)) {
      buildAction(false, "Missing heater settings.");
      sendJson(client);
      return;
    }
    if (level < 0 || level > 2 || (dur != 0 && dur != 1) || n < 1 || n > 5) {
      buildAction(false, "Heater settings out of range.");
      sendJson(client);
      return;
    }
    heatLevel = (uint8_t)level;
    heatLong = (uint8_t)dur;
    heatLeft = (uint8_t)n;
    heatTotal = (uint8_t)n;
    beginJob(JOB_SHT_HEAT, "Starting SHT45 heater");
    buildAction(true, "Heater started.");
    sendJson(client);
    return;
  }

  if (strcmp(path, "/sgp/save") == 0 || strcmp(path, "/sgp/preset") == 0) {
    if (strcmp(path, "/sgp/preset") == 0) {
      long p = 0;
      if (!qLong(q, "p", &p) || (p != 0 && p != 1)) {
        buildAction(false, "Unknown preset.");
        sendJson(client);
        return;
      }
      bool slow = p == 1;
      persist.vocOffset = 100;
      persist.vocLearnOff = slow ? 1000 : 12;
      persist.vocLearnGain = slow ? 1000 : 12;
      persist.vocGate = 180;
      persist.vocStd = 50;
      persist.vocGain = 230;
      persist.noxOffset = 1;
      persist.noxLearnOff = slow ? 1000 : 12;
      persist.noxLearnGain = slow ? 1000 : 12;
      persist.noxGate = 720;
      persist.noxStd = 50;
      persist.noxGain = 230;
    } else {
      long comp, mt, mrh;
      long vo, vlo, vlg, vg, vs, vf, no, nlo, nlg, ng, ns, nf;
      if (!qLong(q, "comp", &comp) || !qLong(q, "mt", &mt) || !qLong(q, "mrh", &mrh) ||
          !qLong(q, "vo", &vo) || !qLong(q, "vlo", &vlo) || !qLong(q, "vlg", &vlg) ||
          !qLong(q, "vg", &vg) || !qLong(q, "vs", &vs) || !qLong(q, "vf", &vf) ||
          !qLong(q, "no", &no) || !qLong(q, "nlo", &nlo) || !qLong(q, "nlg", &nlg) ||
          !qLong(q, "ng", &ng) || !qLong(q, "ns", &ns) || !qLong(q, "nf", &nf)) {
        buildAction(false, "Missing SGP41 settings.");
        sendJson(client);
        return;
      }
      if (comp < 0 || comp > 2) {
        buildAction(false, "Unknown compensation source.");
        sendJson(client);
        return;
      }
      persist.sgpComp = (uint8_t)comp;
      persist.manT = (int16_t)clampi((int)mt, -2000, 6000);
      persist.manRh = (uint16_t)clampi((int)mrh, 0, 10000);
      persist.vocOffset = (int16_t)clampi((int)vo, 1, 250);
      persist.vocLearnOff = (int16_t)clampi((int)vlo, 1, 1000);
      persist.vocLearnGain = (int16_t)clampi((int)vlg, 1, 1000);
      persist.vocGate = (int16_t)clampi((int)vg, 0, 3000);
      persist.vocStd = (int16_t)clampi((int)vs, 10, 5000);
      persist.vocGain = (int16_t)clampi((int)vf, 1, 1000);
      persist.noxOffset = (int16_t)clampi((int)no, 1, 250);
      persist.noxLearnOff = (int16_t)clampi((int)nlo, 1, 1000);
      persist.noxLearnGain = (int16_t)clampi((int)nlg, 1, 1000);
      persist.noxGate = (int16_t)clampi((int)ng, 0, 3000);
      persist.noxStd = (int16_t)clampi((int)ns, 10, 5000);
      persist.noxGain = (int16_t)clampi((int)nf, 1, 1000);
    }
    sanitizePersist();
    applyTuning();
    GasIndexAlgorithm_reset(&vocAlg);
    GasIndexAlgorithm_reset(&noxAlg);
    savePersist();
    bump(&sgp.seq);
    buildAction(true, strcmp(path, "/sgp/preset") == 0
                          ? "SGP41 preset stored. The index algorithm was restarted."
                          : "SGP41 settings stored. The index algorithm was restarted.");
    sendJson(client);
    return;
  }
  if (strcmp(path, "/sgp/reset") == 0) {
    GasIndexAlgorithm_reset(&vocAlg);
    GasIndexAlgorithm_reset(&noxAlg);
    buildAction(true, "Gas index restarted. SRAW is unchanged.");
    sendJson(client);
    return;
  }
  if (strcmp(path, "/sgp/test") == 0) {
    if (!sgp.present) {
      buildAction(false, "SGP41 is not connected.");
      sendJson(client);
      return;
    }
    if (sgp.condLeft > 0) {
      buildAction(false, "Wait until SGP41 conditioning finishes.");
      sendJson(client);
      return;
    }
    if (!sensWrite(SGP_ADDR, 0x280E)) {
      buildAction(false, "SGP41 self-test did not start.");
      sendJson(client);
      return;
    }
    delay(320);
    uint16_t w = 0;
    if (!sensReadWords(SGP_ADDR, &w, 1)) {
      sgp.testOk = 2;
      buildAction(false, "SGP41 self-test returned no result.");
    } else {
      sgp.test = w;
      sgp.testOk = ((w & 0x000F) == 0) ? 1 : 2;
      char msg[80];
      snprintf(msg, sizeof msg, "SGP41 self-test %s (0x%04X).", sgp.testOk == 1 ? "PASS" : "FAIL", w);
      buildAction(sgp.testOk == 1, msg);
    }
    sgpPollAt = millis() + 1000;
    sendJson(client);
    return;
  }

  if (strcmp(path, "/sps/save") == 0) {
    if (!sps.present) {
      buildAction(false, "SPS30 is not connected.");
      sendJson(client);
      return;
    }
    long hours, smooth;
    if (!qLong(q, "hours", &hours) || !qLong(q, "smooth", &smooth)) {
      buildAction(false, "Missing SPS30 settings.");
      sendJson(client);
      return;
    }
    if (hours < 0 || hours > 2160 || smooth < 1 || smooth > 16) {
      buildAction(false, "SPS30 setting out of range.");
      sendJson(client);
      return;
    }
    persist.spsSmooth = (uint8_t)smooth;
    savePersist();
    uint32_t sec = (uint32_t)hours * 3600ul;
    bool wrote = true;
    if (sec != sps.cleanSec) wrote = spsSetClean(sec);
    bump(&sps.seq);
    if (!wrote) buildAction(false, "Smoothing was stored. The fan interval was not accepted.");
    else if (sps.cleanSec != sec) {
      buildAction(true, "Interval written. This firmware shows the new value after the next restart; smoothing is active now.");
    } else buildAction(true, "SPS30 settings stored.");
    sendJson(client);
    return;
  }
  if (strcmp(path, "/sps/clean") == 0) {
    if (!sps.present) {
      buildAction(false, "SPS30 is not connected.");
      sendJson(client);
      return;
    }
    if (!sensWrite(SPS_ADDR, 0x5607)) {
      buildAction(false, "Fan cleaning was rejected.");
      sendJson(client);
      return;
    }
    sps.cleanUntil = millis() + 11000;
    buildAction(true, "Fan cleaning started. Readings are invalid for about 10 seconds.");
    sendJson(client);
    return;
  }
  if (strcmp(path, "/sps/statusclear") == 0) {
    if (!sps.present) {
      buildAction(false, "SPS30 is not connected.");
      sendJson(client);
      return;
    }
    sensWrite(SPS_ADDR, 0xD210);
    delay(5);
    uint8_t st[4];
    if (spsCmdRead(0xD206, st, 4, 5)) sps.status = beU32(st);
    buildAction(true, "SPS30 status flags cleared.");
    sendJson(client);
    return;
  }
  if (strcmp(path, "/sps/reset") == 0) {
    if (!i2cPing(SPS_ADDR)) {
      buildAction(false, "SPS30 is not connected.");
      sendJson(client);
      return;
    }
    sensWrite(SPS_ADDR, 0xD304);
    delay(150);
    bool ok = spsBringUp();
    buildAction(ok, ok ? "SPS30 reset and measurement restarted." : "SPS30 reset, but it did not come back.");
    sendJson(client);
    return;
  }

  sendPlain(client, 404, "Not Found", "not found");
}

static bool readRequest(WiFiClient &client, char *line, size_t cap) {
  size_t n = 0;
  uint32_t start = millis();
  uint32_t last = start;
  bool got = false;
  while ((uint32_t)(millis() - start) < 400) {
    while (client.available()) {
      char c = (char)client.read();
      last = millis();
      if (!got) {
        if (c == '\r') continue;
        if (c == '\n') {
          line[n] = 0;
          got = true;
          continue;
        }
        if (n + 1 < cap) line[n++] = c;
      }
    }
    if (got && (uint32_t)(millis() - last) > 12) break;
    if (!client.connected() && !client.available()) break;
    delay(1);
  }
  line[n] = 0;
  return got && n > 0;
}

static void handleHttp() {
  WiFiClient client = server.available();
  if (!client) return;
  client.setTimeout(50);
  char line[512];
  if (!readRequest(client, line, sizeof line)) {
    client.stop();
    return;
  }
  char *path = line;
  if (strncmp(path, "GET ", 4) == 0) path += 4;
  else if (strncmp(path, "POST ", 5) == 0) path += 5;
  else {
    sendPlain(client, 405, "Method Not Allowed", "GET only");
    client.stop();
    return;
  }
  while (*path == ' ') path++;
  char *sp = strchr(path, ' ');
  if (sp) *sp = 0;
  char *q = strchr(path, '?');
  if (q) {
    *q = 0;
    q++;
  } else {
    q = (char *)"";
  }
  handlePath(client, path, q);
  client.stop();
}

static void refreshIp() {
  IPAddress ip = WiFi.localIP();
  if (ip[0] == 0) return;
  snprintf(ipText, sizeof ipText, "%u.%u.%u.%u", ip[0], ip[1], ip[2], ip[3]);
}

static bool startAp() {
  uint8_t st = WiFi.beginAP(AP_SSID, AP_PASS, AP_CHANNEL);
  netSta = false;
  staMiss = 0;
  refreshIp();
  if (st == WL_AP_LISTENING || st == WL_AP_CONNECTED) {
    server.begin();
    apUp = true;
    return true;
  }
  apUp = false;
  return false;
}

static bool joinHouse() {
  if (!wifiStore.on || !wifiStore.ssid[0]) return false;
  WiFi.disconnect();
  delay(20);
  int st = WiFi.begin(wifiStore.ssid, wifiStore.pass);
  if (st != WL_CONNECTED) {
    netSta = false;
    return false;
  }
  netSta = true;
  staMiss = 0;
  apUp = false;
  refreshIp();
  server.begin();
  Serial.print("House ");
  Serial.print(wifiStore.ssid);
  Serial.print("  http://");
  Serial.println(ipText);
  return true;
}

static void serviceNet() {
  if (wifiApply == 1) {
    wifiApply = 0;
    if (!joinHouse()) {
      startAp();
      copyMsg(lastMsg, sizeof lastMsg, "House Wi-Fi did not connect. Access point AQC-Bench is back.");
    } else {
      copyMsg(lastMsg, sizeof lastMsg, "Joined the house network.");
    }
    return;
  }
  if (wifiApply == 2) {
    wifiApply = 0;
    if (!startAp()) copyMsg(lastMsg, sizeof lastMsg, "Access point failed to start.");
    return;
  }
  uint32_t now = millis();
  if ((uint32_t)(now - apCheckAt) < 5000) return;
  apCheckAt = now;
  if (netSta) {
    if (WiFi.status() == WL_CONNECTED) {
      staMiss = 0;
      refreshIp();
      return;
    }
    if (++staMiss < 3) return;
    staMiss = 0;
    netSta = false;
    startAp();
    copyMsg(lastMsg, sizeof lastMsg, "House Wi-Fi dropped. Access point AQC-Bench is back.");
    return;
  }
  uint8_t st = WiFi.status();
  if (st == WL_AP_LISTENING || st == WL_AP_CONNECTED) {
    apUp = true;
    refreshIp();
    return;
  }
  startAp();
}

static void serialSnapshot() {
  uint32_t now = millis();
  if ((uint32_t)(now - serialAt) < 5000) return;
  serialAt = now;
  char line[180];
  size_t n = 0;
  line[0] = 0;
  if (scd.present && scd.have) n += (size_t)snprintf(line + n, sizeof line - n, "CO2 %u  ", scd.co2);
  if (sgp.present && sgp.have) n += (size_t)snprintf(line + n, sizeof line - n, "VOC %u/%ld  ", sgp.voc, (long)sgp.vi);
  if (sps.present && sps.have) {
    char pm[16];
    fmtFixed(pm, sizeof pm, sps.smooth[1], 1);
    n += (size_t)snprintf(line + n, sizeof line - n, "PM2.5 %s  ", pm);
  }
  if (bmp.present && bmp.have) {
    char hpa[16];
    fmtFixed(hpa, sizeof hpa, bmp.pPa / 100.0f, 2);
    n += (size_t)snprintf(line + n, sizeof line - n, "P %s hPa  ", hpa);
  }
  if (sht.present && sht.have) {
    char tc[16], rh[16];
    fmtFixed(tc, sizeof tc, sht.tc, 1);
    fmtFixed(rh, sizeof rh, sht.rh, 0);
    n += (size_t)snprintf(line + n, sizeof line - n, "SHT %sC %s%%", tc, rh);
  }
  if (n == 0) return;
  Serial.println(line);
}

// 3x5 glyphs. Column bit 0 is the top row. Width does not include the 1px gap.
struct LedGlyph {
  char ch;
  uint8_t w;
  uint8_t c0, c1, c2;
};

static const LedGlyph LED_GLYPHS[] = {
  { '0', 3, 0x1F, 0x11, 0x1F },
  { '1', 3, 0x12, 0x1F, 0x10 },
  { '2', 3, 0x1D, 0x15, 0x17 },
  { '3', 3, 0x15, 0x15, 0x1F },
  { '4', 3, 0x07, 0x04, 0x1F },
  { '5', 3, 0x17, 0x15, 0x1D },
  { '6', 3, 0x1F, 0x15, 0x1D },
  { '7', 3, 0x01, 0x01, 0x1F },
  { '8', 3, 0x1F, 0x15, 0x1F },
  { '9', 3, 0x17, 0x15, 0x1F },
  { 'A', 3, 0x1E, 0x05, 0x1E },
  { 'B', 3, 0x1F, 0x15, 0x0A },
  { 'C', 3, 0x1F, 0x11, 0x11 },
  { 'D', 3, 0x1F, 0x11, 0x0E },
  { 'E', 3, 0x1F, 0x15, 0x11 },
  { 'F', 3, 0x1F, 0x05, 0x01 },
  { 'G', 3, 0x1F, 0x11, 0x1D },
  { 'H', 3, 0x1F, 0x04, 0x1F },
  { 'I', 3, 0x11, 0x1F, 0x11 },
  { 'J', 3, 0x18, 0x10, 0x1F },
  { 'K', 3, 0x1F, 0x04, 0x1B },
  { 'L', 3, 0x1F, 0x10, 0x10 },
  { 'M', 3, 0x1F, 0x06, 0x1F },
  { 'N', 3, 0x1F, 0x02, 0x1F },
  { 'O', 3, 0x1F, 0x11, 0x1F },
  { 'P', 3, 0x1F, 0x05, 0x07 },
  { 'Q', 3, 0x0E, 0x11, 0x1E },
  { 'R', 3, 0x1F, 0x0D, 0x17 },
  { 'S', 3, 0x17, 0x15, 0x1D },
  { 'T', 3, 0x01, 0x1F, 0x01 },
  { 'U', 3, 0x1F, 0x10, 0x1F },
  { 'V', 3, 0x0F, 0x10, 0x0F },
  { 'W', 3, 0x1F, 0x0C, 0x1F },
  { 'X', 3, 0x1B, 0x04, 0x1B },
  { 'Y', 3, 0x03, 0x1C, 0x03 },
  { 'Z', 3, 0x1D, 0x15, 0x17 },
  { '-', 3, 0x04, 0x04, 0x04 },
  { '.', 1, 0x10, 0x00, 0x00 },
  { '%', 3, 0x11, 0x0E, 0x11 },
  { ' ', 1, 0x00, 0x00, 0x00 },
};

static ArduinoLEDMatrix ledMatrix;
static bool ledOk = false;
static char ledText[100];
static int ledWidth = 0;
static int ledOffset = 0;
static uint32_t ledDue = 0;
static uint8_t ledPhase = 0;

static const LedGlyph *ledGlyph(char ch) {
  if (ch >= 'a' && ch <= 'z') ch = (char)(ch - 32);
  for (unsigned i = 0; i < sizeof LED_GLYPHS / sizeof LED_GLYPHS[0]; i++) {
    if (LED_GLYPHS[i].ch == ch) return &LED_GLYPHS[i];
  }
  return 0;
}

static int ledMeasure(const char *s) {
  int w = 0;
  bool any = false;
  for (; *s; s++) {
    const LedGlyph *g = ledGlyph(*s);
    if (!g) continue;
    if (any) w += 1;
    w += g->w;
    any = true;
  }
  return w;
}

static uint32_t ledBitReverse(uint32_t x) {
  x = ((x >> 1) & 0x55555555u) | ((x & 0x55555555u) << 1);
  x = ((x >> 2) & 0x33333333u) | ((x & 0x33333333u) << 2);
  x = ((x >> 4) & 0x0f0f0f0fu) | ((x & 0x0f0f0f0fu) << 4);
  x = ((x >> 8) & 0x00ff00ffu) | ((x & 0x00ff00ffu) << 8);
  x = ((x >> 16) & 0xffffu) | ((x & 0xffffu) << 16);
  return x;
}

// loadFrame reverses each word, so the words are pre-reversed here.
// Pixel (x, y) is LED index y * 12 + x.
static void ledShow(const uint8_t grid[8][12]) {
  uint8_t fb[12];
  memset(fb, 0, sizeof fb);
  int i = 0;
  for (int y = 0; y < 8; y++) {
    for (int x = 0; x < 12; x++, i++) {
      if (grid[y][x]) fb[i >> 3] |= (uint8_t)(1u << (i & 7));
    }
  }
  uint32_t frame[3];
  memcpy(frame, fb, sizeof fb);
  frame[0] = ledBitReverse(frame[0]);
  frame[1] = ledBitReverse(frame[1]);
  frame[2] = ledBitReverse(frame[2]);
  ledMatrix.loadFrame(frame);
}

static void ledDraw() {
  uint8_t grid[8][12];
  memset(grid, 0, sizeof grid);
  int x = (ledWidth <= 12) ? (12 - ledWidth) / 2 : -ledOffset;
  bool any = false;
  for (const char *s = ledText; *s; s++) {
    const LedGlyph *g = ledGlyph(*s);
    if (!g) continue;
    if (any) x += 1;
    any = true;
    const uint8_t cols[3] = { g->c0, g->c1, g->c2 };
    for (uint8_t c = 0; c < g->w && c < 3; c++) {
      int sx = x + c;
      if (sx < 0 || sx >= 12) continue;
      for (uint8_t r = 0; r < 5; r++) {
        if (cols[c] & (1u << r)) grid[1 + r][sx] = 1;
      }
    }
    x += g->w;
  }
  ledShow(grid);
}

// Bit 0 of each row is the left pixel.
static const uint8_t LED5_ROWS[][7] = {
  { 0x0E, 0x11, 0x11, 0x11, 0x11, 0x11, 0x0E },
  { 0x04, 0x06, 0x04, 0x04, 0x04, 0x04, 0x0E },
  { 0x0E, 0x11, 0x10, 0x04, 0x02, 0x01, 0x1F },
  { 0x0F, 0x10, 0x10, 0x0E, 0x10, 0x10, 0x0F },
  { 0x08, 0x0C, 0x0A, 0x09, 0x1F, 0x08, 0x08 },
  { 0x1F, 0x01, 0x01, 0x0F, 0x10, 0x10, 0x0F },
  { 0x0E, 0x01, 0x01, 0x0F, 0x11, 0x11, 0x0E },
  { 0x1F, 0x10, 0x08, 0x04, 0x02, 0x02, 0x02 },
  { 0x0E, 0x11, 0x11, 0x0E, 0x11, 0x11, 0x0E },
  { 0x0E, 0x11, 0x11, 0x1E, 0x10, 0x10, 0x0E },
  { 0x00, 0x00, 0x00, 0x1F, 0x00, 0x00, 0x00 },
};

static const uint8_t LED2_ROWS[][5] = {
  { 0x03, 0x01, 0x01, 0x01, 0x03 },
  { 0x02, 0x03, 0x02, 0x02, 0x03 },
  { 0x03, 0x02, 0x03, 0x01, 0x03 },
  { 0x03, 0x02, 0x03, 0x02, 0x03 },
  { 0x01, 0x01, 0x03, 0x02, 0x02 },
  { 0x03, 0x01, 0x03, 0x02, 0x03 },
  { 0x03, 0x01, 0x03, 0x03, 0x03 },
  { 0x03, 0x02, 0x02, 0x02, 0x02 },
  { 0x03, 0x01, 0x03, 0x01, 0x03 },
  { 0x03, 0x03, 0x03, 0x02, 0x03 },
  { 0x00, 0x00, 0x03, 0x00, 0x00 },
  { 0x00, 0x00, 0x00, 0x00, 0x03 },
};

static int ledFontIndex(char ch) {
  if (ch >= '0' && ch <= '9') return ch - '0';
  if (ch == '-') return 10;
  if (ch == '.') return 11;
  return -1;
}

static void ledStamp(uint8_t grid[8][12], int x, int y, const uint8_t *rows, int nRows, int nCols) {
  for (int r = 0; r < nRows; r++) {
    int sy = y + r;
    if (sy < 0 || sy >= 8) continue;
    for (int c = 0; c < nCols; c++) {
      int sx = x + c;
      if (sx < 0 || sx >= 12) continue;
      if (rows[r] & (1u << c)) grid[sy][sx] = 1;
    }
  }
}

static void ledPaint3(uint8_t grid[8][12], const char *s, int gap) {
  int w = 0;
  int n = 0;
  for (const char *p = s; *p; p++) {
    const LedGlyph *g = ledGlyph(*p);
    if (!g) continue;
    if (n) w += gap;
    w += g->w;
    n++;
  }
  int x = (12 - w) / 2;
  if (x < 0) x = 0;
  n = 0;
  for (const char *p = s; *p; p++) {
    const LedGlyph *g = ledGlyph(*p);
    if (!g) continue;
    if (n) x += gap;
    const uint8_t cols[3] = { g->c0, g->c1, g->c2 };
    for (uint8_t c = 0; c < g->w && c < 3; c++) {
      int sx = x + c;
      if (sx < 0 || sx >= 12) continue;
      for (uint8_t r = 0; r < 5; r++) {
        if (cols[c] & (1u << r)) grid[1 + r][sx] = 1;
      }
    }
    x += g->w;
    n++;
  }
}

static void ledClear() {
  uint8_t grid[8][12];
  memset(grid, 0, sizeof grid);
  ledShow(grid);
}

static void ledDrawFixed(const char *s) {
  uint8_t grid[8][12];
  memset(grid, 0, sizeof grid);
  if (!s || !s[0] || strcmp(s, "----") == 0) {
    for (int x = 2; x <= 9; x++) grid[3][x] = 1;
    ledShow(grid);
    return;
  }
  int n = (int)strlen(s);
  if (n > 6) n = 6;
  if (n <= 2) {
    int gap = 1;
    int w = n * 5 + (n - 1) * gap;
    int x = (12 - w) / 2;
    for (int i = 0; i < n; i++) {
      int idx = ledFontIndex(s[i]);
      if (idx >= 0) ledStamp(grid, x, 0, LED5_ROWS[idx], 7, 5);
      x += 5 + gap;
    }
  } else if (n <= 4) {
    char tmp[8];
    memcpy(tmp, s, (size_t)n);
    tmp[n] = 0;
    ledPaint3(grid, tmp, n <= 3 ? 1 : 0);
  } else {
    int w = n * 2;
    int x = (12 - w) / 2;
    if (x < 0) x = 0;
    for (int i = 0; i < n; i++) {
      int idx = ledFontIndex(s[i]);
      if (idx >= 0) ledStamp(grid, x, 1, LED2_ROWS[idx], 5, 2);
      x += 2;
    }
  }
  ledShow(grid);
}

static void ledPutDelta(char *dst, size_t n, float d, int dec) {
  fmtFixed(dst, n, d, dec);
  if (dec > 0 && strlen(dst) > 6) fmtFixed(dst, n, d, 0);
}

static void serviceLedDelta() {
  char next[12];
  copyMsg(next, sizeof next, "----");
  uint8_t mode = persist.reserved[1];
  bool cleaning = sps.cleanUntil && (int32_t)(millis() - sps.cleanUntil) < 0;
  if (mode == LED_FIX_VOC) {
    if (refMark.on && refMark.hasVoc && sgp.present && sgp.have && sgp.condLeft == 0)
      snprintf(next, sizeof next, "%ld", (long)sgp.voc - (long)refMark.voc);
  } else if (mode == LED_FIX_CO2) {
    if (refMark.on && refMark.hasCo2 && scd.present && scd.have)
      snprintf(next, sizeof next, "%ld", (long)scd.co2 - (long)refMark.co2);
  } else if (mode == LED_FIX_NOX) {
    if (refMark.on && refMark.hasNox && sgp.present && sgp.haveNox && sgp.condLeft == 0)
      snprintf(next, sizeof next, "%ld", (long)sgp.nox - (long)refMark.nox);
  } else if (mode == LED_FIX_PM) {
    if (refMark.on && refMark.hasPm && sps.present && sps.have && !cleaning)
      ledPutDelta(next, sizeof next, sps.smooth[1] - refMark.pm, fabsf(sps.smooth[1] - refMark.pm) >= 100.f ? 0 : 1);
  } else if (mode == LED_FIX_P) {
    if (refMark.on && refMark.hasP && bmp.present && bmp.have)
      snprintf(next, sizeof next, "%ld", (long)lroundf(bmp.pPa - refMark.pPa));
  } else if (mode == LED_FIX_T || mode == LED_FIX_RH) {
    float tc = 0, rh = 0;
    bool haveRh = false;
    uint8_t from = 0;
    if (refMark.on && benchClimate(&tc, &rh, &haveRh, &from)) {
      if (mode == LED_FIX_T && refMark.hasT && refMark.tFrom == from)
        ledPutDelta(next, sizeof next, tc - refMark.tC, 1);
      if (mode == LED_FIX_RH && refMark.hasRh && haveRh && refMark.rhFrom == from)
        ledPutDelta(next, sizeof next, rh - refMark.rh, 1);
    }
  } else if (mode == LED_FIX_HS || mode == LED_FIX_HP) {
    if (bmp.present && bmp.have && pointN > 0) {
      float liveT = bmp.tc;
      const char *src = "BMP581";
      chooseTemp(&liveT, &src);
      float d = 0;
      const AltPoint *from = mode == LED_FIX_HS ? &points[0] : &points[pointN - 1];
      if (heightDelta(from->pPa, from->tC, bmp.pPa, liveT, &d)) ledPutDelta(next, sizeof next, d, 2);
    }
  } else if (mode == LED_FIX_CO2_ABS) {
    if (scd.present && scd.have) snprintf(next, sizeof next, "%u", scd.co2);
  } else if (mode == LED_FIX_VOC_ABS) {
    if (sgp.present && sgp.have && sgp.condLeft == 0) snprintf(next, sizeof next, "%u", sgp.voc);
  } else if (mode == LED_FIX_NOX_ABS) {
    if (sgp.present && sgp.haveNox && sgp.condLeft == 0) snprintf(next, sizeof next, "%u", sgp.nox);
  } else if (mode == LED_FIX_PM_ABS) {
    if (sps.present && sps.have && !cleaning)
      ledPutDelta(next, sizeof next, sps.smooth[1], sps.smooth[1] >= 100.f ? 0 : 1);
  } else if (mode == LED_FIX_P_ABS) {
    if (bmp.present && bmp.have) ledPutDelta(next, sizeof next, bmp.pPa / 100.0f, 1);
  } else if (mode == LED_FIX_T_ABS || mode == LED_FIX_RH_ABS) {
    float tc = 0, rh = 0;
    bool haveRh = false;
    uint8_t from = 0;
    if (benchClimate(&tc, &rh, &haveRh, &from)) {
      if (mode == LED_FIX_T_ABS) ledPutDelta(next, sizeof next, tc, 1);
      if (mode == LED_FIX_RH_ABS && haveRh) ledPutDelta(next, sizeof next, rh, 1);
    }
  }
  if (!ledForce && ledPhase == 9 && strcmp(next, ledSnap) == 0) return;
  ledForce = false;
  ledPhase = 9;
  copyMsg(ledSnap, sizeof ledSnap, next);
  ledDrawFixed(next);
}

static void ledAdd(const char *piece) {
  if (!piece || !piece[0]) return;
  size_t n = strlen(ledText);
  if (n > 0) {
    if (n + 3 >= sizeof ledText) return;
    ledText[n++] = ' ';
    ledText[n++] = ' ';
    ledText[n] = 0;
  }
  strncat(ledText, piece, sizeof ledText - strlen(ledText) - 1);
}

static void ledCompose() {
  ledText[0] = 0;
  char piece[28];
  char num[16];
  const uint8_t mask = persist.reserved[0];
  bool selected = false;
  bool attached = false;
  if (mask & LED_CO2) {
    selected = true;
    if (scd.present) attached = true;
    if (scd.present && scd.have) {
      snprintf(piece, sizeof piece, "CO2 %u", scd.co2);
      ledAdd(piece);
    }
  }
  if (mask & LED_VOC) {
    selected = true;
    if (sgp.present) attached = true;
    if (sgp.present && sgp.have) {
      snprintf(piece, sizeof piece, "VOC %u", sgp.voc);
      ledAdd(piece);
    }
  }
  if (mask & LED_NOX) {
    selected = true;
    if (sgp.present) attached = true;
    if (sgp.present && sgp.haveNox) {
      snprintf(piece, sizeof piece, "NOX %u", sgp.nox);
      ledAdd(piece);
    }
  }
  bool cleaning = sps.cleanUntil && (int32_t)(millis() - sps.cleanUntil) < 0;
  if (mask & LED_PM) {
    selected = true;
    if (sps.present) attached = true;
    if (sps.present && sps.have && !cleaning) {
      fmtFixed(num, sizeof num, sps.smooth[1], sps.smooth[1] >= 100.0f ? 0 : 1);
      snprintf(piece, sizeof piece, "PM %s", num);
      ledAdd(piece);
    }
  }
  if (mask & LED_P) {
    selected = true;
    if (bmp.present) attached = true;
    if (bmp.present && bmp.have) {
      fmtFixed(num, sizeof num, bmp.pPa / 100.0f, 1);
      snprintf(piece, sizeof piece, "P %s", num);
      ledAdd(piece);
    }
  }
  if (mask & LED_TH) {
    selected = true;
    if (sht.present || scd.present || bmp.present) attached = true;
    if (sht.present && sht.have) {
      char hum[16];
      fmtFixed(num, sizeof num, sht.tc, 1);
      fmtFixed(hum, sizeof hum, sht.rh, 0);
      snprintf(piece, sizeof piece, "%sC %s%%", num, hum);
      ledAdd(piece);
    } else if (scd.present && scd.have) {
      char hum[16];
      fmtFixed(num, sizeof num, scd.tc, 1);
      fmtFixed(hum, sizeof hum, scd.rh, 0);
      snprintf(piece, sizeof piece, "%sC %s%%", num, hum);
      ledAdd(piece);
    } else if (bmp.present && bmp.have) {
      fmtFixed(num, sizeof num, bmp.tc, 1);
      snprintf(piece, sizeof piece, "%sC", num);
      ledAdd(piece);
    }
  }
  if (!ledText[0]) {
    if (!selected) {
      ledWidth = 0;
      return;
    }
    copyMsg(ledText, sizeof ledText, attached ? "WAIT" : "NO SENSOR");
  }
  ledWidth = ledMeasure(ledText);
  if (ledWidth < 1) ledWidth = 1;
}

static void ledStart() {
  ledCompose();
  ledOffset = 0;
  if (ledWidth <= 12) {
    ledPhase = 2;
    ledDue = millis() + 1800;
  } else {
    ledPhase = 0;
    ledDue = millis() + 700;
  }
  ledDraw();
}

static void serviceLed() {
  if (!ledOk) return;
  if (persist.reserved[1]) {
    serviceLedDelta();
    return;
  }
  if ((persist.reserved[0] & LED_ALL) == 0) {
    if (ledPhase != 8 || ledForce) {
      ledPhase = 8;
      ledForce = false;
      ledClear();
    }
    return;
  }
  if (ledForce || ledPhase == 8 || ledPhase == 9) {
    ledForce = false;
    ledStart();
    return;
  }
  if ((int32_t)(millis() - ledDue) < 0) return;
  if (ledPhase == 0) {
    ledPhase = 1;
    ledDue = millis() + 50;
    return;
  }
  if (ledPhase == 1) {
    int limit = ledWidth - 12;
    if (limit < 0) limit = 0;
    if (ledOffset < limit) {
      ledOffset++;
      ledDraw();
      ledDue = millis() + 50;
      return;
    }
    ledPhase = 2;
    ledDue = millis() + 800;
    return;
  }
  ledStart();
}

void benchSetup() {
  Serial.begin(115200);
  uint32_t waitSerial = millis();
  while (!Serial && (uint32_t)(millis() - waitSerial) < 1500) delay(10);

  memset(&scd, 0, sizeof scd);
  memset(&bmp, 0, sizeof bmp);
  memset(&sht, 0, sizeof sht);
  memset(&sgp, 0, sizeof sgp);
  memset(&sps, 0, sizeof sps);
  scd.seq = 1;
  bmp.seq = 1;
  sht.seq = 1;
  sgp.seq = 1;
  sps.seq = 1;
  copyMsg(sht.heat, sizeof sht.heat, "idle");
  copyMsg(lastMsg, sizeof lastMsg, "Ready");

  loadPersist();
  loadWifi();
  GasIndexAlgorithm_init(&vocAlg, GasIndexAlgorithm_ALGORITHM_TYPE_VOC);
  GasIndexAlgorithm_init(&noxAlg, GasIndexAlgorithm_ALGORITHM_TYPE_NOX);
  applyTuning();

  uint8_t tv[2] = {0xBE, 0xEF};
  if (sensCrc(tv, 2) != 0x92) Serial.println("CRC self-test failed");

  recoverBus();
  Wire1.begin();
  Wire1.setClock(100000);
  scanI2c();
  if (i2cPing(SCD_ADDR)) scdInit();
  if (i2cPing(0x47) || i2cPing(0x46)) bmpInit();
  if (i2cPing(0x44) || i2cPing(0x45)) shtInit();
  if (i2cPing(SGP_ADDR)) sgpInit();
  if (i2cPing(SPS_ADDR)) spsInit();
  scanI2c();

  Serial.println("AQC Sensor Bench");
  if (wifiStore.on && wifiStore.ssid[0] && joinHouse()) {
    Serial.println("Access point is off while the house network is up.");
  } else {
    Serial.print("AP ");
    Serial.print(AP_SSID);
    Serial.print("  password ");
    Serial.println(AP_PASS);
    if (!startAp()) {
      Serial.println("Access point failed. Update the Uno R4 WiFi firmware and try again.");
    } else {
      Serial.print("Open http://");
      Serial.println(ipText);
      if (wifiStore.on) {
        Serial.println("House Wi-Fi did not connect. Access point is up instead.");
        copyMsg(lastMsg, sizeof lastMsg, "House Wi-Fi did not connect. Access point AQC-Bench is back.");
      }
    }
  }
  Serial.print("Detected:");
  if (scd.present) Serial.print(" SCD41");
  if (bmp.present) Serial.print(" BMP581");
  if (sht.present) Serial.print(" SHT45");
  if (sgp.present) Serial.print(" SGP41");
  if (sps.present) Serial.print(" SPS30");
  if (!scd.present && !bmp.present && !sht.present && !sgp.present && !sps.present) Serial.print(" none");
  Serial.println();
  Serial.print("I2C");
  for (uint8_t i = 0; i < i2cMapN; i++) {
    Serial.print(" 0x");
    Serial.print(i2cMap[i], HEX);
  }
  Serial.println();

  uint32_t now = millis();
  scdPollAt = now + 1000;
  bmpPollAt = now + 200;
  shtPollAt = now + 300;
  sgpPollAt = now + 400;
  spsPollAt = now + 800;

  ledOk = ledMatrix.begin() != 0;
  if (!ledOk) Serial.println("LED matrix did not start");
  else ledStart();
}

void benchLoop() {
  serviceNet();
  handleHttp();
  if (job != JOB_NONE) serviceJob();
  uint32_t now = millis();
  if (!scdHeld()) {
    pollScd(now);
    pushPressure(now);
  }
  pollBmp(now);
  pollSht(now);
  pollSgp(now);
  pollSps(now);
  serialSnapshot();
  serviceLed();
}
