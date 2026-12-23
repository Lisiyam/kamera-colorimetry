"""Kalibrasi Lens Shading (ALSC) untuk Kamera CSI Raspberry Pi 5 (PiSP) & Pi 4 (VC4).

Mengatasi masalah umum modul kamera wide-angle / pihak ketiga (seperti HBV OV5647
atau IMX219) di Raspberry Pi: bagian tengah tampak hijau/cyan sedangkan tepi/pinggiran
tampak pink/magenta akibat ketidaksesuaian tabel `rpi.alsc` bawaan lensa resmi Pi.

Modul ini menghitung tabel `calibrations_Cr` (G/R), `calibrations_Cb` (G/B), dan
`luminance_lut` langsung dari frame RAW Bayer (referensi kertas putih merata),
mengikuti rumus resmi libcamera Camera Tuning Tool (`ctt_alsc.py`) dengan:
- Deteksi otomatis arsitektur ISP (`pisp` 32x32 di Pi 5 vs `vc4` 16x12 di Pi 4)
- Proteksi otomatis terhadap sudut gelap / mechanical vignetting (inpainting tetangga)
- Filter median 3x3 + penghalusan ringan agar tahan debu / tekstur kertas
- Opsi mode statis (`n_iter: 0`) yang ideal untuk kolorimetri agar warna membran tidak
  bergeser oleh algoritma ALSC adaptif saat pengukuran berlangsung.
"""

from __future__ import annotations

import copy
import json
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np

DEFAULT_CUSTOM_TUNING_NAME = "camera_tuning_custom.json"
DEFAULT_TUNING_META_SUFFIX = ".meta.json"

SYSTEM_TUNING_DIRS = (
    Path("/usr/share/libcamera/ipa/rpi/pisp"),
    Path("/usr/share/libcamera/ipa/rpi/vc4"),
    Path("/usr/local/share/libcamera/ipa/rpi/pisp"),
    Path("/usr/local/share/libcamera/ipa/rpi/vc4"),
)

KNOWN_GRID_SIZES: Dict[int, Tuple[int, int]] = {
    1024: (32, 32),  # Raspberry Pi 5 (PiSP)
    192: (16, 12),   # Raspberry Pi 4 dan sebelumnya (VC4)
}


def tuning_meta_path(tuning_path: Path | str) -> Path:
    """Path file metadata sidecar untuk tuning file kustom."""
    p = Path(tuning_path)
    if p.suffix.lower() == ".json":
        return p.with_name(f"{p.stem}{DEFAULT_TUNING_META_SUFFIX}")
    return p.with_name(f"{p.name}{DEFAULT_TUNING_META_SUFFIX}")


