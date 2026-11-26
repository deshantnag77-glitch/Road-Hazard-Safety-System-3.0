"""ROAD HAZARD SAFETY SYSTEM — FastAPI Application."""

from __future__ import annotations

import logging
import os
import threading
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import uvicorn
from fastapi import Depends, FastAPI, File, Form, HTTPException, Query, Response, UploadFile, status
from fastapi.concurrency import run_in_threadpool
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from PIL import Image
from pydantic import BaseModel, Field

from app.config import (
    ALLOWED_IMAGE_EXTENSIONS,
    ANNOTATED_DIR,
    APP_NAME,
    BASE_DIR,
    DEFAULT_ALERT_RADIUS_METERS,
    GOOGLE_MAPS_API_KEY,
    HAZARD_CATEGORIES,
    MAX_UPLOAD_BYTES,
    REPORT_STATUSES,
    SAMPLE_DIR,
    SEVERITY_LEVELS,
    SUPABASE_CONFIGURED,
    UPLOAD_DIR,
)
from app.services.auth import (
    create_access_token,
    get_optional_user,
    hash_password,
    require_authenticated_user,
    require_authority_user,
    verify_password,
)
from app.services.database import db
from app.services.detector import detector
from app.services.geo import (
    compute_route,
    discover_nearby_places,
    evaluate_nearby_hazards,
    haversine_meters,
    reverse_geocode,
    search_places,
)
from app.services.notifications import dispatch_authority_notification, integration_capabilities

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

STATIC_DIR = BASE_DIR / "app" / "static"


@asynccontextmanager
async def lifespan(_app: FastAPI):
    # Preload YOLOv8 models in a background thread so server binds port immediately
    # and the first AI image scan does not stall waiting on model loading.
    threading.Thread(target=detector.ensure_loaded, daemon=True).start()
    yield


app = FastAPI(
    title=f"{APP_NAME} — Community Reporting, 500m Alerts & Repair Tracking",
    description="Community-based AI road hazard reporting, 500m route safety alerts, and PWD/Municipal repair tracking.",
    version="2.1.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origin_regex=".*",
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# ------------------------------------------------------------------
# Pydantic Schemas
# ------------------------------------------------------------------
class RegisterRequest(BaseModel):
    name: str = Field(..., min_length=2, max_length=100)
    email: str = Field(..., min_length=5, max_length=160)
    password: str = Field(..., min_length=6, max_length=128)


class LoginRequest(BaseModel):
    email: str = Field(..., min_length=3, max_length=160)
    password: str = Field(..., min_length=1, max_length=128)


class NearbyAlertCheckRequest(BaseModel):
    latitude: float = Field(..., ge=-90.0, le=90.0)
    longitude: float = Field(..., ge=-180.0, le=180.0)
    radius_m: float = Field(default=DEFAULT_ALERT_RADIUS_METERS, ge=50.0, le=5000.0)
    heading_deg: float | None = Field(default=None, ge=0.0, le=360.0)
    route_polyline: list[list[float]] | None = None


class RoutePlanRequest(BaseModel):
    start: str = Field(..., min_length=2, max_length=200)
    destination: str = Field(..., min_length=2, max_length=200)
    corridor_width_m: float = Field(default=1500.0, ge=100.0, le=10000.0)


class AuthorityReportUpdateRequest(BaseModel):
    status: str
    assigned_authority: str | None = None
    remarks: str = Field(default="", max_length=1000)


class DescribeHazardRequest(BaseModel):
    detections: list[dict[str, Any]] = Field(default_factory=list)
    suggested_category: str = ""
    suggested_severity: str = ""
    address: str = ""


# ------------------------------------------------------------------
# Image Validation Helper
# ------------------------------------------------------------------
CONTENT_TYPE_EXT_MAP = {
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
    "image/bmp": ".bmp",
}


async def _save_validated_upload(upload: UploadFile) -> Path:
    content = await upload.read()
    if not content:
        raise HTTPException(status_code=400, detail="Uploaded image file is empty.")
    if len(content) > MAX_UPLOAD_BYTES:
        raise HTTPException(
            status_code=413,
            detail=f"Image exceeds maximum size of {MAX_UPLOAD_BYTES // (1024 * 1024)} MB.",
        )

    ext = Path(upload.filename or "").suffix.lower()
    if not ext and upload.content_type:
        ext = CONTENT_TYPE_EXT_MAP.get(upload.content_type.lower().split(";")[0].strip(), "")
    if ext and ext not in ALLOWED_IMAGE_EXTENSIONS:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported file type '{ext}'. Allowed: JPG, JPEG, PNG, WEBP, BMP.",
        )
    if not ext:
        ext = ".jpg"

    filename = f"hazard_{uuid.uuid4().hex[:12]}{ext}"
    dest = UPLOAD_DIR / filename
    dest.write_bytes(content)

    # Verify image integrity via Pillow (prevents spoofed non-image payloads)
    try:
        with Image.open(dest) as img:
            img.verify()
    except Exception:
        dest.unlink(missing_ok=True)
        raise HTTPException(status_code=400, detail="File is not a valid image (JPG, PNG, WEBP, or BMP).")

    return dest


