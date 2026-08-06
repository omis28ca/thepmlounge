from __future__ import annotations

from functools import lru_cache
from ipaddress import IPv4Network, IPv6Network, ip_network
from typing import Literal

from pydantic import AliasChoices, Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        populate_by_name=True,
        extra="ignore",
    )

    app_env: Literal["development", "test", "staging", "production"] = "development"
    database_url: str = "postgresql+psycopg://zoom:zoom@postgres:5432/zoom_radio"

    s3_endpoint_url: str = Field(
        default="http://minio:9000",
        validation_alias=AliasChoices("S3_ENDPOINT", "S3_ENDPOINT_URL"),
    )
    s3_region: str = "us-east-1"
    s3_access_key_id: str = Field(
        default="minioadmin",
        validation_alias=AliasChoices("S3_ACCESS_KEY", "S3_ACCESS_KEY_ID"),
    )
    s3_secret_access_key: SecretStr = Field(
        default=SecretStr("minioadmin"),
        validation_alias=AliasChoices("S3_SECRET_KEY", "S3_SECRET_ACCESS_KEY"),
    )
    s3_bucket: str = "zoom-media"
    s3_force_path_style: bool = True
    s3_presign_ttl_seconds: int = Field(default=900, ge=60, le=3600)
    max_upload_bytes: int = Field(default=2 * 1024**3, ge=1024**2, le=5 * 1024**4)
    multipart_threshold_bytes: int = Field(default=32 * 1024**2, ge=5 * 1024**2)
    multipart_part_size_bytes: int = Field(default=16 * 1024**2, ge=5 * 1024**2)

    trusted_proxy_cidrs: str = "127.0.0.1/32,::1/128"
    proxy_identity_header: str = "X-Authenticated-User"
    proxy_groups_header: str = "X-Authenticated-Groups"
    required_admin_group: str = "zbm-admin"
    admin_subject: str | None = None
    allowed_admin_origin: str | None = None
    dev_auth_bypass: bool = False
    dev_auth_subject: str = "local-owner"

    playout_api_token: SecretStr = SecretStr("")
    playout_claim_lease_seconds: int = Field(default=90, ge=15, le=600)
    crossfade_seconds: float = Field(default=4.0, ge=0, le=10)
    public_stream_url: str = "https://stream.zoomblackmagic.com/stream"
    heartbeat_stale_seconds: int = Field(default=45, ge=10, le=300)

    studio_publish_token_secret: SecretStr = SecretStr(
        "development-studio-publish-secret"
    )
    studio_reader_user: str = "studio-reader"
    studio_reader_password: SecretStr = SecretStr("development-studio-reader-secret")
    studio_publish_token_ttl_seconds: int = Field(default=3600, ge=60, le=86_400)
    studio_monitor_token_ttl_seconds: int = Field(default=300, ge=60, le=900)
    studio_session_timeout_seconds: int = Field(default=12, ge=6, le=60)

    turn_shared_secret: SecretStr = SecretStr("development-turn-shared-secret-value")
    turn_credential_ttl_seconds: int = Field(default=300, ge=60, le=3600)
    turn_urls: str = (
        "turn:admin.zoomblackmagic.com:3478?transport=udp,"
        "turn:admin.zoomblackmagic.com:3478?transport=tcp"
    )

    loudness_target_lufs: float = Field(default=-14.0, ge=-24.0, le=-8.0)
    true_peak_target_dbfs: float = Field(default=-1.0, ge=-6.0, le=-0.1)
    recognition_accept_confidence: float = Field(default=0.72, ge=0.5, le=1.0)
    auto_add_ready_tracks: bool = False
    acoustid_api_key: SecretStr = SecretStr("")
    audd_api_token: SecretStr = SecretStr("")
    ffmpeg_binary: str = "ffmpeg"
    ffprobe_binary: str = "ffprobe"
    fpcalc_binary: str = "fpcalc"
    ingestion_poll_seconds: float = Field(default=2.0, ge=0.25, le=60)
    ingestion_lock_timeout_seconds: int = Field(default=1800, ge=60, le=86_400)
    readiness_check_storage: bool = True
    log_level: str = "INFO"

    @field_validator("proxy_identity_header", "proxy_groups_header")
    @classmethod
    def validate_header_name(cls, value: str) -> str:
        if not value or any(
            ch not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-"
            for ch in value
        ):
            raise ValueError("proxy_identity_header must be a valid HTTP header name")
        return value

    @field_validator("s3_bucket")
    @classmethod
    def validate_bucket(cls, value: str) -> str:
        if not 3 <= len(value) <= 63:
            raise ValueError("s3_bucket must be 3-63 characters")
        return value

    @model_validator(mode="after")
    def enforce_security_invariants(self) -> Settings:
        if self.multipart_part_size_bytes > self.multipart_threshold_bytes:
            raise ValueError("multipart part size cannot exceed multipart threshold")
        if self.dev_auth_bypass and self.app_env not in {"development", "test"}:
            raise ValueError("DEV_AUTH_BYPASS is forbidden outside development/test")
        if self.app_env in {"staging", "production"}:
            if len(self.playout_api_token.get_secret_value()) < 32:
                raise ValueError("PLAYOUT_API_TOKEN must contain at least 32 characters")
            if not self.required_admin_group.strip():
                raise ValueError("REQUIRED_ADMIN_GROUP cannot be empty")
            if not self.allowed_admin_origin:
                raise ValueError("ALLOWED_ADMIN_ORIGIN is required in staging/production")
            if len(self.studio_publish_token_secret.get_secret_value()) < 32:
                raise ValueError("STUDIO_PUBLISH_TOKEN_SECRET must contain at least 32 characters")
            if len(self.studio_reader_password.get_secret_value()) < 32:
                raise ValueError("STUDIO_READER_PASSWORD must contain at least 32 characters")
            if len(self.turn_shared_secret.get_secret_value()) < 32:
                raise ValueError("TURN_SHARED_SECRET must contain at least 32 characters")
        if self.allowed_admin_origin and (
            not self.allowed_admin_origin.startswith(("https://", "http://localhost:"))
            or self.allowed_admin_origin.endswith("/")
        ):
            raise ValueError(
                "ALLOWED_ADMIN_ORIGIN must be an exact HTTPS origin without a trailing slash"
            )
        # Parse eagerly so an invalid network can never silently broaden trust.
        if not self.trusted_proxy_networks:
            raise ValueError("at least one trusted proxy CIDR is required")
        return self

    @property
    def trusted_proxy_networks(self) -> tuple[IPv4Network | IPv6Network, ...]:
        values = tuple(item.strip() for item in self.trusted_proxy_cidrs.split(",") if item.strip())
        if not values:
            raise ValueError("at least one trusted proxy CIDR is required")
        return tuple(ip_network(value, strict=False) for value in values)

    @property
    def sync_database_url(self) -> str:
        return self.database_url.replace("+asyncpg", "+psycopg").replace("+aiosqlite", "")

    @property
    def turn_url_list(self) -> tuple[str, ...]:
        return tuple(item.strip() for item in self.turn_urls.split(",") if item.strip())


@lru_cache
def get_settings() -> Settings:
    return Settings()
