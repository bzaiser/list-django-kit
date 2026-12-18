from decimal import Decimal, InvalidOperation
from io import BytesIO
import json

from django.contrib import messages
from django.contrib.admin.views.decorators import staff_member_required
from django.contrib.auth.decorators import login_required
from django.core.files.base import ContentFile
from django.db.models import Count, Q
from django.http import HttpResponse, HttpResponseForbidden, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.template.loader import get_template
from django.urls import reverse
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.text import slugify
from django.views.decorators.http import require_POST

from .antispam import verify_public_submit
from .models import Collection, Entry, EntryDocument, EntryImage, ListTemplate
from .services import (
    FIELD_DEFS,
    get_domain_masterdata_choices,
    get_inbox_logic_catalog,
    get_linked_domain_document,
    get_public_gallery_collections,
    get_site_page_choices,
    notify_staff_submission,
    resolve_entry_linked_galleries,
    sanitize_rich_html,
    seed_default_templates,
)


def _can_manage_protocols(user) -> bool:
    from design_studio.permissions import user_has_role
    return user_has_role(user, "protocol_manage", allow_when_no_groups=True)


def _user_can_access_collection(user, collection: Collection, write: bool = False) -> bool:
    tpl = getattr(collection, "template", None)
    is_inbox = getattr(tpl, "content_type", "") == "form_inbox"
    is_internal_only = bool(getattr(tpl, "effective_internal_only", False))
    if user and user.is_authenticated:
        if user.is_superuser or collection.owner_id == user.id or collection.responsible_user_id == user.id:
            return True
        if collection.shared_with.filter(pk=user.pk).exists():
            return True
        if is_inbox:
            if _can_manage_form_inboxes(user):
                return True
            return False
        if is_internal_only:
            if _can_manage_protocols(user):
                return True
            if not write and collection.entries.filter(visibility="internal").exists():
                return True
            return False
        from design_studio.permissions import get_role_group_names
        if collection.is_public and user.groups.filter(name__in=get_role_group_names("editorial")).exists():
            return True
    if not write and not is_inbox and not is_internal_only and collection.is_public:
        return True
    return False


def _user_allowed_collections(user):
    if user.is_superuser:
        return Collection.objects.all()
    q = Q(owner=user) | Q(responsible_user=user) | Q(shared_with=user)
    if _can_manage_form_inboxes(user):
        q |= Q(template__content_type="form_inbox")
    if _can_manage_protocols(user):
        q |= Q(template__is_internal_only=True) | Q(template__slug="protokoll")
    else:
        q |= (
            (Q(template__is_internal_only=True) | Q(template__slug="protokoll"))
            & Q(entries__visibility="internal")
        )
    from design_studio.permissions import get_role_group_names
    if user.groups.filter(name__in=get_role_group_names("editorial")).exists():
        q |= (
            Q(is_public=True)
            & ~Q(template__content_type="form_inbox")
            & ~Q(template__is_internal_only=True)
            & ~Q(template__slug="protokoll")
        )
    return Collection.objects.filter(q).distinct()


def _can_manage_collections(user) -> bool:
    from design_studio.permissions import user_has_role
    return user_has_role(user, "list_manage", allow_when_no_groups=True)


def _can_manage_form_inboxes(user) -> bool:
    from design_studio.permissions import user_has_role
    return user_has_role(user, "form_inbox_manage", allow_when_no_groups=True)


def _unique_collection_slug(base_slug: str) -> str:
    base = slugify(base_slug or "formular")[:100] or "formular"
    cand = base
    idx = 2
    while Collection.objects.filter(slug=cand).exists():
        cand = f"{base[:90]}-{idx}"
        idx += 1
    return cand


def _decorate_collection_card(c):
    from .services import get_portfolio_labels

    tpl = c.template
    slug = getattr(tpl, "slug", "") or ""
    ctype = getattr(tpl, "content_type", "list")
    total = getattr(c, "total_count", c.open_count + c.done_count)
    if slug == "meine-werke-tpl":
        pl = get_portfolio_labels()
        c.kind_key, c.kind_label, c.state_idx = "artwork", pl["badge"], 6
        c.metric_label = f"{total} {pl['item_plural']}"
    elif ctype == "news":
        c.kind_key, c.kind_label, c.state_idx = "news", "News", 2
        c.metric_label = f"{total} Beiträge"
    elif ctype == "gallery" or slug in ("fotoalbum", "foto-galerie-tpl"):
        c.kind_key, c.kind_label, c.state_idx = "gallery", "Galerie", 4
        c.metric_label = f"{total} Alben"
    elif ctype == "faq":
        c.kind_key, c.kind_label, c.state_idx = "faq", "FAQ", 5
        c.metric_label = f"{total} Fragen"
    elif slug == "protokoll":
        c.kind_key, c.kind_label, c.state_idx = "list", "Protokoll", 3
        c.metric_label = f"{total} Einträge"
    else:
        c.kind_key, c.kind_label, c.state_idx = "list", "Liste", 1
        c.metric_label = f"{c.open_count} / {c.done_count}"
    return c


@login_required
def collection_list_view(request):
    seed_default_templates()
    qs = list(
        _user_allowed_collections(request.user)
        .select_related("template", "owner")
        .annotate(
            total_count=Count("entries"),
            open_count=Count("entries", filter=Q(entries__is_completed=False)),
            done_count=Count("entries", filter=Q(entries__is_completed=True)),
        )
    )
    can_manage = _can_manage_collections(request.user)
    regular_collections = []
    artwork_collections = []
    type_counts = {"all": 0, "news": 0, "gallery": 0, "faq": 0, "list": 0, "artwork": 0}
    for c in qs:
        if c.template.content_type == "form_inbox":
            continue
        _decorate_collection_card(c)
        if c.kind_key == "artwork":
            artwork_collections.append(c)
            type_counts["artwork"] += 1
        else:
            regular_collections.append(c)
            type_counts["all"] += 1
            type_counts[c.kind_key] = type_counts.get(c.kind_key, 0) + 1
    inbox_by_tpl: dict[int, list] = {}
    for c in qs:
        if c.template.content_type == "form_inbox":
            inbox_by_tpl.setdefault(c.template_id, []).append(c)

    form_cards = []
    seen_tpl_ids = set()
    npo_only_slugs = {"mitgliedsantrag", "kuendigung", "kurs-anmeldung"}
    from design_studio.permissions import is_npo_profile
    show_npo_templates = is_npo_profile()
    if request.user.is_authenticated and (request.user.is_staff or _can_manage_form_inboxes(request.user)):
        for tpl in ListTemplate.objects.filter(content_type="form_inbox").order_by("name"):
            inboxes = inbox_by_tpl.get(tpl.id, [])
            if not inboxes and tpl.slug in npo_only_slugs and not show_npo_templates:
                continue
            seen_tpl_ids.add(tpl.id)
            if inboxes:
                for col in inboxes:
                    form_cards.append({"template": tpl, "collection": col})
            else:
                form_cards.append({"template": tpl, "collection": None})
    for tpl_id, inboxes in inbox_by_tpl.items():
        if tpl_id in seen_tpl_ids:
            continue
        for col in inboxes:
            form_cards.append({"template": col.template, "collection": col})

    return render(request, "list_kit/collection_list.html", {
        "collections": qs,
        "regular_collections": regular_collections,
        "artwork_collections": artwork_collections,
        "type_counts": type_counts,
        "form_cards": form_cards,
        "can_create_collection": can_manage,
    })


@login_required
def collection_create_view(request):
    if not _can_manage_collections(request.user):
        return HttpResponseForbidden("Keine Berechtigung zum Erstellen neuer Sammlungen.")
    seed_default_templates()
    templates = ListTemplate.objects.all()
    if request.method == "POST":
        tpl_id = request.POST.get("template_id")
        title = (request.POST.get("title") or "").strip()
        if not tpl_id or not title:
            messages.error(request, "Bitte Vorlage und Titel angeben.")
            return redirect("list_kit:collection_create")
        tpl = get_object_or_404(ListTemplate, pk=tpl_id)
        is_inbox = tpl.content_type == "form_inbox"
        is_internal_only = tpl.effective_internal_only
        col = Collection.objects.create(
            title=title[:200],
            template=tpl,
            owner=request.user,
            is_public=False if is_internal_only else (True if is_inbox else (request.POST.get("is_public") == "on")),
            allow_public_submit=False if is_internal_only else is_inbox,
        )
        messages.success(request, f"Sammlung „{col.title}“ erstellt.")
        return redirect("list_kit:collection_detail", pk=col.id)
    return render(request, "list_kit/collection_create.html", {"templates": templates})


def collection_detail_view(request, pk):
    col = get_object_or_404(Collection.objects.select_related("template", "owner"), pk=pk)
    if not _user_can_access_collection(request.user, col, write=False):
        if not request.user.is_authenticated:
            from django.contrib.auth.views import redirect_to_login
            return redirect_to_login(request.get_full_path())
        return HttpResponseForbidden("Kein Zugriff auf diese Sammlung.")

    can_edit = _user_can_access_collection(request.user, col, write=True)
    sort_by = (request.GET.get("sort") or "position").strip().lower()
    sort_map = {
        "position": ("-is_pinned", "position", "-created_at"),
        "title": ("-is_pinned", "title", "-created_at"),
        "created_desc": ("-is_pinned", "-created_at"),
        "created_asc": ("-is_pinned", "created_at"),
        "status": ("-is_pinned", "status", "position", "-created_at"),
    }
    if sort_by not in sort_map:
        sort_by = "position"
    entries_qs = (
        col.entries.select_related("created_by", "cover_media_asset")
        .prefetch_related("images__media_asset", "documents")
        .order_by(*sort_map[sort_by])
    )
    if not can_edit:
        if col.template.effective_internal_only:
            entries_qs = entries_qs.filter(visibility="internal")
        else:
            entries_qs = entries_qs.filter(visibility="public")

    all_entries = list(entries_qs)
    ui = col.template.get_ui_style()
    status_filter = (request.GET.get("status") or "all").strip().lower()
    inbox_tabs = []
    inbox_caps = (
        col.template.get_inbox_capabilities()
        if col.template.content_type == "form_inbox"
        else {
            "logic": "",
            "show_waitlist": False,
            "show_paid": False,
            "show_attended": False,
            "person_action": "none",
            "person_action_label": "",
            "person_action_icon": "",
            "can_adopt_person": False,
        }
    )

    if col.template.content_type == "form_inbox":
        def _status_bucket(entry_obj):
            st = (entry_obj.status or "Offen").strip().lower()
            if st in ("abgesagt", "abgelehnt", "cancelled"):
                return "abgesagt"
            if st in ("warteliste", "waitlist"):
                return "warteliste"
            if st in ("bestätigt", "confirmed"):
                return "bestaetigt"
            if st in ("teilgenommen", "attended"):
                return "teilgenommen"
            return "offen"

        counts = {
            "all": len(all_entries),
            "offen": sum(1 for e in all_entries if _status_bucket(e) == "offen"),
            "bestaetigt": sum(1 for e in all_entries if _status_bucket(e) == "bestaetigt"),
            "warteliste": sum(1 for e in all_entries if _status_bucket(e) == "warteliste"),
            "bezahlt": sum(1 for e in all_entries if bool((e.custom_data_json or {}).get("is_paid"))),
            "teilgenommen": sum(1 for e in all_entries if _status_bucket(e) == "teilgenommen"),
            "abgesagt": sum(1 for e in all_entries if _status_bucket(e) == "abgesagt"),
        }
        inbox_tabs = [
            {"key": "all", "label": "Alle", "count": counts["all"]},
            {"key": "offen", "label": "Offen", "count": counts["offen"]},
            {"key": "bestaetigt", "label": "Bestätigt", "count": counts["bestaetigt"]},
        ]
        if inbox_caps["show_waitlist"] or counts["warteliste"] > 0:
            inbox_tabs.append({"key": "warteliste", "label": "Warteliste", "count": counts["warteliste"]})
        if inbox_caps["show_paid"] or counts["bezahlt"] > 0:
            inbox_tabs.append({"key": "bezahlt", "label": "Bezahlt", "count": counts["bezahlt"]})
        if inbox_caps["show_attended"] or counts["teilgenommen"] > 0:
            inbox_tabs.append({"key": "teilgenommen", "label": "Teilgenommen", "count": counts["teilgenommen"]})
        inbox_tabs.append({"key": "abgesagt", "label": "Abgesagt", "count": counts["abgesagt"]})

        if status_filter == "bezahlt":
            active_entries = [e for e in all_entries if bool((e.custom_data_json or {}).get("is_paid"))]
        elif status_filter in ("offen", "bestaetigt", "warteliste", "teilgenommen", "abgesagt"):
            active_entries = [e for e in all_entries if _status_bucket(e) == status_filter]
        else:
            status_filter = "all"
            active_entries = all_entries
        completed_entries = []
    elif col.template.content_type == "news":
        now = timezone.now()
        news_view_mode = (request.GET.get("view") or "active").strip().lower()
        if news_view_mode not in ("active", "archive"):
            news_view_mode = "active"
        active_news = [e for e in all_entries if not e.expires_at or e.expires_at > now]
        archived_news = [e for e in all_entries if e.expires_at and e.expires_at <= now]
        active_entries = archived_news if news_view_mode == "archive" else active_news
        completed_entries = []
    else:
        active_entries = [e for e in all_entries if not e.is_completed]
        completed_entries = [e for e in all_entries if e.is_completed]

    custom_fields = col.template.custom_fields_json or []
    masterdata = get_domain_masterdata_choices(col.template.content_type, public_only=col.is_public)
    prepared_custom_fields = []
    for cf in custom_fields:
        if not isinstance(cf, dict) or not cf.get("key"):
            continue
        if col.template.use_subtitle and str(cf.get("key")).strip().lower() == "teaser":
            continue
        raw_opts = cf.get("options") or ""
        opts_list = [o.strip() for o in str(raw_opts).split(",") if o.strip()]
        prepared_custom_fields.append({
            "key": cf.get("key"),
            "label": cf.get("label") or cf.get("key"),
            "type": cf.get("type", "text"),
            "options": raw_opts,
            "options_list": opts_list,
            "zone": cf.get("zone", "body"),
        })

    for entry in active_entries:
        cdata = entry.custom_data_json if isinstance(entry.custom_data_json, dict) else {}
        entry.edit_custom_fields = [
            {
                "key": cf["key"],
                "label": cf["label"],
                "type": cf["type"],
                "options_list": cf["options_list"],
                "value": cdata.get(cf["key"], ""),
            }
            for cf in prepared_custom_fields
            if cf["zone"] != "hidden"
        ]
        entry.linked_document_info = (
            get_linked_domain_document(entry.linked_document_id, require_public=col.is_public)
            if col.template.use_document and entry.linked_document_id
            else None
        )

    resolve_entry_linked_galleries(active_entries)
    if col.template.content_type == "form_inbox":
        _annotate_inbox_entries_with_persons(col, active_entries, inbox_caps)
    can_create_person_from_entry = inbox_caps["can_adopt_person"]
    fvis = col.template.get_field_visibility()
    internal_hidden = {k for k, v in fvis.items() if not v.get("internal", True)}
    if isinstance(ui.get("card_layout"), dict) and internal_hidden:
        def _is_hidden_fk(fk: str) -> bool:
            canon = "notes" if fk == "use_rich_notes" else (fk[4:] if fk.startswith("use_") else fk)
            return canon in internal_hidden
        ui = dict(ui)
        ui["card_layout"] = {
            z: [fk for fk in (ui["card_layout"].get(z) or []) if z == "hidden" or not _is_hidden_fk(fk)]
            for z in ("header", "body", "footer", "hidden")
        }
    ctx = {
        "collection": col,
        "template": col.template,
        "can_edit": can_edit,
        "can_create_person_from_entry": can_create_person_from_entry,
        "inbox_caps": inbox_caps,
        "active_entries": active_entries,
        "completed_entries": completed_entries,
        "sort_by": sort_by,
        "status_filter": status_filter,
        "inbox_tabs": inbox_tabs,
        "news_view_mode": locals().get("news_view_mode", "active"),
        "news_active_count": len(locals().get("active_news", [])),
        "news_archive_count": len(locals().get("archived_news", [])),
        "now": timezone.now(),
        "ui": ui,
        "internal_hidden": internal_hidden,
        "statuses": col.template.get_effective_statuses(),
        "custom_fields": prepared_custom_fields,
        "masterdata": masterdata,
        "site_pages": get_site_page_choices(),
        "gallery_collections": get_public_gallery_collections(),
        "visibility_choices": Entry.VISIBILITY_CHOICES,
    }
    if ui.get("genre"):
        try:
            from design_studio.genres import get_genre_definition
            genre_def = get_genre_definition(ui["genre"])
            if genre_def:
                ctx["active_genre"] = genre_def
        except Exception:
            pass
    return render(request, "list_kit/collection_detail.html", ctx)


