"""Data update coordinator for the Decent Espresso integration."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import timedelta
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

from .api import DecentApiError, DecentAuthError, DecentClient, DecentError
from .const import (
    ACTIVE_INTERVAL,
    CONF_IDLE_INTERVAL,
    CONF_SLEEP_INTERVAL,
    DEFAULT_IDLE_INTERVAL,
    DEFAULT_SLEEP_INTERVAL,
    DOMAIN,
    EVENT_SHOT_COMPLETED,
    EVENT_VISUALIZER_LINKED,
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
    parse_profile,
    parse_shot,
    summary_row,
)
from .visualizer import VisualizerError, loaded_visualizer

type DecentConfigEntry = ConfigEntry[DecentCoordinator]

# Values that /api/status/details only reports while the machine is idle, but
# that stay true while it sleeps, so the last value is kept.
STICKY_KEYS = (
    "water_level_ml",
    "espresso_count",
    "steaming_count",
    "profile",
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


class DecentCoordinator(DataUpdateCoordinator[DecentData]):
    """Polls the tablet; also tracks profiles and the latest shot."""

    config_entry: DecentConfigEntry

    def __init__(self, hass: HomeAssistant, entry: DecentConfigEntry, client: DecentClient) -> None:
        """Initialize the coordinator."""
        super().__init__(
            hass,
            LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=timedelta(seconds=self._idle_interval(entry)),
        )
        self.client = client
        self.profiles: dict[str, ProfileInfo] = {}
        self.last_shot: ShotSummary | None = None
        self.machine = MachineInfo()
        self.sdb_available: bool | None = None
        self._selected_file: str | None = None
        self._sticky: dict[str, Any] = {}
        self._store: Store[dict[str, Any]] = Store(
            hass, STORAGE_VERSION, f"{DOMAIN}.{entry.entry_id}"
        )
        self._title_cache: dict[str, dict[str, Any]] = {}
        # Brews (shots that aren't cleaning or calibration runs), counted up
        # to and including the shot ID in _brews_through.
        self.brew_count: int | None = None
        self._brews_through: str | None = None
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
        entry.async_on_unload(self._cancel_link)

    # Settings ------------------------------------------------------------

    @staticmethod
    def _idle_interval(entry: ConfigEntry) -> int:
        return int(entry.options.get(CONF_IDLE_INTERVAL, DEFAULT_IDLE_INTERVAL))

    @staticmethod
    def _sleep_interval(entry: ConfigEntry) -> int:
        return int(entry.options.get(CONF_SLEEP_INTERVAL, DEFAULT_SLEEP_INTERVAL))

    def _interval_for(self, state: str) -> timedelta:
        if state in SLEEP_STATES:
            seconds = self._sleep_interval(self.config_entry)
        elif state in IDLE_STATES:
            seconds = self._idle_interval(self.config_entry)
        else:
            seconds = ACTIVE_INTERVAL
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
        recent = stored.get("recent")
        if isinstance(recent, list):
            self.recent_brews = [row for row in recent if isinstance(row, dict)]
            self._recent_loaded = True

    async def _async_save_store(self) -> None:
        await self._store.async_save(
            {
                "profiles": self._title_cache,
                "brews": {"count": self.brew_count, "through": self._brews_through},
                "recent": self.recent_brews if self._recent_loaded else None,
            }
        )

    async def _async_update_data(self) -> DecentData:
        """Poll the machine, and refresh shots and profiles when due."""
        try:
            details = await self.client.get_details()
        except DecentAuthError as err:
            raise ConfigEntryAuthFailed(
                translation_domain=DOMAIN, translation_key="invalid_auth"
            ) from err
        except DecentError as err:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="cannot_connect",
                translation_placeholders={"error": str(err)},
            ) from err

        state = str(details.get("state") or "")
        now = time.monotonic()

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

        live: dict[str, float | None] = {}
        if state in SHOT_STATES:
            live = {key: last_number(details.get(key)) for key in LIVE_KEYS}

        self.update_interval = self._interval_for(state)
        if self._power_target is not None:
            if (state not in SLEEP_STATES) == self._power_target or now > self._power_target_until:
                self._power_target = None
            else:
                # Waiting for the machine to wake or sleep: check again soon.
                self.update_interval = timedelta(seconds=ACTIVE_INTERVAL)
        return DecentData(
            state=state,
            substate=details.get("substate"),
            details=details,
            sticky=dict(self._sticky),
            live=live,
        )

    async def _refresh_last_shot(self, now: float) -> None:
        """Fetch the newest shot if it changed."""
        self._last_shot_check = now
        try:
            shot_ids = await self.client.list_shots()
        except DecentError as err:
            LOGGER.debug("Could not list shots: %s", err)
            return
        first_check = not self._shots_checked
        self._shots_checked = True
        if not shot_ids:
            return
        if first_check:
            self.config_entry.async_create_background_task(
                self.hass,
                self._async_load_recent(shot_ids)
                if not self._recent_loaded
                else self.async_link_recent(),
                f"{DOMAIN} recent brews",
            )
        newest = shot_ids[-1]
        if self.last_shot and self.last_shot.shot_id == newest:
            await self._count_brews(shot_ids)
            return
        try:
            summary = await self._fetch_summary(newest)
        except DecentError as err:
            LOGGER.debug("Could not fetch shot %s: %s", newest, err)
            return
        await self._count_brews(shot_ids, summary)

        self.last_shot = summary
        self._shot_watch_until = 0.0
        self._seed_from_shot(summary)
        if not first_check:
            self._notify(EVENT_SHOT_COMPLETED, summary)
        # Startup: one quick, quiet look (no event for an old shot).
        # New shot: wait for the tablet's upload, then fire an event.
        if first_check:
            self._schedule_link(summary, (30,), notify=False)
        else:
            self._schedule_link(summary, VISUALIZER_LINK_DELAYS, notify=True)

    async def _fetch_summary(self, shot_id: str) -> ShotSummary:
        try:
            return parse_shot(shot_id, await self.client.get_shot(shot_id))
        except DecentApiError as err:
            # Older shots may only exist in the legacy format.
            LOGGER.debug("No v2 data for shot %s: %s", shot_id, err)
            return ShotSummary(shot_id=shot_id)

    async def _count_brews(self, shot_ids: list[str], newest: ShotSummary | None = None) -> None:
        """Add the brews among shot files newer than the last one counted."""
        if self._brews_through is None:
            # First run: start from zero at the newest shot. The
            # set_brew_count action sets a starting total.
            self.brew_count = 0
            self._brews_through = shot_ids[-1]
            await self._async_save_store()
            return
        new = [shot_id for shot_id in shot_ids if shot_id > self._brews_through]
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
        through = self._brews_through
        for shot_id in new:
            if newest is not None and shot_id == newest.shot_id:
                summary = newest
            else:
                try:
                    summary = await self._fetch_summary(shot_id)
                except DecentError as err:
                    LOGGER.debug("Could not read shot %s to count it: %s", shot_id, err)
                    break  # try again at the next check
            if is_brew(summary.beverage_type, summary.profile):
                count += 1
                if summary.time is not None:
                    self._add_recent([summary_row(summary)])
            through = shot_id
        if through != self._brews_through:
            self.brew_count = count
            self._brews_through = through
            await self._async_save_store()

    async def async_set_brew_count(self, count: int, through: str | None = None) -> None:
        """Set the brew total, as of a shot (default: the newest shot)."""
        if through is None:
            shot_ids = await self.client.list_shots()
            through = shot_ids[-1] if shot_ids else "0"
        self.brew_count = count
        self._brews_through = through
        await self._async_save_store()
        # Count anything newer than ``through`` now.
        async with self._lock:
            await self._count_brews(await self.client.list_shots())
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
        self.recent_brews = sorted(merged.values(), key=lambda row: row["shot_id"], reverse=True)[
            :RECENT_BREWS
        ]

    async def _async_load_recent(self, shot_ids: list[str]) -> None:
        """Fill the recent list the first time, from the newest shot files."""
        rows: list[dict[str, Any]] = []
        for shot_id in reversed(shot_ids[-RECENT_SCAN_LIMIT:]):
            if len(rows) >= RECENT_BREWS:
                break
            try:
                summary = await self._fetch_summary(shot_id)
            except DecentError as err:
                LOGGER.debug("Could not read shot %s for recent brews: %s", shot_id, err)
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
        client = loaded_visualizer(self.hass)
        if client is None:
            return
        try:
            shot_id = await client.find_shot(summary.time.timestamp())
        except VisualizerError as err:
            LOGGER.debug("Visualizer lookup for %s failed: %s", summary.shot_id, err)
            shot_id = None
        if shot_id is None:
            self._schedule_link(summary, remaining, notify=notify)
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
                sw_version=self.machine.app_version,
                hw_version=(
                    f"Firmware {self.machine.firmware_version}"
                    if self.machine.firmware_version
                    else None
                ),
            )

    async def _refresh_profiles(self, now: float, force: bool = False) -> None:
        """Refresh the profile list; read titles only for new files."""
        self._last_profile_check = now
        try:
            names = await self.client.list_profiles()
        except DecentError as err:
            LOGGER.debug("Could not list profiles: %s", err)
            return
        changed = force
        profiles: dict[str, ProfileInfo] = {}
        for name in names:
            cached = None if force else self._title_cache.get(name)
            if cached is None:
                try:
                    info = parse_profile(name, await self.client.get_profile(name))
                except DecentError as err:
                    LOGGER.debug("Could not read profile %s: %s", name, err)
                    continue
                self._title_cache[name] = {
                    "title": info.title,
                    "hidden": info.hidden,
                    "beverage_type": info.beverage_type,
                }
                changed = True
            else:
                info = ProfileInfo(
                    filename=name,
                    title=cached.get("title") or name,
                    hidden=bool(cached.get("hidden")),
                    beverage_type=cached.get("beverage_type"),
                )
            profiles[name] = info
        for gone in set(self._title_cache) - set(names):
            del self._title_cache[gone]
            changed = True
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
        """Return the file name of the active profile, as best as we can tell."""
        if self._selected_file in self.profiles:
            return self._selected_file
        slug = self.data.value("profile") if self.data else self._sticky.get("profile")
        if not slug:
            return None
        slug = str(slug)
        matches = sorted(
            name
            for name, info in self.profiles.items()
            if info.slug == slug or name.removesuffix(".tcl") == slug
        )
        if not matches:
            return None
        shot_file = None
        if self.last_shot:
            shot_file = self.last_shot.settings.get("profile_filename")
        if shot_file and f"{shot_file}.tcl" in matches:
            return f"{shot_file}.tcl"
        return matches[0]

    async def async_select_profile(self, filename: str) -> None:
        """Make a profile active."""
        await self.client.select_profile(filename)
        self._selected_file = filename
        if info := self.profiles.get(filename):
            self._sticky["profile"] = info.slug
        await self.async_request_refresh()

    async def async_set_active(self, active: bool) -> None:
        """Wake the machine or put it to sleep."""
        await self.client.set_active(active)
        # The machine takes a few seconds to change state. Show the requested
        # state now, rather than the old one from the next poll.
        self._power_target = active
        self._power_target_until = time.monotonic() + POWER_CONFIRM_TIMEOUT
        self.async_update_listeners()
        await self.async_request_refresh()

    @property
    def power_target(self) -> bool | None:
        """The requested power state, until the machine reports it."""
        return self._power_target
