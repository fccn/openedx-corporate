"""
Tests for Catalog Access Policies (Suite 3).

Covers `can_access_catalog()` in partner_catalog/policies/catalogs.py.

Access rules implemented in the source:
  1. Staff or superuser → always True
  2. Anonymous user → False
  3. Public or Link only catalog → True for any logged-in user (Self Enrollment does not matter)
  4. Invitation only catalog: active CatalogLearner or pending invitation → True
  5. Email matches a catalog email regex → True
  6. All other cases → False
"""

import pytest
from django.contrib.auth.models import AnonymousUser
from django.utils import timezone

from partner_catalog.helpers.regex_cache import clear_email_regex_cache
from partner_catalog.models import CatalogEmailRegex, PartnerCatalog
from partner_catalog.policies.catalogs import can_access_catalog
from tests.factories import make_catalog, make_invitation, make_learner, make_user


@pytest.fixture(autouse=True)
def _clear_regex_cache():
    """
    Clear the thread-level email regex LRU cache before and after every test
    so that regex patterns created in one test do not bleed into another.
    """
    clear_email_regex_cache()
    yield
    clear_email_regex_cache()


# ---------------------------------------------------------------------------
# Staff / superuser — unconditional access
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_staff_can_access_any_catalog():
    """Staff user bypasses all other checks and always has access."""
    staff = make_user(is_staff=True)
    catalog = make_catalog()

    assert can_access_catalog(user=staff, catalog=catalog) is True


@pytest.mark.django_db
def test_superuser_can_access_any_catalog():
    """Superuser bypasses all other checks and always has access."""
    superuser = make_user(is_superuser=True)
    catalog = make_catalog()

    assert can_access_catalog(user=superuser, catalog=catalog) is True


# ---------------------------------------------------------------------------
# CatalogLearner.active flag
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_active_learner_can_access_catalog():
    """Active CatalogLearner (active=True) is granted access."""
    user = make_user()
    catalog = make_catalog()
    invitation = make_invitation(catalog, user=user, invite_email=user.email, accepted_at=timezone.now())
    make_learner(catalog, user, invitation)  # active=True — invitation is ACCEPTED

    assert can_access_catalog(user=user, catalog=catalog) is True


@pytest.mark.django_db
def test_inactive_learner_without_email_match_cannot_access():
    """Inactive CatalogLearner (active=False) with no email regex match is denied access."""
    user = make_user()
    catalog = make_catalog()
    # REMOVED invitation → learner.active=False (DB constraint requires accepted_at when removed_at is set)
    invitation = make_invitation(
        catalog,
        user=user,
        invite_email=user.email,
        accepted_at=timezone.now(),
        removed_at=timezone.now(),
    )
    make_learner(catalog, user, invitation)
    # No email regex patterns on this catalog → email_matches_catalog returns False

    assert can_access_catalog(user=user, catalog=catalog) is False


# ---------------------------------------------------------------------------
# Visibility (fccn/nau-technical#1152): whoever can open the catalog sees its courses
# ---------------------------------------------------------------------------

Visibility = PartnerCatalog.Visibility


@pytest.mark.django_db
@pytest.mark.parametrize("visibility", [Visibility.PUBLIC, Visibility.LINK_ONLY])
@pytest.mark.parametrize("self_enrollment", [True, False])
def test_public_and_link_only_catalogs_grant_access_to_any_logged_in_user(visibility, self_enrollment):
    """
    Any logged-in user can open a Public or Link only catalog, so sees its courses,
    without a learner record or an email regex, whatever Self Enrollment is.
    """
    user = make_user()
    catalog = make_catalog(visibility=visibility, is_self_enrollment=self_enrollment)

    assert can_access_catalog(user=user, catalog=catalog) is True, (visibility, self_enrollment)


