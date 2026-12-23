#!/usr/bin/env python3
"""Live Preview Desktop (OpenCV) untuk Kamera CSI Raspberry Pi 5.

Cocok dijalankan langsung di monitor Raspberry Pi 5 untuk preview real-time,
take foto, dan mengatur parameter kamera lewat shortcut keyboard.

Shortcut Keyboard:
    Space / c : Ambil foto (format & resolusi sesuai camera_config.json)
    l         : Lock / Unlock AE & AWB (otomatis <-> manual nilai saat ini)
    r         : Toggle kotak ROI tengah & pembacaan warna RGB/HEX
    h / v     : Toggle Flip Horizontal / Flip Vertical
    + / -     : Digital Zoom In / Out
    [ / ]     : Kurangi / Tambah Exposure (Manual us atau EV saat AE ON)
    , / .     : Kurangi / Tambah Analogue Gain (mode manual)
    g         : Toggle tampilan overlay HUD
    s         : Simpan konfigurasi saat ini ke camera_config.json
    0         : Reset pengaturan kamera ke default
    q / Esc   : Keluar
"""

from __future__ import annotations

import argparse
import sys
import time

try:
    import cv2
except ImportError:
    print(
        "OpenCV (cv2) belum terpasang. Install di Raspberry Pi 5 dengan:\n"
        "  sudo apt install -y python3-opencv\n"
        "Atau gunakan versi Web UI tanpa OpenCV:\n"
        "  python3 camera_web.py",
        file=sys.stderr,
    )
    sys.exit(1)

from camera_controller import (
    CameraConfig,
    CameraController,
    compute_center_roi_color,
    draw_roi_on_bgr,
)


