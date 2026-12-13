import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from email_sender.sender import EmailSender
from email_sender.throttler import DomainThrottler
from email_sender.validator import EmailValidator
from pdf_generator.services.template_service import TemplateService
from scraper.email_pattern_guesser import EmailPatternGuesser
from scraper.fast_web_crawler import FastWebCrawler
from scraper.hook_generator import DynamicHookGenerator
from scraper.impressum_extractor import ImpressumExtractor
from services.gosom_maps_scraper import build_german_queries, parse_gosom_record


class TestIdea1ContactQualityAndImpressum(unittest.TestCase):
    """Tests for Idea 1: Impressum Extractor and Email Pattern Guesser."""

    def test_impressum_extraction_german_html(self):
        sample_impressum_html = """
        <html>
        <head><title>Impressum - Schmidt IT GmbH</title></head>
        <body>
            <h1>Impressum</h1>
            <p>Angaben gemäß § 5 TMG:</p>
            <p>Schmidt IT GmbH<br>Musterstraße 12<br>50667 Köln</p>
            <p><strong>Geschäftsführer:</strong> Dr. Thomas Müller, Melanie Weber</p>
            <p>Registergericht: Amtsgericht Köln, HRB 12345</p>
            <p>Kontakt:<br>Telefon: +49 (0) 221 9876543<br>E-Mail: kontakt@schmidt-it.de</p>
        </body>
        </html>
        """
        extractor = ImpressumExtractor()
        data = extractor.extract_from_html(sample_impressum_html, source_url="https://schmidt-it.de/impressum")

        self.assertIn("Dr. Thomas Müller", data["geschaeftsfuehrer_liste"])
        self.assertEqual(data["geschaeftsfuehrer"], "Dr. Thomas Müller")
        self.assertEqual(data["primary_email"], "kontakt@schmidt-it.de")
        self.assertIn("+49 (0) 221 9876543", data["phone"])
        self.assertIn("Dr. Müller", data["salutation"])

    def test_impressum_salutation_generation(self):
        self.assertEqual(
            ImpressumExtractor.generate_salutation("Dr. med. Johannes Weber"),
            "Sehr geehrte/r Dr. Weber,",
        )
        self.assertEqual(
            ImpressumExtractor.generate_salutation("Herr Markus Schmidt"),
            "Sehr geehrter Herr Schmidt,",
        )
        self.assertEqual(
            ImpressumExtractor.generate_salutation("Frau Dr. Julia Wagner"),
            "Sehr geehrte Frau Dr. Wagner,",
        )
        self.assertEqual(
            ImpressumExtractor.generate_salutation(""),
            "Sehr geehrte Damen und Herren,",
        )

    def test_email_pattern_guesser_with_umlauts(self):
        candidates = EmailPatternGuesser.generate_candidates(
            full_name="Frau Dr. Julia Müller-Lüdenscheidt",
            domain_or_website="https://www.mueller-tech.de",
        )
        emails = [c["email"] for c in candidates]
        self.assertIn("julia.mueller-luedenscheidt@mueller-tech.de", emails)
        self.assertIn("j.mueller-luedenscheidt@mueller-tech.de", emails)

    def test_email_pattern_guesser_lastname_only(self):
        candidates = EmailPatternGuesser.generate_candidates(
            full_name="Herr Schneider",
            domain_or_website="schneider-bau.de",
        )
        emails = [c["email"] for c in candidates]
        self.assertIn("schneider@schneider-bau.de", emails)


