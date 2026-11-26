"""Geospatial utilities: Haversine distance, forward-cone bearing check,
route hazard filtering, local place search, reverse geocoding, POI discovery,
and corridor routing (OSRM + built-in fallback).
"""

from __future__ import annotations

import logging
import math
import re
from typing import Any

import requests

logger = logging.getLogger(__name__)

EARTH_RADIUS_M = 6_371_000.0
OSM_HEADERS = {"User-Agent": "RoadHazardSafetySystem/2.0 (CollegeProjectDemo)"}

# Offline fallback coordinates (only used if online Nominatim/Photon geocoding is unavailable
# or for exact bare city fast-match in offline route demos)
KNOWN_PLACES: dict[str, dict[str, Any]] = {
    "kanker": {"name": "Kanker, Chhattisgarh", "lat": 20.2719, "lng": 81.4931},
    "charama": {"name": "Charama, Chhattisgarh", "lat": 20.4833, "lng": 81.5333},
    "dhamtari": {"name": "Dhamtari, Chhattisgarh", "lat": 20.7072, "lng": 81.5498},
    "kurud": {"name": "Kurud, Chhattisgarh", "lat": 20.8295, "lng": 81.7114},
    "abhanpur": {"name": "Abhanpur, Chhattisgarh", "lat": 21.0574, "lng": 81.7478},
    "naya raipur": {"name": "Atal Nagar-Nava Raipur, Chhattisgarh", "lat": 21.1619, "lng": 81.7867},
    "raipur": {"name": "Raipur, Chhattisgarh", "lat": 21.2514, "lng": 81.6296},
    "bhilai": {"name": "Bhilai, Chhattisgarh", "lat": 21.1938, "lng": 81.3509},
    "smriti nagar, bhilai": {"name": "Smriti Nagar, Bhilai, Durg, Chhattisgarh", "lat": 21.2131, "lng": 81.3186},
    "smriti nagar bhilai": {"name": "Smriti Nagar, Bhilai, Durg, Chhattisgarh", "lat": 21.2131, "lng": 81.3186},
    "junwani, bhilai": {"name": "Junwani, Bhilai, Durg, Chhattisgarh", "lat": 21.2244, "lng": 81.3208},
    "nehru nagar, bhilai": {"name": "Nehru Nagar, Bhilai, Durg, Chhattisgarh", "lat": 21.2016, "lng": 81.3249},
    "supela, bhilai": {"name": "Supela, Bhilai, Durg, Chhattisgarh", "lat": 21.2082, "lng": 81.3484},
    "durg railway station": {"name": "Durg Junction Railway Station, Durg, Chhattisgarh", "lat": 21.1950, "lng": 81.2923},
    "durg": {"name": "Durg, Chhattisgarh", "lat": 21.1904, "lng": 81.2849},
    "bilaspur": {"name": "Bilaspur, Chhattisgarh", "lat": 22.0797, "lng": 82.1409},
    "jagdalpur": {"name": "Jagdalpur, Chhattisgarh", "lat": 19.0785, "lng": 82.0216},
    "korba": {"name": "Korba, Chhattisgarh", "lat": 22.3595, "lng": 82.7501},
    "rajnandgaon": {"name": "Rajnandgaon, Chhattisgarh", "lat": 21.0972, "lng": 81.0365},
    "delhi": {"name": "New Delhi, India", "lat": 28.6139, "lng": 77.2090},
    "mumbai": {"name": "Mumbai, India", "lat": 19.0760, "lng": 72.8777},
    "bengaluru": {"name": "Bengaluru, India", "lat": 12.9716, "lng": 77.5946},
    "hyderabad": {"name": "Hyderabad, India", "lat": 17.3850, "lng": 78.4867},
}

CITY_DISAMBIGUATION_HINTS: dict[str, tuple[str, ...]] = {
    "bhilai": ("bhilai", "durg", "chhattisgarh"),
    "durg": ("durg", "bhilai", "chhattisgarh"),
    "raipur": ("raipur", "chhattisgarh"),
    "kanker": ("kanker", "chhattisgarh"),
    "dhamtari": ("dhamtari", "chhattisgarh"),
    "bilaspur": ("bilaspur", "chhattisgarh"),
    "korba": ("korba", "chhattisgarh"),
    "rajnandgaon": ("rajnandgaon", "chhattisgarh"),
}

