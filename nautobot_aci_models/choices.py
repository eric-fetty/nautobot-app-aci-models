"""Enumerations and ChoiceSet definitions for nautobot_aci_models."""

from nautobot.apps.choices import ChoiceSet


class AuthorityChoices(ChoiceSet):
    """Authority / control plane ownership choices for intent records."""

    LOCAL = "local"
    DISCOVERED = "discovered"
    ORCHESTRATED = "orchestrated"
    SYSTEM = "system"

    CHOICES = (
        (LOCAL, "Local"),
        (DISCOVERED, "Discovered"),
        (ORCHESTRATED, "Orchestrated"),
        (SYSTEM, "System"),
    )


class ClusterKindChoices(ChoiceSet):
    """APIC cluster form factor classifications."""

    PHYSICAL = "physical"
    VIRTUAL = "virtual"
    MINI = "mini"
    LAB = "lab"
    UNKNOWN = "unknown"

    CHOICES = (
        (PHYSICAL, "Physical"),
        (VIRTUAL, "Virtual"),
        (MINI, "Mini ACI"),
        (LAB, "Simulator / Lab"),
        (UNKNOWN, "Unknown"),
    )


class DeploymentKindChoices(ChoiceSet):
    """Fabric deployment architecture classifications."""

    STANDARD = "standard"
    STRETCHED = "stretched"
    LEGACY = "legacy"

    CHOICES = (
        (STANDARD, "Standard"),
        (STRETCHED, "Stretched Single Fabric"),
        (LEGACY, "Legacy"),
    )


class PodKindChoices(ChoiceSet):
    """Pod type choices."""

    PHYSICAL = "physical"
    LEGACY_VIRTUAL = "legacy_virtual"

    CHOICES = (
        (PHYSICAL, "Physical"),
        (LEGACY_VIRTUAL, "Legacy Virtual Pod"),
    )


class MeshChoices(ChoiceSet):
    """Spine/leaf mesh topology choices."""

    FULL = "full"
    PARTIAL = "partial"

    CHOICES = (
        (FULL, "Full Mesh"),
        (PARTIAL, "Partial Mesh"),
    )


class ControllerRoleChoices(ChoiceSet):
    """Controller member HA role choices."""

    ACTIVE = "active"
    STANDBY = "standby"

    CHOICES = (
        (ACTIVE, "Active"),
        (STANDBY, "Standby"),
    )


class FormFactorChoices(ChoiceSet):
    """Physical vs virtual form factor choices."""

    PHYSICAL = "physical"
    VIRTUAL = "virtual"

    CHOICES = (
        (PHYSICAL, "Physical"),
        (VIRTUAL, "Virtual"),
    )


class NodeRoleChoices(ChoiceSet):
    """ACI fabric switch node role choices."""

    LEAF = "leaf"
    SPINE = "spine"

    CHOICES = (
        (LEAF, "Leaf"),
        (SPINE, "Spine"),
    )


class NodeFunctionChoices(ChoiceSet):
    """Functional capabilities assigned to a fabric switch node."""

    BORDER = "border"
    SERVICE = "service"
    REMOTE = "remote"
    ROUTE_REFLECTOR = "route_reflector"
    EXTERNAL_RR = "external_rr"
    EVPN_SPEAKER = "evpn_speaker"
    BGW = "bgw"

    CHOICES = (
        (BORDER, "Border Leaf"),
        (SERVICE, "Service Leaf"),
        (REMOTE, "Remote Leaf"),
        (ROUTE_REFLECTOR, "Route Reflector"),
        (EXTERNAL_RR, "External Route Reflector"),
        (EVPN_SPEAKER, "EVPN Speaker"),
        (BGW, "EVPN Border Gateway"),
    )


class LinkRoleChoices(ChoiceSet):
    """Logical inter-switch link roles."""

    FABRIC = "fabric"
    TIER = "tier"
    REMOTE = "remote"
    BACK_TO_BACK = "back_to_back"

    CHOICES = (
        (FABRIC, "Fabric"),
        (TIER, "Tier-2 Uplink"),
        (REMOTE, "Remote Leaf"),
        (BACK_TO_BACK, "Back-to-Back Spine"),
    )


