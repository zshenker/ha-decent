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
