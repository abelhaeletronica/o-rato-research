import json
import unittest

from contratos_roer import render_leitura, validar_objeto


class ContratosRoerTest(unittest.TestCase):
    def test_leitura(self):
        objeto = dict(natureza_do_trecho="textual", movimento="Observação",
                      conceitos_estruturantes=["Conceito"], zonas_densas=["Tensão"],
                      referencias=None, palavras_chave=["termo"])
        self.assertEqual(validar_objeto("leitura", json.dumps(objeto), {3}), objeto)
        self.assertIn("REFERÊNCIAS:\n[Parte 3]\nNão identificado", render_leitura(objeto, 3))
        for mudanca in ({"extra": 1}, {"movimento": " "}, {"zonas_densas": []},
                        {"movimento": "[Parte 4] Contradição"}):
            with self.subTest(mudanca=mudanca), self.assertRaises(ValueError):
                validar_objeto("leitura", json.dumps(objeto | mudanca), {3})

    def test_responses_interrompida_sem_retentativa(self):
        from unittest.mock import patch
        import roer
        import geracao_estruturada_roer

        dados = {"status": "incomplete", "incomplete_details": {"reason": "max_output_tokens"}}
        with patch.object(geracao_estruturada_roer, "solicitar_resposta", return_value=dados) as chamada, \
                patch.object(roer, "registrar_uso_openai"), self.assertRaises(roer.FalhaGeracao) as falha:
            geracao_estruturada_roer.gerar("pedido", {"type": "object"}, {"model": "terra"}, provedor="openai",
                  modelo="terra", etapa="ficha")
        self.assertEqual(chamada.call_count, 1)
        pedido = chamada.call_args.args[0]
        self.assertFalse(pedido["store"])
        self.assertTrue(pedido["text"]["format"]["strict"])
        self.assertEqual(falha.exception.registro["resposta_provedor"], dados)

    def test_registro_independente_do_cache(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from unittest.mock import Mock
        from registros_roer import RegistrosRoer

        objeto = dict(natureza_do_trecho="textual", movimento="Movimento",
                      conceitos_estruturantes=["Conceito"], zonas_densas=["Tensão"],
                      referencias=None, palavras_chave=["termo"])
        with TemporaryDirectory() as tmp:
            pasta = Path(tmp)
            fonte = pasta / "fonte.md"
            fonte.write_text("Fonte")
            chamada = Mock(return_value=(json.dumps(objeto), {"done_reason": "stop"}))
            arquivo = RegistrosRoer(pasta / "registros", fonte)
            args = ("leitura", "parte1", "prompt", {"requisicao": {}}, {1}, chamada)
            primeiro, reutilizado = arquivo.executar(*args)
            self.assertFalse(reutilizado)
            self.assertEqual(arquivo.executar(*args, somente_cache=True), (primeiro, True))
            self.assertEqual(chamada.call_count, 1)

    def test_percurso_estruturado_completo(self):
        from pathlib import Path
        import sqlite3
        from tempfile import TemporaryDirectory
        from unittest.mock import patch
        import roer
        from contratos_roer import CAMPOS_FICHA, CAMPOS_SINTESE

        partes = ["texto da parte " + str(n) for n in range(1, 5)]
        leitura = dict(natureza_do_trecho="textual", movimento="Movimento",
                       conceitos_estruturantes=["Conceito"], zonas_densas=["Tensão"],
                       referencias=None, palavras_chave=["termo"])
        item = {"texto": "Observação", "partes_referidas": [1]}
        ficha = {campo: [item] for campo in CAMPOS_FICHA} | {"palavras_chave_finais": ["global"]}

        def responder(prompt, esquema, requisicao, *, etapa, **kwargs):
            if etapa.startswith("leitura"):
                obj = leitura
            elif etapa.startswith("sintese"):
                grupo = [4] if etapa.endswith("g2") else [1, 2, 3]
                obj = {campo: [{"texto": "observação", "partes_referidas": [grupo[0]]}]
                       for campo in CAMPOS_SINTESE}
                obj.update(partes_declaradas=grupo, palavras_chave=["termo"])
            else:
                obj = ficha
            return json.dumps(obj), {"done": True, "done_reason": "stop"}

        with TemporaryDirectory() as tmp:
            pasta = Path(tmp)
            fonte = pasta / "fonte.md"
            fonte.write_text("---\ntitulo: Fonte\ntags: [origem]\n---\nTexto original")
            db = pasta / "busca.sqlite"
            kwargs = dict(modelo="qwen3.5:9b", formato_saida="json", sqlite_busca_path=db,
                          pasta_embeddings=pasta / "vetores", modelo_embedding="bge-m3")
            with patch.object(roer, "verificar_markdown", return_value=False), \
                    patch.object(roer, "quebrar_em_chunks", return_value=partes), \
                    patch.object(roer, "validar_leitura_parcial", side_effect=AssertionError("parser legado")), \
                    patch.object(roer, "consolidar_unidades", side_effect=AssertionError("síntese legada")), \
                    patch.object(roer, "chamar_embeddings", side_effect=lambda textos, *a: [[1.0, 0.0]] * len(textos)), \
                    patch("fluxo_estruturado_roer.gerar", side_effect=responder) as chamadas:
                with patch.object(roer, "gerar_ficha_obsidian", side_effect=ValueError("falha após validar")):
                    falha = roer.processar_documento(fonte, pasta / "fichas", pasta / "leituras", **kwargs)
                self.assertIn("falha após validar", falha["status"])
                self.assertEqual(chamadas.call_count, 7)
                self.assertFalse(db.exists())
                resultado = roer.processar_documento(fonte, pasta / "fichas", pasta / "leituras",
                                                       **(kwargs | {"formato_saida": "auto"}))
                self.assertEqual(resultado["status"], "ok", resultado)
                self.assertTrue(resultado["indexada"])
                self.assertEqual(chamadas.call_count, 7)
                inventario = next((pasta / "inventarios-documentais").glob("*.json"))
                registros = json.loads(inventario.read_text())["partes"]
                self.assertEqual(len(registros), 4)
                self.assertEqual(registros[0]["campos"]["CONCEITOS-ESTRUTURANTES"], "- Conceito")
                ficha_path = pasta / "fichas" / "FICHA_fonte.md"
                self.assertIn("global", ficha_path.read_text())
                vetor = next((pasta / "vetores").rglob("*.jsonl"))
                self.assertEqual(len(vetor.read_text().splitlines()), 4)
                resultado = roer.processar_documento(fonte, pasta / "fichas", pasta / "leituras",
                                                       forcar=True, **kwargs)
                self.assertEqual(resultado["status"], "ok", resultado)
                self.assertEqual(chamadas.call_count, 7)
                self.assertEqual(len(vetor.read_text().splitlines()), 4)
            with sqlite3.connect(db) as conn:
                self.assertEqual(conn.execute("SELECT count(*) FROM chunks").fetchone()[0], 4)

    def test_pedido_ficha_preserva_material_e_template_declarativo(self):
        from fluxo_estruturado_roer import pedido_ficha

        rotulo = "**Movimento geral**\n{chave_literal}\n"
        resultado = pedido_ficha("Título", rotulo)
        self.assertTrue(resultado.endswith(rotulo + "\n"))
        self.assertIn("movimento_geral:\n", resultado)
        self.assertIn("palavras_chave_finais:\n", resultado)

    def test_rejeicoes_de_sintese_e_ficha(self):
        from contratos_roer import CAMPOS_FICHA, CAMPOS_SINTESE

        item = {"texto": "Observação", "partes_referidas": [1]}
        sintese = {campo: [item] for campo in CAMPOS_SINTESE} | {
            "partes_declaradas": [1], "palavras_chave": ["termo"],
        }
        ficha = {campo: [item] for campo in CAMPOS_FICHA} | {"palavras_chave_finais": ["termo"]}
        casos = [
            ("sintese", sintese | {"partes_declaradas": [2]}, "Cobertura"),
            ("sintese", sintese | {"relacoes": []}, "Conteúdo ausente"),
            ("sintese", sintese | {"relacoes": [item | {"partes_referidas": [2]}]}, "contraditória"),
            ("ficha", {k: v for k, v in ficha.items() if k != "palavras_chave_finais"}, "Contrato"),
            ("ficha", ficha | {"movimento_geral": []}, "Conteúdo ausente"),
            ("ficha", ficha | {"rastros_preservados": [item | {"partes_referidas": []}]}, "sem referência"),
        ]
        for tipo, objeto, causa in casos:
            with self.subTest(tipo=tipo, causa=causa), self.assertRaisesRegex(ValueError, causa):
                validar_objeto(tipo, json.dumps(objeto), {1})

    def test_sintese_zonas_de_baixa_confianca_vazia_e_rejeicoes_estruturais(self):
        from contratos_roer import CAMPOS_SINTESE

        item = {"texto": "Observação", "partes_referidas": [1]}
        sintese = {campo: [item] for campo in CAMPOS_SINTESE} | {
            "partes_declaradas": [1],
            "palavras_chave": ["termo"],
        }
        validada = validar_objeto("sintese", json.dumps(sintese | {"zonas_de_baixa_confianca": []}), {1})
        self.assertEqual(validada["zonas_de_baixa_confianca"], [])

        for caso, objeto, causa in (
            ("ausente", {k: v for k, v in sintese.items() if k != "zonas_de_baixa_confianca"}, "Contrato"),
            ("nulo", sintese | {"zonas_de_baixa_confianca": None}, "Contrato"),
            ("texto_vazio", sintese | {"zonas_de_baixa_confianca": [{"texto": "  ", "partes_referidas": [1]}]}, "Observação vazia"),
            ("parte_invalida", sintese | {"zonas_de_baixa_confianca": [{"texto": "Dúvida [Parte 2]", "partes_referidas": [2]}]}, "contraditória"),
        ):
            with self.subTest(caso=caso), self.assertRaisesRegex(ValueError, causa):
                validar_objeto("sintese", json.dumps(objeto), {1})

    def test_ollama_interrompido_registra_diagnostico_e_integridade(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from unittest.mock import Mock, patch
        import roer
        from contratos_roer import ESQUEMA_LEITURA

        dados = {"done": True, "done_reason": "length", "response": '{"movimento":',
                 "eval_count": 1800, "thinking": "raciocínio parcial"}
        resposta = Mock()
        resposta.json.return_value = dados
        with TemporaryDirectory() as tmp:
            pasta = Path(tmp)
            fonte = pasta / "fonte.md"
            fonte.write_text("Texto")
            with patch.object(roer, "verificar_markdown", return_value=False), \
                    patch.object(roer.requests, "post", return_value=resposta) as post:
                resultado = roer.processar_documento(
                    fonte, pasta / "fichas", pasta / "leituras", "qwen3.5:9b",
                    formato_saida="auto", think_leitura=False, gerar_embeddings=False, indexar_sqlite=False,
                )
                self.assertEqual(post.call_count, 1)
                payload = post.call_args.kwargs["json"]
            self.assertEqual(payload["format"], ESQUEMA_LEITURA)
            self.assertIs(payload["think"], False)
            self.assertIs(payload["stream"], False)
            self.assertEqual(payload["options"], {"num_ctx": 8192, "num_predict": 1800, "temperature": 0.2})
            self.assertEqual(resultado["estado_integridade"], "incompleto")
            relatorio = json.loads((pasta / "leituras/.integridade/fonte.json").read_text())
            evento = relatorio["metricas_etapas"][-1]
            self.assertEqual(evento["etapa"], "leitura_0001")
            self.assertEqual(evento["resposta_provedor"], dados)
            self.assertEqual(evento["texto_bruto"], dados["response"])
            registros = list((pasta / "geracoes-canonicas").rglob("*.json"))
            self.assertEqual(len(registros), 1)
            self.assertEqual(registros[0].parent.name, "diagnosticos")
            self.assertEqual(json.loads(registros[0].read_text())["metadados_erro"]["resposta_provedor"], dados)

    def test_registro_corrompido_bloqueia_reutilizacao(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from unittest.mock import Mock
        from registros_roer import RegistrosRoer

        objeto = dict(natureza_do_trecho="textual", movimento="Movimento",
                      conceitos_estruturantes=["Conceito"], zonas_densas=["Tensão"],
                      referencias=None, palavras_chave=[])
        with TemporaryDirectory() as tmp:
            pasta = Path(tmp)
            fonte = pasta / "fonte.md"
            fonte.write_text("Fonte")
            repositorio = RegistrosRoer(pasta / "registros", fonte)
            gerar = Mock(return_value=(json.dumps(objeto), {"done_reason": "stop"}))
            args = ("leitura", "parte1", "prompt", {"requisicao": {}}, {1}, gerar)
            repositorio.executar(*args)
            destino = next(repositorio.pasta.glob("*.json"))
            registro = json.loads(destino.read_text())
            registro["resultado"]["objeto"]["movimento"] = "Adulterado"
            bruto = json.dumps(registro)
            destino.write_text(bruto)
            with self.assertRaisesRegex(ValueError, "corrompido"):
                repositorio.executar(*args)
            self.assertEqual(destino.read_text(), bruto)
            self.assertEqual(gerar.call_count, 1)

    def test_ponte_markdown_exige_dependencias_e_nao_inventa_atribuicoes(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from unittest.mock import patch
        import roer
        from contratos_roer import CAMPOS_FICHA

        partes = ["texto da parte " + str(n) for n in range(1, 5)]
        item = {"texto": "Observação", "partes_referidas": [1]}
        ficha = {campo: [item] for campo in CAMPOS_FICHA} | {"palavras_chave_finais": ["termo"]}
        with TemporaryDirectory() as tmp:
            pasta = Path(tmp)
            fonte = pasta / "fonte.md"
            fonte.write_text("Texto")

            def retomar():
                return roer.processar_documento(
                    fonte, pasta / "fichas", pasta / "leituras", "qwen3.5:9b",
                    modo="fichar", formato_saida="json", retomar_markdown=True,
                    gerar_embeddings=False, indexar_sqlite=False,
                )

            with patch.object(roer, "verificar_markdown", return_value=False), \
                    patch.object(roer, "quebrar_em_chunks", return_value=partes), \
                    patch.object(roer, "resumir_chunk", return_value=("Leitura histórica", [])) as leitura, \
                    patch.object(roer, "consolidar_unidades", side_effect=roer.FalhaGeracao("sem cache válido")) as sintese, \
                    patch("fluxo_estruturado_roer.gerar", return_value=(json.dumps(ficha), {})) as gerar:
                self.assertIn("sem cache válido", retomar()["status"])
                gerar.assert_not_called()
                self.assertTrue(sintese.call_args.kwargs["somente_cache_sinteses"])
                self.assertIsNotNone(sintese.call_args.kwargs.get("ctx_doc"))
                self.assertEqual(leitura.call_count, 4)
                self.assertTrue(all(c.kwargs["somente_cache"] for c in leitura.call_args_list))
                sintese.side_effect = [
                    "PARTES-COBERTAS:\n[Parte 1], [Parte 2], [Parte 3]\n\nRECORRÊNCIAS:\nProsa",
                    "PARTES-COBERTAS:\n[Parte 4]\n\nRECORRÊNCIAS:\nProsa",
                ]
                self.assertEqual(retomar()["status"], "ok")
                self.assertEqual(gerar.call_count, 1)
                self.assertEqual(gerar.call_args.kwargs["etapa"], "ficha_final")
                material = gerar.call_args.args[0]
                self.assertEqual(material.count('"partes_atribuiveis":[]'), 2)
                self.assertEqual(material.count('"origem":"leitura_markdown_validada"'), 4)

    def test_auto_preserva_leitura_historica_publicada(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from unittest.mock import patch
        import roer

        with TemporaryDirectory() as tmp:
            pasta = Path(tmp)
            fonte = pasta / "fonte.md"
            fonte.write_text("Texto")
            leituras = pasta / "leituras"
            leituras.mkdir()
            (leituras / "LEITURA_fonte.md").write_text(
                f"---\ntipo: leitura-bruta\nfonte-sha256: {roer.sha256_arquivo(fonte)}\n"
                "---\nLeitura histórica"
            )
            with patch.object(roer, "verificar_markdown", return_value=False), \
                    patch.object(roer, "carregar_leitura_bruta_processada",
                                 side_effect=ValueError("adaptador histórico executado")) as carregar, \
                    patch("fluxo_estruturado_roer.gerar") as gerar:
                resultado = roer.processar_documento(
                    fonte, pasta / "fichas", leituras, "qwen3.5:9b", modo="fichar", formato_saida="auto",
                    gerar_embeddings=False, indexar_sqlite=False,
                )
            self.assertIn("adaptador histórico executado", resultado["status"])
            carregar.assert_called_once()
            gerar.assert_not_called()

    def test_publicacao_json_preserva_pontuacao_interna_das_palavras_chave(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        import roer

        with TemporaryDirectory() as tmp:
            fonte = Path(tmp) / "fonte.md"
            fonte.write_text("Texto")
            doc = roer.ler_arquivo(fonte)
            termos = ["M.C. Escher", "M C Escher", "et al.", "p.ex. citado", "questão: hipótese",
                      "termos relevantes separados por vírgula", "ruptura"]
            legado, _ = roer.extrair_frontmatter(roer.gerar_ficha_obsidian(doc, "Ficha", termos, 1, [1]))
            doc["formato_geracao"] = "json_schema"
            publicado = roer.gerar_ficha_obsidian(doc, "Ficha", termos, 1, [1])
            estruturado, _ = roer.extrair_frontmatter(publicado)
        self.assertEqual(legado["palavras-chave"], ["M C Escher", "et al", "ruptura"])
        self.assertEqual(estruturado["palavras-chave"],
                         ["M.C. Escher", "et al", "p.ex. citado", "questão: hipótese", "ruptura"])
        self.assertEqual(estruturado["tags"], legado["tags"])
        self.assertNotIn("[[questão", publicado)
