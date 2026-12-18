"""
Turn the email patterns of each catalog into allowed email domains.

The patterns were saved as ``^...$`` and matched against the whole address, so the values typed as
the Corporate Manager's help text shows ("@empresa.com" or "empresa.com") matched nobody, and only a
regular expression such as ".*@empresa\\.com" matched the users of a domain. All of them become the
domain "empresa.com", and a value that lists several domains becomes each of them.

The patterns never limited who could join, and the domains do. So a catalog keeps its domains only if
every one of its patterns names domains: when one names something else (an alternation, a wildcard or
a character class in the domain, ...), the catalog gets no domain at all and stays open to everyone,
as before, and the migration log says which patterns to replace by hand.
"""

import logging
import re
from collections import defaultdict

from django.db import migrations

logger = logging.getLogger(__name__)

# The same rule as partner_catalog.helpers.email.EMAIL_DOMAIN_RE, copied so that this migration
# keeps working whatever happens to the helper.
EMAIL_DOMAIN_RE = re.compile(
    r"(?=.{1,253}\Z)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z](?:[a-z0-9-]{0,61}[a-z0-9])\Z"
)

# What separates the items of a value that lists several domains or addresses. A comma inside a
# quantifier, as in ".{1,64}@empresa\\.com", separates nothing.
SEPARATORS_RE = re.compile(r"[\s;]+|,(?![^{]*\})")


def domains_from_pattern(pattern):
    """
    Return the email domains a saved pattern was meant for, or None when it names something else.

    "^@empresa.com$", "^empresa.com$", "^.*@empresa\\.com$" and "^[^@]+@empresa\\.com$" all give
    ["empresa.com"], and "^@empresa.com, @outra.pt$" gives ["empresa.com", "outra.pt"]. So does a
    pattern for one address, "^ana@empresa\\.com$": joining then needs an email at the domain, which
    is closer to what it meant than no limit at all. Only "\\." and "\\-" are unescaped: another
    escape, such as "\\d", is not part of a domain name.
    """
    value = (pattern or "").strip()
    if value.startswith("^"):
        value = value[1:]
    if value.endswith("$"):
        value = value[:-1]
    if "|" in value:
        return None
    domains = []
    for item in SEPARATORS_RE.split(value):
        if not item:
            continue
        domain = re.sub(r"\\([.\-])", r"\1", item.rpartition("@")[2]).lower()
        if not EMAIL_DOMAIN_RE.match(domain):
            return None
        if domain not in domains:
            domains.append(domain)
    return domains or None


def convert_patterns_to_domains(apps, schema_editor):
    """Create the CatalogEmailDomain rows of each catalog whose patterns all name domains."""
    CatalogEmailRegex = apps.get_model("partner_catalog", "CatalogEmailRegex")
    CatalogEmailDomain = apps.get_model("partner_catalog", "CatalogEmailDomain")

    patterns_by_catalog = defaultdict(list)
    for email_regex in CatalogEmailRegex.objects.order_by("catalog_id", "id"):
        patterns_by_catalog[email_regex.catalog_id].append(email_regex.regex)

    for catalog_id, patterns in patterns_by_catalog.items():
        domains_by_pattern = {pattern: domains_from_pattern(pattern) for pattern in patterns}
        unconverted = [pattern for pattern, domains in domains_by_pattern.items() if domains is None]
        if unconverted:
            logger.warning(
                "Catalog %s: the email patterns %r name no domain, so none of its patterns %r became "
                "an allowed email domain and anyone can still self-enroll in it.",
                catalog_id,
                unconverted,
                patterns,
            )
            continue
        for pattern, domains in domains_by_pattern.items():
            for domain in domains:
                _email_domain, created = CatalogEmailDomain.objects.get_or_create(
                    catalog_id=catalog_id, domain=domain
                )
                if created:
                    logger.info(
                        "Catalog %s: the email pattern %r became the allowed email domain %r.",
                        catalog_id,
                        pattern,
                        domain,
                    )


def convert_domains_to_patterns(apps, schema_editor):
    """Write each allowed email domain back as a pattern that matches the addresses of the domain."""
    CatalogEmailRegex = apps.get_model("partner_catalog", "CatalogEmailRegex")
    CatalogEmailDomain = apps.get_model("partner_catalog", "CatalogEmailDomain")

    for email_domain in CatalogEmailDomain.objects.all():
        CatalogEmailRegex.objects.get_or_create(
            catalog_id=email_domain.catalog_id,
            regex=f"^.*@{re.escape(email_domain.domain)}$",
        )


class Migration(migrations.Migration):

    dependencies = [
        ('partner_catalog', '0015_catalogemaildomain'),
    ]

    operations = [
        migrations.RunPython(convert_patterns_to_domains, convert_domains_to_patterns),
    ]
