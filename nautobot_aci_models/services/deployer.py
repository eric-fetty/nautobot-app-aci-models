"""Compare a change with the live fabric, deploy it, check the result, and undo it."""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import timedelta
from ipaddress import ip_interface
from typing import Any

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from nautobot_aci_models.adapters.apic_deploy import (
    CONFIRMED,
    ancestors,
    build_requests,
    class_of,
    confirm,
    design_attributes,
    extra_children,
    has_secret,
    moved_since,
    needed_dns,
    orchestrated,
    orchestrated_inside,
    prepare,
    record_dn,
    record_objects,
    restorable_tree,
    same_tree,
    same_value,
    watched_attributes,
    why_unwritable,
)
from nautobot_aci_models.adapters.base import redact_text
from nautobot_aci_models.app_settings import get_setting
from nautobot_aci_models.choices import AuthorityChoices, ChangeStatusChoices
from nautobot_aci_models.intent.canonical import (
    canonical_json_bytes,
    canonical_json_str,
    compute_key_digest,
    sha256_canonical,
)
from nautobot_aci_models.intent.describe import describe_port, record_label, sentence, tenant_key
from nautobot_aci_models.models import (
    AciTenant,
    Change,
    Fabric,
    Finding,
    GatewaySubnet,
    Realization,
    StaticBinding,
)
from nautobot_aci_models.permissions import has_model_perm, user_can_access_object
from nautobot_aci_models.services.planner import (
    DRAFT_RETENTION_HOURS,
    ChangeConflictError,
    ChangePermissionError,
    apic_source,
    apply_operations,
    check_permissions,
    check_unaltered,
    close_drift,
    compute_base_revision,
    existing_keys,
    removal_action,
    store_change,
)
from nautobot_aci_models.services.reconciliation import adopt_or_track_object
from nautobot_aci_models.services.transport import (
    ApicHttpsTransport,
    ApicWriteTransport,
    ChangeRejectedError,
    TransportError,
    build_deploy_transport,
    build_source_transport,
)

# New configuration can raise faults for a few seconds while the fabric allocates IDs. Only lasting ones matter.
FAULT_WAIT_SECONDS = 5
FAULT_CHECKS = 4
# After contact was lost, how long to keep looking for the result before leaving it to the user.
SETTLE_WAIT_SECONDS = 5
SETTLE_CHECKS = 6
# A request can't still be running after this, so what the fabric shows is the final answer.
SETTLED_AFTER = timedelta(minutes=5)
# Longer than the deployment job can run. A worker that was killed never says that it stopped.
ABANDONED_AFTER = timedelta(minutes=25)
MAX_FAULT_READS = 5
MAX_CHANGES_PER_QUERY = 500
# Lifecycle states of a fault whose cause is already gone.
_FAULT_OVER = ("soaking-clearing", "raised-clearing", "retaining")
# Several changes are often scheduled for the same maintenance window, so each waits for its turn.
TURN_WAIT_SECONDS = 5 * 60
TURN_CHECK_SECONDS = 5
_DEPLOYABLE = (
    ChangeStatusChoices.DRAFT,
    ChangeStatusChoices.AWAITING_APPROVAL,
    ChangeStatusChoices.SCHEDULED,
    ChangeStatusChoices.CANCELED,
    ChangeStatusChoices.DENIED,
)
_UNDOABLE = (ChangeStatusChoices.DEPLOYED, ChangeStatusChoices.PARTLY_DEPLOYED)


def deploy_obstacle(user: Any, change: Change) -> str:
    """Explain why a user cannot deploy a change, or return an empty string.

    Args:
        user: Requesting user.
        change: Target change.

    Returns:
        Reason in plain language.
    """
    if not get_setting("deploy_enabled"):
        return "Deploying to controllers is turned off. An administrator can turn it on in ACI Settings."
    source = apic_source(change.fabric)
    if source is None:
        return "This fabric isn't connected to an APIC. Add a discovery source for it first."
    if source.deploy_integration is None:
        return f"Source '{source.name}' has no deployment integration, so this fabric is read-only."
    if not (has_model_perm(user, Change, "deploy") and user_can_access_object(user, change, "deploy")):
        return (
            "You don't have permission to deploy changes. Ask an administrator for the ACI Models Deployer permission."
        )
    try:
        check_permissions(user, change)
    except ChangePermissionError as exc:
        return str(exc)
    return ""


