"""The app on the DE1's tablet: Decaid or the DE1 app (with its REST plugin).

Both are wrapped in one interface, so the coordinator and entities don't care
which app is running. Machine details use the DE1 app's key and state names
(``Idle``, ``head_temperature``, ...): Decaid's values are mapped onto them.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
import json
import time
from typing import Any

from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.util import dt as dt_util

from .api import (
    SHOT_ID_RE,
    DecentApiError,
    DecentAuthError,
    DecentClient,
    DecentConnectionError,
    DecentError,
)
from .const import (
    APP_DE1APP,
    APP_DECAID,
    CONF_AUTH_KEY,
    CONF_DECAID_PORT,
    DECAID_SKIN_PORT,
    DECAID_STATE_MAP,
    DECAID_STOPPABLE_STATES,
    DEFAULT_DECAID_PORT,
    DEFAULT_PORT,
    LOGGER,
    SHOT_STATES,
)
from .decaid import DECAID_ID_RE, DecaidClient
from .models import (
    MachineInfo,
    ProfileInfo,
    ShotSummary,
    parse_decaid_shot,
    parse_profile,
    parse_sdb_row,
    parse_shot,
    water_ml,
)

# Decaid states (mapped) during which only the machine state is polled.
_BUSY_STATES = frozenset({"Espresso", "Steam", "HotWater", "HotWaterRinse", "SteamRinse"})
# Decaid lists shots in pages of this size; at most this many are read per check.
_DECAID_PAGE = 20
_DECAID_MAX_SHOTS = 200


class DecentUnsupportedError(DecentError):
    """The app on the tablet can't do this."""


class DecentBusyError(DecentError):
    """The machine is doing something that the command would cut short."""


@dataclass(slots=True)
class ShotRef:
    """A shot in the app's history: its ID and start time (UTC)."""

    shot_id: str
    time: datetime | None
    # A summary without measurements, when the app's shot list includes one.
    summary: ShotSummary | None = None


type ValueGetter = Callable[[str], Any]

# Kinds of pushed change (see DecaidBackend._apply_push).
PUSH_MACHINE = "machine"
PUSH_SCALE = "scale"
PUSH_EXTRAS = "extras"
PUSH_SHOT = "shot"
# Decaid's feeds that the integration follows (ws/v1/...).
PUSH_CHANNELS = (
    "machine/snapshot",
    "machine/shotState",
    "machine/waterLevels",
    "scale/snapshot",
    "app/events",
    "devices",
)


# Steam and hot water settings: our key -> (section, field) in Decaid's workflow.
WORKFLOW_SETTINGS: dict[str, tuple[str, str]] = {
    "steam_target_temperature": ("steamSettings", "targetTemperature"),
    "steam_duration": ("steamSettings", "duration"),
    "steam_flow": ("steamSettings", "flow"),
    "hot_water_temperature": ("hotWaterData", "targetTemperature"),
    "hot_water_volume": ("hotWaterData", "volume"),
    "hot_water_duration": ("hotWaterData", "duration"),
    "hot_water_flow": ("hotWaterData", "flow"),
}


def _workflow_extras(workflow: Mapping[str, Any]) -> dict[str, Any]:
    """The active profile, coffee, and steam and water settings, from Decaid's workflow."""
    profile = workflow.get("profile") or {}
    context = workflow.get("context") or {}
    return {
        "profile": workflow.get("profileHash"),
        "profile_title": profile.get("title"),
        "bean_brand": context.get("coffeeRoaster"),
        "bean_type": context.get("coffeeName"),
        "target_dose": context.get("targetDoseWeight"),
        "target_yield": context.get("targetYield"),
        "grinder_model": context.get("grinderModel"),
        "grinder_setting": context.get("grinderSetting"),
        **{
            key: (workflow.get(section) or {}).get(name)
            for key, (section, name) in WORKFLOW_SETTINGS.items()
        },
    }


