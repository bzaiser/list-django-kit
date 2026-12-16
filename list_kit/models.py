import uuid

from django.conf import settings
from django.db import models
from django.utils.text import slugify


def _clean_list_upload(folder: str, instance, filename: str) -> str:
    import os
    import re
    import uuid
    from django.utils.text import slugify
    ext = os.path.splitext(os.path.basename(filename or ""))[1].lower() or ".jpg"
    stem = os.path.splitext(os.path.basename(filename or ""))[0]
    ugly = re.match(
        r"^(?:gemini[_\-\s]*generated[_\-\s]*image|whatsapp[_\-\s]*image|img|pxl|dsc|dcim|screenshot|bildschirmfoto|photo|image|unnamed)[_\-\s0-9a-z]*$",
        stem,
        re.I,
    )
    title_hint = getattr(instance, "title", "") or getattr(getattr(instance, "entry", None), "title", "")
    base = slugify(title_hint)[:44] if (title_hint and (ugly or not stem)) else (slugify(stem)[:44] if not ugly else "bild")
    base = base.strip("-") or "bild"
    return f"{folder}/{base}-{uuid.uuid4().hex[:6]}{ext}"


def list_cover_upload_to(instance, filename):
    return _clean_list_upload("list_kit_covers", instance, filename)


def list_photo_upload_to(instance, filename):
    return _clean_list_upload("list_kit_photos", instance, filename)