def can_work_on(user: Any, change: Change) -> bool:
    """Return True for the author of a change, and for people who may deploy it.

    Args:
        user: Requesting user.
        change: Target change.

    Returns:
        True when the user may compare the change with the fabric.
    """
    return change.created_by_id == user.pk or not deploy_obstacle(user, change)


def compute_deploy_digest(change: Change) -> str:
    """Return the digest of exactly what would be sent, and of the live values it was reviewed against.

    Args:
        change: Prepared change.

    Returns:
        SHA-256 digest.
    """
    return sha256_canonical(
        {"change": change.digest, "live": change.live_before, "operations": change.device_operations}
    )


def prepare_change(change: Change, *, transport: ApicHttpsTransport | None = None) -> Change:
    """Read the affected objects and work out exactly what would be sent. Nothing is changed on the fabric.

    Args:
        change: Draft to compare with the fabric.
        transport: Client to use; the source's read-only account by default.

    Returns:
        The updated change.
    """
    if not change.is_editable:
        raise ChangeConflictError("NOT_A_DRAFT", "Only a draft can be compared with the fabric.")
    check_unaltered(change)
    source = apic_source(change.fabric)
    if source is None:
        raise ChangeConflictError(
            "NOT_CONNECTED", "This fabric isn't connected to an APIC. Add a discovery source for it first."
        )
    client = transport or build_source_transport(source)
    try:
        ports = _port_dns(change.operations)
        live = client.read_objects([*needed_dns(change.operations), *ports])
        plan = prepare(change.operations, live)
        for dn, label in ports.items():
            if live.get(dn) is None:
                plan.warnings.append(f"{sentence(label)} isn't on the fabric right now.")
        _capture_removed(client, change, plan)
        plan.blockers.extend([*_orchestrated(change), *_gateway_overlaps(change), *_vlan_conflicts(change)])
    finally:
        client.close()
    touched = {item["dn"] for item in plan.operations}
    prepared = {}
    prepared["live_before"] = {
        dn: watched_attributes(class_of(dn), live[dn]) if dn in touched else ({} if live[dn] is not None else None)
        for dn in sorted(live)
        if dn not in ports
    }
    prepared["device_operations"] = plan.operations
    prepared["deploy_notes"] = {"blockers": plan.blockers, "warnings": plan.warnings}
    prepared["prepared_at"] = timezone.now()
    # An earlier attempt that was denied, canceled or refused no longer says anything about this version.
    prepared.update(status=ChangeStatusChoices.DRAFT, result={}, completed_at=None)
    prepared["purge_at"] = change.purge_at or timezone.now() + timedelta(hours=DRAFT_RETENTION_HOURS)
    with transaction.atomic():
        # Reading the fabric takes a while. The change may have been deployed or submitted since.
        locked = Change.objects.select_for_update().get(pk=change.pk)
        if not locked.is_editable or locked.digest != change.digest:
            raise ChangeConflictError("NOT_A_DRAFT", "This change was used while it was being compared.")
        for name, value in prepared.items():
            setattr(change, name, value)
        change.deploy_digest = compute_deploy_digest(change)
        change.save(update_fields=[*prepared, "deploy_digest", "last_updated"])
    return change


def _orchestrated(change: Change) -> list[str]:
    """Refuse records that Nautobot already knows an orchestrator owns."""
    keys = {canonical_json_str(op["key"]): op["key"] for op in change.operations if op["op"] != "noop"}
    owned = Realization.objects.filter(site__fabric_id=change.fabric_id, role="owned", local_key__in=list(keys))
    return [
        f"{sentence(record_label(keys[key]))} is managed by an orchestrator. Change it there."
        for key in owned.values_list("local_key", flat=True).distinct()
    ]


