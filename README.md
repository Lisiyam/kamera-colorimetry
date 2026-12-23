# Kamera CSI Raspberry Pi 5 — Live Preview, Take Foto & Konfigurasi

Paket script Python untuk menjalankan kamera CSI di **Raspberry Pi 5** (termasuk modul pihak ketiga seperti **HBV-Raspberry-150FPC** wide-angle/fisheye bersensor **OV5647 5MP** atau **IMX219 8MP**) berbasis **Picamera2 / libcamera**.

Mendukung 3 mode penggunaan:
1. **Web Control Panel (`camera_web.py`)** — Live stream + semua slider konfigurasi + tombol take foto & galeri via browser (tanpa perlu install Flask).
2. **Desktop Live Preview (`camera_desktop.py`)** — Jendela live OpenCV langsung di monitor Raspberry Pi 5 dengan shortcut keyboard.
3. **CLI & Timelapse (`camera_cli.py`)** — Ambil 1 foto atau timelapse otomatis dari terminal.

---

## 1. Setup Wajib di Raspberry Pi 5 (Khusus Modul HBV / Pihak Ketiga)

Kamera pada foto menggunakan kabel **HBV-Raspberry-150FPC** (15-pin ke 22-pin FPC) dan modul wide-angle pihak ketiga (umumnya **OV5647 5MP** atau **IMX219 8MP**). Di Raspberry Pi 5 (OS Bookworm/terbaru), `camera_auto_detect=1` sering gagal mendeteksi modul non-resmi sehingga perlu konfigurasi manual:

### a. Pastikan arah kabel FPC benar
- Pada port `CAM/DISP 0` atau `CAM/DISP 1` di board Raspberry Pi 5, pastikan **sisi kontak logam kabel FPC menghadap ke arah port Ethernet/USB** (menjauhi port mini-HDMI).

### b. Cek deteksi awal
```bash
chmod +x check_camera.sh
./check_camera.sh
```
Atau langsung:
```bash
rpicam-hello --list-cameras
```

### c. Jika kamera belum terdeteksi, edit `/boot/firmware/config.txt`
```bash
sudo nano /boot/firmware/config.txt
```
1. Ubah baris `camera_auto_detect=1` menjadi:
   ```ini
   camera_auto_detect=0
   ```
2. Tambahkan di paling bawah bagian `[all]` sesuai **sensor** dan **port** yang dipakai:
   ```ini
   [all]
   # Pilih SATU yang sesuai dengan kamera Anda:
   dtoverlay=ov5647          # Jika sensor OV5647 (5MP) di port CAM1 (dekat Ethernet)
   # dtoverlay=ov5647,cam0   # Jika sensor OV5647 (5MP) di port CAM0 (dekat USB-C power)
   # dtoverlay=imx219        # Jika sensor IMX219 (8MP) di port CAM1
   # dtoverlay=imx219,cam0   # Jika sensor IMX219 (8MP) di port CAM0
   ```
   > **Tips:** Jika belum yakin sensornya OV5647 atau IMX219, coba `dtoverlay=ov5647` terlebih dahulu (paling umum untuk modul HBV PCB hitam lensa fisheye), reboot, lalu cek `rpicam-hello --list-cameras`. Jika tidak muncul, ganti ke `dtoverlay=imx219` (atau tambahkan `,cam0` bila kabel terpasang di slot CAM0).

3. Simpan (`Ctrl+O`, `Enter`, `Ctrl+X`) lalu reboot:
   ```bash
   sudo reboot
   ```

---

## 2. Install Dependensi di Raspberry Pi 5

Gunakan paket sistem (`apt`) agar `picamera2` dan `libcamera` terhubung langsung ke driver Raspberry Pi OS:

```bash
sudo apt update
sudo apt install -y python3-picamera2 python3-opencv python3-pil python3-numpy python3-serial
```

