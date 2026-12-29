"""Decaid's auto-sleep timeout, and its steam and hot water settings."""

from __future__ import annotations

from dataclasses import dataclass

from homeassistant.components.number import (
    NumberDeviceClass,
    NumberEntity,
    NumberEntityDescription,
    NumberMode,
)
from homeassistant.const import (
    EntityCategory,
    UnitOfTemperature,
    UnitOfTime,
    UnitOfVolume,
    UnitOfVolumeFlowRate,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import APP_DECAID
from .coordinator import DecentConfigEntry, DecentCoordinator
from .entity import DecentEntity, run_command

PARALLEL_UPDATES = 1

# Decaid's hottest steam: 160 °C on a DE1, 165 °C on a Bengle.
BENGLE_MAX_STEAM = 165


@dataclass(frozen=True, kw_only=True)
class WorkflowNumberDescription(NumberEntityDescription):
    """A steam or hot water setting in Decaid's workflow."""

    # Decaid stores whole numbers, except for flows.
    whole: bool = True


# The limits are those of Decaid's own forms and API documentation.
WORKFLOW_NUMBERS: tuple[WorkflowNumberDescription, ...] = (
    WorkflowNumberDescription(
        key="steam_target_temperature",
        device_class=NumberDeviceClass.TEMPERATURE,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        native_min_value=135,
        native_max_value=160,
        native_step=1,
    ),
    WorkflowNumberDescription(
        key="steam_duration",
        device_class=NumberDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.SECONDS,
        native_min_value=0,
        native_max_value=255,
        native_step=1,
    ),
    WorkflowNumberDescription(
        key="steam_flow",
        device_class=NumberDeviceClass.VOLUME_FLOW_RATE,
        native_unit_of_measurement=UnitOfVolumeFlowRate.MILLILITERS_PER_SECOND,
        native_min_value=0.4,
        native_max_value=2.5,
        native_step=0.1,
        whole=False,
    ),
    WorkflowNumberDescription(
        key="hot_water_temperature",
        device_class=NumberDeviceClass.TEMPERATURE,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        native_min_value=50,
        native_max_value=95,
        native_step=1,
    ),
    WorkflowNumberDescription(
        key="hot_water_volume",
        device_class=NumberDeviceClass.VOLUME,
        native_unit_of_measurement=UnitOfVolume.MILLILITERS,
        native_min_value=0,
        native_max_value=250,
        native_step=1,
    ),
    WorkflowNumberDescription(
        key="hot_water_duration",
        device_class=NumberDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.SECONDS,
        native_min_value=0,
        native_max_value=60,
        native_step=1,
    ),
    WorkflowNumberDescription(
        key="hot_water_flow",
        device_class=NumberDeviceClass.VOLUME_FLOW_RATE,
        native_unit_of_measurement=UnitOfVolumeFlowRate.MILLILITERS_PER_SECOND,
        native_min_value=1,
        native_max_value=10,
        native_step=0.1,
        whole=False,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: DecentConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Decaid's auto-sleep timeout, and steam and hot water settings."""
    coordinator = entry.runtime_data
    if coordinator.backend.app == APP_DECAID:
        async_add_entities(
            [
                SleepTimeoutNumber(coordinator),
                *(WorkflowNumber(coordinator, description) for description in WORKFLOW_NUMBERS),
            ]
        )


class SleepTimeoutNumber(DecentEntity, NumberEntity):
    """Minutes the idle machine stays awake before Decaid puts it to sleep (0: never)."""

    _attr_translation_key = "sleep_timeout"
    _attr_entity_category = EntityCategory.CONFIG
    _attr_native_min_value = 0
    _attr_native_max_value = 240
    _attr_native_step = 1
    _attr_native_unit_of_measurement = UnitOfTime.MINUTES
    _attr_mode = NumberMode.BOX

    def __init__(self, coordinator: DecentCoordinator) -> None:
        """Initialize the number."""
        super().__init__(coordinator, "sleep_timeout")

    @property
    def native_value(self) -> float | None:
        """Return the timeout."""
        value = self.coordinator.data.value("sleep_timeout")
        return value if isinstance(value, int) else None

    async def async_set_native_value(self, value: float) -> None:
        """Change the timeout."""
        await run_command(self.coordinator.async_set_sleep_timeout(int(value)))


class WorkflowNumber(DecentEntity, NumberEntity):
    """A steam or hot water setting, kept in Decaid's workflow."""

    entity_description: WorkflowNumberDescription
    _attr_entity_category = EntityCategory.CONFIG
    _attr_mode = NumberMode.BOX

    def __init__(
        self, coordinator: DecentCoordinator, description: WorkflowNumberDescription
    ) -> None:
        """Initialize the number."""
        super().__init__(coordinator, description.key)
        self.entity_description = description
        self._attr_translation_key = description.key
        if description.key == "steam_target_temperature" and "Bengle" in (
            coordinator.machine.model or ""
        ):
            self._attr_native_max_value = BENGLE_MAX_STEAM

    @property
    def native_value(self) -> float | None:
        """Return the setting (a steam temperature of 0 means steam is off)."""
        value = self.coordinator.data.value(self.entity_description.key)
        return value if isinstance(value, int | float) else None

    async def async_set_native_value(self, value: float) -> None:
        """Change the setting."""
        new = round(value) if self.entity_description.whole else round(value, 1)
        await run_command(
            self.coordinator.async_set_workflow_setting(self.entity_description.key, new)
        )