@login_required
@require_POST
def entry_reorder_view(request, pk):
    col = get_object_or_404(Collection, pk=pk)
    if not _user_can_access_collection(request.user, col, write=True):
        return JsonResponse({"ok": False, "error": "Kein Zugriff."}, status=403)
    try:
        payload = json.loads(request.body.decode("utf-8"))
        ids = payload.get("ids") or []
    except Exception:
        ids = request.POST.getlist("ids[]") or request.POST.getlist("ids")
    pos = 10
    for raw_id in ids:
        if str(raw_id).isdigit():
            Entry.objects.filter(collection=col, pk=int(raw_id)).update(position=pos)
            pos += 10
    return JsonResponse({"ok": True})


@login_required
@require_POST
def collection_edit_view(request, pk):
    col = get_object_or_404(Collection, pk=pk)
    if not (request.user.is_staff or request.user.is_superuser or (col.owner_id == request.user.id and _can_manage_collections(request.user))):
        return HttpResponseForbidden()
    title = (request.POST.get("title") or "").strip()[:200]
    if not title:
        messages.error(request, "Bitte einen Namen angeben.")
    else:
        col.title = title
        col.description = (request.POST.get("description") or "").strip()[:1000]
        if col.template.effective_internal_only:
            col.is_public = False
            col.allow_public_submit = False
        else:
            col.is_public = request.POST.get("is_public") == "on"
            col.allow_public_submit = request.POST.get("allow_public_submit") == "on"
        col.save(update_fields=["title", "description", "is_public", "allow_public_submit", "updated_at"])
        messages.success(request, f"Liste „{col.title}“ aktualisiert.")
    next_url = (request.POST.get("next") or "").strip()
    if next_url.startswith("/"):
        return redirect(next_url)
    return redirect("list_kit:collection_detail", pk=col.id)


@login_required
@require_POST
def collection_delete_view(request, pk):
    col = get_object_or_404(Collection, pk=pk)
    if not (request.user.is_staff or request.user.is_superuser or (col.owner_id == request.user.id and _can_manage_collections(request.user))):
        return HttpResponseForbidden()
    title = col.title
    col.delete()
    messages.success(request, f"Sammlung „{title}“ gelöscht.")
    return redirect("list_kit:collection_list")


def _parse_decimal(raw: str):
    raw = (raw or "").strip().replace(",", ".")
    if not raw:
        return None
    try:
        return Decimal(raw)
    except InvalidOperation:
        return None


def _sync_artwork_media_scope(entry, allow_editorial: bool, owner_user=None):
    """Sync MediaAsset scope ('editorial' vs 'private') for a member artwork's cover & detail images."""
    try:
        from design_studio.models import MediaAsset
    except Exception:
        return
    asset_ids = set()
    if getattr(entry, "cover_media_asset_id", None):
        asset_ids.add(entry.cover_media_asset_id)
    for mid in entry.images.exclude(media_asset_id__isnull=True).values_list("media_asset_id", flat=True):
        asset_ids.add(mid)
    if not asset_ids:
        return
    target_scope = "editorial" if allow_editorial else "private"
    qs = MediaAsset.objects.filter(id__in=asset_ids)
    qs.update(scope=target_scope)
    if allow_editorial and owner_user:
        credit = (owner_user.get_full_name() or owner_user.username or "").strip()[:180]
        if credit:
            qs.filter(copyright_credit="").update(copyright_credit=credit)


@login_required
@require_POST
def entry_save_view(request, pk, entry_id=None):
    col = get_object_or_404(Collection.objects.select_related("template"), pk=pk)
    if not _user_can_access_collection(request.user, col, write=True):
        return HttpResponseForbidden()

    if entry_id is not None:
        entry = get_object_or_404(Entry, pk=entry_id, collection=col)
    else:
        entry = Entry(collection=col, created_by=request.user)

    is_ajax = request.headers.get("X-Requested-With") == "XMLHttpRequest" or "application/json" in (request.headers.get("Accept") or "")

    title = (request.POST.get("title") or "").strip()
    if not title:
        if is_ajax:
            return JsonResponse({"ok": False, "error": "Bitte eine Überschrift eingeben."}, status=400)
        messages.error(request, "Titel darf nicht leer sein.")
        return redirect("list_kit:collection_detail", pk=col.id)

    tpl = col.template
    entry.title = title[:255]
    if tpl.use_subtitle or tpl.content_type == "news" or "subtitle" in request.POST:
        entry.subtitle = (request.POST.get("subtitle") or "").strip()[:280]
    raw_notes = (request.POST.get("notes") or "").strip()
    entry.notes = sanitize_rich_html(raw_notes) if tpl.use_rich_notes else raw_notes

    statuses = tpl.get_effective_statuses()
    status_map = {s["key"]: s for s in statuses if isinstance(s, dict) and s.get("key")}
    posted_status = (request.POST.get("status") or "").strip()
    if posted_status in status_map:
        entry.status = posted_status
        entry.is_completed = bool(status_map[posted_status].get("completes"))

    is_internal_only = tpl.effective_internal_only
    vis = (request.POST.get("visibility") or entry.visibility or ("restricted" if is_internal_only else "internal")).strip()
    if is_internal_only and vis == "public":
        vis = "restricted"
    if vis in dict(Entry.VISIBILITY_CHOICES):
        entry.visibility = vis
    entry.is_pinned = False if is_internal_only else (request.POST.get("is_pinned") == "on")

    dt_fields = ("start_date", "end_date", "reminder_at") if is_internal_only else ("start_date", "end_date", "reminder_at", "publish_at", "expires_at")
    for dt_field in dt_fields:
        raw_dt = (request.POST.get(dt_field) or "").strip()
        if raw_dt:
            parsed = parse_datetime(raw_dt)
            if parsed is not None:
                if timezone.is_naive(parsed):
                    parsed = timezone.make_aware(parsed)
                setattr(entry, dt_field, parsed)
        elif dt_field in request.POST:
            setattr(entry, dt_field, None)
    if is_internal_only:
        entry.publish_at = None
        entry.expires_at = None
    elif request.POST.get("archive_now") == "1":
        entry.expires_at = timezone.now()

    if tpl.use_amount:
        entry.amount_value = _parse_decimal(request.POST.get("amount_value", ""))
        entry.amount_unit = (request.POST.get("amount_unit") or "").strip()[:30]
    if tpl.use_price:
        entry.price = _parse_decimal(request.POST.get("price", ""))
    if tpl.use_rating:
        raw_r = (request.POST.get("rating") or "").strip()
        entry.rating = max(1, min(5, int(raw_r))) if raw_r.isdigit() else None
    if tpl.use_url:
        entry.url = (request.POST.get("url") or "").strip()[:300]
        entry.url_label = (request.POST.get("url_label") or "").strip()[:120]
    if tpl.use_location:
        entry.location = (request.POST.get("location") or "").strip()[:160]
    if tpl.use_image:
        entry.image_url = (request.POST.get("image_url") or "").strip()[:200]
    if tpl.use_cover_image or tpl.content_type == "news" or "cover_media_asset_id" in request.POST or "cover_image" in request.FILES:
        if "cover_media_asset_id" in request.POST:
            raw_maid = (request.POST.get("cover_media_asset_id") or "").strip()
            if raw_maid:
                try:
                    from design_studio.models import MediaAsset
                    entry.cover_media_asset = MediaAsset.objects.filter(pk=raw_maid).first()
                except Exception:
                    pass
            else:
                entry.cover_media_asset = None
        if request.POST.get("remove_cover_image") == "1":
            if entry.cover_image:
                entry.cover_image.delete(save=False)
                entry.cover_image = None
            entry.cover_media_asset = None
        if "cover_image" in request.FILES:
            uploaded_cov = request.FILES["cover_image"]
            _is_mw = tpl.slug == "meine-werke-tpl"
            _mw_editorial = (request.POST.get("allow_editorial_use") or "").strip().lower() in ("1", "on", "true", "yes")
            try:
                from design_studio.media_pipeline import process_and_store_media
                entry.cover_media_asset = process_and_store_media(
                    uploaded_cov,
                    category="gallery" if _is_mw else "cards",
                    orientation="landscape",
                    title=entry.title,
                    alt_text=entry.title,
                    user=request.user,
                    scope=("editorial" if _mw_editorial else "private") if _is_mw else None,
                )
            except Exception:
                entry.cover_image = uploaded_cov
    if tpl.use_category or tpl.use_master_status or tpl.use_person or tpl.use_document:
        md = get_domain_masterdata_choices(tpl.content_type, public_only=col.is_public)
        if tpl.use_category:
            cid = (request.POST.get("category_id") or "").strip()
            if cid.isdigit():
                entry.category_id = int(cid)
                match = next((c for c in md["categories"] if c["id"] == entry.category_id), None)
                entry.category_label = match["name"] if match else ""
            else:
                entry.category_id = None
                entry.category_label = (request.POST.get("category_label") or "").strip()[:120]
        if tpl.use_master_status:
            sid = (request.POST.get("master_status_id") or "").strip()
            if sid.isdigit():
                entry.master_status_id = int(sid)
                match = next((s for s in md["statuses"] if s["id"] == entry.master_status_id), None)
                entry.master_status_label = match["name"] if match else ""
            else:
                entry.master_status_id = None
                entry.master_status_label = (request.POST.get("master_status_label") or "").strip()[:120]
        if tpl.use_person:
            pid = (request.POST.get("person_id") or "").strip()
            if pid.isdigit():
                entry.person_id = int(pid)
                match = next((p for p in md["persons"] if p["id"] == entry.person_id), None)
                entry.person_label = match["name"] if match else ""
            else:
                entry.person_id = None
                entry.person_label = (request.POST.get("person_label") or "").strip()[:160]
        if tpl.use_document:
            did = (request.POST.get("linked_document_id") or "").strip()
            if did.isdigit():
                doc_info = get_linked_domain_document(int(did), require_public=col.is_public)
                entry.linked_document_id = doc_info["id"] if doc_info else None
            else:
                entry.linked_document_id = None

    custom_data = dict(entry.custom_data_json or {})
    for cf in (tpl.custom_fields_json or []):
        key = cf.get("key")
        if not key:
            continue
        ftype = cf.get("type", "text")
        form_key = f"custom_{key}"
        if ftype == "checkbox":
            custom_data[key] = (request.POST.get(form_key) or "").strip().lower() in ("on", "true", "1", "ja", "yes")
        elif ftype == "multiselect":
            custom_data[key] = [v.strip() for v in request.POST.getlist(form_key) if v.strip()]
        elif ftype == "wysiwyg":
            custom_data[key] = sanitize_rich_html((request.POST.get(form_key) or "").strip())
        else:
            custom_data[key] = (request.POST.get(form_key) or "").strip()
    if tpl.slug == "meine-werke-tpl" and request.POST.get("allow_editorial_use_present") == "1":
        custom_data["allow_editorial_use"] = (request.POST.get("allow_editorial_use") or "").strip().lower() in ("1", "on", "true", "yes")
    entry.custom_data_json = custom_data
    if tpl.use_position and "position" in request.POST:
        raw_pos = (request.POST.get("position") or "").strip()
        if raw_pos.isdigit():
            entry.position = int(raw_pos)
    entry.save()

    # Option A: Wer sein eigenes Werk aktiv auf 'public' stellt, aktiviert damit auch die Profil-Freigabe
    if tpl.slug == "meine-werke-tpl" and entry.visibility == "public" and col.owner_id == request.user.id:
        try:
            from django.apps import apps as _apps
            if _apps.is_installed("auth_kit"):
                from auth_kit.models import UserProfile
                prof, _ = UserProfile.objects.get_or_create(user=request.user)
                if not prof.privacy_public_artworks:
                    prof.privacy_public_artworks = True
                    prof.save(update_fields=["privacy_public_artworks"])
        except Exception:
            pass

    if tpl.use_image:
        new_captions = request.POST.getlist("new_image_captions")
        _is_mw_img = tpl.slug == "meine-werke-tpl"
        _mw_editorial_img = bool((entry.custom_data_json or {}).get("allow_editorial_use"))
        for idx, img_file in enumerate(request.FILES.getlist("images")):
            if not _is_allowed_image_file(img_file):
                messages.warning(request, f"Bild „{img_file.name}“ übersprungen: Nicht unterstütztes Bildformat.")
                continue
            if img_file.size > _ARTWORK_MAX_BYTES:
                messages.warning(request, f"Bild „{img_file.name}“ übersprungen: Maximal 20 MB erlaubt.")
                continue
            cap = (new_captions[idx] if idx < len(new_captions) else "").strip()[:200]
            ma = None
            try:
                from design_studio.media_pipeline import process_and_store_media
                ma = process_and_store_media(
                    img_file,
                    category="gallery",
                    orientation="auto",
                    title=cap or entry.title,
                    alt_text=cap or entry.title,
                    user=request.user,
                    scope=("editorial" if _mw_editorial_img else "private") if _is_mw_img else None,
                )
            except Exception:
                ma = None
            if ma:
                EntryImage.objects.create(entry=entry, media_asset=ma, caption=cap)
            else:
                EntryImage.objects.create(entry=entry, image=img_file, caption=cap)

    if tpl.slug == "meine-werke-tpl" and request.POST.get("allow_editorial_use_present") == "1":
        _sync_artwork_media_scope(entry, bool((entry.custom_data_json or {}).get("allow_editorial_use")), col.owner or request.user)

        for raw_gid in request.POST.getlist("add_gallery_media_asset_ids"):
            gid = (raw_gid or "").strip()
            if gid:
                try:
                    from design_studio.models import MediaAsset
                    g_asset = MediaAsset.objects.filter(pk=gid).first()
                    if g_asset:
                        EntryImage.objects.create(entry=entry, media_asset=g_asset, caption=g_asset.title[:200])
                except Exception:
                    pass

        delete_ids = [int(i) for i in request.POST.getlist("delete_image_ids") if str(i).isdigit()]
        if delete_ids:
            entry.images.filter(id__in=delete_ids).delete()

        for img in entry.images.all():
            cap_key = f"existing_image_caption_{img.id}"
            if cap_key in request.POST:
                new_cap = (request.POST.get(cap_key) or "").strip()[:200]
                if img.caption != new_cap:
                    img.caption = new_cap
                    img.save(update_fields=["caption"])

    if tpl.use_document:
        doc_titles = request.POST.getlist("new_document_titles")
        doc_public = request.POST.get("new_documents_public", "1") != "0"
        for idx, doc_file in enumerate(request.FILES.getlist("documents")):
            d_title = (doc_titles[idx] if idx < len(doc_titles) else "").strip()[:200]
            EntryDocument.objects.create(entry=entry, file=doc_file, title=d_title, is_public=doc_public)

        del_doc_ids = [int(i) for i in request.POST.getlist("delete_document_ids") if str(i).isdigit()]
        if del_doc_ids:
            entry.documents.filter(id__in=del_doc_ids).delete()

        for doc in entry.documents.all():
            pub_key = f"existing_document_public_{doc.id}"
            if f"existing_document_present_{doc.id}" in request.POST:
                new_pub = request.POST.get(pub_key) == "on"
                if doc.is_public != new_pub:
                    doc.is_public = new_pub
                    doc.save(update_fields=["is_public"])

    if is_ajax:
        from django.urls import reverse
        gal_items = []
        for gi in entry.images.select_related("media_asset").all():
            gurl = gi.resolved_url
            if gurl:
                gal_items.append({"id": gi.id, "url": gurl, "caption": gi.caption})
        doc_items = []
        for edoc in entry.documents.all():
            try:
                durl = edoc.file.url if edoc.file else ""
            except Exception:
                durl = ""
            doc_items.append({
                "id": edoc.id,
                "title": edoc.title or edoc.filename,
                "filename": edoc.filename,
                "url": durl,
                "is_public": bool(edoc.is_public),
            })
        return JsonResponse({
            "ok": True,
            "pk": entry.id,
            "edit_url": reverse("list_kit:entry_editor_edit", args=[col.id, entry.id]),
            "save_url": reverse("list_kit:entry_edit", args=[col.id, entry.id]),
            "images": gal_items,
            "documents": doc_items,
            "message": "Eintrag gespeichert.",
        })
    messages.success(request, "Eintrag gespeichert.")
    return redirect("list_kit:collection_detail", pk=col.id)