class ProtectionModeChoices(ChoiceSet):
    """vPC protection group creation mode."""

    EXPLICIT = "explicit"
    AUTOMATIC = "automatic"

    CHOICES = (
        (EXPLICIT, "Explicit"),
        (AUTOMATIC, "Automatic"),
    )


class PathKindChoices(ChoiceSet):
    """Access path endpoint kinds."""

    PORT = "port"
    PC = "pc"
    VPC = "vpc"
    FEX = "fex"

    CHOICES = (
        (PORT, "Physical Port"),
        (PC, "Port-Channel (PC)"),
        (VPC, "Virtual Port-Channel (vPC)"),
        (FEX, "FEX Port"),
    )


class AllocationModeChoices(ChoiceSet):
    """VLAN pool allocation modes."""

    STATIC = "static"
    DYNAMIC = "dynamic"

    CHOICES = (
        (STATIC, "Static"),
        (DYNAMIC, "Dynamic"),
    )


class BlockAllocationChoices(ChoiceSet):
    """VLAN block allocation mode overrides."""

    INHERIT = "inherit"
    STATIC = "static"
    DYNAMIC = "dynamic"

    CHOICES = (
        (INHERIT, "Inherit"),
        (STATIC, "Static"),
        (DYNAMIC, "Dynamic"),
    )


class BlockRoleChoices(ChoiceSet):
    """VLAN block role choices."""

    EXTERNAL = "external"
    INTERNAL = "internal"

    CHOICES = (
        (EXTERNAL, "External"),
        (INTERNAL, "Internal"),
    )


class DomainKindChoices(ChoiceSet):
    """ACI domain kinds."""

    PHYSICAL = "physical"
    VMM = "vmm"
    L2_EXTERNAL = "l2_external"
    L3_EXTERNAL = "l3_external"
    FC = "fc"

    CHOICES = (
        (PHYSICAL, "Physical"),
        (VMM, "VMM"),
        (L2_EXTERNAL, "L2 External"),
        (L3_EXTERNAL, "L3 External"),
        (FC, "Fibre Channel (FC)"),
    )


class VmmProviderChoices(ChoiceSet):
    """VMM domain provider choices."""

    VMWARE = "vmware"
    OPENSHIFT = "openshift"
    KUBERNETES = "kubernetes"
    OPENSTACK = "openstack"
    MICROSOFT = "microsoft"
    REDHAT = "redhat"
    OTHER = "other"

    CHOICES = (
        (VMWARE, "VMware vCenter"),
        (OPENSHIFT, "OpenShift"),
        (KUBERNETES, "Kubernetes"),
        (OPENSTACK, "OpenStack"),
        (MICROSOFT, "Microsoft SCVMM"),
        (REDHAT, "Red Hat"),
        (OTHER, "Other"),
    )


class EncapTypeChoices(ChoiceSet):
    """Domain encapsulation type choices."""

    VLAN = "vlan"
    VXLAN = "vxlan"
    VSAN = "vsan"

    CHOICES = (
        (VLAN, "VLAN"),
        (VXLAN, "VXLAN"),
        (VSAN, "VSAN"),
    )


class InterfacePolicyKindChoices(ChoiceSet):
    """Discriminated interface policy kinds."""

    LINK = "link"
    CDP = "cdp"
    LLDP = "lldp"
    LACP = "lacp"
    STP = "stp"
    MCP = "mcp"
    L2 = "l2"
    STORM_CONTROL = "storm_control"

    CHOICES = (
        (LINK, "Link Level"),
        (CDP, "CDP"),
        (LLDP, "LLDP"),
        (LACP, "LACP"),
        (STP, "STP"),
        (MCP, "MCP"),
        (L2, "L2 Interface"),
        (STORM_CONTROL, "Storm Control"),
    )


class VlanScopeChoices(ChoiceSet):
    """L2 interface policy VLAN scope choices."""

    PORT_GLOBAL = "portGlobal"
    PORT_LOCAL = "portLocal"

    CHOICES = (
        (PORT_GLOBAL, "Global (portGlobal)"),
        (PORT_LOCAL, "Port Local (portLocal)"),
    )


