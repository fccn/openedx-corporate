"""
Tests for Email Regex Validation (Suite 4).

Covers `CatalogEmailRegex.clean()`: normalization and validation on save.
"""

import pytest
from django.core.exceptions import ValidationError

from partner_catalog.models import CatalogEmailRegex
from tests.factories import make_catalog

# ---------------------------------------------------------------------------
# CatalogEmailRegex.clean() — pattern normalization
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_pattern_is_normalized_to_anchored_form():
    """
    A bare pattern (without ^ and $) must be auto-wrapped to ^{pattern}$ on save.
    """
    catalog = make_catalog()
    entry = CatalogEmailRegex.objects.create(catalog=catalog, regex=r".*@company\.com")

    assert entry.regex == r"^.*@company\.com$"


@pytest.mark.django_db
def test_pattern_already_anchored_is_not_double_wrapped():
    """
    A pattern that already starts with ^ and ends with $ must not get extra anchors.
    """
    catalog = make_catalog()
    entry = CatalogEmailRegex.objects.create(catalog=catalog, regex=r"^.*@company\.com$")

    assert entry.regex == r"^.*@company\.com$"


@pytest.mark.django_db
def test_valid_pattern_saves_without_error():
    """A syntactically valid regex pattern must save successfully."""
    catalog = make_catalog()
    # Should not raise
    entry = CatalogEmailRegex.objects.create(catalog=catalog, regex=r"[a-z]+@example\.com")

    assert entry.pk is not None


@pytest.mark.django_db
def test_nested_quantifiers_raise_validation_error():
    """
    A pattern with nested quantifiers (e.g. (a+)+) must raise ValidationError.
    The check in clean() detects (.*)+ / (.+)+ style patterns.
    """
    catalog = make_catalog()
    instance = CatalogEmailRegex(catalog=catalog, regex=r"(.*)+@company\.com")

    with pytest.raises(ValidationError, match="nested quantifiers"):
        instance.clean()


@pytest.mark.django_db
def test_multiple_consecutive_wildcards_raise_validation_error():
    """
    A pattern with multiple consecutive .* wildcards (e.g. .*.*) must raise ValidationError.
    """
    catalog = make_catalog()
    instance = CatalogEmailRegex(catalog=catalog, regex=r".*.*@company\.com")

    with pytest.raises(ValidationError, match="nested quantifiers"):
        instance.clean()


@pytest.mark.django_db
def test_invalid_regex_syntax_raises_validation_error():
    """An unparseable regex (unclosed bracket) must raise ValidationError."""
    catalog = make_catalog()
    instance = CatalogEmailRegex(catalog=catalog, regex=r"[unclosed")

    with pytest.raises(ValidationError, match="Invalid regex"):
        instance.clean()