def _gateway_overlaps(change: Change) -> list[str]:
    """Find new gateways that APIC would refuse because another bridge domain in the VRF covers the addresses."""
    contexts = {
        canonical_json_str(op["after"]["key"]): op["after"]["refs"].get("context")
        for op in change.operations
        if op["after"] and op["key"][0] == "BridgeDomain"
    }
    problems = []
    planned: list[tuple[Any, list[Any], list[Any] | None]] = []
    for op in change.operations:
        if op["op"] != "create" or op["key"][0] != "GatewaySubnet" or op["key"][1][0] != "BridgeDomain":
            continue
        owner, network = op["key"][1], ip_interface(op["key"][2]).network
        context = contexts.get(canonical_json_str(owner))
        existing = GatewaySubnet.objects.filter(fabric_id=change.fabric_id, bridge_domain__isnull=False)
        if context:
            existing = existing.filter(bridge_domain__context__key_digest=compute_key_digest(context))
        others = (
            [
                (ip_interface(row.address_with_mask).network, row.bridge_domain.get_intent_key(), context)
                for row in existing.select_related("bridge_domain__tenant__fabric")
            ]
            if context
            else []
        )
        for other, other_owner, other_context in [*others, *planned]:
            if (
                other_owner != owner
                and other_context == context
                and other.version == network.version
                and other.overlaps(network)
            ):
                problems.append(
                    f"Gateway {op['key'][2]} overlaps {other} on {record_label(other_owner)} in the same VRF. "
                    "The APIC refuses that."
                )
        planned.append((network, owner, context))
    return problems


def _vlan_conflicts(change: Change) -> list[str]:
    """Find port assignments that APIC would refuse because another EPG already has the VLAN on that port."""
    removed = {compute_key_digest(op["key"]) for op in change.operations if op["op"] in ("delete", "withdraw")}
    wanted: dict[tuple[str, int], list[Any]] = {}
    problems = []
    for op in change.operations:
        if op["op"] not in ("create", "update") or op["key"][0] != "StaticBinding":
            continue
        vlan = op["after"]["fields"].get("encap_vid")
        if op["op"] == "update" and op["before"]["fields"].get("encap_vid") == vlan:
            continue
        slot = (compute_key_digest(op["key"][2]), vlan)
        if slot in wanted:
            problems.append(_vlan_conflict(op["key"], vlan, wanted[slot]))
        wanted[slot] = op["key"][1]
    for start in range(0, len(wanted), MAX_CHANGES_PER_QUERY):
        batch = dict(list(wanted.items())[start : start + MAX_CHANGES_PER_QUERY])
        rows = StaticBinding.objects.filter(path__key_digest__in={digest for digest, _vlan in batch})
        for row in rows.exclude(key_digest__in=removed).select_related("path", "epg__application__tenant__fabric"):
            epg_key = batch.get((row.path.key_digest, row.encap_vid))
            if epg_key is not None and row.epg.get_intent_key() != epg_key:
                key = ["StaticBinding", epg_key, row.path.get_intent_key()]
                problems.append(_vlan_conflict(key, row.encap_vid, row.epg.get_intent_key()))
    return problems


def _vlan_conflict(key: list[Any], vlan: int, other_epg: list[Any]) -> str:
    """Explain one conflict."""
    return (
        f"VLAN {vlan} on {describe_port(key[2][2])} is wanted for {record_label(key[1])}, but "
        f"{record_label(other_epg)} already has it there. The APIC refuses that."
    )


def _port_dns(operations: list[dict[str, Any]]) -> dict[str, str]:
    """Return the DN and description of each port that gets a new assignment."""
    return {
        op["after"]["key"][2][2]: describe_port(op["after"]["key"][2][2])
        for op in operations
        if op["op"] == "create" and op["after"]["key"][0] == "StaticBinding"
    }


def _capture_removed(client: ApicHttpsTransport, change: Change, plan: Any) -> None:
    """Store a full copy of everything that will be deleted, so it can be restored exactly."""
    known = {
        record_dn(op["before"]["key"])
        for op in change.operations
        if op["op"] in ("delete", "withdraw") and not why_unwritable(op["before"]["key"])
    }
    for item in plan.operations:
        if item["action"] != "delete":
            continue
        node = client.read_tree(item["dn"])
        if node is None:
            continue
        item["raw"] = restorable_tree(node, item["dn"])
        if has_secret(node):
            plan.blockers.append(
                f"{sentence(record_label(item['key']))} contains a password or key, which APIC never reveals. "
                "It can't be deleted here, because it couldn't be restored."
            )
        full = client.read_related(item["dn"], "rsp-subtree=full")
        if any(orchestrated_inside(row) for row in [node, *full]):
            plan.blockers.append(
                f"{sentence(record_label(item['key']))} contains objects that Nexus Dashboard Orchestrator manages. "
                "Remove those there first."
            )
        extras = extra_children(node, item["dn"], known)
        if extras:
            shown = ", ".join(extras[:5]) + (f" and {len(extras) - 5} more" if len(extras) > 5 else "")
            text = f"{sentence(record_label(item['key']))} also contains {shown}."
            if change.undoes_id:
                plan.blockers.append(f"{text} It was added later, so this can't be undone.")
            else:
                plan.warnings.append(f"{text} These are deleted with it.")


