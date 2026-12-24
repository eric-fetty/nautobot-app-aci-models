"""Carry over saved plans, and seed permissions for changes and fabric events."""

from datetime import timedelta

from django.db import migrations
from django.db.models import Q
from django.utils import timezone

APP_LABEL = "nautobot_aci_models"
_STATUSES = {"preview": "draft", "expired": "draft", "committed": "design_saved"}
_DEPLOYER = "ACI Models - Deployer"


def forward(apps, schema_editor):
    """Keep saved plans as history, expire old previews, and add ready-to-assign permissions."""
    alias = schema_editor.connection.alias
    changes = apps.get_model(APP_LABEL, "Change").objects.using(alias)
    for old, new in _STATUSES.items():
        changes.filter(status=old).update(status=new)
    changes.exclude(status="draft").update(purge_at=None)
    for change in changes.filter(title="").only("pk", "title", "created"):
        change.title = f"Design from {change.created:%Y-%m-%d %H:%M}"
        change.save(update_fields=["title"])
    changes.filter(status="draft").update(purge_at=timezone.now() + timedelta(days=1))

    content_types = apps.get_model("contenttypes", "ContentType").objects.using(alias)
    permissions = apps.get_model("users", "ObjectPermission").objects.using(alias)
    content_types.filter(app_label=APP_LABEL, model="artifact").delete()
    change_type, _created = content_types.get_or_create(app_label=APP_LABEL, model="change")
    event_type, _created = content_types.get_or_create(app_label=APP_LABEL, model="fabricevent")
    for name in ("ACI Models - Read Only (Viewer)", "ACI Models - Administrator (Full Access)"):
        for permission in permissions.filter(name=name):
            permission.object_types.add(event_type)
    deployer, _created = permissions.get_or_create(
        name=_DEPLOYER,
        defaults={
            "description": "Send reviewed changes to fabrics. Assign it on purpose; no other permission includes it.",
            "actions": ["view", "deploy"],
            "enabled": True,
        },
    )
    deployer.object_types.add(change_type)


def backward(apps, schema_editor):
    """Map statuses back; anything newer than review plans is reported as failed."""
    alias = schema_editor.connection.alias
    changes = apps.get_model(APP_LABEL, "Change").objects.using(alias)
    changes.filter(status="draft").update(status="preview")
    changes.filter(status="design_saved").update(status="committed")
    changes.exclude(status__in=("preview", "committed")).update(status="failed")
    changes.filter(purge_at=None).update(purge_at=timezone.now() + timedelta(days=1))
    apps.get_model("users", "ObjectPermission").objects.using(alias).filter(
        Q(name=_DEPLOYER) | Q(name__startswith="ACI Models - Approver (")
    ).delete()


class Migration(migrations.Migration):
    """Runs after the schema change, so every status fits."""

    dependencies = [
        ("nautobot_aci_models", "0005_deployments"),
    ]

    operations = [migrations.RunPython(forward, backward)]
