"""What Changed: events from the audit log and snapshots, and putting things back."""

from __future__ import annotations

from datetime import timedelta
from unittest import mock

from django.urls import reverse
from django.utils import timezone

from nautobot_aci_models.app_settings import set_setting
from nautobot_aci_models.intent.canonical import sha256_canonical
from nautobot_aci_models.models import EndpointGroup, FabricEvent, Finding, Observation, StaticBinding, SyncRun
from nautobot_aci_models.services import deployer
from nautobot_aci_models.services.history import group_events, record_snapshot_events, refresh_events
from nautobot_aci_models.services.impact import impact_of_change
from nautobot_aci_models.services.planner import ChangeConflictError, save_design
from nautobot_aci_models.services.reconciliation import purge_expired_data
from nautobot_aci_models.services.reversal import can_put_back, draft_accept, draft_enforce, draft_put_back, set_control
from nautobot_aci_models.tests.test_changes import PORT, ChangeTestCase

WHAT_CHANGED = "plugins:nautobot_aci_models:what_changed"


class HistoryTestCase(ChangeTestCase):
    """A fabric with an audit log."""

    def audit(self, dn: str, action: str, change_set: str = "", **values: str) -> None:
        """Add one audit record, newest last."""
        number = len(self.apic.audit) + 1
        self.apic.audit.append(
            {
                "affected": dn,
                "ind": action,
                "changeSet": change_set,
                "created": (timezone.now() - timedelta(minutes=10) + timedelta(seconds=number)).isoformat(),
                "user": "jsmith",
                "id": str(number),
                "txId": str(number),
                "descr": "X created From IP:192.0.2.9",
                **values,
            }
        )

    def snapshot(self, objects: dict[str, tuple[str, dict]], **values: object) -> SyncRun:
        """Store a complete snapshot."""
        run = SyncRun.objects.create(
            source=self.source,
            status="complete",
            is_complete_baseline=True,
            datasets=["tenant"],
            started_at=timezone.now(),
            completed_at=timezone.now(),
        )
        for dn, (vendor_class, fields) in objects.items():
            Observation.objects.create(
                run=run,
                source=self.source,
                fabric=self.fabric,
                vendor_class=vendor_class,
                external_key=dn,
                external_key_digest=sha256_canonical(dn),
                normalized_fields=fields,
                content_digest=sha256_canonical(fields),
            )
        if values:
            SyncRun.objects.filter(pk=run.pk).update(**values)
            run.refresh_from_db()
        return run


class EventTests(HistoryTestCase):
    """Turning reports into events."""

    def test_audit_records_become_events_once_without_noise(self) -> None:
        self.audit(self.dn(8), "creation", f"encap:vlan-120, tDn:{PORT.format(8)}")
        self.audit("uni/tn-shop/ap-store/epg-epg-web/rscustQosPol", "creation", "userdom::all:")
        self.audit("uni/userext/user-jsmith/pref", "modification", "theme (Old: a, New: b)")
        self.assertEqual(refresh_events(self.source, transport=self.apic), 1)
        self.assertEqual(refresh_events(self.source, transport=self.apic), 0)
        event = FabricEvent.objects.get()
        self.assertEqual(
            event.summary, "VLAN 120 added to leaf 101 port 1/8 (EPG epg-web, application store, tenant shop)"
        )
        self.assertEqual((event.person, event.tenant_name, event.change), ("jsmith", "shop", None))

    def test_removed_objects_show_their_last_known_values(self) -> None:
        self.snapshot({self.dn(8): ("fvRsPathAtt", {"encap": "vlan-120", "tDn": PORT.format(8)})})
        self.audit(self.dn(8), "deletion")
        refresh_events(self.source, transport=self.apic)
        self.assertIn("VLAN 120 removed from leaf 101 port 1/8", FabricEvent.objects.get().summary)

    def test_objects_created_together_are_grouped(self) -> None:
        self.audit("uni/tn-shop/ap-new", "creation", "name:new", txId="7")
        self.audit("uni/tn-shop/ap-new/epg-a", "creation", "name:a", txId="7")
        self.audit("uni/tn-shop/ap-new/epg-a/rsbd", "creation", "tnFvBDName:bd-web", txId="7")
        refresh_events(self.source, transport=self.apic)
        groups = group_events(FabricEvent.objects.all())
        self.assertEqual(
            [(g["event"].summary, len(g["details"])) for g in groups], [("Application new added (tenant shop)", 1)]
        )
        # The next read overlaps this one, so what was left out comes back without being new.
        self.assertEqual(refresh_events(self.source, transport=self.apic), 0)

    def test_snapshots_only_add_what_the_audit_log_missed(self) -> None:
        bd, epg = "uni/tn-shop/BD-bd-web", "uni/tn-shop/ap-store/epg-epg-web"
        self.snapshot(
            {bd: ("fvBD", {"arpFlood": "no"}), epg: ("fvAEPg", {"descr": ""}), "topology/x": ("topSystem", {"up": "1"})}
        )
        self.audit(epg, "modification", "descr (Old: , New: hi)")
        refresh_events(self.source, transport=self.apic)
        new = "uni/tn-shop/ap-store/epg-new"
        self.audit(new, "creation", "name:new")
        refresh_events(self.source, transport=self.apic)
        FabricEvent.objects.update(occurred_at=timezone.now())
        run = self.snapshot(
            {
                bd: ("fvBD", {"arpFlood": "yes"}),
                new: ("fvAEPg", {"name": "new"}),
                f"{new}/rsbd": ("fvRsBd", {"tnFvBDName": "bd-web"}),
                epg: ("fvAEPg", {"descr": "hi"}),
                "topology/x": ("topSystem", {"up": "2"}),
            }
        )
        self.assertEqual(record_snapshot_events(run), 1)
        event = FabricEvent.objects.get(origin="snapshot")
        self.assertEqual((event.external_key, event.person), (bd, ""))
        self.assertIn("ARP flooding changed from no to yes", event.summary)

    def test_deployments_are_credited_to_the_change(self) -> None:
        change = self.deploy(self.draft())
        now = timezone.now().isoformat()
        self.audit("uni/tn-shop/ap-store/epg-epg-db", "creation", "name:epg-db", created=now)
        self.audit("uni/tn-shop/ap-store/epg-epg-db", "deletion", created=now)
        refresh_events(self.source, transport=self.apic)
        self.assertEqual(FabricEvent.objects.get(action="created").change, change)
        self.assertIsNone(FabricEvent.objects.get(action="deleted").change)

    def test_old_snapshots_are_thinned_to_one_per_day(self) -> None:
        noon = timezone.localtime().replace(hour=12, minute=0) - timedelta(days=5)
        for hours in (0, 1, 2):
            self.snapshot({}, created=noon + timedelta(hours=hours))
        newest = self.snapshot({})
        purge_expired_data()
        self.assertEqual(SyncRun.objects.count(), 2)
        self.assertTrue(SyncRun.objects.filter(pk=newest.pk).exists())


