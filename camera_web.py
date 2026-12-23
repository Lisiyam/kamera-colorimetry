#!/usr/bin/env python3
"""Web Control Panel Terpadu (Standalone Offline) — Raspberry Pi 5 + ESP32-S3.

Satu halaman web untuk seluruh alat kolorimetri & kamera membran (100% tanpa internet):
  - Tab 1 (Kontrol & Sensor) : Kontrol ESP32-S3 via USB Serial (Start/Stop/Scan 1x/
                               Warm-up/Kalibrasi WHITE-DARK/Interval), pembacaan pH,
                               warna swatch, CIELCh, BME280, live preview mini, & Serial Monitor.
  - Tab 2 (Kamera & Galeri)  : Live streaming MJPEG, Lock AE & AWB, slider Exposure/WB/
                               Zoom/Flip/ROI, simpan/muat config, & galeri foto.
  - Tab 3 (Data & Unduh)     : Database lokal SQLite, manajemen Sesi Pengujian, grafik tren pH,
                               tabel riwayat, & unduh CSV / ZIP (CSV + semua foto + metadata).
  - Tab 4 (Sistem Raspi)     : Auto sync jam dari browser, pindah mode WiFi Access Point
                               (FreshScan-Colorimetry) <-> WiFi Internet, info SD Card,
                               dan Safe Shutdown / Reboot Raspberry Pi 5.

Contoh penggunaan:
    python3 camera_web.py
    python3 camera_web.py --port 8000 --camera 0 --serial auto
    python3 camera_web.py --mock   # Mode simulasi tanpa kamera fisik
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
from datetime import datetime
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Tuple

from camera_controller import CameraConfig, CameraController
from data_store import DataStore
from esp32_bridge import CaptureCoordinator, Esp32SerialBridge


APP_DIR = Path(__file__).resolve().parent


HTML_PAGE = r"""<!DOCTYPE html>
<html lang="id">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>FreshScan Colorimetry Console</title>
  <style>
    :root {
      --bg: #0b1220;
      --panel: #131f33;
      --panel-alt: #0f1929;
      --panel-soft: #1a2942;
      --border: #263854;
      --text: #f1f5f9;
      --muted: #94a3b8;
      --accent: #38bdf8;
      --accent-hover: #0ea5e9;
      --ok: #22c55e;
      --warn: #f59e0b;
      --bad: #ef4444;
      --doubt: #a78bfa;
      --term: #070d17;
      --mono: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
      --sans: system-ui, -apple-system, "Segoe UI", Roboto, sans-serif;
    }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      font-family: var(--sans);
      background: var(--bg);
      color: var(--text);
      line-height: 1.45;
    }
    header {
      position: sticky;
      top: 0;
      z-index: 40;
      background: rgba(19, 31, 51, 0.96);
      backdrop-filter: blur(8px);
      border-bottom: 1px solid var(--border);
    }
    .topbar {
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      justify-content: space-between;
      gap: 10px;
      padding: 10px 18px;
      max-width: 1600px;
      margin: 0 auto;
    }
    .brand {
      display: flex;
      align-items: center;
      gap: 10px;
      flex-wrap: wrap;
    }
    .brand h1 {
      margin: 0;
      font-size: 1.05rem;
      font-weight: 700;
      letter-spacing: -0.01em;
    }
    .pills {
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      gap: 6px;
    }
    .pill {
      font-family: var(--mono);
      font-size: 0.72rem;
      font-weight: 600;
      padding: 3px 9px;
      border-radius: 999px;
      border: 1px solid var(--border);
      background: var(--bg);
      color: var(--muted);
    }
    .pill.ok { background: #0f3a24; color: #86efac; border-color: #16a34a; }
    .pill.warn { background: #3f2206; color: #fde68a; border-color: #d97706; }
    .pill.bad { background: #450a0a; color: #fecaca; border-color: #dc2626; }
    .pill.info { background: #0c3354; color: #bae6fd; border-color: #0284c7; }

    .tabs-bar {
      display: flex;
      gap: 4px;
      padding: 0 18px;
      max-width: 1600px;
      margin: 0 auto;
      overflow-x: auto;
      border-top: 1px solid rgba(38, 56, 84, 0.6);
    }
    .tab-btn {
      background: transparent;
      border: none;
      border-bottom: 2px solid transparent;
      border-radius: 0;
      color: var(--muted);
      padding: 10px 14px;
      font-size: 0.86rem;
      font-weight: 600;
      white-space: nowrap;
      cursor: pointer;
    }
    .tab-btn:hover { color: var(--text); border-bottom-color: var(--border); }
    .tab-btn.active { color: var(--accent); border-bottom-color: var(--accent); }

    .page-wrap {
      max-width: 1600px;
      margin: 0 auto;
      padding: 16px 18px 40px;
    }
    .tab-panel { display: none; }
    .tab-panel.active { display: block; }

    button, select, input[type="text"], input[type="number"] {
      font: inherit;
      color: var(--text);
      background: var(--bg);
      border: 1px solid var(--border);
      border-radius: 8px;
      padding: 7px 11px;
    }
    button {
      cursor: pointer;
      font-weight: 600;
      font-size: 0.84rem;
      transition: background 0.15s, border-color 0.15s, transform 0.05s;
    }
    button:hover:not(:disabled) { border-color: var(--accent); }
    button:active:not(:disabled) { transform: translateY(1px); }
    button:disabled { opacity: 0.42; cursor: not-allowed; }
    button.primary { background: var(--accent); color: #062134; border-color: var(--accent); }
    button.primary:hover:not(:disabled) { background: var(--accent-hover); }
    button.success { background: #14532d; color: #bbf7d0; border-color: #16a34a; }
    button.warn { background: #451a03; color: #fde68a; border-color: #d97706; }
    button.danger { background: #450a0a; color: #fecaca; border-color: #dc2626; }
    button.mini { padding: 4px 9px; font-size: 0.75rem; }

    .grid-2 {
      display: grid;
      grid-template-columns: minmax(320px, 460px) minmax(0, 1fr);
      gap: 16px;
      align-items: start;
    }
    .grid-cam {
      display: grid;
      grid-template-columns: minmax(0, 1.55fr) minmax(320px, 430px);
      gap: 16px;
      align-items: start;
    }
    .grid-sys {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(310px, 1fr));
      gap: 16px;
    }
    @media (max-width: 1024px) {
      .grid-2, .grid-cam { grid-template-columns: 1fr; }
    }

    .col { display: flex; flex-direction: column; gap: 14px; min-width: 0; }
    .card {
      background: var(--panel);
      border: 1px solid var(--border);
      border-radius: 12px;
      overflow: hidden;
    }
    .card-pad { padding: 14px 16px; }
    .card-head {
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      justify-content: space-between;
      gap: 8px;
      padding: 11px 16px;
      background: var(--panel-alt);
      border-bottom: 1px solid var(--border);
    }
    .card-head h2 {
      margin: 0;
      font-size: 0.9rem;
      font-weight: 700;
      color: var(--text);
    }

    .row { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
    .row-between { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 8px; }
    .hint { font-size: 0.78rem; color: var(--muted); margin: 6px 0 0; }

    .state-big {
      font-size: 1.55rem;
      font-weight: 700;
      letter-spacing: -0.02em;
    }
    .bar {
      height: 8px;
      border-radius: 99px;
      background: var(--bg);
      border: 1px solid var(--border);
      overflow: hidden;
      margin: 8px 0 10px;
    }
    .bar i {
      display: block;
      height: 100%;
      width: 0%;
      background: var(--accent);
      transition: width 0.35s ease;
    }

    .ph-hero {
      display: flex;
      align-items: center;
      gap: 14px;
      flex-wrap: wrap;
      margin-bottom: 12px;
    }
    .ph-num {
      font-family: var(--mono);
      font-size: 2.3rem;
      font-weight: 700;
      letter-spacing: -0.03em;
      line-height: 1;
    }
    .ph-num.small-txt { font-size: 1.35rem; letter-spacing: 0; }
    .swatch-lg {
      width: 46px;
      height: 46px;
      border-radius: 10px;
      border: 1px solid #94a3b8;
      background: #475569;
      flex-shrink: 0;
    }
    .status-badge {
      font-family: var(--mono);
      font-size: 0.8rem;
      font-weight: 700;
      padding: 4px 10px;
      border-radius: 6px;
      border: 1px solid var(--border);
    }
    .mini-thumb {
      margin-left: auto;
      width: 64px;
      height: 48px;
      border-radius: 8px;
      border: 1px solid var(--border);
      background: #020617;
      overflow: hidden;
      display: flex;
      align-items: center;
      justify-content: center;
      font-size: 0.65rem;
      color: var(--muted);
    }
    .mini-thumb img { width: 100%; height: 100%; object-fit: cover; }

    .kv {
      display: grid;
      grid-template-columns: auto 1fr;
      gap: 5px 14px;
      font-family: var(--mono);
      font-size: 0.78rem;
    }
    .kv b { color: var(--muted); font-weight: 500; }
    .kv span { text-align: right; word-break: break-word; }

    .video-wrap {
      position: relative;
      background: #020617;
      display: flex;
      align-items: center;
      justify-content: center;
      min-height: 220px;
    }
    .video-wrap img {
      width: 100%;
      height: auto;
      max-height: 66vh;
      object-fit: contain;
      display: block;
    }
    .video-mini { min-height: 180px; max-height: 280px; }
    .video-mini img { max-height: 280px; }

    .telemetry-bar {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(110px, 1fr));
      gap: 8px;
      padding: 10px 14px;
      background: var(--panel-alt);
      border-top: 1px solid var(--border);
      font-size: 0.78rem;
    }
    .tele-item span {
      display: block;
      color: var(--muted);
      font-size: 0.68rem;
      text-transform: uppercase;
      letter-spacing: 0.04em;
    }
    .tele-item strong { font-family: var(--mono); font-size: 0.82rem; }

    .roi-strip {
      display: flex;
      align-items: center;
      gap: 10px;
      padding: 8px 14px;
      background: #08101d;
      border-top: 1px solid var(--border);
      font-size: 0.79rem;
      font-family: var(--mono);
    }
    .swatch-sm {
      width: 24px;
      height: 24px;
      border-radius: 6px;
      border: 1px solid #cbd5e1;
      flex-shrink: 0;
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

    /* Serial Monitor */
    .term-box {
      background: var(--term);
      border: 1px solid var(--border);
      border-radius: 12px;
      display: flex;
      flex-direction: column;
      height: 410px;
      overflow: hidden;
    }
    .term-tb {
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      gap: 8px;
      padding: 8px 12px;
      background: var(--panel-alt);
      border-bottom: 1px solid var(--border);
      font-size: 0.8rem;
    }
    .term-tb b { margin-right: auto; }
    .term-log {
      flex: 1;
      overflow-y: auto;
      margin: 0;
      padding: 10px 12px;
      font-family: var(--mono);
      font-size: 0.75rem;
      line-height: 1.5;
      color: #cbd5e1;
      white-space: pre-wrap;
      word-break: break-word;
    }
    .term-log .t { color: #64748b; margin-right: 8px; }
    .term-log .ok { color: #86efac; }
    .term-log .warn { color: #fde68a; }
    .term-log .err { color: #fca5a5; }
    .term-log .cmd { color: #7dd3fc; }
    .term-form {
      display: flex;
      gap: 8px;
      padding: 8px 10px;
      border-top: 1px solid var(--border);
      background: var(--panel-alt);
    }
    .term-form input { flex: 1; font-family: var(--mono); font-size: 0.8rem; }

    /* Camera controls accordion */
    .controls-col {
      display: flex;
      flex-direction: column;
      gap: 10px;
      max-height: calc(100vh - 130px);
      overflow-y: auto;
      padding-right: 2px;
    }
    @media (max-width: 1024px) { .controls-col { max-height: none; } }
    details.section {
      background: var(--panel);
      border: 1px solid var(--border);
      border-radius: 12px;
    }
    details.section summary {
      padding: 10px 14px;
      font-weight: 700;
      font-size: 0.86rem;
      cursor: pointer;
      list-style: none;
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
    .field { display: flex; flex-direction: column; gap: 4px; font-size: 0.82rem; }
    .field-head { display: flex; justify-content: space-between; align-items: center; }
    .field-head .val { font-family: var(--mono); color: var(--accent); font-size: 0.78rem; }
    input[type="range"] { width: 100%; accent-color: var(--accent); cursor: pointer; }
    .checkbox-row { display: flex; align-items: center; gap: 8px; font-size: 0.83rem; cursor: pointer; }
    .checkbox-row input { width: 16px; height: 16px; accent-color: var(--accent); }
    .disabled-block { opacity: 0.45; pointer-events: none; }

    /* Gallery */
    .gallery-grid {
      display: grid;
      grid-template-columns: repeat(auto-fill, minmax(175px, 1fr));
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
    .photo-thumb img { width: 100%; height: 100%; object-fit: cover; }
    .photo-meta { padding: 8px; font-size: 0.73rem; display: flex; flex-direction: column; gap: 4px; }
    .photo-name { font-weight: 600; word-break: break-all; }
    .photo-sub { color: var(--muted); }
    .photo-tag {
      display: inline-block;
      font-family: var(--mono);
      font-size: 0.68rem;
      font-weight: 700;
      padding: 2px 6px;
      border-radius: 5px;
      background: #0c3354;
      color: #bae6fd;
      width: fit-content;
    }
    .photo-actions { display: flex; gap: 5px; margin-top: 4px; }
    .photo-actions a {
      flex: 1;
      text-align: center;
      text-decoration: none;
      background: var(--bg);
      color: var(--accent);
      border: 1px solid var(--border);
      border-radius: 6px;
      padding: 4px 6px;
      font-size: 0.72rem;
      font-weight: 600;
    }
    .photo-actions a:hover { border-color: var(--accent); }

    /* Sessions & Data Table */
    .session-list {
      display: grid;
      grid-template-columns: repeat(auto-fill, minmax(290px, 1fr));
      gap: 10px;
    }
    .session-item {
      background: var(--panel-alt);
      border: 1px solid var(--border);
      border-radius: 10px;
      padding: 12px;
      display: flex;
      flex-direction: column;
      gap: 6px;
    }
    .session-item.is-active { border-color: var(--accent); box-shadow: inset 0 0 0 1px rgba(56, 189, 248, 0.35); }
    .table-wrap { overflow-x: auto; max-height: 440px; }
    table { width: 100%; border-collapse: collapse; font-size: 0.78rem; font-family: var(--mono); }
    th, td { padding: 8px 10px; border-bottom: 1px solid var(--border); text-align: left; white-space: nowrap; }
    th { background: var(--panel-alt); color: var(--muted); position: sticky; top: 0; font-weight: 600; }
    tr:hover td { background: rgba(56, 189, 248, 0.05); }
    .rgb-dot {
      display: inline-block;
      width: 12px;
      height: 12px;
      border-radius: 3px;
      border: 1px solid #94a3b8;
      vertical-align: middle;
      margin-right: 6px;
    }
    .chart-box {
      width: 100%;
      height: 210px;
      background: var(--panel-alt);
      border: 1px solid var(--border);
      border-radius: 10px;
      padding: 8px;
    }
    .chart-box svg { width: 100%; height: 100%; display: block; }

    #toast {
      position: fixed;
      right: 18px;
      bottom: 18px;
      background: #0f1929;
      color: var(--text);
      border: 1px solid var(--accent);
      border-radius: 10px;
      padding: 10px 14px;
      font-size: 0.84rem;
      box-shadow: 0 12px 28px rgba(0, 0, 0, 0.5);
      opacity: 0;
      pointer-events: none;
      transition: opacity 0.2s;
      z-index: 999;
      max-width: 400px;
    }
    #toast.show { opacity: 1; }
  </style>
</head>
<body>
  <header>
    <div class="topbar">
      <div class="brand">
        <h1>FreshScan Colorimetry</h1>
        <span id="sensorBadge" class="pill info">Memuat sensor...</span>
        <span id="espUsbBadge" class="pill">USB: memuat...</span>
        <span id="espStateBadge" class="pill">Alat: —</span>
        <span id="activeSessionBadge" class="pill info">Sesi: —</span>
      </div>
      <div class="pills">
        <span id="diskBadge" class="pill">SD: —</span>
        <button id="btnShutdownTop" class="danger mini" title="Matikan Raspberry Pi 5 dengan aman">Matikan Raspi</button>
      </div>
    </div>
    <nav class="tabs-bar">
      <button class="tab-btn active" data-tab="tab-control">1. Kontrol &amp; Sensor</button>
      <button class="tab-btn" data-tab="tab-camera">2. Kamera &amp; Galeri</button>
      <button class="tab-btn" data-tab="tab-data">3. Data &amp; Unduh</button>
      <button class="tab-btn" data-tab="tab-system">4. Sistem Raspi</button>
    </nav>
  </header>

  <main class="page-wrap">
    <!-- ================================================================ -->
    <!-- TAB 1: KONTROL ESP32-S3, PEMBACAAN SENSOR & LIVE SERIAL MONITOR  -->
    <!-- ================================================================ -->
    <section id="tab-control" class="tab-panel active">
      <div class="grid-2">
        <div class="col">
          <!-- Kontrol ESP32-S3 -->
          <div class="card">
            <div class="card-head">
              <h2>Kontrol ESP32-S3 (TCS34725 + BME280)</h2>
              <span id="espStatsPill" class="pill">USB 0 | HTTP 0</span>
            </div>
            <div class="card-pad">
              <div class="row-between">
                <div id="espStateBig" class="state-big">Menunggu ESP32...</div>
                <button id="btnReqStatus" class="mini">Refresh Status</button>
              </div>
              <div class="bar"><i id="espProg"></i></div>

              <div class="row" style="margin-bottom:10px;">
                <button id="bStart" class="primary">Mulai Scan</button>
                <button id="bStop" class="danger">Stop</button>
                <button id="bScanOnce" class="success">Scan 1x + Foto</button>
                <button id="bCapQuick">Ambil Foto Saja</button>
                <button id="bWarm">Warm-up TCS</button>
              </div>

              <div class="row" style="margin-bottom:10px;">
                <label for="espInterval" style="font-size:0.8rem; color:var(--muted);">Interval (10–3600 dtk):</label>
                <input id="espInterval" type="number" min="10" max="3600" value="30" style="width:92px;" />
                <button id="bSetInterval" class="mini">Terapkan</button>
              </div>

              <div class="row" style="margin-bottom:8px;">
                <button id="bCalW" class="mini warn">Kalibrasi WHITE</button>
                <button id="bCalD" class="mini warn">Kalibrasi DARK</button>
                <button id="bCalReset" class="mini">Reset Kalibrasi</button>
              </div>
              <p class="hint">
                WHITE = kertas putih matte, DARK = kain hitam (~35 dtk). Tiap selesai scan, foto membran &amp; data sensor otomatis tersimpan ke sesi aktif di Raspberry Pi.
              </p>

              <div id="espDeviceKv" class="kv" style="margin-top:12px; padding-top:10px; border-top:1px solid var(--border);"></div>
            </div>
          </div>

          <!-- Pembacaan Terakhir -->
          <div class="card">
            <div class="card-head">
              <h2>Pembacaan Terakhir</h2>
              <span id="lastReadTime" class="pill">—</span>
            </div>
            <div class="card-pad">
              <div class="ph-hero">
                <div id="phVal" class="ph-num">–</div>
                <div id="phSwatch" class="swatch-lg"></div>
                <span id="phStatusBadge" class="status-badge">–</span>
                <a id="lastThumbLink" class="mini-thumb" href="#" target="_blank" title="Buka foto terakhir">
                  <span>Belum ada</span>
                </a>
              </div>
              <div id="sensorDataKv" class="kv"></div>
            </div>
          </div>
        </div>

        <div class="col">
          <!-- Mini Preview Kamera -->
          <div class="card">
            <div class="card-head">
              <h2>Live Preview Membran</h2>
              <div class="row">
                <button id="btnLockMini" class="warn mini">Lock AE &amp; AWB</button>
                <button id="btnGoCamTab" class="mini">Pengaturan Kamera &rarr;</button>
              </div>
            </div>
            <div class="video-wrap video-mini">
              <img id="miniStream" src="/stream.mjpg" alt="Live Preview Membran" />
            </div>
            <div class="capture-bar" style="padding:8px 14px;">
              <span id="miniCaptureInfo" style="font-size:0.78rem; color:var(--muted);">Siap mengambil foto membran</span>
              <div class="row">
                <button id="btnQuickCsv" class="mini success">Unduh CSV Sesi</button>
                <button id="btnQuickZip" class="mini primary">Unduh ZIP (CSV + Foto)</button>
              </div>
            </div>
          </div>

          <!-- Live Serial Monitor ESP32-S3 -->
          <div class="term-box">
            <div class="term-tb">
              <b>Serial Monitor ESP32-S3 (USB)</b>
              <label class="checkbox-row" style="font-size:0.76rem; margin:0;">
                <input id="termAutoScroll" type="checkbox" checked /> auto-scroll
              </label>
              <button id="btnTermClear" class="mini">Bersihkan</button>
              <button id="btnTermDl" class="mini">Unduh .txt</button>
            </div>
            <pre id="termLog" class="term-log"></pre>
            <form id="termForm" class="term-form">
              <input id="termInput" type="text" placeholder="Ketik perintah manual (mis. start, stop, scan, capture, calinfo, interval=20)" autocomplete="off" />
              <button type="submit" class="primary mini">Kirim</button>
            </form>
          </div>
        </div>
      </div>
    </section>

    <!-- ================================================================ -->
    <!-- TAB 2: KAMERA LIVE PENUH, PENGATURAN OPTIK & GALERI FOTO         -->
    <!-- ================================================================ -->
    <section id="tab-camera" class="tab-panel">
      <div class="grid-cam">
        <div class="col">
          <div class="card">
            <div class="card-head">
              <h2>Live Kamera CSI Raspberry Pi 5</h2>
              <div class="row">
                <button id="btnLock" class="warn mini">Lock AE &amp; AWB</button>
                <button id="btnSaveCfg" class="success mini">Simpan Config</button>
                <button id="btnLoadCfg" class="mini">Muat Config</button>
                <button id="btnResetCfg" class="danger mini">Reset Default</button>
              </div>
            </div>
            <div class="video-wrap">
              <img id="liveStream" alt="Live Camera Stream" />
            </div>
            <div class="telemetry-bar">
              <div class="tele-item"><span>FPS Live</span><strong id="tFps">-</strong></div>
              <div class="tele-item"><span>Exposure</span><strong id="tExp">-</strong></div>
              <div class="tele-item"><span>Gain</span><strong id="tGain">-</strong></div>
              <div class="tele-item"><span>Colour Gains (R,B)</span><strong id="tGains">-</strong></div>
              <div class="tele-item"><span>Temp / Lux</span><strong id="tTempLux">-</strong></div>
            </div>
            <div class="roi-strip">
              <div id="roiSwatch" class="swatch-sm"></div>
              <div id="roiReadout">ROI Tengah: menunggu frame...</div>
            </div>
            <div class="capture-bar">
              <div class="row">
                <button id="btnCapture" class="primary">Ambil Foto (Spasi)</button>
                <span id="lastCaptureInfo" style="font-size:0.8rem; color:var(--muted);">Siap mengambil foto</span>
              </div>
              <button id="btnRefreshGallery" class="mini">Refresh Galeri</button>
            </div>
          </div>

          <div class="card">
            <div class="card-head">
              <h2>Galeri Foto Terbaru (<span id="photoCount">0</span>)</h2>
            </div>
            <div class="card-pad">
              <div id="galleryGrid" class="gallery-grid"></div>
            </div>
          </div>
        </div>

        <aside class="controls-col">
          <details class="section" open>
            <summary>0. Kalibrasi Lens Shading (Hilangkan Tepi Pink)</summary>
            <div class="section-body">
              <div class="row-between">
                <span style="font-size:0.8rem; color:var(--muted);">Status Tuning ISP</span>
                <span id="alscStatusPill" class="pill">Default Sistem</span>
              </div>
              <p class="hint" style="margin-top:0;">
                Arahkan kamera ke <strong>kertas putih matte polos</strong> memenuhi seluruh layar dengan lampu menyala, lalu klik kalibrasi agar tepi pink/magenta hilang di hardware ISP Pi 5.
              </p>
              <div class="field">
                <div class="field-head"><label for="alscLumStrength">Perataan Kecerahan Tepi</label><span class="val" id="alscLumStrengthVal">0.85</span></div>
                <input type="range" id="alscLumStrength" min="0.0" max="1.0" step="0.05" value="0.85" />
              </div>
              <label class="checkbox-row">
                <input type="checkbox" id="alscStaticMode" checked />
                Kunci ALSC Statis (n_iter=0, ideal untuk kolorimetri)
              </label>
              <div class="row">
                <button id="btnCalAlsc" class="primary" style="flex:1;">Kalibrasi dari Kertas Putih</button>
              </div>
              <div class="row">
                <button id="btnCheckAlsc" class="mini" style="flex:1;">Cek Tepi Pink Sekarang</button>
                <button id="btnResetAlsc" class="mini danger">Reset Default</button>
              </div>
              <div id="alscDiagKv" class="kv" style="padding-top:8px; border-top:1px solid var(--border);"></div>
            </div>
          </details>

          <details class="section" open>
            <summary>1. Pengambilan Foto &amp; Format</summary>
            <div class="section-body">
              <div class="row-between">
                <label for="captureFormat">Format Foto</label>
                <select id="captureFormat">
                  <option value="jpg">JPG (Kompresi tinggi)</option>
                  <option value="png">PNG (Lossless / Kolorimetri)</option>
                  <option value="dng">DNG (RAW Sensor Bayer)</option>
                </select>
              </div>
              <label class="checkbox-row"><input type="checkbox" id="stillFullSensor" /> Resolusi penuh sensor saat foto</label>
              <label class="checkbox-row"><input type="checkbox" id="saveDngWithPhoto" /> Simpan juga file RAW (.dng)</label>
              <label class="checkbox-row"><input type="checkbox" id="saveMetadataJson" /> Simpan metadata foto (.json)</label>
              <label class="checkbox-row"><input type="checkbox" id="saveCaptureCsv" /> Catat juga capture_log.csv</label>
              <div class="field">
                <div class="field-head"><label for="jpegQuality">Kualitas JPEG</label><span class="val" id="jpegQualityVal">95</span></div>
                <input type="range" id="jpegQuality" min="50" max="100" step="1" />
              </div>
              <div class="row-between">
                <label for="filenamePrefix">Prefix Nama File</label>
                <input type="text" id="filenamePrefix" style="width:160px;" />
              </div>
            </div>
          </details>

          <details class="section" open>
            <summary>2. Resolusi, FPS &amp; Orientasi</summary>
            <div class="section-body">
              <div class="row-between">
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
                <div class="field-head"><label for="framerate">Framerate (FPS)</label><span class="val" id="framerateVal">30</span></div>
                <input type="range" id="framerate" min="5" max="60" step="1" />
              </div>
              <div class="field">
                <div class="field-head"><label for="zoom">Digital Zoom</label><span class="val" id="zoomVal">1.00x</span></div>
                <input type="range" id="zoom" min="1.0" max="4.0" step="0.05" />
              </div>
              <div class="row-between">
                <label class="checkbox-row"><input type="checkbox" id="hflip" /> Flip Horizontal</label>
                <label class="checkbox-row"><input type="checkbox" id="vflip" /> Flip Vertical</label>
              </div>
            </div>
          </details>

          <details class="section" open>
            <summary>3. Exposure &amp; Gain</summary>
            <div class="section-body">
              <label class="checkbox-row"><input type="checkbox" id="aeEnable" /> Auto Exposure (AE)</label>
              <div id="aeAutoBlock" class="field">
                <div class="field-head"><label for="exposureValue">EV Compensation</label><span class="val" id="exposureValueVal">0.0</span></div>
                <input type="range" id="exposureValue" min="-4.0" max="4.0" step="0.1" />
              </div>
              <div id="aeManualBlock" style="display:flex; flex-direction:column; gap:10px;">
                <div class="field">
                  <div class="field-head"><label for="exposureTime">Shutter Speed (us)</label><span class="val" id="exposureTimeVal">10000 us</span></div>
                  <input type="range" id="exposureTime" min="100" max="200000" step="100" />
                  <div class="row">
                    <button type="button" class="mini exp-preset" data-us="1000">1/1000s</button>
                    <button type="button" class="mini exp-preset" data-us="4000">1/250s</button>
                    <button type="button" class="mini exp-preset" data-us="10000">1/100s</button>
                    <button type="button" class="mini exp-preset" data-us="33333">1/30s</button>
                    <button type="button" class="mini exp-preset" data-us="100000">1/10s</button>
                  </div>
                </div>
                <div class="field">
                  <div class="field-head"><label for="analogueGain">Analogue Gain (ISO)</label><span class="val" id="analogueGainVal">1.00</span></div>
                  <input type="range" id="analogueGain" min="1.0" max="16.0" step="0.1" />
                </div>
              </div>
            </div>
          </details>

          <details class="section" open>
            <summary>4. White Balance (AWB / Manual)</summary>
            <div class="section-body">
              <label class="checkbox-row"><input type="checkbox" id="awbEnable" /> Auto White Balance (AWB)</label>
              <div id="awbAutoBlock" class="row-between">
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
                  <div class="field-head"><label for="colourGainRed">Red Gain</label><span class="val" id="colourGainRedVal">1.60</span></div>
                  <input type="range" id="colourGainRed" min="0.2" max="6.0" step="0.02" />
                </div>
                <div class="field">
                  <div class="field-head"><label for="colourGainBlue">Blue Gain</label><span class="val" id="colourGainBlueVal">1.60</span></div>
                  <input type="range" id="colourGainBlue" min="0.2" max="6.0" step="0.02" />
                </div>
              </div>
            </div>
          </details>

          <details class="section">
            <summary>5. Image Tuning (Warna &amp; Ketajaman)</summary>
            <div class="section-body">
              <div class="field">
                <div class="field-head"><label for="brightness">Brightness</label><span class="val" id="brightnessVal">0.00</span></div>
                <input type="range" id="brightness" min="-1.0" max="1.0" step="0.05" />
              </div>
              <div class="field">
                <div class="field-head"><label for="contrast">Contrast</label><span class="val" id="contrastVal">1.00</span></div>
                <input type="range" id="contrast" min="0.0" max="4.0" step="0.05" />
              </div>
              <div class="field">
                <div class="field-head"><label for="saturation">Saturation</label><span class="val" id="saturationVal">1.00</span></div>
                <input type="range" id="saturation" min="0.0" max="4.0" step="0.05" />
              </div>
              <div class="field">
                <div class="field-head"><label for="sharpness">Sharpness</label><span class="val" id="sharpnessVal">1.00</span></div>
                <input type="range" id="sharpness" min="0.0" max="8.0" step="0.1" />
              </div>
            </div>
          </details>

          <details class="section">
            <summary>6. Probe Warna ROI (Kolorimetri)</summary>
            <div class="section-body">
              <label class="checkbox-row"><input type="checkbox" id="showRoiOverlay" /> Tampilkan kotak ROI di live stream</label>
              <div class="field">
                <div class="field-head"><label for="roiSizePx">Ukuran Kotak ROI (px)</label><span class="val" id="roiSizePxVal">100 px</span></div>
                <input type="range" id="roiSizePx" min="20" max="300" step="10" />
              </div>
            </div>
          </details>
        </aside>
      </div>
    </section>

    <!-- ================================================================ -->
    <!-- TAB 3: DATABASE LOKAL, SESI PENGUJIAN, GRAFIK pH & UNDUH CSV/ZIP -->
    <!-- ================================================================ -->
    <section id="tab-data" class="tab-panel">
      <div class="col">
        <div class="card">
          <div class="card-head">
            <h2>Manajemen Sesi Pengujian (Database Lokal SQLite)</h2>
            <div class="row">
              <a class="pill info" href="/api/export/csv" style="text-decoration:none;">Unduh Semua CSV</a>
              <a class="pill ok" href="/api/export/zip" style="text-decoration:none;">Unduh Semua ZIP (CSV + Foto)</a>
              <button id="btnRefreshData" class="mini">Refresh Data</button>
            </div>
          </div>
          <div class="card-pad">
            <form id="newSessionForm" class="row" style="margin-bottom:14px;">
              <input id="newSessionName" type="text" placeholder="Nama sesi baru (mis. Ayam_Hari1, Buffer_pH6)" style="flex:1; min-width:210px;" required />
              <input id="newSessionNotes" type="text" placeholder="Catatan sampel (opsional)" style="flex:1; min-width:200px;" />
              <button type="submit" class="primary">+ Buat &amp; Aktifkan Sesi</button>
            </form>
            <div id="sessionList" class="session-list"></div>
          </div>
        </div>

        <div class="card">
          <div class="card-head">
            <h2>Grafik Tren Estimasi pH — <span id="dataFilterLabel">Sesi Aktif</span></h2>
            <div class="row">
              <select id="dataSessionFilter" style="font-size:0.8rem;"></select>
              <button id="btnDlFilteredCsv" class="success mini">Unduh CSV Terpilih</button>
              <button id="btnDlFilteredZip" class="primary mini">Unduh ZIP Terpilih</button>
            </div>
          </div>
          <div class="card-pad">
            <div id="phChartBox" class="chart-box"></div>
          </div>
        </div>

        <div class="card">
          <div class="card-head">
            <h2>Riwayat Pengukuran (<span id="dataRowCount">0</span> baris)</h2>
          </div>
          <div class="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Waktu</th>
                  <th>Sesi</th>
                  <th>ID</th>
                  <th>pH</th>
                  <th>Status</th>
                  <th>RGB Kalibrasi</th>
                  <th>CIELCh (L/C/h)</th>
                  <th>Suhu / RH / hPa</th>
                  <th>Sumber</th>
                  <th>Foto Membran</th>
                </tr>
              </thead>
              <tbody id="dataTableBody"></tbody>
            </table>
          </div>
        </div>
      </div>
    </section>

    <!-- ================================================================ -->
    <!-- TAB 4: SISTEM RASPBERRY PI (WIFI AP/CLIENT, JAM & SAFE SHUTDOWN) -->
    <!-- ================================================================ -->
    <section id="tab-system" class="tab-panel">
      <div class="grid-sys">
        <div class="card">
          <div class="card-head">
            <h2>Status Raspberry Pi 5</h2>
            <button id="btnRefreshSys" class="mini">Refresh</button>
          </div>
          <div class="card-pad">
            <div id="sysInfoKv" class="kv"></div>
            <div class="bar" style="margin-top:12px;"><i id="diskBar"></i></div>
            <p class="hint">Jam sistem Raspberry Pi otomatis disinkronkan dari jam browser HP/laptop saat halaman ini dibuka agar timestamp CSV &amp; foto tetap akurat tanpa internet.</p>
            <div class="row" style="margin-top:10px;">
              <button id="btnSyncTime" class="primary">Sinkronkan Jam Sekarang</button>
            </div>
          </div>
        </div>

        <div class="card">
          <div class="card-head">
            <h2>Mode WiFi Raspberry Pi 5</h2>
            <span id="wifiModeBadge" class="pill">—</span>
          </div>
          <div class="card-pad">
            <p class="hint" style="margin-top:0;">
              <strong>Mode Access Point (Offline Lab):</strong> Raspi memancarkan WiFi <code>FreshScan-Colorimetry</code> dengan IP tetap <code>192.168.4.1</code>.<br />
              <strong>Mode WiFi Internet (Client):</strong> Raspi menyambung ke WiFi lab tersimpan untuk <code>git pull</code> / update. Jika WiFi lab gagal tersambung dalam ~20 detik, Raspi otomatis kembali ke Access Point (anti-terkunci).
            </p>
            <div class="row" style="margin-top:12px;">
              <button id="btnWifiAp" class="primary">Pindah ke Access Point</button>
              <button id="btnWifiClient" class="warn">Pindah ke WiFi Internet</button>
            </div>
          </div>
        </div>

        <div class="card">
          <div class="card-head">
            <h2>Daya &amp; Safe Shutdown (Headless)</h2>
          </div>
          <div class="card-pad">
            <p class="hint" style="margin-top:0;">
              Selalu matikan Raspberry Pi 5 lewat tombol di bawah sebelum mencabut kabel daya agar database SQLite, file CSV, dan foto membran terakhir tidak korup.
            </p>
            <div class="row" style="margin-top:12px;">
              <button id="btnRebootPi" class="warn" style="flex:1;">Reboot Raspi</button>
              <button id="btnShutdownPi" class="danger" style="flex:1;">Matikan Raspi (Safe Shutdown)</button>
            </div>
          </div>
        </div>
      </div>
    </section>
  </main>

  <div id="toast"></div>

  <script>
    const $ = (id) => document.getElementById(id);
    let toastTimer = null;
    let isHydrating = false;
    let lastKnownTotalCaptures = -1;
    let lastLogSeq = 0;
    let logLinesPlain = [];
    let currentSessions = [];
    let activeSessionId = null;
    let selectedFilterSessionId = "active";
    let espConnected = false;
    let espDeviceState = null;

    function showToast(msg) {
      const el = $("toast");
      el.textContent = msg;
      el.classList.add("show");
      clearTimeout(toastTimer);
      toastTimer = setTimeout(() => el.classList.remove("show"), 3500);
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

    function fmtUptime(s) {
      if (s == null) return "-";
      s = Math.max(0, Math.round(s));
      const h = Math.floor(s / 3600);
      const m = Math.floor((s % 3600) / 60);
      const sec = s % 60;
      return h > 0 ? `${h}j ${m}m ${sec}d` : `${m}m ${sec}d`;
    }

    function setKv(el, rows) {
      el.replaceChildren();
      for (const [k, v] of rows) {
        const b = document.createElement("b");
        const sp = document.createElement("span");
        b.textContent = k;
        sp.textContent = v == null ? "-" : String(v);
        el.append(b, sp);
      }
    }

    // =====================================================================
    // Navigasi Tab
    // =====================================================================
    function activateTab(tabId) {
      document.querySelectorAll(".tab-btn").forEach((b) =>
        b.classList.toggle("active", b.dataset.tab === tabId)
      );
      document.querySelectorAll(".tab-panel").forEach((p) =>
        p.classList.toggle("active", p.id === tabId)
      );
      // Hanya 1 stream MJPEG aktif sekaligus agar hemat bandwidth WiFi AP & HP
      $("miniStream").src = tabId === "tab-control" ? "/stream.mjpg" : "";
      $("liveStream").src = tabId === "tab-camera" ? "/stream.mjpg" : "";
      if (tabId === "tab-camera") refreshGallery();
      if (tabId === "tab-data") refreshSessionsAndData();
      if (tabId === "tab-system") refreshSystemInfo();
    }

    document.querySelectorAll(".tab-btn").forEach((btn) =>
      btn.addEventListener("click", () => activateTab(btn.dataset.tab))
    );
    $("btnGoCamTab").addEventListener("click", () => activateTab("tab-camera"));

    // =====================================================================
    // Panel Kontrol ESP32-S3 & Pembacaan Sensor
    // =====================================================================
    const STATE_LABELS = {
      READY: "Siap (READY)",
      RUN: "Mengambil Data (RUN)",
      CAL: "Kalibrasi Warna (CAL)",
    };

    function updateEspButtons() {
      const on = espConnected;
      const s = espDeviceState;
      $("bStart").disabled = !(on && (!s || s === "READY"));
      $("bStop").disabled = !(on && (!s || s === "RUN" || s === "CAL"));
      $("bScanOnce").disabled = !(on && s !== "CAL");
      $("bWarm").disabled = !(on && s !== "CAL");
      $("bSetInterval").disabled = !on;
      $("bCalW").disabled = !(on && s !== "CAL");
      $("bCalD").disabled = !(on && s !== "CAL");
      $("bCalReset").disabled = !(on && s !== "CAL");
      $("btnReqStatus").disabled = !on;
    }

    async function sendEspCmd(cmd, okMsg) {
      try {
        await api("/api/esp32/cmd", { method: "POST", body: JSON.stringify({ cmd }) });
        showToast(okMsg || `Perintah '${cmd}' dikirim ke ESP32-S3`);
        setTimeout(() => { refreshStatus(false); pollSerialLogs(); }, 250);
      } catch (err) {
        showToast(`Gagal kirim '${cmd}': ${err.message}`);
      }
    }

    $("bStart").addEventListener("click", () => sendEspCmd("start", "Mulai scan berkala dikirim ke ESP32-S3"));
    $("bStop").addEventListener("click", () => sendEspCmd("stop", "Perintah Stop dikirim ke ESP32-S3"));
    $("bScanOnce").addEventListener("click", () => sendEspCmd("scan", "Scan 1x + foto membran dimulai..."));
    $("bWarm").addEventListener("click", () => sendEspCmd("warmup", "Warm-up TCS34725 dimulai (~3–15 dtk)..."));
    $("btnReqStatus").addEventListener("click", () => sendEspCmd("status", "Meminta status terbaru ESP32-S3..."));
    $("bSetInterval").addEventListener("click", () => {
      const v = Math.max(10, Math.min(3600, parseInt($("espInterval").value, 10) || 30));
      $("espInterval").value = v;
      sendEspCmd(`interval=${v}`, `Interval scan diubah ke ${v} detik`);
    });
    $("bCalW").addEventListener("click", () => {
      if (confirm("Pastikan KERTAS PUTIH matte sudah di posisi sampel. Mulai kalibrasi WHITE (~35 detik)?")) {
        sendEspCmd("calwhite", "Kalibrasi WHITE dimulai...");
      }
    });
    $("bCalD").addEventListener("click", () => {
      if (confirm("Pastikan KAIN HITAM sudah di posisi sampel. Mulai kalibrasi DARK (~35 detik)?")) {
        sendEspCmd("caldark", "Kalibrasi DARK dimulai...");
      }
    });
    $("bCalReset").addEventListener("click", () => {
      if (confirm("Kembalikan nilai kalibrasi DARK/WHITE ke nilai bawaan lab?")) {
        sendEspCmd("calreset", "Kalibrasi DARK/WHITE direset ke bawaan lab");
      }
    });

    function renderSensorCard(sd, cap, triggerTime) {
      if (triggerTime) {
        $("lastReadTime").textContent = String(triggerTime).replace("T", " ").slice(0, 19);
      }
      if (cap && cap.filename) {
        const url = `/captures/${encodeURIComponent(cap.filename)}`;
        $("lastThumbLink").href = url;
        $("lastThumbLink").innerHTML = cap.filename.toLowerCase().endsWith(".dng")
          ? `<span>RAW</span>`
          : `<img src="${url}" alt="${cap.filename}" />`;
        $("miniCaptureInfo").textContent = `Foto terakhir: ${cap.filename}`;
      }
      if (!sd) {
        setKv($("sensorDataKv"), [["Status", "Menunggu pembacaan pertama dari ESP32-S3..."]]);
        return;
      }

      const phNum = sd.pH != null ? Number(sd.pH) : null;
      const phEl = $("phVal");
      if (phNum == null || Number.isNaN(phNum)) {
        phEl.textContent = "–";
        phEl.className = "ph-num";
      } else if (phNum >= 8.0) {
        phEl.textContent = "basa (≥8)";
        phEl.className = "ph-num small-txt";
        phEl.title = `Angka kasar: ${phNum.toFixed(2)}`;
      } else {
        phEl.textContent = phNum.toFixed(2);
        phEl.className = "ph-num";
        phEl.title = "";
      }

      if (sd.R != null && sd.G != null && sd.B != null) {
        $("phSwatch").style.background = `rgb(${sd.R}, ${sd.G}, ${sd.B})`;
      }

      const stBadge = $("phStatusBadge");
      const stTxt = sd.status || "–";
      stBadge.textContent =
        stTxt === "RAGU" && sd.cand && sd.cand !== "-" && sd.cand !== "OUT"
          ? `RAGU · ${sd.cand}`
          : stTxt;
      const colorMap = {
        FRESH: "var(--ok)",
        CAUTION: "var(--warn)",
        ROTTEN: "var(--bad)",
        RAGU: "var(--doubt)",
      };
      const c = colorMap[stTxt] || "var(--muted)";
      stBadge.style.color = c;
      stBadge.style.borderColor = c;

      const lch = sd.L != null
        ? `${Number(sd.L).toFixed(1)} / ${Number(sd.C).toFixed(1)} / ${Number(sd.h).toFixed(1)}°`
        : "–";
      const envStr = sd.temp_c != null
        ? `${sd.temp_c} °C · ${sd.rh_pct} % · ${sd.pressure_hpa != null ? sd.pressure_hpa + " hPa" : "–"}`
        : "– (BME280 tidak aktif)";
      setKv($("sensorDataKv"), [
        ["ID Pengukuran", sd.id || "–"],
        ["CIELCh (L* / C* / h*)", lch],
        ["RGB Kalibrasi", sd.R != null ? `${sd.R}, ${sd.G}, ${sd.B}` : "–"],
        ["Raw RGBC", sd.rawR != null ? `${sd.rawR}, ${sd.rawG}, ${sd.rawB}, ${sd.rawC}` : "–"],
        ["Keyakinan / C:Cref", sd.conf != null ? `${sd.conf} · C/Cref ${sd.near_de}` : "–"],
        ["Suhu / RH / Tekanan", envStr],
        ["Keterangan", sd.meaning || "–"],
      ]);
    }

    function updateEspStatusUi(esp) {
      if (!esp) return;
      const usb = esp.serial || {};
      espConnected = Boolean(usb.connected);
      const devSt = usb.device_status || null;
      espDeviceState = devSt ? devSt.state : null;

      const usbBadge = $("espUsbBadge");
      usbBadge.className = "pill";
      if (!usb.enabled) {
        usbBadge.textContent = "USB: Nonaktif";
      } else if (!usb.pyserial_available) {
        usbBadge.textContent = "USB: pyserial tidak ada";
        usbBadge.classList.add("warn");
      } else if (usb.connected) {
        usbBadge.textContent = `ESP32: ${usb.port}`;
        usbBadge.classList.add("ok");
      } else {
        usbBadge.textContent = `ESP32: Menunggu USB (${usb.port_spec})`;
        usbBadge.classList.add("warn");
      }

      const stBadge = $("espStateBadge");
      stBadge.className = "pill";
      if (!usb.connected) {
        stBadge.textContent = "Alat: Offline";
        $("espStateBig").textContent = "ESP32 Belum Terhubung";
        $("espProg").style.width = "0%";
      } else if (devSt && devSt.state) {
        const label = STATE_LABELS[devSt.state] || devSt.state;
        stBadge.textContent = `Alat: ${devSt.state}`;
        stBadge.classList.add(devSt.state === "RUN" ? "ok" : devSt.state === "CAL" ? "warn" : "info");
        $("espStateBig").textContent =
          devSt.state === "CAL" && devSt.cal_total
            ? `Kalibrasi (${devSt.cal_n || 0}/${devSt.cal_total})`
            : label;
        const pct =
          devSt.state === "CAL" && devSt.cal_total
            ? Math.min(100, Math.round(((devSt.cal_n || 0) / devSt.cal_total) * 100))
            : devSt.state === "RUN" || devSt.state === "READY"
            ? 100
            : 25;
        $("espProg").style.width = `${pct}%`;
        if (devSt.interval_s && document.activeElement !== $("espInterval")) {
          $("espInterval").placeholder = String(devSt.interval_s);
        }
      } else {
        stBadge.textContent = "Alat: Terhubung";
        stBadge.classList.add("ok");
        $("espStateBig").textContent = "USB Terhubung (Menunggu Status)";
        $("espProg").style.width = "40%";
      }

      const st = esp.stats || {};
      $("espStatsPill").textContent = `USB ${st.serial || 0} | HTTP ${st.http || 0} | Web ${st.web || 0}`;

      if (devSt) {
        setKv($("espDeviceKv"), [
          ["Interval Scan", `${devSt.interval_s || "-"} dtk`],
          ["TCS34725 Warm-up", devSt.tcs_warm ? "Siap" : "Belum"],
          ["BME280", devSt.bme_ok ? "Terdeteksi" : "Tidak ada"],
          ["DARK / WHITE", devSt.cal_custom ? "Hasil rekalibrasi alat" : "Bawaan lab"],
          ["WiFi / IoT ESP32", devSt.iot ? (devSt.wifi ? `Aktif (${devSt.rssi} dBm)` : "Aktif (putus)") : "Nonaktif (Offline)"],
          ["Free Heap", devSt.heap ? `${Math.round(devSt.heap / 1024)} KB` : "-"],
          ["Uptime ESP32", fmtUptime(devSt.uptime_s)],
        ]);
      } else {
        setKv($("espDeviceKv"), [
          ["Koneksi USB", usb.connected ? `Tersambung (${usb.port})` : "Colok kabel USB-C port UART ESP32 ke Raspi"],
          ["Mode Kontrol", "USB Serial 2 Arah (Offline) + HTTP Lokal"],
        ]);
      }

      if (esp.active_session) {
        activeSessionId = esp.active_session.id;
        $("activeSessionBadge").textContent =
          `Sesi: ${esp.active_session.name} (${esp.active_session.measurement_count})`;
      }

      renderSensorCard(esp.last_sensor_data, esp.last_capture, esp.last_trigger_time);
      updateEspButtons();

      if (typeof st.total === "number") {
        if (lastKnownTotalCaptures >= 0 && st.total > lastKnownTotalCaptures) {
          refreshGallery();
          if ($("tab-data").classList.contains("active")) refreshSessionsAndData();
        }
        lastKnownTotalCaptures = st.total;
      }
    }

    // =====================================================================
    // Live Serial Monitor ESP32-S3
    // =====================================================================
    function appendSerialLine(ts, text) {
      logLinesPlain.push(`${ts}  ${text}`);
      if (logLinesPlain.length > 3000) logLinesPlain.shift();
      const row = document.createElement("div");
      const cls = /\[ERROR\]|GAGAL|ERROR/.test(text)
        ? "err"
        : /WARNING|WARN|PENUH/.test(text)
        ? "warn"
        : /\[OK\]|Terhubung|Foto tersimpan|selesai|disimpan/.test(text)
        ? "ok"
        : /^\[(CMD|CAM|TCS|READY|RUN|RASPI|WEB->ESP32)/.test(text)
        ? "cmd"
        : "";
      const spT = document.createElement("span");
      spT.className = "t";
      spT.textContent = ts;
      const spM = document.createElement("span");
      spM.className = cls;
      spM.textContent = text;
      row.append(spT, spM);
      const box = $("termLog");
      box.appendChild(row);
      while (box.childElementCount > 600) box.removeChild(box.firstChild);
      if ($("termAutoScroll").checked) box.scrollTop = box.scrollHeight;
    }

    async function pollSerialLogs() {
      try {
        const res = await api(`/api/esp32/logs?after=${lastLogSeq}`);
        if (res.logs && res.logs.length) {
          for (const item of res.logs) {
            appendSerialLine(item.ts, item.text);
          }
        }
        if (typeof res.latest_seq === "number") lastLogSeq = res.latest_seq;
      } catch (e) {
        // Abaikan error polling sementara
      }
    }

    $("btnTermClear").addEventListener("click", async () => {
      $("termLog").textContent = "";
      logLinesPlain = [];
      try { await api("/api/esp32/logs/clear", { method: "POST", body: "{}" }); } catch (e) {}
    });

    $("btnTermDl").addEventListener("click", () => {
      const blob = new Blob([logLinesPlain.join("\n")], { type: "text/plain" });
      const a = document.createElement("a");
      a.href = URL.createObjectURL(blob);
      a.download = `freshscan-serial-${new Date().toISOString().replace(/[:.]/g, "-")}.txt`;
      a.click();
      URL.revokeObjectURL(a.href);
    });

    $("termForm").addEventListener("submit", (e) => {
      e.preventDefault();
      const cmd = $("termInput").value.trim();
      if (!cmd) return;
      $("termInput").value = "";
      sendEspCmd(cmd);
    });

    // =====================================================================
    // Kamera & Pengaturan Optik
    // =====================================================================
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
        $("sensorBadge").textContent = `${info.model} (${res})${info.mock ? " [MOCK]" : ""}`;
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
        if (data.disk) {
          $("diskBadge").textContent = `SD Bebas: ${data.disk.free_gb} GB`;
        }
        if (data.tuning) {
          updateAlscTuningUi(data.tuning);
        }
        if (data.esp32) updateEspStatusUi(data.esp32);
      } catch (e) {
        // Abaikan error polling sementara saat kamera reconfigure
      }
    }

    function updateAlscTuningUi(tuning) {
      const pill = $("alscStatusPill");
      pill.className = "pill";
      if (tuning.active) {
        const meta = tuning.meta || {};
        const gs = Array.isArray(meta.grid_size) ? `${meta.grid_size[0]}x${meta.grid_size[1]}` : "ALSC";
        const tgt = meta.target ? String(meta.target).toUpperCase() : "ISP";
        pill.textContent = `Terkalibrasi (${gs} ${tgt})`;
        pill.classList.add("ok");
        if (!$("alscDiagKv").dataset.manualCheck) {
          const rows = [["File Tuning", tuning.active_file || "camera_tuning_custom.json"]];
          if (meta.calibrated_at) rows.push(["Waktu Kalibrasi", String(meta.calibrated_at).replace("T", " ")]);
          if (meta.mode) rows.push(["Mode ALSC", meta.mode === "static_colorimetry" ? "Statis (Kolorimetri)" : meta.mode]);
          const rm = meta.raw_metrics || {};
          if (rm.rg_edge_shift_before_pct != null) {
            rows.push(["Koreksi R/G Tepi", `${rm.rg_edge_shift_before_pct > 0 ? "+" : ""}${rm.rg_edge_shift_before_pct}% -> ${rm.rg_edge_shift_predicted_after_pct}%`]);
          }
          setKv($("alscDiagKv"), rows);
        }
      } else {
        pill.textContent = "Default Sistem";
        pill.classList.add("warn");
        if (!$("alscDiagKv").dataset.manualCheck) {
          setKv($("alscDiagKv"), [
            ["Status", "Belum dikalibrasi (tuning bawaan lensa resmi)"],
          ]);
        }
      }
    }

    async function waitForServerBackAndReloadStream() {
      const deadline = Date.now() + 20000;
      await new Promise((r) => setTimeout(r, 2200));
      while (Date.now() < deadline) {
        try {
          const data = await api("/api/status");
          if (data && data.camera_info) {
            const stamp = Date.now();
            if ($("tab-camera").classList.contains("active")) {
              $("liveStream").src = `/stream.mjpg?t=${stamp}`;
            }
            if ($("tab-control").classList.contains("active")) {
              $("miniStream").src = `/stream.mjpg?t=${stamp}`;
            }
            delete $("alscDiagKv").dataset.manualCheck;
            hydrateConfig(data.config, data.camera_info, data.limits);
            if (data.tuning) updateAlscTuningUi(data.tuning);
            showToast("ISP kamera berhasil dimuat ulang dengan kalibrasi baru!");
            return;
          }
        } catch (e) {
          // Tunggu server selesai restart
        }
        await new Promise((r) => setTimeout(r, 700));
      }
      showToast("Server sedang restart — silakan muat ulang halaman jika stream belum tampil.");
    }

    async function runAlscUniformityCheck() {
      const btn = $("btnCheckAlsc");
      btn.disabled = true;
      try {
        const res = await api("/api/calibrate/lens-shading/check");
        const u = res.uniformity;
        $("alscDiagKv").dataset.manualCheck = "1";
        setKv($("alscDiagKv"), [
          ["RGB Tengah", u.center_rgb.join(", ")],
          ["RGB Rata2 Tepi", u.edge_mean_rgb.join(", ")],
          ["Pergeseran R/G", `${u.rg_edge_vs_center_pct > 0 ? "+" : ""}${u.rg_edge_vs_center_pct}%`],
          ["Indeks Pink Tepi", `${u.pink_cast_edge_pct > 0 ? "+" : ""}${u.pink_cast_edge_pct}%`],
          ["Kecerahan Tepi", `${u.edge_brightness_pct}% dari tengah`],
          ["Evaluasi", u.verdict],
        ]);
        showToast(`Evaluasi tepi: ${u.verdict} (pink ${u.pink_cast_edge_pct > 0 ? "+" : ""}${u.pink_cast_edge_pct}%)`);
      } catch (err) {
        showToast(`Gagal cek keseragaman: ${err.message}`);
      } finally {
        btn.disabled = false;
      }
    }

    async function runAlscCalibration() {
      if (
        !confirm(
          "Pastikan KERTAS PUTIH MATTE polos memenuhi seluruh pandangan kamera dengan lampu menyala merata.\n\n" +
            "Proses kalibrasi mengambil 5 frame RAW Bayer dan akan me-restart stream kamera (~3 detik) agar tuning ISP Pi 5 aktif.\n\nLanjutkan kalibrasi?"
        )
      ) {
        return;
      }
      const btn = $("btnCalAlsc");
      btn.disabled = true;
      btn.textContent = "Mengkalibrasi RAW Bayer...";
      try {
        const lumStrength = parseFloat($("alscLumStrength").value);
        const adaptive = !$("alscStaticMode").checked;
        const res = await api("/api/calibrate/lens-shading", {
          method: "POST",
          body: JSON.stringify({
            luminance_strength: lumStrength,
            adaptive,
            num_frames: 5,
          }),
        });
        const rm = res.raw_metrics || {};
        $("alscDiagKv").dataset.manualCheck = "1";
        setKv($("alscDiagKv"), [
          ["File Tersimpan", res.tuning_file || "camera_tuning_custom.json"],
          ["Grid ALSC", Array.isArray(res.grid_size) ? `${res.grid_size[0]} x ${res.grid_size[1]}` : "-"],
          ["Level RAW Putih", rm.peak_level_pct != null ? `${rm.peak_level_pct}% (clip ${rm.clipped_pct}%)` : "-"],
          ["R/G Tepi (RAW)", rm.rg_edge_shift_before_pct != null ? `${rm.rg_edge_shift_before_pct}% -> ${rm.rg_edge_shift_predicted_after_pct}%` : "-"],
          ["Status", res.restarting ? "Memuat ulang ISP kamera (~3 dtk)..." : "Aktif (Simulasi)"],
        ]);
        if (res.restarting) {
          showToast("Kalibrasi berhasil! Memuat ulang ISP kamera (~3 detik)...");
          await waitForServerBackAndReloadStream();
        } else {
          showToast("Kalibrasi lens shading berhasil diterapkan!");
          refreshStatus(false);
        }
      } catch (err) {
        showToast(`Kalibrasi gagal: ${err.message}`);
      } finally {
        btn.disabled = false;
        btn.textContent = "Kalibrasi dari Kertas Putih";
      }
    }

    async function resetAlscCalibration() {
      if (!confirm("Hapus kalibrasi lens shading kustom dan kembali ke tuning bawaan Raspberry Pi?")) {
        return;
      }
      try {
        const res = await api("/api/calibrate/lens-shading/reset", { method: "POST", body: "{}" });
        delete $("alscDiagKv").dataset.manualCheck;
        if (res.restarting) {
          showToast("Tuning direset ke default! Memuat ulang ISP kamera (~3 detik)...");
          await waitForServerBackAndReloadStream();
        } else {
          showToast("Tuning dikembalikan ke default sistem.");
          refreshStatus(false);
        }
      } catch (err) {
        showToast(`Gagal reset tuning: ${err.message}`);
      }
    }

    async function takePhoto() {
      const btn = $("btnCapture");
      btn.disabled = true;
      try {
        const res = await api("/api/capture", { method: "POST", body: JSON.stringify({ source: "web" }) });
        const info = res.capture;
        const resTxt = info.resolution ? `${info.resolution[0]}x${info.resolution[1]}` : "";
        const msg = `Tersimpan: ${info.filename} (${resTxt}, ${fmtBytes(info.size_bytes)})`;
        $("lastCaptureInfo").textContent = msg;
        $("miniCaptureInfo").textContent = msg;
        showToast(`Foto tersimpan: ${info.filename}`);
        refreshGallery();
        refreshStatus(false);
        if ($("tab-data").classList.contains("active")) refreshSessionsAndData();
      } catch (err) {
        showToast(`Gagal ambil foto: ${err.message}`);
      } finally {
        btn.disabled = false;
      }
    }

    async function lockAeAwb() {
      try {
        const res = await api("/api/lock-ae-awb", { method: "POST", body: "{}" });
        hydrateConfig(res.config, null, null);
        showToast("AE & AWB dikunci ke mode manual!");
      } catch (err) {
        showToast(`Gagal lock AE/AWB: ${err.message}`);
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
          grid.innerHTML = `<div style="color:var(--muted); font-size:0.84rem;">Belum ada foto tersimpan.</div>`;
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
          if (p.sensor_summary && p.sensor_summary.pH != null) tagParts.push(`pH ${Number(p.sensor_summary.pH).toFixed(2)}`);
          if (p.sensor_summary && p.sensor_summary.status) tagParts.push(p.sensor_summary.status);
          if (p.trigger_source) tagParts.push(p.trigger_source);
          const tagHtml = tagParts.length ? `<div class="photo-tag">${tagParts.join(" &bull; ")}</div>` : "";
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

    // =====================================================================
    // Tab 3: Database Sesi, Grafik pH SVG (Offline) & Export CSV/ZIP
    // =====================================================================
    function renderPhChart(rows) {
      const box = $("phChartBox");
      const pts = rows
        .filter((r) => r.pH != null && !Number.isNaN(Number(r.pH)))
        .slice()
        .reverse();
      if (!pts.length) {
        box.innerHTML = `<div style="display:flex;align-items:center;justify-content:center;height:100%;color:var(--muted);font-size:0.84rem;">Belum ada data estimasi pH pada sesi ini.</div>`;
        return;
      }

      const W = 760, H = 185, padL = 38, padR = 16, padT = 14, padB = 24;
      const plotW = W - padL - padR, plotH = H - padT - padB;
      const minPh = 2.0, maxPh = 13.0;
      const xOf = (i) => pts.length === 1 ? padL + plotW / 2 : padL + (i / (pts.length - 1)) * plotW;
      const yOf = (ph) => {
        const clamped = Math.max(minPh, Math.min(maxPh, Number(ph)));
        return padT + ((maxPh - clamped) / (maxPh - minPh)) * plotH;
      };

      const y55 = yOf(5.5), y75 = yOf(7.5);
      const poly = pts.map((p, i) => `${xOf(i).toFixed(1)},${yOf(p.pH).toFixed(1)}`).join(" ");
      const dots = pts.map((p, i) => {
        const cx = xOf(i).toFixed(1), cy = yOf(p.pH).toFixed(1);
        const col = p.status === "FRESH" ? "#22c55e" : p.status === "CAUTION" ? "#f59e0b" : p.status === "ROTTEN" ? "#ef4444" : "#a78bfa";
        const t = String(p.timestamp || "").slice(11, 19);
        return `<circle cx="${cx}" cy="${cy}" r="4" fill="${col}" stroke="#0b1220" stroke-width="1.2"><title>${t} | pH ${Number(p.pH).toFixed(2)} (${p.status || "-"})</title></circle>`;
      }).join("");

      const yTicks = [2, 5.5, 7.5, 10, 13].map((v) => {
        const y = yOf(v).toFixed(1);
        return `<line x1="${padL}" y1="${y}" x2="${W - padR}" y2="${y}" stroke="#263854" stroke-dasharray="3 3"/><text x="${padL - 6}" y="${Number(y) + 4}" text-anchor="end" fill="#94a3b8" font-size="10" font-family="monospace">${v}</text>`;
      }).join("");

      const firstLbl = String(pts[0].timestamp || "").slice(11, 19);
      const lastLbl = String(pts[pts.length - 1].timestamp || "").slice(11, 19);

      box.innerHTML = `
        <svg viewBox="0 0 ${W} ${H}" preserveAspectRatio="none">
          <rect x="${padL}" y="${padT}" width="${plotW}" height="${Math.max(0, y75 - padT)}" fill="rgba(239,68,68,0.07)"/>
          <rect x="${padL}" y="${y75}" width="${plotW}" height="${Math.max(0, y55 - y75)}" fill="rgba(245,158,11,0.08)"/>
          <rect x="${padL}" y="${y55}" width="${plotW}" height="${Math.max(0, padT + plotH - y55)}" fill="rgba(34,197,94,0.07)"/>
          ${yTicks}
          <polyline fill="none" stroke="#38bdf8" stroke-width="2.2" points="${poly}"/>
          ${dots}
          <text x="${padL}" y="${H - 5}" fill="#94a3b8" font-size="10" font-family="monospace">${firstLbl}</text>
          <text x="${W - padR}" y="${H - 5}" text-anchor="end" fill="#94a3b8" font-size="10" font-family="monospace">${lastLbl} (${pts.length} titik)</text>
        </svg>
      `;
    }

    function getEffectiveFilterSessionId() {
      if (selectedFilterSessionId === "all") return null;
      if (selectedFilterSessionId === "active") return activeSessionId;
      const n = parseInt(selectedFilterSessionId, 10);
      return Number.isNaN(n) ? activeSessionId : n;
    }

    async function refreshSessionsAndData() {
      try {
        const sRes = await api("/api/sessions");
        currentSessions = sRes.sessions || [];
        activeSessionId = sRes.active_session ? sRes.active_session.id : null;

        // Render daftar sesi
        const listEl = $("sessionList");
        listEl.innerHTML = "";
        for (const s of currentSessions) {
          const card = document.createElement("div");
          card.className = `session-item${s.is_active ? " is-active" : ""}`;
          const activeTag = s.is_active ? `<span class="pill ok">AKTIF</span>` : "";
          card.innerHTML = `
            <div class="row-between">
              <strong>${s.name}</strong>
              ${activeTag}
            </div>
            <div style="font-size:0.76rem; color:var(--muted);">
              ${s.notes ? s.notes + " &bull; " : ""}${s.measurement_count} data &bull; ${s.photo_count} foto
            </div>
            <div style="font-size:0.71rem; color:var(--muted); font-family:var(--mono);">Dibuat: ${String(s.created_at || "").replace("T", " ")}</div>
            <div class="row" style="margin-top:4px;">
              ${s.is_active ? "" : `<button class="mini primary" data-act="${s.id}">Aktifkan</button>`}
              <button class="mini" data-view="${s.id}">Lihat</button>
              <a class="pill ok" style="text-decoration:none; padding:4px 8px;" href="/api/export/csv?session_id=${s.id}">CSV</a>
              <a class="pill info" style="text-decoration:none; padding:4px 8px;" href="/api/export/zip?session_id=${s.id}">ZIP</a>
              <button class="mini danger" data-delsess="${s.id}" data-sname="${s.name}">Hapus</button>
            </div>
          `;
          listEl.appendChild(card);
        }

        listEl.querySelectorAll("button[data-act]").forEach((b) =>
          b.addEventListener("click", async () => {
            await api(`/api/sessions/${b.dataset.act}/activate`, { method: "POST", body: "{}" });
            showToast("Sesi aktif berhasil diganti.");
            selectedFilterSessionId = "active";
            refreshStatus(false);
            refreshSessionsAndData();
          })
        );
        listEl.querySelectorAll("button[data-view]").forEach((b) =>
          b.addEventListener("click", () => {
            selectedFilterSessionId = String(b.dataset.view);
            $("dataSessionFilter").value = selectedFilterSessionId;
            loadDataRows();
          })
        );
        listEl.querySelectorAll("button[data-delsess]").forEach((b) =>
          b.addEventListener("click", async () => {
            const sname = b.dataset.sname;
            if (!confirm(`Hapus sesi '${sname}' beserta semua data & file foto di dalamnya?`)) return;
            await api(`/api/sessions/${b.dataset.delsess}`, { method: "DELETE" });
            showToast(`Sesi '${sname}' dihapus.`);
            selectedFilterSessionId = "active";
            refreshStatus(false);
            refreshGallery();
            refreshSessionsAndData();
          })
        );

        // Update dropdown filter
        const sel = $("dataSessionFilter");
        sel.innerHTML = `<option value="active">Sesi Aktif</option><option value="all">Semua Sesi</option>`;
        for (const s of currentSessions) {
          const opt = document.createElement("option");
          opt.value = String(s.id);
          opt.textContent = `${s.name} (${s.measurement_count})${s.is_active ? " [Aktif]" : ""}`;
          sel.appendChild(opt);
        }
        if ([...sel.options].some((o) => o.value === selectedFilterSessionId)) {
          sel.value = selectedFilterSessionId;
        } else {
          selectedFilterSessionId = "active";
          sel.value = "active";
        }

        await loadDataRows();
      } catch (err) {
        showToast(`Gagal muat database sesi: ${err.message}`);
      }
    }

    async function loadDataRows() {
      const sid = getEffectiveFilterSessionId();
      const qs = sid != null ? `?session_id=${sid}&limit=300` : `?limit=300`;
      const res = await api(`/api/data${qs}`);
      const rows = res.rows || [];
      $("dataRowCount").textContent = rows.length;
      const sessObj = currentSessions.find((s) => s.id === sid);
      $("dataFilterLabel").textContent = sid == null ? "Semua Sesi" : (sessObj ? sessObj.name : `Sesi #${sid}`);

      renderPhChart(rows);

      const tbody = $("dataTableBody");
      tbody.innerHTML = "";
      if (!rows.length) {
        tbody.innerHTML = `<tr><td colspan="10" style="color:var(--muted); text-align:center; padding:18px;">Belum ada data pengukuran tersimpan.</td></tr>`;
        return;
      }
      for (const r of rows) {
        const tr = document.createElement("tr");
        const ts = String(r.timestamp || "").replace("T", " ").slice(0, 19);
        const rgbCell = r.R != null
          ? `<span class="rgb-dot" style="background:rgb(${r.R},${r.G},${r.B})"></span>${r.R},${r.G},${r.B}`
          : "-";
        const lchCell = r.L != null ? `${Number(r.L).toFixed(1)} / ${Number(r.C).toFixed(1)} / ${Number(r.h).toFixed(1)}°` : "-";
        const envCell = r.temp_c != null ? `${r.temp_c}°C / ${r.rh_pct}% / ${r.pressure_hpa ?? "-"}` : "-";
        const photoCell = r.filename
          ? `<a href="/captures/${encodeURIComponent(r.filename)}" target="_blank" style="color:var(--accent);">${r.filename}</a>`
          : "-";
        tr.innerHTML = `
          <td>${ts}</td>
          <td>${r.session_name || "-"}</td>
          <td>${r.entry_id || "-"}</td>
          <td><strong>${r.pH != null ? Number(r.pH).toFixed(2) : "-"}</strong></td>
          <td>${r.status || "-"}</td>
          <td>${rgbCell}</td>
          <td>${lchCell}</td>
          <td>${envCell}</td>
          <td>${r.trigger_source || "-"}</td>
          <td>${photoCell}</td>
        `;
        tbody.appendChild(tr);
      }
    }

    $("newSessionForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      const name = $("newSessionName").value.trim();
      const notes = $("newSessionNotes").value.trim();
      if (!name) return;
      try {
        await api("/api/sessions", {
          method: "POST",
          body: JSON.stringify({ name, notes, activate: true }),
        });
        $("newSessionName").value = "";
        $("newSessionNotes").value = "";
        selectedFilterSessionId = "active";
        showToast(`Sesi '${name}' dibuat & diaktifkan.`);
        refreshStatus(false);
        refreshSessionsAndData();
      } catch (err) {
        showToast(`Gagal buat sesi: ${err.message}`);
      }
    });

    $("dataSessionFilter").addEventListener("change", () => {
      selectedFilterSessionId = $("dataSessionFilter").value;
      loadDataRows();
    });
    $("btnRefreshData").addEventListener("click", refreshSessionsAndData);
    $("btnDlFilteredCsv").addEventListener("click", () => {
      const sid = getEffectiveFilterSessionId();
      window.location.href = sid != null ? `/api/export/csv?session_id=${sid}` : "/api/export/csv";
    });
    $("btnDlFilteredZip").addEventListener("click", () => {
      const sid = getEffectiveFilterSessionId();
      window.location.href = sid != null ? `/api/export/zip?session_id=${sid}` : "/api/export/zip";
    });
    $("btnQuickCsv").addEventListener("click", () => {
      window.location.href = activeSessionId != null ? `/api/export/csv?session_id=${activeSessionId}` : "/api/export/csv";
    });
    $("btnQuickZip").addEventListener("click", () => {
      window.location.href = activeSessionId != null ? `/api/export/zip?session_id=${activeSessionId}` : "/api/export/zip";
    });

    // =====================================================================
    // Tab 4: Sistem Raspberry Pi (WiFi AP/Client, Sync Jam & Safe Shutdown)
    // =====================================================================
    async function refreshSystemInfo() {
      try {
        const info = await api("/api/system/info");
        const wifi = info.wifi || {};
        const disk = info.disk || {};
        setKv($("sysInfoKv"), [
          ["Hostname", info.hostname || "-"],
          ["Platform", info.platform || "-"],
          ["Mode WiFi", wifi.mode || "-"],
          ["SSID Aktif", wifi.ssid || "-"],
          ["IP Lokal", info.ip || "-"],
          ["Jam Raspi", info.server_time || "-"],
          ["Penyimpanan SD", `${disk.free_gb} GB bebas dari ${disk.total_gb} GB (${disk.used_pct}% terpakai)`],
          ["Database", `${info.db_counts ? info.db_counts.sessions : 0} sesi · ${info.db_counts ? info.db_counts.measurements : 0} data`],
        ]);
        $("diskBar").style.width = `${Math.min(100, Number(disk.used_pct) || 0)}%`;
        const wBadge = $("wifiModeBadge");
        wBadge.className = "pill";
        if (wifi.mode === "ap") {
          wBadge.textContent = `AP: ${wifi.ssid || "FreshScan-Colorimetry"}`;
          wBadge.classList.add("info");
        } else if (wifi.mode === "client") {
          wBadge.textContent = `Client: ${wifi.ssid || "WiFi"}`;
          wBadge.classList.add("ok");
        } else {
          wBadge.textContent = wifi.mode || "tidak diketahui";
        }
      } catch (err) {
        showToast(`Gagal baca info sistem: ${err.message}`);
      }
    }

    async function syncClockFromBrowser(silent = false) {
      try {
        const now = new Date();
        const res = await api("/api/system/sync-time", {
          method: "POST",
          body: JSON.stringify({ epoch_ms: now.getTime(), iso: now.toISOString() }),
        });
        if (!silent) showToast(res.message || "Jam Raspberry Pi berhasil disinkronkan.");
        if ($("tab-system").classList.contains("active")) refreshSystemInfo();
      } catch (err) {
        if (!silent) showToast(`Gagal sinkron jam: ${err.message}`);
      }
    }

    async function requestWifiSwitch(mode) {
      const msg =
        mode === "ap"
          ? "Pindah Raspberry Pi ke Mode Access Point (FreshScan-Colorimetry)?\n\nKoneksi WiFi saat ini akan terputus. Sambungkan HP/laptop ke WiFi 'FreshScan-Colorimetry' lalu buka http://192.168.4.1:8000"
          : "Pindah Raspberry Pi ke Mode WiFi Internet (Client)?\n\nAccess Point akan dimatikan dan Raspi menyambung ke WiFi lab tersimpan (otomatis balik ke AP dalam ~20 detik jika WiFi lab tidak tersedia).";
      if (!confirm(msg)) return;
      try {
        const res = await api("/api/system/wifi", {
          method: "POST",
          body: JSON.stringify({ mode, confirm: true }),
        });
        showToast(res.message || `Memindahkan WiFi ke mode ${mode}...`);
      } catch (err) {
        showToast(`Gagal pindah mode WiFi: ${err.message}`);
      }
    }

    async function requestSystemPower(action) {
      const isShutdown = action === "shutdown";
      const confirmMsg = isShutdown
        ? "Matikan Raspberry Pi 5 dengan aman?\n\nSetelah klik OK, tunggu ~15 detik sampai lampu LED hijau Raspi berhenti berkedip sebelum mencabut kabel daya."
        : "Restart (reboot) Raspberry Pi 5 sekarang?\n\nServer akan otomatis aktif kembali setelah Raspi selesai booting (~20 detik).";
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

    // Bind semua kontrol kamera & sistem
    bindCheck("stillFullSensor", "still_use_full_sensor");
    bindCheck("saveDngWithPhoto", "save_dng_with_photo");
    bindCheck("saveMetadataJson", "save_metadata_json");
    bindCheck("saveCaptureCsv", "save_capture_csv");
    bindCheck("hflip", "hflip");
    bindCheck("vflip", "vflip");
    bindCheck("aeEnable", "ae_enable");
    bindCheck("awbEnable", "awb_enable");
    bindCheck("showRoiOverlay", "show_roi_overlay");

    $("captureFormat").addEventListener("change", () => pushConfig({ capture_format: $("captureFormat").value }, true));
    $("previewSize").addEventListener("change", () => pushConfig({ preview_size: $("previewSize").value }, true));
    $("awbMode").addEventListener("change", () => pushConfig({ awb_mode: $("awbMode").value }, true));
    $("filenamePrefix").addEventListener("change", () => pushConfig({ filename_prefix: $("filenamePrefix").value }, true));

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
    $("bCapQuick").addEventListener("click", takePhoto);
    $("btnRefreshGallery").addEventListener("click", refreshGallery);
    $("btnLock").addEventListener("click", lockAeAwb);
    $("btnLockMini").addEventListener("click", lockAeAwb);

    $("btnSaveCfg").addEventListener("click", async () => {
      try {
        const res = await api("/api/config/save", { method: "POST", body: "{}" });
        showToast(`Konfigurasi disimpan ke ${res.path}`);
      } catch (err) { showToast(`Gagal simpan config: ${err.message}`); }
    });
    $("btnLoadCfg").addEventListener("click", async () => {
      try {
        const res = await api("/api/config/load", { method: "POST", body: "{}" });
        hydrateConfig(res.config, null, null);
        showToast("Konfigurasi dimuat dari file.");
      } catch (err) { showToast(`Gagal muat config: ${err.message}`); }
    });
    $("btnResetCfg").addEventListener("click", async () => {
      try {
        const res = await api("/api/config/reset", { method: "POST", body: "{}" });
        hydrateConfig(res.config, null, null);
        showToast("Konfigurasi dikembalikan ke default.");
      } catch (err) { showToast(`Gagal reset config: ${err.message}`); }
    });

    $("btnRefreshSys").addEventListener("click", refreshSystemInfo);
    $("btnSyncTime").addEventListener("click", () => syncClockFromBrowser(false));
    $("btnWifiAp").addEventListener("click", () => requestWifiSwitch("ap"));
    $("btnWifiClient").addEventListener("click", () => requestWifiSwitch("client"));
    $("btnShutdownTop").addEventListener("click", () => requestSystemPower("shutdown"));
    $("btnShutdownPi").addEventListener("click", () => requestSystemPower("shutdown"));
    $("btnRebootPi").addEventListener("click", () => requestSystemPower("reboot"));

    $("alscLumStrength").addEventListener("input", () => {
      $("alscLumStrengthVal").textContent = Number($("alscLumStrength").value).toFixed(2);
    });
    $("btnCalAlsc").addEventListener("click", runAlscCalibration);
    $("btnCheckAlsc").addEventListener("click", runAlscUniformityCheck);
    $("btnResetAlsc").addEventListener("click", resetAlscCalibration);

    document.addEventListener("keydown", (e) => {
      if (
        e.code === "Space" &&
        $("tab-camera").classList.contains("active") &&
        !["INPUT", "SELECT", "TEXTAREA"].includes(document.activeElement.tagName)
      ) {
        e.preventDefault();
        takePhoto();
      }
    });

    // Inisialisasi awal
    updateEspButtons();
    refreshStatus(true);
    pollSerialLogs();
    refreshGallery();
    syncClockFromBrowser(true);
    setInterval(() => refreshStatus(false), 1200);
    setInterval(pollSerialLogs, 1000);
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
        try:
            # Fallback offline (mode Access Point 192.168.4.1 tanpa gateway internet)
            out = subprocess.check_output(["hostname", "-I"], text=True, timeout=2).strip()
            if out:
                return out.split()[0]
        except Exception:
            pass
        return "127.0.0.1"


def get_wifi_status() -> Dict[str, Any]:
    """Deteksi mode WiFi aktif Raspberry Pi 5 (ap / client / offline) lewat nmcli."""
    if not sys.platform.startswith("linux"):
        return {"mode": "simulasi", "ssid": "Non-Linux (Preview)", "ip": get_local_ip()}

    switch_script = APP_DIR / "switch_wifi_mode.sh"
    if switch_script.is_file():
        try:
            proc = subprocess.run(
                ["bash", str(switch_script), "status-json"],
                capture_output=True,
                text=True,
                timeout=3,
            )
            if proc.returncode == 0 and proc.stdout.strip():
                return json.loads(proc.stdout.strip())
        except Exception:
            pass

    nmcli = shutil.which("nmcli")
    if nmcli:
        try:
            proc = subprocess.run(
                [nmcli, "-t", "-f", "NAME,TYPE,DEVICE", "connection", "show", "--active"],
                capture_output=True,
                text=True,
                timeout=3,
            )
            for line in proc.stdout.splitlines():
                parts = line.split(":")
                if len(parts) >= 2 and parts[1] == "802-11-wireless":
                    name = parts[0]
                    mode = "ap" if name == "FreshScan-AP" else "client"
                    ssid = "FreshScan-Colorimetry" if mode == "ap" else name
                    return {"mode": mode, "ssid": ssid, "ip": get_local_ip()}
        except Exception:
            pass
    return {"mode": "unknown", "ssid": "-", "ip": get_local_ip()}


def _sync_host_clock(epoch_ms: float) -> Tuple[bool, str]:
    """Sinkronkan jam sistem Raspberry Pi dari jam browser (saat offline tanpa NTP)."""
    epoch_s = int(epoch_ms // 1000)
    if epoch_s < 1_700_000_000 or epoch_s > 4_100_000_000:
        return False, "Nilai timestamp tidak valid"

    if not sys.platform.startswith("linux"):
        return True, "[SIMULASI] Jam browser diterima (tidak mengubah jam OS non-Linux)."

    # Hanya koreksi jika selisih > 3 detik agar tidak sering memanggil sudo date
    if abs(time.time() - epoch_s) <= 3.0:
        return True, "Jam Raspberry Pi sudah sinkron."

    target_arg = f"@{epoch_s}"
    for date_bin in ("/usr/bin/date", "/bin/date"):
        if not Path(date_bin).is_file():
            continue
        try:
            proc = subprocess.run(
                ["sudo", "-n", date_bin, "-s", target_arg],
                capture_output=True,
                text=True,
                timeout=5,
            )
            if proc.returncode == 0:
                return True, f"Jam Raspberry Pi disinkronkan ke {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}."
        except Exception:
            continue

    return (
        False,
        "Izin sinkron jam belum aktif. Jalankan ./install_autostart.sh di Raspberry Pi.",
    )


def _schedule_wifi_switch(mode: str, delay_s: float = 1.0) -> None:
    switch_script = str(APP_DIR / "switch_wifi_mode.sh")

    def _worker() -> None:
        time.sleep(delay_s)
        cmds = [
            ["sudo", "-n", switch_script, mode],
            ["sudo", "-n", "/usr/bin/bash", switch_script, mode],
            ["/usr/bin/bash", switch_script, mode],
        ]
        for cmd in cmds:
            try:
                proc = subprocess.run(cmd, capture_output=True, text=True, timeout=35)
                if proc.returncode == 0:
                    return
            except Exception:
                continue
        print(
            f"[WIFI] Gagal pindah mode ke '{mode}'. Jalankan ./install_autostart.sh & ./setup_ap.sh.",
            file=sys.stderr,
        )

    threading.Thread(target=_worker, name=f"WifiSwitch-{mode}", daemon=True).start()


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

        cmds = [["sudo", "-n", p, sys_cmd] for p in candidates]
        cmds.extend([[p, sys_cmd] for p in candidates])
        cmds.append(
            ["sudo", "-n", "/usr/sbin/shutdown", "-h" if action == "shutdown" else "-r", "now"]
        )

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
    data_store: Optional[DataStore] = None,
    restart_callback: Optional[Callable[[], None]] = None,
) -> type[BaseHTTPRequestHandler]:
    active_store = data_store or (coordinator.data_store if coordinator else None) or DataStore(
        controller.config.output_dir
    )
    active_coordinator = coordinator or CaptureCoordinator(controller, data_store=active_store)
    if active_coordinator.data_store is None:
        active_coordinator.data_store = active_store

    class CameraRequestHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:
            if args and isinstance(args[0], str):
                if "/api/status" in args[0] or "/api/esp32/logs" in args[0]:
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

        def _send_download(self, filename: str, data: bytes, content_type: str) -> None:
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def _read_json_body(self) -> Dict[str, Any]:
            length = int(self.headers.get("Content-Length", "0") or 0)
            if length <= 0:
                return {}
            raw = self.rfile.read(length)
            return json.loads(raw.decode("utf-8"))

        def do_GET(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            qs = urllib.parse.parse_qs(parsed.query)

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
                status_payload["disk"] = active_store.get_disk_usage()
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

            if path == "/api/esp32/logs":
                after_seq = int((qs.get("after") or ["0"])[0] or 0)
                if serial_bridge is None:
                    self._send_json({"latest_seq": 0, "logs": []})
                else:
                    self._send_json(serial_bridge.get_logs_since(after_seq=after_seq))
                return

            if path == "/api/sessions":
                self._send_json(
                    {
                        "active_session": active_store.get_active_session(),
                        "sessions": active_store.list_sessions(),
                    }
                )
                return

            if path == "/api/data":
                sid_raw = (qs.get("session_id") or [None])[0]
                sid = int(sid_raw) if sid_raw is not None and str(sid_raw).isdigit() else None
                limit = int((qs.get("limit") or ["200"])[0] or 200)
                rows = active_store.list_measurements(session_id=sid, limit=limit, ascending=False)
                self._send_json({"rows": rows, "count": len(rows)})
                return

            if path == "/api/export/csv":
                try:
                    sid_raw = (qs.get("session_id") or [None])[0]
                    sid = int(sid_raw) if sid_raw is not None and str(sid_raw).isdigit() else None
                    fname, payload = active_store.export_csv_bytes(session_id=sid)
                    self._send_download(fname, payload, "text/csv; charset=utf-8")
                except KeyError as exc:
                    self._send_json({"error": str(exc)}, HTTPStatus.NOT_FOUND)
                return

            if path == "/api/export/zip":
                try:
                    sid_raw = (qs.get("session_id") or [None])[0]
                    sid = int(sid_raw) if sid_raw is not None and str(sid_raw).isdigit() else None
                    fname, payload = active_store.export_zip_bytes(session_id=sid)
                    self._send_download(fname, payload, "application/zip")
                except KeyError as exc:
                    self._send_json({"error": str(exc)}, HTTPStatus.NOT_FOUND)
                return

            if path == "/api/system/info":
                self._send_json(
                    {
                        "hostname": socket.gethostname(),
                        "platform": sys.platform,
                        "ip": get_local_ip(),
                        "server_time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                        "wifi": get_wifi_status(),
                        "disk": active_store.get_disk_usage(),
                        "db_counts": active_store.get_counts(),
                        "mock": controller.mock,
                    }
                )
                return

            if path == "/api/photos":
                self._send_json({"photos": controller.list_captures(limit=40)})
                return

            if path == "/api/calibrate/lens-shading/check":
                try:
                    uniformity = controller.check_color_uniformity()
                    self._send_json(
                        {
                            "ok": True,
                            "tuning": controller.get_tuning_status(),
                            "uniformity": uniformity,
                        }
                    )
                except Exception as exc:
                    self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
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

                if path == "/api/esp32/logs/clear":
                    if serial_bridge is not None:
                        serial_bridge.clear_logs()
                    self._send_json({"ok": True})
                    return

                if path == "/api/sessions":
                    sess = active_store.create_session(
                        name=body.get("name", ""),
                        notes=body.get("notes", ""),
                        activate=body.get("activate", True),
                    )
                    self._send_json({"ok": True, "session": sess})
                    return

                if path.startswith("/api/sessions/") and path.endswith("/activate"):
                    sid_str = path[len("/api/sessions/") : -len("/activate")].strip("/")
                    if not sid_str.isdigit():
                        self._send_json({"error": "ID sesi tidak valid"}, HTTPStatus.BAD_REQUEST)
                        return
                    sess = active_store.set_active_session(int(sid_str))
                    if sess is None:
                        self._send_json({"error": "Sesi tidak ditemukan"}, HTTPStatus.NOT_FOUND)
                        return
                    self._send_json({"ok": True, "session": sess})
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

                if path == "/api/calibrate/lens-shading":
                    res = controller.calibrate_lens_shading(
                        luminance_strength=float(body.get("luminance_strength", 0.85)),
                        adaptive=bool(body.get("adaptive", False)),
                        num_frames=int(body.get("num_frames", 5)),
                        max_lum_gain=float(body.get("max_lum_gain", 3.5)),
                        smooth=bool(body.get("smooth", True)),
                    )
                    will_restart = bool(res.get("requires_restart") and restart_callback is not None)
                    res["restarting"] = will_restart
                    self._send_json(res)
                    if will_restart and restart_callback is not None:
                        restart_callback()
                    return

                if path == "/api/calibrate/lens-shading/reset":
                    res = controller.reset_lens_shading()
                    will_restart = bool(res.get("requires_restart") and restart_callback is not None)
                    res["restarting"] = will_restart
                    self._send_json(res)
                    if will_restart and restart_callback is not None:
                        restart_callback()
                    return

                if path == "/api/system/sync-time":
                    epoch_ms = float(body.get("epoch_ms") or 0)
                    ok, msg = _sync_host_clock(epoch_ms)
                    self._send_json(
                        {"ok": ok, "message": msg, "server_time": datetime.now().strftime("%Y-%m-%d %H:%M:%S")},
                        HTTPStatus.OK if ok else HTTPStatus.BAD_REQUEST,
                    )
                    return

                if path == "/api/system/wifi":
                    mode = str(body.get("mode", "")).strip().lower()
                    if mode not in ("ap", "client") or body.get("confirm") is not True:
                        self._send_json(
                            {"error": "Kirim {\"mode\": \"ap\"|\"client\", \"confirm\": true}"},
                            HTTPStatus.BAD_REQUEST,
                        )
                        return
                    if controller.mock or not sys.platform.startswith("linux"):
                        self._send_json(
                            {
                                "ok": True,
                                "simulated": True,
                                "mode": mode,
                                "message": f"[SIMULASI] Pindah WiFi ke mode '{mode}' diterima.",
                            }
                        )
                        return
                    _schedule_wifi_switch(mode)
                    msg = (
                        "Memindahkan Raspberry Pi ke Access Point 'FreshScan-Colorimetry' (192.168.4.1)..."
                        if mode == "ap"
                        else "Memindahkan Raspberry Pi ke WiFi Internet tersimpan (auto-fallback ke AP bila gagal)..."
                    )
                    self._send_json({"ok": True, "simulated": False, "mode": mode, "message": msg})
                    return

                if path in ("/api/system/shutdown", "/api/system/reboot"):
                    action = "shutdown" if path.endswith("/shutdown") else "reboot"
                    if body.get("confirm") is not True:
                        self._send_json(
                            {"error": 'Konfirmasi diperlukan (kirim {"confirm": true})'},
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
                        "Kamera ditutup & database disinkronkan. Raspberry Pi 5 akan mati dalam ~3 detik — "
                        "tunggu LED hijau berhenti berkedip sebelum mencabut daya."
                        if action == "shutdown"
                        else "Kamera ditutup & database disinkronkan. Raspberry Pi 5 sedang reboot (~20 detik)..."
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

            if path.startswith("/api/sessions/"):
                sid_str = path[len("/api/sessions/") :].strip("/")
                if not sid_str.isdigit():
                    self._send_json({"error": "ID sesi tidak valid"}, HTTPStatus.BAD_REQUEST)
                    return
                ok = active_store.delete_session(int(sid_str), delete_files=True)
                if ok:
                    self._send_json({"ok": True, "deleted_session_id": int(sid_str)})
                else:
                    self._send_json({"error": "Sesi tidak ditemukan"}, HTTPStatus.NOT_FOUND)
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
        description="FreshScan Web Control Panel Terpadu (Offline Standalone) untuk Raspberry Pi 5"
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
        "--out-dir",
        default=None,
        help="Override folder penyimpanan foto & database SQLite (opsional)",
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
        "--tuning-file",
        default=None,
        help="File tuning libcamera JSON ('auto', 'default', atau path file .json)",
    )
    parser.add_argument(
        "--mock",
        action="store_true",
        help="Jalankan mode simulasi tanpa kamera fisik (untuk testing/preview)",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    cfg = CameraConfig.load(args.config)
    if args.camera is not None:
        cfg.camera_index = args.camera
    if args.out_dir is not None:
        cfg.output_dir = args.out_dir
    if args.tuning_file is not None:
        cfg.tuning_file = args.tuning_file

    controller = CameraController(config=cfg, config_path=args.config, mock=args.mock)
    controller.start(start_grabber=True)

    data_store = DataStore(controller.config.output_dir)
    coordinator = CaptureCoordinator(controller, data_store=data_store)
    serial_bridge = Esp32SerialBridge(coordinator, port=args.serial, baudrate=args.baud)
    serial_bridge.start()

    restart_event = threading.Event()
    server_holder: Dict[str, Any] = {}

    def _request_clean_restart() -> None:
        if restart_event.is_set():
            return
        restart_event.set()

        def _trigger_shutdown() -> None:
            time.sleep(0.8)
            srv = server_holder.get("server")
            if srv is not None:
                try:
                    srv.shutdown()
                except Exception:
                    pass

        threading.Thread(target=_trigger_shutdown, name="IspReloadTrigger", daemon=True).start()

    server = ThreadingHTTPServer(
        (args.host, args.port),
        make_handler(
            controller,
            coordinator,
            serial_bridge,
            data_store,
            restart_callback=_request_clean_restart,
        ),
    )
    server.daemon_threads = True
    server_holder["server"] = server

    local_ip = get_local_ip()
    tuning_st = controller.get_tuning_status()
    tuning_label = (
        f"TERKALIBRASI ({tuning_st['active_file']})"
        if tuning_st["active"]
        else "default sistem"
    )
    print("=" * 68)
    print("  FreshScan Colorimetry Web Control Panel AKTIF (Standalone Offline)")
    print(f"  Sensor     : {controller.camera_info['model']}")
    print(f"  Tuning ISP : {tuning_label}")
    print(f"  Lokal Pi   : http://localhost:{args.port}")
    print(f"  Jaringan   : http://{local_ip}:{args.port}  (AP: http://192.168.4.1:{args.port})")
    print(f"  USB Serial : {args.serial} @ {args.baud} baud")
    print(f"  Database   : {data_store.db_path.resolve()}")
    print(f"  Folder Foto: {Path(controller.config.output_dir).resolve()}")
    print("  Tekan Ctrl+C untuk berhenti.")
    print("=" * 68)

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nMenghentikan server FreshScan...")
    finally:
        serial_bridge.stop()
        server.server_close()
        controller.stop()
        print("Kamera & database ditutup dengan aman.")

    if restart_event.is_set():
        print("Memuat ulang proses FreshScan agar tuning ISP baru aktif...")
        sys.stdout.flush()
        sys.stderr.flush()
        time.sleep(0.3)
        os.execv(sys.executable, [sys.executable, *sys.argv])


if __name__ == "__main__":
    main()