# ------------------------------------------------------------------
# System & Config Info (Public, Safe — No Secrets Exposed)
# ------------------------------------------------------------------
@app.get("/api/system/info")
def system_info() -> dict[str, Any]:
    return {
        "app_name": APP_NAME,
        "database_mode": db.mode,
        "supabase_configured": SUPABASE_CONFIGURED,
        "notifications": integration_capabilities(),
        "google_maps_key_configured": bool(GOOGLE_MAPS_API_KEY),
        "google_maps_honest_note": (
            "Consumer Google Maps app does NOT support injecting third-party hazard alerts via public API. "
            "This system provides an OpenStreetMap/Leaflet hazard map, route corridor scanner, and 500m GPS ahead alerts. "
            "Building a native app with custom turn-by-turn alerts on Google Maps requires Google Navigation SDK licensing."
        ),
        "ai_detector": detector.status(),
        "enums": {
            "categories": HAZARD_CATEGORIES,
            "severities": SEVERITY_LEVELS,
            "statuses": REPORT_STATUSES,
            "default_alert_radius_m": DEFAULT_ALERT_RADIUS_METERS,
        },
        "stats": db.get_summary_stats(),
    }


# ------------------------------------------------------------------
# Authentication Endpoints
# ------------------------------------------------------------------
@app.post("/api/auth/register")
def register(payload: RegisterRequest, response: Response) -> dict[str, Any]:
    if "@" not in payload.email:
        raise HTTPException(status_code=400, detail="Please enter a valid email address.")
    if db.get_user_by_email(payload.email):
        raise HTTPException(status_code=409, detail="An account with this email already exists.")

    user = db.create_user(
        name=payload.name,
        email=payload.email,
        password_hash=hash_password(payload.password),
        role="citizen",
    )
    token = create_access_token(user)
    response.set_cookie("rh_token", token, httponly=True, samesite="lax", max_age=86400)
    return {
        "token": token,
        "user": {
            "user_id": user["user_id"],
            "name": user["name"],
            "email": user["email"],
            "role": user["role"],
            "authority_id": user.get("authority_id"),
        },
    }


@app.post("/api/auth/login")
def login(payload: LoginRequest, response: Response) -> dict[str, Any]:
    user = db.get_user_by_email(payload.email)
    if not user or not verify_password(payload.password, user["password_hash"]):
        raise HTTPException(status_code=401, detail="Invalid email or password.")

    token = create_access_token(user)
    response.set_cookie("rh_token", token, httponly=True, samesite="lax", max_age=86400)
    return {
        "token": token,
        "user": {
            "user_id": user["user_id"],
            "name": user["name"],
            "email": user["email"],
            "role": user["role"],
            "authority_id": user.get("authority_id"),
        },
    }


@app.post("/api/auth/logout")
def logout(response: Response) -> dict[str, str]:
    response.delete_cookie("rh_token")
    return {"message": "Signed out."}


