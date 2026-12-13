from django.db import migrations


def enable_news_cover_and_document(apps, schema_editor):
    ListTemplate = apps.get_model("list_kit", "ListTemplate")
    ListTemplate.objects.filter(slug="news-aktuelles").update(
        use_cover_image=True,
        use_document=True,
    )


class Migration(migrations.Migration):
    dependencies = [
        ("list_kit", "0014_clean_photo_upload_to"),
    ]

    operations = [
        migrations.RunPython(enable_news_cover_and_document, migrations.RunPython.noop),
    ]
