"""Who can do what: the two roles in RubberGuard.

Administrator
    A RubberGuard staff account (Django's ``is_staff``, or a superuser). Farmers
    tell the administrators where their farm is (GPS coordinates); the
    administrator registers the farm, assigns the farmer to it, and manages
    accounts. Administrators can open every farm.

Farmer
    Every other account (anyone can sign up). A farmer cannot create farms. They
    work only with the farms an administrator has assigned to them: upload and
    scan photos, see the map and reports, and log interventions.

The role is not stored separately: an account is an administrator when it is
staff, so the Django /admin/ site, ``createsuperuser`` and the Users & Roles page
all agree on who is one.
"""
from functools import wraps

from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied

ADMIN = "admin"
FARMER = "farmer"
ROLE_LABELS = {ADMIN: "Administrator", FARMER: "Farmer"}


def is_admin(user):
    """True for an active staff or superuser account."""
    return bool(
        getattr(user, "is_authenticated", False)
        and user.is_active
        and (user.is_staff or user.is_superuser)
    )


def role_of(user):
    return ADMIN if is_admin(user) else FARMER


def role_label(user):
    return ROLE_LABELS[role_of(user)]


def admin_required(view):
    """Login first (anonymous visitors go to the login page), then a 403 for a
    farmer who opens an administrator-only address."""
    @wraps(view)
    @login_required
    def wrapper(request, *args, **kwargs):
        if not is_admin(request.user):
            raise PermissionDenied
        return view(request, *args, **kwargs)
    return wrapper