def draw_hud(
    frame,
    status: dict,
    banner_text: str,
    banner_until: float,
) -> None:
    """Gambar informasi status kamera dan bantuan tombol di jendela OpenCV."""
    h, w = frame.shape[:2]
    cfg = status["config"]
    info = status["camera_info"]
    live = status["live"]

    overlay = frame.copy()
    cv2.rectangle(overlay, (0, 0), (w, 66), (15, 23, 42), -1)
    cv2.rectangle(overlay, (0, h - 30), (w, h), (15, 23, 42), -1)
    cv2.addWeighted(overlay, 0.65, frame, 0.35, 0, frame)

    ae_mode = "AE" if cfg["ae_enable"] else "MAN"
    awb_mode = f"AWB:{cfg['awb_mode']}" if cfg["awb_enable"] else "WB:MAN"
    exp = live.get("exposure_time") or cfg["exposure_time"]
    gain = live.get("analogue_gain") or cfg["analogue_gain"]
    cg = live.get("colour_gains") or [cfg["colour_gain_red"], cfg["colour_gain_blue"]]

    line1 = (
        f"{info['model']} | {w}x{h} | {live.get('fps', 0):.1f} FPS | "
        f"Zoom {cfg['zoom']:.2f}x | Flip H:{int(cfg['hflip'])} V:{int(cfg['vflip'])}"
    )
    line2 = (
        f"[{ae_mode}] Exp:{exp}us Gain:{gain:.2f} | "
        f"[{awb_mode}] Gains R:{cg[0]:.2f} B:{cg[1]:.2f} | "
        f"Fmt:{cfg['capture_format'].upper()}"
    )
    help_line = (
        "[Space] Foto  [L] Lock AE/AWB  [R] ROI  [H/V] Flip  "
        "[+/-] Zoom  [[/]] Exp  [,/.] Gain  [S] Save  [Q] Quit"
    )

    cv2.putText(frame, line1, (10, 24), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (226, 232, 240), 1, cv2.LINE_AA)
    cv2.putText(frame, line2, (10, 50), cv2.FONT_HERSHEY_SIMPLEX, 0.52, (56, 189, 248), 1, cv2.LINE_AA)
    cv2.putText(frame, help_line, (10, h - 9), cv2.FONT_HERSHEY_SIMPLEX, 0.45, (203, 213, 225), 1, cv2.LINE_AA)

    if banner_text and time.monotonic() < banner_until:
        cv2.rectangle(frame, (12, 76), (min(w - 12, 620), 110), (20, 83, 45), -1)
        cv2.putText(
            frame,
            banner_text,
            (22, 99),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.55,
            (220, 252, 231),
            1,
            cv2.LINE_AA,
        )


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Live Preview Desktop (OpenCV) untuk Kamera Raspberry Pi 5"
    )
    parser.add_argument("--camera", type=int, default=None, help="Indeks kamera CSI (0 atau 1)")
    parser.add_argument("--config", default="camera_config.json", help="File konfigurasi JSON")
    parser.add_argument("--width", type=int, default=None, help="Override lebar preview")
    parser.add_argument("--height", type=int, default=None, help="Override tinggi preview")
    parser.add_argument(
        "--tuning-file",
        default=None,
        help="File tuning libcamera JSON ('auto', 'default', atau path file .json)",
    )
    parser.add_argument("--mock", action="store_true", help="Mode simulasi tanpa kamera fisik")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    cfg = CameraConfig.load(args.config)
    if args.camera is not None:
        cfg.camera_index = args.camera
    if args.width and args.height:
        cfg.preview_size = [args.width, args.height]
    if args.tuning_file is not None:
        cfg.tuning_file = args.tuning_file

    controller = CameraController(config=cfg, config_path=args.config, mock=args.mock)
    controller.start(start_grabber=True)

    win_name = "Raspberry Pi 5 Camera Live"
    cv2.namedWindow(win_name, cv2.WINDOW_NORMAL)

    show_hud = True
    banner_text = ""
    banner_until = 0.0

    def notify(msg: str, duration: float = 2.4) -> None:
        nonlocal banner_text, banner_until
        banner_text = msg
        banner_until = time.monotonic() + duration
        print(msg)

    print("Live preview aktif. Fokuskan jendela kamera dan gunakan shortcut keyboard.")
    try:
        while True:
            frame = controller.get_latest_frame_bgr()
            if frame is None:
                time.sleep(0.02)
                continue

            status = controller.get_live_status()
            if status["config"]["show_roi_overlay"]:
                roi_info = compute_center_roi_color(frame, status["config"]["roi_size_px"])
                frame = draw_roi_on_bgr(frame, roi_info)

            if show_hud:
                draw_hud(frame, status, banner_text, banner_until)

            cv2.imshow(win_name, frame)
            key = cv2.waitKey(15) & 0xFF
            if key == 255:
                continue

            c = controller.config
            if key in (ord("q"), ord("Q"), 27):  # q atau Esc
                break
            elif key in (32, ord("c"), ord("C")):  # Space atau c -> Take Foto
                try:
                    res = controller.take_photo()
                    notify(
                        f"FOTO TERSIMPAN: {res['filename']} ({res['resolution'][0]}x{res['resolution'][1]})"
                    )
                except Exception as exc:
                    notify(f"GAGAL FOTO: {exc}")
            elif key in (ord("l"), ord("L")):
                if c.ae_enable or c.awb_enable:
                    controller.lock_ae_awb()
                    notify("AE & AWB DIKUNCI (Manual Mode)")
                else:
                    controller.update_config({"ae_enable": True, "awb_enable": True})
                    notify("AE & AWB KEMBALI AUTO")
            elif key in (ord("r"), ord("R")):
                new_val = not c.show_roi_overlay
                controller.update_config({"show_roi_overlay": new_val})
                notify(f"ROI Color Probe: {'ON' if new_val else 'OFF'}")
            elif key in (ord("h"), ord("H")):
                controller.update_config({"hflip": not c.hflip})
                notify(f"Horizontal Flip: {'ON' if controller.config.hflip else 'OFF'}")
            elif key in (ord("v"), ord("V")):
                controller.update_config({"vflip": not c.vflip})
                notify(f"Vertical Flip: {'ON' if controller.config.vflip else 'OFF'}")
            elif key in (ord("+"), ord("=")):
                controller.update_config({"zoom": min(4.0, round(c.zoom + 0.2, 2))})
                notify(f"Zoom: {controller.config.zoom:.2f}x", 1.2)
            elif key in (ord("-"), ord("_")):
                controller.update_config({"zoom": max(1.0, round(c.zoom - 0.2, 2))})
                notify(f"Zoom: {controller.config.zoom:.2f}x", 1.2)
            elif key == ord("["):
                if c.ae_enable:
                    controller.update_config({"exposure_value": round(c.exposure_value - 0.3, 2)})
                    notify(f"EV: {controller.config.exposure_value:+.1f}", 1.2)
                else:
                    new_exp = max(100, int(c.exposure_time * 0.8))
                    controller.update_config({"exposure_time": new_exp})
                    notify(f"Exposure: {controller.config.exposure_time} us", 1.2)
            elif key == ord("]"):
                if c.ae_enable:
                    controller.update_config({"exposure_value": round(c.exposure_value + 0.3, 2)})
                    notify(f"EV: {controller.config.exposure_value:+.1f}", 1.2)
                else:
                    new_exp = min(1_000_000, int(max(c.exposure_time + 500, c.exposure_time * 1.25)))
                    controller.update_config({"exposure_time": new_exp})
                    notify(f"Exposure: {controller.config.exposure_time} us", 1.2)
            elif key == ord(","):
                controller.update_config(
                    {"ae_enable": False, "analogue_gain": max(1.0, round(c.analogue_gain - 0.25, 2))}
                )
                notify(f"Gain (Manual): {controller.config.analogue_gain:.2f}x", 1.2)
            elif key == ord("."):
                controller.update_config(
                    {"ae_enable": False, "analogue_gain": min(16.0, round(c.analogue_gain + 0.25, 2))}
                )
                notify(f"Gain (Manual): {controller.config.analogue_gain:.2f}x", 1.2)
            elif key in (ord("g"), ord("G")):
                show_hud = not show_hud
            elif key in (ord("s"), ord("S")):
                path = controller.save_config()
                notify(f"Config disimpan ke {path}")
            elif key == ord("0"):
                controller.reset_defaults()
                notify("Konfigurasi dikembalikan ke default")
    except KeyboardInterrupt:
        pass
    finally:
        cv2.destroyAllWindows()
        controller.stop()
        print("Live preview selesai.")


if __name__ == "__main__":
    main()
