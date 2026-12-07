from django.db import migrations, models
import list_kit.models


class Migration(migrations.Migration):

    dependencies = [
        ("list_kit", "0013_enable_faq_position"),
    ]

    operations = [
        migrations.AlterField(
            model_name="entry",
            name="cover_image",
            field=models.FileField(blank=True, null=True, upload_to=list_kit.models.list_cover_upload_to),
        ),
        migrations.AlterField(
            model_name="entryimage",
            name="image",
            field=models.FileField(blank=True, null=True, upload_to=list_kit.models.list_photo_upload_to),
        ),
    ]
