/* ROAD HAZARD SAFETY SYSTEM — Frontend Controller */

const API_BASE = (() => {
    const { protocol, port } = window.location;
    if (protocol === "file:") return "http://127.0.0.1:8000";
    if (port && !["8000", "80", "443"].includes(port) && ["5500", "5173", "3000", "4173", "8080"].includes(port)) {
        return "http://127.0.0.1:8000";
    }
    return "";
})();

function apiUrl(path) {
    if (!path) return path;
    if (path.startsWith("http://") || path.startsWith("https://") || path.startsWith("blob:")) return path;
    return `${API_BASE}${path}`;
}

const state = {
    user: null,
    systemInfo: null,
    authorities: [],
    allReports: [],
    uploadedFilename: "",
    lastAiAnalysis: null,
    descriptionManuallyEdited: false,
    addressManuallyEdited: false,
    lastReceiptReportId: "",
    // Leaflet instances
    pickerMap: null,
    pickerMarker: null,
    pickerAccuracyCircle: null,
    pickerSearchMarker: null,
    publicMap: null,
    publicMarkersLayer: null,
    publicPoiLayer: null,
    publicSearchMarker: null,
    publicUserMarker: null,
    publicUserAccuracyCircle: null,
    publicMapInitialFitDone: false,
    routeMap: null,
    routeLayer: null,
    routeMarkersLayer: null,
    travelerMarker: null,
    authorityMap: null,
    authorityMarkersLayer: null,
    // Search debounce timers
    searchTimers: {},
    searchResultsCache: {},
    // Route & Live Alert State
    activeRoute: null,
    gpsWatchId: null,
    simTimerId: null,
    simIndex: 0,
    lastPos: null,
    alertedIds: new Set(),
    dismissedIds: new Set(),
};

const SEVERITY_COLORS = {
    Critical: "#dc2626",
    High: "#ea580c",
    Medium: "#d97706",
    Low: "#2563eb",
    Resolved: "#16a34a",
};

function esc(str) {
    return String(str ?? "")
        .replace(/&/g, "&amp;")
        .replace(/</g, "&lt;")
        .replace(/>/g, "&gt;")
        .replace(/"/g, "&quot;")
        .replace(/'/g, "&#39;");
}

function statusClass(status) {
    return "status-" + String(status || "Pending").replace(/\s+/g, "");
}

function formatDate(iso) {
    if (!iso) return "—";
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return iso;
    return d.toLocaleString(undefined, {
        dateStyle: "medium",
        timeStyle: "short",
    });
}

function markerColorForReport(r) {
    if (r.status === "Resolved") return SEVERITY_COLORS.Resolved;
    return SEVERITY_COLORS[r.severity] || SEVERITY_COLORS.Medium;
}

async function apiFetch(url, options = {}) {
    const { timeoutMs = 45000, ...fetchOpts } = options;
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), timeoutMs);

    let resp;
    try {
        resp = await fetch(apiUrl(url), {
            credentials: "include",
            signal: controller.signal,
            ...fetchOpts,
        });
    } catch (err) {
        clearTimeout(timer);
        if (err && err.name === "AbortError") {
            throw new Error("Request timed out while waiting for the server. Please try again.");
        }
        throw new Error(
            "Unable to reach the backend API server. Verify the FastAPI server is running on port 8000."
        );
    }
    clearTimeout(timer);

    let data = null;
    try {
        data = await resp.json();
    } catch {
        data = null;
    }
    if (!resp.ok) {
        const msg = (data && (data.detail || data.error)) || `Request failed (${resp.status})`;
        throw new Error(msg);
    }
    return data;
}

// ------------------------------------------------------------------
// Shared Leaflet Map Builder (Proper Zoom, Crisp Roads, Locate Button)
// ------------------------------------------------------------------
function createConfiguredMap(containerId, center, zoom, mapKey = null) {
    const map = L.map(containerId, {
        center,
        zoom,
        minZoom: 3,
        maxZoom: 19,
        zoomSnap: 0.5,
        zoomDelta: 0.5,
        wheelPxPerZoomLevel: 120,
        wheelDebounceTime: 60,
        scrollWheelZoom: true,
        touchZoom: true,
        doubleClickZoom: true,
        boxZoom: true,
        zoomAnimation: true,
        fadeAnimation: true,
        markerZoomAnimation: true,
        bounceAtZoomLimits: false,
    });

    const osmStandard = L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
        attribution: "&copy; OpenStreetMap contributors",
        maxZoom: 19,
        maxNativeZoom: 19,
        detectRetina: false,
    });

    const cartoVoyager = L.tileLayer(
        "https://{s}.basemaps.cartocdn.com/rastertiles/voyager/{z}/{x}/{y}{r}.png",
        {
            attribution: "&copy; OpenStreetMap contributors &copy; CARTO",
            subdomains: "abcd",
            maxZoom: 20,
            maxNativeZoom: 19,
        }
    );

    osmStandard.addTo(map);
    L.control.layers(
        {
            "Street & Local Labels (OSM)": osmStandard,
            "Clean Roads (Voyager)": cartoVoyager,
        },
        null,
        { position: "bottomright", collapsed: true }
    ).addTo(map);

    if (mapKey) {
        const LocateControl = L.Control.extend({
            options: { position: "topleft" },
            onAdd: function () {
                const btn = L.DomUtil.create("button", "leaflet-control-locate-btn");
                btn.type = "button";
                btn.title = "Center on my current GPS location";
                btn.setAttribute("aria-label", "Center on my current GPS location");
                btn.innerHTML = '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="3"/><path d="M12 2v3m0 14v3M2 12h3m14 0h3"/><circle cx="12" cy="12" r="7"/></svg>';
                L.DomEvent.disableClickPropagation(btn);
                L.DomEvent.on(btn, "click", (e) => {
                    L.DomEvent.preventDefault(e);
                    locateUserOnMap(mapKey);
                });
                return btn;
            },
        });
        map.addControl(new LocateControl());
    }

    return map;
}

// ------------------------------------------------------------------
// Initialization & Navigation
// ------------------------------------------------------------------
document.addEventListener("DOMContentLoaded", async () => {
    await Promise.all([loadSystemInfo(), loadCurrentUser(), loadAuthorities()]);
    renderOverview();
    initPickerMap();

    const descInput = document.getElementById("report-description");
    if (descInput) {
        descInput.addEventListener("input", () => {
            state.descriptionManuallyEdited = descInput.value.trim().length > 0;
        });
    }
    const addrInput = document.getElementById("report-address");
    if (addrInput) {
        addrInput.addEventListener("input", () => {
            state.addressManuallyEdited = addrInput.value.trim().length > 0;
        });
    }
    const latInput = document.getElementById("report-lat");
    const lngInput = document.getElementById("report-lng");
    if (latInput && lngInput) {
        let manualCoordTimer = null;
        const onManualCoordChange = () => {
            if (manualCoordTimer) clearTimeout(manualCoordTimer);
            manualCoordTimer = setTimeout(() => {
                const latV = parseFloat(latInput.value);
                const lngV = parseFloat(lngInput.value);
                if (!Number.isNaN(latV) && !Number.isNaN(lngV) && latV >= -90 && latV <= 90 && lngV >= -180 && lngV <= 180) {
                    setPickerCoords(latV, lngV, "Coordinates updated", {
                        preserveZoom: false,
                        reverseGeocode: true,
                    });
                }
            }, 450);
        };
        latInput.addEventListener("change", onManualCoordChange);
        lngInput.addEventListener("change", onManualCoordChange);
    }
    document.addEventListener("click", (e) => {
        if (!e.target.closest(".map-search-wrap")) {
            document.querySelectorAll(".search-dropdown").forEach((el) => el.classList.add("hidden"));
        }
    });
});

function toggleMobileNav() {
    document.getElementById("nav-links").classList.toggle("open");
}

function navigateTo(pageId) {
    document.querySelectorAll(".page").forEach((el) => el.classList.remove("active"));
    document.querySelectorAll(".nav-btn").forEach((btn) => {
        btn.classList.toggle("active", btn.dataset.page === pageId);
    });
    const target = document.getElementById(`page-${pageId}`);
    if (target) target.classList.add("active");
    document.getElementById("nav-links").classList.remove("open");

    if (pageId === "overview") renderOverview();
    if (pageId === "report") {
        initPickerMap();
        setTimeout(() => state.pickerMap && state.pickerMap.invalidateSize(), 120);
    }
    if (pageId === "map") {
        initPublicMap();
        refreshPublicMap();
        setTimeout(() => state.publicMap && state.publicMap.invalidateSize(), 120);
    }
    if (pageId === "alerts") {
        initRouteMap();
        setTimeout(() => state.routeMap && state.routeMap.invalidateSize(), 120);
        if (!state.activeRoute) {
            planRouteWithQueries("Kanker", "Raipur");
        }
    }
    if (pageId === "authority") {
        loadAuthorityDashboard();
    }
    if (pageId === "my-reports") {
        loadMyReports();
    }
    if (pageId === "about") {
        renderAboutIntegrations();
    }
}

async function loadSystemInfo() {
    try {
        const info = await apiFetch("/api/system/info");
        state.systemInfo = info;
        const pill = document.getElementById("system-mode-pill");
        const dbLabel = info.supabase_configured ? "Supabase Cloud Connected" : "Local Demo Mode (SQLite)";
        const smtpLabel = info.notifications.smtp_email_configured ? "Live SMTP Email" : "Demo Notification Queue";
        pill.textContent = `${dbLabel} • ${smtpLabel} • YOLOv8 Road-Hazard AI Ready`;
    } catch (err) {
        console.error("Failed loading system info:", err);
    }
}

