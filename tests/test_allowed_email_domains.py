"""
Tests for the allowed email domains of a catalog (fccn/nau-technical#1230).

When a catalog has allowed email domains, a user without an invitation can only join it (self
enrollment) if their email address is at one of them and their account is activated. A catalog
without allowed email domains can be self-enrolled by anyone, and invitations are not affected.
"""

import importlib
import logging
from datetime import timedelta
from types import SimpleNamespace

import pytest
from django.apps import apps as django_apps
from django.contrib.admin.sites import AdminSite
from django.core.exceptions import ValidationError
from django.test import RequestFactory
from django.urls import resolve
from django.utils import timezone, translation
from rest_framework.test import APIRequestFactory, force_authenticate

# Imported before the test database is created, so that the certificate model the manager API counts
# with (the test backend's) gets a table when this module runs alone.
import partner_catalog.services.certificates  # noqa: F401  pylint: disable=unused-import
from partner_catalog.admin import CatalogEmailDomainInline
from partner_catalog.helpers.email import EMAIL_DOMAIN_RE, clean_email_domain, get_email_domain
from partner_catalog.models import (
    CatalogEmailDomain,
    CatalogLearner,
    CatalogLearnerInvitation,
    CatalogManager,
    PartnerCatalog,
)
from partner_catalog.policies.catalogs import JoinBlocker, self_enrollment_email_blocker
from tests.factories import make_catalog, make_invitation, make_learner, make_user

pytestmark = pytest.mark.django_db

Visibility = PartnerCatalog.Visibility


class _Client:
    """
    Call the API through the URL configuration, without the middleware.

    The test settings list the session middleware after the authentication one, so the full
    request stack (APIClient) cannot run; resolving the path still tests the routes.
    """

    def __init__(self, user):
        self.user = user

    def _call(self, method, path, data=None):
        """Build the request, authenticate it and run the view the path resolves to."""
        request = getattr(APIRequestFactory(), method)(path, data, format="json")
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


def _catalog(domains=(), **kwargs):
    """A Link only catalog with self enrollment, inside its dates, with the given allowed email domains."""
    kwargs.setdefault("visibility", Visibility.LINK_ONLY)
    kwargs.setdefault("is_self_enrollment", True)
    catalog = make_catalog(**kwargs)
    for domain in domains:
        CatalogEmailDomain.objects.create(catalog=catalog, domain=domain)
    return catalog


def _user(email, is_active=True):
    """A user with the given email; is_active=False is a registered user who has not activated the account."""
    user = make_user(email=email)
    if not is_active:
        user.is_active = False
        user.save()
    return user


def _join(user, catalog):
    return _Client(user).post(f"/api/v1/catalogs/{catalog.id}/enroll/")


def _open(user, catalog):
    org = catalog.partner.organization.short_name
    return _Client(user).get(f"/api/v1/catalogs/by-link/{org}/{catalog.slug}/")


def _patch(user, catalog, data):
    return _Client(user).patch(f"/api/v1/manage/catalogs/{catalog.id}/", data)


def _is_active_learner(user, catalog):
    return CatalogLearner.objects.filter(user=user, catalog=catalog, active=True).exists()


def _domains(catalog):
    return list(CatalogEmailDomain.objects.filter(catalog=catalog).values_list("domain", flat=True))


# ---------------------------------------------------------------------------
# Domain format
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("value", ["@empresa.com", "empresa.com", " @Empresa.COM ", "EMPRESA.com"])
def test_domain_is_stored_lowercase_and_without_at(value):
    """The help text shows "@empresa.com"; "empresa.com" is the same domain."""
    assert clean_email_domain(value) == "empresa.com"


@pytest.mark.parametrize(
    "value",
    [
        "",
        "@",
        "empresa",
        r".*@empresa\.com",
        "^@empresa.com$",
        "ana@empresa.com",
        "*.empresa.com",
        "empresa..com",
        "-empresa.com",
        "empresa.com.",
        "1.2.3.4",
        "empresa .com",
        "empresa.com, outra.pt",
    ],
)
def test_values_that_are_not_domains_are_refused(value):
    """Patterns, addresses, bare words and lists are not domains."""
    with pytest.raises(ValidationError, match="is not an email domain"):
        clean_email_domain(value)


def test_model_cleans_the_domain_on_save():
    catalog = _catalog()

    email_domain = CatalogEmailDomain.objects.create(catalog=catalog, domain=" @Empresa.com")

    assert email_domain.domain == "empresa.com"


def test_model_refuses_a_pattern():
    with pytest.raises(ValidationError):
        CatalogEmailDomain.objects.create(catalog=_catalog(), domain=r".*@empresa\.com")


