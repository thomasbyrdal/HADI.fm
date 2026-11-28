"""Register the Lovelace card as a frontend module.

Older community dashboard plugins lived in ``/config/www/community/``. This card
is part of the integration, so it is served from ``custom_components/difm_radio/www``
at ``/difm_radio/difm-radio-card.js``.

Important: do **not** fall back to ``add_extra_js_url`` while Lovelace is still
starting. That races the dashboard render and HA's scoped custom-element
registry, and surfaces as ``Custom element doesn't exist: difm-radio-card``.
Storage-mode installs must register a Lovelace Dashboard resource pointing at
the tiny loader (``difm-radio-card.js``), which waits for ``home-assistant``
before importing ``difm-radio-card.bundle.js``.
"""

from __future__ import annotations

import contextlib
import logging
from pathlib import Path
from typing import Any

from .const import (
    CARD_BUNDLE_FILENAME,
    CARD_FILENAME,
    DOMAIN,
    FRONTEND_URL_BASE,
    INTEGRATION_VERSION,
    PANEL_URL_PATH,
    SETTINGS_FILENAME,
)

_LOGGER = logging.getLogger(__name__)

_PATH_FLAG = f"{DOMAIN}_frontend_path"
_MODULE_FLAG = f"{DOMAIN}_frontend_module"
_PANEL_FLAG = f"{DOMAIN}_settings_panel"
_MAX_RESOURCE_WAITS = 24


def card_resource_path() -> str:
    """Return the unversioned URL path of the card."""

    return f"{FRONTEND_URL_BASE}/{CARD_FILENAME}"


def card_module_url() -> str:
    """Return the URL Home Assistant should load as a frontend module."""

    return f"{card_resource_path()}?v={INTEGRATION_VERSION}"


def settings_resource_path() -> str:
    """Return the unversioned URL path of the settings panel module."""

    return f"{FRONTEND_URL_BASE}/{SETTINGS_FILENAME}"


def settings_module_url() -> str:
    """Return the cache-busted settings panel module URL."""

    return f"{settings_resource_path()}?v={INTEGRATION_VERSION}"


def resource_url_path(url: str) -> str:
    """Strip a cache-busting query string from a resource URL.

    Args:
        url: Full Lovelace resource URL, possibly with ``?v=…``.

    Returns:
        Path portion before ``?``.
    """

    return str(url).split("?", 1)[0]


def is_our_card_resource(url: str) -> bool:
    """Return True if *url* points at this integration's card.

    Args:
        url: Lovelace resource URL to compare.
    """

    return resource_url_path(url) == card_resource_path()


def www_path() -> Path:
    """Return the on-disk directory that serves the card."""

    return Path(__file__).parent / "www"


def _www_static_status(path: Path) -> str | None:
    """Check that required www assets exist.

    Args:
        path: Absolute ``www`` directory under the integration package.

    Returns:
        Warning string if something is missing, otherwise ``None``.

    Intended to run via ``hass.async_add_executor_job``.
    """

    if not path.is_dir():
        return f"DI.FM Radio card directory is missing: {path}"
    card_file = path / CARD_FILENAME
    if not card_file.is_file():
        return f"DI.FM Radio card loader is missing: {card_file}"
    card_bundle = path / CARD_BUNDLE_FILENAME
    if not card_bundle.is_file():
        return f"DI.FM Radio card bundle is missing: {card_bundle}"
    settings_file = path / SETTINGS_FILENAME
    if not settings_file.is_file():
        return f"DI.FM Radio settings bundle is missing: {settings_file}"
    return None


async def async_register_frontend(hass) -> None:
    """Serve frontend assets, Lovelace card, and settings panel.

    Args:
        hass: Home Assistant instance. Safe to call more than once.
    """

    await _async_register_static_path(hass)
    if not hass.data.get(_PATH_FLAG):
        _LOGGER.warning(
            "DI.FM Radio static path is not ready yet; will keep retrying card registration"
        )
    await _async_register_card_module(hass)
    await _async_register_settings_panel(hass)


async def _async_register_static_path(hass) -> None:
    """Register ``/difm_radio`` as a static HTTP path once.

    Args:
        hass: Home Assistant instance.
    """

    if hass.data.get(_PATH_FLAG):
        return
    path = www_path()
    status = await hass.async_add_executor_job(_www_static_status, path)
    if status is not None:
        _LOGGER.warning("%s", status)
        return
    try:
        from homeassistant.components.http import StaticPathConfig

        await hass.http.async_register_static_paths(
            [StaticPathConfig(FRONTEND_URL_BASE, str(path), False)]
        )
    except RuntimeError:
        _LOGGER.debug("DI.FM Radio frontend path already registered")
    except Exception as err:  # noqa: BLE001
        _LOGGER.warning("Could not register DI.FM Radio static path: %s", err)
        return
    hass.data[_PATH_FLAG] = True
    _LOGGER.info("Serving DI.FM Radio frontend from %s", FRONTEND_URL_BASE)


