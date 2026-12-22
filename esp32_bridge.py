"""Bridge Integrasi ESP32-S3 <-> Raspberry Pi 5 (Offline USB Serial + HTTP Dual-Mode).

Menyediakan:
1. CaptureCoordinator:
   - Mengkoordinasikan trigger foto dari berbagai jalur (USB Serial, HTTP API, Web UI)
     melalui satu instance CameraController (Picamera2 eksklusif).
   - Deduplikasi berbasis `entry_id` yang aman dari race condition (in-flight wait +
     cache TTL), sehingga jika ESP32 mengirim trigger lewat USB Serial dan HTTP WiFi
     secara bersamaan untuk scan yang sama, foto membran hanya diambil SATU kali.
   - Penamaan file otomatis dari metadata sensor ESP32 (timestamp + ID + pH + status).
   - Otomatis mencatat setiap pengukuran & foto ke DataStore (SQLite lokal Raspi).

2. Esp32SerialBridge:
   - Listener background thread untuk kabel USB Serial 2 arah dengan ESP32-S3.
   - Auto-detect port ESP32 (`--serial auto`) dan auto-reconnect jika kabel dicabut/pasang.
   - Membuka port tanpa memicu auto-reset DTR/RTS pada board ESP32-S3.
   - Mendukung protokol baris:
       ESP32 -> Raspi : @@CAM_CAPTURE:<json_sensor_data>
                        @@ESP_STATUS:<json_status_esp32>
       Raspi -> ESP32 : @@CAM_OK:<filename> | @@CAM_DUP:<filename> | @@CAM_ERR:<pesan>
                        perintah kontrol (start, stop, scan, warmup, capture, status,
                        interval=N, calwhite, caldark, calreset)
"""

from __future__ import annotations

import copy
import json
import sys
import threading
import time
from collections import OrderedDict, deque
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Deque, Dict, List, Optional, Tuple

from camera_controller import CameraController
from data_store import DataStore

try:
    import serial
    from serial.tools import list_ports

    PYSERIAL_AVAILABLE = True
except ImportError:
    serial = None  # type: ignore[assignment]
    list_ports = None  # type: ignore[assignment]
    PYSERIAL_AVAILABLE = False


CAPTURE_LINE_PREFIX = "@@CAM_CAPTURE:"
STATUS_LINE_PREFIX = "@@ESP_STATUS:"
ACK_OK_PREFIX = "@@CAM_OK:"
ACK_DUP_PREFIX = "@@CAM_DUP:"
ACK_ERR_PREFIX = "@@CAM_ERR:"

# USB Vendor ID umum pada board ESP32-S3 DevKitC-1 & chip USB-UART
KNOWN_ESP32_VIDS = frozenset(
    {
        0x303A,  # Espressif native USB
        0x10C4,  # Silicon Labs CP210x
        0x1A86,  # WCH CH340 / CH343
        0x0403,  # FTDI
    }
)


def _clean_token(value: Any, max_len: int = 32) -> str:
    text = str(value).strip().replace(".", "_")
    cleaned = "".join(ch for ch in text if ch.isalnum() or ch in ("-", "_"))
    return cleaned.strip("_-")[:max_len]


def build_sensor_filename(
    sensor_data: Optional[Dict[str, Any]],
    prefix: str = "photo",
) -> Optional[str]:
    """Buat nama file informatif dari data sensor ESP32 (tanpa ekstensi)."""
    if not isinstance(sensor_data, dict) or not sensor_data:
        return None

    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    parts: List[str] = [ts]

    entry_id = sensor_data.get("id")
    if entry_id:
        parts.append(_clean_token(entry_id, max_len=40))
    else:
        parts.append(_clean_token(prefix, max_len=24) or "photo")

    ph_val = sensor_data.get("pH")
    if isinstance(ph_val, (int, float)):
        parts.append(f"pH{ph_val:.2f}".replace(".", "_"))

    status_val = sensor_data.get("status")
    if status_val:
        status_tok = _clean_token(status_val, max_len=16).upper()
        if status_tok:
            parts.append(status_tok)

    return "_".join(p for p in parts if p)


@dataclass
class _InflightSlot:
    event: threading.Event = field(default_factory=threading.Event)
    result: Optional[Dict[str, Any]] = None
    error: Optional[Exception] = None


