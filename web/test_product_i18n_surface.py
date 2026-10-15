"""Regression for the user-facing RU/UK/EN football product locale.

No provider HTTP, production DB, migrations, or canonical ID modifications.
Checks reviewed name coverage and complete nonempty gettext entries for
all static template labels. Deployed gettext catalogs must be compiled with
manage.py compilemessages before release.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from django.test import SimpleTestCase
from django.utils.translation import override

from web.templatetags.entity_names import (
    _indexed_catalog,
    localize_entity_name,
)


ROOT = Path(__file__).resolve().parent.parent
TEMPLATES = ROOT / "web" / "templates" / "web"
TRANSLATE = re.compile(
    r'{%\s*(?:trans|translate)\s+["\']([^"\']+)["\']'
)
PO_ENTRY = re.compile(
    r'^msgid ("(?:\\.|[^"\\])*")\nmsgstr ("(?:\\.|[^"\\])*")',
    re.MULTILINE,
)


class ProductLocaleCoverageTests(SimpleTestCase):
    def test_all_static_template_labels_have_real_ru_uk_en_translations(self):
        keys = set()
        for file in TEMPLATES.rglob("*.html"):
            keys.update(TRANSLATE.findall(file.read_text(encoding="utf-8")))
        self.assertGreaterEqual(len(keys), 250)
        for lang in ("en", "uk"):
            path = ROOT / "locale" / lang / "LC_MESSAGES" / "django.po"
            entries = {}
            for match in PO_ENTRY.finditer(path.read_text(encoding="utf-8")):
                msgid, value = json.loads(match.group(1)), json.loads(match.group(2))
                if msgid in entries:
                    self.fail(f"{lang}: duplicate msgid {msgid!r}")
                entries[msgid] = value
            missing = sorted(k for k in keys if not entries.get(k))
            self.assertFalse(missing, f"{lang}: untranslated template labels: {missing}")

    def test_curated_european_and_ukrainian_team_names(self):
        # Regression specifically covers teams previously absent from catalog.
        names = {
            "Brentford": ("Брентфорд", "Брентфорд", "Brentford"),
            "Freiburg": ("Фрайбург", "Фрайбург", "Freiburg"),
            "Rukh Lviv": ("Рух Львов", "Рух Львів", "Rukh Lviv"),
            "Galatasaray": ("Галатасарай", "Галатасарай", "Galatasaray"),
            "Celta Vigo": ("Сельта Виго", "Сельта Віго", "Celta Vigo"),
            "Bologna": ("Болонья", "Болонья", "Bologna"),
        }
        for name, values in names.items():
            for lang, expected in zip(("ru", "uk", "en"), values):
                with self.subTest(name=name, lang=lang), override(lang):
                    self.assertEqual(
                        localize_entity_name(name, "team"), expected
                    )
        with override("ru"):
            self.assertEqual(
                localize_entity_name("Unverified Club 9000", "team"),
                "Unverified Club 9000",
            )

    def test_catalog_is_expanded_without_cross_club_alias_conflicts(self):
        source = json.loads(
            (ROOT / "web" / "data" / "entity_name_translations.json").read_text(
                encoding="utf-8"
            )
        )
        self.assertGreaterEqual(len(source["kind"]["team"]), 200)
        self.assertFalse(
            [key for key, value in _indexed_catalog()["team"].items()
             if value is None],
            "Ambiguous reviewed aliases must be resolved before publication.",
        )
