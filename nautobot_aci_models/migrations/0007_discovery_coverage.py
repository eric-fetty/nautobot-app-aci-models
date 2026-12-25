"""Schema for complete APIC discovery."""

import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    """Add fields for APIC settings that had none, and let discovered records lack what the controller lacks."""

    dependencies = [
        ("dcim", "0084_add_module_type_image_support"),
        ("extras", "0142_remove_scheduledjob_approval_required"),
        ("ipam", "0055_rename_ipaddress_ip_version_host_mask_length_ipam_ipaddr_ip_vers_d82ba5_idx_and_more"),
        ("nautobot_aci_models", "0006_change_data"),
    ]

    operations = [
        migrations.AddField(
            model_name="accesspath",
            name="peer_node",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="peer_access_paths",
                to="nautobot_aci_models.fabricnode",
            ),
        ),
        migrations.AddField(
            model_name="applicationprofile",
            name="alias",
            field=models.CharField(blank=True, default="", max_length=255),
        ),
        migrations.AddField(
            model_name="attachableentityprofile",
            name="alias",
            field=models.CharField(blank=True, default="", max_length=255),
        ),
        migrations.AddField(
            model_name="bgppeer",
            name="admin_enabled",
            field=models.BooleanField(default=True),
        ),
        migrations.AddField(
            model_name="bgppeer",
            name="alias",
            field=models.CharField(blank=True, default="", max_length=255),
        ),
        migrations.AddField(
            model_name="bgppeer",
            name="allowed_self_as_count",
            field=models.PositiveSmallIntegerField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="bgppeer",
            name="peer_controls",
            field=models.JSONField(blank=True, default=list),
        ),
        migrations.AddField(
            model_name="bgppeer",
            name="weight",
            field=models.PositiveIntegerField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="bridgedomain",
            name="alias",
            field=models.CharField(blank=True, default="", max_length=255),
        ),
        migrations.AddField(
            model_name="bridgedomain",
            name="host_routes",
            field=models.BooleanField(default=False),
        ),
        migrations.AddField(
            model_name="bridgedomain",
            name="ipv6_multicast_enabled",
            field=models.BooleanField(default=False),
        ),
        migrations.AddField(
            model_name="bridgedomain",
            name="limit_ip_learning",
            field=models.BooleanField(default=True),
        ),
        migrations.AddField(
            model_name="bridgedomain",
            name="multicast_arp_drop",
            field=models.BooleanField(default=True),
        ),
        migrations.AddField(
            model_name="bridgedomain",
            name="virtual_mac",
            field=models.CharField(blank=True, default="", max_length=17),
        ),
        migrations.AddField(
            model_name="bridgedomain",
            name="vnid",
            field=models.PositiveIntegerField(blank=True, editable=False, null=True),
        ),
        migrations.AddField(
            model_name="context",
            name="alias",
            field=models.CharField(blank=True, default="", max_length=255),
        ),
        migrations.AddField(
            model_name="context",
            name="ip_dp_learning",
            field=models.BooleanField(default=True),
        ),
        migrations.AddField(
            model_name="context",
            name="pc_tag",
            field=models.PositiveIntegerField(blank=True, editable=False, null=True),
        ),
        migrations.AddField(
            model_name="context",
            name="vnid",
            field=models.PositiveIntegerField(blank=True, editable=False, null=True),
        ),
        migrations.AddField(
            model_name="contract",
            name="alias",
            field=models.CharField(blank=True, default="", max_length=255),
        ),
        migrations.AddField(
            model_name="contractinterface",
            name="alias",
            field=models.CharField(blank=True, default="", max_length=255),
        ),
        migrations.AddField(
            model_name="controllermember",
            name="alias",
            field=models.CharField(blank=True, default="", max_length=255),
        ),
        migrations.AddField(
            model_name="controllermember",
            name="hardware_model",
            field=models.CharField(blank=True, default="", editable=False, max_length=64),
        ),
        migrations.AddField(
            model_name="controllermember",
            name="node_name",
            field=models.CharField(blank=True, default="", editable=False, max_length=255),
        ),
        migrations.AddField(
            model_name="controllermember",
            name="running_release",
            field=models.CharField(blank=True, default="", editable=False, max_length=64),
        ),
        migrations.AddField(
            model_name="controllermember",
            name="serial",
            field=models.CharField(blank=True, default="", editable=False, max_length=64),
        ),
        migrations.AddField(
            model_name="domain",
            name="alias",
            field=models.CharField(blank=True, default="", max_length=255),
        ),
        migrations.AddField(
            model_name="endpointgroup",
            name="alias",
            field=models.CharField(blank=True, default="", max_length=255),
        ),
        migrations.AddField(
            model_name="endpointgroup",
            name="flood_on_encap",
            field=models.BooleanField(default=False),
        ),
        migrations.AddField(
            model_name="endpointgroup",
            name="pc_tag",
            field=models.PositiveIntegerField(blank=True, editable=False, null=True),
        ),
        migrations.AddField(
            model_name="endpointgroup",
            name="shutdown",
            field=models.BooleanField(default=False),
        ),
        migrations.AddField(
            model_name="externalepg",
            name="alias",
            field=models.CharField(blank=True, default="", max_length=255),
        ),
        migrations.AddField(
            model_name="externalepg",
            name="dscp",
            field=models.CharField(blank=True, default="", max_length=32),
        ),
        migrations.AddField(
            model_name="externalepg",
            name="pc_tag",
            field=models.PositiveIntegerField(blank=True, editable=False, null=True),
        ),
        migrations.AddField(
            model_name="externalepg",
            name="preferred_group_member",
            field=models.BooleanField(default=False),
        ),
        migrations.AddField(
            model_name="externalepg",
            name="qos_class",
            field=models.CharField(blank=True, default="", max_length=32),
        ),
        migrations.AddField(
            model_name="externalsubnet",
            name="alias",
            field=models.CharField(blank=True, default="", max_length=255),
        ),
        migrations.AddField(
            model_name="fabricnode",
            name="alias",
            field=models.CharField(blank=True, default="", max_length=255),
        ),
        migrations.AddField(
            model_name="fabricnode",
            name="hardware_model",
            field=models.CharField(blank=True, default="", editable=False, max_length=64),
        ),
        migrations.AddField(
            model_name="fabricnode",
            name="running_release",
            field=models.CharField(blank=True, default="", editable=False, max_length=64),
        ),
        migrations.AddField(
            model_name="fabricpolicy",
            name="alias",
            field=models.CharField(blank=True, default="", max_length=255),
        ),
        migrations.AddField(
            model_name="filter",
            name="alias",
            field=models.CharField(blank=True, default="", max_length=255),
        ),
        migrations.AddField(
            model_name="filterentry",
            name="alias",
            field=models.CharField(blank=True, default="", max_length=255),
        ),
        migrations.AddField(
            model_name="gatewaysubnet",
            name="alias",
            field=models.CharField(blank=True, default="", max_length=255),
        ),
        migrations.AddField(
            model_name="gatewaysubnet",
            name="ip_dp_learning",
            field=models.BooleanField(default=True),
        ),
        migrations.AddField(
            model_name="gatewaysubnet",
            name="preferred",
            field=models.BooleanField(default=False),
        ),
        migrations.AddField(
            model_name="interfacepolicy",
            name="alias",
            field=models.CharField(blank=True, default="", max_length=255),
        ),
        migrations.AddField(
            model_name="interfacepolicy",
            name="lacp_controls",
            field=models.JSONField(blank=True, default=list),
        ),
        migrations.AddField(
            model_name="interfacepolicy",
            name="storm_action",
            field=models.CharField(blank=True, default="", max_length=16),
        ),
        migrations.AddField(
            model_name="interfacepolicy",
            name="storm_broadcast_rate",
            field=models.PositiveIntegerField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="interfacepolicy",
            name="storm_multicast_rate",
            field=models.PositiveIntegerField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="interfacepolicy",
            name="storm_unicast_rate",
            field=models.PositiveIntegerField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="interfaceprofile",
            name="alias",
            field=models.CharField(blank=True, default="", max_length=255),
        ),
        migrations.AddField(
            model_name="l2out",
            name="alias",
            field=models.CharField(blank=True, default="", max_length=255),
        ),
        migrations.AddField(
            model_name="l3out",
            name="alias",
            field=models.CharField(blank=True, default="", max_length=255),
        ),
        migrations.AddField(
            model_name="logicalinterfaceprofile",
            name="alias",
            field=models.CharField(blank=True, default="", max_length=255),
        ),
        migrations.AddField(
            model_name="logicalnodeprofile",
            name="alias",
            field=models.CharField(blank=True, default="", max_length=255),
        ),
        migrations.AddField(
            model_name="managementepg",
            name="alias",
            field=models.CharField(blank=True, default="", max_length=255),
        ),
        migrations.AddField(
            model_name="nexthop",
            name="alias",
            field=models.CharField(blank=True, default="", max_length=255),
        ),
        migrations.AddField(
            model_name="nodeblock",
            name="alias",
            field=models.CharField(blank=True, default="", max_length=255),
        ),
        migrations.AddField(
            model_name="policygroup",
            name="alias",
            field=models.CharField(blank=True, default="", max_length=255),
        ),
        migrations.AddField(
            model_name="portblock",
            name="alias",
            field=models.CharField(blank=True, default="", max_length=255),
        ),
        migrations.AddField(
            model_name="portselector",
            name="alias",
            field=models.CharField(blank=True, default="", max_length=255),
        ),
        migrations.AddField(
            model_name="relaypolicy",
            name="alias",
            field=models.CharField(blank=True, default="", max_length=255),
        ),
        migrations.AddField(
            model_name="routedaddress",
            name="alias",
            field=models.CharField(blank=True, default="", max_length=255),
        ),
        migrations.AddField(
            model_name="routeprofile",
            name="alias",
            field=models.CharField(blank=True, default="", max_length=255),
        ),
        migrations.AddField(
            model_name="routeprofile",
            name="l3out",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="route_profiles",
                to="nautobot_aci_models.l3out",
            ),
        ),
        migrations.AddField(
            model_name="routeterm",
            name="alias",
            field=models.CharField(blank=True, default="", max_length=255),
        ),
        migrations.AddField(
            model_name="routeterm",
            name="name",
            field=models.CharField(blank=True, default="", max_length=255),
        ),
        migrations.AddField(
            model_name="securitygroup",
            name="alias",
            field=models.CharField(blank=True, default="", max_length=255),
        ),
        migrations.AddField(
            model_name="securitygroup",
            name="pc_tag",
            field=models.PositiveIntegerField(blank=True, editable=False, null=True),
        ),
        migrations.AddField(
            model_name="source",
            name="controller_role",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="aci_controller_sources",
                to="extras.role",
            ),
        ),
        migrations.AddField(
            model_name="source",
            name="core_components",
            field=models.BooleanField(default=False),
        ),
        migrations.AddField(
            model_name="source",
            name="core_inventory",
            field=models.CharField(default="off", max_length=16),
        ),
        migrations.AddField(
            model_name="source",
            name="core_namespace",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="aci_sources",
                to="ipam.namespace",
            ),
        ),
        migrations.AddField(
            model_name="source",
            name="device_location",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="aci_sources",
                to="dcim.location",
            ),
        ),
        migrations.AddField(
            model_name="source",
            name="leaf_role",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="aci_leaf_sources",
                to="extras.role",
            ),
        ),
        migrations.AddField(
            model_name="source",
            name="spine_role",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="aci_spine_sources",
                to="extras.role",
            ),
        ),
        migrations.AddField(
            model_name="staticroute",
            name="alias",
            field=models.CharField(blank=True, default="", max_length=255),
        ),
        migrations.AddField(
            model_name="subject",
            name="alias",
            field=models.CharField(blank=True, default="", max_length=255),
        ),
        migrations.AddField(
            model_name="subject",
            name="consumer_match_criteria",
            field=models.CharField(blank=True, default="", max_length=32),
        ),
        migrations.AddField(
            model_name="subject",
            name="dscp",
            field=models.CharField(blank=True, default="", max_length=32),
        ),
        migrations.AddField(
            model_name="switchprofile",
            name="alias",
            field=models.CharField(blank=True, default="", max_length=255),
        ),
        migrations.AddField(
            model_name="switchselector",
            name="alias",
            field=models.CharField(blank=True, default="", max_length=255),
        ),
        migrations.AddField(
            model_name="syncrun",
            name="collected_classes",
            field=models.JSONField(blank=True, default=list),
        ),
        migrations.AddField(
            model_name="vlanblock",
            name="alias",
            field=models.CharField(blank=True, default="", max_length=255),
        ),
        migrations.AddField(
            model_name="vlanpool",
            name="alias",
            field=models.CharField(blank=True, default="", max_length=255),
        ),
        migrations.AlterField(
            model_name="aaepbinding",
            name="domain",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="aaep_bindings",
                to="nautobot_aci_models.domain",
            ),
        ),
        migrations.AlterField(
            model_name="bridgedomain",
            name="context",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="bridge_domains",
                to="nautobot_aci_models.context",
            ),
        ),
        migrations.AlterField(
            model_name="l3out",
            name="context",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="l3outs",
                to="nautobot_aci_models.context",
            ),
        ),
        migrations.AlterField(
            model_name="routeterm",
            name="sequence",
            field=models.PositiveIntegerField(),
        ),
    ]
