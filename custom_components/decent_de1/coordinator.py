"""Data update coordinator for the Decent Espresso integration."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
import time
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .api import DecentApiError, DecentAuthError, DecentConnectionError, DecentError
from .backend import (
    PUSH_EXTRAS,
    PUSH_MACHINE,
    PUSH_SCALE,
    PUSH_SHOT,
    Backend,
    DecentBusyError,
    ShotRef,
    async_other_app_answers,
    de1app_shot_time,
)
from .const import (
    ACTIVE_INTERVAL,
    APP_DECAID,
    APP_SWITCH_CHECK_INTERVAL,
    BUSY_STATES,
    CONF_IDLE_INTERVAL,
    CONF_LIVE_INTERVAL,
    CONF_SLEEP_INTERVAL,
    DEFAULT_IDLE_INTERVAL,
    DEFAULT_LIVE_INTERVAL,
    DEFAULT_SLEEP_INTERVAL,
    DOMAIN,
    EVENT_SHOT_COMPLETED,
    EVENT_VISUALIZER_LINKED,
    EXTRAS_PUSH_INTERVAL,
    IDLE_STATES,
    LIVE_KEYS,
    LOGGER,
    MAX_BREW_FETCH,
    POWER_CONFIRM_TIMEOUT,
    PROFILE_REFRESH_INTERVAL,
    RECENT_BREWS,
    RECENT_SCAN_LIMIT,
    SHOT_CHECK_INTERVAL,
    SHOT_SETTLE_WINDOW,
    SHOT_STATES,
    SLEEP_STATES,
    STORAGE_VERSION,
    VISUALIZER_HISTORY_DAYS,
    VISUALIZER_LINK_DELAYS,
)
from .models import (
    MachineInfo,
    ProfileInfo,
    ShotSummary,
    filename_from_title,
    is_brew,
    last_number,
    parse_time,
    summary_row,
)
from .visualizer import (
    VisualizerAuthError,
    VisualizerError,
    async_visualizer_auth_failed,
    loaded_visualizer,
)

type DecentConfigEntry = ConfigEntry[DecentCoordinator]

# Values that /api/status/details only reports while the machine is idle, but
# that stay true while it sleeps, so the last value is kept.
STICKY_KEYS = (
    "water_level_ml",
    "espresso_count",
    "steaming_count",
    "profile",
    "profile_title",
    "bean_brand",
    "bean_type",
    "bean_notes",
    "roast_date",
    "roast_level",
)
# Shot-file settings used to seed sticky values before the first idle poll.
SETTINGS_SEED = {
    "espresso_count": "espresso_count",
    "steaming_count": "steaming_count",
    "bean_brand": "bean_brand",
    "bean_type": "bean_type",
    "bean_notes": "bean_notes",
    "roast_date": "roast_date",
    "roast_level": "roast_level",
}


# What can change in a shot after it's saved: the cup's final weight, a rating
# or notes added on the tablet, and its Visualizer link once it's uploaded.
EDITABLE_KEYS = ("dose", "drink_weight", "ratio", "enjoyment", "tds", "ey", "notes")


@dataclass(slots=True)
class DecentData:
    """One poll of the machine."""

    state: str
    substate: str | None
    details: dict[str, Any]
    sticky: dict[str, Any]
    live: dict[str, float | None] = field(default_factory=dict)

    @property
    def is_awake(self) -> bool:
        """Return True unless the machine is asleep or going to sleep."""
        return self.state not in SLEEP_STATES

    @property
    def is_idle(self) -> bool:
        """Return True when the machine is awake and idle."""
        return self.state in IDLE_STATES

    def value(self, key: str) -> Any:
        """Return a detail, falling back to the last known value for sticky keys."""
        if key in self.details:
            return self.details[key]
        return self.sticky.get(key)


def _row_time(row: dict[str, Any]) -> str:
    """A recent-brews row's time, as sortable text (rows are stored in UTC)."""
    when = parse_time(row.get("time"))
    return when.isoformat() if when else ""


