from django.db import migrations


def enable_faq_position(apps, schema_editor):
    ListTemplate = apps.get_model("list_kit", "ListTemplate")
    ListTemplate.objects.filter(content_type="faq", use_position=False).update(use_position=True)


class Migration(migrations.Migration):

    dependencies = [
        ("list_kit", "0012_entry_list_entry_col_order_idx_and_more"),
    ]

    operations = [
        migrations.RunPython(enable_faq_position, migrations.RunPython.noop),
    ]
