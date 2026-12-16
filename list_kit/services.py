import html
import re

from django.db.models import Q
from django.utils import timezone

from .models import Entry, ListTemplate


def get_portfolio_labels() -> dict:
    """Return UI labels for member portfolios ('meine-werke-tpl') from domain_kit GlossaryTerm or neutral defaults."""
    defaults = {
        "title": "Mein Schaufenster",
        "subtitle": "Deine persönliche Beitrags-Galerie",
        "item_singular": "Beitrag",
        "item_plural": "Beiträge",
        "creator_singular": "Mitglied",
        "creator_plural": "Mitglieder",
        "gallery_title": "Interne Galerie",
        "badge": "Mitglieder-Beitrag",
        "filter_label": "Mitglieder-Beiträge",
        "hint": "Jeder Eintrag = ein Beitrag (z. B. Hauptbild + optionale Detailfotos).",
        "empty": "Noch keine Einträge vorhanden.",
    }
    try:
        from domain_kit.services import get_glossary_map
        gmap = get_glossary_map()
        if gmap:
            if "portfolio_title" in gmap:
                defaults["title"] = gmap["portfolio_title"]["label"]
            if "portfolio_item" in gmap:
                it = gmap["portfolio_item"]
                defaults["item_singular"] = it["label"]
                defaults["item_plural"] = it["plural_label"] or it["label"]
                defaults["badge"] = it["label"]
                defaults["filter_label"] = it["plural_label"] or it["label"]
                if it.get("description"):
                    defaults["hint"] = it["description"]
            if "portfolio_creator" in gmap:
                cr = gmap["portfolio_creator"]
                defaults["creator_singular"] = cr["label"]
                defaults["creator_plural"] = cr["plural_label"] or cr["label"]
            if "portfolio_gallery" in gmap:
                defaults["gallery_title"] = gmap["portfolio_gallery"]["label"]
            defaults["subtitle"] = f"Deine persönliche {defaults['item_singular']}-Galerie"
            defaults["empty"] = f"Noch keine {defaults['item_plural']} vorhanden."
    except Exception:
        pass
    return defaults


FIELD_DEFS = [
    {"key": "use_notes", "label": "Notizen / Text", "icon": "bi-card-text", "desc": "Freitext oder Beschreibung", "default_zone": "body"},
    {"key": "use_subtitle", "label": "Teaser / Untertitel", "icon": "bi-text-paragraph", "desc": "Kurzer Untertitel oder Vorschau-Teaser (z. B. für News-Karten)", "default_zone": "body"},
    {"key": "use_rich_notes", "label": "WYSIWYG-Text (Notizen)", "icon": "bi-textarea-t", "desc": "Formatierter Text-Editor (Fett, Listen, Links) für Notizen", "default_zone": "body"},
    {"key": "use_status", "label": "Status-Auswahl", "icon": "bi-tag", "desc": "Eigene Statuswerte (Offen, Erledigt...)", "default_zone": "header"},
    {"key": "use_start_date", "label": "Startdatum", "icon": "bi-calendar-event", "desc": "Beginn / Startzeitpunkt", "default_zone": "body"},
    {"key": "use_end_date", "label": "Enddatum / Frist", "icon": "bi-flag", "desc": "Fälligkeits- oder Enddatum", "default_zone": "body"},
    {"key": "use_reminder", "label": "Erinnerung", "icon": "bi-alarm", "desc": "Erinnerungs-Zeitpunkt", "default_zone": "body"},
    {"key": "use_amount", "label": "Menge & Einheit", "icon": "bi-123", "desc": "Zählwert mit optionaler Einheit", "default_zone": "footer"},
    {"key": "use_price", "label": "Preis / Betrag", "icon": "bi-currency-euro", "desc": "Geldbetrag in €", "default_zone": "footer"},
    {"key": "use_rating", "label": "Bewertung (1–5)", "icon": "bi-star", "desc": "Sterne-Bewertung", "default_zone": "footer"},
    {"key": "use_url", "label": "Link / Seitenverweis", "icon": "bi-link-45deg", "desc": "Verweis auf eigene Seite oder externen Link (öffnet extern im neuen Tab)", "default_zone": "footer"},
    {"key": "use_cover_image", "label": "Titelbild / Einzelbild", "icon": "bi-image", "desc": "Positionierbares Hauptbild (links/rechts/oben/unten) unabhängig von der Galerie", "default_zone": "body"},
    {"key": "use_image", "label": "Fotos / Bildanhang", "icon": "bi-images", "desc": "Bild-URL oder Mehrfach-Foto-Upload", "default_zone": "body"},
    {"key": "use_image_checklist", "label": "Fotos einzeln abhakbar", "icon": "bi-check2-square", "desc": "Hochgeladene Fotos mit Textzeile abhaken", "default_zone": "body"},
    {"key": "use_location", "label": "Ort / Raum", "icon": "bi-geo-alt", "desc": "Ortsangabe", "default_zone": "body"},
    {"key": "use_category", "label": "Kategorie (Stammdaten)", "icon": "bi-folder2-open", "desc": "Vorgefilterte Kategorie aus domain_kit", "default_zone": "header"},
    {"key": "use_master_status", "label": "Status (Stammdaten)", "icon": "bi-bookmark-check", "desc": "Zentraler Status aus domain_kit", "default_zone": "header"},
    {"key": "use_person", "label": "Person / Kontakt", "icon": "bi-person-badge", "desc": "Verknüpfung zu Person aus domain_kit", "default_zone": "body"},
    {"key": "use_document", "label": "Dokumente / Downloads", "icon": "bi-file-earmark-arrow-down", "desc": "Datei-Upload oder öffentliches Dokument zum Download", "default_zone": "footer"},
    {"key": "use_position", "label": "Position (Drag & Drop)", "icon": "bi-grip-vertical", "desc": "Einträge per Ziehen und Ablegen frei sortieren", "default_zone": "hidden"},
]


