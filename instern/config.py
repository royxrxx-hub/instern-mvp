"""Settings, read from the environment (and a local .env file)."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

load_dotenv()

HKT = ZoneInfo("Asia/Hong_Kong")
ROOT = Path(__file__).resolve().parent.parent


def _float(name: str, default: float) -> float:
    return float(os.getenv(name, default))


@dataclass(frozen=True)
class Settings:
    db_path: str = os.getenv("INSTERN_DB", str(ROOT / "instern.db"))
    cv_dir: str = os.getenv("INSTERN_CV_DIR", str(ROOT / "cv_uploads"))
    employers_file: str = os.getenv("INSTERN_EMPLOYERS", str(ROOT / "employers.yaml"))
    model: str = os.getenv("INSTERN_MODEL", "claude-opus-5-5")
    short_link_base: str = os.getenv("INSTERN_LINK_BASE", "http://localhost:8000/j")

    # Matching (placeholders from the plan; tune against the labelled set)
    fit_floor: float = _float("INSTERN_FIT_FLOOR", 0.55)
    strong_fit: float = _float("INSTERN_STRONG_FIT", 0.70)
    w_fit: float = 0.5
    w_urgency: float = 0.25
    w_company: float = 0.25

    # Sending rule
    quiet_start_hour: int = 23  # no sends from 11pm ...
    quiet_end_hour: int = 8  # ... until 8am Hong Kong time
    review_mode: bool = os.getenv("INSTERN_REVIEW_MODE", "1") == "1"

    # WhatsApp Cloud API (unused by the simulator)
    wa_token: str = os.getenv("WHATSAPP_TOKEN", "")
    wa_phone_number_id: str = os.getenv("WHATSAPP_PHONE_NUMBER_ID", "")
    wa_verify_token: str = os.getenv("WHATSAPP_VERIFY_TOKEN", "")
    wa_app_secret: str = os.getenv("WHATSAPP_APP_SECRET", "")
    wa_graph_version: str = os.getenv("WHATSAPP_GRAPH_VERSION", "v25.0")
    wa_template_lang: str = os.getenv("WHATSAPP_TEMPLATE_LANG", "en_US")
    wa_templates: dict = field(
        default_factory=lambda: {
            1: os.getenv("WHATSAPP_TEMPLATE_ALERT", "instern_alert"),  # one role: the simple alert
            2: os.getenv("WHATSAPP_TEMPLATE_DIGEST_2", "instern_digest_2"),
            3: os.getenv("WHATSAPP_TEMPLATE_DIGEST_3", "instern_digest_3"),
            "reminder": os.getenv("WHATSAPP_TEMPLATE_REMINDER", "instern_reminder"),
        }
    )

    admin_token: str = os.getenv("INSTERN_ADMIN_TOKEN", "")


settings = Settings()
