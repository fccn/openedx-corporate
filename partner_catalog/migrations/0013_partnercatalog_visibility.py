from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('partner_catalog', '0012_add_invitation_resend_tracking'),
    ]

    operations = [
        migrations.AddField(
            model_name='partnercatalog',
            name='visibility',
            field=models.CharField(choices=[('public', 'Public'), ('link_only', 'Link only'), ('invitation_only', 'Invitation only')], default='invitation_only', help_text='Who can see the catalog on the Learning Paths page and open it from its link.', max_length=32),
        ),
    ]