async function loadAuthorities() {
    try {
        state.authorities = await apiFetch("/api/authorities");
    } catch (err) {
        console.error("Failed loading authorities:", err);
    }
}

async function loadCurrentUser() {
    try {
        const data = await apiFetch("/api/auth/me");
        state.user = data.authenticated ? data.user : null;
        updateUserChrome();
    } catch {
        state.user = null;
        updateUserChrome();
    }
}

function updateUserChrome() {
    const pill = document.getElementById("user-pill");
    const openBtn = document.getElementById("open-auth-btn");
    const guestFields = document.getElementById("guest-reporter-fields");
    const mySignInBtn = document.getElementById("my-reports-signin-btn");

    if (state.user) {
        pill.classList.remove("hidden");
        openBtn.classList.add("hidden");
        const roleEl = document.getElementById("user-pill-role");
        roleEl.textContent = state.user.role;
        roleEl.className = `role-badge ${state.user.role}`;
        document.getElementById("user-pill-name").textContent = state.user.name;
        if (guestFields) guestFields.classList.add("hidden");
        if (mySignInBtn) mySignInBtn.classList.add("hidden");
    } else {
        pill.classList.add("hidden");
        openBtn.classList.remove("hidden");
        if (guestFields) guestFields.classList.remove("hidden");
        if (mySignInBtn) mySignInBtn.classList.remove("hidden");
    }
}

// ------------------------------------------------------------------
// Overview
// ------------------------------------------------------------------
async function renderOverview() {
    try {
        const [info, reports] = await Promise.all([
            apiFetch("/api/system/info"),
            apiFetch("/api/reports"),
        ]);
        state.systemInfo = info;
        state.allReports = reports;
        const stats = info.stats || {};

        document.getElementById("kpi-total").textContent = stats.total_reports ?? 0;
        document.getElementById("kpi-pending").textContent = stats.pending_reports ?? 0;
        document.getElementById("kpi-high").textContent = stats.high_priority_reports ?? 0;
        document.getElementById("kpi-progress").textContent = stats.in_progress_repairs ?? 0;
        document.getElementById("kpi-resolved").textContent = stats.resolved_reports ?? 0;

        const recentEl = document.getElementById("overview-recent-list");
        if (!reports.length) {
            recentEl.innerHTML = `<p class="muted">No hazard reports recorded yet.</p>`;
        } else {
            recentEl.innerHTML = reports
                .slice(0, 5)
                .map(
                    (r) => `
                    <div class="hazard-item-card" onclick="openReportModal('${esc(r.report_id)}')">
                        <div class="hazard-item-top">
                            <strong>${esc(r.hazard_type)} <span class="muted">(${esc(r.report_id)})</span></strong>
                            <div>
                                <span class="badge sev-${esc(r.severity)}">${esc(r.severity)}</span>
                                <span class="badge ${statusClass(r.status)}">${esc(r.status)}</span>
                            </div>
                        </div>
                        <div class="hazard-meta">${esc(r.address || `${r.latitude.toFixed(4)}, ${r.longitude.toFixed(4)}`)} • ${formatDate(r.created_at)}</div>
                    </div>`
                )
                .join("");
        }

        const catBox = document.getElementById("overview-breakdown");
        const byCat = stats.by_category || {};
        const maxVal = Math.max(1, ...Object.values(byCat));
        const entries = Object.entries(byCat);
        catBox.innerHTML = entries.length
            ? entries
                  .map(([cat, count]) => {
                      const pct = Math.round((count / maxVal) * 100);
                      return `
                      <div>
                          <div class="bar-row-label"><span>${esc(cat)}</span><span>${count}</span></div>
                          <div class="bar-track"><div class="bar-fill" style="width:${pct}%"></div></div>
                      </div>`;
                  })
                  .join("")
            : `<p class="muted">No category data yet.</p>`;
    } catch (err) {
        console.error("Overview load error:", err);
    }
}

function launchQuickRouteDemo() {
    navigateTo("alerts");
    fillKankerRaipur();
}

// ------------------------------------------------------------------
// Report Hazard, AI Analysis, AI Short Description & Auto-GPS
// ------------------------------------------------------------------
function initPickerMap() {
    if (state.pickerMap || typeof L === "undefined") return;
    const defaultLat = 21.2090;
    const defaultLng = 81.3350;
    state.pickerMap = createConfiguredMap("report-picker-map", [defaultLat, defaultLng], 12, "picker");

    state.pickerMap.on("click", (e) => {
        setPickerCoords(e.latlng.lat, e.latlng.lng, "Location adjusted manually on map", {
            preserveZoom: true,
            reverseGeocode: true,
        });
    });
}

function setPickerCoords(lat, lng, statusMsg, opts = {}) {
    const { preserveZoom = false, accuracyM = null, timestampIso = null, reverseGeocode = true } = opts;
    document.getElementById("report-lat").value = Number(lat).toFixed(6);
    document.getElementById("report-lng").value = Number(lng).toFixed(6);
    if (statusMsg) {
        document.getElementById("gps-status-text").textContent = statusMsg;
    }

    if (accuracyM !== null && accuracyM !== undefined) {
        document.getElementById("report-gps-accuracy").value = String(Math.round(accuracyM));
    }
    if (timestampIso) {
        document.getElementById("report-gps-timestamp").value = timestampIso;
        document.getElementById("gps-timestamp-display").textContent =
            `GPS Timestamp: ${new Date(timestampIso).toLocaleString()}`;
    }

    if (state.pickerMap && typeof L !== "undefined") {
        if (state.pickerMarker) {
            state.pickerMarker.setLatLng([lat, lng]);
        } else {
            state.pickerMarker = L.marker([lat, lng], { draggable: true }).addTo(state.pickerMap);
            state.pickerMarker.on("dragend", () => {
                const pos = state.pickerMarker.getLatLng();
                setPickerCoords(pos.lat, pos.lng, "Pin adjusted manually", {
                    preserveZoom: true,
                    reverseGeocode: true,
                });
            });
        }

        if (state.pickerAccuracyCircle) {
            state.pickerMap.removeLayer(state.pickerAccuracyCircle);
            state.pickerAccuracyCircle = null;
        }
        if (accuracyM && accuracyM > 0 && accuracyM <= 2000) {
            state.pickerAccuracyCircle = L.circle([lat, lng], {
                radius: accuracyM,
                color: "#1d4ed8",
                fillColor: "#3b82f6",
                fillOpacity: 0.14,
                weight: 1.5,
            }).addTo(state.pickerMap);
        }

        const targetZoom = preserveZoom
            ? state.pickerMap.getZoom()
            : Math.max(state.pickerMap.getZoom(), 16);
        state.pickerMap.setView([lat, lng], targetZoom);
    }

    if (reverseGeocode) {
        reverseGeocodeToReportAddress(lat, lng);
    }
}

async function reverseGeocodeToReportAddress(lat, lng) {
    if (state.addressManuallyEdited) return;
    try {
        const res = await apiFetch(`/api/geo/reverse?lat=${encodeURIComponent(lat)}&lng=${encodeURIComponent(lng)}`, {
            timeoutMs: 8000,
        });
        if (res.resolved && res.address && !state.addressManuallyEdited) {
            document.getElementById("report-address").value = res.address;
        }
    } catch {
        // Non-blocking: coordinates remain populated
    }
}

function updateGpsIndicators(accuracyM) {
    const badge = document.getElementById("gps-accuracy-badge");
    const warnBox = document.getElementById("gps-warning-box");
    const rounded = Math.round(accuracyM);

    badge.classList.remove("hidden", "acc-good", "acc-moderate", "acc-poor");
    warnBox.classList.add("hidden");

    if (rounded <= 25) {
        badge.classList.add("acc-good");
        badge.textContent = `High Accuracy (±${rounded} m)`;
    } else if (rounded <= 75) {
        badge.classList.add("acc-moderate");
        badge.textContent = `Moderate Accuracy (±${rounded} m)`;
    } else {
        badge.classList.add("acc-poor");
        badge.textContent = `Low Accuracy (±${rounded} m)`;
        warnBox.textContent = `Poor GPS accuracy (±${rounded} m). Move briefly outdoors or retry GPS, or optionally tap the exact road on the map.`;
        warnBox.classList.remove("hidden");
    }
}

