import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str((Path(__file__).resolve().parents[1] / "rato" / "scripts")))

from explorar_bibliografia import explorar_bibliografia


class FakeProvider:
    def __init__(self, answers=None, failures=None):
        self.answers = answers or {}
        self.failures = set(failures or [])
        self.calls = []

    def __call__(self, url, params=None):
        self.calls.append((url, params))
        key = (url, tuple(sorted((params or {}).items())))
        if url in self.failures:
            raise RuntimeError("provider indisponível")
        if key in self.answers:
            return self.answers[key]
        for candidate, value in self.answers.items():
            if isinstance(candidate, str) and candidate == url:
                return value
        raise RuntimeError(f"sem fixture para {url}")


def work(doi="10.1234/seed", wid="https://openalex.org/W1", title="Seed"):
    return {
        "id": wid,
        "title": title,
        "doi": "https://doi.org/" + doi,
        "publication_year": 2020,
        "type": "article",
        "authorships": [{"author": {"display_name": "A. Author"}}],
        "primary_location": {"source": {"display_name": "Journal"}},
        "referenced_works": [],
        "related_works": [],
        "cited_by_count": 0,
        "topics": [],
        "concepts": [],
    }


class ExplorarBibliografiaTests(unittest.TestCase):
    def preparar(self, *, doi="10.1234/seed", title="Seed"):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        db = Path(td.name) / "b.sqlite"
        conn = sqlite3.connect(db)
        conn.row_factory = sqlite3.Row
        conn.executescript("""
            CREATE TABLE obras (id INTEGER PRIMARY KEY, rato_id TEXT);
            CREATE TABLE documentos (id INTEGER PRIMARY KEY, titulo TEXT, tipo TEXT, meta_json TEXT);
            CREATE TABLE obra_identificadores (
                id INTEGER PRIMARY KEY, obra_id INTEGER, tipo TEXT, valor TEXT,
                valor_normalizado TEXT, papel TEXT, confianca TEXT, status TEXT
            );
            INSERT INTO obras VALUES (1, 'rto_1');
            INSERT INTO documentos VALUES (10, 'Seed', 'article', '{}');
        """)
        conn.execute("INSERT INTO obra_identificadores VALUES (1,1,'doi',?,?, 'proprio','A','ativo')", (doi, doi))
        conn.commit(); conn.close()
        return db

    def test_openalex_direto_e_somente_leitura(self):
        db = self.preparar()
        fake = FakeProvider({"https://api.openalex.org/works/https%3A%2F%2Fdoi.org%2F10.1234%2Fseed": work()})
        before = sqlite3.connect(db).execute("SELECT count(*) FROM obra_identificadores").fetchone()[0]
        result = explorar_bibliografia(1, db, request_json=fake)
        after = sqlite3.connect(db).execute("SELECT count(*) FROM obra_identificadores").fetchone()[0]
        self.assertEqual(result["resolucao_externa"]["confianca"], "A")
        self.assertEqual(result["resolucao_externa"]["metodo"], "openalex_direto")
        self.assertEqual(before, after)

    def test_fallback_crossref_e_nova_tentativa(self):
        db = self.preparar()
        direct = "https://api.openalex.org/works/https%3A%2F%2Fdoi.org%2F10.1234%2Fseed"
        cross = "https://api.crossref.org/works/10.1234%2Fseed"
        fake = FakeProvider(
            answers={cross: {"message": {"DOI": "10.1234/seed", "title": ["Seed"], "author": [{"family": "Author"}], "published": {"date-parts": [[2020]]}}}},
            failures={direct},
        )
        result = explorar_bibliografia(1, db, request_json=fake)
        self.assertEqual(result["resolucao_externa"]["provedor"], "Crossref")
        self.assertEqual(result["resolucao_externa"]["confianca"], "A")

    def test_sem_identificador(self):
        db = self.preparar()
        conn = sqlite3.connect(db); conn.execute("DELETE FROM obra_identificadores"); conn.commit(); conn.close()
        result = explorar_bibliografia(1, db, request_json=FakeProvider())
        self.assertIn("identificador externo não disponível", result["avisos"])

    def test_related_nao_e_citacao_e_presenca_amb(self):
        db = self.preparar()
        seed = work()
        seed["related_works"] = ["https://openalex.org/W2"]
        related = work(doi="10.5678/other", wid="https://openalex.org/W2", title="Candidate")
        fake = FakeProvider({
            "https://api.openalex.org/works/https%3A%2F%2Fdoi.org%2F10.1234%2Fseed": seed,
            "https://api.openalex.org/works/W2": related,
            ("https://api.openalex.org/works", (('filter', 'cites:W1'), ('per-page', 20))): {"meta": {"count": 0}, "results": []},
        })
        result = explorar_bibliografia(1, db, request_json=fake)
        self.assertEqual(result["related_works"][0]["relacao"], "related_work_openalex")
        self.assertNotEqual(result["related_works"][0]["relacao"], "cita")

    def test_openalex_sem_registro_nao_falha_tudo(self):
        db = self.preparar()
        fake = FakeProvider(failures={"https://api.openalex.org/works/https%3A%2F%2Fdoi.org%2F10.1234%2Fseed", "https://api.crossref.org/works/10.1234%2Fseed"})
        result = explorar_bibliografia(1, db, request_json=fake)
        self.assertEqual(result["resolucao_externa"]["confianca"], "D")
        self.assertEqual(result["referencias"], [])


if __name__ == "__main__":
    unittest.main()
