"""Constance-backed runtime settings wrapper for nautobot_aci_models."""

from __future__ import annotations

from typing import Any

from django.conf import settings as django_settings
from nautobot.apps.config import get_app_settings_or_config

APP_NAME = "nautobot_aci_models"

SETTING_DEFAULTS: dict[str, Any] = {
    "collection_enabled": False,
    "deploy_enabled": False,
    "require_approval": False,
    "endpoint_sampling": False,
    "snapshot_full_hours": 48,
    "snapshot_retention_days": 30,
    "sample_retention_hours": 24,
    "dashboard_page_size": 50,
}

SETTING_BOUNDS: dict[str, tuple[int, int]] = {
    "snapshot_full_hours": (1, 336),
    "snapshot_retention_days": (1, 365),
    "sample_retention_hours": (1, 24),
    "dashboard_page_size": (10, 100),
}


def get_setting(name: str) -> Any:
    """Return a runtime setting value with fallback defaults and bounds enforcement.

    Args:
        name: Setting key declared in ``SETTING_DEFAULTS``.

    Returns:
        Normalized setting value.
    """
    if name not in SETTING_DEFAULTS:
        raise KeyError(f"Unknown nautobot_aci_models setting: {name}")
    default = SETTING_DEFAULTS[name]
    try:
        value = get_app_settings_or_config(APP_NAME, name, fallback=default)
    except Exception:  # pylint: disable=broad-exception-caught
        value = default
    if value is None:
        return default
    if isinstance(default, bool):
        if isinstance(value, str):
            return value.strip().lower() in {"1", "true", "yes", "on"}
        return bool(value)
    if name in SETTING_BOUNDS:
        low, high = SETTING_BOUNDS[name]
        try:
            int_val = int(value)
        except (TypeError, ValueError):
            return default
        return max(low, min(high, int_val))
    return value


def set_setting(name: str, value: Any) -> Any:
    """Persist a runtime setting value in Constance after validation.

    Args:
        name: Setting key declared in ``SETTING_DEFAULTS``.
        value: Desired value.

    Returns:
        Normalized stored value.
    """
    validated = validate_setting_value(name, value)
    from constance import config as constance_config  # pylint: disable=import-outside-toplevel

    setattr(constance_config, f"{APP_NAME}__{name}", validated)
    return validated


def validate_setting_value(name: str, value: Any) -> Any:
    """Validate and coerce a single runtime setting value.

    Args:
        name: Setting key name.
        value: Candidate value.

    Returns:
        Coerced value within documented bounds.
    """
    if name not in SETTING_DEFAULTS:
        raise ValueError(f"Unknown setting: {name}")
    default = SETTING_DEFAULTS[name]
    if isinstance(default, bool):
        if isinstance(value, bool):
            return value
        if isinstance(value, str) and value.strip().lower() in {"true", "false", "1", "0", "yes", "no", "on", "off"}:
            return value.strip().lower() in {"true", "1", "yes", "on"}
        raise ValueError(f"{name} must be a boolean.")
    if name in SETTING_BOUNDS:
        if isinstance(value, bool):
            raise ValueError(f"{name} must be an integer.")
        try:
            int_val = int(value)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"{name} must be an integer.") from exc
        low, high = SETTING_BOUNDS[name]
        if int_val < low or int_val > high:
            raise ValueError(f"{name} must be between {low} and {high}.")
        return int_val
    return value


def get_all_settings() -> dict[str, Any]:
    """Return all app runtime settings as a dictionary.

    Returns:
        Mapping of setting key to normalized value.
    """
    return {key: get_setting(key) for key in SETTING_DEFAULTS}


def reset_all_settings() -> None:
    """Reset all app Constance settings back to documented defaults."""
    for key, default in SETTING_DEFAULTS.items():
        set_setting(key, default)


def get_pinned_plugins_config_keys() -> list[str]:
    """Return any app setting keys currently pinned in ``PLUGINS_CONFIG``.

    Returns:
        Sorted list of setting keys pinned in ``settings.PLUGINS_CONFIG``.
    """
    plugins_config = getattr(django_settings, "PLUGINS_CONFIG", {}) or {}
    app_cfg = plugins_config.get(APP_NAME, {}) or {}
    if not isinstance(app_cfg, dict):
        return []
    return sorted(key for key in app_cfg if key in SETTING_DEFAULTS)