class ListTemplate(models.Model):
    CONTENT_TYPE_CHOICES = [
        ("list", "Liste"),
        ("gallery", "Bildergalerie / Fotoalbum"),
        ("news", "News / Beitrag"),
        ("faq", "FAQ"),
        ("form_inbox", "Formular-Eingang"),
    ]
    INBOX_LOGIC_CHOICES = [
        ("auto", "Automatisch (nach Vorlage)"),
        ("inquiry", "Kontakt & Anfrage"),
        ("course_registration", "Kurs- & Veranstaltungsanmeldung"),
        ("membership_application", "Mitgliedsantrag / Aufnahme"),
        ("cancellation", "Kündigung / Austritt"),
        ("newsletter", "Newsletter / Verteiler"),
        ("simple_inbox", "Nur Eingang (ohne Personen-Logik)"),
    ]

    name = models.CharField(max_length=120)
    slug = models.SlugField(unique=True, max_length=140)
    icon = models.CharField(max_length=40, default="bi-card-checklist")
    description = models.TextField(blank=True, default="")
    content_type = models.CharField(max_length=20, choices=CONTENT_TYPE_CHOICES, default="list")
    inbox_logic = models.CharField(max_length=32, choices=INBOX_LOGIC_CHOICES, default="auto", blank=True)

    use_notes = models.BooleanField(default=True)
    use_subtitle = models.BooleanField(default=False)
    use_rich_notes = models.BooleanField(default=False)
    use_status = models.BooleanField(default=True)
    use_start_date = models.BooleanField(default=False)
    use_end_date = models.BooleanField(default=False)
    use_reminder = models.BooleanField(default=False)
    use_amount = models.BooleanField(default=False)
    use_price = models.BooleanField(default=False)
    use_rating = models.BooleanField(default=False)
    use_url = models.BooleanField(default=False)
    use_cover_image = models.BooleanField(default=False)
    use_image = models.BooleanField(default=False)
    use_image_checklist = models.BooleanField(default=False)
    use_location = models.BooleanField(default=False)
    use_category = models.BooleanField(default=False)
    use_master_status = models.BooleanField(default=False)
    use_person = models.BooleanField(default=False)
    use_document = models.BooleanField(default=False)
    use_position = models.BooleanField(default=False)

    custom_fields_json = models.JSONField(default=list, blank=True)
    allowed_statuses_json = models.JSONField(default=list, blank=True)
    ui_style_json = models.JSONField(default=dict, blank=True)
    summary_rule_json = models.JSONField(default=dict, blank=True)

    is_system = models.BooleanField(default=False)
    is_internal_only = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    @property
    def effective_internal_only(self) -> bool:
        return bool(self.is_internal_only or self.slug == "protokoll")

    class Meta:
        ordering = ["name"]

    def save(self, *args, **kwargs):
        if not self.slug:
            base = slugify(self.name) or "template"
            cand = base
            idx = 2
            while ListTemplate.objects.filter(slug=cand).exclude(pk=self.pk).exists():
                cand = f"{base}-{idx}"
                idx += 1
            self.slug = cand
        super().save(*args, **kwargs)

    def get_ui_style(self) -> dict:
        defaults = {
            "layout_mode": "row",
            "card_width": "1/3",
            "density": "normal",
            "show_creator": True,
            "show_date": False,
            "genre": "",
            "card_layout": None,
            "field_visibility": {},
        }
        if isinstance(self.ui_style_json, dict):
            defaults.update(self.ui_style_json)
        return defaults

    CANONICAL_FIELD_FLAGS = (
        ("subtitle", "use_subtitle"),
        ("notes", "use_notes"),
        ("start_date", "use_start_date"),
        ("end_date", "use_end_date"),
        ("url", "use_url"),
        ("location", "use_location"),
        ("category", "use_category"),
        ("master_status", "use_master_status"),
        ("price", "use_price"),
        ("amount", "use_amount"),
        ("rating", "use_rating"),
        ("person", "use_person"),
        ("document", "use_document"),
    )

    def get_field_visibility(self) -> dict:
        """Return canonical per-field visibility across internal list, website block, and detail view."""
        ui = self.get_ui_style()
        saved = ui.get("field_visibility") if isinstance(ui.get("field_visibility"), dict) else {}
        card_layout = ui.get("card_layout") if isinstance(ui.get("card_layout"), dict) else {}
        hidden_internal = set(card_layout.get("hidden") or [])
        is_faq = self.content_type == "faq"
        block_defaults = {"subtitle", "notes", "start_date"}

        result = {}
        for ckey, flag in self.CANONICAL_FIELD_FLAGS:
            active = bool(getattr(self, flag, False))
            if ckey == "notes":
                active = active or bool(getattr(self, "use_rich_notes", False))
            if not active:
                continue
            raw = saved.get(ckey) or saved.get(flag)
            if isinstance(raw, dict):
                result[ckey] = {
                    "internal": bool(raw.get("internal", flag not in hidden_internal)),
                    "block": bool(raw.get("block", True if is_faq else (ckey in block_defaults))),
                    "detail": bool(raw.get("detail", True)),
                }
            else:
                result[ckey] = {
                    "internal": flag not in hidden_internal,
                    "block": True if is_faq else (ckey in block_defaults),
                    "detail": True,
                }

        for cf in (self.custom_fields_json or []):
            if not isinstance(cf, dict):
                continue
            raw_k = str(cf.get("key") or "").strip()
            if not raw_k:
                continue
            ckey = f"cf:{raw_k}"
            raw = saved.get(ckey)
            internal_def = (ckey not in hidden_internal) and (cf.get("show_on_card", True) is not False)
            if isinstance(raw, dict):
                result[ckey] = {
                    "internal": bool(raw.get("internal", internal_def)),
                    "block": bool(raw.get("block", True if is_faq else False)),
                    "detail": bool(raw.get("detail", True)),
                }
            else:
                result[ckey] = {
                    "internal": internal_def,
                    "block": True if is_faq else False,
                    "detail": True,
                }
        return result

    def get_effective_statuses(self) -> list[dict]:
        if isinstance(self.allowed_statuses_json, list) and self.allowed_statuses_json:
            return self.allowed_statuses_json
        return [
            {"key": "open", "label": "Offen", "completes": False},
            {"key": "done", "label": "Erledigt", "completes": True},
        ]

    def get_effective_inbox_logic(self) -> str:
        valid = {k for k, _ in self.INBOX_LOGIC_CHOICES if k != "auto"}
        raw = (self.inbox_logic or "auto").strip()
        if raw in valid:
            return raw
        slug_map = {
            "mitgliedsantrag": "membership_application",
            "kurs-anmeldung": "course_registration",
            "kuendigung": "cancellation",
            "newsletter-abo": "newsletter",
            "kontakt-anfragen": "inquiry",
        }
        if self.slug in slug_map:
            return slug_map[self.slug]
        cf_keys = {
            str(cf.get("key") or "").lower()
            for cf in (self.custom_fields_json or [])
            if isinstance(cf, dict)
        }
        if cf_keys & {"vorname", "nachname", "absender_name", "name", "absender_email", "email"}:
            return "inquiry"
        return "simple_inbox"

    def get_inbox_capabilities(self) -> dict:
        logic = self.get_effective_inbox_logic()
        cf_keys = {
            str(cf.get("key") or "").lower()
            for cf in (self.custom_fields_json or [])
            if isinstance(cf, dict)
        }
        has_person_fields = bool(
            cf_keys & {"vorname", "nachname", "absender_name", "name", "absender_email", "email"}
        )
        if logic == "membership_application":
            person_action = "membership"
            action_label = "Als Mitglied aufnehmen"
            action_icon = "bi-person-plus-fill"
        elif logic == "course_registration":
            person_action = "guest_participant"
            action_label = "Als Gast / TN anlegen"
            action_icon = "bi-person-plus"
        elif logic == "cancellation":
            person_action = "cancellation"
            action_label = "Austritt eintragen"
            action_icon = "bi-person-dash"
        elif logic == "inquiry" and has_person_fields:
            person_action = "contact"
            action_label = "Als Kontakt speichern"
            action_icon = "bi-person-vcard"
        else:
            person_action = "none"
            action_label = ""
            action_icon = ""
        return {
            "logic": logic,
            "show_waitlist": logic == "course_registration",
            "show_paid": logic in ("course_registration", "membership_application") or bool(self.use_price),
            "show_attended": logic == "course_registration",
            "person_action": person_action,
            "person_action_label": action_label,
            "person_action_icon": action_icon,
            "can_adopt_person": self.content_type == "form_inbox" and person_action != "none",
        }

    def __str__(self):
        return self.name


