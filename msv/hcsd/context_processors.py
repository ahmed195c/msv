from django.conf import settings

_ADMIN_GROUPS = {'admin', 'Administration'}
_RODENT_SIDEBAR_PREFIXES = ('/rodent-control/', '/garden/')


def nav_context(request):
    user = request.user
    if not user.is_authenticated:
        return {'nav_is_admin': False, 'desktop_mode': settings.DESKTOP_MODE}
    if user.is_superuser:
        ctx = {'nav_is_admin': True}
    else:
        ctx = {'nav_is_admin': user.groups.filter(name__in=_ADMIN_GROUPS).exists()}
    # The Django admin link is shown only in the desktop build.
    ctx['nav_show_django_admin'] = settings.DESKTOP_MODE and user.is_staff
    ctx['desktop_mode'] = settings.DESKTOP_MODE

    if request.path.startswith(_RODENT_SIDEBAR_PREFIXES):
        from .models import GardenVisit, RodentControlBuilding
        from .views_pkg.common import _confined_role_for
        ctx['nav_building_count'] = RodentControlBuilding.objects.count()
        ctx['nav_area_count'] = GardenVisit.objects.count()
        ctx['nav_confined_role'] = _confined_role_for(user)

    return ctx
