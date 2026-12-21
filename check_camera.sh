#!/usr/bin/env bash
# Script diagnostik kamera CSI (HBV OV5647 / IMX219 / dll.) di Raspberry Pi 5

set -u

echo "============================================================"
echo "  Diagnostik Kamera CSI - Raspberry Pi 5"
echo "============================================================"

if [ -f /proc/device-tree/model ]; then
  echo -n "Model Board : "
  tr -d '\0' < /proc/device-tree/model
  echo ""
fi

if [ -f /etc/os-release ]; then
  echo -n "OS          : "
  grep PRETTY_NAME /etc/os-release | cut -d= -f2 | tr -d '"'
fi

echo ""
echo "[1] Cek pengaturan kamera di /boot/firmware/config.txt:"
CFG="/boot/firmware/config.txt"
if [ ! -f "$CFG" ] && [ -f "/boot/config.txt" ]; then
  CFG="/boot/config.txt"
fi
if [ -f "$CFG" ]; then
  grep -nE '^(camera_auto_detect|dtoverlay=(ov5647|imx219|imx477|imx708|imx296|vc4))' "$CFG" || echo "  (Tidak ditemukan baris khusus kamera selain default)"
else
  echo "  File config.txt tidak ditemukan."
fi

echo ""
echo "[2] Cek deteksi kamera via rpicam-hello:"
CAM_TOOL=""
if command -v rpicam-hello >/dev/null 2>&1; then
  CAM_TOOL="rpicam-hello"
elif command -v libcamera-hello >/dev/null 2>&1; then
  CAM_TOOL="libcamera-hello"
fi

if [ -n "$CAM_TOOL" ]; then
  if ! "$CAM_TOOL" --list-cameras; then
    echo ""
    echo "  [!] Kamera belum terdeteksi!"
  fi
else
  echo "  rpicam-hello / libcamera-hello tidak ditemukan."
  echo "  Install dengan: sudo apt install -y rpicam-apps"
fi

echo ""
echo "[3] Cek dependensi Python:"
python3 - <<'PY'
mods = ["picamera2", "libcamera", "numpy", "cv2", "PIL", "simplejpeg", "serial"]
for m in mods:
    try:
        __import__(m)
        print(f"  [OK]   {m}")
    except ImportError:
        print(f"  [MISS] {m}")
PY

echo ""
echo "============================================================"
echo "Tips jika kamera HBV wide-angle belum terdeteksi di Pi 5:"
echo "  1. Pastikan sisi kontak logam (perak/emas) kabel FPC 22-pin"
echo "     menghadap ke arah port Ethernet/USB (menjauhi port HDMI)."
echo "  2. Edit /boot/firmware/config.txt:"
echo "       camera_auto_detect=0"
echo "       [all]"
echo "       dtoverlay=ov5647          # jika sensor 5MP OV5647 di CAM1"
echo "       # dtoverlay=ov5647,cam0   # jika terpasang di port CAM0"
echo "       # dtoverlay=imx219        # jika sensor 8MP IMX219 di CAM1"
echo "       # dtoverlay=imx219,cam0   # jika sensor 8MP IMX219 di CAM0"
echo "  3. Simpan lalu jalankan: sudo reboot"
echo "============================================================"
