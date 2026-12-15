import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

try:
    import numpy as np
except ImportError:
    raise unittest.SkipTest("numpy не установлен: make tools-install")

ROOT = Path(__file__).resolve().parent.parent
TOOLS = ROOT / "tools"
sys.path.insert(0, str(TOOLS))

import rag_api
from corpus_errata import annotate_results, build_chunk_index, load_errata
from rag_index import search_index


def chunks(count):
    return [
        {
            "file": f"file-{i}.txt",
            "topic": "topic",
            "chunk_id": i,
            "text": f"text {i}",
        }
        for i in range(count)
    ]


class SearchTests(unittest.TestCase):
    def test_orders_results_and_filters_topic(self):
        embeddings = np.array(
            [[1.0, 0.0], [0.8, 0.6], [-1.0, 0.0]], dtype=np.float32
        )
        data = chunks(3)
        data[0]["topic"] = "other"

        results = search_index(embeddings, data, [1.0, 0.0], k=2, topic="topic")

        self.assertEqual([result["chunk_id"] for result in results], [1, 2])

    def test_clamps_cosine_before_distance(self):
        embeddings = np.array([[1.0000002, 0.0]], dtype=np.float32)

        result = search_index(embeddings, chunks(1), [1.0, 0.0], k=1)[0]

        self.assertEqual(result["score"], 1.0)
        self.assertEqual(result["annoy_distance"], 0.0)

    def test_rejects_non_positive_k(self):
        with self.assertRaisesRegex(ValueError, "k must be at least 1"):
            search_index(np.eye(2, dtype=np.float32), chunks(2), [1.0, 0.0], k=0)


class ApiTests(unittest.TestCase):
    def test_accepts_makefile_port_argument(self):
        self.assertEqual(rag_api.parse_args(["--port", "8765"]).port, 8765)

    def test_server_uses_makefile_port_argument(self):
        server = mock.Mock()
        with (
            mock.patch.object(rag_api.os.path, "exists", return_value=True),
            mock.patch.object(rag_api, "load"),
            mock.patch.object(
                rag_api, "ThreadingHTTPServer", return_value=server
            ) as server_class,
        ):
            rag_api.main(["--port", "8765"])

        server_class.assert_called_once_with(("127.0.0.1", 8765), rag_api.Handler)
        server.serve_forever.assert_called_once_with()

    def test_response_reports_result_count(self):
        results = [{"chunk_id": 1}, {"chunk_id": 2}]
        with mock.patch.object(rag_api, "search", return_value=results):
            response = rag_api.search_response("query")

        self.assertEqual(response["count"], 2)
        self.assertEqual(response["results"], results)


