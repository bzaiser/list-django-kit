import atexit
import json
import os
import shutil
import sys
import tempfile

import django
from django.conf import settings
from django.core.management import call_command
from django.test import Client, TestCase

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DS_DIR = os.path.join(os.path.dirname(BASE_DIR), "django-design-studio")
for p in (BASE_DIR, DS_DIR):
    if p not in sys.path and os.path.isdir(p):
        sys.path.insert(0, p)

if not settings.configured:
    _TEST_MEDIA_ROOT = tempfile.mkdtemp(prefix="list_kit_test_media_")
    atexit.register(shutil.rmtree, _TEST_MEDIA_ROOT, ignore_errors=True)
    settings.configure(
        DEBUG=True,
        MEDIA_ROOT=_TEST_MEDIA_ROOT,
        SECRET_KEY="test-list-kit",
        DATABASES={"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": ":memory:"}},
        INSTALLED_APPS=[
            "django.contrib.auth",
            "django.contrib.contenttypes",
            "django.contrib.sessions",
            "django.contrib.messages",
            "django.contrib.staticfiles",
            "design_studio",
            "list_kit",
        ],
        MIDDLEWARE=[
            "django.contrib.sessions.middleware.SessionMiddleware",
            "django.middleware.common.CommonMiddleware",
            "django.middleware.csrf.CsrfViewMiddleware",
            "django.contrib.auth.middleware.AuthenticationMiddleware",
            "django.contrib.messages.middleware.MessageMiddleware",
        ],
        ROOT_URLCONF="tests.test_list_kit",
        TEMPLATES=[{
            "BACKEND": "django.template.backends.django.DjangoTemplates",
            "APP_DIRS": True,
            "OPTIONS": {
                "context_processors": [
                    "django.template.context_processors.request",
                    "django.contrib.auth.context_processors.auth",
                    "django.contrib.messages.context_processors.messages",
                    "design_studio.context_processors.theme_context",
                ],
            },
        }],
        STATIC_URL="/static/",
        USE_TZ=True,
        TIME_ZONE="Europe/Berlin",
    )
    django.setup()

from django.contrib.auth import get_user_model
from django.urls import include, path, reverse
from list_kit.models import Collection, Entry, ListTemplate
from list_kit.services import seed_default_templates

urlpatterns = [
    path("lists/", include("list_kit.urls")),
    path("design/", include("design_studio.urls")),
]


class ListKitTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.user = User.objects.create_user(username="member", password="pw")
        self.staff = User.objects.create_user(username="staff", password="pw", is_staff=True)
        self.client = Client()

    def test_no_missing_migrations(self):
        call_command("makemigrations", "list_kit", check=True, dry_run=True, verbosity=0)

    def test_seed_default_templates(self):
        tpls = seed_default_templates()
        self.assertGreaterEqual(len(tpls), 3)
        slugs = set(ListTemplate.objects.values_list("slug", flat=True))
        self.assertTrue({"aufgabenliste", "news-aktuelles", "faq"}.issubset(slugs))

    def test_builder_create_edit_export_import_delete(self):
        self.client.force_login(self.staff)
        card_layout = {
            "header": ["use_status"],
            "body": ["cf:autor"],
            "footer": ["use_price"],
            "hidden": ["cf:intern"],
        }
        resp = self.client.post(reverse("list_kit:builder_create"), {
            "name": "Vereins-News",
            "content_type": "news",
            "icon": "bi-newspaper",
            "use_notes": "on",
            "use_status": "on",
            "use_price": "on",
            "cf_key": ["autor", "intern"],
            "cf_label": ["Autor", "Interne Notiz"],
            "cf_type": ["text", "text"],
            "cf_options": ["", ""],
            "cf_zone": ["body", "hidden"],
            "cf_show_card": ["1", "0"],
            "ui_layout_mode": "cards",
            "ui_card_width": "1/2",
            "ui_density": "compact",
            "ui_genre": "scifi",
            "ui_show_creator": "on",
            "ui_card_layout_json": json.dumps(card_layout),
        })
        self.assertRedirects(resp, reverse("list_kit:builder_list"))
        tpl = ListTemplate.objects.get(name="Vereins-News")
        self.assertEqual(tpl.content_type, "news")
        self.assertEqual(tpl.get_ui_style()["genre"], "scifi")
        self.assertEqual(tpl.get_ui_style()["card_layout"], card_layout)
        self.assertFalse(tpl.custom_fields_json[1]["show_on_card"])

        exp = self.client.get(reverse("list_kit:builder_export", args=[tpl.id]))
        self.assertEqual(exp.status_code, 200)
        imp = self.client.post(reverse("list_kit:builder_import"), {
            "json_payload": exp.content.decode("utf-8").replace("Vereins-News", "Vereins-News Kopie"),
        })
        self.assertEqual(imp.status_code, 302)
        kopie = ListTemplate.objects.get(name="Vereins-News Kopie")

        del_resp = self.client.post(reverse("list_kit:builder_delete", args=[kopie.id]))
        self.assertRedirects(del_resp, reverse("list_kit:builder_list"))
        self.assertFalse(ListTemplate.objects.filter(pk=kopie.id).exists())

    def test_collection_and_entry_crud_with_card_layout_and_genre(self):
        tpl = ListTemplate.objects.create(
            name="Bücher",
            slug="buecher",
            use_price=True,
            custom_fields_json=[
                {"key": "autor", "label": "Autor", "type": "text", "zone": "body", "show_on_card": True},
                {"key": "intern", "label": "Intern", "type": "text", "zone": "hidden", "show_on_card": False},
            ],
            ui_style_json={
                "layout_mode": "cards",
                "genre": "scifi",
                "card_layout": {"header": [], "body": ["cf:autor"], "footer": ["use_price"], "hidden": ["cf:intern"]},
            },
        )
        self.client.force_login(self.user)
        col_resp = self.client.post(reverse("list_kit:collection_create"), {
            "template_id": tpl.id,
            "title": "Vereinsbibliothek",
        })
        col = Collection.objects.get(title="Vereinsbibliothek")
        self.assertRedirects(col_resp, reverse("list_kit:collection_detail", args=[col.id]))

        add_resp = self.client.post(reverse("list_kit:entry_add", args=[col.id]), {
            "title": "Der Schwarm",
            "price": "14.90",
            "custom_autor": "Frank Schätzing",
            "custom_intern": "Geheim123",
        })
        self.assertRedirects(add_resp, reverse("list_kit:collection_detail", args=[col.id]))

        detail = self.client.get(reverse("list_kit:collection_detail", args=[col.id]))
        self.assertEqual(detail.status_code, 200)
        self.assertContains(detail, 'data-genre="scifi"')
        self.assertContains(detail, "Frank Schätzing")
        self.assertNotContains(detail, "Geheim123")

    def test_markdown_publishing_window_and_public_submit(self):
        from datetime import timedelta
        from django.utils import timezone
        from list_kit.services import get_published_entries, render_safe_markdown

        html = render_safe_markdown("## Titel\n**Fett** <script>alert(1)</script>\n- Punkt 1\n[Link](https://example.com)")
        self.assertIn("<h4", html)
        self.assertIn("<strong>Fett</strong>", html)
        self.assertNotIn("<script>", html)
        self.assertIn("https://example.com", html)

        tpls = seed_default_templates()
        self.assertIn("kontakt-anfragen", {t.slug for t in tpls})

        news_tpl = ListTemplate.objects.get(slug="news-aktuelles")
        news_col = Collection.objects.create(title="News", template=news_tpl, owner=self.staff, is_public=True)
        now = timezone.now()
        pub = Entry.objects.create(collection=news_col, title="Aktiv", visibility="public", publish_at=now - timedelta(hours=1))
        Entry.objects.create(collection=news_col, title="Zukunft", visibility="public", publish_at=now + timedelta(days=1))
        Entry.objects.create(collection=news_col, title="Abgelaufen", visibility="public", expires_at=now - timedelta(minutes=5))
        Entry.objects.create(collection=news_col, title="Entwurf", visibility="draft")

        published = get_published_entries(content_type="news")
        self.assertEqual([e.id for e in published], [pub.id])
        self.assertTrue(pub.slug)

        form_tpl = ListTemplate.objects.get(slug="kontakt-anfragen")
        form_col = Collection.objects.create(title="Kontakt", template=form_tpl, owner=self.staff, is_public=True, allow_public_submit=True)
        anon = Client()
        sub_resp = anon.post(reverse("list_kit:public_submit", args=[form_col.id]), {
            "title": "Mitgliedsanfrage",
            "notes": "Ich möchte beitreten.",
            "custom_absender_name": "Max",
            "custom_absender_email": "max@example.com",
            "next": "/lists/",
            **self._spam_fields(form_col),
        })
        self.assertEqual(sub_resp.status_code, 302)
        created = Entry.objects.get(collection=form_col, title="Mitgliedsanfrage")
        self.assertEqual(created.visibility, "draft")
        self.assertEqual(created.custom_data_json.get("absender_name"), "Max")

    def test_multi_photo_captions_checkoff_pdf_and_ai_import(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        from list_kit.models import EntryImage

        self.client.force_login(self.staff)
        # 1. JSON paste import (with markdown fence + use_image_checklist + pdf config)
        imp_resp = self.client.post(reverse("list_kit:builder_import"), {
            "template_json": """```json
{
  "name": "Verleih-Fotos",
  "content_type": "list",
  "flags": {"use_image": true, "use_image_checklist": true, "use_price": true},
  "ui_style_json": {
    "layout_mode": "row",
    "pdf": {"orientation": "landscape", "filter": "all", "include_summary": true, "include_photos": true, "footer_text": "Verleih"}
  }
}
```"""
        })
        self.assertEqual(imp_resp.status_code, 302)
        tpl = ListTemplate.objects.get(name="Verleih-Fotos")
        self.assertTrue(tpl.use_image)
        self.assertTrue(tpl.use_image_checklist)

        col = Collection.objects.create(title="Werkzeugverleih", template=tpl, owner=self.staff)
        tiny_png = (
            b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
            b"\x08\x06\x00\x00\x00\x1f\x15c4\x00\x00\x00\nIDATx\x9cc\x00\x01"
            b"\x00\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82"
        )
        f1 = SimpleUploadedFile("p1.png", tiny_png, content_type="image/png")
        f2 = SimpleUploadedFile("p2.png", tiny_png, content_type="image/png")
        add_resp = self.client.post(reverse("list_kit:entry_add", args=[col.id]), {
            "title": "Koffer 1",
            "price": "25.00",
            "images": [f1, f2],
            "new_image_captions": ["Bohrer", "Akku"],
        })
        self.assertEqual(add_resp.status_code, 302)

        entry = Entry.objects.get(collection=col, title="Koffer 1")
        imgs = list(entry.images.order_by("id"))
        self.assertEqual(len(imgs), 2)
        self.assertEqual(imgs[0].caption, "Bohrer")
        self.assertEqual(imgs[1].caption, "Akku")

        # Toggle photo 1 checked
        tog = self.client.post(reverse("list_kit:entry_image_toggle", args=[col.id, entry.id, imgs[0].id]))
        self.assertEqual(tog.status_code, 302)
        imgs[0].refresh_from_db()
        self.assertTrue(imgs[0].is_checked)

        # Detail page renders carousel & lightbox
        det = self.client.get(reverse("list_kit:collection_detail", args=[col.id]))
        self.assertEqual(det.status_code, 200)
        self.assertContains(det, "carousel")
        self.assertContains(det, "openLkPhotoLightboxFromEl")
        self.assertContains(det, "Fotos abhaken")

        # PDF/Print view renders cleanly
        pdf_resp = self.client.get(reverse("list_kit:collection_pdf", args=[col.id]))
        self.assertEqual(pdf_resp.status_code, 200)
        self.assertTrue(
            pdf_resp["Content-Type"].startswith("application/pdf")
            or b"Werkzeugverleih" in pdf_resp.content
        )

        for img in EntryImage.objects.filter(entry=entry):
            img.image.delete(save=False)

    def test_form_inbox_status_workflow_and_paid_flag(self):
        self.client.force_login(self.staff)
        seed_default_templates()
        tpl = ListTemplate.objects.get(slug="kurs-anmeldung")
        col = Collection.objects.create(title="Kursanmeldungen", template=tpl, owner=self.staff)
        e1 = Entry.objects.create(collection=col, title="Max Mustermann", status="Offen")
        e2 = Entry.objects.create(collection=col, title="Erika Alt", status="Abgelehnt")

        # Confirm -> Bestätigt, is_completed remains False
        r = self.client.post(reverse("list_kit:entry_confirm", args=[col.id, e1.id]), {"decision": "confirm"})
        self.assertEqual(r.status_code, 302)
        e1.refresh_from_db()
        self.assertEqual(e1.status, "Bestätigt")
        self.assertFalse(e1.is_completed)

        # Paid -> separate flag is_paid=True, status stays Bestätigt
        r = self.client.post(reverse("list_kit:entry_confirm", args=[col.id, e1.id]), {"decision": "paid"})
        self.assertEqual(r.status_code, 302)
        e1.refresh_from_db()
        self.assertEqual(e1.status, "Bestätigt")
        self.assertTrue(e1.custom_data_json.get("is_paid"))
        self.assertFalse(e1.is_completed)

        det_paid = self.client.get(reverse("list_kit:collection_detail", args=[col.id]) + "?status=bezahlt")
        self.assertContains(det_paid, "Max Mustermann")
        self.assertContains(det_paid, "Bezahlt")
        self.assertNotContains(det_paid, "text-decoration-line-through")
        self.assertNotContains(det_paid, "Erika Alt")

        # Attended -> Teilgenommen, is_completed remains False
        self.client.post(reverse("list_kit:entry_confirm", args=[col.id, e1.id]), {"decision": "attended"})
        e1.refresh_from_db()
        self.assertEqual(e1.status, "Teilgenommen")
        self.assertFalse(e1.is_completed)

        # Reject -> Abgesagt, appears with Abgelehnt in ?status=abgesagt
        self.client.post(reverse("list_kit:entry_confirm", args=[col.id, e1.id]), {"decision": "reject"})
        e1.refresh_from_db()
        self.assertEqual(e1.status, "Abgesagt")
        self.assertFalse(e1.is_completed)

        det_cancel = self.client.get(reverse("list_kit:collection_detail", args=[col.id]) + "?status=abgesagt")
        self.assertContains(det_cancel, "Max Mustermann")
        self.assertContains(det_cancel, "Erika Alt")

    def test_news_edit_expires_at_and_archive_helper(self):
        from datetime import timedelta
        from django.utils import timezone
        from list_kit.services import get_archived_entries, get_published_entries

        self.client.force_login(self.staff)
        seed_default_templates()
        tpl = ListTemplate.objects.filter(content_type="news").first()
        col = Collection.objects.create(title="Vereins-News", template=tpl, owner=self.staff, is_public=True)
        future = (timezone.now() + timedelta(days=5)).strftime("%Y-%m-%dT%H:%M")

        r_add = self.client.post(reverse("list_kit:entry_add", args=[col.id]), {
            "title": "Aktuelle Meldung",
            "notes": "Inhalt",
            "visibility": "public",
            "expires_at": future,
        })
        self.assertEqual(r_add.status_code, 302)
        entry = Entry.objects.get(collection=col, title="Aktuelle Meldung")
        self.assertEqual(len(get_published_entries(content_type="news")), 1)
        self.assertEqual(len(get_archived_entries(content_type="news")), 0)

        # Edit and archive immediately
        r_edit = self.client.post(reverse("list_kit:entry_edit", args=[col.id, entry.id]), {
            "title": "Geänderte Meldung",
            "notes": "Neu",
            "visibility": "public",
            "archive_now": "1",
        })
        self.assertEqual(r_edit.status_code, 302)
        entry.refresh_from_db()
        self.assertEqual(entry.title, "Geänderte Meldung")
        self.assertEqual(len(get_published_entries(content_type="news")), 0)
        self.assertEqual(len(get_archived_entries(content_type="news")), 1)

    def test_protocol_and_press_pdf_views(self):
        from list_kit.services import seed_default_templates
        self.client.force_login(self.user)
        tpl_map = {t.slug: t for t in seed_default_templates()}
        col_news = Collection.objects.create(title="Presse", template=tpl_map["news-aktuelles"], owner=self.user)
        e_news = Entry.objects.create(collection=col_news, title="Ausstellungseröffnung", notes="Text", created_by=self.user)
        r_press = self.client.get(reverse("list_kit:entry_press_pdf", args=[col_news.id, e_news.id]))
        self.assertEqual(r_press.status_code, 200)

        col_prot = Collection.objects.create(title="Protokolle", template=tpl_map["protokoll"], owner=self.user)
        e_prot = Entry.objects.create(collection=col_prot, title="Sitzung 1", notes="TOP 1", created_by=self.user)
        r_prot = self.client.get(reverse("list_kit:entry_protocol_pdf", args=[col_prot.id, e_prot.id]))
        self.assertEqual(r_prot.status_code, 200)

        from django.contrib.auth import get_user_model
        from django.contrib.auth.models import Group
        Group.objects.get_or_create(name="Mitglied / Portal")
        normal = get_user_model().objects.create_user(username="member_plain", password="pw", is_staff=False)
        self.client.force_login(normal)
        r_create = self.client.get(reverse("list_kit:collection_create"))
        self.assertEqual(r_create.status_code, 403)

    def test_mitgliedsantrag_optional_portal_login(self):
        from list_kit.services import seed_default_templates
        self.client.force_login(self.user)
        tpl_map = {t.slug: t for t in seed_default_templates()}
        col = Collection.objects.create(title="Anträge", template=tpl_map["mitgliedsantrag"], owner=self.user)
        e1 = Entry.objects.create(
            collection=col,
            title="Ohne Login",
            custom_data_json={
                "vorname": "Erika",
                "nachname": "Ohne",
                "portal_zugang": "Nein",
                "einzugsermaechtigung": True,
                "satzung_akzeptiert": True,
            },
            created_by=self.user,
        )
        r1 = self.client.post(reverse("list_kit:entry_create_person", args=[col.id, e1.id]))
        self.assertEqual(r1.status_code, 302)

        col_staff = Collection.objects.create(
            title="Anträge Web",
            slug="mitgliedsantrag-test",
            template=tpl_map["mitgliedsantrag"],
            owner=self.staff,
            allow_public_submit=True,
        )
        self.client.force_login(self.staff)
        r_det = self.client.get(reverse("list_kit:collection_detail", args=[col_staff.id]))
        self.assertContains(r_det, reverse("list_kit:builder_edit", args=[tpl_map["mitgliedsantrag"].id]))
        self.assertContains(r_det, f"/formular/{col_staff.slug}/")

    def test_generic_forms_and_inbox_lists_workflow(self):
        self.client.force_login(self.staff)
        # 1. Create a brand-new generic form template WITH automatic inbox creation
        r_new = self.client.post(reverse("list_kit:builder_create"), {
            "name": "Feedback-Formular",
            "content_type": "form_inbox",
            "create_inbox": "1",
            "cf_label": ["Bewertung", "Kommentar"],
            "cf_type": ["text", "textarea"],
            "cf_zone": ["body", "body"],
            "cf_show_card": ["1", "1"],
        })
        self.assertEqual(r_new.status_code, 302)
        tpl = ListTemplate.objects.get(name="Feedback-Formular")
        col = Collection.objects.get(template=tpl)
        self.assertTrue(col.is_public)
        self.assertTrue(col.allow_public_submit)

        # 2. Create another form template WITHOUT inbox, then create inbox via 1-click button
        tpl2 = ListTemplate.objects.create(name="Schadensmeldung", content_type="form_inbox")
        r_list = self.client.get(reverse("list_kit:collection_list"))
        self.assertContains(r_list, "Formulare & Eingangslisten")
        self.assertContains(r_list, "Listen, News, Galerien & FAQs")
        self.assertContains(r_list, "Eingangsliste jetzt erstellen")
        self.assertContains(r_list, f"/formular/{col.slug}/")

        r_ci = self.client.post(reverse("list_kit:builder_create_inbox", args=[tpl2.id]))
        self.assertEqual(r_ci.status_code, 302)
        col2 = Collection.objects.get(template=tpl2)
        self.assertTrue(col2.allow_public_submit)

    def test_public_submit_handles_ja_checkbox_and_radio_values(self):
        tpl = ListTemplate.objects.create(
            name="Mitgliedsantrag Submit",
            slug="mitgliedsantrag-submit-tpl",
            content_type="form_inbox",
            custom_fields_json=[
                {"key": "mitgliedsart", "label": "Mitgliedschaft", "type": "radio", "options": "Aktives Mitglied (62 Euro), Fördermitglied (31 Euro)", "zone": "body", "show_on_card": True},
                {"key": "einzugsermaechtigung", "label": "SEPA", "type": "checkbox", "options": "", "zone": "body", "show_on_card": False},
                {"key": "satzung_akzeptiert", "label": "Satzung", "type": "checkbox", "options": "", "zone": "body", "show_on_card": False},
                {"key": "portal_zugang", "label": "Portal", "type": "select", "options": "Ja, Nein", "zone": "body", "show_on_card": True},
            ],
        )
        col = Collection.objects.create(
            title="Mitgliedsantrag",
            slug="mitgliedsantrag-submit",
            template=tpl,
            owner=self.staff,
            is_public=True,
            allow_public_submit=True,
        )
        r = self.client.post(reverse("list_kit:public_submit", args=[col.id]), {
            "title": "Antrag Test",
            "custom_mitgliedsart": "Aktives Mitglied (62 Euro)",
            "custom_einzugsermaechtigung": "Ja",
            "custom_satzung_akzeptiert": "Ja",
            "custom_portal_zugang": "Ja",
            **self._spam_fields(col),
        })
        self.assertEqual(r.status_code, 302)
        entry = Entry.objects.get(collection=col, title="Antrag Test")
        self.assertEqual(entry.custom_data_json["mitgliedsart"], "Aktives Mitglied (62 Euro)")
        self.assertTrue(entry.custom_data_json["einzugsermaechtigung"])
        self.assertTrue(entry.custom_data_json["satzung_akzeptiert"])
        self.assertEqual(entry.custom_data_json["portal_zugang"], "Ja")

    def test_builder_import_update_existing_by_slug_and_preserves_width_section(self):
        self.client.force_login(self.staff)
        tpl = ListTemplate.objects.create(
            name="Alt",
            slug="mein-antrag",
            content_type="form_inbox",
            custom_fields_json=[],
        )
        payload = json.dumps({
            "name": "Neu",
            "slug": "mein-antrag",
            "content_type": "form_inbox",
            "custom_fields_json": [
                {"key": "nachname", "label": "Name", "type": "text", "options": "", "zone": "body", "show_on_card": True, "width": "half", "section": "Person"},
            ],
        })
        r = self.client.post(reverse("list_kit:builder_import"), {
            "json_payload": payload,
            "update_existing": "1",
        })
        self.assertEqual(r.status_code, 302)
        tpl.refresh_from_db()
        self.assertEqual(tpl.name, "Neu")
        self.assertEqual(tpl.custom_fields_json[0]["width"], "half")
        self.assertEqual(tpl.custom_fields_json[0]["section"], "Person")

    def test_collection_and_system_template_delete(self):
        from django.contrib.auth import get_user_model
        other = get_user_model().objects.create_user(username="other_owner", password="x")
        self.client.force_login(self.staff)
        tpl = ListTemplate.objects.create(name="SysTpl", slug="sys-del-tpl", content_type="form_inbox", is_system=True)
        col = Collection.objects.create(title="SysCol", slug="sys-del-col", template=tpl, owner=other, is_public=True)
        # Cannot delete template while collection exists
        r_blk = self.client.post(reverse("list_kit:builder_delete", args=[tpl.id]))
        self.assertEqual(r_blk.status_code, 302)
        self.assertTrue(ListTemplate.objects.filter(id=tpl.id).exists())
        # Staff can delete collection even if owned by another user
        r_col = self.client.post(reverse("list_kit:collection_delete", args=[col.id]))
        self.assertEqual(r_col.status_code, 302)
        self.assertFalse(Collection.objects.filter(id=col.id).exists())
        # Now template (even is_system=True) can be deleted
        r_tpl = self.client.post(reverse("list_kit:builder_delete", args=[tpl.id]))
        self.assertEqual(r_tpl.status_code, 302)
        self.assertFalse(ListTemplate.objects.filter(id=tpl.id).exists())

    def test_collection_create_from_form_inbox_enables_public_submit(self):
        self.client.force_login(self.staff)
        tpl = ListTemplate.objects.create(name="Umfrage", slug="umfrage-tpl", content_type="form_inbox")
        r = self.client.post(reverse("list_kit:collection_create"), {
            "template_id": tpl.id,
            "title": "Mitglieder-Umfrage",
        })
        self.assertEqual(r.status_code, 302)
        col = Collection.objects.get(title="Mitglieder-Umfrage")
        self.assertTrue(col.is_public)
        self.assertTrue(col.allow_public_submit)

    def test_builder_edit_exposes_and_saves_width_and_section(self):
        self.client.force_login(self.staff)
        tpl = ListTemplate.objects.create(name="FormTest", slug="form-width-sec", content_type="form_inbox")
        r_get = self.client.get(reverse("list_kit:builder_edit", args=[tpl.id]))
        self.assertContains(r_get, 'name="cf_width"')
        self.assertContains(r_get, 'name="cf_section"')
        self.assertContains(r_get, "Live-Vorschau (Öffentliches Formular)")
        self.assertNotContains(r_get, "Baustein-Palette")
        r_post = self.client.post(reverse("list_kit:builder_edit", args=[tpl.id]), {
            "form_editor_mode": "1",
            "name": "FormTest",
            "content_type": "form_inbox",
            "cf_label": ["Name", "IBAN"],
            "cf_key": ["nachname", "iban"],
            "cf_type": ["text", "text"],
            "cf_options": ["", ""],
            "cf_zone": ["body", "body"],
            "cf_show_card": ["1", "0"],
            "cf_width": ["half", "half"],
            "cf_section": ["Persönliche Daten", ""],
        })
        self.assertEqual(r_post.status_code, 302)
        tpl.refresh_from_db()
        self.assertEqual(tpl.custom_fields_json[0]["width"], "half")
        self.assertEqual(tpl.custom_fields_json[0]["section"], "Persönliche Daten")
        self.assertTrue(tpl.custom_fields_json[0]["show_on_card"])
        self.assertFalse(tpl.custom_fields_json[1]["show_on_card"])
        self.assertEqual(tpl.custom_fields_json[1]["zone"], "body")

    def test_pressewart_cannot_access_unassigned_form_inbox_collections(self):
        from django.contrib.auth import get_user_model
        from django.contrib.auth.models import Group

        User = get_user_model()

        g_presse, _ = Group.objects.get_or_create(name="Pressewart")
        g_vorstand, _ = Group.objects.get_or_create(name="Leitung / Vorstand")
        u_presse = User.objects.create_user(username="presse_list", password="pw")
        u_presse.groups.add(g_presse)
        u_vorstand = User.objects.create_user(username="vorstand_list", password="pw")
        u_vorstand.groups.add(g_vorstand)

        tpl_inbox = ListTemplate.objects.create(name="Mitgliedsantrag", slug="mitgliedsantrag-t", content_type="form_inbox")
        col_inbox = Collection.objects.create(title="Mitgliedsantrag", slug="mitgliedsantrag-c", template=tpl_inbox, owner=self.staff, is_public=True)
        tpl_news = ListTemplate.objects.create(name="News", slug="news-t", content_type="news")
        col_news = Collection.objects.create(title="Aktuelles & News", slug="news-c", template=tpl_news, owner=self.staff, is_public=True)

        # Pressewart sees public news, NOT form_inbox
        self.client.force_login(u_presse)
        r_list = self.client.get("/lists/")
        self.assertEqual(r_list.status_code, 200)
        self.assertContains(r_list, "Aktuelles &amp; News")
        self.assertNotContains(r_list, "Mitgliedsantrag")
        self.assertEqual(self.client.get(f"/lists/{col_inbox.id}/").status_code, 403)
        self.assertEqual(self.client.get(f"/lists/{col_news.id}/").status_code, 200)

        # Leitung / Vorstand sees form_inbox
        self.client.force_login(u_vorstand)
        r_vlist = self.client.get("/lists/")
        self.assertContains(r_vlist, "Mitgliedsantrag")
        self.assertEqual(self.client.get(f"/lists/{col_inbox.id}/").status_code, 200)

    def test_use_position_drag_reorder_and_collection_sort_options(self):
        import json as _json
        self.client.force_login(self.staff)
        tpl = ListTemplate.objects.create(name="SortTest", slug="sort-test", content_type="list", use_position=True)
        col = Collection.objects.create(title="SortCol", slug="sort-col", template=tpl, owner=self.staff)
        e_b = Entry.objects.create(collection=col, title="Bravo", status="open", position=10)
        e_a = Entry.objects.create(collection=col, title="Alpha", status="done", position=20)

        # Drag & drop reorder via JSON
        r_re = self.client.post(
            f"/lists/{col.id}/reorder/",
            data=_json.dumps({"ids": [e_a.id, e_b.id]}),
            content_type="application/json",
        )
        self.assertEqual(r_re.status_code, 200)
        e_a.refresh_from_db()
        e_b.refresh_from_db()
        self.assertLess(e_a.position, e_b.position)

        # Detail view exposes sort dropdown + drag handle and respects ?sort=title
        r_det = self.client.get(f"/lists/{col.id}/?sort=title")
        self.assertEqual(r_det.status_code, 200)
        self.assertContains(r_det, "lk-sort-select")
        self.assertContains(r_det, "lk-entry-drag")
        html = r_det.content.decode()
        self.assertLess(html.index("Alpha"), html.index("Bravo"))

    def test_public_collection_allows_selecting_all_active_persons_with_public_badge(self):
        import sys
        from types import ModuleType, SimpleNamespace
        from unittest.mock import patch
        from list_kit.services import get_domain_masterdata_choices

        fake_people = [
            SimpleNamespace(id=1, full_name="Clara Public", is_public=True, is_active=True),
            SimpleNamespace(id=2, full_name="Dieter Intern", is_public=False, is_active=True),
        ]

        class FakeQS:
            def __init__(self, rows):
                self._rows = list(rows)
            def filter(self, **kw):
                return FakeQS([r for r in self._rows if all(getattr(r, k, None) == v for k, v in kw.items())])
            def order_by(self, *args):
                return self._rows
            def __iter__(self):
                return iter(self._rows)

        fake_person_cls = SimpleNamespace(
            is_active=True,
            is_public=True,
            objects=SimpleNamespace(all=lambda: FakeQS(fake_people)),
        )
        fake_cat_cls = SimpleNamespace(for_purpose=lambda *a: [])
        fake_status_cls = SimpleNamespace(for_scope=lambda *a: [])
        fake_doc_cls = SimpleNamespace(objects=SimpleNamespace(exclude=lambda **kw: FakeQS([])))
        fake_mod = ModuleType("domain_kit.models")
        fake_mod.Person = fake_person_cls
        fake_mod.Category = fake_cat_cls
        fake_mod.Status = fake_status_cls
        fake_mod.Document = fake_doc_cls

        with patch.dict(sys.modules, {"domain_kit.models": fake_mod}):
            with patch("django.apps.apps.is_installed", side_effect=lambda name: name == "domain_kit"):
                md = get_domain_masterdata_choices("list", public_only=True)
        names = [p["name"] for p in md["persons"]]
        self.assertIn("Clara Public (öffentlich)", names)
        self.assertIn("Dieter Intern", names)

    def test_builder_edit_saves_3x3_cover_position_wrap_and_full_footer(self):
        self.client.force_login(self.staff)
        tpl = ListTemplate.objects.create(
            name="Cover 3x3 Test",
            slug="cover-3x3-test",
            use_cover_image=True,
        )
        res = self.client.post(
            reverse("list_kit:builder_edit", args=[tpl.id]),
            {
                "name": tpl.name,
                "ui_layout_mode": "cards",
                "ui_card_width": "1/2",
                "ui_density": "normal",
                "ui_cover_position": "middle-right",
                "ui_cover_shape": "circle",
                "ui_cover_aspect": "square",
                "ui_cover_size": "full",
                "ui_cover_wrap": "on",
                "ui_cover_full_footer": "on",
            },
        )
        self.assertEqual(res.status_code, 302)
        tpl.refresh_from_db()
        cov = tpl.get_ui_style().get("cover_image", {})
        self.assertEqual(cov.get("position"), "middle-right")
        self.assertEqual(cov.get("shape"), "circle")
        self.assertEqual(cov.get("aspect"), "square")
        self.assertEqual(cov.get("size"), "full")
        self.assertTrue(cov.get("wrap"))
        self.assertTrue(cov.get("full_footer"))

        get_res = self.client.get(reverse("list_kit:builder_edit", args=[tpl.id]))
        self.assertContains(get_res, 'id="lk-cover-pos" value="middle-right"')
        self.assertContains(get_res, 'id="lk-cover-wrap"')
        self.assertContains(get_res, 'id="lk-cover-full-footer"')

    def test_use_subtitle_palette_field_entry_edit_and_legacy_fallback(self):
        from list_kit.services import FIELD_DEFS, seed_default_templates

        self.assertIn("use_subtitle", [f["key"] for f in FIELD_DEFS])
        seed_default_templates()
        news_tpl = ListTemplate.objects.get(slug="news-aktuelles")
        self.assertTrue(news_tpl.use_subtitle)

        self.client.force_login(self.staff)
        res_builder = self.client.get(reverse("list_kit:builder_edit", args=[news_tpl.id]))
        self.assertContains(res_builder, "Teaser / Untertitel")

        col = Collection.objects.create(title="News-Test", template=news_tpl, owner=self.staff, is_public=True)
        self.client.post(
            reverse("list_kit:entry_add", args=[col.id]),
            {"title": "Frühjahrsausstellung", "subtitle": "Alle Highlights auf einen Blick", "notes": "Text", "visibility": "public"},
        )
        entry = col.entries.get(title="Frühjahrsausstellung")
        self.assertEqual(entry.subtitle, "Alle Highlights auf einen Blick")
        self.assertEqual(entry.resolved_subtitle, "Alle Highlights auf einen Blick")

        legacy = Entry.objects.create(
            collection=col,
            title="Alt-News",
            visibility="public",
            custom_data_json={"teaser": "Alter Teaser-Text"},
        )
        self.assertEqual(legacy.resolved_subtitle, "Alter Teaser-Text")

        detail_res = self.client.get(reverse("list_kit:collection_detail", args=[col.id]))
        self.assertContains(detail_res, "Alle Highlights auf einen Blick")
        self.assertContains(detail_res, 'name="subtitle"')

    def test_meine_werke_and_gallery_link(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        from list_kit.seeders import seed_list_demo
        from list_kit.services import resolve_entry_linked_galleries

        self.client.force_login(self.user)
        # 1. GET creates collection
        res = self.client.get(reverse("list_kit:meine_werke"))
        self.assertEqual(res.status_code, 200)
        col = Collection.objects.get(slug=f"meine-werke-{self.user.id}")
        self.assertEqual(col.template.slug, "meine-werke-tpl")

        # 2. POST valid PNG
        png = SimpleUploadedFile("bild.png", b"\x89PNG\r\n\x1a\n" + b"\x00" * 32, content_type="image/png")
        res = self.client.post(
            reverse("list_kit:meine_werke"),
            {"action": "add", "title": "Sonnenuntergang", "subtitle": "Acryl", "notes": "<p>Text</p>", "visibility": "public", "cover_image": png},
        )
        self.assertEqual(res.status_code, 302)
        self.assertTrue(Entry.objects.filter(collection=col, title="Sonnenuntergang", visibility="public").exists())

        # 3. POST invalid file type is rejected
        bad = SimpleUploadedFile("virus.txt", b"hello", content_type="text/plain")
        res = self.client.post(
            reverse("list_kit:meine_werke"),
            {"action": "add", "title": "Ungültig", "visibility": "internal", "cover_image": bad},
        )
        self.assertEqual(res.status_code, 200)
        self.assertFalse(Entry.objects.filter(collection=col, title="Ungültig").exists())

        # 4. Filter by visibility
        Entry.objects.create(collection=col, title="Internes Werk", visibility="internal", created_by=self.user)
        r_pub = self.client.get(reverse("list_kit:meine_werke") + "?vis=public")
        self.assertContains(r_pub, "Sonnenuntergang")
        self.assertNotContains(r_pub, "Internes Werk")

        # 5. Seeder creates oeffentliche-bilder + gallery_link resolves
        seed_list_demo(count=1)
        gal_col = Collection.objects.get(slug="oeffentliche-bilder")
        self.assertTrue(gal_col.is_public)
        gal_entry = Entry.objects.create(collection=gal_col, title="Vernissage", visibility="public", created_by=self.user)
        from list_kit.models import EntryImage
        EntryImage.objects.create(entry=gal_entry, image=SimpleUploadedFile("v.png", b"\x89PNG\r\n\x1a\n", content_type="image/png"), caption="Foto 1")

        tpl = ListTemplate.objects.create(
            name="Mit Galerie",
            custom_fields_json=[{"key": "galerie", "label": "Galerie", "type": "gallery_link", "zone": "body", "show_on_card": True}],
        )
        host_col = Collection.objects.create(title="Berichte", template=tpl, owner=self.user, is_public=True)
        host_entry = Entry.objects.create(collection=host_col, title="Ausstellungsbericht", visibility="public", custom_data_json={"galerie": "oeffentliche-bilder"})
        resolve_entry_linked_galleries([host_entry])
        self.assertEqual(len(host_entry.linked_galleries), 1)
        self.assertEqual(len(host_entry.linked_galleries[0]["photos"]), 1)

    def test_collection_detail_renders_cover_media_asset_and_gallery_fallback(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        from design_studio.models import MediaAsset
        from list_kit.models import EntryImage

        self.client.force_login(self.staff)
        tpl = ListTemplate.objects.create(
            name="KosmosTpl",
            slug="kosmos-media-tpl",
            use_cover_image=True,
            use_subtitle=True,
            use_image=True,
        )
        col = Collection.objects.create(title="Kosmos", slug="kosmos-media-col", template=tpl, owner=self.staff, is_public=True)
        asset = MediaAsset.objects.create(
            title="Moodstickzz Cover",
            file=SimpleUploadedFile("moodstickzz_cover.png", b"\x89PNG\r\n\x1a\n" + b"\x00" * 32, content_type="image/png"),
        )
        e1 = Entry.objects.create(
            collection=col,
            title="Moodstickzz",
            subtitle="Wellbeing & Sensorik",
            notes="Verbinde Düfte mit Musik.",
            cover_media_asset=asset,
            visibility="public",
        )
        gal_asset = MediaAsset.objects.create(
            title="Gallery Only",
            file=SimpleUploadedFile("gallery_only.png", b"\x89PNG\r\n\x1a\n" + b"\x00" * 32, content_type="image/png"),
        )
        e2 = Entry.objects.create(collection=col, title="Galerie-Fallback", visibility="public")
        EntryImage.objects.create(entry=e2, media_asset=gal_asset, caption="Foto 1")

        self.assertEqual(e1.resolved_primary_image_url, asset.url)
        self.assertEqual(e1.resolved_primary_media_asset, asset)
        self.assertEqual(e2.resolved_primary_image_url, gal_asset.url)
        self.assertEqual(e2.resolved_primary_media_asset, gal_asset)

        res = self.client.get(reverse("list_kit:collection_detail", args=[col.id]))
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, asset.url)
        self.assertContains(res, gal_asset.url)

        # Duplicating preserves cover_media_asset and EntryImage.media_asset
        dup_res = self.client.post(reverse("list_kit:entry_duplicate", args=[col.id, e1.id]))
        self.assertEqual(dup_res.status_code, 302)
        dup = col.entries.exclude(pk=e1.id).get(title__startswith="Moodstickzz")
        self.assertEqual(dup.cover_media_asset_id, asset.id)

        # get_gallery_photos resolves EntryImage.media_asset
        from list_kit.services import get_gallery_photos
        gal_photos = get_gallery_photos(collection_slug=col.slug)
        self.assertTrue(any(p["url"] == gal_asset.url for p in gal_photos))

        # Optional show_date flag in builder_edit & collection_detail
        self.assertFalse(tpl.get_ui_style().get("show_date"))
        res_save = self.client.post(
            reverse("list_kit:builder_edit", args=[tpl.id]),
            {"name": tpl.name, "ui_show_date": "on"},
        )
        self.assertEqual(res_save.status_code, 302)
        tpl.refresh_from_db()
        self.assertTrue(tpl.get_ui_style().get("show_date"))
        res_with_date = self.client.get(reverse("list_kit:collection_detail", args=[col.id]))
        self.assertContains(res_with_date, e1.created_at.strftime("%d.%m.%Y"))

    def test_field_visibility_matrix_defaults_builder_save_and_internal_list(self):
        self.client.force_login(self.staff)
        tpl = ListTemplate.objects.create(
            name="News Matrix",
            slug="news-matrix",
            content_type="news",
            use_subtitle=True,
            use_notes=True,
            use_url=True,
            use_location=True,
            custom_fields_json=[{"key": "hinweis", "label": "Hinweis", "type": "text", "show_on_card": True}],
        )
        vis_def = tpl.get_field_visibility()
        self.assertEqual(vis_def["subtitle"], {"internal": True, "block": True, "detail": True})
        self.assertEqual(vis_def["url"], {"internal": True, "block": False, "detail": True})
        self.assertEqual(vis_def["cf:hinweis"], {"internal": True, "block": False, "detail": True})

        # FAQ defaults to block=True for all active fields
        faq_tpl = ListTemplate.objects.create(name="FAQ Matrix", slug="faq-matrix", content_type="faq", use_url=True)
        self.assertTrue(faq_tpl.get_field_visibility()["url"]["block"])

        # Save custom matrix via builder_edit: hide subtitle internally, enable location in block, hide url in detail
        import json as _json
        res_post = self.client.post(reverse("list_kit:builder_edit", args=[tpl.id]), {
            "name": "News Matrix",
            "content_type": "news",
            "use_subtitle": "on",
            "use_notes": "on",
            "use_url": "on",
            "use_location": "on",
            "cf_key": ["hinweis"],
            "cf_label": ["Hinweis"],
            "cf_type": ["text"],
            "cf_options": [""],
            "cf_zone": ["body"],
            "cf_show_card": ["1"],
            "ui_field_visibility_json": _json.dumps({
                "subtitle": {"internal": False, "block": True, "detail": True},
                "location": {"internal": True, "block": True, "detail": True},
                "url": {"internal": True, "block": False, "detail": False},
                "cf:hinweis": {"internal": False, "block": True, "detail": True},
            }),
        })
        self.assertEqual(res_post.status_code, 302)
        tpl.refresh_from_db()
        vis_after = tpl.get_field_visibility()
        self.assertFalse(vis_after["subtitle"]["internal"])
        self.assertTrue(vis_after["location"]["block"])
        self.assertFalse(vis_after["url"]["detail"])
        self.assertFalse(vis_after["cf:hinweis"]["internal"])

        # Internal collection_detail respects internal=False
        col = Collection.objects.create(title="Matrix News", slug="matrix-news", template=tpl, owner=self.staff, is_public=True)
        Entry.objects.create(
            collection=col,
            title="Sichtbarkeitstest",
            subtitle="Versteckter Untertitel",
            notes="Sichtbarer Text",
            custom_data_json={"hinweis": "Geheimer Zusatz"},
            visibility="public",
        )
        res_col = self.client.get(reverse("list_kit:collection_detail", args=[col.id]))
        self.assertEqual(res_col.status_code, 200)
        cards_html = res_col.content.decode("utf-8").split('id="newEntryModal"')[0]
        self.assertNotIn("Versteckter Untertitel", cards_html)
        self.assertNotIn("Geheimer Zusatz", cards_html)
        self.assertIn("Sichtbarer Text", cards_html)

        # Even if both use_notes and use_rich_notes + legacy card_layout are set, notes render ONCE (never duplicated)
        tpl.use_rich_notes = True
        tpl.ui_style_json = {**(tpl.ui_style_json or {}), "card_layout": {"header": [], "body": ["use_notes", "use_rich_notes"], "footer": [], "hidden": []}}
        tpl.save(update_fields=["use_rich_notes", "ui_style_json"])
        res_dedup = self.client.get(reverse("list_kit:collection_detail", args=[col.id]))
        dedup_cards = res_dedup.content.decode("utf-8").split('id="newEntryModal"')[0]
        self.assertEqual(dedup_cards.count("Sichtbarer Text"), 1)

    def test_entry_editor_renders_custom_fields_and_saves_default_url_label(self):
        self.client.force_login(self.staff)
        tpl = ListTemplate.objects.create(
            name="Kosmos Test",
            slug="kosmos-test",
            content_type="list",
            use_url=True,
            custom_fields_json=[
                {"key": "demo_link", "label": "Demo ansehen", "type": "page_link", "show_on_card": True},
            ],
            ui_style_json={"default_url_label": "Ansehen"},
        )
        col = Collection.objects.create(title="Kosmos", slug="kosmos", template=tpl, owner=self.staff, is_public=True)
        entry = Entry.objects.create(
            collection=col,
            title="Moodstickzz",
            url="https://example.org/app",
            custom_data_json={"demo_link": "https://example.org/demo"},
            visibility="public",
        )
        res = self.client.get(reverse("list_kit:entry_editor_edit", args=[col.id, entry.id]))
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, 'name="custom_demo_link"')
        self.assertContains(res, "https://example.org/demo")
        self.assertContains(res, 'placeholder="Ansehen"')

        res_save = self.client.post(reverse("list_kit:entry_edit", args=[col.id, entry.id]), {
            "title": "Moodstickzz",
            "url": "https://example.org/app",
            "url_label": "Live öffnen",
            "custom_demo_link": "https://example.org/demo-v2",
            "visibility": "public",
        })
        self.assertEqual(res_save.status_code, 302)
        entry.refresh_from_db()
        self.assertEqual(entry.url_label, "Live öffnen")
        self.assertEqual(entry.custom_data_json.get("demo_link"), "https://example.org/demo-v2")

    def test_all_field_defs_and_hidden_custom_fields_editor_roundtrip(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        from list_kit.services import FIELD_DEFS, seed_default_templates

        self.client.force_login(self.user)
        seed_default_templates()
        news_seed = ListTemplate.objects.get(slug="news-aktuelles")
        self.assertTrue(news_seed.use_cover_image)
        self.assertTrue(news_seed.use_document)

        all_flags = {f["key"]: True for f in FIELD_DEFS}
        tpl = ListTemplate.objects.create(
            name="Vollvertrag News",
            slug="vollvertrag-news",
            content_type="news",
            custom_fields_json=[
                {"key": "detail_only", "label": "Nur Detail", "type": "text", "zone": "hidden", "show_on_card": False},
                {"key": "kontakt_mail", "label": "Kontakt-Mail", "type": "email", "zone": "body", "show_on_card": True},
                {"key": "zusatz_bild", "label": "Zusatzbild", "type": "image", "zone": "body", "show_on_card": True},
            ],
            **all_flags,
        )
        col = Collection.objects.create(title="Vertrags-News", slug="vertrags-news", template=tpl, owner=self.user, is_public=True)
        res = self.client.get(reverse("list_kit:entry_editor_new", args=[col.id]))
        self.assertEqual(res.status_code, 200)
        for expected_input in (
            'name="title"', 'name="subtitle"', 'name="notes"', 'name="status"',
            'name="start_date"', 'name="end_date"', 'name="reminder_at"',
            'name="amount_value"', 'name="amount_unit"', 'name="price"', 'name="rating"',
            'name="url"', 'name="url_label"', 'name="cover_media_asset_id"', 'name="images"',
            'name="location"', 'name="documents"', 'name="position"',
            'name="custom_detail_only"', 'name="custom_kontakt_mail"', 'name="custom_zusatz_bild"',
        ):
            self.assertContains(res, expected_input)

        pdf = SimpleUploadedFile("flyer.pdf", b"%PDF-1.4\n%%EOF\n", content_type="application/pdf")
        save_res = self.client.post(
            reverse("list_kit:entry_add", args=[col.id]),
            {
                "title": "News mit Vertrag",
                "subtitle": "Kurzer Teaser",
                "notes": "<p>Text</p>",
                "amount_value": "5",
                "amount_unit": "Stk",
                "rating": "4",
                "custom_detail_only": "Geheimdetail",
                "custom_kontakt_mail": "info@example.org",
                "documents": pdf,
                "new_document_titles": "Flyer 2026",
                "new_documents_public": "1",
                "visibility": "public",
            },
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(save_res.status_code, 200)
        data = save_res.json()
        self.assertTrue(data["ok"])
        self.assertEqual(len(data["documents"]), 1)
        entry = Entry.objects.get(pk=data["pk"])
        self.assertEqual(entry.custom_data_json.get("detail_only"), "Geheimdetail")
        self.assertEqual(entry.rating, 4)
        self.assertEqual(entry.documents.count(), 1)

        legacy_tpl = ListTemplate.objects.create(name="Alt-News", slug="alt-news", content_type="news", use_cover_image=False)
        legacy_col = Collection.objects.create(title="Alt-News", slug="alt-news-col", template=legacy_tpl, owner=self.user, is_public=True)
        tiny_png = SimpleUploadedFile("cov.png", b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0\x00\x00\x03\x01\x01\x00\x18\xdd\x8d\xb0\x00\x00\x00\x00IEND\xaeB`\x82", content_type="image/png")
        r_leg = self.client.post(reverse("list_kit:entry_add", args=[legacy_col.id]), {"title": "Alt mit Cover", "cover_image": tiny_png, "visibility": "public"})
        self.assertEqual(r_leg.status_code, 302)
        leg_entry = Entry.objects.get(collection=legacy_col, title="Alt mit Cover")
        self.assertTrue(bool(leg_entry.cover_media_asset_id or leg_entry.cover_image))

    def test_collection_edit_updates_title_description_and_visibility_keeping_slug(self):
        self.client.force_login(self.user)
        tpl = ListTemplate.objects.create(name="Galerie", slug="gal-edit-test", content_type="list")
        col = Collection.objects.create(title="Alte Galerie", slug="alte-galerie", template=tpl, owner=self.user, is_public=False)

        r_list = self.client.get(reverse("list_kit:collection_list"))
        self.assertContains(r_list, reverse("list_kit:collection_edit", args=[col.id]))
        self.assertContains(r_list, reverse("list_kit:collection_delete", args=[col.id]))

        r_edit = self.client.post(reverse("list_kit:collection_edit", args=[col.id]), {
            "title": "Neue Galerie 2026",
            "description": "Sommerbilder",
            "is_public": "on",
            "next": reverse("list_kit:collection_list"),
        })
        self.assertEqual(r_edit.status_code, 302)
        col.refresh_from_db()
        self.assertEqual(col.title, "Neue Galerie 2026")
        self.assertEqual(col.description, "Sommerbilder")
        self.assertTrue(col.is_public)
        self.assertEqual(col.slug, "alte-galerie")

    def test_instant_delete_entry_image_and_document(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        from list_kit.models import EntryDocument, EntryImage

        self.client.force_login(self.user)
        tpl = ListTemplate.objects.create(name="Gal Del", slug="gal-del-test", content_type="news", use_image=True, use_document=True)
        col = Collection.objects.create(title="Gal Del", slug="gal-del-col", template=tpl, owner=self.user, is_public=True)
        entry = Entry.objects.create(collection=col, title="Eintrag", visibility="public")
        png = SimpleUploadedFile("a.png", b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0\x00\x00\x03\x01\x01\x00\x18\xdd\x8d\xb0\x00\x00\x00\x00IEND\xaeB`\x82", content_type="image/png")
        img = EntryImage.objects.create(entry=entry, image=png)
        doc = EntryDocument.objects.create(entry=entry, title="Flyer", file=SimpleUploadedFile("f.pdf", b"%PDF-1.4\n%%EOF\n", content_type="application/pdf"))

        r_ed = self.client.get(reverse("list_kit:entry_editor_edit", args=[col.id, entry.id]))
        self.assertContains(r_ed, 'data-multiple="1"')
        self.assertContains(r_ed, "lk-instant-del-btn")
        self.assertNotContains(r_ed, 'name="delete_image_ids"')

        r_di = self.client.post(reverse("list_kit:entry_image_delete", args=[col.id, entry.id, img.id]))
        self.assertEqual(r_di.status_code, 200)
        self.assertEqual(entry.images.count(), 0)

        r_dd = self.client.post(reverse("list_kit:entry_document_delete", args=[col.id, entry.id, doc.id]))
        self.assertEqual(r_dd.status_code, 200)
        self.assertEqual(entry.documents.count(), 0)

    def _spam_fields(self, col, age_seconds=10, solve=True, use_math=False, difficulty=8):
        import time
        from unittest.mock import patch
        from django.test import override_settings
        from list_kit.antispam import (
            HONEYPOT_FIELD,
            MATH_FIELD,
            POW_FIELD,
            TOKEN_FIELD,
            issue_form_challenge,
            solve_pow,
        )

        with override_settings(LIST_KIT_SPAM_POW_DIFFICULTY=difficulty):
            with patch("list_kit.antispam.time.time", return_value=time.time() - age_seconds):
                ch = issue_form_challenge(col.id)
        data = {
            HONEYPOT_FIELD: "",
            TOKEN_FIELD: ch["token"],
        }
        if use_math:
            data[MATH_FIELD] = str(ch["math_a"] + ch["math_b"])
        elif solve:
            data[POW_FIELD] = solve_pow(ch["pow_salt"], ch["pow_difficulty"])
        return data

    def test_public_submit_antispam_layers(self):
        from django.core.cache import cache
        from django.template import Context, Template
        from django.test import override_settings
        from list_kit.antispam import HONEYPOT_FIELD, MATH_FIELD, POW_FIELD, TOKEN_FIELD

        cache.clear()
        seed_default_templates()
        form_tpl = ListTemplate.objects.get(slug="kontakt-anfragen")
        col = Collection.objects.create(
            title="Kontakt Spam Test",
            template=form_tpl,
            owner=self.staff,
            is_public=True,
            allow_public_submit=True,
        )
        other_col = Collection.objects.create(
            title="Anderes Formular",
            template=form_tpl,
            owner=self.staff,
            is_public=True,
            allow_public_submit=True,
        )
        url = reverse("list_kit:public_submit", args=[col.id])
        anon = Client()

        # 0. Template tag renders all anti-spam fields
        rendered = Template("{% load list_kit_tags %}{% list_kit_spam_fields col %}").render(Context({"col": col}))
        self.assertIn(f'name="{HONEYPOT_FIELD}"', rendered)
        self.assertIn(f'name="{TOKEN_FIELD}"', rendered)
        self.assertIn(f'name="{POW_FIELD}"', rendered)
        self.assertIn(f'name="{MATH_FIELD}"', rendered)

        # 1. Honeypot filled -> Silent Drop (no Entry)
        hp_fields = self._spam_fields(col)
        hp_fields[HONEYPOT_FIELD] = "https://bot.example"
        r_hp = anon.post(url, {"title": "Bot Spam", "notes": "Buy now", **hp_fields})
        self.assertEqual(r_hp.status_code, 302)
        self.assertEqual(Entry.objects.filter(collection=col).count(), 0)

        # 2. Missing / invalid token -> blocked
        r_no_tok = anon.post(url, {"title": "No Token", "notes": "Hello"})
        self.assertEqual(r_no_tok.status_code, 302)
        self.assertEqual(Entry.objects.filter(collection=col).count(), 0)

        # 3. Wrong collection token -> blocked
        r_wrong_col = anon.post(url, {"title": "Wrong Col", **self._spam_fields(other_col)})
        self.assertEqual(r_wrong_col.status_code, 302)
        self.assertEqual(Entry.objects.filter(collection=col).count(), 0)

        # 4. Too fast (< 3s) -> blocked
        r_fast = anon.post(url, {"title": "Too Fast", **self._spam_fields(col, age_seconds=0)})
        self.assertEqual(r_fast.status_code, 302)
        self.assertEqual(Entry.objects.filter(collection=col).count(), 0)

        # 5. Missing PoW & wrong math -> blocked
        bad_pow = self._spam_fields(col, solve=False)
        bad_pow[MATH_FIELD] = "999"
        r_pow = anon.post(url, {"title": "Bad PoW", **bad_pow})
        self.assertEqual(r_pow.status_code, 302)
        self.assertEqual(Entry.objects.filter(collection=col).count(), 0)

        # 6. Valid PoW submission -> accepted + open redirect neutralized
        valid_fields = self._spam_fields(col)
        r_ok = anon.post(url, {
            "title": "Echte Anfrage 1",
            "notes": "Hallo liebes Team!",
            "next": "https://evil.example/phish",
            **valid_fields,
        })
        self.assertEqual(r_ok.status_code, 302)
        self.assertNotIn("evil.example", r_ok["Location"])
        self.assertEqual(Entry.objects.filter(collection=col, title="Echte Anfrage 1").count(), 1)

        # 7. Replay of same token/nonce -> blocked
        r_replay = anon.post(url, {"title": "Replay Versuch", "notes": "Anders", **valid_fields})
        self.assertEqual(r_replay.status_code, 302)
        self.assertEqual(Entry.objects.filter(collection=col, title="Replay Versuch").count(), 0)

        # 8. Duplicate content with fresh token -> Silent Drop
        r_dup = anon.post(url, {
            "title": "Echte Anfrage 1",
            "notes": "Hallo liebes Team!",
            **self._spam_fields(col),
        })
        self.assertEqual(r_dup.status_code, 302)
        self.assertEqual(Entry.objects.filter(collection=col, title="Echte Anfrage 1").count(), 1)

        # 9. Valid <noscript> math fallback (no PoW) -> accepted
        r_math = anon.post(url, {
            "title": "No-JS Anfrage",
            "notes": "Ohne JavaScript gesendet.",
            **self._spam_fields(col, solve=False, use_math=True),
        })
        self.assertEqual(r_math.status_code, 302)
        self.assertEqual(Entry.objects.filter(collection=col, title="No-JS Anfrage").count(), 1)

        # 10. Link-Spam (> 2 URLs) & BBCode -> Silent Drop
        r_links = anon.post(url, {
            "title": "SEO Offer",
            "notes": "Visit https://a.example https://b.example and www.c.example now!",
            **self._spam_fields(col),
        })
        self.assertEqual(r_links.status_code, 302)
        self.assertEqual(Entry.objects.filter(collection=col, title="SEO Offer").count(), 0)

        r_bb = anon.post(url, {
            "title": "BBCode Spam",
            "notes": "Check [url=https://spam.example]here[/url]",
            **self._spam_fields(col),
        })
        self.assertEqual(r_bb.status_code, 302)
        self.assertEqual(Entry.objects.filter(collection=col, title="BBCode Spam").count(), 0)

        # 11. IP Rate-Limit (X-Forwarded-For)
        cache.clear()
        with override_settings(LIST_KIT_SPAM_RATE_LIMIT_SHORT=2):
            for idx in range(2):
                r_rl = anon.post(
                    url,
                    {"title": f"RL OK {idx}", "notes": f"Msg {idx}", **self._spam_fields(col)},
                    HTTP_X_FORWARDED_FOR="203.0.113.42, 10.0.0.1",
                )
                self.assertEqual(r_rl.status_code, 302)
            r_rl_block = anon.post(
                url,
                {"title": "RL Blocked", "notes": "Too many", **self._spam_fields(col)},
                HTTP_X_FORWARDED_FOR="203.0.113.42, 10.0.0.1",
            )
            self.assertEqual(r_rl_block.status_code, 302)
            self.assertEqual(Entry.objects.filter(collection=col, title="RL Blocked").count(), 0)


if __name__ == "__main__":
    import unittest
    from django.test.utils import setup_test_environment, teardown_test_environment

    setup_test_environment()
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(ListKitTests)
    old_config = django.db.connections.databases["default"].copy()
    from django.test.runner import DiscoverRunner
    runner = DiscoverRunner(verbosity=2)
    old = runner.setup_databases()
    result = runner.run_suite(suite)
    runner.teardown_databases(old)
    teardown_test_environment()
    sys.exit(0 if result.wasSuccessful() else 1)
