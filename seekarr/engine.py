import logging
import random
import re
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Callable
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .arr import (
    ArrClient,
)
from .config import ArrConfig, ArrSyncInstanceConfig, RuntimeConfig
from .item_meta import cache_cover_image, prune_media_cache, resolve_movie_item_meta, resolve_series_item_meta
from .state import StateStore

RECENT_PRIORITY_WINDOW_DAYS = 2
RECENT_RETRY_HOURS = 6
SONARR_SEASON_PACK_ATTEMPT_FALLBACK = 3
SMART_SEASON_MONITOR_TIMEOUT_SECONDS = 120
SMART_SEASON_MONITOR_POLL_SECONDS = 5
SMART_SEASON_MONITOR_SETTLE_SECONDS = 10
SMART_SEASON_EPISODE_EXPLOSION_THRESHOLD = 3
SONARR_SMART_MIN_SECONDS_BETWEEN_ACTIONS = 5
SONARR_SMART_MAX_SECONDS_BETWEEN_ACTIONS = 20
_FIXED_OFFSET_TZ_RE = re.compile(r"^([+-])(\d{2}):(\d{2})$")


def _parse_arr_datetime_utc(value: Any) -> datetime | None:
    """Parse Arr date strings into a timezone-aware UTC datetime (best effort)."""
    if value is None:
        return None
    s = str(value).strip()
    if not s:
        return None
    # Common: "2026-02-24T01:23:45Z"
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    # Common: "2026-02-24" (date-only)
    if len(s) == 10 and s.count("-") == 2:
        try:
            dt = datetime.fromisoformat(s + "T00:00:00+00:00")
            return dt.astimezone(timezone.utc)
        except ValueError:
            return None
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _episode_order_key(item: Any) -> tuple[int, int, float, int]:
    season = int(getattr(item, "season_number", 0) or 0)
    episode = int(getattr(item, "episode_number", 0) or 0)
    dt = _parse_arr_datetime_utc(getattr(item, "air_date_utc", None))
    return (
        season,
        episode if episode > 0 else 99999,
        dt.timestamp() if dt else 0.0,
        int(getattr(item, "episode_id", 0) or 0),
    )


def _sonarr_smart_pace_seconds(missing_cap: int, triggered_missing: int) -> int:
    cap = max(1, int(missing_cap or 0))
    remaining = max(0, cap - int(triggered_missing or 0))
    if remaining <= 1:
        return SONARR_SMART_MIN_SECONDS_BETWEEN_ACTIONS
    if cap <= 1:
        return SONARR_SMART_MIN_SECONDS_BETWEEN_ACTIONS
    span = SONARR_SMART_MAX_SECONDS_BETWEEN_ACTIONS - SONARR_SMART_MIN_SECONDS_BETWEEN_ACTIONS
    ratio = float(remaining - 1) / float(cap - 1)
    return int(round(SONARR_SMART_MIN_SECONDS_BETWEEN_ACTIONS + (span * ratio)))


def _prioritize_cold_start_seasons(
    grouped: list[tuple[tuple[int, int], list[Any]]],
    cold_start_series_ids: set[int],
) -> list[tuple[tuple[int, int], list[Any]]]:
    if not grouped or not cold_start_series_ids:
        return grouped

    by_series: dict[int, list[tuple[tuple[int, int], list[Any]]]] = {}
    for entry in grouped:
        sid = int(entry[0][0])
        if sid in cold_start_series_ids:
            by_series.setdefault(sid, []).append(entry)

    for sid, entries in by_series.items():
        entries.sort(key=lambda x: int(x[0][1]))
        by_series[sid] = entries

    used: dict[int, int] = {}
    out: list[tuple[tuple[int, int], list[Any]]] = []
    for entry in grouped:
        sid = int(entry[0][0])
        if sid not in cold_start_series_ids:
            out.append(entry)
            continue
        entries = by_series.get(sid) or []
        idx = int(used.get(sid, 0))
        if idx >= len(entries):
            continue
        out.append(entries[idx])
        used[sid] = idx + 1
    return out


def _parse_hhmm(value: str) -> tuple[int, int] | None:
    s = (value or "").strip()
    if not s:
        return None
    parts = s.split(":")
    if len(parts) != 2:
        return None
    try:
        hh = int(parts[0])
        mm = int(parts[1])
    except ValueError:
        return None
    if not (0 <= hh <= 23 and 0 <= mm <= 59):
        return None
    return hh, mm


def _quiet_hours_end_utc(
    now_utc: datetime, start_hhmm: str, end_hhmm: str, quiet_timezone: str = ""
) -> datetime | None:
    """
    If now is within quiet hours (in local timezone), return the end datetime in UTC.
    Quiet hours are inclusive of the start instant and exclusive of the end instant.
    Supports windows that wrap midnight (e.g. 23:00 -> 06:00).
    """
    st = _parse_hhmm(start_hhmm)
    et = _parse_hhmm(end_hhmm)
    if not st or not et:
        return None

    tz_name = (quiet_timezone or "").strip()
    local_tz = now_utc.astimezone().tzinfo or timezone.utc
    if tz_name.upper() in ("UTC", "Z"):
        local_tz = timezone.utc
    elif tz_name:
        m = _FIXED_OFFSET_TZ_RE.match(tz_name)
        if m:
            sign = -1 if m.group(1) == "-" else 1
            hh = int(m.group(2))
            mm = int(m.group(3))
            if 0 <= hh <= 23 and 0 <= mm <= 59:
                local_tz = timezone(sign * timedelta(hours=hh, minutes=mm), name=tz_name)
        try:
            local_tz = ZoneInfo(tz_name)
        except ZoneInfoNotFoundError:
            pass
    local_now = now_utc.astimezone(local_tz)
    start_local_today = local_now.replace(hour=st[0], minute=st[1], second=0, microsecond=0)
    end_local_today = local_now.replace(hour=et[0], minute=et[1], second=0, microsecond=0)

    if start_local_today < end_local_today:
        in_window = start_local_today <= local_now < end_local_today
        end_local = end_local_today
    else:
        if local_now >= start_local_today:
            end_local = end_local_today + timedelta(days=1)
            in_window = True
        elif local_now < end_local_today:
            end_local = end_local_today
            in_window = True
        else:
            in_window = False
            end_local = end_local_today

    if not in_window:
        return None
    return end_local.astimezone(timezone.utc)


def _instance_sleep_window_enabled(instance: ArrSyncInstanceConfig) -> bool:
    value = getattr(instance, "quiet_hours_enabled", None)
    return True if value is None else bool(value)


@dataclass
class CycleStats:
    instances_due: int = 0
    instances_processed: int = 0
    wanted_total: int = 0
    actions_triggered: int = 0
    actions_skipped_cooldown: int = 0
    actions_skipped_rate_limit: int = 0
    actions_skipped_not_released: int = 0
    cleanup_candidates: int = 0
    cleanup_actions_triggered: int = 0
    cleanup_actions_dry_run: int = 0
    smart_season_searches_braked: int = 0

    def as_dict(self) -> dict[str, int]:
        return {
            "instances_due": self.instances_due,
            "instances_processed": self.instances_processed,
            "wanted_total": self.wanted_total,
            "actions_triggered": self.actions_triggered,
            "actions_skipped_cooldown": self.actions_skipped_cooldown,
            "actions_skipped_rate_limit": self.actions_skipped_rate_limit,
            "actions_skipped_not_released": self.actions_skipped_not_released,
            "cleanup_candidates": self.cleanup_candidates,
            "cleanup_actions_triggered": self.cleanup_actions_triggered,
            "cleanup_actions_dry_run": self.cleanup_actions_dry_run,
            "smart_season_searches_braked": self.smart_season_searches_braked,
        }


@dataclass
class SmartSeasonWatch:
    series_id: int
    season_number: int
    title: str
    expected_episode_ids: set[int] = field(default_factory=set)
    matched_identities: set[str] = field(default_factory=set)
    matched_episode_ids: set[int] = field(default_factory=set)
    matched_episode_titles: dict[int, str] = field(default_factory=dict)
    matched_protocols: set[str] = field(default_factory=set)
    first_match_event: threading.Event = field(default_factory=threading.Event)
    last_match_at: float = 0.0


@dataclass
class SmartSeasonMonitorState:
    brake_event: threading.Event
    completed_event: threading.Event
    lock: threading.Lock
    stop_event: threading.Event = field(default_factory=threading.Event)
    baseline_queue_ids: set[str] = field(default_factory=set)
    watched_seasons: dict[tuple[int, int], SmartSeasonWatch] = field(default_factory=dict)
    detected_episode_grabs: int = 0
    deadline_at: float = 0.0

    def add_episode_grabs(self, count: int) -> None:
        with self.lock:
            self.detected_episode_grabs += max(0, int(count))
            self.brake_event.set()

    def add_season_watch(
        self,
        *,
        series_id: int,
        season_number: int,
        title: str,
        expected_episode_ids: set[int] | None,
    ) -> None:
        expected_ids = {int(e) for e in (expected_episode_ids or set()) if int(e) > 0}
        key = (int(series_id), int(season_number))
        with self.lock:
            self.deadline_at = max(self.deadline_at, time.monotonic() + SMART_SEASON_MONITOR_TIMEOUT_SECONDS)
            self.watched_seasons.setdefault(
                key,
                SmartSeasonWatch(
                    series_id=int(series_id),
                    season_number=int(season_number),
                    title=title,
                    expected_episode_ids=expected_ids,
                ),
            )

    def snapshot_episode_grabs(self) -> int:
        with self.lock:
            return int(self.detected_episode_grabs)

    def wait_for_season_ready(self, series_id: int, season_number: int, timeout_seconds: float) -> bool:
        key = (int(series_id), int(season_number))
        with self.lock:
            watch = self.watched_seasons.get(key)
        if watch is None:
            return False
        deadline = time.monotonic() + max(0.0, float(timeout_seconds))
        if not watch.first_match_event.wait(max(0.0, deadline - time.monotonic())):
            return False
        while time.monotonic() < deadline:
            if self.brake_event.is_set() or self.stop_event.is_set():
                return True
            with self.lock:
                last_match_at = float(watch.last_match_at or 0.0)
                protocols = {p for p in watch.matched_protocols if p}
                physical_download_count = len(watch.matched_identities)
            if protocols == {"torrent"} and physical_download_count <= 1:
                return True
            if last_match_at > 0 and (time.monotonic() - last_match_at) >= SMART_SEASON_MONITOR_SETTLE_SECONDS:
                return True
            time.sleep(0.1)
        return True

    def season_seen_queue_result(self, series_id: int, season_number: int) -> bool:
        key = (int(series_id), int(season_number))
        with self.lock:
            watch = self.watched_seasons.get(key)
            return bool(watch and watch.first_match_event.is_set())

    def season_is_ready(self, series_id: int, season_number: int) -> bool:
        key = (int(series_id), int(season_number))
        with self.lock:
            watch = self.watched_seasons.get(key)
            if watch is None or not watch.first_match_event.is_set():
                return False
            protocols = {p for p in watch.matched_protocols if p}
            physical_download_count = len(watch.matched_identities)
            last_match_at = float(watch.last_match_at or 0.0)
        if physical_download_count >= SMART_SEASON_EPISODE_EXPLOSION_THRESHOLD:
            return False
        if protocols == {"torrent"} and physical_download_count <= 1:
            return True
        return last_match_at > 0 and (time.monotonic() - last_match_at) >= SMART_SEASON_MONITOR_SETTLE_SECONDS

    def season_is_torrent_pack(self, series_id: int, season_number: int) -> bool:
        key = (int(series_id), int(season_number))
        with self.lock:
            watch = self.watched_seasons.get(key)
            if watch is None or not watch.first_match_event.is_set():
                return False
            protocols = {p for p in watch.matched_protocols if p}
            physical_download_count = len(watch.matched_identities)
        return protocols == {"torrent"} and physical_download_count <= 1

    def all_watched_seasons_are_torrent_packs(self) -> bool:
        with self.lock:
            watches = list(self.watched_seasons.values())
            if not watches:
                return True
            for watch in watches:
                if not watch.first_match_event.is_set():
                    return False
                protocols = {p for p in watch.matched_protocols if p}
                if protocols != {"torrent"} or len(watch.matched_identities) > 1:
                    return False
            return True

    def has_burst_candidate(self) -> bool:
        with self.lock:
            return any(
                len(watch.matched_identities) >= SMART_SEASON_EPISODE_EXPLOSION_THRESHOLD
                for watch in self.watched_seasons.values()
            )

    def wait_for_completion(self, timeout_seconds: float) -> bool:
        return self.completed_event.wait(max(0.0, float(timeout_seconds)))


