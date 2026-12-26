"""Percurso em terminal simulado, sem rede nem biblioteca pessoal."""

import json
import sys
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str((Path(__file__).resolve().parents[1] / "rato" / "scripts")))
import farejar
import indices_historicos
import rato_toca
from investigacoes import Arquivo, ler, perguntas
from leitor_farejar import Input, Leitor, Select, ligar_perguntas, renderizar


class TestLeitor(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.arquivo = Arquivo(Path(tmp.name))
        self.itens = [
            dict(
                titulo=t,
                parte=1,
                caminho="textos-limpos/obra.md",
                modo_busca="palavras",
                score=1.0,
                texto="Texto " + t,
                evidencia=dict(estado="pista", motivo="Sem vínculo"),
            )
            for t in ["Barro", "Terra", "Matéria"]
        ]
        self.itens[1]["evidencia"] = dict(
            estado="verificado",
            texto="Texto integral",
            linha=3,
            caminho="textos-limpos/obra.md",
            inicio=0,
            fim=14,
            via="teste",
            doc_uid="id",
            fonte_sha256="hash",
            trecho_sha256="literal",
        )

    def test_cartao_preserva_titulo_e_destaca_contexto_da_evidencia(self):
        app = Leitor(self.arquivo)
        app.itens = self.itens
        app.estado = {"selecionados": [], "consulta": "relação com a matéria"}
        item = self.itens[1]
        item["autor_ficha"] = "Autora de teste"
        item["titulo"] = "Título extenso " * 8 + "sem corte"
        original = "introdução " * 80 + "relação com a matéria " + "conclusão " * 80
        item["evidencia"]["texto"] = original
        cartao = app.linha(1).plain
        self.assertIn(item["titulo"], cartao)
        self.assertIn("Autora de teste", cartao)
        self.assertIn("relação com a matéria", " ".join(cartao.split()))
        self.assertNotIn("Texto Terra", cartao)
        self.assertEqual(item["evidencia"]["texto"], original)

    def test_toca(self):
        with (
            patch.object(rato_toca, "escolher", return_value="7"),
            patch.object(rato_toca, "rodar") as cmd,
        ):
            rato_toca.menu_farejar()
            self.assertTrue(cmd.call_args.args[0][-1].endswith("leitor_farejar.py"))

    def test_detalhes(self):
        corpo, extras = renderizar(
            "---\ntipo: teste\n---\n# T\n<details><summary>Ler</summary><p>A &amp; B<br>C</p></details>"
        )
        self.assertIn("[Ler", corpo)
        self.assertNotIn("tipo:", corpo)
        self.assertEqual(extras, [("Ler", "A & B\nC")])
        self.assertEqual(
            perguntas("### Perguntas para novas farejadas\n- Como?\n- Onde?"), ["Como?", "Onde?"]
        )

    def test_links_limitados_a_secao_de_perguntas(self):
        texto = ("- Como?\n### Perguntas para novas farejadas\n\n"
                 "1. **Como?**\n2. Onde [agora]?\n## Registro da busca\n- Como?")
        leitor, questoes = ligar_perguntas(texto)
        self.assertEqual(questoes, perguntas(texto))
        self.assertEqual(questoes, ["Como?", "Onde [agora]?"])
        self.assertIn("1. **[Como?](pergunta-1)**", leitor)
        self.assertIn(r"[Onde \[agora\]?](pergunta-2)", leitor)
        self.assertTrue(leitor.startswith("- Como?"))
        self.assertTrue(leitor.endswith("- Como?"))

    async def test_clique_abre_pergunta_sem_alterar_ficha(self):
        app = Leitor(self.arquivo)
        texto = '### Perguntas para novas farejadas\n\n- Primeira?\n- Como pensar a matéria?'
        registro = dict(id="ficha1", modelo="teste", posicoes=[1], arquivo="farejada-teste.md")
        caminho = self.arquivo.destino / registro["arquivo"]
        caminho.write_text(texto, encoding="utf-8")
        estado = dict(id="busca1", compacta=True, fichas=[registro], busca="hibrida",
                      natureza="originais", limite=12, multivetores=True)
        async with app.run_test(size=(110, 40)) as p:
            app.abrir((estado, []))
            await p.pause()
            links = list(app.query("#pagina MarkdownBulletList MarkdownParagraph"))
            with patch.object(self.arquivo, "buscar", side_effect=ValueError("teste")) as buscar:
                await p.click(links[1], offset=(4, 0))
                campo = app.screen.query_one("#pergunta", Input)
                self.assertEqual(campo.value, "Como pensar a matéria?")
                self.assertTrue(app.screen.query_one("#multivetores", Select).value)
                self.assertFalse(list(app.screen.query("#natureza, #indice")))
                self.assertEqual(app.screen.query_one("#limite", Input).value, "12")
                buscar.assert_not_called()
                campo.value = "Outra pergunta?"
                await p.press("enter")
                await app.workers.wait_for_complete()
                self.assertEqual(buscar.call_args.kwargs["consulta"], "Outra pergunta?")
                self.assertEqual(buscar.call_args.kwargs["origem"], {"busca": "busca1", "ficha": "ficha1"})
                self.assertEqual(caminho.read_bytes(), texto.encode())

    def test_cli_publica_ficha_compacta_legivel_na_toca(self):
        from argparse import Namespace
        from contextlib import chdir
        from fichas_farejar import publicar_farejada

        args = Namespace(cmd="farejar", pasta_saida=Path("fichas/farejadas"),
                         provedor_chat="ollama", provedor_relacoes="ollama",
                         modelo_chat="teste", modelo_relacoes="teste",
                         provedor_embedding="ollama", embedding="bge-m3",
                         originais_integrais=False, modalidade_semantica="leituras",
                         busca="palavras", consulta="Matéria", selecionar=[2],
                         max_chars_relacoes=1600, max_tokens_hipoteses=100, max_tokens_relacoes=100,
                         da_busca=Path("busca.json"))
        with (chdir(self.arquivo.destino),
              patch.object(farejar, "autor_da_passagem", return_value=""),
              patch.object(farejar, "chamar_modelo", return_value="Texto [1]."),
              patch("builtins.print")):
            farejar.guardar_busca(args.da_busca, args, self.itens)
            farejar.executar_farejada(args, "Como fazer?", False,
                                      [dict(self.itens[1], posicao_busca=2)])
            arquivo = Arquivo(args.pasta_saida)
            estado, = arquivo.historico()
            self.assertEqual(estado["consulta"], "Matéria")
            self.assertEqual(estado["pergunta"], "Como fazer?")
            self.assertEqual(estado["selecionados"], [2])
            self.assertEqual((estado["total"], estado["verificados"]), (3, 1))
            ficha, = estado["fichas"]
            texto = arquivo.documento(estado, ficha)
            self.assertIn("Posições correspondentes: 2", texto)
            self.assertEqual(list(args.pasta_saida.iterdir()), [args.pasta_saida / ficha["arquivo"]])
            with self.assertRaises(FileExistsError):
                publicar_farejada(args.pasta_saida, ficha["arquivo"], "duplicada")
            self.assertEqual(arquivo.documento(estado, ficha), texto)

    def test_historico_legacy_preserva_resultados(self):
        with patch.object(farejar, "buscar_por_modo", return_value={"palavras": self.itens[:1]}):
            estado, itens = self.arquivo.buscar("Barro", "palavras")
        pacote = self.arquivo._pacotes[estado["id"]]
        with tempfile.TemporaryDirectory() as tmp:
            arquivo = Arquivo(Path(tmp))
            nome = "farejada-antiga.md"
            estado["fichas"] = [{"id": "anterior", "arquivo": nome, "posicoes": [1]}]
            dados = json.dumps({"estado": estado, "pacote": pacote}, ensure_ascii=False)
            (arquivo.destino / nome).write_text(
                "# Antiga\n\n<!-- farejar-snapshot-v1\n" + dados + "\n-->\n", encoding="utf-8"
            )
            recuperado, resultados = arquivo.abrir(estado["id"])
            self.assertEqual(recuperado, estado)
            self.assertEqual(resultados, itens)
            self.assertEqual(arquivo.antigas(), [])

    def test_comparacao_e_geracao(self):
        lexical, semantico = self.itens[:2]
        modos = {"palavras": [lexical], "conceitual": [semantico]}

        def retomar(args):
            pacote = ler(args.da_busca)
            return args.pergunta, [dict(pacote["resultados"][i - 1], posicao_busca=i)
                                   for i in args.selecionar]

        with (patch.object(farejar, "buscar_por_modo", return_value=modos) as busca,
              patch.object(farejar, "retomar_busca", side_effect=retomar),
              patch.object(farejar, "autor_da_passagem", return_value=""),
              patch.object(farejar, "chamar_qwen", return_value="### Perguntas para novas farejadas\n- Como?")):
            estado, itens = self.arquivo.buscar("Matéria", "todos", provedor="ollama",
                                                limite=5)
            self.assertEqual(estado["natureza"], "originais")
            self.assertEqual(estado["modalidade"], "originais")
            self.assertEqual({r["metodo_pesquisa"] for r in itens},
                             {"palavras", "conceitual", "hibrida"})
            estado["selecionados"] = [i for i, r in enumerate(itens, 1)
                                     if r["titulo"] == lexical["titulo"]]
            self.arquivo.salvar(estado)
            preparados, _ = self.arquivo.preparar(estado)
            self.assertEqual(len(preparados), 1)
            self.assertEqual(set(preparados[0]["metodos_pesquisa"]), {"palavras", "hibrida"})
            conjunta = self.arquivo.gerar(estado)
            self.assertEqual(conjunta["metodo"], "conjunta")
            self.arquivo.gerar_separadas(estado)
            self.assertEqual([r["metodo"] for r in estado["fichas"]],
                             ["conjunta", "palavras", "hibrida"])
            self.assertEqual(len(list(self.arquivo.destino.glob("farejada-*.md"))), 3)

    def test_natureza_semantica_antes_do_limite(self):
        conn = sqlite3.connect(":memory:")
        self.addCleanup(conn.close)
        conn.executescript("""
            CREATE TABLE documentos(id INTEGER, caminho TEXT, hash TEXT);
            CREATE TABLE p6_linhas(documento_id INTEGER, doc_uid TEXT, papel_linha TEXT);
            CREATE TABLE p6_documentos(doc_uid TEXT, natureza TEXT, habitual INTEGER,
                experimental INTEGER, localizacao_estado TEXT, aprovado_sha256 TEXT);
            INSERT INTO documentos VALUES (1,'a','h'),(2,'b','h'),(3,'c','h');
            INSERT INTO p6_linhas VALUES (1,'a','atual'),(2,'b','atual'),(3,'c','atual');
            INSERT INTO p6_documentos VALUES
                ('a','markdown_fonte',1,0,'presente','h'),
                ('b','leitura',1,0,'presente',NULL),
                ('c','ficha',0,0,'presente',NULL);
        """)
        chunks = [dict(documento_id=i, embedding=v, modelo_embedding="m", texto=str(i))
                  for i, v in [(1, [1., 0.]), (2, [.8, .2]), (3, [.9, .1])]]
        with (patch.object(indices_historicos, "carregar_chunks_jsonl", return_value=chunks),
              patch.object(indices_historicos, "enriquecer_resultado_identidade", side_effect=lambda c, r: r)):
            rows = indices_historicos.buscar_semantica_jsonl(Path("."), "q", "m", 1, conn=conn,
                                                  vetor_consulta=[1., 0.], natureza_busca="leituras")
            self.assertEqual([r["documento_id"] for r in rows], [2])
            self.assertEqual(indices_historicos.buscar_semantica_jsonl(
                Path("."), "q", "m", 1, conn=conn, vetor_consulta=[1., 0.],
                natureza_busca="fichas"), [])

    def test_identidade_sem_obra(self):
        app = Leitor(self.arquivo)
        app.estado = {"busca": "palavras"}
        app.itens = [dict(r, titulo="Mesmo título") for r in self.itens]
        self.assertEqual(app.agrupar(range(3)), [0, 1, 2])
        app.itens[2]["doc_uid"] = "id"
        self.assertEqual(app.agrupar(range(3)), [0, 1])

    async def test_expandir_marcar_recolher_busca_historica(self):
        app = Leitor(self.arquivo)
        for i, obra in enumerate([8, 9, 8]):
            self.itens[i].update(obra_id=obra, caminho=f"fonte{i}.md")
        with patch.object(farejar, "buscar_por_modo",
                          return_value={"palavras": self.itens, "conceitual": self.itens}):
            resultado = self.arquivo.buscar("Barro", "hibrida")
        resultado[0].pop("escala")
        async with app.run_test(size=(160, 50)) as p:
            app.abrir(resultado)
            await p.pause()
            self.assertEqual(app.indices, [0, 1])
            filtro = app.query_one("#filtrar")
            self.assertTrue(filtro.display)
            self.assertIn("V · Só originais verificados", str(filtro.label))
            self.assertIn("V filtro", str(app.query_one("#ajuda").content))
            await p.click("#filtrar")
            self.assertTrue(app.filtro)
            self.assertTrue(filtro.has_class("ativo"))
            self.assertEqual(app.indices, [1])
            self.assertIn("Mostrar todos", str(filtro.label))
            await p.press("v", "home")
            self.assertFalse(app.filtro)
            self.assertIn("2 trechos", app.linha(0).plain)
            await p.press("right")
            self.assertEqual(app.indices, [0, 2, 1])
            self.assertEqual(len(app.indices_colunas["conceitual"]), 2)
            await p.press("down", "space", "enter")
            self.assertEqual(app.pos, 2)
            self.assertEqual(app.tela, "trecho")
            self.assertFalse(filtro.display)
            await p.press("escape", "left")
            self.assertEqual(app.indices, [0, 1])
            self.assertEqual(app.pos, 0)
            self.assertEqual(app.estado["selecionados"], [3])
            self.assertIn("1 marcado", app.linha(0).plain)
            await p.press("3", "right")
            self.assertEqual(len(app.indices), 3)
            await p.resize_terminal(92, 40)
            await p.pause()
            self.assertFalse(app.colunas_ativas)
            self.assertEqual(len(app.indices), 3)
            await p.press("left")
            self.assertEqual(len(app.indices), 2)
            await p.press("v")
            self.assertTrue(all(app.itens[i]["obra_id"] == 9 for i in app.indices))
            self.assertIn("Mostrar todos", str(filtro.label))
            await p.click("#filtrar")
            self.assertFalse(app.filtro)
            self.assertEqual(len(app.indices), 2)
            self.assertEqual(app.estado["selecionados"], [3])

    def test_passagens_lineares_e_limite_unitario(self):
        app = Leitor(self.arquivo)
        app.estado = {"busca": "hibrida", "escala": "passagens"}
        app.itens = [dict(i, obra_id=7) for i in self.itens]
        self.assertEqual(app.agrupar(range(3)), [0, 1, 2])
        sem = dict(self.itens[1], score=.9)
        lex = dict(self.itens[1], score_bm25=-2, texto="Outro excerto")
        with patch.object(farejar, "buscar_por_modo",
                          return_value={"conceitual": [sem], "palavras": [lex]}):
            _, itens = self.arquivo.buscar("Barro", "hibrida", limite=1,
                                           escala="documentos", passagens_por_documento=1)
        self.assertEqual(len(itens), 3)
        self.assertEqual(itens[-1]["texto"], sem["texto"])
        self.assertEqual(len(itens[-1]["ranking_documental"]), 2)

    async def test_escala_documental_na_toca_e_na_retomada(self):
        app = Leitor(self.arquivo)
        a, b, c = [dict(self.itens[0], doc_uid=uid, obra_id=7, texto=uid, parte=uid)
                   for uid in "abc"]
        canais = {"conceitual": [a, dict(a, parte="a2"), b, c],
                  "palavras": [dict(b, texto="excerto lexical", parte=None, score_bm25=-2)]}
        with patch.object(farejar, "buscar_por_modo", return_value=canais) as buscar:
            async with app.run_test(size=(110, 40)) as piloto:
                await piloto.press("n", "a")
                seletor = app.screen.query_one("#escala", Select)
                self.assertEqual(seletor.value, "passagens")
                campo = app.screen.query_one("#passagens_por_documento", Input)
                self.assertFalse(campo.display)
                seletor.value = "documentos"
                await piloto.pause()
                self.assertTrue(campo.display)
                campo.value = "2"
                app.screen.query_one("#limite", Input).value = "2"
                await piloto.press("enter")
                await app.workers.wait_for_complete()
                self.assertEqual(buscar.call_args.args[0].passagens_por_documento, 2)
                self.assertEqual(app.estado["escala"], "documentos")
                uid = app.estado["id"]
                self.assertEqual(app.metodo_ativo, "hibrida")
                indices = [i for i, r in enumerate(app.itens) if r["metodo_pesquisa"] == "hibrida"]
                self.assertEqual([app.itens[i]["doc_uid"] for i in indices], list("bbaa"))
                self.assertEqual(len(app.indices), 2)
                self.assertIn("2 passagens", app.linha(app.indices[0]).plain)
                await piloto.press("enter", "down", "down")
                self.assertEqual(app.pos, indices[1])
                self.assertEqual(app.itens[app.pos]["texto"], "excerto lexical")
                await piloto.press("space", "left")
                self.assertEqual(len(app.indices), 2)
                self.assertEqual(app.estado["selecionados"], [indices[1]+1])
                self.assertIn("1 marcada", app.linha(app.indices[0]).plain)
                await piloto.press("down", "right", "down", "space", "left")
                self.assertEqual(app.estado["selecionados"], [indices[1]+1, indices[2]+1])
        estado, itens = self.arquivo.abrir(uid)
        self.assertEqual(estado["passagens_por_documento"], 2)
        self.assertEqual(estado["selecionados"], [indices[1]+1, indices[2]+1])
        self.assertEqual(itens[indices[0]]["ranking_documental"], {"conceitual": 2, "palavras": 1})
        self.assertEqual(itens[indices[0]]["texto"], "b")

    async def test_colunas_e_geracao_direta(self):
        app = Leitor(self.arquivo)
        with patch.object(farejar, "buscar_por_modo",
                          return_value={"palavras": self.itens[:1], "conceitual": self.itens[1:2]}):
            async with app.run_test(size=(110, 40)) as p:
                await p.press("n", "a")
                app.screen.query_one("#busca", Select).value = "todos"
                self.assertFalse(list(app.screen.query("#natureza")))
                await p.press("enter")
                await app.workers.wait_for_complete()
                self.assertEqual(app.estado["natureza"], "originais")
                await p.press("space")
                await p.click("#aba_conceitual")
                self.assertEqual(app.metodo_ativo, "conceitual")
                self.assertTrue(app.colunas_ativas)
                await p.press("space")
                self.assertEqual(len(app.estado["selecionados"]), 3)
                with (patch.object(self.arquivo, "gerar", return_value={"arquivo": "teste"}) as gerar,
                      patch.object(app, "ver_ficha") as abrir):
                    await p.press("g", "n")
                    gerar.assert_not_called()
                    self.assertEqual(len(app.estado["selecionados"]), 3)
                    await p.press("g", "escape")
                    gerar.assert_not_called()
                    await p.press("g", "s")
                    await app.workers.wait_for_complete()
                    gerar.assert_called_once()
                    abrir.assert_called_once_with({"arquivo": "teste"})

    async def test_confirmar_externo_e_cancelar_na_revisao(self):
        app = Leitor(self.arquivo)
        with patch.object(farejar, "buscar_por_modo", return_value={"palavras": self.itens}):
            estado, itens = self.arquivo.buscar("Matéria", "palavras")
        estado.update(gerador="openai", selecionados=[1, 2])
        with patch.object(self.arquivo, "gerar") as gerar:
            async with app.run_test(size=(102, 38)) as p:
                app.abrir((estado, itens))
                await p.pause()
                await p.press("s", "g")
                self.assertIn("OpenAI", str(app.screen.query_one("#aviso_envio").content))
                await p.click("#nao")
                self.assertEqual(app.tela, "selecao")
                self.assertEqual(app.estado["selecionados"], [1, 2])
                gerar.assert_not_called()

    async def test_multivetores_indisponiveis_preserva_colunas(self):
        app = Leitor(self.arquivo)
        with (patch.object(farejar, "buscar_por_modo",
                           return_value={"palavras": self.itens[:1], "conceitual": self.itens[1:2]}),
              patch("multivetores_farejar.reranquear", side_effect=RuntimeError("motor indisponível"))):
            estado, itens = self.arquivo.buscar("Matéria", "hibrida",
                                                multivetores=True)
            self.assertIn("indisponível", estado["erro_multivetores"])
            async with app.run_test(size=(110, 40)) as p:
                app.abrir((estado, itens))
                await p.pause()
                self.assertTrue(app.colunas_ativas)
                await p.press("4")
                await p.pause()
                self.assertEqual(app.metodo_ativo, "multivetores")
                self.assertEqual(app.indices, [])

    async def test_fluxo(self):
        app = Leitor(self.arquivo)

        def retomar(args):
            return args.pergunta, [
                dict(self.itens[i - 1], posicao_busca=i) for i in args.selecionar
            ]

        with (
            patch.object(
                farejar, "buscar_por_modo", return_value={"palavras": self.itens}
            ) as busca,
            patch.object(farejar, "retomar_busca", side_effect=retomar) as validar,
            patch.object(farejar, "autor_da_passagem", return_value=""),
            patch.object(
                farejar,
                "chamar_qwen",
                return_value="### Perguntas para novas farejadas\n- Que matéria?",
            ) as gerar,
        ):
            async with app.run_test(size=(92, 29)) as p:
                await p.click("#nova")
                await p.press("escape")
                await p.pause()
                self.assertEqual(app.focused.id, "lista")
                await p.press("n", "a", "space", "b")
                app.screen.query_one("#busca", Select).value = "palavras"
                await p.press("enter")
                await app.workers.wait_for_complete()
                self.assertEqual(app.estado["consulta"], "a b")
                self.assertEqual(app.tela, "resultados")
                await p.press("space", "down", "enter", "space", "escape", "v")
                self.assertEqual(app.indices, [1])
                await p.press("s", "e")
                app.screen.query_one("#pergunta", Input).value = "Como se faz?"
                await p.press("enter")
                self.assertEqual(app.estado["pergunta"], "Como se faz?")
                self.assertEqual(app.estado["selecionados"], [1, 2])
                await p.press("i")
                await app.workers.wait_for_complete()
                self.assertEqual(app.tela, "pedidos")
                await p.press("escape")
                gerar.assert_not_called()
                await p.press("g", "enter")
                await app.workers.wait_for_complete()
                self.assertEqual(app.tela, "ficha")
                anterior = self.arquivo.documento(app.estado, app.registro)
                self.assertIn("total: 3", anterior)
                self.assertNotIn("## Registro da busca", anterior)
                self.assertNotIn("farejar-snapshot", anterior)
                self.assertNotIn("Texto Matéria", anterior)
                self.assertIn("modalidade: originais", anterior)
                self.assertFalse(self.arquivo.pasta(app.estado["id"]).exists())
                reaberto, resultados = Arquivo(self.arquivo.destino).abrir(app.estado["id"])
                self.assertEqual(reaberto["selecionados"], [1, 2])
                self.assertEqual(resultados, [])
                await p.press("r", "v", "home", "space", "s", "g", "s")
                await app.workers.wait_for_complete()
                self.assertEqual(gerar.call_count, 4)
                self.assertEqual(busca.call_count, 1)
                self.assertEqual(validar.call_count, 3)
                e, _ = self.arquivo.abrir(app.estado["id"])
                self.assertEqual(e["selecionados"], [2])
                self.assertEqual(len(e["fichas"]), 2)
                self.assertNotEqual(e["fichas"][0]["id"], e["fichas"][1]["id"])
                self.assertEqual(self.arquivo.documento(e, e["fichas"][0]), anterior)
                await p.press("b", "down", "enter")
                self.assertEqual(app.tela, "ficha")
                self.assertEqual(app.registro["id"], e["fichas"][-1]["id"])
                await p.press("t")
                self.assertEqual(app.screen.query_one("#pergunta", Input).value, "a b")
                self.assertEqual(app.screen.query_one("#busca", Select).value, "palavras")
                await p.press("escape", "f", "enter", "p", "enter")
                self.assertEqual(app.screen.query_one("#pergunta", Input).value, "Que matéria?")
                self.assertEqual(busca.call_count, 1)
                await p.press("enter")
                await app.workers.wait_for_complete()
                self.assertEqual(app.estado["origem"]["busca"], e["id"])
                await p.press("a")
                self.assertEqual(app.tela, "ficha")
                validar.side_effect = ValueError("Fonte alterada")
                await p.press("t", "enter")
                await app.workers.wait_for_complete()
                self.assertEqual(app.estado["consulta"], "a b")
                self.assertEqual(app.estado["selecionados"], [])
                await p.press("space", "s", "g", "s")
                await app.workers.wait_for_complete()
                self.assertEqual(app.tela, "selecao")
                self.assertEqual(gerar.call_count, 4)
                self.assertEqual(len(app.estado["fichas"]), 0)
                self.assertEqual(len(self.arquivo.abrir(e["id"])[0]["fichas"]), 2)
