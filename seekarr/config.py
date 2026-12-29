import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class AppConfig:
    db_path: str
    item_retry_hours: int
    min_hours_after_release: int
    quiet_hours_start: str
    quiet_hours_end: str
    quiet_hours_timezone: str
    max_missing_actions_per_instance_per_sync: int
    max_cutoff_actions_per_instance_per_sync: int
    min_seconds_between_actions: int
    rate_window_minutes: int
    rate_cap_per_instance: int
    request_timeout_seconds: int
    verify_ssl: bool
    log_level: str
    cache_images: bool = False
    image_cache_retention_days: int = 30


@dataclass(frozen=True)
class ArrConfig:
    enabled: bool
    url: str
    api_key: str
    external_url: str = ""


@dataclass(frozen=True)
class ArrSyncInstanceConfig:
    instance_id: int
    instance_name: str
    enabled: bool
    interval_minutes: int
    search_missing: bool
    search_cutoff_unmet: bool
    upgrade_scope: str
    search_order: str
    quiet_hours_enabled: bool | None
    quiet_hours_start: str | None
    quiet_hours_end: str | None
    min_hours_after_release: int | None
    min_seconds_between_actions: int | None
    max_missing_actions_per_instance_per_sync: int | None
    max_cutoff_actions_per_instance_per_sync: int | None
    sonarr_missing_mode: str
    item_retry_hours: int | None
    rate_window_minutes: int | None
    rate_cap: int | None
    arr: ArrConfig
    cleanup_enabled: bool = False
    cleanup_dry_run: bool = False
    cleanup_stuck_hours: int = 24
    cleanup_require_issue: bool = True
    cleanup_remove_from_client: bool = True
    cleanup_blocklist: bool = True
    cleanup_skip_redownload: bool = False


@dataclass(frozen=True)
class RuntimeConfig:
    app: AppConfig
    radarr_instances: list[ArrSyncInstanceConfig]
    sonarr_instances: list[ArrSyncInstanceConfig]


def default_db_path() -> str:
    docker_data_dir = Path("/data")
    if docker_data_dir.exists():
        return str(docker_data_dir / "seekarr.db")
    return str(Path("./state/seekarr.db"))


def load_app_config(db_path: str | None = None) -> AppConfig:
    resolved_db_path = str(db_path or default_db_path()).strip() or default_db_path()
    log_level = os.environ.get("SEEKARR_LOG_LEVEL", "INFO").strip().upper()
    if log_level not in {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}:
        log_level = "INFO"
    return AppConfig(
        db_path=resolved_db_path,
        item_retry_hours=12,
        min_hours_after_release=8,
        quiet_hours_start="23:00",
        quiet_hours_end="06:00",
        quiet_hours_timezone="",
        max_missing_actions_per_instance_per_sync=5,
        max_cutoff_actions_per_instance_per_sync=1,
        min_seconds_between_actions=2,
        rate_window_minutes=30,
        rate_cap_per_instance=10,
        request_timeout_seconds=30,
        verify_ssl=True,
        log_level=log_level,
        cache_images=False,
        image_cache_retention_days=30,
    )


def load_runtime_config(db_path: str | None = None) -> RuntimeConfig:
    app = load_app_config(db_path)
    return RuntimeConfig(app=app, radarr_instances=[], sonarr_instances=[])
