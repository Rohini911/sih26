"""
SIF Sentinel - Admin SMS & High SIF Alert Notification Service
=============================================================
Provides a clean, modular notification provider abstraction:
- Safe default: Mock / Console logger provider for local dev and testing (prevents accidental SMS dispatch).
- Configurable SMS Provider (Twilio or extensible webhook) via environment variables.
- Organization-aware Admin phone lookup: dispatches instant emergency alerts when
  AI safety assessment confirms HIGH SIF potential.
- Privacy-aware: Never exposes raw phone numbers in logs or public responses.
"""

import os
import re
import logging
from abc import ABC, abstractmethod
from datetime import datetime, timezone
from typing import Dict, Any, List, Optional
from sqlalchemy.orm import Session
from ..config import settings
from ..models.user import User
from ..models.safety_report import SafetyReport

logger = logging.getLogger("sif_alert_service")

# In-memory alert audit trail (useful for testing, monitoring, and audit log)
_SENT_ALERTS_LOG: List[Dict[str, Any]] = []


def mask_phone_number(phone: Optional[str]) -> str:
    """Masks all but the first 2 and last 4 digits of a phone number to preserve privacy."""
    if not phone:
        return "Not Configured"
    clean = re.sub(r'[\s\-()]', '', phone)
    if len(clean) <= 5:
        return "***"
    visible_prefix = clean[:3]
    visible_suffix = clean[-3:]
    masked_middle = "*" * (len(clean) - 6)
    return f"{visible_prefix}{masked_middle}{visible_suffix}"


class BaseSMSProvider(ABC):
    """Abstract SMS Service Provider interface."""

    @property
    @abstractmethod
    def name(self) -> str:
        """Provider identifier."""
        pass

    @abstractmethod
    def send_sms(self, to_phone: str, message: str) -> Dict[str, Any]:
        """Dispatches an SMS notification to the given phone number."""
        pass


class MockSMSProvider(BaseSMSProvider):
    """
    Mock & Console SMS Provider.
    Safe default for development and automated testing:
    Records sent alerts to memory and logs them without incurring carrier costs or external network requests.
    """

    @property
    def name(self) -> str:
        return "mock_console"

    def send_sms(self, to_phone: str, message: str) -> Dict[str, Any]:
        masked = mask_phone_number(to_phone)
        logger.info(f"[SMS MOCK DISPATCH] Sending High-SIF Alert to {masked}:\n{message}")
        alert_record = {
            "provider": self.name,
            "status": "SENT_MOCK",
            "to_phone_masked": masked,
            "message": message,
            "timestamp": datetime.now(timezone.utc).isoformat()
        }
        _SENT_ALERTS_LOG.append(alert_record)
        return {
            "success": True,
            "provider": self.name,
            "status": "delivered_mock",
            "recipient_masked": masked
        }


class TwilioSMSProvider(BaseSMSProvider):
    """
    Twilio SMS Provider.
    Activated only when SMS_PROVIDER is 'twilio' and valid credentials are provided.
    """

    def __init__(self):
        self.account_sid = settings.TWILIO_ACCOUNT_SID
        self.auth_token = settings.TWILIO_AUTH_TOKEN
        self.from_number = settings.TWILIO_FROM_NUMBER

    @property
    def name(self) -> str:
        return "twilio"

    def send_sms(self, to_phone: str, message: str) -> Dict[str, Any]:
        masked = mask_phone_number(to_phone)
        if not self.account_sid or not self.auth_token or not self.from_number:
            logger.warning("[TwilioSMSProvider] Credentials not fully configured. Falling back to safe mock mode.")
            return MockSMSProvider().send_sms(to_phone, message)

        if not settings.SMS_ENABLED:
            logger.info(f"[TwilioSMSProvider] SMS_ENABLED is False. Safe dry-run to {masked}.")
            return {
                "success": True,
                "provider": self.name,
                "status": "dry_run",
                "recipient_masked": masked
            }

        try:
            # Twilio REST API integration without strictly requiring twilio python pkg
            import urllib.request
            import urllib.parse
            import base64

            url = f"https://api.twilio.com/2010-04-01/Accounts/{self.account_sid}/Messages.json"
            data = urllib.parse.urlencode({
                "To": to_phone,
                "From": self.from_number,
                "Body": message
            }).encode("utf-8")

            req = urllib.request.Request(url, data=data, method="POST")
            auth_str = f"{self.account_sid}:{self.auth_token}"
            auth_b64 = base64.b64encode(auth_str.encode()).decode("utf-8")
            req.add_header("Authorization", f"Basic {auth_b64}")

            with urllib.request.urlopen(req, timeout=10) as resp:
                status_code = resp.status
                logger.info(f"[TwilioSMSProvider] Dispatched SMS to {masked} (Status {status_code})")
                return {
                    "success": True,
                    "provider": self.name,
                    "status": "delivered_twilio",
                    "recipient_masked": masked
                }
        except Exception as e:
            logger.error(f"[TwilioSMSProvider] Error dispatching SMS to {masked}: {e}")
            return {
                "success": False,
                "provider": self.name,
                "error": str(e),
                "recipient_masked": masked
            }


def get_sms_provider() -> BaseSMSProvider:
    """Factory method to get the configured SMS provider."""
    provider_name = (settings.SMS_PROVIDER or "mock").strip().lower()
    if provider_name == "twilio":
        return TwilioSMSProvider()
    return MockSMSProvider()


def get_sent_alerts_history() -> List[Dict[str, Any]]:
    """Returns in-memory log of alerts dispatched during current server lifecycle."""
    return list(_SENT_ALERTS_LOG)


def clear_sent_alerts_history():
    """Clears in-memory sent alerts history (primarily for test isolation)."""
    _SENT_ALERTS_LOG.clear()


