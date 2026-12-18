"""
Helpers for email normalization and related utilities in the partner_catalog app.

This module provides functions for consistent handling of email addresses,
such as normalization for case-insensitive comparison and storage, and for
the email domains allowed to self-enroll in a catalog.
"""

from __future__ import annotations

import re
from typing import Optional

from django.core.exceptions import ValidationError
from django.utils.translation import gettext_lazy as _

# A host name with at least two labels, as in an email address: letters, digits and inner hyphens,
# 63 characters at most per label. The last label starts with a letter, so an IP address is refused.
EMAIL_DOMAIN_RE = re.compile(
    r"(?=.{1,253}\Z)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z](?:[a-z0-9-]{0,61}[a-z0-9])\Z"
)


def normalize_email(value: Optional[str]) -> Optional[str]:
    if not value:
        return None
    return value.strip().lower()


def get_email_domain(email: Optional[str]) -> str:
    """Return the domain of an email address in lowercase, or "" when it has none."""
    _local_part, at, domain = (email or "").strip().rpartition("@")
    return domain.lower() if at else ""


def clean_email_domain(value: Optional[str]) -> str:
    """
    Return an allowed email domain as it is stored and compared: lowercase, without spaces and
    without a leading "@", so "@Empresa.com" and "empresa.com" both give "empresa.com".

    Raises:
        ValidationError: The value is not a domain name (a pattern, an email address, a bare word, ...).
    """
    domain = (value or "").strip().lower()
    if domain.startswith("@"):
        domain = domain[1:]
    if not EMAIL_DOMAIN_RE.match(domain):
        raise ValidationError(
            _("“%(value)s” is not an email domain. Enter a domain such as empresa.com."),
            code="invalid_email_domain",
            params={"value": value},
        )
    return domain
