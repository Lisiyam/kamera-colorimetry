"""Penyimpanan Database Lokal SQLite + Manajemen Sesi + Export CSV/ZIP untuk FreshScan.

Berjalan 100% offline di Raspberry Pi 5 tanpa library eksternal (hanya stdlib Python:
sqlite3, csv, zipfile). Menggantikan kebutuhan Google Sheets dengan database terpusat
di Raspberry Pi yang langsung berpasangan dengan foto membran & metadata JSON.
"""

from __future__ import annotations

import csv
import io
import json
import shutil
import sqlite3
import threading
import zipfile
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Tuple


EXPORT_CSV_COLUMNS = (
    "id",
    "session_name",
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
    "near_de",
    "meaning",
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
    "indicator",
)


def _clean_slug(name: str, fallback: str = "Sesi") -> str:
    cleaned = "".join(ch if (ch.isalnum() or ch in ("-", "_")) else "_" for ch in str(name).strip())
    while "__" in cleaned:
        cleaned = cleaned.replace("__", "_")
    return cleaned.strip("_-")[:48] or fallback


class DataStore:
    """Database lokal SQLite thread-safe untuk sesi pengukuran + foto membran."""

    def __init__(self, output_dir: Path | str = "captures", db_filename: str = "freshscan.db") -> None:
        self.output_dir = Path(output_dir)
        self.output_dir.mkdir(parents=True, exist_ok=True)
        self.db_path = self.output_dir / db_filename
        self._lock = threading.RLock()
        self._init_db()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.db_path), timeout=10.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def _init_db(self) -> None:
        with self._lock, self._connect() as conn:
            conn.execute("PRAGMA journal_mode = WAL;")
            conn.execute("PRAGMA synchronous = NORMAL;")
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS sessions (
                    id          INTEGER PRIMARY KEY AUTOINCREMENT,
                    name        TEXT NOT NULL,
                    notes       TEXT NOT NULL DEFAULT '',
                    created_at  TEXT NOT NULL,
                    is_active   INTEGER NOT NULL DEFAULT 0
                );

                CREATE TABLE IF NOT EXISTS measurements (
                    id              INTEGER PRIMARY KEY AUTOINCREMENT,
                    session_id      INTEGER NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
                    timestamp       TEXT NOT NULL,
                    trigger_source  TEXT NOT NULL DEFAULT 'manual',
                    entry_id        TEXT,
                    filename        TEXT,
                    metadata_file   TEXT,
                    resolution      TEXT,
                    pH              REAL,
                    status          TEXT,
                    cand            TEXT,
                    conf            REAL,
                    near_de         REAL,
                    meaning         TEXT,
                    L               REAL,
                    C               REAL,
                    h               REAL,
                    R               INTEGER,
                    G               INTEGER,
                    B               INTEGER,
                    rawR            INTEGER,
                    rawG            INTEGER,
                    rawB            INTEGER,
                    rawC            INTEGER,
                    temp_c          REAL,
                    rh_pct          REAL,
                    pressure_hpa    REAL,
                    saturated       INTEGER,
                    indicator       TEXT,
                    raw_json        TEXT
                );

                CREATE INDEX IF NOT EXISTS idx_meas_session_ts
                    ON measurements(session_id, id DESC);
                CREATE INDEX IF NOT EXISTS idx_meas_entry_id
                    ON measurements(entry_id);
                """
            )
            self._ensure_active_session_locked(conn)

    def _ensure_active_session_locked(self, conn: sqlite3.Connection) -> int:
        row = conn.execute(
            "SELECT id FROM sessions WHERE is_active = 1 ORDER BY id DESC LIMIT 1"
        ).fetchone()
        if row is not None:
            return int(row["id"])

        row = conn.execute("SELECT id FROM sessions ORDER BY id DESC LIMIT 1").fetchone()
        if row is not None:
            sid = int(row["id"])
            conn.execute("UPDATE sessions SET is_active = 1 WHERE id = ?", (sid,))
            return sid

        now = datetime.now()
        default_name = f"Sesi_{now.strftime('%Y%m%d_%H%M')}"
        cur = conn.execute(
            "INSERT INTO sessions (name, notes, created_at, is_active) VALUES (?, ?, ?, 1)",
            (default_name, "Sesi otomatis awal", now.isoformat(timespec="seconds")),
        )
        return int(cur.lastrowid)

    # ------------------------------------------------------------------
    # Manajemen Sesi
    # ------------------------------------------------------------------
    def get_active_session(self) -> Dict[str, Any]:
        with self._lock, self._connect() as conn:
            sid = self._ensure_active_session_locked(conn)
            row = conn.execute(
                """
                SELECT s.id, s.name, s.notes, s.created_at, s.is_active,
                       COUNT(m.id) AS measurement_count,
                       SUM(CASE WHEN m.filename IS NOT NULL AND m.filename != '' THEN 1 ELSE 0 END) AS photo_count,
                       MIN(m.timestamp) AS first_ts,
                       MAX(m.timestamp) AS last_ts
                FROM sessions s
                LEFT JOIN measurements m ON m.session_id = s.id
                WHERE s.id = ?
                GROUP BY s.id
                """,
                (sid,),
            ).fetchone()
            return self._row_to_session(row)

    def list_sessions(self) -> List[Dict[str, Any]]:
        with self._lock, self._connect() as conn:
            self._ensure_active_session_locked(conn)
            rows = conn.execute(
                """
                SELECT s.id, s.name, s.notes, s.created_at, s.is_active,
                       COUNT(m.id) AS measurement_count,
                       SUM(CASE WHEN m.filename IS NOT NULL AND m.filename != '' THEN 1 ELSE 0 END) AS photo_count,
                       MIN(m.timestamp) AS first_ts,
                       MAX(m.timestamp) AS last_ts
                FROM sessions s
                LEFT JOIN measurements m ON m.session_id = s.id
                GROUP BY s.id
                ORDER BY s.is_active DESC, s.id DESC
                """
            ).fetchall()
            return [self._row_to_session(r) for r in rows]

    @staticmethod
    def _row_to_session(row: sqlite3.Row) -> Dict[str, Any]:
        return {
            "id": int(row["id"]),
            "name": row["name"],
            "notes": row["notes"] or "",
            "created_at": row["created_at"],
            "is_active": bool(row["is_active"]),
            "measurement_count": int(row["measurement_count"] or 0),
            "photo_count": int(row["photo_count"] or 0),
            "first_ts": row["first_ts"],
            "last_ts": row["last_ts"],
        }

    def create_session(self, name: str, notes: str = "", activate: bool = True) -> Dict[str, Any]:
        clean_name = str(name or "").strip()[:64]
        if not clean_name:
            clean_name = f"Sesi_{datetime.now().strftime('%Y%m%d_%H%M%S')}"
        clean_notes = str(notes or "").strip()[:240]
        now_iso = datetime.now().isoformat(timespec="seconds")

        with self._lock, self._connect() as conn:
            if activate:
                conn.execute("UPDATE sessions SET is_active = 0")
            cur = conn.execute(
                "INSERT INTO sessions (name, notes, created_at, is_active) VALUES (?, ?, ?, ?)",
                (clean_name, clean_notes, now_iso, 1 if activate else 0),
            )
            sid = int(cur.lastrowid)
            row = conn.execute(
                """
                SELECT s.id, s.name, s.notes, s.created_at, s.is_active,
                       0 AS measurement_count, 0 AS photo_count,
                       NULL AS first_ts, NULL AS last_ts
                FROM sessions s WHERE s.id = ?
                """,
                (sid,),
            ).fetchone()
            return self._row_to_session(row)

    def set_active_session(self, session_id: int) -> Optional[Dict[str, Any]]:
        with self._lock, self._connect() as conn:
            exists = conn.execute("SELECT id FROM sessions WHERE id = ?", (int(session_id),)).fetchone()
            if exists is None:
                return None
            conn.execute("UPDATE sessions SET is_active = 0")
            conn.execute("UPDATE sessions SET is_active = 1 WHERE id = ?", (int(session_id),))
        return self.get_active_session()

    def delete_session(self, session_id: int, delete_files: bool = True) -> bool:
        with self._lock, self._connect() as conn:
            exists = conn.execute("SELECT id FROM sessions WHERE id = ?", (int(session_id),)).fetchone()
            if exists is None:
                return False
            files_to_remove: List[str] = []
            if delete_files:
                rows = conn.execute(
                    "SELECT filename, metadata_file FROM measurements WHERE session_id = ?",
                    (int(session_id),),
                ).fetchall()
                for r in rows:
                    if r["filename"]:
                        files_to_remove.append(str(r["filename"]))
                    if r["metadata_file"]:
                        files_to_remove.append(str(r["metadata_file"]))
            conn.execute("DELETE FROM sessions WHERE id = ?", (int(session_id),))
            self._ensure_active_session_locked(conn)

        root = self.output_dir.resolve()
        for fname in files_to_remove:
            if not fname or Path(fname).name != fname:
                continue
            target = (root / fname).resolve()
            if target.parent == root and target.is_file():
                try:
                    target.unlink(missing_ok=True)
                except OSError:
                    pass
        return True

    # ------------------------------------------------------------------
    # Pencatatan & Pembacaan Data Pengukuran
    # ------------------------------------------------------------------
    def record_measurement(
        self,
        capture_result: Optional[Dict[str, Any]],
        sensor_data: Optional[Dict[str, Any]],
        trigger_source: str = "manual",
    ) -> Dict[str, Any]:
        cap = capture_result if isinstance(capture_result, dict) else {}
        sd = sensor_data if isinstance(sensor_data, dict) else {}

        res_list = cap.get("resolution")
        res_str = (
            f"{res_list[0]}x{res_list[1]}"
            if isinstance(res_list, (list, tuple)) and len(res_list) == 2
            else None
        )
        iso_ts = cap.get("iso_timestamp") or datetime.now().isoformat(timespec="milliseconds")

        def _f(key: str) -> Optional[float]:
            v = sd.get(key)
            if v is None or v == "":
                return None
            try:
                return float(v)
            except (TypeError, ValueError):
                return None

        def _i(key: str) -> Optional[int]:
            v = sd.get(key)
            if v is None or v == "":
                return None
            try:
                return int(v)
            except (TypeError, ValueError):
                return None

        def _s(key: str) -> Optional[str]:
            v = sd.get(key)
            return None if v is None else str(v)

        with self._lock, self._connect() as conn:
            sid = self._ensure_active_session_locked(conn)
            cur = conn.execute(
                """
                INSERT INTO measurements (
                    session_id, timestamp, trigger_source, entry_id,
                    filename, metadata_file, resolution,
                    pH, status, cand, conf, near_de, meaning,
                    L, C, h, R, G, B, rawR, rawG, rawB, rawC,
                    temp_c, rh_pct, pressure_hpa, saturated, indicator, raw_json
                ) VALUES (
                    ?, ?, ?, ?,
                    ?, ?, ?,
                    ?, ?, ?, ?, ?, ?,
                    ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                    ?, ?, ?, ?, ?, ?
                )
                """,
                (
                    sid,
                    iso_ts,
                    str(trigger_source or "manual"),
                    _s("id") or cap.get("entry_id"),
                    cap.get("filename"),
                    cap.get("metadata_file"),
                    res_str,
                    _f("pH"),
                    _s("status"),
                    _s("cand"),
                    _f("conf"),
                    _f("near_de"),
                    _s("meaning"),
                    _f("L"),
                    _f("C"),
                    _f("h"),
                    _i("R"),
                    _i("G"),
                    _i("B"),
                    _i("rawR"),
                    _i("rawG"),
                    _i("rawB"),
                    _i("rawC"),
                    _f("temp_c"),
                    _f("rh_pct"),
                    _f("pressure_hpa"),
                    _i("saturated"),
                    _s("indicator"),
                    json.dumps(sd) if sd else None,
                ),
            )
            return {"measurement_id": int(cur.lastrowid), "session_id": sid}

    def list_measurements(
        self,
        session_id: Optional[int] = None,
        limit: int = 200,
        ascending: bool = False,
    ) -> List[Dict[str, Any]]:
        order = "ASC" if ascending else "DESC"
        lim = max(1, min(int(limit), 5000))
        with self._lock, self._connect() as conn:
            if session_id is not None:
                rows = conn.execute(
                    f"""
                    SELECT m.*, s.name AS session_name
                    FROM measurements m
                    JOIN sessions s ON s.id = m.session_id
                    WHERE m.session_id = ?
                    ORDER BY m.id {order}
                    LIMIT ?
                    """,
                    (int(session_id), lim),
                ).fetchall()
            else:
                rows = conn.execute(
                    f"""
                    SELECT m.*, s.name AS session_name
                    FROM measurements m
                    JOIN sessions s ON s.id = m.session_id
                    ORDER BY m.id {order}
                    LIMIT ?
                    """,
                    (lim,),
                ).fetchall()
            return [dict(r) for r in rows]

    def get_counts(self) -> Dict[str, int]:
        with self._lock, self._connect() as conn:
            total_sessions = int(conn.execute("SELECT COUNT(*) FROM sessions").fetchone()[0])
            total_meas = int(conn.execute("SELECT COUNT(*) FROM measurements").fetchone()[0])
            return {"sessions": total_sessions, "measurements": total_meas}

    # ------------------------------------------------------------------
    # Export CSV & ZIP Paket Lengkap (CSV + Foto + JSON)
    # ------------------------------------------------------------------
    def _build_csv_text(self, rows: List[Dict[str, Any]]) -> str:
        sio = io.StringIO()
        writer = csv.DictWriter(sio, fieldnames=EXPORT_CSV_COLUMNS, extrasaction="ignore")
        writer.writeheader()
        for r in rows:
            clean = {col: ("" if r.get(col) is None else r.get(col)) for col in EXPORT_CSV_COLUMNS}
            writer.writerow(clean)
        return sio.getvalue()

    def export_csv_bytes(self, session_id: Optional[int] = None) -> Tuple[str, bytes]:
        with self._lock, self._connect() as conn:
            if session_id is not None:
                srow = conn.execute(
                    "SELECT name FROM sessions WHERE id = ?", (int(session_id),)
                ).fetchone()
                if srow is None:
                    raise KeyError("Sesi tidak ditemukan")
                slug = _clean_slug(srow["name"], fallback=f"sesi_{session_id}")
                rows = self.list_measurements(session_id=session_id, limit=50000, ascending=True)
                fname = f"freshscan_{slug}.csv"
            else:
                rows = self.list_measurements(session_id=None, limit=50000, ascending=True)
                fname = f"freshscan_semua_data_{datetime.now().strftime('%Y%m%d_%H%M')}.csv"

        # UTF-8 dengan BOM (\ufeff) agar langsung terbaca rapi di Microsoft Excel Windows
        csv_bytes = ("\ufeff" + self._build_csv_text(rows)).encode("utf-8")
        return fname, csv_bytes

    def export_zip_bytes(self, session_id: Optional[int] = None) -> Tuple[str, bytes]:
        with self._lock, self._connect() as conn:
            if session_id is not None:
                srow = conn.execute(
                    "SELECT name FROM sessions WHERE id = ?", (int(session_id),)
                ).fetchone()
                if srow is None:
                    raise KeyError("Sesi tidak ditemukan")
                slug = _clean_slug(srow["name"], fallback=f"sesi_{session_id}")
                rows = self.list_measurements(session_id=session_id, limit=50000, ascending=True)
                zip_name = f"freshscan_{slug}.zip"
                csv_name = f"{slug}_data.csv"
            else:
                ts = datetime.now().strftime("%Y%m%d_%H%M")
                rows = self.list_measurements(session_id=None, limit=50000, ascending=True)
                zip_name = f"freshscan_arsip_{ts}.zip"
                csv_name = f"semua_data_{ts}.csv"

        buf = io.BytesIO()
        root = self.output_dir.resolve()
        added_files: set[str] = set()

        with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr(csv_name, ("\ufeff" + self._build_csv_text(rows)).encode("utf-8"))
            for r in rows:
                for col, folder in (("filename", "photos"), ("metadata_file", "metadata")):
                    fname = r.get(col)
                    if not fname or Path(str(fname)).name != str(fname):
                        continue
                    arc = f"{folder}/{fname}"
                    if arc in added_files:
                        continue
                    fpath = (root / str(fname)).resolve()
                    if fpath.parent == root and fpath.is_file():
                        zf.write(fpath, arcname=arc)
                        added_files.add(arc)

        return zip_name, buf.getvalue()

    def get_disk_usage(self) -> Dict[str, Any]:
        try:
            usage = shutil.disk_usage(str(self.output_dir))
            total_gb = usage.total / (1024**3)
            free_gb = usage.free / (1024**3)
            used_pct = (usage.used / usage.total * 100.0) if usage.total > 0 else 0.0
            return {
                "total_gb": round(total_gb, 2),
                "free_gb": round(free_gb, 2),
                "used_pct": round(used_pct, 1),
            }
        except OSError:
            return {"total_gb": 0.0, "free_gb": 0.0, "used_pct": 0.0}