@pytest.mark.parametrize("email,domain", [
    ("ana@empresa.com", "empresa.com"),
    (" Ana@Empresa.COM ", "empresa.com"),
    ("a@b@empresa.com", "empresa.com"),
    ("no-at-sign", ""),
    ("", ""),
    (None, ""),
])
def test_email_domain_of_an_address(email, domain):
    assert get_email_domain(email) == domain


@pytest.mark.parametrize("typed", ["@empresa.com", "empresa.com"])
@pytest.mark.parametrize(
    "email,allowed",
    [
        ("ana@empresa.com", True),
        ("ANA@EMPRESA.COM", True),
        ("ana@outra.pt", False),
        ("ana@empresa.com.br", False),
        ("ana@lisboa.empresa.com", False),
        ("ana@xempresa.com", False),
    ],
)
def test_domain_matches_the_addresses_of_that_domain_only(typed, email, allowed):
    """The same domain, whatever the case; subdomains and look-alikes are other domains."""
    catalog = _catalog(domains=[typed])

    blocker = self_enrollment_email_blocker(user=_user(email), catalog=catalog)

    expected = None if allowed else JoinBlocker.EMAIL_DOMAIN_NOT_ALLOWED
    assert blocker == expected, (typed, email, blocker)


def test_any_of_several_domains_is_allowed():
    catalog = _catalog(domains=["empresa.com", "outra.pt"])

    assert self_enrollment_email_blocker(user=_user("ana@outra.pt"), catalog=catalog) is None


# ---------------------------------------------------------------------------
# Joining: POST catalogs/<id>/enroll/ and join_blocker
# ---------------------------------------------------------------------------


def test_allowed_email_joins():
    catalog = _catalog(domains=["empresa.com"])
    user = _user("ana@empresa.com")

    opened = _open(user, catalog)
    joined = _join(user, catalog)

    assert (opened.data["join_blocker"], opened.data["can_join"]) == (None, True), opened.data
    assert joined.status_code == 200, joined.data
    assert _is_active_learner(user, catalog)


def test_email_outside_the_domains_cannot_join_and_nothing_is_created():
    catalog = _catalog(domains=["empresa.com"])
    user = _user("ana@outra.pt")

    opened = _open(user, catalog)
    joined = _join(user, catalog)

    assert opened.data["join_blocker"] == JoinBlocker.EMAIL_DOMAIN_NOT_ALLOWED, opened.data
    assert opened.data["can_join"] is False, opened.data
    assert joined.status_code == 403, joined.data
    assert joined.data["code"] == "email_domain_not_allowed", joined.data
    assert not CatalogLearnerInvitation.objects.filter(catalog=catalog).exists(), "an invitation was created"
    assert not CatalogLearner.objects.filter(catalog=catalog).exists(), "a learner was created"


@pytest.mark.parametrize("is_active", [True, False])
def test_catalog_without_domains_can_be_self_enrolled_by_anyone(is_active):
    """No allowed email domains: no limit, activated account or not, as before."""
    catalog = _catalog()
    user = _user("ana@outra.pt", is_active=is_active)

    assert _open(user, catalog).data["join_blocker"] is None
    assert _join(user, catalog).status_code == 200
    assert _is_active_learner(user, catalog)


def test_clearing_the_domains_lifts_the_limit():
    catalog = _catalog(domains=["empresa.com"])
    user = _user("ana@outra.pt")
    staff = make_user(is_staff=True)

    assert _join(user, catalog).status_code == 403
    cleared = _patch(staff, catalog, {"allowed_email_domains": []})
    joined = _join(user, catalog)

    assert cleared.status_code == 200, cleared.data
    assert cleared.data["allowed_email_domains"] == [], cleared.data
    assert joined.status_code == 200, joined.data
    assert _is_active_learner(user, catalog)


def test_account_must_be_activated_to_self_enroll_with_domains():
    """The LMS logs a new user in before they confirm their email: the domain is only proven by activation."""
    catalog = _catalog(domains=["empresa.com"])
    user = _user("ana@empresa.com", is_active=False)

    opened = _open(user, catalog)
    joined = _join(user, catalog)

    assert opened.data["join_blocker"] == JoinBlocker.ACCOUNT_NOT_ACTIVATED, opened.data
    assert joined.status_code == 403, joined.data
    assert joined.data["code"] == "account_not_activated", joined.data
    assert not CatalogLearnerInvitation.objects.filter(catalog=catalog).exists(), "an invitation was created"