class PutBackTests(HistoryTestCase):
    """Reversing what somebody did on the APIC."""

    def _event(self) -> FabricEvent:
        refresh_events(self.source, transport=self.apic)
        return FabricEvent.objects.get()

    def test_changed_setting_is_put_back(self) -> None:
        self.apic.objects["uni/tn-shop/BD-bd-web"]["arpFlood"] = "yes"
        self.audit("uni/tn-shop/BD-bd-web", "modification", "arpFlood (Old: no, New: yes)")
        change = self.deploy(draft_put_back(self.admin, self._event()))
        self.assertEqual(change.status, "deployed", change.result)
        self.assertEqual(self.apic.objects["uni/tn-shop/BD-bd-web"]["arpFlood"], "no")

    def test_added_port_is_removed(self) -> None:
        self.apic.objects[self.dn(9)] = {"tDn": PORT.format(9), "encap": "vlan-120"}
        self.audit(self.dn(9), "creation", f"encap:vlan-120, tDn:{PORT.format(9)}")
        self.deploy(draft_put_back(self.admin, self._event()))
        self.assertNotIn(self.dn(9), self.apic.objects)

    def test_removed_port_is_restored_from_the_last_snapshot(self) -> None:
        run = self.snapshot({self.dn(7): ("fvRsPathAtt", {"encap": "vlan-120", "tDn": PORT.format(7)})})
        SyncRun.objects.filter(pk=run.pk).update(started_at=timezone.now() - timedelta(hours=1))
        del self.apic.objects[self.dn(7)]
        self.audit(self.dn(7), "deletion")
        change = self.deploy(draft_put_back(self.admin, self._event()))
        self.assertEqual(change.status, "deployed", change.result)
        self.assertEqual(self.apic.objects[self.dn(7)]["encap"], "vlan-120")
        self.assertEqual(StaticBinding.objects.filter(epg=self.epg).count(), 1)

    def test_removed_port_is_restored_from_nautobot_when_no_snapshot_had_it(self) -> None:
        del self.apic.objects[self.dn(7)]
        self.audit(self.dn(7), "deletion")
        refresh_events(self.source, transport=self.apic)
        change = self.deploy(draft_put_back(self.admin, FabricEvent.objects.get()))
        self.assertEqual(self.apic.objects[self.dn(7)]["encap"], "vlan-120")
        self.assertEqual(impact_of_change(self.admin, change).port_total, 1)

    def test_a_setting_below_a_record_never_passes_for_the_record(self) -> None:
        for dn in (
            "uni/tn-shop/monepg-audit",
            "uni/tn-shop/BD-bd-web/rsBDToOut-core",
            "uni/tn-shop/ap-store/epg-epg-web/rsconsIf-shared",
            "uni/tn-shop/ap-store/epg-epg-web/rsprov-not-in-nautobot",
            "uni/tn-shop/BD-bd-web/rsctx",
        ):
            self.audit(dn, "creation", "name:x")
        refresh_events(self.source, transport=self.apic)
        self.assertGreaterEqual(FabricEvent.objects.count(), 3)
        for event in FabricEvent.objects.all():
            with self.subTest(event=event.external_key):
                self.assertFalse(can_put_back(event))
                with self.assertRaises(ChangeConflictError):
                    draft_put_back(self.admin, event)

    def test_community_strings_are_not_stored(self) -> None:
        self.audit("uni/fabric/snmppol-default/community-s3cr3t", "creation", "name:s3cr3t", descr="community s3cr3t")
        self.audit("uni/fabric/snmppol-default/user-ops", "modification", "authKey (Old: s3cr3t, New: other)")
        self.audit("uni/fabric/snmpgroup-g/trapdest-a", "creation", "secName:s3cr3t, ver:v2c")
        self.audit("uni/tn-shop/hsrpGroupPol-p", "creation", "key:s3cr3t, name:p")
        refresh_events(self.source, transport=self.apic)
        self.assertEqual(FabricEvent.objects.count(), 4)
        for event in FabricEvent.objects.all():
            stored = f"{event.external_key} {event.summary} {event.differences}"
            self.assertNotIn("s3cr3t", stored)

    def test_drift_can_be_accepted_or_put_back(self) -> None:
        set_control(self.admin, self.tenant, in_nautobot=True)
        self.apic.objects["uni/tn-shop/BD-bd-web"]["arpFlood"] = "yes"
        finding = Finding.objects.create(
            fabric=self.fabric,
            code="CONFIG_DRIFT",
            record_key=self.bd.get_intent_key(),
            field_name="arp_flooding",
            desired_value=False,
            observed_value=True,
            message="Bridge domain differs",
        )
        accept = draft_accept(self.admin, finding)
        self.assertEqual(accept.operations[0]["after"]["fields"]["arp_flooding"], True)
        self.deploy(draft_enforce(self.admin, finding))
        self.assertEqual(self.apic.objects["uni/tn-shop/BD-bd-web"]["arpFlood"], "no")
        finding.refresh_from_db()
        self.assertTrue(finding.resolved)

        Finding.objects.update(resolved=False)
        save_design(self.admin, accept, digest=accept.digest)
        self.bd.refresh_from_db()
        finding.refresh_from_db()
        self.assertEqual((self.bd.arp_flooding, finding.resolved), (True, True))


