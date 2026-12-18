from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ('partner_catalog', '0016_convert_email_regexes_to_domains'),
    ]

    operations = [
        migrations.DeleteModel(
            name='CatalogEmailRegex',
        ),
    ]
