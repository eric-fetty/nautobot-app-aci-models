"""List pages: links to related records, extra columns, filter forms, and what the filters return."""

from __future__ import annotations

from typing import Any
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.db import connection
from django.db.models import Model
from django.test import RequestFactory
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django_tables2 import RequestConfig
from nautobot.apps.tables import ColoredLabelColumn
from nautobot.apps.testing import TestCase
from nautobot.core.utils.filtering import get_filterset_parameter_form_field
from nautobot.extras.models import Status
from nautobot.ipam.models import VLAN, IPAddress, Namespace, Prefix

from nautobot_aci_models.filters import FILTERSETS_BY_MODEL, relation_fields, scope_paths
from nautobot_aci_models.forms import FILTER_FORMS_BY_MODEL
from nautobot_aci_models.models import (
    AccessPath,
    AciTenant,
    ApplicationProfile,
    BridgeDomain,
    Context,
    Contract,
    ContractBinding,
    ControllerMember,
    Domain,
    EndpointGroup,
    ExternalEpg,
    Fabric,
    FabricNode,
    Finding,
    GatewaySubnet,
    L3Out,
    Orchestrator,
    Ownership,
    Pod,
    ProtectionGroup,
    Source,
    StaticBinding,
)
from nautobot_aci_models.registry_meta import MODEL_ROUTE_SPECS, is_internal_field
from nautobot_aci_models.tables import TABLES_BY_MODEL, RelatedObjectColumn, RelatedObjectsColumn, display_paths
from nautobot_aci_models.tests.test_population_coverage import CoverageTestCase

User = get_user_model()


def page(name: str, **kwargs: Any) -> str:
    """Return the URL of a page of this app."""
    return reverse(f"plugins:nautobot_aci_models:{name}", kwargs=kwargs or None)


def names_shown_by(model: type[Model]) -> Model:
    """Build an unsaved record that has only the relations a list loads; reading any other would run a query."""
    record = model()
    loaded = {path.split("__")[0] for path in display_paths(model)}
    for field in relation_fields(model):
        if field.many_to_many:
            continue
        if field.name in loaded:
            setattr(record, field.name, names_shown_by(field.related_model))
        else:
            setattr(record, field.attname, uuid4())
    return record


class EveryListTests(TestCase):
    """Rules that hold for every record type, including ones added later."""

    def test_related_records_are_links_and_every_filter_field_works(self) -> None:
        for spec in MODEL_ROUTE_SPECS:
            columns = TABLES_BY_MODEL[spec.model].base_columns
            fields = FILTER_FORMS_BY_MODEL[spec.model]({}).fields
            filters = FILTERSETS_BY_MODEL[spec.model]().filters
            with self.subTest(model=spec.model.__name__):
                self.assertEqual(set(fields) - set(filters), set())
                for field in relation_fields(spec.model):
                    expected = RelatedObjectsColumn if field.many_to_many else RelatedObjectColumn
                    if field.related_model is Status:
                        expected = ColoredLabelColumn
                    self.assertIsInstance(columns[field.name], expected, field.name)
                    self.assertIn(field.name, fields)
                own = [field for field in spec.model._meta.concrete_fields if not field.is_relation]
                offered = {name.split("__")[0] for name in fields}
                self.assertEqual({field.name for field in own if is_internal_field(field)} & offered, set())
                self.assertGreater(len(offered & {field.name for field in own}), 0)

    def test_every_filter_opens_in_the_advanced_tab(self) -> None:
        for model, filterset_class in FILTERSETS_BY_MODEL.items():
            filterset = filterset_class()
            for name in filterset.filters:
                with self.subTest(model=model.__name__, filter=name):
                    get_filterset_parameter_form_field(model, name, filterset=filterset)

    def test_every_row_opens_its_record(self) -> None:
        """At least one default column that is never empty leads to the row's own page."""
        for model, table in TABLES_BY_MODEL.items():
            shown = [name for name in table.Meta.default_columns if name not in ("pk", "actions")]
            own = [name for name in shown if not model._meta.get_field(name).is_relation]
            linked = [name for name in own if getattr(table.base_columns[name], "link", None)]
            # A key may be left out of a form, but every saved record has one.
            always_filled = [name for name in linked if name == "key" or not model._meta.get_field(name).blank]
            with self.subTest(model=model.__name__):
                self.assertTrue(always_filled)

    def test_names_of_related_records_need_no_further_queries(self) -> None:
        related = {field.related_model for model in TABLES_BY_MODEL for field in relation_fields(model)}
        for model in related & set(TABLES_BY_MODEL):
            with self.subTest(model=model.__name__), self.assertNumQueries(0):
                str(names_shown_by(model))


