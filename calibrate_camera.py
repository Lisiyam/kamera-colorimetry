#!/usr/bin/env python3
"""Kalibrasi Otomatis Lens Shading (ALSC) untuk Menghilangkan Tepi Pink di Raspberry Pi 5.

Mengukur profil optik lensa wide-angle / pihak ketiga (HBV OV5647 / IMX219 / dll.)
langsung dari data RAW Bayer terhadap bidang referensi putih polos, lalu membuat
file tuning kustom `camera_tuning_custom.json` yang otomatis dipakai oleh:
  - camera_web.py (termasuk service systemd freshscan-camera)
  - camera_desktop.py
  - camera_cli.py
  - rpicam-hello --tuning-file camera_tuning_custom.json

Contoh penggunaan di Raspberry Pi 5:
    # 1. Jika service background aktif, hentikan sementara:
    sudo systemctl stop freshscan-camera

    # 2. Arahkan kamera ke kertas putih polos merata, lalu jalankan:
    python3 calibrate_camera.py

    # 3. Uji langsung dengan rpicam-hello:
    rpicam-hello --tuning-file camera_tuning_custom.json

    # 4. Nyalakan kembali service Web UI (otomatis memakai hasil kalibrasi):
    sudo systemctl start freshscan-camera

Opsi tambahan:
    python3 calibrate_camera.py --yes                    # Langsung kalibrasi tanpa prompt
    python3 calibrate_camera.py --luminance-strength 1.0 # Ratakan kecerahan tepi 100%
    python3 calibrate_camera.py --adaptive               # Aktifkan ALSC adaptif (n_iter=100)
    python3 calibrate_camera.py --flat-alsc              # Buat tabel ALSC netral (diagnosa)
    python3 calibrate_camera.py --reset                  # Hapus kalibrasi kustom (kembali default)
    python3 calibrate_camera.py --mock                   # Simulasi pengujian di Windows/PC
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, Optional

from camera_controller import CameraConfig, save_bgr_image
from lens_calibration import (
    DEFAULT_CUSTOM_TUNING_NAME,
    build_calibrated_tuning,
    build_flat_alsc_tuning,
    capture_raw_flatfield_from_picam2,
    compute_alsc_tables,
    create_mock_base_tuning,
    detect_alsc_grid_size,
    detect_rpi_target,
    extract_bayer_channels,
    generate_mock_shaded_bayer,
    get_base_black_level,
    load_base_tuning,
    measure_frame_color_uniformity,
    save_tuning_and_meta,
    tuning_meta_path,
)

APP_DIR = Path(__file__).resolve().parent


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Kalibrasi Lens Shading (ALSC) Kamera CSI Raspberry Pi 5 untuk Menghilangkan Tepi Pink"
    )
    parser.add_argument("--camera", type=int, default=0, help="Indeks kamera CSI (default: 0)")
    parser.add_argument(
        "--output",
        default=str(APP_DIR / DEFAULT_CUSTOM_TUNING_NAME),
        help=f"Path output file tuning JSON (default: {DEFAULT_CUSTOM_TUNING_NAME})",
    )
    parser.add_argument(
        "--config",
        default=str(APP_DIR / "camera_config.json"),
        help="Path camera_config.json (default: camera_config.json)",
    )
    parser.add_argument(
        "--frames",
        type=int,
        default=5,
        help="Jumlah frame RAW Bayer yang dirata-ratakan (default: 5)",
    )
    parser.add_argument(
        "--luminance-strength",
        type=float,
        default=0.85,
        help="Kekuatan perataan kecerahan sudut 0.0..1.0 (default: 0.85)",
    )
    parser.add_argument(
        "--max-lum-gain",
        type=float,
        default=3.5,
        help="Batas maksimum penguatan kecerahan sudut agar noise terkendali (default: 3.5)",
    )
    parser.add_argument(
        "--adaptive",
        action="store_true",
        help="Aktifkan ALSC adaptif (n_iter=100). Default: statis (n_iter=0), lebih akurat untuk kolorimetri.",
    )
    parser.add_argument(
        "--no-smooth",
        action="store_true",
        help="Nonaktifkan penghalusan optik ringan (hanya filter median 3x3).",
    )
    parser.add_argument(
        "--flat-alsc",
        action="store_true",
        help="Buat tuning dengan ALSC netral (semua 1.0, tanpa tabel lensa resmi) untuk diagnosa.",
    )
    parser.add_argument(
        "--reset",
        action="store_true",
        help="Hapus/nonaktifkan file tuning kustom dan kembalikan ke tuning bawaan sistem.",
    )
    parser.add_argument(
        "--yes",
        "-y",
        action="store_true",
        help="Langsung mulai tanpa menunggu konfirmasi Enter.",
    )
    parser.add_argument(
        "--no-verify",
        action="store_true",
        help="Lewati tahap verifikasi foto 'sesudah' di subprocess baru.",
    )
    parser.add_argument(
        "--verify-only",
        default=None,
        help=argparse.SUPPRESS,
    )
    parser.add_argument(
        "--mock",
        action="store_true",
        help="Mode simulasi tanpa kamera fisik (untuk pengujian algoritma di PC).",
    )
    return parser.parse_args()


def _print_uniformity(label: str, metrics: Dict[str, Any]) -> None:
    c_rgb = metrics["center_rgb"]
    e_rgb = metrics["edge_mean_rgb"]
    print(f"  {label}:")
    print(f"    RGB Tengah        : ({c_rgb[0]:.1f}, {c_rgb[1]:.1f}, {c_rgb[2]:.1f})")
    print(f"    RGB Rata2 Tepi    : ({e_rgb[0]:.1f}, {e_rgb[1]:.1f}, {e_rgb[2]:.1f})")
    print(f"    Pergeseran R/G    : {metrics['rg_edge_vs_center_pct']:+.2f}%  (positif = tepi lebih merah/pink)")
    print(f"    Pergeseran B/G    : {metrics['bg_edge_vs_center_pct']:+.2f}%")
    print(f"    Indeks Pink Tepi  : {metrics['pink_cast_edge_pct']:+.2f}%")
    print(f"    Kecerahan Tepi    : {metrics['edge_brightness_pct']:.1f}% dari tengah")
    print(f"    Status            : {metrics['verdict']}")


def _run_verify_only(tuning_path: Path, camera_index: int, out_dir: Path) -> int:
    """Jalankan verifikasi di proses terpisah agar libcamera memuat tuning baru secara bersih."""
    from libcamera import Transform  # type: ignore
    from picamera2 import Picamera2  # type: ignore

    with tuning_path.open("r", encoding="utf-8") as fh:
        tuning_dict = json.load(fh)

    picam2 = Picamera2(camera_num=camera_index, tuning=tuning_dict)
    try:
        cfg = picam2.create_preview_configuration(
            main={"format": "RGB888", "size": (1280, 960)},
            transform=Transform(hflip=0, vflip=0),
            buffer_count=2,
        )
        picam2.configure(cfg)
        picam2.start()
        try:
            picam2.set_controls({"AeEnable": True, "AwbEnable": True})
        except Exception:
            pass
        time.sleep(1.0)
        for _ in range(4):
            req = picam2.capture_request()
            req.release()
        req = picam2.capture_request()
        try:
            frame_bgr = req.make_array("main").copy()
        finally:
            req.release()
    finally:
        try:
            picam2.stop()
        except Exception:
            pass
        try:
            picam2.close()
        except Exception:
            pass

    out_dir.mkdir(parents=True, exist_ok=True)
    after_img = out_dir / "cal_after_alsc.jpg"
    try:
        save_bgr_image(frame_bgr, after_img, jpeg_quality=95)
    except Exception:
        pass

    metrics = measure_frame_color_uniformity(frame_bgr)
    print(json.dumps({"ok": True, "after_image": str(after_img), "metrics": metrics}))
    return 0


def _reset_calibration(output_path: Path) -> int:
    removed = []
    for p in (output_path, tuning_meta_path(output_path)):
        if p.exists():
            p.unlink()
            removed.append(str(p))
    if removed:
        print("Kalibrasi lens shading kustom telah dihapus:")
        for r in removed:
            print(f"  - {r}")
        print("Kamera akan kembali memakai tuning bawaan sistem saat dijalankan ulang.")
    else:
        print(f"Tidak ada file kalibrasi kustom di {output_path}. Kamera sudah memakai default.")
    return 0


def run_mock_calibration(args: argparse.Namespace) -> int:
    output_path = Path(args.output)
    print("=" * 68)
    print("  [MOCK] Simulasi Kalibrasi Lens Shading (ALSC) Raspberry Pi 5")
    print("=" * 68)

    base_tuning = create_mock_base_tuning(model="ov5647", target="pisp")
    grid_w, grid_h = detect_alsc_grid_size(base_tuning)
    raw16, black_levels = generate_mock_shaded_bayer(
        width=1280, height=960, bayer_format="SGBRG10", black_level=4096.0, with_corner_shadow=True
    )
    r_lin, gr_lin, gb_lin, b_lin = extract_bayer_channels(raw16, "SGBRG10", black_levels=black_levels)

    if args.flat_alsc:
        custom_tuning = build_flat_alsc_tuning(base_tuning)
        alsc_result: Dict[str, Any] = {
            "grid_size": [grid_w, grid_h],
            "raw_metrics": {"mode": "flat_unity_alsc"},
        }
    else:
        alsc_result = compute_alsc_tables(
            r_lin,
            gr_lin,
            gb_lin,
            b_lin,
            grid_w=grid_w,
            grid_h=grid_h,
            max_lum_gain=args.max_lum_gain,
            smooth=not args.no_smooth,
        )
        custom_tuning = build_calibrated_tuning(
            base_tuning=base_tuning,
            alsc_result=alsc_result,
            measured_ct=5000,
            luminance_strength=args.luminance_strength,
            adaptive=args.adaptive,
        )

    meta = {
        "model": "ov5647",
        "target": "pisp",
        "mock": True,
        "grid_size": alsc_result["grid_size"],
        "mode": "flat_alsc" if args.flat_alsc else ("adaptive" if args.adaptive else "static_colorimetry"),
        "luminance_strength": 0.0 if args.flat_alsc else round(args.luminance_strength, 3),
        "raw_metrics": alsc_result.get("raw_metrics", {}),
    }
    saved_tuning, saved_meta = save_tuning_and_meta(custom_tuning, output_path, meta)
    rm = alsc_result.get("raw_metrics", {})
    print(f"  Grid ALSC         : {grid_w}x{grid_h} ({grid_w * grid_h} titik, PiSP)")
    if "rg_edge_shift_before_pct" in rm:
        print(f"  R/G Tepi (RAW)    : {rm['rg_edge_shift_before_pct']:+.2f}% -> prediksi sesudah ALSC: {rm['rg_edge_shift_predicted_after_pct']:+.2f}%")
        print(f"  B/G Tepi (RAW)    : {rm['bg_edge_shift_before_pct']:+.2f}% -> prediksi sesudah ALSC: {rm['bg_edge_shift_predicted_after_pct']:+.2f}%")
        print(f"  Rentang Cr / Cb   : Cr={rm['cr_min_max']} | Cb={rm['cb_min_max']} | Lum={rm['lum_min_max']}")
        print(f"  Sel bayangan sudut: {rm['shadow_cells']}/{rm['total_cells']} (otomatis diproteksi)")
    print(f"  Tuning tersimpan  : {saved_tuning}")
    print(f"  Metadata tersimpan: {saved_meta}")
    print("=" * 68)
    return 0


def run_real_calibration(args: argparse.Namespace) -> int:
    try:
        from picamera2 import Picamera2  # type: ignore
    except ImportError:
        print(
            "[ERROR] Modul 'picamera2' tidak ditemukan. Jalankan script ini di Raspberry Pi 5 "
            "(atau tambahkan --mock untuk simulasi di PC).",
            file=sys.stderr,
        )
        return 1

    output_path = Path(args.output)
    cfg = CameraConfig.load(args.config)
    out_dir = Path(cfg.output_dir)

    print("=" * 68)
    print("  Kalibrasi Lens Shading (ALSC) — Hilangkan Tepi Pink Raspberry Pi 5")
    print("=" * 68)

    detected = Picamera2.global_camera_info()
    if not detected:
        print("[ERROR] Tidak ada kamera CSI terdeteksi. Cek 'rpicam-hello --list-cameras'.", file=sys.stderr)
        return 1
    if args.camera >= len(detected):
        print(
            f"[ERROR] Indeks kamera {args.camera} tidak ada (terdeteksi {len(detected)} kamera).",
            file=sys.stderr,
        )
        return 1

    model = str(detected[args.camera].get("Model", "unknown")).strip().lower()
    target = detect_rpi_target()
    print(f"  Kamera terdeteksi : #{args.camera} — sensor '{model}' (platform: {target})")

    try:
        base_tuning, base_path = load_base_tuning(model, preferred_target=target)
    except FileNotFoundError as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 1

    grid_w, grid_h = detect_alsc_grid_size(base_tuning)
    print(f"  Tuning dasar      : {base_path or '(Picamera2 default)'}")
    print(f"  Ukuran grid ALSC  : {grid_w} x {grid_h} ({grid_w * grid_h} sel)")
    print(f"  Output tuning     : {output_path}")

    if args.flat_alsc:
        custom_tuning = build_flat_alsc_tuning(base_tuning)
        meta = {
            "model": model,
            "target": str(base_tuning.get("target", target)),
            "base_tuning_file": str(base_path) if base_path else "",
            "grid_size": [grid_w, grid_h],
            "mode": "flat_alsc",
            "luminance_strength": 0.0,
        }
        save_tuning_and_meta(custom_tuning, output_path, meta)
        print("\n[OK] File tuning ALSC netral (semua 1.0) berhasil dibuat.")
        print(f"     Uji langsung: rpicam-hello --tuning-file {output_path}")
        return 0

    print("\nPersiapan sebelum kalibrasi:")
    print("  1. Letakkan KERTAS PUTIH MATTE polos (atau diffuser putih) di depan kamera")
    print("     hingga memenuhi seluruh frame secara merata.")
    print("  2. Nyalakan lampu / LED pencahayaan yang biasa dipakai saat pengambilan foto.")
    print("  3. Hindari bayangan tangan atau pantulan kilap langsung di kertas putih.")

    if not args.yes:
        try:
            input("\nTekan [Enter] jika kertas putih sudah siap (atau Ctrl+C untuk batal)...")
        except KeyboardInterrupt:
            print("\nDibatalkan.")
            return 130

    print("\n[1/3] Membuka kamera & menangkap frame RAW Bayer...")
    try:
        picam2 = Picamera2(camera_num=args.camera, tuning=base_tuning)
    except Exception as exc:
        print(f"\n[ERROR] Gagal membuka kamera: {exc}", file=sys.stderr)
        print(
            "\nKemungkinan kamera sedang dipakai oleh service Web UI ('freshscan-camera') atau rpicam-hello.\n"
            "Pilih salah satu:\n"
            "  A) Kalibrasi 1-klik langsung dari Web UI (Tab 2: Kamera & Galeri -> Kalibrasi Lens Shading), ATAU\n"
            "  B) Hentikan service sementara lalu jalankan ulang script ini:\n"
            "       sudo systemctl stop freshscan-camera\n"
            "       python3 calibrate_camera.py\n"
            "       sudo systemctl start freshscan-camera",
            file=sys.stderr,
        )
        return 1

    try:
        cap = capture_raw_flatfield_from_picam2(
            picam2,
            num_frames=args.frames,
            warmup_s=0.8,
            auto_level_exposure=True,
        )
    finally:
        try:
            picam2.close()
        except Exception:
            pass

    before_bgr = cap["before_bgr"]
    out_dir.mkdir(parents=True, exist_ok=True)
    before_img_path = out_dir / "cal_before_alsc.jpg"
    try:
        save_bgr_image(before_bgr, before_img_path, jpeg_quality=95)
    except Exception:
        pass
    before_metrics = measure_frame_color_uniformity(before_bgr)

    meta_raw = cap["metadata"]
    bl_default = get_base_black_level(base_tuning, default=4096.0)
    bl_vals = meta_raw.get("SensorBlackLevels")
    measured_ct = int(meta_raw.get("ColourTemperature") or 5000)

    print(
        f"  RAW diterima      : {cap['raw_size'][0]}x{cap['raw_size'][1]} "
        f"format={cap['bayer_format']} ({cap['bit_depth']}-bit, {cap['frames_averaged']} frame)"
    )
    print(
        f"  Exposure / Gain   : {meta_raw.get('ExposureTime', '-')} us | "
        f"Gain={meta_raw.get('AnalogueGain', '-')} | CT={measured_ct}K"
    )

    print("\n[2/3] Menghitung tabel koreksi ALSC (Cr, Cb, Luminance LUT)...")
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
        max_lum_gain=args.max_lum_gain,
        smooth=not args.no_smooth,
    )
    custom_tuning = build_calibrated_tuning(
        base_tuning=base_tuning,
        alsc_result=alsc_result,
        measured_ct=measured_ct,
        luminance_strength=args.luminance_strength,
        adaptive=args.adaptive,
    )

    meta_out: Dict[str, Any] = {
        "model": model,
        "target": str(base_tuning.get("target", target)),
        "base_tuning_file": str(base_path) if base_path else "",
        "grid_size": alsc_result["grid_size"],
        "bayer_format": cap["bayer_format"],
        "raw_size": cap["raw_size"],
        "frames_averaged": cap["frames_averaged"],
        "measured_ct": measured_ct,
        "mode": "adaptive" if args.adaptive else "static_colorimetry",
        "luminance_strength": round(float(args.luminance_strength), 3),
        "raw_metrics": alsc_result["raw_metrics"],
        "before_uniformity": {
            k: v for k, v in before_metrics.items() if k != "zones"
        },
    }

    # Verifikasi sesudah kalibrasi di subprocess baru agar libcamera memuat tuning baru secara bersih
    after_metrics: Optional[Dict[str, Any]] = None
    save_tuning_and_meta(custom_tuning, output_path, meta_out)

    if not args.no_verify:
        print("\n[3/3] Memverifikasi hasil kalibrasi pada proses ISP baru...")
        cmd = [
            sys.executable,
            str(Path(__file__).resolve()),
            "--verify-only",
            str(output_path),
            "--camera",
            str(args.camera),
            "--config",
            str(args.config),
        ]
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=25)
            if proc.returncode == 0 and proc.stdout.strip():
                last_line = proc.stdout.strip().splitlines()[-1]
                verify_doc = json.loads(last_line)
                if verify_doc.get("ok") and isinstance(verify_doc.get("metrics"), dict):
                    after_metrics = verify_doc["metrics"]
                    meta_out["after_uniformity"] = {
                        k: v for k, v in after_metrics.items() if k != "zones"
                    }
                    save_tuning_and_meta(custom_tuning, output_path, meta_out)
            else:
                err_txt = (proc.stderr or proc.stdout or "").strip()
                print(f"  [WARN] Verifikasi otomatis dilewati: {err_txt[:200]}")
        except Exception as exc:
            print(f"  [WARN] Verifikasi otomatis gagal: {exc}")

    print("\n" + "=" * 68)
    print("  HASIL KALIBRASI LENS SHADING (ALSC)")
    print("=" * 68)
    rm = alsc_result["raw_metrics"]
    print(f"  Level RAW putih   : {rm['peak_level_pct']:.1f}% (clipped: {rm['clipped_pct']:.2f}%)")
    print(f"  Sel bayangan sudut: {rm['shadow_cells']}/{rm['total_cells']} (otomatis diproteksi)")
    print(f"  Rentang Cr / Cb   : Cr={rm['cr_min_max']} | Cb={rm['cb_min_max']} | Lum={rm['lum_min_max']}")
    print("")
    _print_uniformity("SEBELUM Kalibrasi (tuning bawaan)", before_metrics)
    if after_metrics is not None:
        print("")
        _print_uniformity("SESUDAH Kalibrasi (tuning kustom)", after_metrics)
    print("")
    print(f"  File tuning kustom: {output_path}")
    print(f"  Foto perbandingan : {before_img_path}")
    if after_metrics is not None:
        print(f"                      {out_dir / 'cal_after_alsc.jpg'}")
    print("")
    print("  Cara uji langsung di layar Pi 5:")
    print(f"    rpicam-hello --tuning-file {output_path}")
    print("")
    print("  camera_web.py / camera_desktop.py / camera_cli.py akan OTOMATIS")
    print("  memakai file tuning ini saat dijalankan (tuning_file='auto').")
    print("  Jika memakai service systemd, jalankan:")
    print("    sudo systemctl restart freshscan-camera")
    print("=" * 68)
    return 0


def main() -> None:
    args = parse_args()

    if args.verify_only:
        cfg = CameraConfig.load(args.config)
        sys.exit(_run_verify_only(Path(args.verify_only), args.camera, Path(cfg.output_dir)))

    if args.reset:
        sys.exit(_reset_calibration(Path(args.output)))

    if args.mock:
        sys.exit(run_mock_calibration(args))

    sys.exit(run_real_calibration(args))


if __name__ == "__main__":
    main()
