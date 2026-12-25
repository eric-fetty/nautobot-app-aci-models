"""Authorization and queryset scoping helpers for nautobot_aci_models."""

from __future__ import annotations

from typing import Any

from django.db.models import Model, Q, QuerySet
from nautobot.extras.models import ApprovalWorkflow

APP_LABEL = "nautobot_aci_models"

SETTINGS_CHANGE_PERM = f"{APP_LABEL}.change_source"


def is_authenticated_user(user: Any) -> bool:
    """Return True if ``user`` is an active authenticated user.

    Args:
        user: Django user or anonymous user object.

    Returns:
        True when authenticated and active.
    """
    return bool(user and getattr(user, "is_authenticated", False) and getattr(user, "is_active", True))


def has_model_perm(user: Any, model_or_label: type[Model] | str, action: str) -> bool:
    """Check whether ``user`` holds an explicit permission for ``action`` on a model.

    Staff status alone is never treated as authorization.

    Args:
        user: Django user object.
        model_or_label: Django model class or lowercase model name in this app.
        action: Permission action (``view``, ``add``, ``change``, ``delete``).

    Returns:
        True if the user is a superuser or holds the required permission.
    """
    if not is_authenticated_user(user):
        return False
    if getattr(user, "is_superuser", False):
        return True
    if isinstance(model_or_label, str):
        if "." in model_or_label:
            app_label, model_name = model_or_label.split(".", 1)
        else:
            app_label, model_name = APP_LABEL, model_or_label.lower()
    else:
        app_label = model_or_label._meta.app_label
        model_name = model_or_label._meta.model_name
    return bool(user.has_perm(f"{app_label}.{action}_{model_name}"))


def can_view_settings(user: Any) -> bool:
    """Return True when the user can view the read-only settings page.

    Args:
        user: Django user object.

    Returns:
        True for any active authenticated user.
    """
    return is_authenticated_user(user)


def can_change_settings(user: Any) -> bool:
    """Return True when the user can modify global app settings.

    Requires superuser or explicit change permission on the app's administrative
    ``Source`` model (never staff status alone).

    Args:
        user: Django user object.

    Returns:
        True when authorized to modify global settings.
    """
    if not is_authenticated_user(user):
        return False
    if getattr(user, "is_superuser", False):
        return True
    return bool(user.has_perm(SETTINGS_CHANGE_PERM))


def restrict_queryset(queryset: QuerySet, user: Any, action: str = "view") -> QuerySet:
    """Scope a queryset using Nautobot's ``ObjectPermission`` restrictions.

    Args:
        queryset: Input Django QuerySet.
        user: Requesting user.
        action: Permission action (default ``view``).

    Returns:
        Restricted queryset, or ``queryset.none()`` if unauthorized.
    """
    if not is_authenticated_user(user):
        return queryset.none()
    if hasattr(queryset, "restrict"):
        return queryset.restrict(user, action)
    if getattr(user, "is_superuser", False):
        return queryset
    if has_model_perm(user, queryset.model, action):
        return queryset
    return queryset.none()


def user_can_access_object(user: Any, obj: Model, action: str = "view") -> bool:
    """Return True if ``user`` can perform ``action`` on a specific model instance.

    Args:
        user: Requesting user.
        obj: Target model instance.
        action: Permission action.

    Returns:
        True if the object is visible/permitted under Nautobot object permissions.
    """
    if not is_authenticated_user(user):
        return False
    if getattr(user, "is_superuser", False):
        return True
    model_cls = obj.__class__
    qs = model_cls.objects.filter(pk=obj.pk)
    return restrict_queryset(qs, user, action).exists()


def visible_workflow_records(queryset: QuerySet, user: Any) -> QuerySet:
    """Return the changes ``user`` may open: those granted by permission, their own, and those they may approve.

    Permission and authorship count only while the user can view the fabric or orchestrator.

    Args:
        queryset: ``Change`` queryset.
        user: Requesting user.

    Returns:
        Restricted queryset.
    """
    if not is_authenticated_user(user):
        return queryset.none()
    permitted = restrict_queryset(queryset, user, "view").values("pk")
    roots = {}
    for name in ("fabric", "orchestrator"):
        related = queryset.model._meta.get_field(name).related_model
        roots[name] = restrict_queryset(related.objects.all(), user, "view").values("pk")
    # A change that will create a new root has no root yet.
    root_visible = Q(fabric__in=roots["fabric"]) | Q(orchestrator__in=roots["orchestrator"])
    root_visible |= Q(fabric__isnull=True, orchestrator__isnull=True)
    granted = root_visible & (Q(pk__in=permitted) | Q(created_by=user))
    # Whoever is asked to approve a change must be able to read it.
    asked = ApprovalWorkflow.objects.filter(
        approval_workflow_stages__approval_workflow_stage_definition__approver_group__in=user.groups.all()
    )
    return queryset.filter(granted | Q(scheduled_job__in=asked.values("object_under_review_object_id")))


def user_can_access_root_and_object(user: Any, obj: Model, action: str = "view") -> bool:
    """Check permission on both an object and its owning root (Fabric or Orchestrator).

    Nautobot does not automatically inherit parent object restrictions, so every
    root-scoped read/write must verify access to both the root and the child.

    Args:
        user: Requesting user.
        obj: Target model instance.
        action: Permission action on ``obj``.

    Returns:
        True if the user can view the root and perform ``action`` on ``obj``.
    """
    if not user_can_access_object(user, obj, action):
        return False
    root = getattr(obj, "fabric", None) or getattr(obj, "orchestrator", None)
    if root is not None and root is not obj:
        return user_can_access_object(user, root, "view")
    return True


def can_manage_source(user: Any, source: Model) -> bool:
    """Return True if ``user`` can test, collect, or schedule a discovery source.

    Requires ``change`` on the source and ``view`` on its target root. A source that has no fabric yet needs only
    the former; its first connection checks access to the fabric that it finds or creates.

    Args:
        user: Requesting user.
        source: ``Source`` instance.

    Returns:
        True when permitted.
    """
    if not user_can_access_object(user, source, "change"):
        return False
    root = source.get_root_object()
    if root is not None and not user_can_access_object(user, root, "view"):
        return False
    return True
