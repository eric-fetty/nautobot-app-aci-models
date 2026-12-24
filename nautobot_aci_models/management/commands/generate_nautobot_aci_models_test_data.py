"""Generate synthetic redistributable test data for the Nautobot ACI Models app."""

from __future__ import annotations

from typing import Any

from django.core.management.base import BaseCommand
from django.db import DEFAULT_DB_ALIAS
from nautobot.extras.models import Status

from nautobot_aci_models.models import (
    AccessPath,
    AciTenant,
    ApplicationProfile,
    AttachableEntityProfile,
    BridgeDomain,
    Context,
    Domain,
    EndpointGroup,
    EpgDomain,
    Fabric,
    FabricNode,
    InterfaceProfile,
    NodeBlock,
    Pod,
    PolicyGroup,
    PortBlock,
    PortSelector,
    StaticBinding,
    SwitchProfile,
    SwitchSelector,
    VlanBlock,
    VlanPool,
)


class Command(BaseCommand):
    """Populate a development/test database with synthetic ACI fabrics (never auto-run on install)."""

    help = __doc__

    def add_arguments(self, parser: Any) -> None:
        """Add command line arguments."""
        parser.add_argument(
            "--database",
            default=DEFAULT_DB_ALIAS,
            help='The database to generate the test data in. Defaults to the "default" database.',
        )
        parser.add_argument(
            "--flush",
            action="store_true",
            help="Flush existing synthetic Nautobot ACI Models fabrics ('east', 'west') before generating.",
        )

    def _generate_static_data(self, db: str) -> None:
        """Generate synthetic F1 fabric ('east') using public redistributable example values."""
        planned = Status.objects.using(db).filter(name="Planned").first()
        fab, _ = Fabric.objects.using(db).get_or_create(
            key="east",
            defaults={
                "display_name": "East",
                "raw_release": "6.1(1f)",
                "cluster_kind": "physical",
                "deployment": "standard",
                "status": planned,
            },
        )
        pod, _ = Pod.objects.using(db).get_or_create(fabric=fab, number=1, defaults={"name": "Pod 1"})
        leaf, _ = FabricNode.objects.using(db).get_or_create(
            fabric=fab, node_id=101, defaults={"pod": pod, "name": "leaf-101", "role": "leaf", "tier": 1}
        )
        pool, _ = VlanPool.objects.using(db).get_or_create(fabric=fab, name="pool-static", allocation="static")
        VlanBlock.objects.using(db).get_or_create(pool=pool, first=100, last=199, defaults={"fabric": fab})
        dom, _ = Domain.objects.using(db).get_or_create(
            fabric=fab, kind="physical", provider="", name="phys", defaults={"vlan_pool": pool}
        )
        aaep, _ = AttachableEntityProfile.objects.using(db).get_or_create(fabric=fab, name="servers")
        aaep.domains.add(dom)
        pg, _ = PolicyGroup.objects.using(db).get_or_create(
            fabric=fab, kind="access", name="edge", defaults={"aaep": aaep}
        )
        ip, _ = InterfaceProfile.objects.using(db).get_or_create(fabric=fab, name="leaf-101-ip")
        sp, _ = SwitchProfile.objects.using(db).get_or_create(fabric=fab, name="leaf-101-sp")
        sp.interface_profiles.add(ip)
        ss, _ = SwitchSelector.objects.using(db).get_or_create(profile=sp, name="sel-101", defaults={"fabric": fab})
        NodeBlock.objects.using(db).get_or_create(selector=ss, first=101, last=101, defaults={"fabric": fab})
        ps, _ = PortSelector.objects.using(db).get_or_create(
            interface_profile=ip, name="eth1-7", defaults={"fabric": fab, "policy_group": pg}
        )
        PortBlock.objects.using(db).get_or_create(
            selector=ps,
            name="blk-1-7",
            defaults={"fabric": fab, "from_module": 1, "from_port": 7, "to_module": 1, "to_port": 7},
        )
        path, _ = AccessPath.objects.using(db).get_or_create(
            fabric=fab,
            pod=pod,
            kind="port",
            node=leaf,
            module=1,
            port=7,
        )
        tn, _ = AciTenant.objects.using(db).get_or_create(fabric=fab, name="shop")
        ctx, _ = Context.objects.using(db).get_or_create(tenant=tn, name="blue", defaults={"fabric": fab})
        bd, _ = BridgeDomain.objects.using(db).get_or_create(
            tenant=tn,
            name="bd-web",
            defaults={"fabric": fab, "context": ctx, "unicast_routing": False, "arp_flooding": True},
        )
        ap, _ = ApplicationProfile.objects.using(db).get_or_create(tenant=tn, name="store", defaults={"fabric": fab})
        epg, _ = EndpointGroup.objects.using(db).get_or_create(
            application=ap, name="epg-web", defaults={"fabric": fab, "bridge_domain": bd}
        )
        EpgDomain.objects.using(db).get_or_create(epg=epg, domain=dom, defaults={"fabric": fab})
        StaticBinding.objects.using(db).get_or_create(
            epg=epg,
            path=path,
            defaults={
                "fabric": fab,
                "domain": dom,
                "encap_vid": 120,
                "mode": "regular",
                "deployment_immediacy": "immediate",
            },
        )

    def handle(self, *args: Any, **options: Any) -> None:
        """Entry point to the management command."""
        db = options["database"]
        if options["flush"]:
            self.stdout.write("Flushing existing synthetic 'east' ACI test data...")
            for model in (
                StaticBinding,
                EpgDomain,
                EndpointGroup,
                ApplicationProfile,
                BridgeDomain,
                Context,
                AciTenant,
                AccessPath,
                PortBlock,
                PortSelector,
                NodeBlock,
                SwitchSelector,
                SwitchProfile,
                InterfaceProfile,
                PolicyGroup,
                AttachableEntityProfile,
                Domain,
                VlanBlock,
                VlanPool,
                FabricNode,
                Pod,
                Fabric,
            ):
                if hasattr(model, "fabric"):
                    model.objects.using(db).filter(fabric__key="east").delete()
                elif model is Fabric:
                    model.objects.using(db).filter(key="east").delete()

        self._generate_static_data(db=db)
        self.stdout.write(self.style.SUCCESS(f"Database {db} populated with synthetic ACI F1 data successfully!"))
