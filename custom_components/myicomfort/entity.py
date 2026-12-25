"""Gateway device and zone availability."""

import logging

from homeassistant.core import callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from ._client.models import Zone
from .const import DOMAIN, PROVIDERS, identity
from .coordinator import Gateway

_LOGGER = logging.getLogger(__name__)


class ZoneEntity(CoordinatorEntity[Gateway]):
    _attr_has_entity_name = True
    _attr_translation_key = "zone"

    def __init__(self, gateway: Gateway, number: int) -> None:
        super().__init__(gateway, context=number)
        self.number = number
        uid = identity(gateway.serial, number)
        self._attr_unique_id = uid
        self.preferences = gateway.entry.options.get("zones", {}).get(uid, {})
        self._attr_translation_placeholders = {"number": str(number)}
        if name := self.preferences.get("name"):
            self._attr_name = name
        manufacturer = PROVIDERS[gateway.entry.data["cloud_svc"]]
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, gateway.serial)},
            manufacturer=manufacturer,
            name=f"{manufacturer} {gateway.serial[-4:]}",
        )
        self._missing = False

    @property
    def zone(self) -> Zone | None:
        return self.coordinator.data.display(self.number)

    @property
    def available(self) -> bool:
        return super().available and self.coordinator.active and self.zone is not None

    @callback
    def _handle_coordinator_update(self) -> None:
        if self.coordinator.last_update_success and self._missing != (
            self.zone is None
        ):
            self._missing = self.zone is None
            if self._missing:
                _LOGGER.warning("iComfort zone %d missing or invalid", self.number)
            else:
                _LOGGER.info("iComfort zone %d restored", self.number)
        super()._handle_coordinator_update()
