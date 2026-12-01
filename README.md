# list-django-kit

Wiederverwendbares Baukasten-Kit für dynamische Listen, feste Inhaltstypen (`list`, `news`, `faq`, `form_inbox`, `fotoalbum`, `meine-werke-tpl`), einen visuellen 3-Spalten-Template-Builder und Click-to-Edit-Beitragsbearbeitung im `django-design-studio`-Design.

## Kernfunktionen

- **Sammlungen & Übersicht (`/lists/`)**:
  - Live-Suche, Typ-Filter-Pills, Umschaltung zwischen **Karten-** und **Kompakt-Zeilen-Ansicht** sowie themenkonforme Akzente (`--theme-state-1` bis `--theme-state-6`).
  - Persönliche Werk-Sammlungen (`meine-werke-tpl`) werden getrennt als eigene Pill-Gruppe (`artwork_collections`) geführt, damit allgemeine Vereinslisten übersichtlich bleiben.
- **Template-Builder (`/lists/builder/`)**:
  - Visueller 3-Spalten-Editor für eigene Listen-Vorlagen mit konfigurierbaren Feldern (`text`, `number`, `date`, `select`, `checkbox`, `image`, `file`, `url`, `richtext`), Status-Spalte (`use_status`) und Design-Studio-Viewport-Vorschau (Desktop/Tablet/Mobile).
- **Click-to-Edit Beitrags- & Werk-Editor (`entry_editor.html`)**:
  - Direktes Bearbeiten von Titel, Kurztext, Fließtext, Hauptbild und Status auf einer Live-Vorschau-Bühne.
  - **Weitere Bilder / Galerie (`EntryImage`)**: Mehrere Detailfotos pro Eintrag hochladen oder aus der Mediathek wählen, per Klick als **Titelbild** markieren, mit Bildunterschriften versehen und sortieren (`position`, `resolved_url`).
- **„Meine Werke“ & Vereinsgalerie (`/lists/meine-werke/`)**:
  - Jedes Mitglied besitzt eine eigene Werk-Sammlung (Titelbild + optionale Detailbilder, Technik, Maße, Jahr, Preis/Status, Sichtbarkeit: Privat / Verein / Öffentlich).
  - Integrierter Reiter **Vereinsgalerie (`?vis=club`)** für vereinsinterne und öffentliche Werke aller Mitglieder sowie direkte Vollbild-Ansicht über `DSLightbox`.
- **Formular-Postfach (`form_inbox`)**:
  - Status-Workflow (`Offen`, `Bestätigt`, separates `Bezahlt ✓`, `Teilgenommen`, `Abgesagt`), Filter, Detailansicht und CSV-/PDF-Export.
- **News & Archiv**:
  - Bearbeitung über `entry_edit`, optionales Ablaufdatum (`expires_at`) sowie *Sofort ins Archiv*.

## Wichtige URLs

- `/lists/` – Sammlungen & Listenübersicht
- `/lists/create/` – Neue Sammlung aus Vorlage anlegen
- `/lists/<uuid:pk>/` – Listen-/Detailansicht mit dynamischen Feldern, Filter & Export
- `/lists/<uuid:pk>/entry/new/` & `/lists/<uuid:pk>/entry/<uuid:entry_pk>/edit/` – Click-to-Edit Editor
- `/lists/meine-werke/` – Persönliche Galerie „Meine Werke“ & Vereinsgalerie (`?vis=club`)
- `/lists/builder/` – Template-Builder (Staff)

## Einbindung

```python
# settings.py
INSTALLED_APPS = [..., "design_studio", "list_kit"]

# urls.py
from ops_kit.runtime import optional_kit_path
urlpatterns += optional_kit_path("list_kit", "lists/", "list_kit.urls")
```

## Tests

```bash
python tests/test_list_kit.py
```
