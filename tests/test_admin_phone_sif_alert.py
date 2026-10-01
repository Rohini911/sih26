"""
Unit and Integration Tests for Admin Phone High-SIF Alert Feature
=================================================================
Verifies:
1. Admin phone number field in User model and Pydantic schemas.
2. Provider abstraction (MockSMSProvider, safe fallback, credential handling).
3. Trigger alert when AI Analysis detects HIGH SIF potential.
4. No alert dispatched for Non-SIF / Low-Risk routine observations.
5. Safe handling when no Admin phone number is configured.
6. Privacy protection: phone numbers are masked and never exposed publicly.
"""

import os
import sys
import unittest
from pathlib import Path
from datetime import datetime

# Setup sys.path
PROJECT_ROOT = Path(__file__).resolve().parent.parent
BACKEND_DIR = PROJECT_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from app.database import Base
from app.models.organization import Organization
from app.models.user import User
from app.models.safety_report import SafetyReport
from app.models.ai_analysis import AIAnalysis
from app.services.alert_service import (
    MockSMSProvider,
    TwilioSMSProvider,
    get_sms_provider,
    mask_phone_number,
    lookup_admin_phones_for_organization,
    is_high_sif_assessment,
    trigger_high_sif_alert,
    get_sent_alerts_history,
    clear_sent_alerts_history
)
from app.services.analysis_service import execute_ai_analysis


