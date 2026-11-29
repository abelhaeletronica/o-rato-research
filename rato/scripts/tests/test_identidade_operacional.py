import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import farejar
import roer
from identidade_operacional import (
    garantir_schema_identidade,
    criar_obra,
    registrar_documento_derivado,
    resolver_fonte_textual,
)


LEITURA_VALIDA = (
    "LEITURA-BRUTA:\nMOVIMENTO: [Parte 1] texto.\n"
    "CONCEITOS-ESTRUTURANTES: [Parte 1] conceito.\n"
    "ZONAS-DENSAS: [Parte 1] zona.\nREFERÊNCIAS: [Parte 1] autor.\n"
    "PALAVRAS-CHAVE: ensaio"
)


class IdentidadeOperacionalTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = Path(self.tmp.name) / "teste.sqlite"

    def test_schema_legado_e_idempotente(self):
        conn = sqlite3.connect(self.db)
        conn.execute("CREATE TABLE documentos (id INTEGER PRIMARY KEY, caminho TEXT UNIQUE, titulo TEXT, tipo TEXT, hash TEXT, palavras INTEGER, meta_json TEXT, atualizado_em TEXT)")
        garantir_schema_identidade(conn)
        garantir_schema_identidade(conn)
        cols = {r[1] for r in conn.execute("PRAGMA table_info(documentos)")}
        self.assertTrue({"obra_id", "papel", "deriva_de_documento_id", "identidade_status"} <= cols)
        self.assertEqual(conn.execute("SELECT count(*) FROM obras").fetchone()[0], 0)
        conn.close()

    def preparar_cadeia(self):
        conn = farejar.conectar(self.db)
        obra_id, rato_id = criar_obra(conn)
        roer.indexar_chunks_sqlite(
            {"caminho": Path("fonte.md"), "titulo": "Fonte", "corpo": "argila e trabalho coletivo", "obra_id": obra_id, "papel": "fonte_textual"},
            ["argila e trabalho coletivo"], self.db,
        )
        fonte_id = conn.execute("SELECT id FROM documentos WHERE caminho='fonte.md'").fetchone()[0]
        roer.indexar_chunks_sqlite(
            {"caminho": Path("leitura.md"), "titulo": "Leitura", "corpo": "síntese sobre argila", "obra_id": obra_id, "papel": "leitura", "deriva_de_documento_id": fonte_id},
            ["síntese sobre argila"], self.db,
        )
        leitura_id = conn.execute("SELECT id FROM documentos WHERE caminho='leitura.md'").fetchone()[0]
        conn.close()
        return obra_id, rato_id, fonte_id, leitura_id

    def test_resolve_leitura_e_fts_restrito(self):
        obra_id, rato_id, fonte_id, leitura_id = self.preparar_cadeia()
        conn = farejar.conectar(self.db)
        resolvida = resolver_fonte_textual(conn, leitura_id)
        self.assertEqual(resolvida["status"], "resolvida")
        self.assertEqual(resolvida["fonte"]["id"], fonte_id)
        resultado = farejar.buscar_fts_da_fonte(
            conn, {"documento_id": leitura_id, "obra_id": obra_id, "rato_id": rato_id}, "argila"
        )
        self.assertEqual(resultado["proveniencia_status"], "resolvida")
        self.assertTrue(resultado["resultados_fts"])
        self.assertTrue(all(r["caminho"] == "fonte.md" for r in resultado["resultados_fts"]))
        conn.close()

    def test_sem_proveniencia_e_explicita(self):
        conn = farejar.conectar(self.db)
        obra_id, _ = criar_obra(conn)
        roer.indexar_chunks_sqlite(
            {"caminho": Path("sem-fonte.md"), "titulo": "Sem fonte", "corpo": "texto", "obra_id": obra_id, "papel": "leitura"},
            ["texto"], self.db,
        )
        leitura_id = conn.execute("SELECT id FROM documentos WHERE caminho='sem-fonte.md'").fetchone()[0]
        self.assertEqual(resolver_fonte_textual(conn, leitura_id)["status"], "fonte não resolvida")
        sem_id = farejar.resolver_fonte_resultado(conn, {"titulo": "legado"})
        self.assertEqual(sem_id["proveniencia_status"], "fonte não resolvida")
        conn.close()

    def test_jsonl_novo_carrega_identidade_sem_cadeia(self):
        with tempfile.TemporaryDirectory() as pasta:
            doc = {"caminho": Path("fonte.md"), "titulo": "Fonte", "tags": [], "meta": {}, "corpo": "texto", "tamanho": 1,
                   "rato_id": "rto_teste", "obra_id": 7, "documento_id": 8}
            with patch.object(roer, "chamar_embeddings", return_value=[[0.1, 0.2]]):
                saida = roer.gerar_embeddings_documento(doc, ["leitura"], Path(pasta), "modelo", "ollama")
            registro = json.loads(saida.read_text().splitlines()[0])
            self.assertEqual(registro["rato_id"], "rto_teste")
            self.assertEqual(registro["obra_id"], 7)
            self.assertEqual(registro["documento_id"], 8)
            self.assertEqual(registro["papel"], "leitura")
            self.assertNotIn("deriva_de_documento_id", registro)

    def test_fonte_nova_cria_obra_e_reexecucao_preserva(self):
        source = {"caminho": Path("nova-fonte.md"), "titulo": "Nova fonte", "corpo": "argila", "meta": {}}
        roer.indexar_chunks_sqlite(source, ["argila"], self.db)
        conn = farejar.conectar(self.db)
        primeiro = dict(conn.execute("SELECT * FROM documentos").fetchone())
        self.assertIsNotNone(primeiro["obra_id"])
        self.assertEqual(primeiro["papel"], "fonte_textual")
        self.assertEqual(primeiro["identidade_status"], "confirmada")
        rato_id = conn.execute("SELECT rato_id FROM obras WHERE id = ?", (primeiro["obra_id"],)).fetchone()[0]
        roer.indexar_chunks_sqlite(source, ["argila"], self.db)
        depois = conn.execute("SELECT id, obra_id FROM documentos").fetchall()
        self.assertEqual(len(depois), 1)
        self.assertEqual(depois[0][1], primeiro["obra_id"])
        self.assertTrue(rato_id.startswith("rto_"))
        conn.close()

    def test_derivacao_invalida_falha(self):
        conn = farejar.conectar(self.db)
        obra_id, _ = criar_obra(conn)
        with self.assertRaises(ValueError):
            registrar_documento_derivado(
                conn, caminho="leitura.md", titulo="Leitura", corpo="x", obra_id=obra_id,
                papel="leitura", deriva_de_documento_id=999,
            )
        conn.close()

    def test_fluxo_normal_completo_em_fixture(self):
        with tempfile.TemporaryDirectory() as pasta:
            raiz = Path(pasta)
            fonte = raiz / "fonte.md"
            fonte.write_text("# Fonte nova\n\nArgila, vestígio e coordenação coletiva.")
            with patch.object(roer, "resumir_chunk", return_value=(LEITURA_VALIDA, ["ensaio"])), \
                 patch.object(roer, "consolidar_resumos", return_value=("ficha de teste", ["argila"])), \
                 patch.object(roer, "chamar_embeddings", return_value=[[0.1, 0.2]]):
                resultado = roer.processar_documento(
                    fonte, raiz / "fichas", raiz / "leituras", "modelo",
                    pasta_embeddings=raiz / "embeddings", modelo_embedding="modelo",
                    sqlite_busca_path=raiz / "busca.sqlite", modo="completo", forcar=True,
                )
            self.assertEqual(resultado["status"], "ok")
            conn = farejar.conectar(raiz / "busca.sqlite")
            docs = [dict(r) for r in conn.execute(
                "SELECT * FROM documentos ORDER BY id"
            )]
            self.assertEqual([d["papel"] for d in docs], ["fonte_textual", "leitura", "ficha"])
            self.assertEqual(docs[1]["deriva_de_documento_id"], docs[0]["id"])
            self.assertEqual(docs[2]["deriva_de_documento_id"], docs[1]["id"])
            self.assertEqual(len({d["obra_id"] for d in docs}), 1)
            registro = json.loads(next((raiz / "embeddings").glob("*.jsonl")).read_text().splitlines()[0])
            self.assertEqual(registro["documento_id"], docs[1]["id"])
            self.assertEqual(registro["obra_id"], docs[1]["obra_id"])
            resolucao = farejar.buscar_fts_da_fonte(conn, registro, "Argila")
            self.assertEqual(resolucao["proveniencia_status"], "resolvida")
            self.assertTrue(all(r["caminho"] == docs[0]["caminho"] for r in resolucao["resultados_fts"]))
            conn.close()


if __name__ == "__main__":
    unittest.main()