class QueryCountTests(CoverageTestCase):
    """A longer page of a populated fabric takes no more queries than a short one."""

    def count_queries(self, table_class: type, rows: int) -> int:
        """Render every column for a number of rows."""
        meta = type("Meta", (table_class.Meta,), {"default_columns": ()})
        every_column = type(table_class.__name__, (table_class,), {"__module__": __name__, "Meta": meta})
        request = RequestFactory().get("/")
        request.user = self.admin
        with CaptureQueriesContext(
            connection,
        ) as queries:
            table = every_column(table_class.Meta.model.objects.all())
            RequestConfig(request, {"per_page": rows}).configure(table)
            table.as_html(request)
        return len(queries)

    def test_every_column_of_every_list(self) -> None:
        self.populate()
        measured = 0
        for model, table_class in TABLES_BY_MODEL.items():
            if model.objects.count() < 2:
                continue
            measured += 1
            with self.subTest(model=model.__name__):
                # Many-to-many fields take one query for each step to a name, once any row on the page has one.
                many = [field.related_model for field in relation_fields(model) if field.many_to_many]
                steps = sum(1 + sum(path.count("__") + 1 for path in display_paths(target)) for target in many)
                self.count_queries(table_class, 1)
                self.assertLessEqual(self.count_queries(table_class, 50), self.count_queries(table_class, 1) + steps)
        self.assertGreater(measured, 30)