@app.get("/api/auth/me")
def me(user: dict[str, Any] | None = Depends(get_optional_user)) -> dict[str, Any]:
    if not user:
        return {"authenticated": False, "user": None}
    return {
        "authenticated": True,
        "user": {
            "user_id": user["sub"],
            "name": user["name"],
            "email": user["email"],
            "role": user["role"],
            "authority_id": user.get("authority_id"),
        },
    }


# ------------------------------------------------------------------
# AI Road Hazard Image Analysis
# ------------------------------------------------------------------
@app.post("/api/ai/analyze")
async def analyze_hazard_photo(image: UploadFile = File(...)) -> dict[str, Any]:
    """Run road-hazard-only YOLOv8 inference on an uploaded photo."""
    saved_path = await _save_validated_upload(image)
    try:
        analysis = await run_in_threadpool(detector.analyze_image, saved_path, True)
    except ValueError as exc:
        saved_path.unlink(missing_ok=True)
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        logger.exception("AI detection error")
        raise HTTPException(status_code=500, detail=f"AI detection failed: {exc}")

    return {
        "uploaded_filename": saved_path.name,
        "preview_url": f"/media/uploads/{saved_path.name}",
        "annotated_url": (
            f"/media/annotated/{analysis['annotated_filename']}"
            if analysis.get("annotated_filename")
            else None
        ),
        "detections": analysis["detections"],
        "detection_count": analysis["detection_count"],
        "top_confidence": analysis["top_confidence"],
        "suggested_category": analysis["suggested_category"],
        "suggested_severity": analysis["suggested_severity"],
    }


@app.post("/api/ai/describe")
async def describe_hazard_from_detections(payload: DescribeHazardRequest) -> dict[str, Any]:
    """Generate a concise factual description from real AI detections without fabricating."""
    return await run_in_threadpool(
        detector.generate_short_description,
        payload.detections,
        payload.suggested_category,
        payload.suggested_severity,
        payload.address,
    )


# ------------------------------------------------------------------
# Geocoding, Local Place Search & POI Discovery
# ------------------------------------------------------------------
@app.get("/api/geo/search")
async def geo_search(
    q: str = Query(..., min_length=1, max_length=200),
    lat: float | None = Query(default=None, ge=-90.0, le=90.0),
    lng: float | None = Query(default=None, ge=-180.0, le=180.0),
    limit: int = Query(default=8, ge=1, le=15),
) -> dict[str, Any]:
    return await run_in_threadpool(search_places, q, lat, lng, limit)


@app.get("/api/geo/reverse")
async def geo_reverse(
    lat: float = Query(..., ge=-90.0, le=90.0),
    lng: float = Query(..., ge=-180.0, le=180.0),
) -> dict[str, Any]:
    return await run_in_threadpool(reverse_geocode, lat, lng)


@app.get("/api/geo/nearby-places")
async def geo_nearby_places(
    lat: float = Query(..., ge=-90.0, le=90.0),
    lng: float = Query(..., ge=-180.0, le=180.0),
    radius_m: int = Query(default=1200, ge=200, le=2000),
) -> dict[str, Any]:
    return await run_in_threadpool(discover_nearby_places, lat, lng, radius_m)


# ------------------------------------------------------------------
# Citizen Hazard Reporting & Public Map APIs
# ------------------------------------------------------------------
@app.get("/api/authorities")
def list_authorities() -> list[dict[str, Any]]:
    return db.list_authorities()


@app.get("/api/reports")
def list_reports(
    severity: str | None = Query(default=None),
    hazard_type: str | None = Query(default=None),
    status_filter: str | None = Query(default=None, alias="status"),
    area: str | None = Query(default=None),
    near_lat: float | None = Query(default=None, ge=-90.0, le=90.0),
    near_lng: float | None = Query(default=None, ge=-180.0, le=180.0),
    radius_m: float | None = Query(default=None, ge=50.0, le=100000.0),
) -> list[dict[str, Any]]:
    reports = db.list_reports(
        severity=severity or None,
        hazard_type=hazard_type or None,
        status=status_filter or None,
        area_query=area or None,
    )
    if near_lat is not None and near_lng is not None:
        max_r = radius_m or 5000.0
        filtered = []
        for r in reports:
            d = haversine_meters(near_lat, near_lng, float(r["latitude"]), float(r["longitude"]))
            if d <= max_r:
                item = dict(r)
                item["distance_m"] = round(d, 1)
                filtered.append(item)
        filtered.sort(key=lambda x: x["distance_m"])
        return filtered
    return reports