class PageTests(HistoryTestCase):
    """The What Changed page."""

    def test_page_filters_and_drafts_a_reversal(self) -> None:
        set_setting("collection_enabled", True)
        self.addCleanup(set_setting, "collection_enabled", False)
        self.apic.objects["uni/tn-shop/BD-bd-web"]["arpFlood"] = "yes"
        self.audit("uni/tn-shop/BD-bd-web", "modification", "arpFlood (Old: no, New: yes)")
        self.audit("uni/tn-other/BD-x", "creation", "name:x", user="mlee")
        url = reverse(WHAT_CHANGED)
        with mock.patch("nautobot_aci_models.services.history.build_source_transport", return_value=self.apic):
            page = self.client.post(url, {"fabric": self.fabric.pk, "query": f"fabric={self.fabric.pk}"}, follow=True)
        self.assertContains(page, "2 new events")
        self.assertContains(page, "ARP flooding changed from no to yes")
        page = self.client.get(url, {"fabric": self.fabric.pk, "person": "mlee"})
        self.assertContains(page, "Bridge domain x added")
        self.assertNotContains(page, "ARP flooding changed")

        event = FabricEvent.objects.get(person="jsmith")
        put_back = reverse("plugins:nautobot_aci_models:draft_from_event", kwargs={"kind": "put-back", "pk": event.pk})
        with mock.patch.object(deployer, "build_source_transport", return_value=self.apic):
            page = self.client.post(put_back, follow=True)
        self.assertContains(page, "Put back: Bridge domain bd-web")
        self.assertContains(page, "Deploy now")

    def test_other_fabrics_stay_hidden(self) -> None:
        self.audit("uni/tn-shop/BD-bd-web", "modification", "arpFlood (Old: no, New: yes)")
        refresh_events(self.source, transport=self.apic)
        self.client.force_login(self.user)
        page = self.client.get(reverse(WHAT_CHANGED), {"fabric": self.fabric.pk})
        self.assertNotContains(page, "arp flooding")
        self.assertTrue(EndpointGroup.objects.exists())
