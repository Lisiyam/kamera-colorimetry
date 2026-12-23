"""Core camera controller for Raspberry Pi 5 (Picamera2 / libcamera).

Mendukung kamera CSI Raspberry Pi 5 (termasuk modul pihak ketiga seperti
HBV-Raspberry OV5647 5MP / IMX219 8MP wide-angle) dengan:
- Live streaming thread-safe (untuk Web MJPEG maupun Desktop OpenCV)
- Pengambilan foto resolusi penuh (JPG, PNG, DNG RAW) + metadata JSON
- Kontrol live: AE/Manual Exposure, Analogue Gain, EV, AWB/Manual Colour Gains,
  Brightness, Contrast, Saturation, Sharpness, Digital Zoom (ScalerCrop),
  Framerate, HFlip/VFlip, dan Lock AE/AWB satu klik
- Mode --mock untuk pengujian antarmuka tanpa perangkat keras kamera
"""

from __future__ import annotations

import copy
import csv
import io
import json
import math
import threading
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

from lens_calibration import (
    DEFAULT_CUSTOM_TUNING_NAME,
    build_calibrated_tuning,
    capture_raw_flatfield_from_picam2,
    compute_alsc_tables,
    create_mock_base_tuning,
    detect_alsc_grid_size,
    detect_rpi_target,
    extract_bayer_channels,
    generate_mock_shaded_bayer,
    get_base_black_level,
    load_base_tuning,
    load_tuning_meta,
    measure_frame_color_uniformity,
    save_tuning_and_meta,
    tuning_meta_path,
)

# Import Picamera2 / libcamera secara aman agar modul tetap bisa dijalankan
# dalam mode --mock di PC Windows/Linux tanpa Raspberry Pi.
try:
    from libcamera import Transform, controls as libcamera_controls
    from picamera2 import Picamera2

    PICAMERA2_AVAILABLE = True
except ImportError:
    Transform = None  # type: ignore[assignment]
    libcamera_controls = None  # type: ignore[assignment]
    Picamera2 = None  # type: ignore[assignment]
    PICAMERA2_AVAILABLE = False

try:
    import cv2

    CV2_AVAILABLE = True
except ImportError:
    cv2 = None  # type: ignore[assignment]
    CV2_AVAILABLE = False

try:
    import simplejpeg

    SIMPLEJPEG_AVAILABLE = True
except ImportError:
    simplejpeg = None  # type: ignore[assignment]
    SIMPLEJPEG_AVAILABLE = False

try:
    from PIL import Image, ImageDraw

    PIL_AVAILABLE = True
except ImportError:
    Image = None  # type: ignore[assignment]
    ImageDraw = None  # type: ignore[assignment]
    PIL_AVAILABLE = False


AWB_MODES = (
    "auto",
    "incandescent",
    "tungsten",
    "fluorescent",
    "indoor",
    "daylight",
    "cloudy",
)

CAPTURE_FORMATS = ("jpg", "png", "dng")

KNOWN_CAPTURE_SUFFIXES = (".jpg", ".jpeg", ".png", ".dng", ".json")

CAPTURE_CSV_COLUMNS = (
    "timestamp",
    "trigger_source",
    "entry_id",
    "filename",
    "metadata_file",
    "resolution",
    "pH",
    "status",
    "cand",
    "conf",
    "L",
    "C",
    "h",
    "R",
    "G",
    "B",
    "rawR",
    "rawG",
    "rawB",
    "rawC",
    "temp_c",
    "rh_pct",
    "pressure_hpa",
    "saturated",
)

# Field yang membutuhkan stop -> configure -> start saat diubah
RECONFIGURE_FIELDS = frozenset({"preview_size", "hflip", "vflip"})

# Field yang cukup diterapkan secara live via set_controls()
LIVE_CONTROL_FIELDS = frozenset(
    {
        "framerate",
        "ae_enable",
        "exposure_value",
        "exposure_time",
        "analogue_gain",
        "awb_enable",
        "awb_mode",
        "colour_gain_red",
        "colour_gain_blue",
        "brightness",
        "contrast",
        "saturation",
        "sharpness",
        "zoom",
    }
)


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def _sanitize_prefix(prefix: str) -> str:
    cleaned = "".join(ch for ch in str(prefix).strip() if ch.isalnum() or ch in ("-", "_"))
    return cleaned or "photo"


def _sanitize_stem(filename: str) -> str:
    """Bersihkan nama file (hilangkan ekstensi dikenal, ganti titik desimal jadi '_')."""
    name = Path(str(filename).strip()).name
    lower = name.lower()
    for suffix in KNOWN_CAPTURE_SUFFIXES:
        if lower.endswith(suffix):
            name = name[: -len(suffix)]
            break
    name = name.replace(".", "_")
    cleaned = "".join(ch for ch in name if ch.isalnum() or ch in ("-", "_"))
    return cleaned.strip("_-")


def _parse_size(value: Any, fallback: Tuple[int, int]) -> List[int]:
    if isinstance(value, str) and "x" in value.lower():
        parts = value.lower().split("x", 1)
        try:
            w, h = int(parts[0].strip()), int(parts[1].strip())
            if w >= 160 and h >= 120:
                return [w - (w % 2), h - (h % 2)]
        except ValueError:
            pass
    elif isinstance(value, (list, tuple)) and len(value) == 2:
        try:
            w, h = int(value[0]), int(value[1])
            if w >= 160 and h >= 120:
                return [w - (w % 2), h - (h % 2)]
        except (TypeError, ValueError):
            pass
    return [fallback[0], fallback[1]]


