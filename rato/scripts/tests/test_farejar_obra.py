import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import farejar
from identidade_operacional import criar_obra


class FarejarObraTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "teste.sqlite"
        self.conn = farejar.conectar(self.db_path)
        self.obra_id, self.rato_id = criar_obra(self.conn, "rto_teste")
        self.conn.execute(
            """
            INSERT INTO documentos
              (id,caminho,titulo,tipo,hash,palavras,meta_json,atualizado_em,
               obra_id,papel,deriva_de_documento_id,identidade_status)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (10, "fonte.md", "Fonte", "referencia", "h", 2, "{}", "agora",
             self.obra_id, "fonte_textual", None, "confirmada"),
        )
        self.conn.execute(
            """
            INSERT INTO documentos
              (id,caminho,titulo,tipo,hash,palavras,meta_json,atualizado_em,
               obra_id,papel,deriva_de_documento_id,identidade_status)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (11, "leitura.md", "Leitura", "referencia", "h2", 2, "{}", "agora",
             self.obra_id, "leitura", 10, "confirmada"),
        )
        self.conn.execute(
            "INSERT INTO chunks(documento_id,parte,texto,hash) VALUES (?,?,?,?)",
            (10, 1, "evidencia documental da fonte", "ch"),
        )
        chunk_id = self.conn.execute("SELECT last_insert_rowid()").fetchone()[0]
        self.conn.execute(
            "INSERT INTO chunks_fts(rowid,titulo,caminho,tipo,texto) VALUES (?,?,?,?,?)",
            (chunk_id, "Fonte", "fonte.md", "referencia", "evidencia documental da fonte"),
        )
        self.conn.commit()

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def write_jsonl(self, name, records):
        path = Path(self.tmp.name) / name
        path.write_text("\n".join(json.dumps(x) for x in records) + "\n", encoding="utf-8")
        return path

    def test_textual_enriquece_e_filtra_por_documento(self):
        resultados = farejar.buscar_textual(self.conn, "evidencia fonte", 5)
        self.assertEqual(resultados[0]["documento_id"], 10)
        self.assertEqual(resultados[0]["obra_id"], self.obra_id)
        self.assertEqual(resultados[0]["rato_id"], self.rato_id)
        self.assertEqual(resultados[0]["papel"], "fonte_textual")
        self.assertEqual(resultados[0]["deriva_de_documento_id"], None)

        self.conn.execute(
            "INSERT INTO documentos(id,caminho,titulo,tipo,hash,palavras,meta_json,atualizado_em) VALUES (?,?,?,?,?,?,?,?)",
            (20, "legado.md", "Legado", "referencia", "h3", 1, "{}", "agora"),
        )
        self.conn.execute(
            "INSERT INTO chunks(documento_id,parte,texto,hash) VALUES (?,?,?,?)",
            (20, 1, "trecho legado", "ch2"),
        )
        legado_chunk = self.conn.execute("SELECT last_insert_rowid()").fetchone()[0]
        self.conn.execute(
            "INSERT INTO chunks_fts(rowid,titulo,caminho,tipo,texto) VALUES (?,?,?,?,?)",
            (legado_chunk, "Legado", "legado.md", "referencia", "trecho legado"),
        )
        self.conn.commit()
        legado = farejar.buscar_textual(self.conn, "legado", 5)[0]
        self.assertIsNone(legado["obra_id"])
        self.assertTrue(legado["legado"])

    def test_semantica_identidade_e_legado(self):
        path = self.write_jsonl("identidade.jsonl", [
            {"parte": 1, "texto": "pista", "embedding": [1.0, 0.0],
             "modelo_embedding": "modelo", "provedor_embedding": "ollama",
             "documento_id": 11, "papel": "leitura"},
            {"parte": 2, "texto": "legado", "embedding": [0.9, 0.1],
             "modelo_embedding": "modelo", "provedor_embedding": "ollama"},
        ])
        with patch.object(farejar, "gerar_embedding", return_value=[1.0, 0.0]):
            resultados = farejar.buscar_semantica_jsonl(
                path, "consulta", "modelo", 5, "ollama", self.conn
            )
        self.assertEqual(resultados[0]["documento_id"], 11)
        self.assertEqual(resultados[0]["obra_id"], self.obra_id)
        self.assertFalse(resultados[0]["legado"])
        self.assertTrue(resultados[1]["legado"])

    def test_agrupamento_preserva_manifestacoes_e_obras(self):
        resultados = [
            {"obra_id": 1, "rato_id": "r1", "papel": "leitura", "parte": 1, "score": .9},
            {"obra_id": 1, "rato_id": "r1", "papel": "fonte_textual", "parte": 2, "score": .8},
            {"obra_id": 2, "rato_id": "r2", "papel": "ficha", "parte": 1, "score": .7},
            {"obra_id": None, "papel": None, "parte": 3, "score": .6},
        ]
        grupos = farejar.agrupar_resultados_por_obra(resultados)
        self.assertEqual([g["obra_id"] for g in grupos], [1, 2, None])
        self.assertEqual(len(grupos[0]["manifestacoes"]["leitura"]), 1)
        self.assertEqual(len(grupos[0]["manifestacoes"]["fonte_textual"]), 1)
        self.assertIn("sem identidade operacional", grupos[2]["manifestacoes"])

    def test_hibrido_nao_reordena_dentro_do_agrupamento(self):
        fundidos = farejar.resultados_para_leitura({
            "conceitual": [
                {"caminho": "a", "parte": 1, "obra_id": 1, "papel": "leitura", "score": .9},
                {"caminho": "b", "parte": 1, "obra_id": 1, "papel": "fonte_textual", "score": .8},
            ],
            "palavras": [],
        })
        grupos = farejar.agrupar_resultados_por_obra(fundidos)
        self.assertEqual([x["parte"] for x in grupos[0]["manifestacoes"]["leitura"]], [1])
        self.assertEqual([x["caminho"] for x in fundidos], ["a", "b"])

    def test_modelos_ficam_separados(self):
        path = self.write_jsonl("modelos.jsonl", [
            {"parte": 1, "texto": "bge", "embedding": [1.0, 0.0],
             "modelo_embedding": "bge", "provedor_embedding": "ollama"},
            {"parte": 2, "texto": "openai", "embedding": [1.0, 0.0],
             "modelo_embedding": "text-embedding-3-small", "provedor_embedding": "openai"},
        ])
        with patch.object(farejar, "gerar_embedding", return_value=[1.0, 0.0]):
            bge = farejar.buscar_semantica_jsonl(path, "q", "bge", 5, "ollama")
            openai = farejar.buscar_semantica_jsonl(
                path, "q", "text-embedding-3-small", 5, "openai"
            )
        self.assertEqual([x["texto"] for x in bge], ["bge"])
        self.assertEqual([x["texto"] for x in openai], ["openai"])

    def test_resolver_evidencia_fonte_e_status_de_falha(self):
        resultado = {"documento_id": 11, "papel": "leitura"}
        evid = farejar.resolver_evidencia_fonte(self.conn, resultado, "evidencia")
        self.assertEqual(evid["proveniencia_status"], "resolvida")
        self.assertEqual(evid["fonte_documento_id"], 10)
        self.assertEqual(evid["resultados_fts"][0]["documento_id"], 10)

        self.assertEqual(
            farejar.resolver_evidencia_fonte(
                self.conn, {"documento_id": 999, "papel": "leitura"}, "evidencia"
            )["proveniencia_status"],
            "fonte não resolvida",
        )
        self.conn.execute("UPDATE documentos SET obra_id = ? WHERE id = 11", (999,))
        self.assertEqual(
            farejar.resolver_evidencia_fonte(
                self.conn, {"documento_id": 11, "papel": "leitura"}, "evidencia"
            )["proveniencia_status"],
            "obra inconsistente",
        )

    def test_fonte_sem_chunks_e_explicitamente_nao_resolvida(self):
        for did, path, title, role, parent in (
            (12, "vazia.md", "Fonte vazia", "fonte_textual", None),
            (13, "leitura-vazia.md", "Leitura vazia", "leitura", 12),
        ):
            self.conn.execute(
                """
                INSERT INTO documentos
                  (id,caminho,titulo,tipo,hash,palavras,meta_json,atualizado_em,
                   obra_id,papel,deriva_de_documento_id,identidade_status)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (did, path, title, "referencia", "h", 0, "{}", "agora",
                 self.obra_id, role, parent, "confirmada"),
            )
        self.conn.commit()
        resultado = farejar.resolver_evidencia_fonte(
            self.conn, {"documento_id": 13, "papel": "leitura"}, "qualquer"
        )
        self.assertEqual(resultado["proveniencia_status"], "fonte sem chunks")
        self.assertEqual(resultado["resultados_fts"], [])

    def test_indexa_documento_novo_sem_obra_id_como_legado(self):
        with tempfile.TemporaryDirectory() as tmp:
            pasta = Path(tmp)
            arq = pasta / "sem_obra.md"
            arq.write_text("---\ntitulo: Sem Obra\n---\n\nConteúdo sem obra_id.", encoding="utf-8")
            doc = farejar.ler_documento(arq)
            status = farejar.inserir_documento(self.conn, doc, None)
            self.assertEqual(status, "indexado")
            row = self.conn.execute(
                "SELECT obra_id, papel, identidade_status FROM documentos WHERE caminho = ?",
                (str(arq),),
            ).fetchone()
            self.assertIsNone(row["obra_id"])
            self.assertEqual(row["papel"], "outro")
            self.assertEqual(row["identidade_status"], "legado")

    def test_atualiza_apenas_metadados_sem_regerar_chunks_ou_embeddings(self):
        with tempfile.TemporaryDirectory() as tmp:
            pasta = Path(tmp)
            arq = pasta / "doc_meta.md"
            arq.write_text("---\ntitulo: Título Inicial\n---\n\nCorpo estável.", encoding="utf-8")
            with patch.object(farejar, "embedding_ollama", return_value=[1.0, 0.0]) as emb:
                self.assertEqual(
                    farejar.inserir_documento(self.conn, farejar.ler_documento(arq), "bge-m3"),
                    "indexado",
                )
                self.assertEqual(emb.call_count, 1)

                # Alterar apenas frontmatter (sem alterar o corpo)
                arq.write_text(
                    f"---\ntitulo: Título Inicial\nobra_id: {self.obra_id}\npapel: fonte_textual\n---\n\nCorpo estável.",
                    encoding="utf-8",
                )
                self.assertEqual(
                    farejar.inserir_documento(self.conn, farejar.ler_documento(arq), "bge-m3"),
                    "atualizado",
                )
                # Não deve regenerar embeddings quando apenas metadados mudaram
                self.assertEqual(emb.call_count, 1)
                # Segunda chamada idêntica deve pular
                self.assertEqual(
                    farejar.inserir_documento(self.conn, farejar.ler_documento(arq), "bge-m3"),
                    "pulado",
                )
            row = self.conn.execute(
                "SELECT obra_id, papel, identidade_status FROM documentos WHERE caminho = ?",
                (str(arq),),
            ).fetchone()
            self.assertEqual(row["obra_id"], self.obra_id)
            self.assertEqual(row["papel"], "fonte_textual")
            self.assertEqual(row["identidade_status"], "confirmada")

    def test_cmd_indexar_faz_rollback_por_documento_sem_persistencia_parcial(self):
        import argparse
        with tempfile.TemporaryDirectory() as tmp:
            pasta = Path(tmp)
            db = pasta / "banco.sqlite"
            doc_ok = pasta / "a_ok.md"
            doc_falha = pasta / "b_falha.md"
            doc_ok2 = pasta / "c_ok.md"
            doc_ok.write_text("---\ntitulo: A\n---\n\nTexto A.", encoding="utf-8")
            doc_falha.write_text("---\ntitulo: B\n---\n\nTexto B.", encoding="utf-8")
            doc_ok2.write_text("---\ntitulo: C\n---\n\nTexto C.", encoding="utf-8")

            orig_sub = farejar.substituir_chunks_documento

            def sub_com_falha(conn, *, documento_id, caminho, titulo, tipo, chunks, hash_fn, embedding_fn):
                if Path(caminho).name == "b_falha.md":
                    conn.execute("DELETE FROM chunks WHERE documento_id = ?", (documento_id,))
                    raise RuntimeError("falha simulada no chunk")
                return orig_sub(
                    conn, documento_id=documento_id, caminho=caminho, titulo=titulo,
                    tipo=tipo, chunks=chunks, hash_fn=hash_fn, embedding_fn=embedding_fn,
                )

            args = argparse.Namespace(pasta=pasta, db=db, embedding=None)
            with patch.object(farejar, "substituir_chunks_documento", side_effect=sub_com_falha):
                farejar.cmd_indexar(args)

            conn = farejar.conectar(db)
            try:
                caminhos = {r["caminho"] for r in conn.execute("SELECT caminho FROM documentos").fetchall()}
                self.assertEqual(caminhos, {str(doc_ok), str(doc_ok2)})
            finally:
                conn.close()

    def test_obra_nula_em_ambos_nao_e_resolvida_como_obra_valida(self):
        from identidade_operacional import resolver_fonte_textual

        for did, path, title, role, parent in (
            (20, "fonte_sem_obra.md", "Fonte sem obra", "fonte_textual", None),
            (21, "leitura_sem_obra.md", "Leitura sem obra", "leitura", 20),
        ):
            self.conn.execute(
                """
                INSERT INTO documentos
                  (id,caminho,titulo,tipo,hash,palavras,meta_json,atualizado_em,
                   obra_id,papel,deriva_de_documento_id,identidade_status)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (did, path, title, "referencia", "h", 1, "{}", "agora",
                 None, role, parent, "legado"),
            )
        self.conn.execute(
            "INSERT INTO chunks (documento_id, parte, texto, hash, embedding_json) VALUES (20, 1, 'texto', 'hc', NULL)"
        )
        self.conn.commit()

        self.assertEqual(resolver_fonte_textual(self.conn, 21)["status"], "fonte não resolvida")
        res_farejar = farejar.resolver_fonte_resultado(self.conn, {"documento_id": 21, "papel": "leitura"})
        self.assertEqual(res_farejar["proveniencia_status"], "obra inconsistente")

    def test_atualizacao_so_metadados_sincroniza_fts_sem_regerar_chunks_ou_embeddings(self):
        with tempfile.TemporaryDirectory() as tmp:
            pasta = Path(tmp)
            arq = pasta / "doc_fts.md"
            arq.write_text(
                "---\ntitulo: Título Antigo\ntipo: referencia\n---\n\nCorpo estável para busca.",
                encoding="utf-8",
            )
            with patch.object(farejar, "embedding_ollama", return_value=[0.25, 0.75]) as emb:
                doc_inicial = farejar.ler_documento(arq)
                self.assertEqual(
                    farejar.inserir_documento(self.conn, doc_inicial, "bge-m3"),
                    "indexado",
                )
                self.assertEqual(emb.call_count, 1)

                chunk_antes = self.conn.execute(
                    "SELECT id, texto, embedding_json FROM chunks"
                ).fetchone()

                doc_atualizado = farejar.Documento(
                    caminho=arq,
                    titulo="Título Novo",
                    tipo="ficha",
                    corpo=doc_inicial.corpo,
                    meta={"titulo": "Título Novo"},
                )
                self.conn.execute("SAVEPOINT farejar_doc")
                self.assertEqual(
                    farejar.inserir_documento(self.conn, doc_atualizado, "bge-m3"),
                    "atualizado",
                )
                self.conn.execute("RELEASE farejar_doc")
                self.assertEqual(emb.call_count, 1)

            chunk_depois = self.conn.execute(
                "SELECT id, texto, embedding_json FROM chunks"
            ).fetchone()
            self.assertEqual(dict(chunk_depois), dict(chunk_antes))

            self.assertEqual(farejar.buscar_textual(self.conn, "Antigo", 10), [])
            res_novo = farejar.buscar_textual(self.conn, "Novo", 10)
            self.assertEqual(len(res_novo), 1)
            self.assertEqual(res_novo[0]["titulo"], "Título Novo")
            self.assertEqual(res_novo[0]["tipo"], "ficha")

            res_tipo = [
                r for r in farejar.buscar_textual(self.conn, "ficha", 10) if r["caminho"] == str(arq)
            ]
            self.assertEqual(len(res_tipo), 1)
            self.assertEqual(res_tipo[0]["tipo"], "ficha")
            self.assertEqual(
                [r for r in farejar.buscar_textual(self.conn, "referencia", 10) if r["caminho"] == str(arq)],
                [],
            )

            # Garante atomicidade transacional entre documentos e chunks_fts
            arq.write_text(
                "---\ntitulo: Título Abortado\ntipo: leitura\n---\n\nCorpo estável para busca.",
                encoding="utf-8",
            )
            with patch.object(
                farejar, "sincronizar_metadados_fts_documento", side_effect=RuntimeError("falha fts")
            ):
                self.conn.execute("SAVEPOINT farejar_doc")
                try:
                    with self.assertRaises(RuntimeError):
                        farejar.inserir_documento(self.conn, farejar.ler_documento(arq), "bge-m3")
                finally:
                    self.conn.execute("ROLLBACK TO farejar_doc")
                    self.conn.execute("RELEASE farejar_doc")
            row_doc = self.conn.execute(
                "SELECT titulo, tipo FROM documentos WHERE caminho = ?", (str(arq),)
            ).fetchone()
            self.assertEqual(row_doc["titulo"], "Título Novo")
            self.assertEqual(row_doc["tipo"], "ficha")


if __name__ == "__main__":
    unittest.main()