class Collection(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    title = models.CharField(max_length=200)
    slug = models.SlugField(blank=True, max_length=220)
    template = models.ForeignKey(ListTemplate, on_delete=models.PROTECT, related_name="collections")
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="list_kit_collections",
    )
    responsible_user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="list_kit_responsible_collections",
    )
    shared_with = models.ManyToManyField(
        settings.AUTH_USER_MODEL,
        blank=True,
        related_name="list_kit_shared_collections",
    )
    description = models.TextField(blank=True, default="")
    is_public = models.BooleanField(default=False)
    allow_public_submit = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]

    def save(self, *args, **kwargs):
        if not self.slug:
            self.slug = slugify(self.title)[:200] or str(self.id)[:8]
        if self.template_id:
            try:
                if self.template.effective_internal_only:
                    self.is_public = False
                    self.allow_public_submit = False
            except Exception:
                pass
        super().save(*args, **kwargs)

    def __str__(self):
        return self.title


class Entry(models.Model):
    VISIBILITY_CHOICES = [
        ("draft", "Entwurf"),
        ("restricted", "Nur Vorstand / Leitung"),
        ("internal", "Intern (Mitglieder)"),
        ("public", "Öffentlich"),
        ("archived", "Archiviert"),
    ]

    collection = models.ForeignKey(Collection, on_delete=models.CASCADE, related_name="entries")
    title = models.CharField(max_length=255)
    subtitle = models.CharField(max_length=280, blank=True, default="")
    notes = models.TextField(blank=True, default="")
    status = models.CharField(max_length=40, default="open")
    is_completed = models.BooleanField(default=False)
    visibility = models.CharField(max_length=20, choices=VISIBILITY_CHOICES, default="internal")
    slug = models.SlugField(max_length=260, blank=True, default="")
    is_pinned = models.BooleanField(default=False)
    publish_at = models.DateTimeField(null=True, blank=True)
    expires_at = models.DateTimeField(null=True, blank=True)

    start_date = models.DateTimeField(null=True, blank=True)
    end_date = models.DateTimeField(null=True, blank=True)
    reminder_at = models.DateTimeField(null=True, blank=True)
    amount_value = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    amount_unit = models.CharField(max_length=30, blank=True, default="")
    price = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    rating = models.PositiveSmallIntegerField(null=True, blank=True)
    url = models.CharField(max_length=300, blank=True, default="")
    url_label = models.CharField(max_length=120, blank=True, default="")
    location = models.CharField(max_length=160, blank=True, default="")
    image_url = models.URLField(blank=True, default="")
    cover_image = models.FileField(upload_to=list_cover_upload_to, blank=True, null=True)
    cover_media_asset = models.ForeignKey(
        "design_studio.MediaAsset",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )
    category_id = models.PositiveIntegerField(null=True, blank=True)
    category_label = models.CharField(max_length=120, blank=True, default="")
    master_status_id = models.PositiveIntegerField(null=True, blank=True)
    master_status_label = models.CharField(max_length=120, blank=True, default="")
    person_id = models.PositiveIntegerField(null=True, blank=True)
    person_label = models.CharField(max_length=160, blank=True, default="")
    linked_document_id = models.PositiveIntegerField(null=True, blank=True)

    custom_data_json = models.JSONField(default=dict, blank=True)
    position = models.PositiveIntegerField(default=0)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="list_kit_entries",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-is_pinned", "is_completed", "position", "-created_at"]
        indexes = [
            models.Index(fields=["collection", "-is_pinned", "position", "-created_at"], name="list_entry_col_order_idx"),
            models.Index(fields=["status"], name="list_entry_status_idx"),
        ]

    def save(self, *args, **kwargs):
        if self.collection_id:
            try:
                if self.collection.template.effective_internal_only:
                    if self.visibility == "public":
                        self.visibility = "restricted"
                    self.is_pinned = False
            except Exception:
                pass
        if not self.slug:
            base = slugify(self.title)[:240] or "entry"
            cand = base
            idx = 2
            while Entry.objects.filter(collection=self.collection, slug=cand).exclude(pk=self.pk).exists():
                cand = f"{base[:230]}-{idx}"
                idx += 1
            self.slug = cand
        super().save(*args, **kwargs)

    def is_currently_published(self) -> bool:
        try:
            if self.collection_id and self.collection.template.effective_internal_only:
                return False
        except Exception:
            pass
        if self.visibility != "public":
            return False
        from django.utils import timezone
        now = timezone.now()
        if self.publish_at and self.publish_at > now:
            return False
        if self.expires_at and self.expires_at <= now:
            return False
        return True

    def get_custom_field_display(self) -> list[dict]:
        fields = getattr(self.collection.template, "custom_fields_json", None) or []
        data = self.custom_data_json if isinstance(self.custom_data_json, dict) else {}
        result = []
        for f in fields:
            key = f.get("key")
            if not key or key not in data:
                continue
            val = data.get(key)
            if val is None or val == "" or val is False:
                continue
            if f.get("type") == "checkbox":
                val = "Ja"
            elif f.get("type") == "currency":
                curr = (f.get("options") or "€").strip() or "€"
                val = f"{val} {curr}"
            elif f.get("type") == "multiselect" and isinstance(val, list):
                if not val:
                    continue
                val = ", ".join(str(v) for v in val)
            result.append({
                "key": key,
                "label": f.get("label", key),
                "type": f.get("type", "text"),
                "value": val,
                "is_external": str(val).strip().lower().startswith(("http://", "https://", "//")),
                "show_on_card": f.get("show_on_card", True),
                "zone": f.get("zone", "body"),
            })
        return result

    @property
    def resolved_cover_url(self) -> str:
        if self.cover_media_asset_id:
            try:
                if self.cover_media_asset and self.cover_media_asset.url:
                    return self.cover_media_asset.url
            except Exception:
                pass
        if self.cover_image:
            try:
                return self.cover_image.url
            except Exception:
                pass
        return (self.image_url or "").strip()

    @property
    def resolved_primary_media_asset(self):
        if self.cover_media_asset_id:
            try:
                if self.cover_media_asset and self.cover_media_asset.url:
                    return self.cover_media_asset
            except Exception:
                pass
        first_img = self.images.first()
        if first_img and first_img.media_asset_id:
            try:
                if first_img.media_asset and first_img.media_asset.url:
                    return first_img.media_asset
            except Exception:
                pass
        return None

    @property
    def resolved_primary_image_url(self) -> str:
        cov = self.resolved_cover_url
        if cov:
            return cov
        first_img = self.images.first()
        if first_img:
            return first_img.resolved_url
        return ""

    def get_all_photos(self) -> list[dict]:
        photos = []
        if self.image_url:
            photos.append({
                "id": None,
                "url": self.image_url,
                "thumb_url": self.image_url,
                "caption": "",
                "is_checked": False,
                "is_legacy": True,
            })
        for img in self.images.all():
            asset = getattr(img, "media_asset", None)
            full_url = asset.url if asset and asset.url else (img.image.url if img.image else "")
            thumb_url = asset.thumb_url if asset and asset.thumb_url else full_url
            if not full_url:
                continue
            photos.append({
                "id": img.id,
                "url": full_url,
                "thumb_url": thumb_url,
                "caption": img.caption or "",
                "is_checked": img.is_checked,
                "is_legacy": False,
            })
        return photos

    def photo_checklist_summary(self):
        imgs = list(self.images.all())
        if not imgs:
            return None
        done = sum(1 for img in imgs if img.is_checked)
        return {"done": done, "total": len(imgs)}

    @property
    def resolved_subtitle(self) -> str:
        """Return Entry.subtitle or fall back to legacy custom_data_json['teaser']."""
        sub = (self.subtitle or "").strip()
        if sub:
            return sub
        data = self.custom_data_json if isinstance(self.custom_data_json, dict) else {}
        return str(data.get("teaser") or "").strip()

    @property
    def is_external_url(self) -> bool:
        u = (self.url or "").strip().lower()
        return u.startswith("http://") or u.startswith("https://") or u.startswith("//")

    def __str__(self):
        return self.title


class EntryImage(models.Model):
    entry = models.ForeignKey(Entry, on_delete=models.CASCADE, related_name="images")
    image = models.FileField(upload_to=list_photo_upload_to, blank=True, null=True)
    media_asset = models.ForeignKey(
        "design_studio.MediaAsset",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )
    caption = models.CharField(max_length=200, blank=True, default="")
    is_checked = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["id"]

    @property
    def resolved_url(self) -> str:
        if self.media_asset_id:
            try:
                if self.media_asset and self.media_asset.url:
                    return self.media_asset.url
            except Exception:
                pass
        if self.image:
            try:
                return self.image.url
            except Exception:
                pass
        return ""

    def __str__(self):
        return f"Foto für {self.entry.title}"


class EntryDocument(models.Model):
    entry = models.ForeignKey(Entry, on_delete=models.CASCADE, related_name="documents")
    file = models.FileField(upload_to="list_kit_docs/")
    title = models.CharField(max_length=200, blank=True, default="")
    is_public = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["id"]

    @property
    def filename(self) -> str:
        name = (self.file.name or "").rsplit("/", 1)[-1]
        return self.title or name or "Dokument"

    def __str__(self):
        return self.filename
