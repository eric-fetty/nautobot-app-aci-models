"""A made-up fabric that uses every APIC setting discovery imports. Nothing here comes from a real network."""

from __future__ import annotations

from nautobot_aci_models.tests.test_population import ATTACHMENT, EPG, L3OUT, PORT_PATH, VPC_PATH, mo, snapshot

INFRA = "uni/infra"
SHOP = "uni/tn-shop"
LEAF = "topology/pod-1/node-101"
PEER = f"{ATTACHMENT}/peerP-[198.51.100.6]"
STATIC_ROUTE = f"{L3OUT}/lnodep-border/rsnodeL3OutAtt-[{LEAF}]/rt-[203.0.113.0/24]"
OOB = "uni/tn-mgmt/mgmtp-default/oob-default"


def _named_policy(cls_name: str, prefix: str, **attrs: str) -> dict:
    return mo(cls_name, f"{INFRA}/{prefix}custom", name="custom", descr="Custom", nameAlias="c", **attrs)


def full_snapshot() -> dict[str, list[dict]]:
    """Return the small test fabric with every optional setting in use."""
    objects = snapshot()
    objects["inventory"] = [
        mo("fabricPod", "topology/pod-1", id="1"),
        mo(
            "fabricNode",
            "topology/pod-1/node-1",
            id="1",
            role="controller",
            name="apic1",
            serial="SYNAPIC1",
            model="APIC-SERVER-M3",
            version="6.0(9d)",
        ),
        *(
            mo(
                "fabricNode",
                f"topology/pod-1/node-{node_id}",
                id=str(node_id),
                role=role,
                name=f"{role}-{node_id}",
                serial=f"SYN{node_id}",
                model="N9K-SYNTHETIC",
                version="n9000-16.0(9d)",
                address=f"192.0.2.{node_id}",
                nameAlias="row 1",
            )
            for node_id, role in ((101, "leaf"), (102, "leaf"), (201, "spine"))
        ),
        mo(
            "fabricNodeIdentP",
            "uni/controller/nodeidentpol/nodep-SYN101",
            nodeId="101",
            podId="1",
            serial="SYN101",
            name="leaf-101",
            descr="First leaf",
        ),
        *(
            mo(
                "topSystem",
                f"topology/pod-1/node-{node_id}/sys",
                id=str(node_id),
                role=role,
                version=version,
                fabricId="7",
                remoteNode="no",
                oobMgmtAddr=f"192.0.2.{10 + node_id % 100}",
                oobMgmtAddrMask="24",
                oobMgmtGateway="192.0.2.254",
                inbMgmtAddr="0.0.0.0",
                inbMgmtAddrMask="0",
                oobMgmtAddr6="fe80::1",
                oobMgmtAddr6Mask="64",
            )
            for node_id, role, version in (
                (1, "controller", "6.0(9d)"),
                (101, "leaf", "n9000-16.0(9d)"),
                (201, "spine", "n9000-16.0(9d)"),
            )
        ),
        mo("firmwareRunning", f"{LEAF}/sys/fwstatuscont/running", version="n9000-16.0(9d)"),
        mo("fabricLink", "topology/pod-1/lnk-1", n1="201", s1="1", p1="1", n2="101", s2="1", p2="53"),
        mo("fabricPathEp", PORT_PATH, name="eth1/7", descr="Server 7"),
        mo("fabricPathEp", "topology/pod-1/paths-101/pathep-[eth1/8]", name="eth1/8", descr=""),
        mo("fabricPathEp", VPC_PATH, name="vpc-esx"),
        mo("l1PhysIf", f"{LEAF}/sys/phys-[eth1/7]", id="eth1/7", adminSt="up", mtu="9000", descr="Server 7"),
        mo("l1PhysIf", f"{LEAF}/sys/phys-[eth1/9]", id="eth1/9", adminSt="down", mtu="inherit", descr="ESX uplink"),
        mo("l1PhysIf", f"{LEAF}/sys/phys-[eth1/53]", id="eth1/53", adminSt="up", mtu="9366"),
        mo("l1PhysIf", "topology/pod-1/node-201/sys/phys-[eth1/1]", id="eth1/1", adminSt="up", mtu="9366"),
        mo("fabricSetupP", "uni/controller/setuppol/setupp-1", podId="1", tepPool="198.18.0.0/16"),
        mo(
            "fabricExtRoutablePodSubnet",
            "uni/controller/setuppol/setupp-1/extrtpodsubnet-[198.19.0.0/24]",
            pool="198.19.0.0/24",
        ),
        mo("bgpRRNodePEp", "uni/fabric/bgpInstP-default/rr/node-201", id="201"),
    ]
    objects["access"] = [
        mo("fvnsVlanInstP", f"{INFRA}/vlanns-[servers]-static", name="servers", descr="Servers", nameAlias="srv"),
        mo(
            "fvnsEncapBlk",
            f"{INFRA}/vlanns-[servers]-static/from-[vlan-100]-to-[vlan-199]",
            allocMode="inherit",
            role="external",
            descr="Racks",
            nameAlias="r",
        ),
        mo("physDomP", "uni/phys-servers", name="servers", nameAlias="srv"),
        mo("l3extDomP", "uni/l3dom-wan", name="wan"),
        mo("l2extDomP", "uni/l2dom-old", name="old"),
        mo("fcDomP", "uni/fc-storage", name="storage"),
        mo("vmmDomP", "uni/vmmp-VMware/dom-vds1", name="vds1", encapMode="vxlan"),
        mo("infraRsVlanNs", "uni/phys-servers/rsvlanNs", tDn=f"{INFRA}/vlanns-[servers]-static"),
        mo("infraAttEntityP", f"{INFRA}/attentp-servers", name="servers", descr="Servers", nameAlias="srv"),
        mo("infraProvAcc", f"{INFRA}/attentp-servers/provacc"),
        mo("infraRsDomP", f"{INFRA}/attentp-servers/rsdomP-[uni/phys-servers]", tDn="uni/phys-servers"),
    ]
    group = f"{INFRA}/funcprof/accportgrp-edge"
    leaf_profile, ports = f"{INFRA}/nprof-leaves", f"{INFRA}/accportprof-ports"
    objects["ports"] += [
        mo("infraAccPortGrp", group, name="edge", descr="Edge", nameAlias="e"),
        mo("infraRsAttEntP", f"{group}/rsattEntP", tDn=f"{INFRA}/attentp-servers"),
        mo("infraSpAccPortGrp", f"{INFRA}/funcprof/spaccportgrp-uplink", name="uplink"),
        mo("infraBrkoutPortGrp", f"{INFRA}/funcprof/brkoutportgrp-split", name="split", brkoutMap="25g-4x"),
        mo("infraNodeP", leaf_profile, name="leaves", descr="Leaves", nameAlias="l"),
        mo("infraLeafS", f"{leaf_profile}/leaves-all-typ-range", name="all", descr="All", nameAlias="a"),
        mo(
            "infraNodeBlk",
            f"{leaf_profile}/leaves-all-typ-range/nodeblk-b",
            from_="101",
            to_="102",
            descr="B",
            nameAlias="b",
        ),
        mo("infraRsAccPortP", f"{leaf_profile}/rsaccPortP-[{ports}]", tDn=ports),
        mo("infraAccPortP", ports, name="ports", descr="Ports", nameAlias="p"),
        mo("infraHPortS", f"{ports}/hports-web-typ-range", name="web", descr="Web", nameAlias="w"),
        mo("infraRsAccBaseGrp", f"{ports}/hports-web-typ-range/rsaccBaseGrp", tDn=group, fexId="101"),
        mo(
            "infraPortBlk",
            f"{ports}/hports-web-typ-range/portblk-b1",
            fromCard="1",
            fromPort="7",
            toCard="1",
            toPort="8",
            descr="Seven and eight",
            nameAlias="78",
        ),
        mo(
            "infraSubPortBlk",
            f"{ports}/hports-web-typ-range/subportblk-b2",
            fromCard="1",
            fromPort="49",
            toCard="1",
            toPort="49",
            fromSubPort="1",
            toSubPort="4",
        ),
        mo(
            "infraPortConfig",
            f"{INFRA}/portconfnode-101-card-1-port-10-sub-0",
            node="101",
            card="1",
            port="10",
            subPort="0",
            assocGrp=group,
            shutdown="no",
            brkoutMap="10g-4x",
            descr="Direct",
        ),
        mo(
            "fabricRsOosPath",
            "uni/fabric/outofsvc/rsoosPath-[topology/pod-1/paths-101/pathep-[eth1/11]]",
            tDn="topology/pod-1/paths-101/pathep-[eth1/11]",
            lc="blacklist",
        ),
        _named_policy("fabricHIfPol", "hintfpol-", speed="10G", autoNeg="on", fecMode="inherit"),
        _named_policy("cdpIfPol", "cdpIfP-", adminSt="enabled"),
        _named_policy("lldpIfPol", "lldpIfP-", adminRxSt="enabled", adminTxSt="enabled"),
        _named_policy("lacpLagPol", "lacplagp-", mode="active", minLinks="1", maxLinks="16", ctrl="fast-sel-hot-stdby"),
        _named_policy("stpIfPol", "ifPol-", ctrl="bpdu-guard,bpdu-filter"),
        _named_policy("mcpIfPol", "mcpIfP-", adminSt="enabled"),
        _named_policy("l2IfPol", "l2IfP-", vlanScope="portlocal"),
        _named_policy(
            "stormctrlIfPol",
            "stormctrlifp-",
            rate="100.000000",
            isUcMcBcStormPktCfgValid="Valid",
            bcRate="5.000000",
            mcRate="6.000000",
            uucRate="7.000000",
            stormCtrlAction="shutdown",
        ),
        mo(
            "stormctrlIfPol",
            f"{INFRA}/stormctrlifp-all",
            name="all",
            ratePps="1000",
            isUcMcBcStormPktCfgValid="Invalid",
        ),
        *(
            mo(cls_name, f"{group}/{cls_name}", tDn=f"{INFRA}/{prefix}custom", **{name: "custom"})
            for cls_name, prefix, name in (
                ("infraRsHIfPol", "hintfpol-", "tnFabricHIfPolName"),
                ("infraRsCdpIfPol", "cdpIfP-", "tnCdpIfPolName"),
                ("infraRsLldpIfPol", "lldpIfP-", "tnLldpIfPolName"),
                ("infraRsLacpPol", "lacplagp-", "tnLacpLagPolName"),
                ("infraRsStpIfPol", "ifPol-", "tnStpIfPolName"),
                ("infraRsMcpIfPol", "mcpIfP-", "tnMcpIfPolName"),
                ("infraRsL2IfPol", "l2IfP-", "tnL2IfPolName"),
                ("infraRsStormctrlIfPol", "stormctrlifp-", "tnStormctrlIfPolName"),
            )
        ),
        mo("pcAggrIf", f"{LEAF}/sys/aggr-[po1]", id="po1", name="vpc-esx", adminSt="up"),
        mo(
            "pcRsMbrIfs",
            f"{LEAF}/sys/aggr-[po1]/rsmbrIfs-[{LEAF}/sys/phys-[eth1/9]]",
            tDn=f"{LEAF}/sys/phys-[eth1/9]",
        ),
    ]
    objects["ports"] = [
        mo("fabricExplicitGEp", "uni/fabric/protpol/expgep-pair", name="pair", id="10", virtualIp="198.18.0.64/32")
        if "fabricExplicitGEp" in entry
        else entry
        for entry in objects["ports"]
    ]
    objects["tenant"] = _tenants() + _more_bindings()
    objects["policy"] = _policy()
    objects["external"] = _external()
    objects["routing"] = _routing()
    objects["management"] = [
        mo("mgmtOoB", OOB, name="default", descr="Out of band", nameAlias="oob"),
        mo("mgmtInB", "uni/tn-mgmt/mgmtp-default/inb-inside", name="inside"),
        mo("mgmtRsMgmtBD", "uni/tn-mgmt/mgmtp-default/inb-inside/rsmgmtBD", tDn="uni/tn-mgmt/BD-inb"),
        *(
            mo(
                "mgmtRsOoBStNode",
                f"{OOB}/rsooBStNode-[topology/pod-1/node-{node_id}]",
                tDn=f"topology/pod-1/node-{node_id}",
                addr=f"192.0.2.{host}/24",
                gw="192.0.2.254",
                v6Addr="::",
                v6Gw="::",
            )
            for node_id, host in ((1, 11), (101, 12))
        ),
        mo(
            "mgmtRsInBStNode",
            f"uni/tn-mgmt/mgmtp-default/inb-inside/rsinBStNode-[{LEAF}]",
            tDn=LEAF,
            addr="0.0.0.0",
            v6Addr="2001:db8::12/64",
            v6Gw="2001:db8::1",
        ),
        mo("mgmtRsOoBProv", f"{OOB}/rsooBProv-admin", tDn="uni/tn-mgmt/oobbrc-admin"),
        mo("mgmtInstP", "uni/tn-mgmt/extmgmt-default/instp-ops", name="ops"),
        mo("mgmtRsOoBCons", "uni/tn-mgmt/extmgmt-default/instp-ops/rsooBCons-admin", tDn="uni/tn-mgmt/oobbrc-admin"),
        mo("mgmtSubnet", "uni/tn-mgmt/extmgmt-default/instp-ops/subnet-[203.0.113.0/28]", ip="203.0.113.0/28"),
    ]
    objects["fabric_policies"] = _fabric_policies()
    return objects


