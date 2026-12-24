"""Native Nautobot ScheduledJob management for ACI discovery source collection schedules."""

from __future__ import annotations

import inspect
from collections.abc import Callable
from datetime import timedelta
from typing import Any

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q, QuerySet
from django.utils import timezone
from nautobot.extras.choices import JobExecutionType
from nautobot.extras.models import Job, ScheduledJob

from nautobot_aci_models.choices import SchedulePresetChoices
from nautobot_aci_models.models import Source

_COLLECT_JOB = "nautobot_aci_models.jobs.AciCollectSourceJob"
_NAME_MAX_LENGTH = ScheduledJob._meta.get_field("name").max_length

_PRESET_TO_INTERVAL = {
    SchedulePresetChoices.HOURLY: (JobExecutionType.TYPE_HOURLY, timedelta(hours=1)),
    SchedulePresetChoices.DAILY: (JobExecutionType.TYPE_DAILY, timedelta(days=1)),
    SchedulePresetChoices.WEEKLY: (JobExecutionType.TYPE_WEEKLY, timedelta(weeks=1)),
}


def source_schedules(source: Source) -> QuerySet:
    """Return the collection schedules for ``source``, whatever they are named.

    Version 1.0.0 stored the source under ``source_id``, which the job could not read.

    Args:
        source: Target ``Source`` instance.

    Returns:
        Queryset of ``ScheduledJob`` records.
    """
    source_pk = str(source.pk)
    return ScheduledJob.objects.filter(Q(kwargs__source=source_pk) | Q(kwargs__source_id=source_pk), task=_COLLECT_JOB)


def sync_source_schedule(source: Source, user: Any) -> ScheduledJob | None:
    """Create, update, or remove a native ``ScheduledJob`` for a Discovery Source.

    Args:
        source: Target ``Source`` instance with updated ``schedule_preset``.
        user: Authorized user configuring the schedule. The job runs with this user's permissions.

    Returns:
        Active ``ScheduledJob`` instance or ``None`` if disabled.

    Raises:
        ValidationError: When a schedule is requested but the collection job is not enabled.
    """
    current = source_schedules(source)
    if source.schedule_preset == SchedulePresetChoices.DISABLED or not source.active:
        current.delete()
        return None

    interval_type, delta = _PRESET_TO_INTERVAL[source.schedule_preset]
    schedule_name = f"ACI Collect: {source.name}"[:_NAME_MAX_LENGTH]
    unchanged = current.filter(name=schedule_name, interval=interval_type, kwargs__source=str(source.pk)).first()
    if unchanged is not None:
        return unchanged

    job_model = Job.objects.filter(
        module_name="nautobot_aci_models.jobs",
        job_class_name="AciCollectSourceJob",
        installed=True,
        enabled=True,
    ).first()
    if job_model is None:
        raise ValidationError(
            "Enable the job 'ACI: Collect Read-Only Controller Snapshot' before scheduling collection."
        )

    with transaction.atomic():
        current.delete()
        return ScheduledJob.create_schedule(
            job_model=job_model,
            user=user,
            name=schedule_name,
            interval=interval_type,
            start_time=timezone.now() + delta,
            **job_arguments(ScheduledJob.create_schedule, {"source": str(source.pk)}),
        )


def job_arguments(launcher: Callable[..., Any], arguments: dict[str, Any]) -> dict[str, Any]:
    """Pass job arguments the way this version of Nautobot expects them.

    Nautobot 3.2 replaced loose keyword arguments with a single ``job_kwargs`` dictionary.

    Args:
        launcher: Nautobot method that queues or schedules the job.
        arguments: Arguments of the job.

    Returns:
        Keyword arguments for ``launcher``.
    """
    parameter = inspect.signature(launcher).parameters.get("job_kwargs")
    is_loose = parameter is None or parameter.kind is inspect.Parameter.VAR_KEYWORD
    return arguments if is_loose else {"job_kwargs": arguments}