@pytest.mark.django_db
@pytest.mark.parametrize("visibility", [Visibility.PUBLIC, Visibility.LINK_ONLY])
def test_anonymous_user_cannot_access_public_or_link_only_catalog(visibility):
    """
    Catalogs open to logged-in users only. Before #1152 a self-enrollment catalog
    was open to anonymous users too.
    """
    catalog = make_catalog(visibility=visibility, is_self_enrollment=True)

    assert can_access_catalog(user=AnonymousUser(), catalog=catalog) is False, visibility


@pytest.mark.django_db
def test_invitation_only_catalog_denies_user_without_invitation():
    """Self Enrollment off and no relation to the catalog: no access."""
    user = make_user()
    catalog = make_catalog(visibility=Visibility.INVITATION_ONLY)

    assert can_access_catalog(user=user, catalog=catalog) is False


@pytest.mark.django_db
def test_invitation_only_catalog_grants_access_to_invited_user():
    """A pending invitation opens the catalog, so its courses show in the course search."""
    user = make_user()
    catalog = make_catalog(visibility=Visibility.INVITATION_ONLY)
    make_invitation(catalog, invite_email=user.email)

    assert can_access_catalog(user=user, catalog=catalog) is True


@pytest.mark.django_db
def test_self_enrollment_does_not_open_an_invitation_only_catalog():
    """
    An Invitation only catalog with Self Enrollment on (only possible without validation)
    does not open to everyone: Self Enrollment is no longer an access rule.
    """
    user = make_user()
    catalog = make_catalog(visibility=Visibility.INVITATION_ONLY, is_self_enrollment=True)

    assert can_access_catalog(user=user, catalog=catalog) is False


@pytest.mark.django_db
def test_course_runs_for_user_follow_visibility():
    """The course search reads course runs through can_access_catalog."""
    # pylint: disable=import-outside-toplevel
    from partner_catalog.edxapp_wrapper.course_module import course_overview
    from partner_catalog.models import CatalogCourse
    from partner_catalog.services.allowed_courses import CatalogAllowedCoursesService

    course = course_overview().objects.create()
    link_only = make_catalog(visibility=Visibility.LINK_ONLY)
    invitation_only = make_catalog(visibility=Visibility.INVITATION_ONLY)
    for catalog in (link_only, invitation_only):
        CatalogCourse.objects.create(catalog=catalog, course_overview=course, position=0)
    user = make_user()

    assert set(CatalogAllowedCoursesService.course_run_ids_for_user(catalog=link_only, user=user)) == {course.id}
    assert not CatalogAllowedCoursesService.course_run_ids_for_user(catalog=invitation_only, user=user).exists()


# ---------------------------------------------------------------------------
# Email regex matching (non-self-enrollment catalog)
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_email_matching_regex_grants_access():
    """
    Authenticated user whose email matches a catalog email regex can access
    a non-self-enrollment catalog (even without a learner record).
    """
    user = make_user(email="alice@company.com")
    catalog = make_catalog(is_self_enrollment=False)
    CatalogEmailRegex.objects.create(catalog=catalog, regex=r".*@company\.com")

    assert can_access_catalog(user=user, catalog=catalog) is True


@pytest.mark.django_db
def test_email_not_matching_regex_denies_access():
    """
    Authenticated user whose email does not match any catalog email regex
    is denied access to a non-self-enrollment catalog.
    """
    user = make_user(email="alice@other.com")
    catalog = make_catalog(is_self_enrollment=False)
    CatalogEmailRegex.objects.create(catalog=catalog, regex=r".*@company\.com")

    assert can_access_catalog(user=user, catalog=catalog) is False


@pytest.mark.django_db
def test_catalog_with_no_regex_patterns_denies_unenrolled_user():
    """
    Authenticated user with no learner record and no email regex patterns
    defined for the catalog is denied access.
    """
    user = make_user()
    catalog = make_catalog(is_self_enrollment=False)
    # No CatalogEmailRegex rows for this catalog

    assert can_access_catalog(user=user, catalog=catalog) is False