class CaptureCoordinator:
    """Koordinator capture multi-jalur (USB Serial, HTTP, Web) dengan deduplikasi ID + SQLite."""

    def __init__(
        self,
        controller: CameraController,
        data_store: Optional[DataStore] = None,
        dedup_ttl_s: float = 300.0,
        dedup_max_entries: int = 256,
    ) -> None:
        self.controller = controller
        self.data_store = data_store
        self.dedup_ttl_s = max(1.0, float(dedup_ttl_s))
        self.dedup_max_entries = max(16, int(dedup_max_entries))

        self._lock = threading.Lock()
        self._cache: "OrderedDict[str, Tuple[float, Dict[str, Any]]]" = OrderedDict()
        self._inflight: Dict[str, _InflightSlot] = {}

        self._stats: Dict[str, int] = {
            "total": 0,
            "http": 0,
            "serial": 0,
            "web": 0,
            "other": 0,
            "dedup_skipped": 0,
        }
        self._last_sensor_data: Optional[Dict[str, Any]] = None
        self._last_capture: Optional[Dict[str, Any]] = None
        self._last_trigger_source: Optional[str] = None
        self._last_trigger_time: Optional[str] = None
        self._hydrate_from_store()

    def _hydrate_from_store(self) -> None:
        """Muat pembacaan terakhir dari SQLite agar panel langsung terisi saat server start."""
        if self.data_store is None:
            return
        try:
            active = self.data_store.get_active_session()
            rows = self.data_store.list_measurements(session_id=active["id"], limit=1, ascending=False)
            if not rows:
                rows = self.data_store.list_measurements(session_id=None, limit=1, ascending=False)
            if not rows:
                return
            r = rows[0]
            self._last_trigger_source = r.get("trigger_source")
            self._last_trigger_time = r.get("timestamp")
            if r.get("filename"):
                self._last_capture = {
                    "filename": r["filename"],
                    "metadata_file": r.get("metadata_file"),
                    "iso_timestamp": r.get("timestamp"),
                    "trigger_source": r.get("trigger_source"),
                }
            if r.get("raw_json"):
                parsed = json.loads(r["raw_json"])
                if isinstance(parsed, dict):
                    self._last_sensor_data = parsed
        except Exception:
            pass

    def _prune_cache_locked(self, now: float) -> None:
        expired = [k for k, (ts, _) in self._cache.items() if (now - ts) > self.dedup_ttl_s]
        for k in expired:
            self._cache.pop(k, None)
        while len(self._cache) > self.dedup_max_entries:
            self._cache.popitem(last=False)

    def _record_source_locked(self, source: str) -> None:
        self._stats["total"] += 1
        if source in ("http", "serial", "web"):
            self._stats[source] += 1
        else:
            self._stats["other"] += 1

    def trigger_capture(
        self,
        *,
        filename: Optional[str] = None,
        fmt: Optional[str] = None,
        use_full_res: Optional[bool] = None,
        save_dng: Optional[bool] = None,
        save_metadata: Optional[bool] = None,
        sensor_data: Optional[Dict[str, Any]] = None,
        entry_id: Optional[str] = None,
        source: str = "web",
    ) -> Tuple[Dict[str, Any], bool]:
        """Ambil foto dengan deduplikasi thread-safe berdasarkan `entry_id` + simpan ke SQLite."""
        norm_source = (source or "web").strip().lower()
        clean_sensor = sensor_data if isinstance(sensor_data, dict) and sensor_data else None

        eff_entry_id: Optional[str] = None
        if entry_id is not None and str(entry_id).strip():
            eff_entry_id = str(entry_id).strip()
        elif clean_sensor and clean_sensor.get("id") is not None:
            cand = str(clean_sensor.get("id")).strip()
            if cand:
                eff_entry_id = cand

        eff_filename = filename
        if not eff_filename and clean_sensor:
            eff_filename = build_sensor_filename(
                clean_sensor, prefix=self.controller.config.filename_prefix
            )

        inflight_to_wait: Optional[_InflightSlot] = None
        own_slot: Optional[_InflightSlot] = None

        if eff_entry_id:
            with self._lock:
                now = time.monotonic()
                self._prune_cache_locked(now)
                cached = self._cache.get(eff_entry_id)
                if cached is not None:
                    self._stats["dedup_skipped"] += 1
                    return copy.deepcopy(cached[1]), True

                existing_slot = self._inflight.get(eff_entry_id)
                if existing_slot is not None:
                    inflight_to_wait = existing_slot
                else:
                    own_slot = _InflightSlot()
                    self._inflight[eff_entry_id] = own_slot

        if inflight_to_wait is not None:
            inflight_to_wait.event.wait(timeout=15.0)
            if inflight_to_wait.result is not None:
                with self._lock:
                    self._stats["dedup_skipped"] += 1
                return copy.deepcopy(inflight_to_wait.result), True
            if inflight_to_wait.error is not None:
                raise inflight_to_wait.error
            raise RuntimeError("Timeout menunggu capture paralel untuk ID yang sama.")

        try:
            result = self.controller.take_photo(
                filename=eff_filename,
                fmt=fmt,
                use_full_res=use_full_res,
                save_dng=save_dng,
                save_metadata=save_metadata,
                sensor_data=clean_sensor,
                trigger_source=norm_source,
            )
            if self.data_store is not None:
                try:
                    db_info = self.data_store.record_measurement(
                        capture_result=result,
                        sensor_data=clean_sensor,
                        trigger_source=norm_source,
                    )
                    result["session_id"] = db_info["session_id"]
                    result["measurement_id"] = db_info["measurement_id"]
                except Exception as db_exc:
                    print(f"[DB] Gagal simpan pengukuran ke SQLite: {db_exc}", file=sys.stderr)
        except Exception as exc:
            if eff_entry_id and own_slot is not None:
                with self._lock:
                    own_slot.error = exc
                    self._inflight.pop(eff_entry_id, None)
                    own_slot.event.set()
            raise

        with self._lock:
            now = time.monotonic()
            self._record_source_locked(norm_source)
            self._last_capture = copy.deepcopy(result)
            self._last_trigger_source = norm_source
            self._last_trigger_time = result.get("iso_timestamp") or datetime.now().isoformat(
                timespec="seconds"
            )
            if clean_sensor is not None:
                self._last_sensor_data = copy.deepcopy(clean_sensor)

            if eff_entry_id:
                self._cache[eff_entry_id] = (now, copy.deepcopy(result))
                self._cache.move_to_end(eff_entry_id)
                self._prune_cache_locked(now)
                if own_slot is not None:
                    own_slot.result = copy.deepcopy(result)
                    self._inflight.pop(eff_entry_id, None)
                    own_slot.event.set()

        return result, False

    def get_summary(self) -> Dict[str, Any]:
        with self._lock:
            summary: Dict[str, Any] = {
                "stats": dict(self._stats),
                "last_trigger_source": self._last_trigger_source,
                "last_trigger_time": self._last_trigger_time,
                "last_sensor_data": copy.deepcopy(self._last_sensor_data),
                "last_capture": copy.deepcopy(self._last_capture),
                "has_csv": self.controller.has_capture_csv(),
                "csv_filename": "capture_log.csv",
            }
        if self.data_store is not None:
            summary["active_session"] = self.data_store.get_active_session()
            summary["db_counts"] = self.data_store.get_counts()
        return summary


