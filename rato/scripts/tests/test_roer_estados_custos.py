from contextlib import redirect_stdout, redirect_stderr
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch
import json
import os
import sys

import inferencia_rato
import roer


class EstadosCustosTest(TestCase):
    def test_contabilizacao_falha_depois_do_transporte_sem_novo_post(self):
        resposta = Mock(status_code=200)
        resposta.json.return_value = {"data": [{"index": 0, "embedding": [1]}]}
        post = Mock(return_value=resposta)
        with patch.dict(os.environ, {"OPENAI_API_KEY": "fixture"}):
            with self.assertRaisesRegex(RuntimeError, "contabilização"):
                inferencia_rato.openai_embeddings_lote(
                    ["texto"], "fake", post_fn=post, sleep_fn=Mock(),
                    ao_registrar=Mock(side_effect=RuntimeError("contabilização")),
                )
        post.assert_called_once()

    def test_evento_persistido_antes_de_interromper_lote(self):
        with TemporaryDirectory() as tmp:
            pasta = Path(tmp)
            (pasta / "a.md").write_text("Texto")
            (pasta / "b.md").write_text("Texto")
            logs = pasta / "logs"
            argv = ["roer", "--pasta", tmp, "--saida", str(pasta / "saida"), "--leituras",
                    str(pasta / "leituras"), "--logs", str(logs), "--env-file", str(pasta / "nada"),
                    "--sem-embeddings", "--sem-sqlite"]

            def processar(caminho, *args, ctx_execucao):
                if caminho.name == "b.md":
                    raise KeyboardInterrupt
                dados = {"id": "resp-1", "usage": {"input_tokens": 12, "output_tokens": 3}}
                for _ in range(2):
                    roer.registrar_uso_openai(dados, "texto", "gpt-6.1-terra", ctx_execucao=ctx_execucao)
                self.assertEqual(ctx_execucao.uso_openai["chamadas_texto"], 1)
                return {"arquivo": caminho.name, "status": "ok", "estado_integridade": "concluido"}

            with patch.object(sys, "argv", argv), patch.object(roer, "verificar_ollama", return_value=True), \
                    patch.object(roer, "processar_documento", side_effect=processar), \
                    redirect_stdout(StringIO()), redirect_stderr(StringIO()):
                with self.assertRaises(KeyboardInterrupt):
                    roer.main()

            eventos = [json.loads(linha) for linha in (logs / "uso-openai-eventos.jsonl").read_text().splitlines()]
            self.assertEqual(len(eventos), 1)
            self.assertEqual(eventos[0]["resposta_id"], "resp-1")
            self.assertFalse((logs / "uso-openai.jsonl").exists())

    def test_roer_codigos_operacionais(self):
        with TemporaryDirectory() as tmp:
            pasta = Path(tmp)
            (pasta / "a.md").write_text("Texto")
            argv = ["roer", "--pasta", tmp, "--saida", str(pasta / "saida"), "--leituras",
                    str(pasta / "leituras"), "--logs", str(pasta / "logs"), "--env-file", str(pasta / "nada"),
                    "--sem-embeddings", "--sem-sqlite"]
            for estado, esperado in (("concluido", 0), ("pulado", 0), ("incompleto", 1), ("requer_revisao", 1)):
                resultado = {"arquivo": "a.md", "status": "ok" if estado == "concluido" else estado, "estado_integridade": estado}
                with self.subTest(estado=estado), patch.object(sys, "argv", argv), \
                        patch.object(roer, "verificar_ollama", return_value=True), \
                        patch.object(roer, "processar_documento", return_value=resultado), \
                        redirect_stdout(StringIO()), redirect_stderr(StringIO()):
                    self.assertEqual(roer.main(), esperado)
            with patch.object(sys, "argv", argv), patch.object(roer, "verificar_ollama", return_value=False):
                self.assertEqual(roer.main(), 2)
            with patch.object(sys, "argv", argv + ["--arquivo", "ausente"]), redirect_stderr(StringIO()):
                with self.assertRaises(SystemExit) as erro:
                    roer.main()
                self.assertEqual(erro.exception.code, 2)

    def test_falha_duravel_nao_conta_a_mesma_resposta_duas_vezes(self):
        ctx = roer.ContextoExecucao(log_eventos_uso=Path("não-escrever"))
        dados = {"id": "resp-1", "usage": {"input_tokens": 7}}
        with patch.object(roer, "anexar_jsonl", side_effect=OSError("erro")), redirect_stderr(StringIO()):
            for _ in range(2):
                roer.registrar_uso_openai(dados, "texto", roer.MODELO_TERRA, ctx_execucao=ctx)
        self.assertEqual(ctx.uso_openai["tokens_entrada"], 7)
        self.assertEqual(ctx.falhas_registro_uso, 1)

    def test_sintese_vazia_falha_pelo_contrato(self):
        with self.assertRaisesRegex(roer.FalhaGeracao, "sem unidades"):
            roer.consolidar_unidades("Título", [], 1, 1, "fake")

    def test_preflight_distingue_leitura_do_derivado_e_verificacao_pdf(self):
        with TemporaryDirectory() as tmp:
            pasta = Path(tmp)
            fonte, leitura, ficha = (pasta / nome for nome in ("fonte.md", "leitura.md", "ficha.md"))
            fonte.write_text("Texto")
            leitura.mkdir()
            with patch.object(roer, "verificar_markdown", side_effect=RuntimeError("PDF fixture")) as pdf:
                _, _, _, erro = roer._verificar_preflight_documento(
                    fonte, leitura, ficha, pasta, "completo", "auto", False,
                )
                self.assertIn("leitura da fonte ou dos derivados", erro["causa"])
                pdf.assert_not_called()
                leitura.rmdir()
                _, _, _, erro = roer._verificar_preflight_documento(
                    fonte, leitura, ficha, pasta, "completo", "auto", False,
                )
                self.assertIn("verificação PDF: PDF fixture", erro["causa"])
