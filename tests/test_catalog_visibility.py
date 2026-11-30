"""
Tests for catalog visibility (fccn/nau-technical#1152).

Each learner-facing rule is checked for every visibility, with Self Enrollment on and off, and for a
user with no invitation ("none"), a pending invitation ("invited") and an active learner ("learner"):

- listed: GET catalogs/
- opens: GET catalogs/by-link/<org>/<slug>/, GET catalogs/<id>/ and GET catalogs/<id>/courses/
- join: POST catalogs/<id>/enroll/, and the can_join / join_blocker fields

An Invitation only catalog with Self Enrollment on cannot be saved through validation; the rule
itself (model, admin, manager API) and how such a row behaves anyway are tested separately.
"""

import importlib
from datetime import timedelta

import pytest
from django.apps import apps as django_apps
from django.contrib.admin.sites import AdminSite
from django.core.exceptions import ValidationError
from django.test import RequestFactory
from django.urls import resolve
from django.utils import timezone, translation
from rest_framework import serializers
from rest_framework.test import APIRequestFactory, force_authenticate

from partner_catalog.admin import PartnerCatalogAdmin
from partner_catalog.api.v1.learner_views import LearnerCatalogCourseViewSet
from partner_catalog.edxapp_wrapper.course_module import course_overview
from partner_catalog.models import CatalogCourse, CatalogLearner, CatalogManager, PartnerCatalog
from partner_catalog.policies.catalogs import JoinBlocker
from tests.factories import make_catalog, make_invitation, make_learner, make_user

pytestmark = pytest.mark.django_db

CourseOverview = course_overview()
Visibility = PartnerCatalog.Visibility

PUBLIC = Visibility.PUBLIC
LINK_ONLY = Visibility.LINK_ONLY
INVITATION_ONLY = Visibility.INVITATION_ONLY

NONE, INVITED, LEARNER = "none", "invited", "learner"

# Every valid (visibility, self enrollment) pair.
SETTINGS = [
    (PUBLIC, True),
    (PUBLIC, False),
    (LINK_ONLY, True),
    (LINK_ONLY, False),
    (INVITATION_ONLY, False),
]
MATRIX = [(visibility, self_enrollment, relation)
          for visibility, self_enrollment in SETTINGS
          for relation in (NONE, INVITED, LEARNER)]


def _expected_listed(visibility, relation):
    """The issue's table: Public for everyone, otherwise learners and invited users only."""
    return visibility == PUBLIC or relation != NONE


def _expected_opens(visibility, relation):
    """Public and Link only open for every logged-in user, Invitation only for learners and invited users."""
    return visibility != INVITATION_ONLY or relation != NONE


def _expected_blocker(self_enrollment, relation):
    """join_blocker for a catalog inside its dates, with free seats, that the user can open."""
    if relation == LEARNER:
        return JoinBlocker.ALREADY_JOINED
    if relation == INVITED or self_enrollment:
        return None
    return JoinBlocker.INVITATION_REQUIRED


def _make(visibility, self_enrollment, relation, **catalog_kwargs):
    """Create a catalog with the given settings and a user with the given relation to it."""
    catalog = make_catalog(visibility=visibility, is_self_enrollment=self_enrollment, **catalog_kwargs)
    user = make_user()
    if relation == INVITED:
        make_invitation(catalog, invite_email=user.email)
    elif relation == LEARNER:
        invitation = make_invitation(catalog, user=user, invite_email=user.email, accepted_at=timezone.now())
        make_learner(catalog, user, invitation)
    return catalog, user


class _Client:
    """
    Call the API through the URL configuration, without the middleware.

    The test settings list the session middleware after the authentication one, so the full
    request stack (APIClient) cannot run; resolving the path still tests the routes.
    """

    def __init__(self, user=None):
        self.user = user

    def _call(self, method, path, data=None):
        """Build the request, authenticate it and run the view the path resolves to."""
        request = getattr(APIRequestFactory(), method)(path, data, format="json")
        if self.user is not None:
            force_authenticate(request, user=self.user)
        match = resolve(path)
        response = match.func(request, *match.args, **match.kwargs)
        response.render()
        return response

    def get(self, path):
        return self._call("get", path)

    def post(self, path, data=None):
        return self._call("post", path, data)

    def patch(self, path, data):
        return self._call("patch", path, data)


def _client(user):
    return _Client(user)


