import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import rato_toca


class TocaRoerTests(unittest.TestCase):
    def gerar_comando(self, modo, escolhas, modelos=None, codigo=0):
        import os
        with patch.dict(os.environ, {"RATO_IDIOMA": "pt"}), \
             patch.object(rato_toca, "escolher_por_inicial", return_value=modo), \
             patch.object(rato_toca, "escolher_numerado", side_effect=escolhas), \
             patch.object(rato_toca, "perguntar", side_effect=lambda nome, padrao="": (modelos or {}).get(nome, padrao)), \
             patch.object(rato_toca, "selecionar_arquivo_markdown", return_value="exemplo.md"), \
             patch.object(rato_toca, "adicionar_flag"), \
             patch.object(rato_toca, "rodar", return_value=codigo) as rodar:
            rato_toca.menu_roer()
            return rodar.call_args.args[0]

    def test_terra_aplica_perfil_sem_perguntas_adicionais(self):
        args = self.gerar_comando("completo", ["openai"])
        i = args.index("--orcamento-leitura-openai")
        self.assertEqual(args[i+1], "1800")
        i = args.index("--orcamento-sintese-openai")
        self.assertEqual(args[i+1:i+6], ["2500", "4000", "6000", "--orcamento-ficha-openai", "10000"])
        self.assertIn("--reutilizar-orcamentos-openai", args)

    def test_ollama_e_outro_modelo_openai_conservam_orcamentos(self):
        for args in (
            self.gerar_comando("completo", ["ollama"]),
            self.gerar_comando("completo", ["openai"], {
                "Modelo OpenAI para leitura": "outro", "Modelo OpenAI para ficha": "outro",
            }),
        ):
            self.assertFalse(any(arg.startswith("--orcamento-") for arg in args))

    def test_hibrido_aplica_apenas_o_orcamento_da_etapa_terra(self):
        args = self.gerar_comando("completo", ["hibrido", "ollama", "ollama", "openai"])
        self.assertNotIn("--orcamento-leitura-openai", args)
        self.assertIn("--orcamento-ficha-openai", args)

    def test_retomadas_com_cache_obrigatorio(self):
        args = self.gerar_comando("retomar", ["openai", "ficha"])
        self.assertIn("--retomar-apenas-ficha-final", args)
        args = self.gerar_comando("retomar", ["openai", "3"])
        i = args.index("--retomar-sintese-openai-na-rodada")
        self.assertEqual(args[i+1], "3")

    def test_comunica_codigos_operacionais(self):
        for codigo, trecho in ((1, "incompleto"), (2, "pré-requisitos")):
            with self.subTest(codigo=codigo), patch.object(rato_toca.console, "print") as imprimir:
                self.gerar_comando("completo", ["ollama"], codigo=codigo)
                self.assertTrue(any(trecho in str(c.args) for c in imprimir.call_args_list))
