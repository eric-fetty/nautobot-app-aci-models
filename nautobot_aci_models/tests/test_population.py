"""Populating Nautobot from an APIC snapshot: record building, ownership rules, jobs, pages and exports."""

from __future__ import annotations

from importlib import import_module
from unittest import TestCase as PlainTestCase
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.urls import reverse
from nautobot.apps.testing import TestCase, TransactionTestCase, run_job_for_testing
from nautobot.apps.utils import refresh_job_model_from_job_class
from nautobot.extras.models import Job, ObjectChange, ObjectMetadata, Status

from nautobot_aci_models.adapters.apic import ApicAdapter
from nautobot_aci_models.app_settings import set_setting
from nautobot_aci_models.jobs import AciCollectSourceJob, AciPopulateFabricJob
from nautobot_aci_models.models import (
    AccessPath,
    AciTenant,
    BridgeDomain,
    EndpointGroup,
    Fabric,
    FabricNode,
    Finding,
    Ownership,
    Source,
    StaticBinding,
)
from nautobot_aci_models.services.exporter import export_intent_document
from nautobot_aci_models.services.planner import draft_change, save_design
from nautobot_aci_models.services.population import PopulationError, populate_from_run
from nautobot_aci_models.services.reconciliation import collect_source_snapshot
from nautobot_aci_models.services.transport import FixtureTransport
from nautobot_aci_models.services.validation import validate_fabric

User = get_user_model()
FABRIC = ["Fabric", "east"]
VPC_PATH = "topology/pod-1/protpaths-101-102/pathep-[vpc-esx]"
PORT_PATH = "topology/pod-1/paths-101/pathep-[eth1/7]"
EPG = "uni/tn-shop/ap-store/epg-web"
L3OUT = "uni/tn-shop/out-wan"
ATTACHMENT = f"{L3OUT}/lnodep-border/lifp-svi/rspathL3OutAtt-[{VPC_PATH}]"


def mo(cls_name: str, dn: str, **attrs: str) -> dict:
    """Build one APIC managed object."""
    return {cls_name: {"attributes": {"dn": dn, **attrs}}}