def _results(response):
    """Return the list of a list response, paginated or not."""
    data = response.data
    return data["results"] if isinstance(data, dict) and "results" in data else data


def _by_link(user, catalog, org=None):
    org = catalog.partner.organization.short_name if org is None else org
    return _client(user).get(f"/api/v1/catalogs/by-link/{org}/{catalog.slug}/")


def _is_active_learner(user, catalog):
    return CatalogLearner.objects.filter(user=user, catalog=catalog, active=True).exists()


def _matrix_id(value):
    return str(value) if not isinstance(value, bool) else ("self_enrollment" if value else "no_self_enrollment")


# ---------------------------------------------------------------------------
# Listing: GET catalogs/
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("visibility,self_enrollment,relation", MATRIX, ids=_matrix_id)
def test_listing(visibility, self_enrollment, relation):
    """A catalog is listed only when it is Public, or the user is a learner or invited."""
    catalog, user = _make(visibility, self_enrollment, relation)
    make_catalog(visibility=LINK_ONLY, is_self_enrollment=True)  # someone else's catalog: never listed

    response = _client(user).get("/api/v1/catalogs/")

    assert response.status_code == 200, response.data
    listed = {item["slug"] for item in _results(response)}
    expected = {catalog.slug} if _expected_listed(visibility, relation) else set()
    assert listed == expected, (
        f"{visibility}, self enrollment {self_enrollment}, {relation}: listed {listed}, expected {expected}"
    )


def test_listing_matches_invitation_by_email_before_the_user_is_linked():
    """An invitation sent to the user's email, not yet linked to the account, lists the catalog."""
    catalog = make_catalog(visibility=LINK_ONLY)
    user = make_user()
    make_invitation(catalog, invite_email=user.email, user=None)

    slugs = {item["slug"] for item in _results(_client(make_user()).get("/api/v1/catalogs/"))}
    assert catalog.slug not in slugs, "a Link only catalog is listed for a user who is not invited"
    slugs = {item["slug"] for item in _results(_client(user).get("/api/v1/catalogs/"))}
    assert catalog.slug in slugs, "the invited user does not see the catalog they are invited to"


@pytest.mark.parametrize("status_field", ["declined_at", "cancelled_at"])
def test_closed_invitation_does_not_list_or_open_an_invitation_only_catalog(status_field):
    """Only a pending invitation counts: a declined or cancelled one neither lists nor opens the catalog."""
    catalog = make_catalog(visibility=INVITATION_ONLY)
    user = make_user()
    make_invitation(catalog, user=user, invite_email=user.email, **{status_field: timezone.now()})

    slugs = {item["slug"] for item in _results(_client(user).get("/api/v1/catalogs/"))}
    assert catalog.slug not in slugs, f"listed with a {status_field} invitation"
    assert _by_link(user, catalog).status_code == 404, f"opens with a {status_field} invitation"


def test_staff_listing_is_not_special():
    """Staff can open any catalog but the list is the same rule as for everyone."""
    staff = make_user(is_staff=True)
    public = make_catalog(visibility=PUBLIC)
    hidden = make_catalog(visibility=INVITATION_ONLY)

    slugs = {item["slug"] for item in _results(_client(staff).get("/api/v1/catalogs/"))}

    assert public.slug in slugs, "a Public catalog is missing from the staff list"
    assert hidden.slug not in slugs, "an Invitation only catalog is listed for staff"


# ---------------------------------------------------------------------------
# Opening: by link, detail, courses
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("visibility,self_enrollment,relation", MATRIX, ids=_matrix_id)
def test_open_by_link(visibility, self_enrollment, relation):
    """by-link opens Public and Link only for everyone, Invitation only for learners and invited users."""
    catalog, user = _make(visibility, self_enrollment, relation)

    response = _by_link(user, catalog)

    if _expected_opens(visibility, relation):
        assert response.status_code == 200, response.data
        assert response.data["id"] == str(catalog.id), response.data
        assert response.data["visibility"] == visibility, response.data
        expected = _expected_blocker(self_enrollment, relation)
        assert response.data["join_blocker"] == expected, (
            f"{visibility}, self enrollment {self_enrollment}, {relation}: "
            f"join_blocker {response.data['join_blocker']!r}, expected {expected!r}"
        )
        assert response.data["can_join"] is (expected is None), response.data
    else:
        assert response.status_code == 404, f"{visibility}, {relation}: {response.status_code} {response.data}"