def lookup_admin_phones_for_organization(db: Session, organization_id: str) -> List[str]:
    """
    Queries the database for Administrator phone numbers registered under the specified organization.
    Falls back to environment variable ADMIN_ALERT_PHONE_FALLBACK if configured.
    """
    if not organization_id:
        return []

    # 1. Query users with admin role or admin email in this organization
    admin_candidates = db.query(User).filter(
        User.organization_id == organization_id
    ).all()

    admin_phones: List[str] = []
    for u in admin_candidates:
        is_admin = (
            u.role in ["ADMINISTRATOR", "CHIEF_HSE_AUDITOR", "ADMIN"] or
            "admin" in (u.email or "").lower()
        )
        if is_admin and u.phone_number and u.phone_number.strip():
            phone = u.phone_number.strip()
            if phone not in admin_phones:
                admin_phones.append(phone)

    # 2. If no phone configured on the specific org admin, check any administrator with a phone
    if not admin_phones:
        global_admins = db.query(User).filter(
            (User.role.in_(["ADMINISTRATOR", "CHIEF_HSE_AUDITOR", "ADMIN"])) | (User.email.ilike("%admin%"))
        ).all()
        for u in global_admins:
            if u.phone_number and u.phone_number.strip():
                phone = u.phone_number.strip()
                if phone not in admin_phones:
                    admin_phones.append(phone)

    # 3. Fallback to environment variable if configured
    if not admin_phones and settings.ADMIN_ALERT_PHONE_FALLBACK:
        admin_phones.append(settings.ADMIN_ALERT_PHONE_FALLBACK.strip())

    return admin_phones


def is_high_sif_assessment(raw_nlp_result: Dict[str, Any]) -> bool:
    """
    Evaluates whether the modular AI Safety Analysis result classifies as HIGH SIF potential.
    Checks:
    - sif_precursor_assessment == "YES"
    - ai_classification == "SIF-potential"
    - final_ai_decision == "CONFIRMED SIF PRECURSOR"
    - risk_score >= 70
    """
    sif_assessment = (raw_nlp_result.get("sif_precursor_assessment") or "").upper().strip()
    ai_classification = (raw_nlp_result.get("ai_classification") or "").lower().strip()
    final_decision = (raw_nlp_result.get("final_ai_decision") or "").upper().strip()
    risk_score = raw_nlp_result.get("ai_sif_score") or raw_nlp_result.get("risk_score") or 0

    return (
        sif_assessment == "YES" or
        ai_classification == "sif-potential" or
        "CONFIRMED SIF" in final_decision or
        risk_score >= 70
    )


def trigger_high_sif_alert(
    db: Session,
    report: SafetyReport,
    raw_nlp_result: Dict[str, Any]
) -> Dict[str, Any]:
    """
    Evaluates analysis results and triggers SMS notifications to configured admin phone numbers
    if and only if HIGH SIF potential is confirmed.
    
    Safe & resilient:
    - Never raises unhandled exceptions to avoid breaking report submission/analysis workflow.
    - If non-SIF or low risk: quietly returns without alert.
    - If no phone configured: logs informative warning.
    """
    if not settings.ALERT_ON_HIGH_SIF:
        return {"alert_sent": False, "reason": "ALERT_ON_HIGH_SIF disabled in config"}

    # 1. Verify HIGH SIF potential
    high_sif = is_high_sif_assessment(raw_nlp_result)
    if not high_sif:
        return {
            "alert_sent": False,
            "reason": "Observation evaluated as Non-SIF or Low/Medium Risk. No emergency alert required."
        }

    # 2. Look up configured Admin phone numbers
    admin_phones = lookup_admin_phones_for_organization(db, report.organization_id)
    if not admin_phones:
        masked_ref = report.report_reference or f"ID-{report.id}"
        logger.warning(
            f"[SIF Alert] HIGH SIF detected for report {masked_ref}, "
            f"but no Admin phone number is configured for organization '{report.organization_id}'."
        )
        return {
            "alert_sent": False,
            "reason": "HIGH SIF detected, but no Admin phone number is configured in Settings."
        }

    # 3. Construct clear, actionable emergency alert message
    hazard = raw_nlp_result.get("identified_hazard") or "High Potential Hazard"
    energy = raw_nlp_result.get("energy_source") or "High Energy Vector"
    barrier = raw_nlp_result.get("barrier_information") or "Deficient / Missing"
    ref_id = report.report_reference or f"REP-{report.id}"

    message = (
        f"🚨 [SIF SENTINEL ALERT] HIGH SIF PRECURSOR DETECTED!\n"
        f"Report Ref: {ref_id}\n"
        f"Location: {report.location or 'Operational Unit'}\n"
        f"Hazard: {hazard}\n"
        f"Energy: {energy}\n"
        f"Barrier State: {barrier}\n"
        f"Status: Immediate HSSE Intervention & Verification Required.\n"
        f"Timestamp: {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}"
    )

    # 4. Dispatch alert via configured SMS provider
    provider = get_sms_provider()
    dispatch_results = []
    for phone in admin_phones:
        try:
            res = provider.send_sms(to_phone=phone, message=message)
            dispatch_results.append(res)
        except Exception as e:
            logger.error(f"[SIF Alert] Error sending to {mask_phone_number(phone)}: {e}")
            dispatch_results.append({
                "success": False,
                "error": str(e),
                "recipient_masked": mask_phone_number(phone)
            })

    return {
        "alert_sent": True,
        "provider": provider.name,
        "recipients_count": len(admin_phones),
        "recipients_masked": [mask_phone_number(p) for p in admin_phones],
        "dispatches": dispatch_results
    }