def seed_default_templates(db_alias: str = "default") -> list[ListTemplate]:
    defaults = [
        {
            "slug": "aufgabenliste",
            "name": "Aufgabenliste",
            "icon": "bi-check2-square",
            "content_type": "list",
            "description": "Klassische Aufgaben- und To-Do-Liste mit Fristen.",
            "use_notes": True,
            "use_status": True,
            "use_end_date": True,
            "is_system": True,
        },
        {
            "slug": "news-aktuelles",
            "name": "News & Aktuelles",
            "icon": "bi-newspaper",
            "content_type": "news",
            "description": "Redaktionelle Beiträge und Meldungen für interne & öffentliche Bereiche.",
            "use_notes": True,
            "use_subtitle": True,
            "use_status": True,
            "use_cover_image": True,
            "use_image": True,
            "use_url": True,
            "use_document": True,
            "custom_fields_json": [
                {"key": "kategorie", "label": "Kategorie", "type": "text", "options": "", "zone": "header", "show_on_card": True},
            ],
            "is_system": True,
        },
        {
            "slug": "faq",
            "name": "FAQ",
            "icon": "bi-question-circle",
            "content_type": "faq",
            "description": "Häufig gestellte Fragen mit Antworten.",
            "use_notes": True,
            "use_position": True,
            "use_status": False,
            "custom_fields_json": [
                {"key": "kategorie", "label": "Bereich", "type": "text", "options": "", "zone": "header", "show_on_card": True},
            ],
            "is_system": True,
        },
        {
            "slug": "kontakt-anfragen",
            "name": "Kontakt & Anfragen",
            "icon": "bi-inbox",
            "content_type": "form_inbox",
            "inbox_logic": "inquiry",
            "description": "Öffentliches Kontakt- oder Antragsformular mit Benachrichtigung.",
            "use_notes": True,
            "use_status": True,
            "allowed_statuses_json": [
                {"key": "open", "label": "Offen", "completes": False},
                {"key": "confirmed", "label": "Bestätigt", "completes": False},
                {"key": "cancelled", "label": "Abgesagt", "completes": False},
            ],
            "custom_fields_json": [
                {"key": "absender_name", "label": "Name", "type": "text", "options": "", "zone": "header", "show_on_card": True},
                {"key": "absender_email", "label": "E-Mail", "type": "text", "options": "", "zone": "body", "show_on_card": True},
            ],
            "is_system": True,
        },
        {
            "slug": "kurs-anmeldung",
            "name": "Kurs- & Veranstaltungsanmeldung",
            "icon": "bi-calendar-check",
            "content_type": "form_inbox",
            "inbox_logic": "course_registration",
            "description": "Online-Anmeldung für Kurse & Veranstaltungen mit Bestätigung durch Verantwortliche.",
            "use_notes": True,
            "use_status": True,
            "use_amount": True,
            "allowed_statuses_json": [
                {"key": "open", "label": "Offen", "completes": False},
                {"key": "confirmed", "label": "Bestätigt", "completes": False},
                {"key": "attended", "label": "Teilgenommen", "completes": False},
                {"key": "cancelled", "label": "Abgesagt", "completes": False},
            ],
            "custom_fields_json": [
                {"key": "absender_name", "label": "Name", "type": "text", "options": "", "zone": "header", "show_on_card": True},
                {"key": "absender_email", "label": "E-Mail", "type": "email", "options": "", "zone": "body", "show_on_card": True},
                {"key": "telefon", "label": "Telefon", "type": "text", "options": "", "zone": "body", "show_on_card": False},
                {"key": "tarif", "label": "Teilnehmertyp", "type": "select", "options": "Mitglied, Nichtmitglied / Gast, Ermäßigt", "zone": "body", "show_on_card": True},
                {"key": "kurs_termin", "label": "Kurs / Veranstaltung", "type": "text", "options": "", "zone": "header", "show_on_card": True},
            ],
            "is_system": True,
        },
        {
            "slug": "mitgliedsantrag",
            "name": "Mitgliedsantrag",
            "icon": "bi-person-plus",
            "content_type": "form_inbox",
            "inbox_logic": "membership_application",
            "description": "Öffentlicher Aufnahmeantrag für neue Mitglieder mit Bestätigung.",
            "use_notes": True,
            "use_status": True,
            "allowed_statuses_json": [
                {"key": "open", "label": "Offen", "completes": False},
                {"key": "confirmed", "label": "Bestätigt", "completes": False},
                {"key": "cancelled", "label": "Abgesagt", "completes": False},
            ],
            "custom_fields_json": [
                {"key": "vorname", "label": "Vorname", "type": "text", "options": "", "zone": "header", "show_on_card": True},
                {"key": "nachname", "label": "Nachname", "type": "text", "options": "", "zone": "header", "show_on_card": True},
                {"key": "absender_email", "label": "E-Mail", "type": "email", "options": "", "zone": "body", "show_on_card": True},
                {"key": "telefon", "label": "Telefon", "type": "text", "options": "", "zone": "body", "show_on_card": False},
                {"key": "strasse", "label": "Straße & Hausnummer", "type": "text", "options": "", "zone": "body", "show_on_card": False},
                {"key": "plz_ort", "label": "PLZ / Ort", "type": "text", "options": "", "zone": "body", "show_on_card": False},
                {"key": "portal_zugang", "label": "Portal-Zugang gewünscht?", "type": "select", "options": "Ja, Nein", "zone": "body", "show_on_card": True},
            ],
            "is_system": True,
        },
        {
            "slug": "kuendigung",
            "name": "Kündigung / Abmeldung",
            "icon": "bi-person-dash",
            "content_type": "form_inbox",
            "inbox_logic": "cancellation",
            "description": "Kündigung der Mitgliedschaft oder Abmeldung mit Bestätigung.",
            "use_notes": True,
            "use_status": True,
            "use_end_date": True,
            "allowed_statuses_json": [
                {"key": "open", "label": "Offen", "completes": False},
                {"key": "confirmed", "label": "Bestätigt", "completes": False},
                {"key": "cancelled", "label": "Abgesagt", "completes": False},
            ],
            "custom_fields_json": [
                {"key": "absender_name", "label": "Name", "type": "text", "options": "", "zone": "header", "show_on_card": True},
                {"key": "absender_email", "label": "E-Mail", "type": "email", "options": "", "zone": "body", "show_on_card": True},
                {"key": "wunschdatum", "label": "Kündigung zum", "type": "date", "options": "", "zone": "body", "show_on_card": True},
            ],
            "is_system": True,
        },
        {
            "slug": "newsletter-abo",
            "name": "Newsletter-Abo",
            "icon": "bi-envelope-check",
            "content_type": "form_inbox",
            "inbox_logic": "newsletter",
            "description": "Anmeldung zum Newsletter mit Bestätigung & Export.",
            "use_notes": False,
            "use_status": True,
            "allowed_statuses_json": [
                {"key": "open", "label": "Offen", "completes": False},
                {"key": "confirmed", "label": "Bestätigt", "completes": False},
                {"key": "cancelled", "label": "Abgesagt", "completes": False},
            ],
            "custom_fields_json": [
                {"key": "absender_name", "label": "Name (optional)", "type": "text", "options": "", "zone": "header", "show_on_card": True},
                {"key": "absender_email", "label": "E-Mail-Adresse", "type": "email", "options": "", "zone": "header", "show_on_card": True},
                {"key": "themen", "label": "Interessen / Themen", "type": "text", "options": "", "zone": "body", "show_on_card": False},
            ],
            "is_system": True,
        },
        {
            "slug": "fotoalbum",
            "name": "Fotoalbum / Impressionen",
            "icon": "bi-images",
            "content_type": "gallery",
            "description": "Bildergalerie & Impressionen für Veranstaltungen und die Webseite.",
            "use_notes": True,
            "use_image": True,
            "use_start_date": True,
            "ui_style_json": {"layout_mode": "cards", "card_width": "1/3", "density": "normal"},
            "is_system": True,
        },
        {
            "slug": "meine-werke-tpl",
            "name": "Meine Werke (Kunstwerk-Galerie)",
            "icon": "bi-palette",
            "content_type": "list",
            "description": "Persönliche Kunstwerk-Galerie für Mitglieder. Jeder Eintrag = ein Werk mit Bild und Beschreibung.",
            "use_notes": False,
            "use_rich_notes": True,
            "use_cover_image": True,
            "use_image": True,
            "use_subtitle": True,
            "use_status": False,
            "use_position": True,
            "ui_style_json": {"layout_mode": "cards", "card_width": "1/3", "density": "normal"},
            "is_system": True,
        },
        {
            "slug": "foto-galerie-tpl",
            "name": "Öffentliche Bildergalerie",
            "icon": "bi-images",
            "content_type": "gallery",
            "description": "Öffentliche Galerie-Collection für Bilder, die auf der Website eingebettet werden können.",
            "use_notes": True,
            "use_cover_image": True,
            "use_image": True,
            "use_subtitle": True,
            "use_status": False,
            "use_position": True,
            "ui_style_json": {"layout_mode": "cards", "card_width": "1/3", "density": "normal"},
            "is_system": True,
        },
        {
            "slug": "protokoll",
            "name": "Sitzungsprotokoll & Beschlüsse",
            "icon": "bi-journal-check",
            "content_type": "list",
            "is_internal_only": True,
            "description": "Vorstands- & Mitgliederversammlungs-Protokolle inkl. Beschlüsse & PDF-Export.",
            "use_notes": True,
            "use_start_date": True,
            "use_location": True,
            "custom_fields_json": [
                {"key": "sitzungsart", "label": "Sitzungsart", "type": "select", "options": "Vorstandssitzung, Mitgliederversammlung, Beirat", "zone": "header", "show_on_card": True},
                {"key": "anwesende", "label": "Anwesende / Teilnehmer", "type": "text", "options": "", "zone": "header", "show_on_card": True},
                {"key": "beschluss", "label": "Gefasster Beschluss", "type": "text", "options": "", "zone": "body", "show_on_card": True},
                {"key": "abstimmung", "label": "Abstimmung (Ja / Nein / Enth.)", "type": "text", "options": "", "zone": "body", "show_on_card": True},
            ],
            "is_system": True,
        },
    ]
    created_or_existing = []
    for item in defaults:
        slug = item["slug"]
        defaults_dict = {k: v for k, v in item.items() if k != "slug"}
        obj, _ = ListTemplate.objects.using(db_alias).get_or_create(slug=slug, defaults=defaults_dict)
        upd = []
        if item.get("inbox_logic") and getattr(obj, "inbox_logic", "auto") == "auto":
            obj.inbox_logic = item["inbox_logic"]
            upd.append("inbox_logic")
        if item.get("is_internal_only") and not getattr(obj, "is_internal_only", False):
            obj.is_internal_only = True
            upd.append("is_internal_only")
        if upd:
            obj.save(update_fields=upd)
        created_or_existing.append(obj)
    return created_or_existing


