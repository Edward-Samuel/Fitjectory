from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("tracker", "0001_initial")]
    operations = [
        migrations.AddField(
            model_name="profile", name="linkedin_url",
            field=models.URLField(blank=True),
        ),
        migrations.AddField(
            model_name="profile", name="linkedin_pdf_text",
            field=models.TextField(blank=True),
        ),
    ]
