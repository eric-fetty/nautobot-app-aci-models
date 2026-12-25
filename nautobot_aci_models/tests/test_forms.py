"""Record entry forms: keys, statuses, pickers and inline create."""

from __future__ import annotations

import json
from typing import Any

from django import forms
from django.contrib.auth import get_user_model
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ValidationError
from django.db.models import ForeignKey, ManyToManyField
from django.urls import reverse
from nautobot.apps.testing import APITestCase, TestCase
from nautobot.core.utils.lookup import get_filterset_for_model, get_route_for_model
from nautobot.extras.models import Status
from nautobot.extras.registry import registry

from nautobot_aci_models.form_fields import FORM_SCRIPT, choice_filters
from nautobot_aci_models.forms import FORMS_BY_MODEL
from nautobot_aci_models.intent.canonical import make_slug_key
from nautobot_aci_models.models import (
    ALL_MODELS,
    STATUS_BEARING_MODELS,
    CloudSite,
    Fabric,
    Orchestrator,
    Pod,
    RemoteLocation,
    Site,
    Source,
)
from nautobot_aci_models.registry_meta import MODEL_ROUTE_SPECS, SPECS_BY_MODEL

User = get_user_model()

EDITABLE_MODELS = [spec.model for spec in MODEL_ROUTE_SPECS if not spec.read_only_api]
MODELS = {model.__name__: model for model in ALL_MODELS}
_LEAF_PORT = {"pod": "@pod", "kind": "port", "node": "@leaf1", "module": 1}