# Realistic NH-30 corridor geometry between Kanker and Raipur (offline fallback)
NH30_KANKER_RAIPUR_POLYLINE: list[list[float]] = [
    [20.2719, 81.4931],  # Kanker
    [20.3420, 81.5085],  # NH-30 North Kanker
    [20.4150, 81.5210],
    [20.4833, 81.5333],  # Charama
    [20.5620, 81.5380],
    [20.6380, 81.5440],
    [20.7072, 81.5498],  # Dhamtari
    [20.7680, 81.6280],
    [20.8295, 81.7114],  # Kurud
    [20.9450, 81.7320],
    [21.0574, 81.7478],  # Abhanpur
    [21.1480, 81.6920],
    [21.2020, 81.6550],  # Pachpedi Naka approach
    [21.2514, 81.6296],  # Raipur
]


def haversine_meters(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    """Great-circle distance between two WGS84 points in meters."""
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lng2 - lng1)
    a = (
        math.sin(dphi / 2) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2) ** 2
    )
    return 2.0 * EARTH_RADIUS_M * math.atan2(math.sqrt(a), math.sqrt(1.0 - a))


def initial_bearing_deg(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    """Forward azimuth (0..360 degrees clockwise from North) from point 1 to point 2."""
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    dlambda = math.radians(lng2 - lng1)
    y = math.sin(dlambda) * math.cos(phi2)
    x = math.cos(phi1) * math.sin(phi2) - math.sin(phi1) * math.cos(phi2) * math.cos(
        dlambda
    )
    return (math.degrees(math.atan2(y, x)) + 360.0) % 360.0


def angular_diff_deg(a: float, b: float) -> float:
    """Smallest signed-magnitude angle difference in degrees (0..180)."""
    diff = abs((a - b + 180.0) % 360.0 - 180.0)
    return diff


def point_to_segment_distance_m(
    plat: float, plng: float, lat1: float, lng1: float, lat2: float, lng2: float
) -> tuple[float, float]:
    """Approximate distance in meters from point P to segment AB using equirectangular projection,
    plus normalized projection factor t in [0, 1]."""
    ref_lat = math.radians((lat1 + lat2) / 2.0)
    m_per_deg_lat = 111_132.92
    m_per_deg_lng = 111_412.84 * max(math.cos(ref_lat), 0.1)

    ax, ay = 0.0, 0.0
    bx = (lng2 - lng1) * m_per_deg_lng
    by = (lat2 - lat1) * m_per_deg_lat
    px = (plng - lng1) * m_per_deg_lng
    py = (plat - lat1) * m_per_deg_lat

    ab2 = bx * bx + by * by
    if ab2 <= 1e-6:
        return math.hypot(px - ax, py - ay), 0.0

    t = max(0.0, min(1.0, (px * bx + py * by) / ab2))
    proj_x = ax + t * bx
    proj_y = ay + t * by
    return math.hypot(px - proj_x, py - proj_y), t


def distance_to_polyline_m(
    plat: float, plng: float, polyline: list[list[float]]
) -> tuple[float, int, float]:
    """Returns (min_distance_m, best_segment_index, cumulative_fraction_along_route)."""
    if len(polyline) < 2:
        if not polyline:
            return float("inf"), 0, 0.0
        return haversine_meters(plat, plng, polyline[0][0], polyline[0][1]), 0, 0.0

    best_dist = float("inf")
    best_idx = 0
    best_t = 0.0
    seg_lengths: list[float] = []

    for i in range(len(polyline) - 1):
        lat1, lng1 = polyline[i]
        lat2, lng2 = polyline[i + 1]
        seg_lengths.append(haversine_meters(lat1, lng1, lat2, lng2))
        dist, t = point_to_segment_distance_m(plat, plng, lat1, lng1, lat2, lng2)
        if dist < best_dist:
            best_dist = dist
            best_idx = i
            best_t = t

    total_len = max(sum(seg_lengths), 1.0)
    dist_before = sum(seg_lengths[:best_idx]) + best_t * seg_lengths[best_idx]
    return best_dist, best_idx, dist_before / total_len


def evaluate_nearby_hazards(
    lat: float,
    lng: float,
    hazards: list[dict[str, Any]],
    radius_m: float = 500.0,
    heading_deg: float | None = None,
    route_polyline: list[list[float]] | None = None,
) -> list[dict[str, Any]]:
    """Evaluate active hazards relative to a traveler's position, heading, and optional route.

    Checks whether each hazard is both within `radius_m` AND ahead/relevant to the route
    (not behind the traveler when heading or route progress is known).
    """
    active = [
        h
        for h in hazards
        if h.get("status") not in ("Resolved", "Rejected")
    ]

    traveler_progress = None
    if route_polyline and len(route_polyline) >= 2:
        _, _, traveler_progress = distance_to_polyline_m(lat, lng, route_polyline)

    warnings: list[dict[str, Any]] = []
    for h in active:
        h_lat = float(h["latitude"])
        h_lng = float(h["longitude"])
        dist = haversine_meters(lat, lng, h_lat, h_lng)
        if dist > radius_m:
            continue

        bearing = initial_bearing_deg(lat, lng, h_lat, h_lng)
        is_ahead = True
        relevance_reason = "within alert radius"

        if route_polyline and len(route_polyline) >= 2 and traveler_progress is not None:
            route_dist, _, hazard_progress = distance_to_polyline_m(
                h_lat, h_lng, route_polyline
            )
            if route_dist > max(350.0, radius_m * 0.7):
                continue
            if hazard_progress + 0.002 < traveler_progress:
                is_ahead = False
            else:
                relevance_reason = "ahead on selected route"
        elif heading_deg is not None:
            # Allow 70-degree forward cone; always include if very close (< 60m)
            diff = angular_diff_deg(heading_deg, bearing)
            if dist > 60.0 and diff > 70.0:
                is_ahead = False
            else:
                relevance_reason = f"ahead in travel cone ({int(round(diff))}° off heading)"

        if not is_ahead:
            continue

        rounded_m = max(10, int(round(dist / 10.0) * 10))
        alert_text = (
            f"ROAD HAZARD AHEAD — {h['hazard_type']} reported approximately "
            f"{rounded_m} meters ahead. Please slow down and proceed carefully."
        )
        warnings.append(
            {
                "report_id": h["report_id"],
                "hazard_type": h["hazard_type"],
                "severity": h["severity"],
                "status": h["status"],
                "address": h.get("address", ""),
                "latitude": h_lat,
                "longitude": h_lng,
                "image_url": h.get("image_url", ""),
                "distance_m": round(dist, 1),
                "bearing_deg": round(bearing, 1),
                "relevance": relevance_reason,
                "alert_message": alert_text,
            }
        )

    warnings.sort(key=lambda w: w["distance_m"])
    return warnings


def _tokenize_query(text: str) -> list[str]:
    stop = {"in", "at", "near", "of", "the", "india"}
    tokens = [t for t in re.split(r"[\s,/]+", text.lower()) if len(t) >= 2 and t not in stop]
    return tokens


def _score_place_candidate(
    query: str,
    candidate: dict[str, Any],
    near_lat: float | None = None,
    near_lng: float | None = None,
) -> float:
    """Rank geocoding candidates by exact locality + city match so distant states never win."""
    q_low = query.strip().lower()
    parts = [p.strip() for p in q_low.split(",") if p.strip()]
    primary_part = parts[0] if parts else q_low
    city_parts = parts[1:] if len(parts) > 1 else []

    name_low = (candidate.get("name") or "").lower()
    disp_low = (candidate.get("display_name") or "").lower()
    city_low = (candidate.get("city") or "").lower()
    district_low = (candidate.get("district") or "").lower()
    state_low = (candidate.get("state") or "").lower()
    full_haystack = " ".join([name_low, disp_low, city_low, district_low, state_low])

    score = 0.0
    if name_low == primary_part:
        score += 45.0
    elif primary_part and primary_part in name_low:
        score += 32.0
    elif primary_part and primary_part in disp_low:
        score += 22.0

    tokens = _tokenize_query(q_low)
    matched_tokens = sum(1 for tok in tokens if tok in full_haystack)
    score += matched_tokens * 12.0
    if tokens and matched_tokens == len(tokens):
        score += 25.0

    # Strong city/region enforcement when user specifies a city (e.g., "Smriti Nagar, Bhilai")
    for cpart in city_parts:
        expected_hints = CITY_DISAMBIGUATION_HINTS.get(cpart, (cpart,))
        if any(h in full_haystack for h in expected_hints):
            score += 45.0
        else:
            score -= 60.0

    # Also check bare city token inside query without comma (e.g., "Smriti Nagar Bhilai")
    for city_key, hints in CITY_DISAMBIGUATION_HINTS.items():
        if re.search(rf"\b{re.escape(city_key)}\b", q_low):
            if any(h in full_haystack for h in hints):
                score += 35.0
            else:
                score -= 55.0

    # Boost streets, suburbs, neighbourhoods, POIs over generic administrative boundaries
    cat = (candidate.get("category") or "").lower()
    typ = (candidate.get("type") or "").lower()
    if cat in ("amenity", "shop", "tourism", "education", "railway", "highway") or typ in (
        "suburb",
        "neighbourhood",
        "quarter",
        "residential",
        "school",
        "college",
        "restaurant",
        "hotel",
        "hostel",
        "station",
    ):
        score += 6.0

    # Slight distance tie-breaker if viewport center was provided
    if near_lat is not None and near_lng is not None:
        dist_km = haversine_meters(near_lat, near_lng, candidate["lat"], candidate["lng"]) / 1000.0
        if dist_km <= 30.0:
            score += max(0.0, 10.0 - dist_km * 0.25)

    return score


def _normalize_nominatim_item(item: dict[str, Any]) -> dict[str, Any]:
    addr = item.get("address") or {}
    city = (
        addr.get("city")
        or addr.get("town")
        or addr.get("village")
        or addr.get("municipality")
        or ""
    )
    locality = (
        addr.get("suburb")
        or addr.get("neighbourhood")
        or addr.get("quarter")
        or addr.get("road")
        or ""
    )
    district = addr.get("state_district") or addr.get("county") or ""
    state = addr.get("state") or ""
    display = item.get("display_name") or ""
    short_name = item.get("name") or (display.split(",")[0].strip() if display else "Location")
    bbox_raw = item.get("boundingbox")
    bbox = None
    if isinstance(bbox_raw, list) and len(bbox_raw) == 4:
        try:
            # Nominatim: [south, north, west, east]
            bbox = [float(bbox_raw[0]), float(bbox_raw[2]), float(bbox_raw[1]), float(bbox_raw[3])]
        except (TypeError, ValueError):
            bbox = None

    return {
        "name": short_name,
        "display_name": display,
        "category": item.get("category") or item.get("class") or "place",
        "type": item.get("type") or "location",
        "locality": locality,
        "city": city,
        "district": district,
        "state": state,
        "lat": float(item["lat"]),
        "lng": float(item["lon"]),
        "boundingbox": bbox,
        "source": "OpenStreetMap Nominatim",
    }


def _normalize_photon_feature(feat: dict[str, Any]) -> dict[str, Any] | None:
    coords = (feat.get("geometry") or {}).get("coordinates")
    if not coords or len(coords) < 2:
        return None
    props = feat.get("properties") or {}
    lng, lat = float(coords[0]), float(coords[1])
    name = props.get("name") or props.get("street") or props.get("district") or props.get("city") or "Location"
    parts = [
        props.get("name"),
        props.get("street"),
        props.get("district") or props.get("locality"),
        props.get("city") or props.get("town") or props.get("county"),
        props.get("state"),
        props.get("country"),
    ]
    dedup_parts: list[str] = []
    for p in parts:
        if p and str(p).strip() and str(p).strip() not in dedup_parts:
            dedup_parts.append(str(p).strip())
    display_name = ", ".join(dedup_parts) or name

    return {
        "name": name,
        "display_name": display_name,
        "category": props.get("osm_key") or "place",
        "type": props.get("osm_value") or props.get("type") or "location",
        "locality": props.get("district") or props.get("locality") or props.get("street") or "",
        "city": props.get("city") or props.get("town") or "",
        "district": props.get("county") or "",
        "state": props.get("state") or "",
        "lat": lat,
        "lng": lng,
        "boundingbox": None,
        "source": "Photon (OSM)",
    }


def search_places(
    query: str,
    near_lat: float | None = None,
    near_lng: float | None = None,
    limit: int = 8,
) -> dict[str, Any]:
    """Search localities, streets, landmarks, and small local POIs accurately."""
    cleaned = query.strip()
    if not cleaned:
        return {"query": "", "count": 0, "results": [], "providers_used": [], "note": ""}

    # Direct "lat, lng" input
    if "," in cleaned:
        parts = [p.strip() for p in cleaned.split(",")]
        if len(parts) == 2:
            try:
                lat_v, lng_v = float(parts[0]), float(parts[1])
                if -90 <= lat_v <= 90 and -180 <= lng_v <= 180:
                    rev = reverse_geocode(lat_v, lng_v)
                    label = rev.get("address") if rev.get("resolved") else f"{lat_v:.5f}, {lng_v:.5f}"
                    return {
                        "query": cleaned,
                        "count": 1,
                        "results": [
                            {
                                "name": f"{lat_v:.5f}, {lng_v:.5f}",
                                "display_name": label,
                                "category": "coordinates",
                                "type": "gps",
                                "locality": "",
                                "city": "",
                                "district": "",
                                "state": "",
                                "lat": lat_v,
                                "lng": lng_v,
                                "boundingbox": None,
                                "source": "Direct Coordinates",
                            }
                        ],
                        "providers_used": ["Direct Coordinates"],
                        "note": "",
                    }
            except ValueError:
                pass

    candidates: list[dict[str, Any]] = []
    providers_used: list[str] = []
    errors: list[str] = []

    # 1. OpenStreetMap Nominatim (detailed Indian locality & street coverage)
    try:
        nom_params: dict[str, Any] = {
            "q": cleaned,
            "format": "jsonv2",
            "addressdetails": 1,
            "namedetails": 1,
            "extratags": 1,
            "countrycodes": "in",
            "limit": 12,
        }
        if near_lat is not None and near_lng is not None:
            nom_params["viewbox"] = f"{near_lng - 0.35},{near_lat + 0.35},{near_lng + 0.35},{near_lat - 0.35}"
            nom_params["bounded"] = 0
        resp = requests.get(
            "https://nominatim.openstreetmap.org/search",
            params=nom_params,
            headers=OSM_HEADERS,
            timeout=6,
        )
        if resp.ok:
            providers_used.append("OpenStreetMap Nominatim")
            for item in resp.json():
                candidates.append(_normalize_nominatim_item(item))
    except Exception as exc:
        errors.append(f"Nominatim unavailable: {exc}")

    # 2. Photon OSM Search (excellent for fuzzy local POIs, coaching centers, hostels, shops)
    try:
        ph_params: dict[str, Any] = {"q": cleaned, "limit": 10, "lang": "en"}
        if near_lat is not None and near_lng is not None:
            ph_params["lat"] = near_lat
            ph_params["lon"] = near_lng
        resp = requests.get(
            "https://photon.komoot.io/api/",
            params=ph_params,
            headers=OSM_HEADERS,
            timeout=6,
        )
        if resp.ok:
            providers_used.append("Photon (OSM)")
            for feat in (resp.json() or {}).get("features", []):
                norm = _normalize_photon_feature(feat)
                if norm:
                    # Keep India results prioritized if country is present
                    country = (feat.get("properties") or {}).get("countrycode", "IN")
                    if str(country).upper() in ("IN", ""):
                        candidates.append(norm)
    except Exception as exc:
        errors.append(f"Photon unavailable: {exc}")

    # Score and deduplicate online candidates
    for c in candidates:
        c["_score"] = _score_place_candidate(cleaned, c, near_lat, near_lng)
    candidates.sort(key=lambda c: c["_score"], reverse=True)

    deduped: list[dict[str, Any]] = []
    for c in candidates:
        # Drop strongly mismatched city/state hits when a better match exists
        if c["_score"] < -20 and deduped:
            continue
        is_near_dup = any(
            haversine_meters(c["lat"], c["lng"], d["lat"], d["lng"]) < 80.0
            for d in deduped
        )
        if not is_near_dup:
            c_clean = {k: v for k, v in c.items() if k != "_score"}
            deduped.append(c_clean)

    # Offline / sparse fallback ONLY if online providers returned nothing
    if not deduped:
        low = cleaned.lower()
        for key, val in KNOWN_PLACES.items():
            if low == key or (low in key or key in low and len(low) >= 4):
                # Prefer exact or matching locality tokens
                tokens = _tokenize_query(low)
                if tokens and all(t in val["name"].lower() or t in key for t in tokens):
                    deduped.append(
                        {
                            "name": val["name"].split(",")[0],
                            "display_name": val["name"],
                            "category": "place",
                            "type": "offline_reference",
                            "locality": val["name"].split(",")[0],
                            "city": "",
                            "district": "",
                            "state": "Chhattisgarh",
                            "lat": val["lat"],
                            "lng": val["lng"],
                            "boundingbox": None,
                            "source": "Built-in Offline Reference",
                        }
                    )

    note = ""
    if not providers_used:
        note = "Online map search services (Nominatim/Photon) are unreachable right now; showing offline reference locations if available."
    elif not deduped:
        note = "No matching mapped places found in OpenStreetMap for this query. Very small or newly opened businesses may not yet be mapped in OSM."

    return {
        "query": cleaned,
        "count": len(deduped[:limit]),
        "results": deduped[:limit],
        "providers_used": providers_used,
        "note": note,
    }


def reverse_geocode(lat: float, lng: float) -> dict[str, Any]:
    """Reverse-geocode coordinates into a readable road/locality/landmark address."""
    nom_result: dict[str, Any] | None = None
    try:
        resp = requests.get(
            "https://nominatim.openstreetmap.org/reverse",
            params={
                "lat": lat,
                "lon": lng,
                "format": "jsonv2",
                "addressdetails": 1,
                "namedetails": 1,
                "zoom": 18,
            },
            headers=OSM_HEADERS,
            timeout=5,
        )
        if resp.ok:
            data = resp.json()
            addr = data.get("address") or {}
            parts = [
                data.get("name"),
                addr.get("road") or addr.get("pedestrian") or addr.get("footway"),
                addr.get("neighbourhood") or addr.get("suburb") or addr.get("quarter") or addr.get("locality"),
                addr.get("city") or addr.get("town") or addr.get("village") or addr.get("county"),
                addr.get("state"),
            ]
            clean_parts: list[str] = []
            for p in parts:
                if p and str(p).strip() and str(p).strip() not in clean_parts:
                    clean_parts.append(str(p).strip())
            short_addr = ", ".join(clean_parts[:4]) or data.get("display_name") or f"{lat:.5f}, {lng:.5f}"
            nom_result = {
                "resolved": True,
                "address": short_addr,
                "display_name": data.get("display_name") or short_addr,
                "address_parts": addr,
                "source": "OpenStreetMap Nominatim",
            }
            has_street_or_locality = bool(
                data.get("name")
                or addr.get("road")
                or addr.get("neighbourhood")
                or addr.get("suburb")
                or addr.get("quarter")
            )
            if has_street_or_locality:
                return nom_result
    except Exception as exc:
        logger.debug("Nominatim reverse geocoding failed: %s", exc)

    try:
        resp = requests.get(
            "https://photon.komoot.io/reverse",
            params={"lat": lat, "lon": lng},
            headers=OSM_HEADERS,
            timeout=5,
        )
        if resp.ok:
            feats = (resp.json() or {}).get("features", [])
            if feats:
                norm = _normalize_photon_feature(feats[0])
                if norm and (not nom_result or len(norm["display_name"]) > len(nom_result["address"])):
                    return {
                        "resolved": True,
                        "address": norm["display_name"],
                        "display_name": norm["display_name"],
                        "address_parts": {},
                        "source": "Photon (OSM)",
                    }
    except Exception as exc:
        logger.debug("Photon reverse geocoding failed: %s", exc)

    if nom_result:
        return nom_result

    return {
        "resolved": False,
        "address": "",
        "display_name": f"{lat:.5f}, {lng:.5f}",
        "address_parts": {},
        "source": "unavailable",
        "error": "Reverse geocoding service unavailable; coordinates captured accurately.",
    }


def discover_nearby_places(lat: float, lng: float, radius_m: int = 1200) -> dict[str, Any]:
    """Query OpenStreetMap Overpass API (with fast mirrors & Photon fallback) for real local
    places (schools, academies, restaurants, hotels, shops, hostels, neighborhoods)."""
    r = max(200, min(int(radius_m), 2000))
    ql = (
        f"[out:json][timeout:6];"
        f"("
        f'node["name"]["amenity"~"school|college|university|restaurant|cafe|fast_food|hospital|clinic|pharmacy|bank|fuel|marketplace|library|coaching"](around:{r},{lat},{lng});'
        f'node["name"]["tourism"~"hotel|hostel|guest_house"](around:{r},{lat},{lng});'
        f'node["name"]["shop"](around:{r},{lat},{lng});'
        f'node["name"]["place"~"neighbourhood|suburb|locality|quarter"](around:{r},{lat},{lng});'
        f'way["name"]["amenity"~"school|college|university|hospital|marketplace"](around:{r},{lat},{lng});'
        f");"
        f"out center 60;"
    )
    overpass_endpoints = [
        "https://overpass-api.de/api/interpreter",
        "https://overpass.kumi.systems/api/interpreter",
    ]
    for endpoint in overpass_endpoints:
        try:
            resp = requests.post(endpoint, data={"data": ql}, headers=OSM_HEADERS, timeout=7)
            if not resp.ok:
                continue
            data = resp.json()
            places: list[dict[str, Any]] = []
            for el in data.get("elements", []):
                tags = el.get("tags") or {}
                name = tags.get("name")
                if not name:
                    continue
                p_lat = el.get("lat") or (el.get("center") or {}).get("lat")
                p_lng = el.get("lon") or (el.get("center") or {}).get("lon")
                if p_lat is None or p_lng is None:
                    continue
                category = (
                    tags.get("amenity")
                    or tags.get("tourism")
                    or ("shop: " + tags["shop"] if tags.get("shop") else None)
                    or tags.get("place")
                    or "landmark"
                )
                addr_bits = [tags.get("addr:street"), tags.get("addr:suburb"), tags.get("addr:city")]
                addr = ", ".join(b for b in addr_bits if b)
                places.append(
                    {
                        "name": name,
                        "category": str(category).replace("_", " "),
                        "lat": float(p_lat),
                        "lng": float(p_lng),
                        "address": addr,
                    }
                )
            return {
                "count": len(places),
                "places": places,
                "source": "OpenStreetMap Overpass API",
                "note": (
                    f"Loaded {len(places)} mapped local places from OpenStreetMap."
                    if places
                    else "No extra tagged POIs returned by OpenStreetMap in this radius (some small unmapped shops/academies may not exist in OSM yet)."
                ),
            }
        except Exception as exc:
            logger.debug("Overpass endpoint %s failed: %s", endpoint, exc)

    # Fast Photon POI fallback around the map center when Overpass mirrors are busy
    photon_places: list[dict[str, Any]] = []
    for tag_q in ("school", "restaurant", "hotel", "shop", "hospital"):
        try:
            resp = requests.get(
                "https://photon.komoot.io/api/",
                params={"q": tag_q, "lat": lat, "lon": lng, "limit": 8, "lang": "en"},
                headers=OSM_HEADERS,
                timeout=4,
            )
            if not resp.ok:
                continue
            for feat in (resp.json() or {}).get("features", []):
                norm = _normalize_photon_feature(feat)
                if not norm:
                    continue
                dist = haversine_meters(lat, lng, norm["lat"], norm["lng"])
                if dist <= max(r, 2500) and not any(
                    haversine_meters(norm["lat"], norm["lng"], p["lat"], p["lng"]) < 25 for p in photon_places
                ):
                    photon_places.append(
                        {
                            "name": norm["name"],
                            "category": str(norm["type"]).replace("_", " "),
                            "lat": norm["lat"],
                            "lng": norm["lng"],
                            "address": norm["display_name"],
                        }
                    )
        except Exception:
            continue

    return {
        "count": len(photon_places),
        "places": photon_places,
        "source": "Photon (OSM) POI Fallback",
        "note": (
            f"Loaded {len(photon_places)} nearby mapped places via Photon (OSM)."
            if photon_places
            else "Local POI service is currently busy or this area has sparse POI tagging in OpenStreetMap."
        ),
    }


def geocode_place(query: str) -> dict[str, Any] | None:
    """Resolve a place name or 'lat,lng' string to coordinates."""
    cleaned = query.strip()
    if not cleaned:
        return None

    low = cleaned.lower()
    # Exact bare-city match in offline table (e.g., "kanker", "raipur") for instant corridor routing
    if low in KNOWN_PLACES:
        return dict(KNOWN_PLACES[low])

    search_res = search_places(cleaned, limit=1)
    if search_res["results"]:
        top = search_res["results"][0]
        return {"name": top["display_name"] or top["name"], "lat": top["lat"], "lng": top["lng"]}

    return None


def compute_route(
    start_query: str,
    end_query: str,
    hazards: list[dict[str, Any]],
    corridor_width_m: float = 1500.0,
) -> dict[str, Any]:
    """Compute a route between start and destination, and return hazards along the route."""
    start = geocode_place(start_query)
    end = geocode_place(end_query)
    if not start or not end:
        missing = "starting location" if not start else "destination"
        raise ValueError(
            f"Could not resolve {missing}. Try a city name like 'Kanker', 'Raipur', 'Dhamtari', or coordinates '20.27, 81.49'."
        )

    polyline: list[list[float]] = []
    distance_km = 0.0
    duration_min = 0.0
    routing_provider = "fallback"

    # Special curated high-accuracy fallback for Kanker <-> Raipur NH-30 if OSRM unavailable
    is_kanker_raipur = (
        "kanker" in start["name"].lower() and "raipur" in end["name"].lower()
    )
    is_raipur_kanker = (
        "raipur" in start["name"].lower() and "kanker" in end["name"].lower()
    )

    try:
        url = (
            f"https://router.project-osrm.org/route/v1/driving/"
            f"{start['lng']},{start['lat']};{end['lng']},{end['lat']}"
        )
        resp = requests.get(
            url,
            params={"overview": "full", "geometries": "geojson"},
            timeout=6,
        )
        if resp.ok:
            data = resp.json()
            if data.get("routes"):
                r = data["routes"][0]
                coords = r["geometry"]["coordinates"]
                polyline = [[c[1], c[0]] for c in coords]
                distance_km = round(r["distance"] / 1000.0, 1)
                duration_min = round(r["duration"] / 60.0, 0)
                routing_provider = "OSRM (OpenStreetMap)"
    except Exception as exc:
        logger.debug("OSRM routing unavailable (%s); using corridor fallback.", exc)

    if not polyline:
        if is_kanker_raipur:
            polyline = [list(pt) for pt in NH30_KANKER_RAIPUR_POLYLINE]
            routing_provider = "NH-30 Offline Corridor Fallback"
        elif is_raipur_kanker:
            polyline = [list(pt) for pt in reversed(NH30_KANKER_RAIPUR_POLYLINE)]
            routing_provider = "NH-30 Offline Corridor Fallback"
        else:
            # Interpolate straight corridor waypoints every ~2km for hazard checks
            steps = 16
            polyline = [
                [
                    start["lat"] + (end["lat"] - start["lat"]) * (i / steps),
                    start["lng"] + (end["lng"] - start["lng"]) * (i / steps),
                ]
                for i in range(steps + 1)
            ]
            routing_provider = "Direct Corridor Fallback (OSRM offline)"

        total_m = sum(
            haversine_meters(
                polyline[i][0], polyline[i][1], polyline[i + 1][0], polyline[i + 1][1]
            )
            for i in range(len(polyline) - 1)
        )
        distance_km = round(total_m / 1000.0, 1)
        duration_min = round((distance_km / 50.0) * 60.0, 0)

    # Identify active hazards along the route corridor
    route_hazards: list[dict[str, Any]] = []
    for h in hazards:
        if h.get("status") in ("Resolved", "Rejected"):
            continue
        dist_to_road, _, progress = distance_to_polyline_m(
            float(h["latitude"]), float(h["longitude"]), polyline
        )
        if dist_to_road <= corridor_width_m:
            item = dict(h)
            item["distance_from_route_m"] = round(dist_to_road, 1)
            item["route_progress"] = round(progress, 4)
            item["km_along_route"] = round(progress * distance_km, 1)
            route_hazards.append(item)

    route_hazards.sort(key=lambda x: x["route_progress"])

    return {
        "start": start,
        "end": end,
        "polyline": polyline,
        "distance_km": distance_km,
        "duration_min": int(duration_min),
        "routing_provider": routing_provider,
        "route_hazards": route_hazards,
    }
