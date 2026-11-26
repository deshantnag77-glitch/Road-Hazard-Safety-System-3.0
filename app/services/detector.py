"""AI Road Hazard Detection engine using existing YOLOv8 models.

Vehicle and pedestrian classes (Heavy-Vehicle, Light-Vehicle, Pedestrian)
from Model 1 are explicitly excluded so the detector remains focused strictly
on road surface hazards.
"""

from __future__ import annotations

import logging
import os
import threading
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

# Ensure Ultralytics and Matplotlib use writable temp config directories
os.environ.setdefault("MPLCONFIGDIR", "/tmp/matplotlib_cache")
os.environ.setdefault("YOLO_CONFIG_DIR", "/tmp/Ultralytics")

import cv2
import numpy as np
from PIL import Image, ImageOps
from ultralytics import YOLO

from app.config import (
    ANNOTATED_DIR,
    EXCLUDED_DETECTION_CLASSES,
    MODEL_1_CONF,
    MODEL_1_PATH,
    MODEL_2_CONF,
    MODEL_2_PATH,
)

logger = logging.getLogger(__name__)

# Mapping from raw YOLO class names to standardized hazard categories
CLASS_TO_HAZARD_CATEGORY = {
    "pothole": "Pothole",
    "potholes": "Pothole",
    "crack-severe": "Broken Road",
    "alligator crack": "Broken Road",
    "crack": "Road Damage",
    "longitudinal crack": "Road Damage",
    "transverse crack": "Road Damage",
    "speed-bump": "Other Road Hazard",
}

# Color palette (BGR for OpenCV) per hazard class
CLASS_COLORS_BGR = {
    "pothole": (38, 38, 220),        # Crimson red
    "potholes": (38, 38, 220),
    "crack-severe": (12, 88, 234),   # Vivid orange
    "alligator crack": (12, 88, 234),
    "crack": (6, 119, 217),          # Amber
    "longitudinal crack": (6, 119, 217),
    "transverse crack": (6, 119, 217),
    "speed-bump": (235, 99, 37),     # Blue
}


@dataclass
class HazardDetection:
    model_source: str
    raw_class: str
    mapped_category: str
    confidence: float
    bbox: list[int]  # [x1, y1, x2, y2]
    area_ratio: float


