"""Verificação do percurso busca → documento → interpretação em corpus temporário."""
from pathlib import Path
import io
import json
import sqlite3
import sys
import tempfile
import unittest
from argparse import Namespace
from contextlib import redirect_stdout
from unittest.mock import patch

sys.path.insert(0, str((Path(__file__).resolve().parents[1] / "rato" / "scripts")))
import farejar as f
from contratos_roer import render_leitura
from documentos_rato import montar_markdown, extrair_frontmatter
from registros_roer import digest, serializar


class TestOrigem(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.db = self.root / "teste.sqlite"
        self.conn = sqlite3.connect(self.db)
        self.addCleanup(self.conn.close)
        self.conn.executescript("""
        CREATE TABLE documentos (id INTEGER, caminho TEXT, hash TEXT, deriva_de_documento_id INTEGER);
        CREATE TABLE p6_linhas (documento_id INTEGER, doc_uid TEXT, papel_linha TEXT);
        CREATE TABLE p6_documentos (doc_uid TEXT, caminho_atual TEXT, localizacao_estado TEXT, estado_sha256 TEXT);
        CREATE TABLE chunks (documento_id INTEGER, parte INTEGER, texto TEXT);
        """)
        source = "textos-limpos/obra.md"
        self.raw = "Argila  húmida.\n\nUma segunda frase."
        self.fonte = self.root / source
        leitura = "fichas/leituras-brutas/LEITURA_obra.md"
        obj = dict(movimento="Interpretação do Roer", natureza_do_trecho="textual",
                   conceitos_estruturantes=None, zonas_densas=None, referencias=None,
                   palavras_chave=["plasticidade"])
        text = render_leitura(obj, 1).strip()
        meta = {"fonte-sha256":digest(self.raw), "arquivo-original":"obra.md",
                "chunks-processados":1, "segmentacao":{"max_palavras":1200,"sobreposicao":220}}
        md = montar_markdown(meta, "# Leitura\n\n---\n\n## Parte 1\n\n" + text)
        for id_,rel,raw,parent in [(1,source,self.raw,None),(2,leitura,md,1)]:
            p = self.root / rel
            p.parent.mkdir(parents=True)
            p.write_text(raw)
            self.conn.execute("INSERT INTO documentos VALUES (?,?,?,?)",
                              (id_,rel,digest(extrair_frontmatter(raw)[1]),parent))
            self.conn.execute("INSERT INTO p6_linhas VALUES (?,?,'atual')", (id_,str(id_)))
            self.conn.execute("INSERT INTO p6_documentos VALUES (?,?,'presente',?)",
                              (str(id_), rel, digest(extrair_frontmatter(raw)[1])))
        self.conn.execute("INSERT INTO chunks VALUES (1,1,?)", (self.raw,))
        self.conn.commit()
        path = str(self.fonte.resolve())
        pasta = self.root / "fichas/geracoes-canonicas" / digest(path) / digest(self.raw)
        pasta.mkdir(parents=True)
        ident = dict(fonte=dict(caminho=path,sha256=digest(self.raw)), etapa="leitura_0001",
                     partes_fornecidas=[1], entradas=[digest(self.raw)])
        resultado = {"objeto":obj}
        self.reg = pasta / (digest(serializar(ident))+".json")
        self.reg.write_text(json.dumps(dict(identidade=ident,resultado=resultado,
                                            sha256=digest(serializar(resultado)))))
        self.item = dict(caminho=source, caminho_leitura=leitura, texto=text, parte=1,
                         documento_id=2, titulo="Teste", score=0.8, origem_busca="semantica")

    def get(self, **kw):
        return f.recuperar_trecho_original(self.conn, {**self.item, **kw}, raiz=self.root)

    def test_sqlite_e_reconstrucao(self):
        self.assertEqual(self.get()["texto"], self.raw)
        self.conn.execute("UPDATE chunks SET texto='conteúdo diferente'")
        self.conn.execute("UPDATE documentos SET deriva_de_documento_id=NULL")
        ev = self.get(documento_id=None)
        self.assertEqual(ev["texto"], self.raw)
        self.assertFalse(ev["vinculo_sqlite"])
        self.assertIn("reconstrução", ev["via"])

    def test_recusa(self):
        for mudanca in [dict(parte=2),dict(texto="outra leitura"),dict(documento_id=3),
                        dict(fonte_sha256="x"),dict(caminho_leitura="../x.md"),
                        dict(origem_busca="textual")]:
            with self.subTest(mudanca=mudanca):
                self.assertEqual(self.get(**mudanca)["estado"], "pista")
        reg = json.loads(self.reg.read_text())
        reg["resultado"]["objeto"]["movimento"]="alterado"
        self.reg.write_text(json.dumps(reg))
        self.assertEqual(self.get()["estado"], "pista")

    def test_fonte_alterada(self):
        self.fonte.write_text(self.raw+"!")
        self.assertEqual(self.get()["estado"], "pista")

    def test_hibrida_nao_confunde_recortes(self):
        direto = dict(caminho=self.item["caminho"],texto=self.raw,parte=1,score=1)
        self.assertEqual(len(f.resultados_para_leitura(
            {"conceitual":[self.item],"palavras":[direto]})),2)

    def test_textual_exige_intervalo_unico(self):
        direto=dict(caminho_leitura=None,documento_id=1,origem_busca="textual")
        self.assertEqual(self.get(**direto,texto="Argila húmida.")["texto"],"Argila  húmida.")
        self.assertEqual(self.get(**direto,texto="inexistente")["estado"],"pista")
        from origem_farejar import _intervalo
        with self.assertRaises(ValueError):
            _intervalo("barro e barro", "barro")

    def test_retomada_sem_nova_busca_e_ambos_prompts(self):
        args=Namespace(db=self.db, raiz=self.root, consulta="plasticidade", busca="conceitual",
                       da_busca=self.root/"busca.json", provedor_embedding="ollama",
                       embedding="bge-m3", modalidade_semantica="leituras", selecionar=[2],
                       provedor_chat="ollama", provedor_relacoes="ollama", modelo_chat="teste",
                       modelo_relacoes="teste",max_tokens_hipoteses=100,max_chars_relacoes=1600,
                       max_tokens_relacoes=100,pasta_saida=self.root/"fichas-teste")
        args.pergunta = "O que pode o barro?"
        item={**self.item,"evidencia":self.get()}
        # Pacote histórico anterior ao filtro de fontes aprovadas.
        args.da_busca.write_text(json.dumps(dict(
            formato="farejar-busca-v1", consulta=args.consulta, busca=args.busca,
            provedor_embedding=args.provedor_embedding, embedding=args.embedding,
            modalidade="leituras", memoria=False, resultados=[{}, item],
        )))
        with patch.object(f,"buscar_rastros",side_effect=AssertionError), \
             patch.object(f,"chamar_modelo",side_effect=["### Eixo de ressonância\n[Trecho 1]", "### Perguntas para novas farejadas\n- Porquê?"]) as llm, \
             redirect_stdout(io.StringIO()):
            f.cmd_conceituar(args)
        self.assertEqual(llm.call_count,2)
        for call in llm.call_args_list:
            self.assertIn("Argila  húmida.",call.args[0])
            self.assertIn(args.pergunta,call.args[0])
            self.assertNotIn("Definição de trabalho",call.args[0])
            self.assertNotIn("Interpretação do Roer",call.args[0])
        ficha=next(args.pasta_saida.glob("*.md")).read_text()
        self.assertIn("Posição na busca guardada: 2",ficha)
        self.assertIn(digest(self.raw),ficha)
        self.assertIn("consulta: plasticidade",ficha)
        corpo=extrair_frontmatter(ficha)[1].strip()
        self.assertTrue(corpo.startswith("# O que pode o barro?"))
        self.assertLess(corpo.index("## Resultados da busca"),corpo.index("## Avaliando as relações"))
        self.assertTrue(corpo.endswith("- Porquê?"))
        self.assertIn("[1](#trecho-1)",corpo)
        self.assertIn("Original verificado",corpo)
        self.assertNotIn(digest(self.raw),corpo.split("<details>")[0])
        pacote=json.loads(args.da_busca.read_text())
        pacote["resultados"][1]["evidencia"]["texto"]="inventado"
        args.da_busca.write_text(json.dumps(pacote))
        with self.assertRaises(ValueError):
            f.retomar_busca(args)

    def test_filtro_sem_evidencia_nao_chama_modelo(self):
        with patch.object(f,"chamar_modelo") as llm, redirect_stdout(io.StringIO()):
            f.executar_farejada(Namespace(somente_verificados=True),"x",False,
                                [{**self.item,"evidencia":self.get(parte=2)}])
        llm.assert_not_called()

    def test_passagem_unica_com_rankings_e_referencias(self):
        texto = "Uma passagem longa. " * 40 + "\n\nSegundo parágrafo."
        ev = dict(estado="verificado", texto=texto, caminho="textos-limpos/a.md",
                  inicio=0, fim=len(texto))
        a = dict(evidencia=ev, titulo="Obra", posicao_busca=7, posicao_metodo=7,
                 natureza="markdown_fonte", metodo_pesquisa="palavras",
                 ranking_origem={"palavras": dict(posicao=7, metrica="BM25", valor=-9.1578)})
        b = dict(a, metodo_pesquisa="hibrida", posicao_busca=76, posicao_metodo=16,
                 score_hibrido=.03031)
        c = dict(a, evidencia=dict(ev, inicio=1000, fim=1000+len(texto)), posicao_metodo=8)
        itens = f.consolidar([a, b], [a, b, c])
        self.assertEqual(itens[0]["posicoes_busca"], [7, 76])
        self.assertEqual(len(f.consolidar([a, c], [a, c])), 2)
        md = f.resultados_ficha(itens)
        self.assertEqual(md.count("Segundo parágrafo."), 1)
        self.assertIn("\n> \n> Segundo parágrafo.", md)
        self.assertNotIn("Ler a passagem completa", md)
        self.assertIn("Lexical #7 · BM25 -9.1578", md)
        self.assertIn("Híbrida #16 · RRF 0.030310", md)
        self.assertNotIn("#8", md)
        self.assertEqual(f.referencias_internas("[Trecho 1] e [Trecho 2]", itens),
                         "[1](#trecho-1) e (referência não confirmada)")
        primeiro, segundo = f.pedidos_farejada("Pergunta", itens)
        self.assertIn("Posições dos autores", primeiro)
        self.assertIn("Hipóteses de leitura", segundo)
        self.assertNotIn("BM25", primeiro + segundo)

    def test_bibliografia_sem_inferir_autoria_de_coletanea(self):
        rel = Path("textos-limpos/livro.md")
        fonte = self.root / rel
        fonte.parent.mkdir(exist_ok=True)
        def gravar(meta, corpo):
            fonte.write_text(montar_markdown(meta, corpo))
            item = dict(evidencia=dict(estado="verificado", caminho=str(rel),
                                       fonte_sha256=digest(fonte.read_text())))
            f.identificar(item, self.root)
            return item
        item = gravar({"title": "Ficha Técnica", "year": 2015},
                      "título O livro — autor Maria Silva capa Outra Pessoa")
        self.assertEqual((item["autor_ficha"], item["titulo_ficha"], item["ano_ficha"]),
                         ("Maria Silva", "O livro", "2015"))
        item = gravar({"title": "Obra", "metadados-arquivo": {"autor-candidato": "Silva"}}, "Corpo")
        self.assertIn("a confirmar", item["autor_ficha"])
        item = gravar({"title": "Coletânea", "capitulo": "Introdução",
                       "autor-capitulo": "Joana Costa"}, "Edited by Ana Silva")
        self.assertEqual("Joana Costa", f.por_autor(item))
        ficha = self.root / "fichas/fichas-finais/ficha.md"
        ficha.parent.mkdir(exist_ok=True, parents=True)
        ficha.write_text(montar_markdown({"arquivo-original": fonte.name,
                         "fonte-sha256": digest(fonte.read_text())}, "Resumo"))
        pista = dict(caminho=str(ficha.relative_to(self.root)), evidencia={"estado": "pista"})
        valida = dict(pista)
        f.identificar(valida, self.root)
        self.assertEqual(valida["autor_ficha"], "Ana Silva (org.)")
        fonte.write_text("Alterado")
        f.identificar(pista, self.root)
        self.assertNotIn("autor_ficha", pista)

    def test_contribuicao_e_derivado_nao_sao_a_mesma_evidencia(self):
        titulo = "Matéria e paisagem nos espaços da cidade"
        fonte = montar_markdown({"autor": "Organizador Geral"},
            f"## {titulo}\n\n## Ana Duarte\n\n## Resumo\n\n"
            "A cidade tem espaços residuais. Uma segunda ideia.\n\n## Referências bibliográficas\n\nLivros.")
        self.fonte.write_text(fonte)
        def resultado(path, texto, trecho):
            a = texto.index(trecho)
            r = dict(titulo="Organizador Geral", evidencia=dict(
                estado="verificado", caminho=str(path.relative_to(self.root)),
                fonte_sha256=digest(texto), texto=trecho, inicio=a, fim=a+len(trecho),
                linha=texto.count("\n", 0, a)+1, via="teste"))
            f.identificar(r, self.root)
            return r
        artigo = resultado(self.fonte, fonte, "dade tem espaços res")
        self.assertEqual(f.por_autor(artigo), "Ana Duarte")
        self.assertEqual(f.referencia(artigo), titulo)
        self.assertEqual(f.texto_exibido(artigo), "A cidade tem espaços residuais.")
        self.assertEqual(artigo["contexto"]["sha256"], digest(f.texto_exibido(artigo)))
        self.assertEqual(artigo["evidencia"]["texto"], "dade tem espaços res")
        rel = self.root / "fichas/leituras-brutas/LEITURA_obra.md"
        leitura = montar_markdown({"arquivo-original": "obra.md"},
            f'## Parte 15\n\nApresenta o artigo "{titulo}".\n\nIdeia do leitor automático.')
        rel.write_text(leitura)
        derivado = resultado(rel, leitura, "Ideia do leitor automático.")
        self.assertIn("Ana Duarte (vínculo a confirmar)", f.por_autor(derivado))
        self.assertFalse(f.original_verificado(derivado))
        self.assertIn("Leitura generativa", f.descrever_origem(derivado).capitalize())
        self.assertIn("Leitura generativa", f.resultados_ficha([derivado]))
        for prompt in f.pedidos_farejada("Paisagem", [derivado, artigo]):
            self.assertNotIn("Ideia do leitor automático", prompt)
            self.assertNotIn("Organizador Geral", prompt)
            self.assertIn("Ana Duarte", prompt)
            self.assertIn("A cidade tem espaços residuais.", prompt)

    def test_uso_das_passagens_e_revisao(self):
        original = dict(autor_ficha="Anna Tsing", evidencia=dict(
            estado="verificado", caminho="textos-limpos/obra.md", texto="A vida é vulnerável."))
        ficha = dict(evidencia=dict(estado="verificado", caminho="fichas/fichas-finais/a.md",
                                    texto="Voz do modelo"))
        itens = [original, ficha, dict(evidencia={"estado": "pista"}), original]
        analise = 'Tsin diz "outra coisa" [Trecho 1].\n\nCitação inválida [Trecho 2] e [Trecho 99].'
        resumo = f.uso_documental(itens, analise)
        for termo in ("grafia de Tsin", "sem correspondência literal", "Ficha generativa",
                      "Pista sem verificação", "sem referência explícita na análise · [4]",
                      "Originais citados na análise · [1]", "sem correspondência na seleção"):
            self.assertIn(termo, resumo)
        self.assertNotIn("[2](#trecho-2)", f.referencias_internas(analise, itens))
        self.assertNotIn("Voz do modelo", f.montar_contexto_para_qwen(itens))

    def test_contexto_multivetores_preserva_janela_e_aspas(self):
        texto = "Primeira frase.\n\nEla disse \"it's clay\" no ateliê. Depois saiu."
        self.fonte.write_text(texto)
        a = texto.index("disse")+2
        janela = dict(inicio=a, fim=a+10, texto=texto[a:a+10])
        r = dict(multivetores=dict(janela=janela, score=.5), evidencia=dict(
            caminho="textos-limpos/obra.md", estado="verificado", fonte_sha256=digest(texto)))
        f.identificar(r, self.root)
        self.assertEqual(f.texto_exibido(r), "Ela disse \"it's clay\" no ateliê.")
        self.assertEqual(janela["texto"], texto[a:a+10])
        self.assertIn("\"it's clay\"", f.resultados_ficha([r]))
        self.assertNotIn("&quot;", f.resultados_ficha([r]))

    def test_autor_e_titulo_suplente(self):
        p = self.root / "textos-limpos/assinatura.md"
        item = {"titulo": "Obra", "evidencia": {"estado": "verificado", "caminho": str(p.relative_to(self.root))}}
        meta = {"title": "Obra", "metadados-arquivo": {"autor-candidato": "Silva"}}
        p.write_text(montar_markdown(meta, "## Obra\n\nAna Silva\n"))
        self.assertEqual(f.autor_da_passagem(item, self.root), "Ana Silva")
        p.write_text(montar_markdown(meta, "## Obra\n\nUm capítulo sobre Silva."))
        self.assertEqual(f.autor_da_passagem(item, self.root), "")
        p.write_text(montar_markdown({"author": "Joana Lima"}, "Texto"))
        self.assertEqual(f.autor_da_passagem(item, self.root), "Joana Lima")
        nomes = f.rotulos_ficha([item, item, {"autor_ficha": "Ana Silva"}])
        self.assertEqual(f.texto_relacoes("[Trecho 2] e [Trecho 3]", nomes), "Obra (2) e Ana Silva")
        self.assertIn("Pista sem verificação", f.resultados_ficha([{"titulo":"Outra obra"}]))

    def test_referencias_em_frases_e_apos_afirmacoes(self):
        nomes = ["Tim Ingold", "Marta Raquel Nunes Castelo"]
        texto = "Em Ingold [Trecho 1], a matéria flui. Heidegger [Trecho 2] discute a obra."
        self.assertEqual(f.texto_relacoes(texto, nomes),
                         "Em Ingold, a matéria flui. Heidegger (Marta Raquel Nunes Castelo) discute a obra.")
        self.assertEqual(f.texto_relacoes("Segundo [Trecho 1], há fluxos.", nomes),
                         "Segundo Tim Ingold, há fluxos.")
        self.assertIn("não confirmada", f.texto_relacoes("[Trecho 99]", nomes))
