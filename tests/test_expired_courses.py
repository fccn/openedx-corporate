"""
Tests for hiding and rejecting ended course runs when courses are added to a catalog.

A run has ended when its end date is before now. Runs with no end date, or ending now or later,
are still offered. "Now" is frozen by patching the clock read by ended_course_runs.
"""

# pylint: disable=redefined-outer-name

from datetime import datetime, timedelta

import pytest
from django.utils import translation
from rest_framework.test import APIRequestFactory, force_authenticate

from partner_catalog.api.v1.views import CatalogCourseViewSet, PartnerCatalogViewSet
from partner_catalog.models import BaseCatalog, BaseCatalogCourse, CatalogCourse
from partner_catalog.services.catalog_courses import CourseOverview
from tests.factories import make_catalog, make_user

pytestmark = pytest.mark.django_db

# Naive, like timezone.now() under the test settings (USE_TZ is off).
NOW = datetime(2026, 6, 15, 12, 0)
PATCH_NOW = "partner_catalog.services.catalog_courses.now"


@pytest.fixture(autouse=True)
def frozen_now(mocker):
    """Freeze the clock that decides whether a run has ended."""
    return mocker.patch(PATCH_NOW, return_value=NOW)


@pytest.fixture
def catalog():
    return make_catalog()


@pytest.fixture
def staff():
    return make_user(is_staff=True)


def _runs(org, in_base_catalog=False):
    """Create one run per end-date case, in the partner's offering (org) and optionally the base catalog."""
    runs = {
        "ended": CourseOverview.objects.create(display_name="Ended", org=org, end=NOW - timedelta(days=1)),
        "future": CourseOverview.objects.create(display_name="Future", org=org, end=NOW + timedelta(days=1)),
        "no_end": CourseOverview.objects.create(display_name="No end", org=org, end=None),
        "ends_now": CourseOverview.objects.create(display_name="Ends now", org=org, end=NOW),
    }
    if in_base_catalog:
        base_catalog = BaseCatalog.get_instance()
        for run in runs.values():
            BaseCatalogCourse.objects.create(base_catalog=base_catalog, course_overview=run)
    return runs


def _available(catalog, user):
    """Call GET manage/catalogs/{pk}/available_courses/ and return the course ids of each tab."""
    request = APIRequestFactory().get(f"/api/v1/manage/catalogs/{catalog.pk}/available_courses/")
    force_authenticate(request, user=user)
    response = PartnerCatalogViewSet.as_view({"get": "available_courses"})(request, pk=str(catalog.pk))
    assert response.status_code == 200, response.data
    return {tab: {course["id"] for course in response.data[tab]} for tab in ("base", "organization")}


def _add(catalog, user, course_ids):
    """Call POST manage/catalogs/{pk}/add_courses/."""
    request = APIRequestFactory().post(
        f"/api/v1/manage/catalogs/{catalog.pk}/add_courses/", {"course_ids": course_ids}, format="json"
    )
    force_authenticate(request, user=user)
    return PartnerCatalogViewSet.as_view({"post": "add_courses"})(request, pk=str(catalog.pk))


def _error(response):
    """Return the course_ids error of a 400 response: one string, the shape of the other add_courses errors."""
    error = response.data["course_ids"]
    assert isinstance(error, str), f"expected a single course_ids message, got {error!r}"
    return str(error)


# ---------------------------------------------------------------------------
# available_courses
# ---------------------------------------------------------------------------


def test_base_tab_hides_ended_runs(catalog, staff):
    """The base catalog tab offers future, open-ended and ending-now runs, and not ended ones."""
    runs = _runs(org="other-org", in_base_catalog=True)

    base = _available(catalog, staff)["base"]

    assert runs["ended"].id not in base, f"an ended run is offered in the base tab: {base}"
    expected = {runs["future"].id, runs["no_end"].id, runs["ends_now"].id}
    assert expected <= base, f"runs that have not ended are missing from the base tab: {expected - base}"


def test_organization_tab_hides_ended_runs(catalog, staff):
    """The organization tab offers future, open-ended and ending-now runs, and not ended ones."""
    runs = _runs(org=catalog.partner.organization.short_name)

    organization = _available(catalog, staff)["organization"]

    assert runs["ended"].id not in organization, f"an ended run is offered in the organization tab: {organization}"
    expected = {runs["future"].id, runs["no_end"].id, runs["ends_now"].id}
    assert expected <= organization, (
        f"runs that have not ended are missing from the organization tab: {expected - organization}"
    )


