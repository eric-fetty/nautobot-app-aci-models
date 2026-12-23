"""Evidence-scoped vendor capability profiles and release gating (zero ORM imports)."""

from __future__ import annotations

import re
from dataclasses import dataclass

from nautobot_aci_models.intent.codes import FindingCode, FindingItem, FindingSeverity

_APIC_RELEASE_RE = re.compile(r"^(?P<major>\d+)\.(?P<minor>\d+)\((?P<maint>\d+)[a-z]?\)$")


@dataclass(frozen=True)
class CapabilityEntry:
    """Evidence-backed capability matrix row for a vendor feature and release profile."""

    profile_id: str
    vendor: str
    product: str
    release_family: str
    tested_versions: tuple[str, ...]
    feature: str
    hardware_scope: str
    capability_level: str  # model | read | render | inventory | blocked
    evidence_url: str
    fixture_ids: tuple[str, ...]
    limitations: str = ""


CAPABILITY_REGISTRY: tuple[CapabilityEntry, ...] = (
    CapabilityEntry(
        profile_id="apic-6.1",
        vendor="Cisco",
        product="APIC",
        release_family="6.1(x)",
        tested_versions=("6.1(1f)", "6.1(2f)"),
        feature="tenant_networking",
        hardware_scope="EX/FX/FX2/FX3/GX/GX2 leaf and spine",
        capability_level="render",
        evidence_url="https://www.cisco.com/c/en/us/td/docs/dcn/aci/apic/6x/l2-configuration/cisco-apic-layer-2-networking-configuration-guide-61x/epgs-61x.html",
        fixture_ids=("F1", "F2", "F3"),
        limitations="Allowlisted additive tenant, VRF, BD, subnet, AP, standard EPG, domain, static path, simple TCP/UDP contract.",
    ),
    CapabilityEntry(
        profile_id="apic-6.2",
        vendor="Cisco",
        product="APIC",
        release_family="6.2(x)",
        tested_versions=("6.2(1h)",),
        feature="tenant_networking",
        hardware_scope="EX/FX/FX2/FX3/GX/GX2 leaf and spine",
        capability_level="render",
        evidence_url="https://www.cisco.com/c/en/us/td/docs/dcn/aci/apic/6x/l3-configuration/cisco-apic-layer-3-networking-configuration-guide-62x/vxlan-layer3-config-62x.html",
        fixture_ids=("F1", "F2", "F7"),
        limitations="Separate candidate from 6.1(x); requires explicit fixture parity.",
    ),
    CapabilityEntry(
        profile_id="apic-6.1",
        vendor="Cisco",
        product="APIC",
        release_family="6.1(x)",
        tested_versions=("6.1(1f)",),
        feature="port_local_vlan",
        hardware_scope="CloudScale EX/FX/GX leaves with portLocal L2 policy",
        capability_level="read",
        evidence_url="https://www.cisco.com/c/en/us/td/docs/dcn/aci/apic/6x/l2-configuration/cisco-apic-layer-2-networking-configuration-guide-61x/access-interfaces-61x.html",
        fixture_ids=("F3",),
        limitations="Requires disjoint domains and distinct VLAN pools on distinct leaf ports.",
    ),
    CapabilityEntry(
        profile_id="apic-6.1",
        vendor="Cisco",
        product="APIC",
        release_family="6.1(x)",
        tested_versions=("6.1(1f)",),
        feature="multipod_back_to_back",
        hardware_scope="2 pods only, direct spine links, OSPF underlay; introduced APIC 5.2(3)",
        capability_level="read",
        evidence_url="https://www.cisco.com/c/en/us/td/docs/dcn/aci/apic/6x/l3-configuration/cisco-apic-layer-3-networking-configuration-guide-61x/multipod-layer3-config-61x.html",
        fixture_ids=("F4",),
        limitations="Strictly limited to 2 pods and OSPF; does not assume simultaneous Remote Leaf support.",
    ),
    CapabilityEntry(
        profile_id="apic-6.1",
        vendor="Cisco",
        product="APIC",
        release_family="6.1(x)",
        tested_versions=("6.1(1f)",),
        feature="remote_leaf",
        hardware_scope="Supported Remote Leaf hardware paired with parent pod",
        capability_level="read",
        evidence_url="https://www.cisco.com/c/en/us/td/docs/dcn/aci/apic/6x/l3-configuration/cisco-apic-layer-3-networking-configuration-guide-61x/remote-leaf-switches-layer3-config-61x.html",
        fixture_ids=("F4",),
        limitations="Hardware model eligibility must be verified per release.",
    ),
    CapabilityEntry(
        profile_id="apic-6.1",
        vendor="Cisco",
        product="APIC",
        release_family="6.1(x)",
        tested_versions=("6.1(1f)",),
        feature="esg",
        hardware_scope="CloudScale EX/FX/GX leaves",
        capability_level="read",
        evidence_url="https://www.cisco.com/c/en/us/td/docs/dcn/whitepapers/cisco-aci-esg-design-guide.pdf",
        fixture_ids=("F2",),
        limitations="Same-VRF selector scope; mixed EPG/ESG migration flagged for review.",
    ),
    CapabilityEntry(
        profile_id="apic-6.1",
        vendor="Cisco",
        product="APIC",
        release_family="6.1(x)",
        tested_versions=("6.1(1f)",),
        feature="legacy_virtual_pod",
        hardware_scope="Virtual Pod / Virtual Edge (EOL in 6.x)",
        capability_level="blocked",
        evidence_url="https://www.cisco.com/c/en/us/products/collateral/cloud-systems-management/application-policy-infrastructure-controller-apic/eol-apic-virtual-edge-pod-pb.html",
        fixture_ids=("F6",),
        limitations="Retired on 6.x targets; inventory and migration advisory only (not a ban on virtual APIC).",
    ),
    CapabilityEntry(
        profile_id="apic-6.1",
        vendor="Cisco",
        product="APIC",
        release_family="6.1(x)",
        tested_versions=("6.1(1f)",),
        feature="fcoe",
        hardware_scope="FCoE-capable leaf switches",
        capability_level="read",
        evidence_url="https://www.cisco.com/c/en/us/td/docs/dcn/aci/apic/6x/l2-configuration/cisco-apic-layer-2-networking-configuration-guide-61x/fcoe-connections-61x.html",
        fixture_ids=("F7",),
        limitations="Local to leaf; FC never traverses ACI spines; SAN switches are inventory-only.",
    ),
    CapabilityEntry(
        profile_id="ndo-4.4",
        vendor="Cisco",
        product="NDO",
        release_family="4.4(x)",
        tested_versions=("4.4(1)",),
        feature="application_templates",
        hardware_scope="Pre-associated ACI sites",
        capability_level="render",
        evidence_url="https://www.cisco.com/c/en/us/td/docs/dcn/ndo/4x/articles-441/nexus-dashboard-orchestrator-aci-templates-overview-and-operations-441.html",
        fixture_ids=("F5",),
        limitations="Allowlisted application templates and site overrides only; no ISN provisioning or ownership transfer.",
    ),
    CapabilityEntry(
        profile_id="nd-4.2.1",
        vendor="Cisco",
        product="ND",
        release_family="4.2.1",
        tested_versions=("4.2.1",),
        feature="unified_templates",
        hardware_scope="Pre-associated ACI sites under Unified Nexus Dashboard",
        capability_level="render",
        evidence_url="https://www.cisco.com/c/en/us/td/docs/dcn/nd/4x/articles-421/templates-overview-and-operations.html",
        fixture_ids=("F5",),
        limitations="Separate OpenAPI contract from NDO 4.4(x); cloud translation and external domains remain inventory-only.",
    ),
)

