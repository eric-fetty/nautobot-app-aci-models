"""Shared abstract base models and validators for nautobot_aci_models."""

from __future__ import annotations

from typing import Any

from django.core.exceptions import ValidationError
from django.db import models
from nautobot.apps.models import PrimaryModel, StatusField
from nautobot.extras.models import Status

from nautobot_aci_models.choices import AuthorityChoices
from nautobot_aci_models.intent.canonical import (
    CanonicalCodecError,
    canonical_json_str,
    compute_key_digest,
    make_slug_key,
    normalize_ip_address,
    normalize_ip_interface,
    normalize_mac_address,
    normalize_strict_prefix,
    validate_aci_name,
    validate_slug_key,
)

DEFAULT_STATUS = "Active"


def clean_aci_name(value: str, field_name: str = "name", allow_empty: bool = False) -> str:
    """Validate an ACI name field and convert codec errors to Django ``ValidationError``.

    Args:
        value: Candidate string.
        field_name: Model field name.
        allow_empty: Whether empty strings are permitted.

    Returns:
        Validated name preserving original case.
    """
    try:
        return validate_aci_name(value, field_name=field_name, allow_empty=allow_empty)
    except CanonicalCodecError as exc:
        raise ValidationError({field_name: str(exc)}) from exc


def clean_slug_key(value: str, field_name: str = "key") -> str:
    """Validate an immutable lowercase ASCII slug key.

    Args:
        value: Candidate slug string.
        field_name: Model field name.

    Returns:
        Validated slug string.
    """
    try:
        return validate_slug_key(value, field_name=field_name)
    except CanonicalCodecError as exc:
        raise ValidationError({field_name: str(exc)}) from exc


def clean_ip_interface(value: str, field_name: str) -> str:
    """Normalize an IP interface string preserving host bits.

    Args:
        value: Candidate IP/mask string.
        field_name: Model field name.

    Returns:
        Canonical IP interface string.
    """
    try:
        return normalize_ip_interface(value)
    except CanonicalCodecError as exc:
        raise ValidationError({field_name: str(exc)}) from exc


def clean_strict_prefix(value: str, field_name: str) -> str:
    """Normalize a strict CIDR network prefix.

    Args:
        value: Candidate CIDR string.
        field_name: Model field name.

    Returns:
        Canonical strict CIDR prefix string.
    """
    try:
        return normalize_strict_prefix(value)
    except CanonicalCodecError as exc:
        raise ValidationError({field_name: str(exc)}) from exc


def clean_ip_address(value: str, field_name: str) -> str:
    """Normalize a bare IPv4/IPv6 address.

    Args:
        value: Candidate bare IP string.
        field_name: Model field name.

    Returns:
        Canonical IP address string.
    """
    try:
        return normalize_ip_address(value)
    except CanonicalCodecError as exc:
        raise ValidationError({field_name: str(exc)}) from exc


def clean_mac_address(value: str, field_name: str) -> str:
    """Normalize a MAC address to canonical colon-separated lowercase hex.

    Args:
        value: Candidate MAC string.
        field_name: Model field name.

    Returns:
        Canonical MAC address string.
    """
    try:
        return normalize_mac_address(value)
    except CanonicalCodecError as exc:
        raise ValidationError({field_name: str(exc)}) from exc


def ensure_same_fabric(fabric_id: Any, other: Any, field_name: str) -> None:
    """Verify a related object belongs to the exact same Fabric scope.

    Args:
        fabric_id: Expected Fabric UUID.
        other: Related model instance (or None).
        field_name: Field name for error attribution.
    """
    if other is None:
        return
    # On the fabric itself, "fabric_id" is the number that APIC gave it.
    other_fabric_id = other.pk if other.__class__.__name__ == "Fabric" else getattr(other, "fabric_id", None)
    if fabric_id and other_fabric_id and other_fabric_id != fabric_id:
        raise ValidationError({field_name: "Referenced object must belong to the same Fabric scope."})


