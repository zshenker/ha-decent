"""Constants for the Decent Espresso integration."""

from __future__ import annotations

import logging
from typing import Final

DOMAIN: Final = "decent_de1"
LOGGER = logging.getLogger(__package__)

MANUFACTURER: Final = "Decent Espresso"
DEFAULT_NAME: Final = "Decent DE1"

CONF_AUTH_KEY: Final = "auth_key"
CONF_DECAID_PORT: Final = "decaid_port"
CONF_SLEEP_INTERVAL: Final = "sleep_interval"
CONF_IDLE_INTERVAL: Final = "idle_interval"
CONF_LIVE_INTERVAL: Final = "live_interval"

# The tablet runs one of two apps: Decaid (Decent's newer app, REST API on
# 8080) or the DE1 app with the Advanced REST API plugin (8888).
APP_DECAID: Final = "decaid"
APP_DE1APP: Final = "de1app"
# Entities only Decaid has, beyond its sensors (those say so in sensor.py).
DECAID_ONLY_KEYS: Final = frozenset(
    {
        "scale_connected",
        "sleep_timeout",
        "stop",
        "tare_scale",
        "steam_target_temperature",
        "steam_duration",
        "steam_flow",
        "hot_water_temperature",
        "hot_water_volume",
        "hot_water_duration",
        "hot_water_flow",
    }
)
DECAID_ONLY_PREFIXES: Final = ("wake_schedule_",)
DEFAULT_PORT: Final = 8888
DEFAULT_DECAID_PORT: Final = 8080
# Decaid serves its skins (its touch UI) here.
DECAID_SKIN_PORT: Final = 3000
# While the app we use stops answering, check at most this often whether the
# tablet switched to the other app.
APP_SWITCH_CHECK_INTERVAL: Final = 60  # seconds
DEFAULT_SLEEP_INTERVAL: Final = 60  # seconds, machine asleep
DEFAULT_IDLE_INTERVAL: Final = 15  # seconds, machine awake and idle
ACTIVE_INTERVAL: Final = 2  # seconds, brewing / steaming / water / flush
# Seconds between live shot values (0: none). 5 s keeps database writes low
# (Home Assistant on an SD card) while a shot is still easy to follow.
DEFAULT_LIVE_INTERVAL: Final = 5
LIVE_INTERVAL_OPTIONS: Final = ("1", "2", "5", "10", "0")
EXTRAS_PUSH_INTERVAL: Final = 30  # seconds, at most, between pushed water/profile/battery
# After a wake or sleep command, the switch shows the requested state until the
# machine reports it, or this many seconds pass.
POWER_CONFIRM_TIMEOUT: Final = 30  # seconds
# Shots of these beverage types aren't brews (the brew counter skips them).
NON_BREW_TYPES: Final = frozenset({"cleaning", "calibrate"})
NON_BREW_TITLE_PREFIXES: Final = ("Cleaning/", "Test/")
# At most this many new shot files are read in one go to count brews.
MAX_BREW_FETCH: Final = 50
# The Recent brews sensor lists this many brews. To fill it the first time,
# up to RECENT_SCAN_LIMIT of the newest shot files are read.
RECENT_BREWS: Final = 20
RECENT_SCAN_LIMIT: Final = 60
# Free Visualizer accounts only list the last month's shots.
VISUALIZER_HISTORY_DAYS: Final = 31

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

# Decaid's machine states, mapped to the DE1 app's names above. Decaid's
# "heating" and "preheating" are the DE1 app's Idle (warming up).
DECAID_STATE_MAP: Final[dict[str, str]] = {
    "booting": "Init",
    "busy": "Busy",
    "idle": "Idle",
    "schedIdle": "SchedIdle",
    "sleeping": "Sleep",
    "heating": "Idle",
    "preheating": "Idle",
    "espresso": "Espresso",
    "hotWater": "HotWater",
    "flush": "HotWaterRinse",
    "steam": "Steam",
    "steamRinse": "SteamRinse",
    "skipStep": "SkipToNext",
    "cleaning": "Clean",
    "descaling": "Descale",
    "calibration": "ShortCal",
    "selfTest": "SelfTest",
    "airPurge": "AirPurge",
    "needsWater": "Refill",
    "error": "FatalError",
    "fwUpgrade": "FWUpgrade",
}

# Decaid's states that the Stop button ends. In any other state it does nothing:
# stopping means asking for idle, which would wake a sleeping machine.
DECAID_STOPPABLE_STATES: Final = frozenset(
    {
        "espresso",
        "steam",
        "hotWater",
        "flush",
        "steamRinse",
        "skipStep",
        "cleaning",
        "descaling",
    }
)

# Water tank height (mm, plus the DE1 app's 5 mm sensor offset) to millilitres:
# the DE1 app's water_tank_level_to_milliliters table. Decaid reports the raw
# height, so this keeps the water sensor in mL for both apps.
WATER_MM_OFFSET: Final = 5
WATER_MM_TO_ML: Final = (
    0, 16, 43, 70, 97, 124, 151, 179, 206, 233, 261, 288, 316, 343, 371, 398, 426,
    453, 481, 509, 537, 564, 592, 620, 648, 676, 704, 732, 760, 788, 816, 844, 872,
    900, 929, 957, 985, 1013, 1042, 1070, 1104, 1138, 1172, 1207, 1242, 1277, 1312,
    1347, 1382, 1417, 1453, 1488, 1523, 1559, 1594, 1630, 1665, 1701, 1736, 1772,
    1808, 1843, 1879, 1915, 1951, 1986, 2022, 2058,
)  # fmt: skip

SLEEP_STATES: Final = frozenset({"Sleep", "GoingToSleep"})
IDLE_STATES: Final = frozenset({"Idle", "SchedIdle"})
# States that waking (asking for idle) or sleeping would cut short.
BUSY_STATES: Final = frozenset(
    {
        "Espresso",
        "Steam",
        "HotWater",
        "HotWaterRinse",
        "SteamRinse",
        "SkipToNext",
        "Clean",
        "Descale",
        "ShortCal",
        "LongCal",
        "SelfTest",
        "AirPurge",
        "FWUpgrade",
        "InBootLoader",
        "pistonPurge",  # Decaid only, without a DE1 app name
    }
)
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

# Config entry kinds: a DE1 (default) or a Visualizer.coffee account.
CONF_ENTRY_TYPE: Final = "entry_type"
ENTRY_TYPE_VISUALIZER: Final = "visualizer"

# Visualizer sign-in: email + password (HTTP Basic, the default) or OAuth.
CONF_AUTH_METHOD: Final = "auth_method"
AUTH_METHOD_PASSWORD: Final = "password"
AUTH_METHOD_OAUTH: Final = "oauth"

# Visualizer.coffee (link only, OAuth with PKCE). The client ID belongs to a
# non-confidential app registered at https://visualizer.coffee/oauth/applications
# with the redirect URI https://my.home-assistant.io/redirect/oauth.
VISUALIZER_CLIENT_ID: Final = ""
VISUALIZER_AUTHORIZE_URL: Final = "https://visualizer.coffee/oauth/authorize"
VISUALIZER_TOKEN_URL: Final = "https://visualizer.coffee/oauth/token"
VISUALIZER_API: Final = "https://visualizer.coffee/api"
VISUALIZER_SHOT_URL: Final = "https://visualizer.coffee/shots/{id}"
VISUALIZER_SCOPE: Final = "read"
# After a shot, look for its Visualizer upload at these delays (seconds).
VISUALIZER_LINK_DELAYS: Final = (60, 300, 900)
EVENT_VISUALIZER_LINKED: Final = "visualizer_linked"