class Engine:
    def __init__(self, config: RuntimeConfig, logger: logging.Logger) -> None:
        self.config = config
        self.logger = logger
        self.store = StateStore(config.app.db_path)
        # Shared pacing across instances (Radarr + Sonarr). External schedulers already
        # serialize runs with a global lock, but this ensures actions can't bunch up
        # when due instances run back-to-back.
        self._pacer_lock = threading.Lock()
        self._last_action_at = 0.0  # time.monotonic()

    def _wait_pace(self, seconds: int) -> None:
        if int(seconds) <= 0:
            return
        with self._pacer_lock:
            now = time.monotonic()
            wait = (self._last_action_at + float(seconds)) - now
            if wait > 0:
                time.sleep(wait)

    def _mark_action(self) -> None:
        with self._pacer_lock:
            self._last_action_at = time.monotonic()

    def _emit_run_progress(
        self,
        progress_cb: Callable[[dict[str, Any]], None] | None,
        *,
        app_type: str,
        instance: ArrSyncInstanceConfig,
        phase: str,
        message: str,
        title: str = "",
        current: int | None = None,
        total: int | None = None,
    ) -> None:
        if not progress_cb:
            return
        evt: dict[str, Any] = {
            "type": "run_progress",
            "app_type": app_type,
            "instance_id": instance.instance_id,
            "instance_name": instance.instance_name,
            "phase": phase,
            "message": message,
        }
        if title:
            evt["title"] = title
        if current is not None:
            evt["current"] = int(current)
        if total is not None:
            evt["total"] = int(total)
        progress_cb(evt)

    def _queue_item_title(self, row: dict[str, Any]) -> str:
        title = str(row.get("title") or "").strip()
        if title:
            return title
        movie = row.get("movie") if isinstance(row.get("movie"), dict) else {}
        if movie.get("title"):
            return str(movie.get("title") or "").strip()
        series = row.get("series") if isinstance(row.get("series"), dict) else {}
        episode = row.get("episode") if isinstance(row.get("episode"), dict) else {}
        series_title = str(series.get("title") or row.get("seriesTitle") or "").strip()
        if series_title:
            season = int(row.get("seasonNumber") or episode.get("seasonNumber") or 0)
            episode_num = int(row.get("episodeNumber") or episode.get("episodeNumber") or 0)
            if season or episode_num:
                return f"{series_title} S{season:02d}E{episode_num:02d}"
            return series_title
        return "Unknown download"

    def _queue_item_key(self, app_type: str, row: dict[str, Any]) -> str:
        queue_id = int(row.get("id") or 0)
        if app_type == "radarr":
            movie_id = int(row.get("movieId") or 0)
            movie = row.get("movie") if isinstance(row.get("movie"), dict) else {}
            movie_id = movie_id or int(movie.get("id") or 0)
            return f"movie:{movie_id}" if movie_id > 0 else f"queue:{queue_id}"
        episode_id = int(row.get("episodeId") or 0)
        episode = row.get("episode") if isinstance(row.get("episode"), dict) else {}
        episode_id = episode_id or int(episode.get("id") or 0)
        return f"episode:{episode_id}" if episode_id > 0 else f"queue:{queue_id}"

    def _queue_item_has_issue(self, row: dict[str, Any]) -> bool:
        status = str(row.get("status") or "").strip().lower()
        tracked = str(row.get("trackedDownloadStatus") or "").strip().lower()
        state = str(row.get("trackedDownloadState") or "").strip().lower()
        if status in {"warning", "error", "failed", "delaydownloadclient"}:
            return True
        if tracked in {"warning", "error"}:
            return True
        if state in {"failed", "importblocked"}:
            return True
        messages = row.get("statusMessages")
        return isinstance(messages, list) and len(messages) > 0

    def _queue_item_is_old_enough(self, row: dict[str, Any], threshold_hours: int) -> bool:
        added = _parse_arr_datetime_utc(row.get("added"))
        if not added:
            return False
        age = datetime.now(timezone.utc) - added
        return age >= timedelta(hours=max(1, int(threshold_hours)))

    def _queue_item_is_stalled_active(self, row: dict[str, Any]) -> bool:
        status = str(row.get("status") or "").strip().lower()
        if status not in {"downloading", "queued", "downloadclientunavailable", "delaydownloadclient"}:
            return False
        timeleft = str(row.get("timeleft") or "").strip().lower()
        estimated = str(row.get("estimatedCompletionTime") or "").strip()
        progress = row.get("progress")
        try:
            progress_value = float(progress)
        except (TypeError, ValueError):
            progress_value = None
        return (
            (not timeleft or timeleft in {"unknown", "00:00:00"})
            and not estimated
            and (progress_value is None or progress_value < 100)
        )

    def _queue_row_identity(self, row: dict[str, Any]) -> str:
        download_id = str(row.get("downloadId") or row.get("downloadId".lower()) or "").strip()
        if download_id:
            return f"download:{download_id}"
        queue_id = str(row.get("id") or "").strip()
        if queue_id:
            return f"id:{queue_id}"
        title = str(row.get("title") or "").strip().lower()
        return f"title:{title}" if title else ""

    def _queue_row_sonarr_episode_id(self, row: dict[str, Any]) -> int:
        episode_id = int(row.get("episodeId") or 0)
        if episode_id > 0:
            return episode_id
        episode = row.get("episode") if isinstance(row.get("episode"), dict) else {}
        return int(episode.get("id") or 0)

    def _queue_row_protocol(self, row: dict[str, Any]) -> str:
        return str(row.get("protocol") or "").strip().lower()

    def _queue_row_matches_sonarr_season(self, row: dict[str, Any], series_id: int, season_number: int) -> bool:
        row_series_id = int(row.get("seriesId") or 0)
        series = row.get("series") if isinstance(row.get("series"), dict) else {}
        row_series_id = row_series_id or int(series.get("id") or 0)
        if row_series_id != int(series_id):
            return False
        row_season = int(row.get("seasonNumber") or 0)
        episode = row.get("episode") if isinstance(row.get("episode"), dict) else {}
        row_season = row_season or int(episode.get("seasonNumber") or 0)
        return row_season == int(season_number)

    def _command_is_finished(self, row: dict[str, Any]) -> bool:
        status = str(row.get("status") or "").strip().lower()
        result = str(row.get("result") or "").strip().lower()
        if status in {"completed", "failed", "aborted", "cancelled", "canceled"}:
            return True
        if result in {"successful", "success", "failed", "aborted", "cancelled", "canceled"}:
            return True
        return bool(row.get("ended"))

    def _wait_for_smart_season_queue_or_command(
        self,
        *,
        client: ArrClient,
        monitor_state: SmartSeasonMonitorState,
        series_id: int,
        season_number: int,
        command_id: int | None,
        timeout_seconds: float,
    ) -> str:
        deadline = time.monotonic() + max(0.0, float(timeout_seconds))
        while time.monotonic() < deadline:
            if monitor_state.brake_event.is_set():
                monitor_state.wait_for_completion(max(0.0, deadline - time.monotonic()))
                return "stop"
            if monitor_state.season_is_ready(series_id, season_number):
                return "ready"
            if command_id is not None:
                row = client.fetch_command(command_id)
                if row and self._command_is_finished(row):
                    return "ready" if monitor_state.season_is_ready(series_id, season_number) else "no_result"
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            monitor_state.brake_event.wait(min(1.0, remaining))
        seen_queue_result = monitor_state.season_seen_queue_result(series_id, season_number)
        if seen_queue_result and not monitor_state.season_is_ready(series_id, season_number):
            monitor_state.wait_for_completion(SMART_SEASON_MONITOR_SETTLE_SECONDS + SMART_SEASON_MONITOR_POLL_SECONDS)
        if monitor_state.brake_event.is_set() or monitor_state.has_burst_candidate():
            return "stop"
        if monitor_state.season_is_ready(series_id, season_number):
            return "ready"
        return "stop" if seen_queue_result else "no_result"

    def _start_smart_season_queue_monitor(
        self,
        *,
        client: ArrClient,
        instance: ArrSyncInstanceConfig,
        baseline_queue_ids: set[str],
        monitor_state: SmartSeasonMonitorState,
    ) -> None:
        with monitor_state.lock:
            monitor_state.baseline_queue_ids.update({ident for ident in baseline_queue_ids if ident})

        def monitor() -> None:
            try:
                last_match_at = time.monotonic()
                while not monitor_state.stop_event.is_set():
                    with monitor_state.lock:
                        deadline = float(monitor_state.deadline_at or 0.0)
                        has_watches = bool(monitor_state.watched_seasons)
                    if has_watches and deadline > 0 and time.monotonic() >= deadline:
                        break
                    rows = client.fetch_queue()
                    changed = False
                    for row in rows:
                        identity = self._queue_row_identity(row)
                        if not identity:
                            continue
                        with monitor_state.lock:
                            if identity in monitor_state.baseline_queue_ids:
                                continue
                            watches = list(monitor_state.watched_seasons.values())
                        for watch in watches:
                            if not self._queue_row_matches_sonarr_season(row, watch.series_id, watch.season_number):
                                continue
                            episode_id = self._queue_row_sonarr_episode_id(row)
                            protocol = self._queue_row_protocol(row)
                            with monitor_state.lock:
                                if protocol:
                                    watch.matched_protocols.add(protocol)
                                if identity not in watch.matched_identities:
                                    watch.matched_identities.add(identity)
                                    watch.first_match_event.set()
                                    watch.last_match_at = time.monotonic()
                                    changed = True
                                if episode_id > 0 and episode_id not in watch.matched_episode_ids:
                                    watch.matched_episode_ids.add(episode_id)
                                    watch.matched_episode_titles[episode_id] = self._queue_item_title(row)
                                    watch.first_match_event.set()
                                    watch.last_match_at = time.monotonic()
                                    changed = True
                                if len(watch.matched_identities) >= SMART_SEASON_EPISODE_EXPLOSION_THRESHOLD:
                                    monitor_state.brake_event.set()
                    if changed:
                        last_match_at = time.monotonic()
                    burst_watch: SmartSeasonWatch | None = None
                    with monitor_state.lock:
                        for watch in monitor_state.watched_seasons.values():
                            physical_download_count = len(watch.matched_identities)
                            if physical_download_count < SMART_SEASON_EPISODE_EXPLOSION_THRESHOLD:
                                continue
                            monitor_state.brake_event.set()
                            last_watch_match_at = float(watch.last_match_at or 0.0)
                            expected_complete = bool(
                                watch.expected_episode_ids
                            ) and watch.expected_episode_ids.issubset(watch.matched_episode_ids)
                            settled = (
                                last_watch_match_at > 0
                                and (time.monotonic() - last_watch_match_at) >= SMART_SEASON_MONITOR_SETTLE_SECONDS
                            )
                            if watch.expected_episode_ids:
                                if not expected_complete:
                                    continue
                            elif not settled:
                                continue
                            burst_watch = watch
                            break
                    if burst_watch is not None:
                        break
                    with monitor_state.lock:
                        deadline = float(monitor_state.deadline_at or 0.0)
                    remaining = deadline - time.monotonic() if deadline > 0 else SMART_SEASON_MONITOR_POLL_SECONDS
                    sleep_for = (
                        SMART_SEASON_MONITOR_POLL_SECONDS
                        if remaining <= 0
                        else min(SMART_SEASON_MONITOR_POLL_SECONDS, remaining)
                    )
                    monitor_state.stop_event.wait(max(0.0, sleep_for))

                with monitor_state.lock:
                    burst_watches = [
                        watch
                        for watch in monitor_state.watched_seasons.values()
                        if len(watch.matched_identities) >= SMART_SEASON_EPISODE_EXPLOSION_THRESHOLD
                    ]
                    if not burst_watches and not monitor_state.stop_event.is_set():
                        stale_after_match = (time.monotonic() - last_match_at) >= SMART_SEASON_MONITOR_SETTLE_SECONDS
                        if stale_after_match:
                            burst_watches = []

                for watch in burst_watches:
                    physical_download_count = len(watch.matched_identities)
                    episode_like_count = (
                        len(watch.matched_episode_ids) if watch.matched_episode_ids else physical_download_count
                    )
                    if physical_download_count < SMART_SEASON_EPISODE_EXPLOSION_THRESHOLD:
                        continue
                    for episode_id in sorted(watch.matched_episode_ids):
                        title_value = (
                            watch.matched_episode_titles.get(episode_id) or f"{watch.title} episode {episode_id}"
                        )
                        self.store.mark_item_action(
                            "sonarr",
                            instance.instance_id,
                            f"episode:{episode_id}",
                            "",
                            title_value,
                        )
                    monitor_state.add_episode_grabs(episode_like_count)
                    self.store.record_search_events(
                        "sonarr",
                        instance.instance_id,
                        max(0, episode_like_count - 1),
                    )
                    self.logger.warning(
                        "Smart Sonarr season search expanded into %s physical download queue items (%s episodes); "
                        "stopping more season searches for this run: %s (%s)",
                        physical_download_count,
                        episode_like_count,
                        watch.title,
                        instance.instance_name,
                    )
                    break
            finally:
                monitor_state.completed_event.set()

        thread = threading.Thread(
            target=monitor,
            name=f"smart-season-monitor-{instance.instance_id}",
            daemon=True,
        )
        thread.start()

    def _cleanup_queue(
        self,
        app_type: str,
        instance: ArrSyncInstanceConfig,
        client: ArrClient,
        stats: CycleStats,
    ) -> None:
        if not bool(getattr(instance, "cleanup_enabled", False)):
            return
        rows = client.fetch_queue()
        if not rows:
            return
        dry_run = bool(getattr(instance, "cleanup_dry_run", False))
        require_issue = bool(getattr(instance, "cleanup_require_issue", True))
        threshold_hours = max(1, int(getattr(instance, "cleanup_stuck_hours", 24) or 24))
        remove_from_client = bool(getattr(instance, "cleanup_remove_from_client", True))
        blocklist = bool(getattr(instance, "cleanup_blocklist", True))
        skip_redownload = bool(getattr(instance, "cleanup_skip_redownload", False))

        for row in rows:
            queue_id = int(row.get("id") or 0)
            if queue_id <= 0:
                continue
            has_issue = self._queue_item_has_issue(row)
            old_enough = self._queue_item_is_old_enough(row, threshold_hours)
            should_clean = (
                (has_issue and old_enough)
                if require_issue
                else (old_enough and (has_issue or self._queue_item_is_stalled_active(row)))
            )
            if not should_clean:
                continue
            stats.cleanup_candidates += 1
            title = self._queue_item_title(row)
            action_kind = "cleanup_dry_run" if dry_run else "cleanup"
            if dry_run:
                stats.cleanup_actions_dry_run += 1
                success = True
            else:
                success = client.remove_queue_item(
                    queue_id,
                    remove_from_client=remove_from_client,
                    blocklist=blocklist,
                    skip_redownload=skip_redownload,
                )
            if not success:
                continue
            if not dry_run:
                stats.cleanup_actions_triggered += 1
            self.store.record_search_action(
                hunt_type=app_type,
                instance_id=instance.instance_id,
                instance_name=instance.instance_name,
                item_key=self._queue_item_key(app_type, row),
                action_kind=action_kind,
                title=title,
            )
            self.logger.info(
                "%s cleanup %s: %s (%s)",
                app_type.capitalize(),
                "dry-run candidate" if dry_run else "removed queue item",
                title,
                instance.instance_name,
            )

    def _resolve_search_action_media(
        self,
        app_type: str,
        client: ArrClient,
        *,
        instance_id: int,
        item_key: str,
        movie_id: int = 0,
        series_id: int = 0,
    ) -> dict[str, str]:
        base_url = str(getattr(client.config, "url", "") or "").strip().rstrip("/")
        api_key = str(getattr(client.config, "api_key", "") or "").strip()
        if not base_url or not api_key:
            return {"cover_url": "", "item_url": ""}
        try:
            if app_type == "radarr" and int(movie_id or 0) > 0:
                meta = resolve_movie_item_meta(
                    base_url=base_url,
                    api_key=api_key,
                    timeout_seconds=max(5, int(client.timeout_seconds or 30)),
                    verify_ssl=bool(client.verify_ssl),
                    movie_id=int(movie_id),
                )
            elif app_type == "sonarr" and int(series_id or 0) > 0:
                meta = resolve_series_item_meta(
                    base_url=base_url,
                    api_key=api_key,
                    timeout_seconds=max(5, int(client.timeout_seconds or 30)),
                    verify_ssl=bool(client.verify_ssl),
                    series_id=int(series_id),
                )
            else:
                return {"cover_url": "", "item_url": ""}
            if bool(getattr(self.config.app, "cache_images", False)) and meta.get("cover_url"):
                meta["cover_url"] = cache_cover_image(
                    self.config.app.db_path,
                    meta.get("cover_url", ""),
                    app_type=app_type,
                    instance_id=int(instance_id),
                    item_key=str(item_key),
                    timeout_seconds=max(5, int(client.timeout_seconds or 30)),
                    verify_ssl=bool(client.verify_ssl),
                    base_url=base_url,
                    api_key=api_key,
                )
            return meta
        except Exception:
            self.logger.debug(
                "Unable to resolve action media for %s (movie_id=%s, series_id=%s)",
                app_type,
                movie_id,
                series_id,
                exc_info=True,
            )
        return {"cover_url": "", "item_url": ""}

    def _prune_media_cache(self) -> None:
        try:
            prune_media_cache(
                self.config.app.db_path,
                self.store.get_referenced_cover_urls(),
                int(getattr(self.config.app, "image_cache_retention_days", 30) or 30),
            )
        except Exception:
            self.logger.debug("Unable to prune media cache", exc_info=True)

    def _is_recent_release(self, app_type: str, release_iso: Any, now: datetime | None = None) -> bool:
        if app_type not in ("radarr", "sonarr"):
            return False
        dt = _parse_arr_datetime_utc(release_iso)
        if not dt:
            return False
        now_utc = now or datetime.now(timezone.utc)
        return (now_utc - timedelta(days=RECENT_PRIORITY_WINDOW_DAYS)) <= dt <= now_utc

    def _find_instance(self, app_type: str, instance_id: int) -> ArrSyncInstanceConfig | None:
        if app_type == "radarr":
            for inst in self.config.radarr_instances:
                if int(inst.instance_id) == int(instance_id):
                    return inst
            return None
        if app_type == "sonarr":
            for inst in self.config.sonarr_instances:
                if int(inst.instance_id) == int(instance_id):
                    return inst
            return None
        return None

    def run_instance(
        self,
        app_type: str,
        instance_id: int,
        force: bool = True,
        progress_cb: Callable[[dict[str, Any]], None] | None = None,
    ) -> CycleStats:
        """
        Run a single instance sync. Used by the Web UI "Force Run" button.
        If force=False, this respects due-time and will no-op when not due.
        """
        inst = self._find_instance(app_type, int(instance_id))
        if not inst:
            raise ValueError(f"Unknown instance: {app_type}:{instance_id}")
        if not inst.enabled or not inst.arr.enabled:
            return CycleStats()
        if (not force) and (not self._is_due(app_type, inst)):
            return CycleStats()

        stats = CycleStats()
        run_id = self.store.start_run()
        try:
            stats.instances_due = 1
            if progress_cb:
                progress_cb({"type": "cycle_started", "force": force, "instances_due": 1})
                progress_cb(
                    {
                        "type": "instance_started",
                        "app_type": app_type,
                        "instance_id": inst.instance_id,
                        "instance_name": inst.instance_name,
                    }
                )
            self._run_instance_sync(run_id, app_type, inst, stats, force=force, progress_cb=progress_cb)
            stats.instances_processed = 1
            self.store.finish_run(run_id, "success", stats.as_dict())
            if progress_cb:
                progress_cb({"type": "cycle_finished", "status": "success", "stats": stats.as_dict()})
            return stats
        except Exception as exc:
            self.store.finish_run(run_id, "error", {"error": str(exc), **stats.as_dict()})
            if progress_cb:
                progress_cb({"type": "cycle_finished", "status": "error", "error": str(exc), "stats": stats.as_dict()})
            raise

    def _is_due(self, app_type: str, instance: ArrSyncInstanceConfig) -> bool:
        if not instance.enabled:
            return False
        next_sync = self.store.get_next_sync_time(app_type, instance.instance_id)
        if not next_sync:
            return True
        try:
            dt = datetime.fromisoformat(next_sync)
        except ValueError:
            return True
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return datetime.now(timezone.utc) >= dt

    def run_cycle(
        self,
        force: bool = False,
        progress_cb: Callable[[dict[str, Any]], None] | None = None,
    ) -> CycleStats:
        stats = CycleStats()
        run_id = self.store.start_run()
        try:
            due_instances: list[tuple[str, ArrSyncInstanceConfig]] = []
            for inst in self.config.radarr_instances:
                if force:
                    if inst.enabled:
                        due_instances.append(("radarr", inst))
                elif self._is_due("radarr", inst):
                    due_instances.append(("radarr", inst))
            for inst in self.config.sonarr_instances:
                if force:
                    if inst.enabled:
                        due_instances.append(("sonarr", inst))
                elif self._is_due("sonarr", inst):
                    due_instances.append(("sonarr", inst))
            stats.instances_due = len(due_instances)
            if progress_cb:
                progress_cb(
                    {
                        "type": "cycle_started",
                        "force": force,
                        "instances_due": stats.instances_due,
                    }
                )

            for app_type, instance in due_instances:
                if progress_cb:
                    progress_cb(
                        {
                            "type": "instance_started",
                            "app_type": app_type,
                            "instance_id": instance.instance_id,
                            "instance_name": instance.instance_name,
                        }
                    )
                self._run_instance_sync(run_id, app_type, instance, stats, force=force, progress_cb=progress_cb)
                stats.instances_processed += 1
                if progress_cb:
                    progress_cb(
                        {
                            "type": "instance_finished",
                            "app_type": app_type,
                            "instance_id": instance.instance_id,
                            "instance_name": instance.instance_name,
                            "actions_triggered": stats.actions_triggered,
                            "actions_skipped_cooldown": stats.actions_skipped_cooldown,
                            "wanted_total": stats.wanted_total,
                        }
                    )

            self.store.finish_run(run_id, "success", stats.as_dict())
            if progress_cb:
                progress_cb({"type": "cycle_finished", "status": "success", "stats": stats.as_dict()})
            return stats
        except Exception as exc:
            self.store.finish_run(run_id, "error", {"error": str(exc), **stats.as_dict()})
            if progress_cb:
                progress_cb({"type": "cycle_finished", "status": "error", "error": str(exc), "stats": stats.as_dict()})
            raise

    def _run_instance_sync(
        self,
        cycle_run_id: int,
        app_type: str,
        instance: ArrSyncInstanceConfig,
        stats: CycleStats,
        force: bool = False,
        progress_cb: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        instance_started_at = datetime.now(timezone.utc).isoformat()
        before_actions = stats.actions_triggered
        before_cooldown = stats.actions_skipped_cooldown
        before_rate = stats.actions_skipped_rate_limit
        before_not_released = stats.actions_skipped_not_released
        interval = max(15, min(60, int(instance.interval_minutes)))
        retry_hours = int(instance.item_retry_hours or self.config.app.item_retry_hours)
        rate_window_minutes = int(instance.rate_window_minutes or self.config.app.rate_window_minutes)
        rate_cap = int(instance.rate_cap or self.config.app.rate_cap_per_instance)
        api_key = self.store.get_arr_api_key(app_type, instance.instance_id) or instance.arr.api_key
        arr_cfg = ArrConfig(enabled=instance.arr.enabled, url=instance.arr.url, api_key=api_key)
        client = ArrClient(
            name=app_type,
            config=arr_cfg,
            timeout_seconds=self.config.app.request_timeout_seconds,
            verify_ssl=self.config.app.verify_ssl,
            logger=self.logger,
        )
        if not instance.arr.enabled:
            self._update_sync_status(app_type, instance, interval)
            return

        wanted_count = 0
        status = "success"
        next_sync_override_iso = None
        try:
            if _instance_sleep_window_enabled(instance):
                quiet_start = str(
                    getattr(instance, "quiet_hours_start", None) or self.config.app.quiet_hours_start or ""
                )
                quiet_end = str(getattr(instance, "quiet_hours_end", None) or self.config.app.quiet_hours_end or "")
                quiet_tz = str(getattr(self.config.app, "quiet_hours_timezone", "") or "")
                quiet_end_utc = _quiet_hours_end_utc(
                    datetime.now(timezone.utc),
                    quiet_start,
                    quiet_end,
                    quiet_timezone=quiet_tz,
                )
                if quiet_end_utc and (not force):
                    self.store.set_next_sync_time(app_type, instance.instance_id, quiet_end_utc.isoformat())
                    status = "quiet_hours"
                    return

            self._emit_run_progress(
                progress_cb,
                app_type=app_type,
                instance=instance,
                phase="cleanup",
                message="Checking download queue cleanup",
            )
            self._cleanup_queue(app_type, instance, client, stats)

            self._emit_run_progress(
                progress_cb,
                app_type=app_type,
                instance=instance,
                phase="wanted_fetch",
                message=f"Fetching wanted {'movies' if app_type == 'radarr' else 'episodes'}",
            )
            wanted = (
                client.fetch_wanted_movies(
                    search_missing=bool(getattr(instance, "search_missing", True)),
                    search_cutoff_unmet=(
                        bool(getattr(instance, "search_cutoff_unmet", True))
                        and str(getattr(instance, "upgrade_scope", "wanted") or "wanted").strip().lower()
                        in ("wanted", "both")
                    ),
                    search_all_monitored=(
                        bool(getattr(instance, "search_cutoff_unmet", True))
                        and str(getattr(instance, "upgrade_scope", "wanted") or "wanted").strip().lower()
                        in ("monitored", "both")
                    ),
                )
                if app_type == "radarr"
                else client.fetch_wanted_episodes(
                    search_missing=bool(getattr(instance, "search_missing", True)),
                    search_cutoff_unmet=(
                        bool(getattr(instance, "search_cutoff_unmet", True))
                        and str(getattr(instance, "upgrade_scope", "wanted") or "wanted").strip().lower()
                        in ("wanted", "both")
                    ),
                    search_all_monitored=(
                        bool(getattr(instance, "search_cutoff_unmet", True))
                        and str(getattr(instance, "upgrade_scope", "wanted") or "wanted").strip().lower()
                        in ("monitored", "both")
                    ),
                )
            )
            # Specials (Season 00) are absolute lowest priority. Only process them when there is
            # nothing else (non-special wanted episodes) to do for this instance.
            if app_type == "sonarr":
                non_special = [w for w in wanted if getattr(w, "season_number", 0) != 0]
                if non_special:
                    wanted = non_special

            self._emit_run_progress(
                progress_cb,
                app_type=app_type,
                instance=instance,
                phase="wanted_filter",
                message=f"Preparing {len(wanted)} wanted {'movies' if app_type == 'radarr' else 'episodes'}",
                total=len(wanted),
            )

            # Priority:
            # 1) missing items first (new content)
            # 2) then Arr-reported upgrade items
            # 3) then optional full-library upgrade scans
            # 4) within each group: newest (closest to release/air date) first
            # Items without a known date are processed last.
            if app_type == "radarr":

                def _date_key(item) -> tuple[int, float]:
                    dt = _parse_arr_datetime_utc(getattr(item, "release_date_utc", None))
                    return (1, dt.timestamp()) if dt else (0, 0.0)
            else:

                def _date_key(item) -> tuple[int, float]:
                    dt = _parse_arr_datetime_utc(getattr(item, "air_date_utc", None))
                    return (1, dt.timestamp()) if dt else (0, 0.0)

            missing_items = [w for w in wanted if str(getattr(w, "wanted_kind", "missing")).lower() == "missing"]
            cutoff_items = [w for w in wanted if str(getattr(w, "wanted_kind", "")).lower() == "cutoff"]
            monitored_upgrade_items = [w for w in wanted if str(getattr(w, "wanted_kind", "")).lower() == "monitored"]
            if app_type == "sonarr":
                self._emit_run_progress(
                    progress_cb,
                    app_type=app_type,
                    instance=instance,
                    phase="queue_check",
                    message="Checking Sonarr queue for existing episode downloads",
                    total=len(wanted),
                )
                queued_episode_ids = client.fetch_queue_episode_ids()
                if queued_episode_ids:
                    before_missing = len(missing_items)
                    before_cutoff = len(cutoff_items)
                    before_monitored = len(monitored_upgrade_items)
                    missing_items = [
                        ep for ep in missing_items if int(getattr(ep, "episode_id", 0) or 0) not in queued_episode_ids
                    ]
                    cutoff_items = [
                        ep for ep in cutoff_items if int(getattr(ep, "episode_id", 0) or 0) not in queued_episode_ids
                    ]
                    monitored_upgrade_items = [
                        ep
                        for ep in monitored_upgrade_items
                        if int(getattr(ep, "episode_id", 0) or 0) not in queued_episode_ids
                    ]
                    skipped_missing = before_missing - len(missing_items)
                    skipped_cutoff = before_cutoff - len(cutoff_items)
                    skipped_monitored = before_monitored - len(monitored_upgrade_items)
                    if (skipped_missing + skipped_cutoff + skipped_monitored) > 0:
                        self.logger.info(
                            "Skipped %s Sonarr wanted episodes already in queue (%s missing, %s upgrades, %s full-library) for %s",
                            skipped_missing + skipped_cutoff + skipped_monitored,
                            skipped_missing,
                            skipped_cutoff,
                            skipped_monitored,
                            instance.instance_name,
                        )
                        if progress_cb:
                            progress_cb(
                                {
                                    "type": "items_skipped_existing_queue",
                                    "app_type": "sonarr",
                                    "instance_id": instance.instance_id,
                                    "instance_name": instance.instance_name,
                                    "queued_total": len(queued_episode_ids),
                                    "skipped_missing": skipped_missing,
                                    "skipped_cutoff": skipped_cutoff,
                                    "skipped_monitored": skipped_monitored,
                                }
                            )
            search_order = str(getattr(instance, "search_order", "newest") or "newest").strip().lower()
            if search_order not in ("smart", "newest", "oldest", "random"):
                search_order = "newest"

            now_utc = datetime.now(timezone.utc)
            radarr_calendar_movie_ids: set[int] = set()
            radarr_calendar_boost_ts: dict[int, float] = {}
            sonarr_calendar_episode_ids: set[int] = set()
            sonarr_calendar_triples: set[tuple[int, int, int]] = set()
            sonarr_calendar_boost_ts: dict[tuple[int, int, int], float] = {}
            if app_type == "radarr" and search_order == "smart":
                self._emit_run_progress(
                    progress_cb,
                    app_type=app_type,
                    instance=instance,
                    phase="smart_order",
                    message="Checking Radarr calendar for smart priority",
                    total=len(wanted),
                )
                try:
                    calendar_rows = client.fetch_calendar(
                        start=(now_utc - timedelta(days=3)).date(),
                        end=(now_utc + timedelta(days=1)).date(),
                    )
                    for row in calendar_rows:
                        movie_id = int(row.get("id") or row.get("movieId") or 0)
                        release_iso = (
                            row.get("digitalRelease")
                            or row.get("physicalRelease")
                            or row.get("inCinemas")
                            or row.get("releaseDate")
                        )
                        release_dt = _parse_arr_datetime_utc(release_iso)
                        # Calendar boost only for already-released content near "now".
                        if not release_dt or release_dt > now_utc:
                            continue
                        if movie_id > 0:
                            radarr_calendar_movie_ids.add(movie_id)
                            radarr_calendar_boost_ts[movie_id] = release_dt.timestamp()
                except Exception:
                    # Best-effort only: smart order still works without calendar.
                    pass
            if app_type == "sonarr" and search_order == "smart":
                self._emit_run_progress(
                    progress_cb,
                    app_type=app_type,
                    instance=instance,
                    phase="smart_order",
                    message="Checking Sonarr calendar for smart priority",
                    total=len(wanted),
                )
                try:
                    calendar_rows = client.fetch_calendar(
                        start=(now_utc - timedelta(days=3)).date(),
                        end=(now_utc + timedelta(days=1)).date(),
                    )
                    for row in calendar_rows:
                        sid = int(row.get("seriesId") or 0)
                        sn = int(row.get("seasonNumber") or 0)
                        en = int(row.get("episodeNumber") or 0)
                        eid = int(row.get("id") or row.get("episodeId") or 0)
                        air_iso = row.get("airDateUtc") or row.get("airDate")
                        air_dt = _parse_arr_datetime_utc(air_iso)
                        # Calendar boost only for already-aired content near "now".
                        if not air_dt or air_dt > now_utc:
                            continue
                        if eid > 0:
                            sonarr_calendar_episode_ids.add(eid)
                        if sid > 0 and en > 0:
                            key = (sid, sn, en)
                            sonarr_calendar_triples.add(key)
                            sonarr_calendar_boost_ts[key] = air_dt.timestamp()
                except Exception:
                    # Best-effort only: smart order still works without calendar.
                    pass

            def _dt(item) -> datetime | None:
                # Needed for "smart" ordering.
                if app_type == "radarr":
                    return _parse_arr_datetime_utc(getattr(item, "release_date_utc", None))
                return _parse_arr_datetime_utc(getattr(item, "air_date_utc", None))

            def _smart_order(items: list[Any]) -> list[Any]:
                """
                Smart ordering:
                - calendar-near already-released items first
                - recent (today/yesterday): newest-first
                - then random for the bulk of remaining dated items
                - then oldest dated items last (oldest-first within the tail)
                - unknown dates absolute last
                """
                recent_cutoff = now_utc - timedelta(days=2)
                calendar_boosted: list[tuple[float, Any]] = []
                candidate_items: list[Any] = []

                for it in items:
                    if app_type == "radarr":
                        movie_id = int(getattr(it, "movie_id", 0) or 0)
                        if movie_id in radarr_calendar_movie_ids:
                            ts = radarr_calendar_boost_ts.get(movie_id)
                            if ts is None:
                                dt = _dt(it)
                                ts = dt.timestamp() if dt else 0.0
                            calendar_boosted.append((ts, it))
                        else:
                            candidate_items.append(it)
                        continue
                    if app_type != "sonarr":
                        candidate_items.append(it)
                        continue
                    episode_id = int(getattr(it, "episode_id", 0) or 0)
                    sid = int(getattr(it, "series_id", 0) or 0)
                    sn = int(getattr(it, "season_number", 0) or 0)
                    en = int(getattr(it, "episode_number", 0) or 0)
                    triple = (sid, sn, en)
                    if episode_id in sonarr_calendar_episode_ids or triple in sonarr_calendar_triples:
                        ts = sonarr_calendar_boost_ts.get(triple)
                        if ts is None:
                            dt = _dt(it)
                            ts = dt.timestamp() if dt else 0.0
                        calendar_boosted.append((ts, it))
                    else:
                        candidate_items.append(it)

                calendar_boosted.sort(key=lambda x: x[0], reverse=True)

                recent: list[tuple[datetime, Any]] = []
                dated_rest: list[tuple[datetime, Any]] = []
                unknown: list[Any] = []
                for it in candidate_items:
                    dt = _dt(it)
                    if not dt:
                        unknown.append(it)
                        continue
                    if dt >= recent_cutoff:
                        recent.append((dt, it))
                    else:
                        dated_rest.append((dt, it))

                recent.sort(key=lambda x: x[0], reverse=True)
                # Identify an "oldest tail" (10% of remaining dated items, at least 1 when non-empty).
                dated_rest.sort(key=lambda x: x[0])  # oldest -> newest
                tail_n = 0
                if dated_rest:
                    tail_n = max(1, int(len(dated_rest) * 0.10))
                oldest_tail = dated_rest[:tail_n]
                middle = dated_rest[tail_n:]
                random.shuffle(middle)

                out: list[Any] = [it for _, it in calendar_boosted]
                out.extend([it for _, it in recent])
                out.extend([it for _, it in middle])
                out.extend([it for _, it in oldest_tail])
                out.extend(unknown)
                return out

            if search_order == "smart":
                missing_items = _smart_order(missing_items)
                cutoff_items = _smart_order(cutoff_items)
                monitored_upgrade_items = _smart_order(monitored_upgrade_items)
            elif search_order == "random":
                random.shuffle(missing_items)
                random.shuffle(cutoff_items)
                random.shuffle(monitored_upgrade_items)
            else:
                reverse = search_order == "newest"
                missing_items.sort(key=_date_key, reverse=reverse)
                cutoff_items.sort(key=_date_key, reverse=reverse)
                monitored_upgrade_items.sort(key=_date_key, reverse=reverse)
            wanted = missing_items + cutoff_items + monitored_upgrade_items
            wanted_count = len(wanted)
            stats.wanted_total += wanted_count
            self._emit_run_progress(
                progress_cb,
                app_type=app_type,
                instance=instance,
                phase="searching",
                message=(
                    f"Searching {wanted_count} eligible wanted {'movies' if app_type == 'radarr' else 'episodes'}"
                ),
                total=wanted_count,
            )

            triggered_items: set[str] = set()
            effective_min_hours_after_release = int(
                getattr(instance, "min_hours_after_release", None)
                if getattr(instance, "min_hours_after_release", None) is not None
                else self.config.app.min_hours_after_release
            )
            effective_between_actions = int(
                getattr(instance, "min_seconds_between_actions", None)
                if getattr(instance, "min_seconds_between_actions", None) is not None
                else self.config.app.min_seconds_between_actions
            )
            recent_retry_hours = min(int(retry_hours), RECENT_RETRY_HOURS)
            missing_cap = int(
                getattr(instance, "max_missing_actions_per_instance_per_sync", None)
                if getattr(instance, "max_missing_actions_per_instance_per_sync", None) is not None
                else getattr(self.config.app, "max_missing_actions_per_instance_per_sync", 0)
            )
            cutoff_cap = int(
                getattr(instance, "max_cutoff_actions_per_instance_per_sync", None)
                if getattr(instance, "max_cutoff_actions_per_instance_per_sync", None) is not None
                else getattr(self.config.app, "max_cutoff_actions_per_instance_per_sync", 0)
            )
            # Split caps are authoritative (missing vs upgrades).

            triggered_missing = 0
            triggered_cutoff = 0
            skip_missing_process = False

            sonarr_missing_mode = str(getattr(instance, "sonarr_missing_mode", "smart") or "smart").strip().lower()
            if sonarr_missing_mode in ("seasons_packs", "seasonpacks", "seasons", "season"):
                sonarr_missing_mode = "season_packs"
            if sonarr_missing_mode in ("hybrid", "auto"):
                sonarr_missing_mode = "smart"
            if app_type == "sonarr" and sonarr_missing_mode == "smart":
                effective_between_actions = 0

            next_eligible_wakeup_utc: datetime | None = None
            if app_type == "sonarr" and effective_min_hours_after_release > 0 and missing_items:
                now_utc = datetime.now(timezone.utc)
                recent_floor = now_utc - timedelta(days=RECENT_PRIORITY_WINDOW_DAYS)
                for ep in missing_items:
                    air_dt = _parse_arr_datetime_utc(getattr(ep, "air_date_utc", None))
                    if not air_dt:
                        continue
                    if air_dt < recent_floor or air_dt > now_utc:
                        continue
                    eligible_dt = air_dt + timedelta(hours=effective_min_hours_after_release)
                    if eligible_dt <= now_utc:
                        continue
                    if (next_eligible_wakeup_utc is None) or (eligible_dt < next_eligible_wakeup_utc):
                        next_eligible_wakeup_utc = eligible_dt
            if app_type == "radarr" and effective_min_hours_after_release > 0 and missing_items:
                now_utc = datetime.now(timezone.utc)
                recent_floor = now_utc - timedelta(days=RECENT_PRIORITY_WINDOW_DAYS)
                for mv in missing_items:
                    release_dt = _parse_arr_datetime_utc(getattr(mv, "release_date_utc", None))
                    if not release_dt:
                        continue
                    if release_dt < recent_floor or release_dt > now_utc:
                        continue
                    eligible_dt = release_dt + timedelta(hours=effective_min_hours_after_release)
                    if eligible_dt <= now_utc:
                        continue
                    if (next_eligible_wakeup_utc is None) or (eligible_dt < next_eligible_wakeup_utc):
                        next_eligible_wakeup_utc = eligible_dt

            def _process(items: list[Any], cap: int, kind: str) -> None:
                nonlocal triggered_missing, triggered_cutoff
                if cap <= 0:
                    return
                total_items = len(items)
                for idx, it in enumerate(items, start=1):
                    if kind == "missing" and triggered_missing >= cap:
                        return
                    if kind == "cutoff" and triggered_cutoff >= cap:
                        return

                    before = stats.actions_triggered
                    self._handle_wanted_item(
                        app_type=app_type,
                        instance=instance,
                        retry_hours=retry_hours,
                        recent_retry_hours=recent_retry_hours,
                        rate_window_minutes=rate_window_minutes,
                        rate_cap=rate_cap,
                        min_hours_after_release=effective_min_hours_after_release,
                        pace_seconds=effective_between_actions,
                        wanted_item=it,
                        progress_current=idx,
                        progress_total=total_items,
                        client=client,
                        triggered_items=triggered_items,
                        stats=stats,
                        progress_cb=progress_cb,
                    )
                    if stats.actions_triggered > before:
                        if kind == "missing":
                            triggered_missing += 1
                        else:
                            triggered_cutoff += 1
                        # Pacing is enforced inside the handler so it's shared across instances.

            if (
                app_type == "sonarr"
                and missing_items
                and missing_cap > 0
                and sonarr_missing_mode in ("season_packs", "shows", "smart")
            ):
                if sonarr_missing_mode in ("season_packs", "smart"):
                    # Group by series + season and trigger SeasonSearch. This matches Huntarr's efficient default.
                    groups: dict[tuple[int, int], list[Any]] = {}
                    for ep in missing_items:
                        sid = int(getattr(ep, "series_id", 0) or 0)
                        sn = int(getattr(ep, "season_number", 0) or 0)
                        if sid <= 0:
                            continue
                        groups.setdefault((sid, sn), []).append(ep)

                    # Specials (S00) remain lowest priority across missing.
                    non_special_keys = [k for k in groups.keys() if k[1] != 0]
                    if non_special_keys:
                        groups = {k: v for k, v in groups.items() if k[1] != 0}

                    grouped = list(groups.items())
                    season_inventory_cache: dict[int, dict[int, dict[str, int]]] = {}
                    if search_order == "smart":
                        # Use the newest episode air date in the season to bucket recent/random/oldest.
                        recent_cutoff = now_utc - timedelta(days=2)
                        calendar_g: list[tuple[float, Any]] = []
                        recent_g: list[tuple[datetime, Any]] = []
                        rest_g: list[tuple[datetime, Any]] = []
                        unknown_g: list[Any] = []
                        for g in grouped:
                            _, eps = g
                            cal_ts = None
                            for e in eps:
                                sid = int(getattr(e, "series_id", 0) or 0)
                                sn = int(getattr(e, "season_number", 0) or 0)
                                en = int(getattr(e, "episode_number", 0) or 0)
                                triple = (sid, sn, en)
                                if triple in sonarr_calendar_triples:
                                    ts = sonarr_calendar_boost_ts.get(triple, 0.0)
                                    cal_ts = ts if cal_ts is None or ts > cal_ts else cal_ts
                            if cal_ts is not None:
                                calendar_g.append((cal_ts, g))
                                continue
                            newest = None
                            for e in eps:
                                dt = _parse_arr_datetime_utc(getattr(e, "air_date_utc", None))
                                if dt and (newest is None or dt > newest):
                                    newest = dt
                            if not newest:
                                unknown_g.append(g)
                            elif newest >= recent_cutoff:
                                recent_g.append((newest, g))
                            else:
                                rest_g.append((newest, g))
                        calendar_g.sort(key=lambda x: x[0], reverse=True)
                        recent_g.sort(key=lambda x: x[0], reverse=True)
                        rest_g.sort(key=lambda x: x[0])  # oldest -> newest
                        tail_n = max(1, int(len(rest_g) * 0.10)) if rest_g else 0
                        oldest_tail = rest_g[:tail_n]
                        middle = rest_g[tail_n:]
                        random.shuffle(middle)
                        grouped = (
                            [g for _, g in calendar_g]
                            + [g for _, g in recent_g]
                            + [g for _, g in middle]
                            + [g for _, g in oldest_tail]
                            + unknown_g
                        )
                    elif search_order == "random":
                        random.shuffle(grouped)
                    else:

                        def _group_sort_key(item: tuple[tuple[int, int], list[Any]]) -> tuple[int, float, int]:
                            _, eps = item
                            best = None
                            for e in eps:
                                dt = _parse_arr_datetime_utc(getattr(e, "air_date_utc", None))
                                if not dt:
                                    continue
                                if best is None:
                                    best = dt
                                else:
                                    if search_order == "newest" and dt > best:
                                        best = dt
                                    if search_order == "oldest" and dt < best:
                                        best = dt
                            return (1 if best else 0, best.timestamp() if best else 0.0, len(eps))

                        grouped.sort(key=_group_sort_key, reverse=(search_order == "newest"))

                    if sonarr_missing_mode == "smart" and grouped:
                        seasons_by_series: dict[int, set[int]] = {}
                        for (sid, sn), _ in grouped:
                            if int(sn) <= 0:
                                continue
                            seasons_by_series.setdefault(int(sid), set()).add(int(sn))
                        cold_start_series_ids: set[int] = set()
                        for sid, season_nums in seasons_by_series.items():
                            # Only apply this rule when multiple monitored seasons are in play.
                            if len(season_nums) < 2:
                                continue
                            inv = season_inventory_cache.get(int(sid))
                            if inv is None:
                                inv = client.fetch_series_season_inventory(int(sid))
                                season_inventory_cache[int(sid)] = inv
                            saw_aired = False
                            all_empty = True
                            for sn in sorted(season_nums):
                                stats_row = inv.get(int(sn)) or {}
                                aired_total = int(stats_row.get("aired_total") or 0)
                                aired_downloaded = int(stats_row.get("aired_downloaded") or 0)
                                if aired_total > 0:
                                    saw_aired = True
                                if aired_total <= 0 or aired_downloaded > 0:
                                    all_empty = False
                                    break
                            if saw_aired and all_empty:
                                cold_start_series_ids.add(int(sid))
                        grouped = _prioritize_cold_start_seasons(grouped, cold_start_series_ids)
                    smart_season_monitor = SmartSeasonMonitorState(
                        brake_event=threading.Event(),
                        completed_event=threading.Event(),
                        lock=threading.Lock(),
                    )
                    smart_season_monitor_started = False
                    smart_season_brake_reported = False
                    smart_season_search_triggered = False

                    def _smart_mode_action(series_id: int, season_number: int, eps: list[Any]) -> str:
                        """
                        Returns one of: "season_pack", "episodes", "skip"
                        """
                        if sonarr_missing_mode != "smart":
                            return "season_pack"
                        season_key = f"season:{int(series_id)}:{int(season_number)}"
                        season_cooldown_hours = int(retry_hours)
                        if any(
                            self._is_recent_release("sonarr", getattr(e, "air_date_utc", None)) for e in (eps or [])
                        ):
                            season_cooldown_hours = min(season_cooldown_hours, int(recent_retry_hours))
                        if self.store.item_on_cooldown(
                            "sonarr",
                            instance.instance_id,
                            season_key,
                            season_cooldown_hours,
                        ):
                            # Smart mode should move on to other seasons/shows when a season pack
                            # was already attempted recently.
                            return "skip"
                        inv = season_inventory_cache.get(int(series_id))
                        if inv is None:
                            inv = client.fetch_series_season_inventory(int(series_id))
                            season_inventory_cache[int(series_id)] = inv
                        season_stats = inv.get(int(season_number)) or {}
                        aired_total = int(season_stats.get("aired_total") or 0)
                        aired_downloaded = int(season_stats.get("aired_downloaded") or 0)
                        unaired_total = int(season_stats.get("unaired_total") or 0)
                        pack_attempts = self.store.count_search_actions_for_item(
                            "sonarr",
                            instance.instance_id,
                            season_key,
                        )
                        # Truly empty season in library: prefer season pack.
                        if aired_total > 0 and aired_downloaded == 0:
                            # If we've already tried pack searches several times with no progress,
                            # switch to per-episode to avoid starving seasons without real packs.
                            if pack_attempts >= SONARR_SEASON_PACK_ATTEMPT_FALLBACK:
                                return "episodes"
                            # If the season is still airing, season packs are often unavailable;
                            # prefer episode searches to avoid repeated no-op pack attempts.
                            if unaired_total > 0:
                                return "episodes"
                            return "season_pack"
                        episode_numbers = {
                            int(getattr(e, "episode_number", 0) or 0)
                            for e in eps
                            if int(getattr(e, "episode_number", 0) or 0) > 0
                        }
                        if not episode_numbers:
                            return "season_pack" if len(eps) >= 3 else "episodes"
                        highest_episode = max(episode_numbers)
                        coverage = float(len(episode_numbers)) / float(highest_episode) if highest_episode > 0 else 0.0
                        # "Mostly empty season" heuristic:
                        # - enough missing episodes to justify a pack search
                        # - the missing episodes cover a large portion of the aired season
                        if (len(episode_numbers) >= 3 and coverage >= 0.6) or len(episode_numbers) >= 6:
                            return "season_pack"
                        return "episodes"

                    if sonarr_missing_mode == "smart":
                        baseline_queue_ids = {
                            ident for ident in (self._queue_row_identity(row) for row in client.fetch_queue()) if ident
                        }
                        self._start_smart_season_queue_monitor(
                            client=client,
                            instance=instance,
                            baseline_queue_ids=baseline_queue_ids,
                            monitor_state=smart_season_monitor,
                        )
                        smart_season_monitor_started = True

                    try:
                        for (sid, sn), eps in grouped:
                            if triggered_missing >= missing_cap:
                                break
                            if sonarr_missing_mode == "smart" and smart_season_monitor.brake_event.is_set():
                                detected_episode_grabs = smart_season_monitor.snapshot_episode_grabs()
                                if detected_episode_grabs > triggered_missing:
                                    triggered_missing = min(missing_cap, detected_episode_grabs)
                                if triggered_missing < missing_cap:
                                    triggered_missing = missing_cap
                                skip_missing_process = True
                                if not smart_season_brake_reported:
                                    stats.smart_season_searches_braked += 1
                                    smart_season_brake_reported = True
                                break
                            action = _smart_mode_action(sid, sn, eps)
                            if action == "skip":
                                continue
                            if action == "season_pack":
                                before = stats.actions_triggered
                                if sonarr_missing_mode == "smart":
                                    skip_missing_process = True
                                    smart_season_search_triggered = True
                                command_id = self._handle_sonarr_season_search(
                                    instance=instance,
                                    retry_hours=retry_hours,
                                    recent_retry_hours=recent_retry_hours,
                                    rate_window_minutes=rate_window_minutes,
                                    rate_cap=rate_cap,
                                    min_hours_after_release=effective_min_hours_after_release,
                                    pace_seconds=(
                                        _sonarr_smart_pace_seconds(missing_cap, triggered_missing)
                                        if sonarr_missing_mode == "smart"
                                        else effective_between_actions
                                    ),
                                    series_id=sid,
                                    series_title=str(getattr(eps[0], "series_title", "") or ""),
                                    season_number=sn,
                                    season_air_dates_utc=[getattr(e, "air_date_utc", None) for e in eps],
                                    client=client,
                                    triggered_items=triggered_items,
                                    stats=stats,
                                    progress_cb=progress_cb,
                                )
                                if stats.actions_triggered > before:
                                    triggered_missing += 1
                                    if sonarr_missing_mode == "smart":
                                        smart_season_monitor.add_season_watch(
                                            series_id=sid,
                                            season_number=sn,
                                            title=f"{str(getattr(eps[0], 'series_title', '') or '')} Season {int(sn):02d}",
                                            expected_episode_ids={
                                                int(getattr(e, "episode_id", 0) or 0)
                                                for e in eps
                                                if int(getattr(e, "episode_id", 0) or 0) > 0
                                            },
                                        )
                                        season_wait_result = self._wait_for_smart_season_queue_or_command(
                                            client=client,
                                            monitor_state=smart_season_monitor,
                                            series_id=sid,
                                            season_number=sn,
                                            command_id=command_id,
                                            timeout_seconds=SMART_SEASON_MONITOR_TIMEOUT_SECONDS,
                                        )
                                        if (
                                            season_wait_result == "no_result"
                                            and not smart_season_monitor.brake_event.is_set()
                                        ):
                                            self.logger.info(
                                                "Smart Sonarr season search produced no observed queue result; "
                                                "continuing to the next search: %s Season %02d (%s)",
                                                str(getattr(eps[0], "series_title", "") or ""),
                                                int(sn),
                                                instance.instance_name,
                                            )
                                            smart_season_search_triggered = False
                                            skip_missing_process = True
                                            continue
                                        if (
                                            season_wait_result == "ready"
                                            and not smart_season_monitor.season_is_torrent_pack(sid, sn)
                                        ):
                                            triggered_missing = missing_cap
                                            skip_missing_process = True
                                            break
                                        if (
                                            season_wait_result == "ready"
                                            and smart_season_monitor.season_is_torrent_pack(sid, sn)
                                        ):
                                            skip_missing_process = False
                                        if season_wait_result != "ready":
                                            smart_season_monitor.wait_for_completion(
                                                SMART_SEASON_MONITOR_SETTLE_SECONDS + SMART_SEASON_MONITOR_POLL_SECONDS
                                            )
                                            detected_episode_grabs = smart_season_monitor.snapshot_episode_grabs()
                                            if detected_episode_grabs > triggered_missing:
                                                triggered_missing = min(missing_cap, detected_episode_grabs)
                                            if triggered_missing < missing_cap:
                                                triggered_missing = missing_cap
                                            skip_missing_process = True
                                            if (
                                                smart_season_monitor.brake_event.is_set()
                                                and not smart_season_brake_reported
                                            ):
                                                stats.smart_season_searches_braked += 1
                                                smart_season_brake_reported = True
                                            break
                                        if (
                                            smart_season_monitor.brake_event.is_set()
                                            or smart_season_monitor.has_burst_candidate()
                                        ):
                                            smart_season_monitor.wait_for_completion(
                                                SMART_SEASON_MONITOR_SETTLE_SECONDS + SMART_SEASON_MONITOR_POLL_SECONDS
                                            )
                                            detected_episode_grabs = smart_season_monitor.snapshot_episode_grabs()
                                            if detected_episode_grabs > triggered_missing:
                                                triggered_missing = min(missing_cap, detected_episode_grabs)
                                            if triggered_missing < missing_cap:
                                                triggered_missing = missing_cap
                                            skip_missing_process = True
                                            if not smart_season_brake_reported:
                                                stats.smart_season_searches_braked += 1
                                                smart_season_brake_reported = True
                                            break
                                    # Pacing is enforced inside the handler so it's shared across instances.
                            else:
                                if sonarr_missing_mode == "smart" and smart_season_search_triggered:
                                    triggered_missing = missing_cap
                                    skip_missing_process = True
                                    break
                                if (
                                    sonarr_missing_mode == "smart"
                                    and not smart_season_monitor.all_watched_seasons_are_torrent_packs()
                                ):
                                    triggered_missing = missing_cap
                                    skip_missing_process = True
                                    break
                                for ep in sorted(eps, key=_episode_order_key):
                                    if triggered_missing >= missing_cap:
                                        break
                                    before = stats.actions_triggered
                                    self._handle_wanted_item(
                                        app_type="sonarr",
                                        instance=instance,
                                        retry_hours=retry_hours,
                                        recent_retry_hours=recent_retry_hours,
                                        rate_window_minutes=rate_window_minutes,
                                        rate_cap=rate_cap,
                                        min_hours_after_release=effective_min_hours_after_release,
                                        pace_seconds=(
                                            _sonarr_smart_pace_seconds(missing_cap, triggered_missing)
                                            if sonarr_missing_mode == "smart"
                                            else effective_between_actions
                                        ),
                                        wanted_item=ep,
                                        client=client,
                                        triggered_items=triggered_items,
                                        stats=stats,
                                        progress_cb=progress_cb,
                                    )
                                    if stats.actions_triggered > before:
                                        triggered_missing += 1
                                        # Pacing is enforced inside the handler so it's shared across instances.
                    finally:
                        if smart_season_monitor_started:
                            smart_season_monitor.stop_event.set()
                            smart_season_monitor.wait_for_completion(
                                SMART_SEASON_MONITOR_POLL_SECONDS + float(getattr(client, "timeout_seconds", 0) or 0)
                            )
                            if sonarr_missing_mode == "smart" and smart_season_monitor.brake_event.is_set():
                                detected_episode_grabs = smart_season_monitor.snapshot_episode_grabs()
                                if detected_episode_grabs > triggered_missing:
                                    triggered_missing = min(missing_cap, detected_episode_grabs)
                                if triggered_missing < missing_cap:
                                    triggered_missing = missing_cap
                                skip_missing_process = True
                                if not smart_season_brake_reported:
                                    stats.smart_season_searches_braked += 1
                                    smart_season_brake_reported = True

                else:
                    # Group by show and trigger EpisodeSearch for all eligible missing episodes in that show.
                    shows: dict[int, list[Any]] = {}
                    for ep in missing_items:
                        sid = int(getattr(ep, "series_id", 0) or 0)
                        if sid <= 0:
                            continue
                        shows.setdefault(sid, []).append(ep)

                    grouped = list(shows.items())
                    if search_order == "smart":
                        recent_cutoff = now_utc - timedelta(days=2)
                        calendar_g: list[tuple[float, Any]] = []
                        recent_g: list[tuple[datetime, Any]] = []
                        rest_g: list[tuple[datetime, Any]] = []
                        unknown_g: list[Any] = []
                        for g in grouped:
                            _, eps = g
                            cal_ts = None
                            for e in eps:
                                sid = int(getattr(e, "series_id", 0) or 0)
                                sn = int(getattr(e, "season_number", 0) or 0)
                                en = int(getattr(e, "episode_number", 0) or 0)
                                triple = (sid, sn, en)
                                if triple in sonarr_calendar_triples:
                                    ts = sonarr_calendar_boost_ts.get(triple, 0.0)
                                    cal_ts = ts if cal_ts is None or ts > cal_ts else cal_ts
                            if cal_ts is not None:
                                calendar_g.append((cal_ts, g))
                                continue
                            newest = None
                            for e in eps:
                                dt = _parse_arr_datetime_utc(getattr(e, "air_date_utc", None))
                                if dt and (newest is None or dt > newest):
                                    newest = dt
                            if not newest:
                                unknown_g.append(g)
                            elif newest >= recent_cutoff:
                                recent_g.append((newest, g))
                            else:
                                rest_g.append((newest, g))
                        calendar_g.sort(key=lambda x: x[0], reverse=True)
                        recent_g.sort(key=lambda x: x[0], reverse=True)
                        rest_g.sort(key=lambda x: x[0])  # oldest -> newest
                        tail_n = max(1, int(len(rest_g) * 0.10)) if rest_g else 0
                        oldest_tail = rest_g[:tail_n]
                        middle = rest_g[tail_n:]
                        random.shuffle(middle)
                        grouped = (
                            [g for _, g in calendar_g]
                            + [g for _, g in recent_g]
                            + [g for _, g in middle]
                            + [g for _, g in oldest_tail]
                            + unknown_g
                        )
                    elif search_order == "random":
                        random.shuffle(grouped)
                    else:

                        def _show_sort_key(item: tuple[int, list[Any]]) -> tuple[int, float, int]:
                            _, eps = item
                            best = None
                            for e in eps:
                                dt = _parse_arr_datetime_utc(getattr(e, "air_date_utc", None))
                                if not dt:
                                    continue
                                if best is None:
                                    best = dt
                                else:
                                    if search_order == "newest" and dt > best:
                                        best = dt
                                    if search_order == "oldest" and dt < best:
                                        best = dt
                            return (1 if best else 0, best.timestamp() if best else 0.0, len(eps))

                        grouped.sort(key=_show_sort_key, reverse=(search_order == "newest"))
                    for sid, eps in grouped:
                        if triggered_missing >= missing_cap:
                            break
                        before = stats.actions_triggered
                        self._handle_sonarr_show_search(
                            instance=instance,
                            retry_hours=retry_hours,
                            recent_retry_hours=recent_retry_hours,
                            rate_window_minutes=rate_window_minutes,
                            rate_cap=rate_cap,
                            min_hours_after_release=effective_min_hours_after_release,
                            pace_seconds=effective_between_actions,
                            series_id=sid,
                            series_title=str(getattr(eps[0], "series_title", "") or ""),
                            episode_ids=[
                                int(getattr(e, "episode_id", 0) or 0)
                                for e in sorted(eps, key=_episode_order_key)
                                if int(getattr(e, "episode_id", 0) or 0) > 0
                            ],
                            episode_air_dates_utc=[getattr(e, "air_date_utc", None) for e in eps],
                            client=client,
                            triggered_items=triggered_items,
                            stats=stats,
                            progress_cb=progress_cb,
                        )
                        if stats.actions_triggered > before:
                            triggered_missing += 1
                            # Pacing is enforced inside the handler so it's shared across instances.
            else:
                if app_type == "sonarr":
                    missing_items = sorted(missing_items, key=_episode_order_key)
                    cutoff_items = sorted(cutoff_items, key=_episode_order_key)
                    monitored_upgrade_items = sorted(monitored_upgrade_items, key=_episode_order_key)
                if not skip_missing_process:
                    _process(missing_items, missing_cap, "missing")
            _process(cutoff_items, cutoff_cap, "cutoff")
            _process(monitored_upgrade_items, cutoff_cap, "cutoff")
            if next_eligible_wakeup_utc:
                now_utc = datetime.now(timezone.utc)
                if next_eligible_wakeup_utc > now_utc:
                    wakeup_dt = max(next_eligible_wakeup_utc, now_utc + timedelta(seconds=30))
                    scheduled_dt = now_utc + timedelta(minutes=interval)
                    if wakeup_dt < scheduled_dt:
                        next_sync_override_iso = wakeup_dt.isoformat()
        except Exception:
            status = "error"
            raise
        finally:
            finished_at = datetime.now(timezone.utc).isoformat()
            inst_stats = {
                "wanted_count": wanted_count,
                "actions_triggered": stats.actions_triggered - before_actions,
                "actions_skipped_cooldown": stats.actions_skipped_cooldown - before_cooldown,
                "actions_skipped_rate_limit": stats.actions_skipped_rate_limit - before_rate,
                "actions_skipped_not_released": stats.actions_skipped_not_released - before_not_released,
            }
            # Record per-instance stats for the Web UI "Recent Runs" page.
            self.store.record_instance_run(
                cycle_run_id=cycle_run_id,
                hunt_type=app_type,
                instance_id=instance.instance_id,
                instance_name=instance.instance_name,
                started_at=instance_started_at,
                finished_at=finished_at,
                status=status,
                stats=inst_stats,
            )
            if status == "success":
                self._update_sync_status(
                    app_type,
                    instance,
                    interval,
                    next_sync_override_iso=next_sync_override_iso,
                )

    def _update_sync_status(
        self,
        app_type: str,
        instance: ArrSyncInstanceConfig,
        interval_minutes: int,
        next_sync_override_iso: str | None = None,
    ) -> None:
        now = datetime.now(timezone.utc)
        next_sync = next_sync_override_iso or (now + timedelta(minutes=interval_minutes)).isoformat()
        self.store.upsert_sync_status(
            hunt_type=app_type,
            instance_id=instance.instance_id,
            last_sync_time=now.isoformat(),
            next_sync_time=next_sync,
        )

    def _handle_wanted_item(
        self,
        app_type: str,
        instance: ArrSyncInstanceConfig,
        retry_hours: int,
        recent_retry_hours: int,
        rate_window_minutes: int,
        rate_cap: int,
        min_hours_after_release: int,
        pace_seconds: int,
        wanted_item,
        client: ArrClient,
        triggered_items: set[str],
        stats: CycleStats,
        progress_cb: Callable[[dict[str, Any]], None] | None = None,
        progress_current: int | None = None,
        progress_total: int | None = None,
    ) -> None:
        item_key = wanted_item.item_key
        if item_key in triggered_items:
            return
        if app_type == "radarr":
            item_title = str(getattr(wanted_item, "title", "") or "").strip() or "movie"
        else:
            item_title = (
                f"{getattr(wanted_item, 'series_title', '')} "
                f"S{int(getattr(wanted_item, 'season_number', 0) or 0):02d}"
                f"E{int(getattr(wanted_item, 'episode_number', 0) or 0):02d}"
            ).strip()
        self._emit_run_progress(
            progress_cb,
            app_type=app_type,
            instance=instance,
            phase="item_check",
            message=f"Checking {item_title}",
            title=item_title,
            current=progress_current,
            total=progress_total,
        )

        # Release gate: don't waste searches on unreleased content.
        now = datetime.now(timezone.utc)
        if min_hours_after_release > 0:
            release_iso = None
            if app_type == "radarr":
                release_iso = getattr(wanted_item, "release_date_utc", None)
            else:
                release_iso = getattr(wanted_item, "air_date_utc", None)
            release_dt = _parse_arr_datetime_utc(release_iso)
            if release_dt:
                eligible_dt = release_dt + timedelta(hours=min_hours_after_release)
                if now < eligible_dt:
                    stats.actions_skipped_not_released += 1
                    if progress_cb:
                        progress_cb(
                            {
                                "type": "item_skipped_not_released",
                                "app_type": app_type,
                                "instance_id": instance.instance_id,
                                "instance_name": instance.instance_name,
                                "item_key": item_key,
                                "release_time_utc": release_dt.isoformat(),
                                "eligible_time_utc": eligible_dt.isoformat(),
                                "actions_skipped_not_released": stats.actions_skipped_not_released,
                            }
                        )
                    return

        # Rate limit: cap number of search triggers in the configured window.
        window_start = now - timedelta(minutes=rate_window_minutes)
        used = self.store.count_search_events_since(app_type, instance.instance_id, window_start.isoformat())
        if used >= rate_cap:
            stats.actions_skipped_rate_limit += 1
            if progress_cb:
                progress_cb(
                    {
                        "type": "item_skipped_rate_limit",
                        "app_type": app_type,
                        "instance_id": instance.instance_id,
                        "instance_name": instance.instance_name,
                        "item_key": item_key,
                        "rate_used": used,
                        "rate_cap": rate_cap,
                        "rate_window_minutes": rate_window_minutes,
                        "actions_skipped_rate_limit": stats.actions_skipped_rate_limit,
                    }
                )
            return

        cooldown_hours = int(retry_hours)
        release_iso = (
            getattr(wanted_item, "release_date_utc", None)
            if app_type == "radarr"
            else getattr(wanted_item, "air_date_utc", None)
        )
        if self._is_recent_release(app_type, release_iso, now=now):
            cooldown_hours = min(cooldown_hours, int(recent_retry_hours))

        if self.store.item_on_cooldown(app_type, instance.instance_id, item_key, cooldown_hours):
            stats.actions_skipped_cooldown += 1
            if progress_cb:
                progress_cb(
                    {
                        "type": "item_skipped_cooldown",
                        "app_type": app_type,
                        "instance_id": instance.instance_id,
                        "instance_name": instance.instance_name,
                        "item_key": item_key,
                        "actions_triggered": stats.actions_triggered,
                        "actions_skipped_cooldown": stats.actions_skipped_cooldown,
                    }
                )
            return

        # Shared pacing across instances: wait right before sending a trigger.
        self._wait_pace(pace_seconds)

        if app_type == "radarr":
            success = client.trigger_movie_search(wanted_item.movie_id)
            title = item_title
        else:
            success = client.trigger_episode_search(wanted_item.episode_id)
            title = item_title

        if success:
            media = self._resolve_search_action_media(
                app_type,
                client,
                instance_id=instance.instance_id,
                item_key=item_key,
                movie_id=int(getattr(wanted_item, "movie_id", 0) or 0),
                series_id=int(getattr(wanted_item, "series_id", 0) or 0),
            )
            self._mark_action()
            stats.actions_triggered += 1
            triggered_items.add(item_key)
            self.store.mark_item_action(app_type, instance.instance_id, item_key, "", title)
            self.store.record_search_event(app_type, instance.instance_id)
            self.store.record_search_action(
                hunt_type=app_type,
                instance_id=instance.instance_id,
                instance_name=instance.instance_name,
                item_key=item_key,
                action_kind=str(getattr(wanted_item, "wanted_kind", "missing") or "missing"),
                title=title,
                item_url=media.get("item_url", ""),
                cover_url=media.get("cover_url", ""),
            )
            self._prune_media_cache()
            self.logger.info("Triggered %s search: %s (%s)", app_type, title, instance.instance_name)
            if progress_cb:
                progress_cb(
                    {
                        "type": "item_triggered",
                        "app_type": app_type,
                        "instance_id": instance.instance_id,
                        "instance_name": instance.instance_name,
                        "item_key": item_key,
                        "title": title,
                        "actions_triggered": stats.actions_triggered,
                        "actions_skipped_cooldown": stats.actions_skipped_cooldown,
                        "actions_skipped_rate_limit": stats.actions_skipped_rate_limit,
                    }
                )

    def _handle_sonarr_season_search(
        self,
        *,
        instance: ArrSyncInstanceConfig,
        retry_hours: int,
        recent_retry_hours: int,
        rate_window_minutes: int,
        rate_cap: int,
        min_hours_after_release: int,
        pace_seconds: int,
        series_id: int,
        series_title: str,
        season_number: int,
        season_air_dates_utc: list[str | None],
        client: ArrClient,
        triggered_items: set[str],
        stats: CycleStats,
        progress_cb: Callable[[dict[str, Any]], None] | None = None,
    ) -> int | None:
        item_key = f"season:{int(series_id)}:{int(season_number)}"
        if item_key in triggered_items:
            return None

        now = datetime.now(timezone.utc)

        # Release gate: for season packs, require at least one episode in the season to be eligible.
        if min_hours_after_release > 0:
            eligible = False
            newest_dt: datetime | None = None
            newest_eligible_dt: datetime | None = None
            for iso in season_air_dates_utc or []:
                dt = _parse_arr_datetime_utc(iso)
                if not dt:
                    # Unknown dates: don't block to avoid starving older series.
                    eligible = True
                    continue
                if not newest_dt or dt > newest_dt:
                    newest_dt = dt
                e_dt = dt + timedelta(hours=min_hours_after_release)
                if not newest_eligible_dt or e_dt > newest_eligible_dt:
                    newest_eligible_dt = e_dt
                if now >= e_dt:
                    eligible = True
            if not eligible:
                stats.actions_skipped_not_released += 1
                if progress_cb:
                    progress_cb(
                        {
                            "type": "item_skipped_not_released",
                            "app_type": "sonarr",
                            "instance_id": instance.instance_id,
                            "instance_name": instance.instance_name,
                            "item_key": item_key,
                            "release_time_utc": newest_dt.isoformat() if newest_dt else None,
                            "eligible_time_utc": newest_eligible_dt.isoformat() if newest_eligible_dt else None,
                            "actions_skipped_not_released": stats.actions_skipped_not_released,
                        }
                    )
                return None

        # Rate limit.
        window_start = now - timedelta(minutes=rate_window_minutes)
        used = self.store.count_search_events_since("sonarr", instance.instance_id, window_start.isoformat())
        if used >= rate_cap:
            stats.actions_skipped_rate_limit += 1
            if progress_cb:
                progress_cb(
                    {
                        "type": "item_skipped_rate_limit",
                        "app_type": "sonarr",
                        "instance_id": instance.instance_id,
                        "instance_name": instance.instance_name,
                        "item_key": item_key,
                        "rate_used": used,
                        "rate_cap": rate_cap,
                        "rate_window_minutes": rate_window_minutes,
                        "actions_skipped_rate_limit": stats.actions_skipped_rate_limit,
                    }
                )
            return None

        cooldown_hours = int(retry_hours)
        if any(self._is_recent_release("sonarr", iso, now=now) for iso in (season_air_dates_utc or [])):
            cooldown_hours = min(cooldown_hours, int(recent_retry_hours))

        if self.store.item_on_cooldown("sonarr", instance.instance_id, item_key, cooldown_hours):
            stats.actions_skipped_cooldown += 1
            if progress_cb:
                progress_cb(
                    {
                        "type": "item_skipped_cooldown",
                        "app_type": "sonarr",
                        "instance_id": instance.instance_id,
                        "instance_name": instance.instance_name,
                        "item_key": item_key,
                        "actions_triggered": stats.actions_triggered,
                        "actions_skipped_cooldown": stats.actions_skipped_cooldown,
                    }
                )
            return None

        self._wait_pace(pace_seconds)
        command_id: int | None = None
        trigger_command = getattr(client, "trigger_season_search_command", None)
        if callable(trigger_command):
            command_id = trigger_command(series_id, season_number)
            success = command_id is not None
        else:
            success = client.trigger_season_search(series_id, season_number)
        title = f"{series_title} Season {int(season_number):02d} (Pack)"
        if success:
            media = self._resolve_search_action_media(
                "sonarr", client, instance_id=instance.instance_id, item_key=item_key, series_id=int(series_id)
            )
            self._mark_action()
            stats.actions_triggered += 1
            triggered_items.add(item_key)
            self.store.mark_item_action("sonarr", instance.instance_id, item_key, "", title)
            self.store.record_search_event("sonarr", instance.instance_id)
            self.store.record_search_action(
                hunt_type="sonarr",
                instance_id=instance.instance_id,
                instance_name=instance.instance_name,
                item_key=item_key,
                action_kind="missing",
                title=title,
                item_url=media.get("item_url", ""),
                cover_url=media.get("cover_url", ""),
            )
            self._prune_media_cache()
            self.logger.info("Triggered sonarr season search: %s (%s)", title, instance.instance_name)
            if progress_cb:
                progress_cb(
                    {
                        "type": "item_triggered",
                        "app_type": "sonarr",
                        "instance_id": instance.instance_id,
                        "instance_name": instance.instance_name,
                        "item_key": item_key,
                        "title": title,
                        "actions_triggered": stats.actions_triggered,
                        "actions_skipped_cooldown": stats.actions_skipped_cooldown,
                        "actions_skipped_rate_limit": stats.actions_skipped_rate_limit,
                    }
                )
            return command_id
        return None

    def _handle_sonarr_show_search(
        self,
        *,
        instance: ArrSyncInstanceConfig,
        retry_hours: int,
        recent_retry_hours: int,
        rate_window_minutes: int,
        rate_cap: int,
        min_hours_after_release: int,
        pace_seconds: int,
        series_id: int,
        series_title: str,
        episode_ids: list[int],
        episode_air_dates_utc: list[str | None],
        client: ArrClient,
        triggered_items: set[str],
        stats: CycleStats,
        progress_cb: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        item_key = f"series:{int(series_id)}"
        if item_key in triggered_items:
            return
        if not episode_ids:
            return

        now = datetime.now(timezone.utc)

        # Release gate: require at least one eligible episode.
        if min_hours_after_release > 0:
            eligible = False
            newest_dt: datetime | None = None
            newest_eligible_dt: datetime | None = None
            for iso in episode_air_dates_utc or []:
                dt = _parse_arr_datetime_utc(iso)
                if not dt:
                    eligible = True
                    continue
                if not newest_dt or dt > newest_dt:
                    newest_dt = dt
                e_dt = dt + timedelta(hours=min_hours_after_release)
                if not newest_eligible_dt or e_dt > newest_eligible_dt:
                    newest_eligible_dt = e_dt
                if now >= e_dt:
                    eligible = True
            if not eligible:
                stats.actions_skipped_not_released += 1
                if progress_cb:
                    progress_cb(
                        {
                            "type": "item_skipped_not_released",
                            "app_type": "sonarr",
                            "instance_id": instance.instance_id,
                            "instance_name": instance.instance_name,
                            "item_key": item_key,
                            "release_time_utc": newest_dt.isoformat() if newest_dt else None,
                            "eligible_time_utc": newest_eligible_dt.isoformat() if newest_eligible_dt else None,
                            "actions_skipped_not_released": stats.actions_skipped_not_released,
                        }
                    )
                return

        window_start = now - timedelta(minutes=rate_window_minutes)
        used = self.store.count_search_events_since("sonarr", instance.instance_id, window_start.isoformat())
        if used >= rate_cap:
            stats.actions_skipped_rate_limit += 1
            if progress_cb:
                progress_cb(
                    {
                        "type": "item_skipped_rate_limit",
                        "app_type": "sonarr",
                        "instance_id": instance.instance_id,
                        "instance_name": instance.instance_name,
                        "item_key": item_key,
                        "rate_used": used,
                        "rate_cap": rate_cap,
                        "rate_window_minutes": rate_window_minutes,
                        "actions_skipped_rate_limit": stats.actions_skipped_rate_limit,
                    }
                )
            return

        cooldown_hours = int(retry_hours)
        if any(self._is_recent_release("sonarr", iso, now=now) for iso in (episode_air_dates_utc or [])):
            cooldown_hours = min(cooldown_hours, int(recent_retry_hours))

        if self.store.item_on_cooldown("sonarr", instance.instance_id, item_key, cooldown_hours):
            stats.actions_skipped_cooldown += 1
            if progress_cb:
                progress_cb(
                    {
                        "type": "item_skipped_cooldown",
                        "app_type": "sonarr",
                        "instance_id": instance.instance_id,
                        "instance_name": instance.instance_name,
                        "item_key": item_key,
                        "actions_triggered": stats.actions_triggered,
                        "actions_skipped_cooldown": stats.actions_skipped_cooldown,
                    }
                )
            return

        self._wait_pace(pace_seconds)
        success = client.trigger_episode_search_bulk(episode_ids)
        title = f"{series_title} ({len(episode_ids)} eps) (Show Batch)"
        if success:
            media = self._resolve_search_action_media(
                "sonarr", client, instance_id=instance.instance_id, item_key=item_key, series_id=int(series_id)
            )
            self._mark_action()
            stats.actions_triggered += 1
            triggered_items.add(item_key)
            self.store.mark_item_action("sonarr", instance.instance_id, item_key, "", title)
            self.store.record_search_event("sonarr", instance.instance_id)
            self.store.record_search_action(
                hunt_type="sonarr",
                instance_id=instance.instance_id,
                instance_name=instance.instance_name,
                item_key=item_key,
                action_kind="missing",
                title=title,
                item_url=media.get("item_url", ""),
                cover_url=media.get("cover_url", ""),
            )
            self._prune_media_cache()
            self.logger.info("Triggered sonarr show batch search: %s (%s)", title, instance.instance_name)
            if progress_cb:
                progress_cb(
                    {
                        "type": "item_triggered",
                        "app_type": "sonarr",
                        "instance_id": instance.instance_id,
                        "instance_name": instance.instance_name,
                        "item_key": item_key,
                        "title": title,
                        "actions_triggered": stats.actions_triggered,
                        "actions_skipped_cooldown": stats.actions_skipped_cooldown,
                        "actions_skipped_rate_limit": stats.actions_skipped_rate_limit,
                    }
                )