def _build_editor_custom_fields(tpl, entry=None):
    raw_fields = getattr(tpl, "custom_fields_json", None) or []
    cdata = entry.custom_data_json if (entry and isinstance(entry.custom_data_json, dict)) else {}
    prepared = []
    for cf in raw_fields:
        if not isinstance(cf, dict) or not cf.get("key"):
            continue
        if tpl.use_subtitle and str(cf.get("key")).strip().lower() == "teaser":
            continue
        raw_opts = cf.get("options") or ""
        opts_list = [o.strip() for o in str(raw_opts).split(",") if o.strip()]
        prepared.append({
            "key": cf.get("key"),
            "label": cf.get("label") or cf.get("key"),
            "type": cf.get("type", "text"),
            "options": raw_opts,
            "options_list": opts_list,
            "zone": cf.get("zone", "body"),
            "value": cdata.get(cf.get("key"), ""),
        })
    return prepared


@login_required
def entry_editor_view(request, pk, entry_id=None):
    import json
    from django.urls import reverse

    col = get_object_or_404(Collection.objects.select_related("template"), pk=pk)
    if not _user_can_access_collection(request.user, col, write=True):
        return HttpResponseForbidden()

    tpl = col.template
    entry = get_object_or_404(Entry.objects.select_related("cover_media_asset").prefetch_related("images__media_asset", "documents"), pk=entry_id, collection=col) if entry_id else None
    masterdata = get_domain_masterdata_choices(tpl.content_type, public_only=col.is_public)
    statuses = tpl.get_effective_statuses()

    initial_asset = None
    image_url = ""
    image_orientation = "landscape"
    image_alt = ""
    if entry:
        if entry.cover_media_asset_id and entry.cover_media_asset:
            initial_asset = entry.cover_media_asset.to_api_dict()
            image_url = entry.cover_media_asset.get_variant("md").get("url") or entry.cover_media_asset.url
            image_orientation = entry.cover_media_asset.orientation or "landscape"
            image_alt = entry.cover_media_asset.alt_text or ""
        elif entry.cover_image:
            try:
                image_url = entry.cover_image.url
            except Exception:
                image_url = ""
        elif entry.image_url:
            image_url = entry.image_url

    save_url = (
        reverse("list_kit:entry_edit", args=[col.id, entry.id])
        if entry
        else reverse("list_kit:entry_add", args=[col.id])
    )
    is_internal_only = tpl.effective_internal_only
    live_url = ""
    if entry and entry.visibility == "public" and not is_internal_only:
        try:
            if tpl.content_type == "news" and entry.slug:
                live_url = reverse("site_kit:news_detail", args=[entry.slug])
            else:
                live_url = reverse("site_kit:collection_entry_detail", args=[entry.id])
        except Exception:
            live_url = ""

    default_visibility = (
        entry.visibility
        if entry
        else ("restricted" if is_internal_only else ("public" if col.is_public else "draft"))
    )
    if is_internal_only and default_visibility == "public":
        default_visibility = "restricted"
    if tpl.slug == "meine-werke-tpl" or request.GET.get("back") == "meine_werke":
        back_url = reverse("list_kit:meine_werke")
        back_label = "Meine Werke"
    else:
        back_url = reverse("list_kit:collection_detail", args=[col.id])
        back_label = col.title
    return render(request, "list_kit/entry_editor.html", {
        "collection": col,
        "template": tpl,
        "entry": entry,
        "is_internal_only": is_internal_only,
        "is_protocol": tpl.slug == "protokoll",
        "statuses": statuses,
        "masterdata": masterdata,
        "custom_fields": _build_editor_custom_fields(tpl, entry),
        "site_pages": get_site_page_choices(),
        "gallery_collections": get_public_gallery_collections(),
        "save_url": save_url,
        "live_url": live_url,
        "back_url": back_url,
        "back_label": back_label,
        "image_url": image_url,
        "image_orientation": image_orientation,
        "image_alt": image_alt,
        "initial_asset_json": json.dumps(initial_asset) if initial_asset else "null",
        "default_visibility": default_visibility,
        "is_published": (not is_internal_only) and default_visibility == "public",
    })


@login_required
@require_POST
def entry_image_toggle_view(request, pk, entry_id, image_id):
    col = get_object_or_404(Collection, pk=pk)
    if not _user_can_access_collection(request.user, col, write=True):
        return HttpResponseForbidden()
    entry = get_object_or_404(Entry, pk=entry_id, collection=col)
    img = get_object_or_404(EntryImage, pk=image_id, entry=entry)
    img.is_checked = not img.is_checked
    img.save(update_fields=["is_checked"])
    return redirect("list_kit:collection_detail", pk=col.id)


@login_required
@require_POST
def entry_image_delete_view(request, pk, entry_id, image_id):
    col = get_object_or_404(Collection, pk=pk)
    if not _user_can_access_collection(request.user, col, write=True):
        return JsonResponse({"ok": False, "error": "Kein Zugriff."}, status=403)
    entry = get_object_or_404(Entry, pk=entry_id, collection=col)
    img = get_object_or_404(EntryImage, pk=image_id, entry=entry)
    img.delete()
    return JsonResponse({"ok": True, "id": image_id})


@login_required
@require_POST
def entry_document_delete_view(request, pk, entry_id, doc_id):
    col = get_object_or_404(Collection, pk=pk)
    if not _user_can_access_collection(request.user, col, write=True):
        return JsonResponse({"ok": False, "error": "Kein Zugriff."}, status=403)
    entry = get_object_or_404(Entry, pk=entry_id, collection=col)
    doc = get_object_or_404(EntryDocument, pk=doc_id, entry=entry)
    doc.delete()
    return JsonResponse({"ok": True, "id": doc_id})


def collection_pdf_view(request, pk):
    col = get_object_or_404(Collection.objects.select_related("template", "owner"), pk=pk)
    if not _user_can_access_collection(request.user, col, write=False):
        if not request.user.is_authenticated:
            from django.contrib.auth.views import redirect_to_login
            return redirect_to_login(request.get_full_path())
        return HttpResponseForbidden("Kein Zugriff auf diese Sammlung.")

    can_edit = _user_can_access_collection(request.user, col, write=True)
    tpl = col.template
    raw_pdf = (tpl.get_ui_style().get("pdf") or {})
    pdf_cfg = {
        "orientation": raw_pdf.get("orientation") if raw_pdf.get("orientation") in ("portrait", "landscape") else "portrait",
        "filter": request.GET.get("filter") or raw_pdf.get("filter") or "all",
        "include_summary": raw_pdf.get("include_summary", True),
        "include_notes": raw_pdf.get("include_notes", True),
        "include_photos": raw_pdf.get("include_photos", True),
        "include_custom_fields": raw_pdf.get("include_custom_fields", True),
        "include_dates": raw_pdf.get("include_dates", True),
        "footer_text": raw_pdf.get("footer_text", ""),
    }

    qs = col.entries.select_related("created_by").prefetch_related("images").all()
    if not can_edit:
        if col.template.effective_internal_only:
            qs = qs.filter(visibility="internal")
        else:
            qs = qs.filter(visibility="public")
    all_entries = list(qs)
    total_count = len(all_entries)
    done_count = sum(1 for e in all_entries if e.is_completed)
    open_count = total_count - done_count

    if pdf_cfg["filter"] == "open":
        entries = [e for e in all_entries if not e.is_completed]
    elif pdf_cfg["filter"] == "done":
        entries = [e for e in all_entries if e.is_completed]
    else:
        entries = all_entries

    total_price = sum(float(e.price) for e in entries if e.price is not None) if tpl.use_price else None
    ctx = {
        "collection": col,
        "template": tpl,
        "entries": entries,
        "pdf_cfg": pdf_cfg,
        "total_count": total_count,
        "open_count": open_count,
        "done_count": done_count,
        "total_price": total_price,
    }
    try:
        from design_studio.pdf import render_pdf_response
        return render_pdf_response(
            "list_kit/pdf_export.html",
            ctx,
            filename=f"{col.slug or col.id}.pdf",
            request=request,
        )
    except Exception:
        html = get_template("list_kit/pdf_export.html").render(ctx)
        return HttpResponse(html)


@login_required
@require_POST
def entry_toggle_view(request, pk, entry_id):
    col = get_object_or_404(Collection.objects.select_related("template"), pk=pk)
    if not _user_can_access_collection(request.user, col, write=True):
        return HttpResponseForbidden()
    entry = get_object_or_404(Entry, pk=entry_id, collection=col)
    entry.is_completed = not entry.is_completed
    statuses = col.template.get_effective_statuses()
    target = next((s for s in statuses if bool(s.get("completes")) == entry.is_completed), None)
    if target and target.get("key"):
        entry.status = target["key"]
    entry.save(update_fields=["is_completed", "status", "updated_at"])
    return redirect("list_kit:collection_detail", pk=col.id)


@login_required
@require_POST
def entry_delete_view(request, pk, entry_id):
    col = get_object_or_404(Collection, pk=pk)
    if not _user_can_access_collection(request.user, col, write=True):
        return HttpResponseForbidden()
    entry = get_object_or_404(Entry, pk=entry_id, collection=col)
    entry.delete()
    messages.success(request, "Eintrag gelöscht.")
    return redirect("list_kit:collection_detail", pk=col.id)


@login_required
@require_POST
def entry_duplicate_view(request, pk, entry_id):
    col = get_object_or_404(Collection.objects.select_related("template"), pk=pk)
    if not _user_can_access_collection(request.user, col, write=True):
        return HttpResponseForbidden()
    src = get_object_or_404(Entry, pk=entry_id, collection=col)
    is_news = col.template.content_type == "news"
    dup = Entry.objects.create(
        collection=col,
        title=f"{src.title[:247]} - Kopie",
        subtitle=src.subtitle,
        notes=src.notes,
        status=src.status,
        is_completed=False,
        visibility="draft" if is_news else src.visibility,
        is_pinned=False,
        start_date=src.start_date,
        end_date=src.end_date,
        reminder_at=src.reminder_at,
        amount_value=src.amount_value,
        amount_unit=src.amount_unit,
        price=src.price,
        rating=src.rating,
        url=src.url,
        url_label=src.url_label,
        location=src.location,
        image_url=src.image_url,
        cover_media_asset=src.cover_media_asset,
        category_id=src.category_id,
        category_label=src.category_label,
        master_status_id=src.master_status_id,
        master_status_label=src.master_status_label,
        person_id=src.person_id,
        person_label=src.person_label,
        linked_document_id=src.linked_document_id,
        custom_data_json=dict(src.custom_data_json or {}),
        position=src.position,
        created_by=request.user,
    )
    if src.cover_image:
        try:
            with src.cover_image.open("rb") as fh:
                name = (src.cover_image.name or "cover.jpg").rsplit("/", 1)[-1]
                dup.cover_image.save(name, ContentFile(fh.read()), save=True)
        except Exception:
            pass
    for img in src.images.all():
        try:
            if img.media_asset_id:
                EntryImage.objects.create(
                    entry=dup,
                    media_asset=img.media_asset,
                    caption=img.caption,
                    is_checked=False,
                )
            elif img.image:
                with img.image.open("rb") as fh:
                    name = (img.image.name or "photo.jpg").rsplit("/", 1)[-1]
                    EntryImage.objects.create(
                        entry=dup,
                        image=ContentFile(fh.read(), name=name),
                        caption=img.caption,
                        is_checked=False,
                    )
        except Exception:
            pass
    for doc in src.documents.all():
        try:
            with doc.file.open("rb") as fh:
                name = (doc.file.name or "doc.bin").rsplit("/", 1)[-1]
                EntryDocument.objects.create(
                    entry=dup,
                    file=ContentFile(fh.read(), name=name),
                    title=doc.title,
                    is_public=doc.is_public,
                )
        except Exception:
            pass
    messages.success(request, f"Kopie „{dup.title}“ angelegt.")
    return redirect(f"{reverse('list_kit:collection_detail', args=[col.id])}?edit={dup.id}")


