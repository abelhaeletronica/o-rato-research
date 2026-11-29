"""Testes unitários da composição pura de perfis e comandos CLI (Etapa 8a)."""

from __future__ import annotations

import unittest

from orcamentos_roer import (
    MODELO_OLLAMA_PADRAO,
    MODELO_TERRA,
    ORCAMENTO_FICHA_TERRA,
    ORCAMENTO_LEITURA,
    ORCAMENTOS_SINTESE_TERRA,
)
from perfis_rato import (
    compor_comando_digerir,
    compor_comando_escavar,
    compor_comando_farejar_conceituar,
    compor_comando_roer,
    compor_comandos_farejar_busca_dupla,
    modelo_embedding_padrao,
    modelo_padrao_etapa,
    resolver_provedores_farejar,
)


class PerfisRatoTests(unittest.TestCase):
    def test_modelos_padrao_e_provedores(self):
        self.assertEqual(modelo_embedding_padrao("openai"), "text-embedding-3-small")
        self.assertEqual(modelo_embedding_padrao("ollama"), "bge-m3")
        self.assertEqual(modelo_padrao_etapa("escavar", "ollama"), "qwen3:14b")
        self.assertEqual(modelo_padrao_etapa("farejar", "ollama"), "qwen3:8b")
        self.assertEqual(modelo_padrao_etapa("digerir", "openai"), MODELO_TERRA)
        self.assertEqual(resolver_provedores_farejar("hibrido"), ("ollama", "openai", "openai"))
        self.assertEqual(resolver_provedores_farejar("openai"), ("openai", "openai", "openai"))
        self.assertEqual(resolver_provedores_farejar("ollama"), ("ollama", "ollama", "ollama"))

    def test_compor_comando_roer_openai_terra_inclui_orcamentos(self):
        cmd = compor_comando_roer(
            "python",
            modo="completo",
            pasta="textos",
            saida="fichas/finais",
            leituras="fichas/leituras",
            embeddings=".emb",
            sqlite="banco.sqlite",
            provedor_embedding="openai",
            modelo_embedding="text-embedding-3-small",
            provedor_leitura="openai",
            modelo_leitura=MODELO_TERRA,
            provedor_ficha="openai",
            modelo_ficha=MODELO_TERRA,
            retomada=True,
            rodada_retomada="2",
            arquivo="ensaio.md",
        )
        self.assertIn("--orcamento-leitura-openai", cmd)
        self.assertEqual(cmd[cmd.index("--orcamento-leitura-openai") + 1], str(ORCAMENTO_LEITURA))
        self.assertIn("--orcamento-ficha-openai", cmd)
        self.assertEqual(cmd[cmd.index("--orcamento-ficha-openai") + 1], str(ORCAMENTO_FICHA_TERRA))
        idx_s = cmd.index("--orcamento-sintese-openai")
        self.assertEqual(cmd[idx_s + 1:idx_s + 4], list(map(str, ORCAMENTOS_SINTESE_TERRA)))
        self.assertIn("--reutilizar-orcamentos-openai", cmd)
        self.assertIn("--retomar-sintese-openai-na-rodada", cmd)
        self.assertEqual(cmd[cmd.index("--retomar-sintese-openai-na-rodada") + 1], "2")
        self.assertEqual(cmd[cmd.index("--arquivo") + 1], "ensaio.md")

    def test_compor_comando_roer_local_e_hibrido(self):
        cmd_local = compor_comando_roer(
            "python",
            modo="completo",
            pasta="textos",
            saida="fichas/finais",
            leituras="fichas/leituras",
            embeddings=".emb",
            sqlite="banco.sqlite",
            provedor_embedding="ollama",
            modelo_embedding="bge-m3",
            provedor_leitura="ollama",
            modelo_leitura=MODELO_OLLAMA_PADRAO,
            provedor_ficha="ollama",
            modelo_ficha=MODELO_OLLAMA_PADRAO,
            integridade="bons",
        )
        self.assertNotIn("--reutilizar-orcamentos-openai", cmd_local)
        self.assertEqual(cmd_local[cmd_local.index("--modelo") + 1], MODELO_OLLAMA_PADRAO)
        self.assertEqual(cmd_local[cmd_local.index("--modelo-consolidacao") + 1], MODELO_OLLAMA_PADRAO)
        self.assertEqual(cmd_local[cmd_local.index("--integridade") + 1], "bom-para-roer")

        cmd_hibrido = compor_comando_roer(
            "python",
            modo="indexar",
            pasta="textos",
            saida="fichas/finais",
            leituras="fichas/leituras",
            embeddings=".emb",
            sqlite="banco.sqlite",
            provedor_embedding="ollama",
            modelo_embedding="bge-m3",
            provedor_leitura="ollama",
            modelo_leitura="qwen3:8b",
            explicitar_provedor_leitura=True,
        )
        self.assertEqual(cmd_hibrido[cmd_hibrido.index("--provedor-leitura") + 1], "ollama")
        self.assertNotIn("--provedor-ficha", cmd_hibrido)

    def test_compor_comandos_escavar_farejar_digerir(self):
        self.assertEqual(
            compor_comando_escavar("py", leitura="l.md", saida="out", provedor="openai", modelo=MODELO_TERRA)[-2:],
            ["--modelo-openai", MODELO_TERRA],
        )
        dupla = compor_comandos_farejar_busca_dupla(
            "py", consulta="c", busca="hibrida", modelo_ollama="bge-m3", modelo_openai="text-embedding-3-small"
        )
        self.assertEqual(len(dupla), 2)
        self.assertIn("BGE-M3 + FTS", dupla[0][0])
        self.assertIn("OpenAI + FTS", dupla[1][0])
        self.assertIn("--modelo-chat", compor_comando_farejar_conceituar(
            "py", consulta="c", busca="hibrida", modelo_embedding="bge-m3", provedor_embedding="ollama",
            provedor_chat="openai", modelo_chat=MODELO_TERRA, provedor_relacoes="openai",
            modelo_relacoes=MODELO_TERRA, pasta_saida="fichas/conceitos",
        ))
        self.assertEqual(
            compor_comando_digerir("py", provedor="ollama", modelo="qwen3:14b")[-4:],
            ["--provedor", "ollama", "--modelo", "qwen3:14b"],
        )


if __name__ == "__main__":
    unittest.main()
