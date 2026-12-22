#!/usr/bin/env bash
# Installer Auto-Start (systemd) + Izin Safe Shutdown untuk Raspberry Pi 5 (Headless)
#
# Penggunaan di Raspberry Pi 5:
#   chmod +x install_autostart.sh
#   ./install_autostart.sh
#
# Opsi environment opsional:
#   PORT=8000 SERIAL_PORT=auto BAUD=115200 ./install_autostart.sh

set -euo pipefail

SERVICE_NAME="freshscan-camera"
SERVICE_FILE="/etc/systemd/system/${SERVICE_NAME}.service"
SUDOERS_FILE="/etc/sudoers.d/${SERVICE_NAME}-power"

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SERVICE_USER="${SUDO_USER:-$(id -un)}"
SERVICE_GROUP="$(id -gn "${SERVICE_USER}")"
PYTHON_BIN="$(command -v python3 || true)"
PORT="${PORT:-8000}"
SERIAL_PORT="${SERIAL_PORT:-auto}"
BAUD="${BAUD:-115200}"
CAMERA_INDEX="${CAMERA_INDEX:-}"

if [ -z "${PYTHON_BIN}" ]; then
  echo "[ERROR] python3 tidak ditemukan." >&2
  exit 1
fi

if [ ! -f "${APP_DIR}/camera_web.py" ]; then
  echo "[ERROR] File camera_web.py tidak ditemukan di ${APP_DIR}." >&2
  exit 1
fi

echo "============================================================"
echo "  Installer Auto-Start Kamera Raspberry Pi 5 (Headless)"
echo "============================================================"
echo "  User      : ${SERVICE_USER} (${SERVICE_GROUP})"
echo "  Folder    : ${APP_DIR}"
echo "  Python    : ${PYTHON_BIN}"
echo "  Port Web  : ${PORT}"
echo "  USB Serial: ${SERIAL_PORT} (${BAUD} baud)"
echo "============================================================"

# 1. Pastikan user masuk grup video (kamera) dan dialout (USB Serial ESP32)
echo "[1/4] Menambahkan ${SERVICE_USER} ke grup video & dialout..."
sudo usermod -aG video,dialout "${SERVICE_USER}" || true

# Cek dependensi Python penting (hanya peringatan jika belum ada)
"${PYTHON_BIN}" - <<'PY' || true
for mod, pkg in [("picamera2", "python3-picamera2"), ("serial", "python3-serial")]:
    try:
        __import__(mod)
        print(f"  [OK]   Modul Python '{mod}' tersedia.")
    except ImportError:
        print(f"  [WARN] Modul Python '{mod}' belum terpasang. Install: sudo apt install -y {pkg}")
PY

# 2. Pasang aturan sudoers terbatas HANYA untuk poweroff/reboot, sync jam, & pindah mode WiFi
echo "[2/4] Mengatur izin sistem headless (${SUDOERS_FILE})..."
POWER_CMDS=()
for candidate in /usr/bin/systemctl /bin/systemctl; do
  if [ -x "${candidate}" ]; then
    POWER_CMDS+=("${candidate} poweroff" "${candidate} reboot")
  fi
done
if [ -x /usr/sbin/shutdown ]; then
  POWER_CMDS+=("/usr/sbin/shutdown -h now" "/usr/sbin/shutdown -r now")
fi
for date_bin in /usr/bin/date /bin/date; do
  if [ -x "${date_bin}" ]; then
    POWER_CMDS+=("${date_bin} -s @*")
  fi
done
if [ -f "${APP_DIR}/switch_wifi_mode.sh" ]; then
  chmod +x "${APP_DIR}/switch_wifi_mode.sh" || true
  POWER_CMDS+=("${APP_DIR}/switch_wifi_mode.sh ap" "${APP_DIR}/switch_wifi_mode.sh client")
  if [ -x /usr/bin/bash ]; then
    POWER_CMDS+=("/usr/bin/bash ${APP_DIR}/switch_wifi_mode.sh ap" "/usr/bin/bash ${APP_DIR}/switch_wifi_mode.sh client")
  fi