# One record of every type, as (name, model, what a person enters). "@name" refers to an earlier record. Records get
# the fabric or orchestrator made last, unless they name one.
RECORDS: tuple[tuple[str, str, dict[str, Any]], ...] = (
    ("west", "Fabric", {"display_name": "West"}),
    ("east", "Fabric", {"display_name": "East"}),
    ("pod", "Pod", {"number": 1, "name": "pod-1"}),
    ("apic", "ControllerMember", {"member_id": 1, "pod": "@pod"}),
    ("branch", "RemoteLocation", {"name": "Branch", "parent_pod": "@pod"}),
    ("leaf1", "FabricNode", {"pod": "@pod", "node_id": 101, "name": "leaf-101", "role": "leaf", "tier": 1}),
    ("leaf2", "FabricNode", {"pod": "@pod", "node_id": 102, "name": "leaf-102", "role": "leaf", "tier": 1}),
    ("spine", "FabricNode", {"pod": "@pod", "node_id": 201, "name": "spine-201", "role": "spine", "tier": ""}),
    ("group", "ResiliencyGroup", {"name": "branch", "remote_location": "@branch"}),
    ("link", "NodeLink", {"node_a": "@leaf1", "port_a": "eth1/49", "node_b": "@spine", "port_b": "eth1/1"}),
    ("vpc", "ProtectionGroup", {"group_id": 1, "name": "vpc-1", "node_a": "@leaf1", "node_b": "@leaf2"}),
    ("fex", "FabricExtender", {"leaf": "@leaf1", "fex_id": 101, "name": "fex-101"}),
    ("path", "AccessPath", {**_LEAF_PORT, "port": 1}),
    ("fex_path", "AccessPath", {**_LEAF_PORT, "kind": "fex", "fex": "@fex", "port": 2}),
    ("member", "PathMember", {"path": "@path", "node": "@leaf1", "module": 1, "port": 1}),
    ("pool", "VlanPool", {"name": "static"}),
    ("block", "VlanBlock", {"pool": "@pool", "first": 100, "last": 199}),
    ("phys", "Domain", {"name": "phys", "kind": "physical", "vlan_pool": "@pool"}),
    ("vmm", "Domain", {"name": "vmm", "kind": "vmm", "provider": "vmware", "vlan_pool": "@pool"}),
    ("l2dom", "Domain", {"name": "l2", "kind": "l2_external", "vlan_pool": "@pool"}),
    ("l3dom", "Domain", {"name": "l3", "kind": "l3_external", "vlan_pool": "@pool"}),
    ("fc", "Domain", {"name": "fc", "kind": "fc"}),
    ("aaep", "AttachableEntityProfile", {"name": "servers", "domains": ["@phys"]}),
    ("cdp", "InterfacePolicy", {"kind": "cdp", "name": "cdp-on", "cdp_enabled": "true"}),
    ("edge", "PolicyGroup", {"kind": "access", "name": "edge", "aaep": "@aaep", "policies": ["@cdp"]}),
    ("ifprof", "InterfaceProfile", {"name": "leaf-101"}),
    ("swprof", "SwitchProfile", {"name": "leaf-101", "interface_profiles": ["@ifprof"]}),
    ("swsel", "SwitchSelector", {"profile": "@swprof", "name": "leaf-101"}),
    ("nodeblock", "NodeBlock", {"selector": "@swsel", "first": 101, "last": 101}),
    ("portsel", "PortSelector", {"interface_profile": "@ifprof", "name": "p1", "policy_group": "@edge"}),
    (
        "portblock",
        "PortBlock",
        {"selector": "@portsel", "name": "b1", "from_module": 1, "from_port": 1, "to_module": 1, "to_port": 2},
    ),
    ("direct", "DirectPort", {"node": "@leaf1", "coordinates": "1/5", "policy_group": "@edge"}),
    ("shop", "AciTenant", {"name": "shop"}),
    ("mgmt", "AciTenant", {"name": "mgmt"}),
    ("blue", "Context", {"tenant": "@shop", "name": "blue"}),
    ("red", "Context", {"tenant": "@shop", "name": "red"}),
    ("bd", "BridgeDomain", {"tenant": "@shop", "name": "web", "context": "@blue"}),
    ("app", "ApplicationProfile", {"tenant": "@shop", "name": "store"}),
    ("web", "EndpointGroup", {"application": "@app", "name": "web", "bridge_domain": "@bd"}),
    ("db", "EndpointGroup", {"application": "@app", "name": "db", "bridge_domain": "@bd"}),
    (
        "micro",
        "EndpointGroup",
        {"application": "@app", "name": "micro", "bridge_domain": "@bd", "epg_type": "micro", "base_epg": "@web"},
    ),
    ("subnet", "GatewaySubnet", {"bridge_domain": "@bd", "address_with_mask": "192.0.2.1/24"}),
    ("epgdom", "EpgDomain", {"epg": "@web", "domain": "@phys"}),
    ("binding", "StaticBinding", {"epg": "@web", "path": "@path", "domain": "@phys", "encap_vid": 120}),
    ("epgdom2", "EpgDomain", {"epg": "@db", "domain": "@phys"}),
    ("aaepbind", "AaepBinding", {"aaep": "@aaep", "epg": "@db", "domain": "@phys", "encap_vid": 121}),
    ("filter", "Filter", {"tenant": "@shop", "name": "https"}),
    ("entry", "FilterEntry", {"aci_filter": "@filter", "name": "https"}),
    ("contract", "Contract", {"tenant": "@shop", "name": "web"}),
    ("subject", "Subject", {"contract": "@contract", "name": "web"}),
    ("subfilter", "SubjectFilter", {"subject": "@subject", "aci_filter": "@filter"}),
    ("cif", "ContractInterface", {"tenant": "@shop", "name": "web-if", "source_contract": "@contract"}),
    ("provide", "ContractBinding", {"epg": "@web", "role": "provide", "contract": "@contract"}),
    ("inherit", "ContractInheritance", {"epg": "@db", "source_epg": "@web"}),
    ("vcenter", "VmmController", {"domain": "@vmm", "name": "vc", "vendor": "vmware"}),
    ("workload", "WorkloadBinding", {"epg": "@web", "interface_key": "vm-1:eth0", "domain": "@vmm"}),
    ("container", "ContainerMapping", {"cluster_key": "k8s", "kind": "namespace", "epg": "@web", "domain": "@vmm"}),
    ("criterion", "MicroCriterion", {"micro_epg": "@micro", "sequence": 1, "attribute_type": "vm_name", "value": "a"}),
    ("esg", "SecurityGroup", {"application": "@app", "name": "web", "context": "@blue"}),
    ("selector", "SecuritySelector", {"esg": "@esg", "kind": "epg", "selector_key": "db", "epg": "@db"}),
    ("l2out", "L2Out", {"tenant": "@shop", "name": "l2", "bridge_domain": "@bd", "domain": "@l2dom"}),
    (
        "l2att",
        "L2Attachment",
        {"l2out": "@l2out", "node_profile": "n", "interface_profile": "i", "path": "@path", "encap_vid": 130},
    ),
    ("l3out", "L3Out", {"tenant": "@shop", "name": "wan", "context": "@blue", "domain": "@l3dom"}),
    ("routemap", "RouteProfile", {"tenant": "@shop", "l3out": "@l3out", "name": "out"}),
    ("bdout", "BdOutside", {"bridge_domain": "@bd", "l3out": "@l3out", "route_profile": "@routemap"}),
    ("nodeprof", "LogicalNodeProfile", {"l3out": "@l3out", "name": "border"}),
    ("routed", "RoutedNode", {"profile": "@nodeprof", "node": "@leaf1", "router_id": "192.0.2.101"}),
    ("lifprof", "LogicalInterfaceProfile", {"node_profile": "@nodeprof", "name": "uplinks"}),
    (
        "attachment",
        "RoutedAttachment",
        {"profile": "@lifprof", "path": "@path", "attachment_type": "routed_port", "domain": "@l3dom"},
    ),
    ("raddress", "RoutedAddress", {"attachment": "@attachment", "address_with_mask": "198.51.100.1/30"}),
    ("bgp", "BgpPeer", {"routed_node": "@routed", "neighbor_prefix": "198.51.100.2/32", "remote_asn": 64500}),
    ("route", "StaticRoute", {"routed_node": "@routed", "prefix": "203.0.113.0/24"}),
    ("hop", "NextHop", {"route": "@route", "address": "198.51.100.2"}),
    ("internet", "ExternalEpg", {"l3out": "@l3out", "name": "internet"}),
    ("anywhere", "ExternalSubnet", {"external_epg": "@internet", "prefix": "0.0.0.0/0"}),
    ("term", "RouteTerm", {"profile": "@routemap", "sequence": 1}),
    ("assign", "RouteAssignment", {"l3out": "@l3out", "direction": "export", "profile": "@routemap"}),
    ("leak", "SharedService", {"provider_context": "@blue", "consumer_context": "@red", "contract": "@contract"}),
    ("mcast", "MulticastPolicy", {"context": "@blue", "name": "pim"}),
    ("teppool", "TepPool", {"pod": "@pod", "kind": "internal", "cidr": "10.0.0.0/16"}),
    ("tep", "TepAddress", {"pod": "@pod", "address": "10.0.0.1"}),
    ("ipn", "Transport", {"fabric": "@east", "name": "ipn", "kind": "ipn"}),
    ("ipnend", "TransportEnd", {"fabric": "@east", "transport": "@ipn", "node": "@spine", "port": "eth1/9"}),
    (
        "overlay",
        "OverlayPeer",
        {"fabric": "@east", "transport": "@ipn", "local_node": "@spine", "remote_address": "10.1.0.1"},
    ),
    ("extdom", "ExternalDomain", {"external_identifier": "Campus EVPN"}),
    ("handoff", "Handoff", {"external_domain": "@extdom", "name": "campus"}),
    ("firewall", "ServiceCluster", {"tenant": "@shop", "name": "fw"}),
    ("fwmember", "ServiceMember", {"cluster": "@firewall", "name": "fw-1"}),
    ("inside", "ServiceConnector", {"cluster": "@firewall", "name": "inside", "bridge_domain": "@bd"}),
    ("graph", "ServiceGraph", {"tenant": "@shop", "name": "fw"}),
    ("fwnode", "GraphNode", {"graph": "@graph", "name": "n1", "service_cluster": "@firewall"}),
    ("graphedge", "GraphEdge", {"graph": "@graph", "source": "consumer", "destination": "n1"}),
    ("pbr", "RedirectPolicy", {"tenant": "@shop", "name": "fw"}),
    ("pbrdest", "RedirectDestination", {"policy": "@pbr", "address": "192.0.2.10"}),
    (
        "graphbind",
        "GraphBinding",
        {
            "subject": "@subject",
            "graph": "@graph",
            "node": "@fwnode",
            "side": "consumer",
            "connector": "@inside",
            "redirect_policy": "@pbr",
            "context": "@blue",
        },
    ),
    ("vsans", "VsanBlock", {"domain": "@fc", "first": 10, "last": 20}),
    (
        "storage",
        "StorageAttachment",
        {"epg": "@web", "path": "@path", "domain": "@fc", "vsan": 10, "mode": "fc"},
    ),
    ("oob", "ManagementEpg", {"tenant": "@mgmt", "name": "oob", "kind": "oob"}),
    ("mgmtip", "ManagementAddress", {"node": "@leaf1", "management_epg": "@oob", "address": "192.0.2.201/24"}),
    ("ntp", "FabricPolicy", {"kind": "ntp", "name": "ntp"}),
    ("ntpuse", "PolicyAssignment", {"policy": "@ntp", "target_pod": "@pod"}),
    ("relay", "RelayPolicy", {"tenant": "@shop", "name": "dhcp"}),
    ("ndo", "Orchestrator", {"display_name": "Global"}),
    ("site1", "Site", {"display_name": "East", "kind": "aci", "fabric": "@east"}),
    ("site2", "Site", {"display_name": "West", "kind": "aci", "fabric": "@west"}),
    ("isn", "Transport", {"orchestrator": "@ndo", "name": "isn", "kind": "isn"}),
    ("sites", "SiteConnection", {"site_a": "@site1", "site_b": "@site2", "transport": "@isn"}),
    ("otenant", "OrchestratedTenant", {"policy_name": "shop"}),
    ("tplace", "TenantPlacement", {"orchestrated_tenant": "@otenant", "site": "@site1", "local_tenant": "@shop"}),
    ("schema", "Schema", {"name": "commerce"}),
    (
        "store",
        "Template",
        {"family": "application", "schema": "@schema", "orchestrated_tenant": "@otenant", "name": "store"},
    ),
    (
        "routing",
        "Template",
        {"family": "application", "schema": "@schema", "orchestrated_tenant": "@otenant", "name": "routing"},
    ),
    ("tdep", "TemplateDependency", {"template": "@store", "requires": "@routing"}),
    ("placement", "Placement", {"template": "@store", "site": "@site1"}),
    ("tobject", "TemplateObject", {"template": "@store", "kind": "EndpointGroup", "relative_key": "web"}),
    (
        "override",
        "SiteOverride",
        {"template_object": "@tobject", "site": "@site1", "field": "encap_vid", "override_value": "120"},
    ),
    ("real", "Realization", {"template_object": "@tobject", "site": "@site1", "local_key": "web"}),
    ("cloud", "CloudSite", {"provider": "aws", "account_ref": "example"}),
    ("cloudmap", "CloudMapping", {"cloud_site": "@cloud", "region": "us-east-1", "network_key": "vpc-1"}),
    ("alias", "CoreAlias", {"fabric": "@east", "core_model": "ipam.vrf", "alias": "blue"}),
    ("source", "Source", {"name": "East APIC", "fabric": "@east"}),
)