def _tenants() -> list[dict]:
    web = f"{SHOP}/BD-web"
    return [
        mo("fvTenant", SHOP, name="shop", descr="Shop", nameAlias="store"),
        mo("fvTenant", "uni/tn-infra", name="infra"),
        mo("fvTenant", "uni/tn-mgmt", name="mgmt"),
        mo("fvCtx", "uni/tn-mgmt/ctx-inb", name="inb"),
        mo("fvBD", "uni/tn-mgmt/BD-inb", name="inb"),
        mo("fvRsCtx", "uni/tn-mgmt/BD-inb/rsctx", tDn="uni/tn-mgmt/ctx-inb"),
        mo(
            "fvCtx",
            f"{SHOP}/ctx-prod",
            name="prod",
            pcEnfPref="unenforced",
            pcEnfDir="egress",
            bdEnforcedEnable="yes",
            ipDataPlaneLearning="disabled",
            descr="Production",
            nameAlias="p",
            scope="2654208",
            pcTag="16386",
        ),
        mo(
            "bgpRtTarget",
            f"{SHOP}/ctx-prod/rtp-ipv4-ucast/rt-[x]-import",
            rt="route-target:as2-nn2:65000:1",
            type="import",
        ),
        mo(
            "fvBD",
            web,
            name="web",
            mac="00:22:BD:00:00:01",
            vmac="00:22:BD:00:00:02",
            unicastRoute="yes",
            arpFlood="yes",
            unkMacUcastAct="flood",
            unkMcastAct="opt-flood",
            multiDstPktAct="encap-flood",
            ipLearning="yes",
            limitIpLearnToSubnets="no",
            epMoveDetectMode="garp",
            mcastAllow="yes",
            ipv6McastAllow="yes",
            mcastARPDrop="no",
            hostBasedRouting="yes",
            intersiteL2Stretch="yes",
            intersiteBumTrafficAllow="yes",
            descr="Web",
            nameAlias="w",
            seg="15400881",
        ),
        mo("fvRsCtx", f"{web}/rsctx", tnFvCtxName="prod", tDn=f"{SHOP}/ctx-prod"),
        mo("dhcpRelayP", f"{SHOP}/relayp-dhcp", name="dhcp", descr="DHCP", nameAlias="d"),
        mo("dhcpRsProv", f"{SHOP}/relayp-dhcp/rsprov-[{EPG}]", tDn=EPG, addr="192.0.2.53"),
        mo("dhcpLbl", f"{web}/dhcplbl-dhcp", name="dhcp", owner="tenant"),
        mo(
            "fvSubnet",
            f"{web}/subnet-[10.0.0.1/24]",
            ip="10.0.0.1/24",
            scope="public,shared",
            ctrl="nd,querier,no-default-gateway",
            virtual="yes",
            preferred="yes",
            ipDPLearning="disabled",
            descr="Gateway",
            nameAlias="g",
        ),
        mo("fvAp", f"{SHOP}/ap-store", name="store", descr="Store", nameAlias="s"),
        mo("fvAp", "uni/tn-infra/ap-access", name="access"),
        mo("fvBD", "uni/tn-infra/BD-default", name="default"),
        mo("fvCtx", "uni/tn-infra/ctx-overlay-1", name="overlay-1"),
        mo("fvRsCtx", "uni/tn-infra/BD-default/rsctx", tDn="uni/tn-infra/ctx-overlay-1"),
        mo("fvAEPg", "uni/tn-infra/ap-access/epg-default", name="default"),
        mo("fvRsBd", "uni/tn-infra/ap-access/epg-default/rsbd", tDn="uni/tn-infra/BD-default"),
        mo(
            "infraRsFuncToEpg",
            f"{INFRA}/attentp-servers/provacc/rsfuncToEpg-[uni/tn-infra/ap-access/epg-default]",
            tDn="uni/tn-infra/ap-access/epg-default",
            encap="vlan-3967",
            mode="regular",
            instrImedcy="lazy",
        ),
        mo(
            "fvAEPg",
            EPG,
            name="web",
            prefGrMemb="include",
            pcEnfPref="enforced",
            prio="level2",
            shutdown="yes",
            floodOnEncap="enabled",
            descr="Web",
            nameAlias="w",
            pcTag="32771",
        ),
        mo("fvAEPg", f"{SHOP}/ap-store/epg-base", name="base"),
        mo("fvRsBd", f"{SHOP}/ap-store/epg-base/rsbd", tDn=web),
        mo("fvRsSecInherited", f"{EPG}/rssecInherited-[{SHOP}/ap-store/epg-base]", tDn=f"{SHOP}/ap-store/epg-base"),
        mo("fvRsBd", f"{EPG}/rsbd", tnFvBDName="web", tDn=web),
        mo(
            "fvRsDomAtt",
            f"{EPG}/rsdomAtt-[uni/phys-servers]",
            tDn="uni/phys-servers",
            instrImedcy="lazy",
            resImedcy="pre-provision",
            encap="unknown",
            primaryEncap="unknown",
            switchingMode="native",
        ),
        mo(
            "fvRsDomAtt",
            f"{EPG}/rsdomAtt-[uni/vmmp-VMware/dom-vds1]",
            tDn="uni/vmmp-VMware/dom-vds1",
            encap="vlan-151",
            primaryEncap="vlan-150",
            switchingMode="native",
        ),
        mo(
            "fvRsPathAtt",
            f"{EPG}/rspathAtt-[{VPC_PATH}]",
            tDn=VPC_PATH,
            encap="vlan-110",
            primaryEncap="vlan-111",
            mode="regular",
            instrImedcy="immediate",
            descr="ESX",
        ),
    ]


