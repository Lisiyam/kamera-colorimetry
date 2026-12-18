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
sudo apt install -y python3-picamera2 python3-opencv python3-pil python3-numpy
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
python3 camera_web.py --port 8080 --camera 0
```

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

## 4. Struktur File
- `camera_controller.py` — Modul inti pengontrol Picamera2 (thread-safe, capture JPG/PNG/DNG, live controls, metadata).
- `camera_web.py` — Server Web Live Stream & Control Panel (tanpa dependensi framework web).
- `camera_desktop.py` — Aplikasi desktop live preview OpenCV.
- `camera_cli.py` — Utilitas CLI untuk foto tunggal & timelapse.
- `camera_config.json` — File konfigurasi default yang bisa diedit manual maupun disimpan dari UI.
- `check_camera.sh` — Script diagnostik kamera CSI di Raspberry Pi 5.