@app.get("/api/my-reports")
def my_reports(user: dict[str, Any] = Depends(require_authenticated_user)) -> list[dict[str, Any]]:
    return db.list_reports(reporter_id=user["sub"])


@app.get("/api/reports/{report_id}")
def get_report_detail(report_id: str) -> dict[str, Any]:
    report = db.get_report(report_id)
    if not report:
        raise HTTPException(status_code=404, detail=f"Report '{report_id}' not found.")
    return report


@app.post("/api/reports", status_code=status.HTTP_201_CREATED)
async def create_hazard_report(
    hazard_type: str = Form(...),
    severity: str = Form(...),
    latitude: float = Form(...),
    longitude: float = Form(...),
    gps_accuracy_m: float | None = Form(default=None),
    gps_timestamp: str = Form(""),
    address: str = Form(""),
    description: str = Form(""),
    reporter_name: str = Form(""),
    reporter_email: str = Form(""),
    existing_upload_filename: str = Form(""),
    image: UploadFile | None = File(default=None),
    user: dict[str, Any] | None = Depends(get_optional_user),
) -> dict[str, Any]:
    if hazard_type not in HAZARD_CATEGORIES:
        raise HTTPException(status_code=400, detail=f"Invalid hazard_type. Must be one of {HAZARD_CATEGORIES}.")
    if severity not in SEVERITY_LEVELS:
        raise HTTPException(status_code=400, detail=f"Invalid severity. Must be one of {SEVERITY_LEVELS}.")
    if not (-90.0 <= latitude <= 90.0 and -180.0 <= longitude <= 180.0):
        raise HTTPException(status_code=400, detail="Coordinates out of valid range.")

    # Either use freshly uploaded image or previously AI-analyzed image filename
    local_upload_path: Path | None = None
    if image is not None and image.filename:
        local_upload_path = await _save_validated_upload(image)
    elif existing_upload_filename:
        safe_name = Path(existing_upload_filename).name
        candidate = UPLOAD_DIR / safe_name
        if candidate.is_file():
            local_upload_path = candidate

    if local_upload_path is None:
        raise HTTPException(status_code=400, detail="Please upload or capture a road hazard photo.")

    # Run AI analysis so every saved report has annotated visuals & AI metadata
    ai_detections: list[dict[str, Any]] = []
    ai_confidence = 0.0
    annotated_url: str | None = None
    try:
        analysis = await run_in_threadpool(detector.analyze_image, local_upload_path, True)
        ai_detections = analysis["detections"]
        ai_confidence = float(analysis["top_confidence"])
        if analysis.get("annotated_filename"):
            ann_path = ANNOTATED_DIR / analysis["annotated_filename"]
            annotated_url = db.upload_image(ann_path, subfolder="annotated")
    except Exception as exc:
        logger.warning("AI analysis skipped during report creation: %s", exc)

    image_url = db.upload_image(local_upload_path, subfolder="uploads")
    nearest_auth = db.find_nearest_authority(latitude, longitude)

    created = db.create_report(
        {
            "image_url": image_url,
            "annotated_image_url": annotated_url or image_url,
            "ai_detections": ai_detections,
            "ai_confidence": ai_confidence,
            "latitude": latitude,
            "longitude": longitude,
            "gps_accuracy_m": gps_accuracy_m,
            "gps_timestamp": gps_timestamp,
            "address": address,
            "hazard_type": hazard_type,
            "severity": severity,
            "description": description,
            "reporter_id": user["sub"] if user else None,
            "reporter_name": (user["name"] if user else reporter_name.strip()) or "Citizen Reporter",
            "reporter_email": (user["email"] if user else reporter_email.strip()) or None,
            "assigned_authority": nearest_auth["authority_id"] if nearest_auth else None,
        }
    )

    notification = dispatch_authority_notification(created, nearest_auth, db)

    return {
        "report": created,
        "matched_authority": nearest_auth,
        "notification": notification,
    }


