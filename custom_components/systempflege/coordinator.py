"""Holt den Zustand regelmäßig vom Dienst."""
import asyncio
from datetime import timedelta
import time
import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import ApiError, AuthError, BusyError, Client
from .const import DOMAIN, SCAN_SECONDS

QUEUE_GATHER = 1.0        # Sekunden, in denen gleichzeitige Updates gesammelt werden
QUEUE_RETRY = 15.0        # Abstand der Versuche, solange der Dienst beschäftigt ist
QUEUE_MAX_WAIT = 4 * 3600 # danach wird die Warteschlange verworfen

_LOGGER = logging.getLogger(__name__)


class Coordinator(DataUpdateCoordinator[dict]):
    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, client: Client) -> None:
        super().__init__(hass, _LOGGER, config_entry=entry, name=DOMAIN,
                         update_interval=timedelta(seconds=SCAN_SECONDS))
        self.client = client
        self.queued: list[list[str]] = []      # Container-Updates, die noch zum Dienst müssen
        self._waiters: dict[tuple[str, str], asyncio.Future] = {}
        self._sender: asyncio.Task | None = None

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

    def is_queued(self, host: str, name: str) -> bool:
        return [host, name] in self.queued

    async def update_container(self, host: str, name: str) -> None:
        """Container-Update anmelden.

        „Alle aktualisieren“ ruft die Installation aller Update-Entitäten gleichzeitig auf; der Dienst
        nimmt aber nur eine Aufgabe auf einmal an. Deshalb werden gleichzeitige Aufrufe kurz gesammelt und
        als eine Aufgabe geschickt. Ist der Dienst gerade beschäftigt, bleiben sie in der Warteschlange
        und gehen raus, sobald er frei ist.
        """
        key = (host, name)
        if [host, name] not in self.queued:
            self.queued.append([host, name])
        fut = self._waiters.get(key)
        if fut is None or fut.done():
            fut = self._waiters[key] = self.hass.loop.create_future()
        if self._sender is None or self._sender.done():
            self._sender = self.hass.async_create_background_task(self._send_queue(), "systempflege_updates")
        self.async_update_listeners()
        await fut

    def _settle(self, targets, error: Exception | None) -> None:
        for host, name in targets:
            fut = self._waiters.pop((host, name), None)
            if fut and not fut.done():
                fut.set_exception(HomeAssistantError(str(error))) if error else fut.set_result(None)

    async def _send_queue(self) -> None:
        await asyncio.sleep(QUEUE_GATHER)           # gleichzeitige Aufrufe einsammeln
        deadline = time.monotonic() + QUEUE_MAX_WAIT
        while self.queued:
            targets = list(self.queued)
            try:
                await self.client.post("/api/containers/update", {"targets": targets})
            except BusyError:
                # Wartet in der Schlange; die Oberfläche zeigt die Container als „wird installiert“
                self._settle(targets, None)
                if time.monotonic() > deadline:
                    _LOGGER.warning("Container-Updates verworfen, Dienst war zu lange beschäftigt: %s", targets)
                    self.queued.clear()
                    break
                await asyncio.sleep(QUEUE_RETRY)
                continue
            except ApiError as err:
                self._settle(targets, err)
                self.queued = [t for t in self.queued if t not in targets]
                continue
            self._settle(targets, None)
            self.queued = [t for t in self.queued if t not in targets]
        self.async_update_listeners()
        await self.async_request_refresh()
