"""Let discovered static bindings lack a domain, and let sources populate after collection."""

import django.db.models.deletion
from django.db import migrations, models


def remove_bindings_without_domain(apps, schema_editor):
    """Delete the discovered bindings that earlier versions cannot store, so the column can be required again."""
    binding = apps.get_model("nautobot_aci_models", "StaticBinding")
    binding.objects.using(schema_editor.connection.alias).filter(domain__isnull=True).delete()


class Migration(migrations.Migration):
    """Add ``Source.auto_populate`` and make ``StaticBinding.domain`` optional."""

    dependencies = [
        ("nautobot_aci_models", "0002_seed_permissions_statuses_metadata"),
    ]

    operations = [
        migrations.AddField(
            model_name="source",
            name="auto_populate",
            field=models.BooleanField(default=False),
        ),
        migrations.AlterField(
            model_name="staticbinding",
            name="domain",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="static_bindings",
                to="nautobot_aci_models.domain",
            ),
        ),
        migrations.RunPython(migrations.RunPython.noop, remove_bindings_without_domain),
    ]
