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

    def test_resposta_unica_sem_log_e_custo_compartilhado(self):
        import openai_responses
        ctx = roer.ContextoExecucao()
        dados = {"id": "r1", "usage": {"input_tokens": 42, "output_tokens": 4,
                                        "input_tokens_details": {"cached_tokens": 12}}}
        for _ in range(2):
            roer.registrar_uso_openai(dados, "texto", roer.MODELO_TERRA, ctx_execucao=ctx)
        self.assertEqual(ctx.uso_openai["chamadas_texto"], 1)
        self.assertEqual(ctx.uso_openai["tokens_entrada"], 42)
        self.assertEqual(ctx.uso_openai["tokens_entrada_cache"], 12)
        self.assertEqual(ctx.uso_openai["tokens_saida"], 4)
        with patch.object(openai_responses, "anexar_jsonl") as log:
            openai_responses.registrar_chamada(dados, roer.MODELO_TERRA, "teste", 100, 1)
            self.assertEqual(log.call_args.args[1]["custo_estimado_usd"], ctx.custo_texto_usd)
            openai_responses.registrar_chamada({}, roer.MODELO_TERRA, "teste", 100, 2)
            self.assertIsNone(log.call_args.args[1]["custo_estimado_usd"])
        for _ in range(2):
            roer.registrar_uso_openai({}, "texto", roer.MODELO_TERRA, ctx_execucao=ctx)
        self.assertEqual(ctx.uso_openai["chamadas_texto"], 3)

    def test_cli_mesmos_parametros_e_contexto_por_lote(self):
        with TemporaryDirectory() as tmp:
            pasta = Path(tmp)
            for nome in ("a.md", "b.md"):
                (pasta / nome).write_text("Texto")
            base = ["roer.py", "--pasta", tmp, "--saida", str(pasta / "saida"),
                    "--leituras", str(pasta / "leituras"), "--env-file", str(pasta / "nada"),
                    "--logs", str(pasta / "logs"), "--sem-embeddings", "--sem-sqlite",
                    "--formato-geracao", "json", "--contexto-leitura-ollama", "12000",
                    "--somente-cache-leituras", "--think-ficha-ollama", "on"]
            pedidos = []
            for workers in ("1", "2"):
                with (patch.object(sys, "argv", base + ["--workers", workers]),
                      patch.object(roer, "verificar_ollama", return_value=True),
                      patch.object(roer, "MonitorRecursos") as monitor,
                      patch.object(roer, "processar_documento", side_effect=lambda caminho, **kw:
                                   {"arquivo": caminho.name, "status": "ok"}) as processar,
                      redirect_stdout(StringIO()), redirect_stderr(StringIO())):
                    monitor.return_value.start.return_value.close.return_value = {}
                    self.assertEqual(roer.main(), 0)
                    chamadas = processar.call_args_list
                    self.assertCountEqual([c.args[0].name for c in chamadas], ["a.md", "b.md"])
                    self.assertIs(chamadas[0].kwargs["ctx_execucao"], chamadas[1].kwargs["ctx_execucao"])
                    pedidos.append({c.args[0]: {k: v for k, v in c.kwargs.items() if k != "ctx_execucao"}
                                    for c in chamadas})
            self.assertEqual(pedidos[0], pedidos[1])
            self.assertEqual(pedidos[0][pasta / "a.md"]["contexto_leitura_ollama"], 12000)
            self.assertTrue(pedidos[0][pasta / "a.md"]["think_ficha"])

    def test_evento_persistido_antes_de_interromper_lote(self):
        with TemporaryDirectory() as tmp:
            pasta = Path(tmp)
            (pasta / "a.md").write_text("Texto")
            (pasta / "b.md").write_text("Texto")
            logs = pasta / "logs"
            argv = ["roer", "--pasta", tmp, "--saida", str(pasta / "saida"), "--leituras",
                    str(pasta / "leituras"), "--logs", str(logs), "--env-file", str(pasta / "nada"),
                    "--sem-embeddings", "--sem-sqlite"]

            def processar(caminho, *args, ctx_execucao, **kwargs):
                self.assertNotIn("estrategia_consolidacao", kwargs)
                if caminho.name == "b.md":
                    raise KeyboardInterrupt
                dados = {"id": "resp-1", "usage": {"input_tokens": 12, "output_tokens": 3}}
                for _ in range(2):
                    roer.registrar_uso_openai(dados, "texto", "gpt-6.1-terra", ctx_execucao=ctx_execucao)
                self.assertEqual(ctx_execucao.uso_openai["chamadas_texto"], 1)
                return {"arquivo": caminho.name, "status": "ok", "estado_integridade": "concluido"}

            with patch.object(sys, "argv", argv), patch.object(roer, "verificar_ollama", return_value=True), \
                    patch.object(roer, "MonitorRecursos") as monitor, \
                    patch.object(roer, "processar_documento", side_effect=processar), \
                    redirect_stdout(StringIO()), redirect_stderr(StringIO()):
                with self.assertRaises(KeyboardInterrupt):
                    roer.main()

            monitor.return_value.start.return_value.close.assert_called_once_with()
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
            with patch.object(roer, "localizar_pdf", side_effect=RuntimeError("PDF fixture")) as pdf:
                _, _, _, erro = roer._verificar_preflight_documento(
                    fonte, leitura, ficha, pasta, "completo", "auto", False,
                )
                self.assertIn("leitura da fonte ou dos derivados", erro["causa"])
                pdf.assert_not_called()
                leitura.rmdir()
                _, _, _, erro = roer._verificar_preflight_documento(
                    fonte, leitura, ficha, pasta, "completo", "auto", False,
                )
                self.assertIn("origem PDF: PDF fixture", erro["causa"])