def _safe_public_submit_redirect(request, col):
    next_url = (request.POST.get("next") or "").strip()
    if next_url and next_url.startswith("/") and url_has_allowed_host_and_scheme(
        url=next_url,
        allowed_hosts={request.get_host()},
        require_https=request.is_secure(),
    ):
        return redirect(next_url)
    return redirect("list_kit:collection_detail", pk=col.id)


@require_POST
def public_submit_view(request, pk):
    col = get_object_or_404(Collection.objects.select_related("template", "owner"), pk=pk)
    if not (col.is_public and col.allow_public_submit):
        return HttpResponseForbidden("Öffentliche Einreichung nicht aktiviert.")

    spam_res = verify_public_submit(request, col)
    if not spam_res.allowed:
        if spam_res.silent_drop:
            messages.success(request, "Vielen Dank! Deine Anfrage wurde übermittelt.")
        else:
            messages.error(request, spam_res.user_message or "Anfrage konnte nicht übermittelt werden.")
        return _safe_public_submit_redirect(request, col)

    title = (request.POST.get("title") or "").strip()
    if not title:
        messages.error(request, "Bitte einen Betreff / Titel angeben.")
        return _safe_public_submit_redirect(request, col)

    custom_data = {}
    for cf in (col.template.custom_fields_json or []):
        key = cf.get("key")
        if not key:
            continue
        ftype = cf.get("type", "text")
        form_key = f"custom_{key}"
        if ftype == "checkbox":
            custom_data[key] = (request.POST.get(form_key) or "").strip().lower() in ("on", "true", "1", "ja", "yes")
        elif ftype == "multiselect":
            custom_data[key] = [v.strip() for v in request.POST.getlist(form_key) if v.strip()]
        elif ftype == "wysiwyg":
            custom_data[key] = sanitize_rich_html((request.POST.get(form_key) or "").strip())
        else:
            custom_data[key] = (request.POST.get(form_key) or "").strip()

    event_id = (request.POST.get("event_id") or "").strip()
    raw_tarif = (request.POST.get("custom_tarif") or custom_data.get("tarif") or "").strip()
    if raw_tarif:
        custom_data["tarif"] = raw_tarif
    initial_status = "open"
    waitlist_pos = 0
    if event_id.isdigit():
        custom_data["event_id"] = event_id
        # Resolve event fee & auto-switch to Waitlist when course capacity (max_participants) is reached
        try:
            from django.apps import apps as _apps
            if _apps.is_installed("cal_kit"):
                from cal_kit.models import CalendarEvent
                ev = CalendarEvent.objects.select_related("offering_template").filter(pk=int(event_id)).first()
                if ev:
                    now = timezone.now()
                    ev_is_past = False
                    if getattr(ev, "recurrence_rule", "none") in ("", "none"):
                        ev_is_past = bool(ev.end_at and ev.end_at < now)
                    elif hasattr(ev, "get_occurrences"):
                        from datetime import timedelta
                        ev_is_past = not any(
                            ev.get_occurrences(now, now + timedelta(days=365 * 3), max_count=1)
                        )
                    else:
                        ev_is_past = bool(ev.end_at and ev.end_at < now)
                    if ev_is_past:
                        messages.error(request, "Dieser Termin hat bereits stattgefunden. Eine Anmeldung ist nicht mehr möglich.")
                        return _safe_public_submit_redirect(request, col)
                    tpl_ev = getattr(ev, "offering_template", None)
                    base_fee = ev.fee_amount if ev.fee_amount is not None else (tpl_ev.fee_amount if tpl_ev and tpl_ev.fee_amount is not None else None)
                    nm_fee = tpl_ev.fee_non_member if tpl_ev and tpl_ev.fee_non_member is not None else None
                    red_fee = tpl_ev.fee_reduced if tpl_ev and tpl_ev.fee_reduced is not None else None
                    t_low = raw_tarif.lower()
                    chosen_fee = base_fee
                    if any(tok in t_low for tok in ("nichtmitglied", "non_member", "gast", "extern", "vollzahler")) and nm_fee is not None:
                        chosen_fee = nm_fee
                    elif any(tok in t_low for tok in ("ermäßigt", "ermaessigt", "reduced", "schüler", "schueler", "student", "kind")) and red_fee is not None:
                        chosen_fee = red_fee
                    if chosen_fee is not None:
                        custom_data["fee_amount"] = f"{chosen_fee:.2f}"
                if ev and ev.max_participants:
                    active_cnt = (
                        Entry.objects.filter(collection=col, custom_data_json__event_id=event_id)
                        .exclude(status__iexact="Abgesagt")
                        .exclude(status__iexact="Abgelehnt")
                        .exclude(status__iexact="Warteliste")
                        .exclude(status__iexact="Waitlist")
                        .count()
                    )
                    if active_cnt >= ev.max_participants:
                        initial_status = "Warteliste"
                        custom_data["waitlisted_at"] = timezone.localtime(timezone.now()).strftime("%d.%m.%Y %H:%M")
                        waitlist_pos = (
                            Entry.objects.filter(collection=col, custom_data_json__event_id=event_id)
                            .filter(status__iexact="Warteliste")
                            .count()
                            + 1
                        )
        except Exception:
            pass

    entry = Entry.objects.create(
        collection=col,
        title=title[:255],
        notes=(request.POST.get("notes") or "").strip(),
        status=initial_status,
        visibility="draft",
        custom_data_json=custom_data,
        created_by=request.user if request.user.is_authenticated else None,
    )
    notify_staff_submission(col, entry)
    if initial_status == "Warteliste":
        messages.info(
            request,
            f"Der Kurs ist aktuell ausgebucht — Sie stehen automatisch auf der Warteliste (Platz #{waitlist_pos}). "
            f"Sobald ein Platz frei wird, benachrichtigen wir Sie per E-Mail.",
        )
    else:
        messages.success(request, "Vielen Dank! Deine Anfrage wurde übermittelt.")
    return _safe_public_submit_redirect(request, col)


@login_required
@require_POST
def entry_archive_view(request, pk, entry_id):
    col = get_object_or_404(Collection, pk=pk)
    if not _user_can_access_collection(request.user, col, write=True):
        return HttpResponseForbidden()
    entry = get_object_or_404(Entry, pk=entry_id, collection=col)
    entry.expires_at = timezone.now()
    entry.save(update_fields=["expires_at", "updated_at"])
    messages.success(request, f"Eintrag „{entry.title}“ ins Archiv verschoben.")
    return redirect("list_kit:collection_detail", pk=col.id)


@login_required
@require_POST
def entry_confirm_view(request, pk, entry_id):
    col = get_object_or_404(Collection, pk=pk)
    if not _user_can_access_collection(request.user, col, write=True):
        return HttpResponseForbidden()
    entry = get_object_or_404(Entry, pk=entry_id, collection=col)
    decision = (request.POST.get("decision") or "confirm").strip().lower()
    note = (request.POST.get("confirm_note") or "").strip()
    now_str = timezone.localtime(timezone.now()).strftime("%d.%m.%Y %H:%M")
    username = request.user.get_username()

    data = dict(entry.custom_data_json or {})
    if note:
        data["confirm_note"] = note

    send_decision_mail = False
    subj_state = ""

    if decision == "paid":
        is_paid = not bool(data.get("is_paid"))
        data["is_paid"] = is_paid
        if is_paid:
            data["paid_by"] = username
            data["paid_at"] = now_str
        else:
            data.pop("paid_by", None)
            data.pop("paid_at", None)
        entry.is_completed = False
        msg = f"Eintrag „{entry.title}“ als {'Bezahlt' if is_paid else 'Nicht bezahlt'} markiert."
    elif decision == "payment_update":
        raw_paid = (request.POST.get("paid_amount") or "").strip().replace(",", ".")
        raw_cancel = (request.POST.get("cancellation_fee") or "").strip().replace(",", ".")
        if raw_paid:
            data["paid_amount"] = raw_paid
            try:
                data["is_paid"] = float(raw_paid) > 0
            except ValueError:
                pass
        else:
            data.pop("paid_amount", None)
        if raw_cancel:
            data["cancellation_fee"] = raw_cancel
        else:
            data.pop("cancellation_fee", None)
        entry.is_completed = False
        msg = f"Zahlungs-/Stornodaten für „{entry.title}“ aktualisiert."
    elif decision == "attended":
        data["attended_by"] = username
        data["attended_at"] = now_str
        entry.status = "Teilgenommen"
        entry.is_completed = False
        msg = f"Eintrag „{entry.title}“ als {entry.status} markiert."
    elif decision == "promote_waitlist":
        data["confirmed_by"] = username
        data["confirmed_at"] = now_str
        data["promoted_from_waitlist_by"] = username
        data["promoted_from_waitlist_at"] = now_str
        entry.status = "Bestätigt"
        entry.is_completed = False
        send_decision_mail = True
        subj_state = "Platz frei — von Warteliste nachgerückt"
        msg = f"Nachrücker „{entry.title}“ auf Bestätigt gesetzt und per E-Mail benachrichtigt."
    elif decision == "reject":
        data["confirmed_by"] = username
        data["confirmed_at"] = now_str
        entry.status = "Abgesagt"
        entry.is_completed = False
        send_decision_mail = True
        subj_state = "abgesagt"
        msg = f"Eintrag „{entry.title}“ als {entry.status} markiert."
        ev_id_str = str(data.get("event_id") or "").strip()
        if ev_id_str:
            wl_qs = (
                Entry.objects.filter(collection=col, custom_data_json__event_id=ev_id_str, status__iexact="Warteliste")
                .exclude(pk=entry.pk)
                .order_by("created_at", "id")
            )
            wl_cnt = wl_qs.count()
            if wl_cnt > 0:
                nxt = wl_qs.first()
                nxt_name = ((nxt.custom_data_json or {}).get("name") or nxt.title or "").strip()
                msg += f" Nachrückhinweis: {wl_cnt} Person(en) auf der Warteliste — nächster Nachrücker: {nxt_name}."
    else:
        data["confirmed_by"] = username
        data["confirmed_at"] = now_str
        entry.status = "Bestätigt"
        entry.is_completed = False
        send_decision_mail = True
        subj_state = "bestätigt"
        msg = f"Eintrag „{entry.title}“ als {entry.status} markiert."

    entry.custom_data_json = data
    entry.save(update_fields=["custom_data_json", "status", "is_completed", "updated_at"])

    recipient_email = (data.get("absender_email") or data.get("email") or "").strip()
    if send_decision_mail and recipient_email and "@" in recipient_email:
        try:
            from django.conf import settings as django_settings
            from django.core.mail import send_mail

            if decision == "promote_waitlist":
                ev_info = ""
                sig_name = ""
                ev_id_str = str(data.get("event_id") or "").strip()
                if ev_id_str.isdigit():
                    try:
                        from django.apps import apps as _apps
                        if _apps.is_installed("cal_kit"):
                            from cal_kit.models import CalendarEvent
                            ev_obj = CalendarEvent.objects.filter(pk=int(ev_id_str)).first()
                            if ev_obj:
                                ev_info = f" „{ev_obj.title}“ ({timezone.localtime(ev_obj.start_at).strftime('%d.%m.%Y, %H:%M')} Uhr)"
                                sig_name = (ev_obj.responsible_name or ev_obj.instructor_name or "").strip()
                    except Exception:
                        pass
                body = (
                    f"Guten Tag,\n\n"
                    f"gute Nachrichten! Durch eine Absage ist ein Platz im Kurs{ev_info or f' „{entry.title}“'} frei geworden.\n"
                    f"Sie sind von der Warteliste nachgerückt und Ihr Platz ist nun für Sie reserviert/bestätigt.\n"
                    + (f"\nHinweis: {note}\n" if note else "")
                    + "\nBitte geben Sie uns kurz Bescheid, falls Sie den Platz doch nicht wahrnehmen können.\n"
                    + (f"\nHerzliche Grüße\n{sig_name}\n" if sig_name else "\nHerzliche Grüße\n")
                )
            else:
                body = (
                    f"Hallo,\n\nIhre Anfrage „{entry.title}“ ({col.title}) wurde {subj_state}."
                    + (f"\n\nHinweis: {note}" if note else "")
                    + "\n"
                )
            send_mail(
                subject=f"{col.title}: {entry.title} ({subj_state})",
                message=body,
                from_email=getattr(django_settings, "DEFAULT_FROM_EMAIL", None) or "noreply@localhost",
                recipient_list=[recipient_email],
                fail_silently=True,
            )
        except Exception:
            pass

    messages.success(request, msg)
    next_url = (request.POST.get("next") or "").strip()
    if next_url and next_url.startswith("/"):
        return redirect(next_url)
    return redirect("list_kit:collection_detail", pk=col.id)


def _parse_family_members_text(raw_text: str) -> list[dict]:
    """Zerlegt Zeilen wie 'Mustermann, Erika, erika@mail.de, 1985-04-12' in strukturierte Vorschläge."""
    out = []
    for raw_line in (raw_text or "").splitlines():
        line = raw_line.strip(" -•*\t")
        if not line:
            continue
        parts = [p.strip() for p in line.replace(";", ",").split(",") if p.strip()]
        if not parts:
            continue
        email = ""
        bday = ""
        name_parts = []
        for p in parts:
            if "@" in p and "." in p and not email:
                email = p[:140]
            elif len(p) >= 8 and (p[4:5] == "-" or p[2:3] == ".") and any(ch.isdigit() for ch in p) and not bday:
                if len(p) == 10 and p[2] == "." and p[5] == ".":
                    dd, mm, yyyy = p[:2], p[3:5], p[6:10]
                    if dd.isdigit() and mm.isdigit() and yyyy.isdigit():
                        bday = f"{yyyy}-{mm}-{dd}"
                else:
                    bday = p[:10]
            else:
                name_parts.append(p)
        if len(name_parts) >= 2:
            last_name, first_name = name_parts[0][:80], name_parts[1][:80]
        elif len(name_parts) == 1:
            tokens = name_parts[0].split(" ", 1)
            if len(tokens) == 2:
                first_name, last_name = tokens[0][:80], tokens[1][:80]
            else:
                first_name, last_name = tokens[0][:80], ""
        else:
            continue
        out.append({
            "first_name": first_name,
            "last_name": last_name,
            "email": email,
            "birth_date": bday,
        })
    return out


