"""DI.FM Radio integration for Home Assistant."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from .const import CONF_LISTEN_KEY, DOMAIN

if TYPE_CHECKING:
    from homeassistant.config_entries import ConfigEntry
    from homeassistant.core import HomeAssistant

    from .playback import DifmRadioRuntime

    type DifmRadioConfigEntry = ConfigEntry[DifmRadioRuntime]

_LOGGER = logging.getLogger(__name__)

try:
    from homeassistant.helpers import config_validation as cv
except ImportError:  # pragma: no cover - unit tests without Home Assistant installed
    cv = None

# Top-level assignment satisfies hassfest; real schema applies when HA is installed.
CONFIG_SCHEMA = (
    cv.config_entry_only_config_schema(DOMAIN) if cv is not None else {}
)

__all__ = [
    "CONFIG_SCHEMA",
    "DOMAIN",
    "async_reload_entry",
    "async_setup",
    "async_setup_entry",
    "async_unload_entry",
]


async def async_setup(hass, _config) -> bool:
    """Register the Lovelace card and websocket API before config entries load.

    Args:
        hass: Home Assistant instance.
        _config: YAML config (unused; config-entry only).

    Returns:
        Always ``True`` when registration completes.
    """

    from .frontend import async_register_frontend
    from .websocket_api import async_register_websocket_api

    await async_register_frontend(hass)
    async_register_websocket_api(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up DI.FM Radio from a config entry.

    Args:
        hass: Home Assistant instance.
        entry: Config entry that holds the listen key and options.

    Returns:
        ``True`` when platforms and services are ready.

    Raises:
        ConfigEntryAuthFailed: Missing or rejected listen key.
        ConfigEntryNotReady: Temporary API connectivity failure.
    """

    from homeassistant.const import Platform
    from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
    from homeassistant.helpers.aiohttp_client import async_get_clientsession

    from .activity import ActivityTracker
    from .coordinator import DifmRadioCoordinator
    from .exceptions import CannotConnectError, InvalidListenKeyError, InvalidResponseError
    from .frontend import async_register_frontend
    from .media_player import HomeAssistantSpeakerPort
    from .playback import DifmRadioRuntime, RadioController
    from .provider import AudioAddictClient, describe_request_error
    from .services import async_setup_services
    from .websocket_api import async_register_websocket_api

    listen_key = str(entry.data.get(CONF_LISTEN_KEY, "")).strip()
    if not listen_key:
        raise ConfigEntryAuthFailed("Listen key is missing")

    activity = ActivityTracker()
    activity.note("setup_entry_start")
    client = AudioAddictClient(async_get_clientsession(hass), listen_key)
    try:
        await client.async_validate_listen_key(listen_key)
    except InvalidListenKeyError as err:
        activity.warn_with_context("Listen key rejected during setup")
        raise ConfigEntryAuthFailed("Listen key rejected") from err
    except (CannotConnectError, InvalidResponseError) as err:
        detail = describe_request_error(err)
        activity.warn_with_context("Listen key validation unreachable: %s", detail)
        raise ConfigEntryNotReady(detail) from err

    await async_register_frontend(hass)
    async_register_websocket_api(hass)
    coordinator = DifmRadioCoordinator(hass, entry, client, activity=activity)
    await coordinator.async_config_entry_first_refresh()
    controller = RadioController(
        client, HomeAssistantSpeakerPort(hass), activity=activity
    )
    entry.runtime_data = DifmRadioRuntime(
        coordinator=coordinator,
        controller=controller,
        activity=activity,
    )
    platforms = [Platform.MEDIA_PLAYER, Platform.SENSOR]
    await hass.config_entries.async_forward_entry_setups(entry, platforms)
    await async_setup_services(hass)
    entry.async_on_unload(entry.add_update_listener(async_update_listener))
    activity.note(
        "setup_entry_ready",
        f"{len(coordinator.data.stations)} stations",
    )
    return True


async def async_update_listener(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Apply options/data updates without tearing down an owned playback session.

    Args:
        hass: Home Assistant instance.
        entry: Updated config entry.
    """

    runtime = entry.runtime_data
    if runtime.activity is not None:
        runtime.activity.note("options_listener")
    listen_key = str(entry.data.get(CONF_LISTEN_KEY, "")).strip()
    runtime.coordinator.client.set_listen_key(listen_key)
    if runtime.entity is not None:
        runtime.entity.async_on_options_update()
    if runtime.favourites_entity is not None:
        runtime.favourites_entity.async_on_options_update()


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry and stop a session we still own.

    Args:
        hass: Home Assistant instance.
        entry: Config entry being removed or reloaded.

    Returns:
        ``True`` when platforms unloaded successfully.
    """

    from homeassistant.const import Platform

    from .services import async_unload_services

    runtime = getattr(entry, "runtime_data", None)
    if runtime is not None:
        if runtime.activity is not None:
            runtime.activity.note("unload_entry")
        await runtime.controller.async_stop()
    unloaded = await hass.config_entries.async_unload_platforms(
        entry, [Platform.MEDIA_PLAYER, Platform.SENSOR]
    )
    remaining = [
        item
        for item in hass.config_entries.async_entries(DOMAIN)
        if item.entry_id != entry.entry_id and getattr(item, "runtime_data", None) is not None
    ]
    if unloaded and not remaining and hass.data.get(f"{DOMAIN}_services"):
        async_unload_services(hass)
    return unloaded


async def async_reload_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Reload the config entry after reauth.

    Args:
        hass: Home Assistant instance.
        entry: Config entry to reload.
    """

    await hass.config_entries.async_reload(entry.entry_id)
