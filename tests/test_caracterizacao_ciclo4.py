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
import farejar
import fluxo_estruturado_roer
import rato_toca
import registros_roer
import roer
import indices_historicos


def _sha256_canonico(valor) -> str:
    if not isinstance(valor, str):
        valor = json.dumps(valor, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(valor.encode("utf-8")).hexdigest()


class CaracterizacaoPromptsEEsquemasTest(unittest.TestCase):
    def test_prompt_relacoes_ficha_investigacao(self):
        self.assertEqual(
            _sha256_canonico(farejar.PROMPT_AVALIAR_RELACOES),
            "223fdeda0aecfe36cf5d05082236a4a40bae8471d10b8eceff8008c21fec8bf3",
        )

    def test_prompts_efetivos_identicos_a_referencia_53e3530(self):
        self.assertEqual(
            _sha256_canonico(roer.PROMPT_LEITURA_BRUTA),
            "4cf36ed8bedfe248778dfee5d820e87315e1a5466df4b08ce5d14b4ded71014c",
        )
        self.assertFalse(hasattr(roer, "PROMPT_INTERMEDIARIO"))
        self.assertEqual(
            _sha256_canonico(roer.PROMPT_CONSOLIDAR),
            "6f97345f708467732d30c7feb7971d1bdfea7ffa055aad4437797ac95597ee3f",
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
        p_cond = fluxo_estruturado_roer.pedido_condensacao(
            "Doc Teste", u, registros_roer.serializar(u)
        )
        self.assertIn("conceitos estruturantes", p_cond)
        self.assertNotIn("recorrencias:", p_cond)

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
    def test_renderizacao_estruturada_e_publicacao_digerir_farejar(self):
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
            with patch.object(digerir, "DIGESTOES_DIR", pasta / "digestoes"):
                arq_dig = digerir.salvar_digestao("Corpo digestão", "openai", "gpt-6.1-terra")
                self.assertIn("tipo: digestao", arq_dig.read_text(encoding="utf-8"))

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
    def test_comandos_digerir_farejar(self):
        with patch.object(rato_toca, "escolher", side_effect=["1", "1"]), \
                patch.object(rato_toca, "escolher_numerado", return_value="openai"), \
                patch.object(rato_toca, "perguntar", side_effect=["gpt-6.1-terra", "30"]), \
                patch.object(rato_toca, "adicionar_flag"), \
                patch.object(rato_toca, "rodar") as rodar:
            with patch("percurso.iniciar_atualizacoes") as atualizar:
                rato_toca.menu_digerir()
            atualizar.assert_called_once()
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
            indices_historicos.indexar_chunks_sqlite(doc_roer, ["Primeiro parágrafo.", "Segundo parágrafo."], db)
            self.assertIsNotNone(doc_roer.get("obra_id"))
            self.assertEqual(doc_roer.get("papel"), "fonte_textual")

            with sqlite3.connect(db) as conn:
                self.assertEqual(conn.execute("SELECT count(*) FROM obras").fetchone()[0], 1)
                self.assertEqual(conn.execute("SELECT count(*) FROM chunks").fetchone()[0], 2)
                self.assertEqual(
                    conn.execute("SELECT count(*) FROM passagens_fts WHERE passagens_fts MATCH 'Segundo'").fetchone()[0],
                    1,
                )

            jsonl_path = indices_historicos.vetorizar_leituras_interpretativas(
                doc_roer, ["Leitura 1", "Leitura 2"], pasta / "emb", "bge-m3", "ollama",
                lambda *_: [[0.5, 0.5], [0.1, 0.9]], caminho_origem=str(doc_roer["caminho"]))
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
