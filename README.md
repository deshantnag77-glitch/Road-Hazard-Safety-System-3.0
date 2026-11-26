# ROAD HAZARD SAFETY SYSTEM 3.0

Standalone, portable export of the **ROAD HAZARD SAFETY SYSTEM** — a full-stack community road hazard reporting, AI surface-damage detection, 500-meter traveler alert, and PWD/Municipal repair tracking platform.

---

## Core Features Included

- **Citizen Web Interface**: Mobile-friendly responsive SPA (`app/static/index.html`, `styles.css`, `app.js`).
- **Authentication & User Management**: Citizen registration and role-based login (`citizen`, `authority`, `admin`) with PBKDF2-HMAC-SHA256 password hashing and JWT sessions (`app/services/auth.py`).
- **AI Road Hazard Detection & Short Description**: Dual trained YOLOv8 weights (`RoadDetectionModel/RoadModel_yolov8m.pt_rounds120_b9/weights/best.pt` and `YOLOv8_Small_2nd_Model.pt`) with EXIF-aware OpenCV/Pillow preprocessing (`app/services/detector.py`), vehicle/pedestrian exclusion, bounding-box overlays, and detection-based short description synthesis.
- **Automatic GPS & Geocoding**: High-accuracy Browser Geolocation capture (latitude, longitude, accuracy in meters, timestamp), reverse geocoding, local place/street search (Nominatim + Photon), and nearby POI discovery (`app/services/geo.py`).
- **Interactive Hazard Map**: Leaflet map with OpenStreetMap and CartoDB Voyager layers, smooth wheel/trackpad/pinch zoom, filters, search pin, and current-location button.
- **500-Meter Alerts & Route Scanner**: Haversine + forward-cone hazard warning engine and OSRM/corridor route scanner.
- **PWD Authority Dashboard & Status Tracking**: Protected triage queue, nearest-department routing, `Pending → Verified → Assigned → In Progress → Resolved / Rejected` workflow, repair timeline, and notification audit logs (`app/services/database.py`, `app/services/notifications.py`).

---

## Folder Structure

```text
Road Hazard Safety System 3.0/
├── main.py                                    # FastAPI app & REST APIs + static frontend serving
├── requirements.txt                           # Python dependencies
├── packages.txt                               # Linux system libraries for OpenCV
├── .env.example                               # Environment variable template (no secrets)
├── Procfile / Dockerfile / .dockerignore      # Deployment configuration
├── YOLOv8_Small_2nd_Model.pt                  # Trained YOLOv8s crack/pothole weights (85 MB)
├── RoadDetectionModel/
│   └── RoadModel_yolov8m.pt_rounds120_b9/
│       ├── args.yaml
│       └── weights/best.pt                    # Trained YOLOv8m road-hazard weights (50 MB)
├── app/
│   ├── __init__.py
│   ├── config.py                              # Configuration, paths, enums
│   ├── services/
│   │   ├── auth.py                            # Password hashing & JWT RBAC
│   │   ├── database.py                        # SQLite demo mode + optional Supabase REST/Storage
│   │   ├── detector.py                        # Dual YOLOv8 inference & description builder
│   │   ├── geo.py                             # Search, reverse geocoding, Haversine, OSRM routing
│   │   └── notifications.py                   # Authority notification audit log / optional SMTP
│   └── static/
│       ├── index.html                         # Web application UI
│       ├── css/styles.css                     # Responsive styling
│       └── js/app.js                          # Frontend controller & Leaflet maps
├── data/
│   ├── road_hazard.db                         # SQLite database (auto-initialized with demo seed data)
│   ├── sample_images/                         # Sample images
│   ├── uploads/                               # Uploaded hazard photos
│   └── annotated/                             # AI-annotated hazard photos
└── supabase/
    └── schema.sql                             # Optional PostgreSQL + RLS + Storage bucket schema
```

---

## Installation & Setup (New Computer / VS Code / Antigravity)