SUPPORTED_TENANT_L3OUT_PROTOCOL_SETS: frozenset[frozenset[str]] = frozenset(
    {
        frozenset(),
        frozenset({"static"}),
        frozenset({"bgp"}),
        frozenset({"bgp", "static"}),
        frozenset({"ospf"}),
        frozenset({"ospf", "static"}),
        frozenset({"eigrp"}),
        frozenset({"eigrp", "static"}),
        frozenset({"bgp", "ospf"}),
        frozenset({"bgp", "ospf", "static"}),
    }
)


def parse_apic_release(release: str) -> tuple[int, int, int] | None:
    """Parse an explicit Cisco APIC release string like ``6.1(1f)`` or ``5.2(3e)``.

    Never parses vendor release strings as floats or SemVer.

    Args:
        release: APIC release string.

    Returns:
        Tuple ``(major, minor, maintenance)`` or ``None`` if unrecognized.
    """
    if not isinstance(release, str):
        return None
    match = _APIC_RELEASE_RE.match(release.strip())
    if not match:
        return None
    return (int(match.group("major")), int(match.group("minor")), int(match.group("maint")))


def get_capability(profile_id: str, feature: str) -> CapabilityEntry | None:
    """Look up a registered capability entry by profile and feature.

    Args:
        profile_id: Adapter profile identifier (e.g. ``apic-6.1``).
        feature: Feature key (e.g. ``tenant_networking``).

    Returns:
        Matching ``CapabilityEntry`` or ``None`` if unverified/unknown.
    """
    for entry in CAPABILITY_REGISTRY:
        if entry.profile_id == profile_id and entry.feature == feature:
            return entry
    return None


