import hashlib
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str((Path(__file__).resolve().parents[1] / "rato" / "scripts")))

import rato_toca
from documentos_rato import extrair_frontmatter, ler_documento_indexado
from identidade_documental.contrato import novo_doc_uid, sha256_texto
from identidade_documental.operacao import caminho_registro
from identidade_documental.registro import Registro
from identidade_documental.resolver import observar, reconciliar
from importar_markdown import importar


class ImportacaoMarkdown(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.raiz = Path(tmp.name).resolve()
        self.limpos = self.raiz / "textos-limpos"
        self.limpos.mkdir()
        self.registro = caminho_registro(self.raiz)
        Registro().gravar(self.registro)
        self.entrada = self.raiz / "Reflexão.markdown"
        self.entrada.write_text("# Reflexão\n\nMinha reflexão.\n", encoding="utf-8")

    def test_revisao_e_aprovacao_com_mesmo_uid(self):
        bruto = self.entrada.read_bytes()
        destino = importar(self.entrada, self.raiz)
        self.assertEqual(self.entrada.read_bytes(), bruto)
        self.assertEqual(destino, self.raiz / "textos-por-limpar/Reflexão.md")
        meta, corpo = extrair_frontmatter(destino.read_text(), strip_corpo=False)
        self.assertEqual(corpo.encode(), bruto)
        self.assertEqual(meta["title"], "Reflexão")
        self.assertEqual(meta["fonte-original"], dict(nome=self.entrada.name, bytes=len(bruto),
                                                      sha256=hashlib.sha256(bruto).hexdigest()))
        reg = Registro.carregar(self.registro)
        uid = meta["doc_uid"]
        self.assertEqual(reg.get(uid)["aprovacoes"], [])
        destino.write_text(destino.read_text() + "\nRevisão.\n")
        novo = destino.rename(self.limpos / "Ensaio.md")
        reconciliar(reg, observar(self.raiz)[0], "2026-12-20T14:00:00")
        self.assertEqual(len(list(reg)), 1)
        self.assertEqual(reg.get(uid)["aprovacoes"][0]["sha256_corpo"],
                         sha256_texto(ler_documento_indexado(novo).corpo))

    def test_ficha_nova_identidade_sem_herdar_autoria_ou_papel(self):
        ficha = self.raiz / "fichas/fichas-finais/FICHA_obra.md"
        ficha.parent.mkdir(parents=True)
        uid = novo_doc_uid()
        ficha.write_text(f"---\ndoc_uid: {uid}\npapel: ficha\nauthor: Autora da obra\n"
                         "obra_id: 1\ndocumento_id: 2\n---\n# Comentário\n\nTrecho.")
        bruto = ficha.read_bytes()
        reg = Registro()
        reconciliar(reg, observar(self.raiz)[0], "2026-12-20T10:00:00")
        reg.gravar(self.registro)
        destino = importar(ficha, self.raiz)
        self.assertEqual(ficha.read_bytes(), bruto)
        meta, corpo = extrair_frontmatter(destino.read_text())
        self.assertNotEqual(meta["doc_uid"], uid)
        self.assertEqual(meta["fonte-original"]["doc_uid"], uid)
        self.assertEqual(meta["papel"], "fonte_textual")
        self.assertFalse({"author", "obra_id", "documento_id"} & meta.keys())
        self.assertEqual(corpo, "# Comentário\n\nTrecho.")
        self.assertEqual(ler_documento_indexado(destino).tipo, "referencia")
        self.assertEqual(len(list(Registro.carregar(self.registro))), 2)

    def test_metadados_e_colisao(self):
        self.entrada.write_text("---\ntitle: Livro\nauthor: Ana\nyear: 2020\n---\nCorpo")
        destino = importar(self.entrada, self.raiz)
        meta, _ = extrair_frontmatter(destino.read_text())
        self.assertEqual([meta[k] for k in ("title", "author", "year")], ["Livro", "Ana", 2020])
        antes = destino.read_bytes()
        with self.assertRaises(FileExistsError):
            importar(self.entrada, self.raiz)
        self.assertEqual(destino.read_bytes(), antes)
        self.assertEqual(len(list(Registro.carregar(self.registro))), 1)

    def test_yaml_invalido_e_falha_de_registro(self):
        with patch.object(Registro, "gravar", side_effect=OSError("falha")):
            with self.assertRaises(OSError):
                importar(self.entrada, self.raiz)
        self.entrada.write_text("---\nauthor: [\n---\nCorpo")
        with self.assertRaises(ValueError):
            importar(self.entrada, self.raiz)
        self.assertFalse(list((self.raiz / "textos-por-limpar").glob("*.md")))
        self.assertFalse(list(Registro.carregar(self.registro)))

    def test_menu_importa_apenas_o_arquivo_escolhido(self):
        with (patch.object(rato_toca, "cabecalho"), patch.object(rato_toca, "escolher", return_value="6"),
              patch.object(rato_toca, "selecionar_arquivo_em_pasta", side_effect=[None, str(self.entrada)]),
              patch.object(rato_toca, "rodar") as rodar):
            rato_toca.menu_cacar()
            rodar.assert_not_called()
            rato_toca.menu_cacar()
            rodar.assert_called_once_with([rato_toca.PYTHON, rato_toca.script("importar_markdown.py"),
                                           "--", str(self.entrada)])