function detectReportGPS(opts = {}) {
    const { autoTriggered = false } = opts;
    const statusEl = document.getElementById("gps-status-text");
    const warnBox = document.getElementById("gps-warning-box");
    const badge = document.getElementById("gps-accuracy-badge");
    warnBox.classList.add("hidden");

    if (!window.isSecureContext && !["localhost", "127.0.0.1"].includes(window.location.hostname)) {
        statusEl.textContent = "HTTPS required for automatic mobile GPS.";
        warnBox.textContent =
            "Mobile browsers block GPS on non-HTTPS URLs. Open the site over HTTPS (or localhost) to allow GPS, or use the map/search fallback.";
        warnBox.classList.remove("hidden");
        return;
    }

    if (!navigator.geolocation) {
        statusEl.textContent = "Geolocation not supported by this browser.";
        warnBox.textContent = "Please search for your locality or tap the map on the right to set the hazard coordinates.";
        warnBox.classList.remove("hidden");
        return;
    }

    statusEl.textContent = autoTriggered
        ? "Requesting high-accuracy GPS permission for your photo..."
        : "Retrieving high-accuracy GPS location...";

    navigator.geolocation.getCurrentPosition(
        (pos) => {
            const acc = pos.coords.accuracy || 0;
            const tsIso = new Date(pos.timestamp || Date.now()).toISOString();
            updateGpsIndicators(acc);
            setPickerCoords(
                pos.coords.latitude,
                pos.coords.longitude,
                `GPS locked automatically (±${Math.round(acc)} m) — manual map pin not required`,
                {
                    accuracyM: acc,
                    timestampIso: tsIso,
                    reverseGeocode: true,
                }
            );
        },
        (err) => {
            badge.classList.add("hidden");
            let msg = `GPS unavailable (${err.message}).`;
            if (err.code === 1) {
                msg = "Location permission was denied. Allow location access in browser settings and click Retry GPS, or optionally pick/search the road on the map.";
            } else if (err.code === 3) {
                msg = "GPS request timed out. Move to an open sky area and click Retry GPS, or pick the location on the map.";
            }
            statusEl.textContent = "GPS permission needed or unavailable";
            warnBox.textContent = msg;
            warnBox.classList.remove("hidden");
        },
        { enableHighAccuracy: true, timeout: 15000, maximumAge: 0 }
    );
}

async function prepareUploadFile(file) {
    // Keep original file untouched unless > 6 MB (prevents mobile upload stalls/timeouts)
    if (file.size <= 6 * 1024 * 1024) return file;
    return new Promise((resolve) => {
        const img = new Image();
        const objectUrl = URL.createObjectURL(file);
        img.onload = () => {
            URL.revokeObjectURL(objectUrl);
            const maxDim = 2000;
            let { width, height } = img;
            if (width > maxDim || height > maxDim) {
                const ratio = Math.min(maxDim / width, maxDim / height);
                width = Math.round(width * ratio);
                height = Math.round(height * ratio);
            }
            const canvas = document.createElement("canvas");
            canvas.width = width;
            canvas.height = height;
            const ctx = canvas.getContext("2d");
            ctx.drawImage(img, 0, 0, width, height);
            canvas.toBlob(
                (blob) => {
                    if (!blob) return resolve(file);
                    const baseName = (file.name || "hazard.jpg").replace(/\.[^.]+$/, "");
                    resolve(new File([blob], `${baseName}.jpg`, { type: "image/jpeg" }));
                },
                "image/jpeg",
                0.88
            );
        };
        img.onerror = () => {
            URL.revokeObjectURL(objectUrl);
            resolve(file);
        };
        img.src = objectUrl;
    });
}

async function handlePhotoSelected(event) {
    const file = event.target.files[0];
    if (!file) return;

    const previewPanel = document.getElementById("ai-preview-panel");
    const summaryEl = document.getElementById("ai-detection-summary");
    const descStatusEl = document.getElementById("ai-description-status");
    const localObjectUrl = URL.createObjectURL(file);

    previewPanel.classList.remove("hidden");
    document.getElementById("preview-original").src = localObjectUrl;
    document.getElementById("preview-annotated").src = localObjectUrl;
    summaryEl.textContent = "Running YOLOv8 road-hazard detection (vehicle classes excluded)...";
    descStatusEl.textContent = "Waiting for AI scan to prepare short description...";
    descStatusEl.style.color = "";
    state.lastAiAnalysis = null;
    state.uploadedFilename = "";

    // Automatically request one-time high-accuracy GPS when citizen uploads/captures a photo
    const hasLatLng =
        document.getElementById("report-lat").value.trim() &&
        document.getElementById("report-lng").value.trim();
    if (!hasLatLng) {
        detectReportGPS({ autoTriggered: true });
    }

    try {
        const uploadReadyFile = await prepareUploadFile(file);
        const formData = new FormData();
        formData.append("image", uploadReadyFile);

        const res = await apiFetch("/api/ai/analyze", {
            method: "POST",
            body: formData,
            timeoutMs: 60000,
        });
        state.uploadedFilename = res.uploaded_filename;
        state.lastAiAnalysis = res;
        if (res.annotated_url) {
            document.getElementById("preview-annotated").src = apiUrl(res.annotated_url);
        }
        if (res.detection_count > 0) {
            document.getElementById("report-category").value = res.suggested_category;
            document.getElementById("report-severity").value = res.suggested_severity;
            const classes = res.detections
                .map((d) => `${d.raw_class} (${Math.round(d.confidence * 100)}%)`)
                .join(", ");
            summaryEl.innerHTML = `<strong>AI Detected ${res.detection_count} road hazard(s):</strong> ${esc(classes)}. Auto-suggested <strong>${esc(res.suggested_category)}</strong> (${esc(res.suggested_severity)}).`;
        } else {
            summaryEl.innerHTML = `No automated road-hazard boxes detected at current confidence threshold. You can still choose the category &amp; severity and submit manually (e.g., Waterlogging or Obstruction).`;
        }

        await generateAIDescriptionFromAnalysis(res);
    } catch (err) {
        summaryEl.innerHTML = `<span style="color:#b91c1c">AI Scan Error: ${esc(err.message)} You can still select the hazard category and submit your report manually.</span>`;
        descStatusEl.textContent = "AI short description unavailable because AI scan failed. Please enter a short description manually (report submission is not blocked).";
        descStatusEl.style.color = "#b91c1c";
    }
}

async function generateAIDescriptionFromAnalysis(analysis) {
    const descInput = document.getElementById("report-description");
    const descStatusEl = document.getElementById("ai-description-status");
    const address = document.getElementById("report-address").value.trim();

    try {
        const res = await apiFetch("/api/ai/describe", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
                detections: analysis.detections || [],
                suggested_category: analysis.suggested_category || "",
                suggested_severity: analysis.suggested_severity || "",
                address,
            }),
            timeoutMs: 15000,
        });

        if (res.supported && res.description) {
            if (!state.descriptionManuallyEdited) {
                descInput.value = res.description;
            }
            descStatusEl.textContent = "Short description generated from real AI detections (you may edit it).";
            descStatusEl.style.color = "#0f766e";
        } else {
            descStatusEl.textContent = res.message || "No hazards detected to summarize. Please enter a short description manually.";
            descStatusEl.style.color = "#475569";
        }
    } catch (err) {
        descStatusEl.textContent = `AI Short Description Error: ${err.message} Manual description entry works normally.`;
        descStatusEl.style.color = "#b91c1c";
    }
}

async function regenerateAIDescription() {
    const descStatusEl = document.getElementById("ai-description-status");
    if (!state.lastAiAnalysis) {
        descStatusEl.textContent = "Upload and scan a road photo first, or enter a short description manually.";
        descStatusEl.style.color = "#92400e";
        return;
    }
    state.descriptionManuallyEdited = false;
    await generateAIDescriptionFromAnalysis(state.lastAiAnalysis);
}

async function submitHazardReport(event) {
    event.preventDefault();
    const errBox = document.getElementById("report-form-error");
    errBox.classList.add("hidden");

    const fileInput = document.getElementById("hazard-photo");
    if (!fileInput.files[0] && !state.uploadedFilename) {
        errBox.textContent = "Please upload or capture a road hazard photo first.";
        errBox.classList.remove("hidden");
        return;
    }

    const latVal = document.getElementById("report-lat").value;
    const lngVal = document.getElementById("report-lng").value;
    if (!latVal || !lngVal) {
        errBox.textContent = "Please set GPS coordinates or click on the map to mark the hazard location.";
        errBox.classList.remove("hidden");
        return;
    }

    const btn = document.getElementById("submit-report-btn");
    btn.disabled = true;
    btn.textContent = "Submitting report...";

    try {
        const fd = new FormData();
        fd.append("hazard_type", document.getElementById("report-category").value);
        fd.append("severity", document.getElementById("report-severity").value);
        fd.append("latitude", latVal);
        fd.append("longitude", lngVal);
        const gpsAcc = document.getElementById("report-gps-accuracy").value;
        const gpsTs = document.getElementById("report-gps-timestamp").value;
        if (gpsAcc) fd.append("gps_accuracy_m", gpsAcc);
        if (gpsTs) fd.append("gps_timestamp", gpsTs);
        fd.append("address", document.getElementById("report-address").value);
        fd.append("description", document.getElementById("report-description").value);
        fd.append("reporter_name", document.getElementById("reporter-name").value);
        fd.append("reporter_email", document.getElementById("reporter-email").value);
        if (state.uploadedFilename) {
            fd.append("existing_upload_filename", state.uploadedFilename);
        } else if (fileInput.files[0]) {
            const prepared = await prepareUploadFile(fileInput.files[0]);
            fd.append("image", prepared);
        }

        const res = await apiFetch("/api/reports", { method: "POST", body: fd, timeoutMs: 60000 });
        const rep = res.report;
        state.lastReceiptReportId = rep.report_id;

        document.getElementById("receipt-report-id").textContent = rep.report_id;
        document.getElementById("receipt-details").textContent =
            `${rep.hazard_type} (${rep.severity}) saved at ${rep.latitude.toFixed(5)}, ${rep.longitude.toFixed(5)}. Status: ${rep.status}.`;
        const authName = res.matched_authority ? res.matched_authority.department_name : "Pending manual assignment";
        const nStatus = res.notification ? res.notification.delivery_status : "queued";
        document.getElementById("receipt-notification-note").innerHTML =
            `<strong>Authority Routing:</strong> ${esc(authName)}<br><strong>Notification Status:</strong> <code>${esc(nStatus)}</code>`;
        document.getElementById("report-success-card").classList.remove("hidden");

        document.getElementById("report-form").reset();
        document.getElementById("ai-preview-panel").classList.add("hidden");
        document.getElementById("gps-accuracy-badge").classList.add("hidden");
        document.getElementById("gps-warning-box").classList.add("hidden");
        document.getElementById("gps-timestamp-display").textContent = "";
        document.getElementById("ai-description-status").textContent = "";
        document.getElementById("gps-status-text").textContent = "Upload a photo to auto-detect GPS, or press Retry GPS";
        state.uploadedFilename = "";
        state.lastAiAnalysis = null;
        state.descriptionManuallyEdited = false;
        state.addressManuallyEdited = false;
        renderOverview();
    } catch (err) {
        errBox.textContent = err.message;
        errBox.classList.remove("hidden");
    } finally {
        btn.disabled = false;
        btn.textContent = "Submit Road Hazard Report";
    }
}

