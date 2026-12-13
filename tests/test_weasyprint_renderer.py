"""Tests for Phase 4: WeasyPrint HTML-to-PDF renderer and Windows fallback."""
from __future__ import annotations

import builtins
import io
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from pypdf import PdfWriter

import config
from pdf_generator.services.pdf_service import PDFService
from pdf_generator.services.weasyprint_renderer import (
    is_weasyprint_available,
    resolve_pdf_renderer,
)


def _minimal_pdf_bytes() -> bytes:
    writer = PdfWriter()
    writer.add_blank_page(width=595, height=842)  # A4 in points
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


def test_resolve_pdf_renderer_respects_flags_and_oserror_fallback():
    with patch("pdf_generator.services.weasyprint_renderer.is_weasyprint_available", return_value=False):
        assert resolve_pdf_renderer("auto") == "selenium"
        assert resolve_pdf_renderer("weasyprint") == "selenium"
        assert resolve_pdf_renderer("selenium") == "selenium"

    with patch("pdf_generator.services.weasyprint_renderer.is_weasyprint_available", return_value=True):
        assert resolve_pdf_renderer("auto") == "weasyprint"
        assert resolve_pdf_renderer("weasyprint") == "weasyprint"
        assert resolve_pdf_renderer("selenium") == "selenium"


def test_is_weasyprint_available_handles_missing_gtk_oserror():
    real_import = builtins.__import__

    def fake_import(name, *args, **kwargs):
        if name == "weasyprint":
            raise OSError("cannot load library 'libgobject-2.0-0'")
        return real_import(name, *args, **kwargs)

    with patch.dict(sys.modules, {"weasyprint": None}):
        with patch("builtins.__import__", side_effect=fake_import):
            assert is_weasyprint_available() is False


def test_create_pdf_from_html_uses_weasyprint_when_selected():
    sample_pdf = _minimal_pdf_bytes()
    fake_html = """<!DOCTYPE html>
    <html><head><style>@page { size: A4; margin: 20mm; } .fold-mark { top: 105mm; }</style></head>
    <body><div class="fold-mark"></div><p>Sehr geehrte Damen und Herren,</p></body></html>"""

    service = PDFService()
    with patch("pdf_generator.services.weasyprint_renderer.resolve_pdf_renderer", return_value="weasyprint"), patch(
        "pdf_generator.services.weasyprint_renderer.render_html_with_weasyprint",
        return_value=sample_pdf,
    ) as mock_wp:
        out = service.create_html_pdf(fake_html)
    mock_wp.assert_called_once()
    rendered_html = mock_wp.call_args[0][0]
    assert "@page { size: A4;" in rendered_html
    assert "fold-mark" in rendered_html
    assert out.getvalue().startswith(b"%PDF-")


def test_create_pdf_from_html_falls_back_to_selenium_if_weasyprint_fails():
    sample_pdf = _minimal_pdf_bytes()
    service = PDFService()
    with patch("pdf_generator.services.weasyprint_renderer.resolve_pdf_renderer", return_value="weasyprint"), patch(
        "pdf_generator.services.weasyprint_renderer.render_html_with_weasyprint",
        side_effect=RuntimeError("Pango font error"),
    ), patch("pdf_generator.services.browser_pool.browser_pool.render_html_to_pdf", return_value=sample_pdf) as mock_sel:
        out = service.create_html_pdf("<html><body><p>Test</p></body></html>")
    mock_sel.assert_called_once()
    assert out.getvalue().startswith(b"%PDF-")


def test_config_pdf_renderer_flag_exists():
    assert getattr(config, "PDF_RENDERER", "auto") in {"auto", "selenium", "weasyprint"}
