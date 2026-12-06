"""Settings, read from the environment once at startup.

Tests change attributes on `settings` directly instead of juggling env vars.
"""
import os
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path


def _env(name: str, default: str) -> str:
    # Compose passes unset variables as empty strings; treat those as unset.
    return os.getenv(name) or default


def _bool(name: str, default: bool = False) -> bool:
    return _env(name, str(default)).strip().lower() in {"1", "true", "yes", "on"}


DEMO = _bool("DEMO_MODE")


@dataclass
class Settings:
    database_url: str = _env(
        "DATABASE_URL", "postgresql+psycopg://buerge:buerge@localhost:5432/buerge"
    )

    # The address the outside world reaches this server under. It goes into
    # every seal as the issuer and into the status list URLs, so changing it
    # invalidates seals issued before.
    public_url: str = _env("PUBLIC_URL", "http://localhost:8010").rstrip("/")

    # Which signatures a seal carries: hybrid (default), classic or pq-only.
    seal_scheme: str = _env("SEAL_SCHEME", "hybrid")
    key_dir: str = _env("SEAL_KEY_DIR", "keys")
    # Create missing signing keys on start. Fine for development and the demo;
    # in production turn it off and mount the keys (see app/keys.py).
    keys_autogenerate: bool = _bool("SEAL_KEYS_AUTOGENERATE", True)

    # Reports: how long the human has to object, and what a report costs the reporter.
    challenge_minutes: float = float(_env("CHALLENGE_WINDOW_MINUTES", "5" if DEMO else "10"))
    report_bond: Decimal = Decimal(_env("REPORT_BOND", "10"))
    reporter_start_balance: Decimal = Decimal(_env("REPORTER_START_BALANCE", "100"))

    # Public demo: banner, rate limits, caps, short validity, daily reset.
    demo_mode: bool = DEMO
    demo_reset_utc: str = os.getenv("DEMO_RESET_UTC", "03:00")

    repo_url: str = _env("REPO_URL", "https://github.com/toji-a7/buerge")

    # Empty means no CORS headers at all, so browsers only allow same-origin calls.
    cors_origins: list[str] = field(
        default_factory=lambda: [
            o.strip() for o in os.getenv("CORS_ORIGINS", "").split(",") if o.strip()
        ]
    )

    @property
    def max_seal_days(self) -> int:
        # The demo resets daily, so longer seals would only ever point at nothing.
        return 1 if self.demo_mode else 365

    @property
    def max_deposit(self) -> Decimal:
        return Decimal("1000") if self.demo_mode else Decimal("1000000")


settings = Settings()

STATIC = Path(__file__).parent / "static"
DEMO_BANNER = "public demo - data resets daily - play money - do not enter anything real"
