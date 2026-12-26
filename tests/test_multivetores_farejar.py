import sqlite3
import sys
import tempfile
import unittest
from argparse import Namespace
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str((Path(__file__).resolve().parents[1] / "rato" / "scripts")))
import farejar
import fts_busca_integral
import multivetores_farejar as multi


class TestMultivetores(unittest.TestCase):
    def test_janela_literal_e_validacao(self):
        with tempfile.TemporaryDirectory() as tmp:
            raiz = Path(tmp)
            pasta = raiz / "textos-limpos"
            pasta.mkdir()
            texto = " ".join(f"palavra{i}" for i in range(300))
            (pasta / "obra.md").write_text(texto, encoding="utf-8")
            a, b = texto.index("palavra150"), texto.index("palavra155")
            ev = dict(estado="verificado", caminho="textos-limpos/obra.md",
                      inicio=a, fim=b, texto=texto[a:b], fonte_sha256=multi.sha(texto))
            janela = multi.janela_verificada({"evidencia": ev}, raiz)
            self.assertEqual(len(janela["texto"].split()), 200)
            self.assertEqual(texto[janela["inicio"]:janela["fim"]], janela["texto"])
            for i, j in [(-5, len(texto)), (a, len(texto) + 1), (a, a)]:
                invalida = dict(ev, inicio=i, fim=j, texto=texto[i:j])
                self.assertIsNone(multi.janela_verificada({"evidencia": invalida}, raiz))
            ev["fonte_sha256"] = "alterado"
            self.assertIsNone(multi.janela_verificada({"evidencia": ev}, raiz))
            self.assertIsNone(multi.janela_verificada({"evidencia": {"estado": "pista"}}, raiz))

    def test_fts_nul_preserva_corpo(self):
        conn = sqlite3.connect(":memory:")
        self.addCleanup(conn.close)
        conn.execute("CREATE VIRTUAL TABLE documentos_fts_integral USING fts5(texto)")
        texto = "início\x00 matéria e gesto " + "fim " * 180
        conn.execute("INSERT INTO documentos_fts_integral(rowid,texto) VALUES (1,?)", (texto,))
        recorte = fts_busca_integral.trecho_literal(conn, 1, "matéria")
        self.assertEqual(recorte["texto"], texto[recorte["inicio_corpo"]:recorte["fim_corpo"]])
        self.assertIn("matéria", recorte["texto"])

    def test_fusao_documental_preserva_recortes(self):
        def item(doc, texto, score):
            return dict(caminho=f"textos-limpos/{doc}.md", texto=texto, score=score,
                        evidencia=dict(doc_uid=doc))
        a = item("a", "primeiro recorte", .9)
        b = item("a", "outro recorte", .8)
        c = item("b", "outro documento", .7)
        ranking = farejar.fundir_por_documento({"palavras": [a, c], "conceitual": [b, c]})
        self.assertEqual(len(ranking), 2)
        self.assertEqual(ranking[0]["texto"], b["texto"])
        self.assertEqual(ranking[0]["recortes_adicionais"]["palavras"], a)
        self.assertEqual(ranking[0]["ranking_documental"], {"palavras": 1, "conceitual": 1})
        self.assertEqual(ranking[0]["rrf_unidade"], "documento")

    def test_limite_e_identidade_nas_duas_escalas(self):
        canais = {"conceitual": [dict(doc_uid=uid, obra_id=7, parte=i, texto=str(i), score=.9)
                                 for i, uid in enumerate("aaabc")]}
        with patch.object(farejar, "buscar_por_modo", return_value=canais):
            args = Namespace(limite=3)
            _, trechos = farejar.buscar_rastros(args, "argila")
            self.assertEqual([r["doc_uid"] for r in trechos], list("aaa"))
            args.escala = "documentos"
            _, docs = farejar.buscar_rastros(args, "argila")
            self.assertEqual([r["doc_uid"] for r in docs], list("abc"))
            self.assertEqual(docs[0]["parte"], 0)
            canais["palavras"] = [dict(doc_uid="c", texto="barro", score_bm25=-4)]
            args.limite = 1
            _, [vencedor] = farejar.buscar_rastros(args, "argila")
            self.assertEqual(vencedor["doc_uid"], "c")
            self.assertAlmostEqual(vencedor["score_rrf"], 1/63 + 1/61)
            self.assertEqual(vencedor["ranking_origem"]["palavras"]["valor"], -4)

    def test_bonus_integral_apenas_na_primeira_passagem(self):
        from ranking_farejar import combinar_textual_integral
        linhas = [{"documento_id": i} for i in (1, 1, 2)]
        saida = combinar_textual_integral(linhas, [(2, -10), (1, -8)])
        self.assertEqual([r["documento_id"] for r in saida], [1, 2, 1])
        self.assertEqual([r.get("score_documento") for r in saida], [-8, -10, None])
        self.assertTrue(all("score_documento" not in r for r in linhas))

    def test_geracao_preserva_limites_da_toca_e_da_cli(self):
        with patch("inferencia_farejar.ollama_gerar", return_value={"response": "ok"}) as local:
            farejar.chamar_modelo("pedido", "ollama", "qwen3.5:9b", 4200, leitor=True)
            self.assertEqual(local.call_args.kwargs["options"]["num_ctx"], 12288)
            self.assertIs(local.call_args.kwargs["think"], False)
            farejar.chamar_modelo("pedido", "ollama", "qwen3.5:9b", 3200)
            self.assertNotIn("num_ctx", local.call_args.kwargs["options"])
            self.assertNotIn("think", local.call_args.kwargs)
        with patch("inferencia_farejar.gerar_texto", return_value="ok") as api:
            farejar.chamar_modelo("pedido", "openai", "modelo", 5200,
                                  operacao="farejar.relacoes", leitor=True)
            api.assert_called_once_with("pedido", "modelo", 5200,
                                        operacao="farejar.relacoes", teto_retentativa=10400)

    def test_prompt_sem_metricas(self):
        contexto = farejar.montar_contexto_para_qwen([
            dict(titulo="Obra", autor_ficha="Autora", score=0.9876,
                 evidencia=dict(estado="verificado", caminho="textos-limpos/obra.md", texto="Trecho original."))])
        self.assertIn("ORIGINAL VERIFICADO", contexto)
        self.assertIn("Trecho original.", contexto)
        self.assertNotIn("0.9876", contexto)

    def test_janela_revalidada_na_retomada(self):
        with tempfile.TemporaryDirectory() as tmp:
            raiz = Path(tmp)
            (raiz / "textos-limpos").mkdir()
            texto = "Uma passagem original com contexto."
            (raiz / "textos-limpos/obra.md").write_text(texto, encoding="utf-8")
            ev = dict(estado="verificado", caminho="textos-limpos/obra.md", doc_uid="uid",
                      inicio=4, fim=12, texto=texto[4:12], fonte_sha256=multi.sha(texto), linha=1)
            janela = dict(caminho=ev["caminho"], doc_uid="uid", inicio=0, fim=len(texto),
                          texto=texto, fonte_sha256=multi.sha(texto))
            item = dict(titulo="Obra", caminho=ev["caminho"], texto=ev["texto"],
                        evidencia=ev, multivetores=dict(janela=janela))
            pacote = dict(formato="farejar-busca-v1", consulta="gesto", embedding="bge-m3",
                          provedor_embedding="ollama", resultados=[item])
            import json
            arquivo = raiz / "busca.json"
            arquivo.write_text(json.dumps(pacote), encoding="utf-8")
            db = raiz / "teste.sqlite"
            sqlite3.connect(db).close()
            args = Namespace(da_busca=arquivo, db=db, raiz=raiz, selecionar=[1])
            with (patch.object(farejar, "Verificador") as verificador,
                  patch.object(farejar, "_produto_de_fonte_retirada_p6", return_value=False)):
                verificador.return_value.verificar.return_value = ev
                _, resultados = farejar.retomar_busca(args)
                self.assertEqual(resultados[0]["evidencia"]["texto"], texto)
                janela["texto"] = "alterado"
                arquivo.write_text(json.dumps(pacote), encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "alterada"):
                    farejar.retomar_busca(args)


if __name__ == "__main__":
    unittest.main()