def test_domain_is_reported_before_the_activation():
    """Activating the account would not help an email outside the domains."""
    catalog = _catalog(domains=["empresa.com"])
    user = _user("ana@outra.pt", is_active=False)

    assert _open(user, catalog).data["join_blocker"] == JoinBlocker.EMAIL_DOMAIN_NOT_ALLOWED
    assert _join(user, catalog).data["code"] == "email_domain_not_allowed"


@pytest.mark.parametrize("is_active", [True, False])
def test_invited_user_joins_whatever_their_email(is_active):
    """Invitations are not affected by the allowed email domains, nor by the activation."""
    catalog = _catalog(domains=["empresa.com"])
    user = _user("ana@outra.pt", is_active=is_active)
    make_invitation(catalog, invite_email=user.email)

    opened = _open(user, catalog)
    joined = _join(user, catalog)

    assert opened.data["join_blocker"] is None, opened.data
    assert joined.status_code == 200, joined.data
    assert _is_active_learner(user, catalog)


def test_learner_outside_the_domains_stays_a_learner():
    """The domains only limit joining: an existing learner is not removed."""
    catalog = _catalog(domains=["empresa.com"])
    user = _user("ana@outra.pt")
    invitation = make_invitation(catalog, user=user, invite_email=user.email, accepted_at=timezone.now())
    make_learner(catalog, user, invitation)

    assert _open(user, catalog).data["join_blocker"] == JoinBlocker.ALREADY_JOINED
    assert _is_active_learner(user, catalog)


def test_domains_do_not_open_self_enrollment():
    """Without self enrollment an invitation is still needed, even for an email at an allowed domain."""
    catalog = _catalog(domains=["empresa.com"], visibility=Visibility.PUBLIC, is_self_enrollment=False)
    user = _user("ana@empresa.com")

    assert _open(user, catalog).data["join_blocker"] == JoinBlocker.INVITATION_REQUIRED
    assert _join(user, catalog).data["code"] == "invitation_required"


def test_dates_are_reported_before_the_domain():
    """An ended catalog says "ended": an allowed email would not help."""
    now = timezone.now()
    catalog = _catalog(
        domains=["empresa.com"],
        available_start_date=now - timedelta(days=30),
        available_end_date=now - timedelta(days=1),
    )

    assert _open(_user("ana@outra.pt"), catalog).data["join_blocker"] == JoinBlocker.ENDED


def test_domain_is_reported_before_the_user_limit():
    """A free seat would not help an email outside the domains."""
    catalog = _catalog(domains=["empresa.com"], user_limit=1)
    learner = _user("rui@empresa.com")
    _join(learner, catalog)

    assert _open(_user("ana@outra.pt"), catalog).data["join_blocker"] == JoinBlocker.EMAIL_DOMAIN_NOT_ALLOWED
    assert _open(_user("eva@empresa.com"), catalog).data["join_blocker"] == JoinBlocker.USER_LIMIT_REACHED


@pytest.mark.parametrize(
    "email,is_active,detail",
    [
        (
            "ana@outra.pt",
            True,
            "Só os utilizadores com um endereço de email de um dos domínios autorizados podem aderir a este "
            "catálogo sem convite.",
        ),
        (
            "ana@empresa.com",
            False,
            "Ative a sua conta para aderir a este catálogo: use a ligação do email de ativação que lhe enviámos.",
        ),
    ],
)
def test_join_errors_are_translated_to_pt_pt(email, is_active, detail):
    catalog = _catalog(domains=["empresa.com"])

    with translation.override("pt-pt"):
        response = _join(_user(email, is_active=is_active), catalog)

    assert response.status_code == 403, response.data
    assert response.data["detail"] == detail, response.data


# ---------------------------------------------------------------------------
# Manager API: allowed_email_domains
# ---------------------------------------------------------------------------


def test_manager_api_stores_each_domain_once_as_typed_by_the_help_text():
    catalog = _catalog()

    response = _patch(make_user(is_staff=True), catalog, {
        "allowed_email_domains": ["@Empresa.com", "outra.pt", " empresa.com "],
    })

    assert response.status_code == 200, response.data
    assert response.data["allowed_email_domains"] == ["empresa.com", "outra.pt"], response.data
    assert "email_regexes" not in response.data
    assert _domains(catalog) == ["empresa.com", "outra.pt"]


def test_catalog_manager_can_edit_the_domains():
    catalog = _catalog(domains=["empresa.com"])
    manager = make_user()
    CatalogManager.objects.create(catalog=catalog, user=manager)

    response = _patch(manager, catalog, {"allowed_email_domains": ["outra.pt"]})

    assert response.status_code == 200, response.data
    assert _domains(catalog) == ["outra.pt"]


