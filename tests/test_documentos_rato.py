"""Testes unitários de infraestrutura documental (documentos_rato.py)."""

from __future__ import annotations

import datetime
import json
import sqlite3
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import digerir
import documentos_rato
import farejar


class DocumentosRatoTest(unittest.TestCase):
    def test_digestao_automatica_so_fontes_aprovadas(self):
        with TemporaryDirectory() as tmp, patch.object(digerir, "DB_PATH", Path(tmp)/"teste.db"):
            conn = sqlite3.connect(digerir.DB_PATH)
            try:
                conn.executescript("""
                    CREATE TABLE documentos(id,caminho,hash,meta_json,atualizado_em,titulo);
                    CREATE TABLE p6_linhas(documento_id,doc_uid,papel_linha);
                    CREATE TABLE p6_documentos(doc_uid,natureza,habitual,experimental,
                        localizacao_estado,caminho_atual,aprovado_sha256,estado_sha256);
                    CREATE TABLE chunks(documento_id,texto);
                """)
                for i, (pasta, tema, aprovado) in enumerate([
                    ("fichas", "derivado", "h"), ("textos-limpos", "pendente", None),
                    ("textos-limpos", "fonte", "h"), ("textos-limpos", "fonte", "h"),
                ]):
                    caminho = f"{pasta}/{i}.md"
                    conn.execute("INSERT INTO documentos VALUES (?,?,'h',?,'2099',?)",
                                 (i, caminho, json.dumps({"tags": [tema, "todos"]}), tema))
                    conn.execute("INSERT INTO p6_linhas VALUES (?,?,'atual')", (i, i))
                    conn.execute("INSERT INTO p6_documentos VALUES (?,'markdown_fonte',1,0,'presente',?,?,'h')",
                                 (i, caminho, aprovado))
                    conn.execute("INSERT INTO chunks VALUES (?,?)", (i, tema+"?"))
                conn.commit()
            finally:
                conn.close()
            self.assertIn("**todos** (2x)", digerir.extrair_temas_persistentes(7))
            for trecho in (digerir.extrair_perguntas_orfas(), digerir.extrair_recortes_ponto_cego(7)):
                self.assertIn("fonte?", trecho)
                self.assertNotIn("pendente", trecho)
                self.assertNotIn("derivado", trecho)

    def test_digestao_manual_independe_do_indice(self):
        with TemporaryDirectory() as tmp:
            ficha = Path(tmp)/"ficha.md"
            ficha.write_text("Reflexão escolhida")
            with (patch("sys.argv", ["digerir.py", "--arquivos", str(ficha)]),
                  patch.object(digerir, "carregar_env_local"),
                  patch.object(digerir, "_consultar_fontes", side_effect=AssertionError),
                  patch.object(digerir, "chamar_modelo", return_value="OK") as gerar):
                digerir.main()
            self.assertIn("Reflexão escolhida", gerar.call_args.args[0])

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

    def test_limpar_recupera_titulo_antigo_sem_alterar_leitura_estrita(self):
        import limpar

        corpo = "    Verso indentado\n\n---\n\nFinal.\n"
        texto = "---\ntitulo: Barro: gestos\n---\n\n" + corpo
        self.assertEqual(limpar.extrair_frontmatter_yaml(texto), ({"titulo": "Barro: gestos"}, corpo))
        self.assertEqual(documentos_rato.extrair_frontmatter(texto, strip_corpo=False), ({}, texto))
        self.assertEqual(documentos_rato.extrair_frontmatter_status(texto), ({}, texto, False))
        sem_fecho = "---\ntitulo: X\n---continuação\nTexto.\n"
        self.assertEqual(limpar.separar_frontmatter(sem_fecho), ("", sem_fecho))
        self.assertEqual(limpar.extrair_frontmatter_yaml(sem_fecho), ({}, sem_fecho))

    def test_delimitadores_crlf_preservam_corpo_e_contrato_de_catalogacao(self):
        cabecalho = "---\r\ntitle: X\r\n---\r\n"
        corpo = "    Texto.\r\n"
        texto = cabecalho + corpo
        self.assertEqual(documentos_rato.separar_frontmatter(texto), (cabecalho, corpo))
        self.assertEqual(documentos_rato.extrair_frontmatter(texto, strip_corpo=False), ({"title": "X"}, corpo))
        self.assertEqual(documentos_rato.extrair_frontmatter_status(texto), ({}, texto, False))

    def test_json_documental_preserva_formato_e_versao_anterior_em_falha(self):
        with TemporaryDirectory() as tmp:
            alvo = Path(tmp) / "estado.json"
            dados = {"z": "ação", "a": 2}
            for indent in (2, None):
                documentos_rato.gravar_json_documental(alvo, dados, indent=indent)
                esperado = json.dumps(dados, ensure_ascii=False, indent=indent).encode()
                self.assertEqual(alvo.read_bytes(), esperado)
            with self.assertRaises(TypeError):
                documentos_rato.gravar_json_documental(alvo, {"parcial": 1, "erro": object()})
            with patch.object(Path, "replace", side_effect=OSError("falha")), self.assertRaises(OSError):
                documentos_rato.gravar_json_documental(alvo, {"novo": True})
            self.assertEqual(alvo.read_bytes(), esperado)
            self.assertEqual(list(alvo.parent.iterdir()), [alvo])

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

            with patch.object(digerir, "DIGESTOES_DIR", pasta / "digestoes"):
                arquivo = digerir.salvar_digestao('Corpo: "teste" ç', "openai", "gpt-6.1-terra")
                meta, corpo = documentos_rato.extrair_frontmatter(arquivo.read_text(encoding="utf-8"))
                self.assertEqual(meta["tipo"], "digestao")
                self.assertEqual(corpo, 'Corpo: "teste" ç')
