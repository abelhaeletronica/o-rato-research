import copy
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str((Path(__file__).resolve().parents[1] / "rato" / "scripts")))
from embeddings_store import backfill, identidade, possui


class BackfillTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "artigo.jsonl"
        self.registros = [dict(caminho="textos/artigo.md", tipo="leitura-bruta", parte=i,
                               texto=f"Texto exato {i}\n", modelo_embedding="bge-m3",
                               embedding=[0.25, -0.75]) for i in range(3)]
        self.path.write_text("".join(json.dumps(r) + "\n" for r in self.registros))

    def executar(self, gerar=None, **kwargs):
        return backfill(self.path, "openai", "teste", 2,
                        gerar or (lambda textos, *_: [[0.1, 0.2] for _ in textos]), **kwargs)

    def test_preservacao_idempotencia(self):
        original = self.path.read_bytes()
        recebidos = []
        self.executar(lambda textos, *_: recebidos.extend(textos) or [[0.1, 0.2]] * len(textos))
        depois = self.path.read_bytes()
        for antes, linha in zip(original.splitlines(), depois.splitlines()):
            self.assertTrue(linha.startswith(antes[:-1]))
        self.assertEqual(recebidos, [r["texto"] for r in self.registros])
        self.assertEqual(Path(str(self.path) + ".backfill.bak").read_bytes(), original)
        self.executar(lambda *_: self.fail("Nao deve chamar modelo"))
        self.assertEqual(self.path.read_bytes(), depois)

    def test_limite_e_retomada(self):
        self.assertEqual(self.executar(limite=1)["gravados"], 1)
        self.assertEqual(self.executar()["gravados"], 2)

    def test_falha_preserva_checkpoint(self):
        chamadas = []
        def gerar(textos, *_):
            chamadas.append(textos)
            if len(chamadas) == 2:
                raise RuntimeError("timeout/429")
            return [[1, 2]]
        with self.assertRaises(RuntimeError):
            self.executar(gerar, lote=1)
        self.assertEqual(self.executar()["gravados"], 2)

    def test_resposta_invalida_nao_grava(self):
        original = self.path.read_bytes()
        for vetor in ([0, 0], [float("nan"), 1], [float("inf"), 1], [1], [True, 1]):
            with self.assertRaises(ValueError):
                self.executar(lambda textos, *_: [vetor] * len(textos))
            self.assertEqual(self.path.read_bytes(), original)
        with self.assertRaises(ValueError):
            self.executar(lambda *_: [])

    def test_id_independe_modelo(self):
        r = copy.deepcopy(self.registros[0])
        anterior = identidade(r)
        r["modelo_embedding"] = "outro"
        self.assertEqual(identidade(r), anterior)
        r["texto"] += "!"
        self.assertNotEqual(identidade(r), anterior)

    def test_inverso(self):
        registros = copy.deepcopy(self.registros)
        for r in registros:
            r.update(provedor_embedding="openai", modelo_embedding="teste")
        self.path.write_text("".join(json.dumps(r) + "\n" for r in registros))
        backfill(self.path, "ollama", "bge-m3", 2, lambda textos, *_: [[1, 2]] * len(textos))
        for linha, antigo in zip(self.path.read_text().splitlines(), registros):
            novo = json.loads(linha)
            self.assertTrue(possui(novo, "ollama", "bge-m3", 2))
            self.assertEqual(novo["embedding"], antigo["embedding"])
            self.assertEqual(novo["texto"], antigo["texto"])

    def test_concorrencia(self):
        def gerar(textos, *_):
            self.path.write_text("alteracao externa")
            return [[1, 2]] * len(textos)
        with self.assertRaises(RuntimeError):
            self.executar(gerar)
        self.assertEqual(self.path.read_text(), "alteracao externa")

    def test_dry_run(self):
        original = self.path.read_bytes()
        self.executar(lambda *_: self.fail("Sem rede"), dry_run=True)
        self.assertEqual(self.path.read_bytes(), original)

    def test_hash_invalido(self):
        self.executar()
        linhas = [json.loads(s) for s in self.path.read_text().splitlines()]
        linhas[0]["texto"] += "alterado"
        self.path.write_text("".join(json.dumps(r) + "\n" for r in linhas))
        with self.assertRaises(ValueError):
            self.executar()


if __name__ == "__main__":
    unittest.main()