def _more_bindings() -> list[dict]:
    """Return bindings to a FEX port, a breakout port and an AAEP."""
    paths = {"vlan-113": "extpaths-150/pathep-[eth1/3]", "vlan-114": "pathep-[eth1/49/2]"}
    return [
        *(
            mo(
                "fvRsPathAtt",
                f"{EPG}/rspathAtt-[topology/pod-1/paths-101/{path}]",
                tDn=f"topology/pod-1/paths-101/{path}",
                encap=encap,
                mode="regular",
            )
            for encap, path in paths.items()
        ),
        mo(
            "infraRsFuncToEpg",
            f"{INFRA}/attentp-servers/gen-default/rsfuncToEpg-[{EPG}]",
            tDn=EPG,
            encap="vlan-112",
            mode="regular",
            instrImedcy="immediate",
        ),
    ]


def _policy() -> list[dict]:
    contract = f"{SHOP}/brc-web"
    text = {"descr": "Text", "nameAlias": "t"}
    return [
        mo("vzFilter", f"{SHOP}/flt-https", name="https", **text),
        mo(
            "vzEntry",
            f"{SHOP}/flt-https/e-tcp",
            name="tcp",
            etherT="ip",
            prot="tcp",
            sFromPort="1024",
            sToPort="65535",
            dFromPort="https",
            dToPort="https",
            tcpRules="est",
            stateful="yes",
            applyToFrag="yes",
            **text,
        ),
        mo(
            "vzEntry",
            f"{SHOP}/flt-https/e-ping",
            name="ping",
            etherT="ip",
            prot="icmp",
            icmpv4T="echo",
            icmpv6T="unspecified",
        ),
        mo("vzEntry", f"{SHOP}/flt-https/e-arp", name="arp", etherT="arp", arpOpc="req"),
        mo("vzBrCP", contract, name="web", scope="global", prio="level1", targetDscp="EF", **text),
        mo(
            "vzSubj",
            f"{contract}/subj-web",
            name="web",
            revFltPorts="yes",
            prio="level1",
            provMatchT="All",
            consMatchT="AtleastOne",
            targetDscp="AF11",
            **text,
        ),
        mo(
            "vzRsSubjFiltAtt",
            f"{contract}/subj-web/rssubjFiltAtt-https",
            tDn=f"{SHOP}/flt-https",
            action="permit",
            directives="log",
            priorityOverride="level3",
        ),
        mo("vzSubj", f"{contract}/subj-oneway", name="oneway"),
        mo("vzInTerm", f"{contract}/subj-oneway/intmnl"),
        mo("vzOutTerm", f"{contract}/subj-oneway/outtmnl"),
        mo("vzRsFiltAtt", f"{contract}/subj-oneway/intmnl/rsfiltAtt-https", tDn=f"{SHOP}/flt-https", action="permit"),
        mo("vzTaboo", f"{SHOP}/taboo-telnet", name="telnet"),
        mo("vzTSubj", f"{SHOP}/taboo-telnet/tsubj-no", name="no"),
        mo("vzRsDenyRule", f"{SHOP}/taboo-telnet/tsubj-no/rsdenyRule-https", tDn=f"{SHOP}/flt-https"),
        mo("vzOOBBrCP", "uni/tn-mgmt/oobbrc-admin", name="admin", scope="context", prio="level2", targetDscp="CS2"),
        mo("vzCPIf", f"{SHOP}/cif-shared", name="shared", **text),
        mo("vzRsIf", f"{SHOP}/cif-shared/rsif", tDn=contract),
        mo("fvRsProv", f"{EPG}/rsprov-web", tDn=contract),
        mo("fvRsIntraEpg", f"{EPG}/rsintraEpg-web", tDn=contract),
        mo("fvRsConsIf", f"{EPG}/rsconsIf-shared", tDn=f"{SHOP}/cif-shared"),
        mo("fvRsProtBy", f"{EPG}/rsprotBy-telnet", tDn=f"{SHOP}/taboo-telnet"),
        mo("fvRsCons", f"{L3OUT}/instP-any/rscons-web", tDn=contract),
        mo("vzAny", f"{SHOP}/ctx-prod/any", prefGrMemb="enabled"),
        mo("vzRsAnyToProv", f"{SHOP}/ctx-prod/any/rsanyToProv-web", tDn=contract),
        mo("vzRsAnyToCons", f"{SHOP}/ctx-prod/any/rsanyToCons-web", tDn=contract),
        mo("vzRsAnyToConsIf", f"{SHOP}/ctx-prod/any/rsanyToConsIf-shared", tDn=f"{SHOP}/cif-shared"),
        mo(
            "fvESg",
            f"{SHOP}/ap-store/esg-all",
            name="all",
            prefGrMemb="include",
            pcEnfPref="enforced",
            pcTag="5001",
            **text,
        ),
        mo("fvRsScope", f"{SHOP}/ap-store/esg-all/rsscope", tDn=f"{SHOP}/ctx-prod"),
        mo("fvEPgSelector", f"{SHOP}/ap-store/esg-all/epgselector-[{EPG}]", matchEpgDn=EPG, descr="EPG"),
        mo("fvEPSelector", f"{SHOP}/ap-store/esg-all/epselector-a", matchExpression="ip=='10.0.0.0/25'"),
        mo("fvTagSelector", f"{SHOP}/ap-store/esg-all/tagselectorkey-[tier]", matchKey="tier", matchValue="web"),
    ]


