"""Design Wizard tests: scoped choices, validation, review, saving, and early design warnings."""

from __future__ import annotations

from typing import Any

from django.contrib.auth import get_user_model
from django.contrib.contenttypes.models import ContentType
from django.test import SimpleTestCase
from django.urls import reverse
from nautobot.apps.testing import TestCase
from nautobot.extras.models import Status
from nautobot.users.models import ObjectPermission

from nautobot_aci_models.intent.paths import describe_access_path
from nautobot_aci_models.models import (
    AccessPath,
    AttachableEntityProfile,
    BridgeDomain,
    Change,
    Context,
    DirectPort,
    Domain,
    EndpointGroup,
    Fabric,
    FabricNode,
    GatewaySubnet,
    Pod,
    PolicyGroup,
    StaticBinding,
    VlanBlock,
    VlanPool,
)

WIZARD_URL = "plugins:nautobot_aci_models:wizard"


class AccessPathLabelTests(SimpleTestCase):
    """Verify readable port names for every supported path kind."""

    def test_describe_access_path(self) -> None:
        cases = {
            "topology/pod-1/paths-101/pathep-[eth1/7]": "Leaf 101 · eth1/7 (Pod 1)",
            "topology/pod-2/paths-101/pathep-[eth1/7/1]": "Leaf 101 · eth1/7/1 (Pod 2)",
            "topology/pod-1/paths-101/extpaths-110/pathep-[eth1/7]": "Leaf 101 · FEX 110 · eth1/7 (Pod 1)",
            "topology/pod-1/paths-101/pathep-[pc-db]": "Leaf 101 · Port channel pc-db (Pod 1)",
            "topology/pod-1/protpaths-101-102/pathep-[vpc-db]": "Leaves 101 + 102 · vPC vpc-db (Pod 1)",
            "not-a-path": "not-a-path",
        }
        for dn, label in cases.items():
            with self.subTest(dn=dn):
                self.assertEqual(describe_access_path(dn), label)