def _extract_entry_person_data(col, entry) -> dict:
    data = dict(entry.custom_data_json or {})
    first = (data.get("vorname") or "").strip()
    last = (data.get("nachname") or "").strip()
    if not first and data.get("absender_name"):
        parts = str(data["absender_name"]).strip().split(" ", 1)
        first = parts[0]
        last = parts[1] if len(parts) > 1 else ""
    first = (first or entry.title or "Neu")[:80]
    last = last[:80]
    email = (data.get("absender_email") or data.get("email") or "").strip()[:140]
    phone = (data.get("telefon") or "").strip()[:60]
    mobile = (data.get("mobiltelefon") or data.get("mobile") or "").strip()[:60]
    birth_date = (data.get("geburtstag") or "").strip()[:10]
    street = (data.get("strasse") or "").strip()[:140]
    plz_ort = (data.get("plz_ort") or "").strip()
    plz, city = "", plz_ort
    if plz_ort:
        p_parts = plz_ort.split(" ", 1)
        if len(p_parts) == 2 and p_parts[0].isdigit():
            plz, city = p_parts[0][:24], p_parts[1][:80]

    raw_mitgliedsart = str(data.get("mitgliedsart") or "").strip()
    raw_beitrag = str(data.get("beitrag_eur") or "").strip().replace(",", ".")
    raw_sepa = data.get("einzugsermaechtigung")
    sepa_active = bool(raw_sepa) and str(raw_sepa).strip().lower() not in ("false", "0", "nein", "no", "")
    iban = "".join(str(data.get("iban") or "").upper().split())[:40]
    bic = "".join(str(data.get("bank_bic") or "").upper().split())[:20]
    portal_wanted = str(data.get("portal_zugang") or "").strip().lower() in ("ja", "yes", "1", "true")
    entry_date_str = entry.created_at.date().isoformat() if getattr(entry, "created_at", None) else timezone.localdate().isoformat()

    matched_tariff = None
    tariffs = []
    try:
        from django.apps import apps
        if apps.is_installed("finance_kit"):
            from finance_kit.models import MembershipTariff
            from finance_kit.services import match_tariff_from_text, seed_default_tariffs
            seed_default_tariffs()
            tariffs = [
                {
                    "slug": t.slug,
                    "name": t.name,
                    "annual_amount": f"{t.annual_amount:.2f}",
                    "is_family": t.is_family,
                }
                for t in MembershipTariff.objects.filter(is_active=True).order_by("sort_order", "name")
            ]
            mt = match_tariff_from_text(raw_mitgliedsart)
            if mt:
                matched_tariff = mt.slug
    except Exception:
        pass

    custom_fee = ""
    if raw_beitrag:
        try:
            from decimal import Decimal
            parsed_amt = Decimal(raw_beitrag)
            matched_amt = next((Decimal(t["annual_amount"]) for t in tariffs if t["slug"] == matched_tariff), None)
            if parsed_amt > Decimal("0.00") and (matched_amt is None or parsed_amt != matched_amt):
                custom_fee = f"{parsed_amt:.2f}"
        except Exception:
            pass

    family_members = _parse_family_members_text(str(data.get("familienmitglieder") or ""))
    return {
        "first_name": first,
        "last_name": last,
        "email": email,
        "phone": phone,
        "mobile": mobile,
        "birth_date": birth_date,
        "street": street,
        "postal_code": plz,
        "city": city[:80],
        "membership_status": "active",
        "membership_tariff_slug": matched_tariff or "",
        "raw_mitgliedsart": raw_mitgliedsart,
        "custom_fee_amount": custom_fee,
        "member_since": entry_date_str,
        "sepa_mandate_active": sepa_active,
        "iban": iban,
        "bic": bic,
        "sepa_mandate_date": entry_date_str if sepa_active else "",
        "create_portal_user": portal_wanted,
        "tariffs": tariffs,
        "family_members": family_members,
        "current_year": timezone.localdate().year,
    }


def _annotate_inbox_entries_with_persons(col, entries: list, inbox_caps: dict) -> None:
    """Attach linked_person, matched_person, and submitted_by_staff to form_inbox entries."""
    for e in entries:
        e.linked_person = None
        e.matched_person = None
        e.submitted_by_staff = bool(
            e.created_by_id and (getattr(e.created_by, "is_staff", False) or getattr(e.created_by, "is_superuser", False))
        )
    if not entries or inbox_caps.get("person_action") == "none":
        return
    try:
        from django.apps import apps as _apps
        if not _apps.is_installed("domain_kit"):
            return
        from domain_kit.models import Person
    except Exception:
        return

    linked_ids = set()
    emails = set()
    name_pairs = set()
    entry_hints = {}
    for e in entries:
        d = e.custom_data_json if isinstance(e.custom_data_json, dict) else {}
        pid = d.get("created_person_id") or d.get("linked_person_id") or d.get("processed_person_id")
        if pid and str(pid).isdigit():
            linked_ids.add(int(pid))
            entry_hints[e.id] = {"pid": int(pid)}
            continue
        em = str(d.get("absender_email") or d.get("email") or "").strip().lower()
        fn = str(d.get("vorname") or "").strip()
        ln = str(d.get("nachname") or "").strip()
        if not fn and d.get("absender_name"):
            parts = str(d["absender_name"]).strip().split(" ", 1)
            fn = parts[0]
            ln = parts[1] if len(parts) > 1 else ""
        if em:
            emails.add(em)
        if fn and ln:
            name_pairs.add((fn.lower(), ln.lower()))
        entry_hints[e.id] = {"email": em, "fn": fn.lower(), "ln": ln.lower()}

    q = Q()
    if linked_ids:
        q |= Q(pk__in=linked_ids)
    if emails:
        for em in emails:
            q |= Q(email__iexact=em)
    if name_pairs:
        for fn_l, ln_l in name_pairs:
            q |= Q(first_name__iexact=fn_l, last_name__iexact=ln_l)
    if not q:
        return

    by_id = {}
    by_email = {}
    by_name = {}
    for p in Person.objects.filter(q).prefetch_related("roles").distinct():
        info = {
            "id": p.id,
            "full_name": p.full_name,
            "email": p.email,
            "membership_status": p.membership_status,
            "membership_status_display": p.get_membership_status_display(),
            "is_member": p.membership_status == "active",
            "roles": [r.name for r in p.roles.all()],
        }
        by_id[p.id] = info
        if p.email:
            by_email.setdefault(p.email.strip().lower(), info)
        if p.first_name and p.last_name:
            by_name.setdefault((p.first_name.strip().lower(), p.last_name.strip().lower()), info)

    for e in entries:
        h = entry_hints.get(e.id) or {}
        if h.get("pid"):
            e.linked_person = by_id.get(h["pid"])
        else:
            m = by_email.get(h.get("email") or "")
            if not m and h.get("fn") and h.get("ln"):
                m = by_name.get((h["fn"], h["ln"]))
            e.matched_person = m


@login_required
def entry_create_person_preview_view(request, pk, entry_id):
    col = get_object_or_404(Collection, pk=pk)
    if not _user_can_access_collection(request.user, col, write=True):
        return HttpResponseForbidden()
    entry = get_object_or_404(Entry, pk=entry_id, collection=col)
    inbox_caps = col.template.get_inbox_capabilities()
    person_action = inbox_caps["person_action"]
    payload = _extract_entry_person_data(col, entry)
    payload["inbox_logic"] = inbox_caps["logic"]
    payload["person_action"] = person_action
    payload["person_action_label"] = inbox_caps["person_action_label"]

    if person_action == "guest_participant":
        payload["membership_status"] = "none"
        payload["default_role"] = "Kursteilnehmer"
        payload["role_choices"] = ["Kursteilnehmer", "Gast"]
        payload["create_portal_user"] = False
    elif person_action == "contact":
        payload["membership_status"] = "none"
        payload["default_role"] = "Kontakt"
        payload["role_choices"] = ["Kontakt", "Interessent", "Gast"]
        payload["create_portal_user"] = False
    elif person_action == "cancellation":
        data = dict(entry.custom_data_json or {})
        cancel_date = str(data.get("wunschdatum") or "").strip()[:10]
        if not cancel_date and entry.end_date:
            cancel_date = entry.end_date.date().isoformat()
        payload["cancel_date"] = cancel_date or timezone.localdate().isoformat()
        payload["deactivate_sepa"] = True
        payload["set_status_former"] = True

    duplicates = []
    active_members = []
    try:
        from domain_kit.models import Person
        dup_q = Q()
        if payload["email"]:
            dup_q |= Q(email__iexact=payload["email"])
        if payload["first_name"] and payload["last_name"]:
            dup_q |= Q(first_name__iexact=payload["first_name"], last_name__iexact=payload["last_name"])
        if dup_q:
            for p in Person.objects.filter(dup_q).prefetch_related("roles").distinct()[:5]:
                duplicates.append({
                    "id": p.id,
                    "full_name": p.full_name,
                    "email": p.email,
                    "membership_status": p.membership_status,
                    "membership_status_display": p.get_membership_status_display(),
                    "is_member": p.membership_status == "active",
                    "membership_tariff_slug": p.membership_tariff_slug,
                    "roles": [r.name for r in p.roles.all()],
                })
        if person_action == "cancellation":
            for p in Person.objects.filter(membership_status__in=("active", "paused")).order_by("last_name", "first_name")[:200]:
                active_members.append({
                    "id": p.id,
                    "full_name": p.full_name,
                    "email": p.email,
                    "membership_status": p.membership_status,
                    "membership_status_display": p.get_membership_status_display(),
                })
    except Exception:
        pass
    payload["duplicates"] = duplicates
    payload["active_members"] = active_members
    payload["submit_url"] = reverse("list_kit:entry_create_person", args=[col.id, entry.id])
    return JsonResponse(payload)


