import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('partner_catalog', '0014_set_partnercatalog_visibility'),
    ]

    operations = [
        migrations.CreateModel(
            name='CatalogEmailDomain',
            fields=[
                ('id', models.AutoField(primary_key=True, serialize=False)),
                ('domain', models.CharField(help_text='Users with an email address at this domain, for example empresa.com, can self-enroll in the catalog. Subdomains are not included.', max_length=253)),
                ('catalog', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='email_domains', to='partner_catalog.partnercatalog')),
            ],
            options={
                'ordering': ['domain'],
            },
        ),
        migrations.AddConstraint(
            model_name='catalogemaildomain',
            constraint=models.UniqueConstraint(fields=('catalog', 'domain'), name='pced_unique_catalog_domain'),
        ),
    ]