def page(model: type, action: str = "add") -> str:
    """Return the URL of a model's page."""
    return reverse(f"plugins:nautobot_aci_models:{model._meta.model_name}_{action}")


class EveryFormTests(TestCase):
    """What holds for each generated form, so that a new model can't miss it."""

    def setUp(self) -> None:
        super().setUp()
        self.user.is_superuser = True
        self.user.save()

    def test_related_records_are_chosen_with_nautobots_picker(self) -> None:
        for model in EDITABLE_MODELS:
            form = FORMS_BY_MODEL[model]()
            for name, field in form.fields.items():
                if not isinstance(field, forms.ModelChoiceField):
                    continue
                with self.subTest(model=model.__name__, field=name):
                    self.assertTrue(field.embedded_search)
                    target = field.queryset.model
                    if field.embedded_create:
                        reverse(get_route_for_model(target, "add"))
                    if target in SPECS_BY_MODEL:
                        self.assertNotEqual(field.embedded_create, SPECS_BY_MODEL[target].read_only_api)
                    filters = set(get_filterset_for_model(target)().filters)
                    self.assertLessEqual(set(field.query_params) - {"exclude_m2m", "sort"}, filters)
                    for value in field.query_params.values():
                        if str(value).startswith("$"):
                            self.assertIn(value[1:], form.fields)

    def test_picker_keeps_the_label_help_and_limits_of_the_model_field(self) -> None:
        for model in EDITABLE_MODELS:
            fields = FORMS_BY_MODEL[model].base_fields
            for db_field in (*model._meta.fields, *model._meta.many_to_many):
                if type(db_field) not in (ForeignKey, ManyToManyField) or db_field.name not in fields:
                    continue
                field = fields[db_field.name]
                with self.subTest(model=model.__name__, field=db_field.name):
                    self.assertEqual(field.required, not db_field.blank)
                    # The source form explains what happens when its fabric is left blank.
                    if (model, db_field.name) != (Source, "fabric"):
                        self.assertEqual(str(field.help_text), str(db_field.help_text))
                    self.assertEqual(str(field.label).lower(), str(db_field.verbose_name).lower())
                    self.assertEqual(field.get_limit_choices_to() or {}, db_field.get_limit_choices_to())

    def test_every_create_page_renders(self) -> None:
        for model in EDITABLE_MODELS:
            with self.subTest(model=model.__name__):
                response = self.client.get(page(model))
                self.assertContains(response, FORM_SCRIPT)
                # Nautobot's slug script breaks the page when it finds this ID.
                self.assertNotContains(response, 'id="id_key"')

    def test_every_form_saves_a_record_whose_choices_the_pickers_offer(self) -> None:
        made: dict[str, Any] = {}
        roots: dict[str, Any] = {}

        def resolve(value: Any) -> Any:
            if isinstance(value, list):
                return [resolve(item) for item in value]
            return str(made[value[1:]].pk) if str(value).startswith("@") else value

        for name, model_name, entered in RECORDS:
            model = MODELS[model_name]
            blank = FORMS_BY_MODEL[model]()
            data = {key: blank[key].value() for key in blank.fields}
            data = {key: value for key, value in data.items() if value is not None and value is not False}
            scope = getattr(model, "scope_field", "")
            data.update({scope: roots[scope].pk} if scope else {})
            data.update({key: resolve(value) for key, value in entered.items()})
            for key in entered:
                self.assert_offered(model, key, data)
            with self.subTest(record=name, model=model_name):
                response = self.client.post(page(model), data)
                errors = response.context["form"].errors if response.status_code == 200 else {}
                self.assertEqual((response.status_code, dict(errors)), (302, {}))
                made[name] = model.objects.latest("created")
            if model in STATUS_BEARING_MODELS:
                roots[model_name.lower()] = made[name]
        self.assertEqual({type(record) for record in made.values()}, set(EDITABLE_MODELS))

    def assert_offered(self, model: type, name: str, data: dict[str, Any]) -> None:
        """Check that a picker's filters let through the record that the form accepts."""
        db_field = model._meta.get_field(name)
        if type(db_field) not in (ForeignKey, ManyToManyField):
            return
        params = {}
        for key, value in choice_filters(db_field).items():
            value = data.get(value[1:]) if value.startswith("$") else value
            if value:
                params[key] = [str(value)]
        filterset = get_filterset_for_model(db_field.related_model)(params, db_field.related_model.objects.all())
        with self.subTest(model=model.__name__, picker=name, filters=params):
            self.assertEqual(dict(filterset.errors), {})
            chosen = data[name] if isinstance(data[name], list) else [data[name]]
            self.assertEqual(filterset.qs.filter(pk__in=chosen).count(), len(chosen))


