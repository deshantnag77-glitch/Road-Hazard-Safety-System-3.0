"""Authority notification dispatcher.

Honest workflow:
- Always persists a notification_records entry in the database.
- Sends a real email ONLY when real SMTP credentials are configured in `.env`.
- Otherwise records `delivery_status = "demo_queued"` without claiming delivery to real offices.
"""

from __future__ import annotations

import logging
import smtplib
import uuid
from datetime import datetime, timezone
from email.message import EmailMessage
from typing import Any

from app.config import (
    FCM_SERVER_KEY,
    SMTP_CONFIGURED,
    SMTP_FROM_EMAIL,
    SMTP_HOST,
    SMTP_PASSWORD,
    SMTP_PORT,
    SMTP_USE_TLS,
    SMTP_USER,
)

logger = logging.getLogger(__name__)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def dispatch_authority_notification(
    report: dict[str, Any],
    authority: dict[str, Any] | None,
    db: Any,
) -> dict[str, Any]:
    """Create a notification record and optionally send real SMTP email if configured."""
    recipient = (
        authority["official_contact_email"]
        if authority
        else "unassigned-roads-desk@demo.local"
    )
    dept_name = authority["department_name"] if authority else "Unassigned Road Authority"

    subject = (
        f"[Road Hazard {report['severity']}] {report['hazard_type']} "
        f"({report['report_id']}) — {report.get('address') or 'Coordinates Attached'}"
    )
    body = (
        f"Road Hazard Report Notification\n"
        f"--------------------------------\n"
        f"Report ID: {report['report_id']}\n"
        f"Department Matched: {dept_name}\n"
        f"Hazard Type: {report['hazard_type']}\n"
        f"Severity: {report['severity']}\n"
        f"Coordinates: {report['latitude']:.6f}, {report['longitude']:.6f}\n"
        f"Location/Address: {report.get('address') or 'Not specified'}\n"
        f"Description: {report.get('description') or 'No description provided'}\n"
        f"Reported At: {report['created_at']}\n"
        f"Map Link: https://www.openstreetmap.org/?mlat={report['latitude']}&mlon={report['longitude']}#map=17/{report['latitude']}/{report['longitude']}\n"
    )

    delivery_status = "demo_queued"
    notif_type = "authority_email_demo"

    if SMTP_CONFIGURED and authority:
        notif_type = "authority_email_smtp"
        try:
            msg = EmailMessage()
            msg["Subject"] = subject
            msg["From"] = SMTP_FROM_EMAIL
            msg["To"] = recipient
            msg.set_content(body)

            with smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=10) as server:
                if SMTP_USE_TLS:
                    server.starttls()
                server.login(SMTP_USER, SMTP_PASSWORD)
                server.send_message(msg)
            delivery_status = "sent"
            logger.info("Sent authority email for %s to %s", report["report_id"], recipient)
        except Exception as exc:
            delivery_status = f"failed: {str(exc)[:120]}"
            logger.warning("SMTP dispatch failed for %s: %s", report["report_id"], exc)

    record = {
        "notification_id": f"NTF-{uuid.uuid4().hex[:10].upper()}",
        "report_id": report["report_id"],
        "recipient": recipient,
        "notification_type": notif_type,
        "delivery_status": delivery_status,
        "subject": subject,
        "message": body,
        "created_at": _now_iso(),
    }
    db.create_notification(record)
    return record


def integration_capabilities() -> dict[str, Any]:
    return {
        "smtp_email_configured": SMTP_CONFIGURED,
        "fcm_push_configured": bool(FCM_SERVER_KEY),
        "mode_label": "Live SMTP" if SMTP_CONFIGURED else "Demo Audit Queue (No SMTP configured)",
    }
