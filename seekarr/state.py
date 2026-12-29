import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from cryptography.fernet import Fernet, InvalidToken


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


class StateStore:
    def __init__(self, db_path: str) -> None:
        self.db_path = Path(db_path).expanduser().resolve()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._fernet: Fernet | None = None
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS processed_guid (
                    hunt_type TEXT NOT NULL,
                    instance_id INTEGER NOT NULL,
                    guid TEXT NOT NULL,
                    processed_at TEXT NOT NULL,
                    PRIMARY KEY (hunt_type, instance_id, guid)
                );
                CREATE TABLE IF NOT EXISTS item_action (
                    hunt_type TEXT NOT NULL,
                    instance_id INTEGER NOT NULL,
                    item_key TEXT NOT NULL,
                    last_action_at TEXT NOT NULL,
                    last_guid TEXT,
                    title TEXT,
                    PRIMARY KEY (hunt_type, instance_id, item_key)
                );
                CREATE TABLE IF NOT EXISTS cycle_run (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    started_at TEXT NOT NULL,
                    finished_at TEXT,
                    status TEXT NOT NULL,
                    stats_json TEXT
                );
                CREATE TABLE IF NOT EXISTS sync_status (
                    hunt_type TEXT NOT NULL,
                    instance_id INTEGER NOT NULL,
                    last_sync_time TEXT,
                    next_sync_time TEXT,
                    PRIMARY KEY (hunt_type, instance_id)
                );
                CREATE TABLE IF NOT EXISTS search_event (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    hunt_type TEXT NOT NULL,
                    instance_id INTEGER NOT NULL,
                    occurred_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_search_event_lookup
                ON search_event(hunt_type, instance_id, occurred_at);
                CREATE TABLE IF NOT EXISTS search_action (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    hunt_type TEXT NOT NULL,
                    instance_id INTEGER NOT NULL,
                    instance_name TEXT,
                    item_key TEXT,
                    action_kind TEXT,
                    item_url TEXT,
                    cover_url TEXT,
                    media_checked_at TEXT,
                    title TEXT NOT NULL,
                    occurred_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_search_action_lookup
                ON search_action(hunt_type, instance_id, id DESC);
                CREATE TABLE IF NOT EXISTS instance_run (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    cycle_run_id INTEGER NOT NULL,
                    hunt_type TEXT NOT NULL,
                    instance_id INTEGER NOT NULL,
                    instance_name TEXT,
                    started_at TEXT NOT NULL,
                    finished_at TEXT,
                    status TEXT NOT NULL,
                    stats_json TEXT
                );
                CREATE INDEX IF NOT EXISTS idx_instance_run_lookup
                ON instance_run(hunt_type, instance_id, id DESC);
                CREATE TABLE IF NOT EXISTS scheduler_heartbeat (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS arr_credentials (
                    app_type TEXT NOT NULL,
                    instance_id INTEGER NOT NULL,
                    api_key_enc TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (app_type, instance_id)
                );
                CREATE TABLE IF NOT EXISTS seekarr_api_key (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    digest TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS webui_auth (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    password_hash TEXT NOT NULL,
                    auth_mode TEXT NOT NULL DEFAULT 'password',
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS ui_app_settings (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    quiet_hours_timezone TEXT,
                    date_format TEXT,
                    time_format TEXT,
                    cache_images INTEGER,
                    image_cache_retention_days INTEGER,
                    history_limit INTEGER,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS ui_instance_settings (
                    app_type TEXT NOT NULL,
                    instance_id INTEGER NOT NULL,
                    instance_name TEXT,
                    enabled INTEGER,
                    interval_minutes INTEGER,
                    search_missing INTEGER,
                    search_cutoff_unmet INTEGER,
                    upgrade_scope TEXT,
                    search_order TEXT,
                    quiet_hours_enabled INTEGER,
                    quiet_hours_start TEXT,
                    quiet_hours_end TEXT,
                    min_hours_after_release INTEGER,
                    min_seconds_between_actions INTEGER,
                    max_missing_actions_per_instance_per_sync INTEGER,
                    max_cutoff_actions_per_instance_per_sync INTEGER,
                    sonarr_missing_mode TEXT,
                    item_retry_hours INTEGER,
                    rate_window_minutes INTEGER,
                    rate_cap INTEGER,
                    cleanup_enabled INTEGER,
                    cleanup_dry_run INTEGER,
                    cleanup_stuck_hours INTEGER,
                    cleanup_require_issue INTEGER,
                    cleanup_remove_from_client INTEGER,
                    cleanup_blocklist INTEGER,
                    cleanup_skip_redownload INTEGER,
                    arr_url TEXT,
                    arr_external_url TEXT,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (app_type, instance_id)
                );
                """
            )
            app_cols = {str(row["name"]).strip().lower() for row in conn.execute("PRAGMA table_info(ui_app_settings)")}
            if "date_format" not in app_cols:
                conn.execute("ALTER TABLE ui_app_settings ADD COLUMN date_format TEXT")
            if "time_format" not in app_cols:
                conn.execute("ALTER TABLE ui_app_settings ADD COLUMN time_format TEXT")
            if "cache_images" not in app_cols:
                conn.execute("ALTER TABLE ui_app_settings ADD COLUMN cache_images INTEGER")
            if "image_cache_retention_days" not in app_cols:
                conn.execute("ALTER TABLE ui_app_settings ADD COLUMN image_cache_retention_days INTEGER")
            if "history_limit" not in app_cols:
                conn.execute("ALTER TABLE ui_app_settings ADD COLUMN history_limit INTEGER")
            search_action_cols = {
                str(row["name"]).strip().lower() for row in conn.execute("PRAGMA table_info(search_action)")
            }
            if "action_kind" not in search_action_cols:
                conn.execute("ALTER TABLE search_action ADD COLUMN action_kind TEXT")
            if "item_url" not in search_action_cols:
                conn.execute("ALTER TABLE search_action ADD COLUMN item_url TEXT")
            if "cover_url" not in search_action_cols:
                conn.execute("ALTER TABLE search_action ADD COLUMN cover_url TEXT")
            if "media_checked_at" not in search_action_cols:
                conn.execute("ALTER TABLE search_action ADD COLUMN media_checked_at TEXT")
            cols = {str(row["name"]).strip().lower() for row in conn.execute("PRAGMA table_info(ui_instance_settings)")}
            if "instance_name" not in cols:
                conn.execute("ALTER TABLE ui_instance_settings ADD COLUMN instance_name TEXT")
            if "arr_external_url" not in cols:
                conn.execute("ALTER TABLE ui_instance_settings ADD COLUMN arr_external_url TEXT")
            if "upgrade_scope" not in cols:
                conn.execute("ALTER TABLE ui_instance_settings ADD COLUMN upgrade_scope TEXT")
            if "quiet_hours_enabled" not in cols:
                conn.execute("ALTER TABLE ui_instance_settings ADD COLUMN quiet_hours_enabled INTEGER")
            for col in (
                "cleanup_enabled",
                "cleanup_dry_run",
                "cleanup_stuck_hours",
                "cleanup_require_issue",
                "cleanup_remove_from_client",
                "cleanup_blocklist",
                "cleanup_skip_redownload",
            ):
                if col not in cols:
                    conn.execute(f"ALTER TABLE ui_instance_settings ADD COLUMN {col} INTEGER")
            auth_cols = {row["name"] for row in conn.execute("PRAGMA table_info(webui_auth)").fetchall()}
            if "auth_mode" not in auth_cols:
                conn.execute("ALTER TABLE webui_auth ADD COLUMN auth_mode TEXT NOT NULL DEFAULT 'password'")

    def get_api_key_digest(self) -> str | None:
        with self._connect() as conn:
            row = conn.execute("SELECT digest FROM seekarr_api_key WHERE id = 1").fetchone()
        return row["digest"] if row else None

    def set_api_key_digest(self, digest: str | None) -> None:
        with self._connect() as conn:
            if digest is None:
                conn.execute("DELETE FROM seekarr_api_key WHERE id = 1")
            else:
                conn.execute("INSERT OR REPLACE INTO seekarr_api_key(id, digest) VALUES(1, ?)", (digest,))

    def get_webui_password_hash(self) -> str | None:
        with self._connect() as conn:
            row = conn.execute("SELECT password_hash FROM webui_auth WHERE id = 1").fetchone()
        if not row:
            return None
        value = str(row["password_hash"] or "").strip()
        return value or None

    def get_webui_auth_mode(self) -> str | None:
        with self._connect() as conn:
            row = conn.execute("SELECT auth_mode FROM webui_auth WHERE id = 1").fetchone()
        if not row:
            return None
        mode = str(row["auth_mode"] or "password").strip().lower()
        return mode if mode in ("password", "none") else "password"

    def set_webui_password_hash(self, password_hash: str) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO webui_auth(id, password_hash, auth_mode, updated_at)
                VALUES(1, ?, 'password', ?)
                ON CONFLICT(id) DO UPDATE SET password_hash=excluded.password_hash,
                    auth_mode='password', updated_at=excluded.updated_at
                """,
                (str(password_hash), _utc_now()),
            )

    def set_webui_auth_disabled(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO webui_auth(id, password_hash, auth_mode, updated_at)
                VALUES(1, '', 'none', ?)
                ON CONFLICT(id) DO UPDATE SET password_hash='', auth_mode='none', updated_at=excluded.updated_at
                """,
                (_utc_now(),),
            )

    def is_guid_processed(self, hunt_type: str, instance_id: int, guid: str) -> bool:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM processed_guid WHERE hunt_type = ? AND instance_id = ? AND guid = ?",
                (hunt_type, instance_id, guid),
            ).fetchone()
        return row is not None

    def mark_guid_processed(self, hunt_type: str, instance_id: int, guid: str) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO processed_guid(hunt_type, instance_id, guid, processed_at)
                VALUES(?, ?, ?, ?)
                ON CONFLICT(hunt_type, instance_id, guid) DO UPDATE SET processed_at=excluded.processed_at
                """,
                (hunt_type, instance_id, guid, _utc_now()),
            )

    def _key_path(self) -> Path:
        return self.db_path.parent / "seekarr.masterkey"

    def _get_fernet(self) -> Fernet:
        if self._fernet is not None:
            return self._fernet
        key_path = self._key_path()
        if key_path.exists():
            key = key_path.read_text(encoding="utf-8").strip().encode("ascii", "ignore")
        else:
            key = Fernet.generate_key()
            key_path.write_text(key.decode("ascii"), encoding="utf-8")
            try:
                key_path.chmod(0o600)
            except OSError:
                pass
        self._fernet = Fernet(key)
        return self._fernet

    def has_arr_api_key(self, app_type: str, instance_id: int) -> bool:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM arr_credentials WHERE app_type = ? AND instance_id = ?",
                (str(app_type), int(instance_id)),
            ).fetchone()
        return row is not None

    def set_arr_api_key(self, app_type: str, instance_id: int, api_key: str) -> None:
        token = self._get_fernet().encrypt(str(api_key).encode("utf-8")).decode("ascii")
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO arr_credentials(app_type, instance_id, api_key_enc, updated_at)
                VALUES(?, ?, ?, ?)
                ON CONFLICT(app_type, instance_id) DO UPDATE SET api_key_enc=excluded.api_key_enc, updated_at=excluded.updated_at
                """,
                (str(app_type), int(instance_id), token, _utc_now()),
            )

    def get_arr_api_key(self, app_type: str, instance_id: int) -> str | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT api_key_enc FROM arr_credentials WHERE app_type = ? AND instance_id = ?",
                (str(app_type), int(instance_id)),
            ).fetchone()
        if not row:
            return None
        token = str(row["api_key_enc"] or "").strip()
        if not token:
            return None
        try:
            return self._get_fernet().decrypt(token.encode("ascii"), ttl=None).decode("utf-8", "ignore").strip() or None
        except (InvalidToken, ValueError):
            return None

    def clear_arr_api_key(self, app_type: str, instance_id: int) -> None:
        with self._connect() as conn:
            conn.execute(
                "DELETE FROM arr_credentials WHERE app_type = ? AND instance_id = ?",
                (str(app_type), int(instance_id)),
            )

    def delete_instance(self, app_type: str, instance_id: int) -> None:
        app = str(app_type).strip().lower()
        iid = int(instance_id)
        if app not in ("radarr", "sonarr"):
            raise ValueError("Invalid app_type")
        with self._connect() as conn:
            conn.execute("DELETE FROM ui_instance_settings WHERE app_type = ? AND instance_id = ?", (app, iid))
            conn.execute("DELETE FROM arr_credentials WHERE app_type = ? AND instance_id = ?", (app, iid))
            for table in (
                "processed_guid",
                "item_action",
                "sync_status",
                "search_event",
                "search_action",
                "instance_run",
            ):
                conn.execute(f"DELETE FROM {table} WHERE hunt_type = ? AND instance_id = ?", (app, iid))

    def get_ui_app_settings(self) -> dict[str, Any]:
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT quiet_hours_timezone, date_format, time_format, cache_images, image_cache_retention_days, history_limit
                FROM ui_app_settings
                WHERE id = 1
                """
            ).fetchone()
        if not row:
            return {}
        return {
            "quiet_hours_timezone": (str(row["quiet_hours_timezone"]).strip() if row["quiet_hours_timezone"] else ""),
            "date_format": (str(row["date_format"]).strip() if row["date_format"] else ""),
            "time_format": (str(row["time_format"]).strip() if row["time_format"] else ""),
            "cache_images": False if row["cache_images"] is None else bool(row["cache_images"]),
            "image_cache_retention_days": int(row["image_cache_retention_days"] or 30),
            "history_limit": max(30, min(5000, int(row["history_limit"] or 240))),
        }

    def set_ui_app_settings(
        self,
        quiet_hours_timezone: str | None = None,
        date_format: str | None = None,
        time_format: str | None = None,
        cache_images: bool | None = False,
        image_cache_retention_days: int | None = 30,
        history_limit: int | None = 240,
    ) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO ui_app_settings(
                    id, quiet_hours_timezone, date_format, time_format,
                    cache_images, image_cache_retention_days, history_limit, updated_at
                )
                VALUES(1, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    quiet_hours_timezone=excluded.quiet_hours_timezone,
                    date_format=excluded.date_format,
                    time_format=excluded.time_format,
                    cache_images=excluded.cache_images,
                    image_cache_retention_days=excluded.image_cache_retention_days,
                    history_limit=excluded.history_limit,
                    updated_at=excluded.updated_at
                """,
                (
                    str(quiet_hours_timezone or "").strip(),
                    str(date_format or "").strip(),
                    str(time_format or "").strip(),
                    1 if cache_images is not False else 0,
                    max(1, min(3650, int(image_cache_retention_days or 30))),
                    max(30, min(5000, int(history_limit or 240))),
                    _utc_now(),
                ),
            )

    def upsert_ui_instance_settings(self, app_type: str, instance_id: int, values: dict[str, Any]) -> None:
        if str(app_type).strip().lower() not in ("radarr", "sonarr"):
            raise ValueError("Invalid app_type")
        iid = int(instance_id)
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO ui_instance_settings(
                    app_type, instance_id,
                    instance_name, enabled, interval_minutes, search_missing, search_cutoff_unmet, upgrade_scope, search_order,
                    quiet_hours_enabled,
                    quiet_hours_start, quiet_hours_end,
                    min_hours_after_release, min_seconds_between_actions,
                    max_missing_actions_per_instance_per_sync, max_cutoff_actions_per_instance_per_sync,
                    sonarr_missing_mode, item_retry_hours, rate_window_minutes, rate_cap,
                    cleanup_enabled, cleanup_dry_run, cleanup_stuck_hours, cleanup_require_issue,
                    cleanup_remove_from_client, cleanup_blocklist, cleanup_skip_redownload,
                    arr_url, arr_external_url, updated_at
                )
                VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(app_type, instance_id) DO UPDATE SET
                    instance_name=excluded.instance_name,
                    enabled=excluded.enabled,
                    interval_minutes=excluded.interval_minutes,
                    search_missing=excluded.search_missing,
                    search_cutoff_unmet=excluded.search_cutoff_unmet,
                    upgrade_scope=excluded.upgrade_scope,
                    search_order=excluded.search_order,
                    quiet_hours_enabled=excluded.quiet_hours_enabled,
                    quiet_hours_start=excluded.quiet_hours_start,
                    quiet_hours_end=excluded.quiet_hours_end,
                    min_hours_after_release=excluded.min_hours_after_release,
                    min_seconds_between_actions=excluded.min_seconds_between_actions,
                    max_missing_actions_per_instance_per_sync=excluded.max_missing_actions_per_instance_per_sync,
                    max_cutoff_actions_per_instance_per_sync=excluded.max_cutoff_actions_per_instance_per_sync,
                    sonarr_missing_mode=excluded.sonarr_missing_mode,
                    item_retry_hours=excluded.item_retry_hours,
                    rate_window_minutes=excluded.rate_window_minutes,
                    rate_cap=excluded.rate_cap,
                    cleanup_enabled=excluded.cleanup_enabled,
                    cleanup_dry_run=excluded.cleanup_dry_run,
                    cleanup_stuck_hours=excluded.cleanup_stuck_hours,
                    cleanup_require_issue=excluded.cleanup_require_issue,
                    cleanup_remove_from_client=excluded.cleanup_remove_from_client,
                    cleanup_blocklist=excluded.cleanup_blocklist,
                    cleanup_skip_redownload=excluded.cleanup_skip_redownload,
                    arr_url=excluded.arr_url,
                    arr_external_url=COALESCE(excluded.arr_external_url, ui_instance_settings.arr_external_url),
                    updated_at=excluded.updated_at
                """,
                (
                    str(app_type).strip().lower(),
                    iid,
                    values.get("instance_name"),
                    values.get("enabled"),
                    values.get("interval_minutes"),
                    values.get("search_missing"),
                    values.get("search_cutoff_unmet"),
                    values.get("upgrade_scope"),
                    values.get("search_order"),
                    values.get("quiet_hours_enabled"),
                    values.get("quiet_hours_start"),
                    values.get("quiet_hours_end"),
                    values.get("min_hours_after_release"),
                    values.get("min_seconds_between_actions"),
                    values.get("max_missing_actions_per_instance_per_sync"),
                    values.get("max_cutoff_actions_per_instance_per_sync"),
                    values.get("sonarr_missing_mode"),
                    values.get("item_retry_hours"),
                    values.get("rate_window_minutes"),
                    values.get("rate_cap"),
                    values.get("cleanup_enabled"),
                    values.get("cleanup_dry_run"),
                    values.get("cleanup_stuck_hours"),
                    values.get("cleanup_require_issue"),
                    values.get("cleanup_remove_from_client"),
                    values.get("cleanup_blocklist"),
                    values.get("cleanup_skip_redownload"),
                    values.get("arr_url"),
                    values.get("arr_external_url"),
                    _utc_now(),
                ),
            )

    def get_all_ui_instance_settings(self) -> dict[tuple[str, int], dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT
                    app_type, instance_id,
                    instance_name,
                    enabled, interval_minutes, search_missing, search_cutoff_unmet, upgrade_scope, search_order,
                    quiet_hours_enabled,
                    quiet_hours_start, quiet_hours_end,
                    min_hours_after_release, min_seconds_between_actions,
                    max_missing_actions_per_instance_per_sync, max_cutoff_actions_per_instance_per_sync,
                    sonarr_missing_mode, item_retry_hours, rate_window_minutes, rate_cap,
                    cleanup_enabled, cleanup_dry_run, cleanup_stuck_hours, cleanup_require_issue,
                    cleanup_remove_from_client, cleanup_blocklist, cleanup_skip_redownload,
                    arr_url, arr_external_url
                FROM ui_instance_settings
                """
            ).fetchall()
        out: dict[tuple[str, int], dict[str, Any]] = {}
        for row in rows:
            app_type = str(row["app_type"] or "").strip().lower()
            try:
                instance_id = int(row["instance_id"])
            except (TypeError, ValueError):
                continue
            out[(app_type, instance_id)] = {
                "instance_name": row["instance_name"],
                "enabled": row["enabled"],
                "interval_minutes": row["interval_minutes"],
                "search_missing": row["search_missing"],
                "search_cutoff_unmet": row["search_cutoff_unmet"],
                "upgrade_scope": row["upgrade_scope"],
                "search_order": row["search_order"],
                "quiet_hours_enabled": row["quiet_hours_enabled"],
                "quiet_hours_start": row["quiet_hours_start"],
                "quiet_hours_end": row["quiet_hours_end"],
                "min_hours_after_release": row["min_hours_after_release"],
                "min_seconds_between_actions": row["min_seconds_between_actions"],
                "max_missing_actions_per_instance_per_sync": row["max_missing_actions_per_instance_per_sync"],
                "max_cutoff_actions_per_instance_per_sync": row["max_cutoff_actions_per_instance_per_sync"],
                "sonarr_missing_mode": row["sonarr_missing_mode"],
                "item_retry_hours": row["item_retry_hours"],
                "rate_window_minutes": row["rate_window_minutes"],
                "rate_cap": row["rate_cap"],
                "cleanup_enabled": row["cleanup_enabled"],
                "cleanup_dry_run": row["cleanup_dry_run"],
                "cleanup_stuck_hours": row["cleanup_stuck_hours"],
                "cleanup_require_issue": row["cleanup_require_issue"],
                "cleanup_remove_from_client": row["cleanup_remove_from_client"],
                "cleanup_blocklist": row["cleanup_blocklist"],
                "cleanup_skip_redownload": row["cleanup_skip_redownload"],
                "arr_url": row["arr_url"],
                "arr_external_url": row["arr_external_url"],
            }
        return out

    def prune_old_guids(self, ttl_hours: int) -> int:
        cutoff = datetime.now(timezone.utc) - timedelta(hours=ttl_hours)
        with self._connect() as conn:
            cur = conn.execute(
                "DELETE FROM processed_guid WHERE processed_at < ?",
                (cutoff.isoformat(),),
            )
            return cur.rowcount

    def prune_search_action_history(
        self,
        limit: int | None = None,
        hunt_type: str | None = None,
        instance_id: int | None = None,
    ) -> int:
        keep = max(30, min(5000, int(limit or self.get_ui_app_settings().get("history_limit") or 240)))
        removed = 0
        with self._connect() as conn:
            if hunt_type and instance_id is not None:
                groups = [{"hunt_type": str(hunt_type), "instance_id": int(instance_id)}]
            else:
                groups = conn.execute(
                    """
                    SELECT hunt_type, instance_id
                    FROM search_action
                    GROUP BY hunt_type, instance_id
                    """
                ).fetchall()
            for row in groups:
                cur = conn.execute(
                    """
                    DELETE FROM search_action
                    WHERE hunt_type = ?
                      AND instance_id = ?
                      AND id NOT IN (
                        SELECT id
                        FROM search_action
                        WHERE hunt_type = ?
                          AND instance_id = ?
                        ORDER BY id DESC
                        LIMIT ?
                      )
                    """,
                    (
                        row["hunt_type"],
                        int(row["instance_id"]),
                        row["hunt_type"],
                        int(row["instance_id"]),
                        keep,
                    ),
                )
                removed += max(0, int(cur.rowcount or 0))
        return removed

    def item_on_cooldown(self, hunt_type: str, instance_id: int, item_key: str, retry_hours: int) -> bool:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT last_action_at FROM item_action WHERE hunt_type = ? AND instance_id = ? AND item_key = ?",
                (hunt_type, instance_id, item_key),
            ).fetchone()
        if row is None:
            return False
        try:
            last = datetime.fromisoformat(row["last_action_at"])
        except ValueError:
            return False
        return datetime.now(timezone.utc) < (last + timedelta(hours=retry_hours))

    def mark_item_action(self, hunt_type: str, instance_id: int, item_key: str, guid: str, title: str) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO item_action(hunt_type, instance_id, item_key, last_action_at, last_guid, title)
                VALUES(?, ?, ?, ?, ?, ?)
                ON CONFLICT(hunt_type, instance_id, item_key) DO UPDATE SET
                    last_action_at=excluded.last_action_at,
                    last_guid=excluded.last_guid,
                    title=excluded.title
                """,
                (hunt_type, instance_id, item_key, _utc_now(), guid, title),
            )

    def get_next_sync_time(self, hunt_type: str, instance_id: int) -> str | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT next_sync_time FROM sync_status WHERE hunt_type = ? AND instance_id = ?",
                (hunt_type, instance_id),
            ).fetchone()
        return str(row["next_sync_time"]) if row and row["next_sync_time"] else None

    def upsert_sync_status(self, hunt_type: str, instance_id: int, last_sync_time: str, next_sync_time: str) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO sync_status(hunt_type, instance_id, last_sync_time, next_sync_time)
                VALUES(?, ?, ?, ?)
                ON CONFLICT(hunt_type, instance_id) DO UPDATE SET
                    last_sync_time=excluded.last_sync_time,
                    next_sync_time=excluded.next_sync_time
                """,
                (hunt_type, instance_id, last_sync_time, next_sync_time),
            )

    def set_next_sync_time(self, hunt_type: str, instance_id: int, next_sync_time: str) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO sync_status(hunt_type, instance_id, next_sync_time)
                VALUES(?, ?, ?)
                ON CONFLICT(hunt_type, instance_id) DO UPDATE SET
                    next_sync_time=excluded.next_sync_time
                """,
                (hunt_type, instance_id, next_sync_time),
            )

    def record_search_event(self, hunt_type: str, instance_id: int) -> None:
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO search_event(hunt_type, instance_id, occurred_at) VALUES(?, ?, ?)",
                (hunt_type, instance_id, _utc_now()),
            )

    def record_search_events(self, hunt_type: str, instance_id: int, count: int) -> None:
        count = max(0, int(count))
        if count <= 0:
            return
        now = _utc_now()
        with self._connect() as conn:
            conn.executemany(
                "INSERT INTO search_event(hunt_type, instance_id, occurred_at) VALUES(?, ?, ?)",
                [(hunt_type, instance_id, now) for _ in range(count)],
            )

    def record_search_action(
        self,
        hunt_type: str,
        instance_id: int,
        instance_name: str,
        item_key: str,
        action_kind: str,
        title: str,
        item_url: str = "",
        cover_url: str = "",
    ) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO search_action(
                    hunt_type, instance_id, instance_name, item_key, action_kind,
                    item_url, cover_url, media_checked_at, title, occurred_at
                )
                VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(hunt_type),
                    int(instance_id),
                    str(instance_name or ""),
                    str(item_key or ""),
                    str(action_kind or "").strip(),
                    str(item_url or "").strip(),
                    str(cover_url or "").strip(),
                    _utc_now() if (str(item_url or "").strip() or str(cover_url or "").strip()) else "",
                    str(title or ""),
                    _utc_now(),
                ),
            )
        self.prune_search_action_history(hunt_type=hunt_type, instance_id=instance_id)

    def set_search_action_media(
        self,
        hunt_type: str,
        instance_id: int,
        item_key: str,
        item_url: str = "",
        cover_url: str = "",
    ) -> None:
        if not str(item_key or "").strip():
            return
        item_url_value = str(item_url or "").strip()
        cover_url_value = str(cover_url or "").strip()
        if not item_url_value and not cover_url_value:
            return
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE search_action
                SET
                    item_url = CASE WHEN ? != '' THEN ? ELSE COALESCE(item_url, '') END,
                    cover_url = CASE WHEN ? != '' THEN ? ELSE COALESCE(cover_url, '') END,
                    media_checked_at = ?
                WHERE hunt_type = ? AND instance_id = ? AND item_key = ?
                """,
                (
                    item_url_value,
                    item_url_value,
                    cover_url_value,
                    cover_url_value,
                    _utc_now(),
                    str(hunt_type),
                    int(instance_id),
                    str(item_key),
                ),
            )

    def mark_search_action_media_checked(self, hunt_type: str, instance_id: int, item_key: str) -> None:
        if not str(item_key or "").strip():
            return
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE search_action
                SET media_checked_at = ?
                WHERE hunt_type = ? AND instance_id = ? AND item_key = ?
                """,
                (_utc_now(), str(hunt_type), int(instance_id), str(item_key)),
            )

    def get_search_actions_needing_media_backfill(
        self,
        *,
        limit: int = 50,
        retry_before_iso: str = "",
    ) -> list[dict[str, Any]]:
        retry_before = str(retry_before_iso or "").strip()
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT
                    id, hunt_type, instance_id, instance_name, item_key, action_kind,
                    item_url, cover_url, media_checked_at, title, occurred_at
                FROM search_action
                WHERE COALESCE(item_key, '') != ''
                  AND (
                    COALESCE(media_checked_at, '') = ''
                    OR (? != '' AND media_checked_at < ?)
                  )
                  AND (
                    COALESCE(item_url, '') = ''
                    OR COALESCE(cover_url, '') = ''
                    OR cover_url LIKE 'http://%'
                    OR cover_url LIKE 'https://%'
                  )
                ORDER BY id DESC
                LIMIT ?
                """,
                (retry_before, retry_before, max(1, int(limit))),
            ).fetchall()
        return [
            {
                "id": int(r["id"]),
                "app_type": r["hunt_type"],
                "instance_id": int(r["instance_id"]),
                "instance_name": r["instance_name"],
                "item_key": r["item_key"],
                "action_kind": r["action_kind"],
                "item_url": r["item_url"] or "",
                "cover_url": r["cover_url"] or "",
                "media_checked_at": r["media_checked_at"] or "",
                "title": r["title"],
                "occurred_at": r["occurred_at"],
            }
            for r in rows
        ]

    def get_recent_search_actions(self, hunt_type: str, instance_id: int, limit: int = 50) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT
                    id, hunt_type, instance_id, instance_name, item_key, action_kind, item_url, cover_url, title, occurred_at
                FROM search_action
                WHERE hunt_type = ? AND instance_id = ?
                ORDER BY id DESC
                LIMIT ?
                """,
                (str(hunt_type), int(instance_id), max(1, int(limit))),
            ).fetchall()
        return [
            {
                "id": int(r["id"]),
                "app_type": r["hunt_type"],
                "instance_id": int(r["instance_id"]),
                "instance_name": r["instance_name"],
                "item_key": r["item_key"],
                "action_kind": r["action_kind"],
                "item_url": r["item_url"] or "",
                "cover_url": r["cover_url"] or "",
                "title": r["title"],
                "occurred_at": r["occurred_at"],
            }
            for r in rows
        ]

    def get_recent_search_actions_global(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT
                    sa.id,
                    sa.hunt_type,
                    sa.instance_id,
                    COALESCE(NULLIF(ui.instance_name, ''), NULLIF(sa.instance_name, ''), '') AS instance_name,
                    sa.item_key,
                    sa.action_kind,
                    sa.item_url,
                    sa.cover_url,
                    sa.title,
                    sa.occurred_at
                FROM search_action sa
                LEFT JOIN ui_instance_settings ui
                  ON ui.app_type = sa.hunt_type AND ui.instance_id = sa.instance_id
                ORDER BY id DESC
                LIMIT ?
                """,
                (max(1, int(limit)),),
            ).fetchall()
        return [
            {
                "id": int(r["id"]),
                "app_type": r["hunt_type"],
                "instance_id": int(r["instance_id"]),
                "instance_name": r["instance_name"],
                "item_key": r["item_key"],
                "action_kind": r["action_kind"],
                "item_url": r["item_url"] or "",
                "cover_url": r["cover_url"] or "",
                "title": r["title"],
                "occurred_at": r["occurred_at"],
            }
            for r in rows
        ]

    def count_search_events_since(self, hunt_type: str, instance_id: int, since_iso: str) -> int:
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT COUNT(*) AS c
                FROM search_event
                WHERE hunt_type = ? AND instance_id = ? AND occurred_at >= ?
                """,
                (hunt_type, instance_id, since_iso),
            ).fetchone()
        return int(row["c"] or 0) if row else 0

    def count_search_actions_for_item(self, hunt_type: str, instance_id: int, item_key: str) -> int:
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT COUNT(*) AS c
                FROM search_action
                WHERE hunt_type = ? AND instance_id = ? AND item_key = ?
                """,
                (str(hunt_type), int(instance_id), str(item_key)),
            ).fetchone()
        return int(row["c"] or 0) if row else 0

    def get_referenced_cover_urls(self) -> set[str]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT DISTINCT cover_url
                FROM search_action
                WHERE cover_url IS NOT NULL AND cover_url != ''
                """
            ).fetchall()
        return {str(row["cover_url"] or "").strip() for row in rows if str(row["cover_url"] or "").strip()}

    def clear_local_search_action_cover_urls(self) -> int:
        with self._connect() as conn:
            cur = conn.execute(
                """
                UPDATE search_action
                SET cover_url = '', media_checked_at = ''
                WHERE cover_url LIKE '/media_cache/%'
                """
            )
            return int(cur.rowcount or 0)

    def set_scheduler_heartbeat(self) -> None:
        now = _utc_now()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO scheduler_heartbeat(id, updated_at)
                VALUES(1, ?)
                ON CONFLICT(id) DO UPDATE SET
                    updated_at=excluded.updated_at
                """,
                (now,),
            )

    def get_scheduler_heartbeat(self) -> str | None:
        with self._connect() as conn:
            row = conn.execute("SELECT updated_at FROM scheduler_heartbeat WHERE id = 1").fetchone()
        if not row:
            return None
        updated_at = row["updated_at"]
        return str(updated_at) if updated_at else None

    def start_run(self) -> int:
        with self._connect() as conn:
            cur = conn.execute(
                "INSERT INTO cycle_run(started_at, status) VALUES(?, ?)",
                (_utc_now(), "running"),
            )
            return int(cur.lastrowid)

    def finish_run(self, run_id: int, status: str, stats: dict[str, Any]) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE cycle_run
                SET finished_at = ?, status = ?, stats_json = ?
                WHERE id = ?
                """,
                (_utc_now(), status, json.dumps(stats), run_id),
            )

    def get_recent_runs(self, limit: int = 20) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT id, started_at, finished_at, status, stats_json
                FROM cycle_run
                ORDER BY id DESC
                LIMIT ?
                """,
                (max(1, int(limit)),),
            ).fetchall()
        out: list[dict[str, Any]] = []
        for row in rows:
            stats = {}
            try:
                stats = json.loads(row["stats_json"] or "{}")
            except (TypeError, ValueError):
                stats = {}
            out.append(
                {
                    "id": int(row["id"]),
                    "started_at": row["started_at"],
                    "finished_at": row["finished_at"],
                    "status": row["status"],
                    "stats": stats,
                }
            )
        return out

    def record_instance_run(
        self,
        cycle_run_id: int,
        hunt_type: str,
        instance_id: int,
        instance_name: str,
        started_at: str,
        finished_at: str,
        status: str,
        stats: dict[str, Any],
    ) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO instance_run(
                    cycle_run_id, hunt_type, instance_id, instance_name,
                    started_at, finished_at, status, stats_json
                )
                VALUES(?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    int(cycle_run_id),
                    str(hunt_type),
                    int(instance_id),
                    str(instance_name or ""),
                    str(started_at),
                    str(finished_at),
                    str(status),
                    json.dumps(stats or {}),
                ),
            )

    def get_recent_instance_runs(self, hunt_type: str, instance_id: int, limit: int = 20) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT id, cycle_run_id, hunt_type, instance_id, instance_name, started_at, finished_at, status, stats_json
                FROM instance_run
                WHERE hunt_type = ? AND instance_id = ?
                ORDER BY id DESC
                LIMIT ?
                """,
                (str(hunt_type), int(instance_id), max(1, int(limit))),
            ).fetchall()
        out: list[dict[str, Any]] = []
        for row in rows:
            stats = {}
            try:
                stats = json.loads(row["stats_json"] or "{}")
            except (TypeError, ValueError):
                stats = {}
            out.append(
                {
                    "id": int(row["id"]),
                    "cycle_run_id": int(row["cycle_run_id"]),
                    "app_type": row["hunt_type"],
                    "instance_id": int(row["instance_id"]),
                    "instance_name": row["instance_name"],
                    "started_at": row["started_at"],
                    "finished_at": row["finished_at"],
                    "status": row["status"],
                    "stats": stats,
                }
            )
        return out

    def get_last_instance_run(self, hunt_type: str, instance_id: int) -> dict[str, Any] | None:
        rows = self.get_recent_instance_runs(hunt_type, instance_id, limit=1)
        return rows[0] if rows else None

    def get_sync_statuses(self) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT hunt_type, instance_id, last_sync_time, next_sync_time
                FROM sync_status
                ORDER BY hunt_type, instance_id
                """
            ).fetchall()
        return [
            {
                "app_type": row["hunt_type"],
                "instance_id": int(row["instance_id"]),
                "last_sync_time": row["last_sync_time"],
                "next_sync_time": row["next_sync_time"],
            }
            for row in rows
        ]