### 1. Prerequisites
- Python **3.10 – 3.13** (`python3 --version`)
- ~1.5 GB free disk space for PyTorch, Ultralytics, and OpenCV dependencies
- On Linux servers/containers, install OpenCV system libraries from `packages.txt`:
  ```bash
  sudo apt-get update && sudo xargs apt-get install -y < packages.txt
  ```

### 2. Create Virtual Environment & Install Dependencies

**macOS / Linux:**
```bash
cd "Road Hazard Safety System 3.0"
python3 -m venv venv
source venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt
```

**Windows (PowerShell):**
```powershell
cd "Road Hazard Safety System 3.0"
python -m venv venv
.\venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements.txt
```

### 3. Environment Configuration (Optional)
- Zero-config Local Demo Mode works immediately **without** creating `.env`.
- To customize ports, secrets, Supabase, or SMTP email, copy `.env.example` to `.env` and fill in your values:
  ```bash
  cp .env.example .env
  ```

### 4. AI Model Setup
Both trained YOLOv8 weights are already included in the expected paths:
- `RoadDetectionModel/RoadModel_yolov8m.pt_rounds120_b9/weights/best.pt`
- `YOLOv8_Small_2nd_Model.pt`

No extra download is needed. Models preload automatically on server startup.

### 5. Database Setup
- **Local Demo Mode (default):** `data/road_hazard.db` initializes automatically on startup via `app/services/database.py` with the 5 tables, 4 sample departments, 3 demo accounts, and 6 seeded hazard reports.
- **Cloud Mode (optional Supabase):** Run `supabase/schema.sql` in your Supabase SQL Editor and set `SUPABASE_URL`, `SUPABASE_ANON_KEY`, and `SUPABASE_SERVICE_ROLE_KEY` in `.env`.

---

## Starting the Application (Backend + Frontend)

The FastAPI backend serves both the REST APIs (`/api/...`) and the frontend web interface (`/` and `/static/...`) on a single server:

```bash
# With virtual environment activated:
python main.py
```

Or with Uvicorn directly:
```bash
uvicorn main:app --host 0.0.0.0 --port 8000
```

Open **http://localhost:8000** in your browser. There is no separate frontend build server required.

---

## Safe Demo Login Credentials

Seeded automatically in local SQLite Demo Mode (`app/services/database.py`):

| Role | Email | Password |
| :--- | :--- | :--- |
| **Demo PWD Authority Officer** | `authority@pwd-demo.gov.in` | `Authority@123` |
| **Demo System Admin** | `admin@roadsafety.demo` | `Admin@123` |
| **Demo Citizen** | `citizen@demo.local` | `Citizen@123` |

---

## Troubleshooting

1. **`Port 8000 is already in use`**:
   Stop any existing server or run on another port: `PORT=8001 python main.py`.
2. **Mobile GPS blocked (`isSecureContext` / HTTPS warning)**:
   Mobile browsers require **HTTPS** (except `localhost`) for `navigator.geolocation`. Deploy behind HTTPS (e.g., Render, Railway, Nginx + Certbot) for mobile phone GPS testing.
3. **`libGL.so.1` error on Linux**:
   Install `libgl1` / `libgl1-mesa-glx` and `libglib2.0-0` (or use the included `Dockerfile`).
4. **Geocoding / Search / Nearby Places offline**:
   Nominatim, Photon, Overpass, and OSRM require outbound internet access from the backend. If offline, built-in fallback coordinates work for Chhattisgarh demo cities/localities.
5. **Large mobile camera photos**:
   Uploads up to 20 MB are supported by default (`MAX_UPLOAD_MB=20`), and the frontend compresses images > 6 MB automatically before AI scanning.

---

## Deployment Readiness

The folder includes `Procfile`, `Dockerfile`, `.dockerignore`, `requirements.txt`, `packages.txt`, and `.env.example`:
- Set a strong `JWT_SECRET` in production environment variables.
- Attach persistent disk or configure Supabase (`SUPABASE_URL`, `SUPABASE_SERVICE_ROLE_KEY`) so SQLite/uploads persist across container restarts.
- Ensure HTTPS is enabled so mobile browsers permit automatic high-accuracy GPS reporting.