def test_run_is_hidden_once_the_clock_passes_its_end(catalog, staff, frozen_now):
    """The same run is offered before its end date and hidden after it."""
    run = CourseOverview.objects.create(
        display_name="Soon", org=catalog.partner.organization.short_name, end=NOW + timedelta(hours=1)
    )

    assert run.id in _available(catalog, staff)["organization"], "a run that has not ended yet is hidden"

    frozen_now.return_value = NOW + timedelta(hours=2)

    assert run.id not in _available(catalog, staff)["organization"], "a run is still offered after its end date"


def test_ended_run_already_in_the_catalog_stays_in_the_courses_tab(catalog, staff):
    """A run that ended while in the catalog is still listed by the catalog's courses endpoint."""
    runs = _runs(org=catalog.partner.organization.short_name)
    CatalogCourse.objects.create(catalog=catalog, course_overview=runs["ended"], position=0)

    request = APIRequestFactory().get(f"/api/v1/manage/catalogs/{catalog.pk}/courses/")
    force_authenticate(request, user=staff)
    response = CatalogCourseViewSet.as_view({"get": "list"})(request, catalog_pk=str(catalog.pk))

    assert response.status_code == 200, response.data
    results = response.data.get("results", response.data) if isinstance(response.data, dict) else response.data
    listed = {course["course_run"]["id"] for course in results}
    assert runs["ended"].id in listed, f"the ended run disappeared from the courses tab: {listed}"


# ---------------------------------------------------------------------------
# add_courses
# ---------------------------------------------------------------------------


def test_add_courses_rejects_an_ended_run(catalog, staff):
    """Adding an ended run returns 400 with a message that names it, and adds nothing."""
    runs = _runs(org=catalog.partner.organization.short_name)

    response = _add(catalog, staff, [runs["ended"].id])

    assert response.status_code == 400, response.data
    message = _error(response)
    assert "have already ended cannot be added" in message, f"unexpected error message: {message!r}"
    assert str(runs["ended"].id) in message, f"the error does not name the ended run: {message!r}"
    assert not CatalogCourse.objects.filter(catalog=catalog).exists(), "an ended run was added to the catalog"


def test_add_courses_with_one_ended_run_adds_none(catalog, staff):
    """The request is all or nothing: one ended run makes the whole request fail."""
    runs = _runs(org=catalog.partner.organization.short_name)

    response = _add(catalog, staff, [runs["future"].id, runs["ended"].id])

    assert response.status_code == 400, response.data
    message = _error(response)
    assert str(runs["ended"].id) in message, f"the error does not name the ended run: {message!r}"
    assert str(runs["future"].id) not in message, f"the error names a run that has not ended: {message!r}"
    added = set(CatalogCourse.objects.filter(catalog=catalog).values_list("course_overview_id", flat=True))
    assert not added, f"runs were added although the request failed: {added}"


def test_add_courses_accepts_runs_that_have_not_ended(catalog, staff):
    """Future, open-ended and ending-now runs are added."""
    runs = _runs(org=catalog.partner.organization.short_name)
    expected = {runs["future"].id, runs["no_end"].id, runs["ends_now"].id}

    response = _add(catalog, staff, sorted(expected))

    assert response.status_code == 201, response.data
    added = set(CatalogCourse.objects.filter(catalog=catalog).values_list("course_overview_id", flat=True))
    assert added == expected, f"added {added}, expected {expected}"


def test_add_courses_error_is_translated_to_pt_pt(catalog, staff):
    """The ended-run error uses the package's pt_PT catalog when that language is active."""
    runs = _runs(org=catalog.partner.organization.short_name)

    with translation.override("pt-pt"):
        response = _add(catalog, staff, [runs["ended"].id])

    assert response.status_code == 400, response.data
    message = _error(response)
    assert message == f"Não é possível adicionar ao catálogo cursos que já terminaram: {runs['ended'].id}", (
        f"the error is not the pt_PT translation: {message!r}"
    )