def deploy_change(
    user: Any,
    change: Change,
    *,
    digest: str,
    transport: ApicWriteTransport | None = None,
    job_result: Any = None,
    log: Callable[[str], None] | None = None,
) -> Change:
    """Send a reviewed change to the fabric, read it back, then update Nautobot with what was confirmed.

    Args:
        user: User deploying the change.
        change: Change that was compared with the fabric.
        digest: Deployment digest that was reviewed or approved.
        transport: Client to use; the source's write account by default.
        job_result: Job that runs the deployment.
        log: Receives progress messages.

    Returns:
        The updated change, always in a final state.
    """
    say = log or (lambda message: None)
    change = _claim_in_turn(user, change, digest, job_result, say)
    client: ApicWriteTransport | None = transport
    try:
        source = apic_source(change.fabric)
        client = client or build_deploy_transport(source)
        say("Checking that the fabric is still as it was reviewed.")
        current = client.read_objects(list(change.live_before))
        moved = [
            *moved_since(change.live_before, current),
            *(text.rstrip(".") for text in orchestrated(change.device_operations, current)),
            *_changed_inside(client, change),
        ]
        if moved:
            return _finish(
                change, ChangeStatusChoices.FAILED, error=f"The fabric changed after review: {'; '.join(moved)}."
            )
        faults_before = _faults(client, change)
        problems, is_uncertain = _send(client, change, say)
    except TransportError as exc:
        _close(client)
        return _finish(change, ChangeStatusChoices.FAILED, error=exc.message)
    except Exception:
        _close(client)
        _finish(change, ChangeStatusChoices.UNKNOWN, error="Deployment stopped unexpectedly. Check the outcome.")
        raise
    try:
        return _conclude(user, change, client, problems, is_uncertain, say, faults_before=faults_before)
    except Exception:
        _finish(change, ChangeStatusChoices.UNKNOWN, error="Checking the result stopped unexpectedly. Check again.")
        raise
    finally:
        _close(client)


def _changed_inside(client: ApicHttpsTransport, change: Change) -> list[str]:
    """Find objects to delete that contain something else than what was reviewed and can be restored."""
    changed = []
    for item in change.device_operations:
        if item["action"] == "delete" and item.get("raw"):
            node = client.read_tree(item["dn"])
            taken = any(orchestrated_inside(row) for row in client.read_related(item["dn"], "rsp-subtree=full"))
            if taken or (node is not None and not same_tree(restorable_tree(node, item["dn"]), item["raw"])):
                changed.append(f"Something inside {record_label(item['key'])} was added, removed or changed")
    return changed


def _close(client: ApicWriteTransport | None) -> None:
    if client is not None:
        client.close()


def _claim_in_turn(user: Any, change: Change, digest: str, job_result: Any, say: Callable[[str], None]) -> Change:
    """Take the fabric's turn, waiting a while for a deployment that is already running."""
    deadline = time.monotonic() + TURN_WAIT_SECONDS
    is_waiting = False
    while True:
        try:
            return _claim(user, change, digest, job_result)
        except ChangeConflictError as exc:
            if exc.code != "FABRIC_BUSY" or time.monotonic() >= deadline:
                raise
        if not is_waiting:
            say("Another change is being deployed to this fabric. Waiting for it to finish.")
            is_waiting = True
        time.sleep(TURN_CHECK_SECONDS)


def is_current_request(change: Change, job_result: Any) -> bool:
    """Return False for a job left over from a request that was canceled and made again.

    Args:
        change: Change to deploy.
        job_result: Job that is running.

    Returns:
        True when this job belongs to the latest request.
    """
    if change.scheduled_job_id != job_result.scheduled_job_id:
        return False
    # The job can start before its number is stored on the change.
    return change.scheduled_job_id is not None or change.job_result_id in (None, job_result.pk)