class PolicyGroupKindChoices(ChoiceSet):
    """Interface policy group kinds."""

    ACCESS = "access"
    PC = "pc"
    VPC = "vpc"
    BREAKOUT = "breakout"
    SPINE = "spine"

    CHOICES = (
        (ACCESS, "Access Port"),
        (PC, "Port-Channel (PC)"),
        (VPC, "vPC"),
        (BREAKOUT, "Breakout"),
        (SPINE, "Spine Port"),
    )


class DirectPortSourceChoices(ChoiceSet):
    """Origin of direct port configuration."""

    EXPLICIT = "explicit"
    GENERATED = "generated"

    CHOICES = (
        (EXPLICIT, "Explicit"),
        (GENERATED, "Generated"),
    )


class TenantKindChoices(ChoiceSet):
    """ACI tenant classification."""

    USER = "user"
    COMMON = "common"
    INFRA = "infra"
    MGMT = "mgmt"

    CHOICES = (
        (USER, "User"),
        (COMMON, "Common"),
        (INFRA, "Infra"),
        (MGMT, "Mgmt"),
    )


class EnforcementChoices(ChoiceSet):
    """VRF / Context policy enforcement preference."""

    ENFORCED = "enforced"
    UNENFORCED = "unenforced"

    CHOICES = (
        (ENFORCED, "Enforced"),
        (UNENFORCED, "Unenforced"),
    )


class EnforcementDirectionChoices(ChoiceSet):
    """VRF / Context policy enforcement direction."""

    INGRESS = "ingress"
    EGRESS = "egress"

    CHOICES = (
        (INGRESS, "Ingress"),
        (EGRESS, "Egress"),
    )


class UnknownUnicastChoices(ChoiceSet):
    """Bridge Domain L2 unknown unicast handling."""

    PROXY = "proxy"
    FLOOD = "flood"

    CHOICES = (
        (PROXY, "Hardware Proxy"),
        (FLOOD, "Flood"),
    )


class FloodModeChoices(ChoiceSet):
    """Bridge Domain L2 multicast / multi-destination flood mode."""

    BD_FLOOD = "bd_flood"
    ENCAP_FLOOD = "encap_flood"
    OPT_FLOOD = "opt_flood"
    DROP = "drop"

    CHOICES = (
        (BD_FLOOD, "Flood in BD"),
        (ENCAP_FLOOD, "Flood in Encapsulation"),
        (OPT_FLOOD, "Optimized Flood"),
        (DROP, "Drop"),
    )


class EpgTypeChoices(ChoiceSet):
    """EPG classification."""

    STANDARD = "standard"
    MICRO = "micro"

    CHOICES = (
        (STANDARD, "Standard"),
        (MICRO, "Micro-EPG"),
    )


class ImmediacyChoices(ChoiceSet):
    """Deployment immediacy choices."""

    IMMEDIATE = "immediate"
    LAZY = "lazy"

    CHOICES = (
        (IMMEDIATE, "Immediate"),
        (LAZY, "On Demand (Lazy)"),
    )


class ResolutionImmediacyChoices(ChoiceSet):
    """Domain resolution immediacy choices."""

    PRE_PROVISION = "pre_provision"
    IMMEDIATE = "immediate"
    LAZY = "lazy"

    CHOICES = (
        (PRE_PROVISION, "Pre-Provision"),
        (IMMEDIATE, "Immediate"),
        (LAZY, "On Demand (Lazy)"),
    )


class BindingModeChoices(ChoiceSet):
    """Static path / AAEP VLAN encapsulation mode."""

    REGULAR = "regular"
    NATIVE = "native"
    UNTAGGED = "untagged"

    CHOICES = (
        (REGULAR, "Trunk (Regular)"),
        (NATIVE, "802.1P (Native)"),
        (UNTAGGED, "Access (Untagged)"),
    )


class ContractKindChoices(ChoiceSet):
    """ACI contract kinds."""

    STANDARD = "standard"
    TABOO = "taboo"
    OOB = "oob"

    CHOICES = (
        (STANDARD, "Standard"),
        (TABOO, "Taboo"),
        (OOB, "Out-of-Band (OOB)"),
    )


