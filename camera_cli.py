#!/usr/bin/env python3
"""CLI Tool untuk cek kamera, ambil foto tunggal, atau timelapse di Raspberry Pi 5.

Contoh penggunaan:
    # Cek kamera CSI yang terdeteksi
    python3 camera_cli.py --list

    # Ambil 1 foto memakai konfigurasi dari camera_config.json
    python3 camera_cli.py --photo

    # Ambil foto PNG lossless dengan manual exposure & white balance terkunci
    python3 camera_cli.py --photo --format png --exposure 15000 --gain 1.0 --awb-off --rgain 1.65 --bgain 1.50

    # Ambil 10 foto timelapse tiap 5 detik (AE & AWB dikunci dari frame pertama)
    python3 camera_cli.py --timelapse 10 --interval 5 --lock-ae-awb --format png --prefix sampel_a
"""

from __future__ import annotations

import argparse
import json
import sys
import time

from camera_controller import CameraConfig, CameraController, list_detected_cameras


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="CLI Pengambilan Foto & Timelapse Kamera CSI Raspberry Pi 5"
    )
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--list", action="store_true", help="Tampilkan daftar kamera CSI terdeteksi")
    mode.add_argument("--photo", action="store_true", help="Ambil 1 foto lalu selesai")
    mode.add_argument(
        "--timelapse",
        type=int,
        metavar="JUMLAH",
        help="Ambil sejumlah foto berkala (timelapse)",
    )

    parser.add_argument("--camera", type=int, default=None, help="Indeks kamera CSI (0 atau 1)")
    parser.add_argument("--config", default="camera_config.json", help="File konfigurasi JSON")
    parser.add_argument("--interval", type=float, default=2.0, help="Jeda antar foto timelapse (detik)")
    parser.add_argument("--warmup", type=float, default=1.5, help="Waktu stabilisasi sensor (detik)")

    # Override konfigurasi foto
    parser.add_argument("--format", choices=["jpg", "png", "dng"], default=None, help="Format output")
    parser.add_argument("--dng", action="store_true", help="Simpan file RAW .dng bersamaan")
    parser.add_argument("--no-meta", action="store_true", help="Jangan simpan sidecar .json")
    parser.add_argument("--preview-res", action="store_true", help="Gunakan resolusi preview (lebih cepat)")
    parser.add_argument("--out-dir", default=None, help="Folder tujuan simpan foto")
    parser.add_argument("--prefix", default=None, help="Prefix nama file foto")
    parser.add_argument("--filename", default=None, help="Nama file spesifik (untuk --photo)")

    # Override parameter optik/exposure/WB
    parser.add_argument("--exposure", type=int, default=None, help="Manual shutter speed (us), mematikan AE")
    parser.add_argument("--gain", type=float, default=None, help="Manual analogue gain, mematikan AE")
    parser.add_argument("--awb-off", action="store_true", help="Matikan Auto White Balance (pakai rgain/bgain)")
    parser.add_argument("--rgain", type=float, default=None, help="Manual Red Gain")
    parser.add_argument("--bgain", type=float, default=None, help="Manual Blue Gain")
    parser.add_argument("--lock-ae-awb", action="store_true", help="Kunci AE & AWB setelah warmup")
    parser.add_argument("--hflip", action="store_true", help="Aktifkan flip horizontal")
    parser.add_argument("--vflip", action="store_true", help="Aktifkan flip vertikal")
    parser.add_argument("--zoom", type=float, default=None, help="Digital zoom (1.0 - 4.0)")
    parser.add_argument(
        "--tuning-file",
        default=None,
        help="File tuning libcamera JSON ('auto', 'default', atau path file .json)",
    )
    parser.add_argument("--mock", action="store_true", help="Mode simulasi tanpa kamera fisik")
    return parser.parse_args()


def apply_cli_overrides(cfg: CameraConfig, args: argparse.Namespace) -> CameraConfig:
    if args.camera is not None:
        cfg.camera_index = args.camera
    if args.format is not None:
        cfg.capture_format = args.format
    if args.dng:
        cfg.save_dng_with_photo = True
    if args.no_meta:
        cfg.save_metadata_json = False
    if args.preview_res:
        cfg.still_use_full_sensor = False
        cfg.still_size = list(cfg.preview_size)
    if args.out_dir is not None:
        cfg.output_dir = args.out_dir
    if args.prefix is not None:
        cfg.filename_prefix = args.prefix
    if args.exposure is not None:
        cfg.ae_enable = False
        cfg.exposure_time = args.exposure
    if args.gain is not None:
        cfg.ae_enable = False
        cfg.analogue_gain = args.gain
    if args.awb_off or args.rgain is not None or args.bgain is not None:
        cfg.awb_enable = False
        if args.rgain is not None:
            cfg.colour_gain_red = args.rgain
        if args.bgain is not None:
            cfg.colour_gain_blue = args.bgain
    if args.hflip:
        cfg.hflip = True
    if args.vflip:
        cfg.vflip = True
    if args.zoom is not None:
        cfg.zoom = args.zoom
    if args.tuning_file is not None:
        cfg.tuning_file = args.tuning_file
    return cfg.normalize()


def main() -> None:
    args = parse_args()

    if args.list:
        cams = list_detected_cameras()
        if not cams:
            print("Tidak ada kamera CSI yang terdeteksi (atau picamera2 belum terpasang).")
            sys.exit(1)
        print(json.dumps(cams, indent=2))
        return

    cfg = apply_cli_overrides(CameraConfig.load(args.config), args)
    controller = CameraController(config=cfg, config_path=args.config, mock=args.mock)

    try:
        controller.start(start_grabber=True)
        print(f"Sensor aktif: {controller.camera_info['model']}")
        if args.warmup > 0:
            print(f"Menunggu stabilisasi sensor {args.warmup:.1f} detik...")
            time.sleep(args.warmup)

        if args.lock_ae_awb:
            locked = controller.lock_ae_awb()
            print(
                f"AE & AWB dikunci -> Exp={locked['exposure_time']}us, "
                f"Gain={locked['analogue_gain']}x, "
                f"Gains=({locked['colour_gain_red']}, {locked['colour_gain_blue']})"
            )

        if args.photo:
            res = controller.take_photo(filename=args.filename)
            print(json.dumps(res, indent=2))
            return

        count = max(1, args.timelapse)
        print(f"Memulai timelapse: {count} foto, interval {args.interval} detik...")
        for i in range(1, count + 1):
            t_start = time.monotonic()
            res = controller.take_photo()
            print(
                f"[{i}/{count}] Tersimpan: {res['filename']} "
                f"({res['resolution'][0]}x{res['resolution'][1]}, {res['size_bytes']} bytes)"
            )
            if i < count:
                sleep_time = max(0.0, args.interval - (time.monotonic() - t_start))
                if sleep_time > 0:
                    time.sleep(sleep_time)
        print("Timelapse selesai.")
    except KeyboardInterrupt:
        print("\nDihentikan oleh pengguna.")
    finally:
        controller.stop()


if __name__ == "__main__":
    main()
