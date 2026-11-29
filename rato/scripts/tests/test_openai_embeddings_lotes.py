import os
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import roer


class OpenAIEmbeddingLotesTests(unittest.TestCase):
    def test_lotes_limitados_preservam_ordem(self):
        textos = [str(i) + "á" * 2400 for i in range(428)]
        enviados = []

        def enviar(lote, modelo, tentativas):
            self.assertLessEqual(sum(len(t.encode()) for t in lote), 200_000)
            enviados.extend(lote)
            return [[float(t.split("á")[0])] for t in lote]

        with patch.object(roer, "chamar_openai_embeddings_lote", side_effect=enviar):
            vetores = roer.chamar_openai_embeddings(textos, "text-embedding-3-small")
        self.assertEqual(enviados, textos)
        self.assertEqual(vetores, [[float(i)] for i in range(428)])

    def test_400_mostra_diagnostico_sem_repetir(self):
        resposta = Mock(status_code=400)
        resposta.json.return_value = {"error": {"message": "maximum tokens exceeded"}}
        with patch.dict(os.environ, OPENAI_API_KEY="teste"), \
             patch.object(roer.requests, "post", return_value=resposta) as post, \
             patch.object(roer.time, "sleep") as sleep:
            with self.assertRaisesRegex(RuntimeError, "HTTP 400: maximum tokens exceeded"):
                roer.chamar_openai_embeddings(["texto"], "text-embedding-3-small")
            post.assert_called_once()
            sleep.assert_not_called()

    def test_entrada_invalida_nao_envia_pedido(self):
        with patch.object(roer.requests, "post") as post:
            for textos in ([""], ["á" * 5000]):
                with self.assertRaises(RuntimeError):
                    roer.chamar_openai_embeddings(textos, "text-embedding-3-small")
            post.assert_not_called()


if __name__ == "__main__":
    unittest.main()
