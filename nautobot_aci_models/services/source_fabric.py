"""Give a discovery source its fabric and its cluster identity the first time it reaches a controller."""

from __future__ import annotations

from typing import Any

from django.core.exceptions import ValidationError
from django.db import IntegrityError, connection, transaction
from django.db.models import Q
from django.utils import timezone
from nautobot.dcim.models import Controller
from nautobot.extras.models import Status

from nautobot_aci_models.intent.canonical import make_slug_key
from nautobot_aci_models.models import Fabric, Finding, Source, SyncRun
from nautobot_aci_models.permissions import has_model_perm, user_can_access_object
from nautobot_aci_models.services.transport import TransportError

CREATED = "created"
LINKED = "linked"


class SourceFabricError(TransportError):
    """Raised when an APIC answered, but its source cannot be given a fabric.

    ``message`` can name fabrics and sources, and only ones that the requesting user may view.
    ``public_message`` names nothing, so it is safe to store on a run that other people can open.
    """

    def __init__(self, code: str, public_message: str, detail: str = "") -> None:
        """Keep the part without names separately."""
        super().__init__(code, f"{public_message} {detail}".strip())
        self.public_message = public_message


def bind_source(user: Any, source: Source, remote: dict[str, Any]) -> str:
    """Settle which fabric and cluster a source belongs to. Later connections change nothing.

    - An APIC source without a fabric gets the one that is clearly the same, or a new one.
    - A blank expected identity becomes the identity that answered, so the source cannot drift to another cluster.
    - The fabric is linked to the controller of the source's integration when both are still free.

    Args:
        user: User whose permissions apply.
        source: Source that was just connected. It is updated in place.
        remote: Verified result of ``test_connection()``.

    Returns:
        ``CREATED`` or ``LINKED`` when the source got a fabric, otherwise an empty string.

    Raises:
        SourceFabricError: When the fabric is not clear, or the user may not use or add it.
        TransportError: When another run tied the source to a different cluster in the meantime.
    """
    identity = str(remote.get("identity") or "").strip()
    is_first = source.last_tested_at is None and source.last_success_at is None
    if not (is_first or source.awaits_fabric or (identity and not source.expected_remote_identity)):
        return ""
    action = ""
    with transaction.atomic():
        # Parallel first runs of one source wait here, and then find the work done.
        locked = _lock(Source).get(pk=source.pk)
        if identity and locked.expected_remote_identity not in ("", identity):
            raise TransportError("IDENTITY_MISMATCH", "Remote cluster identity did not match expected source identity.")
        changed = []
        controllers = _controllers(locked)
        if locked.awaits_fabric:
            locked.fabric, action = _find_or_create(user, locked, identity, remote, controllers)
            changed.append("fabric")
        if action != CREATED and locked.fabric is not None:
            _link_controller(user, locked.fabric, controllers)
        if identity and not locked.expected_remote_identity:
            locked.expected_remote_identity = identity
            changed.append("expected_remote_identity")
        if changed:
            locked.save(update_fields=[*changed, "last_updated"])
        if action:
            # Earlier failed runs had no fabric, so the fabric's permissions did not cover them.
            now = timezone.now()
            SyncRun.objects.filter(source=locked, fabric=None).update(fabric=locked.fabric, last_updated=now)
            Finding.objects.filter(sync_run__source=locked, fabric=None).update(fabric=locked.fabric, last_updated=now)
    source.fabric = locked.fabric
    source.expected_remote_identity = locked.expected_remote_identity
    return action


def _lock(model: type) -> Any:
    """Return a queryset that locks its rows, but still lets others add records that refer to them."""
    return model.objects.select_for_update(no_key=connection.features.has_select_for_no_key_update)


def _controllers(source: Source) -> list[Controller]:
    """Return the Nautobot controllers that use the source's integrations.

    The integration is enough to tell. A controller has either a device or, for a cluster, a redundancy group.
    """
    integrations = [source.primary_integration_id, *source.peer_integrations.values_list("pk", flat=True)]
    return list(Controller.objects.filter(external_integration__in=[pk for pk in integrations if pk]))


def _find_or_create(
    user: Any, source: Source, identity: str, remote: dict[str, Any], controllers: list[Controller]
) -> tuple[Fabric, str]:
    """Return the fabric of an APIC, and whether it was created or linked."""
    if not make_slug_key(identity):
        raise SourceFabricError(
            "FABRIC_UNKNOWN",
            "The APIC did not report a usable name for its fabric. Edit the source and choose a fabric.",
        )
    reason = ""
    for _attempt in range(2):
        matches = matching_fabrics(identity, controllers)
        if matches:
            return _check_match(user, source, matches, remote, controllers), LINKED
        try:
            with transaction.atomic():
                return _create(user, identity, remote, controllers), CREATED
        except ValidationError as exc:
            reason = " ".join(exc.messages)
        except IntegrityError:
            # Another source created the same fabric after the search. The next search finds it.
            reason = "Another job added a fabric with the same key at the same time."
    raise SourceFabricError("FABRIC_INVALID", "The fabric could not be created from what the APIC reported.", reason)