class ContractScopeChoices(ChoiceSet):
    """ACI contract visibility scope."""

    APPLICATION = "application"
    CONTEXT = "context"
    TENANT = "tenant"
    GLOBAL = "global"

    CHOICES = (
        (APPLICATION, "Application Profile"),
        (CONTEXT, "VRF (Context)"),
        (TENANT, "Tenant"),
        (GLOBAL, "Global"),
    )


class SubjectDirectionChoices(ChoiceSet):
    """Contract subject filter direction mode."""

    BOTH = "both"
    DIRECTIONAL = "directional"

    CHOICES = (
        (BOTH, "Both Directions"),
        (DIRECTIONAL, "Directional (In / Out)"),
    )


class FilterDirectionChoices(ChoiceSet):
    """Subject-to-filter direction choices."""

    BOTH = "both"
    IN = "in"
    OUT = "out"

    CHOICES = (
        (BOTH, "Both"),
        (IN, "Consumer-to-Provider (In)"),
        (OUT, "Provider-to-Consumer (Out)"),
    )


class FilterActionChoices(ChoiceSet):
    """Subject filter action choices."""

    PERMIT = "permit"
    DENY = "deny"

    CHOICES = (
        (PERMIT, "Permit"),
        (DENY, "Deny"),
    )


class ContractRoleChoices(ChoiceSet):
    """Directional contract binding role choices."""

    PROVIDE = "provide"
    CONSUME = "consume"
    CONSUME_INTERFACE = "consume_interface"
    PROTECT = "protect"
    INTRA = "intra"

    CHOICES = (
        (PROVIDE, "Provide"),
        (CONSUME, "Consume"),
        (CONSUME_INTERFACE, "Consume Interface"),
        (PROTECT, "Protect (Taboo)"),
        (INTRA, "Intra-EPG"),
    )


class WorkloadOriginChoices(ChoiceSet):
    """Workload binding origin choices."""

    STATIC = "static"
    DYNAMIC = "dynamic"

    CHOICES = (
        (STATIC, "Static"),
        (DYNAMIC, "Dynamic"),
    )


class ContainerOrchestratorChoices(ChoiceSet):
    """Container platform orchestrator choices."""

    KUBERNETES = "kubernetes"
    OPENSHIFT = "openshift"

    CHOICES = (
        (KUBERNETES, "Kubernetes"),
        (OPENSHIFT, "OpenShift"),
    )


class ContainerKindChoices(ChoiceSet):
    """Container mapping resource kind choices."""

    CLUSTER = "cluster"
    NAMESPACE = "namespace"
    DEPLOYMENT = "deployment"
    NETWORK_ATTACHMENT = "network_attachment"

    CHOICES = (
        (CLUSTER, "Cluster"),
        (NAMESPACE, "Namespace"),
        (DEPLOYMENT, "Deployment"),
        (NETWORK_ATTACHMENT, "Network Attachment"),
    )


class MicroMatchChoices(ChoiceSet):
    """Micro-EPG criterion group match mode."""

    ALL = "all"
    ANY = "any"

    CHOICES = (
        (ALL, "Match All"),
        (ANY, "Match Any"),
    )


class EsgSelectorKindChoices(ChoiceSet):
    """Endpoint Security Group (ESG) selector kinds."""

    EPG = "epg"
    IP_PREFIX = "ip_prefix"
    TAG = "tag"
    EXTERNAL_EPG = "external_epg"
    EXTERNAL_PREFIX = "external_prefix"

    CHOICES = (
        (EPG, "EPG"),
        (IP_PREFIX, "IP Prefix"),
        (TAG, "Tag"),
        (EXTERNAL_EPG, "External EPG"),
        (EXTERNAL_PREFIX, "External Prefix"),
    )


class L3OutPurposeChoices(ChoiceSet):
    """L3Out functional purpose choices."""

    TENANT = "tenant"
    IPN = "ipn"
    REMOTE = "remote"
    ISN = "isn"
    B2B = "b2b"
    GOLF = "golf"

    CHOICES = (
        (TENANT, "Tenant"),
        (IPN, "Inter-Pod Network (IPN)"),
        (REMOTE, "Remote Leaf"),
        (ISN, "Inter-Site Network (ISN)"),
        (B2B, "Back-to-Back Multi-Pod"),
        (GOLF, "GOLF"),
    )


