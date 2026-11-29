import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import farejar
import roer
from embeddings_store import backfill, identidade, possui


class CoberturaEmbeddingsTests(unittest.TestCase):
    def registro(self, provedor=None, modelo=None, vetor=None):
        r = {"caminho": "artigo.md", "titulo": "Artigo", "parte": 1,
             "tipo": "leitura-bruta", "texto": "texto de teste"}
        if modelo:
            r.update(provedor_embedding=provedor, modelo_embedding=modelo, embedding=vetor)
        return r

    def test_registros_so_openai_so_bge_e_ambos_validos(self):
        openai = self.registro("openai", "text-embedding-3-small", [1.0, 0.1])
        bge = self.registro("ollama", "bge-m3", [0.1, 1.0])
        ambos = dict(openai)
        cid, sha = identidade(ambos)
        ambos.update(chunk_id=cid, texto_sha256=sha, embeddings_adicionais={
            "ollama:bge-m3:2": {"provedor": "ollama", "modelo": "bge-m3",
                                "dimensoes": 2, "texto_sha256": sha, "vetor": [0.1, 1.0]}})
        self.assertTrue(possui(openai, "openai", "text-embedding-3-small", 2))
        self.assertFalse(possui(openai, "ollama", "bge-m3", 2))
        self.assertTrue(possui(bge, "ollama", "bge-m3", 2))
        self.assertFalse(possui(bge, "openai", "text-embedding-3-small", 2))
        self.assertTrue(possui(ambos, "openai", "text-embedding-3-small", 2))
        self.assertTrue(possui(ambos, "ollama", "bge-m3", 2))

    def test_roer_seleciona_apenas_provedor_pedido(self):
        with patch.object(roer, "chamar_openai_embeddings", return_value=[[1.0]]) as openai, \
             patch.object(roer, "chamar_ollama_embeddings") as ollama:
            roer.chamar_embeddings(["x"], "openai", "modelo")
            openai.assert_called_once()
            ollama.assert_not_called()
        with patch.object(roer, "chamar_openai_embeddings") as openai, \
             patch.object(roer, "chamar_ollama_embeddings", return_value=[[1.0]]) as ollama:
            roer.chamar_embeddings(["x"], "ollama", "modelo")
            ollama.assert_called_once()
            openai.assert_not_called()

    def test_backfill_chama_somente_provedor_solicitado(self):
        with tempfile.TemporaryDirectory() as pasta:
            path = Path(pasta) / "x.jsonl"
            path.write_text(json.dumps(self.registro("openai", "m", [1.0, 0.1])) + "\n")
            chamadas = []
            def gerar(textos, provedor, modelo):
                chamadas.append((provedor, modelo))
                return [[0.1, 1.0]]
            backfill(path, "ollama", "bge-m3", 2, gerar, limite=1)
            self.assertEqual(chamadas, [("ollama", "bge-m3")])

    def test_backfill_pula_existente(self):
        with tempfile.TemporaryDirectory() as pasta:
            path = Path(pasta) / "x.jsonl"
            r = self.registro("openai", "m", [1.0, 0.1])
            cid, sha = identidade(r)
            r.update(chunk_id=cid, texto_sha256=sha, embeddings_adicionais={
                "ollama:bge-m3:2": {"provedor": "ollama", "modelo": "bge-m3", "dimensoes": 2,
                                    "texto_sha256": sha, "vetor": [0.1, 1.0]}})
            path.write_text(json.dumps(r) + "\n")
            self.assertEqual(backfill(path, "ollama", "bge-m3", 2,
                                      lambda *_: self.fail("nao deveria gerar"))["gravados"], 0)

    def test_busca_ignora_provedor_ausente_e_usa_extra(self):
        with tempfile.TemporaryDirectory() as pasta:
            path = Path(pasta) / "x.jsonl"
            r = self.registro("openai", "text-embedding-3-small", [1.0, 0.0])
            cid, sha = identidade(r)
            r.update(chunk_id=cid, texto_sha256=sha, embeddings_adicionais={
                "ollama:bge-m3:2": {"provedor": "ollama", "modelo": "bge-m3", "dimensoes": 2,
                                    "texto_sha256": sha, "vetor": [0.0, 1.0]}})
            path.write_text(json.dumps(r) + "\n")
            with patch.object(farejar, "gerar_embedding", return_value=[0.0, 1.0]):
                resultado = farejar.buscar_semantica_jsonl(path, "consulta", "bge-m3", 5, "ollama")
            self.assertEqual(len(resultado), 1)
            self.assertEqual(resultado[0]["provedor_embedding"], "ollama")
            with patch.object(farejar, "gerar_embedding", return_value=[0.0, 1.0]):
                resultado = farejar.buscar_semantica_jsonl(path, "consulta", "outro", 5, "ollama")
            self.assertEqual(resultado, [])


if __name__ == "__main__":
    unittest.main()