def _external() -> list[dict]:
    text = {"descr": "Text", "nameAlias": "t"}
    node, interfaces = f"{L3OUT}/lnodep-border", f"{L3OUT}/lnodep-border/lifp-svi"
    infra = "uni/tn-infra/out-ipn"
    return [
        mo("l2extOut", f"{SHOP}/l2out-old", name="old", **text),
        mo("l2extRsEBd", f"{SHOP}/l2out-old/rseBd", tDn=f"{SHOP}/BD-web"),
        mo("l2extRsL2DomAtt", f"{SHOP}/l2out-old/rsl2DomAtt", tDn="uni/l2dom-old"),
        mo("l2extInstP", f"{SHOP}/l2out-old/instP-any", name="any"),
        mo("l3extOut", L3OUT, name="wan", enforceRtctrl="export,import", **text),
        mo("l3extRsEctx", f"{L3OUT}/rsectx", tDn=f"{SHOP}/ctx-prod"),
        mo("l3extRsL3DomAtt", f"{L3OUT}/rsl3DomAtt", tDn="uni/l3dom-wan"),
        mo("bgpExtP", f"{L3OUT}/bgpExtP"),
        mo("ospfExtP", f"{L3OUT}/ospfExtP", areaId="0.0.0.1", areaType="nssa"),
        mo("eigrpExtP", f"{L3OUT}/eigrpExtP", asn="65020"),
        mo(
            "l3extInstP",
            f"{L3OUT}/instP-any",
            name="any",
            prio="level3",
            prefGrMemb="include",
            targetDscp="CS1",
            pcTag="49153",
            **text,
        ),
        mo(
            "l3extSubnet",
            f"{L3OUT}/instP-any/extsubnet-[203.0.113.0/24]",
            ip="203.0.113.0/24",
            scope="import-security,import-rtctrl,export-rtctrl,shared-rtctrl,shared-security",
            aggregate="import-rtctrl,export-rtctrl,shared-rtctrl",
            **text,
        ),
        mo("l3extLNodeP", node, name="border", **text),
        *(
            mo(
                "l3extRsNodeL3OutAtt",
                f"{node}/rsnodeL3OutAtt-[topology/pod-1/node-{node_id}]",
                rtrId=f"192.0.2.{node_id}",
                rtrIdLoopBack="yes",
            )
            for node_id in (101, 102)
        ),
        mo("l3extLoopBackIfP", f"{node}/rsnodeL3OutAtt-[{LEAF}]/lbp-[198.51.100.101]", addr="198.51.100.101"),
        mo("l3extLIfP", interfaces, name="svi", **text),
        mo("ospfRsIfPol", f"{interfaces}/ospfIfP/rsIfPol", tDn=f"{SHOP}/ospfIfPol-p2p"),
        mo("ospfIfPol", f"{SHOP}/ospfIfPol-p2p", name="p2p", nwT="p2p", cost="10"),
        mo("eigrpRsIfPol", f"{interfaces}/eigrpIfP/rsIfPol", tDn=f"{SHOP}/eigrpIfPol-fast"),
        mo("bfdRsIfPol", f"{interfaces}/bfdIfP/rsIfPol", tDn=f"{SHOP}/bfdIfPol-fast"),
        mo(
            "l3extRsPathL3OutAtt",
            ATTACHMENT,
            ifInstT="ext-svi",
            encap="vlan-900",
            encapScope="ctx",
            mode="regular",
            mtu="9000",
            mac="00:22:BD:00:00:03",
            addr="0.0.0.0",
            descr="WAN",
        ),
        mo("l3extMember", f"{ATTACHMENT}/mem-A", side="A", addr="198.51.100.2/29", **text),
        mo("l3extMember", f"{ATTACHMENT}/mem-B", side="B", addr="198.51.100.3/29"),
        mo("l3extIp", f"{ATTACHMENT}/mem-A/addr-[198.51.100.1/29]", addr="198.51.100.1/29"),
        mo("fvRsBDToOut", f"{SHOP}/BD-web/rsBDToOut-wan", tDn=L3OUT),
        mo("l3extOut", infra, name="ipn"),
        mo("l3extRsEctx", f"{infra}/rsectx", tDn="uni/tn-infra/ctx-overlay-1"),
        mo("l3extLNodeP", f"{infra}/lnodep-spines", name="spines"),
        mo(
            "l3extRsNodeL3OutAtt",
            f"{infra}/lnodep-spines/rsnodeL3OutAtt-[topology/pod-1/node-201]",
            rtrId="192.0.2.201",
        ),
        mo(
            "l3extInfraNodeP",
            f"{infra}/lnodep-spines/rsnodeL3OutAtt-[topology/pod-1/node-201]/infranodep-",
            fabricExtCtrlPeering="yes",
            fabricExtIntersiteCtrlPeering="no",
        ),
    ]


