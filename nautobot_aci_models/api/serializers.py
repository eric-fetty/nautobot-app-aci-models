"""DRF ModelSerializers and workflow serializers for nautobot_aci_models."""

from __future__ import annotations

from typing import Any

from nautobot.apps.api import NautobotModelSerializer
from rest_framework import serializers

from nautobot_aci_models.choices import AdapterProfileChoices
from nautobot_aci_models.intent.canonical import (
    CanonicalCodecError,
    normalize_ip_address,
    normalize_ip_interface,
    normalize_mac_address,
    normalize_strict_prefix,
)
from nautobot_aci_models.intent.registry import validate_record_key
from nautobot_aci_models.models import AccessPath
from nautobot_aci_models.registry_meta import MODEL_ROUTE_SPECS, ModelRouteSpec

_NORMALIZED_FIELD_FNS = {
    "address_with_mask": normalize_ip_interface,
    "local_ip": normalize_ip_interface,
    "prefix": normalize_strict_prefix,
    "neighbor_prefix": normalize_strict_prefix,
    "cidr": normalize_strict_prefix,
    "tep": normalize_ip_address,
    "virtual_tep": normalize_ip_address,
    "router_id": normalize_ip_address,
    "peer_ip": normalize_ip_address,
    "remote_address": normalize_ip_address,
    "gateway": normalize_ip_address,
    "mac": normalize_mac_address,
}


class AciBaseModelSerializer(NautobotModelSerializer):  # pylint: disable=nb-no-model-found
    """Base serializer normalizing constrained network fields before DRF max_length validation."""

    def to_internal_value(self, data: Any) -> Any:
        """Canonicalize IP, CIDR, and MAC strings prior to DRF field validation."""
        if isinstance(data, dict):
            mutable = dict(data)
            for fname, norm_fn in _NORMALIZED_FIELD_FNS.items():
                if fname in mutable and isinstance(mutable[fname], str) and mutable[fname].strip():
                    try:
                        mutable[fname] = norm_fn(mutable[fname])
                    except CanonicalCodecError as exc:
                        raise serializers.ValidationError({fname: str(exc)}) from exc
            data = mutable
        return super().to_internal_value(data)


def _build_serializer_for_spec(spec: ModelRouteSpec) -> type[AciBaseModelSerializer]:
    """Build a ``NautobotModelSerializer`` explicitly excluding internal computed digest columns.

    Args:
        spec: ``ModelRouteSpec``.

    Returns:
        Concrete serializer subclass.
    """
    model_cls = spec.model
    read_only_names = ["id", "created", "last_updated"]
    for hidden in (
        "authority",
        "canonical_key",
        "key_digest",
        "path_key",
        "endpoint_a",
        "endpoint_b",
        "target_key",
        "scope_key",
        "kind",
    ):
        if hasattr(model_cls, hidden) and hidden in (
            "authority",
            "canonical_key",
            "key_digest",
            "path_key",
            "endpoint_a",
            "endpoint_b",
            "target_key",
            "scope_key",
        ):
            read_only_names.append(hidden)

    meta_cls = type(
        "Meta",
        (),
        {
            "model": model_cls,
            "fields": "__all__",
            "read_only_fields": tuple(read_only_names),
        },
    )
    attrs = {
        "__module__": __name__,
        "__doc__": f"REST serializer for {model_cls._meta.verbose_name}.",
        "Meta": meta_cls,
    }
    if model_cls is AccessPath:
        attrs["port_label"] = serializers.CharField(read_only=True)
    return type(f"{model_cls.__name__}Serializer", (AciBaseModelSerializer,), attrs)


SERIALIZERS_BY_MODEL: dict[type, type[AciBaseModelSerializer]] = {}
for _spec in MODEL_ROUTE_SPECS:
    _ser_cls = _build_serializer_for_spec(_spec)
    SERIALIZERS_BY_MODEL[_spec.model] = _ser_cls
    globals()[_ser_cls.__name__] = _ser_cls


class _ReadOnlyRequestSerializer(serializers.Serializer):
    """Base input-only DRF serializer for workflow POST bodies."""

    def create(self, validated_data: Any) -> Any:
        """Return validated data for input-only workflow serializers."""
        return validated_data

    def update(self, instance: Any, validated_data: Any) -> Any:
        """Return validated data for input-only workflow serializers."""
        del instance
        return validated_data


class _RecordKeyField(serializers.JSONField):
    """Canonical ``[Type, part, ...]`` record key."""

    def to_internal_value(self, data: Any) -> Any:
        """Validate and normalize one record key."""
        try:
            return validate_record_key(super().to_internal_value(data))
        except CanonicalCodecError as exc:
            raise serializers.ValidationError(str(exc)) from exc


class PlanPreviewRequestSerializer(_ReadOnlyRequestSerializer):
    """Input serializer for ``POST plans/preview/``."""

    document = serializers.JSONField(required=False, allow_null=True)
    recipe = serializers.CharField(required=False, allow_blank=True, default="")
    recipe_args = serializers.JSONField(required=False, default=dict)
    base_revision = serializers.CharField(required=False, allow_blank=True, default="")
    request_id = serializers.UUIDField(required=False, allow_null=True)


class PlanCommitRequestSerializer(_ReadOnlyRequestSerializer):
    """Input serializer for ``POST plans/{id}/commit/``."""

    digest = serializers.CharField(max_length=64)
    request_id = serializers.UUIDField(required=False, allow_null=True)


class ExportRequestSerializer(_ReadOnlyRequestSerializer):
    """Input serializer for ``POST exports/``."""

    root = serializers.ListField(child=serializers.CharField(), min_length=2, max_length=2)
    scoped_keys = serializers.ListField(child=_RecordKeyField(), required=False, allow_null=True)
    format = serializers.ChoiceField(
        choices=("intent-v1", "apic-plan-v1", "ndo-plan-v1", "nd-plan-v1"),
        default="intent-v1",
    )
    adapter_profile = serializers.ChoiceField(
        choices=AdapterProfileChoices.CHOICES, required=False, allow_blank=True, default=""
    )
    request_id = serializers.UUIDField(required=False, allow_null=True)

    def validate(self, attrs: Any) -> Any:
        """Reject an adapter profile that belongs to a different export format."""
        profile, export_format = attrs.get("adapter_profile"), attrs["format"]
        if profile and export_format != "intent-v1" and not profile.startswith(export_format.split("-", 1)[0] + "-"):
            raise serializers.ValidationError({"adapter_profile": f"Profile does not match format '{export_format}'."})
        return attrs


class SourceTestRequestSerializer(_ReadOnlyRequestSerializer):
    """Input serializer for ``POST sources/{id}/test/``."""

    request_id = serializers.UUIDField(required=False, allow_null=True)


class SourceCollectRequestSerializer(_ReadOnlyRequestSerializer):
    """Input serializer for ``POST sources/{id}/collect/``."""

    datasets = serializers.ListField(child=serializers.CharField(), required=False, default=list)
    scope_key = serializers.CharField(required=False, default="all", max_length=255)
    request_id = serializers.UUIDField(required=False, allow_null=True)


class AdoptionPreviewRequestSerializer(_ReadOnlyRequestSerializer):
    """Input serializer for ``POST runs/{id}/adoption-preview/``."""

    record_keys = serializers.ListField(child=_RecordKeyField(), required=False, default=list, max_length=1000)
    fields = serializers.ListField(child=serializers.CharField(), required=False, default=list)
    mode = serializers.ChoiceField(choices=("track", "adopt"), default="track")
    request_id = serializers.UUIDField(required=False, allow_null=True)