function trackReceiptReport() {
    if (!state.lastReceiptReportId) return;
    navigateTo("my-reports");
    document.getElementById("lookup-report-id").value = state.lastReceiptReportId;
    performReportLookup(state.lastReceiptReportId);
}

// ------------------------------------------------------------------
// Public Hazard Map, Search, Local Places & Current Location
// ------------------------------------------------------------------
function initPublicMap() {
    if (state.publicMap || typeof L === "undefined") return;
    state.publicMap = createConfiguredMap("public-hazard-map", [20.8, 81.55], 8, "public");
    state.publicMarkersLayer = L.layerGroup().addTo(state.publicMap);
    state.publicPoiLayer = L.layerGroup().addTo(state.publicMap);

    state.publicMap.on("dragstart zoomstart", () => {
        state.publicMapInitialFitDone = true;
    });
}

async function refreshPublicMap(extraParams = "", fitBounds = false) {
    const severity = document.getElementById("map-filter-severity").value;
    const category = document.getElementById("map-filter-category").value;
    const statusVal = document.getElementById("map-filter-status").value;

    const params = new URLSearchParams();
    if (severity) params.set("severity", severity);
    if (category) params.set("hazard_type", category);
    if (statusVal) params.set("status", statusVal);

    const qs = params.toString() + (extraParams ? `&${extraParams}` : "");
    try {
        const reports = await apiFetch(`/api/reports${qs ? "?" + qs : ""}`);
        renderPublicMapMarkers(reports, fitBounds);
    } catch (err) {
        console.error("Map load failed:", err);
    }
}

function renderPublicMapMarkers(reports, forceFitBounds = false) {
    document.getElementById("map-count-label").textContent = `${reports.length} hazard(s) shown`;
    const listEl = document.getElementById("map-list-items");
    listEl.innerHTML = reports.length
        ? reports
              .map(
                  (r) => `
                  <div class="hazard-item-card" onclick="focusMapHazard('${esc(r.report_id)}', ${r.latitude}, ${r.longitude})">
                      <div class="hazard-item-top">
                          <strong>${esc(r.hazard_type)}</strong>
                          <span class="badge sev-${esc(r.severity)}">${esc(r.severity)}</span>
                      </div>
                      <div class="hazard-meta">${esc(r.report_id)} • <span class="badge ${statusClass(r.status)}">${esc(r.status)}</span></div>
                      <div class="hazard-meta">${esc(r.address || `${r.latitude.toFixed(4)}, ${r.longitude.toFixed(4)}`)}</div>
                  </div>`
              )
              .join("")
        : `<p class="muted">No hazards match the selected filters.</p>`;

    if (!state.publicMap || !state.publicMarkersLayer || typeof L === "undefined") return;
    state.publicMarkersLayer.clearLayers();

    const bounds = [];
    reports.forEach((r) => {
        const color = markerColorForReport(r);
        const marker = L.circleMarker([r.latitude, r.longitude], {
            radius: r.severity === "Critical" ? 10 : 8,
            color: "#ffffff",
            weight: 2,
            fillColor: color,
            fillOpacity: 0.92,
        });
        const imgSrc = apiUrl(r.annotated_image_url || r.image_url);
        const imgHtml = imgSrc
            ? `<img src="${esc(imgSrc)}" alt="Hazard" style="width:100%;max-height:130px;object-fit:cover;border-radius:6px;margin-bottom:6px;">`
            : "";
        marker.bindPopup(`
            <div style="min-width:210px">
                ${imgHtml}
                <strong>${esc(r.hazard_type)}</strong> (${esc(r.severity)})<br>
                <span style="font-size:12px;color:#475569">${esc(r.address || "")}</span><br>
                <span style="font-size:12px">Status: <b>${esc(r.status)}</b> • ${formatDate(r.created_at)}</span><br>
                <button onclick="openReportModal('${esc(r.report_id)}')" style="margin-top:6px;padding:4px 10px;border:none;border-radius:6px;background:#1d4ed8;color:#fff;cursor:pointer;">Inspect Report</button>
            </div>
        `);
        marker.addTo(state.publicMarkersLayer);
        bounds.push([r.latitude, r.longitude]);
    });

    if (bounds.length && (forceFitBounds || !state.publicMapInitialFitDone)) {
        state.publicMapInitialFitDone = true;
        state.publicMap.fitBounds(bounds, { padding: [36, 36], maxZoom: 13 });
    }
}

function focusMapHazard(reportId, lat, lng) {
    if (state.publicMap) {
        state.publicMapInitialFitDone = true;
        state.publicMap.setView([lat, lng], 16);
    }
    openReportModal(reportId);
}

function filterNearMeOnMap() {
    if (!navigator.geolocation) {
        alert("Geolocation is not supported in this browser.");
        return;
    }
    navigator.geolocation.getCurrentPosition(
        (pos) => {
            refreshPublicMap(
                `near_lat=${pos.coords.latitude}&near_lng=${pos.coords.longitude}&radius_m=15000`,
                true
            );
        },
        (err) => alert(`Could not obtain GPS location: ${err.message}`),
        { enableHighAccuracy: true, timeout: 12000 }
    );
}

function resetMapFilters() {
    document.getElementById("map-filter-severity").value = "";
    document.getElementById("map-filter-category").value = "";
    document.getElementById("map-filter-status").value = "";
    clearMapSearch("public");
    if (state.publicPoiLayer) state.publicPoiLayer.clearLayers();
    refreshPublicMap("", true);
}

// ------------------------------------------------------------------
// Map Search (Localities, Streets, Small Places) & Current Location
// ------------------------------------------------------------------
function onMapSearchInput(mapKey) {
    const input = document.getElementById(`${mapKey}-search-input`);
    const clearBtn = document.getElementById(`${mapKey}-search-clear`);
    const dropdown = document.getElementById(`${mapKey}-search-results`);
    const q = input.value.trim();

    if (clearBtn) clearBtn.classList.toggle("hidden", q.length === 0);

    if (state.searchTimers[mapKey]) clearTimeout(state.searchTimers[mapKey]);
    if (q.length < 3) {
        dropdown.classList.add("hidden");
        dropdown.innerHTML = "";
        return;
    }

    state.searchTimers[mapKey] = setTimeout(() => runMapSearch(mapKey, true), 350);
}

async function runMapSearch(mapKey, isSuggestion = false) {
    const input = document.getElementById(`${mapKey}-search-input`);
    const dropdown = document.getElementById(`${mapKey}-search-results`);
    const statusEl = document.getElementById(`${mapKey}-search-status`);
    const clearBtn = document.getElementById(`${mapKey}-search-clear`);
    const q = input.value.trim();

    if (!q) {
        dropdown.classList.add("hidden");
        return;
    }
    if (clearBtn) clearBtn.classList.remove("hidden");

    const mapObj = mapKey === "picker" ? state.pickerMap : state.publicMap;
    const center = mapObj ? mapObj.getCenter() : null;
    const params = new URLSearchParams({ q, limit: "8" });
    if (center) {
        params.set("lat", center.lat.toFixed(6));
        params.set("lng", center.lng.toFixed(6));
    }

    if (statusEl) {
        statusEl.textContent = `Searching "${q}"...`;
        statusEl.classList.remove("hidden");
    }

    try {
        const res = await apiFetch(`/api/geo/search?${params.toString()}`, { timeoutMs: 12000 });
        const results = res.results || [];
        state.searchResultsCache[mapKey] = results;

        if (!results.length) {
            dropdown.innerHTML = `<div class="search-result-item"><span class="muted">${esc(res.note || "No matching locations found.")}</span></div>`;
            dropdown.classList.remove("hidden");
            if (statusEl) {
                statusEl.textContent = res.note || "No matching locations found.";
            }
            return;
        }

        // If user explicitly pressed Search/Enter and there is a clear single top match (or single result), jump OR show suggestions if ambiguous
        dropdown.innerHTML = results
            .map(
                (item, idx) => `
                <div class="search-result-item" onclick="selectSearchResult('${mapKey}', ${idx})">
                    <div class="search-result-top">
                        <strong>${esc(item.name)}</strong>
                        <span class="badge badge-info">${esc(item.type || item.category)}</span>
                    </div>
                    <div class="search-result-sub">${esc(item.display_name)}</div>
                    <div class="search-result-sub">Source: ${esc(item.source)}</div>
                </div>`
            )
            .join("");
        dropdown.classList.remove("hidden");

        if (!isSuggestion && results.length === 1) {
            selectSearchResult(mapKey, 0);
        } else if (statusEl) {
            statusEl.textContent = `Found ${results.length} result(s) for "${q}". Select one from the list.`;
        }
    } catch (err) {
        dropdown.innerHTML = `<div class="search-result-item"><span style="color:#b91c1c">Search error: ${esc(err.message)}</span></div>`;
        dropdown.classList.remove("hidden");
        if (statusEl) {
            statusEl.textContent = `Search error: ${err.message}`;
        }
    }
}