def _routing() -> list[dict]:
    text = {"descr": "Text", "nameAlias": "t"}
    profile, actions = f"{SHOP}/prof-partners", f"{SHOP}/attr-prefer"
    return [
        mo("bgpAsP", "uni/fabric/bgpInstP-default/as", asn="65001"),
        mo(
            "bgpPeerP",
            PEER,
            addr="198.51.100.6",
            ttl="2",
            peerCtrl="bfd,dis-conn-check",
            ctrl="send-com,send-ext-com",
            allowedSelfAsCnt="4",
            weight="10",
            adminSt="disabled",
            **text,
        ),
        mo("bgpAsP", f"{PEER}/as", asn="65010"),
        mo("bgpLocalAsnP", f"{PEER}/localasn", localAsn="65011"),
        mo("bgpRsPeerPfxPol", f"{PEER}/rspeerPfxPol", tDn=f"{SHOP}/bgpPfxP-limit"),
        mo("bgpPeerPfxPol", f"{SHOP}/bgpPfxP-limit", name="limit", maxPfx="500"),
        mo("bgpRsPeerToProfile", f"{PEER}/rspeerToProfile-[{profile}]-import", tDn=profile, direction="import"),
        mo("bgpRsBgpNodeCtxPol", f"{L3OUT}/lnodep-border/protp/rsbgpNodeCtxPol", tDn=f"{SHOP}/bgpCtxP-timers"),
        mo("ipRouteP", STATIC_ROUTE, ip="203.0.113.0/24", pref="5", **text),
        mo("ipRsRouteTrack", f"{STATIC_ROUTE}/rsRouteTrack", tDn=f"{SHOP}/tracklist-wan"),
        mo("ipNexthopP", f"{STATIC_ROUTE}/nh-[198.51.100.6]", nhAddr="198.51.100.6", pref="7", type="prefix", **text),
        mo("rtctrlProfile", profile, name="partners", **text),
        mo("rtctrlProfile", f"{L3OUT}/prof-default-export", name="default-export"),
        mo("rtctrlCtxP", f"{profile}/ctx-allow", name="allow", order="0", action="permit", **text),
        mo("rtctrlCtxP", f"{profile}/ctx-drop", name="drop", order="1", action="deny"),
        mo("rtctrlRsCtxPToSubjP", f"{profile}/ctx-allow/rsctxPToSubjP-nets", tDn=f"{SHOP}/subj-nets"),
        mo("rtctrlSubjP", f"{SHOP}/subj-nets", name="nets"),
        mo("rtctrlMatchRtDest", f"{SHOP}/subj-nets/dest-[10.0.0.0/8]", ip="10.0.0.0/8", fromPfxLen="0", toPfxLen="24"),
        mo("rtctrlMatchCommFactor", f"{SHOP}/subj-nets/commtrm-c/commfct-x", community="regular:as2-nn2:65000:100"),
        mo("rtctrlRsScopeToAttrP", f"{profile}/ctx-allow/scp/rsScopeToAttrP", tDn=actions),
        mo("rtctrlAttrP", actions, name="prefer"),
        mo("rtctrlSetRtMetric", f"{actions}/smetric", metric="50"),
        mo("rtctrlSetPref", f"{actions}/spref", localPref="200"),
        mo("rtctrlSetTag", f"{actions}/srttag", tag="77"),
        mo("rtctrlSetComm", f"{actions}/scomm", community="regular:as2-nn2:65000:200"),
        mo("rtctrlSetAddComm", f"{actions}/saddcomm-x", community="regular:as2-nn2:65000:201"),
        mo("rtctrlSetASPathASN", f"{actions}/saspath-prepend/asn-2", asn="65002", order="2"),
        mo("rtctrlSetASPathASN", f"{actions}/saspath-prepend/asn-1", asn="65001", order="1"),
        mo(
            "l3extRsInstPToProfile",
            f"{L3OUT}/instP-any/rsinstPToProfile-[partners]-import",
            tDn=profile,
            direction="import",
        ),
        mo(
            "l3extRsSubnetToProfile",
            f"{L3OUT}/instP-any/extsubnet-[203.0.113.0/24]/rssubnetToProfile-[partners]-export",
            tDn=profile,
            direction="export",
        ),
        mo("fvRsBDToProfile", f"{SHOP}/BD-web/rsBDToProfile", tDn=profile, tnL3extOutName="wan"),
    ]


