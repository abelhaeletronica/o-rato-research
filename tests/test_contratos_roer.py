import json
import unittest

import indices_historicos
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

    def test_editar_prompt_da_ficha_preserva_registro_da_leitura(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from unittest.mock import Mock, patch
        import prompts_roer as prompts
        from contratos_roer import CAMPOS_FICHA
        from registros_roer import RegistrosRoer

        leitura = dict(natureza_do_trecho="textual", movimento="Movimento",
                       conceitos_estruturantes=["Conceito"], zonas_densas=["Tensão"],
                       referencias=None, palavras_chave=["termo"])
        item = {"texto": "Observação", "partes_referidas": [1]}
        ficha = {campo: [item] for campo in CAMPOS_FICHA} | {"palavras_chave_finais": ["termo"]}
        gerar = Mock(side_effect=[(json.dumps(obj), {"done_reason": "stop"}) for obj in (leitura, ficha)])
        with TemporaryDirectory() as tmp:
            fonte = Path(tmp) / "fonte.md"
            fonte.write_text("Fonte")
            registros = RegistrosRoer(Path(tmp) / "registros", fonte)
            args = ({"requisicao": {}}, {1}, gerar)
            def ler():
                return prompts.pedido_leitura("Obra", 1, 1, "Fonte")
            def fichar():
                return prompts.pedido_ficha("Obra", json.dumps(leitura))
            registros.executar("leitura", "parte1", ler(), *args)
            registros.executar("ficha", "ficha_final", fichar(), *args)
            with patch.object(prompts, "TEMPLATE_FICHA_JSON", "Nova instrução. " + prompts.TEMPLATE_FICHA_JSON):
                self.assertTrue(registros.executar("leitura", "parte1", ler(), *args, somente_cache=True)[1])
                with self.assertRaisesRegex(ValueError, "Registro validado indisponível"):
                    registros.executar("ficha", "ficha_final", fichar(), *args, somente_cache=True)
            self.assertTrue(registros.executar("ficha", "ficha_final", fichar(), *args, somente_cache=True)[1])
            self.assertEqual(gerar.call_count, 2)

    def test_percurso_estruturado_completo(self):
        from pathlib import Path
        import sqlite3
        from tempfile import TemporaryDirectory
        from unittest.mock import patch
        import roer
        from contratos_roer import CAMPOS_CONDENSACAO, CAMPOS_FICHA

        partes = ["texto da parte " + str(n) for n in range(1, 5)]
        leitura = dict(natureza_do_trecho="textual", movimento="Movimento",
                       conceitos_estruturantes=["Conceito"], zonas_densas=["Tensão"],
                       referencias=None, palavras_chave=["termo"])
        item = {"texto": "Observação", "partes_referidas": [1]}
        ficha = {campo: [item] for campo in CAMPOS_FICHA} | {"palavras_chave_finais": ["global"]}

        def responder(prompt, esquema, requisicao, *, etapa, **kwargs):
            if etapa.startswith("leitura"):
                obj = leitura
            elif etapa.startswith("condensacao"):
                grupo = [3, 4] if etapa.endswith("g2") else [1, 2]
                obj = {campo: [{"texto": "obs", "partes_referidas": grupo}]
                       for campo in CAMPOS_CONDENSACAO}
                obj["referencias"] = []
                obj["partes_declaradas"] = grupo
            else:
                obj = ficha
            return json.dumps(obj), {"done": True, "done_reason": "stop"}

        with TemporaryDirectory() as tmp:
            pasta = Path(tmp)
            fonte = pasta / "fonte.md"
            fonte.write_text("---\ntitulo: Fonte\ntags: [origem]\n---\nTexto original")
            db = pasta / "busca.sqlite"
            indices_historicos.preparar_catalogo(db, fonte)
            banco_antes = db.read_bytes()
            kwargs = dict(modelo="qwen3.5:9b", formato_saida="json", sqlite_busca_path=db,
                          ficha_generativa_legada=True)
            with patch.object(roer, "verificar_markdown", return_value=False), \
                    patch.object(roer, "quebrar_em_chunks", return_value=partes), \
                    patch.object(roer, "validar_leitura_parcial", side_effect=AssertionError("parser legado")), \
                    patch.object(roer, "consolidar_unidades", side_effect=AssertionError("síntese legada")), \
                    patch("fluxo_estruturado_roer.gerar", side_effect=responder) as chamadas:
                with patch.object(roer, "gerar_ficha_obsidian", side_effect=ValueError("falha após validar")):
                    falha = roer.processar_documento(fonte, pasta / "fichas", pasta / "leituras", **kwargs)
                self.assertIn("falha após validar", falha["status"])
                self.assertEqual(chamadas.call_count, 5)
                self.assertEqual(db.read_bytes(), banco_antes)
                resultado = roer.processar_documento(fonte, pasta / "fichas", pasta / "leituras",
                                                       **(kwargs | {"formato_saida": "auto"}))
                self.assertEqual(resultado["status"], "ok", resultado)
                self.assertTrue(resultado["indexada"])
                self.assertEqual(chamadas.call_count, 5)
                self.assertFalse((pasta / "inventarios-documentais").exists())
                partes, _, _ = roer.carregar_leitura_bruta_processada(pasta / "leituras" / "LEITURA_fonte.md")
                self.assertEqual(len(partes), 4)
                self.assertIn("CONCEITOS-ESTRUTURANTES:\n[Parte 1]\n- Conceito", partes[0])
                ficha_path = pasta / "fichas" / "FICHA_fonte.md"
                self.assertIn("global", ficha_path.read_text())
                self.assertFalse((pasta / "vetores").exists())
                resultado = roer.processar_documento(fonte, pasta / "fichas", pasta / "leituras",
                                                       forcar=True, **kwargs)
                self.assertEqual(resultado["status"], "ok", resultado)
                self.assertEqual(chamadas.call_count, 5)
                self.assertFalse((pasta / "vetores").exists())
                ficha_historica = ficha_path.read_bytes()
                sem_forcar = roer.processar_documento(
                    fonte, pasta / "fichas", pasta / "leituras", modo="fichar",
                    **kwargs)
                self.assertIn("pulado", sem_forcar["status"])
                self.assertEqual(ficha_path.read_bytes(), ficha_historica)
                self.assertEqual(chamadas.call_count, 5)
                direta = roer.processar_documento(
                    fonte, pasta / "fichas-diretas", pasta / "leituras", modo="fichar",
                    **(kwargs | {"indexar_sqlite": False}))
                self.assertEqual(direta["status"], "ok", direta)
                self.assertEqual(chamadas.call_count, 5)
                self.assertEqual(chamadas.call_args.kwargs["etapa"], "ficha_final")
                self.assertFalse((pasta / "vetores").exists())
                self.assertEqual(ficha_path.read_bytes(), ficha_historica)
                self.assertIn("estrategia-consolidacao: direta",
                              (pasta / "fichas-diretas/FICHA_fonte.md").read_text())
                fichas_canonicas = [json.loads(p.read_text()) for p in
                                   (pasta / "geracoes-canonicas").rglob("*.json")
                                   if json.loads(p.read_text()).get("identidade", {}).get("etapa") == "ficha_final"]
                self.assertEqual(len(fichas_canonicas), 1)
                self.assertEqual({f["identidade"].get("estrategia_consolidacao")
                                  for f in fichas_canonicas}, {"direta"})
                auto = roer.processar_documento(
                    fonte, pasta / "fichas-auto", pasta / "leituras", "qwen3.5:9b",
                    formato_saida="json", provedor_ficha="openai",
                    ficha_generativa_legada=True,
                    modelo_consolidacao="gpt-6.1-terra", modo="fichar",
                    indexar_sqlite=False,
                    orcamento_ficha_openai=16000)
                self.assertEqual(auto["status"], "ok", auto)
                self.assertIn("estrategia-consolidacao: direta",
                              (pasta / "fichas-auto/FICHA_fonte.md").read_text())
                self.assertFalse((pasta / "vetores").exists())
            with sqlite3.connect(db) as conn:
                # As quatro partes da leitura não substituem o único recorte da fonte.
                self.assertEqual(conn.execute("SELECT texto FROM chunks").fetchall(), [("Texto original",)])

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
                    formato_saida="auto", think_leitura=False, indexar_sqlite=False,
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

    def test_ponte_markdown_reutiliza_leituras_sem_sintese_antiga(self):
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
                    ficha_generativa_legada=True,
                    indexar_sqlite=False,
                )

            with patch.object(roer, "verificar_markdown", return_value=False), \
                    patch.object(roer, "quebrar_em_chunks", return_value=partes), \
                    patch.object(roer, "resumir_chunk", return_value=("Leitura histórica", [])) as leitura, \
                    patch.object(roer, "consolidar_unidades", side_effect=AssertionError("síntese antiga")) as sintese, \
                    patch("fluxo_estruturado_roer.gerar", return_value=(json.dumps(ficha), {})) as gerar:
                self.assertEqual(retomar()["status"], "ok")
                sintese.assert_not_called()
                self.assertEqual(leitura.call_count, 4)
                self.assertTrue(all(c.kwargs["somente_cache"] for c in leitura.call_args_list))
                self.assertEqual(gerar.call_count, 1)
                self.assertEqual(gerar.call_args.kwargs["etapa"], "ficha_final")
                material = gerar.call_args.args[0]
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
                    indexar_sqlite=False,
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
