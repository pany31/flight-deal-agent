"""Typed application settings loaded from environment variables / .env."""

from __future__ import annotations

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime configuration for Price-First Flight Discovery & Instant Trip Planner."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # LLM Provider (OpenRouter via OpenAI-compatible API)
    openrouter_api_key: str = ""
    openrouter_model: str = "google/gemini-3.8-flash"
    openrouter_fallback_models: str = "openai/gpt-4.1-mini"
    openrouter_base_url: str = "https://openrouter.ai/api/v1"

    # Flight Data Provider (SerpApi Google Flights)
    serpapi_api_key: str = ""
    mock_mode: bool = True

    # Local SQLite Storage (flight cache, itinerary cache, sessions, daily usage)
    sqlite_cache_path: str = "flight_cache.db"
    cache_ttl_hours: int = 24
    itinerary_cache_ttl_hours: int = 168  # 7 days

    # Search & Quota Guardrails
    max_destinations_per_turn: int = 3
    max_serpapi_calls_per_turn: int = 10
    max_results_returned: int = 6

    # Production Daily Cost Guardrails (graceful fallback to Mock Mode)
    daily_serpapi_limit: int = 15
    daily_hard_cap: int = 25
    max_live_searches_per_ip_day: int = 3
    max_itineraries_per_ip_day: int = 10
    vip_access_token: str = "change_me_secret"
    trust_proxy_headers: bool = False

    # Health Ping Cache
    llm_health_cache_seconds: int = 300

    # Affiliate Deep-Link Partner IDs (blank = clean standard URLs)
    affiliate_booking_aid: str = ""
    affiliate_vrbo_id: str = ""
    affiliate_marriott_id: str = ""
    affiliate_hilton_id: str = ""
    affiliate_ihg_id: str = ""
    affiliate_omio_id: str = ""
    affiliate_viator_id: str = ""
    affiliate_airalo_id: str = ""

    @property
    def llm_models(self) -> list[str]:
        """Primary model followed by de-duplicated fallback models."""
        models = [self.openrouter_model.strip()]
        for raw in self.openrouter_fallback_models.split(","):
            model = raw.strip()
            if model and model not in models:
                models.append(model)
        return [m for m in models if m]


def get_settings() -> Settings:
    """Return a freshly loaded Settings instance (respects env overrides in tests)."""
    return Settings()
