from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
import json

import farejar
import roer


class ConsistenciaIndicesTests(TestCase):
    def setUp(self):
        self.pasta = Path(self.enterContext(TemporaryDirectory()))
        self.banco = self.pasta / "busca.sqlite"
        self.conn = farejar.conectar(self.banco)
        self.addCleanup(self.conn.close)
        self.fonte = self.pasta / "fonte.md"
        self.doc = farejar.Documento(self.fonte, "Fonte", "referencia", "Argila e gesto.", {})
        self.chunks = ["Argila.", "Gesto."]
        self.enterContext(patch.object(farejar, "quebrar_em_chunks", return_value=self.chunks))

    def vetores(self):
        return [r["embedding_json"] for r in self.conn.execute(
            "SELECT embedding_json FROM chunks ORDER BY parte")]

    def indexar(self, modelo="modelo-a"):
        return farejar.inserir_documento(self.conn, self.doc, modelo)

    def test_recupera_apenas_ausentes_ou_invalidos(self):
        with patch.object(farejar, "embedding_ollama", side_effect=[[1, 2], None]):
            self.assertEqual(self.indexar(), "incompleto")
        original = self.vetores()[0]
        self.assertEqual(self.vetores(), [original, None])
        for danificado in (None, "[0, 0]", "[2, 3, 4]"):
            with self.subTest(danificado=danificado):
                self.conn.execute("UPDATE chunks SET embedding_json = ? WHERE parte = 2", (danificado,))
                self.conn.commit()
                with patch.object(farejar, "embedding_ollama", return_value=[3, 4]) as gerar:
                    self.assertEqual(self.indexar(), "atualizado")
                    gerar.assert_called_once_with(self.chunks[1], "modelo-a")
                self.assertEqual(self.vetores(), [original, "[3, 4]"])

    def test_inferencia_cli_antecede_transacao_de_escrita(self):
        from argparse import Namespace

        self.fonte.write_text(self.doc.corpo)

        def gerar(*args):
            self.assertFalse(self.conn.in_transaction)
            return [1, 2]

        with patch.object(farejar, "conectar", return_value=self.conn), \
                patch.object(farejar, "embedding_ollama", side_effect=gerar) as mock:
            farejar.cmd_indexar(Namespace(db=self.banco, pasta=self.pasta, embedding="modelo-a"))
        self.assertEqual(mock.call_count, 2)
        self.assertEqual(self.vetores(), ["[1, 2]", "[1, 2]"])

    def test_nao_persiste_vetor_se_os_chunks_mudam_durante_inferencia(self):
        self.indexar(None)
        self.conn.commit()

        def gerar(*args):
            with farejar.conectar(self.banco) as outro:
                outro.execute("UPDATE chunks SET texto = 'Outro', hash = 'outro' WHERE parte = 2")
            return [1, 2]

        with patch.object(farejar, "embedding_ollama", side_effect=gerar) as mock:
            with self.assertRaisesRegex(RuntimeError, "alterados durante"):
                self.indexar()
        self.assertGreater(mock.call_count, 0)
        self.assertEqual(self.vetores(), [None, None])

    def test_roer_preserva_vetores_iguais_e_recusa_granularidade_distinta(self):
        with patch.object(farejar, "embedding_ollama", return_value=[1, 2]):
            self.indexar()
        self.conn.commit()
        doc = {"caminho": self.fonte, "titulo": "Fonte atualizada", "corpo": self.doc.corpo}
        roer.indexar_chunks_sqlite(doc, self.chunks, self.banco)
        self.assertEqual(self.vetores(), ["[1, 2]", "[1, 2]"])
        antes = list(self.conn.iterdump())
        with self.assertRaisesRegex(RuntimeError, "granularidade"):
            roer.indexar_chunks_sqlite(doc, ["Texto em outro recorte"], self.banco)
        self.assertEqual(list(self.conn.iterdump()), antes)

    def test_modelos_de_mesma_dimensao_nao_se_misturam(self):
        with patch.object(farejar, "embedding_ollama", return_value=[1, 2]):
            self.indexar()
        self.conn.commit()
        antes = list(self.conn.iterdump())
        with patch.object(farejar, "embedding_ollama") as gerar:
            with self.assertRaisesRegex(ValueError, "espaço vetorial"):
                self.indexar("modelo-b")
            gerar.assert_not_called()
        self.assertEqual(list(self.conn.iterdump()), antes)

    def test_metadados_apenas_nao_disparam_recuperacao(self):
        with patch.object(farejar, "embedding_ollama", side_effect=[[1, 2], None]):
            self.assertEqual(self.indexar(), "incompleto")
        self.doc.titulo = "Título novo"
        with patch.object(farejar, "embedding_ollama") as gerar:
            self.assertEqual(self.indexar(), "atualizado")
            gerar.assert_not_called()
        self.assertEqual(self.vetores(), ["[1, 2]", None])
        self.assertEqual(farejar.buscar_textual(self.conn, "novo", 1)[0]["titulo"], "Título novo")

    def test_vetor_historico_sem_espaco_confirmado_nao_e_misturado(self):
        self.indexar(None)
        self.conn.execute("UPDATE chunks SET embedding_json = '[1, 2]' WHERE parte = 1")
        self.conn.commit()
        with patch.object(farejar, "embedding_ollama") as gerar:
            with self.assertRaisesRegex(ValueError, "espaço vetorial"):
                self.indexar()
            gerar.assert_not_called()
        self.assertEqual(self.vetores(), ["[1, 2]", None])

    def test_busca_sqlite_exclui_outro_modelo_de_mesma_dimensao(self):
        with patch.object(farejar, "embedding_ollama", return_value=[1, 2]):
            self.indexar()
            self.assertEqual(len(farejar.buscar_semantica(self.conn, "argila", "modelo-a", 10)), 2)
            self.assertEqual(farejar.buscar_semantica(self.conn, "argila", "modelo-b", 10), [])