class DesignWizardTests(TestCase):
    """Exercise the wizard from an empty form to saved records."""

    def setUp(self) -> None:
        super().setUp()
        self.user.is_superuser = True
        self.user.save()
        self.fabric, self.domain, self.ports = self._create_fabric("wiz-east")

    def _create_fabric(self, key: str) -> tuple[Fabric, Domain, list[AccessPath]]:
        """Create a fabric whose ports 1/7 and 1/8 may use VLANs 100-199."""

        def save(obj: Any) -> Any:
            obj.validated_save()
            return obj

        fabric = save(Fabric(key=key, display_name=key, status=Status.objects.get(name="Planned")))
        pod = save(Pod(fabric=fabric, number=1, name="Pod 1"))
        leaf = save(FabricNode(fabric=fabric, pod=pod, node_id=101, name="leaf-101", role="leaf"))
        pool = save(VlanPool(fabric=fabric, name="pool-static", allocation="static"))
        save(VlanBlock(fabric=fabric, pool=pool, first=100, last=199))
        domain = save(Domain(fabric=fabric, kind="physical", name="phys", vlan_pool=pool))
        aaep = save(AttachableEntityProfile(fabric=fabric, name="servers"))
        aaep.domains.add(domain)
        group = save(PolicyGroup(fabric=fabric, kind="access", name="edge", aaep=aaep))
        ports = []
        for port in (7, 8):
            save(DirectPort(fabric=fabric, node=leaf, coordinates=f"eth1/{port}", policy_group=group))
            ports.append(save(AccessPath(fabric=fabric, pod=pod, kind="port", node=leaf, module=1, port=port)))
        return fabric, domain, ports

    def _data(self, **overrides: Any) -> dict[str, Any]:
        """Return a valid submission, with overrides."""
        return {
            "action": "preview",
            "fabric": self.fabric.pk,
            "domain": self.domain.pk,
            "paths": [self.ports[0].pk],
            "tenant": "shop",
            "context": "blue",
            "application": "store",
            "segment": "web",
            "vid": 120,
            "gateway_mode": "external",
            "gateways": "",
            **overrides,
        }

    def _preview(self, **overrides: Any) -> Any:
        response = self.client.post(reverse(WIZARD_URL), self._data(**overrides))
        self.assertEqual(response.status_code, 200)
        return response

    def _commit(self, change: Change, **overrides: Any) -> Any:
        data = {**self._data(), "action": "commit", "change_id": change.pk, "digest": change.digest, **overrides}
        return self.client.post(reverse(WIZARD_URL), data)

    def _messages(self, response: Any) -> str:
        return " ".join(finding["message"] for finding in response.context["findings"])

    def test_preview_then_save_uses_every_input(self) -> None:
        response = self._preview(
            paths=[port.pk for port in self.ports],
            gateway_mode="aci",
            gateways="192.0.2.1/24\n2001:DB8::1/64",
            bd_name="custom-bd",
            mode="native",
        )
        change = response.context["change"]
        self.assertEqual(response.context["findings"], [])
        self.assertContains(response, "Save to Nautobot")
        self.assertContains(response, "Leaf 101 · eth1/8 (Pod 1)")
        self.assertContains(
            response, "uni/tn-shop/ap-store/epg-epg-web/rspathAtt-[topology/pod-1/paths-101/pathep-[eth1/7]]"
        )
        self.assertFalse(EndpointGroup.objects.filter(fabric=self.fabric).exists())

        saved = self._commit(change)
        self.assertRedirects(saved, f"{reverse(WIZARD_URL)}?saved={change.pk}")
        epg = EndpointGroup.objects.get(fabric=self.fabric, name="epg-web")
        self.assertEqual(epg.bridge_domain.name, "custom-bd")
        self.assertTrue(epg.bridge_domain.unicast_routing)
        self.assertEqual(
            set(StaticBinding.objects.filter(epg=epg).values_list("path_id", "encap_vid", "mode")),
            {(port.pk, 120, "native") for port in self.ports},
        )
        self.assertEqual(
            set(
                GatewaySubnet.objects.filter(bridge_domain=epg.bridge_domain).values_list(
                    "address_with_mask", flat=True
                )
            ),
            {"192.0.2.1/24", "2001:db8::1/64"},
        )

        page = self.client.get(saved.url)
        self.assertContains(page, "Saved to Nautobot")
        self.assertContains(page, epg.get_absolute_url())
        self.assertContains(page, f"?fabric={self.fabric.pk}&amp;tenant=shop&amp;context=blue&amp;application=store")

    def test_saving_an_identical_design_is_not_offered(self) -> None:
        self._commit(self._preview().context["change"])
        response = self._preview()
        self.assertContains(response, "Nothing to save.")
        self.assertNotContains(response, "Save to Nautobot")

    def test_review_shows_what_an_existing_record_would_change(self) -> None:
        self._commit(self._preview().context["change"])
        # Settings the user did not choose in the wizard stay as they are.
        Context.objects.filter(fabric=self.fabric, name="blue").update(enforcement="unenforced")
        StaticBinding.objects.filter(fabric=self.fabric).update(mode="native", deployment_immediacy="lazy")
        rows = {row["label"]: row for row in self._preview(vid=121).context["operations"]}
        self.assertEqual({label for label, row in rows.items() if row["op"] == "update"}, {"Port assignment"})
        self.assertEqual(
            rows["Port assignment"]["changes"], [{"field": "Encapsulation VLAN ID", "before": "120", "after": "121"}]
        )

    def test_name_already_used_in_another_vrf_is_explained(self) -> None:
        self._commit(self._preview().context["change"])
        response = self._preview(context="green")
        self.assertIn("Bridge domain 'bd-web' already exists with a different context", self._messages(response))
        self.assertContains(response, "This design cannot be saved.")
        self.assertNotContains(response, "Save to Nautobot")

    def test_design_warnings_do_not_prevent_saving(self) -> None:
        self.assertIn("VLAN 250 is not in pool 'pool-static'", self._messages(self._preview(vid=250)))

        DirectPort.objects.filter(fabric=self.fabric, coordinates="eth1/8").delete()
        response = self._preview(paths=[self.ports[1].pk])
        self.assertIn("Leaf 101 · eth1/8 (Pod 1) is not set up to use domain 'phys'", self._messages(response))
        self.assertContains(response, "Save to Nautobot")

        self._commit(self._preview().context["change"])
        BridgeDomain.objects.filter(fabric=self.fabric).update(unicast_routing=True)
        self.assertIn("'bd-web' is already routed by ACI", self._messages(self._preview()))

        reused = self._preview(segment="cache", paths=[self.ports[1].pk])
        self.assertIn("VLAN 120 is already used by EPG 'epg-web'", self._messages(reused))

    def test_invalid_input_returns_to_the_step_that_needs_fixing(self) -> None:
        other_fabric, other_domain, other_ports = self._create_fabric("wiz-west")
        cases = (
            ({"domain": other_domain.pk}, "domain", 1),
            ({"paths": [self.ports[0].pk, other_ports[0].pk]}, "paths", 1),
            ({"fabric": other_fabric.pk}, "paths", 1),
            ({"tenant": "common"}, "tenant", 2),
            ({"vid": 4095}, "vid", 3),
            ({"gateway_mode": "aci"}, "gateways", 3),
            ({"gateway_mode": "aci", "gateways": "192.0.2.0/24"}, "gateways", 3),
            ({"gateway_mode": "aci", "gateways": "192.0.2.1"}, "gateways", 3),
        )
        for overrides, field, step in cases:
            with self.subTest(overrides=overrides):
                response = self._preview(**overrides)
                self.assertIn(field, response.context["form"].errors)
                self.assertEqual(response.context["step"], step)
        self.assertFalse(Change.objects.exists())

    def test_gateway_addresses_are_ignored_when_the_gateway_is_outside_aci(self) -> None:
        response = self._preview(gateways="left over text")
        self.assertNotIn("Gateway", {row["label"] for row in response.context["operations"]})

    def test_failed_save_keeps_the_form_filled_in(self) -> None:
        change = self._preview().context["change"]
        tampered = self._commit(change, digest="0" * 64)
        self.assertContains(tampered, "Nothing was saved or sent.")
        self.assertContains(tampered, 'value="shop"')

        # Another change to an affected record after the preview makes the change stale.
        self._commit(self._preview(segment="other", vid=121).context["change"])
        self.assertContains(self._commit(change), "Records changed in Nautobot after this draft")
        self.assertFalse(BridgeDomain.objects.filter(name="bd-web").exists())

        for change_id in ("", "not-a-uuid"):
            self.assertEqual(self._commit(change, change_id=change_id).status_code, 404)

    def test_single_choices_are_preselected_and_bad_prefill_is_ignored(self) -> None:
        initial = self.client.get(reverse(WIZARD_URL)).context["form"].initial
        self.assertEqual(initial, {"fabric": self.fabric.pk, "domain": self.domain.pk})
        self.assertEqual(self.client.get(reverse(WIZARD_URL), {"fabric": "not-a-uuid"}).status_code, 200)

    def test_viewer_sees_only_permitted_fabrics_and_cannot_save(self) -> None:
        self._create_fabric("wiz-west")
        viewer = get_user_model().objects.create_user(username="wizard-viewer", password="unused")  # noqa: S106
        self.client.force_login(viewer)
        self.assertContains(self.client.get(reverse(WIZARD_URL)), "First, bring in your fabric")

        for model, constraints in ((Fabric, {"key": "wiz-east"}), (Domain, None), (AccessPath, None)):
            permission = ObjectPermission.objects.create(
                name=f"wizard view {model.__name__}", actions=["view"], constraints=constraints
            )
            permission.object_types.add(ContentType.objects.get_for_model(model))
            permission.users.add(viewer)

        page = self.client.get(reverse(WIZARD_URL))
        self.assertContains(page, "Saving one needs the ACI Models Operator permission")
        self.assertEqual(list(page.context["form"].fields["fabric"].queryset), [self.fabric])

        response = self._preview()
        self.assertEqual(self._messages(response), "Your account can preview this design but cannot save it.")
        self.assertNotContains(response, "Save to Nautobot")
        self.assertContains(self._commit(response.context["change"]), "Nothing was saved or sent.")
        self.assertFalse(EndpointGroup.objects.exists())
