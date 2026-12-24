"""Seed unassigned ObjectPermissions, Status assignments, and ObjectMetadata provenance types."""

from __future__ import annotations

from django.db import migrations

APP_LABEL = "nautobot_aci_models"

STATUS_BEARING_MODEL_NAMES = ("fabric", "orchestrator")

ADMIN_ONLY_OR_READONLY_MODEL_NAMES = frozenset(
    {
        "source",
        "syncrun",
        "observation",
        "ownership",
        "reviewplan",
        "artifact",
        "finding",
        "endpointsample",
    }
)

ALL_MODEL_NAMES = (
    "fabric",
    "pod",
    "controllermember",
    "fabricnode",
    "nodelink",
    "protectiongroup",
    "fabricextender",
    "accesspath",
    "pathmember",
    "vlanpool",
    "vlanblock",
    "domain",
    "attachableentityprofile",
    "interfacepolicy",
    "policygroup",
    "interfaceprofile",
    "switchprofile",
    "switchselector",
    "nodeblock",
    "portselector",
    "portblock",
    "directport",
    "acitenant",
    "context",
    "bridgedomain",
    "applicationprofile",
    "endpointgroup",
    "gatewaysubnet",
    "epgdomain",
    "staticbinding",
    "aaepbinding",
    "filter",
    "filterentry",
    "contract",
    "subject",
    "subjectfilter",
    "contractinterface",
    "contractbinding",
    "contractinheritance",
    "vmmcontroller",
    "workloadbinding",
    "containermapping",
    "microcriterion",
    "securitygroup",
    "securityselector",
    "l2out",
    "l2attachment",
    "l3out",
    "bdoutside",
    "logicalnodeprofile",
    "routednode",
    "logicalinterfaceprofile",
    "routedattachment",
    "routedaddress",
    "bgppeer",
    "staticroute",
    "nexthop",
    "externalepg",
    "externalsubnet",
    "routeprofile",
    "routeterm",
    "routeassignment",
    "sharedservice",
    "multicastpolicy",
    "remotelocation",
    "resiliencygroup",
    "teppool",
    "tepaddress",
    "transport",
    "transportend",
    "overlaypeer",
    "orchestrator",
    "site",
    "siteconnection",
    "orchestratedtenant",
    "tenantplacement",
    "schema",
    "template",
    "templatedependency",
    "placement",
    "templateobject",
    "siteoverride",
    "realization",
    "cloudsite",
    "cloudmapping",
    "externaldomain",
    "handoff",
    "servicecluster",
    "servicemember",
    "serviceconnector",
    "servicegraph",
    "graphnode",
    "graphedge",
    "redirectpolicy",
    "redirectdestination",
    "graphbinding",
    "vsanblock",
    "storageattachment",
    "managementepg",
    "managementaddress",
    "fabricpolicy",
    "policyassignment",
    "relaypolicy",
    "endpointsample",
    "corealias",
    "source",
    "syncrun",
    "observation",
    "ownership",
    "reviewplan",
    "artifact",
    "finding",
)

DESIGN_MODEL_NAMES = tuple(m for m in ALL_MODEL_NAMES if m not in ADMIN_ONLY_OR_READONLY_MODEL_NAMES)

SEEDED_PERMISSION_SPECS = (
    (
        "ACI Models - Read Only (Viewer)",
        "View visible ACI topology, policy, redacted findings, and permitted exports.",
        ["view"],
        ALL_MODEL_NAMES,
    ),
    (
        "ACI Models - Operator (Read/Write)",
        "Create and edit local ACI design objects and CoreAliases without modifying global settings or sources.",
        ["view", "add", "change"],
        DESIGN_MODEL_NAMES,
    ),
    (
        "ACI Models - Administrator (Full Access)",
        "Full CRUD access to ACI Models inventory and administrative source/plan operations.",
        ["view", "add", "change", "delete"],
        ALL_MODEL_NAMES,
    ),
)

METADATA_TYPE_SPECS = (
    (
        "Discovered By",
        "select",
        "System that discovered this object.",
        ("ACI Models: APIC", "ACI Models: NDO", "ACI Models: ND"),
    ),
    (
        "Managed By Discovery",
        "select",
        "Discovery source managing selected fields on this object.",
        ("ACI Models: APIC", "ACI Models: NDO", "ACI Models: ND"),
    ),
    ("Last Discovered", "datetime", "UTC timestamp when this object was last observed by discovery.", ()),
)

