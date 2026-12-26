"""Testes unitários de configuração operacional centralizada (config_rato.py)."""

from __future__ import annotations

import importlib
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import config_rato
import digerir
import farejar
import rato_toca
import roer


class ConfigRatoTest(unittest.TestCase):
    def test_github_sem_destino_por_padrao_e_configuracao_estrita(self):
        import json
        with TemporaryDirectory() as tmp, patch.object(config_rato, "REPO_ROOT", Path(tmp)):
            self.assertEqual(config_rato.configuracao_github(), {})
            p = Path(tmp)/".rato/configuracao/github.json"
            p.parent.mkdir(parents=True)
            valid = {"sala": {"repositorio": "example/research", "numero": 1}}
            p.write_text(json.dumps(valid))
            self.assertEqual(config_rato.configuracao_github(), valid)
            p.write_text(json.dumps({"sala": {"repositorio": "example/research", "numero": 0}}))
            with self.assertRaises(ValueError):
                config_rato.configuracao_github()
            p.write_text(json.dumps({"token": "synthetic-not-a-credential"}))
            with self.assertRaises(ValueError):
                config_rato.configuracao_github()


    def test_importacao_sem_efeitos_colaterais_no_ambiente(self):
        with patch.dict(os.environ, {}, clear=True):
            importlib.reload(config_rato)
            self.assertNotIn("OPENAI_API_KEY", os.environ)

    def test_carregar_env_local_respeita_precedencia_e_ignora_comentarios(self):
        with TemporaryDirectory() as tmp:
            env_file = Path(tmp) / "chave.env"
            env_file.write_text(
                "# comentário\n"
                "OPENAI_API_KEY=\"sk-dummy-from-file\"\n"
                "OUTRA_VAR='valor-simples'\n"
                "LINHA_INVALIDA\n",
                encoding="utf-8",
            )
            with patch.dict(os.environ, {"OPENAI_API_KEY": "sk-dummy-existing"}, clear=True):
                config_rato.carregar_env_local(env_file)
                self.assertEqual(os.environ["OPENAI_API_KEY"], "sk-dummy-existing")
                self.assertEqual(os.environ["OUTRA_VAR"], "valor-simples")

            with patch.dict(os.environ, {}, clear=True):
                config_rato.carregar_env_local(env_file)
                self.assertEqual(os.environ["OPENAI_API_KEY"], "sk-dummy-from-file")

    def test_caminhos_padrao_preservados_nos_consumidores(self):
        self.assertEqual(roer.ENV_FILE_PADRAO, config_rato.ENV_FILE_PADRAO)
        self.assertEqual(farejar.ENV_FILE_PADRAO, config_rato.ENV_FILE_PADRAO)
        self.assertEqual(roer.SQLITE_BUSCA_PADRAO, config_rato.SQLITE_BUSCA_PADRAO)
        self.assertEqual(farejar.DB_PADRAO, config_rato.SQLITE_BUSCA_PADRAO)
        self.assertEqual(rato_toca.TEXTOS_PADRAO, str(config_rato.TEXTOS_ENTRADA_PADRAO))
        self.assertEqual(rato_toca.TEXTOS_POR_LIMPAR_PADRAO, str(config_rato.TEXTOS_POR_LIMPAR_PADRAO))
        self.assertEqual(rato_toca.PDFS_PADRAO, str(config_rato.PDFS_PADRAO))
        self.assertEqual(config_rato.TEXTOS_ENTRADA_PADRAO, Path("textos-limpos"))
        self.assertEqual(config_rato.TEXTOS_POR_LIMPAR_PADRAO, Path("textos-por-limpar"))

    def test_cacar_converte_para_area_de_triagem(self):
        for escolha in ("1", "4"):
            with self.subTest(escolha=escolha), \
                 patch.object(rato_toca, "cabecalho"), \
                 patch.object(rato_toca, "escolher", return_value=escolha), \
                 patch.object(rato_toca, "verificar_dependencias_pdf", return_value=True), \
                 patch.object(rato_toca, "selecionar_alvo_em_pasta", return_value="fontes/PDF/exemplo.pdf"), \
                 patch.object(rato_toca, "perguntar", side_effect=lambda nome, padrao="": padrao), \
                 patch.object(rato_toca, "adicionar_opcoes_docling"), \
                 patch.object(rato_toca, "adicionar_flag"), \
                 patch.object(rato_toca, "rodar", return_value=1) as rodar:
                rato_toca.menu_cacar()
                cmd = rodar.call_args.args[0]
                self.assertEqual(cmd[cmd.index("--saida") + 1], "textos-por-limpar")

    def test_digerir_usa_env_file_padrao_e_respeita_precedencia(self):
        self.assertEqual(digerir.carregar_env_local.__defaults__, (config_rato.ENV_FILE_PADRAO,))

        with TemporaryDirectory() as tmp:
            env_file = Path(tmp) / "chave.env"
            env_file.write_text("OPENAI_API_KEY=sk-dummy-rato-env\n", encoding="utf-8")
            with patch.dict(os.environ, {}, clear=True):
                digerir.carregar_env_local(env_file)
                self.assertEqual(os.environ["OPENAI_API_KEY"], "sk-dummy-rato-env")
            with patch.dict(os.environ, {"OPENAI_API_KEY": "sk-dummy-ambiente"}, clear=True):
                digerir.carregar_env_local(env_file)
                self.assertEqual(os.environ["OPENAI_API_KEY"], "sk-dummy-ambiente")
