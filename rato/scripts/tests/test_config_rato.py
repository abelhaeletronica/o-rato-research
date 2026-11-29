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
import escavar
import farejar
import rato_toca
import roer


class ConfigRatoTest(unittest.TestCase):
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
        self.assertEqual(rato_toca.PDFS_PADRAO, str(config_rato.PDFS_PADRAO))

    def test_escavar_e_digerir_usam_env_file_padrao_e_respeitam_precedencia(self):
        self.assertEqual(escavar.carregar_env_local.__defaults__, (config_rato.ENV_FILE_PADRAO,))
        self.assertEqual(digerir.carregar_env_local.__defaults__, (config_rato.ENV_FILE_PADRAO,))

        with TemporaryDirectory() as tmp:
            env_file = Path(tmp) / "chave.env"
            env_file.write_text("OPENAI_API_KEY=sk-dummy-rato-env\n", encoding="utf-8")
            for fn in (escavar.carregar_env_local, digerir.carregar_env_local):
                with patch.dict(os.environ, {}, clear=True):
                    fn(env_file)
                    self.assertEqual(os.environ["OPENAI_API_KEY"], "sk-dummy-rato-env")
                with patch.dict(os.environ, {"OPENAI_API_KEY": "sk-dummy-ambiente"}, clear=True):
                    fn(env_file)
                    self.assertEqual(os.environ["OPENAI_API_KEY"], "sk-dummy-ambiente")
