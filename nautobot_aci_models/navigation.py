"""Nautobot navigation menu registration for nautobot_aci_models."""

from nautobot.apps.ui import NavMenuAddButton, NavMenuGroup, NavMenuItem, NavMenuTab


def _item(model_name: str, label: str, *, allow_add: bool = True) -> NavMenuItem:
    """Build a standard ``NavMenuItem`` with view permission and optional Add button."""
    list_link = f"plugins:nautobot_aci_models:{model_name}_list"
    buttons = (
        (
            NavMenuAddButton(
                link=f"plugins:nautobot_aci_models:{model_name}_add",
                permissions=[f"nautobot_aci_models.add_{model_name}"],
            ),
        )
        if allow_add
        else ()
    )
    return NavMenuItem(
        link=list_link,
        name=label,
        permissions=[f"nautobot_aci_models.view_{model_name}"],
        buttons=buttons,
    )


menu_items = (
    NavMenuTab(
        name="Cisco ACI",
        weight=650,
        groups=(
            NavMenuGroup(
                name="Overview",
                weight=100,
                items=(
                    NavMenuItem(
                        link="plugins:nautobot_aci_models:overview",
                        name="ACI Overview",
                        permissions=[],
                    ),
                    NavMenuItem(
                        link="plugins:nautobot_aci_models:what_changed",
                        name="What Changed",
                        permissions=["nautobot_aci_models.view_fabricevent"],
                    ),
                    NavMenuItem(
                        link="plugins:nautobot_aci_models:change_list",
                        name="Changes",
                        permissions=["nautobot_aci_models.view_change"],
                        buttons=(NavMenuAddButton(link="plugins:nautobot_aci_models:new_change", permissions=[]),),
                    ),
                    NavMenuItem(
                        link="plugins:nautobot_aci_models:new_change",
                        name="New Change",
                        permissions=[],
                    ),
                ),
            ),
            NavMenuGroup(
                name="Fabrics & Paths",
                weight=200,
                items=(
                    _item("fabric", "Fabrics"),
                    _item("pod", "Pods"),
                    _item("controllermember", "APIC Members"),
                    _item("fabricnode", "Fabric Nodes"),
                    _item("nodelink", "Node Links"),
                    _item("protectiongroup", "vPC Protection Groups"),
                    _item("fabricextender", "FEX"),
                    _item("accesspath", "Access Paths"),
                    _item("pathmember", "Path Members"),
                ),
            ),
            NavMenuGroup(
                name="Access",
                weight=300,
                items=(
                    _item("vlanpool", "VLAN Pools"),
                    _item("vlanblock", "VLAN Blocks"),
                    _item("domain", "Domains"),
                    _item("attachableentityprofile", "AAEPs"),
                    _item("interfacepolicy", "Interface Policies"),
                    _item("policygroup", "Policy Groups"),
                    _item("switchprofile", "Switch Profiles"),
                    _item("interfaceprofile", "Interface Profiles"),
                    _item("portselector", "Port Selectors"),
                    _item("directport", "Direct Ports"),
                ),
            ),
            NavMenuGroup(
                name="Tenants & Policy",
                weight=400,
                items=(
                    _item("acitenant", "ACI Tenants"),
                    _item("context", "VRFs (Contexts)"),
                    _item("bridgedomain", "Bridge Domains (BDs)"),
                    _item("applicationprofile", "Application Profiles"),
                    _item("endpointgroup", "Endpoint Groups (EPGs)"),
                    _item("gatewaysubnet", "Gateway Subnets"),
                    _item("staticbinding", "Static Path Bindings"),
                    _item("filter", "Security Filters"),
                    _item("contract", "Contracts"),
                    _item("contractbinding", "Contract Bindings"),
                    _item("securitygroup", "Security Groups (ESGs)"),
                    _item("containermapping", "Container Mappings"),
                ),
            ),
            NavMenuGroup(
                name="External Networks",
                weight=500,
                items=(
                    _item("l2out", "L2Outs"),
                    _item("l3out", "L3Outs"),
                    _item("externalepg", "External EPGs"),
                    _item("externalsubnet", "External Subnets"),
                    _item("bgppeer", "BGP Peers"),
                    _item("routeprofile", "Route Profiles"),
                    _item("sharedservice", "Shared Services"),
                    _item("multicastpolicy", "Multicast Policies"),
                ),
            ),
            NavMenuGroup(
                name="Multi-Site",
                weight=600,
                items=(
                    _item("orchestrator", "Orchestrators (NDO / ND)"),
                    _item("site", "Sites"),
                    _item("siteconnection", "Site Connections"),
                    _item("schema", "Schemas"),
                    _item("template", "Templates"),
                    _item("placement", "Site Placements"),
                    _item("transport", "IPN / ISN Transports"),
                    _item("teppool", "TEP Pools"),
                    _item("remotelocation", "Remote Locations"),
                    _item("cloudsite", "Cloud Sites"),
                    _item("externaldomain", "External Domains"),
                ),
            ),
            NavMenuGroup(
                name="Services",
                weight=700,
                items=(
                    _item("servicecluster", "Service Clusters"),
                    _item("servicegraph", "Service Graphs"),
                    _item("redirectpolicy", "PBR Redirect Policies"),
                    _item("storageattachment", "FC / FCoE Attachments"),
                    _item("managementepg", "Management EPGs"),
                    _item("fabricpolicy", "Fabric Policies"),
                    _item("relaypolicy", "DHCP Relay Policies"),
                ),
            ),
            NavMenuGroup(
                name="Discovery",
                weight=800,
                items=(
                    _item("source", "Discovery Sources"),
                    _item("syncrun", "Sync Runs", allow_add=False),
                    _item("observation", "Observations", allow_add=False),
                    _item("finding", "Findings", allow_add=False),
                    _item("corealias", "Core Aliases"),
                ),
            ),
            NavMenuGroup(
                name="Settings",
                weight=900,
                items=(
                    NavMenuItem(
                        link="plugins:nautobot_aci_models:settings",
                        name="ACI Settings",
                        permissions=[],
                    ),
                ),
            ),
        ),
    ),
)