def load_tuning_meta(tuning_path: Path | str) -> Optional[Dict[str, Any]]:
    """Muat metadata sidecar kalibrasi (jika ada)."""
    mp = tuning_meta_path(tuning_path)
    if not mp.is_file():
        return None
    try:
        with mp.open("r", encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def detect_rpi_target() -> str:
    """Deteksi apakah board berjalan pada Raspberry Pi 5 (pisp) atau Pi <=4 (vc4)."""
    model_file = Path("/proc/device-tree/model")
    if model_file.is_file():
        try:
            txt = model_file.read_bytes().replace(b"\x00", b"").decode("utf-8", errors="ignore")
            if "Raspberry Pi 5" in txt or "Compute Module 5" in txt:
                return "pisp"
            if "Raspberry Pi" in txt:
                return "vc4"
        except Exception:
            pass
    if Path("/usr/share/libcamera/ipa/rpi/pisp").is_dir():
        return "pisp"
    return "vc4"


def find_algo_block(tuning: Dict[str, Any], algo_name: str) -> Optional[Dict[str, Any]]:
    """Cari blok algoritma di tuning JSON versi 2.0 (`algorithms` list) maupun versi 1.0."""
    algos = tuning.get("algorithms")
    if isinstance(algos, list):
        for entry in algos:
            if isinstance(entry, dict) and algo_name in entry:
                val = entry[algo_name]
                if isinstance(val, dict):
                    return val
    if algo_name in tuning and isinstance(tuning[algo_name], dict):
        return tuning[algo_name]
    return None


def ensure_algo_block(tuning: Dict[str, Any], algo_name: str) -> Dict[str, Any]:
    """Pastikan blok algoritma ada di dalam dict tuning dan kembalikan referensinya."""
    found = find_algo_block(tuning, algo_name)
    if found is not None:
        return found
    block: Dict[str, Any] = {}
    algos = tuning.get("algorithms")
    if isinstance(algos, list):
        algos.append({algo_name: block})
    else:
        tuning[algo_name] = block
    return block


def find_base_tuning_file(model: str, preferred_target: Optional[str] = None) -> Optional[Path]:
    """Cari file tuning bawaan libcamera untuk sensor tertentu (mis. ov5647, imx219)."""
    clean_model = str(model or "").strip().lower()
    if not clean_model or clean_model == "unknown":
        return None

    target = preferred_target or detect_rpi_target()
    ordered_dirs: List[Path] = []
    for d in SYSTEM_TUNING_DIRS:
        if target in str(d):
            ordered_dirs.append(d)
    for d in SYSTEM_TUNING_DIRS:
        if d not in ordered_dirs:
            ordered_dirs.append(d)

    candidates = [f"{clean_model}.json"]
    if "_" in clean_model:
        candidates.append(f"{clean_model.split('_')[0]}.json")

    for directory in ordered_dirs:
        if not directory.is_dir():
            continue
        for fname in candidates:
            p = directory / fname
            if p.is_file():
                return p
    return None


def load_base_tuning(
    model: str,
    preferred_target: Optional[str] = None,
) -> Tuple[Dict[str, Any], Optional[Path]]:
    """Muat file tuning bawaan sensor (via path sistem atau Picamera2.load_tuning_file)."""
    path = find_base_tuning_file(model, preferred_target=preferred_target)
    if path is not None:
        with path.open("r", encoding="utf-8") as fh:
            return json.load(fh), path

    # Fallback via Picamera2 helper jika berada di lokasi non-standar
    try:
        from picamera2 import Picamera2  # type: ignore

        clean_model = str(model or "").strip().lower()
        if clean_model:
            loaded = Picamera2.load_tuning_file(f"{clean_model}.json")
            if isinstance(loaded, dict):
                return loaded, None
    except Exception:
        pass

    raise FileNotFoundError(
        f"File tuning bawaan untuk sensor '{model}' tidak ditemukan di "
        "/usr/share/libcamera/ipa/rpi/pisp/ maupun /vc4/."
    )


def create_mock_base_tuning(model: str = "ov5647", target: str = "pisp") -> Dict[str, Any]:
    """Buat template tuning JSON valid (untuk simulasi/pengujian --mock di luar Pi)."""
    grid_w, grid_h = (32, 32) if target == "pisp" else (16, 12)
    unity = [1.0] * (grid_w * grid_h)
    return {
        "version": 2.0,
        "target": target,
        "algorithms": [
            {"rpi.black_level": {"black_level": 4096}},
            {
                "rpi.alsc": {
                    "omega": 1.3,
                    "n_iter": 100,
                    "luminance_strength": 0.8,
                    "luminance_lut": list(unity),
                    "calibrations_Cr": [{"ct": 4500, "table": list(unity)}],
                    "calibrations_Cb": [{"ct": 4500, "table": list(unity)}],
                }
            },
            {"rpi.awb": {"bayes": 1}},
        ],
    }


def detect_alsc_grid_size(tuning: Dict[str, Any]) -> Tuple[int, int]:
    """Tentukan ukuran grid ALSC (kolom, baris) sesuai file tuning target.

    Raspberry Pi 5 (PiSP) menggunakan 32x32 (1024 sel); Pi 4/VC4 menggunakan 16x12 (192 sel).
    """
    alsc = find_algo_block(tuning, "rpi.alsc")
    if alsc is not None:
        for key in ("calibrations_Cr", "calibrations_Cb"):
            entries = alsc.get(key)
            if isinstance(entries, list) and entries:
                tbl = entries[0].get("table") if isinstance(entries[0], dict) else None
                if isinstance(tbl, list) and len(tbl) in KNOWN_GRID_SIZES:
                    return KNOWN_GRID_SIZES[len(tbl)]
        lum = alsc.get("luminance_lut")
        if isinstance(lum, list) and len(lum) in KNOWN_GRID_SIZES:
            return KNOWN_GRID_SIZES[len(lum)]

    target = str(tuning.get("target", "")).lower().strip()
    if target == "pisp":
        return (32, 32)
    if target == "vc4":
        return (16, 12)
    return (32, 32) if detect_rpi_target() == "pisp" else (16, 12)


def get_base_black_level(tuning: Optional[Dict[str, Any]], default: float = 4096.0) -> float:
    """Baca black_level 16-bit dari blok rpi.black_level pada tuning file."""
    if not tuning:
        return default
    bl = find_algo_block(tuning, "rpi.black_level")
    if isinstance(bl, dict) and "black_level" in bl:
        try:
            return float(bl["black_level"])
        except (TypeError, ValueError):
            pass
    return default


def parse_bayer_order(bayer_format: str) -> str:
    """Ambil urutan CFA 4-huruf (RGGB / GRBG / GBRG / BGGR) dari string format libcamera."""
    s = str(bayer_format or "").upper().strip()
    if s.startswith("S"):
        s = s[1:]
    for order in ("RGGB", "GRBG", "GBRG", "BGGR"):
        if s.startswith(order) or order in s:
            return order
    return "RGGB"


def _unpack_csi2p_10bit(raw_bytes: np.ndarray, width: int, height: int) -> np.ndarray:
    """Unpack buffer MIPI CSI-2 10-bit packed (5 byte = 4 piksel) ke uint16 (0..1023)."""
    h = min(height, raw_bytes.shape[0])
    groups = width // 4
    packed = raw_bytes[:h, : groups * 5].reshape(h, groups, 5).astype(np.uint16)
    p0 = (packed[:, :, 0] << 2) | ((packed[:, :, 4] >> 0) & 0x03)
    p1 = (packed[:, :, 1] << 2) | ((packed[:, :, 4] >> 2) & 0x03)
    p2 = (packed[:, :, 2] << 2) | ((packed[:, :, 4] >> 4) & 0x03)
    p3 = (packed[:, :, 3] << 2) | ((packed[:, :, 4] >> 6) & 0x03)
    out = np.empty((h, groups * 4), dtype=np.uint16)
    out[:, 0::4] = p0
    out[:, 1::4] = p1
    out[:, 2::4] = p2
    out[:, 3::4] = p3
    return out


def _unpack_csi2p_12bit(raw_bytes: np.ndarray, width: int, height: int) -> np.ndarray:
    """Unpack buffer MIPI CSI-2 12-bit packed (3 byte = 2 piksel) ke uint16 (0..4095)."""
    h = min(height, raw_bytes.shape[0])
    groups = width // 2
    packed = raw_bytes[:h, : groups * 3].reshape(h, groups, 3).astype(np.uint16)
    p0 = (packed[:, :, 0] << 4) | (packed[:, :, 2] & 0x0F)
    p1 = (packed[:, :, 1] << 4) | ((packed[:, :, 2] >> 4) & 0x0F)
    out = np.empty((h, groups * 2), dtype=np.uint16)
    out[:, 0::2] = p0
    out[:, 1::2] = p1
    return out


def unpack_raw_bayer_to_16bit(
    raw_array: np.ndarray,
    bayer_format: str,
    width: int,
    height: int,
    bit_depth: int = 10,
) -> np.ndarray:
    """Konversi buffer RAW Picamera2 menjadi array float64 2D (H, W) skala 16-bit (0..65535).

    Menangani:
    - Unpacked 16-bit Pi 5 (left-shifted 0..65535, dikembalikan sebagai uint8 atau uint16)
    - Unpacked 16-bit Pi 4 (right-aligned 0..1023 atau 0..4095)
    - Horizontal stride padding
    - Fallback MIPI CSI-2 packed (CSI2P 10-bit / 12-bit)
    """
    fmt_upper = str(bayer_format or "").upper()
    arr = np.asarray(raw_array)

    if arr.dtype == np.uint16:
        raw16 = arr
    elif arr.dtype == np.uint8:
        if "CSI2P" in fmt_upper and arr.shape[1] < width * 2:
            if bit_depth == 12:
                raw16 = _unpack_csi2p_12bit(arr, width, height)
            else:
                raw16 = _unpack_csi2p_10bit(arr, width, height)
        elif arr.shape[1] >= width * 2:
            even_cols = arr.shape[1] - (arr.shape[1] % 2)
            raw16 = np.ascontiguousarray(arr[:, :even_cols]).view(np.uint16)
        else:
            # Coba deteksi otomatis jika ukuran kolom pas dengan 10-bit CSI2P (5/4 * width)
            if arr.shape[1] >= (width // 4) * 5 and bit_depth == 10:
                raw16 = _unpack_csi2p_10bit(arr, width, height)
            elif arr.shape[1] >= (width // 2) * 3 and bit_depth == 12:
                raw16 = _unpack_csi2p_12bit(arr, width, height)
            else:
                raise ValueError(
                    f"Ukuran buffer RAW ({arr.shape}, dtype={arr.dtype}) tidak cocok "
                    f"untuk resolusi {width}x{height} format '{bayer_format}'."
                )
    else:
        raw16 = arr.astype(np.float64)

    h = min(int(height), raw16.shape[0])
    w = min(int(width), raw16.shape[1])
    h -= h % 2
    w -= w % 2
    raw_cropped = raw16[:h, :w].astype(np.float64)

    # Pastikan skala selalu 16-bit penuh (0..65535) agar cocok dengan SensorBlackLevels
    if 8 <= bit_depth < 16:
        max_native = float((1 << bit_depth) - 1)
        p995 = float(np.percentile(raw_cropped, 99.5))
        if p995 <= max_native + 0.5:
            raw_cropped *= float(1 << (16 - bit_depth))

    return raw_cropped


def extract_bayer_channels(
    raw_16bit: np.ndarray,
    bayer_format: str,
    black_levels: Optional[Sequence[float]] = None,
    default_black_level: float = 4096.0,
) -> Tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Pisahkan frame Bayer 2D menjadi 4 kanal (R, Gr, Gb, B) bebas black level."""
    order = parse_bayer_order(bayer_format)
    h = raw_16bit.shape[0] - (raw_16bit.shape[0] % 2)
    w = raw_16bit.shape[1] - (raw_16bit.shape[1] % 2)
    raw = raw_16bit[:h, :w]

    p00 = raw[0::2, 0::2]
    p01 = raw[0::2, 1::2]
    p10 = raw[1::2, 0::2]
    p11 = raw[1::2, 1::2]

    if order == "RGGB":
        r, gr, gb, b = p00, p01, p10, p11
    elif order == "GRBG":
        gr, r, b, gb = p00, p01, p10, p11
    elif order == "GBRG":
        gb, b, r, gr = p00, p01, p10, p11
    else:  # BGGR
        b, gb, gr, r = p00, p01, p10, p11

    if black_levels and len(black_levels) >= 4:
        bl_r, bl_gr, bl_gb, bl_b = [float(v) for v in black_levels[:4]]
    elif black_levels and len(black_levels) >= 1:
        bl_r = bl_gr = bl_gb = bl_b = float(black_levels[0])
    else:
        bl_r = bl_gr = bl_gb = bl_b = float(default_black_level)

    r_lin = np.maximum(r - bl_r, 1.0)
    gr_lin = np.maximum(gr - bl_gr, 1.0)
    gb_lin = np.maximum(gb - bl_gb, 1.0)
    b_lin = np.maximum(b - bl_b, 1.0)
    return r_lin, gr_lin, gb_lin, b_lin


def _pad_linear_1(grid: np.ndarray) -> np.ndarray:
    """Pad 1 sel di tiap sisi dengan ekstrapolasi linear agar gradien tepi lensa tidak terbias."""
    h, w = grid.shape
    padded = np.empty((h + 2, w + 2), dtype=grid.dtype)
    padded[1:-1, 1:-1] = grid
    if h >= 2:
        padded[0, 1:-1] = 2.0 * grid[0, :] - grid[1, :]
        padded[-1, 1:-1] = 2.0 * grid[-1, :] - grid[-2, :]
    else:
        padded[0, 1:-1] = grid[0, :]
        padded[-1, 1:-1] = grid[-1, :]
    if w >= 2:
        padded[:, 0] = 2.0 * padded[:, 1] - padded[:, 2]
        padded[:, -1] = 2.0 * padded[:, -2] - padded[:, -3]
    else:
        padded[:, 0] = padded[:, 1]
        padded[:, -1] = padded[:, -2]
    return padded


def _median_filter_3x3(grid: np.ndarray) -> np.ndarray:
    """Filter median 3x3 pure-NumPy dengan ekstrapolasi tepi bebas bias."""
    padded = _pad_linear_1(grid)
    h, w = grid.shape
    stack = np.empty((9, h, w), dtype=grid.dtype)
    idx = 0
    for dy in range(3):
        for dx in range(3):
            stack[idx] = padded[dy : dy + h, dx : dx + w]
            idx += 1
    return np.median(stack, axis=0)


def _smooth_binomial_3x3(grid: np.ndarray) -> np.ndarray:
    """Penghalusan ringan kernel [1, 2, 1] x [1, 2, 1] / 16 tanpa bias gradien tepi."""
    padded = _pad_linear_1(grid)
    # Separable horizontal lalu vertikal
    horiz = 0.25 * padded[:, :-2] + 0.5 * padded[:, 1:-1] + 0.25 * padded[:, 2:]
    out = 0.25 * horiz[:-2, :] + 0.5 * horiz[1:-1, :] + 0.25 * horiz[2:, :]
    return out


def _inpaint_invalid_cells(grid: np.ndarray, invalid_mask: np.ndarray) -> np.ndarray:
    """Isi sel sudut gelap / shadow dari rata-rata tetangga valid terdekat secara iteratif."""
    if not np.any(invalid_mask) or np.all(invalid_mask):
        return grid.copy()

    out = grid.copy()
    valid = ~invalid_mask
    h, w = out.shape
    max_iters = h + w + 4

    for _ in range(max_iters):
        if np.all(valid):
            break
        padded_val = np.pad(out, ((1, 1), (1, 1)), mode="edge")
        padded_ok = np.pad(valid.astype(np.float64), ((1, 1), (1, 1)), mode="constant", constant_values=0.0)

        acc = np.zeros_like(out)
        cnt = np.zeros_like(out)
        for dy in (-1, 0, 1):
            for dx in (-1, 0, 1):
                if dy == 0 and dx == 0:
                    continue
                weight = 1.0 if (dy == 0 or dx == 0) else 0.7
                ys = slice(1 + dy, 1 + dy + h)
                xs = slice(1 + dx, 1 + dx + w)
                m = padded_ok[ys, xs] * weight
                acc += padded_val[ys, xs] * m
                cnt += m

        fillable = (~valid) & (cnt > 0.0)
        if not np.any(fillable):
            break
        out[fillable] = acc[fillable] / cnt[fillable]
        valid[fillable] = True

    return out


def _grid_cell_robust_mean(plane: np.ndarray, grid_w: int, grid_h: int) -> np.ndarray:
    """Hitung rata-rata tangguh (trimmed 10%-90%) tiap sel pada grid (grid_h, grid_w)."""
    h, w = plane.shape
    ys = np.linspace(0, h, grid_h + 1, dtype=int)
    xs = np.linspace(0, w, grid_w + 1, dtype=int)
    out = np.empty((grid_h, grid_w), dtype=np.float64)

    for iy in range(grid_h):
        y0, y1 = int(ys[iy]), max(int(ys[iy]) + 1, int(ys[iy + 1]))
        for ix in range(grid_w):
            x0, x1 = int(xs[ix]), max(int(xs[ix]) + 1, int(xs[ix + 1]))
            patch = plane[y0:y1, x0:x1]
            # Trimmed mean membuang bintik debu / hot pixel kecil di kertas putih
            lo, hi = np.percentile(patch, (10.0, 90.0))
            inliers = patch[(patch >= lo) & (patch <= hi)]
            out[iy, ix] = float(inliers.mean()) if inliers.size > 0 else float(patch.mean())
    return out


def compute_alsc_tables(
    r_lin: np.ndarray,
    gr_lin: np.ndarray,
    gb_lin: np.ndarray,
    b_lin: np.ndarray,
    grid_w: int = 32,
    grid_h: int = 32,
    max_lum_gain: float = 3.5,
    shadow_threshold_ratio: float = 0.14,
    smooth: bool = True,
) -> Dict[str, Any]:
    """Hitung tabel `calibrations_Cr`, `calibrations_Cb`, dan `luminance_lut` dari Bayer linear.

    Mengikuti definisi resmi Raspberry Pi libcamera (`ctt_alsc.py` & `alsc.cpp`):
    - `Cr[y, x] = G[y, x] / R[y, x]`
    - `Cb[y, x] = G[y, x] / B[y, x]`
    - `luminance_lut[y, x] = (1 / G[y, x]) / min(1 / G)` (minimum = 1.0 di area paling terang)
    """
    g_lin = 0.5 * (gr_lin + gb_lin)

    r_grid = _grid_cell_robust_mean(r_lin, grid_w, grid_h)
    g_grid = _grid_cell_robust_mean(g_lin, grid_w, grid_h)
    b_grid = _grid_cell_robust_mean(b_lin, grid_w, grid_h)

    peak_g = float(np.percentile(g_grid, 95.0))
    if peak_g < 100.0:
        raise ValueError(
            "Frame kalibrasi terlalu gelap (sinyal hijau rata-rata sangat rendah). "
            "Pastikan LED/lampu menyala dan kertas putih terlihat jelas oleh kamera."
        )

    # Deteksi sel bayangan sudut (mechanical vignetting / pinggir casing)
    shadow_floor = max(50.0, peak_g * shadow_threshold_ratio)
    shadow_mask = (g_grid < shadow_floor) | (r_grid < shadow_floor * 0.25) | (b_grid < shadow_floor * 0.25)
    shadow_cells = int(np.sum(shadow_mask))
    total_cells = grid_w * grid_h

    if shadow_cells > int(total_cells * 0.55):
        raise ValueError(
            "Lebih dari 55% frame terlalu gelap atau terhalang bayangan. "
            "Posisikan kertas putih merata memenuhi pandangan kamera."
        )

    safe_r = np.maximum(r_grid, 1.0)
    safe_g = np.maximum(g_grid, 1.0)
    safe_b = np.maximum(b_grid, 1.0)

    cr_raw = safe_g / safe_r
    cb_raw = safe_g / safe_b

    # Perbaiki sudut shadow agar rasio warna tidak meledak akibat noise gelap
    cr_filled = _inpaint_invalid_cells(cr_raw, shadow_mask)
    cb_filled = _inpaint_invalid_cells(cb_raw, shadow_mask)

    # Luminance gain (1 / G), lindungi sudut bayangan gelap agar noise tidak diperbesar berlebihan
    g_for_lum = _inpaint_invalid_cells(g_grid, shadow_mask)
    cg_raw = 1.0 / np.maximum(g_for_lum, peak_g / max_lum_gain)

    # Filter median 3x3 seperti ctt_alsc.py + penghalusan optik ringan
    cr = _median_filter_3x3(cr_filled)
    cb = _median_filter_3x3(cb_filled)
    cg = _median_filter_3x3(cg_raw)
    if smooth:
        cr = _smooth_binomial_3x3(cr)
        cb = _smooth_binomial_3x3(cb)
        cg = _smooth_binomial_3x3(cg)

    # Normalisasi luminance_lut agar nilai minimum = 1.0 (sesuai alsc.cpp & ctt_alsc.py)
    cg_min = float(np.min(cg))
    if cg_min > 0:
        cg = cg / cg_min
    cg = np.clip(cg, 1.0, float(max_lum_gain))

    # Clamp aman rasio warna terhadap outlier ekstrim
    cr = np.clip(cr, 0.25, 8.0)
    cb = np.clip(cb, 0.25, 8.0)

    # Hitung metrik diagnostik (tengah vs tepi sebelum & prediksi sesudah ALSC)
    valid_mask = ~shadow_mask
    cy0, cy1 = grid_h // 3, grid_h - (grid_h // 3)
    cx0, cx1 = grid_w // 3, grid_w - (grid_w // 3)
    center_mask = np.zeros_like(valid_mask)
    center_mask[cy0:cy1, cx0:cx1] = True
    center_valid = center_mask & valid_mask

    border_band = max(1, min(grid_w, grid_h) // 6)
    edge_mask = np.ones_like(valid_mask)
    edge_mask[border_band:-border_band, border_band:-border_band] = False
    edge_valid = edge_mask & valid_mask
    if not np.any(edge_valid):
        edge_valid = valid_mask & (~center_mask)

    rg_before = r_grid / safe_g
    bg_before = b_grid / safe_g
    center_rg = float(np.mean(rg_before[center_valid])) if np.any(center_valid) else float(np.mean(rg_before))
    edge_rg = float(np.mean(rg_before[edge_valid])) if np.any(edge_valid) else center_rg
    center_bg = float(np.mean(bg_before[center_valid])) if np.any(center_valid) else float(np.mean(bg_before))
    edge_bg = float(np.mean(bg_before[edge_valid])) if np.any(edge_valid) else center_bg

    # Simulasi hasil koreksi pada sel valid (R_corr = R * Cr * cg, G_corr = G * cg, B_corr = B * Cb * cg)
    rg_after = (r_grid * cr) / safe_g
    bg_after = (b_grid * cb) / safe_g
    center_rg_after = float(np.mean(rg_after[center_valid])) if np.any(center_valid) else 1.0
    edge_rg_after = float(np.mean(rg_after[edge_valid])) if np.any(edge_valid) else 1.0
    center_bg_after = float(np.mean(bg_after[center_valid])) if np.any(center_valid) else 1.0
    edge_bg_after = float(np.mean(bg_after[edge_valid])) if np.any(edge_valid) else 1.0

    rg_shift_before_pct = ((edge_rg / max(center_rg, 1e-6)) - 1.0) * 100.0
    bg_shift_before_pct = ((edge_bg / max(center_bg, 1e-6)) - 1.0) * 100.0
    rg_shift_after_pct = ((edge_rg_after / max(center_rg_after, 1e-6)) - 1.0) * 100.0
    bg_shift_after_pct = ((edge_bg_after / max(center_bg_after, 1e-6)) - 1.0) * 100.0

    # Evaluasi tingkat kecerahan & saturasi sensor (skala 16-bit 65535)
    raw_peak_pct = (peak_g / 65535.0) * 100.0
    clipped_pct = float(
        np.mean((r_lin >= 61000.0) | (g_lin >= 61000.0) | (b_lin >= 61000.0)) * 100.0
    )

    return {
        "grid_size": [int(grid_w), int(grid_h)],
        "cr_table": [round(float(v), 3) for v in cr.flatten()],
        "cb_table": [round(float(v), 3) for v in cb.flatten()],
        "luminance_lut": [round(float(v), 3) for v in cg.flatten()],
        "raw_metrics": {
            "peak_level_pct": round(raw_peak_pct, 1),
            "clipped_pct": round(clipped_pct, 2),
            "shadow_cells": shadow_cells,
            "total_cells": total_cells,
            "center_rg_ratio": round(center_rg, 4),
            "edge_rg_ratio": round(edge_rg, 4),
            "rg_edge_shift_before_pct": round(rg_shift_before_pct, 2),
            "bg_edge_shift_before_pct": round(bg_shift_before_pct, 2),
            "rg_edge_shift_predicted_after_pct": round(rg_shift_after_pct, 2),
            "bg_edge_shift_predicted_after_pct": round(bg_shift_after_pct, 2),
            "cr_min_max": [round(float(np.min(cr)), 3), round(float(np.max(cr)), 3)],
            "cb_min_max": [round(float(np.min(cb)), 3), round(float(np.max(cb)), 3)],
            "lum_min_max": [round(float(np.min(cg)), 3), round(float(np.max(cg)), 3)],
        },
    }


def build_calibrated_tuning(
    base_tuning: Dict[str, Any],
    alsc_result: Dict[str, Any],
    measured_ct: int = 5000,
    luminance_strength: float = 0.85,
    adaptive: bool = False,
) -> Dict[str, Any]:
    """Sisipkan hasil kalibrasi ALSC ke salinan tuning JSON sensor secara standar libcamera."""
    tuning = copy.deepcopy(base_tuning)
    alsc = ensure_algo_block(tuning, "rpi.alsc")

    # PENTING (alsc.cpp): Jika 'corner_strength' masih ada, libcamera akan mengabaikan 'luminance_lut'!
    alsc.pop("corner_strength", None)
    alsc.pop("asymmetry", None)

    ct_mid = int(max(2600, min(7500, int(measured_ct or 5000))))
    ct_points = sorted({2500, ct_mid, 8000})

    cr_table = list(alsc_result["cr_table"])
    cb_table = list(alsc_result["cb_table"])
    lum_table = list(alsc_result["luminance_lut"])

    alsc["omega"] = float(alsc.get("omega", 1.3))
    alsc["n_iter"] = 100 if adaptive else 0
    alsc["luminance_strength"] = round(float(max(0.0, min(1.0, luminance_strength))), 3)
    alsc["luminance_lut"] = lum_table
    alsc["calibrations_Cr"] = [{"ct": ct, "table": list(cr_table)} for ct in ct_points]
    alsc["calibrations_Cb"] = [{"ct": ct, "table": list(cb_table)} for ct in ct_points]
    return tuning


def build_flat_alsc_tuning(base_tuning: Dict[str, Any]) -> Dict[str, Any]:
    """Buat tuning dengan tabel ALSC netral (semua 1.0, n_iter=0) untuk diagnosa optik murni."""
    grid_w, grid_h = detect_alsc_grid_size(base_tuning)
    unity = [1.0] * (grid_w * grid_h)
    return build_calibrated_tuning(
        base_tuning=base_tuning,
        alsc_result={
            "grid_size": [grid_w, grid_h],
            "cr_table": unity,
            "cb_table": unity,
            "luminance_lut": unity,
        },
        measured_ct=5000,
        luminance_strength=0.0,
        adaptive=False,
    )


def save_tuning_and_meta(
    tuning: Dict[str, Any],
    output_path: Path | str,
    meta: Dict[str, Any],
) -> Tuple[Path, Path]:
    """Simpan tuning JSON murni (kompatibel penuh libcamera) + file metadata sidecar."""
    out_p = Path(output_path)
    out_p.parent.mkdir(parents=True, exist_ok=True)
    with out_p.open("w", encoding="utf-8") as fh:
        json.dump(tuning, fh, indent=2)
        fh.write("\n")

    mp = tuning_meta_path(out_p)
    meta_doc = dict(meta)
    meta_doc.setdefault("calibrated_at", datetime.now().isoformat(timespec="seconds"))
    meta_doc["tuning_file"] = out_p.name
    with mp.open("w", encoding="utf-8") as fh:
        json.dump(meta_doc, fh, indent=2)
        fh.write("\n")
    return out_p, mp


def measure_frame_color_uniformity(frame_bgr: np.ndarray) -> Dict[str, Any]:
    """Ukur keseragaman warna (tengah vs tepi/sudut) pada frame BGR hasil ISP.

    Sangat berguna untuk mengecek seberapa parah warna tepi pink/magenta sebelum dan
    sesudah kalibrasi ketika kamera diarahkan ke kertas putih polos.
    """
    if frame_bgr is None or frame_bgr.ndim != 3 or frame_bgr.shape[2] < 3:
        raise ValueError("Frame BGR tidak valid.")

    h, w = frame_bgr.shape[:2]
    arr = frame_bgr[:, :, :3].astype(np.float64)

    # Gunakan patch ukuran ~10% dari frame, sisihkan 7% margin terluar agar sudut casing hitam tidak mengganggu
    ph = max(12, int(h * 0.12))
    pw = max(12, int(w * 0.12))
    my = max(4, int(h * 0.08))
    mx = max(4, int(w * 0.08))
    cy = (h - ph) // 2
    cx = (w - pw) // 2

    regions = {
        "center": (cy, cx),
        "top_left": (my, mx),
        "top_center": (my, cx),
        "top_right": (my, w - mx - pw),
        "mid_left": (cy, mx),
        "mid_right": (cy, w - mx - pw),
        "bottom_left": (h - my - ph, mx),
        "bottom_center": (h - my - ph, cx),
        "bottom_right": (h - my - ph, w - mx - pw),
    }

    zone_stats: Dict[str, Dict[str, Any]] = {}
    for name, (y0, x0) in regions.items():
        y0 = max(0, min(h - ph, y0))
        x0 = max(0, min(w - pw, x0))
        patch = arr[y0 : y0 + ph, x0 : x0 + pw]
        b, g, r = float(patch[:, :, 0].mean()), float(patch[:, :, 1].mean()), float(patch[:, :, 2].mean())
        lum = 0.2126 * r + 0.7152 * g + 0.0722 * b
        zone_stats[name] = {
            "rgb": [round(r, 1), round(g, 1), round(b, 1)],
            "lum": round(lum, 1),
            "rg": round(r / max(g, 1.0), 4),
            "bg": round(b / max(g, 1.0), 4),
            # Indeks pink/magenta = rata-rata (R + B)/2 terhadap G (>1.0 berarti pink/magenta)
            "magenta_idx": round(((r + b) * 0.5) / max(g, 1.0), 4),
        }

    c = zone_stats["center"]
    edge_names = [k for k in regions.keys() if k != "center"]
    # Abaikan zona sudut yang sangat gelap (<25% luminance tengah, mis. terhalang frame/casing)
    valid_edges = [zone_stats[k] for k in edge_names if zone_stats[k]["lum"] >= max(15.0, c["lum"] * 0.25)]
    if not valid_edges:
        valid_edges = [zone_stats[k] for k in edge_names]

    edge_r = float(np.mean([z["rgb"][0] for z in valid_edges]))
    edge_g = float(np.mean([z["rgb"][1] for z in valid_edges]))
    edge_b = float(np.mean([z["rgb"][2] for z in valid_edges]))
    edge_lum = float(np.mean([z["lum"] for z in valid_edges]))
    edge_rg = float(np.mean([z["rg"] for z in valid_edges]))
    edge_bg = float(np.mean([z["bg"] for z in valid_edges]))
    edge_mag = float(np.mean([z["magenta_idx"] for z in valid_edges]))

    rg_shift_pct = ((edge_rg / max(c["rg"], 1e-6)) - 1.0) * 100.0
    bg_shift_pct = ((edge_bg / max(c["bg"], 1e-6)) - 1.0) * 100.0
    pink_shift_pct = ((edge_mag / max(c["magenta_idx"], 1e-6)) - 1.0) * 100.0
    lum_ratio_pct = (edge_lum / max(c["lum"], 1e-6)) * 100.0

    # Max deviasi warna tepi vs tengah dalam skala 0..255 (setelah dinormalisasi brightness)
    max_color_err_pct = max(abs(rg_shift_pct), abs(bg_shift_pct), abs(pink_shift_pct))
    if max_color_err_pct <= 3.0:
        verdict = "SANGAT MERATA (OK)"
    elif max_color_err_pct <= 7.0:
        verdict = "CUKUP MERATA"
    else:
        verdict = "TEPI BERWARNA / PERLU KALIBRASI"

    return {
        "center_rgb": c["rgb"],
        "edge_mean_rgb": [round(edge_r, 1), round(edge_g, 1), round(edge_b, 1)],
        "rg_edge_vs_center_pct": round(rg_shift_pct, 2),
        "bg_edge_vs_center_pct": round(bg_shift_pct, 2),
        "pink_cast_edge_pct": round(pink_shift_pct, 2),
        "edge_brightness_pct": round(lum_ratio_pct, 1),
        "verdict": verdict,
        "zones": zone_stats,
    }


def generate_mock_shaded_bayer(
    width: int = 1280,
    height: int = 960,
    bayer_format: str = "SGBRG10",
    black_level: float = 4096.0,
    with_corner_shadow: bool = True,
) -> Tuple[np.ndarray, Tuple[int, int, int, int]]:
    """Buat frame RAW Bayer 16-bit sintetis dengan efek tengah cyan & tepi pink (untuk --mock)."""
    h = height - (height % 2)
    w = width - (width % 2)
    yy, xx = np.meshgrid(
        np.linspace(-1.0, 1.0, h // 2, dtype=np.float64),
        np.linspace(-1.0, 1.0, w // 2, dtype=np.float64),
        indexing="ij",
    )
    r2 = np.clip(xx * xx + yy * yy, 0.0, 2.0)

    # Simulasi profil optik wide-angle: luminance jatuh ke tepi, sedangkan R & B relatif lebih tinggi di tepi (tepi pink)
    vignette = 1.0 / (1.0 + 0.42 * r2)
    base_g = 36000.0 * vignette
    # Di tengah R lebih rendah (~0.56*G), di tepi R meningkat relatif terhadap G (+26%) -> pink/magenta di pinggir!
    base_r = base_g * (0.56 * (1.0 + 0.28 * r2))
    base_b = base_g * (0.62 * (1.0 + 0.18 * r2))

    if with_corner_shadow:
        # Simulasi sedikit bayangan casing di pojok kanan atas seperti foto pengguna
        corner_shadow = ((xx > 0.86) & (yy < -0.82))
        base_g = np.where(corner_shadow, 1200.0, base_g)
        base_r = np.where(corner_shadow, 800.0, base_r)
        base_b = np.where(corner_shadow, 850.0, base_b)

    rng = np.random.default_rng(42)
    r_plane = np.clip(base_r + black_level + rng.normal(0, 60.0, base_r.shape), 0, 65535)
    gr_plane = np.clip(base_g + black_level + rng.normal(0, 60.0, base_g.shape), 0, 65535)
    gb_plane = np.clip(base_g + black_level + rng.normal(0, 60.0, base_g.shape), 0, 65535)
    b_plane = np.clip(base_b + black_level + rng.normal(0, 60.0, base_b.shape), 0, 65535)

    raw16 = np.empty((h, w), dtype=np.uint16)
    order = parse_bayer_order(bayer_format)
    if order == "RGGB":
        raw16[0::2, 0::2] = r_plane
        raw16[0::2, 1::2] = gr_plane
        raw16[1::2, 0::2] = gb_plane
        raw16[1::2, 1::2] = b_plane
    elif order == "GRBG":
        raw16[0::2, 0::2] = gr_plane
        raw16[0::2, 1::2] = r_plane
        raw16[1::2, 0::2] = b_plane
        raw16[1::2, 1::2] = gb_plane
    elif order == "GBRG":
        raw16[0::2, 0::2] = gb_plane
        raw16[0::2, 1::2] = b_plane
        raw16[1::2, 0::2] = r_plane
        raw16[1::2, 1::2] = gr_plane
    else:  # BGGR
        raw16[0::2, 0::2] = b_plane
        raw16[0::2, 1::2] = gb_plane
        raw16[1::2, 0::2] = gr_plane
        raw16[1::2, 1::2] = r_plane

    bl = int(round(black_level))
    return raw16, (bl, bl, bl, bl)


def select_full_raw_sensor_mode(picam2: Any) -> Dict[str, Any]:
    """Pilih mode sensor resolusi penuh (area piksel terbesar & bit depth tertinggi)."""
    modes = list(getattr(picam2, "sensor_modes", []) or [])
    if not modes:
        props = getattr(picam2, "camera_properties", {}) or {}
        size = props.get("PixelArraySize", (2592, 1944))
        return {
            "size": (int(size[0]), int(size[1])),
            "bit_depth": 10,
            "format": "SRGGB10",
            "unpacked": "SRGGB10",
        }

    def _score(m: Dict[str, Any]) -> Tuple[int, int]:
        sz = m.get("size", (0, 0))
        area = int(sz[0]) * int(sz[1])
        bd = int(m.get("bit_depth", 10))
        return (area, bd)

    best = max(modes, key=_score)
    fmt_raw = str(best.get("format", "SRGGB10"))
    unpacked = str(best.get("unpacked") or "")
    if not unpacked:
        unpacked = fmt_raw.replace("_CSI2P", "").replace("_PISP_COMP1", "").replace("_COMP1", "")
    return {
        "size": (int(best["size"][0]), int(best["size"][1])),
        "bit_depth": int(best.get("bit_depth", 10)),
        "format": fmt_raw,
        "unpacked": unpacked,
    }


def capture_raw_flatfield_from_picam2(
    picam2: Any,
    num_frames: int = 5,
    warmup_s: float = 0.6,
    auto_level_exposure: bool = True,
) -> Dict[str, Any]:
    """Tangkap rata-rata N frame RAW Bayer 16-bit (native unflipped) dari Picamera2.

    Menangani otomatis:
    - Konfigurasi mode full-sensor unpacked RAW tanpa flip (syarat tabel ALSC libcamera)
    - Pengambilan 1 frame preview 'sebelum' (BGR) untuk diagnostik keseragaman warna
    - Auto-leveling exposure agar kertas putih tidak clipping (>95%) maupun terlalu gelap
    - Rata-rata N frame RAW untuk menekan noise sensor
    """
    from libcamera import Transform  # type: ignore

    # WAJIB hentikan kamera SEBELUM membaca picam2.sensor_modes maupun memanggil configure()!
    # Di Picamera2, properti sensor_modes memanggil configure() secara internal pada akses pertama,
    # sehingga akan melempar "Camera must be stopped before configuring" jika stream masih aktif.
    try:
        picam2.stop()
    except Exception:
        pass

    mode = select_full_raw_sensor_mode(picam2)
    mode_w, mode_h = mode["size"]
    bit_depth = mode["bit_depth"]
    unpacked_fmt = mode["unpacked"]

    preview_w = 640
    preview_h = max(240, int(round(preview_w * (mode_h / max(mode_w, 1)))))
    preview_h -= preview_h % 2

    # Utamakan format unpacked (bit-exact 16-bit di Pi 5); fallback ke default raw bila ditolak
    cfg = None
    last_err: Optional[Exception] = None
    candidate_configs: List[Tuple[Dict[str, Any], Optional[Dict[str, Any]]]] = [
        ({"format": unpacked_fmt, "size": (mode_w, mode_h)}, {"output_size": (mode_w, mode_h), "bit_depth": bit_depth}),
        ({"size": (mode_w, mode_h)}, {"output_size": (mode_w, mode_h), "bit_depth": bit_depth}),
        ({}, {"output_size": (mode_w, mode_h), "bit_depth": bit_depth}),
        ({}, None),
    ]
    for raw_spec, sensor_spec in candidate_configs:
        try:
            if getattr(picam2, "started", False):
                picam2.stop()
            kwargs: Dict[str, Any] = {
                "main": {"format": "RGB888", "size": (preview_w, preview_h)},
                "raw": raw_spec,
                "transform": Transform(hflip=0, vflip=0),
                "buffer_count": 2,
            }
            if sensor_spec is not None:
                kwargs["sensor"] = sensor_spec
            cfg = picam2.create_still_configuration(**kwargs)
            picam2.configure(cfg)
            break
        except Exception as exc:
            last_err = exc
            cfg = None

    if cfg is None:
        raise RuntimeError(f"Gagal mengonfigurasi mode RAW Bayer sensor: {last_err}")

    cam_cfg = picam2.camera_configuration() or {}
    raw_cfg = cam_cfg.get("raw") or {}
    actual_fmt = str(raw_cfg.get("format") or unpacked_fmt)
    actual_size = raw_cfg.get("size") or (mode_w, mode_h)
    raw_w, raw_h = int(actual_size[0]), int(actual_size[1])

    picam2.start()
    try:
        # Pastikan AE & AWB aktif sejenak agar frame referensi stabil
        try:
            picam2.set_controls({"AeEnable": True, "AwbEnable": True})
        except Exception:
            pass

        if warmup_s > 0:
            time.sleep(warmup_s)

        # Buang 3 frame awal agar exposure stabil
        for _ in range(3):
            req = picam2.capture_request()
            req.release()

        # Ambil 1 frame 'sebelum' (BGR hasil ISP bawaan + probe RAW pertama)
        req = picam2.capture_request()
        try:
            before_bgr = req.make_array("main").copy()
            probe_raw = req.make_array("raw").copy()
            meta = dict(req.get_metadata() or {})
        finally:
            req.release()

        raw_probe_16 = unpack_raw_bayer_to_16bit(
            probe_raw, actual_fmt, raw_w, raw_h, bit_depth=bit_depth
        )
        bl_vals = meta.get("SensorBlackLevels")
        bl_scalar = float(bl_vals[0]) if isinstance(bl_vals, (list, tuple)) and bl_vals else 4096.0

        # Auto-leveling exposure agar kertas putih berada di rentang linear ideal (~55-75% skala 16-bit)
        if auto_level_exposure:
            cam_ctrls = getattr(picam2, "camera_controls", {}) or {}
            exp_lim = cam_ctrls.get("ExposureTime", (100, 300000, 10000))
            exp_min = max(100, int(exp_lim[0]))
            exp_max = min(300000, int(exp_lim[1]))
            cur_exp = int(meta.get("ExposureTime") or 15000)

            for _ in range(3):
                p98 = float(np.percentile(raw_probe_16, 98.0))
                p995 = float(np.percentile(raw_probe_16, 99.5))
                if 20000.0 <= p98 <= 55000.0 and p995 < 60500.0:
                    break

                if p995 >= 61500.0:
                    new_exp = max(exp_min, int(cur_exp * 0.5))
                else:
                    target = 40000.0
                    denom = max(p98 - bl_scalar, 500.0)
                    scale = max(0.35, min(3.0, (target - bl_scalar) / denom))
                    new_exp = max(exp_min, min(exp_max, int(cur_exp * scale)))

                if abs(new_exp - cur_exp) < max(50, int(cur_exp * 0.05)):
                    break

                cur_exp = new_exp
                try:
                    picam2.set_controls(
                        {
                            "AeEnable": False,
                            "ExposureTime": cur_exp,
                            "AnalogueGain": 1.0,
                        }
                    )
                except Exception:
                    break

                time.sleep(0.25)
                for _ in range(3):
                    r_skip = picam2.capture_request()
                    r_skip.release()

                r_chk = picam2.capture_request()
                try:
                    probe_raw = r_chk.make_array("raw").copy()
                    meta = dict(r_chk.get_metadata() or {})
                finally:
                    r_chk.release()
                raw_probe_16 = unpack_raw_bayer_to_16bit(
                    probe_raw, actual_fmt, raw_w, raw_h, bit_depth=bit_depth
                )

        # Tangkap N frame RAW dan rata-ratakan untuk menekan noise
        n = max(1, min(int(num_frames), 15))
        acc = raw_probe_16.astype(np.float64)
        for _ in range(n - 1):
            r_cap = picam2.capture_request()
            try:
                raw_buf = r_cap.make_array("raw")
                meta = dict(r_cap.get_metadata() or meta)
                acc += unpack_raw_bayer_to_16bit(
                    raw_buf, actual_fmt, raw_w, raw_h, bit_depth=bit_depth
                )
            finally:
                r_cap.release()
        raw_avg_16 = acc / float(n)

        return {
            "raw_16bit": raw_avg_16,
            "bayer_format": actual_fmt,
            "raw_size": [raw_w, raw_h],
            "bit_depth": bit_depth,
            "frames_averaged": n,
            "metadata": meta,
            "before_bgr": before_bgr,
        }
    finally:
        try:
            picam2.stop()
        except Exception:
            pass