@dataclass
class CameraConfig:
    """Semua konfigurasi kamera yang bisa disimpan/dimuat sebagai JSON."""

    camera_index: int = 0
    preview_size: List[int] = field(default_factory=lambda: [1280, 720])
    still_size: List[int] = field(default_factory=lambda: [2592, 1944])
    still_use_full_sensor: bool = True
    capture_format: str = "jpg"
    save_dng_with_photo: bool = False
    save_metadata_json: bool = True
    save_capture_csv: bool = True
    jpeg_quality: int = 95
    stream_jpeg_quality: int = 80
    framerate: float = 30.0
    hflip: bool = False
    vflip: bool = False
    ae_enable: bool = True
    exposure_value: float = 0.0
    exposure_time: int = 10000  # microsecond (10000 us = 1/100 s)
    analogue_gain: float = 1.0
    awb_enable: bool = True
    awb_mode: str = "auto"
    colour_gain_red: float = 1.6
    colour_gain_blue: float = 1.6
    brightness: float = 0.0
    contrast: float = 1.0
    saturation: float = 1.0
    sharpness: float = 1.0
    zoom: float = 1.0
    output_dir: str = "captures"
    filename_prefix: str = "photo"
    show_roi_overlay: bool = False
    roi_size_px: int = 100
    tuning_file: str = "auto"  # "auto" (pakai camera_tuning_custom.json jika ada), "default", atau path .json

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    def normalize(self) -> "CameraConfig":
        self.camera_index = max(0, int(self.camera_index))
        self.preview_size = _parse_size(self.preview_size, (1280, 720))
        self.still_size = _parse_size(self.still_size, (2592, 1944))
        self.still_use_full_sensor = bool(self.still_use_full_sensor)

        fmt = str(self.capture_format).lower().strip().lstrip(".")
        if fmt == "jpeg":
            fmt = "jpg"
        self.capture_format = fmt if fmt in CAPTURE_FORMATS else "jpg"

        self.save_dng_with_photo = bool(self.save_dng_with_photo)
        self.save_metadata_json = bool(self.save_metadata_json)
        self.save_capture_csv = bool(self.save_capture_csv)
        self.jpeg_quality = int(_clamp(int(self.jpeg_quality), 10, 100))
        self.stream_jpeg_quality = int(_clamp(int(self.stream_jpeg_quality), 20, 95))
        self.framerate = round(_clamp(float(self.framerate), 1.0, 90.0), 2)
        self.hflip = bool(self.hflip)
        self.vflip = bool(self.vflip)

        self.ae_enable = bool(self.ae_enable)
        self.exposure_value = round(_clamp(float(self.exposure_value), -8.0, 8.0), 2)
        self.exposure_time = int(_clamp(int(self.exposure_time), 100, 1_000_000))
        self.analogue_gain = round(_clamp(float(self.analogue_gain), 1.0, 32.0), 2)

        self.awb_enable = bool(self.awb_enable)
        awb_mode = str(self.awb_mode).lower().strip()
        self.awb_mode = awb_mode if awb_mode in AWB_MODES else "auto"
        self.colour_gain_red = round(_clamp(float(self.colour_gain_red), 0.1, 16.0), 3)
        self.colour_gain_blue = round(_clamp(float(self.colour_gain_blue), 0.1, 16.0), 3)

        self.brightness = round(_clamp(float(self.brightness), -1.0, 1.0), 2)
        self.contrast = round(_clamp(float(self.contrast), 0.0, 32.0), 2)
        self.saturation = round(_clamp(float(self.saturation), 0.0, 32.0), 2)
        self.sharpness = round(_clamp(float(self.sharpness), 0.0, 16.0), 2)
        self.zoom = round(_clamp(float(self.zoom), 1.0, 4.0), 2)

        self.output_dir = str(self.output_dir).strip() or "captures"
        self.filename_prefix = _sanitize_prefix(self.filename_prefix)
        self.show_roi_overlay = bool(self.show_roi_overlay)
        self.roi_size_px = int(_clamp(int(self.roi_size_px), 10, 400))
        tf = str(self.tuning_file if self.tuning_file is not None else "auto").strip()
        self.tuning_file = tf or "auto"
        return self

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "CameraConfig":
        valid_fields = set(cls.__dataclass_fields__.keys())
        filtered = {k: v for k, v in data.items() if k in valid_fields}
        return cls(**filtered).normalize()

    @classmethod
    def load(cls, path: Path | str) -> "CameraConfig":
        p = Path(path)
        if not p.exists():
            return cls().normalize()
        with p.open("r", encoding="utf-8") as fh:
            data = json.load(fh)
        return cls.from_dict(data)

    def save(self, path: Path | str) -> Path:
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        with p.open("w", encoding="utf-8") as fh:
            json.dump(self.to_dict(), fh, indent=2)
            fh.write("\n")
        return p


def list_detected_cameras() -> List[Dict[str, Any]]:
    """Mengembalikan daftar kamera CSI yang terdeteksi oleh libcamera."""
    if not PICAMERA2_AVAILABLE:
        return []
    try:
        cameras = Picamera2.global_camera_info()
    except Exception:
        return []
    result: List[Dict[str, Any]] = []
    for idx, info in enumerate(cameras):
        item = dict(info)
        item["Index"] = idx
        result.append(item)
    return result


def encode_bgr_to_jpeg(frame_bgr: np.ndarray, quality: int = 80) -> bytes:
    """Encode array BGR uint8 ke JPEG menggunakan encoder tercepat yang tersedia."""
    q = int(_clamp(quality, 10, 100))
    if SIMPLEJPEG_AVAILABLE:
        contig = np.ascontiguousarray(frame_bgr)
        return simplejpeg.encode_jpeg(contig, quality=q, colorspace="BGR")
    if CV2_AVAILABLE:
        ok, buf = cv2.imencode(".jpg", frame_bgr, [int(cv2.IMWRITE_JPEG_QUALITY), q])
        if ok:
            return buf.tobytes()
    if PIL_AVAILABLE:
        rgb = frame_bgr[:, :, ::-1]
        bio = io.BytesIO()
        Image.fromarray(rgb, mode="RGB").save(bio, format="JPEG", quality=q)
        return bio.getvalue()
    raise RuntimeError(
        "Tidak ada encoder JPEG yang tersedia. Install python3-opencv atau python3-pil."
    )


def save_bgr_image(frame_bgr: np.ndarray, path: Path, jpeg_quality: int = 95) -> None:
    """Simpan frame BGR ke disk sebagai .jpg atau .png."""
    ext = path.suffix.lower()
    if CV2_AVAILABLE:
        if ext in (".jpg", ".jpeg"):
            cv2.imwrite(str(path), frame_bgr, [int(cv2.IMWRITE_JPEG_QUALITY), jpeg_quality])
        else:
            cv2.imwrite(str(path), frame_bgr)
        return
    if PIL_AVAILABLE:
        rgb = frame_bgr[:, :, ::-1]
        img = Image.fromarray(rgb, mode="RGB")
        if ext in (".jpg", ".jpeg"):
            img.save(str(path), format="JPEG", quality=jpeg_quality)
        else:
            img.save(str(path), format="PNG")
        return
    raise RuntimeError("Tidak ada library untuk menyimpan gambar (butuh opencv atau Pillow).")


def compute_center_roi_color(frame_bgr: np.ndarray, roi_size_px: int) -> Dict[str, Any]:
    """Hitung rata-rata warna RGB, HEX, dan HSV pada area ROI tengah frame."""
    h, w = frame_bgr.shape[:2]
    size = max(4, min(int(roi_size_px), min(h, w)))
    x0 = (w - size) // 2
    y0 = (h - size) // 2
    roi = frame_bgr[y0 : y0 + size, x0 : x0 + size]
    mean_bgr = roi.mean(axis=(0, 1))
    b, g, r = float(mean_bgr[0]), float(mean_bgr[1]), float(mean_bgr[2])

    ri, gi, bi = int(round(r)), int(round(g)), int(round(b))
    hex_color = f"#{ri:02X}{gi:02X}{bi:02X}"

    # Hitung HSV (H: 0-360, S: 0-100%, V: 0-100%)
    rf, gf, bf = r / 255.0, g / 255.0, b / 255.0
    cmax = max(rf, gf, bf)
    cmin = min(rf, gf, bf)
    delta = cmax - cmin
    if delta < 1e-6:
        hue = 0.0
    elif cmax == rf:
        hue = 60.0 * (((gf - bf) / delta) % 6.0)
    elif cmax == gf:
        hue = 60.0 * (((bf - rf) / delta) + 2.0)
    else:
        hue = 60.0 * (((rf - gf) / delta) + 4.0)
    sat = 0.0 if cmax < 1e-6 else (delta / cmax) * 100.0
    val = cmax * 100.0

    return {
        "box": [x0, y0, size, size],
        "rgb": [round(r, 1), round(g, 1), round(b, 1)],
        "rgb_int": [ri, gi, bi],
        "hex": hex_color,
        "hsv": [round(hue, 1), round(sat, 1), round(val, 1)],
    }


def draw_roi_on_bgr(frame_bgr: np.ndarray, roi_info: Dict[str, Any]) -> np.ndarray:
    """Gambar kotak ROI tengah pada salinan frame untuk live preview."""
    out = frame_bgr.copy()
    x0, y0, size, _ = roi_info["box"]
    x1, y1 = x0 + size, y0 + size
    cx, cy = x0 + size // 2, y0 + size // 2
    r, g, b = roi_info["rgb_int"]
    label = f"RGB({r},{g},{b}) {roi_info['hex']}"

    if CV2_AVAILABLE:
        cv2.rectangle(out, (x0, y0), (x1, y1), (0, 255, 255), 2)
        cv2.line(out, (cx - 8, cy), (cx + 8, cy), (0, 255, 255), 1)
        cv2.line(out, (cx, cy - 8), (cx, cy + 8), (0, 255, 255), 1)
        ty = max(24, y0 - 10)
        cv2.putText(
            out,
            label,
            (max(8, x0 - 20), ty),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.55,
            (0, 0, 0),
            3,
            cv2.LINE_AA,
        )
        cv2.putText(
            out,
            label,
            (max(8, x0 - 20), ty),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.55,
            (0, 255, 255),
            1,
            cv2.LINE_AA,
        )
    else:
        # Fallback tanpa OpenCV: gambar border kuning langsung di array NumPy
        t = 2
        out[y0 : y0 + t, x0:x1] = (0, 255, 255)
        out[y1 - t : y1, x0:x1] = (0, 255, 255)
        out[y0:y1, x0 : x0 + t] = (0, 255, 255)
        out[y0:y1, x1 - t : x1] = (0, 255, 255)
    return out