Jika akan memakai **Opsi 3 (USB Serial ESP32-S3)**, tambahkan user ke grup `dialout` sekali saja lalu login ulang/reboot:
```bash
sudo usermod -aG dialout $USER
```

*(Jika menggunakan virtual environment Python, buat dengan flag `--system-site-packages`: `python3 -m venv --system-site-packages venv` agar `picamera2` dan `libcamera` tetap terbaca.)*

---

## 3. Cara Menjalankan Script

### Mode A: Web Control Panel (Paling Lengkap — Direkomendasikan)
Jalankan di Raspberry Pi 5:
```bash
python3 camera_web.py
```
Lalu buka alamat yang muncul di terminal, misalnya:
- Di browser Raspberry Pi 5: `http://localhost:8000`
- Dari laptop/HP (WiFi sama): `http://<IP-RASPBERRY-PI>:8000`

Fitur yang tersedia di Web UI:
- **Live Streaming MJPEG** real-time dengan info telemetri (FPS, Exposure, Gain, ColourGains R/B, Temp K, Lux).
- **Ambil Foto** (klik tombol atau tekan **Spasi**) dalam format **JPG**, **PNG (lossless)**, atau **DNG (RAW sensor)** pada resolusi penuh sensor + file metadata `.json`.
- **Lock AE & AWB (1 Klik)** — mengunci exposure, gain, dan white balance saat ini ke mode manual (sangat berguna agar warna foto konsisten untuk kolorimetri/eksperimen).
- **Konfigurasi Live**: Resolusi, FPS, Digital Zoom (1x–4x), Flip Horizontal/Vertikal, Auto/Manual Exposure (Shutter Speed + Gain), EV Compensation, Auto/Manual White Balance (Red/Blue Gain), Brightness, Contrast, Saturation, Sharpness.
- **Probe Warna ROI Tengah** — opsional menampilkan kotak ROI di tengah gambar beserta pembacaan live rata-rata **RGB, HEX, dan HSV**.
- **Simpan / Muat / Reset Config** ke `camera_config.json` & **Galeri Foto** (preview, download, hapus).

Opsi tambahan:
```bash
# Dual-Mode (HTTP + otomatis deteksi kabel USB Serial ESP32-S3) — DEFAULT
python3 camera_web.py --port 8000 --camera 0 --serial auto

# Tentukan port USB Serial secara manual (mis. /dev/ttyUSB0 atau /dev/serial/by-id/...)
python3 camera_web.py --serial /dev/ttyUSB0 --baud 115200

# Hanya HTTP REST API lokal (matikan listener USB Serial)
python3 camera_web.py --serial off
```

---

## 4. Integrasi Dual-Mode dengan ESP32-S3 (Sensor TCS34725 pH Membran)

`camera_web.py` mendukung **Dual-Mode (Opsi 2 + Opsi 3)** secara bersamaan dengan **deduplikasi otomatis berbasis `id` pengukuran** (`FoodSensor-01-<boot>-<seq>`), sehingga 1 kali scan TCS34725 hanya akan menghasilkan **1 foto membran** walaupun kedua jalur aktif:

### Opsi 2 — HTTP REST API Lokal via WiFi
- Pastikan Raspberry Pi 5 dan ESP32-S3 berada di jaringan WiFi yang sama (disarankan set **Static IP** untuk Raspberry Pi 5).
- Di firmware ESP32-S3 (`include/iot_config.h`), pastikan:
  ```cpp
  #define ENABLE_CAM_HTTP   1
  #define CAM_API_URL       "http://<IP-RASPBERRY-PI>:8000/api/capture"
  ```
- Setiap selesai scan warna TCS34725, ESP32-S3 mengirim `POST /api/capture` dengan JSON:
  ```json
  {
    "source": "http",
    "sensor_data": { "id": "FoodSensor-01-1-1", "pH": 6.42, "status": "CAUTION", ... }
  }
  ```