def get_inbox_logic_catalog() -> list[dict]:
    """Metadata & suggested fields per form_inbox logic for the Form Builder UI."""
    return [
        {
            "key": "inquiry",
            "label": "Kontakt & Anfrage",
            "icon": "bi-chat-left-text",
            "description": "Bestätigen/Absagen und optional als Kontakt (kein Mitglied) in die Personenliste übernehmen.",
            "badges": ["Bestätigen / Absagen", "Als Kontakt speichern"],
            "suggested_fields": [
                {"key": "absender_name", "label": "Name", "type": "text", "options": "", "zone": "body", "show_on_card": True, "width": "half"},
                {"key": "absender_email", "label": "E-Mail", "type": "email", "options": "", "zone": "body", "show_on_card": True, "width": "half"},
                {"key": "telefon", "label": "Telefon", "type": "text", "options": "", "zone": "body", "show_on_card": False, "width": "half"},
            ],
        },
        {
            "key": "course_registration",
            "label": "Kurs- & Veranstaltungsanmeldung",
            "icon": "bi-calendar-check",
            "description": "Mit Warteliste, Bezahlt, Teilgenommen sowie Personen-Abgleich: bestehende Person verknüpfen oder neu als Gast / Kursteilnehmer anlegen (nie automatisch Mitglied).",
            "badges": ["Warteliste", "Bezahlt", "Teilgenommen", "Verknüpfen / Gast anlegen"],
            "suggested_fields": [
                {"key": "absender_name", "label": "Name", "type": "text", "options": "", "zone": "body", "show_on_card": True, "width": "half"},
                {"key": "absender_email", "label": "E-Mail", "type": "email", "options": "", "zone": "body", "show_on_card": True, "width": "half"},
                {"key": "telefon", "label": "Telefon", "type": "text", "options": "", "zone": "body", "show_on_card": False, "width": "half"},
                {"key": "tarif", "label": "Teilnehmertyp", "type": "select", "options": "Mitglied, Nichtmitglied / Gast, Ermäßigt", "zone": "body", "show_on_card": True, "width": "half"},
                {"key": "kurs_termin", "label": "Kurs / Veranstaltung", "type": "text", "options": "", "zone": "body", "show_on_card": True, "width": "full"},
            ],
        },
        {
            "key": "membership_application",
            "label": "Mitgliedsantrag / Aufnahme",
            "icon": "bi-person-plus-fill",
            "description": "Vollständige Aufnahme-Maske mit Beitragstarif, SEPA-Lastschrift, Familienmitgliedern, Jahresbeitrag und optionalem Portal-Login.",
            "badges": ["Bezahlt", "Aufnahme als Mitglied", "Tarif & SEPA", "Jahresbeitrag"],
            "suggested_fields": [
                {"key": "vorname", "label": "Vorname", "type": "text", "options": "", "zone": "body", "show_on_card": True, "width": "half"},
                {"key": "nachname", "label": "Nachname", "type": "text", "options": "", "zone": "body", "show_on_card": True, "width": "half"},
                {"key": "absender_email", "label": "E-Mail", "type": "email", "options": "", "zone": "body", "show_on_card": True, "width": "half"},
                {"key": "telefon", "label": "Telefon", "type": "text", "options": "", "zone": "body", "show_on_card": False, "width": "half"},
                {"key": "strasse", "label": "Straße & Hausnummer", "type": "text", "options": "", "zone": "body", "show_on_card": False, "width": "half"},
                {"key": "plz_ort", "label": "PLZ / Ort", "type": "text", "options": "", "zone": "body", "show_on_card": False, "width": "half"},
            ],
        },
        {
            "key": "cancellation",
            "label": "Kündigung / Austritt",
            "icon": "bi-person-dash",
            "description": "Sucht die bestehende Person und trägt Austrittsdatum, Status „Ausgetreten“ und optionalen SEPA-Stopp ein (legt keine neue Person an).",
            "badges": ["Bestätigen / Absagen", "Austritt bei bestehender Person eintragen"],
            "suggested_fields": [
                {"key": "absender_name", "label": "Name", "type": "text", "options": "", "zone": "body", "show_on_card": True, "width": "half"},
                {"key": "absender_email", "label": "E-Mail", "type": "email", "options": "", "zone": "body", "show_on_card": True, "width": "half"},
                {"key": "wunschdatum", "label": "Kündigung zum", "type": "date", "options": "", "zone": "body", "show_on_card": True, "width": "half"},
            ],
        },
        {
            "key": "newsletter",
            "label": "Newsletter / Verteiler",
            "icon": "bi-envelope-check",
            "description": "Bestätigen/Absagen und CSV-Export für Verteiler — ohne Personen-Anlage im Mitgliederverzeichnis.",
            "badges": ["Bestätigen / Absagen", "CSV-Export"],
            "suggested_fields": [
                {"key": "absender_name", "label": "Name (optional)", "type": "text", "options": "", "zone": "body", "show_on_card": True, "width": "half"},
                {"key": "absender_email", "label": "E-Mail-Adresse", "type": "email", "options": "", "zone": "body", "show_on_card": True, "width": "half"},
            ],
        },
        {
            "key": "simple_inbox",
            "label": "Nur Eingang (ohne Personen-Logik)",
            "icon": "bi-inbox",
            "description": "Reine Eingangsliste mit Bestätigen/Absagen (z. B. Umfragen, Meldungen, anonyme Hinweise).",
            "badges": ["Bestätigen / Absagen"],
            "suggested_fields": [],
        },
    ]