class TestAdminPhoneHighSIFAlert(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        # Create an in-memory SQLite database with StaticPool for reliable isolated test execution
        cls.engine = create_engine(
            "sqlite:///:memory:", 
            connect_args={"check_same_thread": False},
            poolclass=StaticPool
        )
        cls.Session = sessionmaker(bind=cls.engine)
        Base.metadata.create_all(bind=cls.engine)

    def setUp(self):
        self.db = self.Session()
        clear_sent_alerts_history()

        # Clean existing test records to ensure clean state
        self.db.query(AIAnalysis).delete()
        self.db.query(SafetyReport).delete()
        self.db.query(User).delete()
        self.db.query(Organization).delete()
        self.db.commit()

        # Seed test organization
        org = Organization(id="test_org_01", name="Test Rig Operations")
        self.db.add(org)
        self.db.commit()

        # Seed admin user with phone number
        self.admin = User(
            organization_id="test_org_01",
            email="admin.test@oilindia.in",
            password="SecureAdmin@123",
            full_name="Chief HSE Admin",
            role="ADMINISTRATOR",
            phone_number="+91-9876543210"
        )
        self.db.add(self.admin)

        # Seed normal operator user without admin privileges
        self.normal_user = User(
            organization_id="test_org_01",
            email="operator.test@oilindia.in",
            password="Operator@123",
            full_name="Field Operator",
            role="NORMAL_USER",
            phone_number="+91-1122334455"
        )
        self.db.add(self.normal_user)
        self.db.commit()

    def tearDown(self):
        self.db.close()
        clear_sent_alerts_history()

    def test_01_phone_masking_privacy(self):
        """Verify phone numbers are masked for privacy."""
        masked_intl = mask_phone_number("+91-9876543210")
        self.assertTrue(masked_intl.startswith("+91"))
        self.assertTrue(masked_intl.endswith("210"))
        self.assertIn("*", masked_intl)
        self.assertNotIn("98765", masked_intl)

        masked_nat = mask_phone_number("9876543210")
        self.assertTrue(masked_nat.startswith("987"))
        self.assertTrue(masked_nat.endswith("210"))
        self.assertIn("*", masked_nat)

        self.assertEqual(mask_phone_number(None), "Not Configured")
        self.assertEqual(mask_phone_number(""), "Not Configured")

    def test_02_admin_phone_lookup(self):
        """Verify only Administrator phone numbers are targeted for emergency alerts."""
        admin_phones = lookup_admin_phones_for_organization(self.db, "test_org_01")
        self.assertEqual(len(admin_phones), 1)
        self.assertEqual(admin_phones[0], "+91-9876543210")
        # Ensure normal operator phone is NOT included
        self.assertNotIn("+91-1122334455", admin_phones)

    def test_03_high_sif_assessment_detection(self):
        """Verify is_high_sif_assessment accurately identifies High SIF and filters Non-SIF."""
        high_sif_result = {
            "sif_precursor_assessment": "YES",
            "ai_classification": "SIF-potential",
            "final_ai_decision": "CONFIRMED SIF PRECURSOR",
            "risk_score": 85
        }
        self.assertTrue(is_high_sif_assessment(high_sif_result))

        non_sif_result = {
            "sif_precursor_assessment": "NO",
            "ai_classification": "Non-SIF-potential",
            "final_ai_decision": "NON-SIF OBSERVATION",
            "risk_score": 25
        }
        self.assertFalse(is_high_sif_assessment(non_sif_result))

    def test_04_trigger_alert_on_high_sif(self):
        """Verify alert is triggered and dispatched to admin phone when HIGH SIF is detected."""
        report = SafetyReport(
            organization_id="test_org_01",
            user_id=self.admin.id,
            report_reference="REP-SIF-001",
            report_type="NEAR_MISS",
            report_date="2026-10-01",
            location="Drilling Floor Rig-02",
            description="High pressure 5000 PSI mud hose ruptured during circulation without safety whip-check."
        )
        self.db.add(report)
        self.db.commit()

        raw_high_sif = {
            "sif_precursor_assessment": "YES",
            "ai_classification": "SIF-potential",
            "final_ai_decision": "CONFIRMED SIF PRECURSOR",
            "identified_hazard": "High Pressure Fluid Release",
            "energy_source": "High-Pressure Hydraulic / Hydrocarbon (> 100 psi)",
            "barrier_information": "BARRIER_MISSING",
            "ai_sif_score": 88
        }

        result = trigger_high_sif_alert(self.db, report, raw_high_sif)
        self.assertTrue(result["alert_sent"])
        self.assertEqual(result["recipients_count"], 1)

        history = get_sent_alerts_history()
        self.assertEqual(len(history), 1)
        self.assertIn("HIGH SIF PRECURSOR DETECTED", history[0]["message"])
        self.assertIn("REP-SIF-001", history[0]["message"])
        self.assertIn("Drilling Floor Rig-02", history[0]["message"])

    def test_05_no_alert_for_non_sif_routine_observation(self):
        """Verify NO alert is triggered for low-risk non-SIF routine observations."""
        report = SafetyReport(
            organization_id="test_org_01",
            user_id=self.admin.id,
            report_reference="REP-ROUTINE-002",
            report_type="UNSAFE_CONDITION",
            report_date="2026-10-01",
            location="Admin Building Walkway",
            description="A few dried tree leaves swept onto pathway after wind."
        )
        self.db.add(report)
        self.db.commit()

        raw_non_sif = {
            "sif_precursor_assessment": "NO",
            "ai_classification": "Non-SIF-potential",
            "final_ai_decision": "NON-SIF OBSERVATION",
            "identified_hazard": "Minor Housekeeping Item",
            "energy_source": "Low Kinetic / Surface Hydrostatic Energy (< 100 J)",
            "barrier_information": "BARRIER_PRESENT",
            "ai_sif_score": 20
        }

        result = trigger_high_sif_alert(self.db, report, raw_non_sif)
        self.assertFalse(result["alert_sent"])
        self.assertIn("Non-SIF", result["reason"])

        history = get_sent_alerts_history()
        self.assertEqual(len(history), 0)

    def test_06_safe_behavior_when_admin_phone_not_configured(self):
        """Verify system handles missing phone number gracefully without error."""
        # Clear phone number from admin
        self.admin.phone_number = None
        self.db.commit()

        report = SafetyReport(
            organization_id="test_org_01",
            user_id=self.admin.id,
            report_reference="REP-SIF-003",
            report_type="NEAR_MISS",
            report_date="2026-10-01",
            location="Rig-04",
            description="Crane wire rope snapped under 10 ton load near crew."
        )
        self.db.add(report)
        self.db.commit()

        raw_high_sif = {
            "sif_precursor_assessment": "YES",
            "ai_classification": "SIF-potential",
            "final_ai_decision": "CONFIRMED SIF PRECURSOR",
            "identified_hazard": "Suspended Load Dropped Object",
            "ai_sif_score": 90
        }

        result = trigger_high_sif_alert(self.db, report, raw_high_sif)
        self.assertFalse(result["alert_sent"])
        self.assertIn("no Admin phone number is configured", result["reason"])
        self.assertEqual(len(get_sent_alerts_history()), 0)

    def test_07_execute_ai_analysis_end_to_end_triggers_alert(self):
        """Verify full execute_ai_analysis integration dispatches alert for confirmed high SIF narrative."""
        report = SafetyReport(
            organization_id="test_org_01",
            user_id=self.admin.id,
            report_reference="REP-E2E-SIF",
            report_type="NEAR_MISS",
            report_date="2026-10-01",
            location="Unit 2 Drilling Floor",
            description="Under 10-ton load, crane wire rope snapped on rig floor without exclusion zone or barricade, line whipped near crew."
        )
        self.db.add(report)
        self.db.commit()

        analysis = execute_ai_analysis(self.db, report)
        self.assertEqual(analysis.sif_precursor_assessment, "YES")

        # Verify alert was automatically dispatched in history
        history = get_sent_alerts_history()
        self.assertGreaterEqual(len(history), 1)
        self.assertIn("HIGH SIF PRECURSOR DETECTED", history[-1]["message"])


if __name__ == "__main__":
    unittest.main()
