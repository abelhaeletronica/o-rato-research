import sys
from pathlib import Path
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import rato_toca


class BuscaDuplaTests(unittest.TestCase):
    def comandos(self):
        return [
            ("BGE-M3", ["python", "farejar.py", "buscar", "mesma consulta", "--busca", "conceitual", "--embedding", "bge-m3", "--provedor-embedding", "ollama"]),
            ("OpenAI", ["python", "farejar.py", "buscar", "mesma consulta", "--busca", "conceitual", "--embedding", "text-embedding-3-small", "--provedor-embedding", "openai"]),
        ]

    def comandos_hibridos(self):
        return [
            ("Híbrida · BGE-M3 + FTS", ["python", "farejar.py", "buscar", "mesma consulta", "--busca", "hibrida", "--embedding", "bge-m3", "--provedor-embedding", "ollama"]),
            ("Híbrida · OpenAI + FTS", ["python", "farejar.py", "buscar", "mesma consulta", "--busca", "hibrida", "--embedding", "text-embedding-3-small", "--provedor-embedding", "openai"]),
        ]

    @patch.object(rato_toca, "pausar")
    @patch.object(rato_toca, "confirmar", return_value=True)
    @patch.object(rato_toca.subprocess, "run")
    def test_mesma_consulta_em_blocos_separados(self, run, _confirmar, _pausar):
        run.side_effect = [type("R", (), {"returncode": 0})(), type("R", (), {"returncode": 0})()]
        retornos = rato_toca.rodar_buscas_conceituais_separadas(self.comandos())
        self.assertEqual(retornos, [0, 0])
        self.assertEqual(run.call_count, 2)
        chamadas = [call.args[0] for call in run.call_args_list]
        self.assertEqual(chamadas[0][3], "mesma consulta")
        self.assertEqual(chamadas[1][3], "mesma consulta")
        self.assertIn("ollama", chamadas[0])
        self.assertIn("openai", chamadas[1])
        self.assertNotIn("backfill", " ".join(sum(chamadas, [])))

    @patch.object(rato_toca, "pausar")
    @patch.object(rato_toca, "confirmar", return_value=True)
    @patch.object(rato_toca.subprocess, "run")
    def test_falha_de_um_provedor_nao_impede_o_outro(self, run, _confirmar, _pausar):
        run.side_effect = [type("R", (), {"returncode": 1})(), type("R", (), {"returncode": 0})()]
        self.assertEqual(rato_toca.rodar_buscas_conceituais_separadas(self.comandos()), [1, 0])
        self.assertEqual(run.call_count, 2)

    @patch.object(rato_toca, "pausar")
    @patch.object(rato_toca, "confirmar", return_value=True)
    @patch.object(rato_toca.subprocess, "run", side_effect=OSError("provedor indisponível"))
    def test_erro_de_execucao_nao_aborta_segunda_busca(self, run, _confirmar, _pausar):
        self.assertEqual(rato_toca.rodar_buscas_conceituais_separadas(self.comandos()), [1, 1])
        self.assertEqual(run.call_count, 2)

    def test_comandos_nao_tem_fusao_nem_geracao(self):
        comandos = self.comandos()
        self.assertTrue(all("--busca" in args and args[args.index("--busca") + 1] == "conceitual" for _, args in comandos))
        self.assertFalse(any("backfill" in args or "--modo" in args for _, args in comandos))

    @patch.object(rato_toca, "pausar")
    @patch.object(rato_toca, "confirmar", return_value=True)
    @patch.object(rato_toca.subprocess, "run")
    def test_hibrida_ambos_em_blocos_independentes(self, run, _confirmar, _pausar):
        run.side_effect = [type("R", (), {"returncode": 0})(), type("R", (), {"returncode": 0})()]
        retornos = rato_toca.rodar_buscas_conceituais_separadas(self.comandos_hibridos())
        self.assertEqual(retornos, [0, 0])
        self.assertEqual(run.call_count, 2)
        chamadas = [call.args[0] for call in run.call_args_list]
        self.assertEqual([args[args.index("--busca") + 1] for args in chamadas], ["hibrida", "hibrida"])
        self.assertEqual([args[3] for args in chamadas], ["mesma consulta", "mesma consulta"])
        self.assertEqual([args[args.index("--provedor-embedding") + 1] for args in chamadas], ["ollama", "openai"])
        self.assertEqual([rotulo for rotulo, _ in self.comandos_hibridos()], [
            "Híbrida · BGE-M3 + FTS", "Híbrida · OpenAI + FTS"
        ])
        self.assertFalse(any("backfill" in args for args in chamadas))


if __name__ == "__main__":
    unittest.main()
