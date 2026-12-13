from django.db import migrations, models


def set_gallery_content_type_on_gallery_templates(apps, schema_editor):
    ListTemplate = apps.get_model("list_kit", "ListTemplate")
    ListTemplate.objects.filter(slug__in=("fotoalbum", "foto-galerie-tpl")).update(content_type="gallery")


class Migration(migrations.Migration):

    dependencies = [
        ("list_kit", "0015_enable_news_cover_and_document"),
    ]

    operations = [
        migrations.AlterField(
            model_name="listtemplate",
            name="content_type",
            field=models.CharField(
                choices=[
                    ("list", "Liste"),
                    ("gallery", "Bildergalerie / Fotoalbum"),
                    ("news", "News / Beitrag"),
                    ("faq", "FAQ"),
                    ("form_inbox", "Formular-Eingang"),
                ],
                default="list",
                max_length=20,
            ),
        ),
        migrations.RunPython(set_gallery_content_type_on_gallery_templates, migrations.RunPython.noop),
    ]
