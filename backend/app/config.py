import os
from pydantic import BaseModel

class Settings(BaseModel):
    PROJECT_NAME: str = "SafetyAI - AI-Powered Safety Intelligence Platform"
    TAGLINE: str = "AI-Powered SIF Precursor Detection & Safety Intelligence"
    DATABASE_URL: str = os.getenv("DATABASE_URL", "sqlite:///./safety_intelligence.db")
    SECRET_KEY: str = os.getenv("SECRET_KEY", "safety-ai-sih-2026-secret-key-ps165")
    ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 60 * 24

    # High SIF Admin Alert & SMS Service Configuration
    ALERT_ON_HIGH_SIF: bool = os.getenv("ALERT_ON_HIGH_SIF", "true").lower() in ("true", "1", "yes")
    SMS_PROVIDER: str = os.getenv("SMS_PROVIDER", "mock") # "mock" | "console" | "twilio"
    SMS_ENABLED: bool = os.getenv("SMS_ENABLED", "false").lower() in ("true", "1", "yes")
    TWILIO_ACCOUNT_SID: str = os.getenv("TWILIO_ACCOUNT_SID", "")
    TWILIO_AUTH_TOKEN: str = os.getenv("TWILIO_AUTH_TOKEN", "")
    TWILIO_FROM_NUMBER: str = os.getenv("TWILIO_FROM_NUMBER", "")
    ADMIN_ALERT_PHONE_FALLBACK: str = os.getenv("ADMIN_ALERT_PHONE_FALLBACK", "")

settings = Settings()
