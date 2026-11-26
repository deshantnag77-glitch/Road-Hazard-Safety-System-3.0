"""Dual-mode Database & Storage Repository (Supabase Cloud + SQLite Demo Fallback).

- When SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY are configured in `.env`,
  data and uploaded photos are stored in Supabase PostgreSQL + Supabase Storage.
- Otherwise, the system runs in zero-config local Demo Mode using SQLite and local disk.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import requests

from app.config import (
    ANNOTATED_DIR,
    SAMPLE_DIR,
    SQLITE_DB_PATH,
    SUPABASE_CONFIGURED,
    SUPABASE_SERVICE_ROLE_KEY,
    SUPABASE_STORAGE_BUCKET,
    SUPABASE_URL,
    UPLOAD_DIR,
)
from app.services.auth import hash_password
from app.services.geo import haversine_meters

logger = logging.getLogger(__name__)


def _iso_offset(hours_ago: int = 0) -> str:
    return (datetime.now(timezone.utc) - timedelta(hours=hours_ago)).isoformat()


class DatabaseRepository:
    """Unified persistence API supporting both local SQLite and Supabase REST/Storage."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.mode = "supabase" if SUPABASE_CONFIGURED else "sqlite_demo"
        self._init_sqlite()
        self._seed_demo_data_if_empty()

    # ------------------------------------------------------------------
    # SQLite Setup & Schema
    # ------------------------------------------------------------------
    def _get_conn(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(SQLITE_DB_PATH), check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        return conn

    def _init_sqlite(self) -> None:
        with self._get_conn() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS authority_records (
                    authority_id TEXT PRIMARY KEY,
                    department_name TEXT NOT NULL,
                    jurisdiction_area TEXT NOT NULL,
                    official_contact_email TEXT NOT NULL,
                    department_type TEXT NOT NULL,
                    center_lat REAL NOT NULL DEFAULT 21.2514,
                    center_lng REAL NOT NULL DEFAULT 81.6296,
                    active_status INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS app_users (
                    user_id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    email TEXT UNIQUE NOT NULL,
                    password_hash TEXT NOT NULL,
                    role TEXT NOT NULL CHECK (role IN ('citizen', 'authority', 'admin')),
                    authority_id TEXT,
                    created_at TEXT NOT NULL,
                    FOREIGN KEY (authority_id) REFERENCES authority_records(authority_id)
                );

                CREATE TABLE IF NOT EXISTS hazard_reports (
                    report_id TEXT PRIMARY KEY,
                    image_url TEXT NOT NULL,
                    annotated_image_url TEXT,
                    ai_detections TEXT NOT NULL DEFAULT '[]',
                    ai_confidence REAL NOT NULL DEFAULT 0.0,
                    latitude REAL NOT NULL,
                    longitude REAL NOT NULL,
                    gps_accuracy_m REAL,
                    gps_timestamp TEXT,
                    address TEXT NOT NULL DEFAULT '',
                    hazard_type TEXT NOT NULL,
                    severity TEXT NOT NULL,
                    description TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    reporter_id TEXT,
                    reporter_name TEXT NOT NULL DEFAULT 'Citizen Reporter',
                    reporter_email TEXT,
                    status TEXT NOT NULL DEFAULT 'Pending',
                    assigned_authority TEXT,
                    repaired_at TEXT,
                    FOREIGN KEY (assigned_authority) REFERENCES authority_records(authority_id)
                );

                CREATE TABLE IF NOT EXISTS notification_records (
                    notification_id TEXT PRIMARY KEY,
                    report_id TEXT NOT NULL,
                    recipient TEXT NOT NULL,
                    notification_type TEXT NOT NULL,
                    delivery_status TEXT NOT NULL,
                    subject TEXT NOT NULL DEFAULT '',
                    message TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    FOREIGN KEY (report_id) REFERENCES hazard_reports(report_id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS repair_updates (
                    update_id TEXT PRIMARY KEY,
                    report_id TEXT NOT NULL,
                    authority_id TEXT,
                    status TEXT NOT NULL,
                    remarks TEXT NOT NULL DEFAULT '',
                    updated_by TEXT NOT NULL DEFAULT 'System',
                    updated_at TEXT NOT NULL,
                    FOREIGN KEY (report_id) REFERENCES hazard_reports(report_id) ON DELETE CASCADE,
                    FOREIGN KEY (authority_id) REFERENCES authority_records(authority_id)
                );
                """
            )
            # Safe schema migration for existing SQLite databases
            existing_cols = {
                row[1]
                for row in conn.execute("PRAGMA table_info(hazard_reports)").fetchall()
            }
            if "gps_accuracy_m" not in existing_cols:
                conn.execute("ALTER TABLE hazard_reports ADD COLUMN gps_accuracy_m REAL")
            if "gps_timestamp" not in existing_cols:
                conn.execute("ALTER TABLE hazard_reports ADD COLUMN gps_timestamp TEXT")

    def _seed_demo_data_if_empty(self) -> None:
        if self.mode == "supabase":
            # In Supabase mode, avoid overwriting live cloud records
            return

        with self._get_conn() as conn:
            count = conn.execute("SELECT COUNT(*) FROM authority_records").fetchone()[0]
            if count > 0:
                return

            authorities = [
                (
                    "AUTH-PWD-KANKER",
                    "PWD Chhattisgarh — Kanker Division",
                    "Kanker & Charama Corridor (NH-30 South)",
                    "pwd-kanker@demo.roadsafety.local",
                    "Public Works Department (PWD)",
                    20.2719,
                    81.4931,
                    1,
                    _iso_offset(500),
                ),
                (
                    "AUTH-PWD-DHAMTARI",
                    "PWD Chhattisgarh — Dhamtari Subdivision",
                    "Dhamtari & Kurud Highway Section",
                    "pwd-dhamtari@demo.roadsafety.local",
                    "Public Works Department (PWD)",
                    20.7072,
                    81.5498,
                    1,
                    _iso_offset(500),
                ),
                (
                    "AUTH-RMC-RAIPUR",
                    "Raipur Municipal Corporation — Road Maintenance Cell",
                    "Raipur Urban & Abhanpur Approach",
                    "roads-rmc@demo.roadsafety.local",
                    "Municipal Corporation",
                    21.2514,
                    81.6296,
                    1,
                    _iso_offset(500),
                ),
                (
                    "AUTH-NHAI-NH30",
                    "NHAI Project Implementation Unit — NH-30",
                    "National Highway 30 (Kanker–Raipur Corridor)",
                    "piu-nh30@demo.roadsafety.local",
                    "National Highways Authority",
                    20.8800,
                    81.6800,
                    1,
                    _iso_offset(500),
                ),
            ]
            conn.executemany(
                """INSERT INTO authority_records (
                    authority_id, department_name, jurisdiction_area,
                    official_contact_email, department_type, center_lat, center_lng,
                    active_status, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                authorities,
            )

            users = [
                (
                    "USR-CITIZEN-DEMO",
                    "Aarav Verma (Demo Citizen)",
                    "citizen@demo.local",
                    hash_password("Citizen@123"),
                    "citizen",
                    None,
                    _iso_offset(400),
                ),
                (
                    "USR-AUTH-PWD",
                    "Er. R. K. Sahu (PWD Officer)",
                    "authority@pwd-demo.gov.in",
                    hash_password("Authority@123"),
                    "authority",
                    "AUTH-PWD-KANKER",
                    _iso_offset(400),
                ),
                (
                    "USR-ADMIN-SYS",
                    "State Road Safety Nodal Admin",
                    "admin@roadsafety.demo",
                    hash_password("Admin@123"),
                    "admin",
                    "AUTH-NHAI-NH30",
                    _iso_offset(400),
                ),
            ]
            conn.executemany(
                """INSERT INTO app_users (
                    user_id, name, email, password_hash, role, authority_id, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)""",
                users,
            )

            sample_img_a = (
                "/sample-images/sample_pothole.jpg"
                if (SAMPLE_DIR / "sample_pothole.jpg").is_file()
                else ""
            )
            sample_img_b = (
                "/sample-images/sample_india_road.jpg"
                if (SAMPLE_DIR / "sample_india_road.jpg").is_file()
                else sample_img_a
            )

            demo_reports = [
                (
                    "RH-2026-1001",
                    sample_img_a,
                    sample_img_b,
                    json.dumps(
                        [
                            {
                                "model_source": "YOLOv8m-Road",
                                "raw_class": "Pothole",
                                "mapped_category": "Pothole",
                                "confidence": 0.87,
                                "bbox": [140, 220, 340, 360],
                                "area_ratio": 0.068,
                            }
                        ]
                    ),
                    0.87,
                    20.3420,
                    81.5085,
                    "NH-30 Northbound near Kanker Bypass Km 6",
                    "Pothole",
                    "Critical",
                    "Deep cluster of water-filled potholes on the left lane causing sudden braking near Kanker exit.",
                    _iso_offset(36),
                    "USR-CITIZEN-DEMO",
                    "Aarav Verma (Demo Citizen)",
                    "citizen@demo.local",
                    "Assigned",
                    "AUTH-PWD-KANKER",
                    None,
                ),
                (
                    "RH-2026-1002",
                    sample_img_b,
                    sample_img_b,
                    json.dumps(
                        [
                            {
                                "model_source": "YOLOv8s-CrackPothole",
                                "raw_class": "Alligator Crack",
                                "mapped_category": "Broken Road",
                                "confidence": 0.81,
                                "bbox": [95, 240, 410, 390],
                                "area_ratio": 0.095,
                            }
                        ]
                    ),
                    0.81,
                    20.4833,
                    81.5333,
                    "NH-30 Charama Market Approach Road",
                    "Broken Road",
                    "High",
                    "Severe alligator cracking and broken asphalt edge near Charama bus stand.",
                    _iso_offset(28),
                    "USR-CITIZEN-DEMO",
                    "Aarav Verma (Demo Citizen)",
                    "citizen@demo.local",
                    "In Progress",
                    "AUTH-PWD-KANKER",
                    None,
                ),
                (
                    "RH-2026-1003",
                    sample_img_a,
                    sample_img_a,
                    "[]",
                    0.0,
                    20.7072,
                    81.5498,
                    "Dhamtari Bypass Junction, NH-30",
                    "Waterlogging",
                    "Medium",
                    "Blocked roadside storm drain causing standing water across two-wheeler lane.",
                    _iso_offset(20),
                    "USR-CITIZEN-DEMO",
                    "Priya Deshmukh",
                    "priya@demo.local",
                    "Verified",
                    "AUTH-PWD-DHAMTARI",
                    None,
                ),
                (
                    "RH-2026-1004",
                    sample_img_b,
                    sample_img_b,
                    json.dumps(
                        [
                            {
                                "model_source": "YOLOv8m-Road",
                                "raw_class": "Crack-Severe",
                                "mapped_category": "Road Damage",
                                "confidence": 0.78,
                                "bbox": [120, 190, 380, 330],
                                "area_ratio": 0.055,
                            }
                        ]
                    ),
                    0.78,
                    21.0574,
                    81.7478,
                    "Abhanpur Toll Plaza Service Lane, NH-30",
                    "Road Damage",
                    "High",
                    "Longitudinal pavement settlement and sharp edge drop-off along service lane.",
                    _iso_offset(12),
                    "USR-CITIZEN-DEMO",
                    "Rohan Tiwari",
                    "rohan@demo.local",
                    "Pending",
                    "AUTH-NHAI-NH30",
                    None,
                ),
                (
                    "RH-2026-1005",
                    sample_img_a,
                    sample_img_a,
                    "[]",
                    0.0,
                    21.2020,
                    81.6550,
                    "Pachpedi Naka Flyover Ramp, Raipur",
                    "Dangerous Obstruction",
                    "High",
                    "Unmarked construction debris and broken concrete barrier encroaching left lane.",
                    _iso_offset(6),
                    "USR-CITIZEN-DEMO",
                    "Neha Patel",
                    "neha@demo.local",
                    "Pending",
                    "AUTH-RMC-RAIPUR",
                    None,
                ),
                (
                    "RH-2026-1006",
                    sample_img_b,
                    sample_img_b,
                    json.dumps(
                        [
                            {
                                "model_source": "YOLOv8m-Road",
                                "raw_class": "Pothole",
                                "mapped_category": "Pothole",
                                "confidence": 0.84,
                                "bbox": [160, 210, 320, 340],
                                "area_ratio": 0.044,
                            }
                        ]
                    ),
                    0.84,
                    21.2425,
                    81.6350,
                    "Telibandha Ring Road East, Raipur",
                    "Pothole",
                    "Low",
                    "Minor pothole patched with hot-mix asphalt by RMC team.",
                    _iso_offset(72),
                    "USR-CITIZEN-DEMO",
                    "Aarav Verma (Demo Citizen)",
                    "citizen@demo.local",
                    "Resolved",
                    "AUTH-RMC-RAIPUR",
                    _iso_offset(14),
                ),
            ]

            conn.executemany(
                """INSERT INTO hazard_reports (
                    report_id, image_url, annotated_image_url, ai_detections, ai_confidence,
                    latitude, longitude, address, hazard_type, severity, description,
                    created_at, reporter_id, reporter_name, reporter_email,
                    status, assigned_authority, repaired_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                demo_reports,
            )

            updates = [
                (
                    "UPD-1001-1",
                    "RH-2026-1001",
                    "AUTH-PWD-KANKER",
                    "Pending",
                    "Citizen hazard report logged with AI pothole confirmation.",
                    "System",
                    _iso_offset(36),
                ),
                (
                    "UPD-1001-2",
                    "RH-2026-1001",
                    "AUTH-PWD-KANKER",
                    "Assigned",
                    "Assigned to Kanker NH-30 Sub-Engineer patch crew for immediate cold-mix fill.",
                    "Er. R. K. Sahu (PWD Officer)",
                    _iso_offset(24),
                ),
                (
                    "UPD-1002-1",
                    "RH-2026-1002",
                    "AUTH-PWD-KANKER",
                    "In Progress",
                    "Milling and resurfacing crew mobilized at Charama approach.",
                    "Er. R. K. Sahu (PWD Officer)",
                    _iso_offset(10),
                ),
                (
                    "UPD-1006-1",
                    "RH-2026-1006",
                    "AUTH-RMC-RAIPUR",
                    "Resolved",
                    "Asphalt patching completed and inspected.",
                    "State Road Safety Nodal Admin",
                    _iso_offset(14),
                ),
            ]
            conn.executemany(
                """INSERT INTO repair_updates (
                    update_id, report_id, authority_id, status, remarks, updated_by, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)""",
                updates,
            )

            notifs = [
                (
                    "NTF-1001",
                    "RH-2026-1001",
                    "pwd-kanker@demo.roadsafety.local",
                    "authority_email_demo",
                    "demo_queued",
                    "[Road Hazard Critical] Pothole (RH-2026-1001)",
                    "Demo notification queued for PWD Chhattisgarh — Kanker Division.",
                    _iso_offset(36),
                ),
                (
                    "NTF-1004",
                    "RH-2026-1004",
                    "piu-nh30@demo.roadsafety.local",
                    "authority_email_demo",
                    "demo_queued",
                    "[Road Hazard High] Road Damage (RH-2026-1004)",
                    "Demo notification queued for NHAI Project Implementation Unit — NH-30.",
                    _iso_offset(12),
                ),
                (
                    "NTF-1005",
                    "RH-2026-1005",
                    "roads-rmc@demo.roadsafety.local",
                    "authority_email_demo",
                    "demo_queued",
                    "[Road Hazard High] Dangerous Obstruction (RH-2026-1005)",
                    "Demo notification queued for Raipur Municipal Corporation.",
                    _iso_offset(6),
                ),
            ]
            conn.executemany(
                """INSERT INTO notification_records (
                    notification_id, report_id, recipient, notification_type,
                    delivery_status, subject, message, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                notifs,
            )

    # ------------------------------------------------------------------
    # Supabase REST Helpers
    # ------------------------------------------------------------------
    def _sb_headers(self) -> dict[str, str]:
        return {
            "apikey": SUPABASE_SERVICE_ROLE_KEY,
            "Authorization": f"Bearer {SUPABASE_SERVICE_ROLE_KEY}",
            "Content-Type": "application/json",
            "Prefer": "return=representation",
        }

    def _sb_request(
        self, method: str, table: str, params: dict[str, Any] | None = None, json_data: Any = None
    ) -> Any:
        url = f"{SUPABASE_URL}/rest/v1/{table}"
        resp = requests.request(
            method, url, headers=self._sb_headers(), params=params, json=json_data, timeout=10
        )
        if not resp.ok:
            raise RuntimeError(f"Supabase {method} {table} error ({resp.status_code}): {resp.text}")
        return resp.json() if resp.text else []

    def upload_image(self, local_path: Path, subfolder: str = "uploads") -> str:
        """Store image in Supabase Storage if configured, else serve from local /media/."""
        if self.mode == "supabase":
            object_path = f"{subfolder}/{local_path.name}"
            upload_url = f"{SUPABASE_URL}/storage/v1/object/{SUPABASE_STORAGE_BUCKET}/{object_path}"
            ext = local_path.suffix.lower()
            mime_map = {
                ".png": "image/png",
                ".webp": "image/webp",
                ".bmp": "image/bmp",
            }
            headers = {
                "apikey": SUPABASE_SERVICE_ROLE_KEY,
                "Authorization": f"Bearer {SUPABASE_SERVICE_ROLE_KEY}",
                "Content-Type": mime_map.get(ext, "image/jpeg"),
                "x-upsert": "true",
            }
            with open(local_path, "rb") as f:
                resp = requests.post(upload_url, headers=headers, data=f.read(), timeout=15)
            if resp.ok:
                return f"{SUPABASE_URL}/storage/v1/object/public/{SUPABASE_STORAGE_BUCKET}/{object_path}"
            logger.warning("Supabase Storage upload failed (%s), falling back to local URL.", resp.text)

        return f"/media/{subfolder}/{local_path.name}"

    # ------------------------------------------------------------------
    # Authority Queries
    # ------------------------------------------------------------------
    def list_authorities(self) -> list[dict[str, Any]]:
        if self.mode == "supabase":
            return self._sb_request("GET", "authority_records", params={"order": "department_name.asc"})
        with self._get_conn() as conn:
            rows = conn.execute(
                "SELECT * FROM authority_records ORDER BY department_name ASC"
            ).fetchall()
            return [dict(r) for r in rows]

    def get_authority(self, authority_id: str | None) -> dict[str, Any] | None:
        if not authority_id:
            return None
        if self.mode == "supabase":
            rows = self._sb_request(
                "GET", "authority_records", params={"authority_id": f"eq.{authority_id}"}
            )
            return rows[0] if rows else None
        with self._get_conn() as conn:
            row = conn.execute(
                "SELECT * FROM authority_records WHERE authority_id = ?", (authority_id,)
            ).fetchone()
            return dict(row) if row else None

    def find_nearest_authority(self, lat: float, lng: float) -> dict[str, Any] | None:
        authorities = [a for a in self.list_authorities() if a.get("active_status")]
        if not authorities:
            return None
        return min(
            authorities,
            key=lambda a: haversine_meters(lat, lng, float(a["center_lat"]), float(a["center_lng"])),
        )

    # ------------------------------------------------------------------
    # User Queries
    # ------------------------------------------------------------------
    def get_user_by_email(self, email: str) -> dict[str, Any] | None:
        clean_email = email.strip().lower()
        if self.mode == "supabase":
            rows = self._sb_request("GET", "app_users", params={"email": f"eq.{clean_email}"})
            return rows[0] if rows else None
        with self._get_conn() as conn:
            row = conn.execute(
                "SELECT * FROM app_users WHERE lower(email) = ?", (clean_email,)
            ).fetchone()
            return dict(row) if row else None

    def create_user(
        self,
        name: str,
        email: str,
        password_hash: str,
        role: str = "citizen",
        authority_id: str | None = None,
    ) -> dict[str, Any]:
        user = {
            "user_id": f"USR-{uuid.uuid4().hex[:10].upper()}",
            "name": name.strip(),
            "email": email.strip().lower(),
            "password_hash": password_hash,
            "role": role,
            "authority_id": authority_id,
            "created_at": _iso_offset(0),
        }
        if self.mode == "supabase":
            self._sb_request("POST", "app_users", json_data=user)
            return user
        with self._get_conn() as conn:
            conn.execute(
                """INSERT INTO app_users (
                    user_id, name, email, password_hash, role, authority_id, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (
                    user["user_id"],
                    user["name"],
                    user["email"],
                    user["password_hash"],
                    user["role"],
                    user["authority_id"],
                    user["created_at"],
                ),
            )
        return user

    # ------------------------------------------------------------------
    # Hazard Reports
    # ------------------------------------------------------------------
    @staticmethod
    def _normalize_report_row(row: dict[str, Any], auth_map: dict[str, dict[str, Any]]) -> dict[str, Any]:
        item = dict(row)
        raw_det = item.get("ai_detections")
        if isinstance(raw_det, str):
            try:
                item["ai_detections"] = json.loads(raw_det)
            except json.JSONDecodeError:
                item["ai_detections"] = []
        auth = auth_map.get(item.get("assigned_authority") or "")
        item["authority_name"] = auth["department_name"] if auth else "Unassigned"
        item["authority_jurisdiction"] = auth["jurisdiction_area"] if auth else ""
        return item

    def list_reports(
        self,
        severity: str | None = None,
        hazard_type: str | None = None,
        status: str | None = None,
        authority_id: str | None = None,
        reporter_id: str | None = None,
        area_query: str | None = None,
    ) -> list[dict[str, Any]]:
        auth_map = {a["authority_id"]: a for a in self.list_authorities()}
        if self.mode == "supabase":
            params: dict[str, Any] = {"order": "created_at.desc"}
            if severity:
                params["severity"] = f"eq.{severity}"
            if hazard_type:
                params["hazard_type"] = f"eq.{hazard_type}"
            if status:
                params["status"] = f"eq.{status}"
            if authority_id:
                params["assigned_authority"] = f"eq.{authority_id}"
            if reporter_id:
                params["reporter_id"] = f"eq.{reporter_id}"
            rows = self._sb_request("GET", "hazard_reports", params=params)
        else:
            clauses: list[str] = []
            values: list[Any] = []
            if severity:
                clauses.append("severity = ?")
                values.append(severity)
            if hazard_type:
                clauses.append("hazard_type = ?")
                values.append(hazard_type)
            if status:
                clauses.append("status = ?")
                values.append(status)
            if authority_id:
                clauses.append("assigned_authority = ?")
                values.append(authority_id)
            if reporter_id:
                clauses.append("reporter_id = ?")
                values.append(reporter_id)
            where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
            with self._get_conn() as conn:
                rows = [
                    dict(r)
                    for r in conn.execute(
                        f"SELECT * FROM hazard_reports {where} ORDER BY created_at DESC",
                        values,
                    ).fetchall()
                ]

        normalized = [self._normalize_report_row(r, auth_map) for r in rows]
        if area_query:
            q = area_query.strip().lower()
            normalized = [
                r
                for r in normalized
                if q in (r.get("address") or "").lower()
                or q in (r.get("authority_name") or "").lower()
                or q in (r.get("authority_jurisdiction") or "").lower()
                or q in (r.get("report_id") or "").lower()
            ]
        return normalized

    def get_report(self, report_id: str) -> dict[str, Any] | None:
        clean_id = report_id.strip().upper()
        auth_map = {a["authority_id"]: a for a in self.list_authorities()}
        if self.mode == "supabase":
            rows = self._sb_request("GET", "hazard_reports", params={"report_id": f"eq.{clean_id}"})
            if not rows:
                return None
            report = self._normalize_report_row(rows[0], auth_map)
        else:
            with self._get_conn() as conn:
                row = conn.execute(
                    "SELECT * FROM hazard_reports WHERE upper(report_id) = ?", (clean_id,)
                ).fetchone()
                if not row:
                    return None
                report = self._normalize_report_row(dict(row), auth_map)

        report["repair_updates"] = self.list_repair_updates(report["report_id"])
        report["notifications"] = self.list_notifications(report_id=report["report_id"])
        return report

    def create_report(self, data: dict[str, Any]) -> dict[str, Any]:
        report_id = f"RH-{datetime.now(timezone.utc).strftime('%Y')}-{uuid.uuid4().hex[:6].upper()}"
        created_at = _iso_offset(0)
        record = {
            "report_id": report_id,
            "image_url": data["image_url"],
            "annotated_image_url": data.get("annotated_image_url"),
            "ai_detections": data.get("ai_detections", []),
            "ai_confidence": float(data.get("ai_confidence", 0.0)),
            "latitude": float(data["latitude"]),
            "longitude": float(data["longitude"]),
            "gps_accuracy_m": (
                float(data["gps_accuracy_m"])
                if data.get("gps_accuracy_m") is not None
                else None
            ),
            "gps_timestamp": (data.get("gps_timestamp") or "").strip() or None,
            "address": data.get("address", "").strip(),
            "hazard_type": data["hazard_type"],
            "severity": data["severity"],
            "description": data.get("description", "").strip(),
            "created_at": created_at,
            "reporter_id": data.get("reporter_id"),
            "reporter_name": data.get("reporter_name") or "Citizen Reporter",
            "reporter_email": data.get("reporter_email"),
            "status": "Pending",
            "assigned_authority": data.get("assigned_authority"),
            "repaired_at": None,
        }

        if self.mode == "supabase":
            self._sb_request("POST", "hazard_reports", json_data=record)
        else:
            with self._get_conn() as conn:
                conn.execute(
                    """INSERT INTO hazard_reports (
                        report_id, image_url, annotated_image_url, ai_detections, ai_confidence,
                        latitude, longitude, gps_accuracy_m, gps_timestamp,
                        address, hazard_type, severity, description,
                        created_at, reporter_id, reporter_name, reporter_email,
                        status, assigned_authority, repaired_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        record["report_id"],
                        record["image_url"],
                        record["annotated_image_url"],
                        json.dumps(record["ai_detections"]),
                        record["ai_confidence"],
                        record["latitude"],
                        record["longitude"],
                        record["gps_accuracy_m"],
                        record["gps_timestamp"],
                        record["address"],
                        record["hazard_type"],
                        record["severity"],
                        record["description"],
                        record["created_at"],
                        record["reporter_id"],
                        record["reporter_name"],
                        record["reporter_email"],
                        record["status"],
                        record["assigned_authority"],
                        record["repaired_at"],
                    ),
                )

        self.create_repair_update(
            report_id=report_id,
            authority_id=record["assigned_authority"],
            status="Pending",
            remarks="Hazard report submitted and routed to relevant road authority.",
            updated_by=record["reporter_name"],
        )
        return self.get_report(report_id) or record

    def update_report_status(
        self,
        report_id: str,
        new_status: str,
        assigned_authority: str | None,
        remarks: str,
        updated_by: str,
    ) -> dict[str, Any] | None:
        existing = self.get_report(report_id)
        if not existing:
            return None

        repaired_at = _iso_offset(0) if new_status == "Resolved" else existing.get("repaired_at")
        if new_status != "Resolved":
            repaired_at = None

        auth_id = assigned_authority if assigned_authority is not None else existing.get("assigned_authority")

        if self.mode == "supabase":
            self._sb_request(
                "PATCH",
                "hazard_reports",
                params={"report_id": f"eq.{existing['report_id']}"},
                json_data={
                    "status": new_status,
                    "assigned_authority": auth_id,
                    "repaired_at": repaired_at,
                },
            )
        else:
            with self._get_conn() as conn:
                conn.execute(
                    """UPDATE hazard_reports
                       SET status = ?, assigned_authority = ?, repaired_at = ?
                       WHERE report_id = ?""",
                    (new_status, auth_id, repaired_at, existing["report_id"]),
                )

        self.create_repair_update(
            report_id=existing["report_id"],
            authority_id=auth_id,
            status=new_status,
            remarks=remarks.strip() or f"Status updated to {new_status}.",
            updated_by=updated_by,
        )
        return self.get_report(existing["report_id"])

    # ------------------------------------------------------------------
    # Repair Updates & Notifications
    # ------------------------------------------------------------------
    def create_repair_update(
        self,
        report_id: str,
        authority_id: str | None,
        status: str,
        remarks: str,
        updated_by: str,
    ) -> dict[str, Any]:
        upd = {
            "update_id": f"UPD-{uuid.uuid4().hex[:10].upper()}",
            "report_id": report_id,
            "authority_id": authority_id,
            "status": status,
            "remarks": remarks,
            "updated_by": updated_by,
            "updated_at": _iso_offset(0),
        }
        if self.mode == "supabase":
            self._sb_request("POST", "repair_updates", json_data=upd)
        else:
            with self._get_conn() as conn:
                conn.execute(
                    """INSERT INTO repair_updates (
                        update_id, report_id, authority_id, status, remarks, updated_by, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)""",
                    (
                        upd["update_id"],
                        upd["report_id"],
                        upd["authority_id"],
                        upd["status"],
                        upd["remarks"],
                        upd["updated_by"],
                        upd["updated_at"],
                    ),
                )
        return upd

    def list_repair_updates(self, report_id: str) -> list[dict[str, Any]]:
        if self.mode == "supabase":
            return self._sb_request(
                "GET",
                "repair_updates",
                params={"report_id": f"eq.{report_id}", "order": "updated_at.asc"},
            )
        with self._get_conn() as conn:
            rows = conn.execute(
                "SELECT * FROM repair_updates WHERE report_id = ? ORDER BY updated_at ASC",
                (report_id,),
            ).fetchall()
            return [dict(r) for r in rows]

    def create_notification(self, record: dict[str, Any]) -> dict[str, Any]:
        if self.mode == "supabase":
            self._sb_request("POST", "notification_records", json_data=record)
            return record
        with self._get_conn() as conn:
            conn.execute(
                """INSERT INTO notification_records (
                    notification_id, report_id, recipient, notification_type,
                    delivery_status, subject, message, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    record["notification_id"],
                    record["report_id"],
                    record["recipient"],
                    record["notification_type"],
                    record["delivery_status"],
                    record.get("subject", ""),
                    record.get("message", ""),
                    record["created_at"],
                ),
            )
        return record

    def list_notifications(self, report_id: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        if self.mode == "supabase":
            params: dict[str, Any] = {"order": "created_at.desc", "limit": str(limit)}
            if report_id:
                params["report_id"] = f"eq.{report_id}"
            return self._sb_request("GET", "notification_records", params=params)
        with self._get_conn() as conn:
            if report_id:
                rows = conn.execute(
                    "SELECT * FROM notification_records WHERE report_id = ? ORDER BY created_at DESC LIMIT ?",
                    (report_id, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM notification_records ORDER BY created_at DESC LIMIT ?",
                    (limit,),
                ).fetchall()
            return [dict(r) for r in rows]

    # ------------------------------------------------------------------
    # Dashboard Analytics (Real DB counts only)
    # ------------------------------------------------------------------
    def get_summary_stats(self) -> dict[str, Any]:
        reports = self.list_reports()
        total = len(reports)
        pending = sum(1 for r in reports if r["status"] == "Pending")
        verified = sum(1 for r in reports if r["status"] == "Verified")
        assigned = sum(1 for r in reports if r["status"] == "Assigned")
        in_progress = sum(1 for r in reports if r["status"] == "In Progress")
        resolved = sum(1 for r in reports if r["status"] == "Resolved")
        rejected = sum(1 for r in reports if r["status"] == "Rejected")
        high_priority = sum(
            1
            for r in reports
            if r["severity"] in ("High", "Critical")
            and r["status"] not in ("Resolved", "Rejected")
        )

        by_category: dict[str, int] = {}
        by_severity: dict[str, int] = {}
        for r in reports:
            by_category[r["hazard_type"]] = by_category.get(r["hazard_type"], 0) + 1
            by_severity[r["severity"]] = by_severity.get(r["severity"], 0) + 1

        return {
            "total_reports": total,
            "pending_reports": pending,
            "verified_reports": verified,
            "assigned_reports": assigned,
            "in_progress_repairs": in_progress,
            "resolved_reports": resolved,
            "rejected_reports": rejected,
            "high_priority_reports": high_priority,
            "active_hazards": total - resolved - rejected,
            "by_category": by_category,
            "by_severity": by_severity,
        }


db = DatabaseRepository()
