"""Native Nautobot ScheduledJob management for ACI discovery source collection schedules."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from django.utils import timezone
from nautobot.extras.choices import JobExecutionType
from nautobot.extras.models import Job, ScheduledJob

from nautobot_aci_models.choices import SchedulePresetChoices
from nautobot_aci_models.models import Source

_PRESET_TO_INTERVAL = {
    SchedulePresetChoices.HOURLY: (JobExecutionType.TYPE_HOURLY, timedelta(hours=1)),
    SchedulePresetChoices.DAILY: (JobExecutionType.TYPE_DAILY, timedelta(days=1)),
    SchedulePresetChoices.WEEKLY: (JobExecutionType.TYPE_WEEKLY, timedelta(weeks=1)),
}


def sync_source_schedule(source: Source, user: Any) -> ScheduledJob | None:
    """Create, update, or remove a native ``ScheduledJob`` for a Discovery Source.

    Args:
        source: Target ``Source`` instance with updated ``schedule_preset``.
        user: Authorized user configuring the schedule.

    Returns:
        Active ``ScheduledJob`` instance or ``None`` if disabled.
    """
    schedule_name = f"ACI Collect: {source.name}"
    ScheduledJob.objects.filter(name=schedule_name).delete()

    if source.schedule_preset == SchedulePresetChoices.DISABLED or not source.active:
        return None

    interval_type, delta = _PRESET_TO_INTERVAL[source.schedule_preset]
    job_model = Job.objects.filter(
        module_name="nautobot_aci_models.jobs",
        job_class_name="AciCollectSourceJob",
    ).first()
    if job_model is None:
        return None

    start_time = timezone.now() + delta
    return ScheduledJob.create_schedule(
        job_model=job_model,
        user=user,
        name=schedule_name,
        interval=interval_type,
        start_time=start_time,
        source_id=str(source.pk),
    )