class DecentCoordinator(DataUpdateCoordinator[DecentData]):
    """Polls the tablet; also tracks profiles and the latest shot."""

    config_entry: DecentConfigEntry

    def __init__(self, hass: HomeAssistant, entry: DecentConfigEntry, backend: Backend) -> None:
        """Initialize the coordinator."""
        super().__init__(
            hass,
            LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=timedelta(seconds=self._idle_interval(entry)),
        )
        self.backend = backend
        self.profiles: dict[str, ProfileInfo] = {}
        self.last_shot: ShotSummary | None = None
        self.machine = backend.machine
        self.sdb_available: bool | None = None
        self._selected_file: str | None = None
        self._sticky: dict[str, Any] = {}
        self._store: Store[dict[str, Any]] = Store(
            hass, STORAGE_VERSION, f"{DOMAIN}.{entry.entry_id}"
        )
        self._title_cache: dict[str, dict[str, Any]] = {}
        # Brews (shots that aren't cleaning or calibration runs), counted up
        # to and including the shot _brews_through, which started at
        # _brews_through_time (UTC). Shots are ordered by time: the DE1 app's
        # IDs are times, Decaid's are UUIDs.
        self.brew_count: int | None = None
        self._brews_through: str | None = None
        self._brews_through_time: datetime | None = None
        # The newest brews, newest first, for the Recent brews sensor.
        self.recent_brews: list[dict[str, Any]] = []
        self._recent_loaded = False
        self._shots_checked = False
        self._last_shot_check = 0.0
        self._shot_watch_until = 0.0
        self._last_profile_check = 0.0
        self._prev_state: str | None = None
        self._power_target: bool | None = None
        self._power_target_until = 0.0
        self._shot_listeners: list[Callable[[str, ShotSummary], None]] = []
        self._lock = asyncio.Lock()
        self._link_unsub: Callable[[], None] | None = None
        self._last_app_check = 0.0
        # Live feeds (Decaid): which are open, and when values were last pushed.
        self._feeds: set[str] = set()
        self._push_state: str | None = None
        self._last_live_push = 0.0
        self._last_extras_push = 0.0
        entry.async_on_unload(self._cancel_link)

    # Settings ------------------------------------------------------------

    @staticmethod
    def _idle_interval(entry: ConfigEntry) -> int:
        return int(entry.options.get(CONF_IDLE_INTERVAL, DEFAULT_IDLE_INTERVAL))

    @staticmethod
    def _sleep_interval(entry: ConfigEntry) -> int:
        return int(entry.options.get(CONF_SLEEP_INTERVAL, DEFAULT_SLEEP_INTERVAL))

    @staticmethod
    def _live_interval(entry: ConfigEntry) -> int:
        """Seconds between live shot values; 0 for none."""
        return int(entry.options.get(CONF_LIVE_INTERVAL, DEFAULT_LIVE_INTERVAL))

    def _interval_for(self, state: str) -> timedelta:
        idle = self._idle_interval(self.config_entry)
        live = self._live_interval(self.config_entry)
        if state in SLEEP_STATES:
            seconds = self._sleep_interval(self.config_entry)
        elif state in IDLE_STATES or self.push_connected:
            # With the machine feed open, changes arrive as they happen.
            seconds = idle
        else:
            # Brewing, steaming, ...: as often as live values are wanted.
            seconds = min(max(ACTIVE_INTERVAL, live), idle) if live else idle
        return timedelta(seconds=seconds)

    # Shot listeners ------------------------------------------------------

    @callback
    def async_add_shot_listener(
        self, listener: Callable[[str, ShotSummary], None]
    ) -> Callable[[], None]:
        """Call ``listener(event_type, shot)`` for new and newly linked shots."""
        self._shot_listeners.append(listener)

        @callback
        def _remove() -> None:
            self._shot_listeners.remove(listener)

        return _remove

    # Update --------------------------------------------------------------

    async def _async_setup(self) -> None:
        """Load the cached profile titles."""
        stored = await self._store.async_load() or {}
        self._title_cache = stored.get("profiles", {})
        brews = stored.get("brews") or {}
        if isinstance(brews.get("count"), int) and brews.get("through"):
            self.brew_count = brews["count"]
            self._brews_through = str(brews["through"])
            # Stores from before v1.1.0 have only the DE1 app shot ID.
            self._brews_through_time = parse_time(brews.get("through_time")) or (
                de1app_shot_time(self._brews_through)
            )
        recent = stored.get("recent")
        if isinstance(recent, list):
            self.recent_brews = [row for row in recent if isinstance(row, dict)]
            self._recent_loaded = True

    async def _async_save_store(self) -> None:
        await self._store.async_save(
            {
                "profiles": self._title_cache,
                "brews": {
                    "count": self.brew_count,
                    "through": self._brews_through,
                    "through_time": (
                        self._brews_through_time.isoformat() if self._brews_through_time else None
                    ),
                },
                "recent": self.recent_brews if self._recent_loaded else None,
            }
        )

    async def _async_update_data(self) -> DecentData:
        """Poll the machine, and refresh shots and profiles when due."""
        try:
            details = await self.backend.get_details()
        except DecentAuthError as err:
            raise ConfigEntryAuthFailed(
                translation_domain=DOMAIN, translation_key="invalid_auth"
            ) from err
        except DecentError as err:
            if isinstance(err, DecentConnectionError):
                await self._check_app_switch()
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="cannot_connect",
                translation_placeholders={"error": str(err)},
            ) from err

        state = str(details.get("state") or "")
        now = time.monotonic()
        if self.backend.machine != MachineInfo() and self.backend.machine != self.machine:
            self.machine = self.backend.machine
            self._update_device()

        for key in STICKY_KEYS:
            if key in details and details[key] not in (None, ""):
                self._sticky[key] = details[key]
        if "profile" in details:
            # The app changed or confirmed its profile; drop our own guess.
            self._selected_file = None

        if self._prev_state in SHOT_STATES and state not in SHOT_STATES:
            self._shot_watch_until = now + SHOT_SETTLE_WINDOW
        self._prev_state = state

        async with self._lock:
            if (
                not self._shots_checked
                or now < self._shot_watch_until
                or now - self._last_shot_check > SHOT_CHECK_INTERVAL
            ):
                await self._refresh_last_shot(now)
            if not self.profiles or now - self._last_profile_check > PROFILE_REFRESH_INTERVAL:
                await self._refresh_profiles(now)

        self._push_state = state
        self.update_interval = self._interval_for(state)
        if self._power_target is not None:
            if (state not in SLEEP_STATES) == self._power_target or now > self._power_target_until:
                self._power_target = None
            else:
                # Waiting for the machine to wake or sleep: check again soon.
                self.update_interval = timedelta(seconds=ACTIVE_INTERVAL)
        return self._make_data(details)

    def _make_data(self, details: dict[str, Any]) -> DecentData:
        state = str(details.get("state") or "")
        live: dict[str, float | None] = {}
        if state in SHOT_STATES and self._live_interval(self.config_entry):
            live = {key: last_number(details.get(key)) for key in LIVE_KEYS}
        return DecentData(
            state=state,
            substate=details.get("substate"),
            details=details,
            sticky=dict(self._sticky),
            live=live,
        )

    # Live feeds ----------------------------------------------------------

    @property
    def feeds(self) -> frozenset[str]:
        """The app's live feeds that are open now."""
        return frozenset(self._feeds)

    @property
    def push_connected(self) -> bool:
        """Return True while the app pushes machine changes to us."""
        return "machine/snapshot" in self._feeds

    @callback
    def async_start_push(self) -> None:
        """Follow the app's live feeds (Decaid); stopped when the entry unloads."""
        for channel in self.backend.push_channels:
            self.config_entry.async_create_background_task(
                self.hass,
                self.backend.listen(channel, self._on_push, self._on_feed_connected),
                f"{DOMAIN} feed {channel}",
            )

    @callback
    def _on_feed_connected(self, channel: str, connected: bool) -> None:
        if connected:
            self._feeds.add(channel)
        else:
            self._feeds.discard(channel)
        LOGGER.debug("Decaid feed %s %s", channel, "open" if connected else "closed")

    @callback
    def _on_push(self, kind: str) -> None:
        """A feed changed something: show it, without flooding the recorder.

        A new machine state is checked with a full refresh (which also looks
        for a finished shot). Live shot values are shown at most at the
        live update rate (an option), other values (water, profile, battery) at most every 30 s.
        """
        if self.data is None:
            return
        details = self.backend.pushed_details()
        if details is None:
            if kind != PUSH_EXTRAS:
                return
            # No machine frame yet (or no machine): the last poll's state.
            details = {**self.data.details, **self.backend.extras}
        now = time.monotonic()
        state = str(details.get("state") or "")
        if kind == PUSH_SHOT:
            self._shot_watch_until = now + SHOT_SETTLE_WINDOW
            self._last_shot_check = 0.0
            self._request_refresh()
        elif state != self._push_state:
            # Asked once per new state (the refresh is debounced).
            self._push_state = state
            self._request_refresh()
        elif state != self.data.state:
            return  # that refresh hasn't finished yet
        elif kind in (PUSH_MACHINE, PUSH_SCALE) and state in SHOT_STATES:
            live = self._live_interval(self.config_entry)
            if live and now - self._last_live_push >= live:
                self._last_live_push = now
                self.async_set_updated_data(self._make_data(details))
        elif (
            kind == PUSH_EXTRAS
            and state not in SHOT_STATES
            and now - self._last_extras_push >= EXTRAS_PUSH_INTERVAL
        ):
            self._last_extras_push = now
            self.async_set_updated_data(self._make_data(details))

    @callback
    def _request_refresh(self) -> None:
        self.config_entry.async_create_background_task(
            self.hass, self.async_request_refresh(), f"{DOMAIN} pushed refresh"
        )

    async def _check_app_switch(self) -> None:
        """The app stopped answering: reload if the tablet now runs the other app."""
        now = time.monotonic()
        if now - self._last_app_check < APP_SWITCH_CHECK_INTERVAL:
            return
        self._last_app_check = now
        if await async_other_app_answers(self.hass, self.config_entry.data, self.backend.app):
            LOGGER.info("The DE1 tablet switched apps (it was running %s)", self.backend.app_name)
            self.hass.config_entries.async_schedule_reload(self.config_entry.entry_id)

    async def _refresh_last_shot(self, now: float) -> None:
        """Fetch the newest shot if it changed."""
        self._last_shot_check = now
        first_check = not self._shots_checked
        try:
            refs = await self.backend.list_shot_refs(
                self._list_since(),
                RECENT_SCAN_LIMIT if first_check and not self._recent_loaded else 1,
            )
        except DecentError as err:
            LOGGER.debug("Could not list shots: %s", err)
            return
        self._shots_checked = True
        refs = [ref for ref in refs if ref.time is not None]
        if not refs:
            return
        if first_check:
            self.config_entry.async_create_background_task(
                self.hass,
                self._async_load_recent(refs)
                if not self._recent_loaded
                else self.async_link_recent(),
                f"{DOMAIN} recent brews",
            )
        if self._update_from_app(refs):
            await self._async_save_store()
        newest = refs[-1]
        if self.last_shot and self.last_shot.shot_id == newest.shot_id:
            await self._count_brews(refs)
            return
        try:
            summary = await self._fetch_summary(newest)
        except DecentError as err:
            LOGGER.debug("Could not fetch shot %s: %s", newest.shot_id, err)
            return
        await self._count_brews(refs, summary)

        self.last_shot = summary
        self._shot_watch_until = 0.0
        self._seed_from_shot(summary)
        if not first_check:
            self._notify(EVENT_SHOT_COMPLETED, summary)
        if summary.visualizer_url:
            # The app linked it already (Decaid's Visualizer plugin).
            self._cancel_link()
        elif first_check:
            # Startup: one quick, quiet look (no event for an old shot).
            self._schedule_link(summary, (30,), notify=False)
        else:
            # New shot: wait for the tablet's upload, then fire an event.
            self._schedule_link(summary, VISUALIZER_LINK_DELAYS, notify=True)

    def _list_since(self) -> datetime | None:
        """List shots after this time: the uncounted ones, and with Decaid also
        the recent brews (its list says what changed in them)."""
        since = self._brews_through_time
        if since is None or self.backend.app != APP_DECAID or not self.recent_brews:
            return since
        oldest = parse_time(self.recent_brews[-1].get("time"))
        return min(since, oldest - timedelta(seconds=1)) if oldest else since

    def _update_from_app(self, refs: list[ShotRef]) -> bool:
        """Take over changes the app made to shots we have; True if a row changed.

        Only Decaid's list has the values. Values it lacks are kept (a link
        may come from the Visualizer account).
        """
        rows = {row.get("shot_id"): row for row in self.recent_brews}
        changed = False
        for ref in refs:
            if (new := ref.summary) is None:
                continue
            values = {key: getattr(new, key) for key in (*EDITABLE_KEYS, "visualizer_url")}
            values = {key: value for key, value in values.items() if value is not None}
            if self.last_shot and self.last_shot.shot_id == ref.shot_id:
                for key, value in values.items():
                    setattr(self.last_shot, key, value)
            if (row := rows.get(ref.shot_id)) is not None:
                for key, value in values.items():
                    if key in row and row[key] != value:
                        row[key] = value
                        changed = True
        return changed

    async def _fetch_summary(self, ref: ShotRef) -> ShotSummary:
        """A shot's full summary (with duration and peaks)."""
        try:
            summary = await self.backend.get_summary(ref.shot_id)
        except DecentApiError as err:
            # Older DE1 app shots may only exist in the legacy format.
            LOGGER.debug("No summary for shot %s: %s", ref.shot_id, err)
            # No time: it isn't listed in Recent brews (there's nothing to show).
            return ref.summary or ShotSummary(shot_id=ref.shot_id)
        if summary.time is None:
            summary.time = ref.time
        return summary

    async def _count_brews(self, refs: list[ShotRef], newest: ShotSummary | None = None) -> None:
        """Add the brews among shots newer than the last one counted."""
        if self._brews_through is None or self._brews_through_time is None:
            # First run: start from zero at the newest shot. The
            # set_brew_count action sets a starting total.
            self.brew_count = self.brew_count or 0
            self._brews_through = refs[-1].shot_id
            self._brews_through_time = refs[-1].time
            await self._async_save_store()
            return
        since = self._brews_through_time
        new = [
            ref
            for ref in refs
            if ref.time is not None and ref.time > since and ref.shot_id != self._brews_through
        ]
        if not new:
            return
        if len(new) > MAX_BREW_FETCH:
            LOGGER.warning(
                "%s new shots since the last brew count; counting the newest %s",
                len(new),
                MAX_BREW_FETCH,
            )
            new = new[-MAX_BREW_FETCH:]
        count = self.brew_count or 0
        through: ShotRef | None = None
        for ref in new:
            if newest is not None and ref.shot_id == newest.shot_id:
                summary = newest
            else:
                try:
                    summary = await self._fetch_summary(ref)
                except DecentError as err:
                    LOGGER.debug("Could not read shot %s to count it: %s", ref.shot_id, err)
                    break  # try again at the next check
            if is_brew(summary.beverage_type, summary.profile):
                count += 1
                if summary.time is not None:
                    self._add_recent([summary_row(summary)])
            through = ref
        if through is not None:
            self.brew_count = count
            self._brews_through = through.shot_id
            self._brews_through_time = through.time
            await self._async_save_store()

    async def async_set_brew_count(self, count: int, through: str | None = None) -> None:
        """Set the brew total, as of a shot (default: the newest shot)."""
        if through is None:
            refs = await self.backend.list_shot_refs(None, 1)
            ref = refs[-1] if refs else None
        else:
            ref = await self.backend.shot_ref(through)
        self.brew_count = count
        self._brews_through = ref.shot_id if ref else None
        self._brews_through_time = ref.time if ref else None
        await self._async_save_store()
        # Count anything newer than ``through`` now.
        if ref is not None:
            async with self._lock:
                await self._count_brews(
                    await self.backend.list_shot_refs(self._brews_through_time, 1)
                )
        self.async_update_listeners()

    def _notify(self, event_type: str, summary: ShotSummary) -> None:
        for listener in list(self._shot_listeners):
            listener(event_type, summary)

    # Visualizer ----------------------------------------------------------

    @callback
    def _cancel_link(self) -> None:
        if self._link_unsub:
            self._link_unsub()
            self._link_unsub = None

    @callback
    def async_visualizer_added(self) -> None:
        """A Visualizer account was signed in: link the current shot quietly."""
        if self.last_shot and not self.last_shot.visualizer_url:
            self._schedule_link(self.last_shot, (1,), notify=False)
        if self._recent_loaded:
            self.config_entry.async_create_background_task(
                self.hass, self.async_link_recent(), f"{DOMAIN} link recent brews"
            )

    # Recent brews --------------------------------------------------------

    def _add_recent(self, rows: list[dict[str, Any]]) -> None:
        """Merge rows into the recent list (existing rows win), newest first."""
        merged = {row["shot_id"]: row for row in rows}
        merged.update({row["shot_id"]: row for row in self.recent_brews})
        self.recent_brews = sorted(merged.values(), key=lambda row: _row_time(row), reverse=True)[
            :RECENT_BREWS
        ]

    async def _async_load_recent(self, refs: list[ShotRef]) -> None:
        """Fill the recent list the first time, from the newest shots."""
        rows: list[dict[str, Any]] = []
        for ref in reversed(refs[-RECENT_SCAN_LIMIT:]):
            if len(rows) >= RECENT_BREWS:
                break
            try:
                # Decaid's list has enough for the row; the DE1 app needs the file.
                summary = ref.summary or await self._fetch_summary(ref)
            except DecentError as err:
                LOGGER.debug("Could not read shot %s for recent brews: %s", ref.shot_id, err)
                return  # try again at the next start
            if summary.time is not None and is_brew(summary.beverage_type, summary.profile):
                rows.append(summary_row(summary))
        async with self._lock:
            self._add_recent(rows)
            self._recent_loaded = True
            await self._async_save_store()
        self.async_update_listeners()
        await self.async_link_recent()

    async def async_link_recent(self) -> None:
        """Find Visualizer links for recent brews that lack one."""
        client = loaded_visualizer(self.hass)
        if client is None:
            return
        cutoff = dt_util.utcnow() - timedelta(days=VISUALIZER_HISTORY_DAYS)
        days: dict[str, list[tuple[dict[str, Any], float]]] = {}
        for row in self.recent_brews:
            when = dt_util.parse_datetime(row.get("time") or "")
            if row.get("visualizer_url") or when is None or when < cutoff:
                continue
            days.setdefault(dt_util.as_utc(when).date().isoformat(), []).append(
                (row, when.timestamp())
            )
        changed = False
        # One request per day (Visualizer lists shots by UTC day).
        for rows in days.values():
            try:
                items = await client.shots_on_day_of(rows[0][1])
            except VisualizerAuthError:
                async_visualizer_auth_failed(self.hass, client)
                break
            except VisualizerError as err:
                LOGGER.debug("Visualizer lookup for recent brews failed: %s", err)
                break
            for row, clock in rows:
                if found := client.match(items, clock):
                    row["visualizer_url"] = client.shot_url(found)
                    changed = True
        if changed:
            await self._async_save_store()
            self.async_update_listeners()

    @callback
    def _schedule_link(
        self, summary: ShotSummary, delays: tuple[int, ...], *, notify: bool
    ) -> None:
        """Look for the shot on Visualizer after each delay until found."""
        self._cancel_link()
        if not delays or summary.time is None:
            return

        @callback
        def _run(_now: Any) -> None:
            self._link_unsub = None
            self.config_entry.async_create_background_task(
                self.hass,
                self._async_try_link(summary, delays[1:], notify),
                f"{DOMAIN} visualizer link {summary.shot_id}",
            )

        self._link_unsub = async_call_later(self.hass, delays[0], _run)

    async def _async_try_link(
        self, summary: ShotSummary, remaining: tuple[int, ...], notify: bool
    ) -> None:
        if self.last_shot is not summary or summary.time is None:
            return
        decaid = self.backend.app == APP_DECAID
        if decaid:
            # Decaid's plugin saves the link with the shot when it uploads it.
            try:
                refs = await self.backend.list_shot_refs(summary.time, 1)
            except DecentError as err:
                LOGGER.debug("Could not check %s for a link: %s", summary.shot_id, err)
            else:
                if self._update_from_app(refs):
                    await self._async_save_store()
        if summary.visualizer_url is None:
            client = loaded_visualizer(self.hass)
            if client is None and not decaid:
                return
            shot_id = None
            if client is not None:
                try:
                    shot_id = await client.find_shot(summary.time.timestamp())
                except VisualizerAuthError:
                    # Signing in again reloads the account, which links this shot then.
                    async_visualizer_auth_failed(self.hass, client)
                    return
                except VisualizerError as err:
                    LOGGER.debug("Visualizer lookup for %s failed: %s", summary.shot_id, err)
            if client is None or shot_id is None:
                self._schedule_link(summary, remaining, notify=notify)
                self.async_update_listeners()
                return
            summary.visualizer_url = client.shot_url(shot_id)
        for row in self.recent_brews:
            if row.get("shot_id") == summary.shot_id:
                row["visualizer_url"] = summary.visualizer_url
                await self._async_save_store()
        if notify:
            self._notify(EVENT_VISUALIZER_LINKED, summary)
        self.async_update_listeners()

    def _seed_from_shot(self, summary: ShotSummary) -> None:
        """Use the settings saved with a shot to fill in values we lack."""
        for key, setting in SETTINGS_SEED.items():
            value = summary.settings.get(setting)
            if value not in (None, "") and key not in self._sticky:
                self._sticky[key] = value
        title = summary.settings.get("profile_title")
        if title and "profile" not in self._sticky:
            self._sticky["profile"] = filename_from_title(str(title))
        if summary.machine != MachineInfo() and summary.machine != self.machine:
            self.machine = summary.machine
            self._update_device()

    def _update_device(self) -> None:
        registry = dr.async_get(self.hass)
        for device in dr.async_entries_for_config_entry(registry, self.config_entry.entry_id):
            registry.async_update_device(
                device.id,
                model=self.machine.model or "DE1",
                serial_number=self.backend.serial_number,
                sw_version=self.machine.app_version,
                hw_version=(
                    f"Firmware {self.machine.firmware_version}"
                    if self.machine.firmware_version
                    else None
                ),
            )

    async def _refresh_profiles(self, now: float, force: bool = False) -> None:
        """Refresh the profile list (the DE1 app reads titles only for new files)."""
        self._last_profile_check = now
        try:
            profiles, changed = await self.backend.load_profiles(self._title_cache, force)
        except DecentError as err:
            LOGGER.debug("Could not list profiles: %s", err)
            return
        self.profiles = profiles
        if changed:
            await self._async_save_store()

    async def async_refresh_profiles(self, force: bool = False) -> None:
        """Refresh profiles now (re-reading every title when forced)."""
        async with self._lock:
            await self._refresh_profiles(time.monotonic(), force=force)
        self.async_update_listeners()

    # Profiles ------------------------------------------------------------

    @property
    def current_profile_file(self) -> str | None:
        """Return the active profile's key (DE1 app: its file name), as best we can tell."""
        if self._selected_file in self.profiles:
            return self._selected_file
        value = self.data.value if self.data else self._sticky.get
        return self.backend.current_profile(value, self.profiles, self.last_shot)

    async def async_select_profile(self, filename: str) -> None:
        """Make a profile active."""
        await self.backend.select_profile(filename)
        self._selected_file = filename
        if info := self.profiles.get(filename):
            self._sticky["profile"] = info.slug
        await self.async_request_refresh()

    async def async_set_active(self, active: bool) -> None:
        """Wake the machine or put it to sleep, without cutting short what it's doing.

        Waking asks the machine for idle, which would stop a shot, so nothing
        is sent when it's awake already. Sleep is refused while it's busy. The
        state is read now: ours may be seconds old.
        """
        state = await self.backend.read_state()
        if not active and state in BUSY_STATES:
            raise DecentBusyError(state)
        # Still idle just after it was asked to sleep: it has to be woken.
        falling_asleep = self.power_target is False
        if not (active and (state in BUSY_STATES or (state in IDLE_STATES and not falling_asleep))):
            await self.backend.set_active(active)
        # The machine takes a few seconds to change state. Show the requested
        # state now, rather than the old one from the next poll.
        self._power_target = active
        self._power_target_until = time.monotonic() + POWER_CONFIRM_TIMEOUT
        self.async_update_listeners()
        await self.async_request_refresh()

    # Decaid only ---------------------------------------------------------

    @property
    def wake_schedules(self) -> list[dict[str, Any]]:
        """Decaid's wake schedules (id, time, days, enabled, keep_awake)."""
        if self.data is None:
            return []
        schedules = self.data.value("wake_schedules")
        return schedules if isinstance(schedules, list) else []

    @callback
    def _show_extras(self) -> None:
        """Show values the app just confirmed, without waiting for a poll."""
        if self.data is not None:
            self.async_set_updated_data(
                self._make_data({**self.data.details, **self.backend.extras})
            )

    async def async_update_schedule(self, schedule_id: str, changes: dict[str, Any]) -> None:
        """Change a wake schedule."""
        await self.backend.update_schedule(schedule_id, changes)
        self._show_extras()

    async def async_set_sleep_timeout(self, minutes: int) -> None:
        """Set the auto-sleep timeout."""
        await self.backend.set_sleep_timeout(minutes)
        self._show_extras()

    async def async_tare_scale(self) -> None:
        """Zero the scale."""
        await self.backend.tare_scale()

    async def async_stop(self) -> None:
        """Stop the shot, steam, water or flush that is running, if any."""
        await self.backend.stop()
        await self.async_request_refresh()

    async def async_set_workflow_setting(self, key: str, value: float) -> None:
        """Change a steam or hot water setting."""
        await self.backend.set_workflow_setting(key, value)
        self._show_extras()

    async def async_rate_shot(
        self, shot_id: str | None, enjoyment: float | None, notes: str | None
    ) -> str:
        """Rate a shot (the last one by default); return its ID."""
        if shot_id is None:
            if self.last_shot is None:
                raise DecentApiError("There is no shot to rate yet")
            shot_id = self.last_shot.shot_id
        await self.backend.rate_shot(shot_id, enjoyment, notes)
        if enjoyment is not None:
            async with self._lock:
                if self.last_shot and self.last_shot.shot_id == shot_id:
                    self.last_shot.enjoyment = enjoyment
                for row in self.recent_brews:
                    if row.get("shot_id") == shot_id:
                        row["enjoyment"] = enjoyment
                await self._async_save_store()
            self.async_update_listeners()
        return shot_id

    @property
    def power_target(self) -> bool | None:
        """The requested power state, until the machine reports it."""
        return self._power_target
