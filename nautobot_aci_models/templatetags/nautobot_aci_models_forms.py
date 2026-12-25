"""Template tags for forms that have a layout of their own."""

from __future__ import annotations

from typing import Any

from django import template
from django.forms.boundfield import BoundField
from django.template import Context
from nautobot.core.templatetags.form_helpers import render_field

register = template.Library()


@register.inclusion_tag("nautobot_aci_models/inc/inline_buttons.html", takes_context=True)
def inline_buttons(context: Context, field: BoundField) -> dict[str, Any]:
    """Render a picker with Nautobot's inline create and search buttons, but without its label and help text.

    Args:
        context: Context of the page.
        field: Field of a form that uses ``EmbeddedActionsFormMixin``.

    Returns:
        What Nautobot's own field template gets, including whether the user may create the record.
    """
    return render_field(context, field)
