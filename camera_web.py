#!/usr/bin/env python3
"""Web Control Panel untuk Kamera CSI Raspberry Pi 5 + Dual-Mode ESP32-S3.

Menjalankan live streaming MJPEG + kontrol konfigurasi kamera + take foto
langsung melalui browser, sekaligus mendukung integrasi dual-mode dari ESP32-S3:
  - Opsi 2 (HTTP Lokal via WiFi): POST /api/capture dengan JSON sensor_data
  - Opsi 3 (USB Serial Offline) : listener otomatis protokol @@CAM_CAPTURE:<json>
Keduanya berbagi deduplikasi ID sehingga tidak terjadi foto ganda bila aktif bersamaan.

Contoh penggunaan:
    python3 camera_web.py
    python3 camera_web.py --port 8000 --camera 0 --serial auto
    python3 camera_web.py --serial /dev/ttyUSB0 --baud 115200
    python3 camera_web.py --serial off     # Hanya HTTP API tanpa USB Serial
    python3 camera_web.py --mock           # Mode simulasi tanpa kamera fisik
"""

from __future__ import annotations

import argparse
import json
import mimetypes
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.parse
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, Optional

from camera_controller import CameraConfig, CameraController
from esp32_bridge import CaptureCoordinator, Esp32SerialBridge