class RoutedAttachmentTypeChoices(ChoiceSet):
    """L3Out logical interface attachment types."""

    ROUTED_PORT = "routed_port"
    SUBINTERFACE = "subinterface"
    SVI = "svi"
    FLOATING_SVI = "floating_svi"

    CHOICES = (
        (ROUTED_PORT, "Routed Port"),
        (SUBINTERFACE, "Routed Subinterface"),
        (SVI, "External SVI"),
        (FLOATING_SVI, "Floating SVI"),
    )


class AddressSideChoices(ChoiceSet):
    """Routed interface address side choices."""

    SINGLE = "single"
    A = "A"
    B = "B"
    VIRTUAL = "virtual"

    CHOICES = (
        (SINGLE, "Single"),
        (A, "vPC Side A"),
        (B, "vPC Side B"),
        (VIRTUAL, "Virtual / Floating"),
    )


class AddressKindChoices(ChoiceSet):
    """Routed interface IP address kind choices."""

    PRIMARY = "primary"
    SECONDARY = "secondary"
    LINK_LOCAL = "link_local"

    CHOICES = (
        (PRIMARY, "Primary"),
        (SECONDARY, "Secondary"),
        (LINK_LOCAL, "Link-Local"),
    )


class NextHopTypeChoices(ChoiceSet):
    """Static route next-hop types."""

    PREFIX = "prefix"
    DISCARD = "discard"

    CHOICES = (
        (PREFIX, "Next-Hop IP"),
        (DISCARD, "Discard (Null)"),
    )


class RouteMatchModeChoices(ChoiceSet):
    """Route-control profile match mode."""

    ALL = "all"
    ANY = "any"

    CHOICES = (
        (ALL, "Match All"),
        (ANY, "Match Any"),
    )


class RouteDirectionChoices(ChoiceSet):
    """Route-control profile assignment direction."""

    IMPORT = "import"
    EXPORT = "export"

    CHOICES = (
        (IMPORT, "Import"),
        (EXPORT, "Export"),
    )


class AddressFamilyChoices(ChoiceSet):
    """IP address family choices."""

    IPV4 = "ipv4"
    IPV6 = "ipv6"

    CHOICES = (
        (IPV4, "IPv4"),
        (IPV6, "IPv6"),
    )


class MulticastModeChoices(ChoiceSet):
    """Tenant multicast mode choices."""

    ASM = "asm"
    SSM = "ssm"
    BOTH = "both"

    CHOICES = (
        (ASM, "ASM"),
        (SSM, "SSM"),
        (BOTH, "ASM + SSM"),
    )


class RemoteForwardingChoices(ChoiceSet):
    """Remote leaf forwarding mode choices."""

    DIRECT = "direct"
    PROXY = "proxy"

    CHOICES = (
        (DIRECT, "Direct"),
        (PROXY, "Proxy"),
    )


class TepPoolKindChoices(ChoiceSet):
    """TEP pool classification choices."""

    INTERNAL = "internal"
    EXTERNAL_ROUTABLE = "external_routable"
    REMOTE = "remote"
    SITE_MULTICAST = "site_multicast"

    CHOICES = (
        (INTERNAL, "Internal Pod TEP"),
        (EXTERNAL_ROUTABLE, "External Routable TEP"),
        (REMOTE, "Remote Leaf TEP"),
        (SITE_MULTICAST, "Site Multicast Pool"),
    )


class TepAddressKindChoices(ChoiceSet):
    """TEP address classification choices."""

    POD_UNICAST = "pod_unicast"
    SITE_MULTICAST = "site_multicast"
    EVPN_ROUTER_ID = "evpn_router_id"
    REMOTE_TEP = "remote_tep"

    CHOICES = (
        (POD_UNICAST, "Per-Pod Unicast TEP"),
        (SITE_MULTICAST, "Site Multicast TEP"),
        (EVPN_ROUTER_ID, "EVPN Router ID"),
        (REMOTE_TEP, "Remote TEP"),
    )


