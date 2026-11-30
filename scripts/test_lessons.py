"""Check links and data-free templates in the public lessons guide."""
import csv
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
GUIDE = ROOT / 'docs/19_reusable_lessons.md'


class LessonContract(unittest.TestCase):
    def test_guide_links_stay_in_package(self):
        guide = GUIDE.read_text(encoding='utf-8')
        links = re.findall(r'\[[^\]]+\]\(([^)]+)\)', guide)
        self.assertTrue(links)
        for link in links:
            with self.subTest(link=link):
                target = (GUIDE.parent / link).resolve()
                self.assertTrue(target.is_relative_to(ROOT))
                self.assertTrue(target.is_file())

    def test_csv_templates_have_headers_only(self):
        required = {
            'evidence_output_check.csv': {'item_key', 'candidate_sha256', 'source_location',
                                          'output_location', 'reconciliation', 'review_status'},
            'retention_inventory.csv': {'item_key', 'sha256', 'reference_check', 'approval',
                                        'retention_reason'},
        }
        for name, fields in required.items():
            with self.subTest(template=name):
                with (ROOT / 'templates' / name).open(encoding='utf-8', newline='') as stream:
                    rows = csv.DictReader(stream)
                    self.assertTrue(fields <= set(rows.fieldnames or ()))
                    self.assertEqual(len(rows.fieldnames), len(set(rows.fieldnames)))
                    self.assertEqual([], list(rows))

    def test_review_templates_are_blank(self):
        for name in ('review_package.md', 'approval_checklist.md'):
            with self.subTest(template=name):
                text = (ROOT / 'templates' / name).read_text(encoding='utf-8')
                self.assertIn('가상 빈양식', text)
                self.assertIn('- [ ] ', text)
                self.assertNotRegex(text, r'(?im)^- \[x\]')
