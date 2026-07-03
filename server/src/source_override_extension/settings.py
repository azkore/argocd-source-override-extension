from pathlib import Path
from ssl import SSLContext, create_default_context

from pydantic import Field
from pydantic import model_validator
from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    """Runtime settings for the source override backend."""

    kubernetes_api_url: str | None = Field(
        default=None,
        alias="KUBERNETES_API_URL",
        description="Kubernetes API URL. Defaults to the in-cluster Kubernetes service DNS name.",
    )
    kubernetes_token_path: str = Field(
        default="/var/run/secrets/kubernetes.io/serviceaccount/token",
        alias="KUBERNETES_TOKEN_PATH",
    )
    kubernetes_ca_path: str = Field(
        default="/var/run/secrets/kubernetes.io/serviceaccount/ca.crt",
        alias="KUBERNETES_CA_PATH",
    )
    default_ttl_seconds: int = Field(default=60 * 60, ge=60, alias="DEFAULT_TTL_SECONDS")
    max_ttl_seconds: int = Field(default=24 * 60 * 60, ge=60, alias="MAX_TTL_SECONDS")
    ttl_options_seconds: str = Field(
        default="300,900,1800,3600,14400,21600,28800,86400",
        alias="TTL_OPTIONS_SECONDS",
        description="Comma-separated TTL options exposed to the UI, in seconds.",
    )
    # Localhost-only is part of the trust boundary: argocd-server authenticates
    # users before proxying to the backend. Do not expose this port through a
    # Service unless the backend grows its own authentication.
    host: str = Field(default="127.0.0.1", alias="HOST")
    port: int = Field(default=8089, alias="PORT")
    log_level: str = Field(default="info", alias="LOG_LEVEL")
    api_timeout_seconds: float = Field(default=10, alias="API_TIMEOUT_SECONDS")
    kubernetes_list_timeout_seconds: float = Field(
        default=30,
        gt=0,
        alias="KUBERNETES_LIST_TIMEOUT_SECONDS",
        description="Timeout for background Kubernetes Application list calls.",
    )
    kubernetes_list_limit: int = Field(
        default=500,
        ge=1,
        alias="KUBERNETES_LIST_LIMIT",
        description="Page size for background Kubernetes Application list calls.",
    )
    expiry_reaper_enabled: bool = Field(default=True, alias="EXPIRY_REAPER_ENABLED")
    expiry_reaper_interval_seconds: int = Field(
        default=60,
        ge=5,
        alias="EXPIRY_REAPER_INTERVAL_SECONDS",
        description="How often the backend clears expired source overrides.",
    )

    @property
    def k8s_api_url(self) -> str:
        if self.kubernetes_api_url:
            return self.kubernetes_api_url.rstrip("/")
        return "https://kubernetes.default.svc"

    @property
    def k8s_verify(self) -> SSLContext | bool:
        ca = Path(self.kubernetes_ca_path)
        return create_default_context(cafile=str(ca)) if ca.exists() else True

    @property
    def ttl_options(self) -> list[int]:
        values: list[int] = []
        for value in self._parse_ttl_options_seconds():
            if 60 <= value <= self.max_ttl_seconds:
                values.append(value)
        if self.default_ttl_seconds not in values and self.default_ttl_seconds <= self.max_ttl_seconds:
            values.append(self.default_ttl_seconds)
        return sorted(set(values))

    def ttl_option_label(self, seconds: int) -> str:
        if seconds % 86400 == 0:
            days = seconds // 86400
            return f"{days} day" if days == 1 else f"{days} days"
        if seconds % 3600 == 0:
            hours = seconds // 3600
            return f"{hours} hour" if hours == 1 else f"{hours} hours"
        if seconds % 60 == 0:
            minutes = seconds // 60
            return f"{minutes} minute" if minutes == 1 else f"{minutes} minutes"
        return f"{seconds} seconds"

    @model_validator(mode="after")
    def validate_ttl_bounds(self) -> "Settings":
        if self.max_ttl_seconds < self.default_ttl_seconds:
            raise ValueError("MAX_TTL_SECONDS must be greater than or equal to DEFAULT_TTL_SECONDS")
        self._parse_ttl_options_seconds()
        return self

    def _parse_ttl_options_seconds(self) -> list[int]:
        values: list[int] = []
        for raw in self.ttl_options_seconds.split(","):
            raw = raw.strip()
            if not raw:
                continue
            try:
                value = int(raw)
            except ValueError as exc:
                raise ValueError("TTL_OPTIONS_SECONDS must be a comma-separated list of integers") from exc
            if value < 60:
                raise ValueError("TTL_OPTIONS_SECONDS entries must be at least 60 seconds")
            values.append(value)
        return values

    model_config = {"populate_by_name": True}
