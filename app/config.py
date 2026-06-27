from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Application configuration from environment variables.

    Load from .env file or environment variables.
    """

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # GitHub configuration
    github_token: str | None = None
    github_owner: str | None = None
    github_repo: str | None = None
    github_api_version: str = "2022-11-28"
    github_webhook_secret: str | None = None

    # OpenRouter configuration (optional, for LLM features)
    openrouter_api_key: str | None = None
    openrouter_model: str = "anthropic/claude-sonnet-4"
    openrouter_base_url: str = "https://openrouter.ai/api/v1"
    openrouter_site_url: str | None = None
    openrouter_app_name: str = "triage-risk-agent"
    openrouter_max_completion_tokens: int = 1024

    # UiPath configuration (optional)
    uipath_trigger_url: str | None = None
    auto_execute: bool = False
    # Slack configuration (optional)
    slack_webhook_url: str | None = None
    # Triage configuration
    max_impacted_tests: int = 20
    max_changed_files_for_minimal: int = 12
    selector_medium_risk_threshold: int = 65
    selector_high_risk_threshold: int = 85
    review_escalation_score: int = 80

    # GitHub webhook configuration
    github_pr_event_actions: list[str] = ["opened", "reopened", "synchronize", "edited"]
    github_timeout_seconds: float = 30.0
    github_max_retries: int = 3
    github_backoff_factor: float = 0.5
    github_default_service_weight: int = 5
    github_cors_origins: list[str] = ["*"]
    # Integration timeouts
    slack_timeout_seconds: float = 30.0
    uipath_timeout_seconds: float = 60.0

    log_level: str = "INFO"


settings = Settings()