def ensure_same_orchestrator(orchestrator_id: Any, other: Any, field_name: str) -> None:
    """Verify a related object belongs to the exact same Orchestrator scope.

    Args:
        orchestrator_id: Expected Orchestrator UUID.
        other: Related model instance (or None).
        field_name: Field name for error attribution.
    """
    if other is None:
        return
    other_orch_id = getattr(other, "orchestrator_id", None)
    if other_orch_id is None and other.__class__.__name__ == "Orchestrator":
        other_orch_id = other.pk
    if orchestrator_id and other_orch_id and other_orch_id != orchestrator_id:
        raise ValidationError({field_name: "Referenced object must belong to the same Orchestrator scope."})


def in_different_contexts(first_id: Any, second_id: Any) -> bool:
    """Return True when two VRFs are known and differ. Discovered records can lack one, which proves nothing.

    Args:
        first_id: UUID of a VRF context, or ``None``.
        second_id: UUID of a VRF context, or ``None``.
    """
    return bool(first_id and second_id and first_id != second_id)


def ensure_exactly_one(values: dict[str, Any], message: str) -> str:
    """Verify that exactly one nullable-alternative reference/field is populated.

    Args:
        values: Mapping of field_name -> value.
        message: Error message on violation.

    Returns:
        Name of the single populated field.
    """
    present = [k for k, v in values.items() if v is not None]
    if len(present) != 1:
        raise ValidationError(message)
    return present[0]


class AciIntentModel(PrimaryModel):
    """Abstract base for all ACI intent models with canonical key digest and authority tracking."""

    description = models.CharField(max_length=255, blank=True, default="", verbose_name="Description")
    authority = models.CharField(
        max_length=20,
        choices=AuthorityChoices,
        default=AuthorityChoices.LOCAL,
        db_index=True,
        verbose_name="Authority",
    )
    canonical_key = models.TextField(editable=False, default="", verbose_name="Canonical Key")
    key_digest = models.CharField(max_length=64, editable=False, db_index=True, default="", verbose_name="Key Digest")

    intent_type: str = ""
    # Name of the parent that a key is unique within, or empty when it is unique everywhere.
    scope_field: str = ""
    # Fields that a slug key is made from when it is left out. Empty for models without one.
    key_source: tuple[str, ...] = ()
    # Set on an instance by workflows that keep mirrored records in step with a controller.
    allow_managed_write = False

    class Meta:
        """Meta attributes."""

        abstract = True

    def get_intent_key(self) -> list[Any]:
        """Return the portable ``nautobot-aci/intent/v1`` key array for this instance.

        Returns:
            Canonical key list ``[Type, part_1, ...]``.
        """
        raise NotImplementedError

    def sync_derived_scope(self) -> None:
        """Populate server-derived scope FKs (``fabric`` or ``orchestrator``) from parent objects."""

    def fill_key(self) -> None:
        """Make the key of a new record from its name, and number it when a sibling has it, as Nautobot's slugs do.

        This can't be left to ``AutoSlugField``, which fills the key while saving: the canonical identity is
        computed from the key, and is validated before that.
        """
        if not self.key_source or self.key or not self._state.adding:
            return
        base = make_slug_key(" ".join(str(getattr(self, name) or "") for name in self.key_source))
        if not base:
            return
        siblings = type(self).objects.all()
        if self.scope_field:
            siblings = siblings.filter(**{self.scope_field: getattr(self, f"{self.scope_field}_id")})
        taken = set(siblings.values_list("key", flat=True))
        key, number = base, 1
        while key in taken:
            number += 1
            key = make_slug_key(base, suffix=f"-{number}")
        self.key = key

    def _clean_key(self) -> None:
        """Fill a key that was left out, then validate it."""
        self.fill_key()
        if not self.key and self._state.adding:
            names = " and ".join(str(self._meta.get_field(name).verbose_name) for name in self.key_source)
            raise ValidationError(
                {"key": f"Enter a key. None can be made from the {names}: it has no letters A-Z or digits."}
            )
        self.key = clean_slug_key(self.key, "key")

    def compute_canonical_identity(self) -> tuple[str, str]:
        """Compute ``(canonical_key_json, sha256_key_digest)`` for this instance.

        Returns:
            Tuple of canonical JSON string and 64-char SHA-256 hex digest.
        """
        key = self.get_intent_key()
        return canonical_json_str(key), compute_key_digest(key)

    def _validate_immutability_and_digest(self) -> None:
        """Reject scope/identity mutation on existing objects and check digest collisions."""
        self.sync_derived_scope()
        canonical_str, digest = self.compute_canonical_identity()
        self.canonical_key = canonical_str
        self.key_digest = digest

        if self.pk:
            existing = self.__class__.objects.filter(pk=self.pk).first()
            if existing is not None:
                if existing.authority != AuthorityChoices.LOCAL and not self.allow_managed_write:
                    raise ValidationError(
                        f"This record has authority '{existing.authority}' and is read-only. "
                        "Change it by deploying a change, or put Nautobot in charge of its tenant first."
                    )
                if existing.key_digest and existing.key_digest != digest:
                    raise ValidationError("Identity key and parent scope cannot be modified after creation.")
                # On the fabric itself, "fabric_id" is the number that APIC gave it.
                if hasattr(self, "fabric") and existing.fabric_id != self.fabric_id:
                    raise ValidationError({"fabric": "Fabric scope cannot be changed after creation."})
                if hasattr(self, "orchestrator_id") and existing.orchestrator_id != self.orchestrator_id:
                    raise ValidationError({"orchestrator": "Orchestrator scope cannot be changed after creation."})

        conflict = self.__class__.objects.filter(key_digest=digest).exclude(pk=self.pk).first()
        if conflict is not None:
            if conflict.canonical_key == canonical_str:
                raise ValidationError(f"A {self._meta.verbose_name} with key {canonical_str} already exists.")
            raise ValidationError("SHA-256 key digest collision detected against a different canonical key.")

    def clean_fields(self, exclude: Any = None) -> None:
        """Populate derived scope FKs and the key before Django non-null field validation."""
        self.sync_derived_scope()
        if self.key_source:
            self._clean_key()
        super().clean_fields(exclude=exclude)

    def clean(self) -> None:
        """Run shared scope derivation, identity immutability, and collision checks."""
        super().clean()
        self._validate_immutability_and_digest()

    def save(self, *args: Any, **kwargs: Any) -> None:
        """Ensure derived scope and canonical key digest are always synchronized on save."""
        self.sync_derived_scope()
        self.fill_key()
        if not self.key_digest or not self.canonical_key:
            self.canonical_key, self.key_digest = self.compute_canonical_identity()
        super().save(*args, **kwargs)


