"""Let keys be left out, and give every fabric and orchestrator a status."""

import django.db.models.deletion
import nautobot.extras.models.statuses
from django.db import migrations, models

ROOT_MODELS = ("Fabric", "Orchestrator")
# Models with a key, and whether it is unique by itself instead of within a parent.
KEYS = (
    ("cloudsite", False),
    ("externaldomain", False),
    ("fabric", True),
    ("orchestratedtenant", False),
    ("orchestrator", True),
    ("remotelocation", False),
    ("site", False),
)


def fill_missing_statuses(apps, schema_editor):
    """Make fabrics and orchestrators without a status Active."""
    db_alias = schema_editor.connection.alias
    Status = apps.get_model("extras", "Status")
    ContentType = apps.get_model("contenttypes", "ContentType")
    for name in ROOT_MODELS:
        model = apps.get_model("nautobot_aci_models", name)
        records = model.objects.using(db_alias).filter(status__isnull=True)
        if not records.exists():
            continue
        active, _ = Status.objects.using(db_alias).get_or_create(
            name="Active", defaults={"color": "4caf50", "description": "Active production deployment."}
        )
        content_type = ContentType.objects.using(db_alias).get(
            app_label="nautobot_aci_models", model=model._meta.model_name
        )
        active.content_types.add(content_type.pk)
        records.update(status_id=active.pk)
    # PostgreSQL can't alter a table while the checks of the rows changed above are still waiting for the commit.
    tables = [apps.get_model("nautobot_aci_models", name)._meta.db_table for name in ROOT_MODELS]
    schema_editor.connection.check_constraints(table_names=tables)


class Migration(migrations.Migration):
    """Make keys optional input and the status of root records mandatory."""

    dependencies = [
        ("nautobot_aci_models", "0008_discovery_coverage_data"),
    ]

    operations = [
        migrations.RunPython(fill_missing_statuses, migrations.RunPython.noop),
        *(
            migrations.AlterField(
                model_name=model_name,
                name="status",
                field=nautobot.extras.models.statuses.StatusField(
                    on_delete=django.db.models.deletion.PROTECT, to="extras.status"
                ),
            )
            for model_name in ("fabric", "orchestrator")
        ),
        *(
            migrations.AlterField(
                model_name=model_name,
                name="key",
                field=models.CharField(blank=True, max_length=63, unique=unique),
            )
            for model_name, unique in KEYS
        ),
    ]