class KeyTests(TestCase):
    """Keys that are made from a name."""

    def setUp(self) -> None:
        super().setUp()
        self.user.is_superuser = True
        self.user.save()

    def test_a_fabric_needs_only_a_name(self) -> None:
        response = self.client.post(
            page(Fabric),
            {
                "display_name": "1 East v2.0",
                "status": Status.objects.get(name="Active").pk,
                "cluster_kind": "unknown",
                "deployment": "standard",
            },
        )
        fabric = Fabric.objects.get()
        self.assertRedirects(response, fabric.get_absolute_url(), fetch_redirect_response=False)
        self.assertEqual((fabric.key, fabric.canonical_key), ("1-east-v2-0", '["Fabric","1-east-v2-0"]'))

    def test_a_taken_key_gets_a_number_within_its_parent(self) -> None:
        for number, expected in enumerate(("east", "east-2", "east-3"), start=1):
            fabric = Fabric(display_name="East")
            fabric.validated_save()
            self.assertEqual(fabric.key, expected)
            Pod(fabric=fabric, number=number, name="pod").validated_save()
        for pod, expected in ((0, "lab"), (0, "lab-2"), (1, "lab")):
            place = RemoteLocation(name="Lab", parent_pod=Pod.objects.order_by("number")[pod])
            place.validated_save()
            self.assertEqual(place.key, expected)

    def test_a_numbered_key_still_fits(self) -> None:
        keys = []
        for _ in range(2):
            fabric = Fabric(display_name="a" * 80)
            fabric.validated_save()
            keys.append(fabric.key)
        self.assertEqual(keys, ["a" * 63, "a" * 61 + "-2"])

    def test_a_typed_key_is_kept_and_never_numbered(self) -> None:
        Fabric(display_name="East", key="old_style_key").validated_save()
        self.assertEqual(Fabric.objects.get().key, "old_style_key")
        with self.assertRaisesMessage(ValidationError, "already exists"):
            Fabric(display_name="Other", key="old_style_key").validated_save()

    def test_a_name_without_usable_characters_asks_for_a_key(self) -> None:
        self.assertEqual(make_slug_key("東京", suffix="-2"), "")
        form = FORMS_BY_MODEL[Fabric]({"display_name": "東京"})
        self.assertIn("None can be made from the Display Name", form.errors["key"][0])

    def test_a_key_can_be_made_from_two_fields(self) -> None:
        orchestrator = Orchestrator(display_name="Global")
        orchestrator.validated_save()
        cloud = CloudSite(orchestrator=orchestrator, provider="aws", account_ref="Example.1")
        cloud.validated_save()
        self.assertEqual(cloud.key, "aws-example-1")

    def test_an_existing_key_is_shown_but_does_not_follow_the_name(self) -> None:
        fabric = Fabric(display_name="East")
        fabric.validated_save()
        url = f"{fabric.get_absolute_url()}edit/"
        form = self.client.get(url).context["form"]
        self.assertTrue(form.fields["key"].disabled)
        data = {key: form[key].value() for key in form.fields if form[key].value() not in (None, False)}
        self.client.post(url, {**data, "display_name": "Renamed", "key": "renamed"})
        fabric.refresh_from_db()
        self.assertEqual((fabric.key, fabric.display_name), ("east", "Renamed"))


