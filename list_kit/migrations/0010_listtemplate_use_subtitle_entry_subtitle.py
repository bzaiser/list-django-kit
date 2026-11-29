from django.db import migrations, models


def _backfill_news_subtitle(apps, schema_editor):
    ListTemplate = apps.get_model("list_kit", "ListTemplate")
    Entry = apps.get_model("list_kit", "Entry")

    for tpl in ListTemplate.objects.filter(content_type="news"):
        changed = []
        if not tpl.use_subtitle:
            tpl.use_subtitle = True
            changed.append("use_subtitle")
        cfs = tpl.custom_fields_json if isinstance(tpl.custom_fields_json, list) else []
        cleaned_cfs = [c for c in cfs if not (isinstance(c, dict) and str(c.get("key") or "").lower() == "teaser")]
        if len(cleaned_cfs) != len(cfs):
            tpl.custom_fields_json = cleaned_cfs
            changed.append("custom_fields_json")
        ui = tpl.ui_style_json if isinstance(tpl.ui_style_json, dict) else {}
        cl = ui.get("card_layout")
        if isinstance(cl, dict):
            layout_changed = False
            for z in ("header", "body", "footer", "hidden"):
                items = cl.get(z)
                if isinstance(items, list) and "cf:teaser" in items:
                    cl[z] = [("use_subtitle" if x == "cf:teaser" else x) for x in items]
                    layout_changed = True
            if layout_changed:
                ui["card_layout"] = cl
                tpl.ui_style_json = ui
                changed.append("ui_style_json")
        if changed:
            tpl.save(update_fields=changed)

    for entry in Entry.objects.all().iterator():
        data = entry.custom_data_json if isinstance(entry.custom_data_json, dict) else {}
        teaser = str(data.get("teaser") or "").strip()[:280]
        if teaser and not entry.subtitle:
            entry.subtitle = teaser
            entry.save(update_fields=["subtitle"])


class Migration(migrations.Migration):

    dependencies = [
        ("list_kit", "0009_listtemplate_use_position"),
    ]

    operations = [
        migrations.AddField(
            model_name="listtemplate",
            name="use_subtitle",
            field=models.BooleanField(default=False),
        ),
        migrations.AddField(
            model_name="entry",
            name="subtitle",
            field=models.CharField(blank=True, default="", max_length=280),
        ),
        migrations.RunPython(_backfill_news_subtitle, migrations.RunPython.noop),
    ]