def _presence_extras(presence: Mapping[str, Any]) -> dict[str, Any]:
    """The auto-sleep timeout and wake schedules, from Decaid's presence settings."""
    schedules = [
        {
            "id": str(item["id"]),
            "time": str(item.get("time") or ""),
            "days": sorted(d for d in item.get("daysOfWeek") or [] if isinstance(d, int)),
            "enabled": bool(item.get("enabled")),
            "keep_awake": item.get("keepAwakeFor"),
        }
        for item in presence.get("schedules") or []
        if isinstance(item, Mapping) and item.get("id")
    ]
    extras: dict[str, Any] = {"wake_schedules": schedules}
    if isinstance(presence.get("sleepTimeoutMinutes"), int):
        extras["sleep_timeout"] = presence["sleepTimeoutMinutes"]
    return extras


def _charging_extras(charging: Any) -> dict[str, Any]:
    """The tablet's battery and charger, from Decaid's charging state."""
    extras: dict[str, Any] = {}
    if isinstance(charging, Mapping):
        if "batteryPercent" in charging:
            extras["battery_percent"] = charging["batteryPercent"]
        if "usbChargerOn" in charging:
            extras["charger_on"] = 1 if charging["usbChargerOn"] else 0
    return extras


class Backend(ABC):
    """One app on the tablet."""

    app: str
    app_name: str

    def __init__(self) -> None:
        """Initialize the backend."""
        self.machine = MachineInfo()
        self.serial_number: str | None = None

    @property
    @abstractmethod
    def configuration_url(self) -> str:
        """The app's web page."""

    @abstractmethod
    async def connect(self) -> None:
        """Check the app answers (and read what it says about the machine)."""

    @abstractmethod
    async def get_details(self) -> dict[str, Any]:
        """Return the machine's state and values, with the DE1 app's key names."""

    @abstractmethod
    async def read_state(self) -> str:
        """Read the machine's state now (a DE1 app state name)."""

    @abstractmethod
    async def set_active(self, active: bool) -> None:
        """Wake the machine, or put it to sleep."""

    @abstractmethod
    async def load_profiles(
        self, cache: dict[str, dict[str, Any]], force: bool
    ) -> tuple[dict[str, ProfileInfo], bool]:
        """Return the profiles by key, and whether ``cache`` changed."""

    @abstractmethod
    async def select_profile(self, key: str) -> None:
        """Make a profile the active one."""

    @abstractmethod
    def current_profile(
        self, value: ValueGetter, profiles: Mapping[str, ProfileInfo], last_shot: ShotSummary | None
    ) -> str | None:
        """Return the active profile's key, as best as we can tell."""

    @abstractmethod
    async def list_shot_refs(self, since: datetime | None, at_least: int) -> list[ShotRef]:
        """Return shots oldest first: every one after ``since``, and at least
        the newest ``at_least`` (when the app keeps that many)."""

    @abstractmethod
    async def get_summary(self, shot_id: str) -> ShotSummary:
        """Return one shot's full summary."""

    @abstractmethod
    async def shot_ref(self, shot_id: str) -> ShotRef:
        """Return one shot's ref, timed as list_shot_refs times it."""

    # Actions -------------------------------------------------------------

    @abstractmethod
    async def describe_profile(self, name: str, include_content: bool) -> dict[str, Any]:
        """Return one profile (raises DecentApiError when unknown)."""

    async def upload_profile(self, filename: str, content: str) -> str:
        """Add a profile; return its title."""
        raise DecentUnsupportedError("upload_profile")

    @abstractmethod
    async def list_shots(self, limit: int, include_metadata: bool) -> list[dict[str, Any]]:
        """Return the newest shots, newest first."""

    @abstractmethod
    async def get_shot(self, shot_id: str) -> tuple[ShotSummary, dict[str, Any]]:
        """Return a shot's summary and the app's full record of it."""

    async def plan_next_shot(self, shot_id: str) -> None:
        """Copy a shot's beans, grind and dose into the next shot."""
        raise DecentUnsupportedError("plan_next_shot")

    # Decaid only ---------------------------------------------------------

    async def rate_shot(self, shot_id: str, enjoyment: float | None, notes: str | None) -> None:
        """Set a shot's enjoyment (0-100) and notes."""
        raise DecentUnsupportedError("rate_shot")

    async def update_schedule(self, schedule_id: str, changes: dict[str, Any]) -> None:
        """Change a wake schedule (enabled, time)."""
        raise DecentUnsupportedError("update_schedule")

    async def set_sleep_timeout(self, minutes: int) -> None:
        """Set how long the idle machine stays awake (0: no auto-sleep)."""
        raise DecentUnsupportedError("set_sleep_timeout")

    async def tare_scale(self) -> None:
        """Zero the scale."""
        raise DecentUnsupportedError("tare_scale")

    async def stop(self) -> None:
        """Stop the shot, steam, water or flush that is running, if any."""
        raise DecentUnsupportedError("stop")

    async def set_workflow_setting(self, key: str, value: float) -> None:
        """Change a steam or hot water setting (a WORKFLOW_SETTINGS key)."""
        raise DecentUnsupportedError("set_workflow_setting")

    @property
    def extras(self) -> dict[str, Any]:
        """Values read less often than the machine state."""
        return {}

    # Live feeds ----------------------------------------------------------

    @property
    def push_channels(self) -> tuple[str, ...]:
        """The app's live feeds (none for the DE1 app: it is polled)."""
        return ()

    async def listen(
        self,
        channel: str,
        on_push: Callable[[str], None],
        on_connected: Callable[[str, bool], None],
    ) -> None:
        """Follow one live feed until cancelled; ``on_push(kind)`` after each useful frame."""
        raise DecentUnsupportedError("listen")

    def pushed_details(self) -> dict[str, Any] | None:
        """The details from the newest pushed frames, if any."""
        return None