HTML_PAGE = r"""<!DOCTYPE html>
<html lang="id">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>Raspberry Pi 5 Camera Control</title>
  <style>
    :root {
      --bg: #0f172a;
      --panel: #1e293b;
      --panel-alt: #162033;
      --border: #334155;
      --text: #f1f5f9;
      --muted: #94a3b8;
      --accent: #38bdf8;
      --accent-hover: #0ea5e9;
      --success: #22c55e;
      --warn: #f59e0b;
      --danger: #ef4444;
    }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      font-family: system-ui, -apple-system, "Segoe UI", Roboto, sans-serif;
      background: var(--bg);
      color: var(--text);
      line-height: 1.4;
    }
    header {
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      justify-content: space-between;
      gap: 12px;
      padding: 12px 18px;
      background: var(--panel);
      border-bottom: 1px solid var(--border);
    }
    .brand {
      display: flex;
      align-items: center;
      gap: 10px;
    }
    .brand h1 {
      margin: 0;
      font-size: 1.05rem;
      font-weight: 700;
    }
    .badge {
      font-size: 0.75rem;
      padding: 3px 8px;
      border-radius: 999px;
      background: #0c4a6e;
      color: #bae6fd;
      border: 1px solid #0284c7;
    }
    .header-actions {
      display: flex;
      flex-wrap: wrap;
      gap: 8px;
    }
    button, select, input[type="text"], input[type="number"] {
      font: inherit;
      color: var(--text);
      background: #0f172a;
      border: 1px solid var(--border);
      border-radius: 8px;
      padding: 7px 11px;
    }
    button {
      cursor: pointer;
      font-weight: 600;
      font-size: 0.85rem;
      transition: background 0.15s, border-color 0.15s, transform 0.05s;
    }
    button:hover { border-color: var(--accent); }
    button:active { transform: translateY(1px); }
    button.primary {
      background: var(--accent);
      color: #082f49;
      border-color: var(--accent);
    }
    button.primary:hover { background: var(--accent-hover); }
    button.success {
      background: #14532d;
      color: #bbf7d0;
      border-color: #16a34a;
    }
    button.warn {
      background: #451a03;
      color: #fde68a;
      border-color: #d97706;
    }
    button.danger {
      background: #450a0a;
      color: #fecaca;
      border-color: #dc2626;
    }
    button.mini {
      padding: 4px 8px;
      font-size: 0.75rem;
    }
    .layout {
      display: grid;
      grid-template-columns: minmax(0, 1.55fr) minmax(320px, 430px);
      gap: 16px;
      padding: 16px;
      max-width: 1600px;
      margin: 0 auto;
    }
    @media (max-width: 1024px) {
      .layout { grid-template-columns: 1fr; }
    }
    .card {
      background: var(--panel);
      border: 1px solid var(--border);
      border-radius: 12px;
      overflow: hidden;
    }
    .video-wrap {
      position: relative;
      background: #020617;
      display: flex;
      align-items: center;
      justify-content: center;
      min-height: 300px;
    }
    .video-wrap img {
      width: 100%;
      height: auto;
      max-height: 70vh;
      object-fit: contain;
      display: block;
    }
    .telemetry-bar {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(110px, 1fr));
      gap: 8px;
      padding: 10px 14px;
      background: var(--panel-alt);
      border-top: 1px solid var(--border);
      font-size: 0.8rem;
    }
    .tele-item span {
      display: block;
      color: var(--muted);
      font-size: 0.7rem;
      text-transform: uppercase;
      letter-spacing: 0.04em;
    }
    .tele-item strong {
      font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
      font-size: 0.85rem;
    }
    .capture-bar {
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      justify-content: space-between;
      gap: 10px;
      padding: 12px 14px;
      border-top: 1px solid var(--border);
    }
    .capture-bar .big-btn {
      padding: 10px 18px;
      font-size: 0.95rem;
    }
    .roi-strip {
      display: flex;
      align-items: center;
      gap: 10px;
      padding: 8px 14px;
      background: #0b1220;
      border-top: 1px solid var(--border);
      font-size: 0.82rem;
      font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    }
    .swatch {
      width: 26px;
      height: 26px;
      border-radius: 6px;
      border: 1px solid #cbd5e1;
      flex-shrink: 0;
    }
    .controls-col {
      display: flex;
      flex-direction: column;
      gap: 12px;
      max-height: calc(100vh - 96px);
      overflow-y: auto;
      padding-right: 2px;
    }
    @media (max-width: 1024px) {
      .controls-col { max-height: none; }
    }
    details.section {
      background: var(--panel);
      border: 1px solid var(--border);
      border-radius: 12px;
      padding: 0;
    }
    details.section summary {
      padding: 11px 14px;
      font-weight: 700;
      font-size: 0.9rem;
      cursor: pointer;
      list-style: none;
      display: flex;
      justify-content: space-between;
      align-items: center;
      background: var(--panel-alt);
      border-radius: 12px;
    }
    details.section[open] summary {
      border-bottom: 1px solid var(--border);
      border-radius: 12px 12px 0 0;
    }
    .section-body {
      padding: 12px 14px;
      display: flex;
      flex-direction: column;
      gap: 10px;
    }
    .row {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 10px;
      font-size: 0.85rem;
    }
    .field {
      display: flex;
      flex-direction: column;
      gap: 4px;
      font-size: 0.83rem;
    }
    .field-head {
      display: flex;
      justify-content: space-between;
      align-items: center;
    }
    .field-head .val {
      font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
      color: var(--accent);
      font-size: 0.8rem;
    }
    input[type="range"] {
      width: 100%;
      accent-color: var(--accent);
      cursor: pointer;
    }
    .checkbox-row {
      display: flex;
      align-items: center;
      gap: 8px;
      font-size: 0.85rem;
      cursor: pointer;
    }
    .checkbox-row input { width: 16px; height: 16px; accent-color: var(--accent); }
    .preset-row {
      display: flex;
      flex-wrap: wrap;
      gap: 6px;
    }
    .disabled-block {
      opacity: 0.45;
      pointer-events: none;
    }
    .gallery-card {
      margin-top: 16px;
      padding: 14px;
    }
    .gallery-header {
      display: flex;
      align-items: center;
      justify-content: space-between;
      margin-bottom: 10px;
    }
    .gallery-header h2 {
      margin: 0;
      font-size: 0.95rem;
    }
    .gallery-grid {
      display: grid;
      grid-template-columns: repeat(auto-fill, minmax(170px, 1fr));
      gap: 10px;
    }
    .photo-item {
      background: var(--panel-alt);
      border: 1px solid var(--border);
      border-radius: 10px;
      overflow: hidden;
      display: flex;
      flex-direction: column;
    }
    .photo-thumb {
      height: 112px;
      background: #020617;
      display: flex;
      align-items: center;
      justify-content: center;
      overflow: hidden;
    }
    .photo-thumb img {
      width: 100%;
      height: 100%;
      object-fit: cover;
    }
    .photo-meta {
      padding: 8px;
      font-size: 0.74rem;
      display: flex;
      flex-direction: column;
      gap: 4px;
    }
    .photo-name {
      font-weight: 600;
      word-break: break-all;
    }
    .photo-sub { color: var(--muted); }
    .photo-actions {
      display: flex;
      gap: 6px;
      margin-top: 4px;
    }
    .photo-actions a {
      flex: 1;
      text-align: center;
      text-decoration: none;
      background: #0f172a;
      color: var(--accent);
      border: 1px solid var(--border);
      border-radius: 6px;
      padding: 4px 6px;
      font-size: 0.74rem;
      font-weight: 600;
    }
    .photo-actions a:hover { border-color: var(--accent); }
    .esp-card {
      margin-top: 16px;
      padding: 14px;
    }
    .esp-head {
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      justify-content: space-between;
      gap: 8px;
      margin-bottom: 10px;
    }
    .esp-head h2 {
      margin: 0;
      font-size: 0.95rem;
    }
    .pill {
      font-size: 0.72rem;
      font-weight: 700;
      padding: 3px 9px;
      border-radius: 999px;
      border: 1px solid var(--border);
      background: #0f172a;
      color: var(--muted);
    }
    .pill.ok {
      background: #14532d;
      color: #bbf7d0;
      border-color: #16a34a;
    }
    .pill.warn {
      background: #451a03;
      color: #fde68a;
      border-color: #d97706;
    }
    .esp-grid {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(140px, 1fr));
      gap: 8px;
      background: var(--panel-alt);
      border: 1px solid var(--border);
      border-radius: 10px;
      padding: 10px 12px;
      font-size: 0.8rem;
    }
    .esp-foot {
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      justify-content: space-between;
      gap: 8px;
      margin-top: 10px;
      font-size: 0.78rem;
      color: var(--muted);
    }
    .photo-tag {
      display: inline-block;
      font-size: 0.68rem;
      font-weight: 700;
      padding: 2px 6px;
      border-radius: 5px;
      background: #0c4a6e;
      color: #bae6fd;
      width: fit-content;
    }
    #toast {
      position: fixed;
      right: 18px;
      bottom: 18px;
      background: #0f172a;
      color: var(--text);
      border: 1px solid var(--accent);
      border-radius: 10px;
      padding: 10px 14px;
      font-size: 0.85rem;
      box-shadow: 0 10px 25px rgba(0,0,0,0.45);
      opacity: 0;
      pointer-events: none;
      transition: opacity 0.2s;
      z-index: 999;
      max-width: 380px;
    }
    #toast.show { opacity: 1; }
  </style>
</head>
<body>
  <header>
    <div class="brand">
      <h1>Raspberry Pi 5 Camera Control</h1>
      <span id="sensorBadge" class="badge">Memuat sensor...</span>
    </div>
    <div class="header-actions">
      <button id="btnLock" class="warn" title="Kunci Exposure & White Balance dari kondisi saat ini">Lock AE &amp; AWB</button>
      <button id="btnSaveCfg" class="success">Simpan Config</button>
      <button id="btnLoadCfg">Muat Config</button>
      <button id="btnResetCfg" class="danger">Reset Default</button>
      <button id="btnShutdownHeader" class="danger" title="Matikan Raspberry Pi 5 dengan aman sebelum mencabut daya">Matikan Raspi</button>
    </div>
  </header>

  <main class="layout">
    <section>
      <div class="card">
        <div class="video-wrap">
          <img id="liveStream" src="/stream.mjpg" alt="Live Camera Stream" />
        </div>
        <div class="telemetry-bar">
          <div class="tele-item"><span>FPS Live</span><strong id="tFps">-</strong></div>
          <div class="tele-item"><span>Exposure</span><strong id="tExp">-</strong></div>
          <div class="tele-item"><span>Gain</span><strong id="tGain">-</strong></div>
          <div class="tele-item"><span>Colour Gains (R,B)</span><strong id="tGains">-</strong></div>
          <div class="tele-item"><span>Temp / Lux</span><strong id="tTempLux">-</strong></div>
        </div>
        <div class="roi-strip">
          <div id="roiSwatch" class="swatch"></div>
          <div id="roiReadout">ROI Tengah: menunggu frame...</div>
        </div>
        <div class="capture-bar">
          <div style="display:flex; gap:8px; align-items:center; flex-wrap:wrap;">
            <button id="btnCapture" class="primary big-btn">Ambil Foto (Spasi)</button>
            <span id="lastCaptureInfo" style="font-size:0.82rem; color:var(--muted);">Siap mengambil foto</span>
          </div>
          <button id="btnRefreshGallery" class="mini">Refresh Galeri</button>
        </div>
      </div>

      <div class="card esp-card">
        <div class="esp-head">
          <h2>Integrasi ESP32-S3 (Dual-Mode: HTTP + USB Serial)</h2>
          <div style="display:flex; gap:6px; align-items:center; flex-wrap:wrap;">
            <span id="espUsbBadge" class="pill">USB: memuat...</span>
            <span id="espStatsBadge" class="pill">HTTP 0 | USB 0 | Dedup 0</span>
          </div>
        </div>
        <div class="esp-grid">
          <div class="tele-item"><span>ID Pengukuran</span><strong id="eId">-</strong></div>
          <div class="tele-item"><span>Estimasi pH</span><strong id="ePh">-</strong></div>
          <div class="tele-item"><span>Status Membran</span><strong id="eStatus">-</strong></div>
          <div class="tele-item"><span>RGB TCS34725</span><strong id="eRgb">-</strong></div>
          <div class="tele-item"><span>CIELCh (L / C / h)</span><strong id="eLch">-</strong></div>
          <div class="tele-item"><span>Suhu / RH (BME280)</span><strong id="eEnv">-</strong></div>
        </div>
        <div class="esp-foot">
          <span id="espLastInfo">Endpoint HTTP: POST /api/capture | Menunggu trigger dari ESP32-S3...</span>
          <a id="btnDownloadCsv" href="/captures/capture_log.csv" download="capture_log.csv" style="display:none; color:var(--accent); font-weight:600; text-decoration:none;">Download capture_log.csv</a>
        </div>
      </div>

      <div class="card gallery-card">
        <div class="gallery-header">
          <h2>Foto Terbaru (<span id="photoCount">0</span>)</h2>
        </div>
        <div id="galleryGrid" class="gallery-grid"></div>
      </div>
    </section>

    <aside class="controls-col">
      <details class="section" open>
        <summary>1. Pengambilan Foto &amp; Format</summary>
        <div class="section-body">
          <div class="row">
            <label for="captureFormat">Format Foto</label>
            <select id="captureFormat">
              <option value="jpg">JPG (Kompresi tinggi)</option>
              <option value="png">PNG (Lossless / Kolorimetri)</option>
              <option value="dng">DNG (RAW Sensor Bayer)</option>
            </select>
          </div>
          <label class="checkbox-row">
            <input type="checkbox" id="stillFullSensor" />
            Gunakan resolusi penuh sensor saat foto
          </label>
          <label class="checkbox-row">
            <input type="checkbox" id="saveDngWithPhoto" />
            Simpan juga file RAW (.dng) bersamaan
          </label>
          <label class="checkbox-row">
            <input type="checkbox" id="saveMetadataJson" />
            Simpan metadata foto (.json)
          </label>
          <label class="checkbox-row">
            <input type="checkbox" id="saveCaptureCsv" />
            Catat log foto &amp; sensor (capture_log.csv)
          </label>
          <div class="field">
            <div class="field-head">
              <label for="jpegQuality">Kualitas JPEG</label>
              <span class="val" id="jpegQualityVal">95</span>
            </div>
            <input type="range" id="jpegQuality" min="50" max="100" step="1" />
          </div>
          <div class="row">
            <label for="filenamePrefix">Prefix Nama File</label>
            <input type="text" id="filenamePrefix" style="width:160px;" />
          </div>
        </div>
      </details>

      <details class="section" open>
        <summary>2. Resolusi, FPS &amp; Orientasi</summary>
        <div class="section-body">
          <div class="row">
            <label for="previewSize">Resolusi Live</label>
            <select id="previewSize">
              <option value="640x480">640 x 480 (4:3)</option>
              <option value="1280x720">1280 x 720 (16:9)</option>
              <option value="1280x960">1280 x 960 (4:3)</option>
              <option value="1640x1232">1640 x 1232 (4:3)</option>
              <option value="1920x1080">1920 x 1080 (16:9)</option>
            </select>
          </div>
          <div class="field">
            <div class="field-head">
              <label for="framerate">Framerate (FPS)</label>
              <span class="val" id="framerateVal">30</span>
            </div>
            <input type="range" id="framerate" min="5" max="60" step="1" />
          </div>
          <div class="field">
            <div class="field-head">
              <label for="zoom">Digital Zoom</label>
              <span class="val" id="zoomVal">1.00x</span>
            </div>
            <input type="range" id="zoom" min="1.0" max="4.0" step="0.05" />
          </div>
          <div class="row">
            <label class="checkbox-row"><input type="checkbox" id="hflip" /> Flip Horizontal</label>
            <label class="checkbox-row"><input type="checkbox" id="vflip" /> Flip Vertical</label>
          </div>
        </div>
      </details>

      <details class="section" open>
        <summary>3. Exposure &amp; Gain</summary>
        <div class="section-body">
          <label class="checkbox-row">
            <input type="checkbox" id="aeEnable" />
            Auto Exposure (AE)
          </label>
          <div id="aeAutoBlock" class="field">
            <div class="field-head">
              <label for="exposureValue">EV Compensation</label>
              <span class="val" id="exposureValueVal">0.0</span>
            </div>
            <input type="range" id="exposureValue" min="-4.0" max="4.0" step="0.1" />
          </div>
          <div id="aeManualBlock" style="display:flex; flex-direction:column; gap:10px;">
            <div class="field">
              <div class="field-head">
                <label for="exposureTime">Shutter Speed (us)</label>
                <span class="val" id="exposureTimeVal">10000 us</span>
              </div>
              <input type="range" id="exposureTime" min="100" max="200000" step="100" />
              <div class="preset-row">
                <button type="button" class="mini exp-preset" data-us="1000">1/1000s</button>
                <button type="button" class="mini exp-preset" data-us="4000">1/250s</button>
                <button type="button" class="mini exp-preset" data-us="10000">1/100s</button>
                <button type="button" class="mini exp-preset" data-us="33333">1/30s</button>
                <button type="button" class="mini exp-preset" data-us="100000">1/10s</button>
              </div>
            </div>
            <div class="field">
              <div class="field-head">
                <label for="analogueGain">Analogue Gain (ISO)</label>
                <span class="val" id="analogueGainVal">1.00</span>
              </div>
              <input type="range" id="analogueGain" min="1.0" max="16.0" step="0.1" />
            </div>
          </div>
        </div>
      </details>

      <details class="section" open>
        <summary>4. White Balance (AWB / Manual)</summary>
        <div class="section-body">
          <label class="checkbox-row">
            <input type="checkbox" id="awbEnable" />
            Auto White Balance (AWB)
          </label>
          <div id="awbAutoBlock" class="row">
            <label for="awbMode">Mode AWB</label>
            <select id="awbMode">
              <option value="auto">Auto</option>
              <option value="daylight">Daylight</option>
              <option value="cloudy">Cloudy</option>
              <option value="indoor">Indoor</option>
              <option value="fluorescent">Fluorescent</option>
              <option value="tungsten">Tungsten</option>
              <option value="incandescent">Incandescent</option>
            </select>
          </div>
          <div id="awbManualBlock" style="display:flex; flex-direction:column; gap:10px;">
            <div class="field">
              <div class="field-head">
                <label for="colourGainRed">Red Gain</label>
                <span class="val" id="colourGainRedVal">1.60</span>
              </div>
              <input type="range" id="colourGainRed" min="0.2" max="6.0" step="0.02" />
            </div>
            <div class="field">
              <div class="field-head">
                <label for="colourGainBlue">Blue Gain</label>
                <span class="val" id="colourGainBlueVal">1.60</span>
              </div>
              <input type="range" id="colourGainBlue" min="0.2" max="6.0" step="0.02" />
            </div>
          </div>
        </div>
      </details>

      <details class="section">
        <summary>5. Image Tuning (Warna &amp; Ketajaman)</summary>
        <div class="section-body">
          <div class="field">
            <div class="field-head">
              <label for="brightness">Brightness</label>
              <span class="val" id="brightnessVal">0.00</span>
            </div>
            <input type="range" id="brightness" min="-1.0" max="1.0" step="0.05" />
          </div>
          <div class="field">
            <div class="field-head">
              <label for="contrast">Contrast</label>
              <span class="val" id="contrastVal">1.00</span>
            </div>
            <input type="range" id="contrast" min="0.0" max="4.0" step="0.05" />
          </div>
          <div class="field">
            <div class="field-head">
              <label for="saturation">Saturation</label>
              <span class="val" id="saturationVal">1.00</span>
            </div>
            <input type="range" id="saturation" min="0.0" max="4.0" step="0.05" />
          </div>
          <div class="field">
            <div class="field-head">
              <label for="sharpness">Sharpness</label>
              <span class="val" id="sharpnessVal">1.00</span>
            </div>
            <input type="range" id="sharpness" min="0.0" max="8.0" step="0.1" />
          </div>
        </div>
      </details>

      <details class="section">
        <summary>6. Probe Warna ROI (Kolorimetri)</summary>
        <div class="section-body">
          <label class="checkbox-row">
            <input type="checkbox" id="showRoiOverlay" />
            Tampilkan kotak ROI pada live stream
          </label>
          <div class="field">
            <div class="field-head">
              <label for="roiSizePx">Ukuran Kotak ROI (px)</label>
              <span class="val" id="roiSizePxVal">100 px</span>
            </div>
            <input type="range" id="roiSizePx" min="20" max="300" step="10" />
          </div>
        </div>
      </details>

      <details class="section">
        <summary>7. Sistem Raspberry Pi (Mode Headless)</summary>
        <div class="section-body">
          <div style="font-size:0.78rem; color:var(--muted);">
            Gunakan tombol di bawah untuk mematikan atau me-restart Raspberry Pi 5 dengan aman
            tanpa monitor/terminal agar SD Card dan foto terakhir tidak korup.
          </div>
          <div class="row" style="gap:8px;">
            <button id="btnRebootPi" class="warn" style="flex:1;">Reboot Raspi</button>
            <button id="btnShutdownPi" class="danger" style="flex:1;">Matikan Raspi</button>
          </div>
        </div>
      </details>
    </aside>
  </main>

  <div id="toast"></div>

  <script>
    const $ = (id) => document.getElementById(id);
    let toastTimer = null;
    let isHydrating = false;

    function showToast(msg) {
      const el = $("toast");
      el.textContent = msg;
      el.classList.add("show");
      clearTimeout(toastTimer);
      toastTimer = setTimeout(() => el.classList.remove("show"), 3200);
    }

    async function api(url, opts = {}) {
      const res = await fetch(url, {
        headers: { "Content-Type": "application/json" },
        ...opts,
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
      return data;
    }

    function fmtBytes(bytes) {
      if (bytes < 1024) return `${bytes} B`;
      if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
      return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
    }

    function fmtExposure(us) {
      if (!us) return "-";
      if (us >= 100000) return `${(us / 1000).toFixed(0)} ms (${us} us)`;
      return `1/${Math.round(1000000 / us)}s (${us} us)`;
    }

    function syncBlocks() {
      const aeOn = $("aeEnable").checked;
      $("aeAutoBlock").classList.toggle("disabled-block", !aeOn);
      $("aeManualBlock").classList.toggle("disabled-block", aeOn);

      const awbOn = $("awbEnable").checked;
      $("awbAutoBlock").classList.toggle("disabled-block", !awbOn);
      $("awbManualBlock").classList.toggle("disabled-block", awbOn);
    }

    function hydrateConfig(cfg, info, limits) {
      isHydrating = true;
      if (info) {
        const res = info.sensor_resolution ? `${info.sensor_resolution[0]}x${info.sensor_resolution[1]}` : "";
        $("sensorBadge").textContent = `${info.model} | Sensor ${res}${info.mock ? " [MOCK]" : ""}`;
      }
      if (limits && limits.AnalogueGain) {
        $("analogueGain").min = limits.AnalogueGain.min;
        $("analogueGain").max = Math.min(32, limits.AnalogueGain.max);
      }

      $("captureFormat").value = cfg.capture_format;
      $("stillFullSensor").checked = cfg.still_use_full_sensor;
      $("saveDngWithPhoto").checked = cfg.save_dng_with_photo;
      $("saveMetadataJson").checked = cfg.save_metadata_json;
      $("saveCaptureCsv").checked = cfg.save_capture_csv !== false;
      $("jpegQuality").value = cfg.jpeg_quality;
      $("jpegQualityVal").textContent = cfg.jpeg_quality;
      $("filenamePrefix").value = cfg.filename_prefix;

      const sizeKey = `${cfg.preview_size[0]}x${cfg.preview_size[1]}`;
      if ([...$("previewSize").options].some((o) => o.value === sizeKey)) {
        $("previewSize").value = sizeKey;
      }
      $("framerate").value = cfg.framerate;
      $("framerateVal").textContent = `${cfg.framerate} fps`;
      $("zoom").value = cfg.zoom;
      $("zoomVal").textContent = `${Number(cfg.zoom).toFixed(2)}x`;
      $("hflip").checked = cfg.hflip;
      $("vflip").checked = cfg.vflip;

      $("aeEnable").checked = cfg.ae_enable;
      $("exposureValue").value = cfg.exposure_value;
      $("exposureValueVal").textContent = Number(cfg.exposure_value).toFixed(1);
      $("exposureTime").value = cfg.exposure_time;
      $("exposureTimeVal").textContent = fmtExposure(cfg.exposure_time);
      $("analogueGain").value = cfg.analogue_gain;
      $("analogueGainVal").textContent = Number(cfg.analogue_gain).toFixed(2);

      $("awbEnable").checked = cfg.awb_enable;
      $("awbMode").value = cfg.awb_mode;
      $("colourGainRed").value = cfg.colour_gain_red;
      $("colourGainRedVal").textContent = Number(cfg.colour_gain_red).toFixed(2);
      $("colourGainBlue").value = cfg.colour_gain_blue;
      $("colourGainBlueVal").textContent = Number(cfg.colour_gain_blue).toFixed(2);

      $("brightness").value = cfg.brightness;
      $("brightnessVal").textContent = Number(cfg.brightness).toFixed(2);
      $("contrast").value = cfg.contrast;
      $("contrastVal").textContent = Number(cfg.contrast).toFixed(2);
      $("saturation").value = cfg.saturation;
      $("saturationVal").textContent = Number(cfg.saturation).toFixed(2);
      $("sharpness").value = cfg.sharpness;
      $("sharpnessVal").textContent = Number(cfg.sharpness).toFixed(1);

      $("showRoiOverlay").checked = cfg.show_roi_overlay;
      $("roiSizePx").value = cfg.roi_size_px;
      $("roiSizePxVal").textContent = `${cfg.roi_size_px} px`;

      syncBlocks();
      isHydrating = false;
    }

    let pendingPatch = {};
    let patchTimer = null;
    function pushConfig(patch, immediate = false) {
      if (isHydrating) return;
      Object.assign(pendingPatch, patch);
      clearTimeout(patchTimer);
      const send = async () => {
        const body = pendingPatch;
        pendingPatch = {};
        try {
          const res = await api("/api/config", { method: "POST", body: JSON.stringify(body) });
          hydrateConfig(res.config, null, null);
        } catch (err) {
          showToast(`Gagal ubah config: ${err.message}`);
        }
      };
      if (immediate) send();
      else patchTimer = setTimeout(send, 90);
    }

    function bindRange(id, key, valId, fmtFn, parseFn = parseFloat) {
      $(id).addEventListener("input", () => {
        const v = parseFn($(id).value);
        $(valId).textContent = fmtFn(v);
        pushConfig({ [key]: v });
      });
    }

    function bindCheck(id, key) {
      $(id).addEventListener("change", () => {
        syncBlocks();
        pushConfig({ [key]: $(id).checked }, true);
      });
    }

    let lastKnownTotalCaptures = -1;

    function updateEspPanel(esp) {
      if (!esp) return;
      const usb = esp.serial || {};
      const badge = $("espUsbBadge");
      badge.className = "pill";
      if (!usb.enabled) {
        badge.textContent = "USB: Nonaktif";
      } else if (!usb.pyserial_available) {
        badge.textContent = "USB: pyserial belum terpasang";
        badge.classList.add("warn");
      } else if (usb.connected) {
        badge.textContent = `USB Terhubung (${usb.port})`;
        badge.classList.add("ok");
      } else {
        badge.textContent = `USB Menunggu (${usb.port_spec})`;
        badge.classList.add("warn");
      }

      const st = esp.stats || {};
      $("espStatsBadge").textContent = `HTTP ${st.http || 0} | USB ${st.serial || 0} | Dedup ${st.dedup_skipped || 0}`;

      const sd = esp.last_sensor_data;
      if (sd) {
        $("eId").textContent = sd.id || "-";
        $("ePh").textContent = sd.pH != null ? Number(sd.pH).toFixed(2) : "-";
        $("eStatus").textContent = sd.status || "-";
        $("eRgb").textContent = sd.R != null ? `${sd.R}, ${sd.G}, ${sd.B}` : "-";
        $("eLch").textContent = sd.L != null ? `${Number(sd.L).toFixed(1)} / ${Number(sd.C).toFixed(1)} / ${Number(sd.h).toFixed(1)}°` : "-";
        $("eEnv").textContent = sd.temp_c != null ? `${sd.temp_c}°C / ${sd.rh_pct}%` : "-";
      }

      const cap = esp.last_capture;
      if (cap && cap.filename) {
        $("espLastInfo").textContent = `Foto terakhir [${esp.last_trigger_source || "-"}]: ${cap.filename}`;
      }
      $("btnDownloadCsv").style.display = esp.has_csv ? "inline" : "none";

      // Otomatis refresh galeri bila ESP32 baru memicu pengambilan foto
      if (typeof st.total === "number") {
        if (lastKnownTotalCaptures >= 0 && st.total > lastKnownTotalCaptures) {
          refreshGallery();
        }
        lastKnownTotalCaptures = st.total;
      }
    }

    async function refreshStatus(hydrate = false) {
      try {
        const data = await api("/api/status");
        if (hydrate) hydrateConfig(data.config, data.camera_info, data.limits);
        const l = data.live || {};
        $("tFps").textContent = l.fps ? `${l.fps} fps` : "-";
        $("tExp").textContent = fmtExposure(l.exposure_time);
        $("tGain").textContent = l.analogue_gain != null ? `${l.analogue_gain}x` : "-";
        $("tGains").textContent = l.colour_gains ? `${l.colour_gains[0]}, ${l.colour_gains[1]}` : "-";
        const tempStr = l.colour_temperature ? `${l.colour_temperature}K` : "-";
        const luxStr = l.lux != null ? `${l.lux} lx` : "-";
        $("tTempLux").textContent = `${tempStr} / ${luxStr}`;

        if (l.roi) {
          $("roiSwatch").style.background = l.roi.hex;
          $("roiReadout").textContent =
            `ROI Tengah: RGB(${l.roi.rgb.join(", ")}) | HEX ${l.roi.hex} | HSV(${l.roi.hsv[0]}°, ${l.roi.hsv[1]}%, ${l.roi.hsv[2]}%)`;
        }
        if (data.esp32) updateEspPanel(data.esp32);
      } catch (e) {
        // Abaikan error polling sementara saat kamera reconfigure
      }
    }

    async function refreshGallery() {
      try {
        const data = await api("/api/photos");
        const photos = data.photos || [];
        $("photoCount").textContent = photos.length;
        const grid = $("galleryGrid");
        grid.innerHTML = "";
        if (!photos.length) {
          grid.innerHTML = `<div style="color:var(--muted); font-size:0.85rem;">Belum ada foto tersimpan.</div>`;
          return;
        }
        for (const p of photos) {
          const item = document.createElement("div");
          item.className = "photo-item";
          const url = `/captures/${encodeURIComponent(p.filename)}`;
          const thumbHtml =
            p.ext === "dng"
              ? `<div style="color:#fbbf24; font-weight:700;">RAW DNG</div>`
              : `<img src="${url}" loading="lazy" alt="${p.filename}" />`;
          const tagParts = [];
          if (p.sensor_summary && p.sensor_summary.pH != null) {
            tagParts.push(`pH ${Number(p.sensor_summary.pH).toFixed(2)}`);
          }
          if (p.sensor_summary && p.sensor_summary.status) {
            tagParts.push(p.sensor_summary.status);
          }
          if (p.trigger_source) {
            tagParts.push(p.trigger_source);
          }
          const tagHtml = tagParts.length
            ? `<div class="photo-tag">${tagParts.join(" &bull; ")}</div>`
            : "";
          item.innerHTML = `
            <div class="photo-thumb">${thumbHtml}</div>
            <div class="photo-meta">
              <div class="photo-name">${p.filename}</div>
              ${tagHtml}
              <div class="photo-sub">${fmtBytes(p.size_bytes)} &bull; ${p.modified}</div>
              <div class="photo-actions">
                <a href="${url}" download="${p.filename}">Download</a>
                ${p.has_metadata ? `<a href="/captures/${encodeURIComponent(p.metadata_file)}" target="_blank">JSON</a>` : ""}
                <button class="mini danger" data-del="${p.filename}">Hapus</button>
              </div>
            </div>
          `;
          grid.appendChild(item);
        }
        grid.querySelectorAll("button[data-del]").forEach((btn) => {
          btn.addEventListener("click", async () => {
            const fname = btn.getAttribute("data-del");
            try {
              await api(`/api/photos/${encodeURIComponent(fname)}`, { method: "DELETE" });
              showToast(`Foto dihapus: ${fname}`);
              refreshGallery();
            } catch (err) {
              showToast(`Gagal hapus: ${err.message}`);
            }
          });
        });
      } catch (err) {
        showToast(`Gagal memuat galeri: ${err.message}`);
      }
    }

    async function takePhoto() {
      const btn = $("btnCapture");
      btn.disabled = true;
      btn.textContent = "Mengambil foto...";
      try {
        const res = await api("/api/capture", { method: "POST", body: JSON.stringify({ source: "web" }) });
        const info = res.capture;
        const resTxt = info.resolution ? `${info.resolution[0]}x${info.resolution[1]}` : "";
        $("lastCaptureInfo").textContent = `Tersimpan: ${info.filename} (${resTxt}, ${fmtBytes(info.size_bytes)})`;
        showToast(`Foto tersimpan: ${info.files.join(", ")}`);
        refreshGallery();
      } catch (err) {
        showToast(`Gagal ambil foto: ${err.message}`);
      } finally {
        btn.disabled = false;
        btn.textContent = "Ambil Foto (Spasi)";
      }
    }

    // Bind semua kontrol
    bindCheck("stillFullSensor", "still_use_full_sensor");
    bindCheck("saveDngWithPhoto", "save_dng_with_photo");
    bindCheck("saveMetadataJson", "save_metadata_json");
    bindCheck("saveCaptureCsv", "save_capture_csv");
    bindCheck("hflip", "hflip");
    bindCheck("vflip", "vflip");
    bindCheck("aeEnable", "ae_enable");
    bindCheck("awbEnable", "awb_enable");
    bindCheck("showRoiOverlay", "show_roi_overlay");

    $("captureFormat").addEventListener("change", () =>
      pushConfig({ capture_format: $("captureFormat").value }, true)
    );
    $("previewSize").addEventListener("change", () =>
      pushConfig({ preview_size: $("previewSize").value }, true)
    );
    $("awbMode").addEventListener("change", () =>
      pushConfig({ awb_mode: $("awbMode").value }, true)
    );
    $("filenamePrefix").addEventListener("change", () =>
      pushConfig({ filename_prefix: $("filenamePrefix").value }, true)
    );

    bindRange("jpegQuality", "jpeg_quality", "jpegQualityVal", (v) => `${v}`, parseInt);
    bindRange("framerate", "framerate", "framerateVal", (v) => `${v} fps`, parseFloat);
    bindRange("zoom", "zoom", "zoomVal", (v) => `${v.toFixed(2)}x`, parseFloat);
    bindRange("exposureValue", "exposure_value", "exposureValueVal", (v) => v.toFixed(1), parseFloat);
    bindRange("exposureTime", "exposure_time", "exposureTimeVal", fmtExposure, parseInt);
    bindRange("analogueGain", "analogue_gain", "analogueGainVal", (v) => v.toFixed(2), parseFloat);
    bindRange("colourGainRed", "colour_gain_red", "colourGainRedVal", (v) => v.toFixed(2), parseFloat);
    bindRange("colourGainBlue", "colour_gain_blue", "colourGainBlueVal", (v) => v.toFixed(2), parseFloat);
    bindRange("brightness", "brightness", "brightnessVal", (v) => v.toFixed(2), parseFloat);
    bindRange("contrast", "contrast", "contrastVal", (v) => v.toFixed(2), parseFloat);
    bindRange("saturation", "saturation", "saturationVal", (v) => v.toFixed(2), parseFloat);
    bindRange("sharpness", "sharpness", "sharpnessVal", (v) => v.toFixed(1), parseFloat);
    bindRange("roiSizePx", "roi_size_px", "roiSizePxVal", (v) => `${v} px`, parseInt);

    document.querySelectorAll(".exp-preset").forEach((btn) => {
      btn.addEventListener("click", () => {
        const us = parseInt(btn.dataset.us, 10);
        $("exposureTime").value = us;
        $("exposureTimeVal").textContent = fmtExposure(us);
        pushConfig({ ae_enable: false, exposure_time: us }, true);
      });
    });

    $("btnCapture").addEventListener("click", takePhoto);
    $("btnRefreshGallery").addEventListener("click", refreshGallery);

    $("btnLock").addEventListener("click", async () => {
      try {
        const res = await api("/api/lock-ae-awb", { method: "POST", body: "{}" });
        hydrateConfig(res.config, null, null);
        showToast("AE & AWB dikunci ke mode manual!");
      } catch (err) {
        showToast(`Gagal lock AE/AWB: ${err.message}`);
      }
    });

    $("btnSaveCfg").addEventListener("click", async () => {
      try {
        const res = await api("/api/config/save", { method: "POST", body: "{}" });
        showToast(`Konfigurasi disimpan ke ${res.path}`);
      } catch (err) {
        showToast(`Gagal simpan config: ${err.message}`);
      }
    });

    $("btnLoadCfg").addEventListener("click", async () => {
      try {
        const res = await api("/api/config/load", { method: "POST", body: "{}" });
        hydrateConfig(res.config, null, null);
        showToast("Konfigurasi dimuat dari file.");
      } catch (err) {
        showToast(`Gagal muat config: ${err.message}`);
      }
    });

    $("btnResetCfg").addEventListener("click", async () => {
      try {
        const res = await api("/api/config/reset", { method: "POST", body: "{}" });
        hydrateConfig(res.config, null, null);
        showToast("Konfigurasi dikembalikan ke default.");
      } catch (err) {
        showToast(`Gagal reset config: ${err.message}`);
      }
    });

    async function requestSystemPower(action) {
      const isShutdown = action === "shutdown";
      const confirmMsg = isShutdown
        ? "Matikan Raspberry Pi 5 dengan aman?\n\nSetelah klik OK, tunggu ~15 detik sampai lampu LED hijau Raspi berhenti berkedip sebelum mencabut kabel daya."
        : "Restart (reboot) Raspberry Pi 5 sekarang?\n\nServer kamera akan otomatis aktif kembali setelah Raspi selesai booting (~20 detik).";
      if (!confirm(confirmMsg)) return;
      try {
        const res = await api(`/api/system/${action}`, {
          method: "POST",
          body: JSON.stringify({ confirm: true }),
        });
        showToast(res.message || (isShutdown ? "Raspberry Pi sedang dimatikan..." : "Raspberry Pi sedang reboot..."));
        $("lastCaptureInfo").textContent = res.message || "Perintah sistem dikirim.";
      } catch (err) {
        showToast(`Gagal ${action}: ${err.message}`);
      }
    }

    $("btnShutdownHeader").addEventListener("click", () => requestSystemPower("shutdown"));
    $("btnShutdownPi").addEventListener("click", () => requestSystemPower("shutdown"));
    $("btnRebootPi").addEventListener("click", () => requestSystemPower("reboot"));

    document.addEventListener("keydown", (e) => {
      if (e.code === "Space" && !["INPUT", "SELECT", "TEXTAREA"].includes(document.activeElement.tagName)) {
        e.preventDefault();
        takePhoto();
      }
    });

    // Inisialisasi awal
    refreshStatus(true);
    refreshGallery();
    setInterval(() => refreshStatus(false), 1000);
  </script>
</body>
</html>
"""


