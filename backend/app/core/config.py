from pathlib import Path

from pydantic import BaseModel, Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# Ignore only these retired dotenv keys; unrelated unknown settings remain errors.
RETIRED_PSYCHOLOGY_SETTINGS = frozenset({
    "psychology_catalog_path",
    "psychology_encryption_key",
    "psychology_support_staff_ids",
    "psychology_support_contacts",
    "psychology_retention_days",
})


class SuperAdminConfig(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    account: str = Field(pattern=r"^[0-9]{5}$")
    password: str = ""


class Settings(BaseSettings):
    app_name: str = "Document Autofill API"
    app_env: str = "development"
    session_cookie_secure: bool | None = None
    storage_root: str = "storage"
    cors_origins: list[str] = Field(default_factory=list)
    database_path: str = "storage/app.db"
    cognitive_archive_retention_days: int = Field(default=365, ge=1, le=3650)
    cognitive_semantic_model_root: str = "storage/cognitive-models/minilm-nli-v1"
    super_admins: list[SuperAdminConfig] = Field(default_factory=list)
    audit_config_encryption_key: str = ""
    initial_admin_name: str = ""
    initial_admin_account: str = ""
    initial_admin_password: str = ""
    aliyun_pnvs_access_key_id: str = ""
    aliyun_pnvs_access_key_secret: str = ""
    aliyun_pnvs_sign_name: str = ""
    aliyun_pnvs_template_code: str = ""
    oss_endpoint: str = ""
    oss_bucket: str = ""
    oss_prefix: str = "coze/files"
    oss_access_key_id: str = ""
    oss_access_key_secret: str = ""
    oss_signed_url_expires_seconds: int = 600
    audit_scripts_root: str = str(Path(__file__).resolve().parents[2] / "scripts")
    audit_script_max_bytes: int = 1_048_576
    audit_node_executable: str = "node"
    memory_consistency_v3_enabled: bool = False
    # Completed historical flows must enter the same durable extraction queue
    # as new completions. The worker remains bounded and idempotent.
    memory_history_backfill_enabled: bool = True
    unified_identity_read: bool = False
    unified_identity_write: bool = False
    unified_task_private: bool = False
    unified_drive: bool = False
    unified_task_visibility: bool = False
    unified_memory_events: bool = False
    unified_workspace: bool = False
    drive_user_quota_bytes: int = Field(default=5 * 1024**3, ge=1)
    drive_max_file_bytes: int = Field(default=100 * 1024**2, ge=1, le=512 * 1024**2)
    audit_node_modules_path: str = str(
        Path(__file__).resolve().parents[2] / "runtime" / "javascript" / "node_modules"
    )
    audit_script_timeout_seconds: int = 60
    audit_worker_count: int = 4
    audit_script_stdout_max_bytes: int = 1_048_576
    audit_script_stderr_max_bytes: int = 262_144
    audit_temp_root: str = ""
    audit_script_env_allowlist: str = ""
    deepseek_api_url: str = ""
    deepseek_api_key: str = ""
    deepseek_model: str = ""
    assistant_chat_enabled: bool = False
    assistant_chat_base_url: str = "https://api.deepseek.com"
    assistant_chat_api_key: str = ""
    assistant_chat_model: str = "deepseek-flash"
    assistant_chat_timeout_seconds: float = Field(default=30.0, ge=1, le=60)
    core_agent_provider_timeout_seconds: int = Field(default=120, ge=1, le=180)
    assistant_chat_max_output_tokens: int = Field(default=1200, ge=128, le=4096)
    assistant_chat_per_minute: int = Field(default=6, ge=1, le=60)
    assistant_chat_per_day: int = Field(default=60, ge=1, le=1000)
    assistant_chat_max_concurrency: int = Field(default=8, ge=1, le=32)
    vision_api_base_url: str = ""
    vision_api_key: str = ""
    # Service-to-service credentials used by AstrBot's Moyin integration.
    # Keep these values in backend/.env; they are never exposed to browsers.
    bot_api_key: str = ""
    bot_public_base_url: str = ""
    bot_sso_ttl_seconds: int = 300
    # Legacy deployment setting retained for compatibility. New binding codes
    # default to no expiry; an explicit service ttl_seconds still issues a timed code.
    bot_bind_code_ttl_seconds: int = 900
    bot_request_max_bytes: int = Field(default=65_536, ge=1024, le=1_048_576)
    bot_request_clock_skew_seconds: int = Field(default=300, ge=30, le=600)
    @model_validator(mode="before")
    @classmethod
    def discard_retired_psychology_settings(cls, values: object) -> object:
        if isinstance(values, dict):
            return {
                key: value for key, value in values.items()
                if key.casefold() not in RETIRED_PSYCHOLOGY_SETTINGS
            }
        return values

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", hide_input_in_errors=True)


settings = Settings()
