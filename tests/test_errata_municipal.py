"""Set COURSE_TEST_CHUNKS to the local chunks.jsonl for the index check."""
import os
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
from corpus_errata import annotate_results, build_chunk_index, load_errata

WIKI = "wiki_ru__Авторское_право.txt"
CODE = "law__ГК_РФ_часть_IV.txt"
MUN = "ERRATA-1259-WIKI-MUN-003"
P4 = "ERRATA-1259-WIKI-P4-001"
GEO = "ERRATA-1259-WIKI-GEO-002"
ITEM = "символы и знаки (флаги, гербы, ордена, денежные знаки и тому подобное)"
NEXT = "; * произведения народного творчества"
LAW = "а также символы и знаки муниципальных образований"


class MunicipalTests(unittest.TestCase):
    def setUp(self):
        self.rules = load_errata(ROOT / "errata" / "corpus-errata.jsonl")
        self.assertEqual(sum(r["id"] == MUN for r in self.rules), 1)

    def check_chunk(self, text, number, file=WIKI):
        original = dict(file=file, chunk_id=number, snippet=text[:300], score=0.9)
        row = original.copy()
        index = build_chunk_index([dict(file=file, chunk_id=number, text=text)])
        for _ in range(2):
            annotate_results([row], self.rules, chunks_by_key=index)
        warnings = row.pop("warnings", [])
        self.assertEqual(row, original)
        ids = {w["errata_id"]: w for w in warnings}
        self.assertEqual(len(ids), len(warnings))
        if MUN in ids:
            self.assertEqual(ids[MUN]["matched_chunk_id"], number)
            self.assertIn("муниципальных образований", ids[MUN]["correct_explanation"])
        return ids

    def test_full_chunk_beyond_snippet(self):
        text = "географические, геологические и другие карты " + "x" * 310
        ids = self.check_chunk(text + " государственные " + ITEM + NEXT, 10)
        self.assertEqual(set(ids), {GEO, MUN})

    def test_overlap_with_truncated_first_word(self):
        text = "рственные " + ITEM + NEXT.replace("; *", ";\n*")
        text += " … Также в пункте 4 ст. 1259 ГК РФ дан список объектов авторских прав"
        self.assertEqual(set(self.check_chunk(text, 11)), {P4, MUN})

    def test_complete_list(self):
        text = "государственные " + ITEM + ", " + LAW + NEXT
        for file in (CODE, WIKI):
            self.assertFalse(self.check_chunk(text, 106, file))

    def test_inconclusive_excerpt(self):
        self.assertFalse(self.check_chunk("государственные " + ITEM, 10))

    def test_other_source(self):
        self.assertFalse(self.check_chunk(ITEM + NEXT, 10, "other.txt"))

    @unittest.skipUnless(os.getenv("COURSE_TEST_CHUNKS"), "local corpus not configured")
    def test_course_index(self):
        rule = next(r for r in self.rules if r["id"] == MUN)
        source, = rule["correct_sources"]
        self.assertEqual(source["file"], CODE)
        hits = set()
        verified = False
        with open(os.environ["COURSE_TEST_CHUNKS"], encoding="utf-8-sig") as stream:
            for line in stream:
                c = json.loads(line)
                file, num = c["file"], c["chunk_id"]
                if file == CODE and num == source["chunk_id"]:
                    self.assertIn(LAW, " ".join(c["text"].split()))
                    self.assertNotIn(MUN, self.check_chunk(c["text"], num, file))
                    verified = True
                if file == WIKI:
                    ids = self.check_chunk(c["text"], num)
                    if MUN in ids:
                        hits.add(num)
                    if num in (10, 11):
                        self.assertIn({10: GEO, 11: P4}[num], ids)
        self.assertTrue(verified, "Missing Civil Code source")
        self.assertEqual(hits, {10, 11})


if __name__ == "__main__":
    unittest.main()