### Opsi 3 — Kabel USB Serial (100% Offline)
- Colokkan kabel **USB data** dari port USB-A Raspberry Pi 5 ke port USB-C berlabel **UART** pada board **ESP32-S3-DevKitC-1**.
- Pastikan adaptor Raspberry Pi 5 cukup kuat (**5V 5A**), dan sensor (TCS34725 GY-33 & BME280) disuplai stabil dengan **GND disatukan** ke ESP32-S3.
- Di firmware ESP32-S3 (`include/iot_config.h`), pastikan `#define ENABLE_CAM_SERIAL 1`.
- Protokol baris USB Serial (otomatis dipisahkan dari MQTT `/log` dan membuka port tanpa auto-reset DTR/RTS):
  - ESP32 → Raspi: `@@CAM_CAPTURE:<json_sensor_data>`
  - Raspi → ESP32: `@@CAM_OK:<nama_file>` / `@@CAM_DUP:<nama_file>` / `@@CAM_ERR:<pesan>`

### Hasil File Foto & Log Sinkronisasi
- Foto membran disimpan otomatis dengan nama berisi timestamp, ID pengukuran, estimasi pH, dan status, misalnya:
  `captures/20261221_140530_FoodSensor-01-3-10_pH6_42_CAUTION.png`
- File sidecar `.json` menyertakan metadata kamera **dan** objek `sensor_data` lengkap dari ESP32-S3.
- File **`captures/capture_log.csv`** mencatat tabel gabungan seluruh foto + data TCS34725 (pH, status, CIELCh, RGB/raw) dan BME280 (suhu, RH, tekanan) — bisa langsung diunduh dari Web UI.
- Untuk mengambil foto secara manual dari ESP32-S3, kirim perintah `capture` lewat Serial Monitor atau dashboard MQTT (`remote_dashboard_kalibrasi1.1.html`).

### Mode B: Live Preview Desktop (Jendela OpenCV di Monitor Pi 5)
```bash
python3 camera_desktop.py
```
Shortcut keyboard:
| Tombol | Fungsi |
|---|---|
| `Space` / `c` | Ambil foto (simpan ke folder `captures/`) |
| `l` | Lock / Unlock AE & AWB (Auto ↔ Manual) |
| `r` | Toggle kotak ROI tengah & info warna RGB/HEX |
| `h` / `v` | Toggle Flip Horizontal / Vertikal |
| `+` / `-` | Digital Zoom In / Out |
| `[` / `]` | Turunkan / Naikkan Exposure (Manual µs atau EV saat AE ON) |
| `,` / `.` | Turunkan / Naikkan Analogue Gain (mode manual) |
| `g` | Tampilkan / Sembunyikan HUD |
| `s` | Simpan konfigurasi saat ini ke `camera_config.json` |
| `0` | Reset pengaturan kamera ke default |
| `q` / `Esc` | Keluar |

### Mode C: CLI & Timelapse (Terminal / Otomasi)
```bash
# 1. Lihat daftar kamera CSI yang terdeteksi
python3 camera_cli.py --list

# 2. Ambil 1 foto memakai setting dari camera_config.json
python3 camera_cli.py --photo

# 3. Ambil foto PNG lossless dengan manual exposure & white balance
python3 camera_cli.py --photo --format png --exposure 15000 --gain 1.0 --awb-off --rgain 1.65 --bgain 1.50

# 4. Ambil 10 foto timelapse tiap 5 detik (AE & AWB dikunci otomatis setelah warmup)
python3 camera_cli.py --timelapse 10 --interval 5 --lock-ae-awb --format png --prefix sampel_uji
```

### Mode Simulasi (`--mock`)
Semua script mendukung flag `--mock` agar bisa dicoba di laptop Windows/Linux tanpa kamera fisik:
```bash
python3 camera_web.py --mock
```

---

## 5. Kalibrasi Lens Shading (Hilangkan Tepi Pink / Vignetting Warna)