@login_required
@require_POST
def entry_create_person_view(request, pk, entry_id):
    col = get_object_or_404(Collection, pk=pk)
    if not _user_can_access_collection(request.user, col, write=True):
        return HttpResponseForbidden()
    entry = get_object_or_404(Entry, pk=entry_id, collection=col)
    inbox_caps = col.template.get_inbox_capabilities()
    person_action = inbox_caps["person_action"]
    if person_action == "none":
        messages.warning(request, "Für diese Formular-Logik ist keine Personen-Übernahme vorgesehen.")
        return redirect("list_kit:collection_detail", pk=col.id)
    try:
        from domain_kit.models import Address, Person, Role
    except Exception:
        messages.error(request, "domain_kit ist nicht installiert.")
        return redirect("list_kit:collection_detail", pk=col.id)

    from datetime import date as _date
    from decimal import Decimal

    extracted = _extract_entry_person_data(col, entry)
    data = dict(entry.custom_data_json or {})
    from_modal = request.POST.get("from_adopt_modal") == "1"

    # 1. Kündigung / Austritt: niemals neue Person anlegen, nur bestehende Person aktualisieren
    if person_action == "cancellation":
        existing_pid = (request.POST.get("existing_person_id") or request.POST.get("cancel_person_id") or "").strip()
        if not existing_pid.isdigit():
            messages.error(request, "Bitte eine bestehende Person für den Austritt auswählen.")
            return redirect("list_kit:collection_detail", pk=col.id)
        person = get_object_or_404(Person, pk=int(existing_pid))
        raw_until = (request.POST.get("member_until") or data.get("wunschdatum") or "").strip()
        member_until = None
        if raw_until:
            try:
                member_until = _date.fromisoformat(raw_until[:10])
            except ValueError:
                member_until = None
        if member_until:
            person.member_until = member_until
        if not from_modal or request.POST.get("set_status_former") == "1":
            person.membership_status = "former"
        if not from_modal or request.POST.get("deactivate_sepa") == "1":
            person.sepa_mandate_active = False
        cancel_note = f"Kündigung / Austritt aus {col.title}: {entry.title}"
        if member_until:
            cancel_note += f" (zum {member_until.strftime('%d.%m.%Y')})"
        if (entry.notes or "").strip():
            cancel_note += f"\nBemerkungen: {entry.notes.strip()}"
        person.notes = ((person.notes + "\n\n") if person.notes else "") + cancel_note
        person.save()
        data["created_person_id"] = person.id
        data["processed_person_id"] = person.id
        entry.custom_data_json = data
        entry.save(update_fields=["custom_data_json", "updated_at"])
        messages.success(request, f"Austritt für „{person.full_name}“ eingetragen.")
        return redirect("list_kit:collection_detail", pk=col.id)

    first = ((request.POST.get("first_name", "") if from_modal else extracted["first_name"]) or "").strip()[:80] or "Neu"
    last = ((request.POST.get("last_name", "") if from_modal else extracted["last_name"]) or "").strip()[:80]
    email = ((request.POST.get("email", "") if from_modal else extracted["email"]) or "").strip()[:140]
    phone = ((request.POST.get("phone", "") if from_modal else extracted["phone"]) or "").strip()[:60]
    mobile = ((request.POST.get("mobile", "") if from_modal else extracted["mobile"]) or "").strip()[:60]
    street = ((request.POST.get("street", "") if from_modal else extracted["street"]) or "").strip()[:140]
    plz = ((request.POST.get("postal_code", "") if from_modal else extracted["postal_code"]) or "").strip()[:24]
    city = ((request.POST.get("city", "") if from_modal else extracted["city"]) or "").strip()[:80]

    # 2. Kursanmeldung (Gast/Kursteilnehmer) & Kontaktanfrage: NIE automatisch Mitglied!
    if person_action in ("guest_participant", "contact"):
        adopt_mode = (request.POST.get("adopt_mode") or "create").strip()
        existing_pid = (request.POST.get("existing_person_id") or "").strip()
        if adopt_mode in ("link", "update") and existing_pid.isdigit():
            person = get_object_or_404(Person, pk=int(existing_pid))
            changed = []
            if email and not person.email:
                person.email = email
                changed.append("email")
            if phone and not person.phone:
                person.phone = phone
                changed.append("phone")
            if mobile and not person.mobile:
                person.mobile = mobile
                changed.append("mobile")
            link_note = f"Verknüpft aus {col.title}: {entry.title}"
            person.notes = ((person.notes + "\n\n") if person.notes else "") + link_note
            changed.append("notes")
            person.save(update_fields=changed)
            data["created_person_id"] = person.id
            data["linked_person_id"] = person.id
            entry.custom_data_json = data
            entry.save(update_fields=["custom_data_json", "updated_at"])
            messages.success(
                request,
                f"Eintrag mit bestehender Person „{person.full_name}“ verknüpft (Mitgliedsstatus unverändert).",
            )
            return redirect("list_kit:collection_detail", pk=col.id)

        allowed_roles = (
            ("Kursteilnehmer", "Gast") if person_action == "guest_participant" else ("Kontakt", "Interessent", "Gast")
        )
        default_role = allowed_roles[0]
        chosen_role = (request.POST.get("guest_role") or default_role).strip()
        if chosen_role not in allowed_roles:
            chosen_role = default_role

        note_lines = [f"Übernommen aus {col.title}: {entry.title}"]
        if (entry.notes or "").strip():
            note_lines.append(f"Bemerkungen: {entry.notes.strip()}")
        person = Person.objects.create(
            first_name=first,
            last_name=last,
            display_name=f"{first} {last}".strip()[:140],
            email=email,
            phone=phone,
            mobile=mobile,
            membership_status="none",
            notes="\n".join(note_lines),
        )
        role_obj, _ = Role.objects.get_or_create(name=chosen_role)
        person.roles.add(role_obj)
        if street or city:
            Address.objects.create(
                person=person,
                label="Hauptadresse",
                street=street,
                postal_code=plz,
                city=city,
                is_primary=True,
            )
        data["created_person_id"] = person.id
        data["linked_person_id"] = person.id
        entry.custom_data_json = data
        entry.save(update_fields=["custom_data_json", "updated_at"])
        messages.success(request, f"Person „{person.full_name}“ als {chosen_role} (kein Mitglied) angelegt.")
        return redirect("list_kit:collection_detail", pk=col.id)

    # 3. Mitgliedsantrag: Vollständige Aufnahme inkl. Tarif, SEPA, Familie, Beitrag & Portal-Login

    raw_bday = ((request.POST.get("birth_date", "") if from_modal else extracted["birth_date"]) or "").strip()
    birth_date = None
    if raw_bday:
        try:
            birth_date = _date.fromisoformat(raw_bday[:10])
        except ValueError:
            birth_date = None

    m_status = ((request.POST.get("membership_status", "active") if from_modal else extracted["membership_status"]) or "active").strip()
    if m_status not in ("none", "active", "paused", "former"):
        m_status = "active"
    tariff_slug = ((request.POST.get("membership_tariff_slug", "") if from_modal else extracted["membership_tariff_slug"]) or "").strip()[:80]
    raw_cfee = ((request.POST.get("custom_fee_amount", "") if from_modal else extracted["custom_fee_amount"]) or "").strip().replace(",", ".")
    custom_fee_amount = None
    if raw_cfee:
        try:
            custom_fee_amount = Decimal(raw_cfee)
        except Exception:
            custom_fee_amount = None

    raw_msince = ((request.POST.get("member_since", "") if from_modal else extracted["member_since"]) or "").strip()
    member_since = None
    if raw_msince:
        try:
            member_since = _date.fromisoformat(raw_msince[:10])
        except ValueError:
            member_since = timezone.localdate()

    sepa_active = bool(request.POST.get("sepa_mandate_active")) if from_modal else extracted["sepa_mandate_active"]
    iban = "".join(((request.POST.get("iban", "") if from_modal else extracted["iban"]) or "").upper().split())[:40]
    bic = "".join(((request.POST.get("bic", "") if from_modal else extracted["bic"]) or "").upper().split())[:20]
    raw_mdate = ((request.POST.get("sepa_mandate_date", "") if from_modal else extracted["sepa_mandate_date"]) or "").strip()
    sepa_mandate_date = None
    if raw_mdate:
        try:
            sepa_mandate_date = _date.fromisoformat(raw_mdate[:10])
        except ValueError:
            sepa_mandate_date = None
    elif sepa_active:
        sepa_mandate_date = member_since or timezone.localdate()

    note_lines = [f"Übernommen aus {col.title}: {entry.title}"]
    for key, lbl in (
        ("mitgliedsart", "Mitgliedschaft"),
        ("beitrag_eur", "Jahresbeitrag (EUR)"),
        ("einzugsermaechtigung", "Einzugsermächtigung"),
        ("iban", "IBAN / Konto"),
        ("bank_bic", "Bank / BLZ / BIC"),
        ("familienmitglieder", "Familienmitglieder"),
        ("satzung_akzeptiert", "Satzung & Hausordnung"),
    ):
        raw_val = data.get(key)
        if isinstance(raw_val, bool):
            val = "Ja" if raw_val else ""
        else:
            val = (str(raw_val) if raw_val is not None else "").strip()
        if val:
            note_lines.append(f"{lbl}: {val}")
    if (entry.notes or "").strip():
        note_lines.append(f"Bemerkungen: {entry.notes.strip()}")

    adopt_mode = (request.POST.get("adopt_mode") or "create").strip()
    existing_pid = (request.POST.get("existing_person_id") or "").strip()
    updated_existing = False
    if adopt_mode == "update" and existing_pid.isdigit():
        person = get_object_or_404(Person, pk=int(existing_pid))
        if first and not person.first_name:
            person.first_name = first
        if last and not person.last_name:
            person.last_name = last
        if email and not person.email:
            person.email = email
        if phone and not person.phone:
            person.phone = phone
        if mobile and not person.mobile:
            person.mobile = mobile
        if birth_date and not person.birth_date:
            person.birth_date = birth_date
        person.membership_status = m_status
        if tariff_slug:
            person.membership_tariff_slug = tariff_slug
        if custom_fee_amount is not None:
            person.custom_fee_amount = custom_fee_amount
        if member_since and not person.member_since:
            person.member_since = member_since
        if sepa_active:
            person.sepa_mandate_active = True
            if iban:
                person.iban = iban
            if bic:
                person.bic = bic
            if sepa_mandate_date and not person.sepa_mandate_date:
                person.sepa_mandate_date = sepa_mandate_date
        person.notes = ((person.notes + "\n\n") if person.notes else "") + "\n".join(note_lines)
        person.save()
        updated_existing = True
    else:
        person = Person.objects.create(
            first_name=first,
            last_name=last,
            display_name=f"{first} {last}".strip()[:140],
            email=email,
            phone=phone,
            mobile=mobile,
            birth_date=birth_date,
            membership_status=m_status,
            membership_tariff_slug=tariff_slug,
            custom_fee_amount=custom_fee_amount,
            member_since=member_since,
            sepa_mandate_active=sepa_active,
            iban=iban,
            bic=bic,
            sepa_mandate_date=sepa_mandate_date,
            notes="\n".join(note_lines),
        )
    if person.sepa_mandate_active and person.iban and not person.sepa_mandate_ref:
        person.sepa_mandate_ref = f"M-{person.id:05d}"
        person.save(update_fields=["sepa_mandate_ref"])

    if m_status == "active":
        member_role, _ = Role.objects.get_or_create(name="Mitglied")
        person.roles.add(member_role)

    if (street or city) and not (updated_existing and person.addresses.exists()):
        Address.objects.create(
            person=person,
            label="Hauptadresse",
            street=street,
            postal_code=plz,
            city=city,
            is_primary=True,
        )

    # Optionale Familienmitglieder (beitragsfrei verknüpft)
    fam_created = 0
    raw_fam_json = (request.POST.get("family_members_json") or "").strip()
    if raw_fam_json:
        try:
            fam_items = json.loads(raw_fam_json)
            member_role, _ = Role.objects.get_or_create(name="Mitglied")
            for fm in fam_items:
                if not isinstance(fm, dict) or not fm.get("include"):
                    continue
                ffn = (fm.get("first_name") or "").strip()[:80]
                fln = (fm.get("last_name") or last or "").strip()[:80]
                if not ffn and not fln:
                    continue
                fbday = None
                if fm.get("birth_date"):
                    try:
                        fbday = _date.fromisoformat(str(fm["birth_date"])[:10])
                    except ValueError:
                        fbday = None
                fam_p = Person.objects.create(
                    first_name=ffn or "Familienmitglied",
                    last_name=fln,
                    display_name=f"{ffn} {fln}".strip()[:140],
                    email=(fm.get("email") or "").strip()[:140],
                    birth_date=fbday,
                    membership_status="active",
                    membership_tariff_slug=tariff_slug,
                    custom_fee_amount=Decimal("0.00"),
                    member_since=member_since,
                    family_primary_person=person,
                    notes=f"Familienmitglied zu {person.full_name} (übernommen aus {col.title})",
                )
                fam_p.roles.add(member_role)
                fam_created += 1
        except Exception:
            pass

    # Optional: Beitrag für aktuelles Jahr direkt in finance_kit anlegen
    fee_created_hint = ""
    if request.POST.get("create_current_year_fee") == "1":
        try:
            from django.apps import apps
            if apps.is_installed("finance_kit"):
                from finance_kit.models import MembershipFee, MembershipTariff
                cur_year = timezone.localdate().year
                tariff_obj = MembershipTariff.objects.filter(slug=person.membership_tariff_slug).first() if person.membership_tariff_slug else None
                amt = person.custom_fee_amount if person.custom_fee_amount is not None else (tariff_obj.annual_amount if tariff_obj else Decimal("0.00"))
                if amt > Decimal("0.00"):
                    _, f_new = MembershipFee.objects.get_or_create(
                        year=cur_year,
                        person_ref=f"person:{person.id}",
                        defaults={
                            "person_name": person.full_name,
                            "tariff_slug": person.membership_tariff_slug,
                            "tariff_label": tariff_obj.name if tariff_obj else (person.membership_tariff_slug or "Standard"),
                            "amount": amt,
                            "payment_method": "sepa" if (person.sepa_mandate_active and person.iban) else "transfer",
                        },
                    )
                    if f_new:
                        fee_created_hint = f" · Beitrag {cur_year} ({amt:.2f} €) angelegt"
        except Exception:
            pass

    data["created_person_id"] = person.id
    entry.custom_data_json = data
    entry.save(update_fields=["custom_data_json", "updated_at"])

    fam_hint = f" · {fam_created} Familienmitglied(er) verknüpft" if fam_created else ""
    verb = "aktualisiert" if updated_existing else "angelegt"

    if request.POST.get("create_portal_user") == "1" and not person.user_id:
        from django.contrib.auth import get_user_model
        from django.contrib.auth.models import Group
        from django.utils.crypto import get_random_string
        from django.utils.text import slugify

        User = get_user_model()
        raw_base = f"{first}-{last}"
        for src, dst in (("ä", "ae"), ("ö", "oe"), ("ü", "ue"), ("ß", "ss"), ("Ä", "ae"), ("Ö", "oe"), ("Ü", "ue")):
            raw_base = raw_base.replace(src, dst)
        base = slugify(raw_base.replace(".", "-")).replace("-", ".").strip(".") or "mitglied"
        uname = base[:30]
        idx = 2
        while User.objects.filter(username=uname).exists():
            uname = f"{base[:25]}{idx}"
            idx += 1
        raw_pw = (request.POST.get("portal_password") or "").strip() or get_random_string(10)
        u = User.objects.create_user(
            username=uname,
            email=email,
            password=raw_pw,
            first_name=first[:30],
            last_name=last[:30],
            is_staff=False,
        )
        grp, _ = Group.objects.get_or_create(name="Mitglied / Portal")
        u.groups.add(grp)
        person.user = u
        person.save(update_fields=["user"])
        messages.success(
            request,
            f"Person „{person.full_name}“ {verb} + Portal-Login „{uname}“ (Start-Passwort: {raw_pw}){fam_hint}{fee_created_hint}.",
        )
    else:
        messages.success(request, f"Person „{person.full_name}“ {verb}{fam_hint}{fee_created_hint}.")
    return redirect("list_kit:collection_detail", pk=col.id)


def _sanitize_csv_cell(val):
    s = "" if val is None else str(val)
    stripped = s.lstrip()
    if stripped.startswith(("=", "+", "@", "\t", "\r")):
        return "'" + s
    if stripped.startswith("-") and not stripped[1:].replace(".", "", 1).replace(",", "", 1).isdigit():
        return "'" + s
    return s


@login_required
def collection_export_csv_view(request, pk):
    import csv

    col = get_object_or_404(Collection.objects.select_related("template"), pk=pk)
    if not _user_can_access_collection(request.user, col, write=True):
        return HttpResponseForbidden()
    qs = col.entries.all().order_by("-created_at")
    status_filter = (request.GET.get("status") or "").strip()
    if status_filter:
        qs = qs.filter(status__iexact=status_filter)

    cf_keys = [cf.get("key") for cf in (col.template.custom_fields_json or []) if cf.get("key")]
    resp = HttpResponse(content_type="text/csv; charset=utf-8")
    resp["Content-Disposition"] = f'attachment; filename="{col.slug or col.id}.csv"'
    resp.write("\ufeff")
    writer = csv.writer(resp, delimiter=";")
    writer.writerow(["Titel", "Status", "Erstellt"] + cf_keys + ["Notizen"])
    for e in qs:
        data = e.custom_data_json if isinstance(e.custom_data_json, dict) else {}
        writer.writerow(
            [_sanitize_csv_cell(e.title), _sanitize_csv_cell(e.status), e.created_at.strftime("%Y-%m-%d %H:%M")]
            + [_sanitize_csv_cell(data.get(k, "")) for k in cf_keys]
            + [_sanitize_csv_cell(e.notes)]
        )
    return resp


@staff_member_required
def builder_list_view(request):
    seed_default_templates()
    templates = ListTemplate.objects.annotate(collection_count=Count("collections")).prefetch_related("collections").order_by("name")
    return render(request, "list_kit/builder_list.html", {"templates": templates})


