#!/usr/bin/env bash
# Setup WiFi Access Point (Offline Standalone) di Raspberry Pi 5 menggunakan NetworkManager (nmcli)
#
# SSID Default     : FreshScan-Colorimetry
# Password Default : colorimetry!
# IP Statis Raspi  : 192.168.4.1
#
# Penggunaan:
#   ./setup_ap.sh              # Buat/perbarui profil FreshScan-AP (tidak langsung memutus SSH WiFi)
#   ./setup_ap.sh --activate   # Buat profil sekaligus langsung aktifkan mode Access Point

set -euo pipefail
set +H

AP_CONN_NAME="${AP_CONN_NAME:-FreshScan-AP}"
AP_SSID="${AP_SSID:-FreshScan-Colorimetry}"
AP_PASS="${AP_PASS:-colorimetry!}"
AP_IP="${AP_IP:-192.168.4.1/24}"
WIFI_IFACE="${WIFI_IFACE:-wlan0}"
ACTIVATE_NOW=0

if [ "${1:-}" = "--activate" ]; then
  ACTIVATE_NOW=1
fi

if ! command -v nmcli >/dev/null 2>&1; then
  echo "[ERROR] nmcli (NetworkManager) tidak ditemukan. Pastikan menggunakan Raspberry Pi OS Bookworm/terbaru." >&2
  exit 1
fi

if [ "${#AP_PASS}" -lt 8 ]; then
  echo "[ERROR] Password WPA2 minimal 8 karakter." >&2
  exit 1
fi

echo "============================================================"
echo "  Setup WiFi Access Point Raspberry Pi 5 (FreshScan Offline)"
echo "============================================================"
echo "  Profil NM : ${AP_CONN_NAME}"
echo "  Interface : ${WIFI_IFACE}"
echo "  SSID      : ${AP_SSID}"
echo "  Password  : ${AP_PASS}"
echo "  IP Raspi  : ${AP_IP}"
echo "============================================================"

# Pastikan radio WiFi menyala
sudo nmcli radio wifi on || true

# Hapus profil lama dengan nama sama jika sudah ada agar konfigurasi bersih
if nmcli -t -f NAME connection show | grep -Fxq "${AP_CONN_NAME}"; then
  echo "[1/3] Menghapus profil lama '${AP_CONN_NAME}'..."
  sudo nmcli connection delete "${AP_CONN_NAME}" >/dev/null
fi

echo "[2/3] Membuat profil Access Point '${AP_CONN_NAME}'..."
sudo nmcli connection add \
  type wifi \
  ifname "${WIFI_IFACE}" \
  con-name "${AP_CONN_NAME}" \
  autoconnect no \
  ssid "${AP_SSID}"

sudo nmcli connection modify "${AP_CONN_NAME}" \
  802-11-wireless.mode ap \
  802-11-wireless.band bg \
  802-11-wireless.channel 6 \
  wifi-sec.key-mgmt wpa-psk \
  wifi-sec.proto rsn \
  wifi-sec.pairwise ccmp \
  wifi-sec.group ccmp \
  wifi-sec.psk "${AP_PASS}" \
  ipv4.method shared \
  ipv4.addresses "${AP_IP}" \
  ipv6.method disabled

echo "[3/3] Profil Access Point berhasil disimpan!"
echo ""
if [ "${ACTIVATE_NOW}" -eq 1 ]; then
  APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
  echo "Mengaktifkan mode Access Point sekarang..."
  exec "${APP_DIR}/switch_wifi_mode.sh" ap
else
  echo "Profil siap digunakan. Untuk beralih mode WiFi kapan saja:"
  echo "  Aktifkan Access Point : ./switch_wifi_mode.sh ap"
  echo "  Kembali ke WiFi Lab   : ./switch_wifi_mode.sh client"
  echo "  Cek status WiFi       : ./switch_wifi_mode.sh status"
  echo ""
  echo "Setelah mode AP aktif:"
  echo "  1. Sambungkan HP/laptop ke WiFi '${AP_SSID}' (password: '${AP_PASS}')"
  echo "  2. Buka browser ke: http://192.168.4.1:8000"
fi