class TestIdea2FastCrawlerAndOverpass(unittest.TestCase):
    """Tests for Idea 2: Fast Web Crawler and OpenStreetMap Overpass Scraper."""

    def test_fast_web_crawler_html_parsing(self):
        crawler = FastWebCrawler()
        html = """
        <div>
            <a href="mailto:karriere@web-agentur.de?subject=Bewerbung">Jobs</a>
            <p>Direktkontakt: info@web-agentur.de</p>
            <p>Ignorieren: noreply@web-agentur.de und tracker@sentry.io</p>
        </div>
        """
        emails = crawler._extract_emails_from_html(html)
        self.assertIn("karriere@web-agentur.de", emails)
        self.assertIn("info@web-agentur.de", emails)
        self.assertNotIn("noreply@web-agentur.de", emails)
        self.assertNotIn("tracker@sentry.io", emails)

    def test_gosom_query_builder(self):
        queries = build_german_queries(profession="Ausbildung als Maurer", location="Köln", max_terms=3, max_cities=1)
        self.assertGreaterEqual(len(queries), 1)
        self.assertTrue(any("Köln" in q["query"] for q in queries))

    def test_gosom_record_parser(self):
        raw = {
            "title": "Malerbetrieb Bunt GmbH",
            "category": "Malerbetrieb",
            "address": "Farbenweg 7, 50678 Köln, Deutschland",
            "complete_address": {"street": "Farbenweg 7", "postal_code": "50678", "city": "Köln"},
            "phone": "+49 221 112233",
            "emails": ["info@maler-bunt.de"],
            "web_site": "https://www.maler-bunt.de",
            "latitude": 50.9375,
            "longitude": 6.9603,
        }
        item = parse_gosom_record(raw, default_city="Köln")
        self.assertIsNotNone(item)
        self.assertEqual(item["name"], "Malerbetrieb Bunt GmbH")
        self.assertEqual(item["street"], "Farbenweg 7")
        self.assertEqual(item["email"], "info@maler-bunt.de")
        self.assertEqual(item["website"], "https://www.maler-bunt.de")


class TestIdea3DynamicHooksAndCoverLetters(unittest.TestCase):
    """Tests for Idea 3: Dynamic Opening Hooks and TemplateService Placeholders."""

    def test_hook_generation(self):
        hook = DynamicHookGenerator.generate_hook(
            job_title="Python Backend Developer",
            company="Digital Solutions GmbH",
            city="Berlin",
        )
        self.assertIn("Python Backend Developer", hook)
        self.assertIn("Digital Solutions GmbH", hook)
        self.assertIn("Berlin", hook)

    def test_template_service_dynamic_placeholder_replacement(self):
        service = TemplateService()
        template = "Hallo,\n\n{{salutation}}\n\n{{custom_hook}}\n\nMit freundlichen Grüßen"
        row = {
            "title": "IT-Systemadministrator",
            "company": "TechCorp GmbH",
            "city": "München",
            "ansprechpartner": "Herr Thomas Bauer",
        }
        rendered = service.replace_placeholders(template, row, ["title", "company", "city", "ansprechpartner"])
        self.assertIn("Sehr geehrter Herr Bauer,", rendered)
        self.assertIn("TechCorp GmbH", rendered)
        self.assertIn("IT-Systemadministrator", rendered)
        self.assertIn("München", rendered)


class TestIdea4DeliverabilityAndThrottling(unittest.TestCase):
    """Tests for Idea 4: Email Validation and Domain Throttling."""

    def test_email_syntax_and_unmonitored_check(self):
        self.assertTrue(EmailValidator.check_syntax("bewerbung@musterfirma.de")[0])
        self.assertFalse(EmailValidator.check_syntax("ungueltig@")[0])

        is_bad, _ = EmailValidator.is_unmonitored_or_disposable("noreply@musterfirma.de")
        self.assertTrue(is_bad)

        is_disposable, _ = EmailValidator.is_unmonitored_or_disposable("test@mailinator.com")
        self.assertTrue(is_disposable)

        is_valid, _ = EmailValidator.is_unmonitored_or_disposable("personal@musterfirma.de")
        self.assertFalse(is_valid)

    def test_domain_throttler_cooldown(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            history_file = Path(tmpdir) / "test_history.json"
            throttler = DomainThrottler(history_file=history_file, default_cooldown_days=7)

            email = "hr@startup-berlin.de"
            allowed, _ = throttler.can_send(email)
            self.assertTrue(allowed)

            # Record send
            throttler.record_send(email, subject="Bewerbung")

            # Immediate next send should be throttled
            allowed_next, reason = throttler.can_send(email)
            self.assertFalse(allowed_next)
            self.assertIn("cooldown", reason.lower())

            # Different domain should be allowed
            allowed_other, _ = throttler.can_send("jobs@another-company.de")
            self.assertTrue(allowed_other)


if __name__ == "__main__":
    unittest.main()
