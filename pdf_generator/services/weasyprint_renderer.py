"""
Optional WeasyPrint HTML-to-PDF renderer with safe Windows/GTK fallback.
ReportLab overlay rendering is untouched.
"""
from __future__ import annotations

import logging
from typing import Optional

import config

logger = logging.getLogger(__name__)


def is_weasyprint_available() -> bool:
    """Return True if WeasyPrint and its native Pango/GTK libraries load cleanly."""
    try:
        import weasyprint  # noqa: F401
        return True
    except (ImportError, OSError, Exception) as exc:
        logger.debug("WeasyPrint unavailable (%s: %s)", type(exc).__name__, exc)
        return False


def resolve_pdf_renderer(mode: Optional[str] = None) -> str:
    """
    Resolve effective HTML-to-PDF renderer ('weasyprint' or 'selenium').
    'auto' uses WeasyPrint if importable, otherwise falls back to Selenium.
    """
    selected = str(mode if mode is not None else getattr(config, "PDF_RENDERER", "auto")).strip().lower()
    if selected == "selenium":
        return "selenium"
    if selected == "weasyprint":
        if is_weasyprint_available():
            return "weasyprint"
        logger.warning("PDF_RENDERER=weasyprint requested, but WeasyPrint/GTK is unavailable; falling back to selenium.")
        return "selenium"
    # 'auto' or unrecognized value
    return "weasyprint" if is_weasyprint_available() else "selenium"


def render_html_with_weasyprint(html_str: str) -> bytes:
    """Render an HTML document string to A4 PDF bytes using WeasyPrint."""
    import weasyprint
    return weasyprint.HTML(string=str(html_str)).write_pdf()