function selectSearchResult(mapKey, index) {
    const results = state.searchResultsCache[mapKey] || [];
    const item = results[index];
    if (!item) return;

    const dropdown = document.getElementById(`${mapKey}-search-results`);
    const statusEl = document.getElementById(`${mapKey}-search-status`);
    const clearBtn = document.getElementById(`${mapKey}-search-clear`);
    dropdown.classList.add("hidden");
    if (clearBtn) clearBtn.classList.remove("hidden");

    const mapObj = mapKey === "picker" ? state.pickerMap : state.publicMap;
    if (!mapObj || typeof L === "undefined") return;

    if (mapKey === "public") {
        state.publicMapInitialFitDone = true;
        if (state.publicSearchMarker) {
            state.publicMap.removeLayer(state.publicSearchMarker);
        }
        state.publicSearchMarker = L.marker([item.lat, item.lng])
            .addTo(state.publicMap)
            .bindPopup(
                `<strong>${esc(item.name)}</strong><br><span style="font-size:12px;color:#475569">${esc(item.display_name)}</span><br><button onclick="clearMapSearch('public')" style="margin-top:6px;padding:3px 8px;border:none;border-radius:5px;background:#e2e8f0;cursor:pointer;">Clear Search Pin</button>`
            )
            .openPopup();
    } else {
        if (state.pickerSearchMarker) {
            state.pickerMap.removeLayer(state.pickerSearchMarker);
        }
        state.pickerSearchMarker = L.marker([item.lat, item.lng])
            .addTo(state.pickerMap)
            .bindPopup(
                `<strong>${esc(item.name)}</strong><br><span style="font-size:12px">${esc(item.display_name)}</span><br><button onclick="useSearchedLocationAsPin(${item.lat}, ${item.lng}, '${esc(item.display_name).replace(/'/g, "\\'")}')" style="margin-top:6px;padding:4px 8px;border:none;border-radius:5px;background:#1d4ed8;color:#fff;cursor:pointer;">Use as Hazard Pin</button>`
            )
            .openPopup();
    }

    // Choose appropriate street/locality zoom level
    const zoomTarget = ["city", "administrative", "town"].includes((item.type || "").toLowerCase()) ? 13 : 16;
    mapObj.setView([item.lat, item.lng], zoomTarget, { animate: true });

    if (statusEl) {
        statusEl.textContent = `Showing: ${item.display_name} (${item.lat.toFixed(5)}, ${item.lng.toFixed(5)})`;
        statusEl.classList.remove("hidden");
    }
}

function useSearchedLocationAsPin(lat, lng, label) {
    state.addressManuallyEdited = false;
    setPickerCoords(lat, lng, "Hazard pin placed from searched location", {
        preserveZoom: true,
        reverseGeocode: false,
    });
    document.getElementById("report-address").value = label;
}

function clearMapSearch(mapKey) {
    const input = document.getElementById(`${mapKey}-search-input`);
    const dropdown = document.getElementById(`${mapKey}-search-results`);
    const clearBtn = document.getElementById(`${mapKey}-search-clear`);
    const statusEl = document.getElementById(`${mapKey}-search-status`);

    if (input) input.value = "";
    if (dropdown) {
        dropdown.classList.add("hidden");
        dropdown.innerHTML = "";
    }
    if (clearBtn) clearBtn.classList.add("hidden");
    if (statusEl) {
        statusEl.textContent = "";
        statusEl.classList.add("hidden");
    }

    if (mapKey === "public" && state.publicSearchMarker && state.publicMap) {
        state.publicMap.removeLayer(state.publicSearchMarker);
        state.publicSearchMarker = null;
    }
    if (mapKey === "picker" && state.pickerSearchMarker && state.pickerMap) {
        state.pickerMap.removeLayer(state.pickerSearchMarker);
        state.pickerSearchMarker = null;
    }
}

async function discoverLocalPlacesOnPublicMap() {
    initPublicMap();
    if (!state.publicMap || !state.publicPoiLayer) return;
    const statusEl = document.getElementById("public-search-status");
    const center = state.publicMap.getCenter();
    statusEl.textContent = "Loading mapped local places (schools, academies, hotels, restaurants, shops) in this area...";
    statusEl.classList.remove("hidden");

    try {
        const res = await apiFetch(
            `/api/geo/nearby-places?lat=${center.lat.toFixed(6)}&lng=${center.lng.toFixed(6)}&radius_m=1200`,
            { timeoutMs: 15000 }
        );
        state.publicPoiLayer.clearLayers();
        (res.places || []).forEach((p) => {
            L.circleMarker([p.lat, p.lng], {
                radius: 5,
                color: "#ffffff",
                weight: 1.5,
                fillColor: "#0f766e",
                fillOpacity: 0.9,
            })
                .bindPopup(`<strong>${esc(p.name)}</strong><br><span style="font-size:12px;color:#0f766e">${esc(p.category)}</span>${p.address ? `<br><span style="font-size:12px">${esc(p.address)}</span>` : ""}`)
                .addTo(state.publicPoiLayer);
        });
        statusEl.textContent = res.note || `Loaded ${res.count} local places.`;
    } catch (err) {
        statusEl.textContent = `Could not load nearby places: ${err.message}`;
    }
}

function locateUserOnMap(mapKey) {
    if (mapKey === "picker") {
        detectReportGPS({ autoTriggered: false });
        return;
    }
    const statusEl = document.getElementById("public-search-status");
    if (!window.isSecureContext && !["localhost", "127.0.0.1"].includes(window.location.hostname)) {
        if (statusEl) {
            statusEl.textContent = "HTTPS is required for browser GPS location on non-localhost origins.";
            statusEl.classList.remove("hidden");
        }
        return;
    }
    if (!navigator.geolocation) {
        alert("Geolocation is not supported in this browser.");
        return;
    }
    if (statusEl) {
        statusEl.textContent = "Retrieving your current location...";
        statusEl.classList.remove("hidden");
    }

    navigator.geolocation.getCurrentPosition(
        (pos) => {
            const { latitude: lat, longitude: lng, accuracy } = pos.coords;
            const targetMap = mapKey === "route" ? state.routeMap : state.publicMap;
            if (!targetMap) return;
            if (mapKey === "public") {
                state.publicMapInitialFitDone = true;
                if (state.publicUserMarker) state.publicMap.removeLayer(state.publicUserMarker);
                if (state.publicUserAccuracyCircle) state.publicMap.removeLayer(state.publicUserAccuracyCircle);
                state.publicUserAccuracyCircle = L.circle([lat, lng], {
                    radius: Math.min(accuracy || 30, 1500),
                    color: "#2563eb",
                    fillColor: "#60a5fa",
                    fillOpacity: 0.16,
                    weight: 1.5,
                }).addTo(state.publicMap);
                state.publicUserMarker = L.circleMarker([lat, lng], {
                    radius: 8,
                    color: "#ffffff",
                    weight: 2.5,
                    fillColor: "#2563eb",
                    fillOpacity: 1,
                })
                    .bindPopup(`<strong>Your Current Location</strong><br>Accuracy: ±${Math.round(accuracy)} m`)
                    .addTo(state.publicMap)
                    .openPopup();
            }
            targetMap.setView([lat, lng], 16, { animate: true });
            if (statusEl) {
                statusEl.textContent = `Centered on your current location (±${Math.round(accuracy)} m accuracy).`;
            }
        },
        (err) => {
            const msg =
                err.code === 1
                    ? "Location permission denied. Enable location access in your browser to center on your position."
                    : `Could not get current location: ${err.message}`;
            if (statusEl) {
                statusEl.textContent = msg;
            } else {
                alert(msg);
            }
        },
        { enableHighAccuracy: true, timeout: 12000, maximumAge: 0 }
    );
}

// ------------------------------------------------------------------
// Nearby 500m Alerts & Route Safety
// ------------------------------------------------------------------
function initRouteMap() {
    if (state.routeMap || typeof L === "undefined") return;
    state.routeMap = createConfiguredMap("route-alert-map", [20.75, 81.6], 8, "route");
    state.routeLayer = L.layerGroup().addTo(state.routeMap);
    state.routeMarkersLayer = L.layerGroup().addTo(state.routeMap);
}

function fillKankerRaipur() {
    document.getElementById("route-start").value = "Kanker";
    document.getElementById("route-end").value = "Raipur";
    planRouteWithQueries("Kanker", "Raipur");
}

async function planRoute(event) {
    event.preventDefault();
    const start = document.getElementById("route-start").value;
    const dest = document.getElementById("route-end").value;
    await planRouteWithQueries(start, dest);
}