fi

if [ "${#POWER_CMDS[@]}" -gt 0 ]; then
  JOINED_CMDS=""
  for cmd in "${POWER_CMDS[@]}"; do
    if [ -n "${JOINED_CMDS}" ]; then
      JOINED_CMDS="${JOINED_CMDS}, ${cmd}"
    else
      JOINED_CMDS="${cmd}"
    fi
  done
  TMP_SUDOERS="$(mktemp)"
  cat > "${TMP_SUDOERS}" <<EOF
# Izin terbatas untuk Safe Shutdown, Sync Jam, & Pindah Mode WiFi di camera_web.py
${SERVICE_USER} ALL=(root) NOPASSWD: ${JOINED_CMDS}
EOF
  if sudo visudo -cf "${TMP_SUDOERS}" >/dev/null; then
    sudo install -m 0440 -o root -g root "${TMP_SUDOERS}" "${SUDOERS_FILE}"
    echo "  [OK] Sudoers headless (Safe Shutdown, Sync Jam, WiFi Switch) terpasang."
  else
    echo "  [WARN] Validasi sudoers gagal; melewati pengaturan sudoers." >&2
  fi
  rm -f "${TMP_SUDOERS}"
fi

# 3. Buat file service systemd
echo "[3/4] Membuat service systemd (${SERVICE_FILE})..."
EXTRA_ARGS=""
if [ -n "${CAMERA_INDEX}" ]; then
  EXTRA_ARGS=" --camera ${CAMERA_INDEX}"
fi

sudo tee "${SERVICE_FILE}" >/dev/null <<EOF
[Unit]
Description=FreshScan Raspberry Pi 5 Camera Server (Dual-Mode ESP32-S3)
After=network.target multi-user.target
Wants=network-online.target

[Service]
Type=simple
User=${SERVICE_USER}
Group=${SERVICE_GROUP}
WorkingDirectory=${APP_DIR}
Environment=PYTHONUNBUFFERED=1
ExecStart=${PYTHON_BIN} "${APP_DIR}/camera_web.py" --host 0.0.0.0 --port ${PORT} --serial ${SERIAL_PORT} --baud ${BAUD}${EXTRA_ARGS}
Restart=always
RestartSec=5
TimeoutStopSec=10
StandardOutput=journal
StandardError=journal

[Install]
WantedBy=multi-user.target
EOF

# 4. Reload systemd, aktifkan saat boot, dan langsung jalankan
echo "[4/4] Mengaktifkan & menjalankan service ${SERVICE_NAME}..."
sudo systemctl daemon-reload
sudo systemctl enable "${SERVICE_NAME}.service"
sudo systemctl restart "${SERVICE_NAME}.service"
sleep 2

echo ""
echo "============================================================"
if sudo systemctl is-active --quiet "${SERVICE_NAME}.service"; then
  echo "  [OK] Service ${SERVICE_NAME} AKTIF dan otomatis jalan saat boot!"
else
  echo "  [WARN] Service belum aktif — cek log di bawah:"
fi
LOCAL_IP="$(hostname -I 2>/dev/null | awk '{print $1}' || true)"
echo "  Web UI     : http://${LOCAL_IP:-<IP-RASPI>}:${PORT}"
echo "  Cek status : sudo systemctl status ${SERVICE_NAME}"
echo "  Lihat log  : journalctl -u ${SERVICE_NAME} -f"
echo "  Restart    : sudo systemctl restart ${SERVICE_NAME}"
echo "  Hapus auto : ./uninstall_autostart.sh"
echo "============================================================"
echo "Catatan: Jika sebelumnya Anda belum tergabung ke grup 'dialout',"
echo "jalankan 'sudo reboot' 1 kali agar izin USB Serial & auto-start teruji penuh."
