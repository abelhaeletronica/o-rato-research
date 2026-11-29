import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import digerir
import escavar
import farejar
import openai_responses as api
import rato_toca
from orcamentos_roer import MODELO_TERRA


class Resposta:
    def __init__(self, dados):
        self.dados = dados

    def raise_for_status(self):
        pass

    def json(self):
        return self.dados


class TestModulosOpenAI(unittest.TestCase):
    def test_orcamentos_e_registro_das_duas_tentativas(self):
        uso = {"input_tokens": 1000, "output_tokens": 200,
               "input_tokens_details": {"cached_tokens": 100},
               "output_tokens_details": {"reasoning_tokens": 12}}
        casos = [
            (escavar.chamar_openai, {}, 4400, 8800, "escavar"),
            (farejar.chamar_openai, {"num_predict": 4200, "operacao": "farejar.ficha"}, 4200, 8400, "farejar.ficha"),
            (farejar.chamar_openai, {"num_predict": 5200, "operacao": "farejar.relacoes"}, 5200, 10400, "farejar.relacoes"),
            (digerir.chamar_openai, {"operacao": "digerir.costura"}, 5000, 10000, "digerir.costura"),
        ]
        for chamar, opcoes, inicial, ampliado, operacao in casos:
            with self.subTest(operacao=operacao), tempfile.TemporaryDirectory() as pasta:
                log = Path(pasta) / "uso.jsonl"
                respostas = [
                    Resposta({"status": "incomplete", "output_text": "Parcial",
                              "incomplete_details": {"reason": "max_output_tokens"}, "usage": uso}),
                    Resposta({"status": "completed", "output": [{"content": [{"type": "output_text", "text": "Ficha"}]}],
                              "usage": uso}),
                ]
                with patch.object(api, "LOG_OPERACOES", log), \
                     patch.dict("os.environ", {"OPENAI_API_KEY": "fake"}), \
                     patch.object(api.requests, "post", side_effect=respostas) as post:
                    self.assertEqual(chamar("Prompt privado", MODELO_TERRA, **opcoes), "Ficha")
                for pedido, limite in zip(post.call_args_list, (inicial, ampliado), strict=True):
                    self.assertEqual(pedido.kwargs["json"], {
                        "model": MODELO_TERRA, "input": "Prompt privado",
                        "max_output_tokens": limite, "store": False,
                    })
                    self.assertEqual(pedido.kwargs["timeout"], 600)
                texto = log.read_text()
                self.assertNotIn("Prompt privado", texto)
                eventos = [json.loads(linha) for linha in texto.splitlines()]
                self.assertEqual([e["status"] for e in eventos], ["incomplete", "completed"])
                for evento in eventos:
                    self.assertEqual(evento["operacao"], operacao)
                    self.assertEqual(evento["usage"], uso)
                    self.assertAlmostEqual(evento["custo_estimado_usd"], 0.001905)

    def test_vazio_e_incompleto_sem_corte_nao_repetem(self):
        for dados in (
            {"status": "completed", "output_text": "   "},
            {"status": "incomplete", "output_text": "Parcial", "incomplete_details": {"reason": "content_filter"}},
        ):
            with self.subTest(dados=dados), tempfile.TemporaryDirectory() as pasta:
                with patch.object(api, "LOG_OPERACOES", Path(pasta) / "uso.jsonl"), \
                     patch.object(api, "solicitar_resposta", return_value=dados) as pedir:
                    with self.assertRaises(RuntimeError):
                        escavar.chamar_openai("x", MODELO_TERRA)
                    with self.assertRaisesRegex(RuntimeError, "ERRO ao chamar"):
                        farejar.chamar_openai("x", MODELO_TERRA)
                    self.assertIsNone(digerir.chamar_openai("x", MODELO_TERRA))
                self.assertEqual(pedir.call_count, 3)

    def test_segundo_corte_recusa_texto_parcial_sem_terceira_chamada(self):
        parcial = {"status": "incomplete", "output_text": "Parcial",
                   "incomplete_details": {"reason": "max_output_tokens"}}
        with tempfile.TemporaryDirectory() as pasta, \
             patch.object(api, "LOG_OPERACOES", Path(pasta) / "uso.jsonl"), \
             patch.object(api, "solicitar_resposta", return_value=parcial) as pedir:
            with self.assertRaisesRegex(RuntimeError, "max_output_tokens"):
                escavar.chamar_openai("x", MODELO_TERRA)
            self.assertEqual(pedir.call_count, 2)

    def test_toca_usa_terra(self):
        import os
        with patch.dict(os.environ, {"RATO_IDIOMA": "pt"}):
            for menu, escolhas, flags in (
                (rato_toca.menu_escavar, [], ["--modelo-openai"]),
                (rato_toca.menu_farejar, ["3", "hibrida"], ["--modelo-chat", "--modelo-relacoes"]),
                (rato_toca.menu_digerir, ["2"], ["--modelo"]),
            ):
                with self.subTest(menu=menu.__name__), \
                     patch.object(rato_toca, "escolher", side_effect=escolhas), \
                     patch.object(rato_toca, "escolher_numerado", return_value="openai"), \
                     patch.object(rato_toca, "perguntar", side_effect=lambda nome, padrao="": "ensaio" if nome == "Consulta" else padrao), \
                     patch.object(rato_toca, "selecionar_arquivo_em_pasta", return_value="exemplo.md"), \
                     patch.object(rato_toca, "adicionar_flag"), patch.object(rato_toca, "rodar") as rodar:
                    menu()
                    comando = rodar.call_args.args[0]
                    for flag in flags:
                        self.assertEqual(comando[comando.index(flag) + 1], MODELO_TERRA)