class FilterResultTests(TestCase):
    """What the lists return, and how they show it."""

    def setUp(self) -> None:
        super().setUp()
        self.admin = User.objects.create_superuser(username="lister", email="l@example.com", password="pass")
        self.client.force_login(self.admin)
        self.east, self.west = self.add_site("east"), self.add_site("west")
        self.epg, self.port, self.vpc = self.east["epg"], self.east["port"], self.east["vpc"]
        self.vlan = VLAN.objects.create(name="web", vid=120, status=Status.objects.get(name="Active"))
        self.port.vlan = self.vlan
        self.port.save()

    @staticmethod
    def save(record: Any) -> Any:
        """Validate and save a record."""
        record.validated_save()
        return record

    def add_site(self, key: str) -> dict[str, Any]:
        """Create a fabric whose tenant "shop" has an EPG on one port and one vPC."""
        save = self.save
        fabric = save(Fabric(key=key, display_name=key.title(), cluster_kind="physical"))
        pod = save(Pod(fabric=fabric, number=1, name="pod-1"))
        leaves = [
            save(FabricNode(fabric=fabric, pod=pod, node_id=number, name=f"leaf-{number}", role="leaf"))
            for number in (101, 102, 103)
        ]
        pair = save(ProtectionGroup(fabric=fabric, group_id=10, name="pair", node_a=leaves[0], node_b=leaves[1]))
        domain = save(Domain(fabric=fabric, kind="physical", name="servers"))
        common = save(AciTenant(fabric=fabric, name="common", kind="common"))
        tenant = save(AciTenant(fabric=fabric, name="shop"))
        context = save(Context(tenant=common, name="shared"))
        bridge_domain = save(BridgeDomain(tenant=common, name="web", context=context))
        application = save(ApplicationProfile(tenant=tenant, name="store"))
        epg = save(EndpointGroup(application=application, name="web", bridge_domain=bridge_domain))
        port = AccessPath(
            fabric=fabric,
            pod=pod,
            kind="port",
            node=leaves[2],
            module=1,
            port=7,
            path_key="topology/pod-1/paths-103/pathep-[eth1/7]",
        )
        bundle = AccessPath(
            fabric=fabric,
            pod=pod,
            kind="vpc",
            protection_group=pair,
            bundle_name="esx",
            path_key="topology/pod-1/protpaths-101-102/pathep-[esx]",
        )
        port_binding = StaticBinding(epg=epg, path=port, domain=domain, encap_vid=120)
        vpc_binding = StaticBinding(epg=epg, path=bundle, encap_vid=130)
        for record in (port, bundle, port_binding, vpc_binding):
            record.save()
        return {
            "fabric": fabric,
            "leaves": leaves,
            "common": common,
            "tenant": tenant,
            "context": context,
            "bridge_domain": bridge_domain,
            "domain": domain,
            "epg": epg,
            "port": port_binding,
            "vpc": vpc_binding,
        }

    def found(self, model: type[Model], **params: Any) -> set[Any]:
        """Return the records a list shows for some query parameters."""
        filterset = FILTERSETS_BY_MODEL[model](params, model.objects.all())
        self.assertTrue(filterset.is_valid(), filterset.errors)
        return set(filterset.qs)

    def test_static_bindings_narrow_down_by_scope_and_link(self) -> None:
        both, west = {self.port, self.vpc}, {self.west["port"], self.west["vpc"]}
        shop, leaves = self.east["tenant"], self.east["leaves"]
        for params, expected in (
            ({"fabric": ["east"]}, both),
            ({"fabric": [str(self.east["fabric"].pk)]}, both),
            ({"fabric__n": ["east"]}, west),
            ({"tenant": [str(shop.pk)]}, both),
            ({"tenant": ["shop"]}, both | west),
            # The bridge domain and VRF belong to "common", but the EPG does not.
            ({"tenant": ["common"]}, set()),
            ({"context": [str(self.east["context"].pk)]}, both),
            ({"fabric": ["east"], "domain": ["servers"]}, {self.port}),
            ({"fabric": ["east"], "domain": ["null"]}, {self.vpc}),
            ({"fabric": ["east"], "has_domain": "False"}, {self.vpc}),
            ({"fabric": ["east"], "encap_vid": ["130"]}, {self.vpc}),
            ({"node": [str(leaves[2].pk)]}, {self.port}),
            ({"node": [str(leaves[1].pk)]}, {self.vpc}),
            ({"has_vlan": "True"}, {self.port}),
            ({"has_vlan": "false", "fabric": ["east"]}, {self.vpc}),
            ({"vlan": ["web"]}, {self.port}),
        ):
            with self.subTest(params=params):
                self.assertEqual(self.found(StaticBinding, **params), expected)

    def test_overview_opens_the_unmapped_switches_of_the_chosen_fabric(self) -> None:
        fabric = self.east["fabric"]
        response = self.client.get(reverse("plugins:nautobot_aci_models:overview"), {"fabric": fabric.pk})
        self.assertContains(response, f"?has_device=False&amp;fabric={fabric.pk}")

    def test_switches_are_found_by_node_id(self) -> None:
        found = FILTERSETS_BY_MODEL[FabricNode]({"q": "103"}, FabricNode.objects.all()).qs
        self.assertCountEqual(found, [self.east["leaves"][2], self.west["leaves"][2]])

    def test_scope_is_found_through_any_parent(self) -> None:
        east = self.east
        on_bd = self.save(GatewaySubnet(bridge_domain=east["bridge_domain"], address_with_mask="192.0.2.1/24"))
        on_epg = self.save(GatewaySubnet(epg=self.epg, address_with_mask="198.51.100.1/24"))
        self.assertEqual(self.found(GatewaySubnet, tenant=["common"]), {on_bd})
        self.assertEqual(self.found(GatewaySubnet, tenant=["shop"]), {on_epg})
        self.assertEqual(self.found(GatewaySubnet, tenant__n=["shop"]), {on_bd})
        self.assertEqual(self.found(GatewaySubnet, context=["shared"]), {on_bd, on_epg})
        self.assertEqual(self.found(GatewaySubnet, context=["null"]), set())

        contract = self.save(Contract(tenant=east["common"], name="web"))
        wan = self.save(Domain(fabric=east["fabric"], kind="l3_external", name="wan"))
        outside = self.save(L3Out(tenant=east["common"], name="wan", context=east["context"], domain=wan))
        external = self.save(ExternalEpg(l3out=outside, name="any"))
        provider = self.save(ContractBinding(epg=self.epg, role="provide", contract=contract))
        consumer = self.save(ContractBinding(external_epg=external, role="consume", contract=contract))
        self.assertEqual(self.found(ContractBinding, tenant=["shop"]), {provider})
        self.assertEqual(self.found(ContractBinding, tenant=["common"]), {consumer})

    def test_either_address_counts_as_a_linked_ip_address(self) -> None:
        namespace = Namespace.objects.first()
        active = Status.objects.get(name="Active")
        Prefix.objects.create(prefix="192.0.2.0/24", namespace=namespace, status=active)
        address = IPAddress.objects.create(address="192.0.2.11/24", namespace=namespace, status=active)
        members = [
            self.save(
                ControllerMember(fabric=self.east["fabric"], member_id=number, oob_ip=address if number == 1 else None)
            )
            for number in (1, 2)
        ]
        self.assertEqual(self.found(ControllerMember, has_ip_address="True"), {members[0]})
        self.assertEqual(self.found(ControllerMember, has_ip_address="False"), {members[1]})
        self.assertEqual(self.found(ControllerMember, has_inband_ip="True"), set())
        self.assertEqual(self.found(ControllerMember, oob_ip=["192.0.2.11"]), {members[0]})

    def test_list_page_links_every_related_record(self) -> None:
        self.assertIn("vlan", TABLES_BY_MODEL[StaticBinding].Meta.default_columns)
        response = self.client.get(page("staticbinding_list"), {"has_vlan": "True"}, headers={"HX-Request": "true"})
        for record in (self.port, self.epg, self.port.path, self.port.domain, self.vlan, self.east["fabric"]):
            self.assertContains(response, f'href="{record.get_absolute_url()}"')
        response = self.client.get(page("staticbinding_list"), {"domain": "null"}, headers={"HX-Request": "true"})
        self.assertContains(response, "&mdash;")
        self.assertNotContains(response, "None")

    def test_records_without_a_page_are_not_links(self) -> None:
        self.assertIsNone(TABLES_BY_MODEL[Finding].base_columns["fabric"].link.url(None))
        self.assertIsNone(TABLES_BY_MODEL[Finding].base_columns["fabric"].link.url(self.admin))

    def test_links_from_other_pages_show_their_filter_in_the_form(self) -> None:
        source = Source(name="apic", root_kind="fabric", fabric=self.east["fabric"], adapter_profile="apic-6.0")
        source.save()
        for number, is_stale in enumerate((True, False)):
            Ownership.objects.create(
                source=source,
                fabric=self.east["fabric"],
                model_label="AciTenant",
                object_uuid=uuid4(),
                external_key=f"uni/tn-{number}",
                is_stale=is_stale,
            )
        params = {"source": str(source.pk), "is_stale": "true"}
        response = self.client.get(page("ownership_list"), params, headers={"HX-Request": "true"})
        self.assertContains(response, "uni/tn-0")
        self.assertNotContains(response, "uni/tn-1")
        response = self.client.get(page("ownership_list"), params)
        self.assertContains(response, '<option value="True" selected>Yes</option>', html=True)
        self.assertContains(response, f'<option value="{source.pk}" selected>{source}</option>', html=True)

    def test_form_narrows_pickers_and_keeps_typed_values(self) -> None:
        form = FILTER_FORMS_BY_MODEL[StaticBinding]({"encap_vid": ["120"], "fabric": [str(self.east["fabric"].pk)]})
        html = {name: str(form[name]) for name in ("fabric", "tenant", "epg", "bridge_domain", "encap_vid")}
        self.assertIn('value="120"', html["encap_vid"])
        self.assertIn("East (east)", html["fabric"])
        self.assertNotIn("$fabric", html["fabric"])
        for name in ("tenant", "epg", "bridge_domain"):
            self.assertIn('data-query-param-fabric="[&quot;$fabric&quot;]"', html[name])
        self.assertIn("$tenant", html["epg"])
        # An EPG may use a bridge domain of tenant "common".
        self.assertNotIn("$tenant", html["bridge_domain"])
        self.assertEqual(list(form.fields)[:4], ["q", "fabric", "tenant", "application"])

    def test_key_field_does_not_look_like_a_slug_field(self) -> None:
        """Nautobot 3.1 stops initializing the page when it finds an "id_key" without a source field."""
        for model in (Fabric, Orchestrator):
            self.assertNotContains(self.client.get(page(f"{model._meta.model_name}_list")), 'id="id_key"')

    def test_pages_with_their_own_tables_link_related_records(self) -> None:
        response = self.client.get(page("trace_binding", pk=self.port.pk))
        for record in (self.epg, self.epg.application.tenant, self.epg.bridge_domain, self.port.path, self.port.domain):
            self.assertContains(response, f'href="{record.get_absolute_url()}"')
        contract = self.save(Contract(tenant=self.east["common"], name="web"))
        self.save(ContractBinding(epg=self.epg, role="provide", contract=contract))
        response = self.client.get(page("trace_contract", pk=contract.pk))
        self.assertContains(response, f'<a href="{self.epg.get_absolute_url()}">{self.epg}</a>')
        finding = Finding.objects.create(fabric=self.east["fabric"], code="X", message="text")
        self.assertContains(self.client.get(page("overview")), f'href="{finding.get_absolute_url()}"')
        response = self.client.get(page("impact", model="domain", pk=self.east["domain"].pk))
        self.assertContains(response, f'href="{self.epg.get_absolute_url()}"')

    def test_scopes_are_not_taken_from_shared_parents(self) -> None:
        self.assertEqual(scope_paths(EndpointGroup)["tenant"], ("application__tenant",))