class ErrataTests(unittest.TestCase):
    ANCHOR = "Также в пункте 4 ст. 1259 ГК РФ дан список объектов авторских прав"
    FULL_TEXT = (
        "Важным вопросом является вопрос о возможности авторского права на персонаж. "
        "Что касается России, то согласно пункту 7 ст. 1259 ГК РФ часть произведения и персонаж "
        "могут быть объектом авторского права. "
        "Также в пункте 4 ст. 1259 ГК РФ дан список объектов авторских прав, в которые входят персонажи, "
        "но только в том случае, если персонаж может быть признан самостоятельным результатом творческого труда автора."
    )
    GK_P4_TEXT = (
        "4. Для возникновения, осуществления и защиты авторских прав не требуется регистрация произведения "
        "или соблюдение каких-либо иных формальностей. В отношении программ для ЭВМ и баз данных возможна регистрация."
    )

    def _record(self, **overrides):
        rec = {
            "id": "ERRATA-1259-WIKI-P4-001",
            "file": "wiki_ru__Авторское_право.txt",
            "chunk_id": 11,
            "anchor": self.ANCHOR,
            "error_description": "П.4 ст.1259 — не список объектов.",
            "correct_explanation": "Перечень видов произведений содержится в п. 1 ст. 1259 ГК РФ, производные и составные произведения указаны в п. 2, отсутствие обязательных формальностей регулируется п. 4, охрана персонажа — п. 7 при соблюдении установленных условий.",
            "correct_sources": [
                {"file": "law__ГК_РФ_часть_IV.txt", "chunk_id": 104, "label": "Ст. 1259 ГК РФ, п.1"},
                {"file": "law__ГК_РФ_часть_IV.txt", "chunk_id": 105, "label": "Ст. 1259 ГК РФ, п.4"},
            ],
            "verified_on": "2026-12-15",
            "status": "active",
        }
        rec.update(overrides)
        return rec

    def test_detects_known_error_on_sample_text(self):
        chunks = [{"file": "texts/wiki_ru__Авторское_право.txt", "chunk_id": 11, "text": self.FULL_TEXT}]
        results = [{"file": "texts/wiki_ru__Авторское_право.txt", "chunk_id": 11, "score": 0.9, "snippet": self.FULL_TEXT[:120]}]
        annotate_results(results, [self._record()], chunks_by_key=build_chunk_index(chunks))
        self.assertIn("warnings", results[0])
        w = results[0]["warnings"][0]
        self.assertEqual(w["errata_id"], "ERRATA-1259-WIKI-P4-001")
        self.assertIn("п. 1 ст. 1259", w["correct_explanation"])
        self.assertEqual(w["correct_sources"][1]["chunk_id"], 105)

    def test_preserves_original_snippet_verbatim(self):
        original = self.FULL_TEXT[:120]
        chunks = [{"file": "wiki_ru__Авторское_право.txt", "chunk_id": 11, "text": self.FULL_TEXT}]
        results = [{"file": "wiki_ru__Авторское_право.txt", "chunk_id": 11, "score": 0.9, "snippet": original}]
        annotate_results(results, [self._record()], chunks_by_key=build_chunk_index(chunks))
        self.assertEqual(results[0]["snippet"], original)
        self.assertIn("warnings", results[0])
        # snippet must not be rewritten
        self.assertTrue(results[0]["snippet"].startswith("Важным вопросом"))

    def test_no_false_positive_on_correct_gk_p4(self):
        chunks = [{"file": "law__ГК_РФ_часть_IV.txt", "chunk_id": 105, "text": self.GK_P4_TEXT}]
        results = [{"file": "law__ГК_РФ_часть_IV.txt", "chunk_id": 105, "score": 0.8, "snippet": self.GK_P4_TEXT[:120]}]
        annotate_results(results, [self._record()], chunks_by_key=build_chunk_index(chunks))
        self.assertNotIn("warnings", results[0])

    def test_no_false_positive_on_other_p4_mentions(self):
        # mentions "пункт 4 статьи 1259" but is NOT the known bad anchor text
        text = "В пункте 4 статьи 1259 ГК РФ установлено, что регистрация произведения не требуется."
        chunks = [{"file": "wiki_ru__Авторское_право.txt", "chunk_id": 99, "text": text}]
        results = [{"file": "wiki_ru__Авторское_право.txt", "chunk_id": 99, "score": 0.7, "snippet": text[:120]}]
        annotate_results(results, [self._record()], chunks_by_key=build_chunk_index(chunks))
        self.assertNotIn("warnings", results[0])

    def test_works_when_registry_missing(self):
        results = [{"file": "wiki_ru__Авторское_право.txt", "chunk_id": 11, "score": 0.9, "snippet": "x"}]
        annotate_results(results, [], chunks_by_key={})
        self.assertNotIn("warnings", results[0])
        self.assertEqual(load_errata("/no/such/errata.jsonl"), [])

    def test_handles_multiple_independent_errata(self):
        chunks = [
            {"file": "wiki_ru__Авторское_право.txt", "chunk_id": 11, "text": self.FULL_TEXT},
            {"file": "other.txt", "chunk_id": 2, "text": "Тут есть другая ошибка про срок."},
        ]
        results = [
            {"file": "wiki_ru__Авторское_право.txt", "chunk_id": 11, "score": 0.9, "snippet": self.FULL_TEXT[:120]},
            {"file": "other.txt", "chunk_id": 2, "score": 0.8, "snippet": "Тут есть другая ошибка про срок."},
            {"file": "clean.txt", "chunk_id": 1, "score": 0.7, "snippet": "Нормальный текст."},
        ]
        errata = [
            self._record(),
            self._record(id="ERRATA-OTHER-001", file="other.txt", chunk_id=2, anchor="другая ошибка про срок", correct_explanation="Правильный срок иной.", correct_sources=[{"file":"law.txt","chunk_id":1,"label":"норма"}]),
        ]
        annotate_results(results, errata, chunks_by_key=build_chunk_index(chunks))
        self.assertEqual(results[0]["warnings"][0]["errata_id"], "ERRATA-1259-WIKI-P4-001")
        self.assertEqual(results[1]["warnings"][0]["errata_id"], "ERRATA-OTHER-001")
        self.assertNotIn("warnings", results[2])

    def test_matches_by_anchor_even_if_chunk_id_changed(self):
        # reindex moved content to chunk 99
        chunks = [{"file": "wiki_ru__Авторское_право.txt", "chunk_id": 99, "text": self.FULL_TEXT}]
        results = [{"file": "wiki_ru__Авторское_право.txt", "chunk_id": 99, "score": 0.9, "snippet": self.FULL_TEXT[:120]}]
        annotate_results(results, [self._record(chunk_id=11)], chunks_by_key=build_chunk_index(chunks))
        self.assertIn("warnings", results[0])
        self.assertEqual(results[0]["warnings"][0]["matched_chunk_id"], 99)

    def test_cli_json_includes_warning(self):
        with tempfile.TemporaryDirectory() as td:
            idx = Path(td) / "index"
            idx.mkdir()
            chunks = [{"file": "wiki_ru__Авторское_право.txt", "topic": "t", "chunk_id": 11, "text": self.FULL_TEXT}]
            (idx / "chunks.jsonl").write_text("".join(json.dumps(c, ensure_ascii=False) + "\n" for c in chunks), encoding="utf-8")
            np.save(idx / "embeddings.npy", np.array([[1.0, 0.0]], dtype=np.float32))
            (idx / "config.json").write_text(json.dumps({"model": "m", "dim": 2, "n_chunks": 1}), encoding="utf-8")
            errata_path = Path(td) / "errata.jsonl"
            errata_path.write_text(json.dumps(self._record(), ensure_ascii=False) + "\n", encoding="utf-8")

            env = os.environ.copy()
            env["COURSE_CORPUS_ROOT"] = td
            env["COURSE_INDEX_DIR"] = str(idx)
            env["COURSE_ERRATA_PATH"] = str(errata_path)
            env["PYTHONIOENCODING"] = "utf-8"
            # run as subprocess to exercise CLI wiring
            code = (
                "import sys,types,numpy as np;"
                "m=types.ModuleType('fastembed');"
                "m.TextEmbedding=lambda *a,**k: type('E',(),{'embed':lambda self,x:[np.array([1.,0.],dtype=np.float32)]})();"
                "sys.modules['fastembed']=m;"
                "sys.argv=['rag_search.py','персонаж','-k','1','--json'];"
                "from rag_search import main; raise SystemExit(main())"
            )
            r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, encoding='utf-8', errors='replace', env=env, cwd=str(TOOLS))
        self.assertEqual(r.returncode, 0, (r.stdout or '') + (r.stderr or ''))
        payload = json.loads(r.stdout)
        self.assertEqual(payload["results"][0]["warnings"][0]["errata_id"], "ERRATA-1259-WIKI-P4-001")
        self.assertIn("п. 1 ст. 1259", payload["results"][0]["warnings"][0]["correct_explanation"])
        # snippet preserved (truncated from full text)
        self.assertTrue(payload["results"][0]["snippet"].startswith("Важным вопросом"))

    def test_api_includes_warning(self):
        rag_api._chunks = [{"file": "wiki_ru__Авторское_право.txt", "chunk_id": 11, "text": self.FULL_TEXT}]
        rag_api._errata = [self._record()]
        results = [{"file": "wiki_ru__Авторское_право.txt", "chunk_id": 11, "score": 0.9, "snippet": self.FULL_TEXT[:120]}]
        with mock.patch.object(rag_api, "search", return_value=results):
            response = rag_api.search_response("q")
        self.assertEqual(response["results"][0]["warnings"][0]["errata_id"], "ERRATA-1259-WIKI-P4-001")
        self.assertEqual(response["results"][0]["snippet"], self.FULL_TEXT[:120])
        rag_api._chunks = None
        rag_api._errata = None


    def test_bad_rows_do_not_hide_valid_records(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "registry.jsonl"
            def line(record):
                return (json.dumps(record) + "\n").encode()
            path.write_bytes(
                b"\xef\xbb\xbf" + line(self._record(id="a"))
                + b"\xff\n{bad json}\n"
                + line(self._record(correct_sources=[None]))
                + line(self._record(id="a"))
                + line(self._record(id="disabled", status="inactive"))
                + line(self._record(id="b"))
            )
            with self.assertLogs("corpus_errata", level="WARNING"):
                self.assertEqual([r["id"] for r in load_errata(path)], ["a", "b"])

    def test_repeat_annotation_same_chunk(self):
        records = [self._record(id="a"), self._record(id="b")]
        result = {"file": records[0]["file"], "snippet": self.ANCHOR}
        for _ in range(2):
            annotate_results([result], records)
        self.assertEqual([w["errata_id"] for w in result["warnings"]], ["a", "b"])

    def test_distinct_paths_with_same_name(self):
        item = {"file": "beta/test.txt", "snippet": self.ANCHOR}
        annotate_results([item], [self._record(file="alpha/test.txt")])
        self.assertNotIn("warnings", item)

    def test_actual_registry_and_truncated_snippet(self):
        records = load_errata(ROOT / "errata" / "corpus-errata.jsonl")
        item = {"file": "txt/wiki_ru__Авторское_право.txt", "chunk_id": 11,
                "snippet": "x" * 300, "score": 0.9}
        chunk = dict(item, text="x" * 350 + self.ANCHOR)
        annotate_results([item], records, chunks_by_key=build_chunk_index([chunk]))
        self.assertIn("ERRATA-1259-WIKI-P4-001",
                      [w["errata_id"] for w in item["warnings"]])
        self.assertEqual(item["snippet"], "x" * 300)
        self.assertEqual(item["score"], 0.9)

    def test_api_lookup_reused_across_requests(self):
        record = self._record()
        chunk = {"file": record["file"], "chunk_id": 11, "text": self.FULL_TEXT}
        def results(*args):
            return [dict(file=chunk["file"], chunk_id=11, snippet="short")]
        with (
            mock.patch.multiple(rag_api, _chunks=None, _chunks_by_key=None,
                                _errata=None, _embn=None, _model_name=None),
            mock.patch.object(rag_api, "load_index",
                              return_value=({"model": "m", "dim": 2}, None, [chunk])),
            mock.patch.object(rag_api, "load_errata", return_value=[record]),
            mock.patch.object(rag_api, "build_chunk_index", wraps=build_chunk_index) as build,
            mock.patch.object(rag_api, "search", side_effect=results),
        ):
            rag_api.load()
            for _ in range(2):
                response = rag_api.search_response("test")
                self.assertTrue(response["results"][0]["warnings"])
            build.assert_called_once_with([chunk])


class StatusTests(unittest.TestCase):
    def test_reports_search_backend_and_api(self):
        with tempfile.TemporaryDirectory() as directory:
            corpus = Path(directory)
            (corpus / "index").mkdir()
            (corpus / "index" / "config.json").write_text(
                json.dumps({"n_chunks": 3, "n_files": 2}), encoding="utf-8"
            )
            env = os.environ.copy()
            env["COURSE_CORPUS_ROOT"] = str(corpus)

            result = subprocess.run(
                [sys.executable, str(TOOLS / "status.py")],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=env,
                check=False,
            )

        self.assertEqual(result.returncode, 0)
        self.assertIn("backend: exact-cosine", result.stdout)
        self.assertIn("RAG-API", result.stdout)


if __name__ == "__main__":
    unittest.main()