def _fabric_policies() -> list[dict]:
    fabric = "uni/fabric"
    return [
        mo("datetimePol", f"{fabric}/time-default", name="default", adminSt="enabled", descr="Clock", nameAlias="c"),
        mo("datetimeNtpProv", f"{fabric}/time-default/ntpprov-192.0.2.123", name="192.0.2.123", preferred="yes"),
        mo("dnsProfile", f"{fabric}/dnsp-default", name="default"),
        mo("dnsProv", f"{fabric}/dnsp-default/prov-[192.0.2.53]", addr="192.0.2.53", preferred="yes"),
        mo("dnsDomain", f"{fabric}/dnsp-default/dom-example.com", name="example.com", isDefault="yes"),
        mo("syslogGroup", f"{fabric}/slgroup-ops", name="ops"),
        mo(
            "syslogRemoteDest",
            f"{fabric}/slgroup-ops/rdst-192.0.2.14",
            host="192.0.2.14",
            port="514",
            severity="warnings",
        ),
        mo("firmwareFwP", f"{fabric}/fwpol-leaves", name="leaves", version="n9000-16.0(9d)"),
        mo("firmwareFwGrp", f"{fabric}/fwgrp-leaves", name="leaves"),
        mo("firmwareRsFwgrpp", f"{fabric}/fwgrp-leaves/rsfwgrpp", tDn=f"{fabric}/fwpol-leaves"),
        mo("fabricNodeBlk", f"{fabric}/fwgrp-leaves/nodeblk-b", from_="101", to_="102"),
        mo("maintMaintP", f"{fabric}/maintpol-leaves", name="leaves", version="n9000-16.0(9d)", runMode="pauseNever"),
        mo("maintMaintGrp", f"{fabric}/maintgrp-leaves", name="leaves"),
        mo("maintRsMgrpp", f"{fabric}/maintgrp-leaves/rsmgrpp", tDn=f"{fabric}/maintpol-leaves"),
        mo("fabricPodS", f"{fabric}/podprof-default/pods-default-typ-ALL", name="default", type="ALL"),
        mo(
            "fabricRsPodPGrp",
            f"{fabric}/podprof-default/pods-default-typ-ALL/rspodPGrp",
            tDn=f"{fabric}/funcprof/podpgrp-all",
        ),
        mo("fabricRsTimePol", f"{fabric}/funcprof/podpgrp-all/rsTimePol", tDn=f"{fabric}/time-default"),
    ]