def _claim(user: Any, change: Change, digest: str, job_result: Any) -> Change:
    """Check everything that can be checked without the controller, then take the fabric's turn."""
    obstacle = deploy_obstacle(user, change)
    if obstacle:
        raise ChangePermissionError(obstacle)
    with transaction.atomic():
        # Locking the fabric makes deployments to it take turns.
        Fabric.objects.select_for_update().get(pk=change.fabric_id)
        locked = Change.objects.select_for_update().get(pk=change.pk)
        # A job may have waited for its turn, and the change may have been canceled in the meantime.
        allowed = _DEPLOYABLE if job_result is None else (ChangeStatusChoices.SCHEDULED,)
        if locked.status in allowed and job_result is not None and not is_current_request(locked, job_result):
            raise ChangeConflictError("ALREADY_USED", "This deployment was replaced by a later request.")
        if locked.status not in allowed:
            raise ChangeConflictError("ALREADY_USED", f"This change is already {locked.get_status_display().lower()}.")
        busy = Change.objects.filter(fabric_id=locked.fabric_id, status=ChangeStatusChoices.DEPLOYING).first()
        if busy is not None:
            raise ChangeConflictError(
                "FABRIC_BUSY", f"'{busy}' is being deployed to this fabric. Try again when it ends."
            )
        check_unaltered(locked)
        if not locked.deploy_digest or locked.deploy_digest != digest or compute_deploy_digest(locked) != digest:
            raise ChangeConflictError("DIGEST_MISMATCH", "This is not the version that was reviewed. Review it again.")
        if locked.deploy_notes.get("blockers"):
            raise ChangeConflictError("CHANGE_BLOCKED", locked.deploy_notes["blockers"][0])
        if not locked.device_operations:
            raise ChangeConflictError("NOTHING_TO_DO", "The fabric already matches this change.")
        locked.status = ChangeStatusChoices.DEPLOYING
        locked.deployed_by = user
        locked.job_result = job_result
        locked.purge_at = None
        locked.result = {"started_at": timezone.now().isoformat()}
        locked.save()
    return locked


def _send(client: ApicWriteTransport, change: Change, say: Callable[[str], None]) -> tuple[dict[str, str], bool]:
    """Send each request once. Returns problems by DN, and whether any outcome is unknown."""
    problems: dict[str, str] = {}
    requests = build_requests(change.device_operations)
    for index, request in enumerate(requests, start=1):
        say(
            f"Sending request {index} of {len(requests)} to tenant {request['tenant']} ({len(request['dns'])} objects)."
        )
        change.result = {**change.result, "sent_at": timezone.now().isoformat()}
        change.save(update_fields=["result", "last_updated"])
        try:
            client.send(request["path"], request["body"])
        except ChangeRejectedError as exc:
            problems.update(dict.fromkeys(request["dns"], f"The APIC refused it: {exc.message}"))
        except TransportError as exc:
            say(f"Contact was lost while sending ({exc.code}). Reading back to find out what happened.")
            problems.update(dict.fromkeys(request["dns"], exc.message))
            return _skip(requests[index:], problems), True
        else:
            continue
        # Later requests may rely on this one.
        return _skip(requests[index:], problems), False
    return problems, False


def _skip(requests: list[dict[str, Any]], problems: dict[str, str]) -> dict[str, str]:
    """Mark requests that were not sent because an earlier one failed."""
    for request in requests:
        problems.update(dict.fromkeys(request["dns"], "Not sent, because an earlier part failed."))
    return problems