_ALLOWED_RICH_TAGS = {
    "p", "br", "strong", "b", "em", "i", "u", "s", "ul", "ol", "li",
    "h1", "h2", "h3", "h4", "blockquote", "a", "span", "div", "font",
    "img", "hr", "table", "thead", "tbody", "tr", "th", "td",
}
_VOID_RICH_TAGS = {"br", "hr", "img"}
_STRIP_RICH_VOID_TAGS = {"embed"}
_STRIP_RICH_CONTENT_TAGS = {"script", "style", "iframe", "object", "svg", "form"}
_ALLOWED_RICH_STYLES = {
    "color", "background-color", "text-align", "font-weight", "font-style",
    "text-decoration", "max-width", "width", "height", "border-radius",
}


def _sanitize_rich_style(raw_style: str) -> str:
    safe_parts = []
    for decl in (raw_style or "").split(";"):
        if ":" not in decl:
            continue
        prop, val = decl.split(":", 1)
        prop_l = prop.strip().lower()
        val_s = val.strip()
        if prop_l not in _ALLOWED_RICH_STYLES or not val_s or "\\" in val_s:
            continue
        val_l = val_s.lower()
        if any(bad in val_l for bad in ("url(", "expression(", "javascript:", "@import")):
            continue
        safe_parts.append(f"{prop_l}: {val_s}")
    return "; ".join(safe_parts)