async function planRouteWithQueries(start, destination) {
    initRouteMap();
    const summaryBox = document.getElementById("route-summary-box");
    summaryBox.classList.remove("hidden");
    summaryBox.innerHTML = "Scanning route corridor for reported hazards...";

    try {
        const data = await apiFetch("/api/routes/plan", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ start, destination, corridor_width_m: 1500 }),
        });
        state.activeRoute = data;
        state.alertedIds.clear();

        summaryBox.innerHTML = `
            <strong>${esc(data.start.name)} → ${esc(data.end.name)}</strong><br>
            Distance: <b>${data.distance_km} km</b> (~${data.duration_min} min) •
            Active hazards on route: <b>${data.route_hazards.length}</b><br>
            <span class="muted">Provider: ${esc(data.routing_provider)}</span>
        `;

        if (state.routeMap && typeof L !== "undefined") {
            state.routeLayer.clearLayers();
            state.routeMarkersLayer.clearLayers();

            const poly = L.polyline(data.polyline, {
                color: "#1d4ed8",
                weight: 5,
                opacity: 0.85,
            }).addTo(state.routeLayer);

            L.marker([data.start.lat, data.start.lng])
                .bindPopup(`Start: ${esc(data.start.name)}`)
                .addTo(state.routeMarkersLayer);
            L.marker([data.end.lat, data.end.lng])
                .bindPopup(`Destination: ${esc(data.end.name)}`)
                .addTo(state.routeMarkersLayer);

            data.route_hazards.forEach((h) => {
                L.circleMarker([h.latitude, h.longitude], {
                    radius: 9,
                    color: "#fff",
                    weight: 2,
                    fillColor: markerColorForReport(h),
                    fillOpacity: 0.95,
                })
                    .bindPopup(
                        `<strong>${esc(h.hazard_type)}</strong> (${esc(h.severity)})<br>Km ${h.km_along_route} along route<br>${esc(h.address)}<br><button onclick="openReportModal('${esc(h.report_id)}')" style="margin-top:4px;padding:4px 8px;border:none;border-radius:4px;background:#1d4ed8;color:#fff;cursor:pointer;">Details</button>`
                    )
                    .addTo(state.routeMarkersLayer);
            });

            state.routeMap.fitBounds(poly.getBounds(), { padding: [30, 30] });
        }

        const strip = document.getElementById("route-hazards-strip");
        strip.innerHTML = data.route_hazards.length
            ? data.route_hazards
                  .map(
                      (h) => `
                      <div class="route-hazard-chip" onclick="openReportModal('${esc(h.report_id)}')">
                          <div class="hazard-item-top">
                              <strong>${esc(h.hazard_type)}</strong>
                              <span class="badge sev-${esc(h.severity)}">${esc(h.severity)}</span>
                          </div>
                          <div>Km ${h.km_along_route} • ${esc(h.status)}</div>
                          <div class="muted">${esc(h.address)}</div>
                      </div>`
                  )
                  .join("")
            : `<p class="muted">No active hazards found along this route corridor.</p>`;
    } catch (err) {
        summaryBox.innerHTML = `<span style="color:#b91c1c">${esc(err.message)}</span>`;
    }
}

function toggleLiveGPSMonitor() {
    const btn = document.getElementById("start-gps-btn");
    const statusEl = document.getElementById("gps-monitor-status");

    if (state.gpsWatchId !== null) {
        navigator.geolocation.clearWatch(state.gpsWatchId);
        state.gpsWatchId = null;
        btn.textContent = "Start Live GPS Alerts";
        statusEl.textContent = "Live GPS monitoring stopped.";
        return;
    }

    if (!navigator.geolocation) {
        statusEl.textContent = "Browser geolocation is unavailable.";
        return;
    }

    if (document.getElementById("browser-notif-toggle").checked && "Notification" in window) {
        Notification.requestPermission();
    }

    btn.textContent = "Stop Live GPS Alerts";
    statusEl.textContent = "Monitoring live GPS position for hazards ahead...";

    state.gpsWatchId = navigator.geolocation.watchPosition(
        async (pos) => {
            const lat = pos.coords.latitude;
            const lng = pos.coords.longitude;
            let heading = pos.coords.heading;
            if ((heading === null || Number.isNaN(heading)) && state.lastPos) {
                heading = computeBearing(state.lastPos.lat, state.lastPos.lng, lat, lng);
            }
            state.lastPos = { lat, lng };
            statusEl.textContent = `GPS active: ${lat.toFixed(5)}, ${lng.toFixed(5)}`;
            await checkPositionForAlerts(lat, lng, heading);
        },
        (err) => {
            statusEl.textContent = `GPS watch error: ${err.message}`;
        },
        { enableHighAccuracy: true, maximumAge: 3000, timeout: 10000 }
    );
}

function toggleRouteSimulation() {
    const btn = document.getElementById("sim-drive-btn");
    if (state.simTimerId !== null) {
        clearInterval(state.simTimerId);
        state.simTimerId = null;
        btn.textContent = "Simulate Drive on Route";
        return;
    }

    if (!state.activeRoute || !state.activeRoute.polyline || state.activeRoute.polyline.length < 2) {
        alert("Please scan a route first (e.g., Kanker → Raipur).");
        return;
    }

    // Build dense 300m-spaced points along the route polyline for smooth simulation
    const densePoints = buildDenseRoutePoints(state.activeRoute.polyline, 250);
    state.simIndex = 0;
    state.alertedIds.clear();
    state.dismissedIds.clear();
    btn.textContent = "Stop Simulation";
    document.getElementById("gps-monitor-status").textContent =
        "Simulating drive along selected route (approaching hazards at 500m)...";

    state.simTimerId = setInterval(async () => {
        if (state.simIndex >= densePoints.length) {
            clearInterval(state.simTimerId);
            state.simTimerId = null;
            btn.textContent = "Simulate Drive on Route";
            document.getElementById("gps-monitor-status").textContent = "Route simulation complete.";
            return;
        }
        const pt = densePoints[state.simIndex];
        const nextPt = densePoints[Math.min(state.simIndex + 1, densePoints.length - 1)];
        const heading = computeBearing(pt[0], pt[1], nextPt[0], nextPt[1]);
        state.simIndex += 1;

        if (state.routeMap && typeof L !== "undefined") {
            if (!state.travelerMarker) {
                state.travelerMarker = L.circleMarker(pt, {
                    radius: 8,
                    color: "#fff",
                    weight: 2,
                    fillColor: "#0f766e",
                    fillOpacity: 1,
                }).addTo(state.routeMap);
            } else {
                state.travelerMarker.setLatLng(pt);
            }
            state.routeMap.panTo(pt, { animate: true });
        }

        await checkPositionForAlerts(pt[0], pt[1], heading);
    }, 900);
}

function buildDenseRoutePoints(polyline, stepMeters) {
    const out = [];
    for (let i = 0; i < polyline.length - 1; i++) {
        const [lat1, lng1] = polyline[i];
        const [lat2, lng2] = polyline[i + 1];
        const segM = haversineM(lat1, lng1, lat2, lng2);
        const steps = Math.max(1, Math.ceil(segM / stepMeters));
        for (let s = 0; s < steps; s++) {
            const t = s / steps;
            out.push([lat1 + (lat2 - lat1) * t, lng1 + (lng2 - lng1) * t]);
        }
    }
    out.push(polyline[polyline.length - 1]);
    return out;
}

function haversineM(lat1, lng1, lat2, lng2) {
    const R = 6371000;
    const toRad = (v) => (v * Math.PI) / 180;
    const dLat = toRad(lat2 - lat1);
    const dLng = toRad(lng2 - lng1);
    const a =
        Math.sin(dLat / 2) ** 2 +
        Math.cos(toRad(lat1)) * Math.cos(toRad(lat2)) * Math.sin(dLng / 2) ** 2;
    return 2 * R * Math.atan2(Math.sqrt(a), Math.sqrt(1 - a));
}

function computeBearing(lat1, lng1, lat2, lng2) {
    const toRad = (v) => (v * Math.PI) / 180;
    const toDeg = (v) => (v * 180) / Math.PI;
    const y = Math.sin(toRad(lng2 - lng1)) * Math.cos(toRad(lat2));
    const x =
        Math.cos(toRad(lat1)) * Math.sin(toRad(lat2)) -
        Math.sin(toRad(lat1)) * Math.cos(toRad(lat2)) * Math.cos(toRad(lng2 - lng1));
    return (toDeg(Math.atan2(y, x)) + 360) % 360;
}

async function checkPositionForAlerts(lat, lng, headingDeg) {
    const radiusM = Number(document.getElementById("alert-radius-select").value) || 500;
    try {
        const data = await apiFetch("/api/alerts/check", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
                latitude: lat,
                longitude: lng,
                radius_m: radiusM,
                heading_deg: headingDeg,
                route_polyline: state.activeRoute ? state.activeRoute.polyline : null,
            }),
        });

        const panel = document.getElementById("active-warnings-list");
        const activeList = (data.warnings || []).filter((w) => !state.dismissedIds.has(w.report_id));
        panel.innerHTML = activeList
            .map(
                (w) => `
                <div class="warning-banner">
                    <div class="warning-banner-head">
                        <span>⚠️ ${esc(w.hazard_type)} (${esc(w.severity)})</span>
                        <button class="btn-link" onclick="dismissHazardAlert('${esc(w.report_id)}')">Dismiss</button>
                    </div>
                    <p>${esc(w.alert_message)}</p>
                    <small class="muted">${esc(w.address)} • ${esc(w.relevance)}</small>
                </div>`
            )
            .join("");

        activeList.forEach((w) => {
            if (!state.alertedIds.has(w.report_id)) {
                state.alertedIds.add(w.report_id);
                triggerFloatingAlert(w);
            }
        });
    } catch (err) {
        console.error("Alert check error:", err);
    }
}

