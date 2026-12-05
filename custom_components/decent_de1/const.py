"""Constants for the Decent Espresso integration."""

from __future__ import annotations

import logging
from typing import Final

DOMAIN: Final = "decent_de1"
LOGGER = logging.getLogger(__package__)

MANUFACTURER: Final = "Decent Espresso"
DEFAULT_NAME: Final = "Decent DE1"

CONF_AUTH_KEY: Final = "auth_key"
CONF_SLEEP_INTERVAL: Final = "sleep_interval"
CONF_IDLE_INTERVAL: Final = "idle_interval"

DEFAULT_PORT: Final = 8888
DEFAULT_SLEEP_INTERVAL: Final = 60  # seconds, machine asleep
DEFAULT_IDLE_INTERVAL: Final = 15  # seconds, machine awake and idle
ACTIVE_INTERVAL: Final = 2  # seconds, brewing / steaming / water / flush

# How long after a shot ends to keep looking for the new shot file (the app
# saves it a few seconds after the pour, once the scale settles).
SHOT_SETTLE_WINDOW: Final = 180  # seconds
# Fallback check for shots made while Home Assistant was not watching.
SHOT_CHECK_INTERVAL: Final = 900  # seconds
PROFILE_REFRESH_INTERVAL: Final = 3600  # seconds

STORAGE_VERSION: Final = 1

# Machine states as reported by the DE1 app (::de1_num_state), mapped to
# Home Assistant enum keys.
STATE_MAP: Final[dict[str, str]] = {
    "Sleep": "sleep",
    "GoingToSleep": "going_to_sleep",
    "Idle": "idle",
    "Busy": "busy",
    "Espresso": "espresso",
    "Steam": "steam",
    "HotWater": "hot_water",
    "ShortCal": "short_cal",
    "SelfTest": "self_test",
    "LongCal": "long_cal",
    "Descale": "descale",
    "FatalError": "fatal_error",
    "Init": "init",
    "NoRequest": "no_request",
    "SkipToNext": "skip_to_next",
    "HotWaterRinse": "hot_water_rinse",
    "SteamRinse": "steam_rinse",
    "Refill": "refill",
    "Clean": "clean",
    "InBootLoader": "in_boot_loader",
    "AirPurge": "air_purge",
    "SchedIdle": "sched_idle",
    "FWUpgrade": "fw_upgrade",
}

SLEEP_STATES: Final = frozenset({"Sleep", "GoingToSleep"})
IDLE_STATES: Final = frozenset({"Idle", "SchedIdle"})
# States after which a new shot file may appear.
SHOT_STATES: Final = frozenset({"Espresso"})

# Live keys returned by /api/status/details while pulling a shot.
LIVE_KEYS: Final = (
    "espresso_elapsed",
    "espresso_pressure",
    "espresso_weight",
    "espresso_flow",
    "espresso_flow_weight",
    "espresso_temperature_basket",
    "espresso_temperature_mix",
)

EVENT_SHOT_COMPLETED: Final = "shot_completed"
