"""Signal handlers that protect non-local records and keep collection schedules tied to their source."""

from __future__ import annotations

from typing import Any

from django.db.models import ProtectedError
from django.db.models.signals import post_delete, pre_delete

from nautobot_aci_models.choices import AuthorityChoices
from nautobot_aci_models.models import INTENT_MODEL_REGISTRY, Source
from nautobot_aci_models.services.schedules import source_schedules


def protect_managed_record(sender: type, instance: Any, **kwargs: Any) -> None:
    """Refuse to delete records owned by discovery, an orchestrator or the system.

    A signal covers every path, including Nautobot's bulk delete job, which never calls ``Model.delete()``.
    """
    del sender, kwargs
    if instance.authority != AuthorityChoices.LOCAL:
        # Nautobot fills both placeholders when it shows this message in the UI.
        raise ProtectedError(  # pylint: disable=raising-format-tuple
            "Unable to delete <strong>{}</strong>. {} record(s) are read-only until adopted: ", {instance}
        )


def remove_source_schedule(sender: type, instance: Source, **kwargs: Any) -> None:
    """Delete the collection schedule of a deleted source."""
    del sender, kwargs
    source_schedules(instance).delete()


def connect_signals() -> None:
    """Register the handlers once the app registry is ready."""
    for model_cls in INTENT_MODEL_REGISTRY.values():
        pre_delete.connect(protect_managed_record, sender=model_cls, dispatch_uid=f"aci_protect_{model_cls.__name__}")
    post_delete.connect(remove_source_schedule, sender=Source, dispatch_uid="aci_remove_source_schedule")
