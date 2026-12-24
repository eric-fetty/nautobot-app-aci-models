"""Nautobot 3.x TemplateExtension detail panels bridging core models to ACI intent."""

from __future__ import annotations

from typing import Any

from nautobot.apps.ui import Button, Panel, SectionChoices, TemplateExtension

from nautobot_aci_models.models import (
    AciTenant,
    Change,
    Context,
    ControllerMember,
    Fabric,
    FabricNode,
    GatewaySubnet,
    PathMember,
    StaticBinding,
    VmmController,
)
from nautobot_aci_models.permissions import restrict_queryset, visible_workflow_records


def _extract_object(context: dict[str, Any], *extra_keys: str) -> Any:
    """Resolve the detail page object from template context with model-key fallbacks."""
    for key in ("object", "obj", *extra_keys):
        val = context.get(key)
        if val is not None:
            return val
    return None


class _AciRelatedObjectsPanel(Panel):
    """Reusable Panel showing authorized ACI objects related to a core Nautobot object."""

    body_content_template_path = "nautobot_aci_models/inc/core_related_panel.html"
    section = SectionChoices.RIGHT_HALF
    weight = 150

    def __init__(self, *, label: str, context_keys: tuple[str, ...], fetcher: Any) -> None:
        """Initialize panel with label, context keys, and row fetcher."""
        self.context_keys = context_keys
        self.fetcher = fetcher
        super().__init__(label=label, section=SectionChoices.RIGHT_HALF, weight=150)

    def _get_rows(self, context: dict[str, Any]) -> list[dict[str, str]]:
        request = context.get("request")
        user = getattr(request, "user", None)
        obj = _extract_object(context, *self.context_keys)
        if user is None or obj is None:
            return []
        return self.fetcher(user, obj)

    def should_render(self, context: dict[str, Any]) -> bool:
        """Hide panel automatically when unauthorized or no related ACI records exist."""
        return bool(self._get_rows(context))

    def get_extra_context(self, context: dict[str, Any]) -> dict[str, Any]:
        """Populate template rows."""
        return {"aci_rows": self._get_rows(context)}


def _fetch_controller(user: Any, obj: Any) -> list[dict[str, str]]:
    rows = [
        {"kind": "ACI Fabric", "name": str(f), "url": f.get_absolute_url()}
        for f in restrict_queryset(Fabric.objects.filter(controller_id=obj.pk), user, "view")[:10]
    ]
    rows.extend(
        {"kind": "VMM Controller", "name": str(v), "url": v.get_absolute_url()}
        for v in restrict_queryset(VmmController.objects.filter(controller_id=obj.pk), user, "view")[:10]
    )
    return rows


def _fetch_device(user: Any, obj: Any) -> list[dict[str, str]]:
    rows = [
        {"kind": "ACI Fabric Node", "name": str(n), "url": n.get_absolute_url()}
        for n in restrict_queryset(FabricNode.objects.filter(device_id=obj.pk), user, "view")[:10]
    ]
    rows.extend(
        {"kind": "APIC Member", "name": str(m), "url": m.get_absolute_url()}
        for m in restrict_queryset(ControllerMember.objects.filter(device_id=obj.pk), user, "view")[:10]
    )
    return rows


def _fetch_interface(user: Any, obj: Any) -> list[dict[str, str]]:
    return [
        {"kind": "Access Path Member", "name": str(pm), "url": pm.get_absolute_url()}
        for pm in restrict_queryset(PathMember.objects.filter(interface_id=obj.pk), user, "view")[:10]
    ]


def _fetch_tenant(user: Any, obj: Any) -> list[dict[str, str]]:
    return [
        {"kind": "ACI Tenant", "name": str(t), "url": t.get_absolute_url()}
        for t in restrict_queryset(AciTenant.objects.filter(business_tenant_id=obj.pk), user, "view")[:10]
    ]


def _fetch_vrf(user: Any, obj: Any) -> list[dict[str, str]]:
    return [
        {"kind": "ACI VRF (Context)", "name": str(c), "url": c.get_absolute_url()}
        for c in restrict_queryset(Context.objects.filter(vrf_id=obj.pk), user, "view")[:10]
    ]


def _fetch_vlan(user: Any, obj: Any) -> list[dict[str, str]]:
    return [
        {"kind": "Static Path Binding", "name": str(b), "url": b.get_absolute_url()}
        for b in restrict_queryset(StaticBinding.objects.filter(vlan_id=obj.pk), user, "view")[:10]
    ]


def _fetch_prefix(user: Any, obj: Any) -> list[dict[str, str]]:
    return [
        {"kind": "ACI Gateway Subnet", "name": str(s), "url": s.get_absolute_url()}
        for s in restrict_queryset(GatewaySubnet.objects.filter(prefix_id=obj.pk), user, "view")[:10]
    ]


def _fetch_vm(user: Any, obj: Any) -> list[dict[str, str]]:
    return [
        {"kind": "Virtual APIC Member", "name": str(m), "url": m.get_absolute_url()}
        for m in restrict_queryset(ControllerMember.objects.filter(virtual_machine_id=obj.pk), user, "view")[:10]
    ]