def test_manager_api_refuses_a_value_that_is_not_a_domain_and_changes_nothing():
    catalog = _catalog(domains=["empresa.com"], name="Before")

    response = _patch(make_user(is_staff=True), catalog, {
        "name": "After",
        "allowed_email_domains": ["outra.pt", r".*@outra\.pt"],
    })

    assert response.status_code == 400, response.data
    assert list(response.data) == ["allowed_email_domains"], response.data
    assert "is not an email domain" in str(response.data["allowed_email_domains"][0]), response.data
    catalog.refresh_from_db()
    assert (catalog.name, _domains(catalog)) == ("Before", ["empresa.com"])


def test_manager_api_keeps_the_domains_when_the_field_is_not_sent():
    catalog = _catalog(domains=["empresa.com"])

    response = _patch(make_user(is_staff=True), catalog, {"name": "Renamed"})

    assert response.status_code == 200, response.data
    assert response.data["allowed_email_domains"] == ["empresa.com"], response.data


def test_manager_api_lists_the_domains():
    catalog = _catalog(domains=["outra.pt", "empresa.com"])

    response = _Client(make_user(is_staff=True)).get(f"/api/v1/manage/catalogs/{catalog.id}/")

    assert response.status_code == 200, response.data
    assert response.data["allowed_email_domains"] == ["empresa.com", "outra.pt"], response.data


def test_manager_api_creates_a_catalog_with_domains():
    existing = make_catalog()
    now = timezone.now()

    response = _Client(make_user(is_staff=True)).post("/api/v1/manage/catalogs/", {
        "name": "Created",
        "partner": existing.partner_id,
        "available_start_date": now.isoformat(),
        "available_end_date": (now + timedelta(days=1)).isoformat(),
        "allowed_email_domains": ["@empresa.com"],
    })

    assert response.status_code == 201, response.data
    assert response.data["allowed_email_domains"] == ["empresa.com"], response.data
    assert _domains(PartnerCatalog.objects.get(pk=response.data["id"])) == ["empresa.com"]


def test_manager_api_error_is_translated_to_pt_pt():
    with translation.override("pt-pt"):
        response = _patch(make_user(is_staff=True), _catalog(), {"allowed_email_domains": ["empresa"]})

    assert response.data == {
        "allowed_email_domains": ["“empresa” não é um domínio de email. Indique um domínio como empresa.com."]
    }, response.data


# ---------------------------------------------------------------------------
# Django Admin inline
# ---------------------------------------------------------------------------


def _admin_formset(catalog, domains):
    """The bound formset of the "Allowed email domains" inline, with one form per domain."""
    request = RequestFactory().get("/")
    request.user = make_user(is_staff=True, is_superuser=True)
    formset_class = CatalogEmailDomainInline(PartnerCatalog, AdminSite()).get_formset(request, catalog)
    data = {
        "email_domains-TOTAL_FORMS": str(len(domains)),
        "email_domains-INITIAL_FORMS": "0",
        "email_domains-MIN_NUM_FORMS": "0",
        "email_domains-MAX_NUM_FORMS": "1000",
    }
    for index, domain in enumerate(domains):
        data[f"email_domains-{index}-domain"] = domain
    return formset_class(data=data, instance=catalog, prefix="email_domains")


def test_admin_inline_saves_the_cleaned_domain():
    catalog = _catalog()
    formset = _admin_formset(catalog, ["@Empresa.com"])

    assert formset.is_valid(), formset.errors
    formset.save()
    assert _domains(catalog) == ["empresa.com"]


def test_admin_inline_refuses_a_pattern():
    formset = _admin_formset(_catalog(), [r".*@empresa\.com"])

    assert not formset.is_valid()
    assert "is not an email domain" in str(formset.errors), formset.errors


def test_admin_inline_reports_two_spellings_of_one_domain():
    """"@empresa.com" and "empresa.com" are the same domain: a duplicate, not a database error."""
    formset = _admin_formset(_catalog(), ["@empresa.com", "empresa.com"])

    assert not formset.is_valid()
    assert formset.non_form_errors(), formset.errors


# ---------------------------------------------------------------------------
# Data migration: email patterns to domains
# ---------------------------------------------------------------------------

_DATA_MIGRATION = importlib.import_module("partner_catalog.migrations.0016_convert_email_regexes_to_domains")