class StatusTests(TestCase):
    """Statuses of fabrics and orchestrators."""

    def setUp(self) -> None:
        super().setUp()
        self.user.is_superuser = True
        self.user.save()

    def test_models_with_a_status_are_offered_in_the_status_form(self) -> None:
        response = self.client.get(reverse("extras:status_add"), headers={"HX-Request": "true"})
        offered = response.context["form"].fields["content_types"].queryset
        for model in STATUS_BEARING_MODELS:
            self.assertIn(ContentType.objects.get_for_model(model), offered)

    def test_a_status_created_inline_can_be_used(self) -> None:
        content_type = ContentType.objects.get_for_model(Fabric)
        response = self.client.post(
            reverse("extras:status_add"),
            {"name": "Pilot", "color": "9e9e9e", "content_types": [content_type.pk]},
            headers={"HX-Request": "true"},
            follow=True,
        )
        form = FORMS_BY_MODEL[Fabric](
            {
                "display_name": "East",
                "status": response.json()["id"],
                "cluster_kind": "unknown",
                "deployment": "standard",
            }
        )
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.save().status.name, "Pilot")

    def test_status_is_required_and_starts_as_active(self) -> None:
        active = Status.objects.get(name="Active")
        for model in STATUS_BEARING_MODELS:
            with self.subTest(model=model.__name__):
                form = FORMS_BY_MODEL[model](instance=model())
                self.assertEqual(form["status"].value(), active.pk)
                self.assertIn("status", FORMS_BY_MODEL[model]({"display_name": "East"}).errors)
                saved = model.objects.create(display_name="East")
                self.assertEqual(saved.status, active)

    def test_a_chosen_status_is_not_replaced(self) -> None:
        planned = Status.objects.get(name="Planned")
        form = FORMS_BY_MODEL[Fabric](instance=Fabric(), initial={"status": planned.pk})
        self.assertEqual(form["status"].value(), planned.pk)
        self.assertEqual(Fabric.objects.create(display_name="East", status=planned).status, planned)


