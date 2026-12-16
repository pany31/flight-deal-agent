"""Typed application settings loaded from environment variables / .env."""

from __future__ import annotations

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime configuration for Flight Deal Agent."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    openrouter_api_key: str = ""
    openrouter_model: str = "google/gemini-3.8-flash"
    # Comma-separated backup models tried in order if the primary model call fails.
    openrouter_fallback_models: str = "openai/gpt-4.1-mini"
    openrouter_base_url: str = "https://openrouter.ai/api/v1"

    serpapi_api_key: str = ""
    mock_mode: bool = True

    sqlite_cache_path: str = "flight_cache.db"
    cache_ttl_hours: int = 24
    max_hidden_city_spokes: int = 4
    # Hard cap on SerpApi lookups per chat turn (cache hits are free and not counted).
    max_serpapi_calls_per_turn: int = 10
    max_results_returned: int = 6
    # How long a successful/failed /health?check_llm=true ping result is reused.
    llm_health_cache_seconds: int = 300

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
