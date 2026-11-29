import importlib.util
import io
import inspect
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


SCRIPT = Path(__file__).resolve().parents[1] / "roer.py"
sys.path.insert(0, str(SCRIPT.parent))
SPEC = importlib.util.spec_from_file_location("roer_integridade_under_test", SCRIPT)
roer = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(roer)


LEITURA_VALIDA = (
    "LEITURA-BRUTA:\nMOVIMENTO: [Parte 1] texto.\n"
    "CONCEITOS-ESTRUTURANTES: [Parte 1] conceito.\n"
    "ZONAS-DENSAS: [Parte 1] zona.\nREFERÊNCIAS: [Parte 1] autor.\n"
    "PALAVRAS-CHAVE: ensaio"
)


class Response:
    def __init__(self, payload):
        self.payload = payload

    def raise_for_status(self):
        pass

    def json(self):
        return self.payload


class TestPerfilLocal(unittest.TestCase):
    def test_cli_aplica_perfil_e_preserva_alternativas(self):
        class PedidoCapturado(Exception):
            pass

        with tempfile.TemporaryDirectory() as tmp:
            pasta = Path(tmp)
            (pasta / "ensaio.md").write_text("ensaio")
            base = [
                "roer.py", "--pasta", str(pasta), "--arquivo", "ensaio.md",
                "--saida", str(pasta / "fichas"), "--leituras", str(pasta / "leituras"),
                "--embeddings", str(pasta / "embeddings"), "--sqlite", str(pasta / "banco.sqlite"),
                "--env-file", str(pasta / "inexistente.env"),
            ]
            assinatura = inspect.signature(roer.processar_documento)
            for extras, esperado in (
                ([], ("qwen3.5:9b", "qwen3.5:9b", False, False, False, 0.2)),
                (["--modelo", "qwen3:8b", "--modelo-consolidacao", "qwen3:14b"],
                 ("qwen3:8b", "qwen3:14b", None, None, None, 0.5)),
                (["--think-leitura-ollama", "padrao", "--think-sintese-ollama", "on",
                  "--think-ficha-ollama", "on", "--temperatura-ficha-ollama", "0.3"],
                 ("qwen3.5:9b", "qwen3.5:9b", None, True, True, 0.3)),
            ):
                with self.subTest(extras=extras), patch.object(sys, "argv", base + extras), \
                     patch.object(roer, "verificar_ollama", return_value=True), \
                     patch.object(roer, "MonitorRecursos"), \
                     patch.object(roer, "processar_documento", side_effect=PedidoCapturado) as processar:
                    with self.assertRaises(PedidoCapturado):
                        roer.main()
                    pedido = assinatura.bind(*processar.call_args.args, **processar.call_args.kwargs).arguments
                    campos = ("modelo", "modelo_consolidacao", "think_leitura", "think_sintese",
                              "think_ficha", "temperatura_ficha_ollama")
                    self.assertEqual(tuple(pedido[campo] for campo in campos), esperado)
                    self.assertEqual(pedido["modelo_embedding"], "bge-m3")

    def test_toca_oferece_perfil_local(self):
        import rato_toca

        with patch.object(rato_toca, "cabecalho"), \
             patch.object(rato_toca, "escolher_por_inicial", return_value="completo"), \
             patch.object(rato_toca, "escolher_numerado", return_value="ollama"), \
             patch.object(rato_toca, "perguntar", side_effect=lambda nome, padrao="": padrao), \
             patch.object(rato_toca, "selecionar_arquivo_markdown", return_value="ensaio.md"), \
             patch.object(rato_toca, "adicionar_flag"), patch.object(rato_toca, "rodar") as rodar:
            rato_toca.menu_roer()
        comando = rodar.call_args.args[0]
        for flag, modelo in (("--modelo", "qwen3.5:9b"), ("--modelo-consolidacao", "qwen3.5:9b"),
                             ("--modelo-embedding", "bge-m3")):
            self.assertEqual(comando[comando.index(flag) + 1], modelo)