def _conclude(
    user: Any,
    change: Change,
    client: ApicHttpsTransport,
    problems: dict[str, str],
    is_uncertain: bool,
    say: Callable[[str], None],
    *,
    faults_before: set[tuple[str, str]] | None = None,
) -> Change:
    """Read the fabric back and record what really happened."""
    operations = change.device_operations
    dns = [item["dn"] for item in operations]
    try:
        live = client.read_objects(dns)
        outcome = confirm(operations, live)
        # A busy controller can still be working on a request that timed out.
        for _attempt in range(SETTLE_CHECKS if is_uncertain else 0):
            if all(message == CONFIRMED for message in outcome.values()):
                break
            time.sleep(SETTLE_WAIT_SECONDS)
            live = client.read_objects(dns)
            outcome = confirm(operations, live)
    except TransportError as exc:
        return _finish(change, ChangeStatusChoices.UNKNOWN, error=f"The fabric could not be read back: {exc.message}")
    for dn, message in outcome.items():
        if message != CONFIRMED and dn in problems:
            outcome[dn] = problems[dn]
    done = [dn for dn, message in outcome.items() if message == CONFIRMED]
    say(f"Confirmed {len(done)} of {len(outcome)} objects on the fabric.")
    if len(done) == len(outcome):
        status = ChangeStatusChoices.DEPLOYED
    elif is_uncertain:
        status = ChangeStatusChoices.UNKNOWN
    else:
        status = ChangeStatusChoices.PARTLY_DEPLOYED if done else ChangeStatusChoices.FAILED
    result: dict[str, Any] = {"outcome": outcome, "lost_contact": is_uncertain}
    if done and status != ChangeStatusChoices.UNKNOWN:
        try:
            result["counts"] = _update_nautobot(user, change, outcome)
        except (ValidationError, IntegrityError, ValueError, ChangePermissionError, ChangeConflictError) as exc:
            reason = " ".join(exc.messages) if isinstance(exc, ValidationError) else str(exc)
            result["nautobot_error"] = reason
            say(f"The fabric was changed, but Nautobot could not be updated: {reason}")
        _close_drift(change, live)
        result["faults"] = _new_faults(client, change, faults_before or set())
    if status != ChangeStatusChoices.DEPLOYED:
        # The APIC's own explanation is the same for every object in a refused request.
        result["error"] = next((message for message in outcome.values() if message != CONFIRMED), "")
    return _finish(change, status, **result)


def _close_drift(change: Change, live: dict[str, Any]) -> None:
    """Close differences between the design and the fabric that this deployment removed."""

    def _matches(finding: Finding, record: dict[str, Any]) -> bool:
        wanted = design_attributes(record, finding.field_name)
        return bool(wanted) and all(
            same_value(class_of(dn), name, value, (live.get(dn) or {}).get(name))
            for dn, attributes in wanted.items()
            for name, value in attributes.items()
        )

    close_drift(change, _matches)


def _finish(change: Change, status: str, **result: Any) -> Change:
    """Store the final state."""
    if result.get("error"):
        result["error"] = redact_text(result["error"])
    change.status = status
    change.completed_at = timezone.now()
    change.result = {**change.result, **result}
    change.save()
    if status == ChangeStatusChoices.DEPLOYED and change.undoes_id:
        Change.objects.filter(pk=change.undoes_id).update(
            status=ChangeStatusChoices.UNDONE, last_updated=timezone.now()
        )
    return change


def _is_done(op: dict[str, Any], outcome: dict[str, str]) -> bool:
    """Return True when everything the fabric needed for a record operation was confirmed."""
    record = op["after"] or op["before"]
    if why_unwritable(record["key"], record.get("fields")):
        return False
    dns = {item.dn for item in record_objects(record)} | set(op.get("attributes") or {})
    dns.update(ancestors(record_dn(record["key"])))
    return all(outcome.get(dn, CONFIRMED) == CONFIRMED for dn in dns)


def _only_differences(op: dict[str, Any]) -> dict[str, Any]:
    """Limit an update to what it changes, so that edits made to the record since are kept."""
    if op["op"] != "update":
        return op
    after = {"key": op["key"]}
    for part in ("fields", "refs"):
        old, new = op["before"].get(part, {}), op["after"].get(part, {})
        # Blank values are left out of a record, so a value that is missing has to be cleared.
        after[part] = {name: new.get(name) for name in {*old, *new} if old.get(name) != new.get(name)}
    return {**op, "after": after}