@staff_member_required
def builder_edit_view(request, pk=None):
    tpl = get_object_or_404(ListTemplate, pk=pk) if pk is not None else None
    if request.method == "POST":
        name = (request.POST.get("name") or "").strip()
        if not name:
            messages.error(request, "Bitte einen Vorlagen-Namen angeben.")
            return redirect(request.path)

        if tpl is None:
            tpl = ListTemplate(name=name[:120])
        else:
            tpl.name = name[:120]

        tpl.icon = (request.POST.get("icon") or "bi-card-checklist").strip()[:40] or "bi-card-checklist"
        tpl.description = (request.POST.get("description") or "").strip()
        ctype = (request.POST.get("content_type") or "list").strip()
        if ctype in dict(ListTemplate.CONTENT_TYPE_CHOICES):
            tpl.content_type = ctype

        is_form_editor = request.POST.get("form_editor_mode") == "1"
        if is_form_editor:
            tpl.content_type = "form_inbox"
            raw_logic = (request.POST.get("inbox_logic") or "").strip()
            valid_logics = {k for k, _ in ListTemplate.INBOX_LOGIC_CHOICES}
            if raw_logic in valid_logics:
                tpl.inbox_logic = raw_logic
            eff_logic = tpl.get_effective_inbox_logic()
            active_form_flags = {"use_notes", "use_status"}
            if eff_logic == "course_registration":
                active_form_flags.add("use_amount")
            elif eff_logic == "cancellation":
                active_form_flags.add("use_end_date")
            for fdef in FIELD_DEFS:
                setattr(tpl, fdef["key"], fdef["key"] in active_form_flags)
        else:
            raw_logic = (request.POST.get("inbox_logic") or "").strip()
            valid_logics = {k for k, _ in ListTemplate.INBOX_LOGIC_CHOICES}
            if raw_logic in valid_logics:
                tpl.inbox_logic = raw_logic
            if tpl.slug == "protokoll":
                tpl.is_internal_only = True
            elif "is_internal_only_present" in request.POST:
                tpl.is_internal_only = request.POST.get("is_internal_only") == "on"
            for fdef in FIELD_DEFS:
                setattr(tpl, fdef["key"], request.POST.get(fdef["key"]) == "on")

        # Statuses
        s_keys = request.POST.getlist("status_key")
        s_labels = request.POST.getlist("status_label")
        s_completes = request.POST.getlist("status_completes")
        statuses = []
        for idx, lbl in enumerate(s_labels):
            lbl_clean = lbl.strip()
            if not lbl_clean:
                continue
            raw_k = s_keys[idx] if idx < len(s_keys) else ""
            k_clean = slugify(raw_k or lbl_clean).replace("-", "_")[:24] or f"status_{idx}"
            comp = (s_completes[idx] == "1") if idx < len(s_completes) else False
            statuses.append({"key": k_clean, "label": lbl_clean, "completes": comp})
        tpl.allowed_statuses_json = statuses

        # Custom fields
        cf_keys = request.POST.getlist("cf_key")
        cf_labels = request.POST.getlist("cf_label")
        cf_types = request.POST.getlist("cf_type")
        cf_options = request.POST.getlist("cf_options")
        cf_zones = request.POST.getlist("cf_zone")
        cf_show_cards = request.POST.getlist("cf_show_card")
        cf_widths = request.POST.getlist("cf_width")
        cf_sections = request.POST.getlist("cf_section")
        allowed_cf_types = (
            "text", "email", "textarea", "markdown", "wysiwyg", "number", "currency", "date", "url", "page_link",
            "gallery_link", "image", "select", "radio", "multiselect", "checkbox", "rating", "color",
        )
        custom_fields = []
        for idx, lbl in enumerate(cf_labels):
            lbl_clean = lbl.strip()
            if not lbl_clean:
                continue
            raw_k = cf_keys[idx] if idx < len(cf_keys) else ""
            k_clean = slugify(raw_k or lbl_clean).replace("-", "_")[:30] or f"field_{idx}"
            ftype = cf_types[idx] if idx < len(cf_types) and cf_types[idx] in allowed_cf_types else "text"
            opts = cf_options[idx].strip() if idx < len(cf_options) else ""
            zone = cf_zones[idx].strip() if idx < len(cf_zones) and cf_zones[idx].strip() in ("header", "body", "footer", "hidden") else "body"
            show_on_card = (cf_show_cards[idx] != "0") if idx < len(cf_show_cards) else (zone != "hidden")
            if is_form_editor:
                zone = "body"
            elif not show_on_card:
                zone = "hidden"
            cf_item = {
                "key": k_clean,
                "label": lbl_clean,
                "type": ftype,
                "options": opts,
                "zone": zone,
                "show_on_card": show_on_card,
            }
            width_val = cf_widths[idx].strip() if idx < len(cf_widths) else ""
            if width_val in ("half", "full"):
                cf_item["width"] = width_val
            sec_val = cf_sections[idx].strip() if idx < len(cf_sections) else ""
            if sec_val:
                cf_item["section"] = sec_val
            custom_fields.append(cf_item)
        tpl.custom_fields_json = custom_fields

        layout_mode = request.POST.get("ui_layout_mode", "row")
        if layout_mode not in ("row", "cards", "stacked"):
            layout_mode = "row"
        card_width = request.POST.get("ui_card_width", "1/3")
        if card_width not in ("1/4", "1/3", "1/2", "3/4", "hero"):
            card_width = "1/3"
        density = request.POST.get("ui_density", "normal")
        if density not in ("normal", "compact"):
            density = "normal"
        card_padding = request.POST.get("ui_card_padding", "normal")
        if card_padding not in ("none", "compact", "normal", "spacious"):
            card_padding = "normal"
        card_style = request.POST.get("ui_card_style", "card")
        if card_style not in ("card", "subtle", "flat"):
            card_style = "card"

        genre = (request.POST.get("ui_genre") or "").strip()
        try:
            from design_studio.genres import is_valid_genre
            if not is_valid_genre(genre):
                genre = ""
        except Exception:
            pass

        card_layout = None
        raw_layout = (request.POST.get("ui_card_layout_json") or "").strip()
        if raw_layout:
            try:
                parsed = json.loads(raw_layout)
                if isinstance(parsed, dict):
                    card_layout = {
                        z: [str(x).strip() for x in (parsed.get(z) or []) if str(x).strip()]
                        for z in ("header", "body", "footer", "hidden")
                    }
            except (ValueError, TypeError):
                card_layout = None

        pdf_orientation = request.POST.get("pdf_orientation", "portrait")
        if pdf_orientation not in ("portrait", "landscape"):
            pdf_orientation = "portrait"
        pdf_filter = request.POST.get("pdf_filter", "all")
        if pdf_filter not in ("all", "open", "done"):
            pdf_filter = "all"
        pdf_cfg = {
            "orientation": pdf_orientation,
            "filter": pdf_filter,
            "include_summary": request.POST.get("pdf_include_summary") == "on",
            "include_notes": request.POST.get("pdf_include_notes") == "on",
            "include_photos": request.POST.get("pdf_include_photos") == "on",
            "include_custom_fields": request.POST.get("pdf_include_custom_fields") == "on",
            "include_dates": request.POST.get("pdf_include_dates") == "on",
            "footer_text": (request.POST.get("pdf_footer_text") or "").strip()[:160],
        }

        _pos_legacy = {
            "left": "middle-left",
            "right": "middle-right",
            "top": "top-center",
            "bottom": "bottom-center",
        }
        _valid_pos = (
            "top-left", "top-center", "top-right",
            "middle-left", "middle-center", "middle-right",
            "bottom-left", "bottom-center", "bottom-right",
        )
        c_pos = (request.POST.get("ui_cover_position") or "middle-left").strip()
        c_pos = _pos_legacy.get(c_pos, c_pos)
        c_shape = request.POST.get("ui_cover_shape", "rounded")
        c_aspect = request.POST.get("ui_cover_aspect", "auto")
        c_size = request.POST.get("ui_cover_size", "md")
        c_fit = request.POST.get("ui_cover_fit", "cover")
        cover_cfg = {
            "position": c_pos if c_pos in _valid_pos else "middle-left",
            "shape": c_shape if c_shape in ("rounded", "square", "circle") else "rounded",
            "aspect": c_aspect if c_aspect in ("auto", "landscape", "portrait", "square") else "auto",
            "size": c_size if c_size in ("xs", "sm", "md", "lg", "xl", "full") else "md",
            "fit": c_fit if c_fit in ("cover", "contain") else "cover",
            "wrap": request.POST.get("ui_cover_wrap") == "on",
            "full_footer": request.POST.get("ui_cover_full_footer") == "on",
        }

        field_visibility = {}
        raw_fv = (request.POST.get("ui_field_visibility_json") or "").strip()
        if raw_fv:
            try:
                parsed_fv = json.loads(raw_fv)
                if isinstance(parsed_fv, dict):
                    for fk, fval in parsed_fv.items():
                        fk_clean = str(fk or "").strip()[:80]
                        if fk_clean.startswith("use_"):
                            fk_clean = fk_clean[4:]
                        if fk_clean and isinstance(fval, dict):
                            field_visibility[fk_clean] = {
                                "internal": bool(fval.get("internal", True)),
                                "block": bool(fval.get("block", False)),
                                "detail": bool(fval.get("detail", True)),
                            }
            except (ValueError, TypeError):
                field_visibility = {}

        tpl.ui_style_json = {
            "layout_mode": layout_mode,
            "card_width": card_width,
            "card_padding": card_padding,
            "card_style": card_style,
            "cover_image": cover_cfg,
            "density": density,
            "show_creator": request.POST.get("ui_show_creator") == "on",
            "show_date": request.POST.get("ui_show_date") == "on",
            "genre": genre,
            "card_layout": card_layout,
            "field_visibility": field_visibility,
            "default_url_label": (request.POST.get("ui_default_url_label") or "").strip()[:120],
            "pdf": pdf_cfg,
        }
        tpl.save()
        if tpl.content_type == "form_inbox" and request.POST.get("create_inbox") == "1":
            if not Collection.objects.filter(template=tpl).exists():
                col = Collection.objects.create(
                    title=tpl.name[:200],
                    slug=_unique_collection_slug(tpl.slug or tpl.name),
                    template=tpl,
                    owner=request.user,
                    is_public=True,
                    allow_public_submit=True,
                )
                messages.success(request, f"Formular „{tpl.name}“ und Eingangsliste (/formular/{col.slug}/) erstellt.")
                return redirect("list_kit:collection_detail", pk=col.id)
        messages.success(request, f"Vorlage „{tpl.name}“ gespeichert.")
        return redirect("list_kit:builder_list")

    initial_content_type = (request.GET.get("type") or "").strip() if tpl is None else tpl.content_type
    if initial_content_type not in dict(ListTemplate.CONTENT_TYPE_CHOICES):
        initial_content_type = "list"
    inbox_collection = Collection.objects.filter(template=tpl).first() if tpl else None
    has_inbox_collection = inbox_collection is not None

    active_keys = [f["key"] for f in FIELD_DEFS if (getattr(tpl, f["key"], False) if tpl else f["key"] in ("use_notes", "use_status"))]
    ui_style = tpl.get_ui_style() if tpl else {
        "layout_mode": "row",
        "card_width": "1/3",
        "density": "normal",
        "show_creator": True,
        "show_date": False,
        "genre": "",
        "card_layout": None,
        "field_visibility": {},
    }
    resolved_field_visibility = tpl.get_field_visibility() if tpl else {}
    statuses = tpl.get_effective_statuses() if tpl else [
        {"key": "open", "label": "Offen", "completes": False},
        {"key": "done", "label": "Erledigt", "completes": True},
    ]
    custom_fields = tpl.custom_fields_json if (tpl and isinstance(tpl.custom_fields_json, list)) else []
    tpl_name = "list_kit/builder_form_edit.html" if initial_content_type == "form_inbox" else "list_kit/builder_edit.html"
    inbox_logic_catalog = get_inbox_logic_catalog()
    current_inbox_logic = tpl.get_effective_inbox_logic() if tpl else "inquiry"
    return render(request, tpl_name, {
        "tpl": tpl,
        "initial_content_type": initial_content_type,
        "has_inbox_collection": has_inbox_collection,
        "inbox_collection": inbox_collection,
        "inbox_logic_catalog": inbox_logic_catalog,
        "inbox_logic_catalog_json": json.dumps(inbox_logic_catalog),
        "current_inbox_logic": current_inbox_logic,
        "field_defs_json": json.dumps(FIELD_DEFS),
        "active_keys_json": json.dumps(active_keys),
        "custom_fields_json": json.dumps(custom_fields),
        "statuses_json": json.dumps(statuses),
        "ui_style": ui_style,
        "ui_style_json": json.dumps(ui_style),
        "field_visibility_json": json.dumps(resolved_field_visibility),
        "content_type_choices": ListTemplate.CONTENT_TYPE_CHOICES,
    })


@login_required
@require_POST
def builder_create_inbox_view(request, pk):
    if not _can_manage_collections(request.user):
        return HttpResponseForbidden("Keine Berechtigung zum Erstellen neuer Eingangslisten.")
    tpl = get_object_or_404(ListTemplate, pk=pk)
    col = Collection.objects.create(
        title=tpl.name[:200],
        slug=_unique_collection_slug(tpl.slug or tpl.name),
        template=tpl,
        owner=request.user,
        is_public=True,
        allow_public_submit=True,
    )
    messages.success(request, f"Eingangsliste „{col.title}“ erstellt (Formular-URL: /formular/{col.slug}/).")
    return redirect("list_kit:collection_detail", pk=col.id)


@staff_member_required
def builder_export_view(request, pk):
    tpl = get_object_or_404(ListTemplate, pk=pk)
    payload = {
        "name": tpl.name,
        "slug": tpl.slug,
        "icon": tpl.icon,
        "description": tpl.description,
        "content_type": tpl.content_type,
        "flags": {f["key"]: bool(getattr(tpl, f["key"], False)) for f in FIELD_DEFS},
        "custom_fields_json": tpl.custom_fields_json,
        "allowed_statuses_json": tpl.allowed_statuses_json,
        "ui_style_json": tpl.ui_style_json,
        "summary_rule_json": tpl.summary_rule_json,
    }
    resp = JsonResponse(payload, json_dumps_params={"indent": 2, "ensure_ascii": False})
    resp["Content-Disposition"] = f'attachment; filename="{tpl.slug}.json"'
    return resp


@staff_member_required
@require_POST
def builder_import_view(request):
    raw = (request.POST.get("json_payload") or request.POST.get("template_json") or "").strip()
    if not raw and request.FILES.get("json_file"):
        raw = request.FILES["json_file"].read().decode("utf-8", errors="replace").strip()
    if raw.startswith("```"):
        lines = raw.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        raw = "\n".join(lines).strip()
    try:
        data = json.loads(raw)
        if not isinstance(data, dict) or not data.get("name"):
            raise ValueError("Ungültiges Vorlagen-JSON.")
    except Exception as exc:
        messages.error(request, f"Import fehlgeschlagen: {exc}")
        return redirect("list_kit:builder_list")

    ctype = data.get("content_type", "list")
    if ctype not in dict(ListTemplate.CONTENT_TYPE_CHOICES):
        ctype = "list"

    ui_style = data.get("ui_style_json") or {}
    if isinstance(ui_style, dict) and ui_style.get("genre"):
        try:
            from design_studio.genres import is_valid_genre
            if not is_valid_genre(ui_style["genre"]):
                ui_style = {**ui_style, "genre": ""}
        except Exception:
            pass

    slug_val = str(data.get("slug") or "").strip()[:80]
    update_existing = request.POST.get("update_existing") == "1"
    tpl = ListTemplate.objects.filter(slug=slug_val).first() if (update_existing and slug_val) else None
    if tpl is None:
        tpl = ListTemplate()
    tpl.name = str(data["name"])[:120]
    tpl.icon = str(data.get("icon") or "bi-card-checklist")[:40]
    tpl.description = str(data.get("description") or "")
    tpl.content_type = ctype
    tpl.custom_fields_json = data.get("custom_fields_json") or []
    tpl.allowed_statuses_json = data.get("allowed_statuses_json") or []
    tpl.ui_style_json = ui_style
    tpl.summary_rule_json = data.get("summary_rule_json") or {}
    flags = data.get("flags") or {}
    for f in FIELD_DEFS:
        if f["key"] in flags:
            setattr(tpl, f["key"], bool(flags[f["key"]]))
    tpl.save()
    messages.success(request, f"Vorlage „{tpl.name}“ {'aktualisiert' if update_existing and slug_val else 'importiert'}.")
    return redirect("list_kit:builder_edit", pk=tpl.id)


@staff_member_required
@require_POST
def builder_delete_view(request, pk):
    tpl = get_object_or_404(ListTemplate, pk=pk)
    if tpl.collections.exists():
        messages.warning(request, "Vorlage wird noch von Sammlungen/Listen verwendet. Bitte zuerst die verknüpfte Liste löschen.")
        return redirect("list_kit:builder_list")
    name = tpl.name
    tpl.delete()
    messages.success(request, f"Vorlage „{name}“ gelöscht.")
    return redirect("list_kit:builder_list")


def _render_entry_pdf(template_name: str, ctx: dict, filename: str, request=None) -> HttpResponse:
    try:
        from design_studio.pdf import render_pdf_response
        return render_pdf_response(template_name, ctx, filename=filename, request=request)
    except Exception:
        from django.template.loader import render_to_string
        return HttpResponse(render_to_string(template_name, ctx))


@login_required
def entry_protocol_pdf_view(request, pk, entry_id):
    col = get_object_or_404(Collection.objects.select_related("template"), pk=pk)
    can_write = _user_can_access_collection(request.user, col, write=True)
    if not can_write and not _user_can_access_collection(request.user, col, write=False):
        return HttpResponseForbidden()
    entry = get_object_or_404(Entry, pk=entry_id, collection=col)
    if not can_write and entry.visibility != "internal":
        return HttpResponseForbidden()
    return _render_entry_pdf(
        "list_kit/protocol_pdf.html",
        {"collection": col, "entry": entry, "data": entry.custom_data_json or {}},
        f"protokoll-{entry.id}.pdf",
    )


