"""Tests & synthetic CV comparison for Phase 7: optional docling CV parser."""
from __future__ import annotations

import sys
from types import ModuleType, SimpleNamespace
from unittest.mock import patch

from fpdf import FPDF

import config
from services.cv_parser import CVParser


SYNTHETIC_CVS = [
    {
        "name": "Max Mustermann",
        "lines": [
            "Lebenslauf",
            "Max Mustermann",
            "max.mustermann@example.com",
            "+49 170 12345678",
            "Musterweg 10",
            "50667 Koeln",
            "Geburtsdatum: 05.03.2000",
            "Kenntnisse:",
            "Python, JavaScript, React, Docker, SQL",
            "Sprachen:",
            "Deutsch (Muttersprache)",
            "Englisch (Fliessend)",
        ],
        "expected": {
            "first_name": "Max",
            "last_name": "Mustermann",
            "full_name": "Max Mustermann",
            "email": "max.mustermann@example.com",
            "phone": "+49 170 12345678",
            "postal_code": "50667",
            "city": "Koeln",
            "date_of_birth": "2000-03-05",
            "skill": "Python",
        },
    },
    {
        "name": "Sarah Schmidt",
        "lines": [
            "Lebenslauf",
            "Sarah Schmidt",
            "Fachinformatikerin fuer Anwendungsentwicklung",
            "Geburtsdatum: 12.04.1999",
            "Musterstrasse 42b",
            "60311 Frankfurt am Main",
            "sarah.schmidt@example.com",
            "+49 171 9876543",
            "Kenntnisse:",
            "Python, TypeScript, React, PostgreSQL, Git",
            "Sprachen:",
            "Deutsch (Muttersprache)",
            "Englisch (Fliessend)",
        ],
        "expected": {
            "first_name": "Sarah",
            "last_name": "Schmidt",
            "full_name": "Sarah Schmidt",
            "email": "sarah.schmidt@example.com",
            "phone": "+49 171 9876543",
            "postal_code": "60311",
            "city": "Frankfurt am Main",
            "date_of_birth": "1999-04-12",
            "skill": "TypeScript",
        },
    },
    {
        "name": "Lukas Weber",
        "lines": [
            "Lebenslauf",
            "Lukas Weber",
            "Koch Ausbildung",
            "Geburtsdatum: 20.09.2002",
            "Bahnhofstrasse 5",
            "80331 Muenchen",
            "lukas.weber@example.com",
            "+49 176 5554433",
            "Kenntnisse:",
            "Kueche, Hygiene, HACCP, Menueplanung, Docker",
            "Sprachen:",
            "Deutsch (Muttersprache)",
        ],
        "expected": {
            "first_name": "Lukas",
            "last_name": "Weber",
            "full_name": "Lukas Weber",
            "email": "lukas.weber@example.com",
            "phone": "+49 176 5554433",
            "postal_code": "80331",
            "city": "Muenchen",
            "date_of_birth": "2002-09-20",
            "skill": "Docker",
        },
    },
]


def _build_synthetic_pdf_bytes(lines) -> bytes:
    pdf = FPDF()
    pdf.add_page()
    pdf.set_font("Helvetica", size=11)
    for line in lines:
        pdf.cell(0, 7, line, ln=True)
    return bytes(pdf.output())


def test_resolve_cv_parser_backend_defaults_and_fallback():
    with patch.object(CVParser, "is_docling_available", return_value=False):
        assert CVParser.resolve_cv_parser_backend("current") == "current"
        assert CVParser.resolve_cv_parser_backend("docling") == "current"

    with patch.object(CVParser, "is_docling_available", return_value=True):
        assert CVParser.resolve_cv_parser_backend("current") == "current"
        assert CVParser.resolve_cv_parser_backend("docling") == "docling"


def test_docling_runtime_failure_falls_back_to_current():
    pdf_bytes = _build_synthetic_pdf_bytes(SYNTHETIC_CVS[0]["lines"])
    with patch.object(CVParser, "resolve_cv_parser_backend", return_value="docling"), patch.object(
        CVParser, "extract_text_with_docling", return_value=""
    ):
        text = CVParser.extract_text_from_pdf(pdf_bytes)
    assert "Max Mustermann" in text
    assert "max.mustermann@example.com" in text


def test_compare_current_vs_docling_on_synthetic_cvs():
    """Compare field-by-field accuracy & exact schema parity on 3 synthetic CVs."""
    fields = [
        "first_name",
        "last_name",
        "full_name",
        "email",
        "phone",
        "postal_code",
        "city",
        "date_of_birth",
        "skill",
    ]
    cur_hits = {f: 0 for f in fields}
    doc_hits = {f: 0 for f in fields}

    def _extract_field_map(parsed: dict) -> dict:
        return {
            "first_name": parsed["personal"].get("first_name", ""),
            "last_name": parsed["personal"].get("last_name", ""),
            "full_name": parsed["personal"].get("full_name", ""),
            "email": parsed["contact"].get("email", ""),
            "phone": parsed["contact"].get("phone", ""),
            "postal_code": parsed["contact"]["address"].get("postal_code", ""),
            "city": parsed["contact"]["address"].get("city", ""),
            "date_of_birth": parsed["personal"].get("date_of_birth", ""),
            "skills_list": parsed["skills"].get("technologies_from_cv", []),
        }

    for cv in SYNTHETIC_CVS:
        pdf_bytes = _build_synthetic_pdf_bytes(cv["lines"])

        # 1. Current backend
        with patch.object(config, "CV_PARSER_BACKEND", "current"):
            cur_text = CVParser.extract_text_from_pdf(pdf_bytes)
        cur_parsed = CVParser.parse_cv_text(cur_text)
        cur_map = _extract_field_map(cur_parsed)

        # 2. Docling backend (mocked DocumentConverter returning markdown)
        markdown = "# " + "\n- ".join(cv["lines"])

        class _MockDocumentConverter:
            def convert(self, path: str):
                doc = SimpleNamespace(export_to_markdown=lambda: markdown)
                return SimpleNamespace(document=doc)

        fake_docling = ModuleType("docling")
        fake_conv = ModuleType("docling.document_converter")
        fake_conv.DocumentConverter = _MockDocumentConverter

        with patch.dict(sys.modules, {"docling": fake_docling, "docling.document_converter": fake_conv}), patch.object(
            config, "CV_PARSER_BACKEND", "docling"
        ):
            doc_text = CVParser.extract_text_from_pdf(pdf_bytes)
        doc_parsed = CVParser.parse_cv_text(doc_text)
        doc_map = _extract_field_map(doc_parsed)

        # Exact schema parity check
        assert set(cur_parsed.keys()) == set(doc_parsed.keys())

        exp = cv["expected"]
        for f in fields:
            if f == "skill":
                if exp[f] in cur_map["skills_list"]:
                    cur_hits[f] += 1
                if exp[f] in doc_map["skills_list"]:
                    doc_hits[f] += 1
            else:
                if cur_map[f] == exp[f]:
                    cur_hits[f] += 1
                if doc_map[f] == exp[f]:
                    doc_hits[f] += 1

    print(f"\n[Synthetic CV Comparison] current={cur_hits} | docling={doc_hits}")
    for f in fields:
        assert cur_hits[f] == len(SYNTHETIC_CVS), f"current missed {f}: {cur_hits}"
        assert doc_hits[f] == len(SYNTHETIC_CVS), f"docling missed {f}: {doc_hits}"
