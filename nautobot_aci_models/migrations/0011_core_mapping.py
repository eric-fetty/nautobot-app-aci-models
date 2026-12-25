"""Remember how ACI records map to Nautobot objects, and link exact matches for new discovery sources."""

import django.db.models.deletion
from django.db import migrations, models

# Nautobot objects that the Mapping Checklist can create, next to those that population creates.
_CORE_MODELS = (("ipam", "vrf"), ("tenancy", "tenant"))


def forward(apps, schema_editor):
    """Allow the "Discovered By" metadata on the core models that the Mapping Checklist can create."""
    alias = schema_editor.connection.alias
    content_types = apps.get_model("contenttypes", "ContentType").objects.using(alias)
    wanted = [content_types.get_or_create(app_label=app, model=model)[0] for app, model in _CORE_MODELS]
    for metadata_type in apps.get_model("extras", "MetadataType").objects.using(alias).filter(name="Discovered By"):
        metadata_type.content_types.add(*wanted)


def backward(apps, schema_editor):
    """Forget "not needed" decisions, which earlier versions would read as aliases that nobody mapped yet.

    The metadata stays allowed, because other tools may use it on the same models by now.
    """
    alias = schema_editor.connection.alias
    apps.get_model("nautobot_aci_models", "CoreAlias").objects.using(alias).filter(not_needed=True).delete()


class Migration(migrations.Migration):
    """Existing discovery sources keep their setting. Only the default for new ones changes."""

    dependencies = [
        ("ipam", "0055_rename_ipaddress_ip_version_host_mask_length_ipam_ipaddr_ip_vers_d82ba5_idx_and_more"),
        ("nautobot_aci_models", "0008_discovery_coverage_data"),
    ]

    operations = [
        migrations.AddField(
            model_name="acitenant",
            name="vlan_group",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="aci_tenants",
                to="ipam.vlangroup",
            ),
        ),
        # The table holds a few hand-made rows, so filling the default is instant.
        migrations.AddField(  # pylint: disable=unknown-option-value,new-db-field-with-default
            model_name="corealias",
            name="not_needed",
            field=models.BooleanField(default=False),
        ),
        migrations.AlterField(
            model_name="source",
            name="core_inventory",
            field=models.CharField(default="link", max_length=16),
        ),
        migrations.RunPython(forward, backward),
    ]