class TestIntegridade(unittest.TestCase):
    def test_resposta_vazia_com_raciocinio_e_rejeitada(self):
        with self.assertRaisesRegex(roer.FalhaGeracao, "raciocínio interno"):
            roer.validar_texto_modelo(" ", {"thinking": "abc", "done_reason": "length"}, "ollama")

    def test_resposta_truncada_fica_em_revisao(self):
        texto, avisos = roer.validar_texto_modelo("conteúdo", {"done_reason": "length"}, "ollama")
        self.assertEqual(texto, "conteúdo")
        self.assertTrue(avisos)

    def test_openai_incompleto_e_bloqueado(self):
        with self.assertRaises(roer.FalhaGeracao):
            roer.validar_texto_modelo("parcial", {"status": "incomplete"}, "openai")

    def test_sintese_nao_aceita_unidades_vazias(self):
        with self.assertRaises(roer.FalhaGeracao):
            roer.validar_entrada_unidades([("[Parte 1]", " ")])

    def test_marcador_de_cobertura_sem_conteudo_e_rejeitado(self):
        with self.assertRaisesRegex(roer.FalhaGeracao, "PARTES-COBERTAS divergente"):
            roer.verificar_cobertura_sintese([("[Parte 6]", "texto válido")], "[Parte 6]\n")

    def test_openai_valido_em_transporte_simulado(self):
        response = {"status": "completed", "output_text": "leitura", "usage": {
            "input_tokens": 12, "output_tokens": 4, "output_tokens_details": {"reasoning_tokens": 1}}}
        ctx_exec = roer.ContextoExecucao()
        ctx_doc = roer.ContextoDocumento(execucao=ctx_exec)
        with patch.dict("os.environ", {"OPENAI_API_KEY": "mock-key"}), \
             patch.object(roer.requests, "post", return_value=Response(response)):
            self.assertEqual(roer.chamar_openai("prompt", "gpt-6.1-terra", ctx_doc=ctx_doc), "leitura")
        self.assertEqual(ctx_exec.uso_openai["chamadas_texto"], 1)

    def test_openai_incompleto_nao_faz_segunda_chamada(self):
        response = {"status": "incomplete", "output_text": "parcial", "usage": {
            "input_tokens": 12, "output_tokens": 4}, "incomplete_details": {"reason": "max_output_tokens"}}
        ctx_exec = roer.ContextoExecucao()
        ctx_doc = roer.ContextoDocumento(execucao=ctx_exec)
        with tempfile.TemporaryDirectory() as tmp, \
             patch.object(roer, "CACHE_DIR", Path(tmp)), \
             patch.dict("os.environ", {"OPENAI_API_KEY": "mock-key"}), \
             patch.object(roer.requests, "post", return_value=Response(response)) as post:
            with self.assertRaisesRegex(roer.FalhaGeracao, "antes da validação") as erro:
                roer.chamar_openai("prompt", "gpt-6.1-terra", ctx_doc=ctx_doc)
            self.assertEqual(post.call_count, 1)
            self.assertIn("max_output_tokens", roer.descrever_falha_geracao(erro.exception))
            arquivo = Path(erro.exception.registro["resposta_diagnostica"])
            self.assertEqual(arquivo.read_text(), "parcial")
            meta = json.loads(arquivo.with_suffix(".json").read_text())
            self.assertEqual(meta["api"]["incomplete_details"], response["incomplete_details"])
            self.assertFalse(meta["cache_valido"])
            self.assertEqual(list(Path(tmp).glob("*.txt")), [])

    def test_sintese_orcamento_por_rodada_e_retomada(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(roer, "CACHE_DIR", Path(tmp)), \
             patch.object(roer, "chamar_modelo_ficha", side_effect=RuntimeError("simulado")) as gerar:
            parametros = dict(titulo="Título", unidades=[("[Parte 1]", "texto")],
                              grupo_num=1, modelo="modelo", orcamentos_openai=(2500, 4000, 6000))
            for provedor, rodada, esperado in (
                ("openai", 1, 2500), ("openai", 2, 4000), ("openai", 3, 6000),
                ("openai", 4, 6000), ("ollama", 3, 2500),
            ):
                with self.assertRaisesRegex(RuntimeError, "simulado"):
                    roer.consolidar_unidades(**parametros, provedor=provedor, rodada=rodada)
                self.assertEqual(gerar.call_args.kwargs["num_predict"], esperado)
            gerar.reset_mock()
            with self.assertRaisesRegex(roer.FalhaGeracao, "sem cache válido"):
                roer.consolidar_unidades(**parametros, provedor="openai", rodada=2,
                                        retomar_na_rodada=3)
            gerar.assert_not_called()

    def test_publicacao_separa_tags_e_palavras_globais_nos_dois_modos(self):
        globais = ["Nudez", "Inoperatividade", "arquivo"] + [
            f"conceito {i}" for i in range(1, 12)
        ]
        resposta = "\n".join(
            f"{titulo}\nConteúdo [Parte 1]." for titulo in roer.FICHA_TITULOS_OBRIGATORIOS
        ) + "\nPALAVRAS-CHAVE-FINAIS: " + ", ".join(globais + ["NUDEZ"])
        leitura = LEITURA_VALIDA.replace("PALAVRAS-CHAVE: ensaio", "PALAVRAS-CHAVE: profecia, criação")
        with tempfile.TemporaryDirectory() as tmp:
            raiz = Path(tmp)
            fonte = raiz / "fonte.md"
            fonte.write_text(
                "---\ntags: [Arquivo, ARQUIVO, História]\n---\n# Fonte\n\nTexto de teste.",
                encoding="utf-8",
            )
            with patch.object(roer, "CACHE_DIR", raiz / "cache"), \
                 patch.object(roer, "resumir_chunk", return_value=(leitura, ["profecia", "criação"])) as ler, \
                 patch.object(roer, "chamar_modelo_ficha", return_value=resposta):
                for modo in ("completo", "fichar"):
                    with self.subTest(modo=modo):
                        resultado = roer.processar_documento(
                            fonte, raiz / modo, raiz / "leituras", "fake", modo=modo,
                            provedor_ficha="openai", gerar_embeddings=False, indexar_sqlite=False,
                        )
                        self.assertEqual(resultado["estado_integridade"], "concluido", resultado)
                        ficha = (raiz / modo / "FICHA_fonte.md").read_text(encoding="utf-8")
                        meta, corpo = roer.extrair_frontmatter(ficha)
                        self.assertEqual(meta["tags"], ["arquivo", "história"])
                        self.assertEqual(meta["palavras-chave"], globais)
                        self.assertIn("[[arquivo]] [[história]] [[nudez]] [[inoperatividade]]", corpo)
                        self.assertEqual(corpo.count("[[arquivo]]"), 1)
                        self.assertNotIn("[[profecia]]", corpo)
                ler.assert_called_once()
            bruta = raiz / "leituras" / "LEITURA_fonte.md"
            self.assertIn("PALAVRAS-CHAVE: profecia, criação", bruta.read_text(encoding="utf-8"))

    def test_inventario_indexar_fichar_e_repara_conteudo_divergente(self):
        from inventario_documental import consultar_inventario

        resposta = "\n".join(
            f"{titulo}\nConteúdo [Parte 1]." for titulo in roer.FICHA_TITULOS_OBRIGATORIOS
        ) + "\nPALAVRAS-CHAVE-FINAIS: ensaio"
        with tempfile.TemporaryDirectory() as tmp:
            raiz = Path(tmp)
            fonte = raiz / "fonte.md"
            fonte.write_text("# Fonte\n\nTexto de teste.", encoding="utf-8")
            args = (fonte, raiz / "fichas", raiz / "leituras", "fake")
            opcoes = dict(gerar_embeddings=False, indexar_sqlite=False, provedor_ficha="openai")
            with patch.object(roer, "CACHE_DIR", raiz / "cache"), \
                 patch.object(roer, "resumir_chunk", return_value=(LEITURA_VALIDA, ["ensaio"])) as ler, \
                 patch.object(roer, "chamar_modelo_ficha", return_value=resposta) as gerar:
                self.assertEqual(roer.processar_documento(*args, modo="indexar", **opcoes)["status"], "ok")
                gerar.assert_not_called()
                caminho = next((raiz / "inventarios-documentais").glob("*.json"))
                original = json.loads(caminho.read_text())
                self.assertEqual(len(list(consultar_inventario(original, parte=1))), 5)
                adulterado = json.loads(caminho.read_text())
                adulterado["partes"][0]["campos"]["MOVIMENTO"] = "texto divergente"
                caminho.write_text(json.dumps(adulterado))
                self.assertEqual(roer.processar_documento(*args, modo="fichar", **opcoes)["status"], "ok")
                self.assertEqual(json.loads(caminho.read_text()), original)
                ler.assert_called_once()
                gerar.assert_called_once()
                pedido = gerar.call_args.args[0]
                self.assertIn("MATERIAL DE LEITURA:", pedido)
                self.assertIn(LEITURA_VALIDA, pedido)
                self.assertNotIn("INVENTÁRIO DE COBERTURA", pedido)
                self.assertNotIn("METADADOS PRESERVADOS", pedido)

    def test_ficha_persistida_antes_da_montagem_do_markdown(self):
        resposta = "\n".join(
            f"{titulo}\nConteúdo [Parte 1]." for titulo in roer.FICHA_TITULOS_OBRIGATORIOS
        ) + "\nPALAVRAS-CHAVE-FINAIS: ensaio"
        with tempfile.TemporaryDirectory() as tmp:
            raiz = Path(tmp)
            fonte = raiz / "fonte.md"
            fonte.write_text("# Fonte\n\nTexto de teste.", encoding="utf-8")
            saida = raiz / "fichas"
            with patch.object(roer, "CACHE_DIR", raiz / "cache"), \
                 patch.object(roer, "resumir_chunk", return_value=(LEITURA_VALIDA, ["ensaio"])), \
                 patch.object(roer, "chamar_modelo_ficha", side_effect=[resposta]) as inferir:
                opcoes = dict(provedor_ficha="openai", gerar_embeddings=False, indexar_sqlite=False)
                with patch.object(roer, "gerar_ficha_obsidian", side_effect=RuntimeError("montagem falhou")):
                    resultado = roer.processar_documento(fonte, saida, raiz / "leituras", "fake", **opcoes)
                self.assertIn("montagem falhou", resultado["status"])
                self.assertFalse((saida / "FICHA_fonte.md").exists())
                resultado = roer.processar_documento(fonte, saida, raiz / "leituras", "fake", **opcoes)
                self.assertEqual(resultado["estado_integridade"], "concluido")
                inferir.assert_called_once()

    def test_retomada_ficha_apos_indexacao_parcial_sem_duplicar(self):
        resposta = "FICHA:\n" + "\n".join(
            f"{titulo}\nConteúdo [Parte 1]." for titulo in roer.FICHA_TITULOS_OBRIGATORIOS
        ) + "\nPALAVRAS-CHAVE-FINAIS: ensaio, forma"
        for provedor in ("openai", "ollama"):
            with self.subTest(provedor=provedor), tempfile.TemporaryDirectory() as tmp:
                raiz = Path(tmp)
                fonte = raiz / "fonte.md"
                fonte.write_text("# Fonte\n\nTexto de teste.", encoding="utf-8")
                banco = raiz / "busca.sqlite"
                gerar_embeddings = roer.gerar_embeddings_documento

                def gravar_e_falhar(*args, **kwargs):
                    gerar_embeddings(*args, **kwargs)
                    raise RuntimeError("interrupção após indexar")

                def processar():
                    return roer.processar_documento(
                        fonte, raiz / "fichas", raiz / "leituras", "fake",
                        provedor_ficha=provedor, modelo_embedding="fake",
                        pasta_embeddings=raiz / "embeddings", sqlite_busca_path=banco,
                    )

                respostas = [resposta] if provedor == "openai" else ["inválida", resposta]
                with patch.object(roer, "CACHE_DIR", raiz / "cache"), \
                     patch.object(roer, "resumir_chunk", return_value=(LEITURA_VALIDA, ["ensaio"])), \
                     patch.object(roer, "chamar_modelo_ficha", side_effect=respostas) as inferir, \
                     patch.object(roer, "chamar_embeddings", return_value=[[0.1, 0.2]]):
                    with patch.object(roer, "gerar_embeddings_documento", side_effect=gravar_e_falhar):
                        falha = processar()
                    self.assertIn("interrupção após indexar", falha["status"])
                    entradas = list((raiz / "cache" / "fonte").glob("*.txt"))
                    self.assertEqual(len(entradas), 1)
                    self.assertEqual(json.loads(entradas[0].read_text())["resumo"], resposta)
                    self.assertEqual(processar()["estado_integridade"], "concluido")
                    self.assertEqual(inferir.call_count, len(respostas))

                with roer.sqlite3.connect(banco) as conn:
                    self.assertEqual(conn.execute("SELECT count(*) FROM documentos").fetchone()[0], 3)
                    for tabela in ("chunks", "chunks_fts"):
                        self.assertEqual(conn.execute(f"SELECT count(*) FROM {tabela}").fetchone()[0], 1)
                linhas = (raiz / "embeddings" / "fonte.jsonl").read_text().splitlines()
                self.assertEqual(len(linhas), 1)

    def test_retomada_aceita_orcamento_historico_sem_reescrever_cache(self):
        resposta = (
            "PARTES-COBERTAS:\n[Parte 1]\nRECORRÊNCIAS:\nConceito.\n"
            "RELAÇÕES:\nRelação.\nPASSAGENS-DENSAS:\nPassagem.\n"
            "ZONAS-DE-BAIXA-CONFIANÇA:\nDúvida.\nAUTORES-OBRAS:\nAutor.\n"
            "PALAVRAS-CHAVE-INTERMEDIARIAS:\nensaio"
        )
        ctx_doc = roer.ContextoDocumento(arquivo="doc", execucao=roer.ContextoExecucao())
        with tempfile.TemporaryDirectory() as tmp, patch.object(roer, "CACHE_DIR", Path(tmp)), \
             patch.object(roer, "chamar_modelo_ficha", return_value=resposta) as inferir:
            args = ("Título", [("[Parte 1]", "texto")], 2, 1, "gpt-6.1-terra", "doc", "openai")
            roer.consolidar_unidades(*args, orcamentos_openai=(2500,), ctx_doc=ctx_doc)
            arquivos = {f: f.read_bytes() for f in (Path(tmp) / "doc").glob("*.txt")}
            with self.assertRaisesRegex(roer.FalhaGeracao, "sem cache válido"):
                roer.consolidar_unidades(*args, orcamentos_openai=(2500, 4000), somente_cache_sinteses=True, ctx_doc=ctx_doc)
            ctx_doc.orcamentos_cache_openai = roer.levantar_orcamentos_cache("doc")
            self.assertEqual(roer.consolidar_unidades(
                *args, orcamentos_openai=(2500, 4000), somente_cache_sinteses=True, ctx_doc=ctx_doc,
            ), resposta)
            inferir.assert_called_once()
            self.assertEqual({f: f.read_bytes() for f in (Path(tmp) / "doc").glob("*.txt")}, arquivos)

    def test_think_ollama_separa_cache_e_registra_payload(self):
        base = ("ollama", "qwen3.5:9b", "sintese_intermediaria")
        opcoes = dict(num_predict=2500, num_ctx=16384, temperature=0.2)
        assinaturas = [roer.assinatura_chamada(*base, **opcoes, think=think)
                       for think in (None, False, True)]
        self.assertNotIn("think", assinaturas[0]["requisicao"])
        self.assertEqual(assinaturas[0]["requisicao"]["thinking_mode"], "backend_default")
        self.assertEqual(len({roer.hash_chunk("texto", base[1], "pedido", s)
                              for s in assinaturas}), 3)
        ctx_doc = roer.ContextoDocumento(execucao=roer.ContextoExecucao())
        with patch.object(roer.requests, "post", return_value=Response({
                "response": "texto", "done": True, "done_reason": "stop",
        })) as post:
            for think in (None, False, True):
                roer.chamar_ollama("pedido", base[1], **opcoes, etapa=base[2], think=think, ctx_doc=ctx_doc)
                payload = post.call_args.kwargs["json"]
                registro = ctx_doc.ultima_etapa["parametros"]
                self.assertEqual((payload.get("think"), registro.get("think")), (think, think))
                self.assertEqual(payload["options"], opcoes)

    def test_monitor_indica_metricas_nao_disponiveis(self):
        monitor = roer.MonitorRecursos()
        snapshot = monitor.snapshot()
        self.assertIn("swap_inicial_bytes", snapshot)
        self.assertIn("rss_ollama_runner_max_bytes", snapshot)

    def test_cache_e_invalido_quando_origem_muda(self):
        self.assertNotEqual(roer.hash_chunk("origem A", "modelo", "prompt"),
                            roer.hash_chunk("origem B", "modelo", "prompt"))

    def test_resposta_vazia_ollama_nao_pode_ser_cacheada(self):
        with patch.object(roer.requests, "post", return_value=Response({"response": "", "thinking": "raciocínio"})), \
             patch.object(roer.time, "sleep"):
            with self.assertRaises(roer.FalhaGeracao):
                roer.chamar_ollama("prompt", "fake", tentativas=1)

    def test_truncamento_na_leitura_bloqueia_indexacao(self):
        with tempfile.TemporaryDirectory() as tmp:
            raiz = Path(tmp)
            fonte = raiz / "fonte.md"
            fonte.write_text("# Fonte\n\nTexto de teste com conteúdo.")

            def leitura_truncada(**kwargs):
                ctx_doc = kwargs["ctx_doc"]
                evento = {"arquivo": fonte.name, "modelo": "fake", "provedor": "ollama",
                          "etapa": "leitura", "aviso": "resposta potencialmente truncada"}
                ctx_doc.metricas_etapas.append(evento)
                ctx_doc.ultima_etapa = evento
                return "leitura parcial", []

            with patch.object(roer, "resumir_chunk", side_effect=leitura_truncada), \
                 patch.object(roer, "indexar_chunks_sqlite") as indexar:
                resultado = roer.processar_documento(
                    fonte, raiz / "fichas", raiz / "leituras", "fake", modo="indexar",
                    sqlite_busca_path=raiz / "production.sqlite", indexar_sqlite=True,
                    gerar_embeddings=False, forcar=True)
            self.assertEqual(resultado["estado_integridade"], "requer_revisao")
            indexar.assert_not_called()
            self.assertFalse((raiz / "production.sqlite").exists())

    def test_leitura_valida_simulada_em_cache_e_imprime_progresso(self):
        resposta = """LEITURA-BRUTA:\nLeitura.\nMOVIMENTO:\n[Parte 1] movimento.\nCONCEITOS-ESTRUTURANTES:\n[Parte 1] conceito.\nZONAS-DENSAS:\n[Parte 1] zona.\nREFERÊNCIAS:\nNenhuma [Parte 1]\nPALAVRAS-CHAVE:\nNão identificado\n"""
        with tempfile.TemporaryDirectory() as tmp:
            old_cache = roer.CACHE_DIR
            roer.CACHE_DIR = Path(tmp)
            saida = io.StringIO()
            try:
                with patch.object(roer, "chamar_modelo_leitura", return_value=resposta), \
                     patch("sys.stdout", saida):
                    primeira = roer.resumir_chunk("origem", "fake", "Título", 1, 1, "doc")
                    segunda = roer.resumir_chunk("origem", "fake", "Título", 1, 1, "doc")
                self.assertEqual(primeira, segunda)
                self.assertIn("leitura 1/1: gerada e validada", saida.getvalue())
                self.assertIn("reutilizada do cache", saida.getvalue())
            finally:
                roer.CACHE_DIR = old_cache

    def test_saida_de_contrato_incompleto_identifica_secao_especifica(self):
        with tempfile.TemporaryDirectory() as tmp:
            raiz = Path(tmp)
            fonte = raiz / "fonte.md"
            fonte.write_text("# Fonte\n\nTexto de teste.")

            def leitura_invalida(**kwargs):
                raise roer.FalhaGeracao("Seção obrigatória vazia: MOVIMENTO")

            with patch.object(roer, "resumir_chunk", side_effect=leitura_invalida), \
                 patch("sys.stdout", io.StringIO()):
                resultado = roer.processar_documento(
                    fonte, raiz / "fichas", raiz / "leituras", "fake", modo="indexar",
                    sqlite_busca_path=raiz / "db.sqlite", indexar_sqlite=False, gerar_embeddings=False,
                    forcar=True)
            self.assertEqual(resultado["estado_integridade"], "incompleto")
            self.assertIn("seção sem conteúdo: MOVIMENTO", resultado["causa"])
            self.assertFalse(resultado["indexada"])
            self.assertFalse((raiz / "db.sqlite").exists())

    def test_retentativa_da_ficha_e_anunciada(self):
        resposta_invalida = "ficha sem títulos"
        saida = io.StringIO()
        with tempfile.TemporaryDirectory() as tmp, patch.object(roer, "CACHE_DIR", Path(tmp)), \
             patch.object(roer, "chamar_modelo_ficha", return_value=resposta_invalida) as chamar, \
             patch("sys.stdout", saida):
            with self.assertRaises(roer.FalhaGeracao):
                roer.consolidar_resumos("Título", ["Leitura válida"], "modelo", provedor_ficha="openai")
        self.assertEqual(chamar.call_count, 1)
        self.assertIn("contrato mínimo não cumprido", saida.getvalue())
        self.assertNotIn("nova tentativa local", saida.getvalue())

    def test_cache_legacy_e_vazio(self):
        with tempfile.TemporaryDirectory() as tmp:
            old = roer.CACHE_DIR
            roer.CACHE_DIR = Path(tmp)
            try:
                folder = Path(tmp) / "doc"
                folder.mkdir()
                (folder / "legacy.txt").write_text(json.dumps({"resumo": "leitura", "palavras_chave": []}))
                assinatura = roer.assinatura_inferencia("ollama", "fake", "leitura", 100, 0.2, 512)
                self.assertIsNone(roer.ler_cache_valido("legacy", "doc", "leitura", assinatura))
                (folder / "vazio.txt").write_text(json.dumps({"status": "ok", "resumo": " "}))
                self.assertIsNone(roer.ler_cache_valido("vazio", "doc", "leitura", assinatura))
            finally:
                roer.CACHE_DIR = old

    def test_cache_isola_parametros_efetivos_de_inferencia(self):
        base = roer.assinatura_inferencia("ollama", "qwen", "leitura", 100, 0.2, 512)
        self.assertNotEqual(base, roer.assinatura_inferencia("ollama", "qwen", "leitura", 101, 0.2, 512))
        self.assertNotEqual(base, roer.assinatura_inferencia("ollama", "qwen", "leitura", 100, 0.3, 512))
        self.assertNotEqual(base, roer.assinatura_inferencia("ollama", "qwen", "leitura", 100, 0.2, 1024))
        self.assertNotEqual(base, roer.assinatura_inferencia("ollama", "qwen", "leitura", 100, 0.2, 512,
                                                            modo_raciocinio="off"))
        self.assertNotEqual(base, roer.assinatura_inferencia("ollama", "qwen", "leitura", 100, 0.2, 512,
                                                            parametros_adicionais={"top_p": 0.8}))
        openai = roer.assinatura_inferencia("openai", "gpt-6.1-terra", "leitura", 100, 0.2, 512)
        self.assertNotIn("temperature", openai["requisicao"])
        self.assertNotIn("num_ctx", openai["requisicao"])
        self.assertNotEqual(openai, roer.assinatura_inferencia(
            "openai", "gpt-6.1-terra", "leitura", 101, 0.2, 512))
        self.assertNotEqual(roer.hash_chunk("x", "qwen", "p", base),
                            roer.hash_chunk("x", "qwen", "p", roer.assinatura_inferencia(
                                "ollama", "qwen", "leitura", 101, 0.2, 512)))

    def test_cache_com_assinatura_diferente_e_rejeitado_sem_alterar_legado(self):
        with tempfile.TemporaryDirectory() as tmp:
            old = roer.CACHE_DIR
            roer.CACHE_DIR = Path(tmp)
            try:
                folder = Path(tmp) / "doc"
                folder.mkdir()
                legacy = folder / "legacy.txt"
                original = json.dumps({"resumo": "histórico"})
                legacy.write_text(original)
                assinatura = roer.assinatura_inferencia("ollama", "fake", "leitura", 100, 0.2, 512)
                self.assertIsNone(roer.ler_cache_valido("legacy", "doc", "leitura", assinatura))
                self.assertEqual(legacy.read_text(), original)
                roer.salvar_cache_valido("nova", {"resumo": "válido"}, "doc", assinatura)
                outra = roer.assinatura_inferencia("ollama", "fake", "leitura", 101, 0.2, 512)
                self.assertIsNone(roer.ler_cache_valido("nova", "doc", "leitura", outra))
                self.assertEqual(roer.ler_cache_valido("nova", "doc", "leitura", assinatura)["resumo"], "válido")
            finally:
                roer.CACHE_DIR = old

    def test_contrato_leitura_parcial_aceita_e_rejeita_formas(self):
        valida = """LEITURA-BRUTA:\n\nMOVIMENTO:\n[Parte 2] Movimento.\nCONCEITOS-ESTRUTURANTES:\n[Parte 2] Conceito.\nZONAS-DENSAS:\n[Parte 2] Passagem.\nREFERÊNCIAS:\nNão identificado [Parte 2]\nPALAVRAS-CHAVE:\nNão identificado\n"""
        roer.validar_leitura_parcial(valida, 2)
        with self.assertRaisesRegex(roer.FalhaGeracao, "Seção obrigatória ausente: LEITURA-BRUTA"):
            roer.validar_leitura_parcial(valida.replace("LEITURA-BRUTA:\n", "", 1), 2)
        with self.assertRaises(roer.FalhaGeracao):
            roer.validar_leitura_parcial(valida.replace("MOVIMENTO:\n[Parte 2] Movimento.", "MOVIMENTO:\n"), 2)
        with self.assertRaises(roer.FalhaGeracao):
            roer.validar_leitura_parcial(valida.replace("[Parte 2] Conceito.", "Conceito."), 2)
        muitas = valida.replace("Não identificado\n", "a, b, c, d, e, f, g, h, i\n")
        self.assertEqual(len(roer.validar_leitura_parcial(muitas, 2)), 9)
        sem_marcadores = muitas.replace("[Parte 2] ", "").replace(" [Parte 2]", "")
        normalizada, termos, ajustes = roer.normalizar_leitura_parcial(sem_marcadores, 2)
        self.assertEqual(normalizada.count("[Parte 2]"), 4)
        self.assertEqual(len(termos), 9)
        self.assertEqual(ajustes["palavras_chave_acima_da_orientacao"]["quantidade"], 9)
        for invalida in (
            sem_marcadores.replace("Movimento.", "[Parte 3] Movimento."),
            sem_marcadores.replace("Movimento.", "[Partes 2–3] Movimento."),
            sem_marcadores.replace("Movimento.", "[Parte ?] Movimento."),
            valida.replace("[Parte 2] Movimento.", "[Parte 2]"),
            valida.replace("MOVIMENTO:\n", ""),
        ):
            with self.subTest(invalida=invalida), self.assertRaises(roer.FalhaGeracao):
                roer.normalizar_leitura_parcial(invalida, 2)

    def test_leitura_normalizada_preserva_original_no_cache(self):
        resposta = LEITURA_VALIDA.replace("[Parte 1] ", "").replace(
            "ensaio", "a, b, c, d, e, f, g, h, i")
        ctx_doc = roer.ContextoDocumento(execucao=roer.ContextoExecucao())
        with tempfile.TemporaryDirectory() as pasta, \
             patch.object(roer, "CACHE_DIR", Path(pasta)), \
             patch.object(roer, "chamar_modelo_leitura", return_value=resposta) as gerar:
            args = ("trecho", "qwen3:8b", "Título", 1, 1, "doc")
            texto, termos = roer.resumir_chunk(*args, ctx_doc=ctx_doc)
            self.assertEqual(roer.resumir_chunk(*args, somente_cache=True, ctx_doc=ctx_doc), (texto, termos))
            gerar.assert_called_once()
            registro = json.loads(next((Path(pasta) / "doc").glob("*.txt")).read_text())
            self.assertEqual(registro["resposta_original"], resposta)
            self.assertEqual(registro["ajustes_leitura"]["marcadores_inseridos"], roer.SECOES_LEITURA_BRUTA[:-1])
            self.assertEqual(registro["palavras_chave"], list("abcdefghi"))

    def test_parser_leitura_aceita_titulos_markdown_equivalentes(self):
        for titulo in ("MOVIMENTO:", "**MOVIMENTO:**", "**MOVIMENTO**:",
                       "### MOVIMENTO", "### **MOVIMENTO**:", "__MOVIMENTO__:"):
            with self.subTest(titulo=titulo):
                texto = f"""LEITURA-BRUTA:\n{titulo}\n[Parte 1] movimento.\nCONCEITOS-ESTRUTURANTES:\n[Parte 1] conceito.\nZONAS-DENSAS:\n[Parte 1] zona.\nREFERÊNCIAS:\nNenhuma [Parte 1]\nPALAVRAS-CHAVE:\nnão identificado\n"""
                roer.validar_leitura_parcial(texto, 1)

    def test_resposta_rejeitada_e_preservada_fora_do_cache_valido(self):
        invalida = """LEITURA-BRUTA:\nMOVIMENTO:\nCONCEITOS-ESTRUTURANTES:\n[Parte 1] conceito.\nZONAS-DENSAS:\n[Parte 1] zona.\nREFERÊNCIAS:\nNenhuma [Parte 1]\nPALAVRAS-CHAVE:\nnão identificado\n"""
        with tempfile.TemporaryDirectory() as tmp:
            old_cache = roer.CACHE_DIR
            roer.CACHE_DIR = Path(tmp)
            try:
                with patch.object(roer, "chamar_modelo_leitura", return_value=invalida):
                    with self.assertRaisesRegex(roer.FalhaGeracao, "Seção obrigatória vazia: MOVIMENTO"):
                        roer.resumir_chunk("origem", "fake", "Título", 1, 1, "doc")
                diag_dir = Path(tmp) / "doc" / ".diagnosticos"
                respostas = list(diag_dir.glob("*.rejeitada.txt"))
                self.assertEqual(len(respostas), 1)
                self.assertEqual(respostas[0].read_text(), invalida)
                metadados = json.loads(respostas[0].with_suffix(".json").read_text())
                self.assertEqual(metadados["etapa"], "leitura")
                self.assertFalse(metadados["cache_valido"])
                self.assertEqual(list((Path(tmp) / "doc").glob("*.txt")), [])
            finally:
                roer.CACHE_DIR = old_cache

    def test_contrato_sintese_intermediaria_e_cobertura(self):
        unidades = [("[Parte 1]", "texto um"), ("[Parte 2]", "texto dois")]
        valida = """PARTES-COBERTAS:\n[Parte 1], [Parte 2]\nRECORRÊNCIAS:\n[Parte 1] recorrência.\nRELAÇÕES:\n[Parte 2] relação.\nPASSAGENS-DENSAS:\n[Parte 1] passagem.\nZONAS-DE-BAIXA-CONFIANÇA:\n[Parte 2] zona.\nAUTORES-OBRAS:\nNenhum citado.\nPALAVRAS-CHAVE-INTERMEDIARIAS:\ntermo um, termo dois\n"""
        roer.validar_sintese_intermediaria(valida, unidades)
        roer.verificar_cobertura_sintese(unidades, valida)
        with self.assertRaises(roer.FalhaGeracao):
            roer.validar_sintese_intermediaria(valida.replace("RELAÇÕES:\n[Parte 2] relação.", "RELAÇÕES:\n"), unidades)
        with self.assertRaises(roer.FalhaGeracao):
            roer.validar_sintese_intermediaria(valida.replace("[Parte 1], [Parte 2]", "[Parte 1]"), unidades)
        marcador_sozinho = valida.replace("[Parte 2] relação.", "[Parte 1] relação.").replace(
            "[Parte 2] zona.", "zona sem marcador.")
        roer.verificar_cobertura_sintese(unidades, marcador_sozinho)
        self.assertTrue(roer.ficha_valida("\n".join(
            f"{titulo}\nTexto [Parte 2]" for titulo in roer.FICHA_TITULOS_OBRIGATORIOS
        ), 46, "termo"))

    def test_contrato_ficha_final_exige_secoes_corpo_e_palavras_chave(self):
        titulos = roer.FICHA_TITULOS_OBRIGATORIOS
        ficha = "\n".join(f"{t}\nconteúdo para {t}" for t in titulos)
        self.assertTrue(roer.ficha_valida(ficha, 0, "termo um, termo dois"))
        self.assertTrue(roer.ficha_valida(
            ficha.replace("conteúdo para **Referências mobilizadas**", "Não identificado")
                 .replace("conteúdo para **Perguntas abertas**", "Nenhuma pergunta"),
            0, "não identificado"))
        self.assertFalse(roer.ficha_valida(ficha.replace("**Riscos de redução**\nconteúdo para **Riscos de redução**", ""),
                                           0, "termo"))
        self.assertFalse(roer.ficha_valida(ficha.replace("conteúdo para **Movimento geral**", ""), 0, "termo"))
        titulos_com_hash = "\n".join(f"### {titulo}\nconteúdo" for titulo in titulos)
        self.assertFalse(roer.ficha_valida(titulos_com_hash, 0, "termo"))
        self.assertFalse(roer.ficha_valida(ficha, 0, None))
        self.assertFalse(roer.ficha_valida(ficha, 0, "termo, , outro"))

    def test_metricas_por_etapa_nao_reutilizam_metricas_globais(self):
        monitor = roer.MonitorRecursos(intervalo=99)
        monitor._guardar_amostra(20.0, 200, 400, 60, [{"name": "em-intervalo"}])
        monitor._guardar_amostra(30.0, 300, 500, 50, [{"name": "fora-intervalo"}])
        no_intervalo = monitor.snapshot_etapa(19.0, 21.0)
        self.assertEqual(no_intervalo["amostras"], 1)
        self.assertEqual(no_intervalo["swap_usado_bytes_max_observado"], 200)
        self.assertEqual(no_intervalo["ollama_ps_observado"], [{"name": "em-intervalo"}])
        sem_amostras = monitor.snapshot_etapa(1.0, 2.0)
        self.assertEqual(sem_amostras["disponibilidade"], "sem_amostras_no_intervalo")
        self.assertIsNone(sem_amostras["rss_ollama_processo_bytes_max_observado"])

    def test_leitura_parcial_nao_descarta_palavra_chave_vazia(self):
        texto = """LEITURA-BRUTA:\nLeitura textual.\nMOVIMENTO:\n[Parte 1] Movimento.\nCONCEITOS-ESTRUTURANTES:\n[Parte 1] Conceito.\nZONAS-DENSAS:\n[Parte 1] Passagem.\nREFERÊNCIAS:\nNenhuma [Parte 1]\nPALAVRAS-CHAVE:\ntermo, , outro\n"""
        with self.assertRaises(roer.FalhaGeracao):
            roer.validar_leitura_parcial(texto, 1)

    def test_diagnostico_de_falha_identifica_causas_concretas(self):
        casos = [
            ("Resposta vazia do modelo (há raciocínio interno)", "resposta vazia"),
            ("Leitura da parte 1 truncada", "limite de geração"),
            ("Seção obrigatória vazia: MOVIMENTO", "seção sem conteúdo"),
            ("Seção obrigatória ausente: MOVIMENTO", "ausente"),
            ("PARTES-COBERTAS divergente: faltantes=[2]", "marcadores de partes"),
        ]
        for mensagem, esperado in casos:
            with self.subTest(mensagem=mensagem):
                self.assertIn(esperado, roer.descrever_falha_geracao(roer.FalhaGeracao(mensagem)))

    def test_diagnostico_da_ficha_nomeia_secao_ausente(self):
        ficha = "\n".join(f"{titulo}\ncorpo" for titulo in roer.FICHA_TITULOS_OBRIGATORIOS)
        sem_secao = ficha.replace("**Riscos de redução**\ncorpo\n", "")
        self.assertEqual(roer.diagnosticar_ficha_invalida(sem_secao, "termo"),
                         "seção obrigatória ausente: Riscos de redução")
        vazia = ficha.replace("**Riscos de redução**\ncorpo", "**Riscos de redução**\n")
        self.assertEqual(roer.diagnosticar_ficha_invalida(vazia, "termo"),
                         "seção sem conteúdo: Riscos de redução")

    def test_mensagem_de_documento_incompleto_explica_retomada(self):
        saida = io.StringIO()
        resultado = {"arquivo": "ensaio.md", "estado_integridade": "incompleto",
                     "etapas_concluidas": ["leitura (cache)"],
                     "etapas_pendentes": ["concluir ficha"],
                     "causa": "seção obrigatória ausente: Movimento geral", "indexada": False}
        with patch("sys.stdout", saida):
            roer.imprimir_resultado_documento(resultado)
        texto = saida.getvalue()
        self.assertIn("Integridade: incompleto", texto)
        self.assertIn("leitura (cache)", texto)
        self.assertIn("Ficha indexada: não", texto)
        self.assertIn("repita o mesmo comando", texto)

    def test_resumo_de_lote_classifica_estados_e_nomes(self):
        resultados = [
            {"arquivo": "ok.md", "status": "ok", "estado_integridade": "concluido"},
            {"arquivo": "falha.md", "status": "INCOMPLETO", "estado_integridade": "incompleto",
             "causa": "seção obrigatória ausente: Movimento geral"},
            {"arquivo": "revisar.md", "status": "INCOMPLETO", "estado_integridade": "requer_revisao",
             "causa": "limite de geração atingido"},
            {"arquivo": "existente.md", "status": "pulado (já existe)", "estado_integridade": "pulado"},
        ]
        resumo = roer.resumo_lote(resultados)
        self.assertEqual(resumo["concluidos"], ["ok.md"])
        self.assertEqual(resumo["incompletos"], ["falha.md"])
        self.assertEqual(resumo["revisao"], ["revisar.md"])
        self.assertEqual(resumo["pulados"], ["existente.md"])
        self.assertIn("ausente", resumo["problemas"][0][1])

    def test_ollama_grava_metadados_sem_conteudo_de_thinking(self):
        ctx_doc = roer.ContextoDocumento(execucao=roer.ContextoExecucao())
        response = {"response": "leitura", "thinking": "segredo", "prompt_eval_count": 9,
                    "eval_count": 3, "done_reason": "stop", "load_duration": 1_000_000_000}
        with patch.object(roer.requests, "post", return_value=Response(response)):
            self.assertEqual(roer.chamar_ollama("prompt", "fake", tentativas=1, ctx_doc=ctx_doc), "leitura")
        registro = ctx_doc.metricas_etapas[-1]
        self.assertEqual(registro["tokens_entrada"], 9)
        self.assertEqual(registro["caracteres_raciocinio"], 7)
        self.assertNotIn("thinking", registro)


if __name__ == "__main__":
    unittest.main()
