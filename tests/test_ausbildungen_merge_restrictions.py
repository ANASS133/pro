"""Merge & Deduplicate may only combine files of exactly the same normalized profession."""

import unittest
from pathlib import Path

import pandas as pd

import app as _app_module
from app import app, _invalidate_export_files_cache
from services.ausbildung_catalog import build_catalog_cards, export_profession_key


def _export_dir() -> Path:
    return _app_module.AUTO_EXTRACTION_EXPORT_DIR


class TestExportProfessionKey(unittest.TestCase):
    def test_same_profession_variants_share_one_key(self):
        key = "ausbildung_als_koch"
        for name in (
            "ausbildung_als_koch.xlsx",
            "20261212_175530_435726_ausbildung_als_koch.xlsx",
            "20261212_173827_ausbildung_als_koch_4205f40f.xlsx",
            "merged_ausbildung_als_koch_20261213_101629.xlsx",
            "ausbildung_als_koch.csv",
        ):
            self.assertEqual(export_profession_key(name), key, name)

    def test_different_professions_in_same_category_differ(self):
        a = export_profession_key("ausbildung_als_fachinformatiker_fuer_anwendungsentwicklung.xlsx")
        b = export_profession_key("ausbildung_als_fachinformatiker_fuer_systemintegration.xlsx")
        self.assertTrue(a and b)
        self.assertNotEqual(a, b)
        self.assertNotEqual(export_profession_key("ausbildung_als_koch.xlsx"),
                            export_profession_key("ausbildung_als_hotelfachmann.xlsx"))

    def test_no_fuzzy_or_generic_matches(self):
        for name in (
            "20261212_172058_073289_fachinformatiker.xlsx",  # ambiguous: not one exact profession
            "20261213_075011_815952_suchergebnisse.xlsx",
            "20261212_173827_hotel_4205f40f.xlsx",
            "stellen_pflegefachmann.xlsx",  # direct employment, not Ausbildung
            "ausbildung_als_koch_extra.xlsx",
            "",
        ):
            self.assertIsNone(export_profession_key(name), name)

    def test_catalog_cards_expose_only_same_profession_groups(self):
        exports = [
            {"filename": "ausbildung_als_koch.xlsx", "row_count": 3},
            {"filename": "20261212_175530_435726_ausbildung_als_koch.xlsx", "row_count": 2},
            {"filename": "ausbildung_als_hotelfachmann.xlsx", "row_count": 4},
            {"filename": "stellen_hotelfachmann.xlsx", "row_count": 4},
        ]
        cards = {c["catalog_id"]: c for c in build_catalog_cards(exports)}
        koch = cards["ausbildung_als_koch"]
        self.assertTrue(koch["merge_available"])
        self.assertEqual(sorted(koch["merge_group"]), sorted([
            "ausbildung_als_koch.xlsx", "20261212_175530_435726_ausbildung_als_koch.xlsx"]))
        hotel = cards["ausbildung_als_hotelfachmann"]
        self.assertFalse(hotel["merge_available"])
        self.assertEqual(hotel["merge_group"], ["ausbildung_als_hotelfachmann.xlsx"])
        self.assertFalse(any(c["merge_available"] for cid, c in cards.items() if cid != "ausbildung_als_koch"))


class TestMergeEndpointRestrictions(unittest.TestCase):
    def setUp(self):
        self.client = app.test_client()
        _export_dir().mkdir(parents=True, exist_ok=True)
        self.created = []

    def tearDown(self):
        for p in self.created:
            try:
                p.unlink(missing_ok=True)
            except Exception:
                pass
        _invalidate_export_files_cache()

    def _dataset(self, filename, rows=2, prefix="Corp"):
        path = _export_dir() / filename
        pd.DataFrame([
            {"title": f"Azubi {i}", "company": f"{prefix} {i}", "email": f"{prefix.lower()}{i}@test.de"}
            for i in range(rows)
        ]).to_excel(path, index=False)
        self.created.append(path)
        _invalidate_export_files_cache()
        return path

    def _merge(self, **payload):
        resp = self.client.post("/api/ausbildungen/merge", json=payload)
        data = resp.get_json()
        if data and data.get("merged_filename"):
            self.created.append(_export_dir() / data["merged_filename"])
        return resp, data

    def test_rejects_different_professions_in_same_category(self):
        koch = self._dataset("ausbildung_als_koch.xlsx")
        hotel = self._dataset("ausbildung_als_hotelfachmann.xlsx")
        resp, data = self._merge(filenames=[koch.name, hotel.name], delete_sources=True)
        self.assertEqual(resp.status_code, 400)
        self.assertFalse(data["success"])
        self.assertIn("different professions", data["message"])
        self.assertTrue(koch.exists() and hotel.exists())

    def test_rejects_files_without_exact_profession(self):
        koch = self._dataset("ausbildung_als_koch.xlsx")
        generic = self._dataset("20261213_075011_815952_suchergebnisse.xlsx")
        resp, data = self._merge(filenames=[koch.name, generic.name])
        self.assertEqual(resp.status_code, 400)
        self.assertIn("Cannot determine the profession", data["message"])

    def test_rejects_same_file_twice(self):
        koch = self._dataset("ausbildung_als_koch.xlsx")
        resp, _ = self._merge(filenames=[koch.name, koch.name])
        self.assertEqual(resp.status_code, 400)

    def test_rejects_output_name_of_other_profession(self):
        a = self._dataset("ausbildung_als_koch.xlsx")
        b = self._dataset("20990101_000001_ausbildung_als_koch.xlsx", prefix="Other")
        resp, data = self._merge(filenames=[a.name, b.name], output_name="ausbildung_als_hotelfachmann")
        self.assertEqual(resp.status_code, 400)
        self.assertFalse((_export_dir() / "ausbildung_als_hotelfachmann.xlsx").exists())

    def test_same_profession_merge_keeps_sources_by_default(self):
        a = self._dataset("ausbildung_als_koch.xlsx", rows=2)
        b = self._dataset("20990101_000001_ausbildung_als_koch.xlsx", rows=3, prefix="Other")
        resp, data = self._merge(filenames=[a.name, b.name])
        self.assertEqual(resp.status_code, 200, data)
        self.assertTrue(data["success"])
        self.assertEqual(data["deleted_sources"], 0)
        self.assertTrue(a.exists() and b.exists())
        self.assertEqual(export_profession_key(data["merged_filename"]), "ausbildung_als_koch")


class TestMergeFrontendDefaults(unittest.TestCase):
    def test_delete_sources_unchecked_and_no_select_all(self):
        html = Path("templates/partials/sections/ausbildungen.html").read_text(encoding="utf-8")
        self.assertIn('<input type="checkbox" id="ab-delete-sources-checkbox">', html)
        self.assertNotIn("ab-select-all-checkbox", html)
        js = Path("static/spa/sections/ausbildungen.js").read_text(encoding="utf-8")
        self.assertIn("merge_available", js)
        self.assertIn("merge_group", js)


if __name__ == "__main__":
    unittest.main()