def sanitize_rich_html(raw_html: str) -> str:
    """Allow safe WYSIWYG formatting tags while stripping scripts and event handlers."""
    if not raw_html:
        return ""
    from html.parser import HTMLParser

    class _Parser(HTMLParser):
        def __init__(self):
            super().__init__(convert_charrefs=False)
            self.out = []
            self._skip = 0

        def handle_starttag(self, tag, attrs):
            t = tag.lower()
            if t in _STRIP_RICH_VOID_TAGS:
                return
            if t in _STRIP_RICH_CONTENT_TAGS:
                self._skip += 1
                return
            if self._skip > 0 or t not in _ALLOWED_RICH_TAGS:
                return
            clean = []
            for k, v in attrs:
                kl = (k or "").lower()
                if kl == "class" and v:
                    sc = re.sub(r"[^A-Za-z0-9 _-]", "", v).strip()
                    if sc:
                        clean.append(f'class="{html.escape(sc, quote=True)}"')
                elif kl == "style" and v:
                    ss = _sanitize_rich_style(v)
                    if ss:
                        clean.append(f'style="{html.escape(ss, quote=True)}"')
                elif t == "font" and kl == "color" and v:
                    ss = _sanitize_rich_style(f"color: {v}")
                    if ss:
                        clean.append(f'style="{html.escape(ss, quote=True)}"')
                elif t == "a" and kl == "href" and v:
                    vl = v.strip()
                    if vl.lower().startswith(("http://", "https://", "mailto:", "tel:", "#")) or (vl.startswith("/") and not vl.startswith("//")):
                        clean.append(f'href="{html.escape(vl, quote=True)}"')
                elif t == "a" and kl == "target" and v in ("_blank", "_self"):
                    clean.append(f'target="{v}"')
                elif t == "img" and kl == "src" and v:
                    vl = v.strip()
                    if vl.lower().startswith(("http://", "https://", "data:image/")) or (vl.startswith("/") and not vl.startswith("//")):
                        clean.append(f'src="{html.escape(vl, quote=True)}"')
                elif t == "img" and kl == "alt" and v is not None:
                    clean.append(f'alt="{html.escape(v, quote=True)}"')
            attr_str = (" " + " ".join(clean)) if clean else ""
            self.out.append(f"<{t}{attr_str}>")

        def handle_endtag(self, tag):
            t = tag.lower()
            if t in _STRIP_RICH_CONTENT_TAGS:
                if self._skip > 0:
                    self._skip -= 1
                return
            if self._skip > 0 or t not in _ALLOWED_RICH_TAGS or t in _VOID_RICH_TAGS:
                return
            self.out.append(f"</{t}>")

        def handle_data(self, data):
            if self._skip == 0:
                self.out.append(html.escape(data, quote=False))

        def handle_entityref(self, name):
            if self._skip == 0:
                self.out.append(f"&{name};")

        def handle_charref(self, name):
            if self._skip == 0:
                self.out.append(f"&#{name};")

    p = _Parser()
    p.feed(raw_html)
    p.close()
    return "".join(p.out).strip()