class TransportKindChoices(ChoiceSet):
    """Inter-pod / inter-site transport network kinds."""

    IPN = "ipn"
    BACK_TO_BACK = "back_to_back"
    REMOTE = "remote"
    ISN = "isn"

    CHOICES = (
        (IPN, "Inter-Pod Network (IPN)"),
        (BACK_TO_BACK, "Back-to-Back Spine"),
        (REMOTE, "Remote Leaf Transport"),
        (ISN, "Inter-Site Network (ISN)"),
    )


class OrchestratorKindChoices(ChoiceSet):
    """Multi-site orchestrator product choices."""

    NDO = "ndo"
    ND = "nd"

    CHOICES = (
        (NDO, "Nexus Dashboard Orchestrator (NDO)"),
        (ND, "Unified Nexus Dashboard (ND)"),
    )


class SiteKindChoices(ChoiceSet):
    """Orchestrator site kind choices."""

    ACI = "aci"
    CLOUD = "cloud"
    EXTERNAL = "external"

    CHOICES = (
        (ACI, "ACI Fabric"),
        (CLOUD, "Cloud Site"),
        (EXTERNAL, "External Domain"),
    )


class SiteRoutingChoices(ChoiceSet):
    """Inter-site routing protocol choices."""

    EVPN = "evpn"
    IPV4 = "ipv4"
    NONE = "none"

    CHOICES = (
        (EVPN, "BGP EVPN"),
        (IPV4, "IPv4"),
        (NONE, "None"),
    )


class TemplateFamilyChoices(ChoiceSet):
    """Orchestrator template family choices."""

    APPLICATION = "application"
    TENANT_POLICY = "tenant_policy"
    FABRIC_POLICY = "fabric_policy"
    FABRIC_RESOURCE = "fabric_resource"
    MONITORING = "monitoring"

    CHOICES = (
        (APPLICATION, "Application"),
        (TENANT_POLICY, "Tenant Policy"),
        (FABRIC_POLICY, "Fabric Policy"),
        (FABRIC_RESOURCE, "Fabric Resource"),
        (MONITORING, "Monitoring"),
    )


class TemplateModeChoices(ChoiceSet):
    """Orchestrator template distribution modes."""

    MULTI_FABRIC = "multi_fabric"
    AUTONOMOUS = "autonomous"
    LOCAL = "local"

    CHOICES = (
        (MULTI_FABRIC, "Multi-Fabric (Stretched)"),
        (AUTONOMOUS, "Autonomous"),
        (LOCAL, "Site-Local"),
    )


class PlacementStatusChoices(ChoiceSet):
    """Observed template placement deployment status."""

    PLANNED = "planned"
    VERIFIED = "verified"
    DRIFTED = "drifted"
    FAILED = "failed"
    UNKNOWN = "unknown"

    CHOICES = (
        (PLANNED, "Planned"),
        (VERIFIED, "Verified"),
        (DRIFTED, "Drifted"),
        (FAILED, "Failed"),
        (UNKNOWN, "Unknown"),
    )


class RealizationRoleChoices(ChoiceSet):
    """Site realization ownership role choices."""

    OWNED = "owned"
    SHADOW = "shadow"
    REFERENCE = "reference"

    CHOICES = (
        (OWNED, "Owned"),
        (SHADOW, "Shadow"),
        (REFERENCE, "Reference"),
    )


class CloudProviderChoices(ChoiceSet):
    """Cloud site provider choices."""

    AWS = "aws"
    AZURE = "azure"
    GCP = "gcp"
    OTHER = "other"

    CHOICES = (
        (AWS, "AWS"),
        (AZURE, "Azure"),
        (GCP, "GCP"),
        (OTHER, "Other"),
    )


class ExternalDomainKindChoices(ChoiceSet):
    """External network handoff domain kinds."""

    VXLAN_EVPN = "vxlan_evpn"
    GOLF = "golf"
    SDA = "sda"
    SR_MPLS = "sr_mpls"
    LEGACY_DCI = "legacy_dci"
    OTHER = "other"

    CHOICES = (
        (VXLAN_EVPN, "VXLAN EVPN Border Gateway"),
        (GOLF, "GOLF"),
        (SDA, "SD-Access"),
        (SR_MPLS, "SR-MPLS"),
        (LEGACY_DCI, "Legacy DCI"),
        (OTHER, "Other"),
    )