@pytest.mark.parametrize("visibility,self_enrollment,relation", MATRIX, ids=_matrix_id)
def test_open_detail_by_id(visibility, self_enrollment, relation):
    """GET catalogs/<id>/ follows the same rule as by-link, not the listing."""
    catalog, user = _make(visibility, self_enrollment, relation)

    response = _client(user).get(f"/api/v1/catalogs/{catalog.id}/")

    expected = 200 if _expected_opens(visibility, relation) else 404
    assert response.status_code == expected, (
        f"{visibility}, self enrollment {self_enrollment}, {relation}: {response.status_code} {response.data}"
    )


def test_by_link_does_not_tell_a_hidden_catalog_from_a_missing_one():
    """A user who cannot open an Invitation only catalog gets the same 404 as for a slug that does not exist."""
    catalog = make_catalog(visibility=INVITATION_ONLY)
    user = make_user()
    org = catalog.partner.organization.short_name

    hidden = _client(user).get(f"/api/v1/catalogs/by-link/{org}/{catalog.slug}/")
    missing = _client(user).get(f"/api/v1/catalogs/by-link/{org}/no-such-catalog/")

    assert hidden.status_code == missing.status_code == 404, (hidden.data, missing.data)
    assert hidden.data == missing.data, f"the 404 bodies differ: {hidden.data!r} vs {missing.data!r}"


def test_by_link_needs_the_catalog_organization():
    """The org part of the link must be the catalog's organization; its case does not matter."""
    catalog = make_catalog(visibility=PUBLIC)
    other = make_catalog(visibility=PUBLIC)
    user = make_user()
    org = catalog.partner.organization.short_name

    assert _by_link(user, catalog, org=other.partner.organization.short_name).status_code == 404, (
        "a catalog opens under another organization's link"
    )
    response = _by_link(user, catalog, org=org.upper())
    assert response.status_code == 200, f"the org match is case-sensitive: {response.data}"


def test_staff_can_open_an_invitation_only_catalog_but_not_join_it():
    """Staff open every catalog, but joining follows the same rule as for everyone."""
    catalog = make_catalog(visibility=INVITATION_ONLY)
    staff = make_user(is_staff=True)

    response = _by_link(staff, catalog)

    assert response.status_code == 200, response.data
    assert response.data["join_blocker"] == JoinBlocker.INVITATION_REQUIRED, response.data
    assert response.data["can_join"] is False, response.data


def test_catalog_manager_is_not_a_learner():
    """Managing an Invitation only catalog does not open it on the learner side."""
    catalog = make_catalog(visibility=INVITATION_ONLY)
    manager = make_user()
    CatalogManager.objects.create(catalog=catalog, user=manager)

    assert _by_link(manager, catalog).status_code == 404


def test_anonymous_user_cannot_open_by_link():
    """by-link needs a logged-in user, like every learner endpoint."""
    catalog = make_catalog(visibility=PUBLIC)
    org = catalog.partner.organization.short_name

    response = _Client().get(f"/api/v1/catalogs/by-link/{org}/{catalog.slug}/")

    assert response.status_code in (401, 403), response.status_code


class _CourseIdSerializer(serializers.ModelSerializer):
    """The test CourseOverview has no display fields, so the course list returns only ids here."""

    class Meta:
        model = CatalogCourse
        fields = ["id", "course_overview"]


@pytest.fixture
def course_list_serializer(mocker):
    mocker.patch.object(LearnerCatalogCourseViewSet, "serializer_class", _CourseIdSerializer)


@pytest.mark.usefixtures("course_list_serializer")
@pytest.mark.parametrize("visibility,self_enrollment,relation", MATRIX, ids=_matrix_id)
def test_course_list_follows_visibility(visibility, self_enrollment, relation):
    """catalogs/<id>/courses/ answers for whoever can open the catalog, 404 for everyone else."""
    catalog, user = _make(visibility, self_enrollment, relation)
    course = CourseOverview.objects.create()
    CatalogCourse.objects.create(catalog=catalog, course_overview=course, position=0)

    response = _client(user).get(f"/api/v1/catalogs/{catalog.id}/courses/")

    if _expected_opens(visibility, relation):
        assert response.status_code == 200, response.data
        listed = {item["course_overview"] for item in _results(response)}
        assert listed == {course.id}, f"the course list is {listed}, expected {{{course.id}}}"
    else:
        assert response.status_code == 404, f"{visibility}, {relation}: {response.status_code} {response.data}"