def render_safe_markdown(text: str) -> str:
    """Render minimal, XSS-safe Markdown (headings, bold, italic, links, lists, paragraphs)."""
    if not text:
        return ""
    escaped = html.escape(text, quote=True)

    def _inline(line: str) -> str:
        line = re.sub(
            r"\[([^\]]+)\]\((https?://[^)\s]+)\)",
            r'<a href="\2" target="_blank" rel="noopener noreferrer">\1</a>',
            line,
        )
        line = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", line)
        line = re.sub(r"\*([^*]+)\*", r"<em>\1</em>", line)
        return line

    out = []
    in_list = False
    for raw_line in escaped.splitlines():
        line = raw_line.strip()
        if not line:
            if in_list:
                out.append("</ul>")
                in_list = False
            continue
        if line.startswith("### "):
            if in_list:
                out.append("</ul>")
                in_list = False
            out.append(f'<h5 class="fw-bold mt-3 mb-2">{_inline(line[4:])}</h5>')
        elif line.startswith("## "):
            if in_list:
                out.append("</ul>")
                in_list = False
            out.append(f'<h4 class="fw-bold mt-3 mb-2">{_inline(line[3:])}</h4>')
        elif line.startswith("- ") or line.startswith("* "):
            if not in_list:
                out.append('<ul class="mb-2">')
                in_list = True
            out.append(f"<li>{_inline(line[2:])}</li>")
        else:
            if in_list:
                out.append("</ul>")
                in_list = False
            out.append(f'<p class="mb-2">{_inline(line)}</p>')
    if in_list:
        out.append("</ul>")
    return "\n".join(out)


def get_published_entries(
    content_type: str | None = None,
    collection_slug: str | None = None,
    limit: int | None = None,
    sort_by: str | None = None,
):
    """Return currently published public Entry objects across public collections."""
    now = timezone.now()
    qs = (
        Entry.objects.select_related("collection", "collection__template", "created_by", "cover_media_asset")
        .prefetch_related("images__media_asset")
        .filter(collection__is_public=True, visibility="public")
        .exclude(collection__template__is_internal_only=True)
        .exclude(collection__template__slug="protokoll")
        .filter(Q(publish_at__isnull=True) | Q(publish_at__lte=now))
        .filter(Q(expires_at__isnull=True) | Q(expires_at__gt=now))
    )
    if content_type:
        qs = qs.filter(collection__template__content_type=content_type)
    if collection_slug:
        qs = qs.filter(collection__slug=collection_slug)
    sort_map = {
        "position": ("-is_pinned", "position", "-created_at"),
        "title": ("-is_pinned", "title", "-created_at"),
        "created_desc": ("-is_pinned", "-created_at"),
        "created_asc": ("-is_pinned", "created_at"),
    }
    order_fields = sort_map.get(str(sort_by or "").strip(), ("-is_pinned", "-publish_at", "-created_at"))
    qs = qs.order_by(*order_fields)
    if limit is not None:
        return list(qs[:limit])
    return list(qs)


