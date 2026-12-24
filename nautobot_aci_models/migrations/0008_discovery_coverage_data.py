"""Let core objects show that discovery created them, and make missing VRFs reversible."""

import hashlib
import json

from django.db import migrations

APP_LABEL = "nautobot_aci_models"
PLACEHOLDER = "missing-vrf"
# Nautobot objects that population can create.
_CORE_MODELS = (
    ("dcim", "cable"),
    ("dcim", "device"),
    ("dcim", "interface"),
    ("dcim", "inventoryitem"),
    ("dcim", "softwareversion"),
    ("ipam", "ipaddress"),
    ("ipam", "prefix"),
    ("ipam", "vlan"),
    ("ipam", "vlangroup"),
)


def forward(apps, schema_editor):
    """Allow the "Discovered By" metadata on the core models that population can create."""
    alias = schema_editor.connection.alias
    content_types = apps.get_model("contenttypes", "ContentType").objects.using(alias)
    wanted = [content_types.get_or_create(app_label=app, model=model)[0] for app, model in _CORE_MODELS]
    for metadata_type in apps.get_model("extras", "MetadataType").objects.using(alias).filter(name="Discovered By"):
        metadata_type.content_types.add(*wanted)


def backward(apps, schema_editor):
    """Give records without a VRF or domain what earlier versions require, without losing what depends on them.

    The metadata stays allowed, because other tools may use it on the same models by now.
    """
    alias = schema_editor.connection.alias
    contexts = apps.get_model(APP_LABEL, "Context").objects.using(alias)
    placeholders = {}
    for name in ("BridgeDomain", "L3Out"):
        for record in apps.get_model(APP_LABEL, name).objects.using(alias).filter(context__isnull=True):
            tenant = record.tenant
            if tenant.pk not in placeholders:
                key = ["Context", ["AciTenant", ["Fabric", tenant.fabric.key], tenant.name], PLACEHOLDER]
                text = json.dumps(key, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
                placeholders[tenant.pk], _created = contexts.get_or_create(
                    key_digest=hashlib.sha256(text.encode("utf-8")).hexdigest(),
                    defaults={
                        "canonical_key": text,
                        "fabric_id": tenant.fabric_id,
                        "tenant_id": tenant.pk,
                        "name": PLACEHOLDER,
                        "authority": "discovered",
                        "description": "Placeholder for a VRF that does not exist on the controller.",
                    },
                )
            record.context_id = placeholders[tenant.pk].pk
            record.save(update_fields=["context"])
    apps.get_model(APP_LABEL, "AaepBinding").objects.using(alias).filter(domain__isnull=True).delete()


class Migration(migrations.Migration):
    """Runs apart from the schema change, because PostgreSQL cannot alter a table with pending changes."""

    dependencies = [
        ("nautobot_aci_models", "0007_discovery_coverage"),
    ]

    operations = [migrations.RunPython(forward, backward)]
