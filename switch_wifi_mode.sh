#!/usr/bin/env bash
# Pindah Mode WiFi Raspberry Pi 5: Access Point (Offline) <-> WiFi Client (Internet)
#
# Fitur anti-terkunci (auto-fallback):
#   Saat berpindah ke mode 'client', jika WiFi lab/internet gagal tersambung dalam 20 detik,
#   script otomatis mengembalikan Raspberry Pi ke mode Access Point 'FreshScan-Colorimetry'.
#
# Penggunaan:
#   ./switch_wifi_mode.sh ap              # Aktifkan Access Point (FreshScan-Colorimetry / 192.168.4.1)
#   ./switch_wifi_mode.sh client          # Pindah ke WiFi Client tersimpan (auto-fallback ke AP jika gagal)
#   ./switch_wifi_mode.sh client <NAMA>   # Pindah ke profil WiFi Client spesifik
#   ./switch_wifi_mode.sh status          # Tampilkan status WiFi aktif
#   ./switch_wifi_mode.sh status-json     # Output JSON status WiFi (dipakai camera_web.py)

set -euo pipefail
set +H

AP_CONN_NAME="${AP_CONN_NAME:-FreshScan-AP}"
AP_SSID="${AP_SSID:-FreshScan-Colorimetry}"
WIFI_IFACE="${WIFI_IFACE:-wlan0}"
MODE="${1:-status}"
TARGET_CLIENT="${2:-}"

if ! command -v nmcli >/dev/null 2>&1; then
  echo "[ERROR] nmcli tidak ditemukan." >&2
  exit 1
fi

get_active_wifi_name() {
  nmcli -t -f NAME,TYPE,DEVICE connection show --active 2>/dev/null \
    | awk -F: -v dev="${WIFI_IFACE}" '$2=="802-11-wireless" && ($3==dev || dev=="") {print $1; exit}' || true
}

get_iface_ip() {
  ip -4 -o addr show dev "${WIFI_IFACE}" 2>/dev/null \
    | awk '{print $4}' | cut -d/ -f1 | head -n 1 || true
}

print_status_json() {
  local active_name ip_addr mode_str ssid_str
  active_name="$(get_active_wifi_name)"
  ip_addr="$(get_iface_ip)"
  if [ "${active_name}" = "${AP_CONN_NAME}" ]; then
    mode_str="ap"
    ssid_str="${AP_SSID}"
  elif [ -n "${active_name}" ]; then
    mode_str="client"
    ssid_str="${active_name}"
  else
    mode_str="disconnected"
    ssid_str="-"
  fi
  printf '{"mode":"%s","ssid":"%s","connection":"%s","ip":"%s"}\n' \
    "${mode_str}" "${ssid_str}" "${active_name:-}" "${ip_addr:-}"
}

activate_ap() {
  if ! nmcli -t -f NAME connection show | grep -Fxq "${AP_CONN_NAME}"; then
    echo "[ERROR] Profil '${AP_CONN_NAME}' belum dibuat. Jalankan ./setup_ap.sh terlebih dahulu." >&2
    exit 1
  fi

  # Set profil AP sebagai prioritas utama saat boot
  sudo nmcli connection modify "${AP_CONN_NAME}" connection.autoconnect yes connection.autoconnect-priority 100

  # Putuskan koneksi WiFi client lain jika aktif
  local active_name
  active_name="$(get_active_wifi_name)"
  if [ -n "${active_name}" ] && [ "${active_name}" != "${AP_CONN_NAME}" ]; then
    sudo nmcli connection down "${active_name}" >/dev/null 2>&1 || true
  fi

  sudo nmcli connection up "${AP_CONN_NAME}" >/dev/null
  echo "[OK] Mode Access Point AKTIF -> SSID: ${AP_SSID} | URL: http://192.168.4.1:8000"
}

find_client_profile() {
  if [ -n "${TARGET_CLIENT}" ]; then
    echo "${TARGET_CLIENT}"
    return
  fi
  # Pilih profil WiFi client tersimpan selain AP (prioritas koneksi yang pernah dipakai terakhir)
  nmcli -t -f NAME,TYPE,TIMESTAMP connection show 2>/dev/null \
    | awk -F: -v ap="${AP_CONN_NAME}" '$2=="802-11-wireless" && $1!=ap {print $3 ":" $1}' \
    | sort -rn \
    | head -n 1 \
    | cut -d: -f2- || true
}

activate_client() {
  local client_conn
  client_conn="$(find_client_profile)"
  if [ -z "${client_conn}" ]; then
    echo "[ERROR] Tidak ditemukan profil WiFi Client tersimpan selain '${AP_CONN_NAME}'." >&2
    echo "Tambahkan WiFi lab dulu dengan: sudo nmcli device wifi connect <SSID> password <PASS>" >&2
    exit 1
  fi

  echo "Memindahkan ke WiFi Client '${client_conn}' (timeout 20 detik, auto-fallback ke AP bila gagal)..."

  # Nonaktifkan autoconnect AP sementara agar client bisa mengambil wlan0
  if nmcli -t -f NAME connection show | grep -Fxq "${AP_CONN_NAME}"; then
    sudo nmcli connection modify "${AP_CONN_NAME}" connection.autoconnect no >/dev/null 2>&1 || true
    sudo nmcli connection down "${AP_CONN_NAME}" >/dev/null 2>&1 || true
  fi

  sudo nmcli device wifi rescan ifname "${WIFI_IFACE}" >/dev/null 2>&1 || true
  sleep 2

  if sudo nmcli --wait 18 connection up "${client_conn}" >/dev/null 2>&1; then
    local ip_addr
    ip_addr="$(get_iface_ip)"
    echo "[OK] Terhubung ke WiFi Client '${client_conn}' | IP: ${ip_addr:-menunggu DHCP}"
    echo "Buka Web UI di: http://${ip_addr:-<IP-RASPI>}:8000"
  else
    echo "[WARN] Gagal menyambung ke '${client_conn}'. Mengaktifkan kembali Access Point '${AP_SSID}'..." >&2
    activate_ap
    exit 1
  fi
}

case "${MODE}" in
  ap)
    activate_ap
    ;;
  client)
    activate_client
    ;;
  status-json)
    print_status_json
    ;;
  status)
    echo "Status WiFi (${WIFI_IFACE}):"
    print_status_json
    ;;
  *)
    echo "Penggunaan: $0 {ap|client [NAMA_WIFI]|status|status-json}" >&2
    exit 1
    ;;
esac