def get_archived_entries(content_type: str | None = "news", year: int | None = None, limit: int | None = None):
    """Return expired/archived public Entry objects across public collections."""
    now = timezone.now()
    qs = (
        Entry.objects.select_related("collection", "collection__template", "created_by", "cover_media_asset")
        .prefetch_related("images__media_asset")
        .filter(collection__is_public=True, visibility="public", expires_at__isnull=False, expires_at__lte=now)
        .exclude(collection__template__is_internal_only=True)
        .exclude(collection__template__slug="protokoll")
    )
    if content_type:
        qs = qs.filter(collection__template__content_type=content_type)
    if year:
        qs = qs.filter(Q(publish_at__year=year) | Q(publish_at__isnull=True, created_at__year=year))
    qs = qs.order_by("-publish_at", "-created_at")
    if limit is not None:
        return list(qs[:limit])
    return list(qs)


def get_site_page_choices() -> list[dict]:
    """Return internal website routes & published PublicPage items from site_kit if installed."""
    pages: list[dict] = []
    try:
        from django.apps import apps
        if not apps.is_installed("site_kit"):
            return pages
        from site_kit.models import PublicPage
        for p in PublicPage.objects.filter(is_published=True).order_by("-is_home", "menu_order", "title"):
            url = "/" if p.is_home else f"/seite/{p.slug}/"
            pages.append({"url": url, "label": p.title})
        for std_url, std_label in (("/news/", "News (Übersicht)"), ("/termine/", "Termine (Übersicht)"), ("/programm/", "Jahresprogramm")):
            if not any(x["url"] == std_url for x in pages):
                pages.append({"url": std_url, "label": std_label})
        if apps.is_installed("domain_kit"):
            from domain_kit.models import Document
            for doc in Document.objects.filter(is_public=True).order_by("title")[:100]:
                pages.append({"url": f"/dokument/{doc.id}/ansehen/", "label": f"Dokument (Vorschau): {doc.title}"})
    except Exception:
        return pages
    return pages


def get_domain_masterdata_choices(content_type: str = "list", public_only: bool = False) -> dict:
    """Safely load master data choices from domain_kit when installed."""
    res = {"categories": [], "statuses": [], "persons": [], "documents": []}
    try:
        from django.apps import apps
        if not apps.is_installed("domain_kit"):
            return res
        from domain_kit.models import Category, Document, Person, Status
    except Exception:
        return res

    purpose_map = {
        "news": ["news", "general", "all", ""],
        "inventory": ["inventory", "asset", "general", "all", ""],
        "contact": ["person", "contact", "general", "all", ""],
        "photo_gallery": ["gallery", "media", "news", "general", "all", ""],
    }
    allowed_purposes = purpose_map.get(content_type, [content_type, "general", "all", ""])
    try:
        cat_qs = Category.objects.all()
        if hasattr(Category, "is_active"):
            cat_qs = cat_qs.filter(is_active=True)
        filtered_cats = list(cat_qs.filter(purpose__in=allowed_purposes).order_by("name"))
        if not filtered_cats:
            filtered_cats = list(cat_qs.order_by("name"))
        res["categories"] = [{"id": c.id, "name": c.name} for c in filtered_cats]
    except Exception:
        pass

    try:
        st_qs = Status.objects.all()
        if hasattr(Status, "is_active"):
            st_qs = st_qs.filter(is_active=True)
        res["statuses"] = [{"id": s.id, "name": s.name} for s in st_qs.order_by("name")]
    except Exception:
        pass

    try:
        p_qs = Person.objects.all()
        if hasattr(Person, "is_active"):
            p_qs = p_qs.filter(is_active=True)
        res["persons"] = [
            {
                "id": p.id,
                "name": f"{p.full_name} (öffentlich)" if (public_only and getattr(p, "is_public", False)) else p.full_name,
            }
            for p in p_qs.order_by("last_name", "first_name")[:200]
        ]
    except Exception:
        pass

    try:
        d_qs = Document.objects.exclude(file="").exclude(file__isnull=True)
        if public_only:
            d_qs = d_qs.filter(is_public=True)
        docs_raw = list(d_qs.order_by("-created_at")[:150])
        if content_type == "news":
            docs_raw.sort(key=lambda d: (0 if getattr(d, "topic", "") == "news" else 1))
        topic_labels = dict(getattr(Document, "TOPIC_CHOICES", []))
        res["documents"] = [
            {
                "id": d.id,
                "title": d.title,
                "topic": getattr(d, "topic", "general") or "general",
                "topic_label": topic_labels.get(getattr(d, "topic", "general"), ""),
                "is_public": bool(getattr(d, "is_public", False)),
            }
            for d in docs_raw
        ]
    except Exception:
        pass

    return res


def get_linked_domain_document(doc_id, require_public: bool = False) -> dict | None:
    """Resolve a linked domain_kit.Document into a safe download dict."""
    if not doc_id:
        return None
    try:
        from django.apps import apps
        if not apps.is_installed("domain_kit"):
            return None
        from domain_kit.models import Document
        qs = Document.objects.filter(pk=int(doc_id))
        if require_public:
            qs = qs.filter(is_public=True)
        doc = qs.first()
        if not doc or not doc.file:
            return None
        return {"id": doc.id, "title": doc.title, "url": doc.file.url, "is_public": bool(doc.is_public)}
    except Exception:
        return None


