"""Pure-Python vendor adapter registry for APIC, NDO, and Unified ND."""

from __future__ import annotations

from nautobot_aci_models.adapters.apic import (
    ALL_KNOWN_APIC_CLASSES,
    APIC_DATASET_CLASSES,
    OPT_IN_APIC_CLASSES,
    ApicAdapter,
)
from nautobot_aci_models.adapters.base import (
    REDACTED_PLACEHOLDER,
    BaseVendorAdapter,
    DecodedObservation,
    IntentProjection,
    RenderResult,
    VendorOperation,
    redact_structure,
    redact_text,
)
from nautobot_aci_models.adapters.nd import ND_4_2_OPENAPI_OPERATIONS, NdAdapter
from nautobot_aci_models.adapters.ndo import NDO_OPENAPI_OPERATIONS, NdoAdapter
from nautobot_aci_models.choices import AdapterProfileChoices


def get_adapter(profile_id: str) -> BaseVendorAdapter:
    """Return an instantiated pure-Python adapter for ``profile_id``.

    Args:
        profile_id: Registered profile identifier (e.g. ``apic-6.1``, ``apic-6.2``, ``ndo-4.4``, ``nd-4.2.1``).

    Returns:
        Instantiated ``BaseVendorAdapter`` subclass.
    """
    if profile_id == AdapterProfileChoices.APIC_6_1:
        return ApicAdapter(profile_id=AdapterProfileChoices.APIC_6_1)
    if profile_id == AdapterProfileChoices.APIC_6_2:
        return ApicAdapter(profile_id=AdapterProfileChoices.APIC_6_2)
    if profile_id == AdapterProfileChoices.NDO_4_4:
        return NdoAdapter()
    if profile_id == AdapterProfileChoices.ND_4_2:
        return NdAdapter()
    raise ValueError(f"Unsupported adapter profile '{profile_id}'.")


__all__ = (
    "ALL_KNOWN_APIC_CLASSES",
    "APIC_DATASET_CLASSES",
    "ApicAdapter",
    "BaseVendorAdapter",
    "DecodedObservation",
    "ND_4_2_OPENAPI_OPERATIONS",
    "IntentProjection",
    "NDO_OPENAPI_OPERATIONS",
    "NdAdapter",
    "NdoAdapter",
    "OPT_IN_APIC_CLASSES",
    "REDACTED_PLACEHOLDER",
    "RenderResult",
    "VendorOperation",
    "get_adapter",
    "redact_structure",
    "redact_text",
)
