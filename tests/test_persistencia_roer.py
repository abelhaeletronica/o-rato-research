from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
from unittest import TestCase
from unittest.mock import patch
import fcntl
import hashlib
import json

import documentos_rato
import roer
import indices_historicos
from embeddings_store import backfill, identidade


class PersistenciaRoerTests(TestCase):
    def setUp(self):
        self.pasta = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(roer, "CACHE_DIR", self.pasta / "cache"))
        self.origem = self.pasta / "artigo.md"
        self.destino = self.pasta / "artigo.jsonl"
        self.doc = {"caminho": self.origem, "titulo": "Artigo"}
        self.leituras = ["Primeira leitura", "Segunda leitura"]
        self.vetores = [[1.0, 0.5], [0.25, 2.0]]
        self.anterior = "".join(json.dumps({
            "caminho": str(self.origem), "tipo": "leitura-bruta", "parte": i,
            "texto": texto, "provedor_embedding": "ollama", "modelo_embedding": "fake",
            "embedding": vetor,
        }) + "\n" for i, (texto, vetor) in enumerate(zip(self.leituras, self.vetores), 1))
        self.destino.write_text(self.anterior)

    def publicar(self, resposta, modelo="fake"):
        return indices_historicos.vetorizar_leituras_interpretativas(
            self.doc, self.leituras, self.pasta, modelo, "ollama", lambda *_: resposta,
            caminho_origem=indices_historicos.caminho_origem_embedding(self.origem),
            validar_origem=indices_historicos.origem_embedding_confere)

    def test_jsonl_usa_caminho_relativo_a_biblioteca_e_reconhece_origem_historica(self):
        with patch.object(indices_historicos, "REPO_ROOT", self.pasta):
            self.publicar(self.vetores)
            registros = [json.loads(linha) for linha in self.destino.read_text().splitlines()]
            for registro in registros:
                self.assertEqual(registro["caminho"], "artigo.md")
                self.assertEqual(identidade(registro)[0], registro["chunk_id"])
            self.publicar(self.vetores)
            self.assertFalse(indices_historicos.origem_embedding_confere("outro/artigo.md", self.origem))

    def test_cache_concorrente_preserva_substituicoes(self):
        original = Path.replace
        barreira = Barrier(2)

        def substituir(temporario, destino):
            barreira.wait(timeout=5)
            return original(temporario, destino)

        with patch.object(Path, "replace", substituir), ThreadPoolExecutor(2) as pool:
            list(pool.map(lambda texto: roer.cache_salvar("chave", texto), ("primeiro", "segundo")))
        self.assertIn((roer.CACHE_DIR / "chave.txt").read_text(), {"primeiro", "segundo"})

    def test_diagnosticos_concorrentes_conservam_pares(self):
        original = Path.touch
        barreira = Barrier(2)

        def reservar(caminho, *args, **kwargs):
            barreira.wait(timeout=5)
            return original(caminho, *args, **kwargs)

        def preservar(texto):
            return roer.preservar_resposta_diagnostica("chave", texto, "artigo",
                                                      tipo="rejeitada", causa=texto)

        with patch.object(Path, "touch", reservar), ThreadPoolExecutor(2) as pool:
            destinos = list(pool.map(preservar, ("primeiro", "segundo")))
        self.assertEqual(len(set(destinos)), 2)
        for destino, texto in zip(destinos, ("primeiro", "segundo")):
            corpo = destino.read_bytes()
            meta = json.loads(destino.with_suffix(".json").read_text())
            self.assertEqual(meta["resposta"], destino.name)
            self.assertEqual(meta["causa"], texto)
            self.assertEqual(corpo.decode(), texto)
            self.assertEqual(meta["resposta_sha256"], hashlib.sha256(corpo).hexdigest())

    def test_embeddings_invalidos_nao_alteram_original(self):
        for resposta in ([], [[1, 2]], [[1, 2], [1]], [[1, 2], []], [[1, 2], [0, 0]],
                         [[1, 2], [True, 2]], [[1, 2], [float("nan"), 2]],
                         [[1, 2, 3], [2, 3, 4]]):
            with self.subTest(resposta=resposta):
                with self.assertRaises(ValueError):
                    self.publicar(resposta)
                self.assertEqual(self.destino.read_text(), self.anterior)

    def test_falha_ao_publicar_embeddings_preserva_original(self):
        with patch.object(Path, "replace", side_effect=OSError("falha injetada")):
            with self.assertRaisesRegex(OSError, "falha injetada"):
                self.publicar(self.vetores)
        self.assertEqual(self.destino.read_text(), self.anterior)

    def test_publicacao_respeita_o_lock_e_os_embeddings_adicionais(self):
        with Path(str(self.destino) + ".backfill.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with self.assertRaises(BlockingIOError):
                self.publicar(self.vetores)
            self.assertEqual(self.destino.read_text(), self.anterior)
        backfill(self.destino, "openai", "adicional", 2, lambda *_: [[1, 2], [1, 2]])
        preservado = self.destino.read_bytes()
        with self.assertRaisesRegex(RuntimeError, "embeddings adicionais"):
            self.publicar(self.vetores)
        self.assertEqual(self.destino.read_bytes(), preservado)

    def test_modelo_divergente_nao_sobrescreve_espaco_existente(self):
        with self.assertRaisesRegex(ValueError, "espaço vetorial"):
            self.publicar(self.vetores, modelo="outro")
        self.assertEqual(self.destino.read_text(), self.anterior)

    def test_yaml_seguro_rele_metadados(self):
        meta = {"titulo": "A --- B", "lista": ("um", "dois")}
        texto = documentos_rato.montar_markdown(meta, "Corpo")
        self.assertEqual(documentos_rato.extrair_frontmatter(texto),
                         ({"titulo": "A --- B", "lista": ["um", "dois"]}, "Corpo"))

    def test_falha_no_json_diagnostico_preserva_par_anterior(self):
        original = roer.preservar_resposta_diagnostica("chave", "original", "artigo")
        metadados = original.with_suffix(".json")
        antes = (original.read_bytes(), metadados.read_bytes())
        replace = Path.replace

        def falhar_json(temporario, destino):
            if destino.suffix == ".json":
                raise OSError("falha no metadado")
            return replace(temporario, destino)

        with patch.object(Path, "replace", falhar_json):
            with self.assertRaisesRegex(OSError, "falha no metadado"):
                roer.preservar_resposta_diagnostica("chave", "nova tentativa", "artigo")
        self.assertEqual((original.read_bytes(), metadados.read_bytes()), antes)
        self.assertEqual(list(original.parent.glob("*.json")), [metadados])
        self.assertEqual(list(original.parent.glob("*.reserva")), [])

    def test_yaml_nao_emite_objeto_sem_representacao_segura(self):
        import yaml

        with self.assertRaises(yaml.representer.RepresenterError):
            documentos_rato.montar_markdown({"valor": Path("exemplo")}, "Corpo")