def get_gallery_photos(collection_slug: str | None = None, limit: int = 60) -> list[dict]:
    """Return public EntryImage items from public collections for site_kit photo galleries."""
    from .models import EntryImage

    qs = (
        EntryImage.objects.select_related("entry", "entry__collection", "media_asset")
        .filter(entry__collection__is_public=True, entry__visibility="public")
        .order_by("-entry__is_pinned", "-entry__created_at", "id")
    )
    if collection_slug:
        qs = qs.filter(entry__collection__slug=collection_slug)
    photos = []
    for img in qs[:limit]:
        url = img.resolved_url
        if not url:
            continue
        photos.append({
            "id": img.id,
            "url": url,
            "caption": img.caption or img.entry.title,
            "entry_title": img.entry.title,
            "notes": (img.entry.notes or "").strip(),
            "has_custom_caption": bool((img.caption or "").strip()),
        })
    return photos


def get_public_gallery_collections() -> list:
    """Return public non-form Collections for gallery_link selection."""
    from .models import Collection

    return list(
        Collection.objects.filter(is_public=True)
        .exclude(template__content_type="form_inbox")
        .exclude(template__is_internal_only=True)
        .exclude(template__slug="protokoll")
        .order_by("title")
    )


def get_or_create_recap_collection(user):
    """Return (collection, created) for the default course/event recap gallery collection."""
    from .models import Collection

    seed_default_templates()
    tpl = ListTemplate.objects.filter(slug="fotoalbum").first() or ListTemplate.objects.filter(content_type="gallery").first()
    if tpl is None:
        tpl = ListTemplate.objects.create(
            slug="fotoalbum",
            name="Fotoalbum / Impressionen",
            icon="bi-images",
            content_type="gallery",
            description="Bildergalerie & Impressionen für Veranstaltungen und die Webseite.",
            use_notes=True,
            use_image=True,
            use_start_date=True,
            is_system=True,
        )
    col, created = Collection.objects.get_or_create(
        slug="nachlesen",
        defaults={
            "title": "Kurs- & Veranstaltungs-Nachlesen",
            "template": tpl,
            "owner": user,
            "responsible_user": user,
            "description": "Foto-Nachlesen & Impressionen zu durchgeführten Kursen und Veranstaltungen.",
            "is_public": True,
        },
    )
    return col, created


def get_gallery_collections_for_recap() -> list:
    """Return gallery Collections suitable as target for course/event recaps."""
    from .models import Collection

    return list(
        Collection.objects.filter(
            Q(template__content_type="gallery")
            | Q(template__slug__in=["fotoalbum", "foto-galerie-tpl"])
        )
        .select_related("template")
        .order_by("title")
    )


def resolve_entry_linked_galleries(entries, limit: int = 6) -> None:
    """Attach `linked_galleries` list to each entry that has a gallery_link custom field."""
    from .models import Collection

    slugs = set()
    entry_fields_map = {}
    for entry in entries:
        tpl = getattr(getattr(entry, "collection", None), "template", None)
        cfs = (getattr(tpl, "custom_fields_json", None) or []) if tpl else []
        cdata = entry.custom_data_json if isinstance(entry.custom_data_json, dict) else {}
        matched = []
        for cf in cfs:
            if isinstance(cf, dict) and cf.get("type") == "gallery_link" and cf.get("key"):
                slug = str(cdata.get(cf["key"]) or "").strip()
                if slug:
                    slugs.add(slug)
                    matched.append((cf.get("label") or cf["key"], slug))
        entry_fields_map[entry.id] = matched

    col_map = {}
    photos_cache = {}
    if slugs:
        for col in Collection.objects.filter(slug__in=slugs, is_public=True):
            col_map[col.slug] = col
            photos_cache[col.slug] = get_gallery_photos(col.slug, limit=limit)

    for entry in entries:
        galleries = []
        for label, slug in entry_fields_map.get(entry.id, []):
            col = col_map.get(slug)
            if col:
                galleries.append({
                    "label": label,
                    "slug": slug,
                    "collection": col,
                    "photos": photos_cache.get(slug, []),
                })
        entry.linked_galleries = galleries


def notify_staff_submission(collection, entry) -> None:
    """Notify collection owner and staff via notify_kit when a public form is submitted."""
    try:
        from django.contrib.auth import get_user_model
        from notify_kit.services import notify
    except Exception:
        return

    User = get_user_model()
    recipients = set()
    if getattr(collection, "responsible_user_id", None):
        recipients.add(collection.responsible_user)
    if collection.owner_id:
        recipients.add(collection.owner)
    for u in User.objects.filter(is_active=True, is_staff=True):
        recipients.add(u)

    for u in recipients:
        try:
            notify(
                user=u,
                title=f"Neuer Eingang: {entry.title}",
                message=f"Über Formular „{collection.title}“ eingereicht.",
                level="info",
                link=f"/lists/{collection.id}/",
                topic="list_kit.submission",
            )
        except Exception:
            pass
