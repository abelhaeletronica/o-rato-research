"""Perfis do Farejar mantêm a geração OpenAI com embeddings locais."""
import unittest
from perfis_rato import resolver_provedores_farejar, modelo_embedding_padrao


class PerfisEmbeddingTests(unittest.TestCase):
    def test_perfis_generativos_usam_ollama_para_embeddings(self):
        for perfil, esperado in (
            ("openai", ("ollama", "openai", "openai")),
            ("hibrido", ("ollama", "openai", "openai")),
            ("ollama", ("ollama", "ollama", "ollama")),
        ):
            self.assertEqual(resolver_provedores_farejar(perfil), esperado)
        self.assertEqual(modelo_embedding_padrao("ollama"), "bge-m3")
        with self.assertRaises(ValueError):
            modelo_embedding_padrao("openai")


if __name__ == "__main__":
    unittest.main()
