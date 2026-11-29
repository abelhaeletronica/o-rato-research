"""Testes de caracterização e invariantes do Ciclo 4 (referência: commit 53e3530)."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import contratos_roer
import digerir
import escavar
import farejar
import fluxo_estruturado_roer
import rato_toca
import registros_roer
import roer


def _sha256_canonico(valor) -> str:
    if not isinstance(valor, str):
        valor = json.dumps(valor, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(valor.encode("utf-8")).hexdigest()


class CaracterizacaoPromptsEEsquemasTest(unittest.TestCase):
    def test_prompts_efetivos_identicos_a_referencia_53e3530(self):
        self.assertEqual(
            _sha256_canonico(roer.PROMPT_LEITURA_BRUTA),
            "4cf36ed8bedfe248778dfee5d820e87315e1a5466df4b08ce5d14b4ded71014c",
        )
        self.assertEqual(
            _sha256_canonico(roer.PROMPT_INTERMEDIARIO),
            "5e31e2d99192923f7f2374f13e2b54c84b32124873b783c3eaeae532ba0e85e1",
        )
        self.assertEqual(
            _sha256_canonico(roer.PROMPT_CONSOLIDAR),
            "6f97345f708467732d30c7feb7971d1bdfea7ffa055aad4437797ac95597ee3f",
        )
        self.assertEqual(
            _sha256_canonico(escavar.PROMPT_ESCAVAR),
            "6719975ded109956e3aa6f8d0cec87fdf0c45a3ac565cd3c9e5425882fbcf06f",
        )
        self.assertEqual(
            _sha256_canonico(farejar.PROMPT_AVALIAR_RELACOES),
            "5d786709dc44444075efd0c3949a98980073a9231f2e68ad22185368a5e44b09",
        )

        p_raw = roer.PROMPT_LEITURA_BRUTA.format(
            titulo="Doc Teste", parte_atual=1, total_partes=2, chunk="Trecho exemplo."
        )
        p_leitura_json = fluxo_estruturado_roer.pedido_leitura(
            "Doc Teste", 1, 2, "Trecho exemplo."
        )
        self.assertEqual(
            _sha256_canonico(p_leitura_json),
            "29146599abfa29ba3b51ef8a0f51da94014c0d354f041dd0d2c75eb7dc840b14",
        )

        u = [
            fluxo_estruturado_roer.unidade(
                "[Parte 1]", {1}, {"movimento": "M"}, "leitura_json", {1}
            )
        ]
        p_sint = fluxo_estruturado_roer.pedido_sintese(
            "Doc Teste", u, registros_roer.serializar(u)
        )
        self.assertEqual(
            _sha256_canonico(p_sint),
            "88626f4f44ae57b75aa660d25fbc63196d73a6c669470f7e3bfe45c48e77dba7",
        )

        p_ficha = fluxo_estruturado_roer.pedido_ficha(
            "Doc Teste", registros_roer.serializar(u)
        )
        self.assertEqual(
            _sha256_canonico(p_ficha),
            "fb7fd53a2cce745a73091fbaee6d8934458d2e9de744dd8c2b96c31f857f1baa",
        )

    def test_esquemas_json_identicos_a_referencia_53e3530(self):
        self.assertEqual(
            _sha256_canonico(contratos_roer.ESQUEMA_LEITURA),
            "ed47ea42a5986145710d44a97d2287096e959a1b51712dcbbee40b02cb96a3b2",
        )
        self.assertEqual(
            _sha256_canonico(contratos_roer.ESQUEMA_SINTESE),
            "e02a2cf0b4e64ce7620ef2adfcb684f64cabe5b01defd56fa5c9d7c360f09583",
        )
        self.assertEqual(
            _sha256_canonico(contratos_roer.ESQUEMA_FICHA),
            "0fb86f76f10bf60ceed2339151f69b12d0a977ab8124fc30e2fe8aff32b0359d",
        )

    def test_assinaturas_v2_e_v3_identicas_a_referencia_53e3530(self):
        sig_ol = roer.assinatura_inferencia(
            "ollama", "qwen3.5:9b", "leitura", 1800, 0.2, 8192, think=False
        )
        sig_oa = roer.assinatura_inferencia(
            "openai", "gpt-6.1-terra", "ficha_final", 10000, 0.5
        )
        self.assertEqual(
            _sha256_canonico(sig_ol),
            "76a2e02eef7054821cc333cf22c32e42bf11ca0140e373f784114954bb750875",
        )
        self.assertEqual(
            _sha256_canonico(sig_oa),
            "00884b8c486a475fec951ca827054647c5cca949527058381f5262f593e106d2",
        )
        self.assertEqual(
            roer.hash_chunk("texto", "ollama:qwen3.5:9b", "prompt", sig_ol),
            "05d3aa70ba438918d7fa571ef9af533f10a845334924bb2c133d511d823fb896",
        )

        with TemporaryDirectory() as tmp:
            fonte = Path(tmp) / "fonte.md"
            fonte.write_text("Conteúdo", encoding="utf-8")
            reg = registros_roer.RegistrosRoer(Path(tmp) / "registros", fonte)
            self.assertEqual(reg.fonte["sha256"], _sha256_canonico("Conteúdo"))
            self.assertEqual(
                reg.pasta.name,
                _sha256_canonico("Conteúdo"),
            )


class CaracterizacaoSaidasDocumentaisTest(unittest.TestCase):
    def test_renderizacao_estruturada_e_publicacao_escavar_digerir_farejar(self):
        leitura_obj = {
            "natureza_do_trecho": "paratextual",
            "movimento": "Apresentação.",
            "conceitos_estruturantes": ["Forma", "Ensaio"],
            "zonas_densas": ["Tensão local"],
            "referencias": ["Adorno"],
            "palavras_chave": ["ensaio", "forma"],
        }
        md_leitura = contratos_roer.render_leitura(leitura_obj, 2)
        self.assertIn("MOVIMENTO:\n[Parte 2]\nMATERIAL PARATEXTUAL\nApresentação.", md_leitura)
        self.assertIn("PALAVRAS-CHAVE:\nensaio, forma", md_leitura)

        sintese_obj = {
            "partes_declaradas": [1, 2],
            "recorrencias": [{"texto": "Recorrência.", "partes_referidas": [1]}],
            "relacoes": [{"texto": "Relação.", "partes_referidas": [2]}],
            "passagens_densas": [{"texto": "Passagem.", "partes_referidas": []}],
            "zonas_de_baixa_confianca": [{"texto": "Dúvida.", "partes_referidas": [1, 2]}],
            "autores_obras": [],
            "palavras_chave": ["ensaio"],
        }
        md_sintese = contratos_roer.render_sintese(sintese_obj)
        self.assertIn("PARTES-COBERTAS:\n[Parte 1], [Parte 2]", md_sintese)
        self.assertIn("AUTORES-OBRAS:\nNão identificado", md_sintese)

        ficha_obj = {
            campo: [{"texto": f"Texto {campo}.", "partes_referidas": [1]}]
            for campo in contratos_roer.CAMPOS_FICHA
        } | {"palavras_chave_finais": ["M.C. Escher", "curvatura"]}
        md_ficha, kws = contratos_roer.render_ficha(ficha_obj)
        self.assertIn("**Movimento geral**\nTexto movimento_geral. [Parte 1]", md_ficha)
        self.assertEqual(kws, ["M.C. Escher", "curvatura"])

        with TemporaryDirectory() as tmp:
            pasta = Path(tmp)
            leitura_path = pasta / "LEITURA_teste.md"
            saida_esc = escavar.montar_saida(
                {"titulo": "Obra", "author": "Autor"},
                leitura_path,
                "CONDICOES-DA-ABSTRACAO:\nOK",
                "ollama",
                "qwen3:14b",
            )
            self.assertIn("tipo: condicoes-abstracao", saida_esc)
            self.assertIn("# Condições da abstração · Obra", saida_esc)

            with patch.object(digerir, "DIGESTOES_DIR", pasta / "digestoes"), \
                    patch.object(digerir, "COSTURAS_DIR", pasta / "costuras"):
                arq_dig = digerir.salvar_digestao("Corpo digestão", "openai", "gpt-6.1-terra")
                arq_cos = digerir.salvar_costura("Corpo costura", ["FICHA_a.md"], "ollama", "qwen3:14b")
                arq_cmp = digerir.salvar_comparacao_costuras(
                    "Corpo comp", ["costura_a.md"], "openai", "gpt-6.1-terra"
                )
                self.assertIn("tipo: digestao", arq_dig.read_text(encoding="utf-8"))
                self.assertIn("tipo: costura", arq_cos.read_text(encoding="utf-8"))
                self.assertIn("tipo: comparacao-costuras", arq_cmp.read_text(encoding="utf-8"))

            arq_conc = farejar.salvar_ficha_conceitual(
                "gesto material",
                "# Ficha conceitual: gesto material",
                "Sem força.",
                [{"titulo": "Doc", "caminho": "a.md", "parte": 1, "score": 0.9, "modo_busca": "hibrida"}],
                pasta / "conceitos",
                "gpt-6.1-terra",
                "gpt-6.1-terra",
                "openai",
                "openai",
                "ollama",
                "bge-m3",
            )
            self.assertIn("tipo: ficha-conceitual", arq_conc.read_text(encoding="utf-8"))


class CaracterizacaoCLITocaTest(unittest.TestCase):
    def test_comandos_escavar_digerir_farejar(self):
        with patch.object(rato_toca, "selecionar_arquivo_em_pasta", return_value="fichas/leituras-brutas/LEITURA_a.md"), \
                patch.object(rato_toca, "escolher_numerado", return_value="openai"), \
                patch.object(rato_toca, "perguntar", return_value="gpt-6.1-terra"), \
                patch.object(rato_toca, "adicionar_flag"), \
                patch.object(rato_toca, "rodar") as rodar:
            rato_toca.menu_escavar()
            cmd = rodar.call_args.args[0]
            self.assertTrue(cmd[1].endswith("escavar.py"))
            self.assertIn("--provedor", cmd)
            self.assertIn("openai", cmd)

        with patch.object(rato_toca, "escolher", side_effect=["1", "1"]), \
                patch.object(rato_toca, "escolher_numerado", return_value="openai"), \
                patch.object(rato_toca, "perguntar", side_effect=["gpt-6.1-terra", "30"]), \
                patch.object(rato_toca, "adicionar_flag"), \
                patch.object(rato_toca, "rodar") as rodar:
            rato_toca.menu_digerir()
            cmd = rodar.call_args.args[0]
            self.assertTrue(cmd[1].endswith("digerir.py"))
            self.assertIn("--dias", cmd)
            self.assertIn("30", cmd)


class CaracterizacaoPersistenciaSQLiteEmbeddingsTest(unittest.TestCase):
    def test_sqlite_fts_identidade_e_embeddings(self):
        with TemporaryDirectory() as tmp:
            pasta = Path(tmp)
            db = pasta / "banco.sqlite"
            md = pasta / "artigo.md"
            md.write_text("---\ntitulo: Artigo Teste\n---\n\nPrimeiro parágrafo.\n\nSegundo parágrafo.", encoding="utf-8")

            doc_roer = roer.ler_arquivo(md)
            roer.indexar_chunks_sqlite(doc_roer, ["Primeiro parágrafo.", "Segundo parágrafo."], db)
            self.assertIsNotNone(doc_roer.get("obra_id"))
            self.assertEqual(doc_roer.get("papel"), "fonte_textual")

            with sqlite3.connect(db) as conn:
                self.assertEqual(conn.execute("SELECT count(*) FROM obras").fetchone()[0], 1)
                self.assertEqual(conn.execute("SELECT count(*) FROM chunks").fetchone()[0], 2)
                self.assertEqual(
                    conn.execute("SELECT count(*) FROM chunks_fts WHERE chunks_fts MATCH 'Segundo'").fetchone()[0],
                    1,
                )

            with patch.object(roer, "chamar_embeddings", return_value=[[0.5, 0.5], [0.1, 0.9]]):
                jsonl_path = roer.gerar_embeddings_documento(
                    doc_roer, ["Leitura 1", "Leitura 2"], pasta / "emb", "bge-m3", "ollama"
                )
            linhas = [json.loads(l) for l in jsonl_path.read_text(encoding="utf-8").splitlines() if l.strip()]
            self.assertEqual(len(linhas), 2)
            self.assertEqual(linhas[0]["texto_sha256"], _sha256_canonico("Leitura 1"))

            conn_f = farejar.conectar(db)
            try:
                md_ficha = pasta / "FICHA_artigo.md"
                md_ficha.write_text("---\ntitulo: Ficha Teste\nobra_id: 1\n---\n\nConteúdo argila.", encoding="utf-8")
                status = farejar.inserir_documento(conn_f, farejar.ler_documento(md_ficha), None)
                self.assertEqual(status, "indexado")
                hits = farejar.buscar_textual(conn_f, "argila", 5)
                self.assertEqual(len(hits), 1)
                self.assertEqual(hits[0]["tipo"], "ficha")
            finally:
                conn_f.close()
