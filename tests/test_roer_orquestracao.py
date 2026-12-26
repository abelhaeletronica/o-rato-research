"""Testes de caracterização de contexto, concorrência, custos e orquestração do Roer (Etapa 7)."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
import sqlite3
import threading
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from contratos_roer import CAMPOS_FICHA, CAMPOS_SINTESE
import indices_historicos
import roer
from banco_rato import conectar_indice_textual


class CaracterizacaoOrquestracaoRoerTest(unittest.TestCase):
    def test_concorrencia_multi_workers_e_contabilizacao_custos_sem_perda(self):
        with TemporaryDirectory() as tmp:
            pasta = Path(tmp)
            docs = []
            for i in range(1, 4):
                arq = pasta / f"doc{i}.md"
                arq.write_text(f"---\ntitulo: Doc {i}\n---\n\nConteúdo do documento {i}.", encoding="utf-8")
                docs.append(arq)

            lock = threading.Lock()
            chamadas = []

            def fake_solicitar(payload, timeout):
                etapa = payload["text"]["format"]["name"]
                with lock:
                    numero = len(chamadas) + 1
                    chamadas.append(numero)
                if etapa.startswith("leitura"):
                    obj = {
                        "natureza_do_trecho": "textual",
                        "movimento": "Movimento.",
                        "conceitos_estruturantes": ["Conceito"],
                        "zonas_densas": ["Zona"],
                        "referencias": None,
                        "palavras_chave": ["termo"],
                    }
                else:
                    obj = {
                        campo: [{"texto": "Obs.", "partes_referidas": [1]}]
                        for campo in CAMPOS_FICHA
                    } | {"palavras_chave_finais": ["global"]}
                return {
                    "id": f"resp_{numero}",
                    "model": "gpt-6.1-terra",
                    "status": "completed",
                    "output_text": json.dumps(obj),
                    "usage": {
                        "input_tokens": 1000,
                        "output_tokens": 200,
                        "input_tokens_details": {"cached_tokens": 0},
                    },
                }

            ctx = roer.ContextoExecucao()
            with patch.object(roer, "verificar_markdown", return_value=False), \
                    patch.object(roer, "solicitar_resposta", side_effect=fake_solicitar):
                with ThreadPoolExecutor(max_workers=3) as pool:
                    resultados = list(pool.map(
                        lambda arq: roer.processar_documento(
                            arq, pasta / "fichas", pasta / "leituras",
                            modelo="gpt-6.1-terra",
                            modelo_consolidacao="gpt-6.1-terra",
                            provedor_leitura="openai",
                            provedor_ficha="openai",
                            formato_saida="json", ficha_generativa_legada=True,
                            indexar_sqlite=False,
                            sqlite_busca_path=pasta / "busca.sqlite",
                            ctx_execucao=ctx,
                        ),
                        docs,
                    ))
            self.assertTrue(all(r["status"] == "ok" for r in resultados), resultados)
            # 3 docs * (1 leitura + 1 ficha) = 6 chamadas de texto
            self.assertEqual(len(chamadas), 6)
            self.assertEqual(ctx.uso_openai["chamadas_texto"], 6)
            self.assertEqual(ctx.uso_openai["tokens_entrada"], 6000)
            self.assertEqual(ctx.uso_openai["tokens_saida"], 1200)
            # Custo Terra: 6 * (1000 * 1.00 + 200 * 5.00) / 1_000_000 = 0.012
            self.assertAlmostEqual(ctx.custo_texto_usd, 0.012, places=6)

    def test_falha_validacao_nao_indexa_e_preserva_diagnostico(self):
        with TemporaryDirectory() as tmp:
            pasta = Path(tmp)
            arq = pasta / "falho.md"
            arq.write_text("---\ntitulo: Falho\n---\n\nTexto único.", encoding="utf-8")
            db = pasta / "busca.sqlite"

            def fake_post(url, json=None, timeout=None):
                class Resp:
                    status_code = 200
                    def raise_for_status(self): pass
                    def json(self_r):
                        return {"response": "{invalido", "done": True, "done_reason": "stop"}
                return Resp()

            with patch.object(roer, "verificar_markdown", return_value=False), \
                    patch("inferencia_rato.requests.post", side_effect=fake_post):
                res = roer.processar_documento(
                    arq, pasta / "fichas", pasta / "leituras",
                    modelo="qwen3.5:9b",
                    formato_saida="json", ficha_generativa_legada=True,
                    sqlite_busca_path=db, indexar_sqlite=False,
                )
            self.assertEqual(res["estado_integridade"], "incompleto")
            self.assertFalse(res["indexada"])
            self.assertFalse(db.exists())
            diag_files = list((pasta / "geracoes-canonicas").rglob("diagnosticos/*.json"))
            self.assertEqual(len(diag_files), 1)

    def test_execucoes_consecutivas_isoladas_por_contexto_execucao(self):
        with TemporaryDirectory() as tmp:
            pasta = Path(tmp)
            arq1 = pasta / "doc1.md"
            arq2 = pasta / "doc2.md"
            arq1.write_text("---\ntitulo: Doc 1\n---\n\nTexto 1.", encoding="utf-8")
            arq2.write_text("---\ntitulo: Doc 2\n---\n\nTexto 2.", encoding="utf-8")

            def fake_solicitar(payload, timeout):
                etapa = payload["text"]["format"]["name"]
                if etapa.startswith("leitura"):
                    obj = {
                        "natureza_do_trecho": "textual",
                        "movimento": "Movimento.",
                        "conceitos_estruturantes": ["Conceito"],
                        "zonas_densas": ["Zona"],
                        "referencias": None,
                        "palavras_chave": ["termo"],
                    }
                else:
                    obj = {
                        campo: [{"texto": "Obs.", "partes_referidas": [1]}]
                        for campo in CAMPOS_FICHA
                    } | {"palavras_chave_finais": ["global"]}
                return {
                    "id": f"resp_iso_{etapa}",
                    "model": "gpt-6.1-terra",
                    "status": "completed",
                    "output_text": json.dumps(obj),
                    "usage": {
                        "input_tokens": 500,
                        "output_tokens": 100,
                        "input_tokens_details": {"cached_tokens": 0},
                    },
                }

            ctx1 = roer.ContextoExecucao()
            ctx2 = roer.ContextoExecucao()
            with patch.object(roer, "verificar_markdown", return_value=False), \
                    patch.object(roer, "solicitar_resposta", side_effect=fake_solicitar):
                r1 = roer.processar_documento(
                    arq1, pasta / "f1", pasta / "l1",
                    modelo="gpt-6.1-terra", modelo_consolidacao="gpt-6.1-terra",
                    provedor_leitura="openai", provedor_ficha="openai",
                    formato_saida="json", ficha_generativa_legada=True, indexar_sqlite=False,
                    ctx_execucao=ctx1,
                )
                r2 = roer.processar_documento(
                    arq2, pasta / "f2", pasta / "l2",
                    modelo="gpt-6.1-terra", modelo_consolidacao="gpt-6.1-terra",
                    provedor_leitura="openai", provedor_ficha="openai",
                    formato_saida="json", ficha_generativa_legada=True, indexar_sqlite=False,
                    ctx_execucao=ctx2,
                )

            self.assertEqual(r1["status"], "ok")
            self.assertEqual(r2["status"], "ok")
            self.assertEqual(ctx1.uso_openai["chamadas_texto"], 2)
            self.assertEqual(ctx2.uso_openai["chamadas_texto"], 2)
            self.assertEqual(ctx1.uso_openai["tokens_entrada"], 1000)
            self.assertEqual(ctx2.uso_openai["tokens_entrada"], 1000)
            self.assertEqual(len(ctx1.metricas_etapas), 2)
            self.assertEqual(len(ctx2.metricas_etapas), 2)
            for global_obsoleto in (
                "USO_OPENAI", "USO_OPENAI_LOCK", "CUSTO_TEXTO_USD",
                "METRICAS_ETAPAS", "METRICAS_LOCK", "CONTEXTO_DOCUMENTO",
                "MONITOR_RECURSOS_ATIVO",
            ):
                self.assertFalse(hasattr(roer, global_obsoleto), global_obsoleto)

    def test_ponte_retomar_markdown_para_json_sem_nova_inferencia_de_leitura(self):
        with TemporaryDirectory() as tmp:
            pasta = Path(tmp)
            arq = pasta / "ponte.md"
            arq.write_text("---\ntitulo: Ponte\n---\n\nTexto para ponte.", encoding="utf-8")
            leituras_dir = pasta / "leituras"
            fichas_dir = pasta / "fichas"

            chamadas = []

            def fake_solicitar(payload, timeout):
                if "text" in payload and "format" in payload["text"]:
                    etapa = payload["text"]["format"]["name"]
                    chamadas.append(etapa)
                    obj = {
                        campo: [{"texto": "Síntese final.", "partes_referidas": [1]}]
                        for campo in CAMPOS_FICHA
                    } | {"palavras_chave_finais": ["termo_v2"]}
                    texto_out = json.dumps(obj)
                else:
                    chamadas.append("leitura_md")
                    texto_out = (
                        "LEITURA-BRUTA:\nLeitura v2.\n"
                        "MOVIMENTO:\n[Parte 1] Movimento v2.\n"
                        "CONCEITOS-ESTRUTURANTES:\n[Parte 1] Conceito v2.\n"
                        "ZONAS-DENSAS:\n[Parte 1] Zona v2.\n"
                        "REFERÊNCIAS:\nNenhuma [Parte 1]\n"
                        "PALAVRAS-CHAVE:\ntermo_v2\n"
                    )
                return {
                    "id": "resp_ponte",
                    "model": "gpt-6.1-terra",
                    "status": "completed",
                    "output_text": texto_out,
                    "usage": {"input_tokens": 100, "output_tokens": 50, "input_tokens_details": {"cached_tokens": 0}},
                }

            with patch.object(roer, "CACHE_DIR", pasta / "cache"), \
                    patch.object(roer, "verificar_markdown", return_value=False), \
                    patch.object(roer, "solicitar_resposta", side_effect=fake_solicitar):
                r_ler = roer.processar_documento(
                    arq, fichas_dir, leituras_dir,
                    modelo="gpt-6.1-terra", provedor_leitura="openai",
                    modo="indexar", formato_saida="markdown",
                    indexar_sqlite=False,
                    ctx_execucao=roer.ContextoExecucao(),
                )
                self.assertEqual(r_ler["status"], "ok")
                self.assertEqual(chamadas, ["leitura_md"])

                res = roer.processar_documento(
                    arq, fichas_dir, leituras_dir,
                    modelo="gpt-6.1-terra", modelo_consolidacao="gpt-6.1-terra",
                    provedor_leitura="openai", provedor_ficha="openai",
                    modo="fichar", formato_saida="json", ficha_generativa_legada=True, retomar_markdown=True,
                    indexar_sqlite=False,
                    ctx_execucao=roer.ContextoExecucao(),
                )

            self.assertEqual(res["status"], "ok")
            self.assertEqual(chamadas, ["leitura_md", "ficha_final"])
            self.assertTrue((fichas_dir / "FICHA_ponte.md").exists())

    def test_forcar_republicacao_reutiliza_registros_sem_nova_inferencia(self):
        with TemporaryDirectory() as tmp:
            pasta = Path(tmp)
            arq = pasta / "repub.md"
            arq.write_text("---\ntitulo: Repub\n---\n\nTexto republicação.", encoding="utf-8")
            fichas_dir = pasta / "fichas"
            leituras_dir = pasta / "leituras"
            chamadas = []

            def fake_solicitar(payload, timeout):
                etapa = payload["text"]["format"]["name"]
                chamadas.append(etapa)
                if etapa.startswith("leitura"):
                    obj = {
                        "natureza_do_trecho": "textual",
                        "movimento": "Movimento.",
                        "conceitos_estruturantes": ["Conceito"],
                        "zonas_densas": ["Zona"],
                        "referencias": None,
                        "palavras_chave": ["termo"],
                    }
                else:
                    obj = {
                        campo: [{"texto": "Obs.", "partes_referidas": [1]}]
                        for campo in CAMPOS_FICHA
                    } | {"palavras_chave_finais": ["global"]}
                return {
                    "id": "resp_repub",
                    "model": "gpt-6.1-terra",
                    "status": "completed",
                    "output_text": json.dumps(obj),
                    "usage": {"input_tokens": 100, "output_tokens": 50, "input_tokens_details": {"cached_tokens": 0}},
                }

            with patch.object(roer, "verificar_markdown", return_value=False), \
                    patch.object(roer, "solicitar_resposta", side_effect=fake_solicitar):
                r1 = roer.processar_documento(
                    arq, fichas_dir, leituras_dir,
                    modelo="gpt-6.1-terra", modelo_consolidacao="gpt-6.1-terra",
                    provedor_leitura="openai", provedor_ficha="openai",
                    formato_saida="json", ficha_generativa_legada=True, indexar_sqlite=False,
                    ctx_execucao=roer.ContextoExecucao(),
                )
                self.assertEqual(r1["status"], "ok")
                self.assertEqual(len(chamadas), 2)

                ficha_md = fichas_dir / "FICHA_repub.md"
                leitura_md = leituras_dir / "LEITURA_repub.md"
                ficha_md.unlink()
                leitura_md.unlink()

                r2 = roer.processar_documento(
                    arq, fichas_dir, leituras_dir,
                    modelo="gpt-6.1-terra", modelo_consolidacao="gpt-6.1-terra",
                    provedor_leitura="openai", provedor_ficha="openai",
                    formato_saida="json", ficha_generativa_legada=True, forcar=True,
                    indexar_sqlite=False,
                    ctx_execucao=roer.ContextoExecucao(),
                )
                self.assertEqual(r2["status"], "ok")
                self.assertEqual(len(chamadas), 2)
                self.assertTrue(ficha_md.exists())
                self.assertTrue(leitura_md.exists())

    def test_concorrencia_sqlite_indexacao_e_derivados_com_schema_inicializado(self):
        from identidade_operacional import criar_obra, garantir_schema_identidade

        with TemporaryDirectory() as tmp:
            pasta = Path(tmp)
            db = pasta / "busca.sqlite"
            conn = conectar_indice_textual(db)
            garantir_schema_identidade(conn)
            docs = []
            for i in range(1, 5):
                obra_id, rato_id = criar_obra(conn)
                arq = pasta / f"doc{i}.md"
                cur = conn.execute(
                    "INSERT INTO documentos (caminho, titulo, tipo, hash, palavras, meta_json, atualizado_em, obra_id, papel, identidade_status) "
                    "VALUES (?, ?, 'referencia', ?, 10, '{}', '2026-01-01', ?, 'fonte_textual', 'confirmada')",
                    (str(arq), f"Doc {i}", f"h{i}", obra_id),
                )
                doc_id = cur.lastrowid
                conn.commit()
                arq.write_text(
                    f"---\ntitulo: Doc {i}\nrato_id: {rato_id}\nobra_id: {obra_id}\ndocumento_id: {doc_id}\npapel: fonte_textual\n---\n\nConteúdo indexável {i}.",
                    encoding="utf-8",
                )
                docs.append(arq)
            conn.close()

            indices_historicos.preparar_catalogo(db, *docs)

            def fake_solicitar(payload, timeout):
                etapa = payload["text"]["format"]["name"]
                if etapa.startswith("leitura"):
                    obj = {
                        "natureza_do_trecho": "textual",
                        "movimento": "Movimento.",
                        "conceitos_estruturantes": ["Conceito"],
                        "zonas_densas": ["Zona"],
                        "referencias": None,
                        "palavras_chave": ["termo"],
                    }
                else:
                    obj = {
                        campo: [{"texto": "Obs.", "partes_referidas": [1]}]
                        for campo in CAMPOS_FICHA
                    } | {"palavras_chave_finais": ["global"]}
                return {
                    "id": "resp_idx",
                    "model": "gpt-6.1-terra",
                    "status": "completed",
                    "output_text": json.dumps(obj),
                    "usage": {"input_tokens": 100, "output_tokens": 50, "input_tokens_details": {"cached_tokens": 0}},
                }

            ctx = roer.ContextoExecucao()
            with patch.object(roer, "verificar_markdown", return_value=False), \
                    patch.object(roer, "solicitar_resposta", side_effect=fake_solicitar):
                with ThreadPoolExecutor(max_workers=4) as pool:
                    resultados = list(pool.map(
                        lambda arq: roer.processar_documento(
                            arq, pasta / "fichas", pasta / "leituras",
                            modelo="gpt-6.1-terra", modelo_consolidacao="gpt-6.1-terra",
                            provedor_leitura="openai", provedor_ficha="openai",
                            formato_saida="json", ficha_generativa_legada=True, indexar_sqlite=True,
                            sqlite_busca_path=db,
                            ctx_execucao=ctx,
                        ),
                        docs,
                    ))

            self.assertTrue(all(r["status"] == "ok" and r["indexada"] for r in resultados), resultados)
            conn = sqlite3.connect(db)
            conn.row_factory = sqlite3.Row
            try:
                papeis = [r["papel"] for r in conn.execute("SELECT papel FROM documentos").fetchall()]
                self.assertEqual(papeis.count("fonte_textual"), 4)
                self.assertEqual(papeis.count("leitura"), 4)
                self.assertEqual(papeis.count("ficha"), 4)
                total_chunks = conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
                total_fts = conn.execute("SELECT COUNT(*) FROM passagens_fts").fetchone()[0]
                self.assertEqual(total_chunks, 4)
                self.assertEqual(total_fts, 4)
            finally:
                conn.close()

    def test_inicializacao_concorrente_sqlite_respeita_busy_timeout_e_protecao(self):
        import time

        with TemporaryDirectory() as tmp:
            db = Path(tmp) / "busca.sqlite"
            # 1) Com banco já em WAL, busy_timeout=30000 permite aguardar lock breve de escrita.
            conectar_indice_textual(db).close()
            pronto = threading.Event()

            def escritor_breve():
                conn_escrita = sqlite3.connect(db)
                conn_escrita.execute("CREATE TABLE IF NOT EXISTS _probe (id INTEGER PRIMARY KEY)")
                conn_escrita.execute("BEGIN IMMEDIATE")
                conn_escrita.execute("INSERT INTO _probe DEFAULT VALUES")
                pronto.set()
                time.sleep(0.05)
                conn_escrita.rollback()
                conn_escrita.close()

            t = threading.Thread(target=escritor_breve)
            t.start()
            self.assertTrue(pronto.wait(timeout=5))
            try:
                conn = conectar_indice_textual(db)
                conn.close()
            finally:
                t.join(timeout=5)

            # Leitura concorrente do catálogo sem reindexar a fonte.
            db2 = Path(tmp) / "busca_novo.sqlite"
            fonte = Path(tmp) / "fonte.md"
            fonte.write_text("Texto")
            indices_historicos.preparar_catalogo(db2, fonte)
            barreira = threading.Barrier(8)

            def inicializar(i):
                barreira.wait(timeout=5)
                return roer._fonte_catalogada(roer.ler_arquivo(fonte), db2)["documento_id"]

            with ThreadPoolExecutor(max_workers=8) as pool:
                self.assertEqual(len(set(pool.map(inicializar, range(8)))), 1)

    def test_concorrencia_sqlite_8_workers_12_docs_e_falha_escrita_simulada(self):
        import time

        with TemporaryDirectory() as tmp:
            pasta = Path(tmp)
            db = pasta / "busca.sqlite"
            docs = []
            for i in range(1, 13):
                arq = pasta / f"doc{i:02d}.md"
                arq.write_text(f"---\ntitulo: Doc {i}\n---\n\n" + ("conteúdo " * 40), encoding="utf-8")
                docs.append(arq)

            ativos = 0
            max_ativos = 0
            lock_ativos = threading.Lock()

            indices_historicos.preparar_catalogo(db, *docs)

            def fake_solicitar(payload, timeout):
                nonlocal ativos, max_ativos
                with lock_ativos:
                    ativos += 1
                    max_ativos = max(max_ativos, ativos)
                try:
                    time.sleep(0.01)
                    etapa = payload["text"]["format"]["name"]
                    if etapa.startswith("leitura"):
                        obj = {
                            "natureza_do_trecho": "textual", "movimento": "Movimento.",
                            "conceitos_estruturantes": ["Conceito"], "zonas_densas": ["Zona"],
                            "referencias": None, "palavras_chave": ["termo"],
                        }
                    else:
                        obj = {campo: [{"texto": "Obs.", "partes_referidas": [1]}] for campo in CAMPOS_FICHA} | {
                            "palavras_chave_finais": ["global"]
                        }
                    return {
                        "id": "resp_8w", "model": "gpt-6.1-terra", "status": "completed",
                        "output_text": json.dumps(obj),
                        "usage": {"input_tokens": 100, "output_tokens": 50, "input_tokens_details": {"cached_tokens": 0}},
                    }
                finally:
                    with lock_ativos:
                        ativos -= 1

            ctx = roer.ContextoExecucao()
            with patch.object(roer, "verificar_markdown", return_value=False), \
                    patch.object(roer, "solicitar_resposta", side_effect=fake_solicitar):
                with ThreadPoolExecutor(max_workers=8) as pool:
                    resultados = list(pool.map(
                        lambda arq: roer.processar_documento(
                            arq, pasta / "fichas", pasta / "leituras",
                            modelo="gpt-6.1-terra", modelo_consolidacao="gpt-6.1-terra",
                            provedor_leitura="openai", provedor_ficha="openai",
                            formato_saida="json", ficha_generativa_legada=True, indexar_sqlite=True,
                            sqlite_busca_path=db,
                            ctx_execucao=ctx,
                        ),
                        docs,
                    ))

            self.assertTrue(all(r["status"] == "ok" and r["indexada"] for r in resultados), resultados)
            self.assertGreater(max_ativos, 1, "Inferências devem permanecer concorrentes entre workers")
            conn = sqlite3.connect(db)
            try:
                self.assertEqual(conn.execute("PRAGMA integrity_check").fetchone()[0], "ok")
                n_docs = conn.execute("SELECT COUNT(*) FROM documentos").fetchone()[0]
                n_caminhos = conn.execute("SELECT COUNT(DISTINCT caminho) FROM documentos").fetchone()[0]
                n_obras = conn.execute("SELECT COUNT(*) FROM obras").fetchone()[0]
                n_chunks = conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
                n_fts = conn.execute("SELECT COUNT(*) FROM passagens_fts").fetchone()[0]
                self.assertEqual(n_docs, 36)  # 12 fontes + 12 leituras + 12 fichas
                self.assertEqual(n_caminhos, 36)
                self.assertEqual(n_obras, 12)
                self.assertEqual(n_chunks, 12)
                self.assertEqual(n_fts, 12)
            finally:
                conn.close()

            # Falha simulada de escrita em 1 documento não trava os demais nem corrompe o lock.
            arq_ok = pasta / "extra_ok.md"
            arq_falha = pasta / "extra_falha.md"
            arq_ok.write_text("---\ntitulo: Extra OK\n---\n\nTexto ok.", encoding="utf-8")
            arq_falha.write_text("---\ntitulo: Extra Falha\n---\n\nTexto falha.", encoding="utf-8")
            indices_historicos.preparar_catalogo(db, arq_ok, arq_falha)
            publicar = roer._publicar_derivados

            def publicar_com_falha(doc, *args):
                if Path(doc["caminho"]).name == "extra_falha.md":
                    raise sqlite3.OperationalError("falha simulada de escrita")
                return publicar(doc, *args)

            with patch.object(roer, "verificar_markdown", return_value=False), \
                    patch.object(roer, "solicitar_resposta", side_effect=fake_solicitar), \
                    patch.object(roer, "_publicar_derivados", side_effect=publicar_com_falha):
                with ThreadPoolExecutor(max_workers=2) as pool:
                    r_extra = list(pool.map(
                        lambda arq: roer.processar_documento(
                            arq, pasta / "fichas", pasta / "leituras",
                            modelo="gpt-6.1-terra", modelo_consolidacao="gpt-6.1-terra",
                            provedor_leitura="openai", provedor_ficha="openai",
                            formato_saida="json", ficha_generativa_legada=True, indexar_sqlite=True,
                            sqlite_busca_path=db,
                            ctx_execucao=ctx,
                        ),
                        [arq_falha, arq_ok],
                    ))
            self.assertEqual(r_extra[0]["estado_integridade"], "incompleto")
            self.assertIn("falha simulada de escrita", r_extra[0]["status"])
            self.assertEqual(r_extra[1]["status"], "ok")
