"""Unit tests for Neshan Scraper Kit."""
import base64
import json
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "engine"))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import details
import jobs
import neshan
import scrape


class TestNeshanKit(unittest.TestCase):
    def test_decode_neshan_rotated(self):
        payload = {"items": [{"title": "کافه تست", "crowdId": "abc123"}], "id": "x"}
        b64 = base64.b64encode(json.dumps(payload, ensure_ascii=False).encode()).decode()
        split = len(b64) // 2
        rotated = "A" * 28 + b64[split:] + b64[:split] + f"@{split}xyz123"
        decoded = neshan.decode_neshan(rotated)
        self.assertEqual(decoded, payload)

    def test_parse_search_item_and_info_v2(self):
        item = {
            "id": "poi_123",
            "title": "کافه نمونه",
            "subtitle": "تهران، خیابان ولیعصر",
            "type": "cafe",
            "typeTitle": "کافی‌شاپ",
            "crowdId": "deadbeef01",
            "location": {"x": 51.4, "y": 35.7},
            "rateStars": {"rate": 4.6, "vote": "۲۵ رای"},
            "status": {"description": "<font color='#ff5c5c'>بسته است</font>"},
            "actions": [
                {"type": "CALL", "metaData": json.dumps({"phone": "۰۲۱۸۸۸۸۱۲۳۴"})},
                {"type": "BROWSER", "metaData": json.dumps({"uri": "https://example.ir/?utm_source=neshan"})},
            ],
        }
        row = details.parse_search_item(item)
        self.assertEqual(row["title"], "کافه نمونه")
        self.assertEqual(row["phone"], "02188881234")
        self.assertEqual(row["review_count"], "25")
        self.assertEqual(row["status"], "بسته است")
        self.assertEqual(scrape.clean_website(row["website"]), "https://example.ir/")
        self.assertIn("+", row["plus_code"])

        info = {
            "expandedContent": {
                "tabs": [{
                    "containers": [{
                        "items": [
                            {
                                "type": "work_hour",
                                "days": [{"displayName": "<b>شنبه (امروز)</b>", "workHour": "۸ تا ۲۲"}],
                            },
                            {
                                "type": "general",
                                "action": "https://instagram.com/sample.cafe",
                            },
                        ]
                    }]
                }]
            }
        }
        extra = details.parse_info_v2(info)
        self.assertEqual(json.loads(extra["open_hours"]), {"شنبه": ["۸ تا ۲۲"]})
        self.assertEqual(extra["instagram"], "https://instagram.com/sample.cafe")

    def test_emails_socials_tech(self):
        html = """
        <html><head><meta name="viewport" content="width=device-width"></head>
        <body>
          <a href="mailto:info@mycafe.ir">Email</a>
          <span>support [at] mycafe [dot] ir</span>
          <span>noreply@mycafe.ir</span>
          <span>user@example.com</span>
          <a href="https://instagram.com/mycafe.tehran">IG</a>
          <script src="https://connect.facebook.net/en_US/fbevents.js"></script>
          <script src="/wp-content/themes/cafe/app.js"></script>
        </body></html>
        """
        emails = scrape.extract_emails(html, "https://mycafe.ir")
        self.assertIn("info@mycafe.ir", emails)
        self.assertIn("support@mycafe.ir", emails)
        self.assertNotIn("noreply@mycafe.ir", emails)
        self.assertNotIn("user@example.com", emails)

        socials = scrape._find_socials(html)
        self.assertEqual(socials["instagram"], "https://instagram.com/mycafe.tehran")

        tech = scrape._find_tech(html)
        self.assertEqual(tech["fb_pixel"], "yes")
        self.assertEqual(tech["cms"], "wordpress")
        self.assertEqual(tech["mobile_friendly"], "yes")

    def test_csv_formula_guard_and_dedupe(self):
        self.assertEqual(scrape.csv_safe("=HYPERLINK(1)"), "'=HYPERLINK(1)")
        self.assertEqual(scrape.csv_safe("+98 21 8888"), "+98 21 8888")
        rows = [
            {"place_id": "1", "title": "A"},
            {"place_id": "1", "title": "A"},
            {"place_id": "2", "title": "B"},
        ]
        self.assertEqual(len(scrape.dedupe(rows)), 2)

    def test_grid_cells(self):
        cells = scrape.grid_cells([35.56, 35.83, 51.10, 51.62], 3)
        self.assertEqual(len(cells), 9)
        self.assertTrue(all(11 <= c["zoom"] <= 17 for c in cells))


if __name__ == "__main__":
    unittest.main()
