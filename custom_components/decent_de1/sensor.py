"""Sensors for the Decent Espresso integration."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from homeassistant.components.sensor import (
    RestoreSensor,
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import (
    PERCENTAGE,
    EntityCategory,
    UnitOfMass,
    UnitOfPressure,
    UnitOfTemperature,
    UnitOfTime,
    UnitOfVolume,
    UnitOfVolumeFlowRate,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.typing import StateType

from .const import APP_DE1APP, APP_DECAID, STATE_MAP
from .coordinator import DecentConfigEntry, DecentCoordinator
from .entity import DecentEntity
from .models import ShotSummary

PARALLEL_UPDATES = 0


def _number(value: Any, digits: int | None = 1) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return round(number, digits) if digits is not None else number


def _int(value: Any) -> int | None:
    number = _number(value, None)
    return int(number) if number is not None else None


def _text(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _idle_number(key: str, digits: int = 1) -> Callable[[DecentCoordinator], float | None]:
    """A value that is only meaningful while the machine is awake and idle."""

    def _value(coordinator: DecentCoordinator) -> float | None:
        data = coordinator.data
        if not data.is_idle:
            return None
        return _number(data.details.get(key), digits)

    return _value


def _live(key: str, digits: int = 1) -> Callable[[DecentCoordinator], float | None]:
    def _value(coordinator: DecentCoordinator) -> float | None:
        return _number(coordinator.data.live.get(key), digits)

    return _value


def _sticky_int(key: str) -> Callable[[DecentCoordinator], int | None]:
    def _value(coordinator: DecentCoordinator) -> int | None:
        return _int(coordinator.data.value(key))

    return _value


def _sticky_text(key: str) -> Callable[[DecentCoordinator], str | None]:
    def _value(coordinator: DecentCoordinator) -> str | None:
        return _text(coordinator.data.value(key))

    return _value


def _shot(
    getter: Callable[[ShotSummary], Any],
) -> Callable[[DecentCoordinator], Any]:
    def _value(coordinator: DecentCoordinator) -> Any:
        shot = coordinator.last_shot
        return getter(shot) if shot else None

    return _value


def _state(coordinator: DecentCoordinator) -> str | None:
    return STATE_MAP.get(coordinator.data.state)


_DECAID = frozenset({APP_DECAID})


@dataclass(frozen=True, kw_only=True)
class DecentSensorEntityDescription(SensorEntityDescription):
    """Describes a DE1 sensor."""

    value_fn: Callable[[DecentCoordinator], StateType | datetime]
    attr_fn: Callable[[DecentCoordinator], dict[str, Any] | None] | None = None
    # The apps that report this value (None: both).
    apps: frozenset[str] | None = None
    # Keep the last value while the source is away, also across restarts.
    restore: bool = False


def _visualizer_short(shot: ShotSummary) -> str | None:
    """A short label for the shot's Visualizer page: its ID's first 8 characters."""
    if not shot.visualizer_url:
        return None
    return shot.visualizer_url.rstrip("/").rsplit("/", 1)[-1][:8]


def _visualizer_attrs(coordinator: DecentCoordinator) -> dict[str, Any] | None:
    shot = coordinator.last_shot
    if shot is None or not shot.visualizer_url:
        return None
    return {"url": shot.visualizer_url}


SENSORS: tuple[DecentSensorEntityDescription, ...] = (
    # Machine
    DecentSensorEntityDescription(
        key="state",
        translation_key="state",
        device_class=SensorDeviceClass.ENUM,
        options=list(STATE_MAP.values()),
        value_fn=_state,
    ),
    DecentSensorEntityDescription(
        key="substate",
        translation_key="substate",
        value_fn=lambda c: _text(c.data.substate),
    ),
    DecentSensorEntityDescription(
        key="head_temperature",
        translation_key="head_temperature",
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        suggested_display_precision=1,
        value_fn=_idle_number("head_temperature"),
    ),
    DecentSensorEntityDescription(
        key="mix_temperature",
        translation_key="mix_temperature",
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        suggested_display_precision=1,
        value_fn=_idle_number("mix_temperature"),
    ),
    DecentSensorEntityDescription(
        key="steam_temperature",
        translation_key="steam_temperature",
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        suggested_display_precision=0,
        value_fn=_idle_number("steam_heater_temperature", 0),
    ),
    DecentSensorEntityDescription(
        key="water_level",
        translation_key="water_level",
        device_class=SensorDeviceClass.VOLUME_STORAGE,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfVolume.MILLILITERS,
        suggested_unit_of_measurement=UnitOfVolume.MILLILITERS,
        value_fn=_sticky_int("water_level_ml"),
    ),
    DecentSensorEntityDescription(
        key="espresso_count",
        translation_key="espresso_count",
        state_class=SensorStateClass.TOTAL_INCREASING,
        apps=frozenset({APP_DE1APP}),
        value_fn=_sticky_int("espresso_count"),
    ),
    DecentSensorEntityDescription(
        key="brews",
        translation_key="brews",
        state_class=SensorStateClass.TOTAL_INCREASING,
        value_fn=lambda c: c.brew_count,
    ),
    DecentSensorEntityDescription(
        key="recent_brews",
        translation_key="recent_brews",
        value_fn=lambda c: len(c.recent_brews) if c.recent_brews else None,
        attr_fn=lambda c: {"shots": c.recent_brews},
    ),
    DecentSensorEntityDescription(
        key="steaming_count",
        translation_key="steaming_count",
        state_class=SensorStateClass.TOTAL_INCREASING,
        apps=frozenset({APP_DE1APP}),
        value_fn=_sticky_int("steaming_count"),
    ),
    DecentSensorEntityDescription(
        key="tablet_battery",
        translation_key="tablet_battery",
        device_class=SensorDeviceClass.BATTERY,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=PERCENTAGE,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda c: _int(c.data.details.get("battery_percent")),
    ),
    DecentSensorEntityDescription(
        key="scale_battery",
        translation_key="scale_battery",
        device_class=SensorDeviceClass.BATTERY,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=PERCENTAGE,
        entity_category=EntityCategory.DIAGNOSTIC,
        apps=_DECAID,
        # The scale is only on around shots; show its last reading meanwhile.
        restore=True,
        value_fn=lambda c: _int(c.data.details.get("scale_battery")),
    ),
    # Decaid's workflow: the next shot's recipe
    DecentSensorEntityDescription(
        key="target_dose",
        translation_key="target_dose",
        device_class=SensorDeviceClass.WEIGHT,
        native_unit_of_measurement=UnitOfMass.GRAMS,
        suggested_display_precision=1,
        apps=_DECAID,
        value_fn=lambda c: _number(c.data.details.get("target_dose")),
    ),
    DecentSensorEntityDescription(
        key="target_yield",
        translation_key="target_yield",
        device_class=SensorDeviceClass.WEIGHT,
        native_unit_of_measurement=UnitOfMass.GRAMS,
        suggested_display_precision=1,
        apps=_DECAID,
        value_fn=lambda c: _number(c.data.details.get("target_yield")),
    ),
    DecentSensorEntityDescription(
        key="grinder",
        translation_key="grinder",
        apps=_DECAID,
        value_fn=lambda c: _text(c.data.details.get("grinder_model")),
    ),
    DecentSensorEntityDescription(
        key="grinder_setting",
        translation_key="grinder_setting",
        apps=_DECAID,
        value_fn=lambda c: _text(c.data.details.get("grinder_setting")),
    ),
    # Beans loaded in the app (DYE)
    DecentSensorEntityDescription(
        key="bean_brand",
        translation_key="bean_brand",
        entity_registry_enabled_default=False,
        value_fn=_sticky_text("bean_brand"),
    ),
    DecentSensorEntityDescription(
        key="bean_type",
        translation_key="bean_type",
        entity_registry_enabled_default=False,
        value_fn=_sticky_text("bean_type"),
    ),
    DecentSensorEntityDescription(
        key="roast_level",
        translation_key="roast_level",
        entity_registry_enabled_default=False,
        apps=frozenset({APP_DE1APP}),
        value_fn=_sticky_text("roast_level"),
    ),
    DecentSensorEntityDescription(
        key="roast_date",
        translation_key="roast_date",
        entity_registry_enabled_default=False,
        apps=frozenset({APP_DE1APP}),
        value_fn=_sticky_text("roast_date"),
    ),
    # Live values while pulling a shot
    DecentSensorEntityDescription(
        key="shot_elapsed",
        translation_key="shot_elapsed",
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.SECONDS,
        suggested_display_precision=0,
        value_fn=_live("espresso_elapsed"),
    ),
    DecentSensorEntityDescription(
        key="shot_pressure",
        translation_key="shot_pressure",
        device_class=SensorDeviceClass.PRESSURE,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfPressure.BAR,
        suggested_unit_of_measurement=UnitOfPressure.BAR,
        suggested_display_precision=1,
        value_fn=_live("espresso_pressure", 2),
    ),
    DecentSensorEntityDescription(
        key="shot_flow",
        translation_key="shot_flow",
        device_class=SensorDeviceClass.VOLUME_FLOW_RATE,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfVolumeFlowRate.MILLILITERS_PER_SECOND,
        suggested_unit_of_measurement=UnitOfVolumeFlowRate.MILLILITERS_PER_SECOND,
        suggested_display_precision=1,
        value_fn=_live("espresso_flow", 2),
    ),
    DecentSensorEntityDescription(
        key="shot_weight",
        translation_key="shot_weight",
        device_class=SensorDeviceClass.WEIGHT,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfMass.GRAMS,
        suggested_display_precision=1,
        value_fn=_live("espresso_weight"),
    ),
    DecentSensorEntityDescription(
        key="shot_flow_weight",
        translation_key="shot_flow_weight",
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement="g/s",
        suggested_display_precision=1,
        entity_registry_enabled_default=False,
        value_fn=_live("espresso_flow_weight", 2),
    ),
    DecentSensorEntityDescription(
        key="shot_basket_temperature",
        translation_key="shot_basket_temperature",
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        suggested_display_precision=1,
        value_fn=_live("espresso_temperature_basket"),
    ),
    DecentSensorEntityDescription(
        key="shot_mix_temperature",
        translation_key="shot_mix_temperature",
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        suggested_display_precision=1,
        entity_registry_enabled_default=False,
        value_fn=_live("espresso_temperature_mix"),
    ),
    # Last shot
    DecentSensorEntityDescription(
        key="last_shot_time",
        translation_key="last_shot_time",
        device_class=SensorDeviceClass.TIMESTAMP,
        value_fn=_shot(lambda s: s.time),
    ),
    DecentSensorEntityDescription(
        key="last_shot_profile",
        translation_key="last_shot_profile",
        value_fn=_shot(lambda s: s.profile),
    ),
    DecentSensorEntityDescription(
        key="last_shot_weight",
        translation_key="last_shot_weight",
        device_class=SensorDeviceClass.WEIGHT,
        native_unit_of_measurement=UnitOfMass.GRAMS,
        suggested_display_precision=1,
        value_fn=_shot(lambda s: s.drink_weight),
    ),
    DecentSensorEntityDescription(
        key="last_shot_dose",
        translation_key="last_shot_dose",
        device_class=SensorDeviceClass.WEIGHT,
        native_unit_of_measurement=UnitOfMass.GRAMS,
        suggested_display_precision=1,
        value_fn=_shot(lambda s: s.dose),
    ),
    DecentSensorEntityDescription(
        key="last_shot_ratio",
        translation_key="last_shot_ratio",
        suggested_display_precision=1,
        value_fn=_shot(lambda s: s.ratio),
    ),
    DecentSensorEntityDescription(
        key="last_shot_duration",
        translation_key="last_shot_duration",
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.SECONDS,
        suggested_display_precision=0,
        value_fn=_shot(lambda s: s.duration),
    ),
    DecentSensorEntityDescription(
        key="last_shot_peak_pressure",
        translation_key="last_shot_peak_pressure",
        device_class=SensorDeviceClass.PRESSURE,
        native_unit_of_measurement=UnitOfPressure.BAR,
        suggested_unit_of_measurement=UnitOfPressure.BAR,
        suggested_display_precision=1,
        value_fn=_shot(lambda s: s.peak_pressure),
    ),
    DecentSensorEntityDescription(
        key="last_shot_enjoyment",
        translation_key="last_shot_enjoyment",
        # A whole 0-100 rating (Decaid's 8.5 is 85, not 85.0).
        value_fn=_shot(lambda s: round(s.enjoyment) if s.enjoyment is not None else None),
    ),
    DecentSensorEntityDescription(
        key="last_shot_visualizer",
        translation_key="last_shot_visualizer",
        value_fn=_shot(_visualizer_short),
        attr_fn=_visualizer_attrs,
    ),
    DecentSensorEntityDescription(
        key="last_shot_tds",
        translation_key="last_shot_tds",
        native_unit_of_measurement=PERCENTAGE,
        suggested_display_precision=2,
        entity_registry_enabled_default=False,
        value_fn=_shot(lambda s: s.tds),
    ),
    DecentSensorEntityDescription(
        key="last_shot_ey",
        translation_key="last_shot_ey",
        native_unit_of_measurement=PERCENTAGE,
        suggested_display_precision=1,
        entity_registry_enabled_default=False,
        value_fn=_shot(lambda s: s.ey),
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: DecentConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up DE1 sensors."""
    coordinator = entry.runtime_data
    app = coordinator.backend.app
    async_add_entities(
        (DecentRestoredSensor if description.restore else DecentSensor)(coordinator, description)
        for description in SENSORS
        if description.apps is None or app in description.apps
    )