function triggerFloatingAlert(warning) {
    const stack = document.getElementById("live-alert-stack");
    const el = document.createElement("div");
    el.className = "warning-banner";
    el.id = `float-alert-${warning.report_id}`;
    el.innerHTML = `
        <div class="warning-banner-head">
            <span>⚠️ ROAD HAZARD AHEAD</span>
            <button class="btn-link" onclick="dismissHazardAlert('${esc(warning.report_id)}')">Dismiss</button>
        </div>
        <p>${esc(warning.alert_message)}</p>
        <div style="display:flex;justify-content:space-between;align-items:center;">
            <small class="muted">${esc(warning.address || warning.report_id)}</small>
            <button class="btn btn-outline btn-sm" onclick="openReportModal('${esc(warning.report_id)}')">View</button>
        </div>
    `;
    stack.prepend(el);

    if (document.getElementById("audio-alert-toggle").checked) {
        playAlertToneAndSpeech(warning.alert_message);
    }
    if (
        document.getElementById("browser-notif-toggle").checked &&
        "Notification" in window &&
        Notification.permission === "granted"
    ) {
        new Notification("ROAD HAZARD SAFETY SYSTEM — Hazard Ahead", { body: warning.alert_message });
    }
}

function dismissHazardAlert(reportId) {
    state.dismissedIds.add(reportId);
    const floating = document.getElementById(`float-alert-${reportId}`);
    if (floating) floating.remove();
    const panelCards = document.querySelectorAll("#active-warnings-list .warning-banner");
    panelCards.forEach((card) => {
        if (card.innerHTML.includes(reportId)) card.remove();
    });
}

function playAlertToneAndSpeech(text) {
    try {
        const AudioCtx = window.AudioContext || window.webkitAudioContext;
        if (AudioCtx) {
            const ctx = new AudioCtx();
            const osc = ctx.createOscillator();
            const gain = ctx.createGain();
            osc.type = "triangle";
            osc.frequency.setValueAtTime(780, ctx.currentTime);
            osc.frequency.setValueAtTime(580, ctx.currentTime + 0.15);
            gain.gain.setValueAtTime(0.15, ctx.currentTime);
            gain.gain.exponentialRampToValueAtTime(0.001, ctx.currentTime + 0.35);
            osc.connect(gain);
            gain.connect(ctx.destination);
            osc.start();
            osc.stop(ctx.currentTime + 0.36);
        }
    } catch {
        // Ignore audio autoplay blocks
    }
    if ("speechSynthesis" in window) {
        try {
            window.speechSynthesis.cancel();
            const utter = new SpeechSynthesisUtterance(text);
            utter.rate = 1.02;
            window.speechSynthesis.speak(utter);
        } catch {
            // Ignore speech synthesis failures
        }
    }
}

// ------------------------------------------------------------------
// Authority / PWD / Municipal Dashboard
// ------------------------------------------------------------------
async function loadAuthorityDashboard() {
    const gate = document.getElementById("authority-login-gate");
    const ws = document.getElementById("authority-workspace");

    if (!state.user || !["authority", "admin"].includes(state.user.role)) {
        gate.classList.remove("hidden");
        ws.classList.add("hidden");
        return;
    }

    gate.classList.add("hidden");
    ws.classList.remove("hidden");

    const params = new URLSearchParams();
    const area = document.getElementById("auth-filter-area").value.trim();
    const sev = document.getElementById("auth-filter-severity").value;
    const st = document.getElementById("auth-filter-status").value;
    if (area) params.set("area", area);
    if (sev) params.set("severity", sev);
    if (st) params.set("status", st);

    try {
        const data = await apiFetch(`/api/authority/dashboard?${params.toString()}`);
        const stats = data.stats;
        document.getElementById("auth-kpi-total").textContent = stats.total_reports;
        document.getElementById("auth-kpi-pending").textContent = stats.pending_reports;
        document.getElementById("auth-kpi-high").textContent = stats.high_priority_reports;
        document.getElementById("auth-kpi-progress").textContent = stats.in_progress_repairs;
        document.getElementById("auth-kpi-resolved").textContent = stats.resolved_reports;

        const tbody = document.getElementById("authority-table-body");
        tbody.innerHTML = data.reports.length
            ? data.reports
                  .map(
                      (r) => `
                      <tr>
                          <td>${
                              r.image_url
                                  ? `<img class="thumb-mini" src="${esc(apiUrl(r.annotated_image_url || r.image_url))}" alt="Hazard">`
                                  : `<span class="muted">—</span>`
                          }</td>
                          <td><strong>${esc(r.report_id)}</strong></td>
                          <td>${esc(r.hazard_type)}</td>
                          <td><span class="badge sev-${esc(r.severity)}">${esc(r.severity)}</span></td>
                          <td>${esc(r.address || `${r.latitude.toFixed(4)}, ${r.longitude.toFixed(4)}`)}</td>
                          <td>${esc(r.authority_name || "Unassigned")}</td>
                          <td><span class="badge ${statusClass(r.status)}">${esc(r.status)}</span></td>
                          <td><button class="btn btn-outline btn-sm" onclick="openReportModal('${esc(r.report_id)}', true)">Manage</button></td>
                      </tr>`
                  )
                  .join("")
            : `<tr><td colspan="8" class="muted">No reports match the current filters.</td></tr>`;

        renderAuthorityMap(data.reports);

        const smtpNote = document.getElementById("smtp-status-note");
        const notifCaps = state.systemInfo && state.systemInfo.notifications;
        smtpNote.textContent =
            notifCaps && notifCaps.smtp_email_configured
                ? "SMTP is configured: real emails are sent to matched departments."
                : "SMTP is not configured: notifications are logged honestly as demo_queued (no fake emails sent to real offices).";

        const logBox = document.getElementById("authority-notif-log");
        logBox.innerHTML = data.notifications.length
            ? data.notifications
                  .map(
                      (n) => `
                      <div class="notif-item">
                          <div><strong>${esc(n.report_id)}</strong> → ${esc(n.recipient)}</div>
                          <div>Status: <code>${esc(n.delivery_status)}</code> • ${formatDate(n.created_at)}</div>
                      </div>`
                  )
                  .join("")
            : `<p class="muted">No notification records yet.</p>`;
    } catch (err) {
        console.error("Authority dashboard error:", err);
    }
}

function renderAuthorityMap(reports) {
    if (typeof L === "undefined") return;
    if (!state.authorityMap) {
        state.authorityMap = createConfiguredMap("authority-map", [20.8, 81.6], 7);
        state.authorityMarkersLayer = L.layerGroup().addTo(state.authorityMap);
    }
    setTimeout(() => state.authorityMap.invalidateSize(), 120);
    state.authorityMarkersLayer.clearLayers();
    const bounds = [];
    reports.forEach((r) => {
        L.circleMarker([r.latitude, r.longitude], {
            radius: 7,
            color: "#fff",
            weight: 1.5,
            fillColor: markerColorForReport(r),
            fillOpacity: 0.9,
        })
            .bindPopup(`<b>${esc(r.report_id)}</b>: ${esc(r.hazard_type)} (${esc(r.status)})`)
            .addTo(state.authorityMarkersLayer);
        bounds.push([r.latitude, r.longitude]);
    });
    if (bounds.length) {
        state.authorityMap.fitBounds(bounds, { padding: [24, 24], maxZoom: 12 });
    }
}