class ControllerAciExtension(TemplateExtension):  # pylint: disable=abstract-method
    """ACI panel on ``dcim.Controller`` detail views."""

    model = "dcim.controller"
    object_detail_panels = (
        _AciRelatedObjectsPanel(
            label="Cisco ACI Associations", context_keys=("controller",), fetcher=_fetch_controller
        ),
    )


class DeviceAciExtension(TemplateExtension):  # pylint: disable=abstract-method
    """ACI panel on ``dcim.Device`` detail views."""

    model = "dcim.device"
    object_detail_panels = (
        _AciRelatedObjectsPanel(label="Cisco ACI Node / APIC", context_keys=("device",), fetcher=_fetch_device),
    )


class InterfaceAciExtension(TemplateExtension):  # pylint: disable=abstract-method
    """ACI panel on ``dcim.Interface`` detail views."""

    model = "dcim.interface"
    object_detail_panels = (
        _AciRelatedObjectsPanel(label="Cisco ACI Access Paths", context_keys=("interface",), fetcher=_fetch_interface),
    )


class TenantAciExtension(TemplateExtension):  # pylint: disable=abstract-method
    """ACI panel on ``tenancy.Tenant`` detail views."""

    model = "tenancy.tenant"
    object_detail_panels = (
        _AciRelatedObjectsPanel(label="Cisco ACI Tenants", context_keys=("tenant",), fetcher=_fetch_tenant),
    )


class VrfAciExtension(TemplateExtension):  # pylint: disable=abstract-method
    """ACI panel on ``ipam.VRF`` detail views."""

    model = "ipam.vrf"
    object_detail_panels = (
        _AciRelatedObjectsPanel(label="Cisco ACI VRF Contexts", context_keys=("vrf",), fetcher=_fetch_vrf),
    )


class VlanAciExtension(TemplateExtension):  # pylint: disable=abstract-method
    """ACI panel on ``ipam.VLAN`` detail views."""

    model = "ipam.vlan"
    object_detail_panels = (
        _AciRelatedObjectsPanel(label="Cisco ACI Bindings", context_keys=("vlan",), fetcher=_fetch_vlan),
    )


class PrefixAciExtension(TemplateExtension):  # pylint: disable=abstract-method
    """ACI panel on ``ipam.Prefix`` detail views."""

    model = "ipam.prefix"
    object_detail_panels = (
        _AciRelatedObjectsPanel(label="Cisco ACI Gateway Subnets", context_keys=("prefix",), fetcher=_fetch_prefix),
    )


class VirtualMachineAciExtension(TemplateExtension):  # pylint: disable=abstract-method
    """ACI panel on ``virtualization.VirtualMachine`` detail views."""

    model = "virtualization.virtualmachine"
    object_detail_panels = (
        _AciRelatedObjectsPanel(label="Cisco ACI Virtual APIC", context_keys=("virtualmachine",), fetcher=_fetch_vm),
    )


class StaticBindingTraceExtension(TemplateExtension):  # pylint: disable=abstract-method
    """Trace button on static binding detail views."""

    model = "nautobot_aci_models.staticbinding"
    object_detail_buttons = (
        Button(
            weight=100,
            label="Trace workload path",
            icon="mdi-map-marker-path",
            link_name="plugins:nautobot_aci_models:trace_binding",
        ),
    )


class ContractTraceExtension(TemplateExtension):  # pylint: disable=abstract-method
    """Trace button on contract detail views."""

    model = "nautobot_aci_models.contract"
    object_detail_buttons = (
        Button(
            weight=100,
            label="Trace contract",
            icon="mdi-map-marker-path",
            link_name="plugins:nautobot_aci_models:trace_contract",
        ),
    )


class _ReviewChangeButton(Button):
    """Button from an approval request to the change it is about."""

    def _change(self, context: dict[str, Any]) -> Change | None:
        record = _extract_object(context)
        workflow = getattr(record, "approval_workflow", record)
        found = Change.objects.filter(scheduled_job_id=workflow.object_under_review_object_id)
        return visible_workflow_records(found, context["request"].user).first()

    def should_render(self, context: dict[str, Any]) -> bool:
        """Show the button only on requests that deploy a change."""
        return self._change(context) is not None

    def get_link(self, context: dict[str, Any]) -> str:
        """Return the page of the change."""
        return self._change(context).get_absolute_url()


_REVIEW_CHANGE_BUTTONS = (_ReviewChangeButton(weight=100, label="Review the ACI change", icon="mdi-text-search"),)


class ApprovalWorkflowExtension(TemplateExtension):  # pylint: disable=abstract-method
    """Link from an approval request to the change."""

    model = "extras.approvalworkflow"
    object_detail_buttons = _REVIEW_CHANGE_BUTTONS


class ApprovalWorkflowStageExtension(TemplateExtension):  # pylint: disable=abstract-method
    """Link from one stage of an approval request to the change."""

    model = "extras.approvalworkflowstage"
    object_detail_buttons = _REVIEW_CHANGE_BUTTONS


template_extensions = [
    ApprovalWorkflowExtension,
    ApprovalWorkflowStageExtension,
    StaticBindingTraceExtension,
    ContractTraceExtension,
    ControllerAciExtension,
    DeviceAciExtension,
    InterfaceAciExtension,
    TenantAciExtension,
    VrfAciExtension,
    VlanAciExtension,
    PrefixAciExtension,
    VirtualMachineAciExtension,
]
