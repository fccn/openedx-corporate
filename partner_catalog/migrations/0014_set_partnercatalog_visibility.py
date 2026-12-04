"""
Give existing catalogs the visibility that matches how they behaved before the setting existed.

Self-enrollment catalogs were listed for every logged-in user. They become Link only, so they leave
the list of users who are not their learners or invited, but still open from their link and can
still be joined. Every other catalog becomes Invitation only, which is how it already behaved.
Public is never set here: staff choose it for the catalogs that must stay listed for everyone.
"""

from django.db import migrations

PUBLIC = "public"
LINK_ONLY = "link_only"
INVITATION_ONLY = "invitation_only"


def set_visibility_from_self_enrollment(apps, schema_editor):
    """Set link_only on self-enrollment catalogs and invitation_only on the others."""
    PartnerCatalog = apps.get_model("partner_catalog", "PartnerCatalog")
    PartnerCatalog.objects.filter(is_self_enrollment=True).update(visibility=LINK_ONLY)
    PartnerCatalog.objects.filter(is_self_enrollment=False).update(visibility=INVITATION_ONLY)


def keep_self_enrollment(apps, schema_editor):
    """
    Nothing to undo.

    The forward step only writes visibility and never changes is_self_enrollment, which is all the
    code before this migration reads. Reversing 0013 then drops the column.
    """


class Migration(migrations.Migration):

    dependencies = [
        ('partner_catalog', '0013_partnercatalog_visibility'),
    ]

    operations = [
        migrations.RunPython(set_visibility_from_self_enrollment, keep_self_enrollment),
    ]