# ------------------------------------------------------------------
# Nearby 500m Alerts & Route Safety Endpoints
# ------------------------------------------------------------------
@app.post("/api/alerts/check")
def check_nearby_alerts(payload: NearbyAlertCheckRequest) -> dict[str, Any]:
    reports = db.list_reports()
    warnings = evaluate_nearby_hazards(
        lat=payload.latitude,
        lng=payload.longitude,
        hazards=reports,
        radius_m=payload.radius_m,
        heading_deg=payload.heading_deg,
        route_polyline=payload.route_polyline,
    )
    return {
        "position": {"latitude": payload.latitude, "longitude": payload.longitude},
        "radius_m": payload.radius_m,
        "warning_count": len(warnings),
        "warnings": warnings,
    }


@app.post("/api/routes/plan")
def plan_safe_route(payload: RoutePlanRequest) -> dict[str, Any]:
    reports = db.list_reports()
    try:
        route = compute_route(
            start_query=payload.start,
            end_query=payload.destination,
            hazards=reports,
            corridor_width_m=payload.corridor_width_m,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return route


# ------------------------------------------------------------------
# Authority / PWD / Municipal Protected Endpoints
# ------------------------------------------------------------------
@app.get("/api/authority/dashboard")
def authority_dashboard(
    area: str | None = Query(default=None),
    severity: str | None = Query(default=None),
    status_filter: str | None = Query(default=None, alias="status"),
    user: dict[str, Any] = Depends(require_authority_user),
) -> dict[str, Any]:
    reports = db.list_reports(
        severity=severity or None,
        status=status_filter or None,
        area_query=area or None,
    )
    return {
        "operator": {
            "name": user["name"],
            "email": user["email"],
            "role": user["role"],
            "authority_id": user.get("authority_id"),
        },
        "stats": db.get_summary_stats(),
        "authorities": db.list_authorities(),
        "reports": reports,
        "notifications": db.list_notifications(limit=30),
    }


@app.patch("/api/authority/reports/{report_id}")
def authority_update_report(
    report_id: str,
    payload: AuthorityReportUpdateRequest,
    user: dict[str, Any] = Depends(require_authority_user),
) -> dict[str, Any]:
    if payload.status not in REPORT_STATUSES:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid status '{payload.status}'. Must be one of {REPORT_STATUSES}.",
        )
    if payload.assigned_authority and not db.get_authority(payload.assigned_authority):
        raise HTTPException(status_code=404, detail="Selected authority_id does not exist.")

    updated = db.update_report_status(
        report_id=report_id,
        new_status=payload.status,
        assigned_authority=payload.assigned_authority,
        remarks=payload.remarks,
        updated_by=f"{user['name']} ({user['role']})",
    )
    if not updated:
        raise HTTPException(status_code=404, detail=f"Report '{report_id}' not found.")

    return {"report": updated, "message": f"Report {updated['report_id']} updated to {payload.status}."}


# ------------------------------------------------------------------
# Media & Static Frontend Serving
# ------------------------------------------------------------------
app.mount("/media/uploads", StaticFiles(directory=str(UPLOAD_DIR)), name="media_uploads")
app.mount("/media/annotated", StaticFiles(directory=str(ANNOTATED_DIR)), name="media_annotated")
app.mount("/sample-images", StaticFiles(directory=str(SAMPLE_DIR)), name="sample_images")
if STATIC_DIR.is_dir():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/")
def serve_spa() -> FileResponse:
    index_file = STATIC_DIR / "index.html"
    if not index_file.is_file():
        return JSONResponse({"error": "Frontend index.html not built yet."}, status_code=503)  # type: ignore[return-value]
    return FileResponse(str(index_file))


if __name__ == "__main__":
    port = int(os.getenv("PORT", "8000"))
    uvicorn.run("main:app", host="0.0.0.0", port=port, reload=False)
