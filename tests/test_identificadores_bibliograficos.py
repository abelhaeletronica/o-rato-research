import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str((Path(__file__).resolve().parents[1] / "rato" / "scripts")))

from identificadores_bibliograficos import (
    analisar_documentos,
    aplicar_plano,
    candidaturas_da_obra,
    criar_schema_identificadores,
    extrair_identificadores,
    identificadores_da_obra,
    obras_por_identificador,
    plano_persistencia,
)


class IdentificadoresBibliograficosTests(unittest.TestCase):
    def test_classes_zonas_e_normalizacao(self):
        texto = """---
title: Artigo
doi: 10.1234/ABC.1
---

DOI: 10.1234/editorial.2

Texto.

## References
Smith. doi:10.9999/citado.3
"""
        candidatos = extrair_identificadores(texto)
        self.assertEqual(
            [(c["valor_normalizado"], c["confianca"], c["papel"]) for c in candidatos],
            [
                ("10.1234/abc.1", "A", "proprio"),
                ("10.1234/editorial.2", "B", "proprio"),
                ("10.9999/citado.3", "C", "citado"),
            ],
        )

    def test_doi_ocr_e_isbn_issn_arxiv(self):
        texto = (
            "DOI: 10.1016/j. jclepro.2022.130630\n"
            "ISBN 978-0-691-16275-1\n"
            "ISBN 978-0-691-16275-2\n"
            "ISSN 2049-3630\n"
            "ISSN 2049-3631\n"
            "arXiv:2502.11225\n"
        )
        candidatos = extrair_identificadores(texto)
        self.assertTrue(any(c["tipo"] == "doi" and c["confianca"] == "E" for c in candidatos))
        self.assertTrue(any(c["tipo"] == "isbn" and c["confianca"] == "B" for c in candidatos))
        self.assertTrue(any(c["tipo"] == "isbn" and c["confianca"] == "E" for c in candidatos))
        self.assertTrue(any(c["tipo"] == "issn" and c["confianca"] == "B" for c in candidatos))
        self.assertTrue(any(c["tipo"] == "issn" and c["confianca"] == "E" for c in candidatos))
        self.assertTrue(any(c["tipo"] == "arxiv" and c["valor_normalizado"] == "2502.11225" for c in candidatos))

    def preparar(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        raiz = Path(tmp.name)
        db = raiz / "teste.sqlite"
        conn = sqlite3.connect(db)
        conn.row_factory = sqlite3.Row
        conn.execute("CREATE TABLE obras (id INTEGER PRIMARY KEY, rato_id TEXT)")
        conn.execute("CREATE TABLE documentos (id INTEGER PRIMARY KEY, caminho TEXT, obra_id INTEGER, papel TEXT)")
        conn.execute("INSERT INTO obras VALUES (1, 'rto_1')")
        conn.execute("INSERT INTO obras VALUES (2, 'rto_2')")
        (raiz / "a.md").write_text("---\ndoi: 10.1234/proprio\n---\nTexto")
        (raiz / "b.md").write_text("DOI: 10.1234/editorial\nTexto")
        (raiz / "c.md").write_text("## References\nDOI: 10.1234/citado")
        conn.execute("INSERT INTO documentos VALUES (10, 'a.md', 1, 'fonte_textual')")
        conn.execute("INSERT INTO documentos VALUES (11, 'b.md', 1, 'fonte_textual')")
        conn.execute("INSERT INTO documentos VALUES (12, 'c.md', 1, 'fonte_textual')")
        conn.commit()
        return conn, raiz

    def test_persistencia_a_b_idempotencia_e_consulta(self):
        conn, raiz = self.preparar()
        criar_schema_identificadores(conn)
        plano = plano_persistencia(conn, analisar_documentos(conn, raiz))
        resultado = aplicar_plano(conn, plano)
        self.assertEqual(resultado["inseridos"], 2)
        self.assertEqual(len(identificadores_da_obra(conn, 1)), 2)
        self.assertEqual(len(candidaturas_da_obra(conn, 1)), 1)
        self.assertEqual(len(obras_por_identificador(conn, "doi", "10.1234/proprio")), 1)
        plano2 = plano_persistencia(conn, analisar_documentos(conn, raiz))
        resultado2 = aplicar_plano(conn, plano2)
        self.assertEqual(resultado2["inseridos"], 0)
        self.assertEqual(conn.execute("SELECT count(*) FROM obra_identificadores").fetchone()[0], 2)
        conn.close()

    def test_identificador_em_obra_diferente_vira_conflito(self):
        conn, raiz = self.preparar()
        criar_schema_identificadores(conn)
        conn.execute(
            """INSERT INTO obra_identificadores
               (obra_id,tipo,valor,valor_normalizado,papel,confianca,status,criado_em,atualizado_em)
               VALUES (2,'doi','10.1234/proprio','10.1234/proprio','proprio','A','ativo','x','x')"""
        )
        conn.commit()
        plano = plano_persistencia(conn, analisar_documentos(conn, raiz))
        conflitos = [x for x in plano["inseriveis"] if x["valor_normalizado"] == "10.1234/proprio"]
        self.assertEqual(conflitos[0]["status"], "conflito")
        aplicar_plano(conn, plano)
        self.assertEqual(
            conn.execute("SELECT count(*) FROM obra_identificadores WHERE status='conflito'").fetchone()[0],
            1,
        )
        conn.close()


if __name__ == "__main__":
    unittest.main()
