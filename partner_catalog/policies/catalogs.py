"""
Policies for access to corporate partner course catalogs.

This module provides utility functions to determine whether a user can open or join a corporate
partner catalog, and whether a catalog can take more learners or a given course.

Catalog visibility (PartnerCatalog.Visibility) answers three questions:

- Listed: is the catalog on the user's Learning Paths list? Public catalogs, and catalogs where the
  user is an active learner or has a pending invitation. This one is a queryset filter in
  partner_catalog.api.v1.learner_views.LearnerCatalogViewSet; keep both in step.
- Open (can_open_catalog): can the user open the catalog by its link, see its courses and act on it?
  Every logged-in user for Public and Link only; active learners, invited users and staff for
  Invitation only.
- Join (catalog_join_blocker): can the user become a learner now? With a pending invitation, or
  without one when the catalog allows self enrollment and, if it has allowed email domains, the
  user's email is at one of them (see self_enrollment_email_blocker); availability dates and the
  user limit apply.
"""

from __future__ import annotations

from django.apps import apps
from django.core.exceptions import ValidationError
from django.db.models import Q
from django.utils import timezone

from partner_catalog.exceptions import InactiveCatalogEnrollment, UserLimitReached
from partner_catalog.helpers.email import get_email_domain
from partner_catalog.models import BaseCatalog, CatalogLearnerInvitation, PartnerCatalog

Status = CatalogLearnerInvitation.Status
Visibility = PartnerCatalog.Visibility


class JoinBlocker:
    """
    Why a user cannot join a catalog, returned to the learner MFE as ``join_blocker``.

    The values are part of the API: do not change them.
    """

    ALREADY_JOINED = "already_joined"
    NOT_STARTED = "not_started"
    ENDED = "ended"
    INVITATION_REQUIRED = "invitation_required"
    EMAIL_DOMAIN_NOT_ALLOWED = "email_domain_not_allowed"
    ACCOUNT_NOT_ACTIVATED = "account_not_activated"
    USER_LIMIT_REACHED = "user_limit_reached"


def has_pending_catalog_invitation(*, user, catalog) -> bool:
    """
    Check if the user has a pending (sent) invitation to the catalog, by user or by invite email.

    Matches CatalogLearnerInvitationService.get_latest_sent_invitation, which accepts it on join.
    """
    if not getattr(user, "is_authenticated", False):
        return False

    return CatalogLearnerInvitation.objects.filter(
        catalog=catalog, status=Status.SENT
    ).filter(Q(user=user) | Q(invite_email=user.email)).exists()


def can_open_catalog(*, user, catalog) -> bool:
    """
    Determine if a user can open a catalog by its link and see its courses.

    Args:
        user: The user object to check.
        catalog: The PartnerCatalog instance.
    Returns:
        True for staff and superusers; for any logged-in user when the catalog is Public or Link
        only; for an active learner or a user with a pending invitation when it is Invitation only.
        False for anonymous users.
    """
    if not getattr(user, "is_authenticated", False):
        return False
    if getattr(user, "is_staff", False) or getattr(user, "is_superuser", False):
        return True
    if catalog.visibility != Visibility.INVITATION_ONLY:
        return True

    return is_user_an_active_catalog_learner(
        user=user, catalog=catalog
    ) or has_pending_catalog_invitation(user=user, catalog=catalog)


def self_enrollment_email_blocker(*, user, catalog) -> str | None:
    """
    Return why the user's email keeps them from joining the catalog without an invitation, or None.

    Only a catalog with allowed email domains limits self enrollment: the user's email must be at one
    of them (the same domain; subdomains are not included) and the account must be activated, since
    the LMS logs a new user in before they confirm their email address. Without allowed email domains
    anyone can self-enroll. Invitations do not go through this check.

    Reads catalog.email_domains.all(), so a list of catalogs can prefetch "email_domains".
    """
    allowed_domains = {email_domain.domain for email_domain in catalog.email_domains.all()}
    if not allowed_domains:
        return None
    if get_email_domain(getattr(user, "email", None)) not in allowed_domains:
        return JoinBlocker.EMAIL_DOMAIN_NOT_ALLOWED
    if not getattr(user, "is_active", False):
        return JoinBlocker.ACCOUNT_NOT_ACTIVATED
    return None


