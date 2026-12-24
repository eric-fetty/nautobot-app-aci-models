"""Plain-language names for records and controller objects (zero ORM imports)."""

from __future__ import annotations

from typing import Any

from nautobot_aci_models.intent.canonical import CanonicalCodecError
from nautobot_aci_models.intent.paths import parse_access_path_dn

RECORD_NOUNS: dict[str, str] = {
    "Fabric": "fabric",
    "AciTenant": "tenant",
    "Context": "VRF",
    "BridgeDomain": "bridge domain",
    "GatewaySubnet": "gateway",
    "ApplicationProfile": "application",
    "EndpointGroup": "EPG",
    "EpgDomain": "domain link",
    "StaticBinding": "port assignment",
    "Filter": "filter",
    "FilterEntry": "filter rule",
    "Contract": "contract",
    "Subject": "contract subject",
    "SubjectFilter": "contract filter",
    "ContractBinding": "contract use",
    "L3Out": "L3Out",
    "BdOutside": "L3Out link",
    "SecurityGroup": "ESG",
    "FabricNode": "switch",
    "AccessPath": "port",
    "ExternalEpg": "external EPG",
    "Domain": "domain",
    "VlanPool": "VLAN pool",
    "VlanBlock": "VLAN range",
    "AttachableEntityProfile": "AAEP",
    "PolicyGroup": "port policy group",
}


def sentence(text: str) -> str:
    """Capitalize the first letter only, leaving acronyms alone.

    Args:
        text: Any text.

    Returns:
        Text that can start a sentence.
    """
    return text[:1].upper() + text[1:]


def describe_port(path_dn: str) -> str:
    """Describe an access path in the words used in a sentence.

    Args:
        path_dn: Access path DN.

    Returns:
        Text such as ``leaf 101 port 1/8`` or ``vPC web-vpc on leaves 101 and 102``.
    """
    try:
        path = parse_access_path_dn(path_dn)
    except CanonicalCodecError:
        return path_dn
    if path.kind == "vpc":
        return f"vPC {path.bundle_name} on leaves {path.node_id} and {path.peer_node_id}"
    if path.kind == "pc":
        return f"port channel {path.bundle_name} on leaf {path.node_id}"
    port = f"{path.module}/{path.port}" + (f"/{path.subport}" if path.subport else "")
    fex = f" FEX {path.fex_id}" if path.kind == "fex" else ""
    return f"leaf {path.node_id}{fex} port {port}"


def record_noun(record_type: str) -> str:
    """Return the everyday name of a record type, for use inside a sentence.

    Args:
        record_type: Intent record type.

    Returns:
        Label such as ``port assignment``.
    """
    if record_type in RECORD_NOUNS:
        return RECORD_NOUNS[record_type]
    return "".join(f" {char.lower()}" if char.isupper() else char for char in record_type).strip()


def record_name(key: list[Any]) -> str:
    """Return the readable name of one record, without its parents.

    Args:
        key: Record key.

    Returns:
        Name such as ``web`` or ``leaf 101 port 1/8``.
    """
    rtype = key[0]
    if rtype == "AccessPath":
        return describe_port(key[2])
    if rtype == "StaticBinding":
        return describe_port(key[2][2])
    if rtype == "ContractBinding":
        verb = {"provide": "provides", "consume": "consumes"}.get(key[2], key[2].replace("_", " "))
        return f"{key[1][-1]} {verb} {key[3][-1]}"
    if rtype == "VlanBlock":
        return str(key[2]) if key[2] == key[3] else f"{key[2]}-{key[3]}"
    if rtype == "VlanPool":
        return str(key[2])
    last = key[-1]
    return str(last[-1]) if isinstance(last, list) else str(last)


def record_label(key: list[Any]) -> str:
    """Return a record's type and name.

    Args:
        key: Record key.

    Returns:
        Text such as ``EPG web``.
    """
    return f"{record_noun(key[0])} {record_name(key)}"


def record_scope(key: list[Any]) -> str:
    """Return the readable parents of a record, nearest first and without the fabric.

    Args:
        key: Record key.

    Returns:
        Text such as ``EPG web, application store, tenant shop``, or an empty string.
    """
    parts = []
    parent = key[1] if len(key) > 1 else None
    while isinstance(parent, list) and parent[0] not in ("Fabric", "Orchestrator"):
        parts.append(record_label(parent))
        parent = parent[1]
    return ", ".join(parts)


def tenant_key(key: list[Any]) -> list[Any] | None:
    """Return the key of the ACI tenant a record belongs to.

    Args:
        key: Record key.

    Returns:
        Tenant key, or ``None`` for records outside tenants.
    """
    node: Any = key
    while isinstance(node, list) and node and node[0] != "AciTenant":
        node = node[1] if len(node) > 1 else None
    return node if isinstance(node, list) and node else None


def tenant_name(key: list[Any]) -> str:
    """Return the name of the ACI tenant a record belongs to.

    Args:
        key: Record key.

    Returns:
        Tenant name, or an empty string for records outside tenants.
    """
    tenant = tenant_key(key)
    return str(tenant[2]) if tenant else ""