class CameraController:
    """Pengontrol kamera CSI Raspberry Pi 5 berbasis Picamera2 (thread-safe)."""

    def __init__(
        self,
        config: Optional[CameraConfig] = None,
        config_path: Path | str = "camera_config.json",
        mock: bool = False,
    ) -> None:
        self.config_path = Path(config_path)
        self.config = (config or CameraConfig.load(self.config_path)).normalize()
        self.mock = mock

        self._lock = threading.RLock()
        self._frame_cond = threading.Condition()
        self._stop_event = threading.Event()
        self._grab_thread: Optional[threading.Thread] = None

        self._picam2: Any = None
        self._running = False
        self._frame_seq = 0
        self._latest_frame_bgr: Optional[np.ndarray] = None
        self._latest_jpeg: Optional[bytes] = None
        self._latest_metadata: Dict[str, Any] = {}
        self._latest_roi: Optional[Dict[str, Any]] = None
        self._measured_fps: float = 0.0
        self._last_frame_ts: float = 0.0

        self.camera_info: Dict[str, Any] = {
            "model": "MOCK-OV5647" if mock else "unknown",
            "sensor_resolution": [2592, 1944],
            "camera_index": self.config.camera_index,
            "mock": mock,
            "has_autofocus": False,
        }
        self.control_limits: Dict[str, Dict[str, Any]] = {
            "ExposureTime": {"min": 100, "max": 1_000_000, "default": 10000},
            "AnalogueGain": {"min": 1.0, "max": 16.0, "default": 1.0},
            "ExposureValue": {"min": -8.0, "max": 8.0, "default": 0.0},
            "Brightness": {"min": -1.0, "max": 1.0, "default": 0.0},
            "Contrast": {"min": 0.0, "max": 32.0, "default": 1.0},
            "Saturation": {"min": 0.0, "max": 32.0, "default": 1.0},
            "Sharpness": {"min": 0.0, "max": 16.0, "default": 1.0},
            "ColourGains": {"min": 0.1, "max": 16.0, "default": 1.6},
        }
        self._scaler_crop_max: Tuple[int, int, int, int] = (0, 0, 2592, 1944)
        self._mock_t0 = time.monotonic()
        self._active_tuning_path: Optional[Path] = None
        self._active_tuning_meta: Optional[Dict[str, Any]] = None

    def _app_base_dir(self) -> Path:
        try:
            return self.config_path.resolve().parent
        except Exception:
            return Path(__file__).resolve().parent

    def default_custom_tuning_path(self) -> Path:
        return self._app_base_dir() / DEFAULT_CUSTOM_TUNING_NAME

    def _resolve_tuning_path(self, detected_model: Optional[str] = None) -> Optional[Path]:
        spec = str(self.config.tuning_file or "auto").strip()
        low = spec.lower()
        if low in ("", "default", "none", "off"):
            return None

        if low == "auto":
            candidate = self.default_custom_tuning_path()
            if not candidate.is_file():
                return None
            meta = load_tuning_meta(candidate)
            if (
                meta
                and detected_model
                and not self.mock
                and str(meta.get("model", "")).strip().lower()
                and str(meta.get("model", "")).strip().lower() != str(detected_model).strip().lower()
            ):
                print(
                    f"[TUNING] Abaikan {candidate.name}: dikalibrasi untuk '{meta.get('model')}', "
                    f"sedangkan kamera aktif '{detected_model}'."
                )
                return None
            return candidate

        p = Path(spec)
        if not p.is_absolute():
            p = self._app_base_dir() / p
        return p if p.is_file() else None

    def get_tuning_status(self) -> Dict[str, Any]:
        custom_path = self.default_custom_tuning_path()
        active_path = self._active_tuning_path
        meta = self._active_tuning_meta
        if active_path is None and custom_path.is_file() and self.mock and self.config.tuning_file.lower() == "auto":
            active_path = custom_path
            meta = load_tuning_meta(custom_path)
        return {
            "active": active_path is not None,
            "mode": "calibrated" if active_path is not None else "default",
            "config_value": self.config.tuning_file,
            "active_file": active_path.name if active_path is not None else None,
            "active_path": str(active_path) if active_path is not None else None,
            "custom_file_exists": custom_path.is_file(),
            "meta": copy.deepcopy(meta) if isinstance(meta, dict) else None,
        }

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------
    def start(self, start_grabber: bool = True) -> None:
        """Inisialisasi Picamera2, terapkan konfigurasi, dan mulai stream."""
        with self._lock:
            if self._running:
                return

            if self.mock:
                self._init_mock_camera()
            else:
                self._init_real_camera()

            self._running = True
            self._stop_event.clear()

            if start_grabber:
                self._grab_thread = threading.Thread(
                    target=self._grab_loop, name="CameraGrabber", daemon=True
                )
                self._grab_thread.start()

    def stop(self) -> None:
        """Hentikan thread grabber dan tutup kamera dengan aman."""
        self._stop_event.set()
        if self._grab_thread and self._grab_thread.is_alive():
            self._grab_thread.join(timeout=3.0)
        self._grab_thread = None

        with self._lock:
            if self._picam2 is not None:
                try:
                    self._picam2.stop()
                except Exception:
                    pass
                try:
                    self._picam2.close()
                except Exception:
                    pass
                self._picam2 = None
            self._running = False

    def __enter__(self) -> "CameraController":
        self.start()
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        self.stop()

    def _init_mock_camera(self) -> None:
        tuning_path = self._resolve_tuning_path(detected_model="ov5647")
        self._active_tuning_path = tuning_path
        self._active_tuning_meta = load_tuning_meta(tuning_path) if tuning_path else None
        self.camera_info = {
            "model": "MOCK-HBV-OV5647 (Simulasi)",
            "sensor_resolution": [2592, 1944],
            "camera_index": self.config.camera_index,
            "mock": True,
            "has_autofocus": False,
            "tuning_file": tuning_path.name if tuning_path else "default",
        }
        self._scaler_crop_max = (0, 0, 2592, 1944)

    def _init_real_camera(self) -> None:
        if not PICAMERA2_AVAILABLE:
            raise RuntimeError(
                "Modul 'picamera2' tidak ditemukan. Pastikan dijalankan di Raspberry Pi OS "
                "dengan: sudo apt install -y python3-picamera2 (atau gunakan --mock untuk simulasi)."
            )

        detected = list_detected_cameras()
        if not detected:
            raise RuntimeError(
                "Tidak ada kamera CSI yang terdeteksi! Jalankan 'rpicam-hello --list-cameras' "
                "dan cek /boot/firmware/config.txt (camera_auto_detect=0 + dtoverlay=ov5647 atau imx219)."
            )
        if self.config.camera_index >= len(detected):
            raise RuntimeError(
                f"camera_index={self.config.camera_index} tidak tersedia. "
                f"Kamera terdeteksi: {len(detected)} (indeks 0..{len(detected) - 1})."
            )

        detected_model = str(detected[self.config.camera_index].get("Model", "unknown")).strip().lower()
        tuning_path = self._resolve_tuning_path(detected_model=detected_model)
        tuning_dict: Optional[Dict[str, Any]] = None
        self._active_tuning_path = None
        self._active_tuning_meta = None

        if tuning_path is not None:
            try:
                with tuning_path.open("r", encoding="utf-8") as fh:
                    loaded_tuning = json.load(fh)
                if isinstance(loaded_tuning, dict) and (
                    "algorithms" in loaded_tuning or "rpi.alsc" in loaded_tuning
                ):
                    tuning_dict = loaded_tuning
            except Exception as exc:
                print(f"[TUNING] Gagal membaca {tuning_path}: {exc}. Kembali ke tuning default.")

        if tuning_dict is not None:
            try:
                self._picam2 = Picamera2(camera_num=self.config.camera_index, tuning=tuning_dict)
                self._active_tuning_path = tuning_path
                self._active_tuning_meta = load_tuning_meta(tuning_path)
                print(f"[TUNING] Memuat kalibrasi lens shading aktif: {tuning_path}")
            except Exception as exc:
                print(f"[TUNING] Gagal menerapkan {tuning_path}: {exc}. Kembali ke tuning default.")
                self._picam2 = Picamera2(camera_num=self.config.camera_index)
        else:
            self._picam2 = Picamera2(camera_num=self.config.camera_index)

        props = self._picam2.camera_properties
        pixel_size = props.get("PixelArraySize", (2592, 1944))
        sensor_w, sensor_h = int(pixel_size[0]), int(pixel_size[1])

        self._extract_control_limits()
        self.camera_info = {
            "model": str(props.get("Model", detected[self.config.camera_index].get("Model", "unknown"))),
            "sensor_resolution": [sensor_w, sensor_h],
            "camera_index": self.config.camera_index,
            "mock": False,
            "has_autofocus": "AfMode" in self._picam2.camera_controls,
            "location": str(detected[self.config.camera_index].get("Location", "")),
            "tuning_file": self._active_tuning_path.name if self._active_tuning_path else "default",
        }
        self._scaler_crop_max = (0, 0, sensor_w, sensor_h)

        # Jika masih memakai ukuran default dan full_sensor aktif, selaraskan still_size ke sensor
        if self.config.still_use_full_sensor:
            self.config.still_size = [sensor_w, sensor_h]

        self._configure_and_start_locked()

    def _extract_control_limits(self) -> None:
        if self._picam2 is None:
            return
        cam_ctrls = self._picam2.camera_controls
        for key in (
            "ExposureTime",
            "AnalogueGain",
            "ExposureValue",
            "Brightness",
            "Contrast",
            "Saturation",
            "Sharpness",
            "ColourGains",
        ):
            if key in cam_ctrls:
                lo, hi, default = cam_ctrls[key]
                fallback_def = self.control_limits[key]["default"]
                if key == "ExposureTime":
                    lo = max(int(lo), 100)
                    hi = min(int(hi), 1_000_000)
                    default = fallback_def if default is None else int(_clamp(default, lo, hi))
                elif key == "AnalogueGain":
                    lo = max(float(lo), 1.0)
                    hi = min(float(hi), 32.0)
                    default = fallback_def if default is None else float(_clamp(default, lo, hi))
                elif key == "ColourGains":
                    lo = max(float(lo), 0.1)
                    hi = min(float(hi), 16.0)
                    default = fallback_def if default is None else float(_clamp(default, lo, hi))
                else:
                    default = fallback_def if default is None else float(_clamp(default, lo, hi))
                self.control_limits[key] = {
                    "min": lo,
                    "max": hi,
                    "default": default,
                }

    def _build_transform(self) -> Any:
        if Transform is None:
            return None
        return Transform(
            hflip=1 if self.config.hflip else 0,
            vflip=1 if self.config.vflip else 0,
        )

    def _build_controls_dict(self, for_full_still: bool = False) -> Dict[str, Any]:
        """Bangun dict controls untuk Picamera2.set_controls() secara aman."""
        cfg = self.config
        available = set(self._picam2.camera_controls.keys()) if self._picam2 else set()
        ctrls: Dict[str, Any] = {}

        def _limit(name: str, val: float) -> float:
            lim = self.control_limits.get(name)
            if not lim:
                return val
            return _clamp(val, float(lim["min"]), float(lim["max"]))

        # Exposure (AE vs Manual)
        if not available or "AeEnable" in available:
            ctrls["AeEnable"] = bool(cfg.ae_enable)

        if cfg.ae_enable:
            if not available or "ExposureValue" in available:
                ctrls["ExposureValue"] = float(_limit("ExposureValue", cfg.exposure_value))
            if not for_full_still and (not available or "FrameRate" in available):
                ctrls["FrameRate"] = float(cfg.framerate)
        else:
            exp_us = int(_limit("ExposureTime", cfg.exposure_time))
            gain = float(_limit("AnalogueGain", cfg.analogue_gain))
            if not available or "ExposureTime" in available:
                ctrls["ExposureTime"] = exp_us
            if not available or "AnalogueGain" in available:
                ctrls["AnalogueGain"] = gain
            if not for_full_still:
                # Pastikan FrameDurationLimits tidak memotong manual exposure yang panjang
                min_frame_us = int(1_000_000 / max(1.0, cfg.framerate))
                max_frame_us = max(min_frame_us, exp_us + 5000)
                if not available or "FrameDurationLimits" in available:
                    ctrls["FrameDurationLimits"] = (
                        min(min_frame_us, max_frame_us),
                        max_frame_us,
                    )

        # White Balance (AWB vs Manual ColourGains)
        if not available or "AwbEnable" in available:
            ctrls["AwbEnable"] = bool(cfg.awb_enable)

        if cfg.awb_enable:
            if libcamera_controls is not None and (not available or "AwbMode" in available):
                awb_map = {
                    "auto": libcamera_controls.AwbModeEnum.Auto,
                    "incandescent": libcamera_controls.AwbModeEnum.Incandescent,
                    "tungsten": libcamera_controls.AwbModeEnum.Tungsten,
                    "fluorescent": libcamera_controls.AwbModeEnum.Fluorescent,
                    "indoor": libcamera_controls.AwbModeEnum.Indoor,
                    "daylight": libcamera_controls.AwbModeEnum.Daylight,
                    "cloudy": libcamera_controls.AwbModeEnum.Cloudy,
                }
                ctrls["AwbMode"] = awb_map.get(
                    cfg.awb_mode, libcamera_controls.AwbModeEnum.Auto
                )
        else:
            if not available or "ColourGains" in available:
                rg = float(_limit("ColourGains", cfg.colour_gain_red))
                bg = float(_limit("ColourGains", cfg.colour_gain_blue))
                ctrls["ColourGains"] = (rg, bg)

        # Image Tuning
        if not available or "Brightness" in available:
            ctrls["Brightness"] = float(_limit("Brightness", cfg.brightness))
        if not available or "Contrast" in available:
            ctrls["Contrast"] = float(_limit("Contrast", cfg.contrast))
        if not available or "Saturation" in available:
            ctrls["Saturation"] = float(_limit("Saturation", cfg.saturation))
        if not available or "Sharpness" in available:
            ctrls["Sharpness"] = float(_limit("Sharpness", cfg.sharpness))

        # Digital Zoom via ScalerCrop
        if not available or "ScalerCrop" in available:
            if for_full_still:
                if cfg.zoom > 1.01:
                    sw, sh = self.camera_info["sensor_resolution"]
                    ctrls["ScalerCrop"] = self._compute_scaler_crop(
                        cfg.zoom, bounds=(0, 0, int(sw), int(sh))
                    )
            else:
                ctrls["ScalerCrop"] = self._compute_scaler_crop(cfg.zoom)

        return ctrls

    def _compute_scaler_crop(
        self, zoom: float, bounds: Optional[Tuple[int, int, int, int]] = None
    ) -> Tuple[int, int, int, int]:
        x_max, y_max, w_max, h_max = bounds or self._scaler_crop_max
        z = _clamp(float(zoom), 1.0, 4.0)
        crop_w = max(64, int(w_max / z))
        crop_h = max(64, int(h_max / z))
        crop_w -= crop_w % 2
        crop_h -= crop_h % 2
        offset_x = x_max + (w_max - crop_w) // 2
        offset_y = y_max + (h_max - crop_h) // 2
        return (int(offset_x), int(offset_y), int(crop_w), int(crop_h))

    def _configure_and_start_locked(self) -> None:
        """Konfigurasi ulang stream preview Picamera2 dan jalankan."""
        if self._picam2 is None:
            return
        w, h = self.config.preview_size
        # Catatan Picamera2/libcamera: format "RGB888" menghasilkan byte order B-G-R
        # yang langsung cocok untuk OpenCV dan simplejpeg(colorspace="BGR").
        preview_cfg = self._picam2.create_preview_configuration(
            main={"format": "RGB888", "size": (w, h)},
            transform=self._build_transform(),
            buffer_count=4,
        )
        self._picam2.configure(preview_cfg)
        self._picam2.options["quality"] = self.config.jpeg_quality
        self._picam2.start()

        # Ambil metadata pertama untuk mengetahui ScalerCropMaximum mode aktif
        try:
            meta = self._picam2.capture_metadata()
            scm = meta.get("ScalerCropMaximum")
            if scm and len(scm) == 4:
                self._scaler_crop_max = tuple(int(v) for v in scm)  # type: ignore[assignment]
        except Exception:
            pass

        self._apply_live_controls_locked()

    def _apply_live_controls_locked(self) -> None:
        if self._picam2 is None:
            return
        self._picam2.options["quality"] = self.config.jpeg_quality
        ctrls = self._build_controls_dict()
        self._picam2.set_controls(ctrls)

    # ------------------------------------------------------------------
    # Config Updates & Presets
    # ------------------------------------------------------------------
    def update_config(self, patch: Dict[str, Any]) -> Dict[str, Any]:
        """Terapkan perubahan konfigurasi secara partial dan thread-safe."""
        with self._lock:
            changed_keys = set()
            data = self.config.to_dict()
            for key, value in patch.items():
                if key in data and data[key] != value:
                    data[key] = value
                    changed_keys.add(key)

            self.config = CameraConfig.from_dict(data)
            if self.config.still_use_full_sensor:
                self.config.still_size = list(self.camera_info["sensor_resolution"])

            if not self._running or self.mock:
                return self.config.to_dict()

            needs_reconfigure = bool(changed_keys & RECONFIGURE_FIELDS)
            if needs_reconfigure:
                self._picam2.stop()
                self._configure_and_start_locked()
            elif changed_keys & LIVE_CONTROL_FIELDS or "jpeg_quality" in changed_keys:
                self._apply_live_controls_locked()

            return self.config.to_dict()

    def lock_ae_awb(self) -> Dict[str, Any]:
        """Kunci nilai AE & AWB saat ini menjadi mode manual (penting untuk kolorimetri)."""
        with self._lock:
            meta = dict(self._latest_metadata)
            if not meta and self._picam2 is not None:
                try:
                    meta = self._picam2.capture_metadata()
                except Exception:
                    meta = {}

            exp_us = int(meta.get("ExposureTime", self.config.exposure_time))
            gain = float(meta.get("AnalogueGain", self.config.analogue_gain))
            cg = meta.get("ColourGains", (self.config.colour_gain_red, self.config.colour_gain_blue))
            r_gain = float(cg[0]) if isinstance(cg, (list, tuple)) and len(cg) >= 2 else self.config.colour_gain_red
            b_gain = float(cg[1]) if isinstance(cg, (list, tuple)) and len(cg) >= 2 else self.config.colour_gain_blue

            return self.update_config(
                {
                    "ae_enable": False,
                    "exposure_time": exp_us,
                    "analogue_gain": round(gain, 2),
                    "awb_enable": False,
                    "colour_gain_red": round(r_gain, 3),
                    "colour_gain_blue": round(b_gain, 3),
                }
            )

    def reset_defaults(self) -> Dict[str, Any]:
        """Kembalikan konfigurasi tuning ke nilai default."""
        defaults = CameraConfig(
            camera_index=self.config.camera_index,
            output_dir=self.config.output_dir,
            tuning_file=self.config.tuning_file,
        ).normalize()
        return self.update_config(defaults.to_dict())

    def check_color_uniformity(self) -> Dict[str, Any]:
        """Ukur keseragaman warna tengah vs tepi pada frame live terbaru."""
        frame = self.get_latest_frame_bgr()
        if frame is None:
            raise RuntimeError("Belum ada frame kamera tersedia untuk diperiksa.")
        return measure_frame_color_uniformity(frame)

    def calibrate_lens_shading(
        self,
        luminance_strength: float = 0.85,
        adaptive: bool = False,
        num_frames: int = 5,
        max_lum_gain: float = 3.5,
        smooth: bool = True,
    ) -> Dict[str, Any]:
        """Kalibrasi ALSC (Lens Shading Correction) langsung dari frame RAW Bayer kertas putih.

        Menghasilkan `camera_tuning_custom.json` sesuai sensor & arsitektur Pi (Pi 5 PiSP 32x32
        atau Pi 4 VC4 16x12) untuk menghilangkan tepi pink/magenta secara permanen di hardware ISP.
        """
        lum_str = round(_clamp(float(luminance_strength), 0.0, 1.0), 3)
        n_frames = int(_clamp(int(num_frames), 1, 15))
        max_gain = round(_clamp(float(max_lum_gain), 1.2, 6.0), 2)
        output_path = self.default_custom_tuning_path()

        with self._lock:
            if not self._running:
                raise RuntimeError("Kamera belum dijalankan.")

            if self.mock:
                base_tuning = create_mock_base_tuning(model="ov5647", target="pisp")
                grid_w, grid_h = detect_alsc_grid_size(base_tuning)
                raw16, black_levels = generate_mock_shaded_bayer(
                    width=1280, height=960, bayer_format="SGBRG10", black_level=4096.0
                )
                r_lin, gr_lin, gb_lin, b_lin = extract_bayer_channels(
                    raw16, "SGBRG10", black_levels=black_levels
                )
                alsc_result = compute_alsc_tables(
                    r_lin,
                    gr_lin,
                    gb_lin,
                    b_lin,
                    grid_w=grid_w,
                    grid_h=grid_h,
                    max_lum_gain=max_gain,
                    smooth=smooth,
                )
                custom_tuning = build_calibrated_tuning(
                    base_tuning=base_tuning,
                    alsc_result=alsc_result,
                    measured_ct=5000,
                    luminance_strength=lum_str,
                    adaptive=adaptive,
                )
                before_frame = self._latest_frame_bgr
                before_metrics = (
                    measure_frame_color_uniformity(before_frame)
                    if before_frame is not None
                    else None
                )
                meta_out = {
                    "model": "ov5647",
                    "target": "pisp",
                    "mock": True,
                    "grid_size": alsc_result["grid_size"],
                    "mode": "adaptive" if adaptive else "static_colorimetry",
                    "luminance_strength": lum_str,
                    "raw_metrics": alsc_result["raw_metrics"],
                    "before_uniformity": (
                        {k: v for k, v in before_metrics.items() if k != "zones"}
                        if before_metrics
                        else None
                    ),
                }
                saved_tuning, _ = save_tuning_and_meta(custom_tuning, output_path, meta_out)
                self.config.tuning_file = "auto"
                self._active_tuning_path = saved_tuning
                self._active_tuning_meta = load_tuning_meta(saved_tuning)
                self.camera_info["tuning_file"] = saved_tuning.name
                return {
                    "ok": True,
                    "mock": True,
                    "tuning_file": saved_tuning.name,
                    "tuning_path": str(saved_tuning),
                    "grid_size": alsc_result["grid_size"],
                    "raw_metrics": alsc_result["raw_metrics"],
                    "before_uniformity": meta_out["before_uniformity"],
                    "requires_restart": False,
                }

            model = str(self.camera_info.get("model", "unknown")).strip().lower()
            target = detect_rpi_target()
            base_tuning, base_path = load_base_tuning(model, preferred_target=target)
            grid_w, grid_h = detect_alsc_grid_size(base_tuning)

            try:
                cap = capture_raw_flatfield_from_picam2(
                    self._picam2,
                    num_frames=n_frames,
                    warmup_s=0.6,
                    auto_level_exposure=True,
                )
            finally:
                # Pastikan kamera benar-benar berhenti sebelum reconfigure preview kembali
                try:
                    if self._picam2 is not None:
                        self._picam2.stop()
                except Exception:
                    pass
                try:
                    self._configure_and_start_locked()
                except Exception:
                    pass

            before_bgr = cap["before_bgr"]
            before_metrics = measure_frame_color_uniformity(before_bgr)
            try:
                out_dir = Path(self.config.output_dir)
                out_dir.mkdir(parents=True, exist_ok=True)
                save_bgr_image(before_bgr, out_dir / "cal_before_alsc.jpg", jpeg_quality=95)
            except Exception:
                pass

            meta_raw = cap["metadata"]
            bl_default = get_base_black_level(base_tuning, default=4096.0)
            bl_vals = meta_raw.get("SensorBlackLevels")
            measured_ct = int(meta_raw.get("ColourTemperature") or 5000)

            r_lin, gr_lin, gb_lin, b_lin = extract_bayer_channels(
                cap["raw_16bit"],
                cap["bayer_format"],
                black_levels=bl_vals,
                default_black_level=bl_default,
            )
            alsc_result = compute_alsc_tables(
                r_lin,
                gr_lin,
                gb_lin,
                b_lin,
                grid_w=grid_w,
                grid_h=grid_h,
                max_lum_gain=max_gain,
                smooth=smooth,
            )
            custom_tuning = build_calibrated_tuning(
                base_tuning=base_tuning,
                alsc_result=alsc_result,
                measured_ct=measured_ct,
                luminance_strength=lum_str,
                adaptive=adaptive,
            )
            meta_out = {
                "model": model,
                "target": str(base_tuning.get("target", target)),
                "base_tuning_file": str(base_path) if base_path else "",
                "grid_size": alsc_result["grid_size"],
                "bayer_format": cap["bayer_format"],
                "raw_size": cap["raw_size"],
                "frames_averaged": cap["frames_averaged"],
                "measured_ct": measured_ct,
                "mode": "adaptive" if adaptive else "static_colorimetry",
                "luminance_strength": lum_str,
                "raw_metrics": alsc_result["raw_metrics"],
                "before_uniformity": {
                    k: v for k, v in before_metrics.items() if k != "zones"
                },
            }
            saved_tuning, _ = save_tuning_and_meta(custom_tuning, output_path, meta_out)

            if self.config.tuning_file.lower() in ("", "default", "none", "off"):
                self.config.tuning_file = "auto"
                try:
                    self.save_config()
                except Exception:
                    pass

            return {
                "ok": True,
                "mock": False,
                "tuning_file": saved_tuning.name,
                "tuning_path": str(saved_tuning),
                "grid_size": alsc_result["grid_size"],
                "raw_metrics": alsc_result["raw_metrics"],
                "before_uniformity": meta_out["before_uniformity"],
                "requires_restart": True,
            }

    def reset_lens_shading(self) -> Dict[str, Any]:
        """Hapus file tuning lens shading kustom agar kamera kembali ke tuning bawaan sistem."""
        with self._lock:
            target = self.default_custom_tuning_path()
            removed = False
            for p in (target, tuning_meta_path(target)):
                if p.exists():
                    p.unlink()
                    removed = True
            self._active_tuning_path = None
            self._active_tuning_meta = None
            self.camera_info["tuning_file"] = "default"
            return {
                "ok": True,
                "removed": removed,
                "requires_restart": (not self.mock) and removed,
            }

    def save_config(self, path: Optional[Path | str] = None) -> Path:
        with self._lock:
            return self.config.save(path or self.config_path)

    def load_config(self, path: Optional[Path | str] = None) -> Dict[str, Any]:
        loaded = CameraConfig.load(path or self.config_path)
        return self.update_config(loaded.to_dict())

    # ------------------------------------------------------------------
    # Frame Capture Loop & Mock Generator
    # ------------------------------------------------------------------
    def _grab_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                frame_bgr, metadata = self._capture_single_preview_frame()
                if frame_bgr is None:
                    time.sleep(0.02)
                    continue

                now = time.monotonic()
                if self._last_frame_ts > 0:
                    dt = now - self._last_frame_ts
                    if dt > 0:
                        inst_fps = 1.0 / dt
                        self._measured_fps = (
                            inst_fps
                            if self._measured_fps == 0.0
                            else (0.85 * self._measured_fps + 0.15 * inst_fps)
                        )
                self._last_frame_ts = now

                roi_info = compute_center_roi_color(frame_bgr, self.config.roi_size_px)
                display_frame = (
                    draw_roi_on_bgr(frame_bgr, roi_info)
                    if self.config.show_roi_overlay
                    else frame_bgr
                )
                jpeg_bytes = encode_bgr_to_jpeg(
                    display_frame, quality=self.config.stream_jpeg_quality
                )

                with self._frame_cond:
                    self._latest_frame_bgr = frame_bgr
                    self._latest_jpeg = jpeg_bytes
                    self._latest_metadata = metadata
                    self._latest_roi = roi_info
                    self._frame_seq += 1
                    self._frame_cond.notify_all()
            except Exception:
                time.sleep(0.05)

    def _capture_single_preview_frame(self) -> Tuple[Optional[np.ndarray], Dict[str, Any]]:
        if self.mock:
            target_dt = 1.0 / max(1.0, min(self.config.framerate, 30.0))
            time.sleep(target_dt)
            return self._generate_mock_frame(
                self.config.preview_size[0], self.config.preview_size[1]
            )

        with self._lock:
            if not self._running or self._picam2 is None:
                return None, {}
            request = self._picam2.capture_request()
            try:
                frame = request.make_array("main")
                meta = request.get_metadata()
            finally:
                request.release()
            return frame, meta

    def _generate_mock_frame(self, width: int, height: int) -> Tuple[np.ndarray, Dict[str, Any]]:
        """Buat frame uji sintetis dengan color-checker untuk mode --mock."""
        cfg = self.config
        elapsed = time.monotonic() - self._mock_t0
        img = np.full((height, width, 3), 28, dtype=np.uint8)

        # Baris warna referensi (BGR) seperti ColorChecker mini
        swatches_bgr = [
            (40, 40, 210),    # Merah
            (45, 195, 55),    # Hijau
            (215, 70, 45),    # Biru
            (55, 220, 235),   # Kuning
            (215, 210, 50),   # Cyan
            (205, 65, 200),   # Magenta
            (235, 235, 235),  # Putih
            (130, 130, 130),  # Abu-abu 50%
        ]
        pad_x = int(width * 0.08)
        band_y0 = int(height * 0.16)
        band_y1 = int(height * 0.84)
        usable_w = max(8, width - 2 * pad_x)
        cell_w = usable_w // len(swatches_bgr)
        for i, color in enumerate(swatches_bgr):
            x0 = pad_x + i * cell_w
            x1 = min(width - pad_x, x0 + cell_w - 4)
            img[band_y0:band_y1, x0:x1] = color

        # Objek tengah beranimasi halus agar terlihat live
        cx, cy = width // 2, height // 2
        radius = max(24, min(width, height) // 8)
        yy, xx = np.ogrid[:height, :width]
        pulse = int(30 * math.sin(elapsed * 2.0))
        mask = (xx - cx) ** 2 + (yy - cy) ** 2 <= radius**2
        center_bgr = (
            int(_clamp(110 + pulse, 0, 255)),
            int(_clamp(175 - pulse // 2, 0, 255)),
            int(_clamp(215 + pulse // 3, 0, 255)),
        )
        img[mask] = center_bgr

        # Simulasikan efek exposure, gain, white balance, brightness, contrast, zoom, flip
        arr = img.astype(np.float32)
        if cfg.ae_enable:
            ev_scale = 2.0 ** (cfg.exposure_value * 0.35)
        else:
            ev_scale = (cfg.exposure_time / 10000.0) * cfg.analogue_gain
            ev_scale = _clamp(ev_scale, 0.15, 4.0)
        arr *= ev_scale

        if not cfg.awb_enable:
            arr[:, :, 2] *= cfg.colour_gain_red / 1.6
            arr[:, :, 0] *= cfg.colour_gain_blue / 1.6

        arr = (arr - 127.5) * cfg.contrast + 127.5 + cfg.brightness * 127.5
        if abs(cfg.saturation - 1.0) > 1e-3:
            gray = arr.mean(axis=2, keepdims=True)
            arr = gray + (arr - gray) * cfg.saturation

        # Simulasikan efek tepi pink sebelum kalibrasi lens shading (hilang setelah kalibrasi)
        if self._active_tuning_path is None:
            my, mx = np.meshgrid(
                np.linspace(-1.0, 1.0, height, dtype=np.float32),
                np.linspace(-1.0, 1.0, width, dtype=np.float32),
                indexing="ij",
            )
            r2 = np.clip(mx * mx + my * my, 0.0, 2.0)
            arr[:, :, 2] *= 1.0 + 0.16 * r2  # R naik di pinggir -> pink
            arr[:, :, 0] *= 1.0 + 0.09 * r2  # B naik sedikit di pinggir -> magenta
            arr[:, :, 1] *= 1.0 - 0.08 * r2  # G turun di pinggir

        out = np.clip(arr, 0, 255).astype(np.uint8)

        if cfg.zoom > 1.01:
            zw = max(32, int(width / cfg.zoom))
            zh = max(32, int(height / cfg.zoom))
            zx0 = (width - zw) // 2
            zy0 = (height - zh) // 2
            cropped = out[zy0 : zy0 + zh, zx0 : zx0 + zw]
            if CV2_AVAILABLE:
                out = cv2.resize(cropped, (width, height), interpolation=cv2.INTER_LINEAR)
            elif PIL_AVAILABLE:
                out = np.array(Image.fromarray(cropped).resize((width, height)))

        if cfg.hflip:
            out = np.ascontiguousarray(out[:, ::-1, :])
        if cfg.vflip:
            out = np.ascontiguousarray(out[::-1, :, :])

        meta = {
            "ExposureTime": cfg.exposure_time if not cfg.ae_enable else 10000,
            "AnalogueGain": cfg.analogue_gain if not cfg.ae_enable else 1.25,
            "ColourGains": (
                (cfg.colour_gain_red, cfg.colour_gain_blue)
                if not cfg.awb_enable
                else (1.62, 1.54)
            ),
            "ColourTemperature": 5200,
            "Lux": 420.0,
            "FrameDuration": int(1_000_000 / max(1.0, cfg.framerate)),
            "ScalerCropMaximum": self._scaler_crop_max,
        }
        return out, meta

    # ------------------------------------------------------------------
    # Accessors for Web / Desktop
    # ------------------------------------------------------------------
    def get_latest_frame_bgr(self) -> Optional[np.ndarray]:
        with self._frame_cond:
            if self._latest_frame_bgr is None:
                return None
            return self._latest_frame_bgr.copy()

    def wait_for_jpeg(self, last_seq: int, timeout: float = 2.0) -> Tuple[Optional[bytes], int]:
        with self._frame_cond:
            if self._frame_seq == last_seq:
                self._frame_cond.wait(timeout=timeout)
            return self._latest_jpeg, self._frame_seq

    def get_live_status(self) -> Dict[str, Any]:
        with self._frame_cond:
            meta = copy.deepcopy(self._latest_metadata)
            roi = copy.deepcopy(self._latest_roi)
            fps = round(self._measured_fps, 1)

        cg = meta.get("ColourGains")
        colour_gains = (
            [round(float(cg[0]), 3), round(float(cg[1]), 3)]
            if isinstance(cg, (list, tuple)) and len(cg) >= 2
            else None
        )
        return {
            "camera_info": self.camera_info,
            "config": self.config.to_dict(),
            "limits": self.control_limits,
            "awb_modes": list(AWB_MODES),
            "capture_formats": list(CAPTURE_FORMATS),
            "tuning": self.get_tuning_status(),
            "live": {
                "fps": fps,
                "exposure_time": meta.get("ExposureTime"),
                "analogue_gain": round(float(meta["AnalogueGain"]), 2)
                if "AnalogueGain" in meta
                else None,
                "colour_gains": colour_gains,
                "colour_temperature": meta.get("ColourTemperature"),
                "lux": round(float(meta["Lux"]), 1) if "Lux" in meta else None,
                "roi": roi,
            },
        }

    # ------------------------------------------------------------------
    # Photo Capture & File Gallery
    # ------------------------------------------------------------------
    def take_photo(
        self,
        filename: Optional[str] = None,
        fmt: Optional[str] = None,
        use_full_res: Optional[bool] = None,
        save_dng: Optional[bool] = None,
        save_metadata: Optional[bool] = None,
        sensor_data: Optional[Dict[str, Any]] = None,
        trigger_source: str = "manual",
    ) -> Dict[str, Any]:
        """Ambil foto (JPG / PNG / DNG RAW) dengan semua konfigurasi aktif."""
        with self._lock:
            if not self._running:
                raise RuntimeError("Kamera belum dijalankan. Panggil start() terlebih dahulu.")

            cfg = self.config
            target_fmt = (fmt or cfg.capture_format).lower().strip().lstrip(".")
            if target_fmt == "jpeg":
                target_fmt = "jpg"
            if target_fmt not in CAPTURE_FORMATS:
                target_fmt = "jpg"

            full_res = cfg.still_use_full_sensor if use_full_res is None else bool(use_full_res)
            want_dng = (
                (target_fmt == "dng")
                or (cfg.save_dng_with_photo if save_dng is None else bool(save_dng))
            )
            want_meta = cfg.save_metadata_json if save_metadata is None else bool(save_metadata)

            out_dir = Path(cfg.output_dir)
            out_dir.mkdir(parents=True, exist_ok=True)

            now_dt = datetime.now()
            iso_ts = now_dt.isoformat(timespec="milliseconds")
            ts = now_dt.strftime("%Y%m%d_%H%M%S_%f")[:-3]
            if filename:
                safe_stem = _sanitize_stem(filename) or f"{cfg.filename_prefix}_{ts}"
            else:
                safe_stem = f"{cfg.filename_prefix}_{ts}"

            saved_files: List[str] = []
            primary_path = out_dir / f"{safe_stem}.{target_fmt}"
            if primary_path.exists():
                safe_stem = f"{safe_stem}_{ts}"
                primary_path = out_dir / f"{safe_stem}.{target_fmt}"
            shot_meta: Dict[str, Any] = {}
            captured_size: List[int] = list(cfg.preview_size)

            if self.mock:
                target_size = (
                    self.camera_info["sensor_resolution"]
                    if full_res
                    else cfg.preview_size
                )
                captured_size = [int(target_size[0]), int(target_size[1])]
                frame_bgr, shot_meta = self._generate_mock_frame(
                    captured_size[0], captured_size[1]
                )
                if target_fmt == "dng":
                    # Mode mock tidak punya Bayer raw nyata -> simpan PNG sebagai pengganti
                    fallback_path = out_dir / f"{safe_stem}_mock.png"
                    save_bgr_image(frame_bgr, fallback_path, jpeg_quality=cfg.jpeg_quality)
                    primary_path = fallback_path
                    saved_files.append(fallback_path.name)
                else:
                    save_bgr_image(frame_bgr, primary_path, jpeg_quality=cfg.jpeg_quality)
                    saved_files.append(primary_path.name)
            else:
                self._picam2.options["quality"] = cfg.jpeg_quality
                need_mode_switch = full_res or want_dng or (
                    list(cfg.still_size) != list(cfg.preview_size)
                )

                if need_mode_switch:
                    still_w, still_h = (
                        self.camera_info["sensor_resolution"]
                        if full_res
                        else cfg.still_size
                    )
                    captured_size = [int(still_w), int(still_h)]
                    still_kwargs: Dict[str, Any] = {
                        "main": {"format": "RGB888", "size": (int(still_w), int(still_h))},
                        "transform": self._build_transform(),
                        "controls": self._build_controls_dict(for_full_still=True),
                    }
                    if want_dng:
                        still_kwargs["raw"] = {}

                    still_cfg = self._picam2.create_still_configuration(**still_kwargs)
                    request = self._picam2.switch_mode_and_capture_request(still_cfg)
                    try:
                        shot_meta = request.get_metadata()
                        if target_fmt == "dng":
                            request.save_dng(str(primary_path))
                            saved_files.append(primary_path.name)
                        else:
                            request.save("main", str(primary_path))
                            saved_files.append(primary_path.name)
                            if want_dng:
                                dng_path = out_dir / f"{safe_stem}.dng"
                                request.save_dng(str(dng_path))
                                saved_files.append(dng_path.name)
                    finally:
                        request.release()

                    # Terapkan ulang live controls setelah kembali ke mode preview
                    self._apply_live_controls_locked()
                else:
                    captured_size = list(cfg.preview_size)
                    request = self._picam2.capture_request()
                    try:
                        shot_meta = request.get_metadata()
                        request.save("main", str(primary_path))
                        saved_files.append(primary_path.name)
                    finally:
                        request.release()

            meta_file_name: Optional[str] = None
            entry_id = (
                str(sensor_data.get("id"))
                if isinstance(sensor_data, dict) and sensor_data.get("id") is not None
                else None
            )
            if want_meta:
                meta_path = out_dir / f"{safe_stem}.json"
                meta_payload: Dict[str, Any] = {
                    "timestamp": iso_ts,
                    "trigger_source": trigger_source,
                    "files": saved_files,
                    "resolution": captured_size,
                    "camera_info": self.camera_info,
                    "config": cfg.to_dict(),
                    "frame_metadata": {
                        k: (list(v) if isinstance(v, tuple) else v)
                        for k, v in shot_meta.items()
                        if isinstance(v, (int, float, str, bool, list, tuple))
                    },
                }
                if sensor_data is not None:
                    meta_payload["sensor_data"] = sensor_data
                with meta_path.open("w", encoding="utf-8") as fh:
                    json.dump(meta_payload, fh, indent=2)
                    fh.write("\n")
                meta_file_name = meta_path.name

            if cfg.save_capture_csv:
                self._append_capture_csv(
                    out_dir=out_dir,
                    iso_ts=iso_ts,
                    trigger_source=trigger_source,
                    entry_id=entry_id,
                    filename=primary_path.name,
                    metadata_file=meta_file_name,
                    resolution=captured_size,
                    sensor_data=sensor_data,
                )

            file_size = primary_path.stat().st_size if primary_path.exists() else 0
            result: Dict[str, Any] = {
                "filename": primary_path.name,
                "path": str(primary_path.resolve()),
                "files": saved_files,
                "metadata_file": meta_file_name,
                "resolution": captured_size,
                "size_bytes": file_size,
                "timestamp": ts,
                "iso_timestamp": iso_ts,
                "trigger_source": trigger_source,
            }
            if entry_id is not None:
                result["entry_id"] = entry_id
            if sensor_data is not None:
                result["sensor_data"] = sensor_data
            return result

    def _append_capture_csv(
        self,
        out_dir: Path,
        iso_ts: str,
        trigger_source: str,
        entry_id: Optional[str],
        filename: str,
        metadata_file: Optional[str],
        resolution: List[int],
        sensor_data: Optional[Dict[str, Any]],
    ) -> None:
        """Catat pasangan foto + data sensor ESP32 ke captures/capture_log.csv."""
        csv_path = out_dir / "capture_log.csv"
        write_header = not csv_path.exists() or csv_path.stat().st_size == 0
        sd = sensor_data if isinstance(sensor_data, dict) else {}

        def _val(key: str) -> Any:
            v = sd.get(key)
            return "" if v is None else v

        row = {
            "timestamp": iso_ts,
            "trigger_source": trigger_source,
            "entry_id": entry_id or "",
            "filename": filename,
            "metadata_file": metadata_file or "",
            "resolution": f"{resolution[0]}x{resolution[1]}",
            "pH": _val("pH"),
            "status": _val("status"),
            "cand": _val("cand"),
            "conf": _val("conf"),
            "L": _val("L"),
            "C": _val("C"),
            "h": _val("h"),
            "R": _val("R"),
            "G": _val("G"),
            "B": _val("B"),
            "rawR": _val("rawR"),
            "rawG": _val("rawG"),
            "rawB": _val("rawB"),
            "rawC": _val("rawC"),
            "temp_c": _val("temp_c"),
            "rh_pct": _val("rh_pct"),
            "pressure_hpa": _val("pressure_hpa"),
            "saturated": _val("saturated"),
        }
        try:
            with csv_path.open("a", encoding="utf-8", newline="") as fh:
                writer = csv.DictWriter(fh, fieldnames=CAPTURE_CSV_COLUMNS)
                if write_header:
                    writer.writeheader()
                writer.writerow(row)
        except OSError:
            pass

    def has_capture_csv(self) -> bool:
        return (Path(self.config.output_dir) / "capture_log.csv").is_file()

    def list_captures(self, limit: int = 30) -> List[Dict[str, Any]]:
        """Daftar file foto terbaru di folder output_dir."""
        out_dir = Path(self.config.output_dir)
        if not out_dir.exists():
            return []
        exts = {".jpg", ".jpeg", ".png", ".dng"}
        items = [p for p in out_dir.iterdir() if p.is_file() and p.suffix.lower() in exts]
        items.sort(key=lambda p: p.stat().st_mtime, reverse=True)

        result: List[Dict[str, Any]] = []
        for p in items[:limit]:
            st = p.stat()
            meta_path = p.with_suffix(".json")
            sensor_summary: Optional[Dict[str, Any]] = None
            trigger_source: Optional[str] = None
            if meta_path.exists():
                try:
                    with meta_path.open("r", encoding="utf-8") as fh:
                        meta_doc = json.load(fh)
                    trigger_source = meta_doc.get("trigger_source")
                    sd = meta_doc.get("sensor_data")
                    if isinstance(sd, dict):
                        sensor_summary = {
                            "id": sd.get("id"),
                            "pH": sd.get("pH"),
                            "status": sd.get("status"),
                        }
                except Exception:
                    pass
            result.append(
                {
                    "filename": p.name,
                    "ext": p.suffix.lower().lstrip("."),
                    "size_bytes": st.st_size,
                    "modified": datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M:%S"),
                    "has_metadata": meta_path.exists(),
                    "metadata_file": meta_path.name if meta_path.exists() else None,
                    "trigger_source": trigger_source,
                    "sensor_summary": sensor_summary,
                }
            )
        return result

    def resolve_capture_path(self, filename: str) -> Optional[Path]:
        """Validasi nama file agar aman dari path traversal."""
        if not filename or Path(filename).name != filename:
            return None
        candidate = (Path(self.config.output_dir) / filename).resolve()
        root = Path(self.config.output_dir).resolve()
        if candidate.parent != root or not candidate.is_file():
            return None
        return candidate

    def delete_capture(self, filename: str) -> bool:
        target = self.resolve_capture_path(filename)
        if target is None:
            return False
        target.unlink(missing_ok=True)
        meta_path = target.with_suffix(".json")
        if meta_path.is_file():
            meta_path.unlink(missing_ok=True)
        return True