def catalog_join_blocker(*, user, catalog) -> str | None:
    """
    Return why the user cannot join the catalog now, or None if they can.

    The checks mirror PartnerCatalogService.enroll_user_in_catalog and the invitation acceptance
    preconditions, in this order, and the first that applies is returned (see JoinBlocker):
    already an active learner, before the availability window, after it, no invitation and no
    self enrollment, no invitation and an email that self enrollment does not accept (see
    self_enrollment_email_blocker), user limit reached. It assumes the user can open the catalog;
    callers check can_open_catalog first.
    """
    if is_user_an_active_catalog_learner(user=user, catalog=catalog):
        return JoinBlocker.ALREADY_JOINED

    now = timezone.now()
    if now < catalog.available_start_date:
        return JoinBlocker.NOT_STARTED
    if now > catalog.available_end_date:
        return JoinBlocker.ENDED

    if catalog.allows_self_enrollment:
        blocker = self_enrollment_email_blocker(user=user, catalog=catalog)
    else:
        blocker = JoinBlocker.INVITATION_REQUIRED
    # An invitation lifts both: check it only when needed.
    if blocker and not has_pending_catalog_invitation(user=user, catalog=catalog):
        return blocker

    if not has_catalog_capacity(catalog=catalog):
        return JoinBlocker.USER_LIMIT_REACHED

    return None


def is_user_an_active_catalog_learner(*, user, catalog) -> bool:
    """
    Check if the user is an active learner in the specified catalog.

    Args:
        user: The user object to check.
        catalog: The catalog instance to check against.
    Returns:
        True if the user is an active learner in the catalog, False otherwise.
    """

    CatalogLearner = apps.get_model("partner_catalog", "CatalogLearner")
    if not getattr(user, "is_authenticated", False):
        return False

    return CatalogLearner.objects.filter(
        catalog=catalog, user=user, active=True
    ).exists()


def has_catalog_capacity(*, catalog) -> bool:
    """
    Check if the catalog has remaining capacity for new learners.

    Args:
        catalog: The catalog instance to check.
    Returns:
        True if the catalog has capacity, False if it has reached its limit.

    A catalog is considered to have capacity if:
        - its user_limit is set to 0 (indicating no limit), or
        - the current number of active learners is less than the user_limit.
    """

    CatalogLearner = apps.get_model("partner_catalog", "CatalogLearner")
    if catalog.user_limit == 0:
        return True

    current_count = CatalogLearner.objects.filter(catalog=catalog, active=True).count()
    return current_count < catalog.user_limit


def is_catalog_available(*, catalog) -> bool:
    """
    Verify if the catalog is currently available.

    Args:
        catalog: The catalog instance to check.

    Returns:
        True if the catalog is available, False otherwise.

    A catalog is considered available if:
        - it is marked as active, and
        - it has not reached its user capacity limit.
    """
    return catalog.active and has_catalog_capacity(catalog=catalog)


def can_course_be_added_to_catalog(*, catalog, course) -> bool:
    """
    Check if a course can be added to the specified catalog based on its active status.

    Args:
        catalog: The catalog instance to check.
    Returns:
        True if the catalog is active, False otherwise.

    A course can be added if:
        - its part of the catalogs partner(s) offerings or
        - is listed on the BaseCatalog list.
    """
    base_catalog = BaseCatalog.get_instance()

    if base_catalog.get_course_runs().filter(id=course.id).exists():
        return True

    catalog_org = catalog.partner.organization
    course_org = course.org

    if catalog_org.short_name != course_org:
        return False
    return True


def validate_catalog_enrollment_request(*, invitation) -> None:
    """
    Validate if a user can enroll in the specified catalog.

    Args:
        user: The user object requesting enrollment.
        catalog: The catalog instance to enroll in
    Raises:
        ValidationError: If the user cannot enroll in the catalog.
    """

    if invitation.status != Status.ACCEPTED:
        raise ValidationError("Invitation must be accepted to enroll in the catalog.")

    if not invitation.catalog.active:
        raise InactiveCatalogEnrollment()

    CatalogLearner = apps.get_model("partner_catalog", "CatalogLearner")
    already_active = CatalogLearner.objects.filter(
        catalog_id=invitation.catalog_id,
        user_id=invitation.user_id,
        active=True,
    ).exists()
    if not already_active and not has_catalog_capacity(catalog=invitation.catalog):
        raise UserLimitReached()
