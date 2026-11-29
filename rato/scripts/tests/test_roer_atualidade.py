from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
import sys

import roer


class AtualidadeRoerTests(TestCase):
    def setUp(self):
        pasta = self.enterContext(TemporaryDirectory())
        self.raiz = Path(pasta)
        self.fonte = self.raiz / "entrada" / "a" / "intro.md"
        self.fonte.parent.mkdir(parents=True)
        self.fonte.write_text("Fonte inicial")
        self.leituras = self.raiz / "leituras"
        self.fichas = self.raiz / "fichas"
        self.leitura = self.leituras / "LEITURA_intro.md"
        self.ficha = self.fichas / "FICHA_intro.md"
        self.enterContext(patch.object(roer, "verificar_markdown", return_value=False))
        self.enterContext(patch("inventario_documental.preservar_inventario"))
        self.leitor = self.enterContext(patch.object(roer, "resumir_chunk", return_value=("Leitura", [])))
        self.fichador = self.enterContext(patch.object(roer, "consolidar_resumos", return_value=("Ficha", [])))

    def executar(self, fonte=None, **kwargs):
        return roer.processar_documento(fonte or self.fonte, self.fichas, self.leituras, "fake",
                                        gerar_embeddings=False, indexar_sqlite=False, **kwargs)

    def outra_fonte(self):
        outra = self.fonte.parent.parent / "b" / self.fonte.name
        outra.parent.mkdir()
        outra.write_bytes(self.fonte.read_bytes())
        return outra

    def test_fonte_alterada_exige_acao_explicita(self):
        self.assertEqual(self.executar()["status"], "ok")
        anterior = self.ficha.read_bytes()
        self.assertEqual(self.executar()["estado_integridade"], "pulado")
        self.fonte.write_text("Conteúdo alterado")
        for modo in ("completo", "indexar", "fichar"):
            with self.subTest(modo=modo):
                r = self.executar(modo=modo)
                self.assertEqual(r["estado_integridade"], "incompleto")
                self.assertIn("desatualizado", r.get("causa", ""))
                self.assertEqual(self.ficha.read_bytes(), anterior)
        self.leitor.assert_called_once()
        self.assertEqual(self.executar(forcar=True)["status"], "ok")
        meta, _ = roer.extrair_frontmatter(self.ficha.read_text())
        self.assertEqual(meta["fonte-sha256"], roer.sha256_arquivo(self.fonte))

    def test_hash_historico_ausente_e_indeterminado(self):
        self.assertEqual(self.executar()["status"], "ok")
        for derivado in (self.leitura, self.ficha):
            derivado.write_text("\n".join(
                linha for linha in derivado.read_text().splitlines()
                if not linha.startswith("fonte-sha256:")
            ) + "\n")
        r = self.executar()
        self.assertEqual(r["estado_integridade"], "incompleto")
        self.assertIn("indeterminada", r["causa"])
        self.leitor.assert_called_once()

    def test_homonimo_em_execucao_separada_bloqueia_forcar_mesmo_com_hash_igual(self):
        self.assertEqual(self.executar()["status"], "ok")
        anterior = self.ficha.read_bytes()
        r = self.executar(self.outra_fonte(), forcar=True)
        self.assertIn("outra fonte", r.get("causa", ""))
        self.assertEqual(self.ficha.read_bytes(), anterior)
        self.leitor.assert_called_once()

    def test_lote_recursivo_com_homonimos_para_antes_do_provedor(self):
        self.outra_fonte()
        args = ["roer", "--pasta", str(self.fonte.parent.parent), "--recursivo",
                "--saida", str(self.fichas), "--leituras", str(self.leituras),
                "--sem-embeddings", "--sem-sqlite", "--env-file", str(self.raiz / "nada"),
                "--logs", str(self.raiz / "logs")]
        with patch.object(sys, "argv", args), patch.object(roer, "verificar_ollama") as ollama, \
                patch.object(roer, "processar_documento", return_value={
                    "arquivo": "intro.md", "status": "ok", "estado_integridade": "concluido",
                }) as processar:
            with self.assertRaises(SystemExit) as erro:
                roer.main()
        self.assertEqual(erro.exception.code, 2)
        ollama.assert_not_called()
        processar.assert_not_called()

    def test_candidata_em_revisao_preserva_ficha_oficial_e_permite_retomar(self):
        def candidata(*args, ctx_doc, **kwargs):
            ctx_doc.metricas_etapas.append({"etapa": "ficha_final", "aviso": "truncada"})
            return "Candidata", []

        with patch.object(roer, "consolidar_resumos", side_effect=candidata):
            self.assertEqual(self.executar()["estado_integridade"], "requer_revisao")
        self.assertFalse(self.ficha.exists())
        self.assertIn("Candidata", (self.leituras / ".integridade/intro.ficha-candidata.md").read_text())
        self.assertEqual(self.executar()["status"], "ok")
        anterior = self.ficha.read_bytes()
        with patch.object(roer, "consolidar_resumos", side_effect=candidata):
            self.assertEqual(self.executar(forcar=True)["estado_integridade"], "requer_revisao")
        self.assertEqual(self.ficha.read_bytes(), anterior)
        self.assertEqual(self.executar()["status"], "ok")

    def test_homonimo_com_apenas_vetores_publicados_nao_sobrescreve(self):
        import json

        vetores = self.raiz / "vetores"
        vetores.mkdir()
        arquivo = vetores / "intro.jsonl"
        anterior = json.dumps({"caminho": str(self.fonte), "embedding": [1, 2]}) + "\n"
        arquivo.write_text(anterior)
        with patch.object(roer, "chamar_embeddings") as embedding:
            resultado = roer.processar_documento(
                self.outra_fonte(), self.fichas, self.leituras, "fake",
                gerar_embeddings=True, pasta_embeddings=vetores, modelo_embedding="fake",
                indexar_sqlite=False, forcar=True,
            )
        self.assertIn("outra fonte", resultado.get("causa", ""))
        self.assertEqual(arquivo.read_text(), anterior)
        self.leitor.assert_not_called()
        embedding.assert_not_called()

    def test_leitura_desatualizada_bloqueia_fichar_mesmo_com_forcar(self):
        self.assertEqual(self.executar(modo="indexar")["status"], "ok")
        self.fonte.write_text("Fonte alterada")
        r = self.executar(modo="fichar", forcar=True)
        self.assertIn("desatualizado", r.get("causa", ""))
        self.fichador.assert_not_called()
        self.assertFalse(self.ficha.exists())
