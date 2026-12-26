"""O caminho ativo de embeddings recusa provedores desativados."""
import unittest
from unittest.mock import patch
import roer
import farejar


class ProvedoresEmbeddingTests(unittest.TestCase):
    def test_provedores_desativados_nao_acessam_rede(self):
        with patch.object(roer.requests, "post") as post:
            self.assertFalse(hasattr(roer, "chamar_embeddings"))
            with self.assertRaises(ValueError):
                farejar.gerar_embedding("texto", "openai", "text-embedding-3-small")
            post.assert_not_called()


if __name__ == "__main__":
    unittest.main()
