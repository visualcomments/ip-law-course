"""Regression checks for the course registry. No external index required."""
import unittest
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
from corpus_errata import annotate_results, build_chunk_index, load_errata

GEO = "ERRATA-1259-WIKI-GEO-002"
WIKI = "wiki_ru__Авторское_право.txt"


class GeoTests(unittest.TestCase):
    def setUp(self):
        self.rules = load_errata(ROOT / "errata" / "corpus-errata.jsonl")
        self.assertEqual(sum(r["id"] == GEO for r in self.rules), 1)

    def check_result(self, text, file=WIKI, number=10):
        chunk = dict(file=file, chunk_id=number, text=text)
        original = dict(file=file, chunk_id=number, snippet=text[:300], score=0.8)
        row = dict(original)
        annotate_results([row], self.rules, chunks_by_key=build_chunk_index([chunk]))
        warnings = row.pop("warnings", [])
        self.assertEqual(row, original)
        return warnings

    def test_overlap(self):
        for number, prefix in [(9, "x" * 320), (10, "")]:
            with self.subTest(number=number):
                warnings = self.check_result(prefix + "* географические, геологические и другие карты, планы", number=number)
                self.assertEqual([w["errata_id"] for w in warnings], [GEO])
                self.assertEqual(warnings[0]["matched_chunk_id"], number)
                self.assertEqual([s["chunk_id"] for s in warnings[0]["correct_sources"]], [104, 105])

    def test_current_wording(self):
        self.assertFalse(self.check_result("географические и другие карты, планы, эскизы"))

    def test_other_file(self):
        self.assertFalse(self.check_result("географические, геологические и другие карты", "other.txt"))

    def test_prior_entry(self):
        warnings = self.check_result("Также в пункте 4 ст. 1259 ГК РФ дан список объектов авторских прав", number=11)
        self.assertEqual([w["errata_id"] for w in warnings], ["ERRATA-1259-WIKI-P4-001"])


if __name__ == "__main__":
    unittest.main()
