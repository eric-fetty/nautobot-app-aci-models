"""Finding codes, severity levels, and structured diagnostics (zero ORM imports)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


class FindingSeverity:
    """Normalized severity levels matching ``FindingSeverityChoices``."""

    ERROR = "error"
    BLOCKING = "blocking"
    WARNING = "warning"
    ADVISORY = "advisory"
    INFO = "info"

    ALL = (ERROR, BLOCKING, WARNING, ADVISORY, INFO)
    BLOCKING_LEVELS = frozenset({ERROR, BLOCKING})


class FindingCode:
    """Stable machine-readable diagnostic codes for validation and drift."""

    CORE_MISMATCH = "CORE_MISMATCH"
    NO_DOMAIN_PATH = "NO_DOMAIN_PATH"
    AMBIGUOUS_DOMAIN = "AMBIGUOUS_DOMAIN"
    VLAN_CONFLICT = "VLAN_CONFLICT"
    PORT_CONFLICT = "PORT_CONFLICT"
    CROSS_SCOPE = "CROSS_SCOPE"
    INVALID_PATH = "INVALID_PATH"
    INVALID_RECORD = "INVALID_RECORD"
    MISSING_REFERENCE = "MISSING_REFERENCE"
    CYCLE_DETECTED = "CYCLE_DETECTED"
    DUPLICATE_KEY = "DUPLICATE_KEY"
    UNVERIFIED_FEATURE = "UNVERIFIED_FEATURE"
    UNSUPPORTED_PROFILE = "UNSUPPORTED_PROFILE"
    STALE_BASELINE = "STALE_BASELINE"
    INCOMPLETE_TOPOLOGY = "INCOMPLETE_TOPOLOGY"
    UNRESOLVED_ALIAS = "UNRESOLVED_ALIAS"
    OWNERSHIP_CONFLICT = "OWNERSHIP_CONFLICT"
    READ_ONLY_AUTHORITY = "READ_ONLY_AUTHORITY"
    SHARED_SERVICE_GAP = "SHARED_SERVICE_GAP"
    MIGRATION_ADVISORY = "MIGRATION_ADVISORY"
    UNREACHABLE_SITE = "UNREACHABLE_SITE"
    MISSING_PREREQUISITE = "MISSING_PREREQUISITE"
    UNENFORCED_CONTEXT = "UNENFORCED_CONTEXT"
    TEP_OVERLAP = "TEP_OVERLAP"
    UNKNOWN_REMOTE_CLASS = "UNKNOWN_REMOTE_CLASS"
    PARTIAL_SNAPSHOT = "PARTIAL_SNAPSHOT"
    STALE_OBJECT = "STALE_OBJECT"
    CONFIG_DRIFT = "CONFIG_DRIFT"
    UNREGISTERED_NODE = "UNREGISTERED_NODE"
    MISSING_PROTECTION_GROUP = "MISSING_PROTECTION_GROUP"
    NOT_IMPORTED = "NOT_IMPORTED"
    INCOMPLETE_ON_CONTROLLER = "INCOMPLETE_ON_CONTROLLER"
    UNSUPPORTED_CLASS = "UNSUPPORTED_CLASS"
    CORE_NOT_LINKED = "CORE_NOT_LINKED"
    CAPACITY_ADVISORY = "CAPACITY_ADVISORY"
    REDACTED_SECRET = "REDACTED_SECRET"  # noqa: S105
    VSAN_CONFLICT = "VSAN_CONFLICT"
    ACTIVE_WORKLOAD_VLAN_CHANGE = "ACTIVE_WORKLOAD_VLAN_CHANGE"
    GATEWAY_CUTOVER_REQUIRED = "GATEWAY_CUTOVER_REQUIRED"


REMEDIATION_GUIDE: dict[str, str] = {
    FindingCode.CORE_MISMATCH: "Align the linked Nautobot core object with the intended ACI attribute or explicitly remap the link.",
    FindingCode.NO_DOMAIN_PATH: "Attach a compatible Domain, AAEP, Policy Group, and static/dynamic VLAN Block connecting the EPG to the target Access Path.",
    FindingCode.AMBIGUOUS_DOMAIN: "Explicitly select a single resolving Domain on the binding or disambiguate overlapping VLAN pools.",
    FindingCode.VLAN_CONFLICT: "Assign a non-overlapping VLAN encapsulation or enable verified portLocal scope with disjoint domains and pools.",
    FindingCode.PORT_CONFLICT: "Remove conflicting manual Port Selectors or Direct Port assignments targeting the same coordinates.",
    FindingCode.CROSS_SCOPE: "Reference only objects belonging to the same Fabric or Orchestrator scope.",
    FindingCode.INVALID_PATH: "Use a canonical APIC target path (eth, pc, vpc, or fex) with valid node, FEX, and port coordinates.",
    FindingCode.INVALID_RECORD: "Correct the invalid field type, range, or constraint reported in the finding.",
    FindingCode.MISSING_REFERENCE: "Create or include the referenced parent or dependency record before proceeding.",
    FindingCode.CYCLE_DETECTED: "Break the dependency cycle between the listed records.",
    FindingCode.DUPLICATE_KEY: "Ensure each record has a unique canonical scoped key.",
    FindingCode.UNVERIFIED_FEATURE: "Keep this feature as modeled inventory or test it on the same release and hardware first.",
    FindingCode.UNSUPPORTED_PROFILE: "Select a supported controller profile or keep this topology in inventory-only mode.",
    FindingCode.STALE_BASELINE: "Run a fresh complete read-only collection to refresh the controller baseline.",
    FindingCode.INCOMPLETE_TOPOLOGY: "Complete the missing topology members, transport links, or mappings.",
    FindingCode.UNRESOLVED_ALIAS: "Map the CoreAlias to an authorized Nautobot core object or keep literal planned values for offline design.",
    FindingCode.OWNERSHIP_CONFLICT: "Ensure only one active source or orchestrator manages each field and local object.",
    FindingCode.READ_ONLY_AUTHORITY: "Use previewed adoption or the owning orchestrator/reconciliation workflow rather than direct local edits.",
    FindingCode.SHARED_SERVICE_GAP: "Verify provider and consumer contracts, compatible scope, shared subnet flags, and inter-context routing.",
    FindingCode.MIGRATION_ADVISORY: "Review legacy topology or mixed policy migration notes before changing production traffic.",
    FindingCode.UNREACHABLE_SITE: "Verify Inter-Site Network (ISN), EVPN speakers, and site connectivity before stretching templates.",
    FindingCode.MISSING_PREREQUISITE: "Deploy or place prerequisite templates and tenants on every target site first.",
    FindingCode.UNENFORCED_CONTEXT: "Review whether VRF policy enforcement should remain unenforced.",
    FindingCode.TEP_OVERLAP: "Allocate non-overlapping TEP pools across communicating pods, remote locations, and sites.",
    FindingCode.UNKNOWN_REMOTE_CLASS: "Add a typed capability and mapping fixture before promoting this controller class into intent.",
    FindingCode.PARTIAL_SNAPSHOT: "Resolve collection errors or pagination limits so a complete baseline snapshot can be committed.",
    FindingCode.STALE_OBJECT: "Inspect why this record was absent across two complete snapshots and unlink or remove it deliberately.",
    FindingCode.CONFIG_DRIFT: "Correct the controller, or update the intent record to match what is configured.",
    FindingCode.UNREGISTERED_NODE: "Register the switch in APIC, or remove the configuration that names it. The placeholder is updated on the next run.",
    FindingCode.MISSING_PROTECTION_GROUP: "Create the vPC protection group in APIC, or add it in Nautobot under Protection Groups, then populate again.",
    FindingCode.NOT_IMPORTED: "Correct the object in APIC, then populate again.",
    FindingCode.INCOMPLETE_ON_CONTROLLER: "Correct the object in APIC. Nautobot follows on the next run.",
    FindingCode.UNSUPPORTED_CLASS: "Nothing, unless you expected this data. The APIC release does not have these classes.",
    FindingCode.CORE_NOT_LINKED: "Correct the Nautobot object, or complete the discovery source, then populate again.",
    FindingCode.CAPACITY_ADVISORY: "Verify scale against the Cisco Verified Scalability Guide for the target release and hardware.",
    FindingCode.REDACTED_SECRET: "Never store credentials or secrets in intent records; bind a Nautobot SecretsGroup instead.",
    FindingCode.VSAN_CONFLICT: "Ensure the VSAN belongs to the FC domain pool and does not conflict on the Bridge Domain or cross spines.",
    FindingCode.ACTIVE_WORKLOAD_VLAN_CHANGE: "Coordinate VLAN changes with active container/VMM network attachments before applying.",
    FindingCode.GATEWAY_CUTOVER_REQUIRED: "Agree when the gateway moves before enabling unicast routing on a migrated Bridge Domain.",
}


@dataclass(frozen=True)
class FindingItem:
    """Immutable structured validation, capability, or drift finding."""

    code: str
    severity: str
    message: str
    record_key: list[Any] | None = None
    field_name: str = ""
    remediation: str = ""
    details: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        """Serialize the finding to a JSON-safe dictionary.

        Returns:
            Dictionary matching the public workflow finding schema.
        """
        return {
            "severity": self.severity,
            "code": self.code,
            "key": self.record_key,
            "field": self.field_name,
            "message": self.message,
            "remediation": self.remediation or REMEDIATION_GUIDE.get(self.code, "Review finding details."),
        }

    @property
    def is_blocking(self) -> bool:
        """Return True if this finding blocks deployable output or commit.

        Returns:
            True for error or blocking severities.
        """
        return self.severity in FindingSeverity.BLOCKING_LEVELS