@login_required
def entry_press_pdf_view(request, pk, entry_id):
    import html as _html
    import re as _re
    from urllib.parse import urljoin
    from django.apps import apps
    from django.conf import settings as django_settings
    from django.utils.html import escape, linebreaks, strip_tags

    col = get_object_or_404(Collection, pk=pk)
    can_write = _user_can_access_collection(request.user, col, write=True)
    if not can_write and not _user_can_access_collection(request.user, col, write=False):
        return HttpResponseForbidden()
    entry = get_object_or_404(Entry, pk=entry_id, collection=col)
    if not can_write and (entry.visibility != "public" or not entry.is_currently_published()):
        return HttpResponseForbidden()

    try:
        from design_studio.branding import get_branding_context
        branding = dict(get_branding_context("pdf") or {})
    except Exception:
        branding = {}

    org_name = (branding.get("org_name") or getattr(django_settings, "DESIGN_STUDIO_APP_NAME", "Organisation")).strip()
    contact_email = (branding.get("email") or "").strip()
    contact_phone = (branding.get("phone") or "").strip()
    org_address = (branding.get("address") or "").strip()
    org_website = (branding.get("website") or "").strip()
    primary_color = (branding.get("primary_color") or "#0d6efd").strip()
    logo_url = (branding.get("logo_url") or "").strip()
    about_short = (branding.get("about_short") or "").strip()
    press_contact = (branding.get("press_contact") or "").strip()

    if apps.is_installed("site_kit"):
        try:
            from site_kit.models import SiteConfig
            cfg = SiteConfig.get_solo()
            org_name = org_name or cfg.site_name or "Organisation"
            contact_email = contact_email or cfg.contact_email or ""
            logo_url = logo_url or cfg.resolved_logo_url or ""
        except Exception:
            pass

    if not press_contact:
        parts = [org_name]
        if contact_phone:
            parts.append(f"Tel: {contact_phone}")
        if contact_email:
            parts.append(contact_email)
        if org_website:
            parts.append(org_website)
        press_contact = " · ".join(p for p in parts if p)

    # Extract default city from address (e.g. "71554 Weissach im Tal")
    default_city = ""
    if org_address:
        m_city = _re.search(r"\b\d{5}\s+([A-Za-zÄÖÜäöüß\-\s]{2,40})", org_address)
        if m_city:
            default_city = m_city.group(1).strip().split("\n")[0].strip(" ,")

    city = (request.GET.get("city") if "city" in request.GET else default_city).strip()[:80]
    embargo = (request.GET.get("embargo") if "embargo" in request.GET else "Zur sofortigen Veröffentlichung").strip()[:120]
    default_caption = ""
    if getattr(entry, "media_asset_id", None) and getattr(entry, "media_asset", None):
        default_caption = (entry.media_asset.alt_text or "").strip()
    default_caption = default_caption or entry.title
    caption = (request.GET.get("caption") if "caption" in request.GET else default_caption).strip()[:200]
    default_credit = f"Foto: {org_name} · Abdruck honorarfrei bei Nennung der Quelle"
    credit = (request.GET.get("credit") if "credit" in request.GET else default_credit).strip()[:220]
    contact_override = (request.GET.get("contact") if "contact" in request.GET else press_contact).strip()[:300]
    show_photo = request.GET.get("show_photo", "1") != "0"
    show_about = request.GET.get("show_about", "1") != "0"
    show_qr = request.GET.get("show_qr", "1") != "0"

    raw_notes = (entry.notes or "").strip()
    if raw_notes:
        if "<" in raw_notes and ">" in raw_notes:
            body_html = raw_notes.replace("&nbsp;", " ")
        else:
            body_html = linebreaks(escape(raw_notes))
        plain_body = _re.sub(r"<br\s*/?>|</(?:p|div|li|h[1-6])>", "\n", raw_notes, flags=_re.I)
        plain_body = _html.unescape(strip_tags(plain_body)).replace("\xa0", " ")
        plain_body = _re.sub(r"[ \t]+", " ", plain_body)
        plain_body = _re.sub(r"\n{3,}", "\n\n", plain_body).strip()
    else:
        body_html = ""
        plain_body = ""

    cdata = entry.custom_data_json if isinstance(entry.custom_data_json, dict) else {}
    kicker = (cdata.get("kategorie") or cdata.get("category") or cdata.get("rubrik") or col.title or "").strip()
    lead = (cdata.get("teaser") or cdata.get("untertitel") or cdata.get("subtitle") or "").strip()

    base_url = request.build_absolute_uri("/")
    photo_url = (entry.resolved_primary_image_url or "").strip()
    photo_abs_url = urljoin(base_url, photo_url.lstrip("/")) if photo_url and not photo_url.startswith(("http://", "https://")) else photo_url

    online_url = ""
    if apps.is_installed("site_kit") and entry.visibility == "public":
        try:
            slug = getattr(entry, "slug", "") or str(entry.id)
            online_url = request.build_absolute_uri(reverse("site_kit:news_detail", args=[slug]))
            if photo_url:
                photo_abs_url = request.build_absolute_uri(reverse("site_kit:news_photo_download", args=[slug]))
        except Exception:
            online_url = ""

    press_date = entry.publish_at or entry.created_at
    press_date_str = press_date.strftime("%d.%m.%Y") if press_date else ""
    dateline = f"{city}, {press_date_str}" if city and press_date_str else (press_date_str or city)

    # Plain-text version for 1-click copy to newspaper editors
    pt_lines = [f"PRESSEMITTEILUNG – {org_name}", embargo]
    if dateline:
        pt_lines.append(dateline)
    pt_lines.append("")
    if kicker:
        pt_lines.append(kicker.upper())
    pt_lines.append(entry.title)
    if lead:
        pt_lines.append("")
        pt_lines.append(lead)
    if plain_body:
        pt_lines.append("")
        pt_lines.append(plain_body)
    if photo_abs_url and show_photo:
        pt_lines.append("")
        pt_lines.append(f"Pressefoto: {photo_abs_url}")
        if caption:
            pt_lines.append(f"Bildunterschrift: {caption}")
        if credit:
            pt_lines.append(credit)
    if about_short and show_about:
        pt_lines.append("")
        pt_lines.append(f"Über {org_name}:")
        pt_lines.append(about_short)
    pt_lines.append("")
    pt_lines.append(f"Pressekontakt: {contact_override}")
    if online_url:
        pt_lines.append(f"Online-Meldung: {online_url}")
    plain_text_release = "\n".join(pt_lines)

    ctx = {
        "collection": col,
        "entry": entry,
        "org_name": org_name,
        "contact_email": contact_email,
        "contact_phone": contact_phone,
        "org_address": org_address,
        "org_website": org_website,
        "primary_color": primary_color,
        "logo_url": logo_url,
        "about_short": about_short,
        "press_contact": contact_override,
        "city": city,
        "embargo": embargo,
        "dateline": dateline,
        "press_date": press_date,
        "kicker": kicker,
        "lead": lead,
        "body_html": body_html,
        "photo_url": photo_url,
        "photo_abs_url": photo_abs_url,
        "caption": caption,
        "credit": credit,
        "online_url": online_url,
        "show_photo": show_photo,
        "show_about": show_about,
        "show_qr": show_qr,
        "plain_text_release": plain_text_release,
        "back_url": reverse("list_kit:collection_detail", args=[col.pk]),
    }

    want_pdf = (request.GET.get("format") or "").lower() == "pdf" or (request.GET.get("download") or "").lower() in ("1", "true", "yes")
    if want_pdf:
        return _render_entry_pdf(
            "list_kit/press_pdf.html",
            ctx,
            f"pressemitteilung-{entry.id}.pdf",
            request=request,
        )
    return render(request, "list_kit/press_preview.html", ctx)


# ---------------------------------------------------------------------------
# Meine Werke – persönliche Kunstwerk-Galerie für eingeloggte Mitglieder
# ---------------------------------------------------------------------------

_ARTWORK_ALLOWED_TYPES = {
    "image/jpeg", "image/png", "image/webp", "image/gif",
    "image/heic", "image/heif", "image/avif", "image/bmp", "image/tiff",
}
_ARTWORK_ALLOWED_EXTS = {
    ".jpg", ".jpeg", ".mpo", ".png", ".webp", ".gif",
    ".heic", ".heif", ".hif", ".avif", ".bmp", ".tif", ".tiff",
}
_ARTWORK_MAX_BYTES = 20 * 1024 * 1024  # 20 MB


def _is_allowed_image_file(f) -> bool:
    import os
    ctype = (getattr(f, "content_type", "") or "").lower().split(";")[0].strip()
    if ctype in _ARTWORK_ALLOWED_TYPES:
        return True
    ext = os.path.splitext(getattr(f, "name", "") or "")[1].lower()
    return ext in _ARTWORK_ALLOWED_EXTS


def _get_or_create_meine_werke_collection(user):
    """Return (collection, created) for the user's personal artwork collection."""
    seed_default_templates()
    try:
        tpl = ListTemplate.objects.get(slug="meine-werke-tpl")
    except ListTemplate.DoesNotExist:
        from .services import seed_default_templates as _seed
        _seed()
        tpl = ListTemplate.objects.get(slug="meine-werke-tpl")

    slug = f"meine-werke-{user.id}"
    col, created = Collection.objects.get_or_create(
        slug=slug,
        defaults={
            "title": f"Meine Werke – {user.get_full_name() or user.username}",
            "template": tpl,
            "owner": user,
            "responsible_user": user,
            "is_public": False,  # Collection selbst bleibt intern; Sichtbarkeit per Entry.visibility
        },
    )
    return col, created


@login_required
def meine_werke_view(request):
    col, _ = _get_or_create_meine_werke_collection(request.user)
    template = col.template
    vis_filter = request.GET.get("vis", "")
    errors = []

    if request.method == "POST":
        action = request.POST.get("action", "add")

        if action == "delete":
            entry_id = request.POST.get("entry_id")
            entry = get_object_or_404(Entry, pk=entry_id, collection=col)
            entry.delete()
            messages.success(request, "Werk gelöscht.")
            return redirect(request.path)

        if action in ("add", "edit"):
            entry_id = request.POST.get("entry_id")
            entry = None
            if entry_id:
                entry = get_object_or_404(Entry, pk=entry_id, collection=col)

            title = (request.POST.get("title") or "").strip()
            if not title:
                errors.append("Titel ist erforderlich.")
            notes = sanitize_rich_html(request.POST.get("notes", ""))
            subtitle = (request.POST.get("subtitle") or "").strip()[:280]
            visibility = request.POST.get("visibility", "internal")
            if visibility not in {"public", "internal", "draft"}:
                visibility = "internal"

            # Cover image
            cover_file = request.FILES.get("cover_image")
            if cover_file:
                if not _is_allowed_image_file(cover_file):
                    errors.append(f"Titelbild: Nicht unterstütztes Bildformat ({cover_file.name}).")
                    cover_file = None
                elif cover_file.size > _ARTWORK_MAX_BYTES:
                    errors.append("Titelbild zu groß (max. 20 MB).")
                    cover_file = None

            # Additional images
            images_ok = []
            for img_file in request.FILES.getlist("images"):
                if not _is_allowed_image_file(img_file):
                    errors.append(f"Bild „{img_file.name}“: Nicht unterstütztes Bildformat.")
                    continue
                if img_file.size > _ARTWORK_MAX_BYTES:
                    errors.append(f"Bild „{img_file.name}“ zu groß (max. 20 MB).")
                    continue
                images_ok.append(img_file)

            if not errors:
                if entry is None:
                    entry = Entry(collection=col, created_by=request.user)
                entry.title = title
                entry.subtitle = subtitle
                entry.notes = notes
                entry.visibility = visibility
                allow_editorial = (request.POST.get("allow_editorial_use") or "").strip().lower() in ("1", "on", "true", "yes")
                cdata = dict(entry.custom_data_json or {})
                cdata["allow_editorial_use"] = allow_editorial
                entry.custom_data_json = cdata
                mw_scope = "editorial" if allow_editorial else "private"
                if "cover_media_asset_id" in request.POST:
                    raw_maid = (request.POST.get("cover_media_asset_id") or "").strip()
                    if raw_maid:
                        try:
                            from design_studio.models import MediaAsset
                            entry.cover_media_asset = MediaAsset.objects.filter(pk=raw_maid).first()
                        except Exception:
                            pass
                    else:
                        entry.cover_media_asset = None
                if cover_file:
                    try:
                        from design_studio.media_pipeline import process_and_store_media
                        entry.cover_media_asset = process_and_store_media(
                            cover_file,
                            category="gallery",
                            orientation="landscape",
                            title=entry.title,
                            alt_text=entry.title,
                            user=request.user,
                            scope=mw_scope,
                        )
                    except Exception:
                        entry.cover_image = cover_file
                entry.save()
                if entry.visibility == "public" and col.owner_id == request.user.id:
                    try:
                        from django.apps import apps as _apps
                        if _apps.is_installed("auth_kit"):
                            from auth_kit.models import UserProfile
                            prof, _ = UserProfile.objects.get_or_create(user=request.user)
                            if not prof.privacy_public_artworks:
                                prof.privacy_public_artworks = True
                                prof.save(update_fields=["privacy_public_artworks"])
                    except Exception:
                        pass
                for img_file in images_ok:
                    ma = None
                    try:
                        from design_studio.media_pipeline import process_and_store_media
                        ma = process_and_store_media(
                            img_file,
                            category="gallery",
                            orientation="landscape",
                            title=entry.title,
                            alt_text=entry.title,
                            user=request.user,
                            scope=mw_scope,
                        )
                    except Exception:
                        ma = None
                    if ma:
                        EntryImage.objects.create(entry=entry, media_asset=ma, caption="")
                    else:
                        EntryImage.objects.create(entry=entry, image=img_file, caption="")
                _sync_artwork_media_scope(entry, allow_editorial, col.owner or request.user)
                messages.success(request, "Werk gespeichert.")
                return redirect(request.path)

    if vis_filter == "club":
        qs = (
            Entry.objects.filter(
                collection__template__slug="meine-werke-tpl",
                visibility__in=["public", "internal"],
            )
            .select_related("collection__owner", "cover_media_asset")
            .prefetch_related("images")
            .order_by("-created_at")
        )
    else:
        qs = col.entries.select_related("cover_media_asset").prefetch_related("images").order_by("position", "-created_at")
        if vis_filter in {"public", "internal", "draft"}:
            qs = qs.filter(visibility=vis_filter)

    from .services import get_portfolio_labels

    visibility_choices = Entry.VISIBILITY_CHOICES
    return render(request, "list_kit/meine_werke.html", {
        "collection": col,
        "template": template,
        "entries": list(qs),
        "vis_filter": vis_filter,
        "visibility_choices": visibility_choices,
        "errors": errors,
        "portfolio_labels": get_portfolio_labels(),
    })
