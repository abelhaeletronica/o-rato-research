"""Testes de caracterização e persistência SQLite/FTS (Etapa 6)."""

from __future__ import annotations

import json
import sqlite3
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import farejar
import indices_historicos
import identidade_operacional
import roer


class CaracterizacaoSQLiteFTSTest(unittest.TestCase):
    def test_roer_primeira_indexacao_atualizacao_derivados_e_integrity_check(self):
        with TemporaryDirectory() as tmp:
            pasta = Path(tmp)
            db = pasta / "sub" / "biblioteca.sqlite"
            md = pasta / "texto.md"
            md.write_text("---\ntitulo: Texto Base\n---\n\nPrimeiro bloco.\n\nSegundo bloco.", encoding="utf-8")

            doc = roer.ler_arquivo(md)
            chunks_v1 = roer.quebrar_em_chunks(doc["corpo"])
            indices_historicos.indexar_chunks_sqlite(doc, chunks_v1, db)
            obra_id_1 = doc["obra_id"]
            doc_id_1 = doc["documento_id"]
            self.assertIsNotNone(obra_id_1)
            self.assertEqual(doc["papel"], "fonte_textual")

            # Registra derivado e reindexa fonte: obra_id e derivado devem ser preservados
            with sqlite3.connect(db) as conn:
                conn.row_factory = sqlite3.Row
                identidade_operacional.registrar_documento_derivado(
                    conn,
                    caminho=str(pasta / "LEITURA_texto.md"),
                    titulo="Texto Base",
                    corpo="Leitura derivada.",
                    obra_id=obra_id_1,
                    papel="leitura",
                    deriva_de_documento_id=doc_id_1,
                )

            # Atualização com 2 chunks novos
            doc["corpo"] = "Alpha único.\n\nBeta único."
            indices_historicos.indexar_chunks_sqlite(doc, ["Alpha único.", "Beta único."], db)
            self.assertEqual(doc["obra_id"], obra_id_1)
            self.assertEqual(doc["documento_id"], doc_id_1)

            with sqlite3.connect(db) as conn:
                self.assertEqual(conn.execute("PRAGMA integrity_check").fetchone()[0], "ok")
                self.assertEqual(conn.execute("SELECT count(*) FROM obras").fetchone()[0], 1)
                self.assertEqual(conn.execute("SELECT count(*) FROM documentos").fetchone()[0], 2)
                self.assertEqual(conn.execute("SELECT count(*) FROM chunks").fetchone()[0], 2)
                self.assertEqual(conn.execute("SELECT count(*) FROM passagens_fts").fetchone()[0], 2)
                self.assertEqual(
                    conn.execute("SELECT count(*) FROM passagens_fts WHERE passagens_fts MATCH 'Primeiro'").fetchone()[0],
                    0,
                )
                self.assertEqual(
                    conn.execute("SELECT count(*) FROM passagens_fts WHERE passagens_fts MATCH 'Beta'").fetchone()[0],
                    1,
                )

    def test_roer_falha_em_transacao_nao_corrompe_estado_anterior(self):
        with TemporaryDirectory() as tmp:
            pasta = Path(tmp)
            db = pasta / "banco.sqlite"
            md = pasta / "obra.md"
            md.write_text("---\ntitulo: Obra\n---\n\nTexto original íntegro.", encoding="utf-8")
            doc = roer.ler_arquivo(md)
            indices_historicos.indexar_chunks_sqlite(doc, ["Texto original íntegro."], db)

            doc["corpo"] = "Texto novo falho."
            with patch.object(indices_historicos, "hash_texto", side_effect=[
                "hash_doc_novo",
                RuntimeError("falha simulada no chunk"),
            ]):
                with self.assertRaises(RuntimeError):
                    indices_historicos.indexar_chunks_sqlite(doc, ["Texto novo falho."], db)

            with sqlite3.connect(db) as conn:
                self.assertEqual(conn.execute("PRAGMA integrity_check").fetchone()[0], "ok")
                self.assertEqual(conn.execute("SELECT count(*) FROM chunks").fetchone()[0], 1)
                self.assertEqual(
                    conn.execute("SELECT texto FROM chunks").fetchone()[0],
                    "Texto original íntegro.",
                )
                self.assertEqual(
                    conn.execute("SELECT count(*) FROM passagens_fts WHERE passagens_fts MATCH 'íntegro'").fetchone()[0],
                    1,
                )

    def test_farejar_idempotencia_atualizacao_e_embedding_json_legado(self):
        with TemporaryDirectory() as tmp:
            pasta = Path(tmp)
            db = pasta / "farejar.sqlite"
            conn = farejar.conectar(db)
            try:
                ficha = pasta / "FICHA_obra.md"
                ficha.write_text("---\ntitulo: Ficha\nobra_id: 1\n---\n\nArgila e gesto.", encoding="utf-8")
                self.assertEqual(farejar.inserir_documento(conn, farejar.ler_documento(ficha), None), "indexado")
                conn.execute("UPDATE chunks SET embedding_json='[1.0, 0.0]'")
                conn.execute("UPDATE documentos SET meta_json=? WHERE caminho=?", (
                    '{"_espaco_vetorial_sqlite":{"provedor":"ollama","modelo":"bge-m3","dimensoes":2}}',
                    str(ficha)))
                self.assertEqual(farejar.inserir_documento(conn, farejar.ler_documento(ficha), None), "atualizado")
                self.assertEqual(farejar.inserir_documento(conn, farejar.ler_documento(ficha), None), "pulado")
                conn.commit()

                # Busca semântica legada via chunks.embedding_json
                with patch.object(farejar, "embedding_ollama", return_value=[1.0, 0.0]):
                    sem = indices_historicos.buscar_semantica(conn, "argila", "bge-m3", 5)
                self.assertEqual(len(sem), 1)
                self.assertAlmostEqual(sem[0]["score"], 1.0)

                # Uma alteração de conteúdo invalida o vetor anterior.
                ficha.write_text("---\ntitulo: Ficha\nobra_id: 1\n---\n\nMadeira e reparo.", encoding="utf-8")
                self.assertEqual(farejar.inserir_documento(conn, farejar.ler_documento(ficha), None), "atualizado")
                conn.commit()

                self.assertEqual(conn.execute("PRAGMA integrity_check").fetchone()[0], "ok")
                self.assertEqual(conn.execute("SELECT count(*) FROM chunks").fetchone()[0], 1)
                self.assertEqual(len(farejar.buscar_textual(conn, "Argila", 5)), 0)
                self.assertEqual(len(farejar.buscar_textual(conn, "reparo", 5)), 1)
                self.assertIsNone(conn.execute("SELECT embedding_json FROM chunks").fetchone()[0])
            finally:
                conn.close()

    def test_compatibilidade_banco_historico_e_granularidades_distintas(self):
        with TemporaryDirectory() as tmp:
            db = Path(tmp) / "historico.sqlite"
            # Cria banco histórico sem colunas de identidade operacional
            with sqlite3.connect(db) as conn:
                conn.executescript(
                    """
                    CREATE TABLE documentos (
                        id INTEGER PRIMARY KEY,
                        caminho TEXT NOT NULL UNIQUE,
                        titulo TEXT NOT NULL,
                        tipo TEXT NOT NULL,
                        hash TEXT NOT NULL,
                        palavras INTEGER NOT NULL,
                        meta_json TEXT NOT NULL,
                        atualizado_em TEXT NOT NULL
                    );
                    CREATE TABLE chunks (
                        id INTEGER PRIMARY KEY,
                        documento_id INTEGER NOT NULL REFERENCES documentos(id) ON DELETE CASCADE,
                        parte INTEGER NOT NULL,
                        texto TEXT NOT NULL,
                        hash TEXT NOT NULL,
                        embedding_json TEXT,
                        UNIQUE(documento_id, parte)
                    );
                    INSERT INTO documentos (caminho, titulo, tipo, hash, palavras, meta_json, atualizado_em)
                    VALUES ('legado.md', 'Legado', 'referencia', 'h1', 3, '{}', '2026-01-01T00:00:00');
                    """
                )

            conn = farejar.conectar(db)
            try:
                row = conn.execute("SELECT identidade_status, papel FROM documentos WHERE caminho = 'legado.md'").fetchone()
                self.assertEqual(row["identidade_status"], "legado")
                self.assertEqual(row["papel"], "outro")
            finally:
                conn.close()

            # Granularidades preservadas: 1200/220 no Roer vs 650/80 no Farejar
            self.assertEqual((roer.CHUNK_MAX_WORDS, roer.CHUNK_OVERLAP), (1200, 220))
            self.assertEqual((farejar.CHUNK_MAX_WORDS, farejar.CHUNK_OVERLAP), (650, 80))