def _update_nautobot(user: Any, change: Change, outcome: dict[str, str]) -> dict[str, int]:
    """Apply the confirmed record changes to Nautobot."""
    operations = [op for op in change.operations if op["op"] != "withdraw" and _is_done(op, outcome)]
    found = existing_keys([op["key"] for op in operations if op["op"] == "update"])
    # A record that somebody deleted since is created again, which takes all of its values.
    operations = [
        _only_differences(op)
        if canonical_json_bytes(op["key"]) in found
        else {**op, "core_links": {**op.get("kept_links", {}), **op.get("core_links", {})}}
        for op in operations
    ]
    source = apic_source(change.fabric)
    authorities: dict[str, str] = {}

    def _authority_for(op: dict[str, Any]) -> str:
        # New records follow whoever is in charge of their tenant. New tenants follow the APIC.
        key = tenant_key(op["key"])
        digest = compute_key_digest(key) if key else ""
        if digest not in authorities:
            tenant = AciTenant.objects.filter(key_digest=digest).first()
            authorities[digest] = tenant.authority if tenant else AuthorityChoices.DISCOVERED
        return authorities[digest]

    def _after_write(op: dict[str, Any], obj: Any) -> None:
        if op["before"] is None and obj.authority == AuthorityChoices.DISCOVERED and source is not None:
            record = op["after"]
            adopt_or_track_object(
                source,
                obj,
                external_key=record_dn(record["key"]),
                mode="track",
                managed_fields=[*record["fields"], *record["refs"]],
            )

    with transaction.atomic():
        return apply_operations(
            user,
            operations,
            root_obj=change.fabric,
            authority_for=_authority_for,
            after_write=_after_write,
            removal=removal_action(change),
        )


def _faults(client: ApicHttpsTransport, change: Change) -> set[tuple[str, str]]:
    """Return the faults below each object a change touches."""
    found: set[tuple[str, str]] = set()
    touched = {item["dn"] for item in change.device_operations if item["action"] != "delete"}
    # APIC attaches the faults of a port assignment to its EPG.
    roots = {ancestors(dn)[-1] if class_of(dn) == "fvRsPathAtt" else dn for dn in touched}
    roots = {dn for dn in roots if not roots.intersection(ancestors(dn))}
    if len(roots) > MAX_FAULT_READS:
        roots = {"/".join(dn.split("/")[:2]) for dn in roots}
    for dn in sorted(roots):
        try:
            rows = client.read_related(dn, "rsp-subtree-include=faults,no-scoped&rsp-subtree=full")
        except TransportError:
            return found
        for row in rows:
            # Problems on a switch port are reported as faultDelegate, everything else as faultInst.
            fault = (row.get("faultInst") or row.get("faultDelegate") or {}).get("attributes", {})
            is_over = fault.get("lc") in _FAULT_OVER
            if fault.get("severity") in ("critical", "major", "minor", "warning") and not is_over:
                found.add((str(fault.get("code")), str(fault.get("descr")).removeprefix("Fault delegate: ")))
    return found


def _new_faults(client: ApicHttpsTransport, change: Change, before: set[tuple[str, str]]) -> list[dict[str, str]]:
    """Return faults the APIC raised after the change, once two reads in a row agree."""
    previous: set[tuple[str, str]] | None = None
    lasting: set[tuple[str, str]] = set()
    for _attempt in range(FAULT_CHECKS):
        time.sleep(FAULT_WAIT_SECONDS)
        current = _faults(client, change) - before
        lasting = current & previous if previous is not None else current
        if current == previous:
            break
        previous = current
    return [{"code": code, "message": redact_text(text)} for code, text in sorted(lasting)][:50]


def check_outcome(user: Any, change: Change, *, transport: ApicHttpsTransport | None = None) -> Change:
    """Find out what happened to a deployment that lost contact or whose worker stopped.

    Args:
        user: User whose permissions apply to the Nautobot update.
        change: Change with an unknown outcome.
        transport: Client to use; the source's read-only account by default.

    Returns:
        The updated change.
    """
    if not can_check_outcome(change):
        raise ChangeConflictError("OUTCOME_KNOWN", "The outcome of this change is already known.")
    check_permissions(user, change)
    client = transport or build_source_transport(apic_source(change.fabric))
    try:
        return _conclude(user, change, client, {}, not _is_older_than(change, SETTLED_AFTER), lambda message: None)
    finally:
        client.close()


def can_check_outcome(change: Change) -> bool:
    """Return True when nobody knows the result of a deployment, and nothing is working on it.

    Args:
        change: Change.

    Returns:
        True for an unknown outcome, or a deployment whose worker stopped.
    """
    if change.status != ChangeStatusChoices.DEPLOYING:
        return change.status == ChangeStatusChoices.UNKNOWN
    is_finished = change.job_result is None or change.job_result.date_done is not None
    return is_finished or _is_older_than(change, ABANDONED_AFTER)


