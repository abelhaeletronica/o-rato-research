from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
import json
import sqlite3

import roer
from contratos_roer import CAMPOS_FICHA


class ProvenienciaPublicacaoTests(TestCase):
    def setUp(self):
        self.pasta = Path(self.enterContext(TemporaryDirectory()))
        self.fonte = self.pasta / "fonte.md"
        self.fonte.write_text("# Fonte\n\nArgila e gesto.")
        self.db = self.pasta / "busca.sqlite"
        self.leitura = self.pasta / "leituras/LEITURA_fonte.md"
        self.ficha = self.pasta / "fichas/FICHA_fonte.md"
        self.chamadas = []
        self.enterContext(patch.object(roer, "CACHE_DIR", self.pasta / "cache"))
        self.enterContext(patch.object(roer, "solicitar_resposta", side_effect=self.responder))
        self.enterContext(patch.object(roer, "chamar_embeddings", return_value=[[1, 2]]))

    def responder(self, payload, timeout):
        etapa = payload["text"]["format"]["name"]
        self.chamadas.append(etapa)
        if etapa.startswith("leitura"):
            obj = dict(natureza_do_trecho="textual", movimento="Movimento",
                       conceitos_estruturantes=["Conceito"], zonas_densas=["Zona"],
                       referencias=None, palavras_chave=["argila"])
        else:
            obj = {campo: [{"texto": "Observação", "partes_referidas": [1]}]
                   for campo in CAMPOS_FICHA} | {"palavras_chave_finais": ["argila"]}
        return {"status": "completed", "output_text": json.dumps(obj)}

    def executar(self, **kw):
        opts = dict(provedor_leitura="openai", provedor_ficha="openai", formato_saida="json",
                    sqlite_busca_path=self.db, pasta_embeddings=self.pasta / "vetores", modelo_embedding="fake")
        return roer.processar_documento(self.fonte, self.ficha.parent, self.leitura.parent,
                                        "gpt-6.1-terra", **(opts | kw))

    def linhas(self):
        with sqlite3.connect(self.db) as conn:
            conn.row_factory = sqlite3.Row
            return {row["papel"]: dict(row) for row in conn.execute("SELECT * FROM documentos")}

    def verificar(self):
        rows = self.linhas()
        obra = rows["fonte_textual"]["obra_id"]
        with sqlite3.connect(self.db) as conn:
            rato_id = conn.execute("SELECT rato_id FROM obras WHERE id = ?", (obra,)).fetchone()[0]
        for caminho, papel, pai in ((self.leitura, "leitura", "fonte_textual"),
                                    (self.ficha, "ficha", "leitura")):
            row = rows[papel]
            self.assertEqual(row["identidade_status"], "confirmada")
            yaml, _ = roer.extrair_frontmatter(caminho.read_text())
            self.assertEqual(row["hash"], sha256(caminho.read_bytes()).hexdigest())
            for k, v in dict(rato_id=rato_id, obra_id=obra, documento_id=row["id"],
                             papel=papel, deriva_de_documento_id=rows[pai]["id"]).items():
                self.assertEqual(yaml.get(k), v, k)
                self.assertEqual(json.loads(row["meta_json"]).get(k), v, k)
        vector = json.loads((self.pasta / "vetores/fonte.jsonl").read_text())
        for k in ("rato_id", "obra_id", "documento_id", "papel", "deriva_de_documento_id"):
            self.assertEqual(vector.get(k), json.loads(rows["leitura"]["meta_json"])[k], k)

    def test_publicacao_coerente_com_sqlite_e_jsonl(self):
        resultado = self.executar()
        self.assertEqual(resultado["status"], "ok", resultado)
        self.verificar()

    def test_falha_depois_da_reserva_retoma_sem_repetir_geracao(self):
        gravar = roer.gravar_texto

        def falhar_ficha(destino, texto):
            if destino == self.ficha:
                raise OSError("falha ao publicar ficha")
            gravar(destino, texto)

        with patch.object(roer, "gravar_texto", side_effect=falhar_ficha):
            resultado = self.executar()
        self.assertIn("falha ao publicar ficha", resultado["status"])
        antes = self.linhas()
        self.assertEqual(antes["ficha"]["identidade_status"], "pendente")
        self.assertEqual(antes["ficha"]["hash"], "")
        self.assertFalse(self.ficha.exists())
        self.assertEqual(self.executar()["status"], "ok")
        self.assertEqual({k: v["id"] for k, v in self.linhas().items()},
                         {k: v["id"] for k, v in antes.items()})
        self.assertEqual(self.chamadas, ["leitura_0001", "ficha_final"])
        self.verificar()

    def test_sem_indexacao_nao_propaga_ids_da_fonte_sem_verificacao(self):
        self.fonte.write_text("---\nobra_id: 123\ndocumento_id: 17\nrato_id: rto_alheio\n"
                              "deriva_de_documento_id: 42\n---\n# Fonte\n\nArgila.")
        self.assertEqual(self.executar(indexar_sqlite=False, gerar_embeddings=False)["status"], "ok")
        self.assertFalse(self.db.exists())
        for arq in (self.leitura, self.ficha):
            meta, _ = roer.extrair_frontmatter(arq.read_text())
            self.assertFalse({"obra_id", "documento_id", "rato_id", "deriva_de_documento_id"} & meta.keys())

    def test_fichar_herda_apenas_vinculo_da_leitura_verificada(self):
        self.assertEqual(self.executar(modo="indexar")["status"], "ok")
        antes = self.linhas()
        self.assertEqual(self.executar(modo="fichar", indexar_sqlite=False)["status"], "ok")
        self.assertEqual(self.linhas(), antes)
        meta, _ = roer.extrair_frontmatter(self.ficha.read_text())
        self.assertEqual(meta["obra_id"], antes["leitura"]["obra_id"])
        self.assertEqual(meta["deriva_de_documento_id"], antes["leitura"]["id"])
        self.assertNotIn("documento_id", meta)

    def test_fichar_nao_herda_proveniencia_se_hash_da_leitura_diverge(self):
        self.assertEqual(self.executar(modo="indexar")["status"], "ok")
        antes = self.linhas()
        self.leitura.write_text(self.leitura.read_text() + "\n")
        self.assertEqual(self.executar(modo="fichar", indexar_sqlite=False)["status"], "ok")
        self.assertEqual(self.linhas(), antes)
        meta, _ = roer.extrair_frontmatter(self.ficha.read_text())
        self.assertNotIn("obra_id", meta)
        self.assertNotIn("deriva_de_documento_id", meta)

    def test_falha_depois_da_escrita_confirma_hash_na_retomada(self):
        confirmar = roer.confirmar_publicacao_derivada

        def falhar(conn, documento_id, publicado, meta):
            if meta["papel"] == "ficha":
                raise OSError("falha antes de confirmar")
            confirmar(conn, documento_id, publicado, meta)

        with patch.object(roer, "confirmar_publicacao_derivada", side_effect=falhar):
            falha = self.executar()
        self.assertIn("falha antes de confirmar", falha["status"])
        self.assertTrue(self.ficha.exists())
        antes = self.linhas()
        self.assertEqual(antes["ficha"]["identidade_status"], "pendente")
        self.assertEqual(antes["ficha"]["hash"], "")
        self.assertEqual(self.executar()["status"], "ok")
        self.assertEqual(self.linhas()["ficha"]["id"], antes["ficha"]["id"])
        self.assertEqual(self.chamadas, ["leitura_0001", "ficha_final"])
        self.verificar()

    def test_bytes_divergentes_nao_confirmam_publicacao(self):
        gravar = roer.gravar_texto

        def adulterar_ficha(destino, texto):
            gravar(destino, texto + "\nAlteração" if destino == self.ficha else texto)

        with patch.object(roer, "gravar_texto", side_effect=adulterar_ficha):
            falha = self.executar()
        self.assertIn("Conteúdo publicado diverge", falha["status"])
        ficha = self.linhas()["ficha"]
        self.assertEqual((ficha["identidade_status"], ficha["hash"]), ("pendente", ""))

    def test_fichar_nao_vincula_sintese_a_outra_leitura(self):
        self.assertEqual(self.executar(modo="indexar")["status"], "ok")
        vinculo = roer._proveniencia_fichar(
            self.db, self.fonte, self.leitura, roer.ler_arquivo(self.fonte)["corpo"], ["Outro conteúdo"],
        )
        self.assertEqual(vinculo, {})
