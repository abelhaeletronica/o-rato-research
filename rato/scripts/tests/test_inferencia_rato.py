"""Testes de caracterização dos clientes de inferência Ollama e embeddings (Etapa 5)."""

from __future__ import annotations

import os
import unittest
from unittest.mock import Mock, patch

import requests

import digerir
import escavar
import farejar
import geracao_estruturada_roer
import inferencia_rato
import roer


def _mock_response(payload: dict, status_code: int = 200) -> Mock:
    resp = Mock()
    resp.status_code = status_code
    resp.json.return_value = payload
    if status_code >= 400:
        resp.raise_for_status.side_effect = requests.HTTPError(f"HTTP {status_code}", response=resp)
    else:
        resp.raise_for_status.return_value = None
    return resp


class CaracterizacaoClientesOllamaTest(unittest.TestCase):
    def test_roer_chamar_ollama_payload_think_omitido_true_false_e_truncado(self):
        with patch.object(inferencia_rato.requests, "post", return_value=_mock_response(
            {"response": "Texto válido", "done": True, "done_reason": "stop", "prompt_eval_count": 10, "eval_count": 5}
        )) as post:
            out = roer.chamar_ollama("prompt", "qwen3.5:9b", tentativas=1, num_predict=1800, num_ctx=8192, temperature=0.2, think=None)
            self.assertEqual(out, "Texto válido")
            payload = post.call_args.kwargs["json"]
            self.assertNotIn("think", payload)
            self.assertEqual(payload["options"], {"temperature": 0.2, "num_predict": 1800, "num_ctx": 8192})
            self.assertEqual(post.call_args.kwargs["timeout"], roer.TIMEOUT_SEGUNDOS)

            roer.chamar_ollama("prompt", "qwen3.5:9b", tentativas=1, think=False)
            self.assertIs(post.call_args.kwargs["json"]["think"], False)

            roer.chamar_ollama("prompt", "qwen3.5:9b", tentativas=1, think=True)
            self.assertIs(post.call_args.kwargs["json"]["think"], True)

        # Resposta vazia com thinking é rejeitada sem retry quando tentativas=1
        with patch.object(inferencia_rato.requests, "post", return_value=_mock_response(
            {"response": "", "thinking": "raciocínio", "done": True, "done_reason": "stop"}
        )), self.assertRaises(roer.FalhaGeracao):
            roer.chamar_ollama("prompt", "qwen3.5:9b", tentativas=1)

    def test_geracao_estruturada_ollama_payload_e_erros(self):
        esquema = {"type": "object", "properties": {"a": {"type": "string"}}}
        assinatura = {"options": {"temperature": 0.2, "num_predict": 1800, "num_ctx": 8192}, "think": False}
        with patch.object(inferencia_rato.requests, "post", return_value=_mock_response(
            {"response": '{"a":"ok"}', "done": True, "done_reason": "stop"}
        )) as post:
            texto, _ = geracao_estruturada_roer.gerar(
                "prompt", esquema, assinatura, provedor="ollama", modelo="qwen3.5:9b", etapa="leitura"
            )
            self.assertEqual(texto, '{"a":"ok"}')
            payload = post.call_args.kwargs["json"]
            self.assertEqual(payload["format"], esquema)
            self.assertIs(payload["think"], False)
            self.assertFalse(payload["stream"])
            self.assertEqual(post.call_args.kwargs["timeout"], roer.TIMEOUT_SEGUNDOS)

        # done_reason != stop falha sem retry
        with patch.object(inferencia_rato.requests, "post", return_value=_mock_response(
            {"response": '{"a":', "done": True, "done_reason": "length"}
        )) as post, self.assertRaises(roer.FalhaGeracao):
            geracao_estruturada_roer.gerar(
                "prompt", esquema, assinatura, provedor="ollama", modelo="qwen3.5:9b", etapa="leitura"
            )
        self.assertEqual(post.call_count, 1)

    def test_escavar_digerir_farejar_payloads_e_politicas(self):
        with patch.object(inferencia_rato.requests, "post", return_value=_mock_response({"response": " Escavado "})) as post:
            self.assertEqual(escavar.chamar_ollama("p", "qwen3:14b"), "Escavado")
            payload = post.call_args.kwargs["json"]
            self.assertEqual(payload["options"], {"temperature": 0.4, "num_predict": 2200, "num_ctx": 16384})
            self.assertEqual(post.call_args.kwargs["timeout"], escavar.TIMEOUT_SEGUNDOS)

        with patch.object(inferencia_rato.requests, "post", side_effect=[
            requests.Timeout("t1"),
            _mock_response({"response": "Digerido"}),
        ]) as post, patch.object(digerir.time, "sleep"):
            self.assertEqual(digerir.chamar_ollama("p", "qwen3:14b", timeout=120, tentativas=2), "Digerido")
            self.assertEqual(post.call_count, 2)
            self.assertNotIn("options", post.call_args.kwargs["json"])
            self.assertEqual(post.call_args.kwargs["timeout"], 120)

        with patch.object(farejar.requests, "post", return_value=_mock_response({"response": " Conceito "})) as post:
            self.assertEqual(farejar.chamar_qwen("p", "qwen3:8b", num_predict=3200), "Conceito")
            self.assertEqual(post.call_args.kwargs["json"]["options"], {"num_predict": 3200, "temperature": 0.4})
            self.assertEqual(post.call_args.kwargs["timeout"], 600)