def snapshot() -> dict[str, list[dict]]:
    """Return a small, complete fabric: two leaves in a vPC pair, one tenant, one contract and one L3Out."""
    return {
        "inventory": [
            mo("fabricPod", "topology/pod-1", id="1"),
            mo("fabricNode", "topology/pod-1/node-1", id="1", role="controller", name="apic1"),
            mo("fabricNode", "topology/pod-1/node-101", id="101", role="leaf", name="leaf-101", serial="SYN101"),
            mo("fabricNode", "topology/pod-1/node-102", id="102", role="leaf", name="leaf-102", serial="SYN102"),
            mo("fabricNode", "topology/pod-1/node-201", id="201", role="spine", name="spine-201"),
            mo("fabricLink", "topology/pod-1/lnk-1", n1="201", s1="1", p1="1", n2="101", s2="1", p2="53"),
        ],
        "access": [
            mo("fvnsVlanInstP", "uni/infra/vlanns-[servers]-static", name="servers", allocMode="static"),
            mo(
                "fvnsEncapBlk",
                "uni/infra/vlanns-[servers]-static/from-[vlan-100]-to-[vlan-199]",
                allocMode="inherit",
                role="external",
            ),
            mo("physDomP", "uni/phys-servers", name="servers"),
            mo("l3extDomP", "uni/l3dom-wan", name="wan"),
            mo("infraRsVlanNs", "uni/phys-servers/rsvlanNs", tDn="uni/infra/vlanns-[servers]-static"),
            mo("infraAttEntityP", "uni/infra/attentp-servers", name="servers"),
            mo("infraRsDomP", "uni/infra/attentp-servers/rsdomP-[uni/phys-servers]", tDn="uni/phys-servers"),
        ],
        "ports": [
            mo("fabricExplicitGEp", "uni/fabric/protpol/expgep-pair", name="pair", id="10"),
            mo("fabricNodePEp", "uni/fabric/protpol/expgep-pair/nodepep-101", id="101", podId="1"),
            mo("fabricNodePEp", "uni/fabric/protpol/expgep-pair/nodepep-102", id="102", podId="1"),
            mo("infraAccBndlGrp", "uni/infra/funcprof/accbundle-vpc-esx", name="vpc-esx", lagT="node"),
            mo(
                "infraRsAttEntP",
                "uni/infra/funcprof/accbundle-vpc-esx/rsattEntP",
                tDn="uni/infra/attentp-servers",
            ),
        ],
        "tenant": [
            mo("fvTenant", "uni/tn-shop", name="shop"),
            mo("fvCtx", "uni/tn-shop/ctx-prod", name="prod"),
            mo("fvBD", "uni/tn-shop/BD-web", name="web", mac="00:22:BD:F8:19:FF", unicastRoute="yes"),
            mo("fvRsCtx", "uni/tn-shop/BD-web/rsctx", tnFvCtxName="prod", tDn="uni/tn-shop/ctx-prod"),
            mo("fvSubnet", "uni/tn-shop/BD-web/subnet-[10.0.0.1/24]", ip="10.0.0.1/24", scope="public"),
            mo("fvAp", "uni/tn-shop/ap-store", name="store"),
            mo("fvAEPg", EPG, name="web"),
            mo("fvRsBd", f"{EPG}/rsbd", tnFvBDName="web", tDn="uni/tn-shop/BD-web"),
            mo("fvRsDomAtt", f"{EPG}/rsdomAtt-[uni/phys-servers]", tDn="uni/phys-servers"),
            mo("fvRsPathAtt", f"{EPG}/rspathAtt-[{VPC_PATH}]", tDn=VPC_PATH, encap="vlan-110", mode="regular"),
        ],
        "policy": [
            mo("vzFilter", "uni/tn-shop/flt-https", name="https"),
            mo("vzEntry", "uni/tn-shop/flt-https/e-tcp", name="tcp", etherT="ip", prot="tcp", dFromPort="https"),
            mo("vzBrCP", "uni/tn-shop/brc-web", name="web", scope="context"),
            mo("vzSubj", "uni/tn-shop/brc-web/subj-web", name="web"),
            mo("vzRsSubjFiltAtt", "uni/tn-shop/brc-web/subj-web/rssubjFiltAtt-https", tDn="uni/tn-shop/flt-https"),
            mo("fvRsProv", f"{EPG}/rsprov-web", tDn="uni/tn-shop/brc-web"),
            mo("fvRsCons", f"{L3OUT}/instP-any/rscons-web", tDn="uni/tn-shop/brc-web"),
        ],
        "external": [
            mo("l3extOut", L3OUT, name="wan", enforceRtctrl="export"),
            mo("l3extRsEctx", f"{L3OUT}/rsectx", tDn="uni/tn-shop/ctx-prod"),
            mo("l3extRsL3DomAtt", f"{L3OUT}/rsl3DomAtt", tDn="uni/l3dom-wan"),
            mo("bgpExtP", f"{L3OUT}/bgpExtP"),
            mo("l3extInstP", f"{L3OUT}/instP-any", name="any"),
            mo("l3extSubnet", f"{L3OUT}/instP-any/extsubnet-[0.0.0.0/0]", ip="0.0.0.0/0", scope="import-security"),
            mo("l3extLNodeP", f"{L3OUT}/lnodep-border", name="border"),
            mo(
                "l3extRsNodeL3OutAtt",
                f"{L3OUT}/lnodep-border/rsnodeL3OutAtt-[topology/pod-1/node-101]",
                rtrId="192.0.2.101",
            ),
            mo(
                "l3extRsNodeL3OutAtt",
                f"{L3OUT}/lnodep-border/rsnodeL3OutAtt-[topology/pod-1/node-102]",
                rtrId="192.0.2.102",
            ),
            mo("l3extLIfP", f"{L3OUT}/lnodep-border/lifp-svi", name="svi"),
            mo("l3extRsPathL3OutAtt", ATTACHMENT, ifInstT="ext-svi", encap="vlan-900", mode="regular", addr="0.0.0.0"),
            mo("l3extMember", f"{ATTACHMENT}/mem-A", side="A", addr="198.51.100.2/29"),
            mo("l3extMember", f"{ATTACHMENT}/mem-B", side="B", addr="198.51.100.3/29"),
            mo("l3extIp", f"{ATTACHMENT}/mem-A/addr-[198.51.100.1/29]", addr="198.51.100.1/29"),
            mo("fvRsBDToOut", "uni/tn-shop/BD-web/rsBDToOut-wan", tDn=L3OUT),
        ],
        "routing": [
            mo("bgpPeerP", f"{ATTACHMENT}/peerP-[198.51.100.6]", addr="198.51.100.6", ttl="1", peerCtrl="bfd"),
            mo("bgpAsP", f"{ATTACHMENT}/peerP-[198.51.100.6]/as", asn="65010"),
        ],
    }