def _is_older_than(change: Change, age: timedelta) -> bool:
    """Return True when the last thing a deployment did was longer ago than ``age``."""
    result = change.result or {}
    started = parse_datetime(str(result.get("sent_at") or result.get("started_at") or ""))
    return started is None or timezone.now() - started > age


def draft_undo(user: Any, change: Change) -> Change:
    """Create a draft that reverses everything a change did to the fabric.

    Args:
        user: User who will review and deploy it.
        change: Deployed change.

    Returns:
        New draft.
    """
    if change.status not in _UNDOABLE:
        raise ChangeConflictError("NOT_DEPLOYED", "Only a deployed change can be undone.")
    if change.undone_by.exclude(
        status__in=(ChangeStatusChoices.DRAFT, ChangeStatusChoices.FAILED, ChangeStatusChoices.CANCELED)
    ).exists():
        raise ChangeConflictError("ALREADY_UNDONE", "This change is already being undone.")
    outcome = change.result.get("outcome", {})
    sent = {item["dn"]: item for item in change.device_operations if outcome.get(item["dn"]) == CONFIRMED}
    operations = [
        undone for op in change.operations if _is_done(op, outcome) for undone in [_reverse(op, sent)] if undone
    ]
    return store_change_for(
        user,
        change.fabric,
        operations,
        kind="undo",
        title=f"Undo: {change}"[:255],
        reason=f"Reverses the change deployed on {timezone.localtime(change.completed_at):%Y-%m-%d %H:%M}.",
        undoes=change,
    )


def _reverse(op: dict[str, Any], sent: dict[str, dict[str, Any]]) -> dict[str, Any] | None:
    """Return the operation that puts one record back, or ``None`` when the fabric was not touched."""
    record = op["after"] or op["before"]
    items = {dn: sent[dn] for dn in (item.dn for item in record_objects(record)) if dn in sent}
    items.update({dn: sent[dn] for dn in op.get("attributes") or {} if dn in sent})
    base = {"key": op["key"], "target": op["target"], "depends_on": []}
    if op["op"] in ("delete", "withdraw"):
        raw = items.get(record_dn(record["key"]), {}).get("raw")
        entry = {**base, "op": "create" if op["op"] == "delete" else "noop", "before": None, "after": op["before"]}
        entry.update(_restored_links(op))
        return {**entry, "raw": raw} if raw else entry
    if not items:
        return None
    if any(item["action"] in ("create", "restore") for item in items.values()):
        # A design that existed in Nautobot before it was deployed stays there.
        return {**base, "op": "delete" if op["op"] == "create" else "withdraw", "before": op["after"], "after": None}
    return {
        **base,
        "op": "update",
        "before": op["after"],
        "after": op["before"],
        **_restored_links(op),
        "attributes": {dn: item["was"] for dn, item in items.items()},
        "expect": {dn: item["set"] for dn, item in items.items()},
    }


def _restored_links(op: dict[str, Any]) -> dict[str, Any]:
    """Put links to Nautobot records back by ID instead of by alias."""
    links = op.get("previous_links")
    if not links:
        return {}
    refs = {name: value for name, value in op["before"]["refs"].items() if name not in links}
    return {"core_links": links, "after": {**op["before"], "refs": refs}}


def store_change_for(
    user: Any,
    fabric: Fabric,
    operations: list[dict[str, Any]],
    *,
    kind: str,
    title: str,
    reason: str = "",
    undoes: Change | None = None,
    findings: list[Any] | None = None,
) -> Change:
    """Store a draft built from record operations instead of a document.

    Args:
        user: Author.
        fabric: Target fabric.
        operations: Record operations, parents first.
        kind: Where the change came from.
        title: Short description.
        reason: Why it is being made.
        undoes: Change that this one reverses.
        findings: Findings to attach.

    Returns:
        New draft.
    """
    root_key = fabric.get_intent_key()
    change, _findings = store_change(
        user,
        root_key=root_key,
        root_obj=fabric,
        kind=kind,
        request_id=None,
        base_revision=compute_base_revision(root_key, [op["key"] for op in operations]),
        document={"kind": kind, "record_keys": [op["key"] for op in operations]},
        operations=operations,
        findings=findings or [],
    )
    change.title, change.reason, change.undoes = title[:255], reason, undoes
    change.save()
    return change