@pytest.mark.parametrize(
    "pattern,domains",
    [
        # What the old field saved for the values typed as its help text showed: they matched nobody.
        ("^@empresa.com$", ["empresa.com"]),
        ("^empresa.com$", ["empresa.com"]),
        # Regular expressions that matched the addresses of a domain.
        (r"^.*@empresa\.com$", ["empresa.com"]),
        (r"^.+@empresa\.com$", ["empresa.com"]),
        (r"^[^@]+@Empresa\.COM$", ["empresa.com"]),
        (r"^[a-z0-9._%+-]+@empresa\.com$", ["empresa.com"]),
        (r"^.{1,64}@empresa\.com$", ["empresa.com"]),
        (r"^.*@sub\.empresa\.com\.br$", ["sub.empresa.com.br"]),
        (r"^.*@empresa\-x\.pt$", ["empresa-x.pt"]),
        # One address: its domain, which still limits joining more than no domain at all.
        (r"^ana@empresa\.com$", ["empresa.com"]),
        # Several domains or addresses in one value: each domain.
        ("^@empresa.com, @outra.pt$", ["empresa.com", "outra.pt"]),
        ("^@empresa.com @outra.pt$", ["empresa.com", "outra.pt"]),
        ("^@empresa.com;@outra.pt;@empresa.com$", ["empresa.com", "outra.pt"]),
        ("^ana@empresa.com, rui@outra.pt$", ["empresa.com", "outra.pt"]),
        # No domain.
        (r"^.*@(empresa|outra)\.pt$", None),
        (r"^.*@empresa\.com|.*@outra\.pt$", None),
        (r"^.*empresa\.com$", None),
        (r"^.*@.*\.empresa\.pt$", None),
        (r"^.*@.+$", None),
        (r"^.*@turma\d\.escola\.pt$", None),
        (r"^.*@empresa\.com\b$", None),
        ("^@empresa.com, .*@(a|b).pt$", None),
        ("^$", None),
    ],
)
def test_data_migration_reads_the_domains_of_a_pattern(pattern, domains):
    assert _DATA_MIGRATION.domains_from_pattern(pattern) == domains


def test_data_migration_rule_is_the_model_rule():
    """The migration copies the domain rule; it must stay the one the model enforces."""
    assert _DATA_MIGRATION.EMAIL_DOMAIN_RE.pattern == EMAIL_DOMAIN_RE.pattern


class _PatternRows:
    """
    The CatalogEmailRegex rows the migration reads (the model no longer exists in the app registry, and
    the tests do not run migrations), with the real CatalogEmailDomain model next to them.
    """

    def __init__(self, rows):
        self.rows = [SimpleNamespace(id=index, catalog_id=catalog_id, regex=regex)
                     for index, (catalog_id, regex) in enumerate(rows, start=1)]
        self.created = []
        self.objects = self

    def order_by(self, *_fields):
        return sorted(self.rows, key=lambda row: (str(row.catalog_id), row.id))

    def get_or_create(self, **kwargs):
        self.created.append(kwargs)
        return SimpleNamespace(**kwargs), True

    def get_model(self, app_label, model_name):
        if model_name == "CatalogEmailRegex":
            return self
        return django_apps.get_model(app_label, model_name)


def test_data_migration_converts_the_patterns_of_each_catalog(caplog):
    first, second, third = _catalog(), _catalog(), _catalog()
    apps = _PatternRows([
        (first.id, "^@empresa.com$"),
        (first.id, r"^.*@empresa\.com$"),  # the same domain: stored once
        (second.id, "^outra.pt; @terceira.pt$"),
        # One pattern names no domain: the catalog keeps none, so it stays open to everyone, as before.
        (third.id, "^@empresa.com$"),
        (third.id, r"^.*@(a|b)\.pt$"),
    ])

    with caplog.at_level(logging.INFO, logger=_DATA_MIGRATION.__name__):
        _DATA_MIGRATION.convert_patterns_to_domains(apps, None)

    assert _domains(first) == ["empresa.com"]
    assert _domains(second) == ["outra.pt", "terceira.pt"]
    assert not _domains(third)
    warnings = [record.getMessage() for record in caplog.records if record.levelno == logging.WARNING]
    assert len(warnings) == 1, warnings
    assert str(third.id) in warnings[0] and repr(r"^.*@(a|b)\.pt$") in warnings[0], warnings


def test_data_migration_reverse_writes_patterns_that_match_the_domain():
    catalog = _catalog(domains=["empresa.com"])
    apps = _PatternRows([])
    operation = _DATA_MIGRATION.Migration.operations[0]

    assert operation.reversible, "the data migration cannot be reversed"
    operation.reverse_code(apps, None)

    assert apps.created == [{"catalog_id": catalog.id, "regex": r"^.*@empresa\.com$"}]
