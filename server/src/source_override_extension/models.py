from datetime import datetime, timezone
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class OverrideRequest(BaseModel):
    revision: str = Field(min_length=1, max_length=255, description="Git revision/branch to deploy")
    reason: str = Field(default="", max_length=500)
    ttl_seconds: int | None = Field(default=None, alias="ttlSeconds", ge=60)
    source_index: int | None = Field(default=None, alias="sourceIndex", ge=0)
    source_repo_url: str | None = Field(default=None, alias="sourceRepoURL", min_length=1)

    model_config = ConfigDict(populate_by_name=True)

    @model_validator(mode="after")
    def _source_selector_is_unambiguous(self) -> "OverrideRequest":
        if self.source_index is not None and self.source_repo_url is not None:
            raise ValueError("Use source_index or source_repo_url, not both")
        return self

    @field_validator("revision")
    @classmethod
    def _revision_has_no_control_chars(cls, value: str) -> str:
        if any(ord(char) < 32 or ord(char) == 127 for char in value):
            raise ValueError("revision must not contain control characters")
        return value


class OverrideStatus(BaseModel):
    app_namespace: str
    app_name: str
    active: bool
    requested_revision: str | None = None
    live_revisions: list[str] = Field(default_factory=list)
    requested_by: str | None = None
    requested_at: str | None = None
    expires_at: str | None = None
    reason: str | None = None
    in_effect: bool = False
    warning: str | None = None


class TTLOption(BaseModel):
    label: str
    seconds: int


class ExtensionConfig(BaseModel):
    default_ttl_seconds: int
    max_ttl_seconds: int
    ttl_options: list[TTLOption]


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


Application = dict[str, Any]