Modul kamera pihak ketiga berlensa wide-angle / fisheye (seperti **HBV OV5647** atau **IMX219**) sering menghasilkan gambar dengan **bagian tengah agak hijau/cyan dan pinggiran/tepi berwarna pink/magenta** di Raspberry Pi 5. Penyebabnya adalah tabel **ALSC (Automatic Lens Shading Correction)** bawaan sistem (`/usr/share/libcamera/ipa/rpi/pisp/*.json`) dikalibrasi untuk lensa resmi Raspberry Pi, bukan lensa wide-angle pihak ketiga.

Proyek ini menyediakan kalibrasi ALSC otomatis langsung dari data **RAW Bayer 16-bit** untuk membentuk tabel `rpi.alsc` (`32x32` untuk Raspberry Pi 5 PiSP, atau `16x12` untuk Pi 4 VC4) ke file `camera_tuning_custom.json`:

### Cara 1 — Langsung dari Web UI (1 Klik, Paling Mudah)
1. Buka Web Control Panel (`http://<IP-RASPI>:8000` atau `http://192.168.4.1:8000`) → masuk ke tab **2. Kamera & Galeri**.
2. Letakkan **kertas putih matte polos** memenuhi seluruh pandangan kamera dengan lampu/LED menyala merata.
3. Pada panel **0. Kalibrasi Lens Shading (Hilangkan Tepi Pink)**, klik **Kalibrasi dari Kertas Putih**.
4. Server akan menangkap 5 frame RAW Bayer, membuat `camera_tuning_custom.json`, lalu otomatis memuat ulang ISP kamera (~3 detik). Tepi pink akan hilang langsung di hardware ISP pada 30 FPS.

### Cara 2 — Lewat Terminal Raspberry Pi 5 (`calibrate_camera.py`)
```bash
cd ~/kamera-colorimetry
# Jika service Web UI berjalan di background, hentikan sementara:
sudo systemctl stop freshscan-camera

# Arahkan kamera ke kertas putih polos merata, lalu jalankan kalibrasi:
python3 calibrate_camera.py

# Uji langsung di layar Pi 5 dengan rpicam-hello:
rpicam-hello --tuning-file camera_tuning_custom.json

# Jalankan kembali service Web UI (otomatis memuat camera_tuning_custom.json):
sudo systemctl start freshscan-camera
```

Opsi tambahan `calibrate_camera.py`:
- `--luminance-strength 1.0` — perataan kecerahan sudut 100% (default `0.85`).
- `--adaptive` — aktifkan ALSC adaptif (`n_iter=100`); default adalah **statis (`n_iter=0`)** agar warna membran kolorimetri tidak bergeser saat pengukuran.
- `--flat-alsc` — buat tabel ALSC netral (semua `1.0`) untuk diagnosa optik.
- `--reset` — hapus `camera_tuning_custom.json` dan kembali ke tuning bawaan sistem.

> Selama `camera_config.json` bernilai `"tuning_file": "auto"`, seluruh script (`camera_web.py`, `camera_desktop.py`, `camera_cli.py`) akan **otomatis** memakai `camera_tuning_custom.json` jika tersedia.

---

## 6. Mode Standalone 100% Offline (Access Point + Database SQLite + Headless Auto-Start)

Raspberry Pi 5 dapat berjalan sebagai **server & database pusat 100% offline** tanpa internet, tanpa router lab, dan tanpa monitor:
- **WiFi Access Point bawaan:** SSID **`FreshScan-Colorimetry`**, Password **`colorimetry!`**, IP statis **`192.168.4.1`**.
- **Satu Web Control Panel Terpadu (`http://192.168.4.1:8000`):**
  1. **Tab Kontrol & Sensor:** kontrol ESP32-S3 via kabel USB Serial (`Mulai Scan`, `Stop`, `Scan 1x + Foto`, `Warm-up TCS`, `Interval`, `Kalibrasi WHITE/DARK`), pembacaan pH/CIELCh/RGB/BME280, live preview mini, & Serial Monitor.
  2. **Tab Kamera & Galeri:** live MJPEG penuh, Lock AE & AWB, semua slider kamera, & galeri foto.
  3. **Tab Data & Unduh:** database SQLite (`captures/freshscan.db`), manajemen **Sesi Pengujian**, grafik tren pH offline, tabel riwayat, & tombol **Unduh CSV** maupun **Unduh ZIP (CSV + semua foto + JSON)**.
  4. **Tab Sistem Raspi:** auto sync jam dari browser, pindah mode WiFi **Access Point ↔ WiFi Internet** (anti-terkunci dengan *auto-fallback* 20 detik ke AP), cek SD Card, & **Safe Shutdown / Reboot**.