class ServiceFunctionChoices(ChoiceSet):
    """L4-L7 service appliance function choices."""

    FIREWALL = "firewall"
    ADC = "adc"
    OTHER = "other"

    CHOICES = (
        (FIREWALL, "Firewall"),
        (ADC, "Load Balancer / ADC"),
        (OTHER, "Other"),
    )


class ServiceManagementModeChoices(ChoiceSet):
    """L4-L7 service cluster management mode."""

    UNMANAGED = "unmanaged"
    MANAGED = "managed"

    CHOICES = (
        (UNMANAGED, "Unmanaged"),
        (MANAGED, "Managed"),
    )


class GraphNodeModeChoices(ChoiceSet):
    """L4-L7 service graph node insertion mode."""

    GO_TO = "go_to"
    GO_THROUGH = "go_through"
    REDIRECT = "redirect"
    COPY = "copy"

    CHOICES = (
        (GO_TO, "Go-To (Routed)"),
        (GO_THROUGH, "Go-Through (Transparent)"),
        (REDIRECT, "Policy-Based Redirect (PBR)"),
        (COPY, "Copy"),
    )


class ConnectorSideChoices(ChoiceSet):
    """Service graph / connector side choices."""

    CONSUMER = "consumer"
    PROVIDER = "provider"
    BOTH = "both"

    CHOICES = (
        (CONSUMER, "Consumer"),
        (PROVIDER, "Provider"),
        (BOTH, "Both"),
    )


class StorageModeChoices(ChoiceSet):
    """Storage attachment protocol mode choices."""

    FC = "fc"
    FCOE = "fcoe"

    CHOICES = (
        (FC, "Fibre Channel (FC)"),
        (FCOE, "FCoE"),
    )


class StoragePortRoleChoices(ChoiceSet):
    """Storage port role choices."""

    F_PORT = "f"
    NP_PORT = "np"

    CHOICES = (
        (F_PORT, "F-Port"),
        (NP_PORT, "NP-Port"),
    )


class ManagementKindChoices(ChoiceSet):
    """Management EPG / address kind choices."""

    INBAND = "inband"
    OOB = "oob"

    CHOICES = (
        (INBAND, "In-Band"),
        (OOB, "Out-of-Band (OOB)"),
    )


class FabricPolicyKindChoices(ChoiceSet):
    """Fabric operational policy kinds."""

    DNS = "dns"
    NTP = "ntp"
    SYSLOG = "syslog"
    MONITORING = "monitoring"
    MAINTENANCE = "maintenance"
    FIRMWARE = "firmware"

    CHOICES = (
        (DNS, "DNS"),
        (NTP, "NTP"),
        (SYSLOG, "Syslog"),
        (MONITORING, "Monitoring"),
        (MAINTENANCE, "Maintenance Window"),
        (FIRMWARE, "Firmware Group"),
    )


class AdapterProfileChoices(ChoiceSet):
    """Registered controller adapter profiles."""

    APIC_6_0 = "apic-6.0"
    APIC_6_1 = "apic-6.1"
    APIC_6_2 = "apic-6.2"
    NDO_4_4 = "ndo-4.4"
    ND_4_2 = "nd-4.2.1"

    APIC_PROFILES = (APIC_6_0, APIC_6_1, APIC_6_2)

    CHOICES = (
        (APIC_6_0, "Cisco APIC 6.0(x)"),
        (APIC_6_1, "Cisco APIC 6.1(x)"),
        (APIC_6_2, "Cisco APIC 6.2(x)"),
        (NDO_4_4, "Cisco NDO 4.4(x)"),
        (ND_4_2, "Cisco Unified ND 4.2.1"),
    )


class SyncRunStatusChoices(ChoiceSet):
    """Read-only collection run lifecycle statuses."""

    QUEUED = "queued"
    COLLECTING = "collecting"
    VALIDATING = "validating"
    COMPLETE = "complete"
    PARTIAL = "partial"
    FAILED = "failed"
    CANCELLED = "cancelled"

    CHOICES = (
        (QUEUED, "Queued"),
        (COLLECTING, "Collecting"),
        (VALIDATING, "Validating"),
        (COMPLETE, "Complete"),
        (PARTIAL, "Partial"),
        (FAILED, "Failed"),
        (CANCELLED, "Cancelled"),
    )