class RoadHazardDetector:
    """Thread-safe lazy loader and inference runner for road-hazard YOLOv8 models."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._models_loaded = False
        self._model1: YOLO | None = None
        self._model2: YOLO | None = None
        self._names1: dict[int, str] = {}
        self._names2: dict[int, str] = {}
        self._load_errors: list[str] = []

    def ensure_loaded(self) -> None:
        if self._models_loaded:
            return
        with self._lock:
            if self._models_loaded:
                return
            if MODEL_1_PATH.is_file():
                try:
                    self._model1 = YOLO(str(MODEL_1_PATH))
                    self._names1 = dict(self._model1.names)
                    logger.info("Loaded Model 1 (YOLOv8m): %s", self._names1)
                except Exception as exc:
                    msg = f"Model 1 failed to load: {exc}"
                    logger.error(msg)
                    self._load_errors.append(msg)
            else:
                self._load_errors.append(f"Model 1 file missing: {MODEL_1_PATH}")

            if MODEL_2_PATH.is_file():
                try:
                    self._model2 = YOLO(str(MODEL_2_PATH))
                    self._names2 = dict(self._model2.names)
                    logger.info("Loaded Model 2 (YOLOv8s): %s", self._names2)
                except Exception as exc:
                    msg = f"Model 2 failed to load: {exc}"
                    logger.error(msg)
                    self._load_errors.append(msg)
            else:
                self._load_errors.append(f"Model 2 file missing: {MODEL_2_PATH}")

            self._models_loaded = True

    def status(self) -> dict[str, Any]:
        return {
            "loaded": self._models_loaded,
            "model_1_available": MODEL_1_PATH.is_file(),
            "model_2_available": MODEL_2_PATH.is_file(),
            "excluded_classes": sorted(EXCLUDED_DETECTION_CLASSES),
            "active_hazard_classes": sorted(CLASS_TO_HAZARD_CATEGORY.keys()),
            "errors": list(self._load_errors),
        }

    def _run_single_model(
        self,
        model: YOLO | None,
        names_map: dict[int, str],
        image: np.ndarray,
        conf_threshold: float,
        source_label: str,
    ) -> list[HazardDetection]:
        if model is None:
            return []

        height, width = image.shape[:2]
        img_area = max(float(height * width), 1.0)
        results = model.predict(image, conf=conf_threshold, verbose=False)[0]
        if results.boxes is None or len(results.boxes) == 0:
            return []

        detections: list[HazardDetection] = []
        boxes_xyxy = results.boxes.xyxy.cpu().numpy()
        cls_ids = results.boxes.cls.cpu().numpy().astype(int)
        confs = results.boxes.conf.cpu().numpy()

        for xyxy, cls_id, conf in zip(boxes_xyxy, cls_ids, confs):
            raw_name = str(names_map.get(int(cls_id), f"class_{cls_id}")).strip()
            normalized = raw_name.lower()

            # Filter out vehicles, pedestrians, and non-road-hazard detections
            if normalized in EXCLUDED_DETECTION_CLASSES:
                continue

            x1, y1, x2, y2 = [int(round(v)) for v in xyxy]
            x1 = max(0, min(x1, width - 1))
            y1 = max(0, min(y1, height - 1))
            x2 = max(x1 + 1, min(x2, width))
            y2 = max(y1 + 1, min(y2, height))

            box_area = float((x2 - x1) * (y2 - y1))
            mapped_cat = CLASS_TO_HAZARD_CATEGORY.get(normalized, "Other Road Hazard")

            detections.append(
                HazardDetection(
                    model_source=source_label,
                    raw_class=raw_name,
                    mapped_category=mapped_cat,
                    confidence=round(float(conf), 3),
                    bbox=[x1, y1, x2, y2],
                    area_ratio=round(box_area / img_area, 4),
                )
            )
        return detections

    @staticmethod
    def _infer_suggested_category_and_severity(
        detections: list[HazardDetection],
    ) -> tuple[str, str]:
        if not detections:
            return "Pothole", "Medium"

        # Prioritize potholes and severe structural cracks
        priority_order = {
            "Pothole": 4,
            "Broken Road": 3,
            "Road Damage": 2,
            "Other Road Hazard": 1,
        }
        best = max(
            detections,
            key=lambda d: (
                priority_order.get(d.mapped_category, 0),
                d.confidence,
                d.area_ratio,
            ),
        )

        max_area = max(d.area_ratio for d in detections)
        has_severe = any(
            d.raw_class.lower() in ("crack-severe", "alligator crack")
            for d in detections
        )
        pothole_count = sum(1 for d in detections if d.mapped_category == "Pothole")

        if (pothole_count >= 2 and max_area >= 0.05) or max_area >= 0.14 or (
            has_severe and max_area >= 0.08
        ):
            severity = "Critical"
        elif best.mapped_category == "Pothole" or has_severe or len(detections) >= 3:
            severity = "High"
        elif len(detections) >= 1 and best.confidence >= 0.45:
            severity = "Medium"
        else:
            severity = "Low"

        return best.mapped_category, severity

    @staticmethod
    def _annotate_image(
        image: np.ndarray, detections: list[HazardDetection]
    ) -> np.ndarray:
        annotated = image.copy()
        for det in detections:
            x1, y1, x2, y2 = det.bbox
            color = CLASS_COLORS_BGR.get(det.raw_class.lower(), (38, 38, 220))
            cv2.rectangle(annotated, (x1, y1), (x2, y2), color, 2)

            label = f"{det.raw_class} ({det.confidence:.0%})"
            font = cv2.FONT_HERSHEY_SIMPLEX
            font_scale = 0.52
            thickness = 1
            (tw, th), baseline = cv2.getTextSize(label, font, font_scale, thickness)
            label_top = max(0, y1 - th - baseline - 6)
            cv2.rectangle(
                annotated,
                (x1, label_top),
                (min(annotated.shape[1], x1 + tw + 8), y1),
                color,
                -1,
            )
            cv2.putText(
                annotated,
                label,
                (x1 + 4, max(th + 2, y1 - 4)),
                font,
                font_scale,
                (255, 255, 255),
                thickness,
                cv2.LINE_AA,
            )
        return annotated

    @staticmethod
    def _box_iou(a: list[int], b: list[int]) -> float:
        x1 = max(a[0], b[0])
        y1 = max(a[1], b[1])
        x2 = min(a[2], b[2])
        y2 = min(a[3], b[3])
        inter = max(0, x2 - x1) * max(0, y2 - y1)
        if inter <= 0:
            return 0.0
        area_a = max(1, (a[2] - a[0]) * (a[3] - a[1]))
        area_b = max(1, (b[2] - b[0]) * (b[3] - b[1]))
        return inter / float(area_a + area_b - inter)

    @classmethod
    def _deduplicate_detections(
        cls, detections: list[HazardDetection], iou_thresh: float = 0.6
    ) -> list[HazardDetection]:
        kept: list[HazardDetection] = []
        for det in detections:
            is_dup = any(
                k.mapped_category == det.mapped_category
                and cls._box_iou(k.bbox, det.bbox) >= iou_thresh
                for k in kept
            )
            if not is_dup:
                kept.append(det)
        return kept

    @staticmethod
    def _load_oriented_bgr(image_path: Path) -> np.ndarray:
        """Load image honoring EXIF orientation (critical for mobile camera uploads)."""
        try:
            with Image.open(image_path) as pil_img:
                oriented = ImageOps.exif_transpose(pil_img)
                rgb = oriented.convert("RGB")
                arr = np.array(rgb)
                return cv2.cvtColor(arr, cv2.COLOR_RGB2BGR)
        except Exception:
            image = cv2.imread(str(image_path))
            if image is None:
                raise ValueError("Uploaded file could not be decoded as a valid image.")
            return image

    def analyze_image(
        self, image_path: Path, save_annotated: bool = True
    ) -> dict[str, Any]:
        """Run dual road-hazard YOLO detection on an image file."""
        self.ensure_loaded()
        if self._model1 is None and self._model2 is None:
            raise RuntimeError(
                "AI hazard detection models failed to load: "
                + ("; ".join(self._load_errors) or "no model weights available")
            )

        image = self._load_oriented_bgr(image_path)

        detections = self._run_single_model(
            self._model1, self._names1, image, MODEL_1_CONF, "YOLOv8m-Road"
        ) + self._run_single_model(
            self._model2, self._names2, image, MODEL_2_CONF, "YOLOv8s-CrackPothole"
        )

        # Sort highest confidence first and suppress duplicate overlapping boxes of same category
        detections.sort(key=lambda d: d.confidence, reverse=True)
        detections = self._deduplicate_detections(detections)

        suggested_category, suggested_severity = (
            self._infer_suggested_category_and_severity(detections)
        )
        top_conf = detections[0].confidence if detections else 0.0

        annotated_filename = None
        if save_annotated:
            annotated_img = self._annotate_image(image, detections)
            annotated_filename = f"annotated_{uuid.uuid4().hex[:12]}.jpg"
            cv2.imwrite(str(ANNOTATED_DIR / annotated_filename), annotated_img)

        return {
            "detections": [
                {
                    "model_source": d.model_source,
                    "raw_class": d.raw_class,
                    "mapped_category": d.mapped_category,
                    "confidence": d.confidence,
                    "bbox": d.bbox,
                    "area_ratio": d.area_ratio,
                }
                for d in detections
            ],
            "detection_count": len(detections),
            "top_confidence": top_conf,
            "suggested_category": suggested_category,
            "suggested_severity": suggested_severity,
            "annotated_filename": annotated_filename,
        }

    @staticmethod
    def generate_short_description(
        detections: list[dict[str, Any]],
        suggested_category: str = "",
        suggested_severity: str = "",
        address: str = "",
    ) -> dict[str, Any]:
        """Generate a concise factual description strictly from real AI detections.

        Never fabricates detections when none exist.
        """
        if not detections:
            return {
                "supported": False,
                "source": "none",
                "description": "",
                "message": "No automated road-hazard detections were found in the image. Please enter a short description manually.",
            }

        counts: dict[str, int] = {}
        best_conf = 0.0
        max_area = 0.0
        for d in detections:
            raw = str(d.get("raw_class") or d.get("mapped_category") or "Road Hazard").strip()
            if raw.lower() == "potholes":
                raw = "Pothole"
            counts[raw] = counts.get(raw, 0) + 1
            best_conf = max(best_conf, float(d.get("confidence", 0.0)))
            max_area = max(max_area, float(d.get("area_ratio", 0.0)))

        parts = [
            f"{cnt} {name}{'s' if cnt > 1 and not name.lower().endswith('s') else ''}"
            for name, cnt in counts.items()
        ]
        summary_items = ", ".join(parts[:3])
        if len(parts) > 3:
            summary_items += f", and {len(parts) - 3} more hazard type(s)"

        if max_area >= 0.12:
            extent = "extensive road surface damage"
        elif max_area >= 0.05:
            extent = "moderate-sized surface hazard"
        else:
            extent = "localized road surface defect"

        conf_pct = int(round(best_conf * 100))
        loc_clause = f" near {address.strip()}" if address and address.strip() else ""
        sev_clause = f" Estimated severity: {suggested_severity}." if suggested_severity else ""

        description = (
            f"AI scan detected {summary_items} (up to {conf_pct}% confidence) indicating "
            f"{extent}{loc_clause}.{sev_clause}"
        )
        return {
            "supported": True,
            "source": "yolov8_detection_summary",
            "description": description,
            "message": "Generated from real YOLOv8 road-hazard detections.",
        }


detector = RoadHazardDetector()