def get_local_ip() -> str:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"


def _schedule_host_power_action(
    action: str,
    controller: CameraController,
    serial_bridge: Optional[Esp32SerialBridge],
    delay_s: float = 1.2,
) -> None:
    """Tutup kamera + flush disk lalu jalankan systemctl poweroff/reboot di background."""
    sys_cmd = "poweroff" if action == "shutdown" else "reboot"

    def _worker() -> None:
        time.sleep(delay_s)
        try:
            if serial_bridge is not None:
                serial_bridge.stop()
        except Exception:
            pass
        try:
            controller.stop()
        except Exception:
            pass
        if hasattr(os, "sync"):
            try:
                os.sync()
            except Exception:
                pass

        candidates = []
        for p in ("/usr/bin/systemctl", "/bin/systemctl"):
            if Path(p).is_file() and p not in candidates:
                candidates.append(p)
        found = shutil.which("systemctl")
        if found and found not in candidates:
            candidates.append(found)

        cmds = [[ "sudo", "-n", p, sys_cmd ] for p in candidates]
        cmds.extend([[ p, sys_cmd ] for p in candidates])
        cmds.append(["sudo", "-n", "/usr/sbin/shutdown", "-h" if action == "shutdown" else "-r", "now"])

        for cmd in cmds:
            try:
                proc = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
                if proc.returncode == 0:
                    return
            except Exception:
                continue

        print(
            f"[SYSTEM] Gagal menjalankan {sys_cmd}. Jalankan ./install_autostart.sh di Raspberry Pi "
            "agar izin sudoers tanpa password untuk Safe Shutdown aktif.",
            file=sys.stderr,
        )

    threading.Thread(target=_worker, name=f"SystemPower-{action}", daemon=True).start()