def build(objects: dict[str, list[dict]] | list[dict], **kwargs: object) -> tuple[dict[str, list], object]:
    """Decode objects as the collector does, then group the resulting records by type."""
    entries = objects if isinstance(objects, list) else [entry for group in objects.values() for entry in group]
    adapter = ApicAdapter("apic-6.0")
    observations, _ = adapter.decode(FABRIC, {"imdata": entries, "totalCount": str(len(entries))})
    record_set = adapter.build_records(
        FABRIC, [(o.vendor_class, o.external_key, o.normalized_fields) for o in observations], **kwargs
    )
    by_type: dict[str, list] = {}
    for record in record_set.records.values():
        by_type.setdefault(record.key[0], []).append(record)
    return by_type, record_set


class RecordBuilderTests(PlainTestCase):
    """Controller objects become the intent records they describe."""

    def test_binding_domain_comes_from_the_pool_that_holds_its_vlan(self) -> None:
        objects = snapshot()
        objects["access"] += [
            mo("physDomP", "uni/phys-storage", name="storage"),
            mo("fvnsVlanInstP", "uni/infra/vlanns-[storage]-static", name="storage"),
            mo("fvnsEncapBlk", "uni/infra/vlanns-[storage]-static/from-[vlan-300]-to-[vlan-399]"),
            mo("infraRsVlanNs", "uni/phys-storage/rsvlanNs", tDn="uni/infra/vlanns-[storage]-static"),
        ]
        objects["tenant"].append(mo("fvRsDomAtt", f"{EPG}/rsdomAtt-[uni/phys-storage]", tDn="uni/phys-storage"))
        by_type, _ = build(objects)
        self.assertEqual(by_type["StaticBinding"][0].refs["domain"][4], "servers")

        objects["tenant"] = [entry for entry in objects["tenant"] if "fvRsDomAtt" not in entry]
        by_type, _ = build(objects)
        self.assertIsNone(by_type["StaticBinding"][0].refs["domain"])

    def test_unregistered_switch_becomes_a_reported_placeholder(self) -> None:
        path = "topology/pod-1/paths-150/pathep-[eth1/1]"
        objects = snapshot()
        objects["tenant"].append(mo("fvRsPathAtt", f"{EPG}/rspathAtt-[{path}]", tDn=path, encap="vlan-111"))
        by_type, record_set = build(objects)
        node = next(record for record in by_type["FabricNode"] if record.key[2] == 150)
        self.assertTrue(node.is_placeholder)
        self.assertEqual([f.code for f in record_set.findings], ["UNREGISTERED_NODE"])

    def test_unpaired_vpc_is_reported_until_nautobot_knows_the_group(self) -> None:
        objects = snapshot()
        objects["ports"] = []
        by_type, record_set = build(objects)
        self.assertIsNone(by_type["AccessPath"][0].refs["protection_group"])
        self.assertEqual(by_type["StaticBinding"][0].key[2][2], VPC_PATH)
        self.assertIn("leaves 101 and 102", record_set.findings[0].message)

        by_type, record_set = build(objects, known_vpc_pairs={(101, 102): 10})
        self.assertEqual(by_type["AccessPath"][0].refs["protection_group"], ["ProtectionGroup", FABRIC, 10])
        self.assertEqual(record_set.findings, [])

    def test_spine_and_fex_profiles_are_left_out(self) -> None:
        selectors = ("accportprof-leaf/hports-a", "fexprof-fex/hports-a", "spaccportprof-spine/shports-a")
        objects = snapshot()
        objects["ports"] += [
            mo("infraAccPortP", "uni/infra/accportprof-leaf", name="leaf"),
            mo("infraHPortS", "uni/infra/accportprof-leaf/hports-a-typ-range", name="a"),
            mo("infraHPortS", "uni/infra/fexprof-fex/hports-a-typ-range", name="a"),
            *(
                mo("infraPortBlk", f"uni/infra/{selector}-typ-range/portblk-b", fromCard="1", fromPort="1")
                for selector in selectors
            ),
            mo("infraNodeP", "uni/infra/nprof-leaf", name="leaf"),
            mo("infraLeafS", "uni/infra/nprof-leaf/leaves-a-typ-range", name="a"),
            mo("infraNodeBlk", "uni/infra/nprof-leaf/leaves-a-typ-range/nodeblk-b", from_="101", to_="101"),
            mo("infraNodeBlk", "uni/infra/spprof-spine/spines-a-typ-range/nodeblk-b", from_="201", to_="201"),
        ]
        by_type, record_set = build(objects)
        for record_type in ("PortSelector", "PortBlock", "NodeBlock"):
            self.assertEqual(len(by_type[record_type]), 1, record_type)
        self.assertEqual(by_type["StaticBinding"][0].refs["domain"][4], "servers")
        self.assertEqual(record_set.findings, [])

    def test_contract_variants_and_security_groups(self) -> None:
        esg = "uni/tn-shop/ap-store/esg-all"
        by_type, _ = build(
            [
                mo("vzTaboo", "uni/tn-shop/taboo-no-telnet", name="no-telnet"),
                mo("vzTSubj", "uni/tn-shop/taboo-no-telnet/tsubj-deny", name="deny"),
                mo(
                    "vzRsDenyRule",
                    "uni/tn-shop/taboo-no-telnet/tsubj-deny/rsdenyRule-telnet",
                    tDn="uni/tn-shop/flt-telnet",
                ),
                mo("vzSubj", "uni/tn-shop/brc-one/subj-way", name="way"),
                mo(
                    "vzRsFiltAtt",
                    "uni/tn-shop/brc-one/subj-way/intmnl/rsfiltAtt-in",
                    tDn="uni/tn-shop/flt-in",
                    action="permit",
                ),
                mo("vzRsAnyToCons", "uni/tn-shop/ctx-prod/any/rsanyToCons-dns", tDn="uni/tn-common/brc-dns"),
                mo("fvESg", esg, name="all"),
                mo("fvRsScope", f"{esg}/rsscope", tDn="uni/tn-shop/ctx-prod"),
                mo("fvEPgSelector", f"{esg}/epgselector-[{EPG}]", matchEpgDn=EPG),
                mo("fvEPSelector", f"{esg}/epselector-a", matchExpression="ip=='10.0.0.0/24'"),
            ]
        )
        self.assertEqual(
            {(r.key[2], r.fields["action"]) for r in by_type["SubjectFilter"]}, {("both", "deny"), ("in", "permit")}
        )
        self.assertIn("directional", {r.fields["direction"] for r in by_type["Subject"]})
        self.assertEqual(by_type["ContractBinding"][0].key[1][0], "Context")
        self.assertEqual({r.key[2] for r in by_type["SecuritySelector"]}, {"epg", "ip_prefix"})