class AciRootModel(AciIntentModel):  # pylint: disable=abstract-method
    """Abstract base for root intent models (``Fabric`` and ``Orchestrator``) carrying Status."""

    status = StatusField(verbose_name="Status")

    class Meta:
        """Meta attributes."""

        abstract = True

    def _fill_status(self) -> None:
        """Make a new root Active unless its creator chose otherwise. Design documents, for one, carry no status."""
        if self.status_id is None and self._state.adding:
            self.status = Status.objects.get_for_model(type(self)).filter(name=DEFAULT_STATUS).first()

    def clean_fields(self, exclude: Any = None) -> None:
        """Fill the status before it is checked for being empty."""
        self._fill_status()
        super().clean_fields(exclude=exclude)

    def save(self, *args: Any, **kwargs: Any) -> None:
        """Fill the status of records that are saved without validation too."""
        self._fill_status()
        super().save(*args, **kwargs)


class AciFabricScopedModel(AciIntentModel):  # pylint: disable=abstract-method
    """Abstract base for every Fabric-scoped intent record."""

    scope_field = "fabric"

    fabric = models.ForeignKey(
        to="nautobot_aci_models.Fabric",
        on_delete=models.PROTECT,
        related_name="%(class)ss",
        db_index=True,
        verbose_name="Fabric",
    )

    class Meta:
        """Meta attributes."""

        abstract = True


class AciAliasModel(AciFabricScopedModel):  # pylint: disable=abstract-method
    """Abstract base for fabric records that APIC lets people give a second name."""

    alias = models.CharField(max_length=255, blank=True, default="", verbose_name="Alias")

    class Meta:
        """Meta attributes."""

        abstract = True


class AciOrchestratorScopedModel(AciIntentModel):  # pylint: disable=abstract-method
    """Abstract base for every Orchestrator-scoped intent record."""

    scope_field = "orchestrator"

    orchestrator = models.ForeignKey(
        to="nautobot_aci_models.Orchestrator",
        on_delete=models.PROTECT,
        related_name="%(class)ss",
        db_index=True,
        verbose_name="Orchestrator",
    )

    class Meta:
        """Meta attributes."""

        abstract = True
