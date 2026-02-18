"""
Centralized configuration loaded from environment variables.
All services import from here — never use os.getenv() directly in business logic.

Secret Manager fallback:
  If an env var is empty AND the corresponding Secret Manager secret name is set
  via <VAR>_SECRET (e.g., PGPASSWORD_SECRET=roda/pgpassword), the value is
  fetched from Secret Manager at startup. This allows Cloud Run jobs to reference
  secrets without embedding them in the container environment in plain text.
"""
import os
from dataclasses import dataclass, field
from typing import List


def _secret_or_env(env_var: str, default: str = "") -> str:
    """
    Return env var value if set and non-empty.
    Otherwise, try to fetch from Secret Manager using the secret name stored in
    <env_var>_SECRET environment variable.
    Falls back to default if neither is available.
    """
    value = os.getenv(env_var, "")
    if value:
        return value

    secret_name = os.getenv(f"{env_var}_SECRET", "")
    if secret_name:
        try:
            from google.cloud import secretmanager  # lazy import
            client = secretmanager.SecretManagerServiceClient()
            response = client.access_secret_version(name=secret_name)
            return response.payload.data.decode("utf-8").strip()
        except Exception:
            pass  # fall through to default

    return default


@dataclass(frozen=True)
class DBConfig:
    host: str = field(default_factory=lambda: os.getenv("PGHOST", "localhost"))
    port: int = field(default_factory=lambda: int(os.getenv("PGPORT", "5432")))
    dbname: str = field(default_factory=lambda: os.getenv("PGDATABASE", "roda_db"))
    user: str = field(default_factory=lambda: os.getenv("PGUSER", "roda"))
    # Sensitive: resolved from Secret Manager if PGPASSWORD_SECRET is set
    password: str = field(default_factory=lambda: _secret_or_env("PGPASSWORD", "roda123"))
    connect_timeout: int = field(default_factory=lambda: int(os.getenv("PG_CONNECT_TIMEOUT", "10")))


@dataclass(frozen=True)
class GCSConfig:
    bucket: str = field(default_factory=lambda: os.getenv("GCS_BUCKET", ""))
    staging_prefix: str = field(default_factory=lambda: os.getenv("GCS_STAGING_PREFIX", "staging"))


@dataclass(frozen=True)
class SlackConfig:
    # Sensitive: resolved from Secret Manager if SLACK_WEBHOOK_URL_SECRET is set
    webhook_url: str = field(default_factory=lambda: _secret_or_env(
        "SLACK_WEBHOOK_URL", os.getenv("SLACK_WEBHOOK", "")
    ))


@dataclass(frozen=True)
class ScrapingConfig:
    max_pages: int = field(default_factory=lambda: int(os.getenv("MAX_PAGES", "3")))
    headless: bool = field(default_factory=lambda: os.getenv("HEADLESS", "true").lower() == "true")
    min_records: int = field(default_factory=lambda: int(os.getenv("MIN_RECORDS", "100")))
    page_timeout_ms: int = field(default_factory=lambda: int(os.getenv("PAGE_TIMEOUT_MS", "60000")))
    # Seconds between pages (jitter added on top)
    base_sleep_s: float = field(default_factory=lambda: float(os.getenv("BASE_SLEEP_S", "1.2")))
    max_sleep_s: float = field(default_factory=lambda: float(os.getenv("MAX_SLEEP_S", "2.5")))
    # Exponential backoff for retries
    backoff_base_s: float = field(default_factory=lambda: float(os.getenv("BACKOFF_BASE_S", "2.0")))
    backoff_max_s: float = field(default_factory=lambda: float(os.getenv("BACKOFF_MAX_S", "60.0")))
    max_retries: int = field(default_factory=lambda: int(os.getenv("MAX_RETRIES", "3")))
    checkpoint_dir: str = field(default_factory=lambda: os.getenv("CHECKPOINT_DIR", "staging/checkpoints"))

    user_agents: List[str] = field(default_factory=lambda: [
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/121.0.0.0 Safari/537.36",
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_3) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.2 Safari/605.1.15",
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:123.0) Gecko/20100101 Firefox/123.0",
    ])


@dataclass(frozen=True)
class EnricherConfig:
    # Max concurrent enrichment workers
    concurrency: int = field(default_factory=lambda: int(os.getenv("ENRICHER_CONCURRENCY", "5")))
    # Cache file path
    geocode_cache_path: str = field(default_factory=lambda: os.getenv("GEOCODE_CACHE_PATH", "staging/geocode_cache.json"))
    # Cache TTL in seconds (default 7 days)
    cache_ttl_s: int = field(default_factory=lambda: int(os.getenv("CACHE_TTL_S", "604800")))
    # Nominatim: 1 req/sec policy
    nominatim_sleep_s: float = field(default_factory=lambda: float(os.getenv("NOMINATIM_SLEEP_S", "1.1")))
    # Open-Meteo: generous limits, still be polite
    open_meteo_sleep_s: float = field(default_factory=lambda: float(os.getenv("OPEN_METEO_SLEEP_S", "0.2")))
    api_timeout_s: float = field(default_factory=lambda: float(os.getenv("API_TIMEOUT_S", "20.0")))
    api_max_retries: int = field(default_factory=lambda: int(os.getenv("API_MAX_RETRIES", "3")))


@dataclass(frozen=True)
class SyncerConfig:
    # Max records to process per sync run
    batch_size: int = field(default_factory=lambda: int(os.getenv("SYNCER_BATCH_SIZE", "500")))
    # DLQ retry threshold
    dlq_max_retries: int = field(default_factory=lambda: int(os.getenv("DLQ_MAX_RETRIES", "3")))


class Config:
    """Singleton-style config accessor."""

    _instance: "Config | None" = None

    def __init__(self) -> None:
        self.db = DBConfig()
        self.gcs = GCSConfig()
        self.slack = SlackConfig()
        self.scraping = ScrapingConfig()
        self.enricher = EnricherConfig()
        self.syncer = SyncerConfig()

    @classmethod
    def get(cls) -> "Config":
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance


# Convenience shortcut
cfg = Config.get()