# The DE1 app ---------------------------------------------------------------


def de1app_shot_time(shot_id: str) -> datetime | None:
    """A DE1 app shot ID is its start time, in the tablet's (and our) time zone."""
    try:
        local = datetime.strptime(shot_id, "%Y%m%dT%H%M%S")
    except ValueError:
        return None
    return dt_util.as_utc(local.replace(tzinfo=dt_util.get_default_time_zone()))


class De1AppBackend(Backend):
    """The DE1 app, through its Advanced REST API plugin."""

    app = APP_DE1APP
    app_name = "DE1 app"

    def __init__(self, client: DecentClient) -> None:
        """Initialize the backend."""
        super().__init__()
        self.client = client

    @property
    def configuration_url(self) -> str:
        """The plugin's web dashboard."""
        return self.client.base_url

    async def connect(self) -> None:
        """Check the plugin answers (and accepts the key)."""
        await self.client.get_status()

    async def get_details(self) -> dict[str, Any]:
        """GET /api/status/details."""
        return await self.client.get_details()

    async def read_state(self) -> str:
        """GET /api/status/details."""
        return str((await self.client.get_details()).get("state") or "")

    async def set_active(self, active: bool) -> None:
        """Wake the machine, or put it to sleep."""
        await self.client.set_active(active)

    async def load_profiles(
        self, cache: dict[str, dict[str, Any]], force: bool
    ) -> tuple[dict[str, ProfileInfo], bool]:
        """List profile files; read titles only for files not in ``cache``."""
        names = await self.client.list_profiles()
        changed = force
        profiles: dict[str, ProfileInfo] = {}
        for name in names:
            cached = None if force else cache.get(name)
            if cached is None:
                try:
                    info = parse_profile(name, await self.client.get_profile(name))
                except DecentError as err:
                    LOGGER.debug("Could not read profile %s: %s", name, err)
                    continue
                cache[name] = {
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
        for gone in set(cache) - set(names):
            del cache[gone]
            changed = True
        return profiles, changed

    async def select_profile(self, key: str) -> None:
        """PUT /api/profile/{file}."""
        await self.client.select_profile(key)

    def current_profile(
        self, value: ValueGetter, profiles: Mapping[str, ProfileInfo], last_shot: ShotSummary | None
    ) -> str | None:
        """Match the app's profile (a file-name form of its title) to a file."""
        slug = value("profile")
        if not slug:
            return None
        slug = str(slug)
        matches = sorted(
            name
            for name, info in profiles.items()
            if info.slug == slug or name.removesuffix(".tcl") == slug
        )
        if not matches:
            return None
        shot_file = last_shot.settings.get("profile_filename") if last_shot else None
        if shot_file and f"{shot_file}.tcl" in matches:
            return f"{shot_file}.tcl"
        return matches[0]

    async def list_shot_refs(self, since: datetime | None, at_least: int) -> list[ShotRef]:
        """Every shot file (the list is just names, so it's cheap)."""
        return [ShotRef(i, de1app_shot_time(i)) for i in await self.client.list_shots()]

    async def get_summary(self, shot_id: str) -> ShotSummary:
        """GET /api/v2/shot/{id}."""
        if not SHOT_ID_RE.match(shot_id):
            raise DecentApiError(f"Not a DE1 app shot ID: {shot_id}")
        return parse_shot(shot_id, await self.client.get_shot(shot_id))

    async def shot_ref(self, shot_id: str) -> ShotRef:
        """The ID is the time."""
        if (when := de1app_shot_time(shot_id)) is None:
            raise DecentApiError(f"Not a DE1 app shot ID: {shot_id}")
        return ShotRef(shot_id, when)

    async def describe_profile(self, name: str, include_content: bool) -> dict[str, Any]:
        """A profile file's title, flags and (optionally) Tcl content."""
        filename = name if name.endswith(".tcl") else f"{name}.tcl"
        if filename not in await self.client.list_profiles():
            raise DecentApiError(f"Profile {filename!r} not found on the tablet")
        content = await self.client.get_profile(filename)
        info = parse_profile(filename, content)
        result: dict[str, Any] = {
            "id": filename,
            "filename": filename,
            "title": info.title,
            "hidden": info.hidden,
            "beverage_type": info.beverage_type,
        }
        if include_content:
            result["content"] = content
        return result

    async def upload_profile(self, filename: str, content: str) -> str:
        """POST /api/profile/ (Tcl content)."""
        info = parse_profile(filename, content)
        await self.client.upload_profile(filename, content)
        return info.title

    async def list_shots(self, limit: int, include_metadata: bool) -> list[dict[str, Any]]:
        """Shot IDs, or SDB metadata rows."""
        if include_metadata:
            shots = await self.client.list_shots_sdb()
            rows = [parse_sdb_row(row) for row in shots if isinstance(row, dict)]
            rows.sort(key=lambda r: r["time"] or "", reverse=True)
            return rows[:limit]
        ids = await self.client.list_shots()
        return [{"shot_id": shot_id} for shot_id in reversed(ids[-limit:])]

    async def get_shot(self, shot_id: str) -> tuple[ShotSummary, dict[str, Any]]:
        """GET /api/v2/shot/{id}."""
        if not SHOT_ID_RE.match(shot_id):
            raise DecentApiError(f"Not a DE1 app shot ID: {shot_id}")
        data = await self.client.get_shot(shot_id)
        return parse_shot(shot_id, data), data

    async def plan_next_shot(self, shot_id: str) -> None:
        """PUT /api/v2/shot/{id} (needs the DYE extension)."""
        if not SHOT_ID_RE.match(shot_id):
            raise DecentApiError(f"Not a DE1 app shot ID: {shot_id}")
        await self.client.plan_next_shot(shot_id)


# Decaid --------------------------------------------------------------------


class DecaidBackend(Backend):
    """Decaid, through its REST API."""

    app = APP_DECAID
    app_name = "Decaid"

    def __init__(self, client: DecaidClient) -> None:
        """Initialize the backend."""
        super().__init__()
        self.client = client
        self.app_version: str | None = None
        # Values read less often than the state, kept between polls.
        self._extras: dict[str, Any] = {}
        self._records: dict[str, dict[str, Any]] = {}
        self._shot_started: float | None = None
        # From the live feeds: the newest machine frame (as details), the
        # scale's newest frame while connected, and the workflow revision.
        self._pushed: dict[str, Any] | None = None
        self._scale: dict[str, Any] | None = None
        self._workflow_revision = -1

    @property
    def configuration_url(self) -> str:
        """Decaid's skin (its touch UI), served on the tablet."""
        return f"http://{self.client.host}:{DECAID_SKIN_PORT}"

    async def connect(self) -> None:
        """Check Decaid answers, and read the machine's model and firmware."""
        info = await self.client.get_info()
        self.app_version = str(info.get("version") or "") or None
        await self._read_machine()

    async def _read_machine(self) -> None:
        try:
            info = await self.client.get_machine_info()
        except DecentApiError as err:
            # No machine connected to Decaid yet.
            LOGGER.debug("Decaid has no machine details yet: %s", err)
            return
        self.serial_number = str(info.get("serialNumber") or "") or None
        self.machine = MachineInfo(
            model=str(info.get("model") or "") or None,
            app_version=f"Decaid {self.app_version}" if self.app_version else None,
            firmware_version=str(info.get("version") or "") or None,
        )

    async def get_details(self) -> dict[str, Any]:
        """The machine state; water, profile and battery when it isn't busy."""
        details = self._snapshot_details(await self.client.get_state())
        if details["state"] not in _BUSY_STATES or not self._extras:
            await self._read_extras()
        if self.machine == MachineInfo():
            await self._read_machine()
        return {**self._extras, **details}

    def _snapshot_details(self, snapshot: Mapping[str, Any]) -> dict[str, Any]:
        """A machine snapshot (polled or pushed) as details."""
        raw_state = snapshot.get("state") or {}
        raw = str(raw_state.get("state") or "")
        state = DECAID_STATE_MAP.get(raw, raw)
        details: dict[str, Any] = {
            "state": state,
            "substate": raw_state.get("substate"),
            "head_temperature": snapshot.get("groupTemperature"),
            "mix_temperature": snapshot.get("mixTemperature"),
            "steam_heater_temperature": snapshot.get("steamTemperature"),
        }
        if state == "Espresso":
            now = time.monotonic()
            if self._shot_started is None:
                self._shot_started = now
            details.update(
                {
                    "espresso_elapsed": round(now - self._shot_started, 1),
                    "espresso_pressure": snapshot.get("pressure"),
                    "espresso_flow": snapshot.get("flow"),
                    "espresso_temperature_basket": snapshot.get("groupTemperature"),
                    "espresso_temperature_mix": snapshot.get("mixTemperature"),
                }
            )
            if self._scale is not None:
                details["espresso_weight"] = self._scale.get("weight")
                details["espresso_flow_weight"] = self._scale.get("weightFlow")
        else:
            self._shot_started = None
        return details

    async def _read_extras(self) -> None:
        """Water level, active profile and coffee, and the tablet's battery."""
        extras = dict(self._extras)
        try:
            water = await self.client.get_water_levels()
            extras["water_level_ml"] = water_ml(water.get("currentLevel"))
        except DecentError as err:
            LOGGER.debug("Could not read Decaid's water levels: %s", err)
        try:
            extras.update(_workflow_extras(await self.client.get_workflow()))
        except DecentError as err:
            LOGGER.debug("Could not read Decaid's workflow: %s", err)
        try:
            settings = await self.client.get_settings()
            extras.update(_charging_extras(settings.get("chargingState")))
        except DecentError as err:
            LOGGER.debug("Could not read Decaid's settings: %s", err)
        try:
            extras.update(_presence_extras(await self.client.get_presence()))
        except DecentError as err:
            LOGGER.debug("Could not read Decaid's presence settings: %s", err)
        try:
            scale = await self.client.get_scale_info()
            # The battery keeps its last reading while the scale is off.
            extras["scale_connected"] = scale is not None
        except DecentError as err:
            LOGGER.debug("Could not read Decaid's scale: %s", err)
        self._extras = extras

    # Live feeds ----------------------------------------------------------

    @property
    def push_channels(self) -> tuple[str, ...]:
        """Decaid's live feeds that the integration follows."""
        return PUSH_CHANNELS

    async def listen(
        self,
        channel: str,
        on_push: Callable[[str], None],
        on_connected: Callable[[str, bool], None],
    ) -> None:
        """Follow one of Decaid's feeds until cancelled."""

        def _on_frame(channel: str, data: Any) -> None:
            if isinstance(data, dict) and (kind := self._apply_push(channel, data)):
                on_push(kind)

        def _on_connected(channel: str, connected: bool) -> None:
            if not connected and channel == "scale/snapshot":
                self._scale = None
            if not connected and channel == "machine/snapshot":
                self._pushed = None
            on_connected(channel, connected)

        await self.client.listen(channel, _on_frame, _on_connected)

    def pushed_details(self) -> dict[str, Any] | None:
        """The newest pushed machine frame, with the values read less often."""
        if self._pushed is None:
            return None
        return {**self._extras, **self._pushed}

    def _apply_push(self, channel: str, data: dict[str, Any]) -> str | None:
        """Keep a pushed frame's values; return what kind of change it was.

        ``machine`` (a machine frame), ``scale`` (a weight), ``extras`` (water,
        profile or battery changed) or ``shot`` (Decaid finished a shot).
        """
        if channel == "machine/snapshot":
            if not isinstance(data.get("state"), dict):
                return None
            self._pushed = self._snapshot_details(data)
            return PUSH_MACHINE
        if channel == "scale/snapshot":
            if "status" in data:
                connected = data["status"] == "connected"
                if not connected:
                    self._scale = None
                return self._set_extras({"scale_connected": connected})
            self._scale = data
            scale_extras: dict[str, Any] = {"scale_connected": True}
            if isinstance(data.get("battery"), int):
                scale_extras["scale_battery"] = data["battery"]
            if self._pushed is not None and self._pushed.get("state") in SHOT_STATES:
                # During a shot the weight matters; the battery can wait.
                self._extras.update(scale_extras)
            elif self._set_extras(scale_extras):
                return PUSH_EXTRAS
            if self._pushed is not None:
                self._pushed["espresso_weight"] = data.get("weight")
                self._pushed["espresso_flow_weight"] = data.get("weightFlow")
            return PUSH_SCALE
        if channel == "machine/shotState":
            decision = data.get("decision") or {}
            if data.get("state") == "finished" or decision.get("kind") in ("finalize", "terminal"):
                return PUSH_SHOT
            return None
        extras: dict[str, Any] = {}
        if channel == "machine/waterLevels":
            if "currentLevel" not in data:
                return None
            extras["water_level_ml"] = water_ml(data.get("currentLevel"))
        elif channel == "devices":
            extras = _charging_extras(data.get("charging"))
        elif channel == "app/events":
            payload = data.get("data") or {}
            if data.get("event") not in ("workflow.snapshot", "workflow.updated") or not isinstance(
                payload.get("workflow"), dict
            ):
                return None
            revision = payload.get("revision")
            if isinstance(revision, int):
                if data["event"] == "workflow.updated" and revision <= self._workflow_revision:
                    return None
                self._workflow_revision = revision
            extras = _workflow_extras(payload["workflow"])
        return self._set_extras(extras)

    def _set_extras(self, extras: dict[str, Any]) -> str | None:
        changed = {k: v for k, v in extras.items() if self._extras.get(k) != v}
        if not changed:
            return None
        self._extras.update(changed)
        return PUSH_EXTRAS

    # Decaid only ---------------------------------------------------------

    @property
    def extras(self) -> dict[str, Any]:
        """Water, workflow, battery, presence and scale values."""
        return dict(self._extras)

    async def rate_shot(self, shot_id: str, enjoyment: float | None, notes: str | None) -> None:
        """PUT the shot's annotations (Decaid rates 0-10)."""
        if not DECAID_ID_RE.match(shot_id):
            raise DecentApiError(f"Not a Decaid shot ID: {shot_id}")
        annotations: dict[str, Any] = {}
        if enjoyment is not None:
            annotations["enjoyment"] = round(enjoyment / 10, 1)
        if notes is not None:
            annotations["espressoNotes"] = notes
        if annotations:
            await self.client.update_shot(shot_id, {"annotations": annotations})

    async def update_schedule(self, schedule_id: str, changes: dict[str, Any]) -> None:
        """PUT the schedule, then read the schedules back."""
        await self.client.update_schedule(schedule_id, changes)
        self._extras.update(_presence_extras(await self.client.get_presence()))

    async def set_sleep_timeout(self, minutes: int) -> None:
        """POST the presence settings, then read them back."""
        await self.client.update_presence({"sleepTimeoutMinutes": minutes})
        self._extras.update(_presence_extras(await self.client.get_presence()))

    async def tare_scale(self) -> None:
        """PUT /api/v1/scale/tare."""
        try:
            await self.client.tare_scale()
        except DecentApiError as err:
            if err.status == 503:
                raise DecentApiError("No scale is connected to Decaid", 503) from None
            raise

    async def stop(self) -> None:
        """PUT /api/v1/machine/state/idle, only while something is running.

        The state is read now: ours may be seconds old, and asking a sleeping
        machine for idle would wake it.
        """
        state = (await self.client.get_state())["state"].get("state")
        if state in DECAID_STOPPABLE_STATES:
            await self.client.set_state("idle")
        else:
            LOGGER.debug("Nothing to stop: the machine is %s", state)

    async def set_workflow_setting(self, key: str, value: float) -> None:
        """PUT one field of the workflow; Decaid keeps the others."""
        section, name = WORKFLOW_SETTINGS[key]
        await self.client.update_workflow({section: {name: value}})
        self._extras[key] = value

    async def read_state(self) -> str:
        """GET /api/v1/machine/state."""
        raw = str((await self.client.get_state())["state"].get("state") or "")
        return DECAID_STATE_MAP.get(raw, raw)

    async def set_active(self, active: bool) -> None:
        """PUT /api/v1/machine/state/idle (wake) or /sleeping."""
        await self.client.set_state("idle" if active else "sleeping")

    async def load_profiles(
        self, cache: dict[str, dict[str, Any]], force: bool
    ) -> tuple[dict[str, ProfileInfo], bool]:
        """Decaid lists every profile with its title in one request."""
        records = await self.client.list_profiles()
        self._records = {str(r["id"]): r for r in records if r.get("id")}
        profiles = {
            key: ProfileInfo(
                filename=key,
                title=str(r["profile"].get("title") or key),
                hidden=r.get("visibility", "visible") != "visible",
                beverage_type=r["profile"].get("beverage_type"),
            )
            for key, r in self._records.items()
        }
        return profiles, False

    async def select_profile(self, key: str) -> None:
        """Put the profile into the workflow (as Decaid's skins do)."""
        record = self._records.get(key)
        if record is None:
            raise DecentApiError(f"Profile {key!r} not found in Decaid")
        await self.client.update_workflow({"profile": record["profile"]})
        self._extras["profile"] = key
        self._extras["profile_title"] = record["profile"].get("title")

    def current_profile(
        self, value: ValueGetter, profiles: Mapping[str, ProfileInfo], last_shot: ShotSummary | None
    ) -> str | None:
        """The workflow's profile, by content hash or else by title.

        A skin may adjust the profile it loads (so its hash matches no saved
        profile); then the saved profile with the same title is used,
        preferring one you saved over a bundled default.
        """
        key = value("profile")
        if key and key in profiles:
            return str(key)
        title = value("profile_title")
        if not title:
            return None
        matches = sorted(
            (bool(self._records.get(k, {}).get("isDefault")), k)
            for k, info in profiles.items()
            if info.title == title
        )
        return matches[0][1] if matches else None

    async def list_shot_refs(self, since: datetime | None, at_least: int) -> list[ShotRef]:
        """Page through the newest shots until past ``since``."""
        refs: list[ShotRef] = []
        offset = 0
        while len(refs) < _DECAID_MAX_SHOTS:
            page = await self.client.list_shots(limit=_DECAID_PAGE, offset=offset)
            items = [i for i in page["items"] if isinstance(i, dict) and i.get("id")]
            done = False
            for item in items:
                summary = parse_decaid_shot(item)
                refs.append(ShotRef(summary.shot_id, summary.time, summary))
                older = since is None or (summary.time is not None and summary.time <= since)
                if len(refs) >= at_least and older:
                    done = True
                    break
            offset += len(page["items"])
            if done or len(page["items"]) < _DECAID_PAGE:
                break
        refs.reverse()
        return refs

    async def get_summary(self, shot_id: str) -> ShotSummary:
        """GET /api/v1/shots/{id} (with measurements, for duration and peaks)."""
        if not DECAID_ID_RE.match(shot_id):
            raise DecentApiError(f"Not a Decaid shot ID: {shot_id}")
        return parse_decaid_shot(await self.client.get_shot(shot_id))

    async def shot_ref(self, shot_id: str) -> ShotRef:
        """Read the shot for its time."""
        summary = await self.get_summary(shot_id)
        return ShotRef(shot_id, summary.time, summary)

    async def describe_profile(self, name: str, include_content: bool) -> dict[str, Any]:
        """A profile, by ID or title; its content is Decaid's JSON."""
        if not self._records:
            await self.load_profiles({}, False)
        record = self._records.get(name) or next(
            (r for r in self._records.values() if r["profile"].get("title") == name), None
        )
        if record is None:
            raise DecentApiError(f"Profile {name!r} not found in Decaid")
        profile = record["profile"]
        result: dict[str, Any] = {
            "id": record["id"],
            "title": profile.get("title"),
            "hidden": record.get("visibility", "visible") != "visible",
            "beverage_type": profile.get("beverage_type"),
        }
        if include_content:
            result["content"] = json.dumps(profile)
        return result

    async def list_shots(self, limit: int, include_metadata: bool) -> list[dict[str, Any]]:
        """The newest shots; Decaid's list includes their metadata."""
        rows: list[dict[str, Any]] = []
        offset = 0
        while len(rows) < limit:
            page = await self.client.list_shots(limit=min(100, limit - len(rows)), offset=offset)
            items = [i for i in page["items"] if isinstance(i, dict)]
            for item in items:
                summary = parse_decaid_shot(item)
                rows.append(summary.as_dict() if include_metadata else {"shot_id": summary.shot_id})
            offset += len(page["items"])
            if not page["items"]:
                break
        return rows[:limit]

    async def get_shot(self, shot_id: str) -> tuple[ShotSummary, dict[str, Any]]:
        """GET /api/v1/shots/{id}."""
        if not DECAID_ID_RE.match(shot_id):
            raise DecentApiError(f"Not a Decaid shot ID: {shot_id}")
        record = await self.client.get_shot(shot_id)
        return parse_decaid_shot(record), record


# Finding the app -----------------------------------------------------------


def _decaid(hass: HomeAssistant, data: Mapping[str, Any]) -> DecaidBackend:
    return DecaidBackend(
        DecaidClient(
            async_get_clientsession(hass),
            data[CONF_HOST],
            int(data.get(CONF_DECAID_PORT, DEFAULT_DECAID_PORT)),
        )
    )


def _de1app(hass: HomeAssistant, data: Mapping[str, Any]) -> De1AppBackend:
    return De1AppBackend(
        DecentClient(
            async_get_clientsession(hass),
            data[CONF_HOST],
            int(data.get(CONF_PORT, DEFAULT_PORT)),
            data.get(CONF_AUTH_KEY),
        )
    )


async def async_connect(hass: HomeAssistant, data: Mapping[str, Any]) -> Backend:
    """Find the app running on the tablet: Decaid first, then the DE1 app.

    Raises DecentAuthError when the DE1 app's plugin rejects the key, and
    DecentConnectionError when neither app answers.
    """
    decaid = _decaid(hass, data)
    try:
        await decaid.connect()
    except DecentError as err:
        decaid_error = err
    else:
        return decaid
    de1app = _de1app(hass, data)
    try:
        await de1app.connect()
    except DecentAuthError:
        raise
    except DecentError as err:
        raise DecentConnectionError(
            f"Neither Decaid ({decaid_error}) nor the DE1 app's REST plugin ({err}) answered"
        ) from None
    return de1app


async def async_other_app_answers(
    hass: HomeAssistant, data: Mapping[str, Any], current: str
) -> bool:
    """Return True when the app we don't use now answers."""
    other = _de1app(hass, data) if current == APP_DECAID else _decaid(hass, data)
    try:
        await other.connect()
    except DecentAuthError:
        return True  # the DE1 app is running (its key needs changing)
    except DecentError:
        return False
    return True
