from django import template

from ..views_pkg.inspection_transfer import can_send_for_inspection

register = template.Library()


@register.filter
def can_send_inspection(user):
    """{% if request.user|can_send_inspection %}: admins and data entry only."""
    return can_send_for_inspection(user)
