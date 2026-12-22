#!/usr/bin/env bash
# Hapus Auto-Start (systemd) & aturan sudoers Safe Shutdown kamera Raspberry Pi 5

set -euo pipefail

SERVICE_NAME="freshscan-camera"
SERVICE_FILE="/etc/systemd/system/${SERVICE_NAME}.service"
SUDOERS_FILE="/etc/sudoers.d/${SERVICE_NAME}-power"

echo "Menonaktifkan dan menghapus service ${SERVICE_NAME}..."

if systemctl list-unit-files | grep -q "^${SERVICE_NAME}\.service"; then
  sudo systemctl disable --now "${SERVICE_NAME}.service" || true
fi

if [ -f "${SERVICE_FILE}" ]; then
  sudo rm -f "${SERVICE_FILE}"
fi

if [ -f "${SUDOERS_FILE}" ]; then
  sudo rm -f "${SUDOERS_FILE}"
fi

sudo systemctl daemon-reload
sudo systemctl reset-failed || true

echo "[OK] Service ${SERVICE_NAME} dan aturan sudoers Safe Shutdown sudah dihapus."
