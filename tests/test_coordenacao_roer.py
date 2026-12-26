from concurrent.futures import ThreadPoolExecutor
from threading import Event
from queue import Empty
import json
import multiprocessing
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from banco_rato import conectar_sqlite
import farejar
import identidade_operacional as identidade
from registros_roer import RegistrosRoer
import roer


def executar_processo(tipo, entrada, inicio, avancou, liberar, resultado):
    """Pontos de encontro externos ao código de produção."""
    inicio.set()
    try:
        if tipo in {"schema", "derivado"}:
            class Conexao(sqlite3.Connection):
                def execute(self, sql, params=()):
                    alterar = tipo == "schema" and sql.strip().startswith("ALTER TABLE")
                    if alterar:
                        avancou.set()
                        if liberar is not None and not liberar.wait(10):
                            raise TimeoutError("fixture sem liberação")
                    cursor = super().execute(sql, params)
                    if tipo == "derivado" and sql.strip().startswith("INSERT INTO documentos"):
                        avancou.set()
                        if liberar is not None and not liberar.wait(10):
                            raise TimeoutError("fixture sem liberação")
                    return cursor

            with sqlite3.connect(entrada["banco"], timeout=10, factory=Conexao) as conn:
                conn.row_factory = sqlite3.Row
                if tipo == "schema":
                    identidade.garantir_schema_identidade(conn)
                    valor = "ok"
                else:
                    valor = identidade.registrar_documento_derivado(
                        conn, caminho="leitura", titulo="Título", corpo=None, obra_id=entrada["obra"],
                        papel="leitura", deriva_de_documento_id=entrada["pai"],
                    )
        elif tipo == "busy":
            with conectar_sqlite(Path(entrada["banco"])) as conn:
                avancou.set()
                conn.execute("UPDATE prova SET valor = 2")
            valor = "ok"
        elif tipo == "canonico":
            fonte = Path(entrada["fonte"])

            def gerar(*args):
                avancou.set()
                if liberar is not None and not liberar.wait(10):
                    raise TimeoutError("fixture sem liberação")
                objeto = dict(natureza_do_trecho="textual", movimento="Movimento",
                              conceitos_estruturantes=["Conceito"], zonas_densas=["Tensão"],
                              referencias=None, palavras_chave=[])
                return json.dumps(objeto), {}

            _, valor = RegistrosRoer(Path(entrada["registros"]), fonte).executar(
                "leitura", entrada["etapa"], "pedido", {"requisicao": {}}, {1}, gerar,
            )
        else:
            pasta = Path(entrada["pasta"])

            def ler(**_):
                avancou.set()
                if liberar is not None and not liberar.wait(10):
                    raise TimeoutError("fixture sem liberação")
                return "Leitura", []

            with patch.object(roer, "resumir_chunk", side_effect=ler), \
                    patch.object(roer, "consolidar_resumos", return_value=("Ficha", [])), \
                    patch.object(roer, "validar_leitura_bruta"):
                r = roer.processar_documento(
                    Path(entrada["fonte"]), pasta / "fichas", pasta / "leituras", "fake",
                    indexar_sqlite=False, forcar=True,
                    ficha_generativa_legada=True,
                )
            valor = r["status"]
        resultado.put(valor)
    except Exception as erro:
        resultado.put(type(erro).__name__ + ": " + str(erro))