class PopulationFixture(PlainTestCase):
    """A fabric with a source that reads fixture data."""

    def setUp(self) -> None:
        super().setUp()
        self.admin = User.objects.create_superuser(username="populator", email="p@example.com", password="pass")
        self.fabric = Fabric(
            key="east", display_name="East", cluster_kind="physical", status=Status.objects.get(name="Active")
        )
        self.fabric.validated_save()
        self.source = Source(name="apic", fabric=self.fabric, adapter_profile="apic-6.0")
        self.source.validated_save()
        self.objects = snapshot()

    def transport(self) -> FixtureTransport:
        """Serve the current fixture objects."""
        pages = {name: [{"totalCount": str(len(entries)), "imdata": entries}] for name, entries in self.objects.items()}
        return FixtureTransport(identity="east", version="6.0(9d)", pages_by_dataset=pages)

    def collect(self) -> object:
        """Collect every fixture dataset."""
        return collect_source_snapshot(self.source, self.transport(), user=self.admin)

    def populate(self, **kwargs: object) -> object:
        """Collect, then populate."""
        return populate_from_run(self.admin, self.collect(), **kwargs)


class PopulationTestCase(PopulationFixture, TestCase):
    """The fixture for tests that do not run a job."""


class PopulationTests(PopulationTestCase):
    """Population creates and refreshes only what discovery owns."""

    def test_complete_fabric_is_created_and_owned_by_discovery(self) -> None:
        result = self.populate()
        self.assertEqual(result.totals()["skipped"], 0, [f.message for f in result.findings])
        binding = StaticBinding.objects.get()
        self.assertEqual((binding.encap_vid, binding.domain.name, binding.path.kind), (110, "servers", "vpc"))
        self.assertEqual(binding.path.policy_group.aaep.name, "servers")
        self.assertIsNone(FabricNode.objects.get(node_id=201).tier)
        attachment = self.fabric.routedattachments.get()
        self.assertEqual(
            sorted((a.side, a.address_kind) for a in attachment.addresses.all()),
            [("A", "primary"), ("A", "secondary"), ("B", "primary")],
        )
        self.assertEqual(self.fabric.bgppeers.get().remote_asn, 65010)
        self.assertEqual(self.fabric.contractbindings.count(), 2)
        self.assertEqual(Ownership.objects.count(), result.totals()["created"])
        self.assertEqual(set(BridgeDomain.objects.values_list("authority", flat=True)), {"discovered"})
        self.assertTrue(ObjectMetadata.objects.filter(assigned_object_id=binding.pk).exists())
        self.fabric.refresh_from_db()
        self.assertEqual(self.fabric.authority, "local")

    def test_second_run_changes_nothing(self) -> None:
        created = self.populate().totals()["created"]
        before = ObjectChange.objects.count()
        result = self.populate()
        self.assertEqual(result.totals(), {"created": 0, "updated": 0, "unchanged": created, "kept": 0, "skipped": 0})
        self.assertFalse(ObjectChange.objects.all()[before:].filter(changed_object_type__model="bridgedomain").exists())
        self.assertEqual(self.collect().summary["drift_counts"]["changed"], 0)

    def test_refresh_updates_discovered_records_but_never_local_ones(self) -> None:
        self.populate()
        AciTenant.objects.update(authority="local", description="Owned by the shop team")
        self.objects["tenant"][0] = mo("fvTenant", "uni/tn-shop", name="shop", descr="From APIC")
        self.objects["tenant"][2] = mo("fvBD", "uni/tn-shop/BD-web", name="web", unicastRoute="no")
        result = self.populate()
        self.assertEqual((dict(result.updated), dict(result.kept)), ({"BridgeDomain": 1}, {"AciTenant": 1}))
        self.assertFalse(BridgeDomain.objects.get().unicast_routing)
        self.assertEqual(AciTenant.objects.get().description, "Owned by the shop team")
        drift = Finding.objects.filter(code="CONFIG_DRIFT", resolved=False)
        self.assertEqual([finding.record_key[0] for finding in drift], ["AciTenant"])

    def test_preview_saves_nothing_and_predicts_the_result(self) -> None:
        preview = self.populate(dry_run=True)
        self.assertFalse(AciTenant.objects.exists() or Ownership.objects.exists() or Finding.objects.exists())
        self.assertEqual(preview.totals(), self.populate().totals())

    def test_missing_vrf_is_one_finding_that_closes_when_fixed(self) -> None:
        good = self.objects["tenant"][3]
        self.objects["tenant"][3] = mo("fvRsCtx", "uni/tn-shop/BD-web/rsctx", tnFvCtxName="gone", tDn="")
        self.populate()
        self.assertIsNone(BridgeDomain.objects.get().context)
        self.assertTrue(EndpointGroup.objects.exists() and StaticBinding.objects.exists())
        finding = Finding.objects.get(code="INCOMPLETE_ON_CONTROLLER")
        self.assertIn("VRF 'gone' does not exist on the controller", finding.message)

        self.objects["tenant"][3] = good
        self.populate()
        finding.refresh_from_db()
        self.assertTrue(finding.resolved)
        self.assertEqual(BridgeDomain.objects.get().context.name, "prod")

    def test_a_missing_application_profile_is_one_finding_for_all_that_depend_on_it(self) -> None:
        self.objects["tenant"] = [e for e in self.objects["tenant"] if "fvAp" not in e]
        result = self.populate()
        self.assertFalse(EndpointGroup.objects.exists())
        finding = Finding.objects.get(code="NOT_IMPORTED")
        self.assertIn(f"{result.totals()['skipped'] - 1} record(s) that depend on them", finding.message)

    def test_removed_objects_go_stale_and_are_not_deleted(self) -> None:
        self.populate()
        self.objects["tenant"] = [e for e in self.objects["tenant"] if "fvRsPathAtt" not in e]
        for _ in range(2):
            self.populate()
        self.assertTrue(StaticBinding.objects.exists())
        self.assertTrue(Ownership.objects.get(model_label="StaticBinding").is_stale)
        self.assertFalse(Ownership.objects.get(model_label="BridgeDomain").is_stale)

    def test_placeholder_never_overwrites_a_known_switch(self) -> None:
        self.populate()
        self.objects["inventory"] = [
            e for e in self.objects["inventory"] if "node-101" not in str(e) and "fabricLink" not in e
        ]
        self.populate()
        self.assertEqual(FabricNode.objects.get(node_id=101).name, "leaf-101")

    def test_placeholder_is_replaced_when_the_switch_registers(self) -> None:
        registered = [e for e in self.objects["inventory"] if "node-102" in str(e)]
        self.objects["inventory"] = [e for e in self.objects["inventory"] if e not in registered]
        self.populate()
        self.assertEqual(FabricNode.objects.get(node_id=102).name, "node-102")
        self.objects["inventory"] += registered
        self.populate()
        node = FabricNode.objects.get(node_id=102)
        self.assertEqual((node.name, node.planned_serial, node.description), ("leaf-102", "SYN102", ""))
        self.assertFalse(Finding.objects.filter(code="UNREGISTERED_NODE", resolved=False).exists())

    def test_tenant_filter(self) -> None:
        self.objects["tenant"] += [mo("fvTenant", "uni/tn-common", name="common"), mo("fvTenant", "uni/tn-x", name="x")]
        self.populate(tenants=["shop"])
        self.assertEqual(set(AciTenant.objects.values_list("name", flat=True)), {"shop", "common"})
        with self.assertRaisesMessage(PopulationError, "Tenant(s) not found on the controller: nope."):
            self.populate(tenants=["nope"])

    def test_partial_run_and_missing_permissions_are_refused(self) -> None:
        self.objects["tenant"].append(mo("error", "x", code="403", text="denied"))
        with self.assertRaises(PopulationError):
            self.populate()
        self.objects = snapshot()
        run = self.collect()
        viewer = User.objects.create_user(username="viewer")
        with self.assertRaises(PopulationError):
            populate_from_run(viewer, run)
        self.assertFalse(AciTenant.objects.exists())

    def test_a_design_still_needs_a_domain(self) -> None:
        self.objects["tenant"] = [e for e in self.objects["tenant"] if "fvRsDomAtt" not in e]
        self.populate()
        found = StaticBinding.objects.get()
        self.assertIsNone(found.domain)
        self.assertNotIn("StaticBinding", {f.record_key[0] for f in validate_fabric(self.fabric) if f.record_key})
        found.authority = "local"
        found.allow_managed_write = True
        with self.assertRaises(ValidationError):
            found.validated_save()

    def test_migration_can_be_reversed_with_domainless_bindings(self) -> None:
        self.objects["tenant"] = [e for e in self.objects["tenant"] if "fvRsDomAtt" not in e]
        self.populate()
        migration = import_module("nautobot_aci_models.migrations.0003_controller_population")
        node = ("nautobot_aci_models", "0003_controller_population")
        historical_apps = MigrationExecutor(connection).loader.project_state(node).apps
        migration.remove_bindings_without_domain(historical_apps, mock.Mock(connection=connection))
        self.assertFalse(StaticBinding.objects.exists())