// ------------------------------------------------------------------
// Report Detail Modal & Authority Update Form
// ------------------------------------------------------------------
async function openReportModal(reportId, forceAuthorityView = false) {
    const modal = document.getElementById("detail-modal");
    const body = document.getElementById("detail-modal-body");
    modal.classList.remove("hidden");
    body.innerHTML = `<p class="muted">Loading report ${esc(reportId)}...</p>`;

    try {
        const r = await apiFetch(`/api/reports/${encodeURIComponent(reportId)}`);
        const isAuthority = state.user && ["authority", "admin"].includes(state.user.role);
        const statuses = ["Pending", "Verified", "Assigned", "In Progress", "Resolved", "Rejected"];

        const authOptions = state.authorities
            .map(
                (a) =>
                    `<option value="${esc(a.authority_id)}" ${
                        r.assigned_authority === a.authority_id ? "selected" : ""
                    }>${esc(a.department_name)}</option>`
            )
            .join("");

        const statusOptions = statuses
            .map((s) => `<option value="${s}" ${r.status === s ? "selected" : ""}>${s}</option>`)
            .join("");

        const updatesHtml = (r.repair_updates || []).length
            ? `<ul class="timeline-list">${r.repair_updates
                  .map(
                      (u) => `<li>
                          <strong>${esc(u.status)}</strong> — ${esc(u.remarks)}<br>
                          <span class="muted">${esc(u.updated_by)} • ${formatDate(u.updated_at)}</span>
                      </li>`
                  )
                  .join("")}</ul>`
            : `<p class="muted">No repair updates logged yet.</p>`;

        const authPanelHtml =
            isAuthority || forceAuthorityView
                ? isAuthority
                    ? `
                    <div class="card mt-16" style="background:#f8fafc;">
                        <h4>Authority Repair Workflow Update</h4>
                        <form onsubmit="submitAuthorityUpdate(event, '${esc(r.report_id)}')" class="mt-16">
                            <div class="form-row">
                                <div class="form-group">
                                    <label>Assign Department</label>
                                    <select id="modal-assign-auth">${authOptions}</select>
                                </div>
                                <div class="form-group">
                                    <label>Update Status</label>
                                    <select id="modal-update-status">${statusOptions}</select>
                                </div>
                            </div>
                            <div class="form-group">
                                <label>Repair / Inspection Remarks</label>
                                <textarea id="modal-update-remarks" rows="2" placeholder="Crew assigned, materials dispatched, or repair completed..."></textarea>
                            </div>
                            <div id="modal-update-error" class="inline-error hidden"></div>
                            <button type="submit" class="btn btn-primary btn-sm">Save Authority Update</button>
                        </form>
                    </div>`
                    : `<div class="info-callout">Sign in as an Authority user to modify repair status.</div>`
                : "";

        body.innerHTML = `
            <div style="display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap;padding-right:28px;">
                <h2>${esc(r.hazard_type)} — ${esc(r.report_id)}</h2>
                <div>
                    <span class="badge sev-${esc(r.severity)}">${esc(r.severity)}</span>
                    <span class="badge ${statusClass(r.status)}">${esc(r.status)}</span>
                </div>
            </div>
            <p class="muted" style="margin-top:6px;">
                ${esc(r.address || "Address not specified")} • Coordinates: <code>${r.latitude.toFixed(6)}, ${r.longitude.toFixed(6)}</code>
            </p>
            <div class="modal-images-grid">
                <div>
                    <span class="mini-label">Original Uploaded Photo</span>
                    <img src="${esc(apiUrl(r.image_url))}" alt="Original road hazard">
                </div>
                <div>
                    <span class="mini-label">AI Hazard Detection Overlay</span>
                    <img src="${esc(apiUrl(r.annotated_image_url || r.image_url))}" alt="AI annotated road hazard">
                </div>
            </div>
            <p><strong>Description:</strong> ${esc(r.description || "No additional description.")}</p>
            <p class="muted" style="margin-top:6px;">
                <strong>Assigned Department:</strong> ${esc(r.authority_name || "Unassigned")} •
                <strong>Reported:</strong> ${formatDate(r.created_at)}
                ${r.repaired_at ? `• <strong>Repaired:</strong> ${formatDate(r.repaired_at)}` : ""}
            </p>
            ${authPanelHtml}
            <h4 class="mt-16">Repair Tracking Timeline</h4>
            ${updatesHtml}
        `;
    } catch (err) {
        body.innerHTML = `<div class="inline-error">${esc(err.message)}</div>`;
    }
}

function closeDetailModal() {
    document.getElementById("detail-modal").classList.add("hidden");
}

async function submitAuthorityUpdate(event, reportId) {
    event.preventDefault();
    const errEl = document.getElementById("modal-update-error");
    errEl.classList.add("hidden");

    const statusVal = document.getElementById("modal-update-status").value;
    const assignedAuth = document.getElementById("modal-assign-auth").value;
    const remarks = document.getElementById("modal-update-remarks").value;

    try {
        await apiFetch(`/api/authority/reports/${encodeURIComponent(reportId)}`, {
            method: "PATCH",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
                status: statusVal,
                assigned_authority: assignedAuth || null,
                remarks,
            }),
        });
        await openReportModal(reportId, true);
        loadAuthorityDashboard();
        renderOverview();
    } catch (err) {
        errEl.textContent = err.message;
        errEl.classList.remove("hidden");
    }
}

// ------------------------------------------------------------------
// My Reports & Lookup
// ------------------------------------------------------------------
async function lookupReportById(event) {
    event.preventDefault();
    const id = document.getElementById("lookup-report-id").value.trim();
    if (!id) return;
    await performReportLookup(id);
}

async function performReportLookup(reportId) {
    const out = document.getElementById("lookup-result");
    out.innerHTML = `<p class="muted">Searching for ${esc(reportId)}...</p>`;
    try {
        const r = await apiFetch(`/api/reports/${encodeURIComponent(reportId)}`);
        out.innerHTML = `
            <div class="hazard-item-card" onclick="openReportModal('${esc(r.report_id)}')">
                <div class="hazard-item-top">
                    <strong>${esc(r.report_id)} — ${esc(r.hazard_type)}</strong>
                    <div>
                        <span class="badge sev-${esc(r.severity)}">${esc(r.severity)}</span>
                        <span class="badge ${statusClass(r.status)}">${esc(r.status)}</span>
                    </div>
                </div>
                <div class="hazard-meta">${esc(r.address || "")} • Assigned to: ${esc(r.authority_name)}</div>
                <div class="hazard-meta">Click to view full repair timeline &amp; photos</div>
            </div>
        `;
    } catch (err) {
        out.innerHTML = `<div class="inline-error">${esc(err.message)}</div>`;
    }
}

async function loadMyReports() {
    const listEl = document.getElementById("my-reports-list");
    if (!state.user) {
        listEl.innerHTML = `<p class="muted">Sign in to view all reports linked to your citizen account, or track any report above using its Report ID.</p>`;
        return;
    }
    try {
        const rows = await apiFetch("/api/my-reports");
        listEl.innerHTML = rows.length
            ? rows
                  .map(
                      (r) => `
                      <div class="hazard-item-card" onclick="openReportModal('${esc(r.report_id)}')">
                          <div class="hazard-item-top">
                              <strong>${esc(r.report_id)} — ${esc(r.hazard_type)}</strong>
                              <span class="badge ${statusClass(r.status)}">${esc(r.status)}</span>
                          </div>
                          <div class="hazard-meta">${esc(r.address || "")} • ${formatDate(r.created_at)}</div>
                      </div>`
                  )
                  .join("")
            : `<p class="muted">No reports submitted under this account yet.</p>`;
    } catch (err) {
        listEl.innerHTML = `<div class="inline-error">${esc(err.message)}</div>`;
    }
}

// ------------------------------------------------------------------
// About Integrations Panel
// ------------------------------------------------------------------
function renderAboutIntegrations() {
    const info = state.systemInfo;
    if (!info) return;
    const box = document.getElementById("about-integration-status");
    box.innerHTML = `
        <div class="integration-tile">
            <strong>Database &amp; Photo Storage</strong>
            <p class="muted">${info.supabase_configured ? "Connected to Supabase PostgreSQL + Storage" : "Running in local SQLite + Disk Demo Mode (configure SUPABASE_URL in .env for cloud)"}</p>
        </div>
        <div class="integration-tile">
            <strong>Authority Email Dispatch</strong>
            <p class="muted">${info.notifications.smtp_email_configured ? "Real SMTP configured and active" : "Demo Audit Queue active (no fake emails sent; configure SMTP_* in .env to enable real mail)"}</p>
        </div>
        <div class="integration-tile">
            <strong>Google Maps / Push Status</strong>
            <p class="muted">Google Maps API Key: ${info.google_maps_key_configured ? "Configured" : "Not set (using free OpenStreetMap/Leaflet + OSRM)"}<br>FCM Push Key: ${info.notifications.fcm_push_configured ? "Configured" : "Not set"}</p>
        </div>
    `;
}

// ------------------------------------------------------------------
// Authentication Modal
// ------------------------------------------------------------------
function openAuthModal() {
    document.getElementById("auth-modal").classList.remove("hidden");
}

function closeAuthModal() {
    document.getElementById("auth-modal").classList.add("hidden");
}

function switchAuthTab(tab) {
    document.getElementById("tab-signin").classList.toggle("active", tab === "signin");
    document.getElementById("tab-register").classList.toggle("active", tab === "register");
    document.getElementById("signin-form").classList.toggle("hidden", tab !== "signin");
    document.getElementById("register-form").classList.toggle("hidden", tab !== "register");
}

function fillDemoLogin(email, password) {
    document.getElementById("login-email").value = email;
    document.getElementById("login-password").value = password;
}

async function demoLoginAuthority() {
    openAuthModal();
    switchAuthTab("signin");
    fillDemoLogin("authority@pwd-demo.gov.in", "Authority@123");
    await performLogin("authority@pwd-demo.gov.in", "Authority@123");
}

async function submitLogin(event) {
    event.preventDefault();
    await performLogin(
        document.getElementById("login-email").value,
        document.getElementById("login-password").value
    );
}

async function performLogin(email, password) {
    const errEl = document.getElementById("auth-error");
    errEl.classList.add("hidden");
    try {
        const res = await apiFetch("/api/auth/login", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ email, password }),
        });
        state.user = res.user;
        updateUserChrome();
        closeAuthModal();
        loadAuthorityDashboard();
        loadMyReports();
    } catch (err) {
        errEl.textContent = err.message;
        errEl.classList.remove("hidden");
    }
}

async function submitRegister(event) {
    event.preventDefault();
    const errEl = document.getElementById("reg-error");
    errEl.classList.add("hidden");
    try {
        const res = await apiFetch("/api/auth/register", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
                name: document.getElementById("reg-name").value,
                email: document.getElementById("reg-email").value,
                password: document.getElementById("reg-password").value,
            }),
        });
        state.user = res.user;
        updateUserChrome();
        closeAuthModal();
        loadMyReports();
    } catch (err) {
        errEl.textContent = err.message;
        errEl.classList.remove("hidden");
    }
}

async function logoutUser() {
    await apiFetch("/api/auth/logout", { method: "POST" });
    state.user = null;
    updateUserChrome();
    loadAuthorityDashboard();
    loadMyReports();
}