class DecentSensor(DecentEntity, SensorEntity):
    """A DE1 sensor."""

    entity_description: DecentSensorEntityDescription
    # The recent brews list changes rarely but is large; keep it out of history.
    _unrecorded_attributes = frozenset({"shots"})

    def __init__(
        self,
        coordinator: DecentCoordinator,
        description: DecentSensorEntityDescription,
    ) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator, description.key)
        self.entity_description = description

    @property
    def native_value(self) -> StateType | datetime:
        """Return the sensor value."""
        return self.entity_description.value_fn(self.coordinator)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Return extra attributes, such as the Visualizer link."""
        if self.entity_description.attr_fn is None:
            return None
        return self.entity_description.attr_fn(self.coordinator)


class DecentRestoredSensor(DecentSensor, RestoreSensor):
    """A sensor that keeps its last value while the source is away."""

    _last_value: StateType | datetime = None

    async def async_added_to_hass(self) -> None:
        """Start from the value before the restart."""
        await super().async_added_to_hass()
        if (last := await self.async_get_last_sensor_data()) is not None:
            self._last_value = last.native_value

    @property
    def native_value(self) -> StateType | datetime:
        """Return the sensor value, or the last one seen."""
        value = self.entity_description.value_fn(self.coordinator)
        if value is not None:
            self._last_value = value
        return self._last_value