class RegisteredFeatureTests(TestCase):
    """Nautobot features that only cover the models an app registers."""

    def test_every_model_supports_nautobots_extras(self) -> None:
        names = {model._meta.model_name for model in ALL_MODELS}
        for feature in ("custom_links", "custom_validators", "export_templates", "webhooks"):
            with self.subTest(feature=feature):
                self.assertEqual(set(registry["model_features"][feature]["nautobot_aci_models"]), names)


class InlineFormTests(TestCase):
    """Forms that open inside other forms, and the hand-written pages that open them."""

    def setUp(self) -> None:
        super().setUp()
        self.user.is_superuser = True
        self.user.save()

    def test_inline_form_starts_from_what_was_chosen(self) -> None:
        fabric = Fabric(display_name="East")
        fabric.validated_save()
        widget = FORMS_BY_MODEL[MODELS["BridgeDomain"]]().fields["context"].widget
        self.assertEqual(json.loads(widget.attrs["data-aci-prefill"]), ["fabric", "tenant"])
        response = self.client.get(page(Site), {"fabric": fabric.pk}, headers={"HX-Request": "true"})
        self.assertContains(response, "embedded_id_record_key")
        self.assertContains(response, FORM_SCRIPT)
        self.assertEqual(str(response.context["form"]["fabric"].value()), str(fabric.pk))

    def test_hand_written_pages_offer_inline_create_only_where_it_helps(self) -> None:
        Fabric(display_name="East").validated_save()
        for name, creates in (
            ("wizard", {"domain", "paths"}),
            ("bulk", {"domain"}),
            ("retire", set()),
            ("copy", set()),
        ):
            with self.subTest(page=name):
                response = self.client.get(reverse(f"plugins:nautobot_aci_models:{name}"))
                form = response.context["form"]
                pickers = {key: item for key, item in form.fields.items() if hasattr(item, "embedded_create")}
                self.assertEqual({key for key, item in pickers.items() if item.embedded_create}, creates)
                self.assertContains(response, 'data-bs-target="#embedded_action_modal"', len(pickers) + len(creates))
                self.assertContains(response, 'id="embedded_action_modal"', 1)

    def test_create_button_needs_the_permission_to_add(self) -> None:
        self.user.is_superuser = False
        self.user.save()
        Fabric(display_name="East").validated_save()
        self.add_permissions("nautobot_aci_models.view_fabric")
        response = self.client.get(reverse("plugins:nautobot_aci_models:wizard"))
        self.assertContains(response, "Search ACI Domains")
        self.assertNotContains(response, "Add a new ACI Domain")


