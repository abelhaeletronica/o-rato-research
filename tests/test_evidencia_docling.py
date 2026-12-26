import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

SCRIPTS = (Path(__file__).resolve().parents[1] / "rato" / "scripts")
sys.path.insert(0, str(SCRIPTS))
import limpar
import converter


HEADER = "Editorial repetido: revista de estudos."


def documento():
    texts = []
    for pagina in range(1, 4):
        texts.append({"text": HEADER, "label": "text", "content_layer": "body",
                      "prov": [{"page_no": pagina, "charspan": [0, len(HEADER)],
                                "bbox": {"t": 98, "b": 94, "coord_origin": "BOTTOMLEFT"}}]})
    return {"texts": texts, "pages": {str(p): {"size": {"height": 100}} for p in range(1, 4)}}


class EvidenciaTests(unittest.TestCase):
    def test_ollama_preserva_limites_dos_blocos_protegidos(self):
        doc = {"texts": [{"text": "Titulo", "label": "section_header"}]}
        bruto = "## Titulo\n\nTexto simples.\n"
        with patch.object(limpar, "limpar_com_ollama", side_effect=lambda t, **k: t.strip()) as modelo:
            resultado = limpar.lamber(bruto, evidencia=doc, com_ollama=True)
        self.assertEqual(resultado, bruto)
        self.assertTrue(all("Titulo" not in chamada.args[0] for chamada in modelo.call_args_list))

    def test_remocao_local_preserva_citacao_legitima(self):
        doc = documento()
        citado = "O autor cita " + HEADER + " em seu estudo."
        doc["texts"].append({"text": citado, "label": "text", "prov": []})
        bruto = "\n\n".join([HEADER] * 3 + [citado])
        preparado, _ = limpar.preparar_estrutura(bruto, doc)
        self.assertEqual(preparado.count(HEADER), 1)
        self.assertIn(citado, preparado)

    def test_repeticao_sem_posicao_nao_remove(self):
        doc = documento()
        for item in doc["texts"]:
            item["prov"][0]["bbox"].update(t=60, b=55)
        bruto = "\n\n".join([HEADER] * 3)
        self.assertEqual(limpar.preparar_estrutura(bruto, doc), (bruto, {}))

    def test_cabecalho_fundido_remove_so_intervalo(self):
        doc = documento()
        doc["texts"][2]["text"] = "Paragrafo legitimo " + HEADER
        doc["texts"][2]["prov"][0]["charspan"] = [19, 19 + len(HEADER)]
        bruto = HEADER + "\n\n" + HEADER + "\n\nParagrafo legitimo " + HEADER
        preparado, _ = limpar.preparar_estrutura(bruto, doc)
        self.assertNotIn(HEADER, preparado)
        self.assertIn("Paragrafo legitimo", preparado)

    def test_lista_numerada_e_url_escapada(self):
        bruto = "- 1) Item de lista\n\n- URL https://example.org/a\\_b\n"
        doc = {"texts": [{"label": "list_item", "text": "Item de lista"},
                         {"label": "list_item", "text": "URL https://example.org/a_b"}]}
        self.assertEqual(limpar.lamber(bruto, evidencia=doc, converter_notas=True), bruto)

    def test_ocorrencia_extra_torna_associacao_ambigua(self):
        bruto = "\n\n".join([HEADER] * 4)
        self.assertEqual(limpar.preparar_estrutura(bruto, documento()), (bruto, {}))

    def test_estrutura_invalida_e_equivalente_ao_legado(self):
        bruto = "## Titulo\n\nUm texto  com espacos .\n"
        self.assertEqual(limpar.lamber(bruto), limpar.lamber(bruto, evidencia={"texts": [None]}))

    def test_formula_ambigua_nao_recuperada(self):
        doc = {"texts": [{"text": "Antes.", "label": "text"},
                         {"text": "", "orig": "a + b", "label": "formula"},
                         {"text": "Depois.", "label": "text"}]}
        bruto = "Antes.\n\n<!-- formula-not-decoded -->\n\n<!-- formula-not-decoded -->\n\nDepois."
        preparado, _ = limpar.preparar_estrutura(bruto, doc)
        self.assertEqual(preparado, bruto)

    def test_protecao_de_titulo_lista_legenda_e_imagem(self):
        doc = {"texts": [{"text": "REFERENCES", "label": "section_header"},
                         {"text": "12 The reference", "label": "list_item"},
                         {"text": "Fig. 1: exemplo", "label": "caption", "self_ref": "#/texts/2"}],
               "pictures": [{"captions": [{"$ref": "#/texts/2"}]}]}
        bruto = "## REFERENCES\n\n- 12 The reference\n\nFig. 1: exemplo\n\n<!-- image -->\n"
        limpo = limpar.lamber(bruto, evidencia=doc, converter_notas=True)
        for linha in bruto.splitlines():
            if linha:
                self.assertIn(linha, limpo)

    def test_cache_hash_descarte_e_falha_de_gravacao(self):
        with tempfile.TemporaryDirectory() as pasta:
            pasta = Path(pasta)
            md = pasta / "artigo.md"
            md.write_text("## Titulo\n\nTexto.\n")
            estrutura = pasta / "doc.json"
            estrutura.write_text(json.dumps({"texts": []}))
            converter.publicar_evidencia(md, estrutura)
            doc, cache = limpar.carregar_evidencia(md, md.read_bytes())
            self.assertIsNotNone(doc)
            self.assertIsNone(limpar.carregar_evidencia(md, b"alterado")[0])
            with self.assertRaises(FileNotFoundError):
                limpar.processar_arquivo(md, pasta / "ausente" / "x.md", False, "-limpo", limpeza_pdf=True, atualizar_integridade=False)
            self.assertTrue(cache.exists())
            limpar.processar_arquivo(md, pasta / "limpo.md", False, "-limpo", limpeza_pdf=True, atualizar_integridade=False)
            self.assertFalse(cache.exists())

    def test_cabecalhos_so_saem_com_opcao_explicita(self):
        bruto = "\n\n".join([HEADER] * 3)
        doc = documento()
        self.assertEqual(limpar.lamber(bruto, evidencia=doc), bruto)
        self.assertNotIn(HEADER, limpar.lamber(bruto, evidencia=doc, limpeza_pdf=True))

    def test_padrao_preserva_corpo_sem_intervencoes_editoriais(self):
        bruto = ("## Capítulo 2\n\nContinua.\n\nEm 12 Anos\n\nI write. I Think about art.\n"
                 "\n1. See chapter two.\n\nOutro texto.\n\n1. Derrida, Jacques.\n"
                 "Stable URL: https://example.org\n\n![Fig . 1](assets/fig - 1.png)\n"
                 "Texto antes - com espaco .\n\n    bloco de código  \n")
        self.assertEqual(limpar.lamber(bruto), bruto)

    def test_catalogacao_preserva_indentacao_e_separadores(self):
        with tempfile.TemporaryDirectory() as pasta:
            md = Path(pasta) / "teste.md"
            corpo = "    código\n\n---\nUm trecho de prosa\n---\n\n## Capítulo 2\n\nContinua.\n"
            md.write_text("---\ntitulo: Teste\n---\n\n" + corpo)
            with patch.object(limpar, "carregar_evidencia", side_effect=AssertionError):
                limpar.processar_arquivo(md, None, True, "-limpo")
                limpar.catalogar_saida(md, forcar=False, sem_backup=True, autores=None)
            self.assertTrue(md.read_text().endswith(corpo))

    def test_diagnostico_nao_altera_markdown(self):
        with tempfile.TemporaryDirectory() as pasta:
            md = Path(pasta) / "teste.md"
            csv = md.with_suffix(".csv")
            bruto = b"## Test 2\r\n\r\nI write. I Think.\r\n"
            md.write_bytes(bruto)
            with patch.object(sys, "argv", ["limpar.py", str(md), "--diagnosticar", "--relatorio", str(csv)]):
                limpar.main()
            self.assertTrue(csv.is_file())
            self.assertEqual(md.read_bytes(), bruto)
            self.assertFalse(md.with_suffix(".md.bak").exists())


if __name__ == "__main__":
    unittest.main()
