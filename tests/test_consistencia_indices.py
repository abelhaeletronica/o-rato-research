"""Regressões da consolidação: vetores SQLite são históricos e somente legíveis."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import arrumar
import farejar
import indices_historicos
import roer


class ConsistenciaIndicesTests(TestCase):
    def setUp(self):
        self.pasta = Path(self.enterContext(TemporaryDirectory()))
        self.banco = self.pasta / "busca.sqlite"
        self.conn = farejar.conectar(self.banco)
        self.addCleanup(self.conn.close)
        self.fonte = self.pasta / "fonte.md"
        self.fonte.write_text("# Fonte\n\nArgila e gesto.", encoding="utf-8")
        self.doc = farejar.ler_documento(self.fonte)

    def test_producao_sqlite_legada_recusada_sem_chamar_modelo(self):
        with patch.object(farejar, "embedding_ollama") as modelo:
            with self.assertRaisesRegex(ValueError, "SQLite novos desativados"):
                farejar.inserir_documento(self.conn, self.doc, "bge-m3")
            modelo.assert_not_called()
        self.assertEqual(self.conn.execute("SELECT count(*) FROM chunks").fetchone()[0], 0)

    def test_indice_textual_delega_ao_arrumar(self):
        with patch.object(arrumar, "inserir_documento", wraps=arrumar.inserir_documento) as central:
            self.assertEqual(farejar.inserir_documento(self.conn, self.doc, None), "indexado")
            central.assert_called_once()
        self.conn.commit()
        self.assertEqual(farejar.inserir_documento(self.conn, self.doc, None), "pulado")

    def test_leitura_vetorial_historica_e_isolamento_de_modelo(self):
        farejar.inserir_documento(self.conn, self.doc, None)
        self.conn.execute("UPDATE chunks SET embedding_json=?", (json.dumps([1.0, 0.0]),))
        self.conn.execute("UPDATE documentos SET meta_json=?", (json.dumps({
            "_espaco_vetorial_sqlite": {"provedor": "ollama", "modelo": "bge-m3", "dimensoes": 2}
        }),))
        self.conn.commit()
        with patch.object(farejar, "embedding_ollama", return_value=[1.0, 0.0]):
            self.assertEqual(len(indices_historicos.buscar_semantica(self.conn, "argila", "bge-m3", 5)), 1)
            self.assertEqual(indices_historicos.buscar_semantica(self.conn, "argila", "outro", 5), [])

    def test_vetor_historico_invalidado_quando_o_texto_muda(self):
        farejar.inserir_documento(self.conn, self.doc, None)
        self.conn.execute("UPDATE chunks SET embedding_json='[1.0, 0.0]'")
        self.conn.commit()
        self.fonte.write_text("# Fonte\n\nOutro recorte.", encoding="utf-8")
        self.doc = farejar.ler_documento(self.fonte)
        self.assertEqual(farejar.inserir_documento(self.conn, self.doc, None), "atualizado")
        self.assertIsNone(self.conn.execute("SELECT embedding_json FROM chunks").fetchone()[0])

    def test_recorte_historico_substitui_vetor_obsoleto(self):
        doc = roer.ler_arquivo(self.fonte)
        self.assertFalse(hasattr(roer, "indexar_chunks_sqlite"))
        indices_historicos.indexar_chunks_sqlite(doc, [doc["corpo"]], self.banco)
        self.conn.execute("UPDATE chunks SET embedding_json='[1.0, 0.0]'")
        self.conn.commit()
        indices_historicos.indexar_chunks_sqlite(doc, ["Outro recorte"], self.banco)
        self.assertIsNone(self.conn.execute("SELECT embedding_json FROM chunks").fetchone()[0])