async def _async_register_card_module(hass, attempt: int = 0) -> None:
    """Ensure a Lovelace module resource points at the card loader.

    Args:
        hass: Home Assistant instance.
        attempt: Retry counter while waiting for Lovelace to become ready.
    """

    if hass.data.get(_MODULE_FLAG):
        return
    if not hass.data.get(_PATH_FLAG):
        await _async_register_static_path(hass)
        if not hass.data.get(_PATH_FLAG):
            if attempt >= _MAX_RESOURCE_WAITS:
                _LOGGER.error(
                    "DI.FM Radio card file is not being served. Expected %s",
                    card_module_url(),
                )
                return
            _schedule_retry(hass, attempt)
            return

    lovelace = hass.data.get("lovelace")
    if lovelace is None:
        # Lovelace has not started yet. Wait — do not use add_extra_js_url here;
        # early extra JS races HA's scoped custom-element registry.
        if attempt >= _MAX_RESOURCE_WAITS:
            _LOGGER.error(
                "Lovelace was not available after waiting. Add a Dashboard resource "
                "of type module pointing at %s",
                card_module_url(),
            )
            return
        _LOGGER.debug(
            "Waiting for Lovelace before registering card (attempt %s/%s)",
            attempt + 1,
            _MAX_RESOURCE_WAITS,
        )
        _schedule_retry(hass, attempt)
        return

    mode = getattr(lovelace, "mode", None)
    if mode != "storage":
        _LOGGER.info(
            "Lovelace mode is %s; registering DI.FM Radio card via frontend extra JS",
            mode,
        )
        _register_extra_js_url(hass)
        return

    resources = getattr(lovelace, "resources", None)
    if resources is None:
        if attempt >= _MAX_RESOURCE_WAITS:
            _LOGGER.error(
                "Lovelace resources missing. Add a Dashboard resource of type module "
                "pointing at %s",
                card_module_url(),
            )
            return
        _schedule_retry(hass, attempt)
        return

    if not getattr(resources, "loaded", False):
        await _async_load_resources(resources)
    if not getattr(resources, "loaded", False):
        if attempt >= _MAX_RESOURCE_WAITS:
            _LOGGER.error(
                "Lovelace resources were not ready. Add a Dashboard resource of "
                "type module pointing at %s",
                card_module_url(),
            )
            return
        _schedule_retry(hass, attempt)
        return

    try:
        await _async_upsert_resource(resources)
    except Exception as err:  # noqa: BLE001
        _LOGGER.warning("Could not add the DI.FM Radio Lovelace resource: %s", err)
        return
    hass.data[_MODULE_FLAG] = True
    _LOGGER.info("Registered Lovelace card resource %s", card_module_url())


def _schedule_retry(hass, attempt: int) -> None:
    """Retry card resource registration after Lovelace finishes starting.

    Args:
        hass: Home Assistant instance.
        attempt: Current attempt index passed into the next registration call.
    """

    from homeassistant.helpers.event import async_call_later

    async_call_later(
        hass,
        5,
        lambda _now: hass.async_create_task(_async_register_card_module(hass, attempt + 1)),
    )


async def _async_load_resources(resources: Any) -> None:
    """Load stored Lovelace resources before creating items.

    Args:
        resources: Lovelace resource collection (storage mode).
    """

    if hasattr(resources, "async_get_info"):
        with contextlib.suppress(Exception):
            await resources.async_get_info()
            return
    if hasattr(resources, "async_load"):
        with contextlib.suppress(Exception):
            await resources.async_load()


async def _async_upsert_resource(resources: Any) -> None:
    """Create or update the Dashboard resource for this card.

    Args:
        resources: Loaded Lovelace resource collection.
    """

    url = card_module_url()
    items = list(resources.async_items())
    for item in items:
        if not isinstance(item, dict) or not is_our_card_resource(str(item.get("url", ""))):
            continue
        if item.get("url") != url:
            await resources.async_update_item(
                item["id"],
                {"res_type": "module", "url": url},
            )
            _LOGGER.info("Updated Lovelace card resource to %s", url)
        else:
            _LOGGER.debug("Lovelace card resource already current: %s", url)
        return
    await resources.async_create_item({"res_type": "module", "url": url})
    _LOGGER.info("Created Lovelace card resource %s", url)


def _register_extra_js_url(hass) -> None:
    """Fall back to frontend extra JS when Lovelace is not in storage mode.

    Args:
        hass: Home Assistant instance.
    """

    try:
        from homeassistant.components.frontend import add_extra_js_url

        add_extra_js_url(hass, card_module_url())
        hass.data[_MODULE_FLAG] = True
        _LOGGER.info("Registered DI.FM Radio extra JS module %s", card_module_url())
    except Exception as err:  # noqa: BLE001
        _LOGGER.warning(
            "Could not auto-register the DI.FM Radio card. Add a Lovelace resource "
            "of type module pointing at %s (%s)",
            card_module_url(),
            err,
        )


async def _async_register_settings_panel(hass) -> None:
    """Register the Configure / sidebar settings panel (admin only).

    Args:
        hass: Home Assistant instance.
    """

    if hass.data.get(_PANEL_FLAG):
        return
    if not hass.data.get(_PATH_FLAG):
        return

    try:
        from homeassistant.components.frontend import async_register_built_in_panel
    except Exception as err:  # noqa: BLE001
        _LOGGER.warning("Could not import frontend panel helpers: %s", err)
        return

    try:
        async_register_built_in_panel(
            hass,
            component_name="custom",
            sidebar_title="DI.FM Radio",
            sidebar_icon="mdi:radio",
            frontend_url_path=PANEL_URL_PATH,
            config={
                "_panel_custom": {
                    "name": "difm-radio-settings",
                    "embed_iframe": False,
                    "trust_external": False,
                    "js_url": settings_module_url(),
                    "module_url": settings_module_url(),
                }
            },
            require_admin=True,
            config_panel_domain=DOMAIN,
        )
    except ValueError:
        # Panel already registered (reload / reauth).
        hass.data[_PANEL_FLAG] = True
        return
    except Exception as err:  # noqa: BLE001
        _LOGGER.warning("Could not register DI.FM Radio settings panel: %s", err)
        return

    hass.data[_PANEL_FLAG] = True
    _LOGGER.info("Registered DI.FM Radio settings panel at /%s", PANEL_URL_PATH)