class RestTests(APITestCase):
    """What a REST client may leave out."""

    def setUp(self) -> None:
        super().setUp()
        self.user.is_superuser = True
        self.user.save()

    def create(self, model: type, **data: Any) -> Any:
        """Create a record through the REST API."""
        url = reverse(f"plugins-api:nautobot_aci_models-api:{model._meta.model_name}-list")
        return self.client.post(url, data, format="json", **self.header)

    def test_key_and_status_are_optional(self) -> None:
        response = self.create(Fabric, display_name="East")
        self.assertHttpStatus(response, 201)
        fabric = Fabric.objects.get()
        self.assertEqual((fabric.key, fabric.status.name), ("east", "Active"))
        orchestrator = self.create(Orchestrator, display_name="Global").json()["id"]
        for expected in ("cloud", "cloud-2"):
            data = {"orchestrator": orchestrator, "external_identifier": "Cloud", "fabric": fabric.pk}
            response = self.create(MODELS["ExternalDomain"], **data)
            self.assertHttpStatus(response, 201)
            self.assertEqual(response.json()["key"], expected)
        response = self.create(Site, orchestrator=orchestrator, display_name="East", kind="aci", fabric=fabric.pk)
        self.assertHttpStatus(response, 201)
        self.assertEqual(response.json()["key"], "east")

    def test_an_update_may_leave_the_key_out(self) -> None:
        fabric = Fabric.objects.create(display_name="East")
        pod = Pod.objects.create(fabric=fabric, number=1, name="pod-1")
        data = {"name": "Lab", "parent_pod": pod.pk, "fabric": fabric.pk}
        url = self.create(RemoteLocation, **data).json()["url"]
        response = self.client.put(url, {**data, "name": "Renamed"}, format="json", **self.header)
        self.assertHttpStatus(response, 200)
        self.assertEqual(response.json()["key"], "lab")
        self.assertHttpStatus(self.client.patch(url, {"key": "other"}, format="json", **self.header), 400)

    def test_csv_import_may_leave_the_key_and_status_out(self) -> None:
        url = reverse("plugins-api:nautobot_aci_models-api:fabric-list")
        csv = "display_name,cluster_kind\nEast,physical\nWest,physical\n"
        response = self.client.post(url, csv, content_type="text/csv", **self.header)
        self.assertHttpStatus(response, 201)
        self.assertEqual(
            list(Fabric.objects.values_list("key", "status__name")), [("east", "Active"), ("west", "Active")]
        )

    def test_unusable_names_and_empty_statuses_are_explained(self) -> None:
        self.assertIn("Enter a key", str(self.create(Fabric, display_name="東京").json()["key"]))
        self.assertIn("status", self.create(Fabric, display_name="East", status=None).json())