@pytest.mark.usefixtures("course_list_serializer")
def test_course_detail_and_enroll_follow_visibility():
    """The course detail and course enroll of a catalog the user cannot open answer 404."""
    catalog = make_catalog(visibility=INVITATION_ONLY)
    course = CourseOverview.objects.create()
    CatalogCourse.objects.create(catalog=catalog, course_overview=course, position=0)
    client = _client(make_user())

    detail = client.get(f"/api/v1/catalogs/{catalog.id}/courses/{course.id}/")
    enroll = client.post(f"/api/v1/catalogs/{catalog.id}/courses/{course.id}/enroll/")

    assert detail.status_code == 404, detail.data
    assert enroll.status_code == 404, enroll.data


@pytest.mark.usefixtures("course_list_serializer")
def test_course_list_of_unknown_catalog_is_404():
    """An unknown id, or one that is not a UUID, answers 404 instead of an empty list or an error."""
    client = _client(make_user())

    assert client.get("/api/v1/catalogs/0b6bf4f4-e3ee-4a31-8212-4fb4c229385c/courses/").status_code == 404
    assert client.get("/api/v1/catalogs/not-a-uuid/courses/").status_code == 404


@pytest.mark.usefixtures("course_list_serializer")
def test_staff_can_list_the_courses_of_any_catalog():
    """Staff can open every catalog, so they get the courses of an Invitation only one."""
    catalog = make_catalog(visibility=INVITATION_ONLY)

    response = _client(make_user(is_staff=True)).get(f"/api/v1/catalogs/{catalog.id}/courses/")

    assert response.status_code == 200, response.data


# ---------------------------------------------------------------------------
# Joining: POST catalogs/<id>/enroll/
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("visibility,self_enrollment,relation", MATRIX, ids=_matrix_id)
def test_join(visibility, self_enrollment, relation):
    """
    Joining needs an invitation, or Self Enrollment on a Public or Link only catalog.

    A user who cannot open the catalog gets 404, a user who can open it but needs an invitation
    403 invitation_required. A learner's request changes nothing and answers 200 with an empty body:
    enroll_user_in_catalog returns (does not raise) its "already enrolled" error, as before #1152.
    """
    catalog, user = _make(visibility, self_enrollment, relation)

    response = _client(user).post(f"/api/v1/catalogs/{catalog.id}/enroll/")

    label = f"{visibility}, self enrollment {self_enrollment}, {relation}"
    if relation == LEARNER:
        assert response.status_code == 200, f"{label}: {response.status_code} {response.data}"
        assert _is_active_learner(user, catalog), f"{label}: the learner is no longer active"
    elif not _expected_opens(visibility, relation):
        assert response.status_code == 404, f"{label}: {response.status_code} {response.data}"
        assert not _is_active_learner(user, catalog), f"{label}: joined a catalog it cannot open"
    elif relation == INVITED or self_enrollment:
        assert response.status_code == 200, f"{label}: {response.status_code} {response.data}"
        assert _is_active_learner(user, catalog), f"{label}: 200 but the user is not a learner"
    else:
        assert response.status_code == 403, f"{label}: {response.status_code} {response.data}"
        assert response.data["code"] == "invitation_required", f"{label}: {response.data}"
        assert not _is_active_learner(user, catalog), f"{label}: joined without an invitation"


@pytest.mark.parametrize("relation", [NONE, INVITED])
@pytest.mark.parametrize(
    "dates,blocker",
    [
        ((timedelta(days=1), timedelta(days=30)), JoinBlocker.NOT_STARTED),
        ((timedelta(days=-30), timedelta(days=-1)), JoinBlocker.ENDED),
    ],
    ids=["not_started", "ended"],
)
def test_availability_dates_still_apply(relation, dates, blocker):
    """Outside its dates a catalog cannot be joined, with self enrollment or an invitation."""
    now = timezone.now()
    catalog, user = _make(
        LINK_ONLY, True, relation,
        available_start_date=now + dates[0], available_end_date=now + dates[1],
    )

    opened = _by_link(user, catalog)
    joined = _client(user).post(f"/api/v1/catalogs/{catalog.id}/enroll/")

    assert opened.data["join_blocker"] == blocker, opened.data
    assert opened.data["can_join"] is False, opened.data
    assert joined.status_code == 400, joined.data
    assert joined.data["code"] == "catalog_unavailable", joined.data
    assert not _is_active_learner(user, catalog), "joined a catalog outside its dates"