def evaluate_release_and_form_factor(
    *,
    fabric_key: str,
    cluster_kind: str,
    deployment: str,
    raw_release: str,
    physical_members: int,
    virtual_members: int,
    has_legacy_virtual_pod: bool,
) -> list[FindingItem]:
    """Evaluate controller form-factor, release, and legacy topology gates.

    Args:
        fabric_key: Fabric slug key for diagnostics.
        cluster_kind: Cluster kind (``physical``, ``virtual``, ``mini``, ``lab``, ``unknown``).
        deployment: Deployment kind (``standard``, ``stretched``, ``legacy``).
        raw_release: Explicit APIC release string (e.g. ``6.1(1f)``).
        physical_members: Count of physical APIC members.
        virtual_members: Count of virtual APIC members.
        has_legacy_virtual_pod: Whether any pod is marked ``legacy_virtual``.

    Returns:
        List of structured findings (blocking or advisory).
    """
    findings: list[FindingItem] = []
    record_key = ["Fabric", fabric_key]
    parsed = parse_apic_release(raw_release) if raw_release else None

    if not raw_release or parsed is None:
        findings.append(
            FindingItem(
                code=FindingCode.UNSUPPORTED_PROFILE,
                severity=FindingSeverity.BLOCKING,
                record_key=record_key,
                field_name="raw_release",
                message=f"Fabric '{fabric_key}' does not declare a recognized APIC release string.",
            )
        )

    if cluster_kind in ("lab", "unknown"):
        findings.append(
            FindingItem(
                code=FindingCode.UNSUPPORTED_PROFILE,
                severity=FindingSeverity.BLOCKING,
                record_key=record_key,
                field_name="cluster_kind",
                message=f"Cluster kind '{cluster_kind}' is not verified for production rendering.",
            )
        )
    elif cluster_kind == "mini":
        if physical_members != 1 or virtual_members != 2:
            findings.append(
                FindingItem(
                    code=FindingCode.INCOMPLETE_TOPOLOGY,
                    severity=FindingSeverity.BLOCKING,
                    record_key=record_key,
                    field_name="cluster_kind",
                    message=(
                        f"Mini ACI requires 1 physical APIC and 2 virtual APIC members "
                        f"(found {physical_members} physical, {virtual_members} virtual)."
                    ),
                )
            )
    elif cluster_kind == "virtual" and physical_members > 0:
        findings.append(
            FindingItem(
                code=FindingCode.INVALID_RECORD,
                severity=FindingSeverity.BLOCKING,
                record_key=record_key,
                field_name="cluster_kind",
                message="Virtual APIC cluster cannot include physical APIC controller members.",
            )
        )
    elif cluster_kind == "physical" and virtual_members > 0:
        findings.append(
            FindingItem(
                code=FindingCode.INVALID_RECORD,
                severity=FindingSeverity.BLOCKING,
                record_key=record_key,
                field_name="cluster_kind",
                message="Physical APIC cluster cannot mix virtual APIC members (use 'mini' for Mini ACI).",
            )
        )

    if deployment == "legacy":
        findings.append(
            FindingItem(
                code=FindingCode.MIGRATION_ADVISORY,
                severity=FindingSeverity.BLOCKING,
                record_key=record_key,
                field_name="deployment",
                message="Legacy dual-fabric DCI or retired topology is inventory-only and cannot be rendered.",
            )
        )

    if has_legacy_virtual_pod and parsed is not None and parsed[0] >= 6:
        findings.append(
            FindingItem(
                code=FindingCode.MIGRATION_ADVISORY,
                severity=FindingSeverity.BLOCKING,
                record_key=record_key,
                field_name="pods",
                message="Legacy Virtual Pod / Virtual Edge is EOL on APIC 6.x targets; migration required.",
            )
        )

    return findings


def evaluate_back_to_back_multipod(
    *,
    fabric_key: str,
    raw_release: str,
    pod_count: int,
    routing_protocol: str,
    has_remote_leaf: bool,
) -> list[FindingItem]:
    """Validate APIC 5.2(3)+ back-to-back Multi-Pod constraints.

    Args:
        fabric_key: Fabric slug key.
        raw_release: APIC release string.
        pod_count: Number of pods in the fabric.
        routing_protocol: Configured transport routing protocol.
        has_remote_leaf: Whether remote leaf nodes exist in the fabric.

    Returns:
        List of findings.
    """
    findings: list[FindingItem] = []
    record_key = ["Fabric", fabric_key]
    parsed = parse_apic_release(raw_release) if raw_release else None
    if parsed is None or parsed < (5, 2, 3):
        findings.append(
            FindingItem(
                code=FindingCode.UNSUPPORTED_PROFILE,
                severity=FindingSeverity.BLOCKING,
                record_key=record_key,
                field_name="raw_release",
                message="Back-to-back Multi-Pod requires APIC 5.2(3) or newer.",
            )
        )
    if pod_count != 2:
        findings.append(
            FindingItem(
                code=FindingCode.INVALID_RECORD,
                severity=FindingSeverity.BLOCKING,
                record_key=record_key,
                field_name="pods",
                message=f"Back-to-back Multi-Pod supports exactly 2 pods (found {pod_count}).",
            )
        )
    if routing_protocol.lower() != "ospf":
        findings.append(
            FindingItem(
                code=FindingCode.INVALID_RECORD,
                severity=FindingSeverity.BLOCKING,
                record_key=record_key,
                field_name="routing_protocol",
                message="Back-to-back Multi-Pod requires OSPF routing on the infrastructure L3Out.",
            )
        )
    if has_remote_leaf:
        findings.append(
            FindingItem(
                code=FindingCode.UNVERIFIED_FEATURE,
                severity=FindingSeverity.BLOCKING,
                record_key=record_key,
                field_name="remote_leaf",
                message="Simultaneous Remote Leaf and back-to-back Multi-Pod is unverified and blocked for rendering.",
            )
        )
    return findings