class DesignOnDiscoveredTests(PopulationTestCase):
    """New designs build on what the controller already has."""

    def setUp(self) -> None:
        super().setUp()
        self.populate()
        Fabric.objects.update(raw_release="6.1(1f)")
        self.fabric.refresh_from_db()
        args = {
            "fabric": "east",
            "tenant": "shop",
            "context": "prod",
            "application": "store",
            "segment": "db",
            "domain": "servers",
            "paths": [VPC_PATH],
            "gateway_mode": "external",
        }
        change, findings = draft_change(self.admin, recipe="network_segment", recipe_args={**args, "vid": 120})
        self.assertIsNotNone(change, [f.message for f in findings])
        save_design(self.admin, change, digest=change.digest)

    def test_design_document_carries_what_it_refers_to(self) -> None:
        document, findings = export_intent_document(self.admin, self.fabric)
        self.assertIsNotNone(document, [f.message for f in findings])
        self.assertIn("AciTenant", {record["key"][0] for record in document["records"]})

    def test_design_that_reuses_a_discovered_vlan_is_reported(self) -> None:
        StaticBinding.objects.filter(authority="local").update(encap_vid=110)
        self.assertIn("VLAN_CONFLICT", {f.code for f in validate_fabric(self.fabric)})


class PopulationJobTests(PopulationFixture, TransactionTestCase):
    """The jobs. Nautobot cannot write job logs inside the transaction a TestCase holds open."""

    serialized_rollback = True

    def setUp(self) -> None:
        super().setUp()
        set_setting("collection_enabled", True)
        self.addCleanup(set_setting, "collection_enabled", False)
        for job_class in (AciPopulateFabricJob, AciCollectSourceJob):
            refresh_job_model_from_job_class(Job, job_class)
        Job.objects.filter(module_name="nautobot_aci_models.jobs").update(enabled=True)

    def run_job(self, name: str, **kwargs: object) -> object:
        """Run a job against fixture data."""
        job = Job.objects.get(job_class_name=name)
        with mock.patch("nautobot_aci_models.jobs.build_source_transport", return_value=self.transport()):
            return run_job_for_testing(job, username=self.admin.username, source=str(self.source.pk), **kwargs)

    def test_job_previews_by_default_then_saves(self) -> None:
        result = self.run_job("AciPopulateFabricJob")
        self.assertJobResultStatus(result)
        self.assertTrue(result.result["population"]["dry_run"])
        self.assertFalse(AciTenant.objects.exists())

        result = self.run_job("AciPopulateFabricJob", dryrun=False)
        self.assertJobResultStatus(result)
        self.assertTrue(AccessPath.objects.exists())
        run = self.source.runs.get(pk=result.result["run_id"])
        self.assertEqual(run.job_result, result)

        self.client.force_login(self.admin)
        page = self.client.get(run.get_absolute_url())
        self.assertContains(page, "Already Matched")
        page = self.client.get(self.source.get_absolute_url())
        self.assertContains(page, f"source={self.source.pk}")

    def test_collection_populates_only_when_the_source_asks(self) -> None:
        self.assertNotIn("population", self.run_job("AciCollectSourceJob").result)
        self.assertFalse(AciTenant.objects.exists())
        Source.objects.update(auto_populate=True)
        self.assertIn("population", self.run_job("AciCollectSourceJob").result)
        self.assertTrue(AciTenant.objects.exists())

    def test_disabled_setting_blocks_the_job(self) -> None:
        set_setting("collection_enabled", False)
        result = self.run_job("AciPopulateFabricJob")
        self.assertJobResultStatus(result, "FAILURE")
        self.assertFalse(self.source.runs.exists())


class PopulationPageTests(PopulationTestCase):
    """The pages that drive population."""

    def test_source_page_lists_missing_setup_and_hides_actions_from_viewers(self) -> None:
        self.client.force_login(self.admin)
        page = self.client.get(self.source.get_absolute_url())
        self.assertContains(page, "Finish these steps before reading the controller")
        self.assertContains(page, "Populate Fabric")
        self.add_permissions("nautobot_aci_models.view_source")
        self.client.force_login(self.user)
        self.assertNotContains(self.client.get(self.source.get_absolute_url()), "Populate Fabric")

    def test_source_form_offers_datasets_and_rejects_populating_other_products(self) -> None:
        self.client.force_login(self.admin)
        page = self.client.get(reverse("plugins:nautobot_aci_models:source_edit", kwargs={"pk": self.source.pk}))
        self.assertContains(page, '<option value="inventory">Inventory</option>', html=True)
        self.source.adapter_profile, self.source.auto_populate = "nd-4.2.1", True
        with self.assertRaises(ValidationError):
            self.source.clean()