@pytest.mark.parametrize("relation", [NONE, INVITED])
def test_user_limit_still_applies(relation):
    """A full catalog cannot be joined, with self enrollment or an invitation."""
    catalog, user = _make(LINK_ONLY, True, relation, user_limit=1)
    _make_learner_of(catalog)

    opened = _by_link(user, catalog)
    joined = _client(user).post(f"/api/v1/catalogs/{catalog.id}/enroll/")

    assert opened.data["join_blocker"] == JoinBlocker.USER_LIMIT_REACHED, opened.data
    assert joined.status_code == 409, joined.data
    assert joined.data["code"] == "user_limit_reached", joined.data
    assert not _is_active_learner(user, catalog), "joined a full catalog"


def test_dates_are_reported_before_the_missing_invitation():
    """An ended catalog says "ended", not "invitation required": an invitation would not help."""
    now = timezone.now()
    catalog, user = _make(
        PUBLIC, False, NONE, available_start_date=now - timedelta(days=30), available_end_date=now - timedelta(days=1)
    )

    assert _by_link(user, catalog).data["join_blocker"] == JoinBlocker.ENDED


def _make_learner_of(catalog):
    user = make_user()
    invitation = make_invitation(catalog, user=user, invite_email=user.email, accepted_at=timezone.now())
    return make_learner(catalog, user, invitation)


def test_join_error_is_translated_to_pt_pt():
    """The invitation_required message uses the package's pt_PT catalog."""
    catalog, user = _make(PUBLIC, False, NONE)

    with translation.override("pt-pt"):
        response = _client(user).post(f"/api/v1/catalogs/{catalog.id}/enroll/")

    assert response.status_code == 403, response.data
    assert response.data["detail"] == "É necessário um convite para aderir a este catálogo.", response.data


# ---------------------------------------------------------------------------
# An Invitation only catalog with Self Enrollment on, saved without validation
# ---------------------------------------------------------------------------


def test_invalid_row_behaves_as_invitation_only_without_self_enrollment():
    """If such a row exists anyway (saved without clean), self enrollment is ignored everywhere."""
    catalog, user = _make(INVITATION_ONLY, True, NONE)
    client = _client(user)

    assert catalog.allows_self_enrollment is False
    assert catalog.slug not in {item["slug"] for item in _results(client.get("/api/v1/catalogs/"))}
    assert _by_link(user, catalog).status_code == 404
    assert client.post(f"/api/v1/catalogs/{catalog.id}/enroll/").status_code == 404
    assert not _is_active_learner(user, catalog)


def test_invalid_row_can_still_be_joined_with_an_invitation():
    catalog, user = _make(INVITATION_ONLY, True, INVITED)

    response = _client(user).post(f"/api/v1/catalogs/{catalog.id}/enroll/")

    assert response.status_code == 200, response.data
    assert _is_active_learner(user, catalog)


# ---------------------------------------------------------------------------
# The rule: Invitation only cannot have Self Enrollment on
# ---------------------------------------------------------------------------

SELF_ENROLLMENT_ERROR = "Self Enrollment cannot be turned on for an Invitation only catalog."


@pytest.mark.parametrize(
    "visibility,self_enrollment,valid",
    [
        (PUBLIC, True, True),
        (PUBLIC, False, True),
        (LINK_ONLY, True, True),
        (LINK_ONLY, False, True),
        (INVITATION_ONLY, False, True),
        (INVITATION_ONLY, True, False),
    ],
    ids=_matrix_id,
)
def test_model_clean(visibility, self_enrollment, valid):
    """Model validation rejects only Invitation only with Self Enrollment on, on is_self_enrollment."""
    catalog = make_catalog()
    catalog.visibility = visibility
    catalog.is_self_enrollment = self_enrollment

    if valid:
        catalog.full_clean()
    else:
        with pytest.raises(ValidationError) as error:
            catalog.full_clean()
        assert error.value.message_dict == {"is_self_enrollment": [SELF_ENROLLMENT_ERROR]}, error.value


def test_new_catalogs_are_invitation_only():
    catalog = PartnerCatalog(name="New")

    assert catalog.visibility == INVITATION_ONLY
    assert catalog.is_self_enrollment is False