class FindingSeverityChoices(ChoiceSet):
    """Validation and drift finding severity levels."""

    ERROR = "error"
    BLOCKING = "blocking"
    WARNING = "warning"
    ADVISORY = "advisory"
    INFO = "info"

    CHOICES = (
        (ERROR, "Error"),
        (BLOCKING, "Blocking"),
        (WARNING, "Warning"),
        (ADVISORY, "Advisory"),
        (INFO, "Info"),
    )


class SchedulePresetChoices(ChoiceSet):
    """Source collection schedule preset choices."""

    DISABLED = "disabled"
    HOURLY = "hourly"
    DAILY = "daily"
    WEEKLY = "weekly"

    CHOICES = (
        (DISABLED, "Disabled"),
        (HOURLY, "Hourly"),
        (DAILY, "Daily"),
        (WEEKLY, "Weekly"),
    )


class DriftStatusChoices(ChoiceSet):
    """Normalized comparison outcome between intent and observation."""

    IN_SYNC = "in_sync"
    MISSING_REMOTE = "missing_remote"
    UNTRACKED_REMOTE = "untracked_remote"
    CHANGED = "changed"
    CONFLICT = "conflict"
    UNKNOWN = "unknown"
    UNVERIFIED = "unverified"

    CHOICES = (
        (IN_SYNC, "In Sync"),
        (MISSING_REMOTE, "Missing on Controller"),
        (UNTRACKED_REMOTE, "Untracked on Controller"),
        (CHANGED, "Changed"),
        (CONFLICT, "Conflict"),
        (UNKNOWN, "Unknown"),
        (UNVERIFIED, "Unverified"),
    )


class ChangeStatusChoices(ChoiceSet):
    """Life of a change, from draft to deployed."""

    DRAFT = "draft"
    DESIGN_SAVED = "design_saved"
    AWAITING_APPROVAL = "awaiting_approval"
    SCHEDULED = "scheduled"
    DEPLOYING = "deploying"
    DEPLOYED = "deployed"
    PARTLY_DEPLOYED = "partly_deployed"
    FAILED = "failed"
    UNKNOWN = "unknown"
    DENIED = "denied"
    CANCELED = "canceled"
    UNDONE = "undone"

    CHOICES = (
        (DRAFT, "Draft"),
        (DESIGN_SAVED, "Saved In Nautobot Only"),
        (AWAITING_APPROVAL, "Awaiting Approval"),
        (SCHEDULED, "Scheduled"),
        (DEPLOYING, "Deploying"),
        (DEPLOYED, "Deployed"),
        (PARTLY_DEPLOYED, "Partly Deployed"),
        (FAILED, "Failed"),
        (UNKNOWN, "Outcome Unknown"),
        (DENIED, "Denied"),
        (CANCELED, "Canceled"),
        (UNDONE, "Undone"),
    )


class EventActionChoices(ChoiceSet):
    """What happened to an object on the fabric."""

    CREATED = "created"
    MODIFIED = "modified"
    DELETED = "deleted"

    CHOICES = (
        (CREATED, "Added"),
        (MODIFIED, "Changed"),
        (DELETED, "Removed"),
    )


class EventOriginChoices(ChoiceSet):
    """Where the app learned about a fabric event."""

    AUDIT_LOG = "audit_log"
    SNAPSHOT = "snapshot"

    CHOICES = (
        (AUDIT_LOG, "APIC Audit Log"),
        (SNAPSHOT, "Comparing Snapshots"),
    )


class RootKindChoices(ChoiceSet):
    """Document / source root kinds."""

    FABRIC = "Fabric"
    ORCHESTRATOR = "Orchestrator"

    CHOICES = (
        (FABRIC, "Fabric"),
        (ORCHESTRATOR, "Orchestrator"),
    )


class CoreInventoryModeChoices(ChoiceSet):
    """What discovery may do with Nautobot's own devices, interfaces and addresses."""

    OFF = "off"
    LINK = "link"
    FILL = "fill"

    CHOICES = (
        (OFF, "Off"),
        (LINK, "Link existing objects"),
        (FILL, "Link, create and fill in blanks"),
    )