class CoordenacaoTest(TestCase):
    def setUp(self):
        self.pasta = Path(self.enterContext(TemporaryDirectory()))
        self.mp = multiprocessing.get_context("spawn")

    def processo(self, tipo, entrada, *, esperar=False):
        inicio, avancou = self.mp.Event(), self.mp.Event()
        liberar = self.mp.Event() if esperar else None
        resultado = self.mp.Queue()
        self.addCleanup(resultado.close)
        proc = self.mp.Process(target=executar_processo,
                               args=(tipo, entrada, inicio, avancou, liberar, resultado))
        proc.start()

        def terminar():
            if proc.is_alive():
                if liberar is not None:
                    liberar.set()
                proc.join(1)
            if proc.is_alive():
                proc.terminate()
            proc.join(10)

        self.addCleanup(terminar)
        self.assertTrue(inicio.wait(10))
        return proc, avancou, liberar, resultado

    def test_schema_le_colunas_com_lock_de_escrita(self):
        banco = str(self.pasta / "legado.sqlite")
        with sqlite3.connect(banco) as conn:
            conn.execute("CREATE TABLE documentos (id INTEGER PRIMARY KEY)")
            conn.execute("CREATE TABLE obras (id INTEGER PRIMARY KEY, rato_id TEXT NOT NULL UNIQUE, "
                         "criado_em TEXT NOT NULL, atualizado_em TEXT NOT NULL)")
        _, primeiro, liberar, r1 = self.processo("schema", {"banco": banco}, esperar=True)
        self.assertTrue(primeiro.wait(5))
        _, segundo, _, r2 = self.processo("schema", {"banco": banco})
        self.assertFalse(segundo.wait(0.25))
        liberar.set()
        self.assertEqual([r1.get(timeout=10), r2.get(timeout=10)], ["ok", "ok"])
        with sqlite3.connect(banco) as c:
            colunas = [row[1] for row in c.execute("PRAGMA table_info(documentos)")]
        self.assertEqual(colunas.count("obra_id"), 1)

    def test_derivados_concorrentes_reusam_id_e_validam_pai(self):
        banco = self.pasta / "busca.sqlite"
        conn = farejar.conectar(banco)
        obra, _ = identidade.criar_obra(conn)
        for caminho in ("fonte1", "fonte2"):
            conn.execute(
                "INSERT INTO documentos(caminho,titulo,tipo,hash,palavras,meta_json,atualizado_em,obra_id) "
                "VALUES(?, 'fonte', 'referencia', 'h', 1, '{}', 'agora', ?)", (caminho, obra),
            )
        conn.commit()
        conn.close()
        entrada = dict(banco=str(banco), obra=obra, pai=1)
        _, primeiro, liberar, r1 = self.processo("derivado", entrada, esperar=True)
        self.assertTrue(primeiro.wait(5))
        _, _, _, r2 = self.processo("derivado", entrada)
        _, _, _, r3 = self.processo("derivado", entrada | {"pai": 2})
        liberar.set()
        vencedor = r1.get(timeout=10)
        self.assertIsInstance(vencedor, int, vencedor)
        self.assertEqual(r2.get(timeout=10), vencedor)
        self.assertIn("proveniencia divergente", r3.get(timeout=10))

    def test_canonico_rele_apos_lock_e_preserva_identidades_independentes(self):
        fonte = self.pasta / "fonte.md"
        fonte.write_text("Texto")
        entrada = dict(fonte=str(fonte), registros=str(self.pasta / "registros"), etapa="parte1")
        _, entrou, liberar, r1 = self.processo("canonico", entrada, esperar=True)
        self.assertTrue(entrou.wait(5))
        _, segundo, _, r2 = self.processo("canonico", entrada)
        _, outro, _, r3 = self.processo("canonico", entrada | {"etapa": "parte2"})
        self.assertTrue(outro.wait(5))
        self.assertIs(r3.get(timeout=10), False)
        self.assertFalse(segundo.is_set())
        liberar.set()
        self.assertIs(r1.get(timeout=10), False)
        self.assertIs(r2.get(timeout=10), True)
        self.assertFalse(segundo.is_set())

    def test_lock_canonico_libera_apos_terminar_processo(self):
        fonte = self.pasta / "fonte.md"
        fonte.write_text("Texto")
        entrada = dict(fonte=str(fonte), registros=str(self.pasta / "registros"), etapa="parte1")
        proc, entrou, _, _ = self.processo("canonico", entrada, esperar=True)
        self.assertTrue(entrou.wait(5))
        proc.terminate()
        proc.join(10)
        _, _, _, r = self.processo("canonico", entrada)
        self.assertIs(r.get(timeout=10), False)

    def test_destino_homonimo_reexecuta_preflight_sem_impedir_outro_destino(self):
        a, b = self.pasta / "a", self.pasta / "b"
        a.mkdir()
        b.mkdir()
        for fonte in (a / "intro.md", b / "intro.md", b / "outro.md"):
            fonte.write_text("Texto")
        entrada = dict(pasta=str(self.pasta), fonte=str(a / "intro.md"))
        _, entrou, liberar, r1 = self.processo("destino", entrada, esperar=True)
        self.assertTrue(entrou.wait(5))
        _, segundo, _, r2 = self.processo("destino", entrada | {"fonte": str(b / "intro.md")})
        _, outro, _, r3 = self.processo("destino", entrada | {"fonte": str(b / "outro.md")})
        self.assertTrue(outro.wait(5))
        self.assertEqual(r3.get(timeout=10), "ok")
        self.assertFalse(segundo.is_set())
        liberar.set()
        self.assertEqual(r1.get(timeout=10), "ok")
        self.assertIn("outra fonte", r2.get(timeout=10))
        self.assertFalse(segundo.is_set())

    def test_busy_timeout_espera_escrita_em_outro_processo(self):
        banco = self.pasta / "busca.sqlite"
        conn = conectar_sqlite(banco)
        self.addCleanup(conn.close)
        conn.execute("CREATE TABLE prova (valor INTEGER)")
        conn.execute("INSERT INTO prova VALUES (0)")
        conn.commit()
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("UPDATE prova SET valor = 1")
        try:
            _, pronto, _, resultado = self.processo("busy", {"banco": str(banco)})
            self.assertTrue(pronto.wait(5))
            with self.assertRaises(Empty):
                resultado.get(timeout=0.25)
        finally:
            conn.commit()
        self.assertEqual(resultado.get(timeout=10), "ok")
        self.assertEqual(conn.execute("SELECT valor FROM prova").fetchone()[0], 2)

    def test_uso_lock_impede_perda_no_mesmo_contador(self):
        leitura_a, leitura_b, liberar, iniciado_b = Event(), Event(), Event(), Event()
        ctx = roer.ContextoExecucao()

        class Contadores(dict):
            def __getitem__(self, chave):
                valor = super().__getitem__(chave)
                if chave == "chamadas_texto":
                    if not leitura_a.is_set():
                        leitura_a.set()
                        if not liberar.wait(10):
                            raise TimeoutError("fixture sem liberação")
                    else:
                        leitura_b.set()
                return valor

        ctx.uso_openai = Contadores(ctx.uso_openai)

        def contar(segundo=False):
            if segundo:
                iniciado_b.set()
            roer.registrar_uso_openai({"usage": {"input_tokens": 3}}, "texto", roer.MODELO_TERRA,
                                      ctx_execucao=ctx)

        with ThreadPoolExecutor(2) as pool:
            f1 = pool.submit(contar)
            try:
                self.assertTrue(leitura_a.wait(5))
                f2 = pool.submit(contar, True)
                self.assertTrue(iniciado_b.wait(5))
                self.assertFalse(leitura_b.wait(0.25))
            finally:
                liberar.set()
            f1.result(5)
            f2.result(5)
        self.assertEqual(ctx.uso_openai["chamadas_texto"], 2)
        self.assertEqual(ctx.uso_openai["tokens_entrada"], 6)

    def test_sqlite_lock_serializa_documentos_da_mesma_execucao(self):
        entrou_a, entrou_b, liberar, iniciado_b = Event(), Event(), Event(), Event()
        ctx = roer.ContextoExecucao()
        banco = self.pasta / "busca.sqlite"

        def consultar(doc, banco):
            if doc["titulo"] == "a":
                entrou_a.set()
                if not liberar.wait(10):
                    raise TimeoutError("fixture sem liberação")
            else:
                entrou_b.set()
            return {"obra_id": None}

        def publicar(nome):
            if nome == "b":
                iniciado_b.set()
            roer._publicar_derivados(
                {"titulo": nome, "meta": {}}, self.pasta / f"{nome}.md",
                "---\ntitulo: Fixture\n---\nCorpo", None, None, banco,
                roer.ContextoDocumento(execucao=ctx),
            )

        with patch.object(roer, "_fonte_catalogada", side_effect=consultar), ThreadPoolExecutor(2) as pool:
            f1 = pool.submit(publicar, "a")
            try:
                self.assertTrue(entrou_a.wait(5))
                f2 = pool.submit(publicar, "b")
                self.assertTrue(iniciado_b.wait(5))
                self.assertFalse(entrou_b.wait(0.25))
            finally:
                liberar.set()
            f1.result(5)
            f2.result(5)
        self.assertTrue(entrou_b.is_set())

    def test_lock_destino_libera_apos_terminar_processo(self):
        fonte = self.pasta / "fonte.md"
        fonte.write_text("Texto")
        entrada = dict(pasta=str(self.pasta), fonte=str(fonte))
        proc, entrou, _, _ = self.processo("destino", entrada, esperar=True)
        self.assertTrue(entrou.wait(5))
        proc.terminate()
        proc.join(10)
        _, _, _, r = self.processo("destino", entrada)
        self.assertEqual(r.get(timeout=10), "ok")