class CaracterizacaoEmbeddingsClientesTest(unittest.TestCase):
    def test_roer_embeddings_ollama_fallback_e_openai_lote(self):
        # Ollama /api/embed com fallback para /api/embeddings
        with patch.object(roer.requests, "post", side_effect=[
            requests.RequestException("404"),
            requests.RequestException("404"),
            requests.RequestException("404"),
            _mock_response({"embedding": [0.1, 0.2]}),
        ]) as post, patch.object(roer.time, "sleep"):
            vetores = roer.chamar_ollama_embeddings(["txt"], "bge-m3")
            self.assertEqual(vetores, [[0.1, 0.2]])
            self.assertEqual(post.call_args.args[0], roer.OLLAMA_EMBED_LEGACY_URL)

        # OpenAI embeddings contabiliza uso
        with patch.dict(os.environ, {"OPENAI_API_KEY": "sk-dummy"}, clear=True), \
                patch.object(roer.requests, "post", return_value=_mock_response({
                    "data": [{"index": 0, "embedding": [0.3, 0.4]}],
                    "usage": {"total_tokens": 7},
                })) as post:
            vetores = roer.chamar_openai_embeddings(["txt"], "text-embedding-3-small", tentativas=1)
            self.assertEqual(vetores, [[0.3, 0.4]])
            self.assertEqual(post.call_args.args[0], roer.OPENAI_EMBEDDINGS_URL)

    def test_farejar_embeddings_ollama_e_openai_retornam_none_em_falha(self):
        with patch.object(farejar.requests, "post", side_effect=requests.RequestException("erro")):
            self.assertIsNone(farejar.embedding_ollama("txt", "bge-m3"))

        with patch.dict(os.environ, {}, clear=True):
            self.assertIsNone(farejar.embedding_openai("txt", "text-embedding-3-small"))

    def test_farejar_falha_de_inferencia_levanta_erro_e_nao_salva_ficha(self):
        from argparse import Namespace
        from pathlib import Path
        from tempfile import TemporaryDirectory

        with patch.object(inferencia_rato.requests, "post", side_effect=requests.ConnectionError("sem conexão")):
            with self.assertRaises(RuntimeError):
                farejar.chamar_qwen("p", "qwen3:8b")

        with patch.object(inferencia_rato.requests, "post", return_value=_mock_response({"response": "   "})):
            with self.assertRaises(RuntimeError):
                farejar.chamar_qwen("p", "qwen3:8b")

        with TemporaryDirectory() as tmp:
            pasta_saida = Path(tmp) / "conceitos"
            args = Namespace(
                provedor_chat="ollama",
                modelo_chat="qwen3:8b",
                max_tokens_hipoteses=3200,
                provedor_relacoes="ollama",
                modelo_relacoes="qwen3:8b",
                max_tokens_relacoes=3200,
                max_chars_relacoes=1000,
                pasta_saida=pasta_saida,
                provedor_embedding="ollama",
                embedding="bge-m3",
            )
            rastro = [{"titulo": "Doc", "caminho": "a.md", "parte": 1, "texto": "trecho", "score": 0.9}]
            with patch.object(farejar, "buscar_rastros", return_value=({"hibrida": rastro}, rastro)), \
                    patch.object(inferencia_rato.requests, "post", side_effect=requests.Timeout("timeout")):
                farejar.executar_farejada(args, "gesto", perguntar_salvar=False)
            self.assertFalse(pasta_saida.exists() and any(pasta_saida.iterdir()))

    def test_limpar_chamar_ollama_limpeza_usa_inferencia_rato_e_preserva_contrato(self):
        import limpar

        with patch.object(
            inferencia_rato.requests, "post", return_value=_mock_response({"response": " texto limpo "})
        ) as post:
            out = limpar.chamar_ollama_limpeza("meu prompt", "qwen3:8b")
        self.assertEqual(out, "texto limpo")
        self.assertEqual(post.call_args.args[0], limpar.OLLAMA_URL)
        self.assertEqual(post.call_args.kwargs["timeout"], 180)
        self.assertEqual(
            post.call_args.kwargs["json"],
            {
                "model": "qwen3:8b",
                "prompt": "meu prompt",
                "stream": False,
                "options": {"temperature": 0.0, "num_ctx": 8192, "num_predict": 2200},
            },
        )

        with patch.object(inferencia_rato.requests, "post", side_effect=requests.Timeout("timeout")) as post, \
                patch.object(limpar.time, "sleep") as sleep:
            with self.assertRaisesRegex(RuntimeError, "Ollama falhou:"):
                limpar.chamar_ollama_limpeza("meu prompt", "qwen3:8b", tentativas=3)
        self.assertEqual(post.call_count, 3)
        self.assertEqual([c.args[0] for c in sleep.call_args_list], [2, 4])

    def test_limpar_chamar_ollama_limpeza_rejeita_resposta_nula_apos_retentativas(self):
        import limpar

        with patch.object(
            inferencia_rato.requests, "post", return_value=_mock_response({"response": None})
        ) as post, patch.object(limpar.time, "sleep") as sleep:
            with self.assertRaisesRegex(RuntimeError, "Ollama falhou:"):
                limpar.chamar_ollama_limpeza("meu prompt", "qwen3:8b", tentativas=3)
        self.assertEqual(post.call_count, 3)
        self.assertEqual([c.args[0] for c in sleep.call_args_list], [2, 4])
