"""Holt den Zustand regelmäßig vom Dienst."""
from datetime import timedelta
import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import ApiError, AuthError, Client
from .const import DOMAIN, SCAN_SECONDS

_LOGGER = logging.getLogger(__name__)


class Coordinator(DataUpdateCoordinator[dict]):
    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, client: Client) -> None:
        super().__init__(hass, _LOGGER, config_entry=entry, name=DOMAIN,
                         update_interval=timedelta(seconds=SCAN_SECONDS))
        self.client = client

    async def _async_update_data(self) -> dict:
        try:
            return await self.client.state()
        except AuthError as err:
            raise ConfigEntryAuthFailed(str(err)) from err
        except ApiError as err:
            raise UpdateFailed(str(err)) from err

    async def action(self, path: str, body: dict | None = None) -> None:
        """Aktion auslösen; Fehler als Meldung in der Oberfläche."""
        try:
            await self.client.post(path, body)
        except ApiError as err:
            raise HomeAssistantError(str(err)) from err
        await self.async_request_refresh()