### Setup 1 Kali di Raspberry Pi 5
```bash
cd ~/kamera-colorimetry
git pull
chmod +x setup_ap.sh switch_wifi_mode.sh install_autostart.sh uninstall_autostart.sh
./install_autostart.sh     # Pasang auto-start systemd + izin Safe Shutdown, Sync Jam, & WiFi Switch
./setup_ap.sh              # Buat profil WiFi AP 'FreshScan-Colorimetry' (password: 'colorimetry!')
./switch_wifi_mode.sh ap   # Aktifkan mode Access Point (atau jalankan saat siap offline)
```

Setelah aktif:
- Sambungkan HP/laptop ke WiFi **`FreshScan-Colorimetry`** (password: **`colorimetry!`**) lalu buka **`http://192.168.4.1:8000`**.
- Jika sewaktu-waktu butuh internet di Raspi untuk `git pull` / update:
  - Klik **Pindah ke WiFi Internet** di Tab **4. Sistem Raspi**, atau jalankan `./switch_wifi_mode.sh client` via SSH, atau cukup colok kabel LAN Ethernet.
- Untuk melihat log service:
  ```bash
  sudo systemctl status freshscan-camera
  journalctl -u freshscan-camera -f
  ./uninstall_autostart.sh   # bila ingin menonaktifkan auto-start
  ```

---

## 7. Struktur File
- `camera_controller.py` — Modul inti pengontrol Picamera2 (thread-safe, capture JPG/PNG/DNG, live controls, custom tuning ALSC, metadata JSON & log CSV).
- `lens_calibration.py` — Engine kalibrasi Lens Shading (ALSC) Pi 5 PiSP (32×32) & Pi 4 VC4 (16×12) dari RAW Bayer + pengukur keseragaman warna tepi vs tengah.
- `calibrate_camera.py` — Utilitas CLI kalibrasi otomatis kertas putih + verifikasi Sebelum vs Sesudah (`camera_tuning_custom.json`).
- `data_store.py` — Database lokal SQLite (`freshscan.db`), manajemen Sesi Pengujian, & export CSV/ZIP paket lengkap.
- `esp32_bridge.py` — Bridge USB Serial 2 arah & koordinator deduplikasi `entry_id` + status/log live ESP32-S3.
- `camera_web.py` — Server Web Control Panel Terpadu 4-Tab (Kontrol ESP32, Kamera/Galeri, Data/Unduh, Sistem Raspi).
- `setup_ap.sh` / `switch_wifi_mode.sh` — Setup WiFi Access Point `FreshScan-Colorimetry` & switch AP ↔ WiFi Internet (auto-fallback).
- `install_autostart.sh` / `uninstall_autostart.sh` — Installer & uninstaller auto-start `systemd` + izin headless.
- `remote_dashboard_kalibrasi1.1.html` — Dashboard Web MQTT opsional (bila `ENABLE_IOT 1` diaktifkan di ESP32-S3).
- `camera_desktop.py` — Aplikasi desktop live preview OpenCV.
- `camera_cli.py` — Utilitas CLI untuk foto tunggal & timelapse.
- `camera_config.json` — File konfigurasi default yang bisa diedit manual maupun disimpan dari UI.
- `check_camera.sh` — Script diagnostik kamera CSI & dependensi Python di Raspberry Pi 5.