def _admin_form(catalog, **changes):
    """Bind the PartnerCatalog admin change form to the catalog's current values plus changes."""
    request = RequestFactory().post("/admin/")
    request.user = make_user(is_staff=True, is_superuser=True)
    form_class = PartnerCatalogAdmin(PartnerCatalog, AdminSite()).get_form(request, catalog)
    data = {
        "name": catalog.name,
        "partner": catalog.partner_id,
        "course_enrollments_limit": catalog.course_enrollments_limit,
        "user_limit": catalog.user_limit,
        "available_start_date_0": catalog.available_start_date.strftime("%Y-%m-%d"),
        "available_start_date_1": catalog.available_start_date.strftime("%H:%M:%S"),
        "available_end_date_0": catalog.available_end_date.strftime("%Y-%m-%d"),
        "available_end_date_1": catalog.available_end_date.strftime("%H:%M:%S"),
        "visibility": catalog.visibility,
    }
    if catalog.is_self_enrollment:
        data["is_self_enrollment"] = "on"
    data.update(changes)
    if data.get("is_self_enrollment") is False:
        del data["is_self_enrollment"]
    return form_class(data=data, instance=catalog)


def test_admin_rejects_self_enrollment_on_invitation_only():
    """The admin form shows the rule's error on the Self Enrollment field."""
    catalog = make_catalog(visibility=INVITATION_ONLY)

    form = _admin_form(catalog, is_self_enrollment="on")

    assert not form.is_valid(), "the admin accepted Self Enrollment on an Invitation only catalog"
    assert form.errors.get("is_self_enrollment") == [SELF_ENROLLMENT_ERROR], form.errors


def test_admin_saves_visibility():
    """The admin form has the visibility field and saves a valid combination."""
    catalog = make_catalog(visibility=INVITATION_ONLY)

    form = _admin_form(catalog, visibility=LINK_ONLY, is_self_enrollment="on")

    assert form.is_valid(), form.errors
    form.save()
    catalog.refresh_from_db()
    assert (catalog.visibility, catalog.is_self_enrollment) == (LINK_ONLY, True)


def _patch(user, catalog, data):
    return _client(user).patch(f"/api/v1/manage/catalogs/{catalog.id}/", data)


@pytest.mark.parametrize(
    "initial,data",
    [
        ({"visibility": INVITATION_ONLY}, {"is_self_enrollment": True}),
        ({"visibility": LINK_ONLY, "is_self_enrollment": True}, {"visibility": INVITATION_ONLY}),
        ({"visibility": PUBLIC}, {"visibility": INVITATION_ONLY, "is_self_enrollment": True}),
    ],
    ids=["turn_on_self_enrollment", "switch_to_invitation_only", "both_at_once"],
)
def test_manager_api_rejects_self_enrollment_on_invitation_only(initial, data):
    """Staff get a 400 on is_self_enrollment for any request that ends in the forbidden pair."""
    catalog = make_catalog(**initial)

    response = _patch(make_user(is_staff=True), catalog, data)

    assert response.status_code == 400, response.data
    assert response.data == {"is_self_enrollment": [SELF_ENROLLMENT_ERROR]}, response.data
    catalog.refresh_from_db()
    assert not (catalog.visibility == INVITATION_ONLY and catalog.is_self_enrollment), "the forbidden pair was saved"


def test_manager_api_error_is_translated_to_pt_pt():
    catalog = make_catalog(visibility=INVITATION_ONLY)

    with translation.override("pt-pt"):
        response = _patch(make_user(is_staff=True), catalog, {"is_self_enrollment": True})

    assert response.data == {
        "is_self_enrollment": ["A autoinscrição não pode ser ativada num catálogo só por convite."]
    }, response.data


def test_manager_api_accepts_invitation_only_with_self_enrollment_turned_off():
    """Switching to Invitation only works when Self Enrollment is turned off in the same request."""
    catalog = make_catalog(visibility=LINK_ONLY, is_self_enrollment=True)

    response = _patch(make_user(is_staff=True), catalog, {"visibility": INVITATION_ONLY, "is_self_enrollment": False})

    assert response.status_code == 200, response.data
    assert response.data["visibility"] == INVITATION_ONLY, response.data
    catalog.refresh_from_db()
    assert (catalog.visibility, catalog.is_self_enrollment) == (INVITATION_ONLY, False)


