#pragma once

// Single-page UI. Stored in flash. English only.
// Raw delimiter is AQC; do not use that sequence in the page.

static const char INDEX_HTML[] = R"AQC(<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta name="theme-color" content="#121611">
<title>AQC Sensor Bench</title>
<style>
:root {
  --bg:#10140f; --card:#171d18; --line:#2c3830; --text:#e8f0e6; --muted:#8ea194;
  --accent:#dff25a; --accent-ink:#1a2208; --ok:#9be37d; --warn:#ffc14d; --hot:#ff6b5a;
  --info:#9fd4ff; --danger:#ff6b5a;
}
* { box-sizing:border-box; }
html,body { margin:0; background:var(--bg); color:var(--text); font:16px/1.4 ui-sans-serif,system-ui,sans-serif; }
body { padding:16px 14px 48px; max-width:880px; margin:0 auto; }
header { display:flex; justify-content:space-between; gap:12px; align-items:flex-end; margin-bottom:12px; }
h1 { font-size:15px; letter-spacing:.16em; margin:0; font-weight:700; }
h2 { font-size:18px; margin:0 0 8px; }
h3 { font-size:13px; letter-spacing:.08em; text-transform:uppercase; color:var(--muted); margin:16px 0 6px; }
.sub { color:var(--muted); font-size:13px; margin:2px 0 0; }
button, input, select { font:inherit; color:inherit; }
button { background:var(--accent); color:var(--accent-ink); border:0; border-radius:10px; padding:10px 14px; font-weight:700; min-height:44px; }
button.ghost { background:transparent; color:var(--text); border:1px solid var(--line); }
button.danger { background:#3a1c1a; color:var(--hot); border:1px solid #6a3330; }
button:active { transform:translateY(1px); }
.banner { border-radius:10px; padding:10px 12px; margin:8px 0; }
.banner.busy { background:#243018; color:var(--accent); }
.banner.msg { background:#1c2420; color:var(--text); }
.banner.bad { background:#3a1c1a; color:#ffd0c8; }
.i2c { color:var(--muted); font-size:13px; margin:6px 0 12px; font-family:ui-monospace,monospace; }
.hero { display:grid; grid-template-columns:repeat(auto-fit,minmax(140px,1fr)); gap:8px; }
.hero article, .metrics div { background:var(--card); border:1px solid var(--line); border-radius:14px; padding:10px 12px; }
.hero strong, .metrics b { display:block; font-family:ui-monospace,monospace; font-variant-numeric:tabular-nums; font-size:34px; letter-spacing:-.04em; font-weight:680; }
.hero span, .metrics span, .hero em { display:block; color:var(--muted); font-style:normal; font-size:12px; letter-spacing:.06em; text-transform:uppercase; }
.ok { color:var(--ok); } .warn { color:var(--warn); } .hot { color:var(--hot); } .info { color:var(--info); }
.charts { display:grid; grid-template-columns:1fr 1fr; gap:8px; margin:8px 0 14px; }
.charts figure { margin:0; background:var(--card); border:1px solid var(--line); border-radius:14px; padding:8px; }
.charts figcaption { color:var(--muted); font-size:11px; letter-spacing:.08em; text-transform:uppercase; }
canvas { width:100%; height:58px; display:block; }
.card { background:var(--card); border:1px solid var(--line); border-radius:16px; padding:14px; margin:12px 0; }
.metrics { display:grid; grid-template-columns:repeat(auto-fit,minmax(110px,1fr)); gap:8px; }
.metrics b { font-size:26px; }
.note { color:var(--muted); font-size:13px; margin:8px 0; }
.row { display:flex; flex-wrap:wrap; gap:8px; align-items:end; }
label { display:flex; flex-direction:column; gap:4px; font-size:13px; color:var(--muted); min-width:120px; flex:1; }
label.chk { flex-direction:row; align-items:center; min-height:44px; color:var(--text); }
input, select { background:#0e130f; border:1px solid var(--line); border-radius:10px; padding:10px; min-height:44px; width:100%; }
details { margin-top:10px; border-top:1px solid var(--line); padding-top:8px; }
summary { cursor:pointer; font-weight:650; min-height:36px; }
pre { white-space:pre-wrap; font:12.5px/1.45 ui-monospace,monospace; color:#d5e0d4; margin:8px 0; }
.badge { display:inline-block; border:1px solid var(--line); border-radius:999px; padding:1px 8px; font-size:11px; letter-spacing:.06em; text-transform:uppercase; color:var(--muted); margin-left:6px; }
.badge.bad { color:var(--hot); border-color:#6a3330; }
footer { color:var(--muted); font-size:12px; margin-top:18px; }
@media (max-width:640px) { .charts { grid-template-columns:1fr; } .hero strong { font-size:30px; } }
</style>
</head>
<body>
<header>
  <div>
    <h1>AQC SENSOR BENCH</h1>
    <p class="sub" id="sub">Uno R4 WiFi</p>
  </div>
  <button class="ghost" id="rescan" type="button">Rescan I2C</button>
</header>
<div id="busy" class="banner busy" hidden></div>
<div id="msg" class="banner msg" hidden></div>
<div id="i2c" class="i2c"></div>

<section class="hero" id="hero">
  <article id="hCo2" hidden><span>CO2</span><strong id="hCo2v">—</strong><em id="hCo2d"></em></article>
  <article id="hVoc" hidden><span>VOC raw</span><strong id="hVocv">—</strong><em id="hVocd"></em></article>
  <article id="hNox" hidden><span>NOx raw</span><strong id="hNoxv">—</strong><em id="hNoxd"></em></article>
  <article id="hPm" hidden><span>PM2.5</span><strong id="hPmv">—</strong><em id="hPmd"></em></article>
  <article id="hP" hidden><span>Pressure</span><strong id="hPv">—</strong><em id="hPd"></em></article>
  <article id="hT" hidden><span>Temp / RH</span><strong id="hTv">—</strong><em id="hTd"></em></article>
</section>
<div class="charts">
  <figure><figcaption>CO2, last 3 min</figcaption><canvas id="cCo2"></canvas></figure>
  <figure><figcaption>VOC raw, last 3 min</figcaption><canvas id="cVoc"></canvas></figure>
</div>

<section class="card" id="cardWifi">
  <h2>House Wi-Fi</h2>
  <p class="note">The Uno R4 radio does one network at a time. Joining the house turns off AQC-Bench, and the phone has to open the address the router gives the board. If the house network does not answer, AQC-Bench comes back by itself. The password stays on the Uno and is not shown again. A comma, a quote or a backslash cannot be used.</p>
  <p class="note" id="wifiStat">Access point</p>
  <form id="formWifi">
    <label class="chk"><input id="wifiOn" type="checkbox"> Join the house network</label>
    <div class="row">
      <label>SSID<input id="wifiSsid" maxlength="32" autocomplete="off"></label>
      <label>Password<input id="wifiPass" type="password" maxlength="63" autocomplete="new-password"></label>
    </div>
    <div class="row">
      <button type="submit">Save Wi-Fi</button>
      <button class="ghost" id="wifiForget" type="button">Forget</button>
    </div>
  </form>
</section>

<section class="card" id="refbox">
  <h2>Source reference</h2>
  <p class="note">Mark the current air, then walk. Deltas and peaks stay on this page until you clear them. SRAW is the unadapted sensor signal; the gas index recenters itself over hours.</p>
  <div class="row">
    <button id="refMark" type="button">Mark reference</button>
    <button class="ghost" id="refClear" type="button">Clear</button>
  </div>
  <pre id="refTxt">No reference marked.</pre>
</section>

<section class="card" id="cardLed">
  <h2>LED matrix</h2>
  <p class="note">Choose what the onboard 12×8 matrix shows. The choice is kept on the Uno.</p>
  <form id="formLed">
    <label>Fixed number<select id="ledDelta">
      <option value="0">Off — scroll the fields below</option>
      <optgroup label="Change since mark">
        <option value="2">CO2 delta</option>
        <option value="1">VOC delta</option>
        <option value="3">NOx delta</option>
        <option value="4">PM2.5 delta</option>
        <option value="5">Pressure delta, Pa</option>
        <option value="6">Temperature delta</option>
        <option value="7">Humidity delta</option>
      </optgroup>
      <optgroup label="Height">
        <option value="8">Height vs start, m</option>
        <option value="9">Height vs previous, m</option>
      </optgroup>
      <optgroup label="Absolute value">
        <option value="10">CO2</option>
        <option value="11">VOC raw</option>
        <option value="12">NOx raw</option>
        <option value="13">PM2.5</option>
        <option value="14">Pressure, hPa</option>
        <option value="15">Temperature</option>
        <option value="16">Humidity</option>
      </optgroup>
    </select></label>
    <p class="note">One static number, updated on every sample. No label, no unit, no scrolling. A change needs Mark reference. Positive means higher than the mark, and the pressure change is in pascals. Height uses the same formula as the survey and needs at least one stored point. An absolute value needs no mark: CO2 in ppm, VOC and NOx raw, PM2.5 in µg/m³, pressure in hPa, temperature in °C, humidity in %. A bar means that reading is not available yet.</p>
    <div id="ledFields">
      <label class="chk"><input id="ledCo2" type="checkbox"> CO2</label>
      <label class="chk"><input id="ledVoc" type="checkbox"> VOC raw</label>
      <label class="chk"><input id="ledNox" type="checkbox"> NOx raw</label>
      <label class="chk"><input id="ledPm" type="checkbox"> PM2.5</label>
      <label class="chk"><input id="ledP" type="checkbox"> Pressure</label>
      <label class="chk"><input id="ledTh" type="checkbox"> Temperature / humidity</label>
    </div>
    <button type="submit">Save LED</button>
  </form>
</section>

<section class="card" id="cardScd" hidden>
  <h2>SCD41 <span id="scdBadge" class="badge"></span></h2>
  <div class="metrics">
    <div><b id="scdCo2">—</b><span>ppm CO2</span></div>
    <div><b id="scdT">—</b><span>°C</span></div>
    <div><b id="scdRh">—</b><span>% RH</span></div>
  </div>
  <p class="note" id="scdComp"></p>
  <h3>Forced recalibration</h3>
  <p class="note">Run periodic measurement for at least 3 minutes in stable air at a known CO2 level, then apply that reference. The correction is written to the sensor EEPROM. Valid reference: 400–2000 ppm.</p>
  <form id="formFrc" class="row">
    <label>Reference ppm<input id="frcPpm" inputmode="numeric" type="number" min="400" max="2000" value="420"></label>
    <button type="submit">Run FRC</button>
  </form>
  <details>
    <summary>Settings stored in the sensor EEPROM</summary>
    <p class="note">Altitude is used only while the BMP581 is absent. With a BMP581 connected, live pressure overrides it until the SCD41 power cycle. Low-power mode is stored on the Uno, not in the sensor. Saving pauses CO2 for about 2 seconds.</p>
    <form id="formScd">
      <div class="row">
        <label>Altitude m<input id="scdAlt" inputmode="numeric" type="number" min="0" max="3000" step="1"></label>
        <label>Temperature offset °C<input id="scdOff" inputmode="decimal" type="number" min="0" max="20" step="0.01"></label>
      </div>
      <label class="chk"><input id="scdAsc" type="checkbox"> Automatic self-calibration</label>
      <div class="row" id="scdTargetWrap">
        <label>ASC target ppm<input id="scdTarget" inputmode="numeric" type="number" min="400" max="2000" step="1"></label>
      </div>
      <label class="chk"><input id="scdLp" type="checkbox"> Low-power periodic, 30 s (SCD41, stored on the Uno)</label>
      <button type="submit">Save to SCD41</button>
    </form>
  </details>
  <details>
    <summary>Diagnostics</summary>
    <pre id="scdDiag"></pre>
    <div class="row">
      <button class="ghost" id="scdTest" type="button">Self-test (10 s)</button>
      <button class="danger" id="scdFactory" type="button">Factory reset</button>
    </div>
  </details>
</section>

<section class="card" id="cardBmp" hidden>
  <h2>BMP581 <span id="bmpBadge" class="badge"></span></h2>
  <div class="metrics">
    <div><b id="bmpHpa">—</b><span>hPa</span></div>
    <div><b id="bmpT">—</b><span>°C</span></div>
    <div><b id="bmpLive">—</b><span id="bmpLiveLbl">vs start</span></div>
  </div>
  <h3>Height difference</h3>
  <p class="note">Each tap stores the current pressure. Positive height means that point is higher than the earlier one. The preview uses the same formula before you commit the point. Temperature is taken from the SHT45 when it is fresh, otherwise from the BMP581.</p>
  <div class="row">
    <button id="bmpPoint" type="button">Save point</button>
    <button class="ghost" id="bmpUndo" type="button">Undo last</button>
    <button class="ghost" id="bmpClear" type="button">Clear</button>
  </div>
  <pre id="bmpPts">No points yet.</pre>
  <details>
    <summary>Measurement settings (stored on the Uno)</summary>
    <p class="note">For a quiet height reading use pressure OSR 128x, ODR 1 Hz and a little IIR. If the effective OSR drops, the rate is too fast for that oversampling. Continuous mode ignores ODR and is noisier.</p>
    <form id="formBmp">
      <div class="row">
        <label>Pressure OSR<select id="bmpOsrP"><option value="0">1x</option><option value="1">2x</option><option value="2">4x</option><option value="3">8x</option><option value="4">16x</option><option value="5">32x</option><option value="6">64x</option><option value="7">128x</option></select></label>
        <label>Temperature OSR<select id="bmpOsrT"><option value="0">1x</option><option value="1">2x</option><option value="2">4x</option><option value="3">8x</option><option value="4">16x</option><option value="5">32x</option><option value="6">64x</option><option value="7">128x</option></select></label>
      </div>
      <div class="row">
        <label>ODR<select id="bmpOdr"><option value="29">0.5 Hz</option><option value="28">1 Hz</option><option value="27">2 Hz</option><option value="25">4 Hz</option><option value="24">5 Hz</option><option value="23">10 Hz</option><option value="21">20 Hz</option><option value="20">25 Hz</option><option value="15">50 Hz</option></select></label>
        <label>Pressure IIR<select id="bmpIirP"><option value="0">bypass</option><option value="1">1</option><option value="2">3</option><option value="3">7</option><option value="4">15</option><option value="5">31</option><option value="6">63</option><option value="7">127</option></select></label>
        <label>Temp IIR<select id="bmpIirT"><option value="0">bypass</option><option value="1">1</option><option value="2">3</option><option value="3">7</option><option value="4">15</option><option value="5">31</option><option value="6">63</option><option value="7">127</option></select></label>
      </div>
      <label>Power mode<select id="bmpMode"><option value="1">normal</option><option value="3">continuous</option></select></label>
      <button type="submit">Apply BMP581 settings</button>
    </form>
  </details>
  <details>
    <summary>Diagnostics</summary>
    <pre id="bmpDiag"></pre>
  </details>
</section>

<section class="card" id="cardSht" hidden>
  <h2>SHT45 <span id="shtBadge" class="badge"></span></h2>
  <div class="metrics">
    <div><b id="shtT">—</b><span>°C</span></div>
    <div><b id="shtRh">—</b><span>% RH</span></div>
  </div>
  <h3>Heater</h3>
  <p class="note">Use the heater to clear condensation. The pulse reading is hot and dry; trust RH again only after the recovery sample. Do not run it continuously.</p>
  <form id="formHeat" class="row">
    <label>Power<select id="heatLevel"><option value="0">low, 20 mW</option><option value="1">medium, 110 mW</option><option value="2" selected>high, 200 mW</option></select></label>
    <label>Length<select id="heatDur"><option value="0">0.1 s</option><option value="1" selected>1 s</option></select></label>
    <label>Repeats<input id="heatN" type="number" min="1" max="5" value="1"></label>
    <button type="submit">Run heater</button>
  </form>
  <details>
    <summary>Measurement settings (stored on the Uno)</summary>
    <form id="formSht" class="row">
      <label>Precision<select id="shtPrec"><option value="2">high</option><option value="1">medium</option><option value="0">low</option></select></label>
      <button type="submit">Save precision</button>
    </form>
  </details>
  <details>
    <summary>Diagnostics</summary>
    <pre id="shtDiag"></pre>
  </details>
</section>

<section class="card" id="cardSgp" hidden>
  <h2>SGP41 <span id="sgpBadge" class="badge"></span></h2>
  <div class="metrics">
    <div><b id="sgpVi">—</b><span>VOC index</span></div>
    <div><b id="sgpNi">—</b><span>NOx index</span></div>
    <div><b id="sgpVoc">—</b><span>SRAW VOC</span></div>
    <div><b id="sgpNox">—</b><span>SRAW NOx</span></div>
  </div>
  <p class="note" id="sgpNote"></p>
  <details open>
    <summary>Settings that change the reading (stored on the Uno)</summary>
    <p class="note">Compensation feeds temperature and humidity into every raw sample. The index tuning does not change SRAW. Slow learning keeps a source visible instead of recentering on it. Saving tuning restarts the index. The learned baseline is RAM only and clears on power-up.</p>
    <form id="formSgp">
      <label>Compensation<select id="sgpComp"><option value="1">SHT45, else 25 °C / 50 %</option><option value="0">Fixed 25 °C / 50 %</option><option value="2">Manual</option></select></label>
      <div class="row" id="sgpManual">
        <label>Manual °C<input id="sgpMt" type="number" step="0.01" min="-20" max="60"></label>
        <label>Manual % RH<input id="sgpMr" type="number" step="0.01" min="0" max="100"></label>
      </div>
      <h3>VOC index</h3>
      <div class="row">
        <label>Offset<input id="vo" type="number" min="1" max="250"></label>
        <label>Learn offset h<input id="vlo" type="number" min="1" max="1000"></label>
        <label>Learn gain h<input id="vlg" type="number" min="1" max="1000"></label>
      </div>
      <div class="row">
        <label>Gating min<input id="vg" type="number" min="0" max="3000"></label>
        <label>Std initial<input id="vs" type="number" min="10" max="5000"></label>
        <label>Gain<input id="vf" type="number" min="1" max="1000"></label>
      </div>
      <h3>NOx index</h3>
      <div class="row">
        <label>Offset<input id="no" type="number" min="1" max="250"></label>
        <label>Learn offset h<input id="nlo" type="number" min="1" max="1000"></label>
        <label>Learn gain h<input id="nlg" type="number" min="1" max="1000"></label>
      </div>
      <div class="row">
        <label>Gating min<input id="ng" type="number" min="0" max="3000"></label>
        <label>Std initial<input id="ns" type="number" min="10" max="5000"></label>
        <label>Gain<input id="nf" type="number" min="1" max="1000"></label>
      </div>
      <div class="row">
        <button type="submit">Save SGP41 settings</button>
        <button class="ghost" id="sgpDef" type="button">Defaults</button>
        <button class="ghost" id="sgpSlow" type="button">Slow learning</button>
        <button class="ghost" id="sgpReset" type="button">Reset index</button>
      </div>
    </form>
  </details>
  <details>
    <summary>Diagnostics</summary>
    <pre id="sgpDiag"></pre>
    <button class="ghost" id="sgpTest" type="button">Self-test</button>
  </details>
</section>

<section class="card" id="cardSps" hidden>
  <h2>SPS30 <span id="spsBadge" class="badge"></span></h2>
  <div class="metrics" id="spsMetrics"></div>
  <p class="note" id="spsCleanNote"></p>
  <div class="row">
    <button id="spsClean" type="button">Fan clean now</button>
    <button class="ghost" id="spsClr" type="button">Clear status</button>
    <button class="ghost" id="spsRst" type="button">Reset sensor</button>
  </div>
  <details>
    <summary>Settings</summary>
    <p class="note">The fan-cleaning interval is stored in the SPS30. Smoothing is a display average on the Uno and does not change the raw diagnostic values. 0 hours disables automatic cleaning.</p>
    <form id="formSps" class="row">
      <label>Auto clean hours<input id="spsHours" type="number" min="0" max="2160" step="1"></label>
      <label>Smooth samples<input id="spsSmooth" type="number" min="1" max="16" step="1"></label>
      <button type="submit">Save SPS30 settings</button>
    </form>
  </details>
  <details>
    <summary>Diagnostics</summary>
    <pre id="spsDiag"></pre>
  </details>
</section>

<footer>
  I2C at 100 kHz on D18 (SDA) and D19 (SCL). The Qwiic connector is 3.3 V and level-shifted. Height uses the hypsometric difference between stored pressures. Join the access point, then open this page at the address shown above.
</footer>
<script>
const NAMES = {0x44:'SHT4x',0x45:'SHT4x',0x46:'BMP581',0x47:'BMP581',0x59:'SGP41',0x62:'SCD4x',0x69:'SPS30'};
const OSR = ['1x','2x','4x','8x','16x','32x','64x','128x'];
const IIR = ['bypass','1','3','7','15','31','63','127'];
const ODR = {29:'0.5 Hz',28:'1 Hz',27:'2 Hz',25:'4 Hz',24:'5 Hz',23:'10 Hz',21:'20 Hz',20:'25 Hz',15:'50 Hz'};
const seen = {};
const hist = {co2:[], voc:[]};
let polling = false;

function $(id){ return document.getElementById(id); }
function num(v, d){ return (v == null || !isFinite(v)) ? '—' : Number(v).toFixed(d); }
function signed(v, d, unit){
  if (v == null || !isFinite(v)) return '';
  const n = Number(v);
  return (n > 0 ? '+' : '') + n.toFixed(d) + (unit || '');
}
function hex(v, w){
  if (v == null) return '—';
  return '0x' + (Number(v) >>> 0).toString(16).toUpperCase().padStart(w || 2, '0');
}
function setBanner(el, text, bad){
  if (!text) { el.hidden = true; el.textContent = ''; return; }
  el.hidden = false;
  el.textContent = text;
  if (el.id === 'msg') el.className = 'banner msg' + (bad ? ' bad' : '');
}
async function api(url){
  try {
    const r = await fetch(url, {cache:'no-store'});
    const j = await r.json();
    setBanner($('msg'), j.msg || (j.ok ? 'OK' : 'Failed'), j.ok === false);
    poll();
    return j;
  } catch (e) {
    setBanner($('msg'), 'No response from the bench', true);
    return null;
  }
}
function sync(name, seq, fn){
  if (seq == null || seen[name] === seq) return;
  seen[name] = seq;
  fn();
}
function setSelect(id, v){ const el = $(id); if (el && v != null) el.value = String(v); }
function badge(id, online){
  const el = $(id);
  el.textContent = online ? 'online' : 'no response';
  el.className = 'badge' + (online ? '' : ' bad');
}
function pushHist(arr, v){
  if (v == null || !isFinite(Number(v))) return;
  arr.push(Number(v));
  if (arr.length > 180) arr.shift();
}
function draw(canvas, arr, color){
  const dpr = window.devicePixelRatio || 1;
  const w = canvas.clientWidth || 300, h = canvas.clientHeight || 58;
  if (canvas.width !== Math.floor(w * dpr) || canvas.height !== Math.floor(h * dpr)) {
    canvas.width = Math.floor(w * dpr);
    canvas.height = Math.floor(h * dpr);
  }
  const g = canvas.getContext('2d');
  g.setTransform(dpr, 0, 0, dpr, 0, 0);
  g.clearRect(0, 0, w, h);
  if (arr.length < 2) return;
  let min = arr[0], max = arr[0];
  for (let i = 1; i < arr.length; i++) { if (arr[i] < min) min = arr[i]; if (arr[i] > max) max = arr[i]; }
  if (max - min < 1e-6) { min -= 1; max += 1; }
  g.strokeStyle = color; g.lineWidth = 2; g.beginPath();
  for (let i = 0; i < arr.length; i++) {
    const x = 2 + i * (w - 4) / (arr.length - 1);
    const y = h - 4 - (arr[i] - min) / (max - min) * (h - 8);
    if (i) g.lineTo(x, y); else g.moveTo(x, y);
  }
  g.stroke();
}
function co2Class(v){ if (v == null) return ''; if (v < 800) return 'ok'; if (v < 1200) return 'warn'; return 'hot'; }

function render(j){
  $('sub').textContent = (j.wifi && j.wifi.sta ? 'House ' : 'AP ') + (j.ip || '192.168.4.1') + ' · up ' + Math.floor((j.ms || 0) / 1000) + ' s';
  setBanner($('busy'), j.busy || '', false);
  if (j.msg) setBanner($('msg'), j.msg, false);
  const addrs = j.i2c || [];
  $('i2c').textContent = addrs.length
    ? 'I2C ' + addrs.map(a => hex(a, 2) + (NAMES[a] ? ' ' + NAMES[a] : '')).join('   ')
    : 'I2C: no devices. Check wiring, then rescan.';

  if (j.wifi) sync('wifi', j.wifi.seq, () => {
    $('wifiSsid').value = j.wifi.ssid || '';
    $('wifiOn').checked = !!j.wifi.on;
    $('wifiStat').textContent = j.wifi.sta
      ? ('On the house network at ' + (j.ip || '') + (j.wifi.ssid ? ('  ·  ' + j.wifi.ssid) : ''))
      : ('Own access point ' + (j.wifi.ap || 'AQC-Bench') + ' at ' + (j.ip || '192.168.4.1') + (j.wifi.ssid ? ('  ·  saved ' + j.wifi.ssid) : ''));
  });
  const scd = j.scd, bmp = j.bmp, sht = j.sht, sgp = j.sgp, sps = j.sps, ref = j.ref || {};
  if (j.led) sync('led', j.led.seq, () => {
    const m = Number(j.led.mask) || 0;
    $('ledCo2').checked = !!(m & 1);
    $('ledVoc').checked = !!(m & 2);
    $('ledNox').checked = !!(m & 4);
    $('ledPm').checked = !!(m & 8);
    $('ledP').checked = !!(m & 16);
    $('ledTh').checked = !!(m & 32);
    const mode = Number(j.led.delta);
    $('ledDelta').value = (mode >= 1 && mode <= 16) ? String(mode) : '0';
    ledDeltaUi();
  });
  $('cardScd').hidden = !scd; $('cardBmp').hidden = !bmp; $('cardSht').hidden = !sht;
  $('cardSgp').hidden = !sgp; $('cardSps').hidden = !sps;

  $('hCo2').hidden = !scd;
  if (scd && scd.co2 != null) {
    $('hCo2v').textContent = Math.round(scd.co2);
    $('hCo2v').className = co2Class(scd.co2);
    $('hCo2d').textContent = ref.on && ref.dco2 != null ? signed(ref.dco2, 0, ' vs ref') : (scd.age != null ? Math.round(scd.age) + ' s ago' : '');
    pushHist(hist.co2, scd.co2);
  }
  $('hVoc').hidden = !sgp;
  if (sgp && sgp.voc != null) {
    $('hVocv').textContent = sgp.cond > 0 ? 'cond' : sgp.voc;
    $('hVocd').textContent = sgp.cond > 0 ? (sgp.cond + ' s left') : (ref.on && ref.dvoc != null ? signed(ref.dvoc, 0, ' vs ref') : ('idx ' + (sgp.vi > 0 ? sgp.vi : 'blackout')));
    if (sgp.cond === 0) pushHist(hist.voc, sgp.voc);
  }
  $('hNox').hidden = !sgp;
  if (sgp) {
    $('hNoxv').textContent = sgp.nox == null ? '—' : sgp.nox;
    $('hNoxd').textContent = ref.on && ref.dnox != null ? signed(ref.dnox, 0, ' vs ref') : ('idx ' + (sgp.ni > 0 ? sgp.ni : 'blackout'));
  }
  $('hPm').hidden = !sps;
  if (sps && sps.mc) {
    $('hPmv').textContent = num(sps.mc[1], 1);
    $('hPmd').textContent = ref.on && ref.dpm != null ? signed(ref.dpm, 1, ' ug') : 'ug/m3';
  }
  $('hP').hidden = !bmp;
  if (bmp && bmp.hpa != null) {
    $('hPv').textContent = num(bmp.hpa, 2);
    $('hPd').textContent = bmp.liveDs != null ? signed(bmp.liveDs, 2, ' m vs start') : 'hPa';
  }
  const tShow = sht && sht.tc != null ? sht : (scd && scd.tc != null ? scd : null);
  $('hT').hidden = !tShow && !(bmp && bmp.tc != null);
  if (tShow) {
    $('hTv').textContent = num(tShow.tc, 1);
    $('hTd').textContent = num(tShow.rh, 1) + ' %';
  } else if (bmp && bmp.tc != null) {
    $('hTv').textContent = num(bmp.tc, 1);
    $('hTd').textContent = 'BMP °C';
  }
  draw($('cCo2'), hist.co2, '#9be37d');
  draw($('cVoc'), hist.voc, '#dff25a');

  if (!ref.on) $('refTxt').textContent = 'No reference marked.';
  else {
    const lines = [];
    if (ref.co2 != null) lines.push('CO2 ref ' + Math.round(ref.co2) + '   now ' + signed(ref.dco2, 0, '') + '   peak ' + (ref.maxCo2 != null ? Math.round(ref.maxCo2) : '—'));
    if (ref.voc != null) lines.push('VOC ref ' + Math.round(ref.voc) + '   now ' + signed(ref.dvoc, 0, '') + '   peak ' + (ref.maxVoc != null ? Math.round(ref.maxVoc) : '—'));
    if (ref.nox != null) lines.push('NOx ref ' + Math.round(ref.nox) + '   now ' + signed(ref.dnox, 0, '') + '   peak ' + (ref.maxNox != null ? Math.round(ref.maxNox) : '—'));
    if (ref.pm != null) lines.push('PM2.5 ref ' + Number(ref.pm).toFixed(2) + '   now ' + signed(ref.dpm, 2, ''));
    if (ref.p != null) lines.push('P ref ' + Math.round(ref.p) + ' Pa   now ' + signed(ref.dp, 0, ' Pa'));
    if (ref.t != null) lines.push('T ref ' + Number(ref.t).toFixed(1) + '   now ' + signed(ref.dt, 1, ' °C'));
    if (ref.rh != null) lines.push('RH ref ' + Number(ref.rh).toFixed(1) + '   now ' + signed(ref.drh, 1, ' %'));
    $('refTxt').textContent = lines.join('\n') || 'Reference stored, waiting for samples.';
  }

  if (scd) {
    badge('scdBadge', scd.online);
    $('scdCo2').textContent = scd.co2 == null ? '—' : Math.round(scd.co2);
    $('scdCo2').className = co2Class(scd.co2);
    $('scdT').textContent = num(scd.tc, 2);
    $('scdRh').textContent = num(scd.rh, 1);
    $('scdComp').textContent = scd.press
      ? ('Pressure compensation from BMP581: ' + (scd.hpa || '—') + ' hPa. This overrides the stored altitude.')
      : ('Altitude compensation: ' + scd.alt + ' m. Connect a BMP581 to use live pressure instead.');
    sync('scd', scd.seq, () => {
      $('scdAlt').value = scd.alt;
      $('scdOff').value = Number(scd.off).toFixed(2);
      $('scdAsc').checked = !!scd.asc;
      $('scdTarget').value = scd.asct || 400;
      $('scdLp').checked = !!scd.lp;
      $('scdTargetWrap').hidden = !scd.is41;
    });
    const frc = scd.frcOk === 2 ? 'failed' : (scd.frcOk === 1 ? (scd.frc + ' ppm') : 'not run');
    const st = scd.stestOk === 0 ? 'not run' : (scd.stestOk === 1 ? 'PASS ' + hex(scd.stest, 4) : 'FAIL ' + hex(scd.stest, 4));
    $('scdDiag').textContent = [
      'Serial        ' + (scd.sn || '—'),
      'Online        ' + (scd.online ? 'yes' : 'no') + '    samples ' + scd.samples,
      'Running       ' + (scd.run ? (scd.lowOn ? 'low-power periodic 30 s' : 'periodic 5 s') : 'idle'),
      'CO2           ' + (scd.co2 == null ? '—' : scd.co2 + ' ppm') + (scd.age != null ? '    age ' + Number(scd.age).toFixed(1) + ' s' : ''),
      'Temperature   ' + num(scd.tc, 2) + ' C    raw ' + hex(scd.tw, 4),
      'Humidity      ' + num(scd.rh, 2) + ' %    raw ' + hex(scd.rw, 4),
      'Data ready    ' + hex(scd.dr, 4),
      'Temp offset   ' + Number(scd.off).toFixed(2) + ' C',
      'Altitude      ' + scd.alt + ' m',
      'ASC           ' + (scd.asc ? 'enabled' : 'disabled') + (scd.is41 ? '    target ' + scd.asct + ' ppm' : '    target n/a (not SCD41)'),
      'Pressure in   ' + (scd.press ? scd.hpa + ' hPa' : 'altitude mode'),
      'Last FRC      ' + frc,
      'Self-test     ' + st,
      'I2C errors    ' + scd.err
    ].join('\n');
  }

  if (bmp) {
    badge('bmpBadge', bmp.online);
    $('bmpHpa').textContent = num(bmp.hpa, 3);
    $('bmpT').textContent = num(bmp.tc, 2);
    if (bmp.n > 0 && bmp.liveDs != null) {
      $('bmpLive').textContent = signed(bmp.liveDs, 3, '');
      $('bmpLiveLbl').textContent = 'm vs start';
    } else {
      $('bmpLive').textContent = '—';
      $('bmpLiveLbl').textContent = 'save a point';
    }
    const prev = bmp.n > 0 && bmp.liveDp != null ? ('Now vs previous  ' + signed(bmp.liveDp, 3, ' m') + '\n') : '';
    const start = bmp.n > 0 && bmp.liveDs != null ? ('Now vs start      ' + signed(bmp.liveDs, 3, ' m') + '\n') : '';
    let table = prev + start;
    if (!bmp.pts || !bmp.pts.length) table += 'No points yet.';
    else {
      table += '#    hPa        C      dPrev m   dStart m\n';
      bmp.pts.forEach((p, i) => {
        table += String(i + 1).padStart(2, ' ') + '  ' + Number(p[0]).toFixed(3).padStart(9, ' ')
          + '  ' + Number(p[1]).toFixed(2).padStart(6, ' ')
          + '  ' + Number(p[2]).toFixed(3).padStart(8, ' ')
          + '  ' + Number(p[3]).toFixed(3).padStart(8, ' ') + '\n';
      });
    }
    $('bmpPts').textContent = table;
    sync('bmp', bmp.seq, () => {
      setSelect('bmpOsrP', bmp.osrp); setSelect('bmpOsrT', bmp.osrt); setSelect('bmpOdr', bmp.odr);
      setSelect('bmpIirP', bmp.iirp); setSelect('bmpIirT', bmp.iirt); setSelect('bmpMode', bmp.mode);
    });
    $('bmpDiag').textContent = [
      'Address       ' + hex(bmp.addr, 2),
      'Chip / rev    ' + hex(bmp.chip, 2) + ' / ' + hex(bmp.rev, 2),
      'Online        ' + (bmp.online ? 'yes' : 'no'),
      'Pressure      ' + (bmp.p == null ? '—' : Number(bmp.p).toFixed(1) + ' Pa') + '   (' + num(bmp.hpa, 3) + ' hPa)',
      'Temperature   ' + num(bmp.tc, 2) + ' C    age ' + (bmp.age == null ? '—' : Number(bmp.age).toFixed(1) + ' s'),
      'Raw P / T     ' + hex(bmp.rawp, 6) + ' / ' + hex(bmp.rawt, 6),
      'OSR set P/T   ' + (OSR[bmp.osrp] || bmp.osrp) + ' / ' + (OSR[bmp.osrt] || bmp.osrt),
      'OSR eff P/T   ' + (OSR[bmp.effp] || bmp.effp) + ' / ' + (OSR[bmp.efft] || bmp.efft),
      'ODR           ' + (ODR[bmp.odr] || bmp.odr) + (bmp.odrok ? ' (valid)' : ' (not valid)'),
      'IIR P / T     ' + (IIR[bmp.iirp] || bmp.iirp) + ' / ' + (IIR[bmp.iirt] || bmp.iirt),
      'Power mode    ' + (bmp.mode === 3 ? 'continuous' : 'normal'),
      'CHIP_STATUS   ' + hex(bmp.cst, 2),
      'INT_STATUS    ' + hex(bmp.ist, 2) + '  DRDY ' + (bmp.ist & 1) + '  POR ' + ((bmp.ist >> 4) & 1),
      'STATUS        ' + hex(bmp.st, 2) + '  NVM_RDY ' + ((bmp.st >> 1) & 1) + '  NVM_ERR ' + ((bmp.st >> 2) & 1) + '  CMD_ERR ' + ((bmp.st >> 3) & 1),
      'DSP / IIR reg ' + hex(bmp.dsp, 2) + ' / ' + hex(bmp.iir, 2),
      'Next point T  ' + (bmp.tsrc || '—'),
      'Height points ' + bmp.n,
      'Warning       ' + (bmp.warn || 'none'),
      'I2C errors    ' + bmp.err
    ].join('\n');
  }

  if (sht) {
    badge('shtBadge', sht.online);
    $('shtT').textContent = num(sht.tc, 2);
    $('shtRh').textContent = num(sht.rh, 1);
    sync('sht', sht.seq, () => setSelect('shtPrec', sht.prec));
    const prec = ['low', 'medium', 'high'][sht.prec] || sht.prec;
    $('shtDiag').textContent = [
      'Serial        ' + (sht.sn || '—'),
      'Address       ' + hex(sht.addr, 2),
      'Online        ' + (sht.online ? 'yes' : 'no'),
      'Precision     ' + prec,
      'Temperature   ' + num(sht.tc, 2) + ' C    ticks ' + (sht.tt == null ? '—' : sht.tt),
      'Humidity      ' + num(sht.rh, 2) + ' %    ticks ' + (sht.rt == null ? '—' : sht.rt),
      'Age           ' + (sht.age == null ? '—' : Number(sht.age).toFixed(1) + ' s'),
      'Heater        ' + (sht.heat || 'idle'),
      'Heater sample ' + (sht.heated ? (num(sht.ht, 2) + ' C / ' + num(sht.hrh, 1) + ' %') : 'not run'),
      'Recovery      ' + (sht.heated ? (num(sht.recT, 2) + ' C / ' + num(sht.recRh, 1) + ' %') : '—'),
      'I2C errors    ' + sht.err
    ].join('\n');
  }

  if (sgp) {
    badge('sgpBadge', sgp.online);
    $('sgpVi').textContent = sgp.vi > 0 ? sgp.vi : (sgp.cond > 0 ? '…' : '0');
    $('sgpNi').textContent = sgp.ni > 0 ? sgp.ni : (sgp.cond > 0 ? '…' : '0');
    $('sgpVoc').textContent = sgp.voc == null ? '—' : sgp.voc;
    $('sgpNox').textContent = sgp.nox == null ? '—' : sgp.nox;
    $('sgpNote').textContent = sgp.cond > 0
      ? ('Conditioning, about ' + sgp.cond + ' s left. Do not exceed 10 s. Index output starts after conditioning plus a 45 s blackout.')
      : ('Compensation now: ' + sgp.src + ' ' + num(sgp.tc, 2) + ' °C / ' + num(sgp.rh, 1) + ' %. Index 0 means the 45 s blackout is still running.');
    sync('sgp', sgp.seq, () => {
      setSelect('sgpComp', sgp.comp);
      $('sgpMt').value = Number(sgp.mt).toFixed(2);
      $('sgpMr').value = Number(sgp.mr).toFixed(2);
      ['vo','vlo','vlg','vg','vs','vf','no','nlo','nlg','ng','ns','nf'].forEach(id => { $(id).value = sgp[id]; });
      $('sgpManual').hidden = String(sgp.comp) !== '2';
    });
    const test = sgp.testOk === 0 ? 'not run' : ((sgp.testOk === 1 ? 'PASS ' : 'FAIL ') + hex(sgp.test, 4)
      + '  bits ' + (sgp.test & 0xF).toString(2).padStart(4, '0') + ' (0 = pixel pass)');
    $('sgpDiag').textContent = [
      'Serial        ' + (sgp.sn || '—'),
      'Online        ' + (sgp.online ? 'yes' : 'no'),
      'Conditioning  ' + (sgp.cond > 0 ? sgp.cond + ' s left' : 'done'),
      'SRAW VOC      ' + (sgp.voc == null ? '—' : sgp.voc),
      'SRAW NOx      ' + (sgp.nox == null ? '—' : sgp.nox),
      'VOC index     ' + sgp.vi + '    algorithm uptime ' + num(sgp.upV, 0) + ' s',
      'NOx index     ' + sgp.ni + '    algorithm uptime ' + num(sgp.upN, 0) + ' s',
      'Comp setting  ' + ['fixed 25 C / 50 %','SHT45','manual'][sgp.comp] + '    used ' + sgp.src,
      'Comp T / RH   ' + num(sgp.tc, 2) + ' C / ' + num(sgp.rh, 1) + ' %',
      'Ticks T / RH  ' + hex(sgp.tck, 4) + ' / ' + hex(sgp.rck, 4),
      'VOC tuning    offset ' + sgp.vo + '  learn ' + sgp.vlo + '/' + sgp.vlg + ' h  gate ' + sgp.vg + ' min  std ' + sgp.vs + '  gain ' + sgp.vf,
      'NOx tuning    offset ' + sgp.no + '  learn ' + sgp.nlo + '/' + sgp.nlg + ' h  gate ' + sgp.ng + ' min  std ' + sgp.ns + '  gain ' + sgp.nf,
      'Self-test     ' + test,
      'Sample age    ' + (sgp.age == null ? '—' : Number(sgp.age).toFixed(1) + ' s'),
      'I2C errors    ' + sgp.err
    ].join('\n');
  }

  if (sps) {
    badge('spsBadge', sps.online);
    const names = ['PM1.0','PM2.5','PM4','PM10'];
    const box = $('spsMetrics');
    if (box.childElementCount !== 4) {
      box.innerHTML = names.map((n, i) => '<div><b id="spm' + i + '">—</b><span>' + n + ' ug/m3</span></div>').join('');
    }
    if (sps.mc) names.forEach((_, i) => { $('spm' + i).textContent = num(sps.mc[i], 1); });
    $('spsCleanNote').textContent = sps.cleaning
      ? 'Fan cleaning is running. Mass and number readings are not valid for about 10 seconds.'
      : ('Auto clean every ' + (sps.clean / 3600).toFixed(sps.clean % 3600 ? 1 : 0) + ' h. Display smoothing ' + sps.smooth + ' sample(s).');
    sync('sps', sps.seq, () => {
      $('spsHours').value = String(Math.round(sps.clean / 3600));
      $('spsSmooth').value = sps.smooth;
    });
    const ncN = ['0.5','1.0','2.5','4','10'];
    const mcLine = (sps.mc || []).map(v => Number(v).toFixed(2)).join('  ');
    const ncLine = (sps.nc || []).map(v => Number(v).toFixed(2)).join('  ');
    const rmc = (sps.rmc || []).map(v => Number(v).toFixed(2)).join('  ');
    const rnc = (sps.rnc || []).map(v => Number(v).toFixed(2)).join('  ');
    $('spsDiag').textContent = [
      'Serial        ' + (sps.sn || '—'),
      'Firmware      ' + (sps.fw || '—'),
      'Online        ' + (sps.online ? 'yes' : 'no'),
      'Data ready    ' + (sps.ready ? 'yes' : 'no') + (sps.age != null ? '    age ' + Number(sps.age).toFixed(1) + ' s' : ''),
      'Status        ' + hex(sps.status, 8),
      'Fan error     ' + (sps.fan ? 'YES' : 'no') + '    laser ' + (sps.laser ? 'YES' : 'no') + '    fan speed warning ' + (sps.spd ? 'YES' : 'no'),
      'Cleaning      ' + (sps.cleaning ? 'in progress' : 'idle') + '    interval ' + sps.clean + ' s',
      'Mass ug/m3    PM1 PM2.5 PM4 PM10',
      '  smoothed    ' + (mcLine || '—'),
      '  raw         ' + (rmc || '—'),
      'Number /cm3   ' + ncN.join('  '),
      '  smoothed    ' + (ncLine || '—'),
      '  raw         ' + (rnc || '—'),
      'Typical size  ' + num(sps.tps, 3) + ' um    raw ' + num(sps.rtps, 3),
      'Smoothing     ' + sps.smooth,
      'I2C errors    ' + sps.err
    ].join('\n');
  }
}

async function poll(){
  if (polling) return;
  polling = true;
  try {
    const r = await fetch('/live', {cache:'no-store'});
    render(await r.json());
  } catch (e) {
    $('sub').textContent = 'Link lost. Rejoin the access point.';
  } finally { polling = false; }
}
setInterval(poll, 1000);
poll();

$('rescan').onclick = () => api('/rescan');
$('refMark').onclick = () => api('/ref/mark');
$('refClear').onclick = () => api('/ref/clear');
$('formWifi').onsubmit = async (e) => {
  e.preventDefault();
  const q = new URLSearchParams({
    on: $('wifiOn').checked ? 1 : 0,
    ssid: $('wifiSsid').value,
    pass: $('wifiPass').value
  });
  const j = await api('/wifi/save?' + q.toString());
  if (j && j.ok) $('wifiPass').value = '';
};
$('wifiForget').onclick = () => api('/wifi/forget');
function ledDeltaUi(){
  const on = $('ledDelta').value !== '0';
  ['ledCo2','ledVoc','ledNox','ledPm','ledP','ledTh'].forEach(id => { $(id).disabled = on; });
}
$('ledDelta').onchange = ledDeltaUi;
$('formLed').onsubmit = (e) => {
  e.preventDefault();
  const q = new URLSearchParams({
    co2: $('ledCo2').checked ? 1 : 0,
    voc: $('ledVoc').checked ? 1 : 0,
    nox: $('ledNox').checked ? 1 : 0,
    pm: $('ledPm').checked ? 1 : 0,
    p: $('ledP').checked ? 1 : 0,
    th: $('ledTh').checked ? 1 : 0,
    delta: $('ledDelta').value
  });
  api('/led/save?' + q.toString());
};
$('formFrc').onsubmit = (e) => {
  e.preventDefault();
  if (!confirm('Forced recalibration overwrites the SCD41 CO2 calibration in its EEPROM. The sensor must have been in this air for at least 3 minutes. Continue?')) return;
  api('/scd/frc?ppm=' + encodeURIComponent($('frcPpm').value));
};
$('formScd').onsubmit = (e) => {
  e.preventDefault();
  const q = new URLSearchParams({
    alt: $('scdAlt').value,
    offc: Math.round(parseFloat($('scdOff').value) * 100),
    asc: $('scdAsc').checked ? 1 : 0,
    target: $('scdTarget').value || 0,
    lp: $('scdLp').checked ? 1 : 0
  });
  api('/scd/save?' + q.toString());
};
$('scdTest').onclick = () => api('/scd/test');
$('scdFactory').onclick = () => {
  if (!confirm('Factory reset clears the SCD41 offset, altitude, ASC settings and the FRC correction. Continue?')) return;
  api('/scd/factory?confirm=1');
};
$('formBmp').onsubmit = (e) => {
  e.preventDefault();
  const q = new URLSearchParams({
    osrp: $('bmpOsrP').value, osrt: $('bmpOsrT').value, odr: $('bmpOdr').value,
    iirp: $('bmpIirP').value, iirt: $('bmpIirT').value, mode: $('bmpMode').value
  });
  api('/bmp/save?' + q.toString());
};
$('bmpPoint').onclick = () => api('/bmp/point');
$('bmpUndo').onclick = () => api('/bmp/undo');
$('bmpClear').onclick = () => api('/bmp/clear');
$('formSht').onsubmit = (e) => { e.preventDefault(); api('/sht/save?prec=' + encodeURIComponent($('shtPrec').value)); };
$('formHeat').onsubmit = (e) => {
  e.preventDefault();
  const q = new URLSearchParams({ level: $('heatLevel').value, dur: $('heatDur').value, n: $('heatN').value });
  api('/sht/heat?' + q.toString());
};
$('sgpComp').onchange = () => { $('sgpManual').hidden = $('sgpComp').value !== '2'; };
function sgpQuery(){
  const ids = ['vo','vlo','vlg','vg','vs','vf','no','nlo','nlg','ng','ns','nf'];
  const q = new URLSearchParams({
    comp: $('sgpComp').value,
    mt: Math.round(parseFloat($('sgpMt').value) * 100),
    mrh: Math.round(parseFloat($('sgpMr').value) * 100)
  });
  ids.forEach(id => q.set(id, $(id).value));
  return q;
}
$('formSgp').onsubmit = (e) => { e.preventDefault(); api('/sgp/save?' + sgpQuery().toString()); };
$('sgpDef').onclick = () => api('/sgp/preset?p=0');
$('sgpSlow').onclick = () => api('/sgp/preset?p=1');
$('sgpReset').onclick = () => api('/sgp/reset');
$('sgpTest').onclick = () => api('/sgp/test');
$('formSps').onsubmit = (e) => {
  e.preventDefault();
  api('/sps/save?hours=' + encodeURIComponent($('spsHours').value) + '&smooth=' + encodeURIComponent($('spsSmooth').value));
};
$('spsClean').onclick = () => api('/sps/clean');
$('spsClr').onclick = () => api('/sps/statusclear');
$('spsRst').onclick = () => api('/sps/reset');
</script>
</body>
</html>
)AQC";

static const size_t INDEX_HTML_LEN = sizeof(INDEX_HTML) - 1;