def matching_fabrics(identity: str, controllers: list[Controller]) -> list[Fabric]:
    """Return every fabric that could be this APIC's, whether or not the user may view it.

    Args:
        identity: Fabric domain name that the APIC reported.
        controllers: Controllers that use the source's integrations.

    Returns:
        Locked fabrics, ordered by key.
    """
    query = Q(display_name__iexact=identity) | Q(key__iexact=identity) | Q(key=make_slug_key(identity))
    if controllers:
        query |= Q(controller__in=controllers)
    return list(_lock(Fabric).filter(query).order_by("key"))


def _forbidden() -> SourceFabricError:
    """Build one error for a missing and a hidden fabric, so it does not tell which of them is the case."""
    return SourceFabricError(
        "FABRIC_FORBIDDEN",
        "You don't have permission to add or view this APIC's fabric in Nautobot. "
        "Ask an administrator to run this, or to choose the fabric on the source.",
    )


def _check_match(
    user: Any, source: Source, matches: list[Fabric], remote: dict[str, Any], controllers: list[Controller]
) -> Fabric:
    """Return the only match, unless something speaks against it."""
    if not all(user_can_access_object(user, fabric, "view") for fabric in matches):
        raise _forbidden()
    if len(matches) > 1:
        names = ", ".join(f"'{fabric}'" for fabric in matches)
        raise SourceFabricError(
            "FABRIC_AMBIGUOUS",
            "More than one fabric in Nautobot matches this APIC. Edit the source and choose the right one.",
            f"Matches: {names}.",
        )
    fabric = matches[0]
    other = Source.objects.filter(fabric=fabric).exclude(pk=source.pk).first()
    if other is not None:
        owner = f"source '{other.name}'" if user_can_access_object(user, other, "view") else "another source"
        raise SourceFabricError(
            "FABRIC_IN_USE",
            "The fabric in Nautobot that matches this APIC already has a discovery source. If this is a different "
            "fabric with the same name, create a fabric for it by hand and choose it on the source.",
            f"Fabric '{fabric}' is read by {owner}.",
        )
    conflict = ""
    fabric_id = remote.get("fabric_id")
    if fabric_id and fabric.fabric_id and fabric.fabric_id != fabric_id:
        conflict = f"has fabric ID {fabric.fabric_id}, but this APIC reports {fabric_id}"
    elif controllers and fabric.controller_id and fabric.controller_id not in {item.pk for item in controllers}:
        conflict = "is linked to a different controller"
    if conflict:
        raise SourceFabricError(
            "FABRIC_MISMATCH",
            "A fabric in Nautobot has this APIC's name, but looks like a different one. "
            "Edit the source and choose the right fabric.",
            f"Fabric '{fabric}' {conflict}.",
        )
    return fabric


def _create(user: Any, identity: str, remote: dict[str, Any], controllers: list[Controller]) -> Fabric:
    """Create a fabric from what the APIC says about itself. Population fills in the rest."""
    if not has_model_perm(user, Fabric, "add"):
        raise _forbidden()
    fabric = Fabric(
        key=make_slug_key(identity),
        display_name=identity,
        status=Status.objects.get_for_model(Fabric).filter(name="Active").first(),
        raw_release=str(remote.get("version") or "")[:64],
        fabric_id=remote.get("fabric_id"),
    )
    if len(controllers) == 1 and user_can_access_object(user, controllers[0], "view"):
        fabric.controller = controllers[0]
    fabric.validated_save()
    # Permissions can be limited to some fabrics, which only shows once the record exists.
    if not all(user_can_access_object(user, fabric, action) for action in ("add", "view")):
        raise _forbidden()
    return fabric


def _link_controller(user: Any, fabric: Fabric, controllers: list[Controller]) -> None:
    """Link an existing fabric to the integration's only controller, if neither of them is taken."""
    if len(controllers) != 1 or fabric.controller_id:
        return
    controller = controllers[0]
    group = fabric.managed_group
    if (
        (group is not None and group.controller_id != controller.pk)
        or Fabric.objects.filter(controller=controller).exists()
        or not user_can_access_object(user, fabric, "change")
        or not user_can_access_object(user, controller, "view")
    ):
        return
    fabric.controller = controller
    fabric.save(update_fields=["controller", "last_updated"])