class Esp32SerialBridge:
    """Bridge USB Serial 2 arah ESP32-S3 <-> Raspberry Pi 5 (Offline Standalone)."""

    def __init__(
        self,
        coordinator: CaptureCoordinator,
        port: str = "auto",
        baudrate: int = 115200,
        reconnect_interval: float = 2.0,
    ) -> None:
        self.coordinator = coordinator
        self.port_spec = (port or "off").strip()
        self.baudrate = int(baudrate)
        self.reconnect_interval = max(0.5, float(reconnect_interval))

        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._ser: Any = None

        self._connected = False
        self._active_port: Optional[str] = None
        self._last_error: Optional[str] = None
        self._rx_lines = 0
        self._captures_ok = 0
        self._captures_dup = 0
        self._captures_err = 0

        self._esp_status: Optional[Dict[str, Any]] = None
        self._esp_status_at: Optional[float] = None
        self._log_seq = 0
        self._log_entries: Deque[Dict[str, Any]] = deque(maxlen=300)

    @property
    def enabled(self) -> bool:
        return self.port_spec.lower() not in ("off", "none", "disabled", "")

    def _append_log_locked(self, text: str) -> None:
        self._log_seq += 1
        self._log_entries.append(
            {
                "seq": self._log_seq,
                "ts": datetime.now().strftime("%H:%M:%S"),
                "text": text,
            }
        )

    def start(self) -> None:
        if not self.enabled:
            return
        if not PYSERIAL_AVAILABLE:
            with self._lock:
                self._last_error = (
                    "pyserial belum terpasang. Install di Raspi: sudo apt install -y python3-serial"
                )
            print(f"[ESP32-USB] {self._last_error}", file=sys.stderr)
            return
        if self._thread and self._thread.is_alive():
            return

        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._run_loop, name="Esp32SerialBridge", daemon=True
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        with self._lock:
            ser = self._ser
            self._ser = None
            self._connected = False
            self._active_port = None
        if ser is not None:
            try:
                ser.close()
            except Exception:
                pass
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=3.0)
        self._thread = None

    def _detect_port(self) -> Optional[str]:
        if not PYSERIAL_AVAILABLE:
            return None
        spec = self.port_spec
        if spec.lower() != "auto":
            if spec.startswith("/") and not Path(spec).exists():
                return None
            return spec

        ports = list(list_ports.comports())
        if not ports:
            return None

        for p in ports:
            if p.vid in KNOWN_ESP32_VIDS:
                return p.device

        keywords = ("cp210", "ch340", "ch343", "ch910", "esp32", "usb serial", "uart")
        for p in ports:
            desc = f"{p.description or ''} {p.manufacturer or ''} {p.hwid or ''}".lower()
            if any(kw in desc for kw in keywords):
                return p.device

        for p in ports:
            dev = p.device or ""
            if dev.startswith("/dev/ttyUSB") or dev.startswith("/dev/ttyACM"):
                return dev

        return None

    def _open_serial_no_reset(self, port_path: str) -> Any:
        """Buka port serial tanpa memicu sinyal auto-reset DTR/RTS pada ESP32-S3."""
        ser = serial.Serial()
        ser.port = port_path
        ser.baudrate = self.baudrate
        ser.timeout = 0.5
        ser.write_timeout = 1.0
        ser.dsrdtr = False
        ser.rtscts = False
        ser.dtr = False
        ser.rts = False
        ser.open()
        try:
            ser.dtr = False
            ser.rts = False
        except Exception:
            pass
        return ser

    def _run_loop(self) -> None:
        buf = bytearray()
        while not self._stop_event.is_set():
            port_path = self._detect_port()
            if not port_path:
                with self._lock:
                    self._connected = False
                    self._active_port = None
                self._stop_event.wait(self.reconnect_interval)
                continue

            ser = None
            try:
                ser = self._open_serial_no_reset(port_path)
                with self._lock:
                    self._ser = ser
                    self._connected = True
                    self._active_port = port_path
                    self._last_error = None
                    self._append_log_locked(
                        f"[RASPI] Terhubung ke ESP32-S3 di {port_path} ({self.baudrate} baud)"
                    )
                print(f"[ESP32-USB] Terhubung ke {port_path} ({self.baudrate} baud)")
                buf.clear()

                # Minta status awal ESP32 begitu tersambung
                self._write_raw("status")

                while not self._stop_event.is_set():
                    chunk = ser.read(256)
                    if not chunk:
                        continue
                    buf.extend(chunk)
                    while b"\n" in buf:
                        raw_line, _, rest = buf.partition(b"\n")
                        buf = bytearray(rest)
                        line = raw_line.decode("utf-8", errors="replace").strip()
                        if line:
                            self.handle_incoming_line(line)
            except Exception as exc:
                err_msg = str(exc)
                with self._lock:
                    prev_err = self._last_error
                    self._last_error = err_msg
                    self._connected = False
                    self._active_port = None
                    self._ser = None
                    self._append_log_locked(f"[RASPI][WARN] USB terputus ({port_path}): {err_msg}")
                if err_msg != prev_err:
                    print(f"[ESP32-USB] Koneksi terputus ({port_path}): {err_msg}", file=sys.stderr)
            finally:
                if ser is not None:
                    try:
                        ser.close()
                    except Exception:
                        pass
                with self._lock:
                    if self._ser is ser:
                        self._ser = None
                    self._connected = False
                    self._active_port = None

            if not self._stop_event.is_set():
                self._stop_event.wait(self.reconnect_interval)

    def _write_raw(self, line: str) -> bool:
        payload = (line.rstrip("\r\n") + "\n").encode("utf-8")
        with self._lock:
            ser = self._ser
        if ser is None:
            return False
        try:
            ser.write(payload)
            ser.flush()
            return True
        except Exception:
            return False

    def handle_incoming_line(self, line: str) -> Optional[str]:
        """Proses 1 baris dari ESP32-S3; kembalikan string ACK jika perintah capture."""
        text = line.strip()
        if not text:
            return None

        with self._lock:
            self._rx_lines += 1

        # 1. Protokol status ESP32-S3: @@ESP_STATUS:{...}
        if text.startswith(STATUS_LINE_PREFIX):
            raw_json = text[len(STATUS_LINE_PREFIX) :].strip()
            try:
                parsed = json.loads(raw_json)
                if isinstance(parsed, dict):
                    with self._lock:
                        self._esp_status = parsed
                        self._esp_status_at = time.time()
            except Exception:
                pass
            return None

        # 2. Protokol trigger kamera: @@CAM_CAPTURE:{...}
        if text.startswith(CAPTURE_LINE_PREFIX):
            raw_json = text[len(CAPTURE_LINE_PREFIX) :].strip()
            payload: Dict[str, Any] = {}
            if raw_json:
                try:
                    parsed = json.loads(raw_json)
                    if isinstance(parsed, dict):
                        payload = parsed
                    else:
                        raise ValueError("Payload bukan objek JSON")
                except Exception as exc:
                    ack = f"{ACK_ERR_PREFIX}json_invalid"
                    with self._lock:
                        self._captures_err += 1
                        self._append_log_locked(f"[CAM-USB][ERROR] JSON tidak valid: {exc}")
                    self._write_raw(ack)
                    return ack

            sensor_data = (
                payload.get("sensor_data") if isinstance(payload.get("sensor_data"), dict) else None
            )
            if sensor_data is None and any(
                k in payload for k in ("id", "pH", "status", "rawR", "R", "temp_c")
            ):
                sensor_data = payload

            try:
                result, deduplicated = self.coordinator.trigger_capture(
                    filename=payload.get("filename"),
                    fmt=payload.get("format"),
                    use_full_res=payload.get("use_full_res"),
                    save_dng=payload.get("save_dng"),
                    save_metadata=payload.get("save_metadata"),
                    sensor_data=sensor_data,
                    entry_id=payload.get("entry_id") or payload.get("id"),
                    source="serial",
                )
                fname = result["filename"]
                ack = f"{ACK_DUP_PREFIX if deduplicated else ACK_OK_PREFIX}{fname}"
                with self._lock:
                    if deduplicated:
                        self._captures_dup += 1
                    else:
                        self._captures_ok += 1
                    tag = "DUP" if deduplicated else "OK"
                    self._append_log_locked(f"[CAM-USB] {tag}: Foto tersimpan -> {fname}")
                print(f"[ESP32-USB] Capture {tag}: {fname}")
                self._write_raw(ack)
                return ack
            except Exception as exc:
                ack = f"{ACK_ERR_PREFIX}{str(exc)[:80]}"
                with self._lock:
                    self._captures_err += 1
                    self._append_log_locked(f"[CAM-USB][ERROR] Gagal capture: {exc}")
                print(f"[ESP32-USB] Gagal capture: {exc}", file=sys.stderr)
                self._write_raw(ack)
                return ack

        # 3. Baris log serial biasa dari ESP32-S3 -> tampilkan di Serial Monitor Web UI
        with self._lock:
            self._append_log_locked(text)
        return None

    def send_command(self, cmd: str) -> bool:
        """Kirim perintah teks ke ESP32-S3 lewat USB Serial (mis. 'start', 'stop', 'scan')."""
        clean = str(cmd).strip()
        if not clean:
            return False
        ok = self._write_raw(clean)
        if ok:
            with self._lock:
                self._append_log_locked(f"[WEB->ESP32] Kirim perintah: {clean}")
        return ok

    def get_logs_since(self, after_seq: int = 0) -> Dict[str, Any]:
        with self._lock:
            entries = [e for e in self._log_entries if e["seq"] > after_seq]
            return {"latest_seq": self._log_seq, "logs": entries}

    def clear_logs(self) -> None:
        with self._lock:
            self._log_entries.clear()

    def get_status(self, include_logs: bool = False) -> Dict[str, Any]:
        with self._lock:
            status_age = (
                round(max(0.0, time.time() - self._esp_status_at), 1)
                if self._esp_status_at is not None
                else None
            )
            data: Dict[str, Any] = {
                "enabled": self.enabled,
                "pyserial_available": PYSERIAL_AVAILABLE,
                "port_spec": self.port_spec,
                "connected": self._connected,
                "port": self._active_port,
                "baudrate": self.baudrate,
                "last_error": self._last_error,
                "rx_lines": self._rx_lines,
                "captures_ok": self._captures_ok,
                "captures_dup": self._captures_dup,
                "captures_err": self._captures_err,
                "device_status": copy.deepcopy(self._esp_status),
                "device_status_age_s": status_age,
                "latest_log_seq": self._log_seq,
            }
            if include_logs:
                data["recent_logs"] = [f"[{e['ts']}] {e['text']}" for e in self._log_entries[-80:]]
            return data
