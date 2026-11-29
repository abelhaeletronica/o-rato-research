"""Testes unitários de infraestrutura documental (documentos_rato.py)."""

from __future__ import annotations

import datetime
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import digerir
import documentos_rato
import farejar


class DocumentosRatoTest(unittest.TestCase):
    def test_extrair_frontmatter_casos_borda(self):
        # Sem YAML
        self.assertEqual(documentos_rato.extrair_frontmatter("Texto puro.\n"), ({}, "Texto puro."))

        # YAML vazio
        self.assertEqual(documentos_rato.extrair_frontmatter("---\n\n---\nCorpo"), ({}, "Corpo"))

        # YAML inválido
        invalido = "---\ntitulo: [unclosed\n---\nCorpo intacto"
        self.assertEqual(documentos_rato.extrair_frontmatter(invalido), ({}, invalido))

        # YAML não-mapeamento (lista/escalar) não quebra consumidores
        nao_dict = "---\n- item1\n- item2\n---\nCorpo"
        self.assertEqual(documentos_rato.extrair_frontmatter(nao_dict), ({}, nao_dict))

        # Unicode, listas, datas e valores nulos
        completo = (
            "---\n"
            "titulo: \"Ensaio sobre ç, ã, é\"\n"
            "tags:\n"
            "  - argila\n"
            "  - gesto\n"
            "data: 2026-11-29\n"
            "doi: null\n"
            "---\n\n"
            "Parágrafo."
        )
        meta, corpo = documentos_rato.extrair_frontmatter(completo)
        self.assertEqual(meta["titulo"], "Ensaio sobre ç, ã, é")
        self.assertEqual(meta["tags"], ["argila", "gesto"])
        self.assertEqual(meta["data"], datetime.date(2026, 11, 29))
        self.assertIsNone(meta["doi"])
        self.assertEqual(corpo, "Parágrafo.")

    def test_extrair_frontmatter_status(self):
        self.assertEqual(
            documentos_rato.extrair_frontmatter_status("Sem frontmatter\n"),
            ({}, "Sem frontmatter\n", False),
        )
        meta, corpo, ok = documentos_rato.extrair_frontmatter_status("---\ntitulo: X\n---\n\nCorpo\n")
        self.assertTrue(ok)
        self.assertEqual(meta, {"titulo": "X"})
        self.assertEqual(corpo, "Corpo\n")

    def test_frontmatter_ignora_tres_hifens_dentro_de_valores(self):
        md = documentos_rato.montar_markdown(
            {"titulo": "A --- B", "nota": "antes --- depois"},
            "Corpo\n\n---\n\nFim\n",
        )
        meta, corpo = documentos_rato.extrair_frontmatter(md)
        self.assertEqual(meta, {"titulo": "A --- B", "nota": "antes --- depois"})
        self.assertEqual(corpo, "Corpo\n\n---\n\nFim")

        meta_raw, corpo_raw = documentos_rato.extrair_frontmatter(md, strip_corpo=False)
        self.assertEqual(meta_raw, {"titulo": "A --- B", "nota": "antes --- depois"})
        self.assertEqual(corpo_raw, "\nCorpo\n\n---\n\nFim\n")

        meta_st, corpo_st, ok = documentos_rato.extrair_frontmatter_status(md)
        self.assertTrue(ok)
        self.assertEqual(meta_st, {"titulo": "A --- B", "nota": "antes --- depois"})
        self.assertEqual(corpo_st, "Corpo\n\n---\n\nFim\n")

        # Linha iniciando com '---texto' não é delimitador válido
        sem_fecho = "---\ntitulo: A\n---nao-delimitador\nCorpo\n"
        self.assertEqual(documentos_rato.extrair_frontmatter(sem_fecho), ({}, sem_fecho.strip()))
        self.assertEqual(documentos_rato.extrair_frontmatter_status(sem_fecho), ({}, sem_fecho, False))

    def test_gravar_texto_e_json_atomico(self):
        with TemporaryDirectory() as tmp:
            pasta = Path(tmp)
            alvo = pasta / "sub" / "doc.md"
            documentos_rato.gravar_texto(alvo, "Olá mundo\n")
            self.assertEqual(alvo.read_text(encoding="utf-8"), "Olá mundo\n")
            # Nenhum temporário residual
            self.assertEqual([p.name for p in alvo.parent.iterdir()], ["doc.md"])

            alvo_json = pasta / "reg.json"
            documentos_rato.gravar_json(alvo_json, {"b": 2, "a": "ç"})
            self.assertEqual(alvo_json.read_text(encoding="utf-8"), '{"a":"ç","b":2}\n')
            self.assertEqual(json.loads(alvo_json.read_text(encoding="utf-8")), {"a": "ç", "b": 2})

    def test_serializacao_yaml_segura_em_farejar_e_digerir_com_caracteres_especiais(self):
        consulta = 'Gesto: "cuidado", \'argila\' & çãé\nsegunda linha'
        with TemporaryDirectory() as tmp:
            pasta = Path(tmp)
            caminho_conc = farejar.salvar_ficha_conceitual(
                consulta,
                "# Ficha conceitual",
                "Avaliação.",
                [{"titulo": "Doc", "caminho": "a.md", "parte": 1, "score": 0.8, "modo_busca": "hibrida"}],
                pasta / "conceitos",
                "gpt-6.1-terra",
                "gpt-6.1-terra",
                "openai",
                "openai",
                "ollama",
                "bge-m3",
            )
            texto_conc = caminho_conc.read_text(encoding="utf-8")
            meta_conc, _ = documentos_rato.extrair_frontmatter(texto_conc)
            self.assertEqual(meta_conc["titulo"], consulta)
            self.assertEqual(meta_conc["conceito"], consulta)
            self.assertEqual(meta_conc["camadas"], ["conceitual", "exploratoria"])

            # Consumidores existentes: farejar.ler_documento e digerir.carregar_arquivos
            doc_f = farejar.ler_documento(caminho_conc)
            self.assertEqual(doc_f.titulo, consulta)
            carregado = digerir.carregar_arquivos([str(caminho_conc)])
            self.assertIn("# Ficha conceitual", carregado)
            self.assertNotIn("provedor-hipoteses:", carregado)

            # Indexação em farejar com obra_id no frontmatter
            db = pasta / "banco.sqlite"
            conn = farejar.conectar(db)
            try:
                arq_especial = pasta / 'obra-"especial".md'
                arq_especial.write_text(
                    documentos_rato.montar_markdown(
                        {"titulo": 'Obra: "Ação" & \'Forma\'\nSubtítulo çãé', "obra_id": 1},
                        "Conteúdo indexável.",
                    ),
                    encoding="utf-8",
                )
                self.assertEqual(farejar.inserir_documento(conn, farejar.ler_documento(arq_especial), None), "indexado")
                hits = farejar.buscar_textual(conn, "indexável", 5)
                self.assertEqual(len(hits), 1)
                self.assertEqual(hits[0]["titulo"], 'Obra: "Ação" & \'Forma\'\nSubtítulo çãé')
            finally:
                conn.close()

            # Digerir com nome de arquivo contendo aspas e dois-pontos
            with patch.object(digerir, "COSTURAS_DIR", pasta / "costuras"):
                arq_costura = digerir.salvar_costura(
                    "Corpo costura", ['FICHA_"teste":ç.md'], "openai", "gpt-6.1-terra"
                )
                meta_cos, corpo_cos = documentos_rato.extrair_frontmatter(
                    arq_costura.read_text(encoding="utf-8")
                )
                self.assertIn('FICHA_"teste":ç', meta_cos["titulo"])
                self.assertEqual(meta_cos["tipo"], "costura")
                self.assertEqual(corpo_cos, "Corpo costura")