def make_handler(
    controller: CameraController,
    coordinator: Optional[CaptureCoordinator] = None,
    serial_bridge: Optional[Esp32SerialBridge] = None,
) -> type[BaseHTTPRequestHandler]:
    active_coordinator = coordinator or CaptureCoordinator(controller)

    class CameraRequestHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:
            # Kurangi spam log untuk polling /api/status
            if args and isinstance(args[0], str) and "/api/status" in args[0]:
                return
            super().log_message(format, *args)

        def _send_json(self, payload: Dict[str, Any], status: int = HTTPStatus.OK) -> None:
            body = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _read_json_body(self) -> Dict[str, Any]:
            length = int(self.headers.get("Content-Length", "0") or 0)
            if length <= 0:
                return {}
            raw = self.rfile.read(length)
            return json.loads(raw.decode("utf-8"))

        def do_GET(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path

            if path in ("/", "/index.html"):
                body = HTML_PAGE.encode("utf-8")
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return

            if path == "/stream.mjpg":
                self._serve_mjpeg()
                return

            if path == "/api/status":
                status_payload = controller.get_live_status()
                esp_summary = active_coordinator.get_summary()
                esp_summary["serial"] = (
                    serial_bridge.get_status(include_logs=False)
                    if serial_bridge is not None
                    else {"enabled": False, "connected": False}
                )
                status_payload["esp32"] = esp_summary
                self._send_json(status_payload)
                return

            if path == "/api/esp32":
                esp_detail = active_coordinator.get_summary()
                esp_detail["serial"] = (
                    serial_bridge.get_status(include_logs=True)
                    if serial_bridge is not None
                    else {"enabled": False, "connected": False, "recent_logs": []}
                )
                self._send_json(esp_detail)
                return

            if path == "/api/photos":
                self._send_json({"photos": controller.list_captures(limit=40)})
                return

            if path.startswith("/captures/"):
                fname = urllib.parse.unquote(path[len("/captures/") :])
                target = controller.resolve_capture_path(fname)
                if target is None:
                    self._send_json({"error": "File tidak ditemukan"}, HTTPStatus.NOT_FOUND)
                    return
                data = target.read_bytes()
                ctype = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
                return

            self._send_json({"error": "Endpoint tidak ditemukan"}, HTTPStatus.NOT_FOUND)

        def do_POST(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            try:
                body = self._read_json_body()
                if path == "/api/config":
                    updated = controller.update_config(body)
                    self._send_json({"ok": True, "config": updated})
                    return

                if path == "/api/capture":
                    sensor_data = (
                        body.get("sensor_data")
                        if isinstance(body.get("sensor_data"), dict)
                        else None
                    )
                    default_src = "http" if (sensor_data or body.get("entry_id")) else "web"
                    result, deduplicated = active_coordinator.trigger_capture(
                        filename=body.get("filename"),
                        fmt=body.get("format"),
                        use_full_res=body.get("use_full_res"),
                        save_dng=body.get("save_dng"),
                        save_metadata=body.get("save_metadata"),
                        sensor_data=sensor_data,
                        entry_id=body.get("entry_id"),
                        source=body.get("source") or default_src,
                    )
                    self._send_json(
                        {"ok": True, "deduplicated": deduplicated, "capture": result}
                    )
                    return

                if path == "/api/esp32/cmd":
                    if serial_bridge is None or not serial_bridge.enabled:
                        self._send_json(
                            {"error": "USB Serial bridge tidak aktif"},
                            HTTPStatus.BAD_REQUEST,
                        )
                        return
                    cmd = str(body.get("cmd", "")).strip()
                    if not cmd:
                        self._send_json({"error": "Field 'cmd' kosong"}, HTTPStatus.BAD_REQUEST)
                        return
                    sent = serial_bridge.send_command(cmd)
                    if sent:
                        self._send_json({"ok": True, "cmd": cmd})
                    else:
                        self._send_json(
                            {"error": "ESP32 tidak terhubung di USB Serial"},
                            HTTPStatus.SERVICE_UNAVAILABLE,
                        )
                    return

                if path == "/api/lock-ae-awb":
                    updated = controller.lock_ae_awb()
                    self._send_json({"ok": True, "config": updated})
                    return

                if path == "/api/config/save":
                    saved = controller.save_config()
                    self._send_json({"ok": True, "path": str(saved)})
                    return

                if path == "/api/config/load":
                    loaded = controller.load_config()
                    self._send_json({"ok": True, "config": loaded})
                    return

                if path == "/api/config/reset":
                    reset_cfg = controller.reset_defaults()
                    self._send_json({"ok": True, "config": reset_cfg})
                    return

                if path in ("/api/system/shutdown", "/api/system/reboot"):
                    action = "shutdown" if path.endswith("/shutdown") else "reboot"
                    if body.get("confirm") is not True:
                        self._send_json(
                            {"error": "Konfirmasi diperlukan (kirim {\"confirm\": true})"},
                            HTTPStatus.BAD_REQUEST,
                        )
                        return
                    if controller.mock or not sys.platform.startswith("linux"):
                        self._send_json(
                            {
                                "ok": True,
                                "simulated": True,
                                "action": action,
                                "message": f"[SIMULASI] Perintah {action} diterima (tidak mematikan perangkat non-Linux/mock).",
                            }
                        )
                        return

                    _schedule_host_power_action(action, controller, serial_bridge)
                    msg = (
                        "Kamera ditutup & data disinkronkan. Raspberry Pi 5 akan mati dalam ~3 detik — "
                        "tunggu LED hijau berhenti berkedip sebelum mencabut daya."
                        if action == "shutdown"
                        else "Kamera ditutup & data disinkronkan. Raspberry Pi 5 sedang reboot (~20 detik)..."
                    )
                    self._send_json({"ok": True, "simulated": False, "action": action, "message": msg})
                    return

                self._send_json({"error": "Endpoint tidak ditemukan"}, HTTPStatus.NOT_FOUND)
            except Exception as exc:
                self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)

        def do_DELETE(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            if path.startswith("/api/photos/"):
                fname = urllib.parse.unquote(path[len("/api/photos/") :])
                ok = controller.delete_capture(fname)
                if ok:
                    self._send_json({"ok": True, "deleted": fname})
                else:
                    self._send_json({"error": "File tidak ditemukan"}, HTTPStatus.NOT_FOUND)
                return
            self._send_json({"error": "Endpoint tidak ditemukan"}, HTTPStatus.NOT_FOUND)

        def _serve_mjpeg(self) -> None:
            self.send_response(HTTPStatus.OK)
            self.send_header("Age", "0")
            self.send_header("Cache-Control", "no-cache, private")
            self.send_header("Pragma", "no-cache")
            self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=FRAME")
            self.end_headers()

            last_seq = -1
            try:
                while True:
                    jpeg, seq = controller.wait_for_jpeg(last_seq, timeout=2.0)
                    if jpeg is None or seq == last_seq:
                        continue
                    last_seq = seq
                    self.wfile.write(b"--FRAME\r\n")
                    self.wfile.write(b"Content-Type: image/jpeg\r\n")
                    self.wfile.write(f"Content-Length: {len(jpeg)}\r\n\r\n".encode("ascii"))
                    self.wfile.write(jpeg)
                    self.wfile.write(b"\r\n")
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                pass

    return CameraRequestHandler


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Web Control Panel Live Stream & Capture untuk Kamera Raspberry Pi 5"
    )
    parser.add_argument("--host", default="0.0.0.0", help="Alamat bind server (default: 0.0.0.0)")
    parser.add_argument("--port", type=int, default=8000, help="Port HTTP (default: 8000)")
    parser.add_argument("--camera", type=int, default=None, help="Indeks kamera CSI (0 atau 1)")
    parser.add_argument(
        "--config",
        default="camera_config.json",
        help="Path file konfigurasi JSON (default: camera_config.json)",
    )
    parser.add_argument(
        "--serial",
        default="auto",
        help="Port USB Serial ESP32-S3: 'auto', path mis. '/dev/ttyUSB0'/'COM3', atau 'off' (default: auto)",
    )
    parser.add_argument(
        "--baud",
        type=int,
        default=115200,
        help="Baudrate USB Serial ESP32-S3 (default: 115200)",
    )
    parser.add_argument(
        "--mock",
        action="store_true",
        help="Jalankan mode simulasi tanpa kamera fisik (untuk testing)",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    cfg = CameraConfig.load(args.config)
    if args.camera is not None:
        cfg.camera_index = args.camera

    controller = CameraController(config=cfg, config_path=args.config, mock=args.mock)
    controller.start(start_grabber=True)

    coordinator = CaptureCoordinator(controller)
    serial_bridge = Esp32SerialBridge(coordinator, port=args.serial, baudrate=args.baud)
    serial_bridge.start()

    server = ThreadingHTTPServer(
        (args.host, args.port), make_handler(controller, coordinator, serial_bridge)
    )
    server.daemon_threads = True

    local_ip = get_local_ip()
    print("=" * 64)
    print("  Raspberry Pi 5 Camera Web Control Panel AKTIF (Dual-Mode)")
    print(f"  Sensor     : {controller.camera_info['model']}")
    print(f"  Lokal Pi   : http://localhost:{args.port}")
    print(f"  Jaringan   : http://{local_ip}:{args.port}")
    print(f"  HTTP API   : POST http://{local_ip}:{args.port}/api/capture")
    print(f"  USB Serial : {args.serial} @ {args.baud} baud")
    print(f"  Folder Foto: {Path(controller.config.output_dir).resolve()}")
    print("  Tekan Ctrl+C untuk berhenti.")
    print("=" * 64)

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nMenghentikan server kamera...")
    finally:
        serial_bridge.stop()
        server.server_close()
        controller.stop()
        print("Kamera ditutup dengan aman.")


if __name__ == "__main__":
    main()
