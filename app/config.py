"""Server-only settings. Never return credential fields to frontend clients."""

from pathlib import Path
from pydantic_settings import BaseSettings, SettingsConfigDict
from pydantic import SecretStr


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_prefix="WPH_", extra="ignore")

    env: str = "production"
    timezone: str = "Asia/Bangkok"
    data_dir: Path = Path("./data")
    sla_seconds: int = 900
    # SLA deadlines (local time in `timezone`) on the delivery date = load date + offset days (T-1 processing).
    sla_source_delivery_time: str = "08:00"
    sla_data_availability_time: str = "08:15"
    sla_crm_availability_time: str = "08:30"
    sla_delivery_offset_days: int = 1
    monitor_target_seconds: int = 60
    monitor_task_target_seconds: float = 10
    dashboard_url: str = "http://127.0.0.1:8501"
    crm_branch_id: int = 1
    crm_branch_name: str = "Wellness Pet สาขาสุขุมวิท"
    google_drive_raw_folder_id: str = ""
    google_drive_stg_folder_id: str = ""
    google_drive_dwh_folder_id: str = ""
    dwh_destination: str = "postgres"
    login_users: SecretStr = SecretStr("")
    session_secret: SecretStr = SecretStr("")
    secure_cookies: bool = True
    # PostgreSQL is opt-in. Never return these connection secrets to clients.
    postgres_dsn: SecretStr = SecretStr("")
    postgres_reader_dsn: SecretStr = SecretStr("")
    postgres_schema: str = "dbt_core"
    google_auth_mode: str = "local"
    google_service_account_file: str = ""
    supabase_url: str = ""
    supabase_service_role_key: str = ""


settings = Settings()
settings.data_dir.mkdir(parents=True, exist_ok=True)