STATUS_SPECS = (
    ("Planned", "00bcd4", "Planned intent not yet in active production."),
    ("Active", "4caf50", "Active production deployment."),
    ("Decommissioning", "ffc107", "Scheduled for decommissioning."),
)


def seed_forward(apps, schema_editor):
    """Idempotently seed unassigned permissions, status associations, and metadata types."""
    db_alias = schema_editor.connection.alias
    ContentType = apps.get_model("contenttypes", "ContentType")
    ObjectPermission = apps.get_model("users", "ObjectPermission")
    Status = apps.get_model("extras", "Status")
    MetadataType = apps.get_model("extras", "MetadataType")
    MetadataChoice = apps.get_model("extras", "MetadataChoice")

    cts_by_model = {}
    for model_name in ALL_MODEL_NAMES:
        ct, _ = ContentType.objects.using(db_alias).get_or_create(app_label=APP_LABEL, model=model_name)
        cts_by_model[model_name] = ct

    # 1. Seed unassigned ObjectPermissions (never assign users or groups automatically).
    for perm_name, desc, actions, model_names in SEEDED_PERMISSION_SPECS:
        perm, _ = ObjectPermission.objects.using(db_alias).get_or_create(
            name=perm_name,
            defaults={"description": desc, "actions": actions, "enabled": True},
        )
        perm.object_types.add(*(cts_by_model[m] for m in model_names))

    # 2. Reuse existing Planned/Active/Decommissioning statuses or create missing ones without altering colors.
    status_cts = [cts_by_model[m] for m in STATUS_BEARING_MODEL_NAMES]
    for status_name, default_color, default_desc in STATUS_SPECS:
        status_obj = Status.objects.using(db_alias).filter(name=status_name).first()
        if status_obj is None:
            status_obj = Status.objects.using(db_alias).create(
                name=status_name,
                color=default_color,
                description=default_desc,
            )
        status_obj.content_types.add(*status_cts)

    # 3. Attach design models to Discovered By, Managed By Discovery, and Last Discovered MetadataTypes.
    design_cts = [cts_by_model[m] for m in DESIGN_MODEL_NAMES]
    for md_name, expected_type, md_desc, choices in METADATA_TYPE_SPECS:
        md_obj = MetadataType.objects.using(db_alias).filter(name=md_name).first()
        if md_obj is None:
            md_obj = MetadataType.objects.using(db_alias).create(
                name=md_name,
                data_type=expected_type,
                description=md_desc,
            )
        elif md_obj.data_type != expected_type:
            raise RuntimeError(
                f"Existing MetadataType '{md_name}' has incompatible data_type='{md_obj.data_type}' "
                f"(expected '{expected_type}'). Corrective action: migrate or rename the conflicting "
                f"MetadataType before running nautobot_aci_models migrations."
            )
        md_obj.content_types.add(*design_cts)
        for weight, choice_val in enumerate(choices, start=100):
            MetadataChoice.objects.using(db_alias).get_or_create(
                metadata_type=md_obj,
                value=choice_val,
                defaults={"weight": weight},
            )


def seed_reverse(apps, schema_editor):
    """Detach only app-owned content type associations on reverse without deleting shared rows or grants."""
    db_alias = schema_editor.connection.alias
    ContentType = apps.get_model("contenttypes", "ContentType")
    ObjectPermission = apps.get_model("users", "ObjectPermission")
    Status = apps.get_model("extras", "Status")
    MetadataType = apps.get_model("extras", "MetadataType")

    # Primary keys work whichever historical ContentType class each relation was built from.
    app_cts = list(ContentType.objects.using(db_alias).filter(app_label=APP_LABEL).values_list("pk", flat=True))
    if not app_cts:
        return

    for status_name, _, _ in STATUS_SPECS:
        status_obj = Status.objects.using(db_alias).filter(name=status_name).first()
        if status_obj is not None:
            status_obj.content_types.remove(*app_cts)

    for md_name, _, _, _ in METADATA_TYPE_SPECS:
        md_obj = MetadataType.objects.using(db_alias).filter(name=md_name).first()
        if md_obj is not None:
            md_obj.content_types.remove(*app_cts)

    for perm_name, _, _, _ in SEEDED_PERMISSION_SPECS:
        perm = ObjectPermission.objects.using(db_alias).filter(name=perm_name).first()
        if perm is not None:
            perm.object_types.remove(*app_cts)


class Migration(migrations.Migration):
    """Data migration seeding unassigned RBAC permissions, statuses, and metadata types."""

    dependencies = [
        ("nautobot_aci_models", "0001_initial"),
    ]

    operations = [
        migrations.RunPython(seed_forward, seed_reverse),
    ]