def test_manager_api_create_defaults_to_invitation_only():
    """A catalog created by staff without visibility is Invitation only, so Self Enrollment is refused."""
    partner_catalog = make_catalog()
    staff = make_user(is_staff=True)
    now = timezone.now()
    data = {
        "name": "Created",
        "partner": partner_catalog.partner_id,
        "available_start_date": now.isoformat(),
        "available_end_date": (now + timedelta(days=1)).isoformat(),
    }
    client = _client(staff)

    refused = client.post("/api/v1/manage/catalogs/", {**data, "is_self_enrollment": True})
    created = client.post("/api/v1/manage/catalogs/", data)

    assert refused.status_code == 400, refused.data
    assert refused.data == {"is_self_enrollment": [SELF_ENROLLMENT_ERROR]}, refused.data
    assert created.status_code == 201, created.data
    assert created.data["visibility"] == INVITATION_ONLY, created.data


def test_manager_api_rejects_unknown_visibility():
    response = _patch(make_user(is_staff=True), make_catalog(), {"visibility": "secret"})

    assert response.status_code == 400, response.data
    assert "visibility" in response.data, response.data


def test_only_staff_can_change_visibility():
    """A catalog manager reads visibility but cannot change it, as with Self Enrollment."""
    catalog = make_catalog(visibility=INVITATION_ONLY)
    manager = make_user()
    CatalogManager.objects.create(catalog=catalog, user=manager)

    read = _client(manager).get(f"/api/v1/manage/catalogs/{catalog.id}/")
    write = _patch(manager, catalog, {"visibility": PUBLIC, "is_self_enrollment": True})

    assert read.status_code == 200, read.data
    assert read.data["visibility"] == INVITATION_ONLY, read.data
    assert write.status_code == 200, write.data
    catalog.refresh_from_db()
    assert (catalog.visibility, catalog.is_self_enrollment) == (INVITATION_ONLY, False), (
        "a catalog manager changed visibility or self enrollment"
    )

    staff_write = _patch(make_user(is_staff=True), catalog, {"visibility": PUBLIC})
    assert staff_write.status_code == 200, staff_write.data
    catalog.refresh_from_db()
    assert catalog.visibility == PUBLIC, "staff could not change visibility"


# ---------------------------------------------------------------------------
# Data migration
# ---------------------------------------------------------------------------

_DATA_MIGRATION = importlib.import_module("partner_catalog.migrations.0014_set_partnercatalog_visibility")


def test_data_migration_sets_visibility_from_self_enrollment():
    """Self-enrollment catalogs become Link only and the others Invitation only, whatever they held before."""
    self_enrollment = make_catalog(is_self_enrollment=True, visibility=PUBLIC)
    no_self_enrollment = make_catalog(is_self_enrollment=False, visibility=PUBLIC)
    default = make_catalog(is_self_enrollment=True)  # the column default, as right after 0013

    _DATA_MIGRATION.set_visibility_from_self_enrollment(django_apps, None)
    _DATA_MIGRATION.set_visibility_from_self_enrollment(django_apps, None)  # running it twice is harmless

    found = {
        catalog.pk: PartnerCatalog.objects.values_list("visibility", "is_self_enrollment").get(pk=catalog.pk)
        for catalog in (self_enrollment, no_self_enrollment, default)
    }
    assert found == {
        self_enrollment.pk: (LINK_ONLY, True),
        no_self_enrollment.pk: (INVITATION_ONLY, False),
        default.pk: (LINK_ONLY, True),
    }, found


def test_data_migration_values_are_the_model_values():
    """The migration hard-codes the stored values; they must stay the model's choices."""
    assert {_DATA_MIGRATION.PUBLIC, _DATA_MIGRATION.LINK_ONLY, _DATA_MIGRATION.INVITATION_ONLY} == set(
        Visibility.values
    )


def test_data_migration_is_reversible_and_keeps_self_enrollment():
    """The reverse step is a no-op: is_self_enrollment, all the old code reads, is never changed."""
    operation = _DATA_MIGRATION.Migration.operations[0]
    catalog = make_catalog(is_self_enrollment=True, visibility=LINK_ONLY)

    assert operation.reversible, "the data migration cannot be reversed"
    operation.reverse_code(django_apps, None)

    catalog.refresh_from_db()
    assert (catalog.visibility, catalog.is_self_enrollment) == (LINK_ONLY, True)
